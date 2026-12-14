"""Beeline Internet A/B guard.

The landing currently exposes no stable experiment id.  The debug console
marker and the ``landing-yandex-events:v1`` local-storage key are the only
available signals for the Next branch.  Explicit Next pages are skipped;
WordPress pages continue through the existing business-flow runner.
"""

import json
import re
import time
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from business.errors import BusinessCheckError


MARKER_KEY = "landing-yandex-events:v1"
NEXT_VERSION = "Next"


def _with_debug_query(url: str) -> str:
    parsed = urlsplit(url)
    query = dict(parse_qsl(parsed.query, keep_blank_values=True))
    query.setdefault("_ym_debug", "1")
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(query), parsed.fragment))


def _capture_version(page):
    holder = {"version": None, "source": None}

    def on_console(message):
        text = (message.text or "").strip()
        match = re.search(r"site_version\s*[:=]\s*['\"]?([^,'\"} ]+)", text, flags=re.IGNORECASE)
        if match:
            holder["version"] = match.group(1)
            holder["source"] = "console"
            return
        try:
            for argument in message.args:
                value = argument.json_value()
                if isinstance(value, dict) and value.get("site_version"):
                    holder["version"] = str(value["site_version"])
                    holder["source"] = "console_arg"
                    return
        except Exception:
            pass

    page.on("console", on_console)
    return holder


def _has_local_marker(page) -> bool:
    try:
        return bool(page.evaluate("key => window.localStorage.getItem(key) !== null", MARKER_KEY))
    except Exception:
        return False


def _detect_version(page, timeout_ms: int = 12_000, *, holder=None) -> tuple[str, str]:
    if holder is None:
        holder = _capture_version(page)
    end = time.monotonic() + timeout_ms / 1000
    while time.monotonic() < end:
        if str(holder.get("version", "")).lower() == NEXT_VERSION.lower():
            return NEXT_VERSION, holder.get("source") or "console"
        if _has_local_marker(page):
            return NEXT_VERSION, "local_storage"
        page.wait_for_timeout(200)
    version = holder.get("version") or "WordPress"
    return str(version), holder.get("source") or "fallback"


def run_beeline_internet_case(browser, case: dict, data: dict, output: Path, budget: float, standard_runner):
    """Skip explicit Next and delegate WordPress to the stable runner."""
    output.mkdir(parents=True, exist_ok=True)
    context = browser.new_context(
        viewport={"width": 1366, "height": 900},
        record_video_dir=str(output / ".video"),
        record_video_size={"width": 1366, "height": 900},
    )
    page = context.new_page()
    result = {
        "case_id": case["case_id"],
        "environment": case["environment"],
        "entry_url": case["entry_url"],
        "flow": "beeline_internet_ab_guard",
        "status": "failed",
    }
    try:
        holder = _capture_version(page)
        response = page.goto(_with_debug_query(case["entry_url"]), wait_until="domcontentloaded", timeout=15_000)
        if response and response.status >= 400:
            raise BusinessCheckError("navigation_failed")
        version, source = _detect_version(page, timeout_ms=min(12_000, int(budget * 1000)), holder=holder)
        result.update({"site_version": version, "version_source": source})
        if version.lower() == NEXT_VERSION.lower():
            result.update({"status": "skipped", "reason": "beeline_next_version_not_in_scope"})
            return result
        result["status"] = "delegated"
        # Preserve the exact A/B page that was inspected. A new context or
        # navigation can assign Next after a WordPress detection.
        return standard_runner(browser, case, data, output, budget, existing_page=page)
    except Exception as exc:
        raise BusinessCheckError(str(exc)) from None
    finally:
        (output / "version-check.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        context.close()
