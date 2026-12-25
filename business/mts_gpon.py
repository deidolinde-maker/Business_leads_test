"""MTS GPON A/B business flow.

The legacy branch remains owned by the standard business runner.  The new
branch is selected only by the landing marker in localStorage.
"""

import json
import shutil
import time
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect

from business.artifacts import build_submission_lookup, utc_now, write_submission_lookup
from business.errors import BusinessCheckError
from business.evidence import LeadCapture
from business.runner import _finish_video, _submitted_form_payload


MARKER_KEY = "landing-yandex-events:v1"
NEW_HOST = "mts-home-gpon.ru"


def _is_new_variant(page) -> bool:
    try:
        # The value is intentionally ignored; key presence selects the new
        # version, exactly as in Everyday_test.
        return bool(page.evaluate("key => window.localStorage.getItem(key) !== null", MARKER_KEY))
    except Exception:
        # A storage read failure must preserve the stable legacy path.
        return False


def _wait_for_variant_marker(page, timeout_ms: int = 12_000) -> bool:
    """Wait for the asynchronously written A/B marker.

    On Jenkins the Yandex/bootstrap scripts can finish well after
    ``domcontentloaded`` (and sometimes only after the detected-city modal is
    dismissed).  Falling back to the legacy runner during that window sends
    the new GPON page through the wrong form profile.
    """
    end = time.monotonic() + timeout_ms / 1000
    while time.monotonic() < end:
        if _is_new_variant(page):
            return True
        page.wait_for_timeout(200)
    return False


def _first_visible(locator):
    for index in range(locator.count()):
        candidate = locator.nth(index)
        try:
            if candidate.is_visible():
                return candidate
        except Exception:
            continue
    return None


def _form(page, placement: str):
    form = _first_visible(page.locator(f'[data-form-placement="{placement}"]'))
    if form is None:
        raise BusinessCheckError(f"mts_gpon_{placement}_form_not_found")
    return form


def _visible_variant(page, case: dict):
    """Infer the rendered GPON variant when localStorage is unavailable.

    The marker is the primary contract, but it can be delayed or absent when
    analytics/bootstrap scripts are blocked.  In that situation the visible
    form is the safer fallback: the new form has ``home-primary`` placement,
    while the legacy form is identified by the configured CF7 unit tag.
    """
    for selector in (
        '[data-form-placement="home-primary"]',
        'form[data-address-form]',
        'form:has([data-business-street-input])',
    ):
        if _first_visible(page.locator(selector)) is not None:
            return True
    selectors = [case.get("form", {}).get("selector")]
    selectors.extend((
        'form.wpcf7-form:has(.checkaddress_address_street)',
        'form:has(select[name="Place"])',
        'form:has(input[name="Place"])',
        '.checkaddress form.wpcf7-form',
    ))
    for selector in selectors:
        if selector and _first_visible(page.locator(selector)) is not None:
            return False
    return None


def _wait_for_visible_variant(page, case: dict, timeout_ms: int = 12_000):
    end = time.monotonic() + timeout_ms / 1000
    while time.monotonic() < end:
        variant = _visible_variant(page, case)
        if variant is not None:
            return variant
        page.wait_for_timeout(200)
    return None


def _click_region_accept(page, timeout: int) -> None:
    for selector in (
        "[data-testid='mts-city-selector-accept']",
        "#yesButton",
        ".Modal.CitySelector button:has-text('Да')",
        "button[data-modal-close]:has-text('Да')",
    ):
        button = page.locator(selector).first
        if button.count() == 1 and button.is_visible():
            button.click(force=True, timeout=timeout)
            page.wait_for_timeout(300)
            return


def _dismiss_cookie(page, timeout: int) -> None:
    for selector in (
        "#cookieButton", "#cookieAccept", "#cookie-accept",
        ".cookie-accept", "[data-testid='cookie-accept']",
    ):
        button = page.locator(selector).first
        if button.count() == 1 and button.is_visible():
            button.click(force=True, timeout=timeout)
            page.wait_for_timeout(200)
            return


def _choose_samara(page, form, timeout: int) -> None:
    _dismiss_cookie(page, min(timeout, 3_000))
    _click_region_accept(page, min(timeout, 3_000))
    region = form.get_by_test_id("mts-address-region-input")
    if region.count() == 0:
        return
    current = region.input_value(timeout=min(timeout, 2_000))
    if current.strip() == "Самара":
        return
    region.click(timeout=timeout)
    dialog = page.get_by_role("dialog", name="Выбор региона", exact=True)
    expect(dialog).to_be_visible(timeout=timeout)
    search = dialog.get_by_test_id("mts-select-region-search")
    awaitable = search.fill("Самара")
    # Playwright sync API returns immediately; keeping this assignment makes
    # the operation explicit for the step diagnostics.
    _ = awaitable
    option = dialog.get_by_test_id("mts-select-region-option").filter(has_text="Самара").first
    expect(option).to_be_visible(timeout=timeout)
    option.click(timeout=timeout)
    expect(dialog).to_be_hidden(timeout=timeout)


def _pick_first_suggestion(form, test_id: str, timeout: int) -> None:
    suggestion = form.get_by_test_id(test_id).first
    expect(suggestion).to_be_visible(timeout=timeout)
    suggestion.click(timeout=timeout)


def _request_payload(request):
    try:
        value = request.post_data_json
        return value if isinstance(value, dict) else {"raw": request.post_data or ""}
    except Exception:
        return {"raw": request.post_data or ""}


def _run_new_variant(
    browser,
    case: dict,
    data: dict,
    output: Path,
    budget: float,
    context=None,
    page=None,
) -> dict:
    output.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + budget
    reuse_page = page is not None
    if context is None:
        context = browser.new_context(
            viewport={"width": 1366, "height": 900},
            record_video_dir=str(output / ".video"),
            record_video_size={"width": 1366, "height": 900},
        )
    if page is None:
        page = context.new_page()
    final_requests = []
    page.on("request", lambda request: final_requests.append(request)
            if "/api/orders" in request.url and request.method == "POST" else None)
    capture = LeadCapture(page, case)
    ui = {}
    started = None
    confirmed = None
    initial_payload = {}
    final_payload = {}
    result = {
        "case_id": case["case_id"],
        "environment": case["environment"],
        "region_mode": case["region"]["mode"],
        "target_city": "Самара",
        "site_variant": "mts_gpon_new",
        "status": "failed",
    }
    try:
        if (urlsplit(case["entry_url"]).hostname or "").lower() != NEW_HOST:
            raise BusinessCheckError("mts_gpon_variant_requires_root_host")
        response = None if reuse_page else page.goto(case["entry_url"], wait_until="domcontentloaded", timeout=max(1_000, int((deadline - time.monotonic()) * 1000)))
        if response and response.status >= 400:
            raise BusinessCheckError("navigation_failed")
        if not _wait_for_variant_marker(page):
            raise BusinessCheckError("mts_gpon_new_marker_missing")

        form = _form(page, "home-primary")
        region = form.get_by_test_id("mts-address-region-input")
        _choose_samara(page, form, max(1_000, int((deadline - time.monotonic()) * 1000)))
        business = form.get_by_test_id("mts-address-place-segment").filter(has_text="Для бизнеса").first
        if business.count() == 0:
            business = form.get_by_role("button", name="Для бизнеса", exact=True).first
        expect(business).to_be_visible(timeout=5_000)
        business.click(timeout=5_000)

        street = form.get_by_test_id("mts-address-street-input")
        house = form.get_by_test_id("mts-address-house-input")
        phone = form.get_by_test_id("mts-address-phone-input")
        # The business variant has separate street/house inputs, but no
        # autocomplete lists.  Suggestions belong to the ordinary
        # checkaddress flow and must not be awaited here.
        street.fill(str(data["street"]))
        house.fill(str(data["house"]))
        phone.fill(str(data["phone"]))
        expect(region).to_have_value("Самара", timeout=5_000)
        if "Ленинградская" not in street.input_value(timeout=5_000):
            raise BusinessCheckError("mts_gpon_street_not_samara_address")
        if not house.input_value(timeout=5_000).strip().startswith("1"):
            raise BusinessCheckError("mts_gpon_house_not_samara_address")
        initial_payload = _submitted_form_payload(form)
        ui = {"street": street.input_value(), "house": house.input_value(), "phone": phone.input_value()}
        ui["city"] = region.input_value()
        started = utc_now()
        capture.start("address")
        form.get_by_test_id("mts-address-submit").click(timeout=5_000)
        page.wait_for_url("**/tilda/form1/submitted**", timeout=25_000)
        confirmed = utc_now()

        if not data.get("inn") or not data.get("email"):
            raise BusinessCheckError("mts_gpon_final_details_missing")
        inn = page.get_by_test_id("mts-thanks-inn-input")
        email = page.get_by_test_id("mts-thanks-email-input")
        inn.fill(str(data["inn"]))
        email.fill(str(data["email"]))
        # The business Thanks screen has no service checkbox.  Its third
        # stage starts after the first submit; services are rendered only
        # after that transition.
        details_submit = page.get_by_test_id("mts-thanks-submit-button")
        expect(details_submit).to_be_visible(timeout=10_000)
        details_submit.click(timeout=10_000)

        service_id = case.get("new_flow", {}).get("service_id", "office-internet")
        service_name = case.get("new_flow", {}).get("service_name", "Интернет для офиса")
        service = page.get_by_test_id(f"mts-thanks-service-{service_id}")
        if service.count() > 0:
            expect(service).to_be_visible(timeout=15_000)
            if not service.is_checked(timeout=5_000):
                service.check(timeout=5_000)
            expect(service).to_be_checked(timeout=5_000)
        else:
            service_label = page.get_by_text(service_name, exact=True).first
            expect(service_label).to_be_visible(timeout=15_000)
            service_label.click(timeout=5_000)

        final_submit = page.get_by_test_id("mts-thanks-services-submit-button")
        if final_submit.count() == 0:
            final_submit = page.get_by_test_id("mts-thanks-submit-button")
        expect(final_submit).to_be_visible(timeout=10_000)
        capture.start()
        final_submit.click(timeout=10_000)
        expect(page.get_by_test_id("mts-thanks-title")).to_have_text("Заявка в работе!", timeout=20_000)
        if not final_requests:
            raise BusinessCheckError("mts_gpon_final_order_request_not_observed")
        final_payload = _request_payload(final_requests[-1])
        result["confirmation_observed"] = {"kind": "url", "value": page.url}
        result["confirmation_observed_at_utc"] = utc_now()
        result["submitted_payload"] = {"initial": initial_payload, "final": final_payload}
        result["status"] = "passed"
        return result
    except Exception as exc:
        result["error"] = str(exc)
        result["submitted_payload"] = {"initial": initial_payload, "final": final_payload}
        raise BusinessCheckError(result["error"]) from None
    finally:
        result["evidence"] = capture.finish(initial_payload, result["site_variant"])
        result["evidence"]["ui"] = ui
        result["submission_started_at_utc"] = started
        result["phase_seconds"] = {}
        (output / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        write_submission_lookup(
            output,
            build_submission_lookup(
                case,
                data,
                result,
                submission_started_at_utc=started,
                confirmation_observed_at_utc=result.get("confirmation_observed_at_utc") or confirmed,
                submitted_payload={"initial": initial_payload, "final": final_payload},
            ),
        )
        _finish_video(page, context, output, keep=result["status"] == "failed")


def run_mts_gpon_case(browser, case: dict, data: dict, output: Path, budget: float, standard_runner) -> dict:
    """Detect the A/B marker, preserving the existing legacy branch."""
    output.mkdir(parents=True, exist_ok=True)
    probe = browser.new_context(
        viewport={"width": 1366, "height": 900},
        record_video_dir=str(output / ".video"),
        record_video_size={"width": 1366, "height": 900},
    )
    page = probe.new_page()
    new_variant = False
    try:
        page.goto(case["entry_url"], wait_until="domcontentloaded", timeout=15_000)
        new_variant = _wait_for_variant_marker(page, timeout_ms=12_000)
        if not new_variant:
            # The new landing can write the marker only after the explicit
            # detected-city confirmation is closed.  Re-read localStorage
            # after that UI step before using the controlled DOM fallback.
            _click_region_accept(page, 3_000)
            new_variant = _wait_for_variant_marker(page, timeout_ms=12_000)
        if not new_variant:
            # If the marker is unavailable, use the rendered form as a
            # controlled fallback instead of blindly routing a new page into
            # the legacy runner.  A missing marker and missing forms remains
            # an explicit detection failure.
            rendered_variant = _wait_for_visible_variant(page, case, timeout_ms=12_000)
            if rendered_variant is None:
                raise BusinessCheckError("mts_gpon_variant_not_detected")
            new_variant = rendered_variant
        if new_variant:
            # Keep detection and form execution in the same browser context.
            # A fresh context can receive the opposite A/B assignment.
            return _run_new_variant(browser, case, data, output, budget, probe, page)
        return standard_runner(browser, case, data, output, budget, existing_page=page)
    finally:
        probe.close()
