import json
import time
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

import cf_access
import youtube_publish


def _make_rsa_pair():
    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pub = priv.public_key()
    return priv, pub


def test_cf_access_disabled_by_default(monkeypatch):
    for key in ("CF_ACCESS_TEAM_DOMAIN", "CF_ACCESS_AUD", "CF_ACCESS_TRUST_HEADER", "CF_ACCESS_REQUIRED"):
        monkeypatch.delenv(key, raising=False)
    req = SimpleNamespace(headers={"cf-access-authenticated-user-email": "friend@example.com"}, cookies={})
    assert cf_access.enabled() is False
    assert cf_access.required() is False
    assert cf_access.resolve_user(req) is None
    assert cf_access.owner_key(req) is None


def test_cf_access_trust_header_and_jwt_precedence(monkeypatch):
    monkeypatch.delenv("CF_ACCESS_TEAM_DOMAIN", raising=False)
    monkeypatch.delenv("CF_ACCESS_AUD", raising=False)
    monkeypatch.setenv("CF_ACCESS_TRUST_HEADER", "1")

    req = SimpleNamespace(headers={"cf-access-authenticated-user-email": "Friend@Example.com"}, cookies={})
    user = cf_access.resolve_user(req)
    assert user is not None
    assert user.email == "friend@example.com"
    assert user.owner_key == cf_access.make_owner_key("friend@example.com")
    assert user.owner_key.startswith("cf_")

    bad_req = SimpleNamespace(headers={"cf-access-authenticated-user-email": "not-an-email"}, cookies={})
    assert cf_access.resolve_user(bad_req) is None

    # Once JWT mode is configured, raw email header must NEVER be trusted.
    monkeypatch.setenv("CF_ACCESS_TEAM_DOMAIN", "myteam")
    monkeypatch.setenv("CF_ACCESS_AUD", "aud-123")
    assert cf_access.trust_header_enabled() is False
    assert cf_access.resolve_user(req) is None


def test_cf_access_jwt_verification(monkeypatch):
    priv, pub = _make_rsa_pair()
    monkeypatch.setenv("CF_ACCESS_TEAM_DOMAIN", "https://demo-team.cloudflareaccess.com")
    monkeypatch.setenv("CF_ACCESS_AUD", "aud-xyz")
    monkeypatch.delenv("CF_ACCESS_TRUST_HEADER", raising=False)

    now = int(time.time())
    valid_jwt = jwt.encode(
        {
            "email": "Alice@Example.com",
            "aud": ["aud-xyz"],
            "iss": "https://demo-team.cloudflareaccess.com",
            "iat": now,
            "exp": now + 300,
        },
        priv,
        algorithm="RS256",
    )
    wrong_aud_jwt = jwt.encode(
        {
            "email": "alice@example.com",
            "aud": ["wrong-aud"],
            "iss": "https://demo-team.cloudflareaccess.com",
            "iat": now,
            "exp": now + 300,
        },
        priv,
        algorithm="RS256",
    )

    fake_jwk_client = MagicMock()
    fake_jwk_client.get_signing_key_from_jwt.return_value = SimpleNamespace(key=pub)

    with patch("cf_access._jwk_client", return_value=fake_jwk_client):
        req_hdr = SimpleNamespace(
            headers={
                "cf-access-jwt-assertion": valid_jwt,
                "cf-access-authenticated-user-email": "spoofed@example.com",
            },
            cookies={},
        )
        user = cf_access.resolve_user(req_hdr)
        assert user is not None
        assert user.email == "alice@example.com"

        req_cookie = SimpleNamespace(headers={}, cookies={"CF_Authorization": valid_jwt})
        assert cf_access.resolve_user(req_cookie).email == "alice@example.com"

        req_bad = SimpleNamespace(headers={"cf-access-jwt-assertion": wrong_aud_jwt}, cookies={})
        assert cf_access.resolve_user(req_bad) is None


def test_youtube_publish_per_user_isolation(tmp_path, monkeypatch):
    monkeypatch.setenv("OUTPUT_DIR", str(tmp_path))
    monkeypatch.setenv("YOUTUBE_CLIENT_ID", "shared-cid")
    monkeypatch.setenv("YOUTUBE_CLIENT_SECRET", "shared-csec")

    u1 = "cf_1111111111111111"
    u2 = "cf_2222222222222222"

    st1 = youtube_publish.status(user_key=u1)
    assert st1["configured"] is True
    assert st1["env_configured"] is True
    assert st1["connected"] is False

    auth1 = youtube_publish.start_auth("https://clips.example.us.kg/api/youtube/auth/callback", user_key=u1)
    state1 = auth1["auth_url"].split("state=")[1].split("&")[0]

    # User 2 must not be able to redeem User 1's state.
    with pytest.raises(ValueError):
        youtube_publish.exchange_code("code-1", state1, user_key=u2)

    fake_client = MagicMock()
    tok_resp = MagicMock(status_code=200)
    tok_resp.json.return_value = {"access_token": "tok-u1", "refresh_token": "ref-u1", "expires_in": 3600}
    ch_resp = MagicMock(status_code=200)
    ch_resp.json.return_value = {"items": [{"id": "UC_U1", "snippet": {"title": "Alice Channel"}}]}
    fake_client.post.return_value = tok_resp
    fake_client.get.return_value = ch_resp
    fake_ctx = MagicMock()
    fake_ctx.__enter__.return_value = fake_client

    with patch("youtube_publish.httpx.Client", return_value=fake_ctx):
        res1 = youtube_publish.exchange_code("code-1", state1, user_key=u1)

    assert res1["connected"] is True
    assert res1["channel_title"] == "Alice Channel"
    assert youtube_publish.status(user_key=u2)["connected"] is False
    assert (tmp_path / f".youtube_direct_{u1}.json").is_file()
    assert not (tmp_path / ".youtube_direct.json").exists()

    with pytest.raises(ValueError):
        youtube_publish.status(user_key="../escape")


def test_app_cf_access_youtube_and_history_isolation(tmp_path, monkeypatch):
    import app as openshorts_app

    monkeypatch.setattr(openshorts_app, "OUTPUT_DIR", str(tmp_path))
    for route in openshorts_app.app.routes:
        if getattr(route, "path", None) == "/videos":
            monkeypatch.setattr(route.app, "directory", str(tmp_path))
            monkeypatch.setattr(route.app, "all_directories", [str(tmp_path)])
    monkeypatch.setenv("OUTPUT_DIR", str(tmp_path))
    monkeypatch.setenv("YOUTUBE_CLIENT_ID", "shared-cid")
    monkeypatch.setenv("YOUTUBE_CLIENT_SECRET", "shared-csec")
    monkeypatch.setenv("CF_ACCESS_TRUST_HEADER", "1")
    monkeypatch.setenv("CF_ACCESS_REQUIRED", "1")
    monkeypatch.delenv("CF_ACCESS_TEAM_DOMAIN", raising=False)
    monkeypatch.delenv("CF_ACCESS_AUD", raising=False)

    alice_headers = {"Cf-Access-Authenticated-User-Email": "alice@example.com"}
    bob_headers = {"Cf-Access-Authenticated-User-Email": "bob@example.com"}
    alice_key = cf_access.make_owner_key("alice@example.com")
    bob_key = cf_access.make_owner_key("bob@example.com")

    # Seed one completed job per user in OUTPUT_DIR.
    alice_job = str(uuid.uuid4())
    bob_job = str(uuid.uuid4())
    for jid, owner_key, title in ((alice_job, alice_key, "Alice Clip"), (bob_job, bob_key, "Bob Clip")):
        jdir = tmp_path / jid
        jdir.mkdir()
        (jdir / ".owner").write_text(owner_key)
        (jdir / "video_short_0.mp4").write_bytes(b"mp4")
        (jdir / "video_metadata.json").write_text(
            json.dumps({"shorts": [{"title": title, "video_url": f"/videos/{jid}/video_short_0.mp4"}]})
        )

    client = TestClient(openshorts_app.app)

    # Unauthenticated API requests are blocked when CF_ACCESS_REQUIRED=1,
    # while /health and /api/config remain reachable.
    assert client.get("/health").status_code == 200
    assert client.get("/api/config").status_code == 200
    assert client.get("/api/youtube/status").status_code == 401
    assert client.get("/api/history").status_code == 401

    # History & projects are strictly isolated per CF Access user.
    alice_hist = client.get("/api/history", headers=alice_headers).json()["videos"]
    bob_hist = client.get("/api/history", headers=bob_headers).json()["videos"]
    assert [v["job_id"] for v in alice_hist] == [alice_job]
    assert [v["job_id"] for v in bob_hist] == [bob_job]

    # Bob cannot delete Alice's job; Alice can delete her own.
    assert client.delete(f"/api/jobs/{alice_job}", headers=bob_headers).status_code == 404
    assert client.delete(f"/api/jobs/{alice_job}", headers=alice_headers).status_code == 200

    # Media endpoint is also isolated.
    assert client.get(f"/videos/{bob_job}/video_short_0.mp4", headers=alice_headers).status_code == 403
    assert client.get(f"/videos/{bob_job}/video_short_0.mp4", headers=bob_headers).status_code == 200

    # Redirect URI automatically respects X-Forwarded-Proto/Host behind tunnel + Vite proxy.
    auth_start = client.get(
        "/api/youtube/auth/start",
        headers={
            **alice_headers,
            "X-Forwarded-Proto": "https",
            "X-Forwarded-Host": "clips.example.us.kg",
        },
    )
    assert auth_start.status_code == 200
    assert auth_start.json()["redirect_uri"] == "https://clips.example.us.kg/api/youtube/auth/callback"
    assert client.get("/api/youtube/status", headers=alice_headers).json()["cf_email"] == "alice@example.com"
