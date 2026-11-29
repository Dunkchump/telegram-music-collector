"""Official YouTube playlist sync using OAuth and local idempotency state."""
from __future__ import annotations

import json
import os
import re
import sqlite3
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from oauthlib.oauth2.rfc6749.errors import OAuth2Error

from .intelligence import AUTO_ADD_CONFIDENCE

YOUTUBE_SCOPE = "https://www.googleapis.com/auth/youtube"
KEYRING_SERVICE = "TelegramMusicCollector"
KEYRING_ACCOUNT = "youtube-oauth"
SYNC_MARKER_PREFIX = "TMC_SYNC_KEY="
VIDEO_ID_RE = re.compile(r"[A-Za-z0-9_-]{11}")


class YouTubeSyncError(RuntimeError):
    """A safe, user-facing YouTube synchronization error."""


@dataclass(frozen=True)
class YouTubePlaylistPlan:
    local_playlist_id: int
    name: str
    remote_id: str | None
    video_ids: tuple[str, ...] = field(repr=False)
    already_present: int = 0
    to_add: int = 0
    skipped_local_items: int = 0
    items_to_add: tuple[tuple[str, str, str, str], ...] = field(default=(), repr=False)

    @property
    def video_count(self) -> int:
        return len(self.video_ids)

    @property
    def will_create(self) -> bool:
        return self.video_count > 0 and self.remote_id is None


def _keyring():
    import keyring
    from keyring.errors import KeyringError

    try:
        backend = keyring.get_keyring()
    except KeyringError as exc:
        raise YouTubeSyncError("Windows secure credential storage is unavailable.") from exc
    if getattr(backend, "priority", 0) <= 0:
        raise YouTubeSyncError("No secure credential store is available on this computer.")
    return keyring


def has_youtube_credentials() -> bool:
    keyring = _keyring()
    try:
        return keyring.get_password(KEYRING_SERVICE, KEYRING_ACCOUNT) is not None
    except keyring.errors.KeyringError as exc:
        raise YouTubeSyncError("Could not read the saved Google authorization.") from exc


def _save_credentials(credentials: Credentials) -> None:
    keyring = _keyring()
    try:
        keyring.set_password(
            KEYRING_SERVICE,
            KEYRING_ACCOUNT,
            credentials.to_json(),
        )
    except keyring.errors.KeyringError as exc:
        raise YouTubeSyncError("Could not securely save the Google authorization.") from exc


def _load_credentials() -> Credentials:
    keyring = _keyring()
    try:
        stored = keyring.get_password(KEYRING_SERVICE, KEYRING_ACCOUNT)
    except keyring.errors.KeyringError as exc:
        raise YouTubeSyncError("Could not read the saved Google authorization.") from exc
    if not stored:
        raise YouTubeSyncError("Connect a Google account before synchronizing.")

    try:
        credentials = Credentials.from_authorized_user_info(
            json.loads(stored),
            scopes=[YOUTUBE_SCOPE],
        )
    except (ValueError, TypeError, KeyError) as exc:
        raise YouTubeSyncError("Saved Google authorization is invalid; reconnect the account.") from exc

    if credentials.expired:
        if not credentials.refresh_token:
            raise YouTubeSyncError("Google authorization expired; reconnect the account.")
        try:
            credentials.refresh(Request())
        except GoogleAuthError as exc:
            raise YouTubeSyncError("Google authorization expired or was revoked; reconnect the account.") from exc
        _save_credentials(credentials)
    if not credentials.valid:
        raise YouTubeSyncError("Google authorization is not valid; reconnect the account.")
    return credentials


def connect_youtube(client_secrets_path: str | Path | None = None) -> None:
    path = Path(
        client_secrets_path
        or os.getenv("TMC_YOUTUBE_CLIENT_SECRETS", "client_secret.json")
    )
    if not path.is_file():
        raise YouTubeSyncError(
            f"OAuth client file was not found: {path}. Create a Desktop OAuth client and place it there."
        )
    try:
        flow = InstalledAppFlow.from_client_secrets_file(str(path), [YOUTUBE_SCOPE])
        credentials = flow.run_local_server(
            port=0,
            open_browser=True,
            access_type="offline",
            prompt="consent",
        )
    except (OSError, ValueError, OAuth2Error, GoogleAuthError, requests.RequestException) as exc:
        raise YouTubeSyncError("Google OAuth could not be completed. Check the OAuth client configuration.") from exc
    _save_credentials(credentials)


def disconnect_youtube() -> None:
    keyring = _keyring()
    try:
        if keyring.get_password(KEYRING_SERVICE, KEYRING_ACCOUNT) is not None:
            keyring.delete_password(KEYRING_SERVICE, KEYRING_ACCOUNT)
    except keyring.errors.KeyringError as exc:
        raise YouTubeSyncError("Could not remove the saved Google authorization.") from exc


def get_youtube_service() -> Any:
    try:
        credentials = _load_credentials()
        return build("youtube", "v3", credentials=credentials, cache_discovery=False)
    except (GoogleAuthError, HttpError, OSError, requests.RequestException) as exc:
        raise YouTubeSyncError("Could not connect to the YouTube Data API.") from exc


def _local_playlist_groups(db) -> list[dict[str, Any]]:
    rows = db.conn.execute(
        """SELECT p.id,p.name,pi.media_id,m.canonical_key,m.content_type,m.confidence,
        m.title,m.creator,m.genre
        FROM playlists p
        JOIN playlist_items pi ON pi.playlist_id=p.id
        JOIN media m ON m.id=pi.media_id
        WHERE p.platform='local' AND p.name='Рекомендации друга'
        ORDER BY COALESCE(NULLIF(m.genre,''),'General') COLLATE NOCASE,
        pi.position,pi.media_id"""
    ).fetchall()
    groups: dict[int, dict[str, Any]] = {}
    for playlist_id, name, _, _, _, _, _, _, _ in rows:
        groups.setdefault(
            playlist_id,
            {
                "playlist_id": playlist_id,
                "name": name,
                "video_ids": [],
                "video_items": [],
                "seen": set(),
                "skipped": 0,
            },
        )
    for playlist_id, _, _, canonical_key, content_type, confidence, title, creator, genre in rows:
        group = groups[playlist_id]
        video_id = None
        if (
            content_type in {"music_track", "music_video"}
            and confidence >= AUTO_ADD_CONFIDENCE
            and canonical_key
            and canonical_key.startswith("youtube:")
        ):
            candidate = canonical_key.split(":", 1)[1]
            if VIDEO_ID_RE.fullmatch(candidate):
                video_id = candidate
        if video_id:
            if video_id not in group["seen"]:
                group["video_ids"].append(video_id)
                group["video_items"].append(
                    {
                        "video_id": video_id,
                        "genre": genre or "General",
                        "title": title or "(название не получено)",
                        "creator": creator or "",
                    }
                )
                group["seen"].add(video_id)
        else:
            group["skipped"] += 1
    return list(groups.values())


def _ensure_sync_target(db, playlist_id: int) -> tuple[str, str | None]:
    row = db.conn.execute(
        """SELECT sync_key,remote_id FROM playlist_sync_targets
        WHERE playlist_id=? AND platform='youtube'""",
        (playlist_id,),
    ).fetchone()
    if row:
        return row[0], row[1]
    sync_key = uuid.uuid4().hex
    db.conn.execute(
        """INSERT INTO playlist_sync_targets(playlist_id,platform,sync_key)
        VALUES(?,'youtube',?)""",
        (playlist_id, sync_key),
    )
    db.conn.commit()
    return sync_key, None


def _save_target(
    db,
    playlist_id: int,
    *,
    remote_id: str | None = None,
    sync_status: str,
    last_error: str | None = None,
    last_synced_at: str | None = None,
) -> None:
    db.conn.execute(
        """UPDATE playlist_sync_targets
        SET remote_id=COALESCE(?,remote_id),sync_status=?,last_error=?,last_synced_at=?
        WHERE playlist_id=? AND platform='youtube'""",
        (remote_id, sync_status, last_error, last_synced_at, playlist_id),
    )
    db.conn.commit()


def _remote_playlists_by_sync_key(service: Any, keys: set[str]) -> dict[str, str]:
    if not keys:
        return {}
    found: dict[str, str] = {}
    page_token = None
    while True:
        request = service.playlists().list(
            part="id,snippet",
            mine=True,
            maxResults=50,
            **({"pageToken": page_token} if page_token else {}),
        )
        response = request.execute()
        for playlist in response.get("items", []):
            description = playlist.get("snippet", {}).get("description", "")
            for key in keys:
                if f"{SYNC_MARKER_PREFIX}{key}" in description:
                    found[key] = playlist["id"]
        if len(found) == len(keys):
            break
        page_token = response.get("nextPageToken")
        if not page_token:
            break
    return found


def _remote_video_ids(service: Any, playlist_id: str) -> set[str]:
    video_ids: set[str] = set()
    page_token = None
    while True:
        response = service.playlistItems().list(
            part="contentDetails",
            playlistId=playlist_id,
            maxResults=50,
            **({"pageToken": page_token} if page_token else {}),
        ).execute()
        for item in response.get("items", []):
            video_id = item.get("contentDetails", {}).get("videoId")
            if video_id:
                video_ids.add(video_id)
        page_token = response.get("nextPageToken")
        if not page_token:
            return video_ids


def _build_youtube_sync_plan(db, service: Any) -> list[YouTubePlaylistPlan]:
    groups = _local_playlist_groups(db)
    targets = {}
    missing_keys: set[str] = set()
    for group in groups:
        sync_key, remote_id = _ensure_sync_target(db, group["playlist_id"])
        targets[group["playlist_id"]] = (sync_key, remote_id)
        if remote_id is None and group["video_ids"]:
            missing_keys.add(sync_key)

    discovered = _remote_playlists_by_sync_key(service, missing_keys)
    for group in groups:
        sync_key, remote_id = targets[group["playlist_id"]]
        if remote_id is None and sync_key in discovered:
            remote_id = discovered[sync_key]
            _save_target(db, group["playlist_id"], remote_id=remote_id, sync_status="synced")
            targets[group["playlist_id"]] = (sync_key, remote_id)

    plans = []
    for group in groups:
        _, remote_id = targets[group["playlist_id"]]
        existing_ids = _remote_video_ids(service, remote_id) if remote_id and group["video_ids"] else set()
        video_ids = tuple(group["video_ids"])
        plans.append(
            YouTubePlaylistPlan(
                local_playlist_id=group["playlist_id"],
                name=group["name"],
                remote_id=remote_id,
                video_ids=video_ids,
                already_present=len(set(video_ids) & existing_ids),
                to_add=len(set(video_ids) - existing_ids),
                skipped_local_items=group["skipped"],
                items_to_add=tuple(
                    (item["video_id"], item["genre"], item["title"], item["creator"])
                    for item in group["video_items"]
                    if item["video_id"] not in existing_ids
                ),
            )
        )
    return plans


def plan_youtube_sync(db, service: Any) -> list[YouTubePlaylistPlan]:
    try:
        return _build_youtube_sync_plan(db, service)
    except HttpError as exc:
        raise YouTubeSyncError(_http_error_message(exc)) from exc
    except (GoogleAuthError, OSError, requests.RequestException) as exc:
        raise YouTubeSyncError("Could not read the YouTube account or playlists.") from exc


def _create_remote_playlist(service: Any, name: str, sync_key: str) -> str:
    marker = f"{SYNC_MARKER_PREFIX}{sync_key}"
    response = service.playlists().insert(
        part="snippet,status",
        body={
            "snippet": {
                "title": name,
                "description": f"Private playlist managed by Telegram Music Collector.\n{marker}",
            },
            "status": {"privacyStatus": "private"},
        },
    ).execute()
    remote_id = response.get("id")
    if not remote_id:
        raise YouTubeSyncError("YouTube created a playlist but returned no playlist ID.")
    return remote_id


def _http_status(exc: HttpError) -> int | None:
    return getattr(exc.resp, "status", None)


def _http_error_reason(exc: HttpError) -> str | None:
    try:
        content = exc.content.decode("utf-8")
        payload = json.loads(content)
    except (AttributeError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    errors = payload.get("error", {}).get("errors", [])
    if not errors:
        return None
    reason = errors[0].get("reason")
    return reason if isinstance(reason, str) and re.fullmatch(r"[A-Za-z0-9_]+", reason) else None


def _http_error_message(exc: HttpError) -> str:
    status = _http_status(exc)
    reason = _http_error_reason(exc)
    suffix = f"; {reason}" if reason else ""
    return f"YouTube API request failed (HTTP {status}{suffix})."


def _finish_job(db, job_id: int, status: str, details: dict[str, Any]) -> None:
    db.conn.execute(
        """UPDATE sync_jobs SET status=?,details=?,completed_at=CURRENT_TIMESTAMP
        WHERE id=?""",
        (status, json.dumps(details, ensure_ascii=False), job_id),
    )
    db.conn.commit()


def sync_youtube_playlists(db, service: Any) -> dict[str, Any]:
    cursor = db.conn.execute(
        "INSERT INTO sync_jobs(platform,action,status) VALUES('youtube','sync','running')"
    )
    job_id = cursor.lastrowid
    db.conn.commit()
    summary: dict[str, Any] = {
        "job_id": job_id,
        "playlists_created": 0,
        "items_added": 0,
        "items_already_present": 0,
        "items_skipped": 0,
        "items_failed": 0,
        "errors": [],
    }

    try:
        plans = plan_youtube_sync(db, service)
        for plan in plans:
            summary["items_skipped"] += plan.skipped_local_items
            if not plan.video_ids:
                continue
            sync_key, remote_id = _ensure_sync_target(db, plan.local_playlist_id)
            created = remote_id is None
            if created:
                remote_id = _create_remote_playlist(service, plan.name, sync_key)
                _save_target(
                    db,
                    plan.local_playlist_id,
                    remote_id=remote_id,
                    sync_status="syncing",
                )
                summary["playlists_created"] += 1

            present_ids = set() if created else _remote_video_ids(service, remote_id)
            summary["items_already_present"] += len(set(plan.video_ids) & present_ids)
            failed = 0
            for video_id in plan.video_ids:
                if video_id in present_ids:
                    continue
                try:
                    service.playlistItems().insert(
                        part="snippet",
                        body={
                            "snippet": {
                                "playlistId": remote_id,
                                "resourceId": {
                                    "kind": "youtube#video",
                                    "videoId": video_id,
                                },
                            }
                        },
                    ).execute()
                    present_ids.add(video_id)
                    summary["items_added"] += 1
                except HttpError as exc:
                    status_code = _http_status(exc)
                    if status_code == 409:
                        if video_id in _remote_video_ids(service, remote_id):
                            present_ids.add(video_id)
                            summary["items_already_present"] += 1
                            continue
                    if status_code in {400, 404, 409}:
                        failed += 1
                        summary["items_failed"] += 1
                        reason = _http_error_reason(exc)
                        reason_text = f", {reason}" if reason else ""
                        summary["errors"].append(
                            f"One video could not be added to '{plan.name}' "
                            f"(HTTP {status_code}{reason_text})."
                        )
                        continue
                    raise
            _save_target(
                db,
                plan.local_playlist_id,
                remote_id=remote_id,
                sync_status="partial" if failed else "synced",
                last_error=f"{failed} item(s) failed" if failed else None,
                last_synced_at=datetime.now(timezone.utc).isoformat(),
            )

        status = "partial" if summary["items_failed"] else "completed"
        _finish_job(db, job_id, status, summary)
        return summary
    except HttpError as exc:
        details = {"error": _http_error_message(exc)}
        _finish_job(db, job_id, "failed", details)
        raise YouTubeSyncError(details["error"]) from exc
    except (GoogleAuthError, OSError, requests.RequestException) as exc:
        details = {"error": "Could not connect to the YouTube Data API."}
        _finish_job(db, job_id, "failed", details)
        raise YouTubeSyncError(details["error"]) from exc
    except (sqlite3.Error, YouTubeSyncError) as exc:
        details = {"error": str(exc)}
        _finish_job(db, job_id, "failed", details)
        if isinstance(exc, YouTubeSyncError):
            raise
        raise YouTubeSyncError("Could not save the YouTube synchronization state locally.") from exc
