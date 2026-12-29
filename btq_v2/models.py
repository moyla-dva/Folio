from __future__ import annotations

from typing import Any, Literal
from pydantic import BaseModel, Field


ItemState = Literal[
    "discovered",
    "queued",
    "fetching_audio",
    "audio_ready",
    "transcribing",
    "rendering",
    "done",
    "failed",
]

RetentionPolicy = Literal["keep_all", "prune_after_transcript", "prune_after_30d"]
RenderFormat = Literal["md_clean", "md_timestamped", "txt_clean", "srt"]
SpeakerMode = Literal["single", "dual", "auto"]
SortMode = Literal["date_asc", "date_desc", "smart", "source"]


class CaptureRequest(BaseModel):
    url: str = Field(..., min_length=1)
    source_type: str = Field(default="auto")
    collection_id: int | None = None
    collection_name: str | None = None
    group_name: str | None = None
    auto_run: bool = True
    engine: str = Field(default="tingwu")


class CollectionCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    description: str = ""
    source_url: str | None = None
    source_type: str | None = None
    group_name: str = ""
    pinned: bool = False
    glossary_hints: str = ""
    speaker_mode: SpeakerMode = "single"


class CollectionUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = None
    source_url: str | None = None
    source_type: str | None = None
    group_name: str | None = None
    pinned: bool | None = None
    display_order: int | None = None
    sort_mode: SortMode | None = None
    glossary_hints: str | None = None
    speaker_mode: SpeakerMode | None = None


class CollectionReorderRequest(BaseModel):
    ordered_ids: list[int] = Field(..., min_length=1)
    group_name: str | None = None


class ItemActionRequest(BaseModel):
    item_ids: list[int] = Field(default_factory=list)
    engine: str = "tingwu"
    force: bool = False


class ItemMoveRequest(BaseModel):
    item_ids: list[int] = Field(..., min_length=1)
    target_collection_id: int


class ItemUpdateRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    episode_order: int | None = None


class ExportRequest(BaseModel):
    collection_id: int | None = None
    item_ids: list[int] | None = None
    mode: Literal["single_md", "folder_md", "folder_txt", "folder_srt"] = "folder_md"
    include_timestamps: bool = False
    include_speakers: bool = True
    merge_speakers: bool = True
    include_frontmatter: bool = True


class CookieSaveRequest(BaseModel):
    content: str = Field(..., min_length=1)


class SettingsUpdateRequest(BaseModel):
    output_dir: str | None = None
    audio_retention: RetentionPolicy | None = None
    default_engine: str | None = None
    download_concurrency: int | None = Field(default=None, ge=1, le=4)
    auto_export_md: bool | None = None
    llm_base_url: str | None = None
    llm_model: str | None = None
    llm_api_key: str | None = None


class SegmentUpdateRequest(BaseModel):
    text: str = Field(..., min_length=1)


class LlmTestRequest(BaseModel):
    base_url: str | None = None
    model: str | None = None
    api_key: str | None = None


class OpenPathRequest(BaseModel):
    target: Literal["output", "collection", "item_md", "item_audio", "runtime"] = "output"
    collection_id: int | None = None
    item_id: int | None = None
    reveal: bool = False


class TranscriptSegment(BaseModel):
    start: str | None = None
    end: str | None = None
    speaker: str | None = None
    text: str


class StructuredTranscript(BaseModel):
    version: int = 1
    engine: str = "tingwu"
    language: str = "zh"
    title: str = ""
    source_url: str = ""
    uploader: str = ""
    published_at: str = ""
    segments: list[TranscriptSegment] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
