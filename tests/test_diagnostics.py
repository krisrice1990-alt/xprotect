import json, unittest
from _load import load
load("const"); load("protocol")
diag = load("diagnostics")

class TestDiagnostics(unittest.TestCase):
    def test_redaction(self):
        payload = diag.build_diagnostics_payload(
            home_assistant_version="2026.12.0",
            config_data={"host": "192.168.1.10", "port": 443,
                          "username": "hauser", "password": "secretpw",
                          "use_ssl": True, "verify_ssl": False},
            config_options={"scan_interval": 300},
            snapshot={"camera_count": 2, "alarms_supported": False,
                      "websocket_connected": True,
                      "last_error": "failed for hauser at 192.168.1.10 pw secretpw"},
        )
        text = json.dumps(payload)
        for secret in ("192.168.1.10", "hauser", "secretpw"):
            self.assertNotIn(secret, text)
        self.assertEqual(payload["config_entry"]["data"]["port"], 443)
        self.assertEqual(payload["connection"]["camera_count"], 2)
    def test_empty_snapshot(self):
        payload = diag.build_diagnostics_payload(
            home_assistant_version=None, config_data={}, config_options={}, snapshot={})
        self.assertEqual(payload["integration"]["domain"], "xprotect")

if __name__ == "__main__":
    unittest.main()
