from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any


CN_DIGITS = {
    "零": 0,
    "〇": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}


def parse_chinese_number(text: str) -> int | None:
    text = text.strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    if text == "十":
        return 10
    total = 0
    current = 0
    for ch in text:
        if ch in CN_DIGITS:
            current = CN_DIGITS[ch]
        elif ch == "十":
            total += (current or 1) * 10
            current = 0
        elif ch == "百":
            total += (current or 1) * 100
            current = 0
        elif ch == "千":
            total += (current or 1) * 1000
            current = 0
        else:
            return None
    return total + current


EPISODE_PATTERNS = [
    # 1. Explicit series tag inside 【...】 e.g. 【千刀千法（0）】, 【奇衡涨知识（263）】, 【健消系列6】, 【AM2025第七课】
    re.compile(r"【[^】]*?(?:第\s*([0-9一二两三四五六七八九十百零〇]+)\s*[课集期章讲回话节篇])[^】]*】"),
    re.compile(r"【[^】]*?[（(]\s*(\d{1,4})\s*[）)]\s*】"),
    re.compile(r"【[^】]*?(?:系列|案例|第)\s*(\d{1,4})\s*】"),
    # 2. General explicit Chinese episode wording e.g. 第一课 / 第四集 / 二十七课
    re.compile(r"第\s*([0-9一二两三四五六七八九十百零〇]+)\s*[课集期章讲回话节篇]"),
    re.compile(r"(?:^|[\s【\[（(])([一二两三四五六七八九十百零〇]+)\s*[课集期章讲回话]"),
    # 3. Standard EP/P/Vol prefixes or leading numeric index
    re.compile(r"\b(?:EP|E|P|Vol\.?)\s*0*(\d{1,4})\b", re.IGNORECASE),
    re.compile(r"^\s*0*(\d{1,4})[\s.\-_、]"),
    # 4. Bare parenthesized number as last resort (only when no 【...】 tag is present)
    re.compile(r"[（(]\s*(\d{1,3})\s*[）)]"),
]


def extract_episode_order(title: str | None) -> int | None:
    if not title:
        return None
    text = title.strip()
    has_bracket_tag = "【" in text and "】" in text
    for idx, pattern in enumerate(EPISODE_PATTERNS):
        # Avoid mistaking subtitle "(2)" for episode number when the title has a 【series】 tag
        if idx == len(EPISODE_PATTERNS) - 1 and has_bracket_tag:
            continue
        match = pattern.search(text)
        if not match:
            continue
        num = parse_chinese_number(match.group(1))
        if num is not None and 0 <= num < 10000:
            return num
    return None


def format_duration(seconds: Any) -> str:
    if not isinstance(seconds, (int, float)) or seconds <= 0:
        return "--:--"
    total = int(seconds)
    mins, secs = divmod(total, 60)
    hours, mins = divmod(mins, 60)
    if hours:
        return f"{hours}:{mins:02d}:{secs:02d}"
    return f"{mins}:{secs:02d}"


@dataclass
class ResolvedItem:
    external_id: str
    title: str
    source_url: str
    source_type: str = "bilibili"
    uploader: str = ""
    duration_seconds: float | None = None
    duration_label: str = "--:--"
    published_at: str = ""
    episode_order: int | None = None
    source_index: int | None = None
    playlist_item: int | None = None


@dataclass
class ResolvedSource:
    source_type: str
    source_url: str
    title: str
    source_id: str = ""
    uploader: str = ""
    items: list[ResolvedItem] = field(default_factory=list)
