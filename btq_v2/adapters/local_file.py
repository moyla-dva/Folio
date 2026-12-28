from __future__ import annotations

import asyncio
import hashlib
import shutil
import subprocess
from pathlib import Path

from btq_v2.adapters.base import ResolvedItem, extract_episode_order, format_duration
from btq_v2.renderer import safe_filename


SUPPORTED_MEDIA_SUFFIXES = {".m4a", ".mp3", ".wav", ".flac", ".aac", ".ogg", ".opus", ".mp4", ".mov", ".mkv", ".webm"}
DIRECT_AUDIO_SUFFIXES = {".m4a", ".mp3", ".wav"}


def probe_duration_seconds(path: Path) -> float | None:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return None
    proc = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return None
    try:
        return float(proc.stdout.strip())
    except ValueError:
        return None


class LocalFileAdapter:
    """Ingests local audio/video files into the audio cache as clean .m4a."""

    async def ingest_file(self, source_path: Path, cache_dir: Path, original_name: str | None = None) -> tuple[ResolvedItem, Path]:
        return await asyncio.to_thread(self._ingest_sync, source_path, cache_dir, original_name)

    def _ingest_sync(self, source_path: Path, cache_dir: Path, original_name: str | None) -> tuple[ResolvedItem, Path]:
        if not source_path.is_file():
            raise FileNotFoundError(f"本地文件不存在：{source_path}")
        suffix = source_path.suffix.lower()
        if suffix not in SUPPORTED_MEDIA_SUFFIXES:
            raise ValueError(f"不支持的文件格式：{suffix}")

        display_name = original_name or source_path.name
        title = Path(display_name).stem.strip() or "本地音频"

        digest = hashlib.sha256()
        with source_path.open("rb") as f:
            while chunk := f.read(1024 * 1024):
                digest.update(chunk)
        short_hash = digest.hexdigest()[:12]
        external_id = f"local-{short_hash}"

        cache_dir.mkdir(parents=True, exist_ok=True)
        if suffix in DIRECT_AUDIO_SUFFIXES:
            target = cache_dir / f"{safe_filename(title, limit=80)}-{short_hash}{suffix}"
            if not target.exists() or not source_path.samefile(target):
                shutil.copy2(source_path, target)
        else:
            ffmpeg = shutil.which("ffmpeg")
            if not ffmpeg:
                raise RuntimeError("需要本机安装 ffmpeg 才能从视频中提取音频")
            target = cache_dir / f"{safe_filename(title, limit=80)}-{short_hash}.m4a"
            proc = subprocess.run(
                [ffmpeg, "-y", "-i", str(source_path), "-vn", "-c:a", "aac", "-b:a", "128k", str(target)],
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode != 0 or not target.is_file():
                raise RuntimeError(f"ffmpeg 提取音频失败：{proc.stderr[-240:]}")

        duration = probe_duration_seconds(target)
        item = ResolvedItem(
            external_id=external_id,
            title=title,
            source_url="",
            source_type="local",
            uploader="本地导入",
            duration_seconds=duration,
            duration_label=format_duration(duration),
            episode_order=extract_episode_order(title),
        )
        return item, target
