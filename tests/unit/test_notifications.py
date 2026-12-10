from tools.notify_from_allure import build_summary


def test_failure_summary_mentions_qa_bot():
    message, should_send = build_summary(
        passed=3,
        failed_records=[{"site": "example.test", "name": "case", "message": "address error"}],
        resolved_sites=[],
    )

    assert should_send is True
    assert "@Vlados_DudeQA_bot" in message


def test_success_summary_has_no_failure_mention():
    message, should_send = build_summary(passed=3, failed_records=[], resolved_sites=[])

    assert should_send is True
    assert "@Vlados_DudeQA_bot" not in message
