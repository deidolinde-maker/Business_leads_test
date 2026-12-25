import json
from unittest.mock import Mock

import pytest

from business.artifacts import build_submission_lookup, write_submission_lookup
from business.cases import load_cases, select_cases
from business.evidence import LeadCapture, fields, request_fields
from business.errors import BusinessCheckError
from business.handoff import build_manifest
from business.region import assert_samara, check_mts_option, same_business_page


def test_only_mts_debug_query_may_be_ignored():
    base = "https://mts-home-online.ru/"
    assert same_business_page(base + "?_ym_debug=1", base)
    for suffix in ("samara?_ym_debug=1", "?foo=a&_ym_debug=1", "?_ym_debug=0", "business"):
        assert not same_business_page(base + suffix, base)
    assert not same_business_page("https://example.org/?_ym_debug=1", base)


def test_verified_choice_does_not_override_visible_moscow():
    form = Mock()
    indicator = form.locator.return_value
    indicator.count.return_value = 1
    indicator.is_visible.return_value = True
    indicator.inner_text.return_value = "г Москва"
    deadline = Mock()
    deadline.ms.return_value = 2000
    with pytest.raises(BusinessCheckError, match="unexpected_city_indicator"):
        assert_samara(form, {"indicator": "span"}, deadline, allow_unrendered=True)


@pytest.mark.parametrize("change", [{"City": "77"}, {"CityName": "г Москва"}, {"City": ""},
                                    {"IHouse": ""}, {"IStreet": "0"}, {"AddresStreet": "wrong"}])
def test_mts_hidden_city_and_selected_address(change):
    data = {"street": "fixture"}
    values = dict(City="36401", CityName="г Самара", IStreet="1", IHouse="2",
                  AddresStreet="fixture ул", AddresHouse="10")
    check_mts_option(values, data)
    with pytest.raises(BusinessCheckError):
        check_mts_option({**values, **change}, data)


def test_multipart_observations():
    req = Mock(headers={"content-type": "multipart/form-data; boundary=bound"})
    req.post_data_buffer = b'--bound\r\nContent-Disposition: form-data; name="City"\r\n\r\n77\r\n--bound--\r\n'
    assert fields(request_fields(req)) == {"region_id": "77"}
    assert fields({"City": "combined", "CityName": "Самара", "BusinessCityId": "36401"}) == {
        "combined": True, "city": "Самара", "region_id": "36401"}
    assert fields({"Street": "S", "House": "2"}) == {"street": "S", "house": "2"}


def test_capture_filters_noise_and_does_not_merge_stages():
    page = Mock(url="https://example.org/")
    capture = LeadCapture(page, {"entry_url": page.url})
    capture.start("address")
    req = Mock(url=page.url + "api/orders", method="POST", headers={}, post_data_buffer=b'{"City":"77"}')
    capture._request(req)
    capture.start()
    capture._request(Mock(url="https://example.org.evil/api/orders", method="POST"))
    capture._request(Mock(url=page.url+"stats", method="POST", headers={}, post_data_buffer=b'{}'))
    final = Mock(url=page.url+"api/orders", method="POST", headers={},
                 post_data_buffer=b'{"City":"36401","email":"secret","inn":"secret"}')
    capture._request(final)
    response = Mock(request=final, ok=True, status=201, headers={"content-type": "application/json"})
    response.json.return_value = {"order_id": 42, "id": 99}
    capture._response(response)
    e = capture.finish({})
    assert e["post_count"] == 1 and e["order_id"] == "42"
    assert e["post"] == {"region_id": "36401"} and e["address_post"] == {"region_id": "77"}
    assert e["form"] == {} and "secret" not in json.dumps(e)


def test_manifest_checks_build_and_excludes_profile_defaults(tmp_path, monkeypatch):
    case = select_cases(load_cases(), "prod", active_only=True, domain="mts-home-online.ru",
                        flow_kind="business_option")[0]
    key = case["case_id"]
    (tmp_path / key).mkdir()
    monkeypatch.setenv("BIZ_RUN_ID", "91")
    lookup = build_submission_lookup(case, {"phone": "fixture", "street": "fixture"},
                                     {"status": "passed", "evidence": {"form": {}}})
    write_submission_lookup(tmp_path / key, lookup)
    (tmp_path / "summary.json").write_text(json.dumps({
        "mode": "live", "cases": [{"case_id": key, "outcome": "passed"}]}))
    def build(run):
        return build_manifest(tmp_path, [case], {}, run, "Business_leads_test", run)
    assert "fixture" not in json.dumps(build("91"))
    with pytest.raises(ValueError, match="lookup_mismatch"):
        build("92")


def test_multipart_respects_explicit_charset_and_rejects_invalid_utf8():
    request = Mock(headers={"content-type": "multipart/form-data; boundary=form"})
    part = (b'--form\r\nContent-Disposition: form-data; name="CityName"\r\n'
            b'Content-Type: text/plain; charset=windows-1251\r\n\r\n'
            + "Самара".encode("cp1251") + b"\r\n--form--\r\n")
    request.post_data_buffer = part
    assert request_fields(request) == {"CityName": "Самара"}
    request.post_data_buffer = part.replace(b"; charset=windows-1251", b"")
    with pytest.raises(UnicodeDecodeError):
        request_fields(request)
