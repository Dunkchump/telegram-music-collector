from dataclasses import dataclass
from typing import Optional

@dataclass
class ExtractedLink:
    url: str
    platform: str
    content_type: str
    message_id: Optional[str] = None
    message_date: Optional[str] = None
    sender: Optional[str] = None
    message_text: Optional[str] = None

@dataclass
class ResolvedMedia:
    url: str
    platform: str
    content_type: str
    title: Optional[str] = None
    creator: Optional[str] = None
    thumbnail: Optional[str] = None
    duration_seconds: Optional[int] = None
    genre: Optional[str] = None
    subgenre: Optional[str] = None
    confidence: float = 0.0
    reason: Optional[str] = None
    canonical_key: Optional[str] = None
    metadata_status: str = "pending"
