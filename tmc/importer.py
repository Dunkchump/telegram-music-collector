import json
from pathlib import Path
from .extract import extract_from_export
from .db import Database


def import_data(data: dict, db: Database, sender_id: str | None = None) -> dict:
    links = extract_from_export(data, sender_id=sender_id)
    inserted = sum(1 for item in links if db.add_link(item))
    return {"extracted": len(links), "new_links": inserted,
            "already_seen": len(links) - inserted,
            "sender_filter": sender_id or "all participants"}


def import_json(path: str, db: Database, sender_id: str | None = None) -> dict:
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    return import_data(data, db, sender_id=sender_id)
