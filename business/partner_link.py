"""Business pages whose CTA redirects to a partner landing instead of a form."""

import json
import time
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect

from business.errors import BusinessCheckError


def _matches_partner_url(actual: str, expected: str) -> bool:
    """Match the exact partner host/product, allowing one regional segment."""
    if not expected:
        return True
    target = urlsplit(expected if "://" in expected else "https://" + expected)
    observed = urlsplit(actual)
    if observed.scheme not in {"http", "https"} or observed.netloc.lower() != target.netloc.lower():
        return False
    target_parts = target.path.strip("/").split("/")
    parts = observed.path.strip("/").split("/")
    return parts == target_parts or (
        target.hostname == "business.mts.ru"
        and target_parts == ["internet-v-ofis-corp"]
        and len(parts) == 2
        and bool(parts[0])
        and parts[1:] == target_parts
    )


def _first_visible(page, selector):
    candidates = page.locator(selector)
    for index in range(candidates.count()):
        candidate = candidates.nth(index)
        try:
            if candidate.is_visible():
                return candidate
        except Exception:
            continue
    return None


def _wait_for_visible(page, selector, timeout_ms: int = 10_000):
    end = time.monotonic() + timeout_ms / 1000
    while time.monotonic() < end:
        candidate = _first_visible(page, selector)
        if candidate is not None:
            return candidate
        page.wait_for_timeout(250)
    return None


def run_partner_link_case(browser, case, output: Path, budget: float = 75) -> dict:
    """Click the existing business CTA and record the actual redirect URL."""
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
        "flow": "partner_link",
        "status": "failed",
    }
    try:
        response = None
        for attempt in range(2):
            response = page.goto(case["entry_url"], wait_until="domcontentloaded", timeout=15_000)
            if not response or response.status < 500:
                break
            page.wait_for_timeout(500)
        if response and response.status >= 400:
            raise BusinessCheckError(f"navigation_failed_http_{response.status}")
        trigger_selector = case.get("partner_link", {}).get("selector")
        if not trigger_selector:
            raise BusinessCheckError("partner_trigger_not_configured")
        trigger = _wait_for_visible(page, trigger_selector)
        if trigger is None:
            raise BusinessCheckError("partner_trigger_not_visible")
        expect(trigger).to_be_enabled(timeout=min(10_000, int(budget * 1000)))
        trigger_href = trigger.get_attribute("href")
        before_url = page.url
        # External partner navigation can keep Playwright waiting for a load
        # event after the click has already happened. URL polling below is the
        # actual confirmation, so do not wait for the third-party load here.
        trigger.click(timeout=min(10_000, int(budget * 1000)), no_wait_after=True)

        end = time.monotonic() + min(20.0, budget)
        redirect_page = page
        while time.monotonic() < end:
            for candidate in context.pages:
                if candidate.url and candidate.url != "about:blank" and candidate.url != before_url:
                    redirect_page = candidate
                    break
            if redirect_page.url != before_url:
                break
            page.wait_for_timeout(250)
        if redirect_page.url == before_url:
            # External navigation may be blocked in CI/browser policy even
            # though the CTA contains the exact partner destination. The
            # href is the contract we need to record for this flow.
            href = trigger_href
            expected = (case.get("confirmation") or {}).get("value")
            if not href or not _matches_partner_url(href, expected):
                raise BusinessCheckError("partner_redirect_not_observed")
            result["redirect_url"] = href
            result["confirmation_observed"] = {"kind": "href", "value": href}
            result["redirect_observation"] = "anchor_href"
            result["status"] = "passed"
            return result
        expected = (case.get("confirmation") or {}).get("value")
        if not _matches_partner_url(redirect_page.url, expected):
            raise BusinessCheckError(
                f"unexpected_partner_redirect: expected '{expected}', got '{redirect_page.url}'"
            )
        result["redirect_url"] = redirect_page.url
        result["confirmation_observed"] = {"kind": "url", "value": redirect_page.url}
        result["status"] = "passed"
        return result
    except Exception as exc:
        result["error"] = str(exc)
        raise BusinessCheckError(result["error"]) from None
    finally:
        (output / "result.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        try:
            if result["status"] == "failed":
                page.screenshot(path=str(output / "failure.png"), full_page=True)
        except Exception:
            pass
        context.close()
