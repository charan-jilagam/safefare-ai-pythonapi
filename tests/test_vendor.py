import json

import httpx

from app.vendor import client as vc
from app.vendor.api import BsjApi
from app.vendor.client import VendorClient, interpret, retry_after
from app.vendor.credentials import VendorCredentials
from app.vendor.status import VendorStatus as S
from app.vendor.times import VendorTimes


def env(code, data=None, msg="Success", **extra):
    return json.dumps({"code": code, "data": data, "msg": msg, **extra}).encode()


def test_interpret_codes():
    assert interpret(200, env(200, {"a": 1}, total=5)).data == {"a": 1}
    assert interpret(200, env(200, {"a": 1}, total=5)).total == 5
    for code, st in [(400, S.BAD_REQUEST), (401, S.PERMISSION_DENIED), (500, S.VENDOR_FAILURE), (503, S.RATE_LIMITED),
                     (504, S.AUTH_FAILED), (505, S.VENDOR_TIMEOUT), (999, S.UNKNOWN_CODE)]:
        assert interpret(200, env(code)).status is st
    assert interpret(502, b"").status is S.HTTP_SERVER_ERROR
    assert interpret(404, b"").status is S.HTTP_CLIENT_ERROR
    assert interpret(200, b"<html>").status is S.INVALID_RESPONSE
    assert interpret(200, b"[]").status is S.INVALID_RESPONSE


def test_retry_after():
    assert retry_after("Rate limit exceeded. Please retry in 48 seconds.") == 49
    assert retry_after("retry in 99999 seconds") == 600
    assert retry_after(None) == 60


def make(handler):
    return VendorClient(transport=httpx.MockTransport(handler),
                        resolver=lambda t: VendorCredentials("https://vendor.test/api/", None, "KEY123"))


def test_headers_path_and_query():
    seen = {}

    def handler(req: httpx.Request):
        seen.update(h=dict(req.headers), url=str(req.url), body=req.content)
        return httpx.Response(200, content=env(200, {"list": []}))
    api = BsjApi(make(handler))
    r = api.realtime(1, "1", ["863"])
    assert r.is_success
    assert seen["url"] == "https://vendor.test/api/monitor/getRealTimeInfo"
    assert seen["h"]["key"] == "KEY123" and seen["h"]["version"] == "1.0" and seen["h"]["accept-language"] == "en"
    assert json.loads(seen["body"]) == {"queryType": "1", "queryParams": ["863"]}
    api.track(1, "2026-01-01 00:00:00", "2026-01-01 01:00:00", 1, "863")
    assert "beginTime=2026-01-01+00%3A00%3A00" in seen["url"] and "queryParam=863" in seen["url"]
    api.delete_vehicles(1, [4, 5])
    assert seen["url"].endswith("/vehicle/delVehicle?vehicleIds=4%2C5")


def test_rate_limit_sets_cooldown_and_skips_calls():
    calls = []

    def handler(req):
        calls.append(1)
        return httpx.Response(200, content=env(503, msg="Rate limit exceeded. Please retry in 30 seconds."))
    c = make(handler)
    assert c.get(1, "/alarm/getAlarmType").status is S.RATE_LIMITED
    again = c.get(1, "/alarm/getAlarmType")
    assert again.status is S.RATE_LIMITED and len(calls) == 1          # second call never sent
    assert c.get(1, "/group/list").status is S.RATE_LIMITED and len(calls) == 2   # other path is independent


def test_network_errors_classified():
    def refused(req): raise httpx.ConnectError("boom")
    def timeout(req): raise httpx.ReadTimeout("slow")
    r = make(refused).post(1, "/group/add", {})
    assert r.status is S.NETWORK_ERROR and r.maybe_sent is False
    r = make(timeout).post(1, "/group/add", {})
    assert r.status is S.TIMEOUT and r.maybe_sent is True


def test_not_configured_when_no_credentials():
    c = VendorClient(transport=httpx.MockTransport(lambda r: httpx.Response(200)), resolver=lambda t: None)
    assert c.get(1, "/group/list").status is S.NOT_CONFIGURED


def test_vendor_times_roundtrip():
    vt = VendorTimes("Asia/Kolkata")
    i = vt.parse("2026-10-31 12:00:00")
    assert i.isoformat() == "2026-10-31T06:30:00+00:00"
    assert vt.format(i) == "2026-10-31 12:00:00"
    assert vt.parse("20261031120000") == i
    assert vt.parse("Tue Oct 24 17:36:49 CST 2023") is None


def test_multipart_voice_upload():
    seen = {}

    def handler(req):
        seen["ct"] = req.headers["content-type"]; seen["body"] = req.content
        return httpx.Response(200, content=env(200))
    BsjApi(make(handler)).add_voice(1, 7, "hello", "a.wav", b"RIFFxxxx")
    assert seen["ct"].startswith("multipart/form-data") and b'name="userId"' in seen["body"]
