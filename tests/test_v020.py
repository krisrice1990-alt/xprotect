"""v0.2.0 coverage: devices, outputs, PTZ, events, alarms, bookmarks,
evidence locks, WebRTC signaling + SDP bridge. Offline fakes only."""
import asyncio, json, unittest
from _load import load
load("const"); p = load("protocol"); api = load("api")
from test_api import FakeResp, FakeSession, TOKEN, client


class TestDevices(unittest.TestCase):
    def test_parse_all_channel_types_array_key(self):
        for resource in ("microphones", "speakers", "metadata", "inputs", "outputs"):
            payload = {"array": [{"id": "Dev-1", "displayName": "Thing", "enabled": True,
                                  "relations": {"parent": {"id": "hw-1"}}}]}
            devices = p.parse_devices(payload, resource)
            self.assertEqual(len(devices), 1)
            self.assertEqual(devices[0].resource_type, resource)
            self.assertEqual(devices[0].hardware_id, "hw-1")

    def test_input_output_recording_kinds(self):
        types = p.parse_event_types({"array": [
            {"id": "1", "displayName": "Input Activated"},
            {"id": "2", "displayName": "Input Deactivated"},
            {"id": "3", "displayName": "Output Activated"},
            {"id": "4", "displayName": "Recording Started"},
            {"id": "5", "displayName": "Recording Stopped"},
        ]})
        self.assertEqual(types["1"]["kind"], p.KIND_INPUT_ACTIVATED)
        self.assertEqual(types["2"]["kind"], p.KIND_INPUT_DEACTIVATED)
        self.assertEqual(types["3"]["kind"], p.KIND_OUTPUT_ACTIVATED)
        self.assertEqual(types["4"]["kind"], p.KIND_RECORDING_STARTED)
        self.assertEqual(types["5"]["kind"], p.KIND_RECORDING_STOPPED)

    def test_tracker_device_state(self):
        types = p.parse_event_types({"array": [
            {"id": "1", "displayName": "Input Activated"},
            {"id": "2", "displayName": "Communication Error (Device)"},
        ]})
        tracker = p.StateTracker()
        ev = p.extract_events({"events": [
            {"type": "1", "source": "inputs/in-1", "id": "e1"}]}, types)[0]
        self.assertTrue(tracker.apply(ev, 100.0))
        state = tracker.device_state("inputs", "in-1")
        self.assertTrue(state.active); self.assertTrue(state.online)
        ev = p.extract_events({"events": [
            {"type": "2", "source": "inputs/in-1", "id": "e2"}]}, types)[0]
        tracker.apply(ev, 101.0)
        self.assertFalse(state.online); self.assertFalse(state.active)


class TestAlarmsEventsParsing(unittest.TestCase):
    def test_parse_alarms_and_open_count(self):
        alarms = p.parse_alarms({"array": [
            {"id": "a1", "name": "Door", "message": "opened", "state": "new",
             "priority": "high", "time": "2026-12-21T10:00:00Z", "source": "cam-1"},
            {"id": "a2", "name": "Old", "state": "closed",
             "time": "2026-12-20T10:00:00Z", "source": "cam-1"},
        ]})
        self.assertEqual(alarms[0]["id"], "a1")  # newest first
        self.assertEqual(alarms[0]["source_id"], "cam-1")
        self.assertEqual(p.open_alarm_count(alarms), 1)

    def test_user_defined_events_filters_defaults(self):
        payload = {"array": [
            {"id": "85867627-b287-4439-9e55-a63701e1715b", "displayName": "Built in"},
            {"id": "evt-1", "displayName": "Open gate"},
        ]}
        events = p.parse_user_defined_events(payload)
        self.assertEqual(events, [{"id": "evt-1", "name": "Open gate"}])

    def test_resolve_named_id(self):
        items = [{"id": "s1", "name": "In progress"}, {"id": "s2", "name": "Closed"}]
        self.assertEqual(p.resolve_named_id(items, "in progress"), "s1")
        self.assertEqual(p.resolve_named_id(items, "S2"), "s2")
        self.assertIsNone(p.resolve_named_id(items, "nope"))

    def test_ptz_position(self):
        self.assertEqual(
            p.parse_ptz_position({"data": {"pan": 0.5, "tilt": -0.25, "zoom": 1}}),
            {"pan": 0.5, "tilt": -0.25, "zoom": 1.0})
        self.assertIsNone(p.parse_ptz_position({"data": {"pan": 0.5}}))


OFFER = (
    "v=0\r\no=- 1 2 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n"
    "a=group:BUNDLE 0 1\r\n"
    "m=video 9 UDP/TLS/RTP/SAVPF 96\r\na=mid:0\r\na=setup:actpass\r\n"
    "a=ice-ufrag:GATE\r\na=ice-pwd:gatewaypasswordgatewaypass\r\n"
    "a=fingerprint:sha-256 AA:BB\r\na=sendonly\r\na=rtpmap:96 H264/90000\r\n"
    "a=candidate:1 1 udp 1 192.168.1.5 5000 typ host\r\n"
    "m=audio 9 UDP/TLS/RTP/SAVPF 111\r\na=mid:1\r\na=setup:actpass\r\n"
    "a=ice-ufrag:GATE\r\na=sendonly\r\na=rtpmap:111 opus/48000/2\r\n"
)
BROWSER_OFFER = OFFER.replace("GATE", "BROW").replace("sendonly", "recvonly")


class TestSdpBridge(unittest.TestCase):
    def test_answer_to_frontend_uses_gateway_params(self):
        answer = p.sdp_answer_from_offer(OFFER, BROWSER_OFFER, setup="active")
        self.assertIn("a=ice-ufrag:GATE", answer)
        self.assertIn("a=setup:active", answer)
        self.assertIn("a=sendonly", answer)
        self.assertNotIn("a=candidate:", answer)  # trickle separately
        self.assertNotIn("actpass", answer)

    def test_answer_to_gateway_uses_browser_params(self):
        answer = p.sdp_answer_from_offer(BROWSER_OFFER, OFFER, setup="passive")
        self.assertIn("a=ice-ufrag:BROW", answer)
        self.assertIn("a=setup:passive", answer)
        self.assertIn("a=recvonly", answer)

    def test_mid_remap_and_rejected_padding(self):
        other = BROWSER_OFFER.replace("a=mid:0", "a=mid:video").replace(
            "a=mid:1", "a=mid:audio").replace("BUNDLE 0 1", "BUNDLE video audio")
        answer = p.sdp_answer_from_offer(OFFER, other, setup="active")
        self.assertIn("a=mid:video", answer)
        self.assertIn("a=group:BUNDLE video audio", answer)


class TestApiV020(unittest.TestCase):
    def run_async(self, coro): return asyncio.run(coro)

    def session(self, routes):
        base = {("POST", "/idp/connect/token"): TOKEN}
        base.update(routes)
        return FakeSession(base)

    def test_devices_feature_detect(self):
        s = self.session({
            ("GET", "/api/rest/v1/inputEvents"): FakeResp(200, {"array": [
                {"id": "in-1", "displayName": "Door"}]}),
            ("GET", "/api/rest/v1/outputs"): FakeResp(404, {}),
        })
        c = client(s)
        supported, devices = self.run_async(c.async_devices("inputs"))
        self.assertTrue(supported); self.assertEqual(devices[0].name, "Door")
        supported, devices = self.run_async(c.async_devices("outputs"))
        self.assertFalse(supported); self.assertEqual(devices, [])

    def test_output_tasks(self):
        s = self.session({("POST", "/api/rest/v1/outputs/out-1"): FakeResp(204, None)})
        c = client(s)
        for task in ("Activate", "Deactivate", "Trigger"):
            self.run_async(c.async_output_task("out-1", task))
        params = [kw.get("params") for kw in s.kwargs if kw.get("params")]
        self.assertEqual([q["task"] for q in params],
                         ["Activate", "Deactivate", "Trigger"])
        with self.assertRaises(api.XProtectGatewayError):
            self.run_async(c.async_output_task("out-1", "Explode"))

    def test_ptz_absolute(self):
        s = self.session({
            ("POST", "/api/rest/v1/cameras/cam-1"): [
                FakeResp(200, {"data": {"pan": 0.1, "tilt": 0.2, "zoom": 0.3}}),
                FakeResp(204, None)],
        })
        c = client(s)
        pos = self.run_async(c.async_ptz_absolute_position("cam-1"))
        self.assertEqual(pos, {"pan": 0.1, "tilt": 0.2, "zoom": 0.3})
        self.run_async(c.async_set_ptz_absolute_position("cam-1", 0.1, 0.2, 0.3))
        bodies = [kw.get("json") for kw in s.kwargs if kw.get("json")]
        self.assertEqual(bodies[-1], {"pan": 0.1, "tilt": 0.2, "zoom": 0.3, "allowRepeats": True})

    def test_trigger_event_and_stored(self):
        s = self.session({
            ("POST", "/api/rest/v1/events"): FakeResp(202, {"data": {"id": "e1"}}),
            ("GET", "/api/rest/v1/events"): FakeResp(200, {"array": [{"id": "e1"}]}),
        })
        c = client(s)
        self.run_async(c.async_trigger_event("evt-1"))
        bodies = [kw.get("json") for kw in s.kwargs if kw.get("json")]
        self.assertEqual(bodies[-1], {"type": "evt-1"})
        events = self.run_async(c.async_stored_events())
        self.assertEqual(events, [{"id": "e1"}])

    def test_alarm_update_and_trigger(self):
        s = self.session({
            ("PATCH", "/api/rest/v1/alarms/a1"): FakeResp(202, {"data": {}}),
            ("POST", "/api/rest/v1/alarms"): FakeResp(202, {"data": {"id": "a9"}}),
        })
        c = client(s)
        self.run_async(c.async_update_alarm("a1", state_id="s1", priority_id="p1"))
        bodies = [kw.get("json") for kw in s.kwargs if kw.get("json")]
        self.assertEqual(bodies[-1], {"state": "s1", "priority": "p1", "comment": None, "assignedTo.displayName": None, "reasonForClosing": None})
        alarm = self.run_async(c.async_trigger_alarm(
            name="Door", message="opened", source_id="cam-1"))
        self.assertEqual(alarm["id"], "a9")
        bodies = [kw.get("json") for kw in s.kwargs if kw.get("json")]
        self.assertEqual(bodies[-1],
                         {"name": "Door", "message": "opened", "source": "cam-1"})

    def test_bookmark_and_evidence_lock_bodies(self):
        s = self.session({
            ("POST", "/api/rest/v1/bookmarks"): FakeResp(200, {"array": []}),
            ("POST", "/api/rest/v1/evidenceLocks"): FakeResp(200, {"array": []}),
        })
        c = client(s)
        self.run_async(c.async_create_bookmark(
            camera_id="cam-1", header="Incident", description=None,
            time_begin="2026-12-21T10:00:00Z",
            time_triggered="2026-12-21T10:01:00Z",
            time_end="2026-12-21T10:02:00Z"))
        self.run_async(c.async_create_evidence_lock(
            camera_id="cam-1", header="Incident", description="keep",
            start_time="2026-12-21T10:00:00Z", tag_time="2026-12-21T10:01:00Z",
            end_time="2026-12-21T10:02:00Z"))
        bodies = [kw.get("json") for kw in s.kwargs if kw.get("json")]
        self.assertEqual(bodies[0]["devicePath"], {"type": "cameras", "id": "cam-1"})
        self.assertEqual(bodies[0]["timeTriggered"], "2026-12-21T10:01:00Z")
        self.assertEqual(bodies[1]["devicePaths"], [{"type": "cameras", "id": "cam-1"}])
        self.assertEqual(bodies[1]["tagTime"], "2026-12-21T10:01:00Z")

    def test_bookmark_edition_error_plain(self):
        s = self.session({("POST", "/api/rest/v1/bookmarks"): FakeResp(403, {})})
        with self.assertRaises(api.XProtectGatewayError) as ctx:
            self.run_async(client(s).async_create_bookmark(
                camera_id="cam-1", header="x", description=None,
                time_begin="t", time_triggered="t", time_end="t"))
        self.assertIn("Professional+", str(ctx.exception))

    def test_webrtc_signaling(self):
        s = self.session({
            ("POST", "/api/rest/v1/webRTC/session"): FakeResp(
                200, {"sessionId": "sess-9", "offerSDP": OFFER}),
            ("PATCH", "/api/rest/v1/webRTC/session/sess-9"): FakeResp(200, {}),
            ("POST", "/api/rest/v1/webRTC/iceCandidates/sess-9"): FakeResp(200, {}),
            ("GET", "/api/rest/v1/webRTC/iceCandidates/sess-9"): FakeResp(
                200, {"candidates": [json.dumps(
                    {"candidate": "candidate:1 1 udp 1 192.168.1.5 5000 typ host",
                     "sdpMLineIndex": 0})]}),
        })
        c = client(s)
        session_id, offer = self.run_async(
            c.async_webrtc_create_session("cam-1", include_audio=True))
        self.assertEqual(session_id, "sess-9"); self.assertEqual(offer, OFFER)
        bodies = [kw.get("json") for kw in s.kwargs if kw.get("json")]
        self.assertEqual(bodies[-1]["deviceId"], "cam-1")
        self.assertTrue(bodies[-1]["includeAudio"])
        self.run_async(c.async_webrtc_send_answer("sess-9", "answer-sdp"))
        bodies = [kw.get("json") for kw in s.kwargs if kw.get("json")]
        self.assertEqual(bodies[-1], {"answerSDP": "answer-sdp"})
        self.run_async(c.async_webrtc_send_candidates("sess-9", ["cand"]))
        candidates = self.run_async(c.async_webrtc_get_candidates("sess-9"))
        self.assertEqual(len(candidates), 1)


if __name__ == "__main__":
    unittest.main()



class RawResp(FakeResp):
    def __init__(self, status, body):
        super().__init__(status, None)
        self._body = body


class TestSnapshotAndEndpoints(unittest.TestCase):
    def run_async(self, coro): return asyncio.run(coro)

    def session(self, routes):
        base = {("POST", "/idp/connect/token"): TOKEN}
        base.update(routes)
        return FakeSession(base)

    def test_input_events_endpoint(self):
        s = self.session({("GET", "/api/rest/v1/inputEvents"): FakeResp(
            200, {"array": [{"id": "i1", "displayName": "Door"}]})})
        supported, devices = self.run_async(client(s).async_devices("inputs"))
        self.assertTrue(supported)
        self.assertEqual(devices[0].id, "i1")
        self.assertTrue(any(url.endswith("/inputEvents") for _, url in s.calls))

    def test_snapshot_raw_jpeg(self):
        s = self.session({("POST", "/api/rest/v1/cameras/cam1"):
                          RawResp(200, b"\xff\xd8\xff\xe0jpegdata")})
        image = self.run_async(
            client(s).async_camera_snapshot("cam1", width=640, height=480))
        self.assertTrue(image.startswith(b"\xff\xd8"))
        self.assertTrue(any(kw.get("params") == {"task": "JpegGetLive"}
                            for kw in s.kwargs))

    def test_snapshot_unsupported_returns_none(self):
        s = self.session({})
        self.assertIsNone(
            self.run_async(client(s).async_camera_snapshot("cam1")))
