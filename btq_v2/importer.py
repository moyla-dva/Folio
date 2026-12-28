from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from btq_v2.adapters.base import extract_episode_order
from btq_v2.config import Settings
from btq_v2.db import Database
from btq_v2.renderer import (
    ir_plain_text,
    parse_tingwu_docx_to_ir,
    safe_filename,
    save_ir,
    write_clean_output_md,
)


def _format_published(record: dict[str, Any]) -> str:
    raw = str(record.get("published_at") or record.get("upload_date") or "").strip()
    if len(raw) == 8 and raw.isdigit():
        return f"{raw[:4]}-{raw[4:6]}-{raw[6:8]}"
    if len(raw) >= 10 and raw[4] == "-" and raw[7] == "-":
        return raw[:10]
    return raw


def _base_bvid(bvid: str) -> str:
    return bvid.split("_", 1)[0] if "_" in bvid else bvid


def import_from_v1_readonly(settings: Settings, db: Database, *, v1_dir: Path | None = None) -> dict[str, Any]:
    """Read-only importer from legacy B-TQ v1.

    Never modifies or deletes any file in v1_dir. Reads data/library.json and data/source-profiles.json,
    converts existing Tingwu .docx transcripts into Structured Transcript IR JSON, indexes full text
    into SQLite FTS5, and renders clean AI-ready Markdown files into V2's output/ directory.
    """
    source_root = (v1_dir or settings.legacy_v1_dir).expanduser().resolve()
    library_json = source_root / "data" / "library.json"
    profiles_json = source_root / "data" / "source-profiles.json"

    if not library_json.is_file():
        raise FileNotFoundError(f"未找到原 B-TQ 资料库索引：{library_json}")

    raw_records = json.loads(library_json.read_text(encoding="utf-8"))
    if not isinstance(raw_records, list):
        raise ValueError("原 library.json 格式不正确")

    profiles: dict[str, Any] = {}
    if profiles_json.is_file():
        try:
            loaded = json.loads(profiles_json.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                profiles = loaded
        except json.JSONDecodeError:
            pass

    output_dir_cfg = db.get_settings().get("output_dir")
    output_dir = Path(str(output_dir_cfg)).expanduser().resolve() if output_dir_cfg else settings.output_dir
    output_dir.mkdir(parents=True, exist_ok=True)

    # Deduplicate multipart items that share a single merged_transcript.path into one clean logical document
    logical_records: list[dict[str, Any]] = []
    seen_merged: set[str] = set()
    for rec in raw_records:
        if not isinstance(rec, dict):
            continue
        merged = rec.get("merged_transcript") if isinstance(rec.get("merged_transcript"), dict) else None
        merged_path = str(merged.get("path") or "").strip() if merged else ""
        if merged_path and Path(merged_path).is_file():
            if merged_path in seen_merged:
                continue
            seen_merged.add(merged_path)
            base_title = str(rec.get("title") or "合集音频").split(" - ", 1)[0].strip()
            base_id = _base_bvid(str(rec.get("bvid") or rec.get("key") or base_title))
            logical_records.append(
                {
                    **rec,
                    "title": base_title,
                    "bvid": base_id,
                    "_resolved_docx": merged_path,
                    "_is_merged": True,
                }
            )
            continue

        transcripts = [t for t in (rec.get("transcripts") or []) if isinstance(t, dict) and t.get("path")]
        docx_path = str(transcripts[0]["path"]) if transcripts else ""
        logical_records.append({**rec, "_resolved_docx": docx_path, "_is_merged": False})

    collections_imported: set[str] = set()
    imported_items = 0
    parsed_transcripts = 0
    total_chars = 0
    started = time.time()

    for rec in logical_records:
        folder = str(rec.get("favorite_folder") or "未归类").strip() or "未归类"
        prof = profiles.get(folder) if isinstance(profiles.get(folder), dict) else {}
        collection = db.ensure_collection(
            folder,
            slug=safe_filename(folder, fallback="collection"),
            source_url=str(prof.get("source_url") or ""),
            source_type=str(prof.get("source_type") or ("favorite" if prof.get("source_url") else "manual")),
            source_id=str(prof.get("id") or ""),
            uploader=str(prof.get("uploader") or rec.get("uploader") or ""),
        )
        collections_imported.add(folder)

        title = str(rec.get("title") or "未命名音频").strip()
        external_id = str(rec.get("bvid") or rec.get("key") or safe_filename(title)).strip()
        audio_file = str(rec.get("audio_file") or "").strip()
        audio_path = Path(audio_file) if audio_file else None
        audio_exists = bool(audio_path and audio_path.is_file())
        audio_size = audio_path.stat().st_size if audio_exists and audio_path else 0
        docx_str = str(rec.get("_resolved_docx") or "").strip()
        docx_path = Path(docx_str) if docx_str else None
        has_docx = bool(docx_path and docx_path.is_file())
        published = _format_published(rec)

        item, _ = db.upsert_item(
            collection["id"],
            external_id,
            {
                "source_type": "bilibili",
                "source_url": str(rec.get("url") or ""),
                "title": title,
                "uploader": str(rec.get("uploader") or ""),
                "duration_label": str(rec.get("duration_string") or "--:--"),
                "published_at": published,
                "episode_order": extract_episode_order(title),
                "source_index": rec.get("source_index") if isinstance(rec.get("source_index"), int) else None,
                "state": "done" if has_docx else ("audio_ready" if audio_exists else "discovered"),
                "progress": 100 if has_docx else (45 if audio_exists else 0),
                "audio_path": str(audio_path) if audio_exists else "",
                "audio_size_bytes": audio_size,
                "legacy_docx_path": str(docx_path) if has_docx else "",
                "transcript_engine": "tingwu" if has_docx else "",
            },
        )
        imported_items += 1

        if has_docx and docx_path:
            ir = parse_tingwu_docx_to_ir(
                docx_path,
                title=title,
                source_url=str(rec.get("url") or ""),
                uploader=str(rec.get("uploader") or ""),
                published_at=published,
                engine="tingwu",
            )
            ir_path = settings.transcripts_ir_dir / f"item-{item['id']}.json"
            save_ir(ir, ir_path)
            plain = ir_plain_text(ir)
            output_md = write_clean_output_md(
                output_dir,
                collection_name=collection["name"],
                item=item,
                ir=ir,
            )
            db.update_item(
                item["id"],
                {
                    "ir_path": str(ir_path),
                    "output_md_path": str(output_md),
                    "char_count": len(plain),
                    "state": "done",
                    "progress": 100,
                },
            )
            db.index_transcript_fts(
                item_id=item["id"],
                collection_name=collection["name"],
                title=title,
                uploader=str(rec.get("uploader") or ""),
                body=plain,
            )
            parsed_transcripts += 1
            total_chars += len(plain)

    return {
        "source_dir": str(source_root),
        "output_dir": str(output_dir),
        "collections_count": len(collections_imported),
        "items_imported": imported_items,
        "transcripts_parsed": parsed_transcripts,
        "total_chars": total_chars,
        "elapsed_seconds": round(time.time() - started, 2),
    }
