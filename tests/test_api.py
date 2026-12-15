import asyncio, json, unittest
from _load import load
load("const"); load("protocol")
api = load("api")

class FakeContent:
    def __init__(self, body): self._body = body
    async def iter_chunked(self, size):
        for i in range(0, len(self._body), size):
            yield self._body[i:i+size]

class FakeResp:
    def __init__(self, status, payload):
        self.status, self._payload = status, payload
        self._body = b"" if payload is None else json.dumps(payload).encode()
        self.content = FakeContent(self._body)
        self.content_length = len(self._body)
    async def __aenter__(self): return self
    async def __aexit__(self, *a): return False
    async def json(self, content_type=None): return self._payload
    async def read(self): return self._body

class FakeWSMsg:
    def __init__(self, payload):
        self.data = json.dumps(payload)
        self.type = type("T", (), {"name": "TEXT"})()

class FakeWS:
    def __init__(self):
        self.sent, self.queue = [], []
    async def __aenter__(self): return self
    async def __aexit__(self, *a): return False
    async def send_json(self, payload):
        self.sent.append(payload)
        if payload["command"] in ("startSession", "addSubscription"):
            self.queue.append(FakeWSMsg({
                "commandId": payload["commandId"], "status": 201,
                "sessionId": "sess-1", "subscriptionId": "sub-1",
            }))
    async def receive(self, timeout=None):
        return self.queue.pop(0)

class FakeSession:
    """Routes by (method, url-suffix); records calls."""
    def __init__(self, routes):
        self.routes, self.calls, self.kwargs = routes, [], []
    def _match(self, method, url):
        self.calls.append((method, url))
        for (m, suffix), resp in self.routes.items():
            if m == method and url.endswith(suffix):
                if isinstance(resp, list):
                    return resp.pop(0) if len(resp) > 1 else resp[0]
                return resp
        return FakeResp(404, {})
    def post(self, url, **kw):
        self.kwargs.append(kw); return self._match("POST", url)
    def request(self, method, url, **kw):
        self.kwargs.append(kw); return self._match(method, url)
    def ws_connect(self, url, **kw):
        self.calls.append(("WS", url)); self.kwargs.append(kw)
        return FakeWS()

TOKEN = FakeResp(200, {"access_token": "tok1", "expires_in": 3600})
CAMERAS = FakeResp(200, {"data": [{"id": "cam-1", "displayName": "Front"}]})

def client(session):
    return api.XProtectClient(session, "192.168.1.10", 443, "hauser", "secretpw")

class TestApi(unittest.TestCase):
    def run_async(self, coro): return asyncio.run(coro)
    def test_token_and_cameras_and_cache(self):
        s = FakeSession({("POST", "/idp/connect/token"): TOKEN,
                         ("GET", "/api/rest/v1/cameras"): CAMERAS})
        c = client(s)
        cams = self.run_async(c.async_cameras())
        self.assertEqual(cams[0].name, "Front")
        self.run_async(c.async_cameras())
        token_calls = [x for x in s.calls if x[1].endswith("/idp/connect/token")]
        self.assertEqual(len(token_calls), 1)  # cached
    def test_invalid_auth(self):
        s = FakeSession({("POST", "/idp/connect/token"): FakeResp(400, {})})
        with self.assertRaises(api.XProtectAuthError):
            self.run_async(client(s).async_cameras())
    def test_no_gateway(self):
        s = FakeSession({("POST", "/idp/connect/token"): TOKEN,
                         ("GET", "/api/rest/v1/cameras"): FakeResp(404, {})})
        with self.assertRaises(api.XProtectGatewayError):
            self.run_async(client(s).async_cameras())
    def test_401_retry_once(self):
        s = FakeSession({("POST", "/idp/connect/token"): [TOKEN, FakeResp(200, {"access_token": "tok2", "expires_in": 3600})],
                         ("GET", "/api/rest/v1/cameras"): [FakeResp(401, {}), CAMERAS]})
        cams = self.run_async(client(s).async_cameras())
        self.assertEqual(len(cams), 1)
    def test_alarms_unsupported_essential(self):
        s = FakeSession({("POST", "/idp/connect/token"): TOKEN,
                         ("GET", "/api/rest/v1/alarms"): FakeResp(404, {})})
        supported, counts = self.run_async(client(s).async_alarm_counts())
        self.assertFalse(supported); self.assertEqual(counts, {})
    def test_validate(self):
        s = FakeSession({("POST", "/idp/connect/token"): TOKEN,
                         ("GET", "/api/rest/v1/cameras"): CAMERAS,
                         ("GET", "/api/rest/v1/sites"): FakeResp(200, {"data": [{"id": "site-1"}]}),
                         ("GET", "/api/rest/v1/eventTypes"): FakeResp(200, {"data": [{"id": "et1", "displayName": "Motion Started"}]}),
                         ("GET", "/api/rest/v1/alarms"): FakeResp(200, {"data": []})})
        info = self.run_async(client(s).async_validate())
        self.assertEqual(info["camera_count"], 1)
        self.assertEqual(info["site_id"], "site-1")
        self.assertEqual(info["system_id"], "site:site-1")
        self.assertTrue(info["alarms_supported"])
        self.assertTrue(info["websocket_connected"])
    def test_ptz_goto(self):
        s = FakeSession({("POST", "/idp/connect/token"): TOKEN,
                         ("POST", "/ptzPresets/preset-1"): FakeResp(204, None)})
        self.run_async(client(s).async_goto_ptz_preset("cam-1", "preset-1"))
    def test_urls(self):
        c = client(FakeSession({}))
        self.assertEqual(c.base_url, "https://192.168.1.10:443")
        self.assertEqual(c.ws_url, "wss://192.168.1.10:443/api/ws/events/v1")

if __name__ == "__main__":
    unittest.main()
