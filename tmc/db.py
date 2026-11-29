import os, sqlite3
from pathlib import Path
from .models import ExtractedLink

SCHEMA = """
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS messages (
 id INTEGER PRIMARY KEY AUTOINCREMENT, telegram_message_id TEXT, message_date TEXT,
 sender TEXT, message_text TEXT, UNIQUE(telegram_message_id, message_date, sender)
);
CREATE TABLE IF NOT EXISTS links (
 id INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT NOT NULL, url_key TEXT NOT NULL UNIQUE,
 platform TEXT NOT NULL, content_type TEXT NOT NULL, message_id INTEGER REFERENCES messages(id),
 status TEXT NOT NULL DEFAULT 'new', created_at TEXT DEFAULT CURRENT_TIMESTAMP,
 classification_reason TEXT, confidence REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS link_occurrences (
 link_id INTEGER REFERENCES links(id) ON DELETE CASCADE,
 message_id INTEGER REFERENCES messages(id) ON DELETE CASCADE,
 PRIMARY KEY(link_id, message_id)
);
CREATE TABLE IF NOT EXISTS media (
 id INTEGER PRIMARY KEY AUTOINCREMENT, canonical_key TEXT UNIQUE, title TEXT, creator TEXT,
 content_type TEXT NOT NULL DEFAULT 'unknown', genre TEXT, subgenre TEXT,
 metadata_status TEXT NOT NULL DEFAULT 'pending', thumbnail TEXT, duration_seconds INTEGER,
 confidence REAL NOT NULL DEFAULT 0, classification_reason TEXT
);
CREATE TABLE IF NOT EXISTS manual_music_approvals (
 media_id INTEGER PRIMARY KEY REFERENCES media(id) ON DELETE CASCADE,
 original_content_type TEXT NOT NULL, original_genre TEXT,
 original_metadata_status TEXT NOT NULL, original_confidence REAL NOT NULL,
 original_classification_reason TEXT, approved_genre TEXT
);
CREATE TABLE IF NOT EXISTS link_media (
 link_id INTEGER REFERENCES links(id) ON DELETE CASCADE,
 media_id INTEGER REFERENCES media(id) ON DELETE CASCADE,
 PRIMARY KEY(link_id, media_id)
);
CREATE TABLE IF NOT EXISTS genres (
 id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE, parent_id INTEGER REFERENCES genres(id)
);
CREATE TABLE IF NOT EXISTS playlists (
 id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE, platform TEXT NOT NULL,
 remote_id TEXT, sync_status TEXT NOT NULL DEFAULT 'local'
);
CREATE TABLE IF NOT EXISTS playlist_items (
 playlist_id INTEGER REFERENCES playlists(id) ON DELETE CASCADE,
 media_id INTEGER REFERENCES media(id) ON DELETE CASCADE,
 position INTEGER, PRIMARY KEY(playlist_id, media_id)
);
CREATE TABLE IF NOT EXISTS sync_jobs (
 id INTEGER PRIMARY KEY AUTOINCREMENT, platform TEXT, action TEXT, status TEXT DEFAULT 'queued',
 details TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP, completed_at TEXT
);
CREATE TABLE IF NOT EXISTS playlist_sync_targets (
 playlist_id INTEGER NOT NULL REFERENCES playlists(id) ON DELETE CASCADE,
 platform TEXT NOT NULL,
 sync_key TEXT NOT NULL,
 remote_id TEXT,
 sync_status TEXT NOT NULL DEFAULT 'pending',
 last_synced_at TEXT,
 last_error TEXT,
 PRIMARY KEY(playlist_id, platform),
 UNIQUE(platform, sync_key),
 UNIQUE(platform, remote_id)
);
CREATE INDEX IF NOT EXISTS idx_links_url_key ON links(url_key);
CREATE INDEX IF NOT EXISTS idx_link_occurrences_message ON link_occurrences(message_id);
CREATE INDEX IF NOT EXISTS idx_link_media_media ON link_media(media_id);
CREATE INDEX IF NOT EXISTS idx_playlist_items_media ON playlist_items(media_id);
CREATE INDEX IF NOT EXISTS idx_media_canonical ON media(canonical_key);
CREATE INDEX IF NOT EXISTS idx_playlists_platform ON playlists(platform);
CREATE INDEX IF NOT EXISTS idx_playlist_sync_targets_remote ON playlist_sync_targets(platform, remote_id);
"""

class Database:
    def __init__(self, path: str | None = None):
        self.path = path or os.getenv("TMC_DB", "tmc.sqlite3")
        parent = Path(self.path).parent
        if parent != Path('.'): parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path)
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript(SCHEMA)
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(links)")}
        if "url_key" not in cols:
            self.conn.execute("ALTER TABLE links ADD COLUMN url_key TEXT")
            rows = self.conn.execute("SELECT id,url FROM links ORDER BY id").fetchall()
            for link_id, url in rows: self.conn.execute("UPDATE links SET url_key=? WHERE id=?", (url, link_id))
            self.conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_links_url_key ON links(url_key)")
        link_cols = {r[1] for r in self.conn.execute("PRAGMA table_info(links)")}
        if "classification_reason" not in link_cols:
            self.conn.execute("ALTER TABLE links ADD COLUMN classification_reason TEXT")
        if "confidence" not in link_cols:
            self.conn.execute("ALTER TABLE links ADD COLUMN confidence REAL NOT NULL DEFAULT 0")
        media_cols = {r[1] for r in self.conn.execute("PRAGMA table_info(media)")}
        if "confidence" not in media_cols:
            self.conn.execute("ALTER TABLE media ADD COLUMN confidence REAL NOT NULL DEFAULT 0")
        if "classification_reason" not in media_cols:
            self.conn.execute("ALTER TABLE media ADD COLUMN classification_reason TEXT")
        self.conn.execute("CREATE INDEX IF NOT EXISTS idx_links_url_key ON links(url_key)")
        self.conn.execute("CREATE INDEX IF NOT EXISTS idx_link_occurrences_message ON link_occurrences(message_id)")
        self.conn.execute("CREATE INDEX IF NOT EXISTS idx_link_media_media ON link_media(media_id)")
        self.conn.execute("CREATE INDEX IF NOT EXISTS idx_playlist_items_media ON playlist_items(media_id)")
        self.conn.execute("CREATE INDEX IF NOT EXISTS idx_media_canonical ON media(canonical_key)")
        self.conn.execute("CREATE INDEX IF NOT EXISTS idx_playlists_platform ON playlists(platform)")
        self.conn.execute("CREATE INDEX IF NOT EXISTS idx_playlist_sync_targets_remote ON playlist_sync_targets(platform, remote_id)")
        self.conn.commit()

    def add_link(self, item: ExtractedLink) -> bool:
        cur = self.conn.cursor()
        cur.execute("INSERT OR IGNORE INTO messages(telegram_message_id,message_date,sender,message_text) VALUES(?,?,?,?)",
                    (item.message_id, item.message_date, str(item.sender or ""), item.message_text))
        cur.execute("SELECT id FROM messages WHERE telegram_message_id IS ? AND message_date IS ? AND sender IS ?",
                    (item.message_id, item.message_date, str(item.sender or "")))
        row = cur.fetchone(); message_pk = row[0] if row else None
        cur.execute("INSERT OR IGNORE INTO links(url,url_key,platform,content_type,message_id) VALUES(?,?,?,?,?)",
                    (item.url, item.url, item.platform, item.content_type, message_pk))
        is_new = cur.rowcount > 0
        cur.execute("SELECT id FROM links WHERE url_key=?", (item.url,))
        link_pk = cur.fetchone()[0]
        if message_pk is not None:
            cur.execute("INSERT OR IGNORE INTO link_occurrences(link_id,message_id) VALUES(?,?)", (link_pk, message_pk))
        self.conn.commit()
        return is_new

    def save_analysis(self, item, media):
        cur = self.conn.cursor()
        cur.execute("SELECT id FROM links WHERE url_key=?", (item.url,))
        row = cur.fetchone()
        if row:
            link_id = row[0]
        else:
            self.add_link(item)
            link_id = self.conn.execute("SELECT id FROM links WHERE url_key=?", (item.url,)).fetchone()[0]
        canonical = media.canonical_key or (media.platform + ":url:" + item.url)
        cur.execute("""INSERT INTO media(canonical_key,title,creator,content_type,genre,subgenre,metadata_status,thumbnail,duration_seconds,confidence,classification_reason)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(canonical_key) DO UPDATE SET
              title=COALESCE(excluded.title,media.title),
              creator=COALESCE(excluded.creator,media.creator),
              content_type=CASE WHEN excluded.confidence >= media.confidence THEN excluded.content_type ELSE media.content_type END,
              genre=CASE WHEN excluded.confidence >= media.confidence THEN excluded.genre ELSE media.genre END,
              subgenre=CASE WHEN excluded.confidence >= media.confidence THEN excluded.subgenre ELSE media.subgenre END,
              metadata_status=CASE WHEN excluded.confidence >= media.confidence THEN excluded.metadata_status ELSE media.metadata_status END,
              thumbnail=COALESCE(excluded.thumbnail,media.thumbnail),
              duration_seconds=COALESCE(excluded.duration_seconds,media.duration_seconds),
              confidence=MAX(media.confidence,excluded.confidence),
              classification_reason=CASE WHEN excluded.confidence >= media.confidence THEN excluded.classification_reason ELSE media.classification_reason END
            """, (canonical,media.title,media.creator,media.content_type,media.genre,media.subgenre,media.metadata_status,media.thumbnail,media.duration_seconds,media.confidence,media.reason))
        cur.execute("SELECT id FROM media WHERE canonical_key=?", (canonical,))
        media_id = cur.fetchone()[0]
        cur.execute("INSERT OR IGNORE INTO link_media(link_id,media_id) VALUES(?,?)", (link_id,media_id))
        approval = cur.execute(
            "SELECT approved_genre FROM manual_music_approvals WHERE media_id=?",
            (media_id,),
        ).fetchone()
        if approval:
            cur.execute(
                """UPDATE media SET content_type='music_video',genre=?,confidence=1.0,
                classification_reason='Подтверждено пользователем как музыка' WHERE id=?""",
                (approval[0], media_id),
            )
        media_row = cur.execute(
            """SELECT content_type,genre,confidence,metadata_status,classification_reason
            FROM media WHERE id=?""",
            (media_id,),
        ).fetchone()
        self._update_local_playlists(cur, media_id, media_row[0], media_row[1], media_row[2])
        link_status = (
            "classified"
            if approval or media_row[3] in ("resolved", "not_needed")
            else "needs_review"
        )
        cur.execute(
            """UPDATE links SET status=?,content_type=?,classification_reason=?,confidence=?
            WHERE id=?""",
            (link_status, media_row[0], media_row[4], media_row[2], link_id),
        )
        self.conn.commit()
        return media_id

    def _update_local_playlists(self, cur, media_id, content_type, genre, confidence):
        playlist_names = []
        if content_type in ("music_track", "music_video") and confidence >= 0.80:
            playlist_names = ["Рекомендации друга"]
            if genre:
                playlist_names.append(genre)
        existing_playlists = cur.execute(
            """SELECT p.id,p.name FROM playlist_items pi
            JOIN playlists p ON p.id=pi.playlist_id
            WHERE pi.media_id=? AND p.platform='local'""",
            (media_id,),
        ).fetchall()
        for playlist_id, playlist_name in existing_playlists:
            if playlist_name not in playlist_names:
                cur.execute(
                    "DELETE FROM playlist_items WHERE playlist_id=? AND media_id=?",
                    (playlist_id, media_id),
                )
        for playlist_name in playlist_names:
            cur.execute("INSERT OR IGNORE INTO playlists(name,platform) VALUES(?, 'local')", (playlist_name,))
            playlist_id = cur.execute("SELECT id FROM playlists WHERE name=?", (playlist_name,)).fetchone()[0]
            position = cur.execute("SELECT COUNT(*) FROM playlist_items WHERE playlist_id=?", (playlist_id,)).fetchone()[0] + 1
            cur.execute("INSERT OR IGNORE INTO playlist_items(playlist_id,media_id,position) VALUES(?,?,?)", (playlist_id,media_id,position))

    def approve_music(self, media_id: int, genre: str | None = None) -> None:
        cur = self.conn.cursor()
        media_row = cur.execute(
            """SELECT canonical_key,content_type,genre,metadata_status,confidence,
            classification_reason FROM media WHERE id=?""",
            (media_id,),
        ).fetchone()
        if not media_row or not media_row[0] or not media_row[0].startswith("youtube:"):
            raise ValueError("Only a YouTube video can be manually approved as music.")
        if media_row[1] != "video" and not cur.execute(
            "SELECT 1 FROM manual_music_approvals WHERE media_id=?",
            (media_id,),
        ).fetchone():
            raise ValueError("Only a video currently classified as non-music can be approved.")
        cur.execute(
            """INSERT OR IGNORE INTO manual_music_approvals(
                media_id,original_content_type,original_genre,original_metadata_status,
                original_confidence,original_classification_reason,approved_genre
            ) VALUES(?,?,?,?,?,?,?)""",
            (media_id, *media_row[1:], genre),
        )
        cur.execute(
            "UPDATE manual_music_approvals SET approved_genre=? WHERE media_id=?",
            (genre, media_id),
        )
        cur.execute(
            """UPDATE media SET content_type='music_video',genre=?,confidence=1.0,
            classification_reason='Подтверждено пользователем как музыка' WHERE id=?""",
            (genre, media_id),
        )
        self._update_local_playlists(cur, media_id, "music_video", genre, 1.0)
        cur.execute(
            """UPDATE links SET status='classified',content_type='music_video',
            classification_reason='Подтверждено пользователем как музыка',confidence=1.0
            WHERE id IN (SELECT link_id FROM link_media WHERE media_id=?)""",
            (media_id,),
        )
        self.conn.commit()

    def revoke_music_approval(self, media_id: int) -> bool:
        cur = self.conn.cursor()
        approval = cur.execute(
            """SELECT original_content_type,original_genre,original_metadata_status,
            original_confidence,original_classification_reason
            FROM manual_music_approvals WHERE media_id=?""",
            (media_id,),
        ).fetchone()
        if not approval:
            return False
        cur.execute("DELETE FROM manual_music_approvals WHERE media_id=?", (media_id,))
        cur.execute(
            """UPDATE media SET content_type=?,genre=?,metadata_status=?,confidence=?,
            classification_reason=? WHERE id=?""",
            (*approval, media_id),
        )
        self._update_local_playlists(cur, media_id, approval[0], approval[1], approval[3])
        link_status = (
            "classified"
            if approval[2] in ("resolved", "not_needed")
            else "needs_review"
        )
        cur.execute(
            """UPDATE links SET status=?,content_type=?,classification_reason=?,confidence=?
            WHERE id IN (SELECT link_id FROM link_media WHERE media_id=?)""",
            (link_status, approval[0], approval[4], approval[3], media_id),
        )
        self.conn.commit()
        return True

    def stats(self):
        cur = self.conn.cursor()
        return {"links": cur.execute("SELECT COUNT(*) FROM links").fetchone()[0],
                "messages": cur.execute("SELECT COUNT(*) FROM messages").fetchone()[0],
                "by_platform": cur.execute("SELECT platform,COUNT(*) FROM links GROUP BY platform").fetchall(),
                "by_type": cur.execute("SELECT content_type,COUNT(*) FROM links GROUP BY content_type").fetchall(),
                "music": cur.execute("SELECT COUNT(DISTINCT media.id) FROM media WHERE content_type IN ('music_track','music_video')").fetchone()[0],
                "needs_review": cur.execute("SELECT COUNT(*) FROM media WHERE content_type='needs_review'").fetchone()[0],
                "local_playlists": cur.execute("SELECT COUNT(*) FROM playlists WHERE platform='local'").fetchone()[0]}
