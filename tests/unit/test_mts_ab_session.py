from unittest.mock import Mock

import pytest

from business import mts_gpon, mts_home_online


@pytest.mark.parametrize("new_variant", [False, True])
@pytest.mark.parametrize("provider", ["gpon", "online"])
def test_mts_keeps_inspected_page_for_both_variants(monkeypatch, tmp_path, provider, new_variant):
    browser = Mock()
    context = browser.new_context.return_value
    page = context.new_page.return_value
    host = "mts-home-gpon.ru" if provider == "gpon" else "mts-home-online.ru"
    page.url = f"https://{host}/?_ym_debug=1"
    page.goto.return_value.status = 200
    case = {"case_id": "mts", "environment": "prod", "entry_url": f"https://{host}/"}
    legacy = Mock(return_value={"status": "passed"})
    new = Mock(return_value={"status": "passed"})
    if provider == "gpon":
        monkeypatch.setattr(mts_gpon, "_wait_for_variant_marker", lambda *a, **kw: new_variant)
        monkeypatch.setattr(mts_gpon, "_click_region_accept", lambda *a: None)
        monkeypatch.setattr(mts_gpon, "_wait_for_visible_variant", lambda *a, **kw: new_variant)
        monkeypatch.setattr(mts_gpon, "_run_new_variant", new)
        run = mts_gpon.run_mts_gpon_case
    else:
        monkeypatch.setattr(mts_home_online, "_site_version_from_console",
                            lambda *a: mts_home_online.NEW_VERSION if new_variant else mts_home_online.OLD_VERSION)
        monkeypatch.setattr(mts_home_online, "_run_new", new)
        run = mts_home_online.run_mts_home_online_case

    assert run(browser, case, {}, tmp_path, 75, legacy)["status"] == "passed"
    assert browser.new_context.call_count == 1
    assert page.goto.call_count == 1
    if new_variant:
        new.assert_called_once_with(browser, case, {}, tmp_path, 75, context, page)
        legacy.assert_not_called()
    else:
        legacy.assert_called_once_with(browser, case, {}, tmp_path, 75, existing_page=page)
        new.assert_not_called()
    context.close.assert_called_once()
