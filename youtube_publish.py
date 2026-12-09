"""Direct YouTube Data API v3 OAuth2 + resumable private upload helper.

Self-hosted BYOK alternative/companion to Upload-Post. Uses ``httpx`` (already
in requirements) so no extra packages or image rebuilds are required.

Credentials & tokens are stored in ``<OUTPUT_DIR>/.youtube_direct.json`` (a
dot-entry under OUTPUT_DIR, ignored by disk sweeps and git) with optional
``YOUTUBE_CLIENT_ID`` / ``YOUTUBE_CLIENT_SECRET`` environment fallbacks.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional
from urllib.parse import urlencode

import httpx

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
YOUTUBE_CHANNELS_URL = "https://www.googleapis.com/youtube/v3/channels"
YOUTUBE_UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
YOUTUBE_THUMBNAIL_URL = "https://www.googleapis.com/upload/youtube/v3/thumbnails/set"
MAX_THUMBNAIL_BYTES = 2 * 1024 * 1024

SCOPES = (
    "https://www.googleapis.com/auth/youtube.upload "
    "https://www.googleapis.com/auth/youtube.readonly"
)

_LOCK = threading.Lock()
_CHUNK_SIZE = 8 * 1024 * 1024  # 8 MiB (multiple of 256 KiB per YouTube resumable upload spec)
_USER_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _normalize_user_key(user_key: Optional[str]) -> Optional[str]:
    if user_key is None:
        return None
    cleaned = str(user_key).strip()
    if not cleaned:
        return None
    if not _USER_KEY_RE.match(cleaned):
        raise ValueError("Invalid user key")
    return cleaned


def _store_path(user_key: Optional[str] = None) -> str:
    output_dir = os.environ.get("OUTPUT_DIR") or "output"
    key = _normalize_user_key(user_key)
    filename = f".youtube_direct_{key}.json" if key else ".youtube_direct.json"
    return os.path.join(output_dir, filename)


def _read_store(user_key: Optional[str] = None) -> Dict[str, Any]:
    path = _store_path(user_key)
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_store(data: Dict[str, Any], user_key: Optional[str] = None) -> None:
    path = _store_path(user_key)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def _client_creds(store: Optional[Dict[str, Any]] = None) -> tuple[str, str]:
    data = store if store is not None else _read_store()
    cid = (data.get("client_id") or os.environ.get("YOUTUBE_CLIENT_ID") or "").strip()
    csec = (data.get("client_secret") or os.environ.get("YOUTUBE_CLIENT_SECRET") or "").strip()
    return cid, csec


def save_client_config(client_id: str, client_secret: str, user_key: Optional[str] = None) -> Dict[str, Any]:
    cid = (client_id or "").strip()
    csec = (client_secret or "").strip()
    if not cid or not csec:
        raise ValueError("Both Client ID and Client Secret are required")
    with _LOCK:
        data = _read_store(user_key)
        data["client_id"] = cid
        data["client_secret"] = csec
        _write_store(data, user_key)
    return status(user_key=user_key)


def status(user_key: Optional[str] = None) -> Dict[str, Any]:
    with _LOCK:
        data = _read_store(user_key)
    cid, csec = _client_creds(data)
    env_configured = bool(
        (os.environ.get("YOUTUBE_CLIENT_ID") or "").strip()
        and (os.environ.get("YOUTUBE_CLIENT_SECRET") or "").strip()
    )
    tokens = data.get("tokens") if isinstance(data.get("tokens"), dict) else {}
    connected = bool(tokens.get("refresh_token") or tokens.get("access_token"))
    return {
        "configured": bool(cid and csec),
        "env_configured": env_configured,
        "client_id": cid,
        "has_client_secret": bool(csec),
        "connected": connected,
        "channel_id": data.get("channel_id") or "",
        "channel_title": data.get("channel_title") or "",
    }


def start_auth(redirect_uri: str, user_key: Optional[str] = None) -> Dict[str, str]:
    with _LOCK:
        data = _read_store(user_key)
        cid, csec = _client_creds(data)
        if not cid or not csec:
            raise ValueError("Save your Google OAuth Client ID and Client Secret first")
        state = secrets.token_urlsafe(24)
        data["pending_state"] = state
        data["pending_redirect_uri"] = redirect_uri
        data["pending_created"] = time.time()
        _write_store(data, user_key)

    params = {
        "client_id": cid,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": SCOPES,
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
        "state": state,
    }
    return {"auth_url": f"{GOOGLE_AUTH_URL}?{urlencode(params)}", "redirect_uri": redirect_uri}


def exchange_code(
    code: str,
    state: str,
    fallback_redirect_uri: str = "",
    user_key: Optional[str] = None,
) -> Dict[str, Any]:
    with _LOCK:
        data = _read_store(user_key)
        expected = data.get("pending_state") or ""
        created = float(data.get("pending_created") or 0)
        redirect_uri = data.get("pending_redirect_uri") or fallback_redirect_uri
        cid, csec = _client_creds(data)

    if not expected or not secrets.compare_digest(expected, state or ""):
        raise ValueError("Invalid or expired OAuth state")
    if time.time() - created > 900:
        raise ValueError("OAuth login session expired; please try again")
    if not cid or not csec:
        raise ValueError("YouTube OAuth Client ID / Secret missing")

    with httpx.Client(timeout=30.0) as client:
        tok_resp = client.post(
            GOOGLE_TOKEN_URL,
            data={
                "code": code,
                "client_id": cid,
                "client_secret": csec,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
            },
        )
        if tok_resp.status_code != 200:
            raise RuntimeError(f"Token exchange failed ({tok_resp.status_code}): {tok_resp.text}")
        tok = tok_resp.json()

        access_token = tok.get("access_token") or ""
        expires_in = int(tok.get("expires_in") or 3600)
        channel_id, channel_title = _fetch_channel_info(client, access_token)

    with _LOCK:
        data = _read_store(user_key)
        old_refresh = (data.get("tokens") or {}).get("refresh_token") if isinstance(data.get("tokens"), dict) else None
        data["tokens"] = {
            "access_token": access_token,
            "refresh_token": tok.get("refresh_token") or old_refresh or "",
            "expires_at": time.time() + max(60, expires_in - 60),
        }
        data["channel_id"] = channel_id
        data["channel_title"] = channel_title
        data.pop("pending_state", None)
        data.pop("pending_redirect_uri", None)
        data.pop("pending_created", None)
        _write_store(data, user_key)

    return status(user_key=user_key)


def _fetch_channel_info(client: httpx.Client, access_token: str) -> tuple[str, str]:
    try:
        resp = client.get(
            YOUTUBE_CHANNELS_URL,
            params={"part": "snippet", "mine": "true"},
            headers={"Authorization": f"Bearer {access_token}"},
        )
        if resp.status_code == 200:
            items = resp.json().get("items") or []
            if items:
                ch = items[0]
                return str(ch.get("id") or ""), str((ch.get("snippet") or {}).get("title") or "")
    except Exception:
        pass
    return "", ""


def disconnect(user_key: Optional[str] = None) -> Dict[str, Any]:
    with _LOCK:
        data = _read_store(user_key)
        data.pop("tokens", None)
        data.pop("channel_id", None)
        data.pop("channel_title", None)
        _write_store(data, user_key)
    return status(user_key=user_key)


def _valid_access_token(client: httpx.Client, user_key: Optional[str] = None) -> str:
    with _LOCK:
        data = _read_store(user_key)
        cid, csec = _client_creds(data)
        tokens = dict(data.get("tokens") or {})

    access_token = tokens.get("access_token") or ""
    refresh_token = tokens.get("refresh_token") or ""
    expires_at = float(tokens.get("expires_at") or 0)

    if access_token and time.time() < expires_at:
        return access_token

    if not refresh_token or not cid or not csec:
        raise RuntimeError("YouTube channel is not connected or session expired. Reconnect in Settings.")

    resp = client.post(
        GOOGLE_TOKEN_URL,
        data={
            "client_id": cid,
            "client_secret": csec,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        },
    )
    if resp.status_code != 200:
        raise RuntimeError(
            f"YouTube token refresh failed ({resp.status_code}). "
            "If your Google OAuth app is in Testing mode, tokens expire after 7 days — reconnect in Settings."
        )
    tok = resp.json()
    new_token = tok.get("access_token") or ""
    expires_in = int(tok.get("expires_in") or 3600)
    with _LOCK:
        data = _read_store(user_key)
        cur = dict(data.get("tokens") or {})
        cur["access_token"] = new_token
        cur["expires_at"] = time.time() + max(60, expires_in - 60)
        data["tokens"] = cur
        _write_store(data, user_key)
    return new_token


def _format_publish_at(scheduled_date: Optional[str]) -> Optional[str]:
    if not scheduled_date:
        return None
    raw = scheduled_date.strip()
    if not raw:
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _ensure_shorts_tag(description: str) -> str:
    desc = (description or "").strip()
    if "#shorts" not in desc.lower():
        desc = f"{desc}\n\n#Shorts".strip()
    return desc[:5000]


def _clean_tags(tags: Any) -> list[str]:
    if not tags:
        return []
    if isinstance(tags, str):
        raw_list = tags.split(",")
    elif isinstance(tags, (list, tuple)):
        raw_list = [str(t) for t in tags]
    else:
        return []
    cleaned: list[str] = []
    seen: set[str] = set()
    total_len = 0
    for item in raw_list:
        tag = " ".join(str(item).strip().split())
        if not tag:
            continue
        low = tag.lower()
        if low in seen:
            continue
        added_len = len(tag) + (1 if cleaned else 0)
        if total_len + added_len > 500:
            break
        seen.add(low)
        cleaned.append(tag)
        total_len += added_len
    return cleaned


def _clean_upload_filename(video_filename: Optional[str], fallback_path: str) -> str:
    raw = os.path.basename((video_filename or "").strip())
    if not raw:
        raw = os.path.basename(fallback_path) or "clip.mp4"
    # Strip header-unsafe characters / control chars.
    safe = "".join(ch for ch in raw if ch >= " " and ch not in ('"', "\r", "\n", "/", "\\")).strip()
    if not safe:
        safe = "clip.mp4"
    if not safe.lower().endswith((".mp4", ".mov", ".mkv", ".webm")):
        safe += ".mp4"
    return safe[:180]


def _prepare_thumbnail(thumbnail_bytes: bytes, thumbnail_mime: Optional[str]) -> tuple[bytes, str]:
    if len(thumbnail_bytes) > MAX_THUMBNAIL_BYTES:
        raise ValueError("Thumbnail image must be 2 MB or smaller")
    mime = (thumbnail_mime or "").split(";")[0].strip().lower()
    if mime in ("image/jpeg", "image/jpg"):
        return thumbnail_bytes, "image/jpeg"
    if mime == "image/png":
        return thumbnail_bytes, "image/png"
    # Convert webp or other image formats to JPEG via Pillow if available.
    import io
    from PIL import Image
    img = Image.open(io.BytesIO(thumbnail_bytes)).convert("RGB")
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=92)
    out = buf.getvalue()
    if len(out) > MAX_THUMBNAIL_BYTES:
        raise ValueError("Converted thumbnail exceeds YouTube's 2 MB limit")
    return out, "image/jpeg"


def upload_video(
    file_path: str,
    title: str,
    description: str = "",
    scheduled_date: Optional[str] = None,
    tags: Any = None,
    made_for_kids: bool = False,
    public_stats_viewable: bool = True,
    video_filename: Optional[str] = None,
    thumbnail_bytes: Optional[bytes] = None,
    thumbnail_mime: Optional[str] = None,
    user_key: Optional[str] = None,
) -> Dict[str, Any]:
    """Upload a clip directly to YouTube as ``private`` via resumable upload."""
    if not os.path.exists(file_path):
        raise FileNotFoundError("Clip video file not found")

    file_size = os.path.getsize(file_path)
    clean_title = (title or "Viral Short").strip()[:100]
    clean_desc = _ensure_shorts_tag(description)
    clean_tags = _clean_tags(tags)
    clean_filename = _clean_upload_filename(video_filename, file_path)
    publish_at = _format_publish_at(scheduled_date)

    prepared_thumb: Optional[tuple[bytes, str]] = None
    if thumbnail_bytes:
        prepared_thumb = _prepare_thumbnail(thumbnail_bytes, thumbnail_mime)

    status_obj: Dict[str, Any] = {
        "privacyStatus": "private",
        "selfDeclaredMadeForKids": bool(made_for_kids),
        "publicStatsViewable": bool(public_stats_viewable),
    }
    if publish_at:
        status_obj["publishAt"] = publish_at

    snippet_obj: Dict[str, Any] = {
        "title": clean_title,
        "description": clean_desc,
        "categoryId": "22",
    }
    if clean_tags:
        snippet_obj["tags"] = clean_tags

    metadata = {
        "snippet": snippet_obj,
        "status": status_obj,
    }

    with httpx.Client(timeout=httpx.Timeout(120.0, connect=30.0)) as client:
        access_token = _valid_access_token(client, user_key=user_key)
        init_headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Length": str(file_size),
            "X-Upload-Content-Type": "video/mp4",
            "Slug": clean_filename,
        }
        init_resp = client.post(
            f"{YOUTUBE_UPLOAD_URL}?uploadType=resumable&part=snippet,status",
            headers=init_headers,
            json=metadata,
        )
        # Unverified apps can reject publishAt in some states; retry as plain private draft.
        if init_resp.status_code == 400 and publish_at and "publishAt" in init_resp.text:
            metadata["status"].pop("publishAt", None)
            publish_at = None
            init_resp = client.post(
                f"{YOUTUBE_UPLOAD_URL}?uploadType=resumable&part=snippet,status",
                headers=init_headers,
                json=metadata,
            )
        if init_resp.status_code not in (200, 201):
            raise RuntimeError(f"YouTube upload init failed ({init_resp.status_code}): {init_resp.text}")

        upload_url = init_resp.headers.get("Location")
        if not upload_url:
            raise RuntimeError("YouTube did not return a resumable upload Location header")

        offset = 0
        final_resp = None
        with open(file_path, "rb") as fh:
            while offset < file_size:
                chunk = fh.read(_CHUNK_SIZE)
                if not chunk:
                    break
                end = offset + len(chunk) - 1
                put_resp = client.put(
                    upload_url,
                    headers={
                        "Content-Length": str(len(chunk)),
                        "Content-Range": f"bytes {offset}-{end}/{file_size}",
                        "Content-Type": "video/mp4",
                    },
                    content=chunk,
                )
                if put_resp.status_code in (200, 201):
                    final_resp = put_resp
                    break
                if put_resp.status_code == 308:
                    offset = end + 1
                    continue
                raise RuntimeError(f"YouTube upload chunk failed ({put_resp.status_code}): {put_resp.text}")

        if final_resp is None:
            raise RuntimeError("YouTube upload finished without a final response")
        video_data = final_resp.json()

        video_id = str(video_data.get("id") or "")
        thumbnail_uploaded = False
        thumbnail_warning: Optional[str] = None
        if prepared_thumb and video_id:
            thumb_data, thumb_mime = prepared_thumb
            try:
                thumb_resp = client.post(
                    f"{YOUTUBE_THUMBNAIL_URL}?videoId={video_id}&uploadType=media",
                    headers={
                        "Authorization": f"Bearer {access_token}",
                        "Content-Type": thumb_mime,
                    },
                    content=thumb_data,
                )
                if thumb_resp.status_code in (200, 201):
                    thumbnail_uploaded = True
                else:
                    thumbnail_warning = f"Thumbnail upload failed ({thumb_resp.status_code}): {thumb_resp.text[:200]}"
            except Exception as exc:
                thumbnail_warning = f"Thumbnail upload error: {exc}"

    return {
        "success": True,
        "video_id": video_id,
        "privacy_status": "private",
        "made_for_kids": bool(made_for_kids),
        "public_stats_viewable": bool(public_stats_viewable),
        "tags": clean_tags,
        "video_filename": clean_filename,
        "thumbnail_uploaded": thumbnail_uploaded,
        "thumbnail_warning": thumbnail_warning,
        "scheduled_for": publish_at,
        "url": f"https://youtube.com/shorts/{video_id}" if video_id else "",
        "studio_url": f"https://studio.youtube.com/video/{video_id}/edit" if video_id else "",
    }
