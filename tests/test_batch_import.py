import json
from tmc.db import Database
from tmc.importer import import_json
from tmc.extract import extract_from_export


def test_personal_chat_export_shape():
    data = {"name": "Chat", "type": "personal_chat", "messages": [
        {"id": 10, "type": "message", "date": "2026-11-01", "from": "Friend", "from_id": "user123",
         "text": [{"type": "link", "text": "https://youtu.be/abc"}],
         "text_entities": [{"type": "link", "text": "https://youtu.be/abc"}]},
        {"id": 11, "type": "service", "text": "https://youtu.be/ignored"}]}
    links = extract_from_export(data)
    assert len(links) == 1 and links[0].sender == "Friend"


def test_sender_filter():
    data = {"messages": [
        {"id": 1, "type": "message", "from": "Friend", "from_id": "user1", "text": "https://youtu.be/a"},
        {"id": 2, "type": "message", "from": "Me", "from_id": "user2", "text": "https://youtu.be/b"}]}
    assert [x.url for x in extract_from_export(data, sender_id="user1")] == ["https://youtu.be/a"]


def test_reimport_does_not_add_old_links(tmp_path):
    export = tmp_path / "result.json"; db = Database(str(tmp_path / "db.sqlite"))
    export.write_text(json.dumps({"messages": [
        {"id": 1, "type": "message", "from": "Friend", "from_id": "u1", "text": "https://youtu.be/a"},
        {"id": 2, "type": "message", "from": "Friend", "from_id": "u1", "text": "https://youtu.be/b"}]}), encoding="utf-8")
    first = import_json(str(export), db); second = import_json(str(export), db)
    assert first["new_links"] == 2
    assert second["new_links"] == 0 and second["already_seen"] == 2


def test_database_creates_integrity_indexes(tmp_path):
    db = Database(str(tmp_path / "db.sqlite"))
    index_names = {
        row[0]
        for row in db.conn.execute("SELECT name FROM sqlite_master WHERE type='index'")
    }
    assert "idx_links_url_key" in index_names
    assert "idx_link_media_media" in index_names
    assert "idx_playlist_items_media" in index_names
