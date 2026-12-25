"""Narrow projection of the active form and the lead request. Never use profile defaults here."""
import json
import re
from email.parser import BytesParser
from email.policy import default
from urllib.parse import parse_qsl, urlsplit

from business.artifacts import utc_now


def request_fields(request):
    content_type = request.headers.get("content-type", "")
    raw = request.post_data_buffer or b""
    if "multipart/form-data" in content_type:
        msg = BytesParser(policy=default).parsebytes(
            b"Content-Type: " + content_type.encode() + b"\r\n\r\n" + raw
        )
        # Browser FormData omits charset. email.get_content() then uses US-ASCII
        # with replacement, destroying Cyrillic before the verifier sees it.
        result = {}
        for part in msg.iter_parts():
            name = part.get_param("name", header="content-disposition")
            if name and part.get_filename() is None and not part.is_multipart():
                raw_value = part.get_payload(decode=True)
                result[name] = raw_value.decode(part.get_content_charset() or "utf-8")
        return result
    if "urlencoded" in content_type:
        return dict(parse_qsl(raw.decode(), keep_blank_values=True))
    data = json.loads(raw)
    return data if isinstance(data, dict) else {}


def fields(data):
    def value(*keys):
        for key in keys:
            item = data.get(key)
            if isinstance(item, (str, int)) and str(item).strip():
                return str(item).strip()
        return None

    city = value("City", "city")
    is_id = bool(city and city.isdigit())
    return {key: v for key, v in {
        "phone": value("Phone", "phone", "phone_connection"),
        "city": value("CityName", "city_name") or (city if not is_id else None),
        "region_id": value("BusinessCityId", "region_id", "city_id") or (city if is_id else None),
        "street": value("AddresStreet", "Street", "street", "address_street"),
        "house": value("AddresHouse", "House", "house", "address_house"),
        "street_id": value("IStreet", "street_id"),
        "address_id": value("IHouse", "address_id"),
        "place": value("Place", "place"),
        "service_id": value("service_id"),
        "lead_form_type": value("lead_form_type"),
        "combined": bool(city and not is_id and value("BusinessCityId")),
    }.items() if v}


class LeadCapture:
    """Observe only the submit phase on the landing host, without replaying any request."""
    def __init__(self, page, case):
        self.page = page
        self.host = urlsplit(case["entry_url"]).hostname
        self.domain = None
        self.requests = []
        self.phase = None
        self.responded = {}
        page.on("request", self._request)
        page.on("response", self._response)

    def start(self, phase="submit"):
        if self.phase is None:
            self.domain = urlsplit(self.page.url).hostname
        self.phase = phase

    def _request(self, request):
        if not self.phase or request.method != "POST":
            return
        url = urlsplit(request.url)
        if url.hostname != self.host:
            return
        at = utc_now()
        try:
            body = request_fields(request)
        except (ValueError, UnicodeError, TypeError, LookupError):
            body = {}
        data = fields(body)
        path = url.path.rstrip("/")
        known = path.endswith(("/api/orders", "/feedback"))
        if not known and not (data.get("phone") and
                              (data.keys() & {"city", "region_id", "street", "place", "house"})):
            return
        self.requests.append((request, self.phase, at, data))

    def _response(self, response):
        if any(req == response.request for req, *_ in self.requests):
            self.responded[response.request] = response

    def finish(self, snapshot, variant=None):
        self.phase = None
        self.page.remove_listener("request", self._request)
        self.page.remove_listener("response", self._response)
        final = [r for r in self.requests if r[1] == "submit"]
        initial = [r for r in self.requests if r[1] == "address"]
        evidence = {
            "domain": self.domain, "variant": variant or "standard",
            "form": fields(snapshot), "address_post": initial[-1][3] if initial else {},
            "post": {}, "post_count": len(final),
        }
        if len(final) == 1:
            req, _, at, data = final[0]
            evidence.update(post=data, post_at=at)
            response = self.responded.get(req)
            if response is not None:
                evidence["http_status"] = response.status
                if response.ok and "json" in response.headers.get("content-type", ""):
                    try:
                        body = response.json()
                        order_id = str(body.get("order_id", "")) if isinstance(body, dict) else ""
                        if re.fullmatch(r"[1-9]\d{0,19}", order_id):
                            evidence["order_id"] = order_id
                    except Exception:
                        # A navigation can discard the response body. Never infer an ID.
                        pass
        return evidence
