"""Post-related Pydantic schemas — mirrors szurubooru's JSON response shape."""

from datetime import datetime
from typing import Any, Optional

from pydantic import BaseModel

from api.schemas.common import MicroPool, MicroTag, MicroUser


class PostResponse(BaseModel):
    id: int
    version: int
    creationTime: Optional[datetime] = None
    lastEditTime: Optional[datetime] = None
    safety: str
    source: Optional[str] = None
    taggingSource: Optional[str] = None
    taggingCompletedAt: Optional[datetime] = None
    taggingTagsWritten: Optional[list[str]] = None
    originalFilename: Optional[str] = None
    type: str
    mimeType: Optional[str] = None
    checksum: Optional[str] = None
    checksumMD5: Optional[str] = None
    fileSize: Optional[int] = None
    canvasWidth: Optional[int] = None
    canvasHeight: Optional[int] = None
    contentUrl: str = ""      # the viewing copy (WebP / mp4 / a document's first page) — for looking
    originalUrl: str = ""     # the retained original as uploaded — for opening, downloading and datasets (#309)
    originalProblem: str = "" # what is wrong with the original (post_original_problem.kind), e.g. 'encrypted'; '' if nothing
    candidateMatch: list[dict] = []  # a search that read candidates: the searched tags this post has only as a candidate (#403)
    thumbnailUrl: str = ""
    flags: list[str] = []
    tags: list[MicroTag] = []
    user: Optional[MicroUser] = None
    ownFavorite: bool = False
    tagCount: int = 0
    favoriteCount: int = 0
    pools: list[MicroPool] = []
    age: Optional[str] = None          # the owner's age check (#194): pending / child / not_child / unknown
