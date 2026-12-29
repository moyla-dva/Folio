from __future__ import annotations

import json
import re
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from btq_v2.models import StructuredTranscript, TranscriptSegment


WORD_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
SPEAKER_LINE_RE = re.compile(
    r"^(?P<speaker>发言人\s*\d*|说话人\s*\d*|Speaker\s*\d*|[^:\s]{1,16})\s+(?P<time>\d{1,2}:\d{2}(?::\d{2})?)$"
)
DATE_LINE_RE = re.compile(r"^\d{4}年\d{1,2}月\d{1,2}日\s+\d{1,2}:\d{2}$")


def safe_filename(value: str | None, fallback: str = "untitled", limit: int = 100) -> str:
    text = (value or "").strip() or fallback
    text = re.sub(r"[\x00-\x1f/\\:*?\"<>|]+", "-", text)
    text = re.sub(r"\s+", " ", text).strip(" .-")
    return (text or fallback)[:limit]


def extract_docx_paragraphs(path: Path) -> list[str]:
    if not path.is_file():
        return []
    try:
        with zipfile.ZipFile(path) as archive:
            xml_bytes = archive.read("word/document.xml")
    except (OSError, KeyError, zipfile.BadZipFile):
        return []
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        return []

    paragraphs: list[str] = []
    for para in root.iter(f"{WORD_NS}p"):
        parts: list[str] = []
        for node in para.iter():
            if node.tag == f"{WORD_NS}t":
                parts.append(node.text or "")
            elif node.tag == f"{WORD_NS}tab":
                parts.append("\t")
            elif node.tag == f"{WORD_NS}br":
                parts.append("\n")
        text = "".join(parts).strip()
        if text:
            paragraphs.append(text)
    return paragraphs


def denoise_ghost_speakers(segments: list[TranscriptSegment]) -> list[TranscriptSegment]:
    """Remove phantom diarization speakers (short noise fragments) without losing a single character.

    Empirically, Tingwu's multi-speaker clustering on single-speaker talks splits brief interjections
    (avg 3–8 chars, max <= 18 chars, < 5% share) into a phantom speaker, whereas genuine co-hosts/guests
    have coherent turns (max >= 40 chars). Any minor speaker with max segment <= 25 chars and
    total char share < 8% (or <= 20 chars total) is merged back into its neighboring speaker.
    """
    if len(segments) <= 1:
        return list(segments)

    lengths_by_sp: dict[str, list[int]] = {}
    for seg in segments:
        if not seg.speaker:
            continue
        tlen = len((seg.text or "").strip())
        if tlen > 0:
            lengths_by_sp.setdefault(seg.speaker, []).append(tlen)

    if len(lengths_by_sp) <= 1:
        return list(segments)

    total_chars = sum(sum(v) for v in lengths_by_sp.values()) or 1
    ranked = sorted(lengths_by_sp.items(), key=lambda kv: sum(kv[1]), reverse=True)
    primary_speaker = ranked[0][0]

    ghost_speakers: set[str] = set()
    for sp, lens in ranked[1:]:
        sp_total = sum(lens)
        sp_max = max(lens)
        sp_share = sp_total / total_chars
        if sp_total <= 20 or (sp_max <= 25 and sp_share < 0.08):
            ghost_speakers.add(sp)

    if not ghost_speakers:
        return list(segments)

    cleaned: list[TranscriptSegment] = []
    for seg in segments:
        if seg.speaker in ghost_speakers:
            target_sp = cleaned[-1].speaker if (cleaned and cleaned[-1].speaker) else primary_speaker
            text = (seg.text or "").strip()
            # Re-attach tiny ripped-out fragments directly onto the previous paragraph of the same speaker
            if cleaned and cleaned[-1].speaker == target_sp and len(text) <= 25 and len(cleaned[-1].text) < 420:
                cleaned[-1] = TranscriptSegment(
                    start=cleaned[-1].start,
                    end=seg.end or seg.start or cleaned[-1].end,
                    speaker=target_sp,
                    text=f"{cleaned[-1].text}{text}",
                )
            else:
                cleaned.append(
                    TranscriptSegment(
                        start=seg.start,
                        end=seg.end,
                        speaker=target_sp,
                        text=seg.text,
                    )
                )
        else:
            cleaned.append(seg)

    return cleaned


def parse_tingwu_docx_to_ir(
    path: Path,
    *,
    title: str = "",
    source_url: str = "",
    uploader: str = "",
    published_at: str = "",
    engine: str = "tingwu",
) -> StructuredTranscript:
    paragraphs = extract_docx_paragraphs(path)
    segments: list[TranscriptSegment] = []
    current_speaker: str | None = None
    current_time: str | None = None

    for idx, raw_para in enumerate(paragraphs):
        lines = [line.strip() for line in raw_para.splitlines() if line.strip()]
        for line in lines:
            if idx == 0 and (line.endswith("_原文") or (title and line.startswith(title[:16]))):
                continue
            if idx <= 2 and DATE_LINE_RE.match(line):
                continue
            match = SPEAKER_LINE_RE.match(line)
            if match:
                current_speaker = re.sub(r"\s+", "", match.group("speaker"))
                current_time = match.group("time")
                continue
            segments.append(
                TranscriptSegment(
                    start=current_time,
                    speaker=current_speaker,
                    text=line,
                )
            )

    return StructuredTranscript(
        engine=engine,
        language="zh",
        title=title or path.stem,
        source_url=source_url,
        uploader=uploader,
        published_at=published_at,
        segments=denoise_ghost_speakers(segments),
        metadata={"source_docx": str(path)},
    )


def parse_plain_text_to_ir(
    text: str,
    *,
    title: str = "",
    source_url: str = "",
    uploader: str = "",
    published_at: str = "",
    engine: str = "whisper",
) -> StructuredTranscript:
    segments: list[TranscriptSegment] = []
    for block in re.split(r"\n{2,}", text.strip()):
        cleaned = block.strip()
        if cleaned:
            segments.append(TranscriptSegment(text=cleaned))
    return StructuredTranscript(
        engine=engine,
        language="zh",
        title=title,
        source_url=source_url,
        uploader=uploader,
        published_at=published_at,
        segments=segments,
    )


def save_ir(ir: StructuredTranscript, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(ir.model_dump_json(indent=2), encoding="utf-8")
    tmp.replace(path)
    return path


def load_ir(path: Path) -> StructuredTranscript | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return StructuredTranscript.model_validate(data)
    except Exception:
        return None


def _group_segments(segments: list[TranscriptSegment], merge_speakers: bool) -> list[TranscriptSegment]:
    if not merge_speakers:
        return segments
    merged: list[TranscriptSegment] = []
    for seg in segments:
        if merged and merged[-1].speaker == seg.speaker and len(merged[-1].text) < 420:
            merged[-1] = TranscriptSegment(
                start=merged[-1].start,
                end=seg.end or seg.start,
                speaker=merged[-1].speaker,
                text=f"{merged[-1].text}\n\n{seg.text}",
            )
        else:
            merged.append(seg)
    return merged


def ir_plain_text(ir: StructuredTranscript) -> str:
    return "\n\n".join(seg.text for seg in ir.segments if seg.text.strip())


def render_markdown(
    ir: StructuredTranscript,
    *,
    collection_name: str = "",
    external_id: str = "",
    include_frontmatter: bool = True,
    include_timestamps: bool = False,
    include_speakers: bool = False,
    merge_speakers: bool = True,
) -> str:
    lines: list[str] = []
    if include_frontmatter:
        def yaml_val(v: str) -> str:
            escaped = str(v or "").replace("\\", "\\\\").replace('"', '\\"')
            return f'"{escaped}"'

        lines.extend(
            [
                "---",
                f"title: {yaml_val(ir.title)}",
                f"collection: {yaml_val(collection_name)}",
                f"uploader: {yaml_val(ir.uploader)}",
                f"source_id: {yaml_val(external_id)}",
                f"source_url: {yaml_val(ir.source_url)}",
                f"published_at: {yaml_val(ir.published_at)}",
                f"engine: {yaml_val(ir.engine)}",
                f"char_count: {len(ir_plain_text(ir))}",
                "---",
                "",
            ]
        )

    lines.append(f"# {ir.title or '未命名文稿'}")
    lines.append("")

    denoised = denoise_ghost_speakers(ir.segments)
    grouped = _group_segments(denoised, merge_speakers=merge_speakers and not include_timestamps)
    unique_speakers = {seg.speaker for seg in grouped if seg.speaker}
    show_speaker = include_speakers and len(unique_speakers) > 1

    for seg in grouped:
        header_parts: list[str] = []
        if show_speaker and seg.speaker:
            header_parts.append(f"**{seg.speaker}**")
        if include_timestamps and seg.start:
            header_parts.append(f"`{seg.start}`")
        if header_parts:
            lines.append(" · ".join(header_parts))
        lines.append(seg.text)
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def render_txt(
    ir: StructuredTranscript,
    *,
    include_timestamps: bool = False,
    include_speakers: bool = False,
) -> str:
    lines: list[str] = [ir.title or "未命名文稿", ""]
    denoised = denoise_ghost_speakers(ir.segments)
    unique_speakers = {seg.speaker for seg in denoised if seg.speaker}
    show_speaker = include_speakers and len(unique_speakers) > 1
    for seg in denoised:
        prefix = []
        if show_speaker and seg.speaker:
            prefix.append(seg.speaker)
        if include_timestamps and seg.start:
            prefix.append(f"[{seg.start}]")
        if prefix:
            lines.append(" ".join(prefix))
        lines.append(seg.text)
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _to_srt_time(raw: str | None, fallback_sec: int) -> str:
    if raw:
        parts = [int(p) for p in raw.split(":") if p.isdigit()]
        if len(parts) == 2:
            h, m, s = 0, parts[0], parts[1]
            return f"{h:02d}:{m:02d}:{s:02d},000"
        if len(parts) == 3:
            h, m, s = parts
            return f"{h:02d}:{m:02d}:{s:02d},000"
    h, rem = divmod(fallback_sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d},000"


def render_srt(ir: StructuredTranscript) -> str:
    blocks: list[str] = []
    for idx, seg in enumerate(ir.segments, start=1):
        start = _to_srt_time(seg.start, (idx - 1) * 15)
        next_start = ir.segments[idx].start if idx < len(ir.segments) else None
        end = _to_srt_time(seg.end or next_start, idx * 15)
        blocks.append(f"{idx}\n{start} --> {end}\n{seg.text}\n")
    return "\n".join(blocks)


def write_clean_output_md(
    output_dir: Path,
    *,
    collection_name: str,
    item: dict[str, Any],
    ir: StructuredTranscript,
) -> Path:
    col_dir = output_dir / safe_filename(collection_name, fallback="未归类")
    col_dir.mkdir(parents=True, exist_ok=True)
    order = item.get("episode_order")
    if order is None:
        order = item.get("source_index")
    prefix = f"{int(order):02d}-" if isinstance(order, int) and order >= 0 else ""
    filename = safe_filename(f"{prefix}{item.get('title') or ir.title}", fallback=str(item.get("external_id") or "item"), limit=110) + ".md"
    target = col_dir / filename
    content = render_markdown(
        ir,
        collection_name=collection_name,
        external_id=str(item.get("external_id") or ""),
        include_frontmatter=True,
        include_timestamps=False,
        include_speakers=True,
        merge_speakers=True,
    )
    tmp = target.with_suffix(".tmp")
    tmp.write_text(content, encoding="utf-8")
    tmp.replace(target)
    return target
