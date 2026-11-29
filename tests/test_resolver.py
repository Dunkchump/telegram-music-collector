import requests
from tmc.models import ResolvedMedia
from tmc.resolver import classify_genre, resolve, _youtube_id, _duration_seconds


def test_youtube_id_and_duration():
    assert _youtube_id("https://music.youtube.com/watch?v=abc") == "abc"
    assert _duration_seconds("PT1H2M3S") == 3723


def test_genre_from_tags_without_network():
    assert classify_genre({"tags": ["indie rock", "alternative rock"]}) == ("Indie Rock", "Alternative Rock")


def test_youtube_data_api_music_category(monkeypatch):
    monkeypatch.setattr("tmc.resolver.resolve_metadata", lambda *args: ({
        "title":"Song", "creator":"Artist", "category_id":"10", "video_id":"abc", "tags":["rock"]
    }, "youtube_data_api"))
    result = resolve("https://youtu.be/abc", "youtube", "video_candidate")
    assert result.content_type == "music_video"
    assert result.genre == "Rock"
    assert result.canonical_key == "youtube:abc"


def test_youtube_oembed_uncertain_is_not_auto_added(monkeypatch):
    monkeypatch.setattr("tmc.resolver.resolve_metadata", lambda *args: ({
        "title":"A conversation about science", "creator":"A channel", "video_id":"abc"
    }, "youtube_oembed"))
    result = resolve("https://youtu.be/abc", "youtube", "video_candidate")
    assert result.content_type == "needs_review"
    assert result.confidence < .5


def test_youtube_oembed_music_marker_is_candidate(monkeypatch):
    monkeypatch.setattr("tmc.resolver.resolve_metadata", lambda *args: ({
        "title":"Artist - Track (Official Music Video)", "creator":"Label", "video_id":"abc"
    }, "youtube_oembed"))
    result = resolve("https://youtu.be/abc", "youtube", "video_candidate")
    assert result.content_type == "music_video"
    assert result.confidence == .78


def test_http_error_status_is_explained_without_exposing_url(monkeypatch):
    def raise_unauthorized(*args):
        response = requests.Response()
        response.status_code = 401
        raise requests.HTTPError(response=response)

    monkeypatch.setattr("tmc.resolver.resolve_metadata", raise_unauthorized)
    result = resolve("https://youtu.be/private-video", "youtube", "video_candidate")

    assert result.content_type == "needs_review"
    assert result.metadata_status == "unavailable"
    assert result.reason == "Не удалось получить метаданные: HTTP 401"
    assert "private-video" not in result.reason
