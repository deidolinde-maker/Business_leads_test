from unittest.mock import Mock

from business import beeline_internet as ab


def test_wordpress_delegates_the_inspected_page_without_reopening(monkeypatch, tmp_path):
    browser = Mock()
    page = browser.new_context.return_value.new_page.return_value
    page.goto.return_value.status = 200
    holder = {}
    monkeypatch.setattr(ab, "_capture_version", lambda p: holder)
    monkeypatch.setattr(ab, "_detect_version", lambda p, **kw: ("WordPress", "console"))
    runner = Mock(return_value={"status": "passed"})
    case = {"case_id": "beeline", "environment": "prod", "entry_url": "https://example.test/"}

    assert ab.run_beeline_internet_case(browser, case, {}, tmp_path, 75, runner)["status"] == "passed"
    runner.assert_called_once_with(browser, case, {}, tmp_path, 75, existing_page=page)
    assert browser.new_context.call_count == 1
    assert page.goto.call_count == 1


def test_next_delegates_the_inspected_page_with_a_separate_profile(monkeypatch, tmp_path):
    browser = Mock()
    browser.new_context.return_value.new_page.return_value.goto.return_value.status = 200
    monkeypatch.setattr(ab, "_detect_version", lambda p, **kw: ("Next", "console"))
    page = browser.new_context.return_value.new_page.return_value
    runner = Mock(return_value={"status": "passed"})
    case = {"case_id": "beeline", "environment": "prod", "entry_url": "https://beeline-internet.online/"}

    assert ab.run_beeline_internet_case(browser, case, {}, tmp_path, 75, runner)["status"] == "passed"
    runner.assert_called_once_with(browser, dict(case, site_variant="beeline_internet_next"),
                                   {}, tmp_path, 75, existing_page=page)
    assert "site_variant" not in case
    assert page.goto.call_count == 1
