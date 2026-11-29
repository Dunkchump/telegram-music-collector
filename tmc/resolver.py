"""Metadata adapters. Uses public metadata only; never downloads media."""
import os, re, time
from urllib.parse import quote, urlparse, parse_qs
import requests
from .models import ResolvedMedia
from .extract import identify

TIMEOUT = 12
_LAST_MB_REQUEST = 0.0
HEADERS = {"User-Agent": "TelegramMusicCollector/0.2 (local personal library)"}


def _youtube_id(url: str):
    p = urlparse(url)
    if p.netloc.lower().endswith("youtu.be"):
        return p.path.strip("/").split("/")[0] or None
    if p.path == "/watch":
        return parse_qs(p.query).get("v", [None])[0]
    for prefix in ("/shorts/", "/embed/", "/live/"):
        if p.path.startswith(prefix): return p.path[len(prefix):].split("/")[0]
    return None


def _duration_seconds(value):
    if not value: return None
    # ISO-8601 duration, e.g. PT4M13S
    m = re.fullmatch(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", value)
    if not m: return None
    h, mi, sec = (int(x or 0) for x in m.groups())
    return h*3600 + mi*60 + sec


def _youtube_api(url):
    key = os.getenv("YOUTUBE_API_KEY")
    vid = _youtube_id(url)
    if not key or not vid: return None
    r = requests.get("https://www.googleapis.com/youtube/v3/videos", params={
        "part": "snippet,contentDetails", "id": vid, "key": key
    }, timeout=TIMEOUT, headers=HEADERS)
    r.raise_for_status()
    items = r.json().get("items", [])
    if not items: return None
    item = items[0]; sn = item.get("snippet", {}); cd = item.get("contentDetails", {})
    return {"title": sn.get("title"), "creator": sn.get("channelTitle"),
            "thumbnail": (sn.get("thumbnails", {}).get("high") or sn.get("thumbnails", {}).get("default") or {}).get("url"),
            "category_id": sn.get("categoryId"), "tags": sn.get("tags", []),
            "duration_seconds": _duration_seconds(cd.get("duration")), "video_id": vid}


def _expand_soundcloud_short(url):
    if urlparse(url).netloc.lower() != "on.soundcloud.com":
        return url
    try:
        r = requests.get(url, timeout=TIMEOUT, headers=HEADERS, allow_redirects=True, stream=True)
        r.close()
        return r.url or url
    except requests.RequestException:
        return url


def _oembed(url, platform):
    endpoint = ("https://www.youtube.com/oembed" if platform in {"youtube", "youtube_music"} else "https://soundcloud.com/oembed")
    params = {"url": url, "format": "json"}
    r = requests.get(endpoint, params=params, timeout=TIMEOUT, headers=HEADERS)
    r.raise_for_status()
    data = r.json()
    return {"title": data.get("title"), "creator": data.get("author_name"),
            "thumbnail": data.get("thumbnail_url"), "provider": data.get("provider_name")}


def resolve_metadata(url: str, platform: str):
    if platform in ("youtube", "youtube_music"):
        api = _youtube_api(url)
        if api: return api, "youtube_data_api"
        data = _oembed(url, "youtube")
        data["video_id"] = _youtube_id(url)
        return data, "youtube_oembed"
    if platform == "soundcloud":
        data = _oembed(url, "soundcloud")
        return data, "soundcloud_oembed"
    return {}, "unsupported"


GENRE_MAP = {
    "rock": "Rock", "alternative rock": "Alternative Rock", "indie rock": "Indie Rock",
    "classic rock": "Classic Rock", "progressive rock": "Progressive Rock", "hard rock": "Hard Rock",
    "metal": "Metal", "heavy metal": "Metal", "pop": "Pop", "indie pop": "Indie Pop",
    "synth-pop": "Synth-pop", "electropop": "Electropop", "electronic": "Electronic",
    "electronica": "Electronic", "house": "House", "techno": "Techno", "trance": "Trance",
    "ambient": "Ambient", "drum and bass": "Drum & Bass", "drum & bass": "Drum & Bass",
    "hip hop": "Hip-Hop", "hip-hop": "Hip-Hop", "rap": "Hip-Hop", "jazz": "Jazz",
    "blues": "Blues", "classical": "Classical", "folk": "Folk", "country": "Country",
    "reggae": "Reggae", "soul": "Soul", "funk": "Funk", "disco": "Disco",
    "punk": "Punk", "post-punk": "Post-punk", "soundtrack": "Soundtrack",
    "world music": "World", "latin": "Latin", "r&b": "R&B", "rnb": "R&B",
    "trip hop": "Trip-Hop", "trip-hop": "Trip-Hop", "downtempo": "Downtempo",
}


def _musicbrainz_tags(title, creator):
    """Best-effort community tags; honor MusicBrainz's ~1 request/sec limit."""
    global _LAST_MB_REQUEST
    if not title or not creator: return []
    wait = 1.05 - (time.monotonic() - _LAST_MB_REQUEST)
    if wait > 0: time.sleep(wait)
    query = f'recording:"{title}" AND artist:"{creator}"'
    try:
        _LAST_MB_REQUEST = time.monotonic()
        r = requests.get("https://musicbrainz.org/ws/2/recording/", params={
            "query": query, "fmt": "json", "limit": 3, "inc": "artist-credits+tags"
        }, timeout=TIMEOUT, headers=HEADERS)
        r.raise_for_status()
        data = r.json()
        tags=[]
        for rec in data.get("recordings", []):
            if rec.get("title", "").casefold() == title.casefold():
                tags.extend(t.get("name", "") for t in rec.get("tags", []))
        return tags
    except requests.RequestException:
        return []


def classify_genre(metadata):
    tags = list(metadata.get("tags") or [])
    normalized = []
    for tag in tags:
        key = str(tag).strip().casefold()
        if key in GENRE_MAP and GENRE_MAP[key] not in normalized:
            normalized.append(GENRE_MAP[key])
    if not normalized and metadata.get("title") and metadata.get("creator"):
        for tag in _musicbrainz_tags(metadata["title"], metadata["creator"]):
            key = str(tag).strip().casefold()
            if key in GENRE_MAP and GENRE_MAP[key] not in normalized:
                normalized.append(GENRE_MAP[key])
    return (normalized[0], normalized[1] if len(normalized)>1 else None) if normalized else (None, None)


def resolve(url: str, platform: str, hint_type: str = "") -> ResolvedMedia:
    if hint_type in {"short_video", "channel", "playlist", "profile", "other_link"}:
        kind = {"short_video":"short_video", "channel":"channel", "playlist":"playlist", "profile":"profile", "other_link":"non_music"}[hint_type]
        return ResolvedMedia(url, platform, kind, confidence=1.0, reason="Тип ссылки определяется её URL", metadata_status="not_needed")
    if platform not in {"youtube", "youtube_music", "soundcloud"}:
        return ResolvedMedia(url, platform, "non_music", confidence=0.99, reason="Платформа не входит в поддерживаемые музыкальные источники", metadata_status="not_needed")
    try:
        if platform == "soundcloud":
            url = _expand_soundcloud_short(url)
            expanded_platform, expanded_type = identify(url)
            if expanded_type in {"playlist", "profile"}:
                return ResolvedMedia(url, platform, expanded_type, confidence=0.99,
                    reason="Короткая ссылка SoundCloud ведёт не на отдельный трек", metadata_status="not_needed")
        meta, source = resolve_metadata(url, platform)
        title = meta.get("title")
        creator = meta.get("creator")
        if platform == "youtube_music":
            kind, confidence, reason = "music_track", 0.96, "Ссылка YouTube Music /watch"
        elif platform == "soundcloud":
            kind, confidence, reason = "music_track", 0.82, "SoundCloud track URL; требуется подтверждение метаданными"
        elif source == "youtube_data_api" and meta.get("category_id") == "10":
            kind, confidence, reason = "music_video", 0.96, "Категория YouTube: Music"
        elif source == "youtube_data_api":
            kind, confidence, reason = "video", 0.98, "Категория YouTube не является Music"
        else:
            # oEmbed cannot prove that a video is music. Strong title markers are useful hints,
            # but ambiguous cases remain excluded from playlists until the Data API is configured.
            title_l = (title or "").casefold()
            music_markers = ("official music video", "music video", "official audio", "lyrics", "lyric video", "visualizer", "official lyric", "full album")
            if any(marker in title_l for marker in music_markers):
                kind, confidence, reason = "music_video", 0.78, "Название содержит явный музыкальный маркер; требуется последующая проверка"
            else:
                kind, confidence, reason = "needs_review", 0.45, "YouTube oEmbed не сообщает категорию; музыкальность не подтверждена"
        genre, subgenre = classify_genre(meta) if kind in {"music_track", "music_video"} else (None, None)
        canonical = None
        if platform in {"youtube", "youtube_music"} and meta.get("video_id"):
            canonical = "youtube:" + meta["video_id"]
        elif platform == "soundcloud":
            canonical = "soundcloud:" + urlparse(url).path.rstrip("/").casefold()
        return ResolvedMedia(url, platform, kind, title, creator, meta.get("thumbnail"),
            meta.get("duration_seconds"), genre, subgenre, confidence, reason, canonical, "resolved")
    except requests.HTTPError as exc:
        status_code = exc.response.status_code if exc.response is not None else None
        error = f"HTTP {status_code}" if status_code is not None else type(exc).__name__
        return ResolvedMedia(url, platform, "needs_review", metadata_status="unavailable",
            confidence=0.0, reason=f"Не удалось получить метаданные: {error}")
    except (requests.RequestException, ValueError, KeyError) as exc:
        return ResolvedMedia(url, platform, "needs_review", metadata_status="unavailable",
            confidence=0.0, reason=f"Не удалось получить метаданные: {type(exc).__name__}")
