import re
from urllib.parse import parse_qsl, urljoin, urlsplit

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError, expect

from business.cases import CITY_NAME, CITY_UI_ID
from business.errors import BusinessCheckError


def same_business_page(current: str, target: str) -> bool:
    """The MTS version probe must not reset an in-place city selection."""
    if current == target:
        return True
    url = urlsplit(current)
    if url.hostname != "mts-home-online.ru" or url._replace(query="") != urlsplit(target)._replace(query=""):
        return False
    return [(k, v) for k, v in parse_qsl(url.query, keep_blank_values=True)
            if (k, v) != ("_ym_debug", "1")] == parse_qsl(urlsplit(target).query, keep_blank_values=True)


def check_mts_option(payload, data):
    # The selected suggestion may differ from the query for the house.
    if str(payload.get("City")) != CITY_UI_ID or payload.get("CityName") not in (
        CITY_NAME, "г " + CITY_NAME, "г. " + CITY_NAME
    ):
        raise BusinessCheckError("mts_region_mismatch")
    street = str(payload.get("AddresStreet") or "").strip()
    if street not in {data["street"], "ул " + data["street"], data["street"] + " ул"}:
        raise BusinessCheckError("mts_street_mismatch")
    if not str(payload.get("AddresHouse") or "").strip() or not all(
        re.fullmatch(r"[1-9]\d*", str(payload.get(key))) for key in ("IStreet", "IHouse")
    ):
        raise BusinessCheckError("mts_address_incomplete")


def assert_samara(form, region: dict, deadline, *, allow_unrendered=False):
    inline_city_selector = region.get("form_city_selector")
    if inline_city_selector:
        inline_city = form.locator(inline_city_selector).first
        if inline_city.count() == 1 and inline_city.is_visible():
            value = inline_city.input_value(timeout=deadline.ms()) or ""
            if CITY_NAME not in value:
                raise BusinessCheckError("unexpected_inline_samara_value")
            return {"name": CITY_NAME, "ui_id": CITY_UI_ID, "source": "form_city_input"}
    indicator = form.locator(region["indicator"])
    if allow_unrendered:
        # A verified popup choice can be applied to the form without repainting
        # the city label (the Beeline Internet template does this).  The choice
        # href/id is the stronger observation in that flow; do not report a
        # false city failure only because the label is empty after navigation.
        if indicator.count() > 1:
            raise BusinessCheckError("ambiguous_city_indicator")
        if indicator.count() == 0 or not indicator.is_visible():
            return {"name": CITY_NAME, "ui_id": CITY_UI_ID, "source": "verified_choice"}
        rendered = indicator.inner_text(timeout=min(2_000, deadline.ms())) or ""
        if rendered.strip() and CITY_NAME not in rendered:
            raise BusinessCheckError("unexpected_city_indicator")
        if not rendered.strip():
            if indicator.get_attribute("data-item") not in (None, "", CITY_UI_ID):
                raise BusinessCheckError("unexpected_samara_indicator_id")
            return {"name": CITY_NAME, "ui_id": CITY_UI_ID, "source": "verified_choice"}
    expect(indicator).to_have_count(1, timeout=deadline.ms())
    expect(indicator).to_be_visible(timeout=deadline.ms())
    # Providers often render a prefix/suffix (for example "г. Самара").
    # The city name itself is the business assertion.
    expect(indicator).to_contain_text(CITY_NAME, timeout=deadline.ms())
    # City subdomains can render the already-selected city without the popup's
    # numeric data-item attribute. Popup flows still require the verified ID.
    observed_id = indicator.get_attribute("data-item")
    if observed_id and observed_id != CITY_UI_ID:
        raise BusinessCheckError("unexpected_samara_indicator_id")
    return {"name": CITY_NAME, "ui_id": CITY_UI_ID}


def ensure_samara(page, form, case, adapter, deadline):
    region = case["region"]
    if region["mode"] == "direct_city_subdomain":
        expect(page).to_have_url(region["business_url"], timeout=deadline.ms())
        confirm_selector = region.get("confirm_city_selector")
        if confirm_selector:
            confirm = page.locator(confirm_selector).first
            if confirm.count() == 1 and confirm.is_visible():
                confirm.click(force=True, timeout=deadline.ms())
        if region.get("dismiss_overlay_outside"):
            overlay = page.locator(
                ".Modal.CitySelector:visible, #popup-select-city:visible, "
                "#popup-select-region:visible, .popup-select-region__content-wrapper:visible, "
                ".popup-select-city:visible"
            ).first
            if overlay.count() == 1 and overlay.is_visible():
                page.mouse.click(10, 10)
                page.wait_for_timeout(300)
        if region.get("skip_city_picker"):
            # This case is verified by its Samara URL; do not inspect or
            # interact with the city picker at all.
            return form
        assert_samara(form, region, deadline)
        return form

    # MTS first shows a browser-detected-city confirmation.  Accept the
    # detected Moscow with «Да»; the target city is changed afterwards from
    # the city control inside the active form, not through this global dialog.
    confirm_selector = region.get("confirm_city_selector")
    if confirm_selector:
        confirm = page.locator(confirm_selector).first
        try:
            if confirm.count() == 1 and confirm.is_visible():
                confirm.click(force=True, timeout=deadline.ms())
                page.wait_for_timeout(400)
        except PlaywrightTimeoutError:
            pass

    # New MTS layout keeps the city selector inside the active form.  Do not
    # open the legacy page-level city popup when this control is available.
    inline_city_selector = region.get("form_city_selector")
    if inline_city_selector:
        inline_city = form.locator(inline_city_selector).first
        if inline_city.count() == 1 and inline_city.is_visible():
            inline_city.click(force=True, timeout=deadline.ms())
            inline_city.fill(CITY_NAME, timeout=deadline.ms())
            page.wait_for_timeout(700)
            option_selector = region.get(
                "form_city_choice",
                "[data-city-list] button, [data-city-list] [role='option'], "
                "button[role='option']",
            )
            option = form.locator(option_selector).filter(
                has_text=re.compile(r"^\s*Самара\s*$")
            )
            if option.count() != 1:
                option = form.get_by_role("button", name=CITY_NAME, exact=True).first
            expect(option).to_have_count(1, timeout=deadline.ms())
            expect(option).to_be_visible(timeout=deadline.ms())
            option.click(force=True, timeout=deadline.ms())
            expect(inline_city).to_have_value(CITY_NAME, timeout=deadline.ms())
            return form

    # Some landing pages already have Samara selected when the browser opens.
    # Do not reopen the picker and treat the unchanged popup as a failure.
    indicator = form.locator(region["indicator"])
    if indicator.count() == 1 and indicator.is_visible():
        try:
            if CITY_NAME in (indicator.inner_text(timeout=min(2_000, deadline.ms())) or ""):
                return form
        except Exception:
            pass

    # Some landing pages first ask visitors to confirm the browser-detected
    # city. Close that prompt, then open the picker from the target form: on
    # Beeline this is what writes the selected city into that form's fields.
    initial_dismiss = region.get("initial_dismiss")
    if initial_dismiss:
        initial = page.locator(initial_dismiss)
        try:
            initial.wait_for(state="visible", timeout=min(3_000, deadline.ms()))
            initial.click(timeout=deadline.ms())
        except PlaywrightTimeoutError:
            pass
    popup = page.locator(region["popup"])
    # MTS opens the city list immediately after its browser-detected-city
    # overlay is dismissed; in that case there is no second trigger click.
    if not (popup.count() == 1 and popup.is_visible()):
        trigger = form.locator(region["trigger"])
        expect(trigger).to_have_count(1, timeout=deadline.ms())
        trigger.click(timeout=deadline.ms())
    expect(popup).to_have_count(1, timeout=deadline.ms())
    try:
        popup.wait_for(state="visible", timeout=min(1_500, deadline.ms()))
    except PlaywrightTimeoutError:
        # Some business templates render the same city control but attach the
        # popup handler to the visible city label instead of its wrapper.
        indicator = form.locator(region["indicator"])
        expect(indicator).to_have_count(1, timeout=deadline.ms())
        indicator.click(timeout=deadline.ms())
    expect(popup).to_be_visible(timeout=deadline.ms())
    search = popup.locator(region["search"])
    # Most city pickers need keyboard events, while the two MTS pickers that
    # previously passed in the live suite require the native fill path.
    if region.get("search_input") == "fill":
        search.click(force=True, timeout=deadline.ms())
        search.fill(CITY_NAME, timeout=deadline.ms())
        # Some legacy MTS popups keep the full alphabetical list until a
        # keyboard input event is emitted after fill().  Verify the value and
        # replay the text through the real input path when necessary.
        try:
            if (search.input_value(timeout=min(2_000, deadline.ms())) or "").strip() != CITY_NAME:
                search.press("Control+A", timeout=min(2_000, deadline.ms()))
                search.press_sequentially(CITY_NAME, delay=60, timeout=deadline.ms())
        except Exception:
            pass
    else:
        search.click(force=True, timeout=deadline.ms())
        try:
            search.press("Control+A", timeout=min(2_000, deadline.ms()))
        except Exception:
            pass
        search.press_sequentially(CITY_NAME, delay=60, timeout=deadline.ms())
    page.wait_for_timeout(1_000)
    choice = popup.locator(region["choice"]).filter(has_text=re.compile(r"^\s*Самара\s*$"))
    if region.get("allow_unfiltered_choice"):
        # MTS Internet can leave the full alphabetical list rendered even
        # after the search field is filled. The city id is verified, so use it
        # as a safe fallback and scroll the item into view before clicking.
        if choice.count() != 1:
            choice = popup.locator(region["choice"])
        # A few MTS builds render the list in a portal outside the popup root.
        # Keep the same verified city selector but widen only the search scope.
        if choice.count() != 1:
            choice = page.locator(region["choice"])
        if choice.count() != 1:
            choice = page.locator("a.region_item.region_link").filter(
                has_text=re.compile(r"^\s*Самара\s*$")
            )
        expect(choice).to_have_count(1, timeout=deadline.ms())
        choice.scroll_into_view_if_needed(timeout=deadline.ms())
        expect(choice).to_be_visible(timeout=deadline.ms())
    else:
        expect(choice).to_have_count(1, timeout=deadline.ms())
        expect(choice).to_be_visible(timeout=deadline.ms())
    choice_id_attribute = region.get("choice_id_attribute", "id")
    expect(choice).to_have_attribute(choice_id_attribute, CITY_UI_ID, timeout=deadline.ms())
    href = choice.get_attribute("href")
    actual_choice_url = urljoin(page.url, href) if href else ""
    expected_choice_url = region["choice_url"]
    if actual_choice_url.rstrip("/") != expected_choice_url.rstrip("/"):
        raise BusinessCheckError("unexpected_samara_choice_href")
    # A city link may navigate to /samara before the template returns to the
    # configured business URL.  Treat the verified click as the city change;
    # the business URL navigation below is the final source of truth.  A hard
    # wait for the historical after-choice URL caused false address failures.
    choice.click(timeout=deadline.ms())
    try:
        page.wait_for_timeout(500)
        if region["after_choice_url"] != case["entry_url"]:
            page.wait_for_url(
                region["after_choice_url"],
                wait_until="domcontentloaded",
                timeout=min(3_000, deadline.ms()),
            )
    except PlaywrightTimeoutError:
        pass
    # /samara need not be a business page. The next URL comes from a verified case, never concatenation.
    if not same_business_page(page.url, region["business_url"]):
        response = page.goto(region["business_url"], wait_until="domcontentloaded", timeout=deadline.ms())
        if response and response.status >= 400:
            raise BusinessCheckError("samara_business_navigation_failed")
    if not same_business_page(page.url, region["business_url"]):
        raise BusinessCheckError("unexpected_business_url")
    form = adapter.open_form(page, case, deadline)
    assert_samara(form, region, deadline, allow_unrendered=True)
    return form
