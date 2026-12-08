import json
from unittest.mock import MagicMock, patch

import pytest

import youtube_publish


@pytest.fixture
def isolated_store(tmp_path, monkeypatch):
    monkeypatch.setenv("OUTPUT_DIR", str(tmp_path))
    monkeypatch.delenv("YOUTUBE_CLIENT_ID", raising=False)
    monkeypatch.delenv("YOUTUBE_CLIENT_SECRET", raising=False)
    return tmp_path


def test_config_and_auth_url(isolated_store):
    st = youtube_publish.status()
    assert st["configured"] is False
    assert st["connected"] is False

    st = youtube_publish.save_client_config("cid-123", "sec-456")
    assert st["configured"] is True
    assert st["has_client_secret"] is True

    auth = youtube_publish.start_auth("http://localhost:5175/api/youtube/auth/callback")
    assert "cid-123" in auth["auth_url"]
    assert "youtube.upload" in auth["auth_url"]


def test_exchange_and_upload_private(isolated_store):
    youtube_publish.save_client_config("cid-123", "sec-456")
    auth = youtube_publish.start_auth("http://localhost:5175/api/youtube/auth/callback")
    state = auth["auth_url"].split("state=")[1].split("&")[0]

    fake_client = MagicMock()
    tok_resp = MagicMock(status_code=200)
    tok_resp.json.return_value = {"access_token": "tok-1", "refresh_token": "ref-1", "expires_in": 3600}
    ch_resp = MagicMock(status_code=200)
    ch_resp.json.return_value = {"items": [{"id": "UC123", "snippet": {"title": "Test Channel"}}]}

    fake_client.post.return_value = tok_resp
    fake_client.get.return_value = ch_resp
    fake_ctx = MagicMock()
    fake_ctx.__enter__.return_value = fake_client

    with patch("youtube_publish.httpx.Client", return_value=fake_ctx):
        st = youtube_publish.exchange_code("code-abc", state)

    assert st["connected"] is True
    assert st["channel_title"] == "Test Channel"

    video = isolated_store / "clip.mp4"
    video.write_bytes(b"0" * 1024)

    init_resp = MagicMock(status_code=200, headers={"Location": "https://upload.example/session"})
    put_resp = MagicMock(status_code=200)
    put_resp.json.return_value = {"id": "vid999"}
    fake_client.post.return_value = init_resp
    fake_client.put.return_value = put_resp

    with patch("youtube_publish.httpx.Client", return_value=fake_ctx):
        res = youtube_publish.upload_video(str(video), "My Clip", "Cool insight", "2026-12-03T12:00:00Z")

    assert res["success"] is True
    assert res["video_id"] == "vid999"
    assert res["privacy_status"] == "private"
    sent_json = fake_client.post.call_args.kwargs["json"]
    assert sent_json["status"]["privacyStatus"] == "private"
    assert sent_json["status"]["publishAt"] == "2026-12-03T12:00:00Z"
    assert "#Shorts" in sent_json["snippet"]["description"]

    st_after = youtube_publish.disconnect()
    assert st_after["connected"] is False
    saved = json.loads((isolated_store / ".youtube_direct.json").read_text())
    assert "tokens" not in saved


def _connect_fake_channel(fake_ctx, fake_client):
    youtube_publish.save_client_config("cid-123", "sec-456")
    auth = youtube_publish.start_auth("http://localhost:5175/api/youtube/auth/callback")
    state = auth["auth_url"].split("state=")[1].split("&")[0]
    tok_resp = MagicMock(status_code=200)
    tok_resp.json.return_value = {"access_token": "tok-1", "refresh_token": "ref-1", "expires_in": 3600}
    ch_resp = MagicMock(status_code=200)
    ch_resp.json.return_value = {"items": [{"id": "UC123", "snippet": {"title": "Test Channel"}}]}
    fake_client.post.return_value = tok_resp
    fake_client.get.return_value = ch_resp
    with patch("youtube_publish.httpx.Client", return_value=fake_ctx):
        youtube_publish.exchange_code("code-abc", state)


def test_upload_metadata_filename_and_thumbnail(isolated_store):
    fake_client = MagicMock()
    fake_ctx = MagicMock()
    fake_ctx.__enter__.return_value = fake_client
    _connect_fake_channel(fake_ctx, fake_client)
    fake_client.reset_mock()

    video = isolated_store / "clip.mp4"
    video.write_bytes(b"0" * 1024)

    init_resp = MagicMock(status_code=200, headers={"Location": "https://upload.example/session"})
    thumb_resp = MagicMock(status_code=200)
    put_resp = MagicMock(status_code=200)
    put_resp.json.return_value = {"id": "vid777"}

    fake_client.post.side_effect = [init_resp, thumb_resp]
    fake_client.put.return_value = put_resp

    with patch("youtube_publish.httpx.Client", return_value=fake_ctx):
        res = youtube_publish.upload_video(
            str(video),
            "My Highlight",
            "Great moment",
            tags="shorts, Podcast, shorts,  viral clip ",
            made_for_kids=True,
            public_stats_viewable=False,
            video_filename="custom-short-name",
            thumbnail_bytes=b"\xff\xd8\xff\xe0" + b"1" * 128,
            thumbnail_mime="image/jpeg",
        )

    assert res["success"] is True
    assert res["tags"] == ["shorts", "Podcast", "viral clip"]
    assert res["made_for_kids"] is True
    assert res["public_stats_viewable"] is False
    assert res["video_filename"] == "custom-short-name.mp4"
    assert res["thumbnail_uploaded"] is True
    assert res["thumbnail_warning"] is None

    init_call = fake_client.post.call_args_list[0]
    assert init_call.kwargs["headers"]["Slug"] == "custom-short-name.mp4"
    sent_json = init_call.kwargs["json"]
    assert sent_json["snippet"]["tags"] == ["shorts", "Podcast", "viral clip"]
    assert sent_json["status"]["selfDeclaredMadeForKids"] is True
    assert sent_json["status"]["publicStatsViewable"] is False

    thumb_call = fake_client.post.call_args_list[1]
    assert "thumbnails/set" in thumb_call.args[0]
    assert "videoId=vid777" in thumb_call.args[0]
    assert thumb_call.kwargs["headers"]["Content-Type"] == "image/jpeg"


def test_thumbnail_failure_returns_warning_without_failing_upload(isolated_store):
    fake_client = MagicMock()
    fake_ctx = MagicMock()
    fake_ctx.__enter__.return_value = fake_client
    _connect_fake_channel(fake_ctx, fake_client)
    fake_client.reset_mock()

    video = isolated_store / "clip.mp4"
    video.write_bytes(b"0" * 512)

    init_resp = MagicMock(status_code=200, headers={"Location": "https://upload.example/session"})
    thumb_resp = MagicMock(status_code=403, text="Custom thumbnails not enabled for channel")
    put_resp = MagicMock(status_code=200)
    put_resp.json.return_value = {"id": "vid888"}

    fake_client.post.side_effect = [init_resp, thumb_resp]
    fake_client.put.return_value = put_resp

    with patch("youtube_publish.httpx.Client", return_value=fake_ctx):
        res = youtube_publish.upload_video(
            str(video),
            "Clip Title",
            made_for_kids=False,
            public_stats_viewable=True,
            thumbnail_bytes=b"\x89PNG\r\n\x1a\n" + b"2" * 64,
            thumbnail_mime="image/png",
        )

    assert res["success"] is True
    assert res["video_id"] == "vid888"
    assert res["thumbnail_uploaded"] is False
    assert "403" in res["thumbnail_warning"]
