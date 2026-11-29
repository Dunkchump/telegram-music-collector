"""Content Intelligence pipeline for newly imported Telegram links."""
from .resolver import resolve

PLAYLISTABLE = {"music_track", "music_video"}
AUTO_ADD_CONFIDENCE = 0.80


def analyze_links(items, db, only_new=True):
    rows=[]
    for item in items:
        existing = db.conn.execute("SELECT id,status FROM links WHERE url_key=?", (item.url,)).fetchone()
        if only_new and existing:
            continue
        media = resolve(item.url, item.platform, item.content_type)
        media_id = db.save_analysis(item, media)
        stored = db.conn.execute(
            """SELECT title,creator,content_type,genre,subgenre,confidence,
            classification_reason,metadata_status FROM media WHERE id=?""",
            (media_id,),
        ).fetchone()
        content_type, genre, confidence = stored[2], stored[3], stored[5]
        rows.append({"url":item.url, "platform":item.platform, "title":stored[0] or "(название не получено)",
            "creator":stored[1] or "", "content_type":content_type,
            "genre":genre or "General", "subgenre":stored[4] or "",
            "confidence":confidence, "decision":"В общий + жанровый плейлист" if content_type in PLAYLISTABLE and confidence >= AUTO_ADD_CONFIDENCE and genre else
                ("В общий плейлист" if content_type in PLAYLISTABLE and confidence >= AUTO_ADD_CONFIDENCE else
                 ("Требует подтверждения" if content_type in PLAYLISTABLE else "Не добавлять автоматически")),
            "reason":stored[6] or stored[7]})
    return rows


def youtube_recheck_candidates(items, db):
    eligible_urls = {
        row[0]
        for row in db.conn.execute(
            """SELECT DISTINCT l.url_key
            FROM links l
            JOIN link_media lm ON lm.link_id=l.id
            JOIN media m ON m.id=lm.media_id
            WHERE l.platform IN ('youtube','youtube_music')
              AND (m.content_type='needs_review'
                OR (m.content_type IN ('music_track','music_video') AND m.confidence < ?))""",
            (AUTO_ADD_CONFIDENCE,),
        )
    }
    return list(
        {
            item.url: item
            for item in items
            if item.platform in {"youtube", "youtube_music"}
            and item.url in eligible_urls
        }.values()
    )


def youtube_manual_review_candidates(items, db):
    items_by_url = {
        item.url: item
        for item in items
        if item.platform == "youtube"
    }
    if not items_by_url:
        return []
    urls = list(items_by_url)
    placeholders = ",".join("?" for _ in urls)
    rows = db.conn.execute(
        f"""SELECT l.url_key,m.id,m.title,m.creator,m.genre
        FROM links l
        JOIN link_media lm ON lm.link_id=l.id
        JOIN media m ON m.id=lm.media_id
        WHERE l.platform='youtube' AND m.content_type='video'
          AND m.canonical_key LIKE 'youtube:%' AND l.url_key IN ({placeholders})
        ORDER BY COALESCE(m.title,''),l.url_key""",
        urls,
    )
    candidates = []
    seen_media = set()
    for url, media_id, title, creator, genre in rows:
        if media_id in seen_media:
            continue
        candidates.append(
            {
                "media_id": media_id,
                "url": url,
                "title": title or "(название не получено)",
                "creator": creator or "",
                "genre": genre or "General",
            }
        )
        seen_media.add(media_id)
    return candidates


def youtube_manual_approval_candidates(items, db):
    items_by_url = {
        item.url: item
        for item in items
        if item.platform == "youtube"
    }
    if not items_by_url:
        return []
    urls = list(items_by_url)
    placeholders = ",".join("?" for _ in urls)
    rows = db.conn.execute(
        f"""SELECT l.url_key,m.id,m.title,m.creator,a.approved_genre
        FROM links l
        JOIN link_media lm ON lm.link_id=l.id
        JOIN media m ON m.id=lm.media_id
        JOIN manual_music_approvals a ON a.media_id=m.id
        WHERE l.platform='youtube' AND l.url_key IN ({placeholders})
        ORDER BY COALESCE(m.title,''),l.url_key""",
        urls,
    )
    approvals = []
    seen_media = set()
    for url, media_id, title, creator, genre in rows:
        if media_id in seen_media:
            continue
        approvals.append(
            {
                "media_id": media_id,
                "url": url,
                "title": title or "(название не получено)",
                "creator": creator or "",
                "genre": genre or "General",
            }
        )
        seen_media.add(media_id)
    return approvals
