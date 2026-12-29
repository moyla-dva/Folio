from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Callable

from btq_v2.models import StructuredTranscript


class TranscriptionEngine(ABC):
    name: str = "base"

    @abstractmethod
    async def transcribe(
        self,
        audio_path: Path,
        *,
        title: str,
        source_url: str = "",
        uploader: str = "",
        published_at: str = "",
        speaker_mode: str = "single",
        duration_seconds: float | None = None,
        resume_trans_id: str | None = None,
        resume_trans_age_seconds: float | None = None,
        on_trans_id: Callable[[str], None] | None = None,
        on_log: Callable[[str], None] | None = None,
        on_progress: Callable[[int], None] | None = None,
        is_cancelled: Callable[[], bool] | None = None,
    ) -> StructuredTranscript:
        raise NotImplementedError
