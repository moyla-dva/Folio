from __future__ import annotations

import asyncio
import json
import subprocess
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

import httpx
import websockets

from btq_v2.credentials import CredentialStore
from btq_v2.engines.base import TranscriptionEngine
from btq_v2.models import StructuredTranscript
from btq_v2.renderer import parse_tingwu_docx_to_ir


TINGWU_ORIGIN = "https://tingwu.aliyun.com"
CHROME_PATH = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
ZERO_WORD_STALL_SECONDS = 5 * 60.0
ACTIVE_TRANS_CODES = {1, 3, 11}
MIME_TYPES = {
    ".m4a": "audio/mp4",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
}


class TingwuAuthError(RuntimeError):
    pass


class TingwuEngine(TranscriptionEngine):
    """Pure-Python Tingwu transcription & CDP auth engine (zero Node.js / Playwright dependency)."""

    name = "tingwu"

    def __init__(
        self,
        credentials: CredentialStore,
        *,
        chrome_profile_dir: Path,
        tmp_dir: Path,
        cdp_port: int = 9224,
    ) -> None:
        self.credentials = credentials
        self.chrome_profile_dir = chrome_profile_dir
        self.tmp_dir = tmp_dir
        self.cdp_port = cdp_port
        self.cdp_origin = f"http://127.0.0.1:{cdp_port}"

    # ---------- Cookie matching ----------
    @staticmethod
    def _cookie_header(auth: dict[str, Any], raw_url: str) -> str:
        parsed = urlparse(raw_url if raw_url.startswith("http") else f"{TINGWU_ORIGIN}{raw_url}")
        host = (parsed.hostname or "").lower()
        path = parsed.path or "/"
        now = time.time()
        pairs: list[str] = []
        for cookie in auth.get("cookies") or []:
            if not isinstance(cookie, dict):
                continue
            name = cookie.get("name")
            value = cookie.get("value")
            if not name or not value:
                continue
            expires = float(cookie.get("expires") or -1)
            if expires > 0 and expires <= now:
                continue
            domain = str(cookie.get("domain") or "").lstrip(".").lower()
            if not (host == domain or host.endswith(f".{domain}")):
                continue
            cpath = str(cookie.get("path") or "/")
            if not path.startswith(cpath):
                continue
            pairs.append(f"{name}={value}")
        return "; ".join(pairs)

    def auth_status(self) -> dict[str, Any]:
        auth = self.credentials.load_tingwu_auth()
        backend = self.credentials.backend_for("tingwu_auth")
        if not auth:
            return {
                "present": False,
                "valid": False,
                "user_id": None,
                "cookie_count": 0,
                "exported_at": None,
                "earliest_cookie_expires_at": None,
                "storage": backend,
            }
        cookies = [c for c in (auth.get("cookies") or []) if isinstance(c, dict)]
        expirations = sorted(
            float(c.get("expires"))
            for c in cookies
            if isinstance(c.get("expires"), (int, float)) and float(c.get("expires")) > 0
        )
        return {
            "present": True,
            "valid": bool(cookies and auth.get("userId")),
            "user_id": auth.get("userId"),
            "cookie_count": len(cookies),
            "exported_at": auth.get("exportedAt"),
            "earliest_cookie_expires_at": expirations[0] if expirations else None,
            "storage": backend,
        }

    def import_auth_from_v1(self, v1_auth_path: Path) -> dict[str, Any]:
        if not v1_auth_path.is_file():
            raise TingwuAuthError(f"未找到原 B-TQ 授权文件：{v1_auth_path}")
        auth = json.loads(v1_auth_path.read_text(encoding="utf-8"))
        if not isinstance(auth, dict) or not auth.get("cookies"):
            raise TingwuAuthError("原 B-TQ 授权文件为空或格式无效")
        storage = self.credentials.save_tingwu_auth(auth)
        return {**self.auth_status(), "storage": storage, "imported_from": str(v1_auth_path)}

    async def _request_json(
        self,
        auth: dict[str, Any],
        path: str,
        *,
        method: str = "GET",
        json_body: dict[str, Any] | None = None,
        timeout: float = 35.0,
        retries: int = 3,
        retry_read_errors: bool = True,
    ) -> dict[str, Any]:
        url = path if path.startswith("http") else f"{TINGWU_ORIGIN}{path}"
        cookie = self._cookie_header(auth, url)
        if not cookie:
            raise TingwuAuthError("本地听悟授权缺少匹配 Cookie，请重新连接听悟账号")
        headers = {
            "Accept": "application/json, text/plain, */*",
            "Origin": TINGWU_ORIGIN,
            "Referer": f"{TINGWU_ORIGIN}/home",
            "User-Agent": auth.get("userAgent") or "Mozilla/5.0 B-TQ/2.0",
            "Cookie": cookie,
        }
        retryable_statuses = {429, 500, 502, 503, 504} if retry_read_errors else {429, 502, 503}
        last_error: Exception | None = None
        for attempt in range(1, max(1, retries) + 1):
            try:
                # Tingwu is a domestic Aliyun service; bypass system SOCKS proxy first to avoid proxy 30s timeouts / 503s
                async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=15.0), trust_env=False) as client:
                    resp = await client.request(method, url, headers=headers, json=json_body)
                if resp.status_code in retryable_statuses and attempt < retries:
                    await asyncio.sleep(1.5 * attempt)
                    continue
                try:
                    data = resp.json()
                except Exception as exc:
                    if resp.status_code in retryable_statuses and attempt < retries:
                        await asyncio.sleep(1.5 * attempt)
                        continue
                    raise RuntimeError(f"听悟接口返回非 JSON（HTTP {resp.status_code}）") from exc
                if resp.status_code >= 400:
                    raise RuntimeError(data.get("message") or f"听悟接口 HTTP {resp.status_code}")
                return data
            except (httpx.ConnectTimeout, httpx.ConnectError) as exc:
                # Connection never reached server; safe to retry even for non-idempotent endpoints
                last_error = exc
                if attempt < retries:
                    await asyncio.sleep(1.5 * attempt)
                    continue
                err_name = type(exc).__name__
                detail = str(exc).strip() or f"直连听悟建连失败（{urlparse(url).path}）"
                raise RuntimeError(f"网络请求失败（{err_name}）：{detail}") from exc
            except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError) as exc:
                last_error = exc
                if retry_read_errors and attempt < retries:
                    await asyncio.sleep(1.5 * attempt)
                    continue
                err_name = type(exc).__name__
                detail = str(exc).strip() or f"直连听悟超时或网络抖动（{urlparse(url).path}）"
                raise RuntimeError(f"网络请求失败（{err_name}）：{detail}") from exc

        raise RuntimeError(f"听悟请求重试 {retries} 次后仍失败：{type(last_error).__name__ if last_error else 'Unknown'}")

    async def check_auth(self) -> dict[str, Any]:
        auth = self.credentials.load_tingwu_auth()
        if not auth:
            raise TingwuAuthError("尚未保存听悟授权")
        resp = await self._request_json(auth, "/api/tingwu/account/info?isLogin", method="GET", timeout=20.0)
        user_id = (resp.get("data") or {}).get("userId")
        if not resp.get("success") or not user_id:
            raise TingwuAuthError(resp.get("message") or "听悟登录态已过期，请重新登录")
        auth["userId"] = int(user_id)
        self.credentials.save_tingwu_auth(auth)
        return {**self.auth_status(), "valid": True, "checked": True}

    async def open_login_chrome(self) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=2.0, trust_env=False) as client:
            try:
                r = await client.get(f"{self.cdp_origin}/json/version")
                if r.status_code == 200:
                    return {"opened": False, "already_running": True, "url": f"{TINGWU_ORIGIN}/home"}
            except Exception:
                pass

        if not CHROME_PATH.is_file():
            raise TingwuAuthError("未找到本机 Google Chrome（/Applications/Google Chrome.app）")
        self.chrome_profile_dir.mkdir(parents=True, exist_ok=True)
        subprocess.Popen(
            [
                str(CHROME_PATH),
                f"--user-data-dir={self.chrome_profile_dir}",
                f"--remote-debugging-port={self.cdp_port}",
                "--no-first-run",
                "--no-default-browser-check",
                "--window-size=1280,860",
                f"{TINGWU_ORIGIN}/home",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        for _ in range(25):
            await asyncio.sleep(0.35)
            async with httpx.AsyncClient(timeout=1.5, trust_env=False) as client:
                try:
                    r = await client.get(f"{self.cdp_origin}/json/version")
                    if r.status_code == 200:
                        return {"opened": True, "already_running": False, "url": f"{TINGWU_ORIGIN}/home"}
                except Exception:
                    continue
        raise TingwuAuthError("听悟登录浏览器启动超时")

    async def export_auth_via_cdp(self) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=3.0, trust_env=False) as client:
            try:
                targets = (await client.get(f"{self.cdp_origin}/json/list")).json()
                version = (await client.get(f"{self.cdp_origin}/json/version")).json()
            except Exception as exc:
                raise TingwuAuthError("未检测到听悟登录窗口，请先点击「打开登录页」并完成登录") from exc

        page_target = next(
            (t for t in targets if t.get("type") == "page" and "tingwu.aliyun.com" in str(t.get("url") or "")),
            next((t for t in targets if t.get("type") == "page" and t.get("webSocketDebuggerUrl")), None),
        )
        ws_url = (page_target or {}).get("webSocketDebuggerUrl") or version.get("webSocketDebuggerUrl")
        if not ws_url:
            raise TingwuAuthError("无法连接到 Chrome 调试接口")

        async with websockets.connect(ws_url, max_size=8 * 1024 * 1024, proxy=None) as ws:
            await ws.send(
                json.dumps(
                    {
                        "id": 1,
                        "method": "Network.getCookies",
                        "params": {
                            "urls": [
                                "https://tingwu.aliyun.com",
                                "https://account.aliyun.com",
                                "https://aliyun.com",
                            ]
                        },
                    }
                )
            )
            cookies_resp = json.loads(await asyncio.wait_for(ws.recv(), timeout=10.0))
            while cookies_resp.get("id") != 1:
                cookies_resp = json.loads(await asyncio.wait_for(ws.recv(), timeout=10.0))

        raw_cookies = ((cookies_resp.get("result") or {}).get("cookies")) or []
        now = time.time()
        cookies = [
            {
                "name": c.get("name"),
                "value": c.get("value"),
                "domain": c.get("domain"),
                "path": c.get("path", "/"),
                "expires": c.get("expires", -1),
                "httpOnly": c.get("httpOnly", False),
                "secure": c.get("secure", False),
            }
            for c in raw_cookies
            if str(c.get("domain") or "").lstrip(".").lower().endswith("aliyun.com")
            and (float(c.get("expires") or -1) <= 0 or float(c.get("expires") or -1) > now)
        ]
        auth = {
            "version": 2,
            "exportedAt": datetime.now(tz=timezone.utc).isoformat(),
            "userAgent": version.get("User-Agent") or "Mozilla/5.0 B-TQ/2.0",
            "cookies": cookies,
        }
        verify = await self._request_json(auth, "/api/tingwu/account/info?isLogin", method="GET", timeout=15.0)
        user_id = (verify.get("data") or {}).get("userId")
        if not verify.get("success") or not user_id:
            raise TingwuAuthError("浏览器窗口尚未完成听悟登录，请登录后再保存连接")
        auth["userId"] = int(user_id)
        self.credentials.save_tingwu_auth(auth)
        return {**self.auth_status(), "valid": True}

    async def _find_cloud_task_by_task_id(self, auth: dict[str, Any], task_id: str) -> dict[str, Any] | None:
        resp = await self._request_json(
            auth,
            "/api/trans/request?getTransList&c=web",
            method="POST",
            json_body={
                "action": "getTransList",
                "version": "1.0",
                "userId": "",
                "filter": {"status": [0, 1, 2, 3, 4, 11], "fileTypes": [], "beginTime": "", "mediaType": ""},
                "pageNo": 1,
                "pageSize": 10,
                "dirId": 0,
                "preview": 1,
            },
            timeout=15.0,
            retries=2,
        )
        for row in resp.get("data") or []:
            if isinstance(row, dict) and str(row.get("taskId") or "") == task_id:
                return row
        return None

    def clear_auth(self) -> dict[str, Any]:
        self.credentials.clear_tingwu_auth()
        return self.auth_status()

    @staticmethod
    def compute_poll_timeout(duration_seconds: float | None, file_size_bytes: int = 0) -> float:
        """Compute a dynamic Tingwu polling timeout scaled by audio length (min 10 min, max 45 min)."""
        est_dur = float(duration_seconds or 0.0)
        if est_dur <= 0 and file_size_bytes > 0:
            est_dur = (file_size_bytes / (1024 * 1024)) * 60.0
        timeout_sec = est_dur * 0.5 + 8 * 60.0
        return max(10 * 60.0, min(45 * 60.0, timeout_sec))

    @staticmethod
    def _extract_cloud_age_seconds(row: dict[str, Any], fallback_age_seconds: float | None = None) -> float | None:
        """Estimate cloud task age from Tingwu status row timestamps (ms or s), falling back to caller hint."""
        server_now = row.get("serverCurrentTime")
        if isinstance(server_now, (int, float)) and server_now > 0:
            now = float(server_now) / 1000.0 if server_now > 1e11 else float(server_now)
        else:
            now = time.time()
        for key in ("transStartTime", "showTime", "createTime", "gmtCreate", "startTime"):
            raw = row.get(key)
            if isinstance(raw, (int, float)) and raw > 0:
                ts = float(raw) / 1000.0 if raw > 1e11 else float(raw)
                if 1_500_000_000 < ts <= now + 300:
                    return max(0.0, now - ts)
        return fallback_age_seconds

    @staticmethod
    def _is_zero_word_stalled(row: dict[str, Any], local_elapsed: float, cloud_age: float | None) -> bool:
        """Detect true cloud stall where Tingwu sits at status=1 with zero transcribed words past forecast + 4 min."""
        word_count = row.get("wordCount")
        if isinstance(word_count, (int, float)) and word_count > 0:
            return False
        server_now_raw = row.get("serverCurrentTime")
        now = (
            (float(server_now_raw) / 1000.0 if server_now_raw > 1e11 else float(server_now_raw))
            if isinstance(server_now_raw, (int, float)) and server_now_raw > 0
            else time.time()
        )
        forecast_raw = row.get("forecastTransDoneTime")
        if isinstance(forecast_raw, (int, float)) and forecast_raw > 0:
            forecast_ts = float(forecast_raw) / 1000.0 if forecast_raw > 1e11 else float(forecast_raw)
            if forecast_ts > 1_500_000_000 and now >= forecast_ts + 4 * 60.0:
                return True
        age = cloud_age if cloud_age is not None else local_elapsed
        return age >= ZERO_WORD_STALL_SECONDS

    # ---------- Full Pure-Python Transcription ----------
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
        def emit(msg: str) -> None:
            if on_log:
                on_log(msg)

        def check_cancel() -> None:
            if is_cancelled and is_cancelled():
                raise RuntimeError("任务已被用户取消")

        auth = self.credentials.load_tingwu_auth()
        if not auth:
            raise TingwuAuthError("未连接听悟账号，请先在设置页完成授权")

        verified = await self.check_auth()
        user_id = int(verified["user_id"])
        check_cancel()

        file_size = audio_path.stat().st_size if audio_path.is_file() else 0
        poll_timeout = self.compute_poll_timeout(duration_seconds, file_size)
        trans_id: str | None = None
        sync_payload: dict[str, Any] | None = None

        resume_already_exportable = False

        # Checkpoint resume: reuse an already-synced cloud transId to avoid re-uploading & double-billing quota
        if resume_trans_id:
            try:
                chk = await self._request_json(
                    auth,
                    "/api/trans/request?getTransStatus&c=web",
                    method="POST",
                    json_body={
                        "action": "getTransStatus",
                        "version": "1.0",
                        "userId": "",
                        "transIds": [resume_trans_id],
                        "preview": 1,
                    },
                    retries=2,
                )
                rows = chk.get("data") or []
                row = rows[0] if isinstance(rows, list) and rows else None
                code = int(row.get("status", -1)) if row is not None else -1
                word_count = int(row.get("wordCount") or 0) if row is not None else 0
                if row is not None and code == 0:
                    trans_id = resume_trans_id
                    resume_already_exportable = True
                    emit(f"检测到云端听悟任务已完成（transId={trans_id}），跳过上传直接导出…")
                    if on_progress:
                        on_progress(80)
                elif row is not None and code in ACTIVE_TRANS_CODES and not str(row.get("statusMsg") or "").strip():
                    cloud_age = self._extract_cloud_age_seconds(row, resume_trans_age_seconds)
                    zombie_limit = max(20 * 60.0, poll_timeout)
                    if word_count > 0 and (cloud_age is None or cloud_age >= 30.0):
                        trans_id = resume_trans_id
                        resume_already_exportable = True
                        emit(f"检测到云端原文已转写完成（{word_count} 字，跳过等待后处理），直接导出原文…")
                        if on_progress:
                            on_progress(82)
                    elif (code == 1 and self._is_zero_word_stalled(row, 0.0, cloud_age)) or (
                        cloud_age is not None and cloud_age > zombie_limit
                    ):
                        emit(
                            f"旧听悟任务（{resume_trans_id}）已挂起超过 {int((cloud_age or 0) // 60)} 分钟仍无转写结果（疑似云端僵尸任务），放弃续接并重新上传…"
                        )
                        if on_trans_id:
                            on_trans_id("")
                    else:
                        trans_id = resume_trans_id
                        emit(f"检测到云端已有听悟任务（transId={trans_id}），跳过上传直接续接进度…")
                        if on_progress:
                            on_progress(40)
                else:
                    status_msg = str(row.get("statusMsg") or "").strip() if row is not None else ""
                    suffix = f"：{status_msg}" if status_msg else ""
                    emit(f"旧听悟任务（{resume_trans_id}）已失效（状态码 {code}{suffix}），将重新上传音频…")
                    if on_trans_id:
                        on_trans_id("")
            except Exception as exc:
                emit(f"检查旧任务状态波动（{exc or type(exc).__name__}），将重新上传音频…")

        if not trans_id:
            ext = audio_path.suffix.lower()
            mime_type = MIME_TYPES.get(ext, "application/octet-stream")
            file_size = audio_path.stat().st_size
            show_name = audio_path.stem[:120]
            task_id = f"btq-v2-{int(time.time()*1000)}-{uuid.uuid4().hex[:8]}"

            role_split_map = {"single": 1, "dual": 2, "auto": 0}
            role_split_num = role_split_map.get(speaker_mode, 1)

            emit(f"申请听悟上传地址：{show_name} ({file_size / 1024 / 1024:.1f} MB)")
            gen: dict[str, Any] | None = None
            for gen_attempt in range(1, 3):
                try:
                    gen = await self._request_json(
                        auth,
                        "/api/trans/request?generatePutLink&c=web",
                        method="POST",
                        json_body={
                            "action": "generatePutLink",
                            "version": "1.0",
                            "taskId": task_id,
                            "useSts": 0,
                            "fileSize": file_size,
                            "dirId": 0,
                            "fileContentType": mime_type,
                            "tag": {
                                "showName": show_name,
                                "fileFormat": ext.lstrip("."),
                                "fileType": "local",
                                "lang": "cn",
                                # 1 = 单人演讲（默认防误拆），2 = 双人对话，0 = 多人讨论自动区分
                                "roleSplitNum": role_split_num,
                                "translateSwitch": 0,
                                "transTargetValue": 0,
                                "originalTag": json.dumps({"isVideo": 0}),
                                "client": "web",
                            },
                        },
                        timeout=18.0,
                        # Safely retry connection/gateway errors (request never reached upstream), but handle ReadTimeout via read-before-retry
                        retries=3,
                        retry_read_errors=False,
                    )
                    break
                except RuntimeError as exc:
                    msg = str(exc)
                    is_uncertain_timeout = ("ReadTimeout" in msg) or ("RemoteProtocolError" in msg)
                    if not is_uncertain_timeout or gen_attempt >= 2:
                        raise
                    emit("申请上传地址读取超时（18s），反查听悟云端确认是否已建单…")
                    await asyncio.sleep(2.0)
                    try:
                        existing_cloud = await self._find_cloud_task_by_task_id(auth, task_id)
                    except Exception as chk_exc:
                        emit(f"云端反查失败（{chk_exc or type(chk_exc).__name__}），为防重复建单停止重试")
                        raise exc from chk_exc
                    if existing_cloud is not None:
                        emit(f"云端已存在该任务（transId={existing_cloud.get('transId')}），避免重复建单")
                        raise
                    emit("云端未发现重复记录，安全重试申请上传地址…")
                    task_id = f"btq-v2-{int(time.time()*1000)}-{uuid.uuid4().hex[:8]}"

            assert gen is not None
            data = gen.get("data") or {}
            put_link = data.get("putLink")
            trans_id = data.get("transId")
            if not gen.get("success") or not put_link or not trans_id:
                raise RuntimeError(gen.get("message") or "听悟未返回上传地址")

            check_cancel()
            if on_progress:
                on_progress(15)
            emit("直传音频至 OSS...")

            async def file_chunks():
                with audio_path.open("rb") as fh:
                    while chunk := fh.read(512 * 1024):
                        check_cancel()
                        yield chunk

            for put_attempt in range(1, 3):
                try:
                    async with httpx.AsyncClient(timeout=httpx.Timeout(300.0, connect=20.0), trust_env=False) as client:
                        put_resp = await client.put(
                            put_link,
                            content=file_chunks(),
                            headers={"Content-Type": mime_type, "Content-Length": str(file_size)},
                        )
                        if put_resp.status_code >= 300:
                            raise RuntimeError(f"OSS 上传失败：HTTP {put_resp.status_code}")
                    break
                except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError) as exc:
                    if put_attempt < 2:
                        emit(f"OSS 上传抖动（{type(exc).__name__}），自动重试…")
                        await asyncio.sleep(2.0)
                        continue
                    raise RuntimeError(f"OSS 上传失败（{type(exc).__name__}）：{exc or '连接超时'}") from exc

            if on_progress:
                on_progress(35)
            emit(f"音频上传完成，触发听悟转写（transId={trans_id}）")
            sync_payload = {
                "action": "syncPutLink",
                "version": "1.0",
                "fileLink": data.get("getLink") or put_link,
                "fileSize": file_size,
                "transId": trans_id,
            }
            synced = await self._request_json(
                auth,
                "/api/trans/request?syncPutLink&c=web",
                method="POST",
                json_body=sync_payload,
            )
            if not synced.get("success"):
                raise RuntimeError(synced.get("message") or "听悟同步文件失败")
            if on_trans_id:
                on_trans_id(trans_id)

        started = time.time()
        pct = 40
        consecutive_poll_errors = 0
        consecutive_missing_row = 0
        consecutive_status4 = 0
        resync_attempts = 0
        stable_word_count = 0
        stable_word_polls = 0
        while not resume_already_exportable and time.time() - started < poll_timeout:
            check_cancel()
            try:
                status_resp = await self._request_json(
                    auth,
                    "/api/trans/request?getTransStatus&c=web",
                    method="POST",
                    json_body={
                        "action": "getTransStatus",
                        "version": "1.0",
                        "userId": "",
                        "transIds": [trans_id],
                        "preview": 1,
                    },
                    retries=2,
                )
                consecutive_poll_errors = 0
            except Exception as exc:
                consecutive_poll_errors += 1
                if consecutive_poll_errors >= 5:
                    raise RuntimeError(f"连续 {consecutive_poll_errors} 次轮询听悟状态失败：{exc or type(exc).__name__}") from exc
                emit(f"轮询状态短暂波动（{exc or type(exc).__name__}），5 秒后继续查询…")
                await asyncio.sleep(5.0)
                continue

            rows = status_resp.get("data") or []
            row = rows[0] if isinstance(rows, list) and rows else None
            if row is None:
                consecutive_missing_row += 1
                if consecutive_missing_row >= 3:
                    if on_trans_id:
                        on_trans_id("")
                    raise RuntimeError("听悟云端未找到该任务记录，已自动清理失效断点")
            else:
                consecutive_missing_row = 0
                code = int(row.get("status", -1))
                status_msg = str(row.get("statusMsg") or "").strip()
                if code == 0:
                    break
                if code == 4:
                    consecutive_status4 += 1
                    if consecutive_status4 >= 2 and resync_attempts < 2 and sync_payload is not None:
                        resync_attempts += 1
                        consecutive_status4 = 0
                        emit(f"听悟云端暂未入队（状态码 4），自动补发第 {resync_attempts} 次同步信号…")
                        try:
                            await self._request_json(
                                auth,
                                "/api/trans/request?syncPutLink&c=web",
                                method="POST",
                                json_body=sync_payload,
                                retries=2,
                            )
                        except Exception as resync_exc:
                            emit(f"补发同步信号波动（{resync_exc or type(resync_exc).__name__}），继续轮询…")
                    elif consecutive_status4 >= 3:
                        if on_trans_id:
                            on_trans_id("")
                        raise RuntimeError("听悟云端任务未完成同步或已异常中断（状态码 4）")
                elif code in ACTIVE_TRANS_CODES and not status_msg:
                    consecutive_status4 = 0
                    word_count = int(row.get("wordCount") or 0)
                    if word_count > 0:
                        if word_count == stable_word_count:
                            stable_word_polls += 1
                        else:
                            stable_word_count = word_count
                            stable_word_polls = 1
                        # Once ASR finishes (wordCount > 0 and unchanged for 3 polls / ~15s), export raw transcript directly
                        # without waiting for Tingwu's optional AI-summary post-processing (which occasionally hangs in status=1).
                        if stable_word_polls >= 3:
                            emit(f"云端原文转写已就绪（{word_count} 字），跳过云端摘要等待直接导出原文…")
                            break
                    elif code == 1 and "progress" in row:
                        cloud_age = self._extract_cloud_age_seconds(row, time.time() - started)
                        if self._is_zero_word_stalled(row, time.time() - started, cloud_age):
                            if on_trans_id:
                                on_trans_id("")
                            raise RuntimeError("听悟云端任务长时间停留在 0 字（疑似假死），已自动清理失效断点")
                else:
                    if on_trans_id:
                        on_trans_id("")
                    detail = f"状态码 {code}（{status_msg}）" if status_msg else f"状态码 {code}"
                    raise RuntimeError(f"听悟转写失败（{detail}）")
            pct = min(82, pct + 2)
            if on_progress:
                on_progress(pct)
            await asyncio.sleep(5.0)
        else:
            if not resume_already_exportable:
                if on_trans_id:
                    on_trans_id("")
                raise RuntimeError(f"听悟转写超时（超过 {int(poll_timeout // 60)} 分钟），已自动清理失效断点")

        emit("转写完成，申请导出原文...")
        if on_progress:
            on_progress(86)

        export_req = await self._request_json(
            auth,
            "/api/export/request?c=web",
            method="POST",
            json_body={
                "action": "exportTrans",
                "transIds": [trans_id],
                "userId": user_id,
                "exportDetails": [{"docType": 1, "fileType": 0, "withSpeaker": True, "withTimeStamp": True}],
            },
        )
        export_task_id = (export_req.get("data") or {}).get("exportTaskId")
        if not export_task_id:
            raise RuntimeError(export_req.get("message") or "听悟未返回导出任务 ID")

        export_url: str | None = None
        exp_started = time.time()
        consecutive_export_errors = 0
        while time.time() - exp_started < 180:
            check_cancel()
            try:
                exp_status = await self._request_json(
                    auth,
                    "/api/export/request?c=web",
                    method="POST",
                    json_body={"action": "getExportStatus", "exportTaskId": export_task_id},
                    retries=2,
                )
                consecutive_export_errors = 0
            except Exception as exc:
                consecutive_export_errors += 1
                if consecutive_export_errors >= 5:
                    raise RuntimeError(f"连续 {consecutive_export_errors} 次轮询听悟导出状态失败：{exc or type(exc).__name__}") from exc
                emit(f"导出状态轮询波动（{exc or type(exc).__name__}），稍后重试…")
                await asyncio.sleep(2.5)
                continue
            urls = ((exp_status.get("data") or {}).get("exportUrls")) or []
            matched = next((u for u in urls if u.get("transIdStr") == trans_id), urls[0] if urls else None)
            if matched and matched.get("success") and matched.get("url"):
                export_url = str(matched["url"])
                break
            if matched and matched.get("success") is False:
                raise RuntimeError(matched.get("message") or "听悟导出失败")
            await asyncio.sleep(2.0)

        if not export_url:
            raise RuntimeError("等待听悟导出文件超时")

        self.tmp_dir.mkdir(parents=True, exist_ok=True)
        docx_path = self.tmp_dir / f"{trans_id}.docx"
        for dl_attempt in range(1, 3):
            try:
                async with httpx.AsyncClient(
                    timeout=httpx.Timeout(120.0, connect=15.0),
                    follow_redirects=True,
                    trust_env=False,
                ) as client:
                    dl = await client.get(export_url)
                    if dl.status_code >= 300:
                        raise RuntimeError(f"下载听悟导出文件失败：HTTP {dl.status_code}")
                    docx_path.write_bytes(dl.content)
                break
            except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError) as exc:
                if dl_attempt < 2:
                    emit(f"下载听悟原文抖动（{type(exc).__name__}），自动重试…")
                    await asyncio.sleep(2.0)
                    continue
                raise RuntimeError(f"下载听悟导出文件失败（{type(exc).__name__}）：{exc or '连接超时'}") from exc

        if on_progress:
            on_progress(95)
        emit("解析听悟原文为结构化文稿 IR...")
        ir = parse_tingwu_docx_to_ir(
            docx_path,
            title=title,
            source_url=source_url,
            uploader=uploader,
            published_at=published_at,
            engine="tingwu",
        )
        ir.metadata["trans_id"] = trans_id
        return ir
