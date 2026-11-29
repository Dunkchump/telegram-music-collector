import pytest
import httplib2
from googleapiclient.errors import HttpError

from tmc.db import Database
from tmc.youtube_sync import (
    YouTubeSyncError,
    connect_youtube,
    plan_youtube_sync,
    sync_youtube_playlists,
)


class FakeRequest:
    def __init__(self, callback):
        self.callback = callback

    def execute(self):
        return self.callback()


class FakePlaylists:
    def __init__(self, service):
        self.service = service

    def list(self, **kwargs):
        return FakeRequest(lambda: {"items": list(self.service.remote_playlists.values())})

    def insert(self, *, part, body):
        def create():
            playlist_id = f"remote-{len(self.service.remote_playlists) + 1}"
            playlist = {
                "id": playlist_id,
                "snippet": body["snippet"],
                "status": body["status"],
            }
            self.service.remote_playlists[playlist_id] = playlist
            self.service.items[playlist_id] = set()
            return playlist

        return FakeRequest(create)


class FakePlaylistItems:
    def __init__(self, service):
        self.service = service

    def list(self, *, playlistId, **kwargs):
        self.service.playlist_item_list_calls += 1
        return FakeRequest(
            lambda: {
                "items": [
                    {"contentDetails": {"videoId": video_id}}
                    for video_id in sorted(self.service.items.get(playlistId, set()))
                ]
            }
        )

    def insert(self, *, part, body):
        def insert():
            snippet = body["snippet"]
            video_id = snippet["resourceId"]["videoId"]
            if video_id in self.service.conflict_video_ids:
                if video_id in self.service.conflict_items_appear:
                    self.service.items[snippet["playlistId"]].add(video_id)
                raise HttpError(
                    httplib2.Response({"status": "409", "reason": "Conflict"}),
                    b'{"error":{"errors":[{"reason":"duplicate"}]}}',
                )
            self.service.items[snippet["playlistId"]].add(
                video_id
            )
            return {"id": "playlist-item"}

        return FakeRequest(insert)


class FakeYouTubeService:
    def __init__(self):
        self.remote_playlists = {}
        self.items = {}
        self.playlist_item_list_calls = 0
        self.conflict_video_ids = set()
        self.conflict_items_appear = set()

    def playlists(self):
        return FakePlaylists(self)

    def playlistItems(self):
        return FakePlaylistItems(self)


def _database_with_youtube_track():
    db = Database(":memory:")
    playlist_id = db.conn.execute(
        "INSERT INTO playlists(name,platform) VALUES(?, 'local')",
        ("Рекомендации друга",),
    ).lastrowid
    media_id = db.conn.execute(
        """INSERT INTO media(canonical_key,content_type,metadata_status,confidence)
        VALUES(?, 'music_track', 'resolved', .95)""",
        ("youtube:abcdefghijk",),
    ).lastrowid
    db.conn.execute(
        "INSERT INTO playlist_items(playlist_id,media_id,position) VALUES(?,?,1)",
        (playlist_id, media_id),
    )
    db.conn.commit()
    return db


def test_preview_does_not_create_remote_playlist():
    db = _database_with_youtube_track()
    service = FakeYouTubeService()

    plan = plan_youtube_sync(db, service)

    assert len(plan) == 1
    assert plan[0].video_count == 1
    assert plan[0].to_add == 1
    assert plan[0].will_create
    assert plan[0].items_to_add == (
        ("abcdefghijk", "General", "(название не получено)", ""),
    )
    assert service.remote_playlists == {}


def test_sync_plan_uses_one_master_playlist_and_groups_tracks_by_genre():
    db = _database_with_youtube_track()
    master_id = db.conn.execute(
        "SELECT id FROM playlists WHERE name='Рекомендации друга'"
    ).fetchone()[0]
    rock_id = db.conn.execute(
        "INSERT INTO playlists(name,platform) VALUES('Rock', 'local')"
    ).lastrowid
    db.conn.execute(
        "UPDATE media SET genre='Rock',title='Rock track' WHERE canonical_key='youtube:abcdefghijk'"
    )
    media_id = db.conn.execute(
        """INSERT INTO media(canonical_key,title,content_type,genre,metadata_status,confidence)
        VALUES('youtube:zzzzzzzzzzz','Ambient track','music_video','Ambient','resolved',.95)"""
    ).lastrowid
    db.conn.execute(
        "INSERT INTO playlist_items(playlist_id,media_id,position) VALUES(?,?,2)",
        (master_id, media_id),
    )
    db.conn.execute(
        "INSERT INTO playlist_items(playlist_id,media_id,position) VALUES(?,?,1)",
        (rock_id, db.conn.execute(
            "SELECT id FROM media WHERE canonical_key='youtube:abcdefghijk'"
        ).fetchone()[0]),
    )
    db.conn.commit()

    plan = plan_youtube_sync(db, FakeYouTubeService())

    assert len(plan) == 1
    assert plan[0].name == "Рекомендации друга"
    assert plan[0].video_ids == ("zzzzzzzzzzz", "abcdefghijk")
    assert plan[0].items_to_add == (
        ("zzzzzzzzzzz", "Ambient", "Ambient track", ""),
        ("abcdefghijk", "Rock", "Rock track", ""),
    )


def test_sync_creates_private_playlist_and_is_idempotent():
    db = _database_with_youtube_track()
    service = FakeYouTubeService()

    first = sync_youtube_playlists(db, service)
    assert service.playlist_item_list_calls == 0
    second = sync_youtube_playlists(db, service)

    assert first["playlists_created"] == 1
    assert first["items_added"] == 1
    assert second["playlists_created"] == 0
    assert second["items_added"] == 0
    assert second["items_already_present"] == 1
    assert len(service.remote_playlists) == 1
    assert service.remote_playlists["remote-1"]["status"]["privacyStatus"] == "private"
    assert service.items["remote-1"] == {"abcdefghijk"}
    assert db.conn.execute("SELECT COUNT(*) FROM sync_jobs WHERE status='completed'").fetchone()[0] == 2
    assert service.playlist_item_list_calls == 2


def test_sync_treats_concurrent_409_duplicate_as_already_present():
    db = _database_with_youtube_track()
    service = FakeYouTubeService()
    service.conflict_video_ids.add("abcdefghijk")
    service.conflict_items_appear.add("abcdefghijk")

    result = sync_youtube_playlists(db, service)

    assert result["items_added"] == 0
    assert result["items_already_present"] == 1
    assert result["items_failed"] == 0
    assert service.items["remote-1"] == {"abcdefghijk"}


def test_sync_continues_after_unresolved_409_for_one_video():
    db = _database_with_youtube_track()
    playlist_id = db.conn.execute(
        "SELECT id FROM playlists WHERE name='Рекомендации друга'"
    ).fetchone()[0]
    media_id = db.conn.execute(
        """INSERT INTO media(canonical_key,content_type,metadata_status,confidence)
        VALUES('youtube:zzzzzzzzzzz','music_video','resolved',.95)"""
    ).lastrowid
    db.conn.execute(
        "INSERT INTO playlist_items(playlist_id,media_id,position) VALUES(?,?,2)",
        (playlist_id, media_id),
    )
    db.conn.commit()
    service = FakeYouTubeService()
    service.conflict_video_ids.add("abcdefghijk")

    result = sync_youtube_playlists(db, service)

    assert result["items_added"] == 1
    assert result["items_failed"] == 1
    assert result["errors"] == [
        "One video could not be added to 'Рекомендации друга' (HTTP 409, duplicate)."
    ]
    assert service.items["remote-1"] == {"zzzzzzzzzzz"}


def test_sync_skips_non_youtube_media():
    db = Database(":memory:")
    playlist_id = db.conn.execute(
        "INSERT INTO playlists(name,platform) VALUES(?, 'local')",
        ("Рекомендации друга",),
    ).lastrowid
    media_id = db.conn.execute(
        """INSERT INTO media(canonical_key,content_type,metadata_status,confidence)
        VALUES(?, 'music_track', 'resolved', .95)""",
        ("soundcloud:artist/track",),
    ).lastrowid
    db.conn.execute(
        "INSERT INTO playlist_items(playlist_id,media_id,position) VALUES(?,?,1)",
        (playlist_id, media_id),
    )
    db.conn.commit()
    service = FakeYouTubeService()

    result = sync_youtube_playlists(db, service)

    assert result["playlists_created"] == 0
    assert result["items_added"] == 0
    assert result["items_skipped"] == 1
    assert service.remote_playlists == {}


def test_sync_recovers_remote_playlist_after_interrupted_mapping():
    db = _database_with_youtube_track()
    playlist_id = db.conn.execute(
        "SELECT id FROM playlists WHERE name='Рекомендации друга'"
    ).fetchone()[0]
    sync_key = "previously-created-key"
    db.conn.execute(
        """INSERT INTO playlist_sync_targets(playlist_id,platform,sync_key)
        VALUES(?,'youtube',?)""",
        (playlist_id, sync_key),
    )
    db.conn.commit()
    service = FakeYouTubeService()
    service.remote_playlists["remote-existing"] = {
        "id": "remote-existing",
        "snippet": {"description": f"TMC_SYNC_KEY={sync_key}"},
        "status": {"privacyStatus": "private"},
    }
    service.items["remote-existing"] = {"zzzzzzzzzzz"}

    plan = plan_youtube_sync(db, service)
    result = sync_youtube_playlists(db, service)

    assert plan[0].remote_id == "remote-existing"
    assert result["playlists_created"] == 0
    assert result["items_added"] == 1
    assert service.items["remote-existing"] == {"abcdefghijk", "zzzzzzzzzzz"}


def test_connect_requires_a_local_oauth_client_file(tmp_path):
    with pytest.raises(YouTubeSyncError, match="OAuth client file was not found"):
        connect_youtube(tmp_path / "missing-client.json")
