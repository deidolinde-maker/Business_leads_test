from business.evidence import LeadCapture


def test_cf7_capture_real_browser_without_landing(browser):
    page = browser.new_page()
    try:
        def serve(route):
            if route.request.method == "POST":
                route.fulfill(json={"order_id": 123})
            else:
                route.fulfill(body="""<form><input name=City value=36401>
                    <input name=CityName value="г Самара"><input name=Place value="Для бизнеса">
                    <input name=AddresStreet value="Полевая ул"><input type=file name=Phone>
                    </form>""", content_type="text/html; charset=utf-8")
        page.route("**/*", serve)
        page.goto("https://fixture.invalid/")
        capture = LeadCapture(page, {"entry_url": page.url})
        capture.start()
        page.evaluate("""async () => (await fetch('/wp-json/contact-form-7/v1/contact-forms/995/feedback',
                       {method:'POST', body:new FormData(document.forms[0])})).json()""")
        evidence = capture.finish({"City": "77"})
        assert evidence["form"]["region_id"] == "77"
        assert evidence["post"] == {"region_id": "36401", "city": "г Самара",
                                    "place": "Для бизнеса", "street": "Полевая ул"}
        assert evidence["order_id"] == "123"
        assert evidence["http_status"] == 200
    finally:
        page.close()
