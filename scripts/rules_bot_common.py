#!/usr/bin/env python3
"""Shared helpers for the AI Cleaner rules bot: network, JSON, version, and Markdown report output."""

from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

AI_CLEANER_REPO = "qiyuanjuzheng/ai-cleaner"
NPM_SEARCH_HOST = "https://registry.npmjs.org"
BREW_API_HOST = "https://formulae.brew.sh/api"
UA_STRING = f"ai-cleaner-rules-bot (+https://github.com/{AI_CLEANER_REPO})"
HTTP_TIMEOUT = 30
RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}

# GFM table cells cannot contain newlines or unescaped pipes.
_CELL_STRIP = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
PACK_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{1,38}$")


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

def log(message: str) -> None:
    print(message, flush=True)


def warn(message: str) -> None:
    print(f"::warning::{message}", file=sys.stderr, flush=True)


# ---------------------------------------------------------------------------
# Network
# ---------------------------------------------------------------------------

def http_json(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: int = HTTP_TIMEOUT,
    retries: int = 3,
) -> Any:
    """GET a JSON document with a fixed User-Agent and bounded retries."""
    request_headers = {"User-Agent": UA_STRING, "Accept": "application/json"}
    if headers:
        request_headers.update(headers)
    last_error: Exception | None = None
    for attempt in range(1, retries + 1):
        request = urllib.request.Request(url, headers=request_headers)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            last_error = error
            if error.code not in RETRYABLE_STATUS or attempt == retries:
                raise
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as error:
            last_error = error
            if attempt == retries:
                raise
        time.sleep(2 * attempt)
    raise last_error  # pragma: no cover - unreachable in practice


# ---------------------------------------------------------------------------
# JSON files
# ---------------------------------------------------------------------------

def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    path.write_text(text, encoding="utf-8")


# ---------------------------------------------------------------------------
# Versions
# ---------------------------------------------------------------------------

def parse_version(version: str) -> tuple[int, ...]:
    """Parse a dotted version into a comparable tuple ("v0.173.0" -> (0, 173, 0), "1.2-beta" -> (1, 2))."""
    cleaned = version.strip().lstrip("vV")
    parts: list[int] = []
    for chunk in cleaned.split("."):
        digits = ""
        for char in chunk:
            if char.isdigit():
                digits += char
            else:
                break
        parts.append(int(digits) if digits else 0)
    return tuple(parts)


def is_newer(candidate: str, baseline: str | None) -> bool:
    """Return True when candidate is a strictly newer version than baseline."""
    if not baseline:
        return True
    try:
        return parse_version(candidate) > parse_version(baseline)
    except (TypeError, ValueError):
        return candidate != baseline


# ---------------------------------------------------------------------------
# Markdown
# ---------------------------------------------------------------------------

def md_cell(value: Any, limit: int = 200) -> str:
    """Render a value as a single safe line inside a GitHub Markdown table cell."""
    text = "" if value is None else str(value)
    text = _CELL_STRIP.sub("", text)
    text = text.replace("\\", "\\\\").replace("|", "\\|")
    text = " ".join(text.split())
    return text[:limit]


def md_link(label: str, url: str) -> str:
    return f"[{md_cell(label)}]({url})"


def md_code(value: Any) -> str:
    text = md_cell(value)
    return f"`{text}`" if text else ""


def write_step_summary(path: Path, body: str) -> None:
    """Append a Markdown block to $GITHUB_STEP_SUMMARY when it is set."""
    if path:
        with path.open("a", encoding="utf-8") as handle:
            handle.write(body.rstrip() + "\n\n")


def summary_path() -> Path | None:
    value = os.environ.get("GITHUB_STEP_SUMMARY")
    return Path(value) if value else None


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def valid_pack_id(value: str) -> bool:
    return bool(PACK_ID_PATTERN.match(value))


def dedupe(items: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            result.append(item)
    return result
