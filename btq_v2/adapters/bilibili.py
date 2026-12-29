from __future__ import annotations

import asyncio
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

import httpx

from btq_v2.adapters.base import ResolvedItem, ResolvedSource, extract_episode_order, format_duration
from btq_v2.bilibili_auth import netscape_to_cookie_header
from btq_v2.credentials import CredentialStore
from btq_v2.renderer import safe_filename


ALLOWED_HOSTS_SUFFIXES = (
    "bilibili.com",
    "b23.tv",
    "youtube.com",
    "youtu.be",
    "xiaoyuzhoufm.com",
)

BILI_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"


def extract_mid(raw: str) -> str | None:
    value = raw.strip()
    if value.isdigit() and 4 <= len(value) <= 16:
        return value
    m = re.search(r"space\.bilibili\.com/(\d+)", value)
    return m.group(1) if m else None


def extract_fid(url: str) -> str | None:
    parsed = urlparse(url)
    qs = parse_qs(parsed.query)
    if qs.get("fid") and qs["fid"][0].isdigit():
        return qs["fid"][0]
    m = re.search(r"(?:fid=|/ml)(\d+)", url)
    return m.group(1) if m else None


def extract_season_or_series(url: str) -> tuple[str | None, str | None, str | None]:
    """Return (mid, kind['season'|'series'], list_id) if URL is a Bilibili season/series collection."""
    mid = extract_mid(url)
    parsed = urlparse(url)
    qs = parse_qs(parsed.query)
    if qs.get("season_id") and qs["season_id"][0].isdigit():
        return mid, "season", qs["season_id"][0]
    if qs.get("series_id") and qs["series_id"][0].isdigit():
        return mid, "series", qs["series_id"][0]
    if "collectiondetail" in parsed.path and qs.get("sid") and qs["sid"][0].isdigit():
        return mid, "season", qs["sid"][0]
    if "seriesdetail" in parsed.path and qs.get("sid") and qs["sid"][0].isdigit():
        return mid, "series", qs["sid"][0]
    m = re.search(r"/lists/(\d+)", parsed.path)
    if m:
        kind = (qs.get("type") or ["season"])[0].lower()
        return mid, ("series" if kind == "series" else "season"), m.group(1)
    return mid, None, None


def detect_source_kind(raw_url: str, requested_type: str = "auto") -> tuple[str, str]:
    value = raw_url.strip()
    if not value:
        raise ValueError("请输入来源链接或 B 站 UP 的 UID")
    if value.isdigit():
        return f"https://space.bilibili.com/{value}/video", "uploader"

    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("链接格式无效，请输入 http(s) 链接")

    host = parsed.hostname.lower()
    if not any(host == suffix or host.endswith(f".{suffix}") for suffix in ALLOWED_HOSTS_SUFFIXES):
        raise ValueError(f"暂不支持该站点域名：{host}（当前支持 B 站、YouTube、小宇宙）")

    if requested_type and requested_type != "auto":
        return value, requested_type

    if "bilibili.com" in host or host == "b23.tv":
        if "favlist" in value or "fid=" in value or "/ml" in parsed.path:
            return value, "favorite"
        _, col_kind, col_id = extract_season_or_series(value)
        if col_kind and col_id:
            return value, "collection"
        if "space.bilibili.com" in host:
            return value, "uploader"
        return value, "video"

    if "youtube.com" in host or host == "youtu.be":
        if "list=" in value or "/@" in parsed.path or "/channel/" in parsed.path:
            return value, "youtube_playlist"
        return value, "youtube_video"

    return value, "podcast"


def bvid_from_url(url: str) -> str | None:
    match = re.search(r"\b(BV[0-9A-Za-z]+)\b", url)
    return match.group(1) if match else None


def _date_from_ts(ts: Any) -> str:
    if isinstance(ts, (int, float)) and ts > 0:
        return datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%Y-%m-%d")
    return ""


def _published_from_info(info: dict[str, Any]) -> str:
    ts = info.get("timestamp") or info.get("release_timestamp")
    d = _date_from_ts(ts)
    if d:
        return d
    upload_date = str(info.get("upload_date") or "").strip()
    if len(upload_date) == 8 and upload_date.isdigit():
        return f"{upload_date[:4]}-{upload_date[4:6]}-{upload_date[6:8]}"
    return ""


class MediaUrlAdapter:
    """Unified URL resolver & audio downloader (native Bilibili APIs + yt-dlp SDK)."""

    def __init__(self, credentials: CredentialStore) -> None:
        self.credentials = credentials

    def _cookie_file(self, url: str) -> str | None:
        if "bilibili.com" in url or "b23.tv" in url:
            path = self.credentials.materialize_bilibili_cookie_file()
            return str(path) if path else None
        return None

    def _bili_headers(self, referer: str = "https://www.bilibili.com/") -> dict[str, str]:
        headers = {"User-Agent": BILI_UA, "Referer": referer}
        cookie_text = self.credentials.load_bilibili_cookie() or ""
        cookie_hdr = netscape_to_cookie_header(cookie_text)
        if cookie_hdr:
            headers["Cookie"] = cookie_hdr
        return headers

    # ---------- Native Bilibili Uploader Group Explorer ----------
    async def fetch_uploader_groups(self, raw_query: str) -> dict[str, Any]:
        mid = extract_mid(raw_query)
        if not mid:
            raise ValueError("请输入 B 站 UP 主的纯数字 UID 或空间链接（如 123456）")

        headers = self._bili_headers(referer=f"https://space.bilibili.com/{mid}/")
        async with httpx.AsyncClient(headers=headers, timeout=15.0) as client:
            r_fav, r_ss = await asyncio.gather(
                client.get("https://api.bilibili.com/x/v3/fav/folder/created/list-all", params={"up_mid": mid}),
                client.get(
                    "https://api.bilibili.com/x/polymer/web-space/seasons_series_list",
                    params={"mid": mid, "page_num": 1, "page_size": 20},
                ),
            )

        groups: list[dict[str, Any]] = []
        uploader_name = ""

        # 1. Public created favlists
        fav_json = r_fav.json() if r_fav.status_code == 200 else {}
        for f in (fav_json.get("data") or {}).get("list") or []:
            fid = str(f.get("id") or "")
            title = str(f.get("title") or "").strip()
            count = int(f.get("media_count") or 0)
            if not fid or not title or count <= 0:
                continue
            groups.append(
                {
                    "kind": "favorite",
                    "kind_label": "收藏夹",
                    "id": fid,
                    "title": title,
                    "count": count,
                    "source_url": f"https://space.bilibili.com/{mid}/favlist?fid={fid}&ftype=create",
                    "source_type": "favorite",
                }
            )

        # 2. Seasons & Series
        ss_json = r_ss.json() if r_ss.status_code == 200 else {}
        items_lists = ((ss_json.get("data") or {}).get("items_lists")) or {}
        for s in items_lists.get("seasons_list") or []:
            meta = s.get("meta") or {}
            sid = str(meta.get("season_id") or "")
            name = str(meta.get("name") or "").strip()
            total = int(meta.get("total") or 0)
            if not sid or not name or total <= 0:
                continue
            groups.append(
                {
                    "kind": "season",
                    "kind_label": "合集",
                    "id": sid,
                    "title": name,
                    "count": total,
                    "source_url": f"https://space.bilibili.com/{mid}/channel/collectiondetail?sid={sid}",
                    "source_type": "collection",
                }
            )
        for s in items_lists.get("series_list") or []:
            meta = s.get("meta") or {}
            sid = str(meta.get("series_id") or "")
            name = str(meta.get("name") or "").strip()
            total = int(meta.get("total") or 0)
            if not sid or not name or total <= 0:
                continue
            groups.append(
                {
                    "kind": "series",
                    "kind_label": "系列",
                    "id": sid,
                    "title": name,
                    "count": total,
                    "source_url": f"https://space.bilibili.com/{mid}/channel/seriesdetail?sid={sid}",
                    "source_type": "collection",
                }
            )

        # Try fetching uploader nickname from first favlist info if available
        if groups:
            first_fav = next((g for g in groups if g["kind"] == "favorite"), None)
            if first_fav:
                try:
                    async with httpx.AsyncClient(headers=headers, timeout=10.0) as client:
                        info_r = await client.get(
                            "https://api.bilibili.com/x/v3/fav/folder/info",
                            params={"media_id": first_fav["id"]},
                        )
                        uploader_name = str(((info_r.json().get("data") or {}).get("upper") or {}).get("name") or "")
                except Exception:
                    pass

        return {
            "mid": mid,
            "uploader": uploader_name or f"UP {mid}",
            "groups": groups,
        }

    # ---------- Native Bilibili Favlist / Season / Series Resolvers ----------
    async def _resolve_bili_favlist_native(self, fid: str, url: str) -> ResolvedSource:
        headers = self._bili_headers(referer=url)
        items: list[ResolvedItem] = []
        title = "B 站收藏夹"
        uploader = ""
        idx = 0

        async with httpx.AsyncClient(headers=headers, timeout=20.0) as client:
            for page in range(1, 35):
                resp = await client.get(
                    "https://api.bilibili.com/x/v3/fav/resource/list",
                    params={"media_id": fid, "pn": page, "ps": 20, "platform": "web"},
                )
                data = resp.json()
                if data.get("code") != 0:
                    raise RuntimeError(data.get("message") or f"收藏夹接口错误（code={data.get('code')}）")
                payload = data.get("data") or {}
                info = payload.get("info") or {}
                if page == 1:
                    title = str(info.get("title") or title).strip()
                    uploader = str((info.get("upper") or {}).get("name") or "").strip()
                medias = payload.get("medias") or []
                for m in medias:
                    if not isinstance(m, dict):
                        continue
                    bvid = str(m.get("bvid") or m.get("bv_id") or "").strip()
                    m_title = str(m.get("title") or "").strip()
                    if not bvid or m_title == "已失效视频":
                        continue
                    idx += 1
                    dur = m.get("duration")
                    upper_name = str((m.get("upper") or {}).get("name") or uploader).strip()
                    pub = _date_from_ts(m.get("pubtime") or m.get("ctime"))
                    items.append(
                        ResolvedItem(
                            external_id=bvid,
                            title=m_title,
                            source_url=f"https://www.bilibili.com/video/{bvid}/",
                            source_type="favorite",
                            uploader=upper_name,
                            duration_seconds=float(dur) if isinstance(dur, (int, float)) else None,
                            duration_label=format_duration(dur),
                            published_at=pub,
                            episode_order=extract_episode_order(m_title),
                            source_index=idx,
                        )
                    )
                if not payload.get("has_more") or not medias:
                    break

        return ResolvedSource(
            source_type="favorite",
            source_url=url,
            title=title,
            source_id=fid,
            uploader=uploader,
            items=items,
        )

    async def _resolve_bili_season_native(self, mid: str, season_id: str, url: str) -> ResolvedSource:
        headers = self._bili_headers(referer=url)
        items: list[ResolvedItem] = []
        title = "B 站合集"
        idx = 0

        async with httpx.AsyncClient(headers=headers, timeout=20.0) as client:
            for page in range(1, 25):
                resp = await client.get(
                    "https://api.bilibili.com/x/polymer/web-space/seasons_archives_list",
                    params={"mid": mid, "season_id": season_id, "page_num": page, "page_size": 30},
                )
                data = resp.json()
                if data.get("code") != 0:
                    raise RuntimeError(data.get("message") or f"合集接口错误（code={data.get('code')}）")
                payload = data.get("data") or {}
                meta = payload.get("meta") or {}
                if page == 1 and meta.get("name"):
                    title = str(meta["name"]).strip()
                archives = payload.get("archives") or []
                for a in archives:
                    bvid = str(a.get("bvid") or "").strip()
                    a_title = str(a.get("title") or "").strip()
                    if not bvid:
                        continue
                    idx += 1
                    dur = a.get("duration")
                    items.append(
                        ResolvedItem(
                            external_id=bvid,
                            title=a_title or f"条目 {idx}",
                            source_url=f"https://www.bilibili.com/video/{bvid}/",
                            source_type="collection",
                            uploader="",
                            duration_seconds=float(dur) if isinstance(dur, (int, float)) else None,
                            duration_label=format_duration(dur),
                            published_at=_date_from_ts(a.get("pubdate") or a.get("ctime")),
                            episode_order=extract_episode_order(a_title),
                            source_index=idx,
                        )
                    )
                total = int((payload.get("page") or {}).get("total") or 0)
                if not archives or idx >= total:
                    break

        return ResolvedSource(
            source_type="collection",
            source_url=url,
            title=title,
            source_id=season_id,
            uploader="",
            items=items,
        )

    async def _resolve_bili_series_native(self, mid: str, series_id: str, url: str) -> ResolvedSource:
        headers = self._bili_headers(referer=url)
        items: list[ResolvedItem] = []
        title = "B 站系列"
        idx = 0

        async with httpx.AsyncClient(headers=headers, timeout=20.0) as client:
            meta_r = await client.get("https://api.bilibili.com/x/series/series", params={"series_id": series_id})
            if meta_r.status_code == 200:
                m_name = ((meta_r.json().get("data") or {}).get("meta") or {}).get("name")
                if m_name:
                    title = str(m_name).strip()

            for page in range(1, 25):
                resp = await client.get(
                    "https://api.bilibili.com/x/series/archives",
                    params={"mid": mid, "series_id": series_id, "pn": page, "ps": 30},
                )
                data = resp.json()
                if data.get("code") != 0:
                    raise RuntimeError(data.get("message") or f"系列接口错误（code={data.get('code')}）")
                payload = data.get("data") or {}
                archives = payload.get("archives") or []
                for a in archives:
                    bvid = str(a.get("bvid") or "").strip()
                    a_title = str(a.get("title") or "").strip()
                    if not bvid:
                        continue
                    idx += 1
                    dur = a.get("duration")
                    items.append(
                        ResolvedItem(
                            external_id=bvid,
                            title=a_title or f"条目 {idx}",
                            source_url=f"https://www.bilibili.com/video/{bvid}/",
                            source_type="collection",
                            uploader="",
                            duration_seconds=float(dur) if isinstance(dur, (int, float)) else None,
                            duration_label=format_duration(dur),
                            published_at=_date_from_ts(a.get("pubdate") or a.get("ctime")),
                            episode_order=extract_episode_order(a_title),
                            source_index=idx,
                        )
                    )
                total = int((payload.get("page") or {}).get("total") or 0)
                if not archives or idx >= total:
                    break

        return ResolvedSource(
            source_type="collection",
            source_url=url,
            title=title,
            source_id=series_id,
            uploader="",
            items=items,
        )

    async def resolve(self, raw_url: str, source_type: str = "auto") -> ResolvedSource:
        url, detected_type = detect_source_kind(raw_url, source_type)

        # Prefer fast native Bilibili APIs for favlists & seasons/series (100% real titles/dates/durations)
        if detected_type == "favorite":
            fid = extract_fid(url)
            if fid:
                try:
                    return await self._resolve_bili_favlist_native(fid, url)
                except Exception:
                    pass
        elif detected_type == "collection":
            mid, col_kind, col_id = extract_season_or_series(url)
            if mid and col_kind == "season" and col_id:
                try:
                    return await self._resolve_bili_season_native(mid, col_id, url)
                except Exception:
                    pass
            elif mid and col_kind == "series" and col_id:
                try:
                    return await self._resolve_bili_series_native(mid, col_id, url)
                except Exception:
                    pass

        return await asyncio.to_thread(self._resolve_sync, url, detected_type)

    def _resolve_sync(self, url: str, source_type: str) -> ResolvedSource:
        import yt_dlp

        cookie_file = self._cookie_file(url)
        is_bili_video = source_type == "video" and ("bilibili.com" in url or "b23.tv" in url)
        has_explicit_p = "p=" in urlparse(url).query
        is_single = (source_type in {"youtube_video", "podcast"}) or (is_bili_video and has_explicit_p)
        opts: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
            "noplaylist": is_single,
            "extract_flat": False if (is_single or is_bili_video) else "in_playlist",
            "socket_timeout": 20,
            "retries": 3,
        }
        if cookie_file:
            opts["cookiefile"] = cookie_file

        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=False)
        except Exception as exc:
            msg = str(exc)
            if "412" in msg or "352" in msg:
                msg = f"{msg}。如需解析受限 UP 投稿或私密收藏夹，请在设置页完成 B 站连接。"
            raise RuntimeError(f"来源解析失败：{msg}") from exc

        if not isinstance(info, dict):
            raise RuntimeError("未解析到有效媒体信息")

        source_title = str(info.get("title") or "新建来源集合").strip()
        source_uploader = str(info.get("uploader") or info.get("channel") or "").strip()
        source_id = str(info.get("id") or "")

        raw_entries = info.get("entries")
        if raw_entries is not None:
            entries = [e for e in raw_entries if isinstance(e, dict)]
        else:
            entries = [info]

        items: list[ResolvedItem] = []
        for idx, entry in enumerate(entries, start=1):
            entry_url = str(entry.get("webpage_url") or entry.get("url") or url).strip()
            if entry_url and not entry_url.startswith(("http://", "https://")):
                entry_id = str(entry.get("id") or entry_url)
                if entry_id.startswith("BV"):
                    entry_url = f"https://www.bilibili.com/video/{entry_id}/"
            ext_id = str(entry.get("id") or bvid_from_url(entry_url) or f"item-{idx}")
            title = str(entry.get("title") or f"条目 {idx}").strip()
            duration = entry.get("duration")
            items.append(
                ResolvedItem(
                    external_id=ext_id,
                    title=title,
                    source_url=entry_url,
                    source_type=source_type,
                    uploader=str(entry.get("uploader") or entry.get("channel") or source_uploader).strip(),
                    duration_seconds=float(duration) if isinstance(duration, (int, float)) else None,
                    duration_label=str(entry.get("duration_string") or format_duration(duration)),
                    published_at=_published_from_info(entry),
                    episode_order=extract_episode_order(title),
                    source_index=idx,
                    playlist_item=idx if "_" in ext_id else None,
                )
            )

        return ResolvedSource(
            source_type=source_type,
            source_url=url,
            title=source_title,
            source_id=source_id,
            uploader=source_uploader,
            items=items,
        )

    async def download_audio(
        self,
        *,
        url: str,
        external_id: str,
        title: str,
        dest_dir: Path,
        playlist_item: int | None = None,
        on_progress: Callable[[int], None] | None = None,
        is_cancelled: Callable[[], bool] | None = None,
        timeout_seconds: float = 600.0,
    ) -> Path:
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(
                    self._download_sync,
                    url,
                    external_id,
                    title,
                    dest_dir,
                    playlist_item,
                    on_progress,
                    is_cancelled,
                ),
                timeout=timeout_seconds,
            )
        except asyncio.TimeoutError as exc:
            raise RuntimeError(f"音频下载超时（超过 {int(timeout_seconds // 60)} 分钟），已中止以防阻塞队列") from exc

    def _download_sync(
        self,
        url: str,
        external_id: str,
        title: str,
        dest_dir: Path,
        playlist_item: int | None,
        on_progress: Callable[[int], None] | None,
        is_cancelled: Callable[[], bool] | None,
    ) -> Path:
        import yt_dlp

        dest_dir.mkdir(parents=True, exist_ok=True)
        stem = safe_filename(f"{title}-{external_id}", fallback=external_id, limit=100)
        outtmpl = str(dest_dir / f"{stem}.%(ext)s")

        def progress_hook(status: dict[str, Any]) -> None:
            if is_cancelled and is_cancelled():
                raise RuntimeError("任务已被用户取消")
            st = status.get("status")
            if st == "downloading":
                total = status.get("total_bytes") or status.get("total_bytes_estimate") or 0
                dl = status.get("downloaded_bytes") or 0
                if total > 0 and on_progress:
                    pct = max(1, min(92, int((dl / total) * 92)))
                    on_progress(pct)
            elif st == "finished" and on_progress:
                on_progress(95)

        opts: dict[str, Any] = {
            "format": "bestaudio/best",
            "noplaylist": True,
            "outtmpl": outtmpl,
            "quiet": True,
            "no_warnings": True,
            "socket_timeout": 20,
            "retries": 3,
            "fragment_retries": 3,
            "progress_hooks": [progress_hook],
            "postprocessors": [
                {
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "m4a",
                    "preferredquality": "0",
                }
            ],
        }
        cookie_file = self._cookie_file(url)
        if cookie_file:
            opts["cookiefile"] = cookie_file
        if playlist_item:
            opts["playlist_items"] = str(playlist_item)

        started = time.time() - 1
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.extract_info(url, download=True)
        except Exception:
            for part in dest_dir.glob(f"{stem}.*.part"):
                part.unlink(missing_ok=True)
            raise

        expected = dest_dir / f"{stem}.m4a"
        if expected.is_file():
            return expected

        candidates = [
            p for p in dest_dir.iterdir()
            if p.is_file() and p.suffix.lower() in {".m4a", ".mp3", ".wav", ".opus"} and p.stat().st_mtime >= started
        ]
        if not candidates:
            raise RuntimeError("音频下载完成但未找到输出文件")
        return max(candidates, key=lambda p: p.stat().st_mtime)
