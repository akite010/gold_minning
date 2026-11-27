"""Data crawler & local cache manager for XSMB 500-day history (27 prizes/day).

Primary source: GitHub public dataset `khiemdoan/vietnam-lottery-xsmb-analysis`
(clean JSON with all 27 2-digit prizes updated daily).
Real-time supplement: `xskt.com.vn/rss-feed/mien-bac-xsmb.rss` (updated right after
18:15 draw so today's result is captured immediately even before GitHub updates).
"""

from __future__ import annotations

import json
import re
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any

from .config import (
    GITHUB_2D_URL,
    HISTORY_FILE,
    HISTORY_WINDOW_DAYS,
    NUM_PRIZES,
    PRIZE_KEYS,
    XSKT_RSS_URL,
)

VN_TZ = timezone(timedelta(hours=7))


def _http_get(url: str, timeout: int = 15) -> bytes:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; XSTK-SimBot/1.0)",
            "Accept": "*/*",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def normalize_draw(date_str: str, prizes_map: dict[str, int], source: str) -> dict[str, Any] | None:
    """Validate and normalize a single draw day into canonical format."""
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_str):
        return None
    numbers: list[int] = []
    clean_map: dict[str, str] = {}
    for key in PRIZE_KEYS:
        if key not in prizes_map or prizes_map[key] is None:
            return None
        val = int(prizes_map[key]) % 100
        if not (0 <= val <= 99):
            return None
        numbers.append(val)
        clean_map[key] = f"{val:02d}"
    if len(numbers) != NUM_PRIZES:
        return None
    return {
        "date": date_str,
        "numbers": numbers,          # list of 27 ints in 0..99
        "prizes": clean_map,         # dict of prize_key -> "00".."99"
        "source": source,
    }


def fetch_github_history(limit: int = HISTORY_WINDOW_DAYS + 60) -> list[dict[str, Any]]:
    """Fetch recent draws from the public GitHub 2-digit XSMB JSON dataset."""
    raw = _http_get(GITHUB_2D_URL, timeout=20)
    rows = json.loads(raw.decode("utf-8"))
    draws: list[dict[str, Any]] = []
    # Slice tail first to stay fast even with 7,600+ historical days
    for row in rows[-(limit + 30):]:
        date_str = str(row.get("date", ""))[:10]
        item = normalize_draw(date_str, row, source="github-xsmb")
        if item is not None:
            draws.append(item)
    return draws[-limit:]


def parse_xskt_rss(xml_bytes: bytes, reference_year: int | None = None) -> list[dict[str, Any]]:
    """Parse xskt.com.vn RSS XML into canonical draw records (all 27 prizes)."""
    root = ET.fromstring(xml_bytes.decode("utf-8", errors="replace"))
    now_vn = datetime.now(VN_TZ)
    ref_year = reference_year or now_vn.year

    draws: list[dict[str, Any]] = []
    for item in root.findall("./channel/item"):
        title = (item.findtext("title") or "").strip()
        desc = (item.findtext("description") or "").strip()
        link = (item.findtext("link") or "").strip()

        # Try full date from link first (e.g. ng-26-11-2026) or title (dd/mm)
        date_str: str | None = None
        m_link = re.search(r"(\d{1,2})-(\d{1,2})-(\d{4})", link)
        if m_link:
            d, m, y = int(m_link.group(1)), int(m_link.group(2)), int(m_link.group(3))
            date_str = f"{y:04d}-{m:02d}-{d:02d}"
        else:
            m_title = re.search(r"NGÀY\s+(\d{1,2})/(\d{1,2})", title, flags=re.IGNORECASE)
            if m_title:
                d, m = int(m_title.group(1)), int(m_title.group(2))
                y = ref_year
                # Handle Dec->Jan year rollover cleanly
                if m == 12 and now_vn.month == 1:
                    y -= 1
                date_str = f"{y:04d}-{m:02d}-{d:02d}"
        if not date_str:
            continue

        # Parse prize lines: ĐB, 1, 2, 3, 4, 5, 6, 7
        tier_patterns = [
            ("ĐB", ["special"]),
            ("1", ["prize1"]),
            ("2", ["prize2_1", "prize2_2"]),
            ("3", ["prize3_1", "prize3_2", "prize3_3", "prize3_4", "prize3_5", "prize3_6"]),
            ("4", ["prize4_1", "prize4_2", "prize4_3", "prize4_4"]),
            ("5", ["prize5_1", "prize5_2", "prize5_3", "prize5_4", "prize5_5", "prize5_6"]),
            ("6", ["prize6_1", "prize6_2", "prize6_3"]),
            ("7", ["prize7_1", "prize7_2", "prize7_3", "prize7_4"]),
        ]
        lines = [ln.strip() for ln in desc.splitlines() if ln.strip()]
        prizes_map: dict[str, int] = {}
        ok = True
        for prefix, keys in tier_patterns:
            matched_line = next(
                (ln for ln in lines if re.match(rf"^{re.escape(prefix)}\s*:", ln)),
                None,
            )
            if not matched_line:
                ok = False
                break
            body = matched_line.split(":", 1)[1]
            nums = re.findall(r"\d+", body)
            if len(nums) != len(keys):
                ok = False
                break
            for k, token in zip(keys, nums):
                prizes_map[k] = int(token[-2:])

        if ok:
            rec = normalize_draw(date_str, prizes_map, source="xskt-rss")
            if rec is not None:
                draws.append(rec)
    return draws


def fetch_xskt_rss() -> list[dict[str, Any]]:
    raw = _http_get(XSKT_RSS_URL, timeout=12)
    return parse_xskt_rss(raw)


def load_local_history(path: Path = HISTORY_FILE) -> dict[str, Any]:
    """Load cached history JSON from project data directory."""
    if not path.exists():
        return {"updated_at": None, "sources": [], "draws": []}
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def save_local_history(
    draws: list[dict[str, Any]],
    sources: list[str],
    path: Path = HISTORY_FILE,
) -> dict[str, Any]:
    """Persist normalized, deduplicated, sorted history JSON into project folder."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "updated_at": datetime.now(VN_TZ).isoformat(timespec="seconds"),
        "count": len(draws),
        "first_date": draws[0]["date"] if draws else None,
        "last_date": draws[-1]["date"] if draws else None,
        "sources": sources,
        "draws": draws,
    }
    tmp = path.with_suffix(".json.tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
    tmp.replace(path)
    return payload


def sync_history(
    window_days: int = HISTORY_WINDOW_DAYS,
    path: Path = HISTORY_FILE,
) -> dict[str, Any]:
    """Update local history from online sources with graceful offline fallback.

    Merges existing local records, GitHub 500+ day history, and real-time xskt RSS.
    Keeps the latest `window_days` (default 500) draws sorted chronologically.
    """
    existing = load_local_history(path)
    by_date: dict[str, dict[str, Any]] = {
        d["date"]: d for d in existing.get("draws", []) if "date" in d
    }
    sources_used: list[str] = []
    errors: list[str] = []

    # 1. Fetch GitHub dataset if we have fewer than window_days or stale data
    try:
        gh_draws = fetch_github_history(limit=window_days)
        for d in gh_draws:
            by_date[d["date"]] = d
        sources_used.append("github-xsmb")
    except Exception as exc:
        errors.append(f"github-xsmb: {exc}")

    # 2. Fetch real-time RSS to capture any brand-new draw (today after 18:15)
    try:
        rss_draws = fetch_xskt_rss()
        for d in rss_draws:
            # Only add if missing (or prefer RSS for freshest unseen day)
            if d["date"] not in by_date:
                by_date[d["date"]] = d
        sources_used.append("xskt-rss")
    except Exception as exc:
        errors.append(f"xskt-rss: {exc}")

    sorted_draws = [by_date[k] for k in sorted(by_date.keys())]
    if len(sorted_draws) > window_days:
        sorted_draws = sorted_draws[-window_days:]

    if sorted_draws and sources_used:
        payload = save_local_history(sorted_draws, sources_used, path)
    else:
        payload = existing
        payload["draws"] = sorted_draws
        payload["count"] = len(sorted_draws)
        payload["first_date"] = sorted_draws[0]["date"] if sorted_draws else None
        payload["last_date"] = sorted_draws[-1]["date"] if sorted_draws else None

    payload["sync_errors"] = errors
    payload["online_synced"] = bool(sources_used)
    return payload
