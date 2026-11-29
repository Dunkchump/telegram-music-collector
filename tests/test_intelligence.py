from tmc.db import Database
from tmc.models import ExtractedLink, ResolvedMedia
from tmc.intelligence import (
    analyze_links,
    youtube_manual_approval_candidates,
    youtube_manual_review_candidates,
    youtube_recheck_candidates,
)


def test_unknown_genre_music_goes_to_general(monkeypatch, tmp_path):
    db = Database(str(tmp_path / "db.sqlite"))
    item = ExtractedLink("https://music.youtube.com/watch?v=abc", "youtube_music", "music_candidate", "1", "2026-01-01", "Friend")
    monkeypatch.setattr("tmc.intelligence.resolve", lambda *args: ResolvedMedia(
        item.url, item.platform, "music_track", title="Song", creator="Artist",
        confidence=.96, reason="YT Music", canonical_key="youtube:abc", metadata_status="resolved"))
    rows = analyze_links([item], db, only_new=False)
    assert rows[0]["genre"] == "General"
    assert rows[0]["decision"] == "В общий плейлист"
    assert db.stats()["music"] == 1


def test_non_music_is_not_playlistable(monkeypatch, tmp_path):
    db = Database(str(tmp_path / "db.sqlite"))
    item = ExtractedLink("https://youtu.be/abc", "youtube", "video_candidate")
    monkeypatch.setattr("tmc.intelligence.resolve", lambda *args: ResolvedMedia(
        item.url, item.platform, "video", confidence=.98, reason="Not music", metadata_status="resolved"))
    rows = analyze_links([item], db, only_new=False)
    assert rows[0]["decision"] == "Не добавлять автоматически"
    assert db.stats()["music"] == 0


def test_same_youtube_and_youtube_music_video_deduplicates_media(monkeypatch, tmp_path):
    db = Database(str(tmp_path / "db.sqlite"))
    a = ExtractedLink("https://youtu.be/abc", "youtube", "video_candidate")
    b = ExtractedLink("https://music.youtube.com/watch?v=abc", "youtube_music", "music_candidate")
    monkeypatch.setattr("tmc.intelligence.resolve", lambda item_url, platform, hint: ResolvedMedia(
        item_url, platform, "music_track", title="Song", creator="Artist", confidence=.96,
        reason="Music", canonical_key="youtube:abc", metadata_status="resolved"))
    analyze_links([a,b], db, only_new=False)
    assert db.conn.execute("SELECT COUNT(*) FROM media").fetchone()[0] == 1


def test_known_genre_goes_to_general_and_genre_playlists(monkeypatch, tmp_path):
    db = Database(str(tmp_path / "db.sqlite"))
    item = ExtractedLink("https://music.youtube.com/watch?v=rock", "youtube_music", "music_candidate")
    monkeypatch.setattr("tmc.intelligence.resolve", lambda *args: ResolvedMedia(
        item.url, item.platform, "music_track", title="Track", creator="Band", genre="Rock",
        confidence=.96, reason="YT Music", canonical_key="youtube:rock", metadata_status="resolved"))
    analyze_links([item], db, only_new=False)
    playlists = db.conn.execute("SELECT name FROM playlists ORDER BY name").fetchall()
    assert [x[0] for x in playlists] == ["Rock", "Рекомендации друга"]
    assert db.conn.execute("SELECT COUNT(*) FROM playlist_items").fetchone()[0] == 2


def test_low_confidence_music_candidate_is_not_added(monkeypatch, tmp_path):
    db = Database(str(tmp_path / "db.sqlite"))
    item = ExtractedLink("https://youtu.be/uncertain", "youtube", "video_candidate")
    monkeypatch.setattr("tmc.intelligence.resolve", lambda *args: ResolvedMedia(
        item.url, item.platform, "music_video", title="Maybe a song", creator="Channel",
        genre="Rock", confidence=.78, reason="Title heuristic", canonical_key="youtube:uncertain", metadata_status="resolved"))
    rows = analyze_links([item], db, only_new=False)
    assert rows[0]["decision"] == "Требует подтверждения"
    assert db.conn.execute("SELECT COUNT(*) FROM playlist_items").fetchone()[0] == 0


def test_reclassification_removes_ineligible_media_from_playlists(tmp_path):
    db = Database(str(tmp_path / "db.sqlite"))
    item = ExtractedLink("https://youtu.be/reclassified", "youtube", "video_candidate")
    music = ResolvedMedia(
        item.url, item.platform, "music_video", title="Track", genre="Rock",
        confidence=.96, canonical_key="youtube:reclassified", metadata_status="resolved",
    )
    db.save_analysis(item, music)
    assert db.conn.execute("SELECT COUNT(*) FROM playlist_items").fetchone()[0] == 2

    video = ResolvedMedia(
        item.url, item.platform, "video", title="Track",
        confidence=.99, canonical_key="youtube:reclassified", metadata_status="resolved",
    )
    db.save_analysis(item, video)

    assert db.conn.execute("SELECT COUNT(*) FROM playlist_items").fetchone()[0] == 0
    assert db.conn.execute("SELECT genre FROM media").fetchone()[0] is None


def test_reclassification_moves_media_to_new_genre_playlist(tmp_path):
    db = Database(str(tmp_path / "db.sqlite"))
    item = ExtractedLink("https://youtu.be/genre-change", "youtube", "video_candidate")
    db.save_analysis(item, ResolvedMedia(
        item.url, item.platform, "music_track", genre="Rock", confidence=.9,
        canonical_key="youtube:genre-change", metadata_status="resolved",
    ))
    db.save_analysis(item, ResolvedMedia(
        item.url, item.platform, "music_track", genre="Jazz", confidence=.95,
        canonical_key="youtube:genre-change", metadata_status="resolved",
    ))

    memberships = db.conn.execute(
        """SELECT p.name FROM playlist_items pi
        JOIN playlists p ON p.id=pi.playlist_id ORDER BY p.name"""
    ).fetchall()
    assert [row[0] for row in memberships] == ["Jazz", "Рекомендации друга"]


def test_youtube_recheck_candidates_include_review_and_low_confidence_only(tmp_path):
    db = Database(str(tmp_path / "db.sqlite"))
    review = ExtractedLink("https://youtu.be/review", "youtube", "video_candidate")
    tentative = ExtractedLink("https://youtu.be/tentative", "youtube", "video_candidate")
    confident = ExtractedLink("https://youtu.be/confident", "youtube", "video_candidate")
    soundcloud = ExtractedLink("https://soundcloud.com/artist/track", "soundcloud", "audio_candidate")
    for item, content_type, confidence in (
        (review, "needs_review", .45),
        (tentative, "music_video", .78),
        (confident, "music_video", .96),
        (soundcloud, "music_track", .82),
    ):
        db.save_analysis(item, ResolvedMedia(
            item.url, item.platform, content_type,
            confidence=confidence, canonical_key=f"{item.platform}:{item.url}",
            metadata_status="resolved",
        ))

    candidates = youtube_recheck_candidates(
        [review, tentative, confident, soundcloud, review],
        db,
    )

    assert {item.url for item in candidates} == {review.url, tentative.url}


def test_manual_music_approval_survives_reanalysis_and_can_be_reverted(monkeypatch, tmp_path):
    db = Database(str(tmp_path / "db.sqlite"))
    item = ExtractedLink("https://youtu.be/manual-review", "youtube", "video_candidate")
    video = ResolvedMedia(
        item.url,
        item.platform,
        "video",
        title="Track",
        creator="Artist",
        confidence=.98,
        reason="YouTube category is not Music",
        canonical_key="youtube:manualreview",
        metadata_status="resolved",
    )
    monkeypatch.setattr("tmc.intelligence.resolve", lambda *args: video)
    analyze_links([item], db, only_new=False)
    media_id = db.conn.execute("SELECT id FROM media").fetchone()[0]

    assert len(youtube_manual_review_candidates([item], db)) == 1
    db.approve_music(media_id, "Rock")

    rows = analyze_links([item], db, only_new=False)
    assert rows[0]["content_type"] == "music_video"
    assert rows[0]["genre"] == "Rock"
    assert rows[0]["reason"] == "Подтверждено пользователем как музыка"
    assert {row[0] for row in db.conn.execute(
        """SELECT p.name FROM playlists p JOIN playlist_items pi ON pi.playlist_id=p.id
        JOIN media m ON m.id=pi.media_id WHERE m.id=?""",
        (media_id,),
    )} == {"Rock", "Рекомендации друга"}
    assert len(youtube_manual_review_candidates([item], db)) == 0
    assert len(youtube_manual_approval_candidates([item], db)) == 1

    assert db.revoke_music_approval(media_id)
    assert not db.revoke_music_approval(media_id)
    restored = db.conn.execute(
        "SELECT content_type,genre,confidence FROM media WHERE id=?",
        (media_id,),
    ).fetchone()
    assert restored == ("video", None, .98)
    assert db.conn.execute("SELECT COUNT(*) FROM playlist_items").fetchone()[0] == 0
