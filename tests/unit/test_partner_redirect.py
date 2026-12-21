import pytest

from business.partner_link import _matches_partner_url


@pytest.mark.parametrize("url", [
    "https://business.mts.ru/internet-v-ofis-corp",
    "https://business.mts.ru/moskva/internet-v-ofis-corp?utm_source=agentsb2b#ptv",
    "https://business.mts.ru/samara/internet-v-ofis-corp/",
])
def test_partner_product_accepts_optional_region(url):
    assert _matches_partner_url(url, "business.mts.ru/internet-v-ofis-corp")


@pytest.mark.parametrize("url", [
    "https://business.mts.ru.evil.test/internet-v-ofis-corp",
    "https://evil.test/?next=business.mts.ru/internet-v-ofis-corp",
    "https://business.mts.ru/moskva/other-product",
    "https://business.mts.ru/moskva/internet-v-ofis-corp/other",
    "https://business.mts.ru/a/b/internet-v-ofis-corp",
])
def test_partner_product_rejects_wrong_host_or_path(url):
    assert not _matches_partner_url(url, "business.mts.ru/internet-v-ofis-corp")
