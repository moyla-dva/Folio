from __future__ import annotations

import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from btq_v2.adapters.base import extract_episode_order
from btq_v2.app import create_app
from btq_v2.config import Settings
from btq_v2.models import ExportRequest, StructuredTranscript, TranscriptSegment
from btq_v2.renderer import parse_tingwu_docx_to_ir, render_markdown, render_srt, render_txt, save_ir


def make_test_settings(tmp_path: Path) -> Settings:
    root = Path(__file__).resolve().parents[1]
    runtime = tmp_path / "runtime"
    output = tmp_path / "output"
    s = Settings(
        root_dir=root,
        web_dir=root / "web",
        runtime_dir=runtime,
        output_dir=output,
        db_path=runtime / "btq.db",
        audio_cache_dir=runtime / "audio_cache",
        transcripts_ir_dir=runtime / "transcripts_ir",
        tmp_dir=runtime / "tmp",
        chrome_profile_dir=runtime / "chrome-profile",
        log_path=runtime / "server.log",
        legacy_v1_dir=tmp_path / "legacy_v1",
        port=8799,
    )
    s.ensure_dirs()
    return s


def create_sample_tingwu_docx(path: Path) -> None:
    doc_xml = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>
  <w:p><w:r><w:t>第一课 测试课程-BV1abc_原文</w:t></w:r></w:p>
  <w:p><w:r><w:t>2026年05月22日 20:04</w:t></w:r></w:p>
  <w:p><w:r><w:t>发言人   00:03</w:t></w:r></w:p>
  <w:p><w:r><w:t>这是第一段测试内容，讨论仓位管理与风险控制。</w:t></w:r></w:p>
  <w:p><w:r><w:t>发言人   00:45</w:t></w:r></w:p>
  <w:p><w:r><w:t>这是第二段测试内容，强调严格止损纪律。</w:t></w:r></w:p>
</w:body></w:document>"""
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("word/document.xml", doc_xml)


def test_episode_order_extraction() -> None:
    assert extract_episode_order("第一课 哥谭市小丑的岳父") == 1
    assert extract_episode_order("二十七课（终章）一句话总结") == 27
    assert extract_episode_order("第四集 技术分析之市场高低点判断") == 4
    assert extract_episode_order("她比星巴克早了70多年【千刀千法（7）】") == 7
    assert extract_episode_order("你具备这些反直觉的常识吗？【千刀千法（0）】") == 0
    assert extract_episode_order("医药、器械和医疗服务全景【健消系列6】") == 6
    assert extract_episode_order("我真的在讲餐饮礼仪（2）：参加前任婚礼【奇衡涨知识（263）】") == 263
    assert extract_episode_order("未来产业（2）：数据、氢能和AI【奇衡涨知识（268）】") == 268
    assert extract_episode_order("Python 课程 P03 - yt-dlp") == 3
    assert extract_episode_order("05 复盘记录") == 5


def test_docx_parser_and_lossless_renderers(tmp_path: Path) -> None:
    docx_path = tmp_path / "sample.docx"
    create_sample_tingwu_docx(docx_path)
    ir = parse_tingwu_docx_to_ir(docx_path, title="第一课 测试课程", uploader="测试UP", published_at="2026-05-22")
    assert len(ir.segments) == 2
    assert ir.segments[0].start == "00:03"
    assert ir.segments[0].speaker == "发言人"

    md_clean = render_markdown(ir, collection_name="测试合集", external_id="BV1abc")
    assert "title: \"第一课 测试课程\"" in md_clean
    assert "仓位管理与风险控制" in md_clean
    assert "00:03" not in md_clean  # clean AI-ready mode omits timestamps

    md_ts = render_markdown(ir, include_timestamps=True)
    assert "`00:03`" in md_ts

    txt = render_txt(ir)
    assert "严格止损纪律" in txt

    srt = render_srt(ir)
    assert "00:00:03,000 --> 00:00:45,000" in srt


def test_security_isolation_and_fts_search(tmp_path: Path) -> None:
    cfg = make_test_settings(tmp_path)
    # Create a secret file inside runtime to verify static HTTP cannot access it
    secret_file = cfg.runtime_dir / "secrets" / "tingwu_auth.secret"
    secret_file.parent.mkdir(parents=True, exist_ok=True)
    secret_file.write_text('{"secret":"do-not-leak"}', encoding="utf-8")

    app = create_app(cfg)
    client = TestClient(app)

    # 1. Static isolation: runtime/ and python source must NOT be exposed
    assert client.get("/runtime/secrets/tingwu_auth.secret").status_code == 404
    assert client.get("/btq_v2/app.py").status_code == 404
    assert client.get("/").status_code == 200
    assert client.get("/styles.css").status_code == 200

    # 2. Cross-site blocking
    r_bad_origin = client.post("/api/collections", json={"name": "hack"}, headers={"Origin": "https://evil.example"})
    assert r_bad_origin.status_code == 403
    r_cross_site = client.get("/api/status", headers={"Sec-Fetch-Site": "cross-site"})
    assert r_cross_site.status_code == 403

    # 3. Collection + Transcript IR + FTS5 Search + Uncapped Export (> 24,000 chars!)
    col = client.post("/api/collections", json={"name": "量化课程"}).json()["collection"]
    long_text = "仓位管理核心原则与凯利公式实战推演。" * 2000  # ~36,000 chars > old 24k limit
    ir = StructuredTranscript(
        title="第一课 仓位管理",
        uploader="测试UP",
        segments=[TranscriptSegment(start="00:10", speaker="发言人", text=long_text)],
    )
    ir_path = cfg.transcripts_ir_dir / "item-1.json"
    save_ir(ir, ir_path)

    db = app.state.db
    item, _ = db.upsert_item(
        col["id"],
        "BV1testlong",
        {
            "title": "第一课 仓位管理",
            "state": "done",
            "ir_path": str(ir_path),
            "char_count": len(long_text),
        },
    )
    db.index_transcript_fts(item["id"], "量化课程", "第一课 仓位管理", "测试UP", long_text)

    # FTS5 full-text search
    search_resp = client.get("/api/search", params={"q": "凯利公式"}).json()
    assert len(search_resp["results"]) == 1
    assert search_resp["results"][0]["item_id"] == item["id"]

    # Uncapped export > 35,000 chars
    exp = client.post("/api/export", json={"collection_id": col["id"], "mode": "single_md"}).json()
    assert exp["total_chars"] > 35000
    assert Path(exp["path"]).is_file()
    assert "已截断" not in Path(exp["path"]).read_text(encoding="utf-8")


def test_item_rename_move_and_safe_delete(tmp_path: Path) -> None:
    cfg = make_test_settings(tmp_path)
    app = create_app(cfg)
    client = TestClient(app)

    col_a = client.post("/api/collections", json={"name": "合集A"}).json()["collection"]
    col_b = client.post("/api/collections", json={"name": "合集B"}).json()["collection"]

    ir = StructuredTranscript(
        title="旧标题",
        uploader="UP主",
        segments=[TranscriptSegment(start="00:05", speaker="发言人", text="测试检索正文内容")],
    )
    ir_path = cfg.transcripts_ir_dir / "item-move.json"
    save_ir(ir, ir_path)

    db = app.state.db
    item, _ = db.upsert_item(
        col_a["id"],
        "BV1move001",
        {"title": "旧标题", "state": "done", "ir_path": str(ir_path), "char_count": 8},
    )

    # 1. Rename item -> updates IR, output MD, and FTS5
    r_upd = client.patch(f"/api/items/{item['id']}", json={"title": "第一课 新标题", "episode_order": 1})
    assert r_upd.status_code == 200
    updated = r_upd.json()["item"]
    assert updated["title"] == "第一课 新标题"
    old_md = Path(updated["output_md_path"])
    assert old_md.is_file()
    assert "合集A" in str(old_md)

    # 2. Move item to col_b -> moves MD file and updates FTS5 collection_name
    r_move = client.post("/api/items/move", json={"item_ids": [item["id"]], "target_collection_id": col_b["id"]})
    assert r_move.status_code == 200 and r_move.json()["moved"] == 1
    moved_item = db.get_item(item["id"])
    assert moved_item is not None
    new_md = Path(moved_item["output_md_path"])
    assert new_md.is_file()
    assert "合集B" in str(new_md)
    assert not old_md.exists()

    hits = client.get("/api/search", params={"q": "检索正文"}).json()["results"]
    assert len(hits) == 1 and hits[0]["collection_name"] == "合集B"

    # 3. Delete item -> removes V2 MD & IR cleanly
    r_del = client.delete(f"/api/items/{item['id']}")
    assert r_del.status_code == 200
    assert not new_md.exists()
    assert not ir_path.exists()


def test_polisher_guardrail_diff_inline_edit_and_audio_stream(tmp_path: Path) -> None:
    from btq_v2.polisher import LlmPolisher, compute_segment_diffs

    # 1. Polisher anti-truncation guardrail
    seg0 = TranscriptSegment(start="00:03", speaker="发言人", text="欢迎来到铅刀铅法课程，今天齐恒DK给大家复盘仓位管理与止损纪律，这是一段超过四十个字的完整测试语音段落。")
    ok_good, _ = LlmPolisher.validate_chunk_result([(0, seg0)], {0: "欢迎来到千刀千法课程，今天奇衡DK给大家复盘仓位管理与止损纪律，这是一段超过四十个字的完整测试语音段落。"})
    assert ok_good

    ok_shrunk, reason = LlmPolisher.validate_chunk_result([(0, seg0)], {0: "复盘仓位管理。"})
    assert not ok_shrunk and "缩水" in reason

    # 2. Inline segment edit -> creates polished IR (raw untouched), computes diff, reverts cleanly, streams audio
    cfg = make_test_settings(tmp_path)
    app = create_app(cfg)
    client = TestClient(app)

    col = client.post("/api/collections", json={"name": "千刀千法", "glossary_hints": "奇衡DK, 千刀千法"}).json()["collection"]
    assert col["glossary_hints"] == "奇衡DK, 千刀千法"

    audio_file = cfg.audio_cache_dir / "sample.m4a"
    audio_file.write_bytes(b"FAKE-M4A-AUDIO-STREAM-BYTES" * 100)

    raw_ir = StructuredTranscript(
        title="第六课",
        uploader="奇衡DK-CAPITAL",
        segments=[
            TranscriptSegment(start="00:03", speaker="发言人", text="我们来继续铅刀铅法第六课。"),
            TranscriptSegment(start="00:59", speaker="发言人", text="止损纪律非常重要。"),
        ],
    )
    raw_path = cfg.transcripts_ir_dir / "item-edit.json"
    save_ir(raw_ir, raw_path)

    db = app.state.db
    item, _ = db.upsert_item(
        col["id"],
        "BV1edit001",
        {
            "title": "第六课",
            "state": "done",
            "ir_path": str(raw_path),
            "audio_path": str(audio_file),
            "char_count": 22,
        },
    )

    # Inline edit segment 0
    r_seg = client.patch(f"/api/items/{item['id']}/segments/0", json={"text": "我们来继续千刀千法第六课。"})
    assert r_seg.status_code == 200

    # Transcript diff view shows exact del/ins on segment 0, and raw version is untouched!
    tr_diff = client.get(f"/api/items/{item['id']}/transcript", params={"format": "diff"}).json()
    assert tr_diff["has_polished"] is True
    assert tr_diff["changed_segments"] == 1
    assert tr_diff["audio_available"] is True
    ops = tr_diff["diffs"][0]["ops"]
    assert any(o["op"] == "del" and "铅" in o["text"] for o in ops)
    assert any(o["op"] == "ins" and "千" in o["text"] for o in ops)

    tr_raw = client.get(f"/api/items/{item['id']}/transcript", params={"version": "raw"}).json()
    assert tr_raw["active_version"] == "raw"
    assert "铅刀铅法" in tr_raw["segments"][0]["text"]

    # Search index updated to corrected term!
    hits = client.get("/api/search", params={"q": "千刀千法第六课"}).json()["results"]
    assert len(hits) == 1

    # Audio Range streaming (206 Partial Content for timestamp seeking)
    r_audio = client.get(f"/api/items/{item['id']}/audio", headers={"Range": "bytes=0-15"})
    assert r_audio.status_code == 206
    assert r_audio.content == b"FAKE-M4A-AUDIO-S"

    # Revert polish back to raw
    r_rev = client.delete(f"/api/items/{item['id']}/polish")
    assert r_rev.status_code == 200
    tr_after = client.get(f"/api/items/{item['id']}/transcript").json()
    assert tr_after["has_polished"] is False
    assert "铅刀铅法" in tr_after["segments"][0]["text"]


def test_ghost_speaker_denoise_preserves_real_dual_speakers() -> None:
    from btq_v2.renderer import denoise_ghost_speakers

    # 1. Single-speaker video falsely split into short 5-char fragments -> collapsed cleanly into 1 speaker, 0 chars lost
    solo_segs = [
        TranscriptSegment(start="00:01", speaker="发言人1", text="今天我们来讨论反脆弱的核心原则与非对称收益结构。" * 4),
        TranscriptSegment(start="00:40", speaker="发言人2", text="对吧？"),
        TranscriptSegment(start="00:42", speaker="发言人1", text="在连续回合的博弈里，真正致命的风险是夜长梦多。" * 4),
        TranscriptSegment(start="01:15", speaker="发言人2", text="好吧。"),
    ]
    cleaned_solo = denoise_ghost_speakers(solo_segs)
    assert {s.speaker for s in cleaned_solo} == {"发言人1"}
    joined_solo = "".join(s.text for s in cleaned_solo)
    assert "对吧？" in joined_solo and "好吧。" in joined_solo

    # 2. Genuine dual-speaker show + 3-char phantom speaker3 -> keeps real 2 speakers, removes phantom speaker3
    dual_segs = [
        TranscriptSegment(
            start="00:01",
            speaker="发言人1",
            text="大家好，我是吃好睡好的玉米。今天继续邀请奇衡DK老师带我们拆解长护险与医疗后市场的核心逻辑，下面把时间交给老师。",
        ),
        TranscriptSegment(start="00:25", speaker="发言人3", text="首先。"),
        TranscriptSegment(start="00:27", speaker="发言人2", text="小伙伴们大家好，今天我们深入拆解长护险如何撬动医疗后市场。" * 10),
    ]
    cleaned_dual = denoise_ghost_speakers(dual_segs)
    assert {s.speaker for s in cleaned_dual} == {"发言人1", "发言人2"}
    assert "首先。" in "".join(s.text for s in cleaned_dual)


def test_tingwu_connect_retry_and_trans_id_resume(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio
    import httpx
    from btq_v2.credentials import CredentialStore
    from btq_v2.engines.tingwu import TingwuEngine

    creds = CredentialStore(tmp_path / "runtime")
    creds._has_security_cli = False
    auth = {
        "userId": 12345,
        "userAgent": "pytest",
        "cookies": [{"name": "sid", "value": "ok", "domain": ".aliyun.com", "path": "/", "expires": -1}],
    }
    creds.save_tingwu_auth(auth)
    eng = TingwuEngine(creds, chrome_profile_dir=tmp_path / "chrome", tmp_dir=tmp_path / "tmp")

    # 1. ConnectError retries safely even when retry_read_errors=False; ReadTimeout does NOT blind-retry
    calls = {"n": 0}
    orig_sleep = asyncio.sleep

    async def fast_sleep(_: float) -> None:
        await orig_sleep(0)

    monkeypatch.setattr("btq_v2.engines.tingwu.asyncio.sleep", fast_sleep)

    class FakeResp:
        status_code = 200
        def json(self):
            return {"success": True, "data": {"ok": 1}}

    class FakeClientConnectThenOk:
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            pass
        async def request(self, *args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise httpx.ConnectError("transient connect drop")
            return FakeResp()

    monkeypatch.setattr("btq_v2.engines.tingwu.httpx.AsyncClient", FakeClientConnectThenOk)
    res = asyncio.run(eng._request_json(auth, "/api/trans/request?generatePutLink&c=web", method="POST", retries=3, retry_read_errors=False))
    assert res["success"] is True and calls["n"] == 2

    read_calls = {"n": 0}

    class FakeClientReadTimeout:
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            pass
        async def request(self, *args, **kwargs):
            read_calls["n"] += 1
            raise httpx.ReadTimeout("read timeout")

    monkeypatch.setattr("btq_v2.engines.tingwu.httpx.AsyncClient", FakeClientReadTimeout)
    with pytest.raises(RuntimeError, match="ReadTimeout"):
        asyncio.run(eng._request_json(auth, "/api/trans/request?generatePutLink&c=web", method="POST", retries=3, retry_read_errors=False))
    assert read_calls["n"] == 1  # never blind-retried ReadTimeout on creation!

    # 2. transId checkpoint resume skips generatePutLink & OSS upload and goes straight to export
    docx_sample = tmp_path / "resume.docx"
    create_sample_tingwu_docx(docx_sample)
    docx_bytes = docx_sample.read_bytes()
    audio_file = tmp_path / "dummy.m4a"
    audio_file.write_bytes(b"fake-audio")

    actions_called: list[str] = []

    async def fake_request_json(self, _auth, path, *, method="GET", json_body=None, **kwargs):
        action = (json_body or {}).get("action") or path
        actions_called.append(str(action))
        if "isLogin" in path:
            return {"success": True, "data": {"userId": 12345}}
        if action == "getTransStatus":
            return {"success": True, "data": [{"transId": "tid_saved_999", "status": 0}]}
        if action == "exportTrans":
            return {"success": True, "data": {"exportTaskId": "exp_1"}}
        if action == "getExportStatus":
            return {"success": True, "data": {"exportUrls": [{"transIdStr": "tid_saved_999", "success": True, "url": "https://oss.example/out.docx"}]}}
        raise AssertionError(f"Unexpected action called during resume: {action}")

    class FakeDownloadClient:
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            pass
        async def get(self, url):
            class R:
                status_code = 200
                content = docx_bytes
            return R()

    monkeypatch.setattr(TingwuEngine, "_request_json", fake_request_json)
    monkeypatch.setattr("btq_v2.engines.tingwu.httpx.AsyncClient", FakeDownloadClient)

    ir = asyncio.run(eng.transcribe(audio_file, title="断点测试", resume_trans_id="tid_saved_999"))
    assert "generatePutLink" not in actions_called
    assert "syncPutLink" not in actions_called
    assert "exportTrans" in actions_called
    assert ir.metadata["trans_id"] == "tid_saved_999"
    assert len(ir.segments) == 2

    # 3. ReadTimeout on generatePutLink checks cloud via getTransList and safely retries if not found
    gen_calls = {"n": 0, "checked_list": False}

    async def fake_request_read_before_retry(self, _auth, path, *, method="GET", json_body=None, **kwargs):
        action = (json_body or {}).get("action") or path
        if "isLogin" in path:
            return {"success": True, "data": {"userId": 12345}}
        if action == "generatePutLink":
            gen_calls["n"] += 1
            if gen_calls["n"] == 1:
                raise RuntimeError("网络请求失败（ReadTimeout）：直连听悟超时")
            return {"success": True, "data": {"putLink": "https://oss.example/put", "getLink": "https://oss.example/get", "transId": "tid_retry_ok"}}
        if action == "getTransList":
            gen_calls["checked_list"] = True
            return {"success": True, "data": []}
        if action == "syncPutLink":
            return {"success": True}
        if action == "getTransStatus":
            return {"success": True, "data": [{"transId": "tid_retry_ok", "status": 0}]}
        if action == "exportTrans":
            return {"success": True, "data": {"exportTaskId": "exp_2"}}
        if action == "getExportStatus":
            return {"success": True, "data": {"exportUrls": [{"transIdStr": "tid_retry_ok", "success": True, "url": "https://oss.example/out.docx"}]}}
        raise AssertionError(f"Unexpected action: {action}")

    class FakeUploadAndDownloadClient:
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            pass
        async def put(self, url, content=None, headers=None):
            if content is not None:
                async for _ in content:
                    pass
            class R:
                status_code = 200
            return R()
        async def get(self, url):
            class R:
                status_code = 200
                content = docx_bytes
            return R()

    monkeypatch.setattr(TingwuEngine, "_request_json", fake_request_read_before_retry)
    monkeypatch.setattr("btq_v2.engines.tingwu.httpx.AsyncClient", FakeUploadAndDownloadClient)

    ir2 = asyncio.run(eng.transcribe(audio_file, title="反查重试测试"))
    assert gen_calls["checked_list"] is True
    assert gen_calls["n"] == 2
    assert ir2.metadata["trans_id"] == "tid_retry_ok"


def test_tingwu_zombie_resume_and_dynamic_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio
    import time
    from btq_v2.credentials import CredentialStore
    from btq_v2.engines.tingwu import TingwuEngine

    # 1. Dynamic timeout scales with duration and clamps to [10 min, 45 min]
    assert TingwuEngine.compute_poll_timeout(120, 0) == 10 * 60.0
    assert TingwuEngine.compute_poll_timeout(900, 0) == 900 * 0.5 + 8 * 60.0  # 15.5 min
    assert TingwuEngine.compute_poll_timeout(3600, 0) == 3600 * 0.5 + 8 * 60.0  # 38 min
    assert TingwuEngine.compute_poll_timeout(10800, 0) == 45 * 60.0  # capped at 45 min
    assert TingwuEngine.compute_poll_timeout(None, 20 * 1024 * 1024) == 20 * 60.0 * 0.5 + 8 * 60.0  # 18 min fallback

    creds = CredentialStore(tmp_path / "runtime")
    creds._has_security_cli = False
    auth = {
        "userId": 12345,
        "userAgent": "pytest",
        "cookies": [{"name": "sid", "value": "ok", "domain": ".aliyun.com", "path": "/", "expires": -1}],
    }
    creds.save_tingwu_auth(auth)
    eng = TingwuEngine(creds, chrome_profile_dir=tmp_path / "chrome", tmp_dir=tmp_path / "tmp")

    orig_sleep = asyncio.sleep

    async def fast_sleep(_: float) -> None:
        await orig_sleep(0)

    monkeypatch.setattr("btq_v2.engines.tingwu.asyncio.sleep", fast_sleep)

    docx_sample = tmp_path / "zombie.docx"
    create_sample_tingwu_docx(docx_sample)
    docx_bytes = docx_sample.read_bytes()
    audio_file = tmp_path / "short.m4a"
    audio_file.write_bytes(b"fake-audio")

    # 2. Zombie transId (status=1, created 40 min ago) is abandoned, cleared, and re-uploaded cleanly
    cleared_ids: list[str] = []
    fresh_uploaded = {"called": False}

    async def fake_request_zombie(self, _auth, path, *, method="GET", json_body=None, **kwargs):
        action = (json_body or {}).get("action") or path
        if "isLogin" in path:
            return {"success": True, "data": {"userId": 12345}}
        if action == "getTransStatus":
            tids = (json_body or {}).get("transIds") or []
            if tids == ["tid_zombie_old"]:
                now_ms = int(time.time() * 1000)
                return {
                    "success": True,
                    "data": [
                        {
                            "transId": "tid_zombie_old",
                            "status": 1,
                            "transStartTime": now_ms - 40 * 60 * 1000,
                            "serverCurrentTime": now_ms,
                        }
                    ],
                }
            return {"success": True, "data": [{"transId": "tid_fresh_new", "status": 0}]}
        if action == "generatePutLink":
            fresh_uploaded["called"] = True
            return {"success": True, "data": {"putLink": "https://oss.example/put", "getLink": "https://oss.example/get", "transId": "tid_fresh_new"}}
        if action == "syncPutLink":
            return {"success": True}
        if action == "exportTrans":
            return {"success": True, "data": {"exportTaskId": "exp_z"}}
        if action == "getExportStatus":
            return {"success": True, "data": {"exportUrls": [{"transIdStr": "tid_fresh_new", "success": True, "url": "https://oss.example/out.docx"}]}}
        raise AssertionError(f"Unexpected action: {action}")

    class FakeHttpClient:
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            pass
        async def put(self, url, content=None, headers=None):
            if content is not None:
                async for _ in content:
                    pass
            class R:
                status_code = 200
            return R()
        async def get(self, url):
            class R:
                status_code = 200
                content = docx_bytes
            return R()

    monkeypatch.setattr(TingwuEngine, "_request_json", fake_request_zombie)
    monkeypatch.setattr("btq_v2.engines.tingwu.httpx.AsyncClient", FakeHttpClient)

    ir = asyncio.run(
        eng.transcribe(
            audio_file,
            title="僵尸续接测试",
            duration_seconds=300,
            resume_trans_id="tid_zombie_old",
            on_trans_id=lambda tid: cleared_ids.append(tid),
        )
    )
    assert fresh_uploaded["called"] is True
    assert cleared_ids[0] == ""
    assert cleared_ids[-1] == "tid_fresh_new"
    assert ir.metadata["trans_id"] == "tid_fresh_new"

    # 3. Cloud terminal failure (status=2 DefaultError) fast-fails & auto-clears transId
    fail_cleared: list[str] = []

    async def fake_request_terminal_fail(self, _auth, path, *, method="GET", json_body=None, **kwargs):
        action = (json_body or {}).get("action") or path
        if "isLogin" in path:
            return {"success": True, "data": {"userId": 12345}}
        if action == "generatePutLink":
            return {"success": True, "data": {"putLink": "https://oss.example/put", "getLink": "https://oss.example/get", "transId": "tid_bad_2"}}
        if action == "syncPutLink":
            return {"success": True}
        if action == "getTransStatus":
            return {"success": True, "data": [{"transId": "tid_bad_2", "status": 2, "statusMsg": "DefaultError"}]}
        raise AssertionError(f"Unexpected action: {action}")

    monkeypatch.setattr(TingwuEngine, "_request_json", fake_request_terminal_fail)
    with pytest.raises(RuntimeError, match="DefaultError"):
        asyncio.run(
            eng.transcribe(
                audio_file,
                title="云端status2快败清断点测试",
                duration_seconds=300,
                on_trans_id=lambda tid: fail_cleared.append(tid),
            )
        )
    assert fail_cleared == ["tid_bad_2", ""]

    # 4. Missing cloud row x3 fast-fails & clears transId
    miss_cleared: list[str] = []

    async def fake_request_missing_row(self, _auth, path, *, method="GET", json_body=None, **kwargs):
        action = (json_body or {}).get("action") or path
        if "isLogin" in path:
            return {"success": True, "data": {"userId": 12345}}
        if action == "generatePutLink":
            return {"success": True, "data": {"putLink": "https://oss.example/put", "getLink": "https://oss.example/get", "transId": "tid_gone"}}
        if action == "syncPutLink":
            return {"success": True}
        if action == "getTransStatus":
            return {"success": True, "data": []}
        raise AssertionError(f"Unexpected action: {action}")

    monkeypatch.setattr(TingwuEngine, "_request_json", fake_request_missing_row)
    with pytest.raises(RuntimeError, match="未找到该任务记录"):
        asyncio.run(eng.transcribe(audio_file, title="云端记录丢失测试", on_trans_id=lambda tid: miss_cleared.append(tid)))
    assert miss_cleared == ["tid_gone", ""]

    # 5. Unknown status code (whitelist guard) & 0% cloud stall fast-fail + clear transId
    unk_cleared: list[str] = []

    async def fake_request_unknown_code(self, _auth, path, *, method="GET", json_body=None, **kwargs):
        action = (json_body or {}).get("action") or path
        if "isLogin" in path:
            return {"success": True, "data": {"userId": 12345}}
        if action == "generatePutLink":
            return {"success": True, "data": {"putLink": "https://oss.example/put", "getLink": "https://oss.example/get", "transId": "tid_unk"}}
        if action == "syncPutLink":
            return {"success": True}
        if action == "getTransStatus":
            return {"success": True, "data": [{"transId": "tid_unk", "status": 99}]}
        raise AssertionError(f"Unexpected action: {action}")

    monkeypatch.setattr(TingwuEngine, "_request_json", fake_request_unknown_code)
    with pytest.raises(RuntimeError, match="状态码 99"):
        asyncio.run(eng.transcribe(audio_file, title="未知状态码白名单测试", on_trans_id=lambda tid: unk_cleared.append(tid)))
    assert unk_cleared == ["tid_unk", ""]

    stall_cleared: list[str] = []

    async def fake_request_zero_stall(self, _auth, path, *, method="GET", json_body=None, **kwargs):
        action = (json_body or {}).get("action") or path
        if "isLogin" in path:
            return {"success": True, "data": {"userId": 12345}}
        if action == "generatePutLink":
            return {"success": True, "data": {"putLink": "https://oss.example/put", "getLink": "https://oss.example/get", "transId": "tid_zero"}}
        if action == "syncPutLink":
            return {"success": True}
        if action == "getTransStatus":
            now_ms = int(time.time() * 1000)
            return {
                "success": True,
                "data": [
                    {
                        "transId": "tid_zero",
                        "status": 1,
                        "progress": 0,
                        "transStartTime": now_ms - 5 * 60 * 1000,
                        "serverCurrentTime": now_ms,
                    }
                ],
            }
        raise AssertionError(f"Unexpected action: {action}")

    monkeypatch.setattr(TingwuEngine, "_request_json", fake_request_zero_stall)
    with pytest.raises(RuntimeError, match="停留在 0 字"):
        asyncio.run(eng.transcribe(audio_file, title="零字假死测试", on_trans_id=lambda tid: stall_cleared.append(tid)))
    assert stall_cleared == ["tid_zero", ""]

    # 5b. status=1 with wordCount > 0 (ASR finished, Tingwu AI-summary stuck) exports immediately!
    summary_stuck_polls = {"n": 0}

    async def fake_request_wordcount_ready(self, _auth, path, *, method="GET", json_body=None, **kwargs):
        action = (json_body or {}).get("action") or path
        if "isLogin" in path:
            return {"success": True, "data": {"userId": 12345}}
        if action == "generatePutLink":
            return {"success": True, "data": {"putLink": "https://oss.example/put", "getLink": "https://oss.example/get", "transId": "tid_wc_ready"}}
        if action == "syncPutLink":
            return {"success": True}
        if action == "getTransStatus":
            summary_stuck_polls["n"] += 1
            now_ms = int(time.time() * 1000)
            return {
                "success": True,
                "data": [
                    {
                        "transId": "tid_wc_ready",
                        "status": 1,
                        "progress": 0,
                        "wordCount": 3803,
                        "transStartTime": now_ms - 60 * 1000,
                        "serverCurrentTime": now_ms,
                    }
                ],
            }
        if action == "exportTrans":
            return {"success": True, "data": {"exportTaskId": "exp_wc"}}
        if action == "getExportStatus":
            return {"success": True, "data": {"exportUrls": [{"transIdStr": "tid_wc_ready", "success": True, "url": "https://oss.example/out.docx"}]}}
        raise AssertionError(f"Unexpected action: {action}")

    monkeypatch.setattr(TingwuEngine, "_request_json", fake_request_wordcount_ready)
    ir_wc = asyncio.run(eng.transcribe(audio_file, title="原文就绪直导测试"))
    assert summary_stuck_polls["n"] == 3
    assert ir_wc.metadata["trans_id"] == "tid_wc_ready"
    assert len(ir_wc.segments) == 2

    # 6. Export status consecutive errors cap (5 tries) fails fast while PRESERVING transId
    exp_saved: list[str] = []

    async def fake_request_export_err(self, _auth, path, *, method="GET", json_body=None, **kwargs):
        action = (json_body or {}).get("action") or path
        if "isLogin" in path:
            return {"success": True, "data": {"userId": 12345}}
        if action == "generatePutLink":
            return {"success": True, "data": {"putLink": "https://oss.example/put", "getLink": "https://oss.example/get", "transId": "tid_exp_keep"}}
        if action == "syncPutLink":
            return {"success": True}
        if action == "getTransStatus":
            return {"success": True, "data": [{"transId": "tid_exp_keep", "status": 0}]}
        if action == "exportTrans":
            return {"success": True, "data": {"exportTaskId": "exp_err"}}
        if action == "getExportStatus":
            raise RuntimeError("transient export poll error")
        raise AssertionError(f"Unexpected action: {action}")

    monkeypatch.setattr(TingwuEngine, "_request_json", fake_request_export_err)
    with pytest.raises(RuntimeError, match="连续 5 次轮询听悟导出状态失败"):
        asyncio.run(eng.transcribe(audio_file, title="导出轮询上限测试", on_trans_id=lambda tid: exp_saved.append(tid)))
    assert exp_saved == ["tid_exp_keep"]  # NOT cleared! Next retry exports directly!


def test_collection_grouping_pin_and_reorder(tmp_path: Path) -> None:
    cfg = make_test_settings(tmp_path)
    app = create_app(cfg)
    client = TestClient(app)

    # Create collections across two authors including a yearly series
    c_2020 = client.post("/api/collections", json={"name": "奇衡涨知识2020", "group_name": "奇衡DK-CAPITAL"}).json()["collection"]
    c_course = client.post("/api/collections", json={"name": "卖艺：出货的艺术", "group_name": "奇衡DK-CAPITAL"}).json()["collection"]
    c_2026 = client.post("/api/collections", json={"name": "奇衡涨知识2026", "group_name": "奇衡DK-CAPITAL"}).json()["collection"]
    c_other = client.post("/api/collections", json={"name": "播客精选", "group_name": "其他作者"}).json()["collection"]

    # Smart ordering: systematic course before yearly series (2026 -> 2020)
    cols = client.get("/api/collections").json()["collections"]
    qh_names = [c["name"] for c in cols if c["group_name"] == "奇衡DK-CAPITAL"]
    assert qh_names == ["卖艺：出货的艺术", "奇衡涨知识2026", "奇衡涨知识2020"]

    # Pin 2020 -> rises to the top of its group
    r_pin = client.patch(f"/api/collections/{c_2020['id']}", json={"pinned": True})
    assert r_pin.status_code == 200
    cols_pinned = client.get("/api/collections").json()["collections"]
    qh_pinned = [c["name"] for c in cols_pinned if c["group_name"] == "奇衡DK-CAPITAL"]
    assert qh_pinned[0] == "奇衡涨知识2020"

    # Unpin & drag-reorder across groups
    client.patch(f"/api/collections/{c_2020['id']}", json={"pinned": False})
    r_re = client.post(
        "/api/collections/reorder",
        json={"ordered_ids": [c_2026["id"], c_course["id"], c_other["id"]], "group_name": "奇衡DK-CAPITAL"},
    )
    assert r_re.status_code == 200
    re_cols = [c for c in r_re.json()["collections"] if c["group_name"] == "奇衡DK-CAPITAL"]
    assert [c["id"] for c in re_cols[:3]] == [c_2026["id"], c_course["id"], c_other["id"]]





