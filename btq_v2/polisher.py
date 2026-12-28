from __future__ import annotations

import difflib
import json
import re
from typing import Any, Callable

import httpx

from btq_v2.models import StructuredTranscript, TranscriptSegment


CHUNK_CHAR_TARGET = 1800
MIN_CHAR_RATIO = 0.85
MAX_CHAR_RATIO = 1.25


SYSTEM_PROMPT = """你是一位极其严谨的中文语音转录校对编辑。
你的任务是对语音识别（ASR）生成的口语逐字稿做「无损精校」：
1. 仅修正明显的同音错别字、专有名词错误、英文术语拼写错误，以及明显影响阅读的标点/断句错误。
2. 严禁删减句子、严禁总结压缩、严禁改写说话人的口语风格或增补原文没有的观点。
3. 输入是一个 JSON 数组，每项包含 {"i": 序号, "text": "段落文本"}。
4. 必须严格返回相同长度、相同序号 "i" 的 JSON 数组：[{"i": 序号, "text": "校对后的段落文本"}, ...]。
5. 只输出合法 JSON，不要输出 markdown 代码块围栏或任何解释文字。"""


def build_chunks(segments: list[TranscriptSegment], max_chars: int = CHUNK_CHAR_TARGET) -> list[list[tuple[int, TranscriptSegment]]]:
    chunks: list[list[tuple[int, TranscriptSegment]]] = []
    current: list[tuple[int, TranscriptSegment]] = []
    current_len = 0

    for idx, seg in enumerate(segments):
        seg_len = len(seg.text or "")
        if current and current_len + seg_len > max_chars:
            chunks.append(current)
            current = []
            current_len = 0
        current.append((idx, seg))
        current_len += seg_len

    if current:
        chunks.append(current)
    return chunks


def _extract_json_array(raw: str) -> list[dict[str, Any]]:
    text = raw.strip()
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", text)
    if fence:
        text = fence.group(1).strip()
    start = text.find("[")
    end = text.rfind("]")
    if start >= 0 and end > start:
        text = text[start : end + 1]
    parsed = json.loads(text)
    if isinstance(parsed, dict) and isinstance(parsed.get("segments"), list):
        return parsed["segments"]
    if not isinstance(parsed, list):
        raise ValueError("模型未返回 JSON 数组")
    return parsed


def compute_segment_diffs(
    raw_segments: list[TranscriptSegment],
    polished_segments: list[TranscriptSegment],
) -> tuple[list[dict[str, Any]], int]:
    """Compute inline character-level diff ops for each segment pair."""
    diffs: list[dict[str, Any]] = []
    changed_count = 0
    total = max(len(raw_segments), len(polished_segments))
    for idx in range(total):
        raw_seg = raw_segments[idx] if idx < len(raw_segments) else None
        pol_seg = polished_segments[idx] if idx < len(polished_segments) else None
        a = raw_seg.text if raw_seg else ""
        b = pol_seg.text if pol_seg else ""
        changed = a != b
        if changed:
            changed_count += 1
        ops: list[dict[str, str]] = []
        if not changed:
            ops.append({"op": "eq", "text": b})
        else:
            matcher = difflib.SequenceMatcher(None, a, b, autojunk=False)
            for tag, i1, i2, j1, j2 in matcher.get_opcodes():
                if tag == "equal":
                    ops.append({"op": "eq", "text": b[j1:j2]})
                elif tag == "delete":
                    ops.append({"op": "del", "text": a[i1:i2]})
                elif tag == "insert":
                    ops.append({"op": "ins", "text": b[j1:j2]})
                elif tag == "replace":
                    ops.append({"op": "del", "text": a[i1:i2]})
                    ops.append({"op": "ins", "text": b[j1:j2]})
        diffs.append(
            {
                "index": idx,
                "start": (pol_seg or raw_seg).start if (pol_seg or raw_seg) else None,
                "speaker": (pol_seg or raw_seg).speaker if (pol_seg or raw_seg) else None,
                "changed": changed,
                "ops": ops,
            }
        )
    return diffs, changed_count


class LlmPolisher:
    """OpenAI-compatible lossless transcript polisher with chunking and length guardrails."""

    @staticmethod
    def _endpoint(base_url: str) -> str:
        clean = base_url.strip().rstrip("/")
        if clean.endswith("/chat/completions"):
            return clean
        return f"{clean}/chat/completions"

    async def test_connection(self, *, base_url: str, api_key: str, model: str) -> dict[str, Any]:
        if not base_url.strip():
            raise ValueError("请填写 API Base URL")
        if not api_key.strip():
            raise ValueError("请填写 API Key")
        if not model.strip():
            raise ValueError("请填写模型名称")

        url = self._endpoint(base_url)
        async with httpx.AsyncClient(timeout=25.0) as client:
            resp = await client.post(
                url,
                headers={"Authorization": f"Bearer {api_key.strip()}", "Content-Type": "application/json"},
                json={
                    "model": model.strip(),
                    "temperature": 0,
                    "max_tokens": 16,
                    "messages": [{"role": "user", "content": "回复 OK"}],
                },
            )
        if resp.status_code >= 400:
            detail = resp.text[:240]
            try:
                err = resp.json()
                detail = (err.get("error") or {}).get("message") or err.get("message") or detail
            except Exception:
                pass
            raise RuntimeError(f"模型连接失败（HTTP {resp.status_code}）：{detail}")
        data = resp.json()
        reply = (((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
        return {"ok": True, "model": model.strip(), "reply": reply[:40]}

    async def _call_chunk(
        self,
        *,
        client: httpx.AsyncClient,
        url: str,
        api_key: str,
        model: str,
        context_header: str,
        chunk: list[tuple[int, TranscriptSegment]],
        strict_retry: bool = False,
    ) -> dict[int, str]:
        payload_items = [{"i": idx, "text": seg.text} for idx, seg in chunk]
        extra_warn = (
            "\n【重要警告】上一次输出字数缩水或缺失段落，请务必逐句保留全部信息，绝不压缩删减！"
            if strict_retry
            else ""
        )
        user_prompt = (
            f"{context_header}{extra_warn}\n\n"
            f"请校对以下段落并原样按 JSON 数组返回：\n"
            f"{json.dumps(payload_items, ensure_ascii=False)}"
        )

        resp = await client.post(
            url,
            headers={"Authorization": f"Bearer {api_key.strip()}", "Content-Type": "application/json"},
            json={
                "model": model.strip(),
                "temperature": 0.1,
                "messages": [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": user_prompt},
                ],
            },
        )
        if resp.status_code >= 400:
            detail = resp.text[:200]
            try:
                err = resp.json()
                detail = (err.get("error") or {}).get("message") or err.get("message") or detail
            except Exception:
                pass
            raise RuntimeError(f"LLM 请求失败（HTTP {resp.status_code}）：{detail}")

        data = resp.json()
        content = (((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
        rows = _extract_json_array(content)

        result: dict[int, str] = {}
        for row in rows:
            if not isinstance(row, dict) or "i" not in row or "text" not in row:
                continue
            result[int(row["i"])] = str(row["text"]).strip()
        return result

    @staticmethod
    def validate_chunk_result(
        chunk: list[tuple[int, TranscriptSegment]],
        mapped: dict[int, str],
    ) -> tuple[bool, str]:
        expected_ids = [idx for idx, _ in chunk]
        missing = [idx for idx in expected_ids if idx not in mapped or not mapped[idx]]
        if missing:
            return False, f"缺失段落索引 {missing}"

        orig_chars = sum(len(seg.text or "") for _, seg in chunk)
        new_chars = sum(len(mapped[idx]) for idx in expected_ids)
        if orig_chars >= 40:
            ratio = new_chars / max(orig_chars, 1)
            if ratio < MIN_CHAR_RATIO:
                return False, f"字数异常缩水（{orig_chars} → {new_chars}，比例 {ratio:.2f}）"
            if ratio > MAX_CHAR_RATIO:
                return False, f"字数异常膨胀（{orig_chars} → {new_chars}，比例 {ratio:.2f}）"
        return True, "ok"

    async def polish_transcript(
        self,
        raw_ir: StructuredTranscript,
        *,
        base_url: str,
        api_key: str,
        model: str,
        collection_name: str = "",
        glossary_hints: str = "",
        on_log: Callable[[str], None] | None = None,
        on_progress: Callable[[int], None] | None = None,
        is_cancelled: Callable[[], bool] | None = None,
    ) -> tuple[StructuredTranscript, dict[str, Any]]:
        def emit(msg: str) -> None:
            if on_log:
                on_log(msg)

        if not raw_ir.segments:
            raise ValueError("文稿段落为空，无需精校")

        url = self._endpoint(base_url)
        context_lines = [
            f"合集名称：{collection_name or '未分类'}",
            f"单集标题：{raw_ir.title}",
        ]
        if raw_ir.uploader:
            context_lines.append(f"作者 / UP 主：{raw_ir.uploader}")
        if glossary_hints.strip():
            context_lines.append(f"优先采用的专有名词写法：{glossary_hints.strip()}")
        context_header = "\n".join(context_lines)

        chunks = build_chunks(raw_ir.segments)
        emit(f"开始 AI 无损精校：共 {len(raw_ir.segments)} 段，拆分为 {len(chunks)} 块（模型：{model}）")

        polished_segments: list[TranscriptSegment] = [seg.model_copy() for seg in raw_ir.segments]
        fallback_chunks = 0

        async with httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=20.0)) as client:
            for c_idx, chunk in enumerate(chunks, start=1):
                if is_cancelled and is_cancelled():
                    raise RuntimeError("任务已被用户取消")

                accepted = False
                last_reason = ""
                for attempt in range(2):
                    try:
                        mapped = await self._call_chunk(
                            client=client,
                            url=url,
                            api_key=api_key,
                            model=model,
                            context_header=context_header,
                            chunk=chunk,
                            strict_retry=(attempt == 1),
                        )
                        ok, reason = self.validate_chunk_result(chunk, mapped)
                        if ok:
                            for seg_idx, _ in chunk:
                                polished_segments[seg_idx] = TranscriptSegment(
                                    start=raw_ir.segments[seg_idx].start,
                                    end=raw_ir.segments[seg_idx].end,
                                    speaker=raw_ir.segments[seg_idx].speaker,
                                    text=mapped[seg_idx],
                                )
                            accepted = True
                            break
                        last_reason = reason
                        emit(f"第 {c_idx}/{len(chunks)} 块触发字数/结构护栏（{reason}），自动重试…")
                    except Exception as exc:
                        last_reason = str(exc)
                        if attempt == 0:
                            emit(f"第 {c_idx}/{len(chunks)} 块请求异常（{last_reason}），重试一次…")
                        else:
                            raise

                if not accepted:
                    fallback_chunks += 1
                    emit(f"第 {c_idx}/{len(chunks)} 块护栏拦截（{last_reason}），已保留该块原文以确保不丢内容")

                if on_progress:
                    on_progress(min(95, int((c_idx / len(chunks)) * 92)))

        _, changed_segments = compute_segment_diffs(raw_ir.segments, polished_segments)
        polished_ir = raw_ir.model_copy(
            update={
                "segments": polished_segments,
                "metadata": {
                    **(raw_ir.metadata or {}),
                    "polished_model": model,
                    "changed_segments": changed_segments,
                    "fallback_chunks": fallback_chunks,
                },
            }
        )
        return polished_ir, {
            "total_chunks": len(chunks),
            "fallback_chunks": fallback_chunks,
            "changed_segments": changed_segments,
        }
