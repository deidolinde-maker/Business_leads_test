import json
import shutil
import time
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect

from business import online_beeline
from business.adapters import FormAdapter
from business.artifacts import build_submission_lookup, utc_now, write_submission_lookup
from business.cases import validate_case
from business.controls import assert_business, set_business
from business.deadline import Deadline
from business.errors import BusinessCheckError
from business.region import assert_samara, ensure_samara


SUCCESS_URL_MARKERS = ("/tilda/form1/submitted", "/thanks")


def _success_url_key(url: str) -> str:
    """Normalize a success URL while ignoring tracking/variant query params."""
    parsed = urlsplit(url or "")
    if parsed.scheme or parsed.netloc:
        return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}{parsed.path.rstrip('/')}"
    return parsed.path.lower().rstrip("/")


def _success_url_matches(url: str, confirmation: dict) -> bool:
    current = (url or "").lower()
    kind = confirmation.get("kind")
    value = str(confirmation.get("value", "")).lower()
    if kind == "url":
        # Beeline can append `thanks_variant` (and other campaign params) to
        # the Thanks URL after the lead has already been accepted.  The
        # business success contract is the host/path, not the query string.
        return _success_url_key(current) == _success_url_key(value)
    if kind == "url_contains":
        return value in current
    return any(marker in current for marker in SUCCESS_URL_MARKERS)


def _success_locator_matches(page, confirmation: dict) -> bool:
    if confirmation.get("kind") != "locator":
        return False
    try:
        locator = page.locator(confirmation["value"]).first
        return locator.count() > 0 and locator.is_visible()
    except Exception:
        return False


def _confirmation_result(page, confirmation: dict):
    if _success_url_matches(page.url, confirmation):
        return {"kind": "url", "value": page.url}
    if _success_locator_matches(page, confirmation):
        return {"kind": "locator", "value": confirmation["value"]}
    return None


def _submit_and_confirm(page, form, case, deadline):
    """Submit like Everyday_test: re-resolve the button and retry once."""
    confirmation = case["confirmation"]
    last_error = None
    adapter = FormAdapter()
    if case.get("entry_url") in online_beeline.ENTRIES:
        if case.get("site_variant") == "online_beeline_next":
            return online_beeline.submit_services(page, form, deadline)
        return online_beeline.submit_once(page, adapter.submit_locator(form, case), deadline)
    for attempt in range(2):
        # The RTK profit catcher is delayed and can appear after form filling.
        # Close it immediately before resolving/clicking the real submit button.
        adapter._dismiss_profit_popup(page)
        already_confirmed = _confirmation_result(page, confirmation)
        if already_confirmed:
            return already_confirmed
        submit = adapter.submit_locator(form, case)
        deadline.mark("submission.submit_control")
        try:
            if submit is None:
                raise BusinessCheckError("submission_submit_control_not_found")
            expect(submit).to_be_visible(timeout=deadline.ms())
            expect(submit).to_be_enabled(timeout=deadline.ms())
            submit.scroll_into_view_if_needed(timeout=deadline.ms())
            deadline.mark("submission.click")
            submit.click(force=True, timeout=deadline.ms())
        except Exception as exc:
            last_error = exc
            already_confirmed = _confirmation_result(page, confirmation)
            if already_confirmed:
                return already_confirmed
            # Страница может заменить кнопку во время проверки адреса.
            submit = adapter.submit_locator(form, case)
            if submit is None:
                raise BusinessCheckError("submission_submit_control_not_found")
            expect(submit).to_be_visible(timeout=deadline.ms())
            expect(submit).to_be_enabled(timeout=deadline.ms())
            submit.click(force=True, timeout=deadline.ms())

        deadline.mark("submission.confirmation")
        end = time.monotonic() + min(25.0, deadline.ms() / 1000)
        while time.monotonic() < end:
            if _success_url_matches(page.url, confirmation):
                return {"kind": "url", "value": page.url}
            if _success_locator_matches(page, confirmation):
                return {"kind": "locator", "value": confirmation["value"]}
            for opened in page.context.pages:
                if _success_url_matches(opened.url, confirmation):
                    return {"kind": "url", "value": opened.url}
            page.wait_for_timeout(300)
        if _success_url_matches(page.url, confirmation):
            return {"kind": "url", "value": page.url}
        if attempt == 0:
            page.wait_for_timeout(min(800, deadline.ms()))

    if confirmation.get("kind") == "locator":
        expect(page.locator(confirmation["value"])).to_be_visible(timeout=deadline.ms())
        return {"kind": "locator", "value": confirmation["value"]}
    raise BusinessCheckError("submission_confirmation_not_observed") from last_error


def _safe_url(url: str) -> str:
    parsed = urlsplit(url)
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path}" if parsed.scheme else parsed.path


def _ui_state(page, form) -> dict:
    state = {"url": _safe_url(page.url), "invalid_controls": [], "form_state": []}
    if form is None:
        return state
    try:
        state["invalid_controls"] = form.locator(":invalid").evaluate_all(
            """controls => controls.slice(0, 10).map(control => ({
                id: control.id || null,
                name: control.name || null,
                type: control.type || control.tagName.toLowerCase()
            }))"""
        )
        known_states = {"sent", "invalid", "failed", "spam", "aborted", "submitting", "resetting"}
        state["form_state"] = [
            value for value in (form.get_attribute("class") or "").split() if value in known_states
        ]
    except Exception:
        pass
    return state


def _submitted_form_payload(form) -> dict:
    """Return the values present in the form's outgoing FormData snapshot."""
    if form is None:
        return {}
    try:
        entries = form.evaluate(
            """el => Array.from(new FormData(el).entries()).map(([name, value]) => ({
                name,
                value: String(value),
            }))"""
        )
    except Exception:
        return {}

    payload = {}
    for entry in entries:
        name = str(entry.get("name", "")).strip()
        if not name:
            continue
        value = entry.get("value", "")
        if name not in payload:
            payload[name] = value
        elif isinstance(payload[name], list):
            payload[name].append(value)
        else:
            payload[name] = [payload[name], value]
    return payload


def _finish_video(page, context, output: Path, keep: bool) -> None:
    video = page.video
    try:
        context.close()
        if keep:
            video.save_as(str(output / "failure.webm"))
        else:
            video.delete()
    finally:
        shutil.rmtree(output / ".video", ignore_errors=True)


def _run_standard_case(browser, case: dict, data: dict, output: Path, budget: float = 75,
                       *, existing_page=None) -> dict:
    validate_case(case)
    if case["status"] != "active":
        raise BusinessCheckError(f"{case['status']}:{case['reason']}")
    if data.get("city") != "Самара" or data.get("environment") != case["environment"]:
        raise BusinessCheckError("data_city_or_environment_mismatch")
    output.mkdir(parents=True, exist_ok=True)
    deadline = Deadline(budget)
    adapter = FormAdapter()
    for stale in (output / "failure.png", output / "failure.webm"):
        stale.unlink(missing_ok=True)
    context = existing_page.context if existing_page is not None else browser.new_context(
        viewport={"width": 1366, "height": 900},
        record_video_dir=str(output / ".video"),
        record_video_size={"width": 1366, "height": 900},
    )
    page = existing_page if existing_page is not None else context.new_page()
    form = None
    submission_started_at_utc = None
    confirmation_observed_at_utc = None
    submitted_payload = {}
    result = {"case_id": case["case_id"], "environment": case["environment"],
              "region_mode": case["region"]["mode"], "target_city": "Самара", "status": "failed"}
    try:
        with deadline.phase("navigation"):
            deadline.mark("navigation.open_entry")
            response = None if existing_page is not None else page.goto(
                case["entry_url"], wait_until="domcontentloaded", timeout=deadline.ms())
            if response and response.status >= 400:
                raise BusinessCheckError("navigation_failed")
            if existing_page is None:
                expect(page).to_have_url(case.get("entry_final_url", case["entry_url"]), timeout=deadline.ms())
        with deadline.phase("form"):
            deadline.mark("form.open_target")
            case, variant = online_beeline.resolve(page, case, deadline)
            if variant:
                result["site_variant"] = variant
            is_next = variant == "online_beeline_next"
            wp_option = variant == "online_beeline_wp" and case["flow_kind"] == "business_option"
            if wp_option:
                case = online_beeline.wp_fields(case, data)
            form = (online_beeline.open_next(page, case, deadline) if is_next
                    else adapter.open_form(page, case, deadline))
        with deadline.phase("region"):
            deadline.mark("region.select_samara")
            if is_next:
                online_beeline.select_city(page, form, data["city"], deadline)
            else:
                form = ensure_samara(page, form, case, adapter, deadline)
        with deadline.phase("fill"):
            deadline.mark("fill.business_control")
            if not is_next:
                set_business(form, case, deadline)
            deadline.mark("fill.fields")
            adapter.fill(form, case, data, deadline)
            deadline.mark("fill.final_business_check")
            if is_next:
                result["city_observed"], submitted_payload = online_beeline.check_next(form, case, data, deadline)
                form = online_beeline.prepare_services(page, form, data, deadline)
                submitted_payload["services"] = ["Интернет в офис"]
            else:
                assert_business(form, case, deadline)
                deadline.mark("fill.final_samara_check")
                result["city_observed"] = assert_samara(
                    form,
                    case["region"],
                    deadline,
                    allow_unrendered=case["region"]["mode"] == "popup_selection",
                )
                submitted_payload = _submitted_form_payload(form)
                if wp_option:
                    result["house_selection"] = online_beeline.check_wp_address(submitted_payload, case, data)
            result["submitted_payload"] = submitted_payload
        with deadline.phase("submission"):
            submission_started_at_utc = utc_now()
            result["submission_started_at_utc"] = submission_started_at_utc
            result["confirmation_observed"] = _submit_and_confirm(page, form, case, deadline)
            confirmation_observed_at_utc = utc_now()
            result["confirmation_observed_at_utc"] = confirmation_observed_at_utc
        result["status"] = "passed"
        return result
    except Exception as exc:
        if isinstance(exc, BusinessCheckError):
            result["error"] = str(exc)
        else:
            failed_step = deadline.failed_step or deadline.current_step
            result["error"] = f"{failed_step}:{type(exc).__name__}"
        result["ui_after_error"] = _ui_state(page, form)
        try:
            # Mask all visible data controls; no trace/raw body exports by default.
            page.screenshot(path=str(output / "failure.png"), mask=page.locator("input, textarea").all())
        except Exception:
            pass
        raise BusinessCheckError(result["error"]) from None
    finally:
        result["phase_seconds"] = deadline.timings
        (output / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        write_submission_lookup(
            output,
            build_submission_lookup(
                case,
                data,
                result,
                submission_started_at_utc=submission_started_at_utc,
                confirmation_observed_at_utc=confirmation_observed_at_utc,
                submitted_payload=submitted_payload,
            ),
        )
        _finish_video(page, context, output, keep=result["status"] == "failed")


def run_case(browser, case: dict, data: dict, output: Path, budget: float = 75) -> dict:
    """Run a business case, dispatching provider-specific A/B flows."""
    if case.get("flow_adapter") == "beeline_internet_ab":
        from business.beeline_internet import run_beeline_internet_case

        return run_beeline_internet_case(browser, case, data, output, budget, _run_standard_case)
    if case.get("flow_adapter") == "partner_link":
        from business.partner_link import run_partner_link_case

        return run_partner_link_case(browser, case, output, budget)
    if case.get("flow_adapter") == "mts_gpon_ab":
        from business.mts_gpon import run_mts_gpon_case

        return run_mts_gpon_case(browser, case, data, output, budget, _run_standard_case)
    if case.get("flow_adapter") == "mts_home_online_ab":
        from business.mts_home_online import run_mts_home_online_case

        return run_mts_home_online_case(browser, case, data, output, budget, _run_standard_case)
    return _run_standard_case(browser, case, data, output, budget)
