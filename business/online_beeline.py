"""Business widgets served by online-beeline.ru and beeline-internet.online."""
import json
import re

from playwright.sync_api import expect

from business.adapters import subscriber_digits
from business.errors import BusinessCheckError

ROOT = "https://online-beeline.ru/"
INTERNET_ROOT = "https://beeline-internet.online/"
NEXT_VARIANTS = {"online_beeline_next", "beeline_internet_next"}
ENTRIES = {ROOT, ROOT + "business"}
INLINE = 'main form:has(input[aria-label="Улица"]):has(input[aria-label="Дом"]):has(input[type=tel])'
BUSINESS = re.compile(r"^для бизнеса$", re.I)


def thanks(root):
    path = "tilda/form1/submitted" if root == INTERNET_ROOT else "thanks"
    return re.compile(r"^" + re.escape(root + path) + r"/?(?:[?#].*)?$")


def next_root(case):
    if case["entry_url"] in ENTRIES:
        return ROOT
    if case["entry_url"] == INTERNET_ROOT and case.get("site_variant") == "beeline_internet_next":
        return INTERNET_ROOT
    raise BusinessCheckError("unexpected_beeline_next_entry")


def resolve(page, case, deadline):
    """Resolve within the existing session. Keep the configured WP case immutable."""
    if case.get("site_variant") == "beeline_internet_next":
        if case["entry_url"] != INTERNET_ROOT:
            raise BusinessCheckError("unexpected_beeline_next_entry")
        return next_profile(case, "beeline_internet_next")
    if case["entry_url"] not in ENTRIES:
        return case, None
    modern = page.locator(INLINE).filter(visible=True).first
    wp = page.locator(".business_no_address_button" if case["flow_kind"] == "business_page"
                      else "form .checkaddress_address_street").filter(visible=True).first
    modern.or_(wp).first.wait_for(state="visible", timeout=deadline.ms())
    if modern.is_visible() == wp.is_visible():
        raise BusinessCheckError("ambiguous_online_beeline_variant")
    if wp.is_visible():
        return case, "online_beeline_wp"

    return next_profile(case, "online_beeline_next")


def next_profile(case, variant):
    # Business mode on Next accepts free text, with separate street and house.
    profile = {
        "selector": INLINE,
        "submit": "button[type=submit]",
        "business_control": {
            "kind": "button", "business_value": "Для бизнеса",
            "selector": 'button[aria-pressed]:text-is("для бизнеса")',
            "selected_attribute": "aria-pressed", "selected_value": "true",
        },
        "fields": [
            {"selector": f'input[aria-label="{label}"]', "data_key": key}
            for label, key in (("Улица", "street"), ("Дом", "house"), ("Мобильный телефон", "phone"))
        ],
    }
    return dict(case, form=profile, site_variant=variant), variant


def wp_fields(case, data):
    """Try the exact house before the normal, user-approved Samara suggestion."""
    fields = []
    for field in case["form"]["fields"]:
        if field["data_key"] == "house":
            rows = field["suggestion"]
            exact = json.dumps(str(data["house"]), ensure_ascii=False)
            field = dict(field, suggestion=f"{rows}:text-is({exact}), {rows}")
        fields.append(field)
    return dict(case, form=dict(case["form"], fields=fields))


def check_wp_address(payload, case, data):
    # Check the selected address, not just the city shown in the page header.
    if str(payload.get("City")) != str(case["target_city_ui_id"]) or payload.get("CityName") not in (
        data["city"], "г " + data["city"],
    ):
        raise BusinessCheckError("online_beeline_wp_city_mismatch")
    if not all(str(payload.get(key) or "").strip() for key in ("AddresStreet", "AddresHouse", "IStreet", "IHouse")):
        raise BusinessCheckError("online_beeline_wp_address_incomplete")
    if payload["AddresStreet"] not in {data["street"], data["street"] + " ул", "ул " + data["street"]}:
        raise BusinessCheckError("online_beeline_wp_street_mismatch")
    return {"query": str(data["house"]), "selected": str(payload["AddresHouse"])}


def open_next(page, case, deadline):
    form = page.locator(INLINE).filter(visible=True).first
    page.wait_for_function(
        """css => {
            const form = [...document.querySelectorAll(css)].find(x => x.getClientRects().length);
            return typeof form?.querySelector('button[aria-label="Город"]')?.onclick === 'function';
        }""", arg=INLINE, timeout=deadline.ms())
    for title in ("да", "ок"):
        banner = page.get_by_role("button", name=re.compile(f"^{title}$", re.I)).filter(visible=True)
        if banner.count() == 1:
            banner.click(timeout=deadline.ms())
    target = form.get_by_role("button", name=BUSINESS)
    if case["flow_kind"] == "business_option":
        target.click(timeout=deadline.ms())
    expect(target).to_have_attribute("aria-pressed", "true", timeout=deadline.ms())
    return form


def select_city(page, form, city, deadline):
    control = form.get_by_role("button", name="Город", exact=True)
    if control.inner_text(timeout=deadline.ms()).strip() != city:
        control.click(timeout=deadline.ms())
        dialog = page.get_by_role("dialog", name="Выбор региона", exact=True)
        expect(dialog).to_be_visible(timeout=deadline.ms())
        # Prefer the exact preloaded city over a new autocomplete request.
        choice = dialog.get_by_text(city, exact=True)
        if not choice.is_visible():
            dialog.get_by_label("Поиск города", exact=True).fill(city, timeout=deadline.ms())
        choice.click(timeout=deadline.ms())
        expect(dialog).to_be_hidden(timeout=deadline.ms())
    expect(control).to_have_text(city, timeout=deadline.ms())


def check_next(form, case, data, deadline):
    entry = case["entry_url"]
    if entry == INTERNET_ROOT:
        entry = re.compile("^" + re.escape(entry) + r"(?:\?_ym_debug=1)?$")
    expect(form.page).to_have_url(entry, timeout=deadline.ms())
    expect(form.locator('button[aria-pressed=true]')).to_have_accessible_name(BUSINESS, timeout=deadline.ms())
    city = form.get_by_role("button", name="Город", exact=True)
    expect(city).to_have_text(data["city"], timeout=deadline.ms())
    payload = {"city": city.inner_text().strip(), "Place": "Для бизнеса"}
    for field in case["form"]["fields"]:
        key = field["data_key"]
        control = form.locator(field["selector"])
        if key != "phone":
            expect(control).to_have_value(str(data[key]), timeout=deadline.ms())
        payload[key] = control.input_value(timeout=deadline.ms())
    return {"name": payload["city"], "source": "form_city_button"}, payload


def prepare_services(page, form, data, deadline, *, root=ROOT):
    """Next keeps the first two business steps client-side, even on the confirmation URL."""
    if not data.get("inn") or not data.get("email"):
        raise BusinessCheckError("missing_business_details")
    deadline.mark("fill.open_business_details")
    form.locator("button[type=submit]").click(timeout=deadline.ms())
    expect(page).to_have_url(thanks(root), timeout=deadline.ms())
    details = page.locator('main form:has(input[aria-label="ИНН"])')
    primary = details.locator('input[type=tel]').first
    expect(primary).to_be_visible(timeout=deadline.ms())
    if subscriber_digits(primary.input_value(timeout=deadline.ms())) != data["phone"]:
        raise BusinessCheckError("business_details_phone_mismatch")
    deadline.mark("fill.business_details")
    for label, key in (("ИНН", "inn"), ("Email", "email")):
        field = details.get_by_label(label, exact=True)
        field.fill(str(data[key]), timeout=deadline.ms())
        expect(field).to_have_value(str(data[key]), timeout=deadline.ms())
    details.locator("button[type=submit]").click(timeout=deadline.ms())
    deadline.mark("fill.business_services")
    services = page.locator('main form:has(fieldset[aria-label="Услуги для бизнеса"])')
    office = services.get_by_role("checkbox", name=re.compile("^интернет в офис$", re.I))
    # This option can be preselected. A plain click would deselect it.
    office.check(timeout=deadline.ms())
    expect(office).to_be_checked(timeout=deadline.ms())
    expect(services.locator("input:checked")).to_have_count(1, timeout=deadline.ms())
    return services


def submit_services(page, form, deadline, *, root=ROOT):
    # The confirmation URL is already open before the only order POST.
    deadline.mark("submission.business_order")
    with page.expect_response(
        lambda r: r.request.method == "POST" and r.url == root + "api/orders",
        timeout=deadline.ms(25_000),
    ) as order:
        form.locator("button[type=submit]").click(timeout=deadline.ms())
    if not order.value.ok:
        raise BusinessCheckError(f"business_order_http_{order.value.status}")
    deadline.mark("submission.final_confirmation")
    expect(form).to_be_hidden(timeout=deadline.ms())
    expect(page.get_by_role("heading", name=re.compile(r"^заявка в работе!$", re.I))).to_be_visible(
        timeout=deadline.ms())
    expect(page).to_have_url(thanks(root), timeout=deadline.ms())
    return {"kind": "url", "value": page.url, "order_http": order.value.status}


def submit_once(page, submit, deadline):
    deadline.mark("submission.submit_control")
    if submit is None:
        raise BusinessCheckError("submission_submit_control_not_found")
    expect(submit).to_be_enabled(timeout=deadline.ms())
    submit.click(timeout=deadline.ms())
    deadline.mark("submission.thanks")
    expect(page).to_have_url(thanks(ROOT), timeout=deadline.ms(25_000))
    return {"kind": "url", "value": page.url}
