import asyncio, unittest
from _load import load
load("const"); load("protocol")
api = load("api")

class FakeResp:
    def __init__(self, status, payload):
        self.status, self._payload = status, payload
    async def __aenter__(self): return self
    async def __aexit__(self, *a): return False
    async def json(self, content_type=None): return self._payload

class FakeSession:
    """Routes by (method, url-suffix); records calls."""
    def __init__(self, routes):
        self.routes, self.calls = routes, []
    def _match(self, method, url):
        self.calls.append((method, url))
        for (m, suffix), resp in self.routes.items():
            if m == method and url.endswith(suffix):
                if isinstance(resp, list):
                    return resp.pop(0) if len(resp) > 1 else resp[0]
                return resp
        return FakeResp(404, {})
    def post(self, url, **kw): return self._match("POST", url)
    def request(self, method, url, **kw): return self._match(method, url)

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
                         ("GET", "/api/rest/v1/alarms"): FakeResp(200, {"data": []})})
        info = self.run_async(client(s).async_validate())
        self.assertEqual(info, {"camera_count": 1, "site_id": "site-1", "alarms_supported": True})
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
