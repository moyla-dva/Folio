from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from btq_v2.adapters import LocalFileAdapter, MediaUrlAdapter
from btq_v2.config import Settings
from btq_v2.credentials import CredentialStore
from btq_v2.db import Database
from btq_v2.engines import LocalWhisperEngine, TingwuEngine
from btq_v2.events import EventBus
from btq_v2.models import ExportRequest, StructuredTranscript
from btq_v2.polisher import LlmPolisher
from btq_v2.renderer import (
    ir_plain_text,
    load_ir,
    render_markdown,
    render_srt,
    render_txt,
    safe_filename,
    save_ir,
    write_clean_output_md,
)


class PipelineManager:
    """Async state-machine pipeline for capture -> audio -> transcription -> clean output."""

    def __init__(
        self,
        settings: Settings,
        db: Database,
        events: EventBus,
        credentials: CredentialStore,
    ) -> None:
        self.settings = settings
        self.db = db
        self.events = events
        self.credentials = credentials
        self.url_adapter = MediaUrlAdapter(credentials)
        self.local_adapter = LocalFileAdapter()
        self.tingwu = TingwuEngine(
            credentials,
            chrome_profile_dir=settings.chrome_profile_dir,
            tmp_dir=settings.tmp_dir,
            cdp_port=settings.cdp_port,
        )
        self.whisper = LocalWhisperEngine()
        self.polisher = LlmPolisher()

        self._tasks: dict[str, asyncio.Task[Any]] = {}
        self._cancel_flags: set[str] = set()
        self._download_sem = asyncio.Semaphore(2)
        self._transcribe_sem = asyncio.Semaphore(1)
        self._polish_sem = asyncio.Semaphore(2)
        self._caffeinate_proc: subprocess.Popen[Any] | None = None

    def _sync_sleep_assertion(self) -> None:
        """Prevent macOS idle sleep while background jobs are running, auto-bound to server PID."""
        if sys.platform != "darwin":
            return
        if self._tasks:
            if self._caffeinate_proc is None or self._caffeinate_proc.poll() is not None:
                caff = shutil.which("caffeinate")
                if caff:
                    try:
                        self._caffeinate_proc = subprocess.Popen(
                            [caff, "-i", "-w", str(os.getpid())],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                        )
                    except OSError:
                        self._caffeinate_proc = None
        else:
            self._release_sleep_assertion()

    def _release_sleep_assertion(self) -> None:
        proc = self._caffeinate_proc
        self._caffeinate_proc = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def shutdown(self) -> None:
        self._release_sleep_assertion()

    def startup(self) -> None:
        interrupted = self.db.mark_interrupted_jobs()
        if interrupted:
            self.events.publish("jobs_changed", {"interrupted": interrupted})

    def _log(self, job_id: str, message: str, level: str = "info") -> None:
        self.db.append_job_log(job_id, message, level=level)
        self.events.publish("job_log", {"job_id": job_id, "level": level, "message": message})

    def _update_job(self, job_id: str, **changes: Any) -> dict[str, Any] | None:
        job = self.db.update_job(job_id, **changes)
        self.events.publish("jobs_changed", {"job_id": job_id, "status": changes.get("status")})
        return job

    def _update_item(self, item_id: int, **changes: Any) -> dict[str, Any] | None:
        item = self.db.update_item(item_id, changes)
        self.events.publish("items_changed", {"item_id": item_id, "state": changes.get("state")})
        return item

    def _output_dir(self) -> Path:
        configured = self.db.get_settings().get("output_dir")
        if configured:
            p = Path(str(configured)).expanduser().resolve()
            p.mkdir(parents=True, exist_ok=True)
            return p
        self.settings.output_dir.mkdir(parents=True, exist_ok=True)
        return self.settings.output_dir

    # ---------- Capture & Sync ----------
    async def capture_url(
        self,
        *,
        url: str,
        source_type: str = "auto",
        collection_id: int | None = None,
        collection_name: str | None = None,
        group_name: str | None = None,
        auto_run: bool = True,
        engine: str = "tingwu",
    ) -> dict[str, Any]:
        resolved = await self.url_adapter.resolve(url, source_type=source_type)

        if collection_id is not None:
            collection = self.db.get_collection(collection_id)
            if not collection:
                raise ValueError("目标合集不存在")
        else:
            target_name = (collection_name or "").strip() or (
                resolved.title if len(resolved.items) > 1 else "收件箱"
            )
            inferred_uploader = (group_name or "").strip() or resolved.uploader or next(
                (entry.uploader for entry in resolved.items if entry.uploader),
                "",
            )
            collection = self.db.ensure_collection(
                target_name,
                slug=safe_filename(target_name, fallback="inbox"),
                source_url=resolved.source_url if len(resolved.items) > 1 else "",
                source_type=resolved.source_type if len(resolved.items) > 1 else "manual",
                source_id=resolved.source_id if len(resolved.items) > 1 else "",
                uploader=inferred_uploader,
                group_name=(group_name or "").strip() or inferred_uploader,
            )

        if len(resolved.items) > 1 and collection.get("source_url"):
            self.db.update_collection(collection["id"], {"last_synced_at": time.time()})

        created_ids: list[int] = []
        existing_ids: list[int] = []
        pruned_skipped = 0
        already_done_elsewhere = 0
        runnable_ids: list[int] = []

        all_done_ext_ids = {
            str(r["external_id"]).split("_")[0]
            for r in self.db.list_items()
            if r.get("state") == "done" and r.get("external_id")
        }

        for entry in resolved.items:
            existing = self.db.get_item_by_external_id(collection["id"], entry.external_id)
            if existing:
                existing_ids.append(existing["id"])
                if existing["state"] == "done" and existing["audio_pruned"]:
                    pruned_skipped += 1
                    continue
                if existing["state"] != "done":
                    runnable_ids.append(existing["id"])
                continue

            base_ext = entry.external_id.split("_")[0]
            if base_ext in all_done_ext_ids:
                already_done_elsewhere += 1
                continue

            item, _ = self.db.upsert_item(
                collection["id"],
                entry.external_id,
                {
                    "source_type": entry.source_type,
                    "source_url": entry.source_url,
                    "title": entry.title,
                    "uploader": entry.uploader,
                    "duration_seconds": entry.duration_seconds,
                    "duration_label": entry.duration_label,
                    "published_at": entry.published_at,
                    "episode_order": entry.episode_order,
                    "source_index": entry.source_index,
                    "playlist_item": entry.playlist_item,
                    "state": "discovered",
                },
            )
            created_ids.append(item["id"])
            runnable_ids.append(item["id"])

        self.events.publish("collections_changed", {"collection_id": collection["id"]})
        self.events.publish("items_changed", {"collection_id": collection["id"]})

        jobs: list[dict[str, Any]] = []
        if auto_run and runnable_ids:
            jobs = self.enqueue_items(runnable_ids, engine=engine)

        return {
            "collection": self.db.get_collection(collection["id"]),
            "resolved_count": len(resolved.items),
            "new_count": len(created_ids),
            "existing_count": len(existing_ids),
            "pruned_skipped": pruned_skipped,
            "already_done_elsewhere": already_done_elsewhere,
            "queued_jobs": len(jobs),
        }

    async def sync_collection(self, collection_id: int, *, auto_run: bool = False, engine: str = "tingwu") -> dict[str, Any]:
        col = self.db.get_collection(collection_id)
        if not col:
            raise ValueError("合集不存在")
        if not col.get("source_url"):
            raise ValueError("该合集尚未绑定外部来源链接，请先在合集设置中补充来源 URL")
        return await self.capture_url(
            url=col["source_url"],
            source_type=col.get("source_type") or "auto",
            collection_id=collection_id,
            auto_run=auto_run,
            engine=engine,
        )

    async def ingest_local_file(
        self,
        *,
        temp_path: Path,
        original_name: str,
        collection_id: int | None = None,
        collection_name: str | None = None,
        auto_run: bool = True,
        engine: str = "tingwu",
    ) -> dict[str, Any]:
        if collection_id is not None:
            collection = self.db.get_collection(collection_id)
            if not collection:
                raise ValueError("目标合集不存在")
        else:
            target_name = (collection_name or "").strip() or "本地导入"
            collection = self.db.ensure_collection(
                target_name,
                slug=safe_filename(target_name, fallback="local"),
                source_type="local",
                uploader="本地导入",
            )

        cache_subdir = self.settings.audio_cache_dir / safe_filename(collection["name"], fallback="local")
        resolved_item, audio_path = await self.local_adapter.ingest_file(temp_path, cache_subdir, original_name)

        item, _ = self.db.upsert_item(
            collection["id"],
            resolved_item.external_id,
            {
                "source_type": "local",
                "title": resolved_item.title,
                "uploader": resolved_item.uploader,
                "duration_seconds": resolved_item.duration_seconds,
                "duration_label": resolved_item.duration_label,
                "episode_order": resolved_item.episode_order,
                "state": "audio_ready",
                "progress": 40,
                "audio_path": str(audio_path),
                "audio_pruned": 0,
                "audio_size_bytes": audio_path.stat().st_size,
            },
        )
        self.events.publish("collections_changed", {"collection_id": collection["id"]})
        self.events.publish("items_changed", {"item_id": item["id"]})

        jobs: list[dict[str, Any]] = []
        if auto_run:
            jobs = self.enqueue_items([item["id"]], engine=engine)

        return {"collection": collection, "item": item, "queued_jobs": len(jobs)}

    # ---------- Execution Queue ----------
    def enqueue_items(self, item_ids: list[int], *, engine: str = "tingwu", force: bool = False) -> list[dict[str, Any]]:
        created_jobs: list[dict[str, Any]] = []
        for item_id in item_ids:
            item = self.db.get_item(item_id)
            if not item:
                continue
            if item["state"] == "done" and not force:
                continue
            if item["state"] in {"queued", "fetching_audio", "transcribing", "rendering"}:
                continue

            prev_err = str(item.get("error_message") or "")
            stale_cloud_err = any(k in prev_err for k in ("超时", "状态码 4", "转写失败"))
            item_updates: dict[str, Any] = {"state": "queued", "progress": 0, "error_message": ""}
            if force or stale_cloud_err:
                item_updates["tingwu_trans_id"] = ""

            job_id = uuid.uuid4().hex[:12]
            job = self.db.create_job(
                job_id,
                kind="pipeline",
                title=item["title"],
                collection_id=item["collection_id"],
                item_id=item_id,
                meta={"engine": engine, "force": force},
            )
            self._update_item(item_id, **item_updates)
            self._log(job_id, f"任务入队（引擎：{engine}）")
            task = asyncio.create_task(self._run_item_pipeline(job_id, item_id, engine=engine, force=force))
            self._tasks[job_id] = task
            created_jobs.append(job)
        self._sync_sleep_assertion()
        return created_jobs

    def cancel_job(self, job_id: str) -> dict[str, Any] | None:
        self._cancel_flags.add(job_id)
        task = self._tasks.get(job_id)
        if task and not task.done():
            task.cancel()
        job = self.db.get_job(job_id, include_logs=False)
        if job and job["status"] in {"queued", "running"}:
            self._log(job_id, "已收到取消指令", level="warn")
            job = self._update_job(job_id, status="cancelled", stage="cancelled", finished_at=time.time())
            if job and job.get("item_id"):
                item = self.db.get_item(job["item_id"])
                if item:
                    fallback = "audio_ready" if (item.get("audio_path") and Path(item["audio_path"]).is_file()) else "discovered"
                    self._update_item(item["id"], state=fallback, error_message="任务已取消")
        return job

    def retry_job(self, job_id: str) -> dict[str, Any]:
        job = self.db.get_job(job_id, include_logs=False)
        if not job or not job.get("item_id"):
            raise ValueError("该任务无法重试（缺少关联条目）")
        if job.get("kind") == "polish":
            return self.enqueue_polish(int(job["item_id"]))
        engine = str((job.get("meta") or {}).get("engine") or "tingwu")
        force = bool((job.get("meta") or {}).get("force", False))
        jobs = self.enqueue_items([int(job["item_id"])], engine=engine, force=force)
        if not jobs:
            raise ValueError("条目已在队列中或已完成")
        return jobs[0]

    def enqueue_polish(self, item_id: int) -> dict[str, Any]:
        item = self.db.get_item(item_id)
        if not item:
            raise ValueError("条目不存在")
        ir_path = Path(item["ir_path"]) if item.get("ir_path") else None
        if not ir_path or not ir_path.is_file():
            raise ValueError("该条目还没有原始文稿，无法精校")

        app_cfg = self.db.get_settings()
        base_url = str(app_cfg.get("llm_base_url") or "").strip()
        model = str(app_cfg.get("llm_model") or "").strip()
        api_key = self.credentials.load_llm_api_key()
        if not base_url or not model or not api_key:
            raise ValueError("请先在「设置 → AI 无损精校模型」中配置 Base URL、模型名与 API Key")

        job_id = uuid.uuid4().hex[:12]
        job = self.db.create_job(
            job_id,
            kind="polish",
            title=f"AI 精校 · {item['title']}",
            collection_id=item["collection_id"],
            item_id=item_id,
            meta={"model": model},
        )
        self._log(job_id, f"精校任务入队（模型：{model}）")
        task = asyncio.create_task(self._run_polish_job(job_id, item_id, base_url=base_url, api_key=api_key, model=model))
        self._tasks[job_id] = task
        self._sync_sleep_assertion()
        return job

    async def _run_polish_job(
        self,
        job_id: str,
        item_id: int,
        *,
        base_url: str,
        api_key: str,
        model: str,
    ) -> None:
        try:
            async with self._polish_sem:
                if self._is_cancelled(job_id):
                    raise asyncio.CancelledError()
                self._update_job(job_id, status="running", stage="polishing", progress=5)
                item = self.db.get_item(item_id)
                if not item or not item.get("ir_path"):
                    raise RuntimeError("未找到原始文稿 IR")
                raw_ir = load_ir(Path(item["ir_path"]))
                if not raw_ir:
                    raise RuntimeError("原始文稿 IR 解析失败")

                polished_ir, stats = await self.polisher.polish_transcript(
                    raw_ir,
                    base_url=base_url,
                    api_key=api_key,
                    model=model,
                    collection_name=item.get("collection_name") or "",
                    glossary_hints=item.get("collection_glossary_hints") or "",
                    on_log=lambda m: self._log(job_id, m),
                    on_progress=lambda p: self._update_job(job_id, progress=p),
                    is_cancelled=lambda: self._is_cancelled(job_id),
                )

                polished_path = self.settings.transcripts_ir_dir / f"item-{item_id}.polished.json"
                save_ir(polished_ir, polished_path)
                plain = ir_plain_text(polished_ir)
                output_md = write_clean_output_md(
                    self._output_dir(),
                    collection_name=item["collection_name"],
                    item=item,
                    ir=polished_ir,
                )
                self.db.index_transcript_fts(
                    item_id=item_id,
                    collection_name=item["collection_name"],
                    title=item["title"],
                    uploader=item.get("uploader") or "",
                    body=plain,
                )
                self._update_item(
                    item_id,
                    polished_ir_path=str(polished_path),
                    polished_model=model,
                    polished_at=time.time(),
                    output_md_path=str(output_md),
                    char_count=len(plain),
                )
                self._log(
                    job_id,
                    f"精校完成！共修正 {stats['changed_segments']} 处段落"
                    + (f"（护栏保留 {stats['fallback_chunks']} 块原文）" if stats["fallback_chunks"] else ""),
                )
                self._update_job(job_id, status="completed", stage="completed", progress=100, finished_at=time.time())
                self.events.publish("collections_changed", {"collection_id": item["collection_id"]})
        except asyncio.CancelledError:
            self._log(job_id, "精校任务已取消", level="warn")
            self._update_job(job_id, status="cancelled", stage="cancelled", finished_at=time.time())
        except Exception as exc:
            detail = str(exc).strip()
            msg = f"{type(exc).__name__}: {detail}" if detail and type(exc).__name__ not in detail else (detail or f"{type(exc).__name__}（网络或接口异常）")
            self._log(job_id, f"精校失败：{msg}", level="error")
            self._update_job(job_id, status="failed", stage="failed", error_message=msg, finished_at=time.time())
        finally:
            self._tasks.pop(job_id, None)
            self._cancel_flags.discard(job_id)
            self._sync_sleep_assertion()

    def _is_cancelled(self, job_id: str) -> bool:
        return job_id in self._cancel_flags

    async def _run_item_pipeline(self, job_id: str, item_id: int, *, engine: str, force: bool) -> None:
        try:
            item = self.db.get_item(item_id)
            if not item:
                raise RuntimeError("条目不存在")

            # Step 1: Ensure local audio exists
            audio_path = Path(item["audio_path"]) if item.get("audio_path") else None
            if not audio_path or not audio_path.is_file():
                if not item.get("source_url"):
                    raise RuntimeError("缺少音频文件且没有外部来源链接，无法拉取")
                async with self._download_sem:
                    if self._is_cancelled(job_id):
                        raise asyncio.CancelledError()
                    self._update_job(job_id, status="running", stage="fetching_audio", progress=10)
                    self._update_item(item_id, state="fetching_audio", progress=5)
                    self._log(job_id, f"开始下载音频：{item['source_url']}")
                    cache_dir = self.settings.audio_cache_dir / safe_filename(item["collection_name"], fallback="inbox")

                    def on_dl_progress(pct: int) -> None:
                        self._update_item(item_id, progress=int(pct * 0.4))
                        self._update_job(job_id, progress=10 + int(pct * 0.35))

                    audio_path = await self.url_adapter.download_audio(
                        url=item["source_url"],
                        external_id=item["external_id"],
                        title=item["title"],
                        dest_dir=cache_dir,
                        playlist_item=item.get("playlist_item"),
                        on_progress=on_dl_progress,
                        is_cancelled=lambda: self._is_cancelled(job_id),
                    )
                    size_bytes = audio_path.stat().st_size
                    self._update_item(
                        item_id,
                        state="audio_ready",
                        progress=45,
                        audio_path=str(audio_path),
                        audio_pruned=0,
                        audio_size_bytes=size_bytes,
                    )
                    self._log(job_id, f"音频就绪：{audio_path.name} ({size_bytes / 1024 / 1024:.1f} MB)")

            # Step 2: Transcribe to Structured Transcript IR
            async with self._transcribe_sem:
                if self._is_cancelled(job_id):
                    raise asyncio.CancelledError()
                self._update_job(job_id, status="running", stage="transcribing", progress=48)
                self._update_item(item_id, state="transcribing", progress=48)
                transcriber = self.whisper if engine == "local_whisper" else self.tingwu
                self._log(job_id, f"进入转录阶段（引擎：{transcriber.name}）")

                def on_tr_progress(pct: int) -> None:
                    overall = 48 + int(pct * 0.45)
                    self._update_item(item_id, progress=overall)
                    self._update_job(job_id, progress=overall)

                col_meta = self.db.get_collection(item["collection_id"]) or {}
                speaker_mode = str(col_meta.get("speaker_mode") or "single")
                resume_tid = None if force else (str(item.get("tingwu_trans_id") or "").strip() or None)

                ir: StructuredTranscript = await transcriber.transcribe(
                    audio_path,
                    title=item["title"],
                    source_url=item.get("source_url") or "",
                    uploader=item.get("uploader") or "",
                    published_at=item.get("published_at") or "",
                    speaker_mode=speaker_mode,
                    duration_seconds=item.get("duration_seconds"),
                    resume_trans_id=resume_tid,
                    on_trans_id=lambda tid: self._update_item(item_id, tingwu_trans_id=tid),
                    on_log=lambda m: self._log(job_id, m),
                    on_progress=on_tr_progress,
                    is_cancelled=lambda: self._is_cancelled(job_id),
                )

            # Step 3: Persist IR + Render Clean Output MD + Index FTS5
            self._update_job(job_id, stage="rendering", progress=94)
            self._update_item(item_id, state="rendering", progress=94)
            ir_path = self.settings.transcripts_ir_dir / f"item-{item_id}.json"
            save_ir(ir, ir_path)

            plain = ir_plain_text(ir)
            output_md = write_clean_output_md(
                self._output_dir(),
                collection_name=item["collection_name"],
                item=item,
                ir=ir,
            )
            self.db.index_transcript_fts(
                item_id=item_id,
                collection_name=item["collection_name"],
                title=item["title"],
                uploader=item.get("uploader") or "",
                body=plain,
            )

            # Step 4: Optional auto-prune audio cache
            retention = self.db.get_settings().get("audio_retention", "keep_all")
            pruned_flag = 0
            if retention == "prune_after_transcript" and audio_path.is_file():
                try:
                    # Only prune files inside V2's own audio_cache_dir (never touch legacy V1 audio files!)
                    if audio_path.resolve().is_relative_to(self.settings.audio_cache_dir.resolve()):
                        audio_path.unlink(missing_ok=True)
                        pruned_flag = 1
                        self._log(job_id, "已按保留策略清理临时音频缓存，保留完整文稿")
                except OSError:
                    pass

            self._update_item(
                item_id,
                state="done",
                progress=100,
                error_message="",
                ir_path=str(ir_path),
                output_md_path=str(output_md),
                transcript_engine=engine,
                tingwu_trans_id="",
                char_count=len(plain),
                audio_pruned=pruned_flag,
            )
            self._log(job_id, f"完成！已生成干净 Markdown：{output_md.name}（{len(plain)} 字）")
            self._update_job(job_id, status="completed", stage="completed", progress=100, finished_at=time.time())
            self.events.publish("collections_changed", {"collection_id": item["collection_id"]})

        except asyncio.CancelledError:
            self._log(job_id, "任务已中止", level="warn")
            self._update_job(job_id, status="cancelled", stage="cancelled", finished_at=time.time())
            item = self.db.get_item(item_id)
            if item and item["state"] != "done":
                fallback = "audio_ready" if (item.get("audio_path") and Path(item["audio_path"]).is_file()) else "discovered"
                self._update_item(item_id, state=fallback, error_message="任务已取消")
        except Exception as exc:
            detail = str(exc).strip()
            msg = f"{type(exc).__name__}: {detail}" if detail and type(exc).__name__ not in detail else (detail or f"{type(exc).__name__}（网络超时或连接中断）")
            self._log(job_id, f"失败：{msg}", level="error")
            self._update_job(job_id, status="failed", stage="failed", error_message=msg, finished_at=time.time())
            self._update_item(item_id, state="failed", error_message=msg)
        finally:
            self._tasks.pop(job_id, None)
            self._cancel_flags.discard(job_id)
            self._sync_sleep_assertion()

    # ---------- Maintenance & Export ----------
    def prune_audio_for_items(self, item_ids: list[int]) -> dict[str, Any]:
        pruned_count = 0
        freed_bytes = 0
        skipped_legacy = 0
        for item_id in item_ids:
            item = self.db.get_item(item_id)
            if not item or item["state"] != "done" or not item.get("audio_path"):
                continue
            path = Path(item["audio_path"])
            if not path.is_file():
                self._update_item(item_id, audio_pruned=1, audio_size_bytes=0)
                pruned_count += 1
                continue
            # Safety guard: NEVER delete audio files living inside legacy V1 directory
            if path.resolve().is_relative_to(self.settings.legacy_v1_dir.resolve()):
                self._update_item(item_id, audio_pruned=1)
                skipped_legacy += 1
                continue
            size = path.stat().st_size
            path.unlink(missing_ok=True)
            self._update_item(item_id, audio_pruned=1, audio_size_bytes=0)
            pruned_count += 1
            freed_bytes += size
        self.events.publish("collections_changed", {})
        return {"pruned_count": pruned_count, "freed_bytes": freed_bytes, "skipped_legacy": skipped_legacy}

    @staticmethod
    def _best_ir_path(item: dict[str, Any]) -> Path | None:
        for field in ("polished_ir_path", "ir_path"):
            val = str(item.get(field) or "").strip()
            if val and Path(val).is_file():
                return Path(val)
        return None

    def export_bundle(self, req: ExportRequest) -> dict[str, Any]:
        if req.item_ids:
            items = [i for iid in req.item_ids if (i := self.db.get_item(iid))]
        else:
            items = self.db.list_items(collection_id=req.collection_id)

        done_items = [i for i in items if self._best_ir_path(i) is not None]
        if not done_items:
            raise ValueError("没有可导出的已完成文稿")

        col_name = "全部合集"
        if req.collection_id is not None:
            col = self.db.get_collection(req.collection_id)
            if col:
                col_name = col["name"]

        exports_root = self._output_dir() / "_exports"
        exports_root.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")

        if req.mode == "single_md":
            target = exports_root / f"{safe_filename(col_name)}-{stamp}.md"
            parts: list[str] = [
                f"# {col_name} — 文稿合集",
                "",
                f"- 导出时间：{time.strftime('%Y-%m-%d %H:%M:%S')}",
                f"- 篇数：{len(done_items)}",
                "",
                "---",
                "",
            ]
            total_chars = 0
            for item in done_items:
                best = self._best_ir_path(item)
                ir = load_ir(best) if best else None
                if not ir:
                    continue
                md = render_markdown(
                    ir,
                    collection_name=item["collection_name"],
                    external_id=item["external_id"],
                    include_frontmatter=False,
                    include_timestamps=req.include_timestamps,
                    include_speakers=req.include_speakers,
                    merge_speakers=req.merge_speakers,
                )
                total_chars += len(md)
                parts.append(md)
                parts.append("\n---\n")
            target.write_text("\n".join(parts), encoding="utf-8")
            return {
                "path": str(target),
                "mode": req.mode,
                "item_count": len(done_items),
                "total_chars": total_chars,
            }

        ext_map = {"folder_md": ".md", "folder_txt": ".txt", "folder_srt": ".srt"}
        ext = ext_map[req.mode]
        bundle_dir = exports_root / f"{safe_filename(col_name)}-{req.mode}-{stamp}"
        bundle_dir.mkdir(parents=True, exist_ok=True)
        total_chars = 0
        written = 0
        for idx, item in enumerate(done_items, start=1):
            best = self._best_ir_path(item)
            ir = load_ir(best) if best else None
            if not ir:
                continue
            order = item.get("episode_order") or item.get("source_index") or idx
            fname = safe_filename(f"{int(order):02d}-{item['title']}", fallback=item["external_id"], limit=110) + ext
            if req.mode == "folder_md":
                text = render_markdown(
                    ir,
                    collection_name=item["collection_name"],
                    external_id=item["external_id"],
                    include_frontmatter=req.include_frontmatter,
                    include_timestamps=req.include_timestamps,
                    include_speakers=req.include_speakers,
                    merge_speakers=req.merge_speakers,
                )
            elif req.mode == "folder_txt":
                text = render_txt(
                    ir,
                    include_timestamps=req.include_timestamps,
                    include_speakers=req.include_speakers,
                )
            else:
                text = render_srt(ir)
            (bundle_dir / fname).write_text(text, encoding="utf-8")
            total_chars += len(text)
            written += 1

        return {
            "path": str(bundle_dir),
            "mode": req.mode,
            "item_count": written,
            "total_chars": total_chars,
        }
