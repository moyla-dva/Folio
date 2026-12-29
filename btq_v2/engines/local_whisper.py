from __future__ import annotations

import asyncio
import importlib.util
import shutil
from pathlib import Path
from typing import Callable

from btq_v2.engines.base import TranscriptionEngine
from btq_v2.models import StructuredTranscript, TranscriptSegment
from btq_v2.renderer import parse_plain_text_to_ir


class LocalWhisperEngine(TranscriptionEngine):
    """Optional offline transcription engine using mlx-whisper (Apple Silicon) or whisper CLI."""

    name = "local_whisper"

    def availability(self) -> dict[str, object]:
        has_mlx = importlib.util.find_spec("mlx_whisper") is not None
        has_cli = bool(shutil.which("mlx_whisper") or shutil.which("whisper"))
        return {
            "available": has_mlx or has_cli,
            "backend": "mlx_whisper" if has_mlx else ("cli" if has_cli else None),
            "install_hint": "uv pip install mlx-whisper 或 pip install mlx-whisper",
        }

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
        info = self.availability()
        if not info["available"]:
            raise RuntimeError(f"本机尚未安装本地 Whisper 引擎，可执行：{info['install_hint']}")

        if on_log:
            on_log(f"使用本地 {info['backend']} 离线转写：{audio_path.name}")
        if on_progress:
            on_progress(20)

        return await asyncio.to_thread(
            self._run_mlx_sync,
            audio_path,
            title,
            source_url,
            uploader,
            published_at,
        )

    def _run_mlx_sync(
        self,
        audio_path: Path,
        title: str,
        source_url: str,
        uploader: str,
        published_at: str,
    ) -> StructuredTranscript:
        import mlx_whisper  # type: ignore[import-not-found]

        result = mlx_whisper.transcribe(str(audio_path), language="zh")
        raw_segments = result.get("segments") or []
        segments: list[TranscriptSegment] = []
        for seg in raw_segments:
            text = str(seg.get("text") or "").strip()
            if not text:
                continue
            start_sec = int(float(seg.get("start") or 0))
            m, s = divmod(start_sec, 60)
            segments.append(TranscriptSegment(start=f"{m:02d}:{s:02d}", text=text))
        if not segments and result.get("text"):
            return parse_plain_text_to_ir(
                str(result["text"]),
                title=title,
                source_url=source_url,
                uploader=uploader,
                published_at=published_at,
                engine="local_whisper",
            )
        return StructuredTranscript(
            engine="local_whisper",
            language="zh",
            title=title,
            source_url=source_url,
            uploader=uploader,
            published_at=published_at,
            segments=segments,
        )
