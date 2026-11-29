import re
from typing import Any, Iterable
from urllib.parse import urlparse, parse_qsl, urlencode, urlunparse
from .models import ExtractedLink

URL_RE = re.compile(r"https?://[^\s<>\]\[\"']+", re.IGNORECASE)
TRACKING_PARAMS = {"si", "is", "feature", "pp", "utm_source", "utm_medium", "utm_campaign"}


def clean_url(url: str) -> str:
    url = url.rstrip(".,!?;:)")
    try:
        p = urlparse(url)
        host = p.netloc.lower()
        if host.startswith("www."):
            host = host[4:]
        query = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
                 if k.lower() not in TRACKING_PARAMS]
        if host == "m.youtube.com":
            host = "youtube.com"
        return urlunparse((p.scheme.lower(), host, p.path.rstrip("/"), p.params, urlencode(query), ""))
    except Exception:
        return url


def identify(url: str) -> tuple[str, str]:
    host = urlparse(url).netloc.lower().split(":")[0].removeprefix("www.")
    path = urlparse(url).path.lower()
    if host in {"youtu.be", "youtube.com", "m.youtube.com", "music.youtube.com", "youtube-nocookie.com"}:
        if path.startswith("/shorts/"): return "youtube", "short_video"
        if host == "music.youtube.com" and path == "/watch": return "youtube_music", "music_candidate"
        if host == "music.youtube.com" and path == "/playlist": return "youtube_music", "playlist"
        if path.startswith(("/@", "/channel/", "/c/", "/user/")): return "youtube", "channel"
        if path == "/playlist": return "youtube", "playlist"
        return "youtube", "video_candidate"
    if host == "on.soundcloud.com": return "soundcloud", "short_link"
    if host == "soundcloud.com" or host.endswith(".soundcloud.com"):
        if "/sets/" in path: return "soundcloud", "playlist"
        if len([x for x in path.split("/") if x]) == 1: return "soundcloud", "profile"
        return "soundcloud", "audio_candidate"
    if host == "music.apple.com": return "apple_music", "audio_candidate"
    if host == "open.spotify.com": return "spotify", "audio_candidate"
    if host in {"instagram.com", "tiktok.com"} or host.endswith((".instagram.com", ".tiktok.com")):
        return "social_media", "short_video_or_post"
    return "other", "other_link"


def _text_from_message(msg: dict[str, Any]) -> str:
    value = msg.get("text", "")
    if isinstance(value, str): return value
    if isinstance(value, list):
        return "".join(x if isinstance(x, str) else str(x.get("text", ""))
                       for x in value if isinstance(x, (str, dict)))
    return str(value or "")


def _urls_from_message(msg: dict[str, Any]) -> Iterable[str]:
    yield from URL_RE.findall(_text_from_message(msg))
    for entity in msg.get("text_entities", []) or []:
        if not isinstance(entity, dict): continue
        if entity.get("type") == "text_link" and entity.get("href"): yield entity["href"]
        elif entity.get("type") == "link" and entity.get("text"): yield entity["text"]


def _messages(data: dict[str, Any]):
    if isinstance(data.get("messages"), list):
        yield from data["messages"]
        return
    for chat in data.get("chats", {}).get("list", []) or []:
        yield from chat.get("messages", []) or []


def extract_from_export(data: dict[str, Any], sender_id: str | None = None) -> list[ExtractedLink]:
    result: list[ExtractedLink] = []
    for msg in _messages(data):
        if not isinstance(msg, dict) or msg.get("type", "message") != "message": continue
        actual_sender_id = str(msg.get("from_id") or "")
        if sender_id and actual_sender_id != str(sender_id): continue
        text = _text_from_message(msg)
        seen_in_message = set()
        for raw in _urls_from_message(msg):
            url = clean_url(raw)
            if not url or url in seen_in_message: continue
            seen_in_message.add(url)
            platform, content_type = identify(url)
            result.append(ExtractedLink(url=url, platform=platform, content_type=content_type,
                message_id=str(msg.get("id", "")) or None, message_date=msg.get("date"),
                sender=msg.get("from") or msg.get("from_id"), message_text=text[:4000] or None))
    return result
