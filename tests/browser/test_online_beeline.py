"""Local browser fixtures for the three-step online-beeline.ru order."""
import pytest

from business import online_beeline as site
from business.artifacts import build_submission_lookup
from business.cases import load_cases, load_data, ROOT
from business.deadline import Deadline
from business.errors import BusinessCheckError


@pytest.fixture
def cases():
    return [c for c in load_cases() if c["entry_url"] in site.ENTRIES and c["status"] == "active"]


def test_only_online_beeline_is_dispatched(cases):
    assert {c["flow_kind"] for c in cases} == {"business_option", "business_page"}
    for url in ("https://beeline-internet.online/", site.ROOT + "moskva", site.ROOT + "other"):
        case = {"entry_url": url}
        assert site.resolve(None, case, None) == (case, None)


@pytest.mark.parametrize("variant", ["online_beeline_wp", "online_beeline_next"])
def test_active_variants_keep_each_others_profile_intact(browser, cases, variant):
    page = browser.new_page()
    try:
        for case in cases:
            if variant == "online_beeline_wp":
                page.set_content("""
                    <form><input class="checkaddress_address_street"></form>
                    <button class="business_no_address_button">Подробнее</button>
                """)
            else:
                page.set_content("""
                    <main><form><input aria-label="Улица"><input aria-label="Дом">
                    <input type="tel"></form></main>
                """)
            original = case["form"]
            active, detected = site.resolve(page, case, Deadline(3))
            assert detected == variant
            assert original is case["form"]
            assert (active is case) == (variant == "online_beeline_wp")
            if variant == "online_beeline_next":
                assert active["form"]["selector"] == site.INLINE
                payload = {"street": "street", "house": "house"}
                lookup = build_submission_lookup(active, {}, {"site_variant": variant}, submitted_payload=payload)
                assert lookup["street"] == "street" and lookup["house"] == "house"
    finally:
        page.close()


@pytest.mark.parametrize("http", [201, 500])
def test_intermediate_thanks_is_not_success_and_order_is_sent_once(browser, http):
    data = load_data(ROOT / "config/data/samara.json", "prod")
    page = browser.new_page()
    calls = []

    def intercept(route):
        if route.request.method == "POST":
            calls.append(route.request.url)
            route.fulfill(status=http, body="{}")
        else:
            route.fulfill(content_type="text/html; charset=utf-8", body="""
                <main>
                <form onsubmit="event.preventDefault(); this.hidden=true; services.hidden=false">
                  <input type=tel><input aria-label="ИНН"><input aria-label="Email">
                  <button type=submit>Далее</button>
                </form>
                <form id=services hidden>
                  <fieldset aria-label="Услуги для бизнеса">
                    <label><input type=checkbox>Мобильная связь</label>
                    <label><input type=checkbox checked>Интернет в офис</label>
                  </fieldset>
                  <button type=submit>Отправить</button>
                </form>
                <script>
                services.onsubmit = async event => {
                  event.preventDefault();
                  const res = await fetch('/api/orders', {method:'POST'});
                  if (res.ok) document.querySelector('main').innerHTML = '<h1>заявка в работе!</h1>';
                };
                </script>
                </main>""")

    try:
        page.route("**/*", intercept)
        page.goto(site.ROOT + "thanks")
        page.locator("input[type=tel]").fill(data["phone"])
        page.evaluate("""() => {
            const start = document.createElement('form');
            start.id = 'start';
            start.innerHTML = '<button type=submit>Проверить адрес</button>';
            start.onsubmit = event => event.preventDefault();
            document.body.append(start);
        }""")
        deadline = Deadline(6)
        services = site.prepare_services(page, page.locator("#start"), data, deadline)
        assert not calls
        if http == 201:
            assert site.submit_services(page, services, deadline)["order_http"] == 201
        else:
            with pytest.raises(BusinessCheckError, match="business_order_http_500"):
                site.submit_services(page, services, deadline)
        assert calls == [site.ROOT + "api/orders"]
    finally:
        page.close()


@pytest.mark.parametrize("houses, selected", [(["100", "1"], "1"), (["100"], "100")])
def test_wp_house_prefers_exact_and_guards_samara(browser, cases, houses, selected):
    from business.adapters import FormAdapter

    case = next(c for c in cases if c["flow_kind"] == "business_option")
    data = load_data(ROOT / "config/data/samara.json", "prod")
    fields = site.wp_fields(case, data)["form"]["fields"]
    choices = next(f["suggestion"] for f in fields if f["data_key"] == "house")
    page = browser.new_page()
    try:
        page.set_content('<div id="house-list">' + "".join(
            f'<div class="autocomplete-item" onclick="document.title=this.innerText">{h}</div>'
            for h in houses
        ) + '</div>')
        assert FormAdapter._choose_suggestion(page, choices)
        assert page.title() == selected
    finally:
        page.close()
    payload = {"City": case["target_city_ui_id"], "CityName": "г Самара",
               "AddresStreet": data["street"] + " ул", "AddresHouse": selected,
               "IStreet": "street-id", "IHouse": "house-id"}
    assert site.check_wp_address(payload, case, data) == {"query": "1", "selected": selected}
    for invalid in ({"CityName": "Тольятти"}, {"IHouse": ""}, {"AddresStreet": "Другая ул"}):
        with pytest.raises(BusinessCheckError):
            site.check_wp_address(dict(payload, **invalid), case, data)
