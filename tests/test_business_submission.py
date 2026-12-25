import json
from pathlib import Path

import allure
import pytest

from business.runner import run_case


@pytest.mark.live
def test_business_submission(business_case, request):
    case = business_case
    allure.dynamic.title(f"{case['case_id']} | Самара")
    allure.dynamic.description(
        "Бизнес-заявка: открыть форму, выбрать Самару, заполнить адрес и телефон, "
        "отправить и дождаться страницы Спасибо."
    )
    allure.dynamic.suite("Бизнес-заявки")
    allure.dynamic.sub_suite(case["provider"])
    allure.dynamic.label("provider", case["provider"])
    allure.dynamic.parameter("environment", case["environment"])
    allure.dynamic.parameter("region", "Самара")
    allure.dynamic.parameter("entry_url", case["entry_url"])
    if case["status"] == "excluded":
        pytest.skip(case["reason"])
    if case["status"] == "blocked":
        pytest.fail(f"BLOCKED: {case['reason']}", pytrace=False)
    # Resolve data before browser startup. A blocked case never launches a browser.
    data = request.getfixturevalue("live_data")
    browser = request.getfixturevalue("browser")
    output = Path(request.config.getoption("--artifact-dir")) / case["case_id"]
    try:
        result = run_case(browser, case, data, output)
        if result.get("status") == "skipped":
            pytest.skip(result.get("reason", "case skipped by runtime scope"))
    finally:
        report = output / "result.json"
        if report.exists():
            result = json.loads(report.read_text(encoding="utf8"))
            safe = {k: result.get(k) for k in ("case_id", "status", "site_variant", "phase_seconds")}
            allure.attach(json.dumps(safe, ensure_ascii=False), name="business-result",
                          attachment_type=allure.attachment_type.JSON)
