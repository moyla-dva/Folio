from __future__ import annotations

import asyncio
import importlib.util
import shutil
import subprocess
import sys
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from btq_v2 import __version__
from btq_v2.bilibili_auth import BilibiliAuthError, BilibiliAuthService
from btq_v2.config import Settings, load_settings
from btq_v2.credentials import CredentialStore
from btq_v2.db import Database
from btq_v2.engines.tingwu import CHROME_PATH, TingwuAuthError
from btq_v2.events import EventBus
from btq_v2.importer import import_from_v1_readonly
from btq_v2.models import (
    CaptureRequest,
    CollectionCreateRequest,
    CollectionReorderRequest,
    CollectionUpdateRequest,
    CookieSaveRequest,
    ExportRequest,
    ItemActionRequest,
    ItemMoveRequest,
    ItemUpdateRequest,
    LlmTestRequest,
    OpenPathRequest,
    SegmentUpdateRequest,
    SettingsUpdateRequest,
)
from btq_v2.pipeline import PipelineManager
from btq_v2.polisher import compute_segment_diffs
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


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or load_settings()
    db = Database(cfg.db_path)
    events = EventBus()
    credentials = CredentialStore(cfg.runtime_dir)
    pipeline = PipelineManager(cfg, db, events, credentials)
    bili_auth = BilibiliAuthService(
        credentials,
        chrome_profile_dir=cfg.chrome_profile_dir,
        cdp_port=cfg.cdp_port,
    )

    allowed_origins = {
        f"http://127.0.0.1:{cfg.port}",
        f"http://localhost:{cfg.port}",
    }

    shutdown_event = asyncio.Event()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        pipeline.startup()
        try:
            yield
        finally:
            shutdown_event.set()
            pipeline.shutdown()
            events.publish("server_shutdown", {})

    app = FastAPI(title="声笺 · Folio", version=__version__, lifespan=lifespan)
    app.state.settings = cfg
    app.state.db = db
    app.state.events = events
    app.state.credentials = credentials
    app.state.pipeline = pipeline

    @app.middleware("http")
    async def local_security_middleware(request: Request, call_next):
        origin = request.headers.get("origin")
        sec_fetch_site = request.headers.get("sec-fetch-site")

        # Block cross-site requests from arbitrary third-party websites
        if request.url.path.startswith("/api/"):
            if sec_fetch_site == "cross-site":
                return JSONResponse({"error": "禁止跨站访问本地 B-TQ 接口"}, status_code=403)
            if origin and origin not in allowed_origins:
                return JSONResponse({"error": "不允许的 Origin 来源"}, status_code=403)

        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        if origin and origin in allowed_origins:
            response.headers["Access-Control-Allow-Origin"] = origin
            response.headers["Vary"] = "Origin"
        return response

    # ---------- Health & Diagnostics ----------
    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        stats = db.summary_stats()
        tingwu_auth = pipeline.tingwu.auth_status()
        exp_ts = tingwu_auth.get("earliest_cookie_expires_at")
        days_left: int | None = None
        if isinstance(exp_ts, (int, float)) and exp_ts > 0:
            import math
            import time as _time

            days_left = math.ceil((float(exp_ts) - _time.time()) / 86400.0)
        return {
            "ok": True,
            "version": __version__,
            "port": cfg.port,
            "summary": stats,
            "tingwu_connected": bool(tingwu_auth.get("valid")),
            "tingwu_days_left": days_left,
        }

    @app.get("/api/status")
    async def status() -> dict[str, Any]:
        app_cfg = db.get_settings()
        output_dir = str(app_cfg.get("output_dir") or cfg.output_dir)
        bili_cookie = credentials.load_bilibili_cookie()
        llm_key = credentials.load_llm_api_key()
        masked_key = f"••••{llm_key[-4:]}" if llm_key and len(llm_key) >= 4 else ("已保存" if llm_key else "")
        return {
            "version": __version__,
            "host": cfg.host,
            "port": cfg.port,
            "output_dir": output_dir,
            "runtime_dir": str(cfg.runtime_dir),
            "legacy_v1_dir": str(cfg.legacy_v1_dir),
            "legacy_v1_present": (cfg.legacy_v1_dir / "data" / "library.json").is_file(),
            "legacy_v1_tingwu_auth_present": (cfg.legacy_v1_dir / "data" / "tingwu-auth.json").is_file(),
            "settings": app_cfg,
            "summary": db.summary_stats(),
            "environment": {
                "python": sys.version.split()[0],
                "yt_dlp_sdk": importlib.util.find_spec("yt_dlp") is not None,
                "yt_dlp_cli": bool(shutil.which("yt-dlp")),
                "ffmpeg": bool(shutil.which("ffmpeg")),
                "chrome": CHROME_PATH.is_file(),
                "local_whisper": pipeline.whisper.availability(),
            },
            "auth": {
                "tingwu": pipeline.tingwu.auth_status(),
                "bilibili": {
                    "present": bool(bili_cookie),
                    "size": len(bili_cookie.encode("utf-8")) if bili_cookie else 0,
                    "storage": credentials.backend_for("bilibili_cookies"),
                },
                "llm": {
                    "configured": bool(llm_key and app_cfg.get("llm_base_url") and app_cfg.get("llm_model")),
                    "api_key_present": bool(llm_key),
                    "api_key_masked": masked_key,
                    "base_url": app_cfg.get("llm_base_url") or "",
                    "model": app_cfg.get("llm_model") or "",
                    "storage": credentials.backend_for("llm_api_key"),
                },
            },
        }

    @app.patch("/api/settings")
    async def update_settings(req: SettingsUpdateRequest) -> dict[str, Any]:
        updates = req.model_dump(exclude_none=True)
        raw_api_key = updates.pop("llm_api_key", None)
        if isinstance(raw_api_key, str) and raw_api_key.strip():
            credentials.save_llm_api_key(raw_api_key.strip())
        if "output_dir" in updates:
            resolved = Path(str(updates["output_dir"])).expanduser().resolve()
            resolved.mkdir(parents=True, exist_ok=True)
            updates["output_dir"] = str(resolved)
        saved = db.set_settings(updates)
        events.publish("settings_changed", saved)
        return {"settings": saved}

    @app.delete("/api/auth/llm")
    async def clear_llm_key() -> dict[str, Any]:
        credentials.clear_llm_api_key()
        events.publish("auth_changed", {"provider": "llm"})
        return {"cleared": True}

    @app.post("/api/llm/test")
    async def test_llm_connection(req: LlmTestRequest) -> dict[str, Any]:
        app_cfg = db.get_settings()
        base_url = (req.base_url or app_cfg.get("llm_base_url") or "").strip()
        model = (req.model or app_cfg.get("llm_model") or "").strip()
        api_key = (req.api_key or credentials.load_llm_api_key() or "").strip()
        try:
            return await pipeline.polisher.test_connection(base_url=base_url, api_key=api_key, model=model)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # ---------- SSE Real-time Stream ----------
    @app.get("/api/events")
    async def stream_events(request: Request) -> StreamingResponse:
        queue = events.subscribe()

        async def generator():
            try:
                yield events.format_sse({"type": "connected", "version": 0, "payload": {"version": __version__}})
                while not shutdown_event.is_set():
                    if await request.is_disconnected():
                        break
                    try:
                        evt = await asyncio.wait_for(queue.get(), timeout=15.0)
                        if evt.get("type") == "server_shutdown":
                            break
                        yield events.format_sse(evt)
                    except asyncio.TimeoutError:
                        if shutdown_event.is_set():
                            break
                        yield ": heartbeat\n\n"
            finally:
                events.unsubscribe(queue)

        return StreamingResponse(
            generator(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
        )

    # ---------- Collections ----------
    @app.get("/api/collections")
    async def list_collections() -> dict[str, Any]:
        return {"collections": db.list_collections()}

    @app.post("/api/collections")
    async def create_collection(req: CollectionCreateRequest) -> dict[str, Any]:
        name = req.name.strip()
        col = db.ensure_collection(
            name,
            slug=safe_filename(name, fallback="collection"),
            description=req.description,
            source_url=(req.source_url or "").strip(),
            source_type=(req.source_type or ("favorite" if req.source_url else "manual")).strip(),
            group_name=req.group_name.strip(),
        )
        extra: dict[str, Any] = {}
        if req.glossary_hints.strip():
            extra["glossary_hints"] = req.glossary_hints.strip()
        if req.speaker_mode:
            extra["speaker_mode"] = req.speaker_mode
        if req.pinned:
            extra["pinned"] = True
        if extra:
            col = db.update_collection(col["id"], extra) or col
        events.publish("collections_changed", {"collection_id": col["id"]})
        return {"collection": col}

    @app.post("/api/collections/reorder")
    async def reorder_collections(req: CollectionReorderRequest) -> dict[str, Any]:
        cols = db.reorder_collections(req.ordered_ids, group_name=req.group_name)
        events.publish("collections_changed", {})
        return {"collections": cols}

    @app.patch("/api/collections/{collection_id}")
    async def update_collection(collection_id: int, req: CollectionUpdateRequest) -> dict[str, Any]:
        fields = req.model_dump(exclude_none=True)
        if "name" in fields:
            fields["name"] = fields["name"].strip()
            fields["slug"] = safe_filename(fields["name"], fallback="collection")
        if "group_name" in fields:
            fields["group_name"] = fields["group_name"].strip()
        updated = db.update_collection(collection_id, fields)
        if not updated:
            raise HTTPException(status_code=404, detail="合集不存在")
        events.publish("collections_changed", {"collection_id": collection_id})
        return {"collection": updated}

    @app.delete("/api/collections/{collection_id}")
    async def delete_collection(collection_id: int) -> dict[str, Any]:
        if not db.delete_collection(collection_id):
            raise HTTPException(status_code=404, detail="合集不存在")
        events.publish("collections_changed", {"collection_id": collection_id})
        return {"deleted": True}

    @app.post("/api/collections/{collection_id}/sync")
    async def sync_collection(collection_id: int, auto_run: bool = False, engine: str = "tingwu") -> dict[str, Any]:
        try:
            return await pipeline.sync_collection(collection_id, auto_run=auto_run, engine=engine)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # ---------- Capture (URL, Uploader Groups & Local File) ----------
    @app.get("/api/bilibili/uploader")
    async def bilibili_uploader_groups(q: str) -> dict[str, Any]:
        try:
            data = await pipeline.url_adapter.fetch_uploader_groups(q)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        existing_cols = db.list_collections()
        by_url = {str(c.get("source_url") or "").strip(): c for c in existing_cols if c.get("source_url")}
        by_name = {str(c.get("name") or "").strip(): c for c in existing_cols}
        for grp in data.get("groups") or []:
            matched = by_url.get(grp["source_url"]) or by_name.get(grp["title"])
            if matched:
                grp["local_collection_id"] = matched["id"]
                grp["local_done_count"] = int(matched.get("done_count") or 0)
                grp["local_item_count"] = int(matched.get("item_count") or 0)
            else:
                grp["local_collection_id"] = None
                grp["local_done_count"] = 0
                grp["local_item_count"] = 0
        return data

    @app.post("/api/capture/url")
    async def capture_url(req: CaptureRequest) -> dict[str, Any]:
        try:
            return await pipeline.capture_url(
                url=req.url,
                source_type=req.source_type,
                collection_id=req.collection_id,
                collection_name=req.collection_name,
                group_name=req.group_name,
                auto_run=req.auto_run,
                engine=req.engine,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/capture/upload")
    async def capture_upload(
        file: UploadFile = File(...),
        collection_id: int | None = Form(default=None),
        collection_name: str | None = Form(default=None),
        auto_run: bool = Form(default=True),
        engine: str = Form(default="tingwu"),
    ) -> dict[str, Any]:
        suffix = Path(file.filename or "audio.m4a").suffix or ".m4a"
        with tempfile.NamedTemporaryFile(dir=cfg.tmp_dir, suffix=suffix, delete=False) as tmp:
            temp_path = Path(tmp.name)
            while chunk := await file.read(1024 * 1024):
                tmp.write(chunk)
        try:
            return await pipeline.ingest_local_file(
                temp_path=temp_path,
                original_name=file.filename or temp_path.name,
                collection_id=collection_id,
                collection_name=collection_name,
                auto_run=auto_run,
                engine=engine,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            temp_path.unlink(missing_ok=True)

    # ---------- Items & Reader ----------
    @app.get("/api/items")
    async def list_items(
        collection_id: int | None = None,
        state: str | None = None,
        q: str | None = None,
    ) -> dict[str, Any]:
        return {"items": db.list_items(collection_id=collection_id, state=state, query=q)}

    @app.get("/api/items/{item_id}/transcript")
    async def get_item_transcript(
        item_id: int,
        format: str = "md_clean",
        version: str = "auto",
        include_timestamps: bool = False,
        include_speakers: bool = True,
    ) -> dict[str, Any]:
        item = db.get_item(item_id)
        if not item:
            raise HTTPException(status_code=404, detail="条目不存在")

        raw_path = Path(item["ir_path"]) if item.get("ir_path") else None
        pol_path = Path(item["polished_ir_path"]) if item.get("polished_ir_path") else None
        has_polished = bool(pol_path and pol_path.is_file())

        raw_ir = load_ir(raw_path) if (raw_path and raw_path.is_file()) else None
        pol_ir = load_ir(pol_path) if has_polished and pol_path else None
        if not raw_ir and not pol_ir:
            raise HTTPException(status_code=404, detail="该条目尚无结构化文稿")

        use_polished = has_polished and version != "raw"
        ir = pol_ir if (use_polished and pol_ir) else raw_ir
        assert ir is not None

        if format == "txt_clean":
            rendered = render_txt(ir, include_timestamps=include_timestamps, include_speakers=include_speakers)
        elif format == "srt":
            rendered = render_srt(ir)
        else:
            rendered = render_markdown(
                ir,
                collection_name=item["collection_name"],
                external_id=item["external_id"],
                include_frontmatter=(format == "md_clean"),
                include_timestamps=include_timestamps or (format == "md_timestamped"),
                include_speakers=include_speakers,
                merge_speakers=(format == "md_clean"),
            )

        diffs: list[dict[str, Any]] | None = None
        changed_segments = 0
        if format == "diff" and raw_ir and pol_ir:
            diffs, changed_segments = compute_segment_diffs(raw_ir.segments, pol_ir.segments)

        audio_path = Path(item["audio_path"]) if item.get("audio_path") else None
        audio_available = bool(audio_path and audio_path.is_file() and not item.get("audio_pruned"))

        return {
            "item": item,
            "format": format,
            "active_version": "polished" if (use_polished and pol_ir) else "raw",
            "has_polished": has_polished,
            "polished_model": item.get("polished_model") or "",
            "audio_available": audio_available,
            "content": rendered,
            "segments": [seg.model_dump() for seg in ir.segments],
            "diffs": diffs,
            "changed_segments": changed_segments,
            "segment_count": len(ir.segments),
            "char_count": len(rendered),
        }

    @app.post("/api/items/{item_id}/polish")
    async def polish_item(item_id: int) -> dict[str, Any]:
        try:
            job = pipeline.enqueue_polish(item_id)
            return {"job": job}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.delete("/api/items/{item_id}/polish")
    async def revert_polish(item_id: int) -> dict[str, Any]:
        item = db.get_item(item_id)
        if not item:
            raise HTTPException(status_code=404, detail="条目不存在")
        pol_path = Path(item["polished_ir_path"]) if item.get("polished_ir_path") else None
        if pol_path and pol_path.is_file() and pol_path.resolve().is_relative_to(cfg.transcripts_ir_dir.resolve()):
            pol_path.unlink(missing_ok=True)
        raw_path = Path(item["ir_path"]) if item.get("ir_path") else None
        raw_ir = load_ir(raw_path) if (raw_path and raw_path.is_file()) else None
        updates: dict[str, Any] = {"polished_ir_path": "", "polished_model": "", "polished_at": None}
        if raw_ir:
            plain = ir_plain_text(raw_ir)
            app_cfg = db.get_settings()
            out_dir = Path(str(app_cfg.get("output_dir") or cfg.output_dir)).expanduser().resolve()
            output_md = write_clean_output_md(out_dir, collection_name=item["collection_name"], item=item, ir=raw_ir)
            updates["output_md_path"] = str(output_md)
            updates["char_count"] = len(plain)
            db.index_transcript_fts(
                item_id=item_id,
                collection_name=item["collection_name"],
                title=item["title"],
                uploader=item.get("uploader") or "",
                body=plain,
            )
        updated = db.update_item(item_id, updates)
        events.publish("items_changed", {"item_id": item_id})
        return {"reverted": True, "item": updated}

    @app.patch("/api/items/{item_id}/segments/{segment_index}")
    async def update_segment(item_id: int, segment_index: int, req: SegmentUpdateRequest) -> dict[str, Any]:
        item = db.get_item(item_id)
        if not item:
            raise HTTPException(status_code=404, detail="条目不存在")

        pol_path = Path(item["polished_ir_path"]) if item.get("polished_ir_path") else None
        raw_path = Path(item["ir_path"]) if item.get("ir_path") else None
        if pol_path and pol_path.is_file():
            ir = load_ir(pol_path)
            target_path = pol_path
        elif raw_path and raw_path.is_file():
            ir = load_ir(raw_path)
            target_path = cfg.transcripts_ir_dir / f"item-{item_id}.polished.json"
        else:
            raise HTTPException(status_code=404, detail="未找到文稿结构文件")

        if not ir or segment_index < 0 or segment_index >= len(ir.segments):
            raise HTTPException(status_code=400, detail="段落序号超出范围")

        ir.segments[segment_index].text = req.text.strip()
        save_ir(ir, target_path)

        plain = ir_plain_text(ir)
        app_cfg = db.get_settings()
        out_dir = Path(str(app_cfg.get("output_dir") or cfg.output_dir)).expanduser().resolve()
        output_md = write_clean_output_md(out_dir, collection_name=item["collection_name"], item=item, ir=ir)
        db.index_transcript_fts(
            item_id=item_id,
            collection_name=item["collection_name"],
            title=item["title"],
            uploader=item.get("uploader") or "",
            body=plain,
        )
        updated = db.update_item(
            item_id,
            {
                "polished_ir_path": str(target_path),
                "polished_model": item.get("polished_model") or "manual_edit",
                "output_md_path": str(output_md),
                "char_count": len(plain),
            },
        )
        events.publish("items_changed", {"item_id": item_id})
        return {"item": updated, "segment": ir.segments[segment_index].model_dump()}

    @app.get("/api/items/{item_id}/audio")
    async def stream_item_audio(item_id: int):
        item = db.get_item(item_id)
        if not item or not item.get("audio_path") or item.get("audio_pruned"):
            raise HTTPException(status_code=404, detail="本地音频不可用")
        audio_path = Path(item["audio_path"]).resolve()
        allowed_roots = [cfg.audio_cache_dir.resolve(), (cfg.legacy_v1_dir / "library").resolve()]
        if not audio_path.is_file() or not any(audio_path.is_relative_to(r) for r in allowed_roots):
            raise HTTPException(status_code=404, detail="音频文件不存在或超出允许目录")
        media_map = {".m4a": "audio/mp4", ".mp3": "audio/mpeg", ".wav": "audio/wav"}
        return FileResponse(audio_path, media_type=media_map.get(audio_path.suffix.lower(), "application/octet-stream"))

    @app.post("/api/items/run")
    async def run_items(req: ItemActionRequest) -> dict[str, Any]:
        if not req.item_ids:
            raise HTTPException(status_code=400, detail="请至少选择一个条目")
        jobs = pipeline.enqueue_items(req.item_ids, engine=req.engine, force=req.force)
        return {"jobs": jobs, "queued_count": len(jobs)}

    @app.patch("/api/items/{item_id}")
    async def update_item(item_id: int, req: ItemUpdateRequest) -> dict[str, Any]:
        existing = db.get_item(item_id)
        if not existing:
            raise HTTPException(status_code=404, detail="条目不存在")
        fields = req.model_dump(exclude_none=True)
        if "title" in fields:
            fields["title"] = fields["title"].strip()
        updated = db.update_item(item_id, fields)
        if not updated:
            raise HTTPException(status_code=404, detail="条目不存在")

        ir_path = Path(updated["ir_path"]) if updated.get("ir_path") else None
        if ir_path and ir_path.is_file():
            ir = load_ir(ir_path)
            if ir:
                ir.title = updated["title"]
                save_ir(ir, ir_path)
                app_cfg = db.get_settings()
                out_dir = Path(str(app_cfg.get("output_dir") or cfg.output_dir)).expanduser().resolve()
                old_md = Path(existing["output_md_path"]).resolve() if existing.get("output_md_path") else None
                new_md = write_clean_output_md(out_dir, collection_name=updated["collection_name"], item=updated, ir=ir)
                if old_md and old_md.is_file() and old_md != new_md.resolve() and old_md.is_relative_to(out_dir):
                    old_md.unlink(missing_ok=True)
                updated = db.update_item(item_id, {"output_md_path": str(new_md)}) or updated
                db.index_transcript_fts(
                    item_id=item_id,
                    collection_name=updated["collection_name"],
                    title=updated["title"],
                    uploader=updated.get("uploader") or "",
                    body=ir_plain_text(ir),
                )

        events.publish("items_changed", {"item_id": item_id})
        events.publish("collections_changed", {})
        return {"item": updated}

    @app.post("/api/items/move")
    async def move_items(req: ItemMoveRequest) -> dict[str, Any]:
        target_col = db.get_collection(req.target_collection_id)
        if not target_col:
            raise HTTPException(status_code=404, detail="目标合集不存在")
        app_cfg = db.get_settings()
        out_dir = Path(str(app_cfg.get("output_dir") or cfg.output_dir)).expanduser().resolve()
        moved = 0
        for iid in req.item_ids:
            old_item = db.get_item(iid)
            if not old_item or old_item["collection_id"] == req.target_collection_id:
                continue
            updated = db.update_item(iid, {"collection_id": req.target_collection_id})
            if not updated:
                continue
            moved += 1
            ir_path = Path(updated["ir_path"]) if updated.get("ir_path") else None
            if ir_path and ir_path.is_file():
                ir = load_ir(ir_path)
                if ir:
                    old_md = Path(old_item["output_md_path"]).resolve() if old_item.get("output_md_path") else None
                    new_md = write_clean_output_md(out_dir, collection_name=target_col["name"], item=updated, ir=ir)
                    if old_md and old_md.is_file() and old_md != new_md.resolve() and old_md.is_relative_to(out_dir):
                        old_md.unlink(missing_ok=True)
                    db.update_item(iid, {"output_md_path": str(new_md)})
                    db.index_transcript_fts(
                        item_id=iid,
                        collection_name=target_col["name"],
                        title=updated["title"],
                        uploader=updated.get("uploader") or "",
                        body=ir_plain_text(ir),
                    )
        events.publish("collections_changed", {})
        events.publish("items_changed", {})
        return {"moved": moved}

    @app.post("/api/items/prune-audio")
    async def prune_audio(req: ItemActionRequest) -> dict[str, Any]:
        if not req.item_ids:
            raise HTTPException(status_code=400, detail="请选择要瘦身的条目")
        return pipeline.prune_audio_for_items(req.item_ids)

    @app.delete("/api/items/{item_id}")
    async def delete_item(item_id: int, remove_files: bool = True) -> dict[str, Any]:
        existing = db.get_item(item_id)
        if not existing:
            raise HTTPException(status_code=404, detail="条目不存在")
        if remove_files:
            app_cfg = db.get_settings()
            out_dir = Path(str(app_cfg.get("output_dir") or cfg.output_dir)).expanduser().resolve()
            for raw_p, allowed_root in (
                (existing.get("output_md_path"), out_dir),
                (existing.get("ir_path"), cfg.transcripts_ir_dir.resolve()),
                (existing.get("polished_ir_path"), cfg.transcripts_ir_dir.resolve()),
                (existing.get("audio_path"), cfg.audio_cache_dir.resolve()),
            ):
                if raw_p:
                    p = Path(str(raw_p)).resolve()
                    if p.is_file() and p.is_relative_to(allowed_root):
                        p.unlink(missing_ok=True)
        db.delete_item(item_id)
        events.publish("items_changed", {"item_id": item_id})
        events.publish("collections_changed", {})
        return {"deleted": True}

    # ---------- Full-Text Search (FTS5) ----------
    @app.get("/api/search")
    async def search(q: str = "", limit: int = 30) -> dict[str, Any]:
        return {"query": q, "results": db.search_fulltext(q, limit=min(max(limit, 1), 100))}

    # ---------- Jobs & Logs ----------
    @app.get("/api/jobs")
    async def list_jobs() -> dict[str, Any]:
        return {"jobs": db.list_jobs()}

    @app.get("/api/jobs/{job_id}")
    async def get_job(job_id: str) -> dict[str, Any]:
        job = db.get_job(job_id, include_logs=True)
        if not job:
            raise HTTPException(status_code=404, detail="任务不存在")
        return {"job": job}

    @app.post("/api/jobs/{job_id}/cancel")
    async def cancel_job(job_id: str) -> dict[str, Any]:
        job = pipeline.cancel_job(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="任务不存在")
        return {"job": job}

    @app.post("/api/jobs/{job_id}/retry")
    async def retry_job(job_id: str) -> dict[str, Any]:
        try:
            job = pipeline.retry_job(job_id)
            return {"job": job}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/jobs/retry-failed")
    async def retry_all_failed_jobs() -> dict[str, Any]:
        failed_items = db.list_items(state="failed")
        item_ids = [int(i["id"]) for i in failed_items]
        if not item_ids:
            return {"queued_count": 0, "jobs": []}
        default_engine = str(db.get_settings().get("default_engine") or "tingwu")
        jobs = pipeline.enqueue_items(item_ids, engine=default_engine, force=False)
        return {"queued_count": len(jobs), "jobs": jobs}

    @app.delete("/api/jobs/finished")
    async def clear_finished_jobs() -> dict[str, Any]:
        removed = db.clear_finished_jobs()
        events.publish("jobs_changed", {})
        return {"removed": removed}

    # ---------- Export ----------
    @app.post("/api/export")
    async def export_bundle(req: ExportRequest) -> dict[str, Any]:
        try:
            return pipeline.export_bundle(req)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # ---------- Auth: Tingwu (Pure Python) & Bilibili ----------
    @app.post("/api/auth/tingwu/open")
    async def open_tingwu_login() -> dict[str, Any]:
        try:
            return await pipeline.tingwu.open_login_chrome()
        except TingwuAuthError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/auth/tingwu/export")
    async def export_tingwu_login() -> dict[str, Any]:
        try:
            res = await pipeline.tingwu.export_auth_via_cdp()
            events.publish("auth_changed", {"provider": "tingwu"})
            return res
        except TingwuAuthError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/auth/tingwu/check")
    async def check_tingwu_login() -> dict[str, Any]:
        try:
            return await pipeline.tingwu.check_auth()
        except TingwuAuthError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc

    @app.post("/api/auth/tingwu/import-v1")
    async def import_tingwu_v1() -> dict[str, Any]:
        try:
            res = pipeline.tingwu.import_auth_from_v1(cfg.legacy_v1_dir / "data" / "tingwu-auth.json")
            events.publish("auth_changed", {"provider": "tingwu"})
            return res
        except TingwuAuthError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.delete("/api/auth/tingwu")
    async def clear_tingwu_login() -> dict[str, Any]:
        res = pipeline.tingwu.clear_auth()
        events.publish("auth_changed", {"provider": "tingwu"})
        return res

    @app.post("/api/auth/bilibili/open")
    async def open_bili_login() -> dict[str, Any]:
        try:
            return await bili_auth.open_login_chrome()
        except BilibiliAuthError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/auth/bilibili/export")
    async def export_bili_login() -> dict[str, Any]:
        try:
            res = await bili_auth.export_auth_via_cdp()
            events.publish("auth_changed", {"provider": "bilibili"})
            return res
        except BilibiliAuthError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/auth/bilibili/check")
    async def check_bili_login() -> dict[str, Any]:
        try:
            return await bili_auth.check_auth()
        except BilibiliAuthError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc

    @app.post("/api/auth/bilibili")
    async def save_bili_cookie(req: CookieSaveRequest) -> dict[str, Any]:
        if "bilibili" not in req.content.lower():
            raise HTTPException(status_code=400, detail="Cookie 内容中未检测到 bilibili 域名")
        storage = credentials.save_bilibili_cookie(req.content)
        events.publish("auth_changed", {"provider": "bilibili"})
        return {"present": True, "storage": storage}

    @app.delete("/api/auth/bilibili")
    async def clear_bili_cookie() -> dict[str, Any]:
        credentials.clear_bilibili_cookie()
        events.publish("auth_changed", {"provider": "bilibili"})
        return {"present": False}

    # ---------- Read-Only V1 Migration ----------
    @app.post("/api/v1/import")
    async def run_v1_import() -> dict[str, Any]:
        try:
            result = await asyncio.to_thread(import_from_v1_readonly, cfg, db)
            events.publish("collections_changed", {})
            events.publish("items_changed", {})
            return result
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # ---------- Safe Local Open ----------
    @app.post("/api/system/open")
    async def open_local(req: OpenPathRequest) -> dict[str, Any]:
        app_cfg = db.get_settings()
        output_dir = Path(str(app_cfg.get("output_dir") or cfg.output_dir)).expanduser().resolve()
        target_path: Path

        if req.target == "output":
            target_path = output_dir
        elif req.target == "runtime":
            target_path = cfg.runtime_dir
        elif req.target == "collection":
            col = db.get_collection(req.collection_id or 0)
            if not col:
                raise HTTPException(status_code=404, detail="合集不存在")
            target_path = output_dir / safe_filename(col["name"], fallback="未归类")
            target_path.mkdir(parents=True, exist_ok=True)
        elif req.target == "item_md":
            item = db.get_item(req.item_id or 0)
            if not item or not item.get("output_md_path"):
                raise HTTPException(status_code=404, detail="未找到该条目的输出文稿")
            target_path = Path(item["output_md_path"]).resolve()
        elif req.target == "item_audio":
            item = db.get_item(req.item_id or 0)
            if not item or not item.get("audio_path"):
                raise HTTPException(status_code=404, detail="未找到本地音频文件")
            target_path = Path(item["audio_path"]).resolve()
        else:
            raise HTTPException(status_code=400, detail="不支持的目标类型")

        allowed_roots = [output_dir, cfg.runtime_dir, cfg.legacy_v1_dir / "library"]
        if not any(target_path.is_relative_to(root.resolve()) for root in allowed_roots):
            raise HTTPException(status_code=403, detail="拒绝打开受限目录之外的路径")

        cmd = ["open", "-R", str(target_path)] if req.reveal and target_path.is_file() else ["open", str(target_path)]
        subprocess.run(cmd, check=False, timeout=10)
        return {"opened": str(target_path)}

    # ---------- Strictly Isolated Static Web Assets ----------
    if (cfg.web_dir / "js").is_dir():
        app.mount("/js", StaticFiles(directory=str(cfg.web_dir / "js")), name="js")

    @app.get("/styles.css")
    async def serve_css():
        return FileResponse(cfg.web_dir / "styles.css", media_type="text/css")

    @app.get("/")
    @app.get("/index.html")
    async def serve_index():
        return FileResponse(cfg.web_dir / "index.html", media_type="text/html")

    @app.get("/favicon.ico")
    async def serve_favicon():
        return PlainTextResponse("", status_code=204)

    return app
