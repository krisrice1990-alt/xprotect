import unittest
from _load import load
p = load("protocol")

CAMERAS = {"data": [
    {"id": "cam-1", "displayName": "Front Door", "enabled": True, "parent": {"id": "hw-1"}},
    {"id": "cam-2", "name": "Yard", "enabled": "false"},
    {"displayName": "No id"},
]}
EVENT_TYPES = {"data": [
    {"id": "et-motion-start", "displayName": "Motion Started"},
    {"id": "et-motion-stop", "displayName": "Motion Stopped"},
    {"id": "et-motion-hw", "displayName": "Motion Started (HW)"},
    {"id": "et-comm-err", "displayName": "Communication Error (Device)"},
    {"id": "et-comm-start", "displayName": "Communication Started (Device)"},
    {"id": "et-other", "displayName": "Live Client Feed Requested"},
]}

def ev(type_id, source="cameras/cam-1", eid="e1"):
    return {"specversion": "1.0", "type": type_id, "source": source, "id": eid,
            "time": "2026-12-12T02:00:00Z", "data": {}}

class TestParsing(unittest.TestCase):
    def test_cameras(self):
        cams = p.parse_cameras(CAMERAS)
        self.assertEqual([c.id for c in cams], ["cam-1", "cam-2"])
        self.assertEqual(cams[0].name, "Front Door")
        self.assertEqual(cams[0].hardware_id, "hw-1")
        self.assertFalse(cams[1].enabled)
    def test_cameras_bare_list_and_garbage(self):
        self.assertEqual(len(p.parse_cameras([{"id": "x", "name": "X"}])), 1)
        self.assertEqual(p.parse_cameras(None), [])
        self.assertEqual(p.parse_cameras({"nope": 1}), [])
    def test_site_id(self):
        self.assertEqual(p.parse_site_id({"data": [{"id": "site-9"}]}), "site-9")
        self.assertIsNone(p.parse_site_id({"data": []}))
    def test_event_type_classification(self):
        types = p.parse_event_types(EVENT_TYPES)
        self.assertEqual(types["et-motion-start"]["kind"], p.KIND_MOTION_STARTED)
        self.assertEqual(types["et-motion-stop"]["kind"], p.KIND_MOTION_STOPPED)
        self.assertEqual(types["et-motion-hw"]["kind"], p.KIND_MOTION_STARTED)
        self.assertEqual(types["et-comm-err"]["kind"], p.KIND_COMM_ERROR)
        self.assertEqual(types["et-comm-start"]["kind"], p.KIND_COMM_STARTED)
        self.assertEqual(types["et-other"]["kind"], p.KIND_OTHER)
    def test_extract_events_wrapped_and_single(self):
        types = p.parse_event_types(EVENT_TYPES)
        events = p.extract_events({"events": [ev("et-motion-start")]}, types)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].kind, p.KIND_MOTION_STARTED)
        self.assertEqual(events[0].source_id, "cam-1")
        self.assertEqual(events[0].resource_type, "cameras")
        single = p.extract_events(ev("et-comm-err"), types)
        self.assertEqual(single[0].kind, p.KIND_COMM_ERROR)
        self.assertEqual(p.extract_events({"commandId": 1, "status": 201}, types), [])
    def test_bus_payload_no_secrets(self):
        types = p.parse_event_types(EVENT_TYPES)
        payload = p.extract_events({"events": [ev("et-motion-start")]}, types)[0].as_bus_payload("entry1")
        self.assertEqual(payload["kind"], "motion_started")
        self.assertNotIn("password", str(payload).lower())

class TestTracker(unittest.TestCase):
    def setUp(self):
        self.types = p.parse_event_types(EVENT_TYPES)
        self.tracker = p.StateTracker(motion_off_delay=30)
    def apply(self, type_id, now=100.0, source="cameras/cam-1"):
        event = p.extract_events({"events": [ev(type_id, source)]}, self.types)[0]
        return self.tracker.apply(event, now)
    def test_motion_on_off(self):
        self.assertTrue(self.apply("et-motion-start"))
        self.assertTrue(self.tracker.cameras["cam-1"].motion)
        self.assertTrue(self.tracker.cameras["cam-1"].online)
        self.assertTrue(self.apply("et-motion-stop", now=110.0))
        self.assertFalse(self.tracker.cameras["cam-1"].motion)
    def test_motion_auto_off(self):
        self.apply("et-motion-start", now=100.0)
        self.assertEqual(self.tracker.expire_motion(129.0), [])
        self.assertEqual(self.tracker.expire_motion(131.0), ["cam-1"])
        self.assertFalse(self.tracker.cameras["cam-1"].motion)
    def test_comm_lost_and_restored(self):
        self.apply("et-motion-start")
        self.apply("et-comm-err", now=105.0)
        state = self.tracker.cameras["cam-1"]
        self.assertFalse(state.online)
        self.assertFalse(state.motion)
        self.apply("et-comm-start", now=120.0)
        self.assertTrue(state.online)
    def test_unknown_stays_unknown(self):
        self.assertNotIn("cam-9", self.tracker.cameras)
    def test_alarm_counts(self):
        self.tracker.set_alarm_counts({"cam-1": 2})
        self.assertTrue(self.tracker.cameras["cam-1"].alarm)
        self.tracker.set_alarm_counts({})
        self.assertFalse(self.tracker.cameras["cam-1"].alarm)

class TestAlarmsAndBackoff(unittest.TestCase):
    def test_parse_alarm_counts(self):
        payload = {"data": [
            {"id": "a1", "sourceId": "cam-1", "state": "new"},
            {"id": "a2", "source": "cameras/cam-1", "state": "acknowledged"},
            {"id": "a3", "source": {"id": "cam-2"}, "state": "closed"},
            {"id": "a4"},
        ]}
        self.assertEqual(p.parse_alarm_counts(payload), {"cam-1": 2})
    def test_alarms_supported(self):
        self.assertTrue(p.alarms_supported(200))
        self.assertFalse(p.alarms_supported(404))
        self.assertFalse(p.alarms_supported(403))
        self.assertFalse(p.alarms_supported(None))
    def test_backoff(self):
        self.assertEqual(p.backoff_delay(0), 1)
        self.assertEqual(p.backoff_delay(1), 1)
        self.assertEqual(p.backoff_delay(2), 2)
        self.assertEqual(p.backoff_delay(3), 4)
        self.assertEqual(p.backoff_delay(99), 300)
    def test_scrub(self):
        self.assertEqual(p.scrub("host 10.0.0.5 pw hunter2", ["10.0.0.5", "hunter2"]),
                         "host **REDACTED** pw **REDACTED**")
        self.assertIsNone(p.scrub(None, ["x"]))
    def test_subscription(self):
        filters = p.subscription_filters()
        self.assertEqual(filters[0]["resourceTypes"], ["cameras", "microphones", "speakers", "metadata", "inputs", "outputs"])

if __name__ == "__main__":
    unittest.main()
