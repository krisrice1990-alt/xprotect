import asyncio, json, unittest
from _load import load
load("const"); p = load("protocol"); api = load("api"); diag = load("diagnostics")
from test_api import FakeResp, FakeSession, FakeWS, FakeWSMsg, TOKEN, CAMERAS, client

EVENT_TYPES = FakeResp(200, {"data": [{"id": "ET1", "displayName": "Motion Started"}]})

def routes(extra=None):
    base = {("POST", "/idp/connect/token"): TOKEN,
            ("GET", "/api/rest/v1/cameras"): CAMERAS,
            ("GET", "/api/rest/v1/sites"): FakeResp(200, {"data": [{"id": "SITE-1"}]}),
            ("GET", "/api/rest/v1/eventTypes"): EVENT_TYPES,
            ("GET", "/api/rest/v1/alarms"): FakeResp(200, {"data": []})}
    base.update(extra or {})
    return base

class TestHostAndIdentity(unittest.TestCase):
    def test_canonical_host(self):
        self.assertEqual(p.canonical_host("Example.COM."), "example.com")
        self.assertEqual(p.canonical_host("[2001:0DB8::1]"), "2001:db8::1")
        self.assertEqual(p.canonical_host("2001:db8::1"), "2001:db8::1")
        self.assertEqual(p.url_host("2001:db8::1"), "[2001:db8::1]")
        for bad in ["https://host", "host/path", "user@host", "host:443",
                    "0177.0.0.1", "1.2.3", "-bad-.com", "ho st", "[::1", "fe80::1%eth0"]:
            with self.assertRaises(ValueError, msg=bad):
                p.canonical_host(bad)
    def test_ipv6_urls_and_invalid_client(self):
        c = api.XProtectClient(FakeSession({}), "[2001:db8::1]", 443, "u", "pw")
        self.assertEqual(c.base_url, "https://[2001:db8::1]:443")
        self.assertEqual(c.ws_url, "wss://[2001:db8::1]:443/api/ws/events/v1")
        with self.assertRaises(api.XProtectGatewayError):
            api.XProtectClient(FakeSession({}), "https://host", 443, "u", "pw")
        with self.assertRaises(api.XProtectGatewayError):
            api.XProtectClient(FakeSession({}), "host", 70000, "u", "pw")
    def test_system_identity_ignores_port_ssl(self):
        self.assertEqual(p.system_identity(None, "Host.Example."), "host:host.example")
        self.assertEqual(p.system_identity("{SITE-1}", "host"), "site:site-1")

class TestApiHardening(unittest.TestCase):
    def run_async(self, coro): return asyncio.run(coro)
    def test_no_redirects(self):
        s = FakeSession(routes())
        self.run_async(client(s).async_cameras())
        self.assertTrue(s.kwargs)
        self.assertTrue(all(kw.get("allow_redirects") is False for kw in s.kwargs))
    def test_body_cap(self):
        big = FakeResp(200, {"data": "x" * 100})
        with self.assertRaises(api.XProtectGatewayError):
            self.run_async(api._read_json_capped(big, limit=10))
    def test_malformed_and_duplicate_cameras(self):
        s = FakeSession(routes({("GET", "/api/rest/v1/cameras"): FakeResp(200, {"nope": 1})}))
        with self.assertRaises(api.XProtectGatewayError):
            self.run_async(client(s).async_cameras())
        dup = FakeResp(200, {"data": [{"id": "CAM-1"}, {"id": "cam-1"}]})
        s = FakeSession(routes({("GET", "/api/rest/v1/cameras"): dup}))
        with self.assertRaises(api.XProtectGatewayError):
            self.run_async(client(s).async_cameras())
    def test_alarm_permission_is_error_not_unsupported(self):
        s = FakeSession(routes({("GET", "/api/rest/v1/alarms"): FakeResp(403, {})}))
        c = client(s)
        supported, counts = self.run_async(c.async_alarm_counts())
        self.assertIsNone(supported); self.assertEqual(counts, {})
        self.assertIn("403", c.last_alarm_error)
        self.assertEqual(p.alarm_status_kind(404), "unsupported")
        self.assertEqual(p.alarm_status_kind(500), "error")
    def test_validate_zero_cameras_and_no_motion(self):
        s = FakeSession(routes({("GET", "/api/rest/v1/cameras"): FakeResp(200, {"data": []})}))
        with self.assertRaises(api.XProtectGatewayError):
            self.run_async(client(s).async_validate())
        s = FakeSession(routes({("GET", "/api/rest/v1/eventTypes"): FakeResp(200, {"data": [{"id": "x", "displayName": "Other"}]})}))
        with self.assertRaises(api.XProtectGatewayError):
            self.run_async(client(s).async_validate())
    def test_validate_alarm_error_degraded(self):
        s = FakeSession(routes({("GET", "/api/rest/v1/alarms"): FakeResp(500, {})}))
        info = self.run_async(client(s).async_validate())
        self.assertIsNone(info["alarms_supported"])
        self.assertEqual(info["degraded"], ["alarms_error"])

class ScriptedWS(FakeWS):
    def __init__(self, replies):
        super().__init__(); self.replies = list(replies)
    async def send_json(self, payload):
        self.sent.append(payload)
    async def receive(self, timeout=None):
        if not self.replies:
            raise asyncio.TimeoutError
        return FakeWSMsg(self.replies.pop(0))

class TestHandshake(unittest.TestCase):
    def run_async(self, coro): return asyncio.run(coro)
    def test_sequential_no_authenticate_buffered(self):
        event = {"events": [{"type": "et1", "source": "cameras/cam-1", "id": "9"}]}
        ws = ScriptedWS([event,
                         {"commandId": 1, "status": 201, "sessionId": "s1"},
                         {"commandId": 2, "status": 201, "subscriptionId": "sub"}])
        result = self.run_async(api.async_websocket_handshake(ws))
        self.assertEqual([m["command"] for m in ws.sent],
                         ["startSession", "addSubscription", "getState"])
        self.assertNotIn("authenticate", [m["command"] for m in ws.sent])
        self.assertEqual(result["session_id"], "s1")
        self.assertEqual(result["buffered"], [event])
    def test_subscription_error_fails(self):
        ws = ScriptedWS([{"commandId": 1, "status": 201, "sessionId": "s1"},
                         {"commandId": 2, "status": 403}])
        with self.assertRaises(api.XProtectGatewayError):
            self.run_async(api.async_websocket_handshake(ws))
    def test_false_ack_shapes_fail(self):
        for replies in (
            [{"commandId": 1, "error": "denied"}],
            [{"commandId": 1, "status": "error"}],
            [{"commandId": 1, "success": "false"}],
            [{"commandId": 99, "sessionId": "wrong"}],
            [{"commandId": 1, "status": 403.0}],
            [{"commandId": 1, "errorCode": 403}],
            [{"commandId": 1, "success": 0}],
            [{"commandId": True, "sessionId": "bool-id"}],
        ):
            ws = ScriptedWS(replies)
            with self.assertRaises(api.XProtectGatewayError, msg=str(replies)):
                self.run_async(api.async_websocket_handshake(ws, timeout=0.01))
    def test_sites_permission_degrades_to_host_identity(self):
        s = FakeSession(routes({("GET", "/api/rest/v1/sites"): FakeResp(403, {})}))
        info = self.run_async(client(s).async_validate())
        self.assertIsNone(info["site_id"])
        self.assertEqual(info["system_id"], "host:192.168.1.10")
        self.assertIn("site_id_unavailable", info["degraded"])
    def test_unacknowledged_fails(self):
        ws = ScriptedWS([])
        with self.assertRaises(api.XProtectGatewayError):
            self.run_async(api.async_websocket_handshake(ws, timeout=0.01))

class TestDedupeReconnectScrub(unittest.TestCase):
    def event(self, eid, when="2026-12-15T00:00:00Z"):
        return p.parse_cloud_event(
            {"type": "et1", "source": "cameras/CAM-1", "id": eid, "time": when},
            {"et1": {"name": "Motion Started", "kind": p.KIND_MOTION_STARTED}},
        )
    def test_dedupe_and_no_id_regression(self):
        d = p.EventDeduper()
        self.assertTrue(d.accept(self.event("10")))
        self.assertFalse(d.accept(self.event("10")))
        self.assertTrue(d.accept(self.event("9")))
        self.assertEqual(d.last_event_id, "10")
        self.assertTrue(d.accept(self.event("11")))
        self.assertEqual(d.last_event_id, "11")
    def test_reconnect_clean_close_and_stable_reset(self):
        policy = p.ReconnectPolicy(1, 300, stable_seconds=60)
        self.assertEqual(policy.delay_after_disconnect(0), 1)   # clean close still delays
        self.assertEqual(policy.delay_after_disconnect(0), 2)
        self.assertEqual(policy.delay_after_disconnect(120), 1) # stable resets
        self.assertEqual(policy.delay_after_disconnect(0), 2)
    def test_scrub_variants_and_diagnostics_recursive(self):
        self.assertNotIn("Secret PW", p.scrub("pw Secret%20PW / secret pw", ["Secret PW"]))
        payload = diag.build_diagnostics_payload(
            home_assistant_version="2026.12.0",
            config_data={"host": "EXAMPLE.com", "username": "HaUser",
                         "password": "Secret PW", "system_id": "site:abc"},
            config_options={},
            snapshot={"cameras": [{"camera_id": "cam-1", "name": "Front"}],
                      "nested": {"error": "hauser@example.COM Secret%20PW"}},
        )
        text = json.dumps(payload)
        for secret in ("example.com", "HaUser", "hauser", "Secret PW", "Secret%20PW", "site:abc"):
            self.assertNotIn(secret, text)
        self.assertIn("cam-1", text)

if __name__ == "__main__":
    unittest.main()
