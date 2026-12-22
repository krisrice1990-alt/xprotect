"""v0.3.0 coverage: playback, microphone audio session fields, PTZ
data-channel messages, recorded JPEG, GIS, codec detection.

Offline fakes only - no real XProtect server was used. Mocked
testing proves request/response handling, not gateway behaviour.
"""
import asyncio, base64, json, unittest
from _load import load
const = load("const"); p = load("protocol"); api = load("api")
from test_api import FakeResp, FakeSession, TOKEN, client

JPEG = b"\xff\xd8\xff\xe0fake-jpeg\xff\xd9"


class RawResp(FakeResp):
    def __init__(self, status, body):
        self.status, self._payload, self._body = status, None, body
        self.content_length = len(body)


class TestPlayback(unittest.TestCase):
    def test_speed_validation(self):
        self.assertEqual(p.PlaybackSettings(speed=1).validated_speed(), 1.0)
        self.assertEqual(p.PlaybackSettings(speed=32).validated_speed(), 32.0)
        for bad in (0, -1, 33):
            with self.assertRaises(ValueError):
                p.PlaybackSettings(speed=bad).validated_speed()

    def test_session_kwargs(self):
        settings = p.PlaybackSettings(
            start_iso="2026-12-21T10:00:00+00:00", speed=2.0, skip_gaps=True
        )
        self.assertEqual(
            settings.session_kwargs('2026-12-21T09:00:00+00:00'),
            {
                "playback_time": "2026-12-21T10:00:00+00:00",
                "speed": 2.0,
                "skip_gaps": True,
            },
        )

    def test_parse_start_naive_is_utc(self):
        self.assertEqual(
            p.parse_playback_start("2026-12-21 10:00:00"),
            "2026-12-21T10:00:00+00:00",
        )
        with self.assertRaises(ValueError):
            p.parse_playback_start("not a time")

    def test_playback_session_body(self):
        session = FakeSession({
            ("POST", "/idp/connect/token"): TOKEN,
            ("POST", "/api/rest/v1/webRTC/session"): FakeResp(201, {
                "sessionId": "s1", "offerSDP": "v=0...",
                "iceServers": [{"url": "turn:x", "userName": "u",
                                "credential": "c"}],
            }),
        })
        result = asyncio.run(client(session).async_webrtc_create_session_full(
            "cam-1", playback_time="2026-12-21T10:00:00+00:00",
            speed=2.0, skip_gaps=True,
        ))
        self.assertEqual(result[0], "s1")
        self.assertEqual(result[2][0]["url"], "turn:x")
        body = session.kwargs[-1]["json"]
        self.assertEqual(body["deviceId"], "cam-1")
        self.assertEqual(body["playbackTimeNode"], {
            "playbackTime": "2026-12-21T10:00:00+00:00",
            "skipGaps": True, "speed": 2.0,
        })

    def test_microphone_session_body(self):
        session = FakeSession({
            ("POST", "/idp/connect/token"): TOKEN,
            ("POST", "/api/rest/v1/webRTC/session"): FakeResp(201, {
                "sessionId": "s2", "offerSDP": "v=0...",
            }),
        })
        asyncio.run(client(session).async_webrtc_create_session(
            "mic-1", include_audio=True
        ))
        body = session.kwargs[-1]["json"]
        self.assertEqual(body, {"deviceId": "mic-1", "includeAudio": True})


class TestPtzMessages(unittest.TestCase):
    def test_move_start_envelope(self):
        msg = p.ptz_move_start_message(pan=1, tilt=-1, zoom=0, pan_speed=0.5)
        self.assertEqual(msg["ApiVersion"], "1.0")
        self.assertEqual(msg["type"], "request")
        self.assertEqual(msg["method"], "ptzMoveStart")
        self.assertEqual(msg["params"]["pan"], 1)
        self.assertEqual(msg["params"]["tilt"], -1)
        self.assertEqual(msg["params"]["panSpeed"], 0.5)

    def test_move_start_validation(self):
        with self.assertRaises(ValueError):
            p.ptz_move_start_message(pan=2)
        with self.assertRaises(ValueError):
            p.ptz_move_start_message(pan_speed=1.5)
        with self.assertRaises(ValueError):
            p.ptz_move_start_message()  # no movement

    def test_move_stop_and_step(self):
        self.assertEqual(
            p.ptz_move_stop_message()["method"], "ptzMoveStop")
        msg = p.ptz_move_message("zoomIn")
        self.assertEqual(msg["params"], {"direction": "zoomIn"})
        with self.assertRaises(ValueError):
            p.ptz_move_message("sideways")

    def test_response_parse_both_casings(self):
        ok = p.parse_ptz_response(json.dumps({
            "ApiVersion": "1.0", "type": "response",
            "method": "ptzMove", "success": True, "data": [],
        }))
        self.assertTrue(ok["success"])
        err = p.parse_ptz_response(json.dumps({
            "apiVersion": "1.0", "type": "response",
            "method": "ptzMove", "success": False,
            "error": {"code": 1, "message": "no"},
        }))
        self.assertFalse(err["success"])
        self.assertIsNone(p.parse_ptz_response("not json"))


class TestRecordedJpeg(unittest.TestCase):
    def _run(self, resp):
        session = FakeSession({
            ("POST", "/idp/connect/token"): TOKEN,
            ("POST", "/api/rest/v1/cameras/cam-1"): resp,
        })
        result = asyncio.run(client(session).async_camera_snapshot_at(
            "cam-1", "2026-12-21T10:00:00+00:00"))
        return result, session.kwargs[-1]

    def test_raw_jpeg_and_request(self):
        result, call = self._run(RawResp(200, JPEG))
        self.assertEqual(result, JPEG)
        self.assertEqual(call["json"], {"timeStamp": "2026-12-21T10:00:00+00:00"})
        self.assertEqual(call["params"], {"task": "JpegGet"})

    def test_base64_envelope(self):
        payload = {"data": {"image": base64.b64encode(JPEG).decode()}}
        result, _call = self._run(FakeResp(200, payload))
        self.assertEqual(result, JPEG)

    def test_older_gateway_none(self):
        result, _call = self._run(FakeResp(404, {"error": "no task"}))
        self.assertIsNone(result)


class TestGis(unittest.TestCase):
    def test_point_lon_first(self):
        self.assertEqual(
            p.parse_gis_point("POINT (-57.5 49.1)"), (49.1, -57.5))

    def test_point_empty_and_bad(self):
        for value in ("POINT EMPTY", "", None, "POINT (999 999)",
                      "POINT (abc def)", 42):
            self.assertIsNone(p.parse_gis_point(value))

    def test_fields_string_numerics(self):
        gis = p.parse_gis_fields({
            "gisPoint": "POINT (-57.5 49.1)",
            "coverageDirection": "0.25",
            "coverageFieldOfView": "0.5",
            "coverageDepth": "30",
        })
        self.assertEqual(gis["latitude"], 49.1)
        self.assertEqual(gis["longitude"], -57.5)
        self.assertEqual(gis["coverage_direction"], 0.25)
        self.assertEqual(gis["coverage_depth"], 30.0)

    def test_unset_is_absent_not_zero(self):
        self.assertEqual(p.parse_gis_fields({"gisPoint": "POINT EMPTY"}), {})


class TestCodecs(unittest.TestCase):
    def test_sdp_codecs(self):
        sdp = (
            "v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96 97\r\n"
            "a=rtpmap:96 H264/90000\r\na=rtpmap:97 rtx/90000\r\n"
            "m=audio 9 UDP/TLS/RTP/SAVPF 111\r\n"
            "a=rtpmap:111 opus/48000/2\r\n"
        )
        self.assertEqual(p.sdp_video_codecs(sdp), ["H264"])
        self.assertEqual(p.sdp_video_codecs("v=0\r\n"), [])

    def test_unwrap_json_sdp(self):
        self.assertEqual(p.unwrap_webrtc_sdp(json.dumps("v=0...")), "v=0...")
        self.assertEqual(p.unwrap_webrtc_sdp("v=0..."), "v=0...")

    def test_settings_codecs(self):
        self.assertEqual(
            p.parse_stream_codecs({"stream": [
                {"codec": "h264"}, {"codec": "jpeg"}, {"codec": "h264"},
            ]}),
            ["H264", "JPEG"],
        )
        self.assertEqual(p.parse_stream_codecs({}), [])
        self.assertEqual(p.parse_stream_codecs(None), [])


class TestVersion(unittest.TestCase):
    def test_manifest_matches_const(self):
        import pathlib
        root = pathlib.Path(__file__).resolve().parent.parent
        manifest = json.loads(
            (root / "custom_components/xprotect/manifest.json").read_text())
        self.assertEqual(manifest["version"], const.VERSION)
        self.assertEqual(manifest["version"], "0.3.3")


if __name__ == "__main__":
    unittest.main()
