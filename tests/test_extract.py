from tmc.extract import identify, clean_url, extract_from_export

def test_identify():
    assert identify("https://youtu.be/abc")[0] == "youtube"
    assert identify("https://soundcloud.com/a/b")[0] == "soundcloud"

def test_clean_url():
    assert "si=" not in clean_url("https://youtu.be/abc?si=xyz")

def test_export_extracts_text_and_hidden_links():
    data = {"chats": {"list": [{"messages": [{"id": 1, "date": "2026-01-01", "from": "Friend", "text": "Listen https://youtu.be/abc", "text_entities": [{"type": "text_link", "href": "https://soundcloud.com/a/b"}]}]}]}}
    links = extract_from_export(data)
    assert len(links) == 2
    assert {x.platform for x in links} == {"youtube", "soundcloud"}

def test_music_youtube_playlist_and_soundcloud_shortlink():
    assert identify("https://music.youtube.com/playlist?list=abc")[0:2] == ("youtube_music", "playlist")
    assert identify("https://on.soundcloud.com/abc")[0:2] == ("soundcloud", "short_link")


def test_clean_url_removes_youtube_tracking_is():
    assert "is=" not in clean_url("https://youtu.be/abc?is=tracking&v=1")
