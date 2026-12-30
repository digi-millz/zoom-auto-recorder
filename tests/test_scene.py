"""OBS scene bootstrap tests — a fake obs-websocket server, no OBS required."""

from __future__ import annotations

import unittest

import platforms
import scene
from window_manager import WindowInfo


class FakeResponse:
    def __init__(self, datain: dict | None = None, status: bool = True) -> None:
        self.datain = datain or {}
        self.status = status


class FakeOBS:
    """Just enough of obs-websocket v5 to exercise scene.prepare()."""

    def __init__(self, audio_inputs: tuple[str, ...] = ("Desktop Audio", "Mic/Aux")) -> None:
        self.scenes: list[str] = []
        self.inputs: dict[str, str] = {}
        self.items: dict[str, list[str]] = {}
        self.calls: list[tuple[str, dict]] = []
        self.audio_inputs = set(audio_inputs)
        self.muted: dict[str, bool] = {}
        self.enabled: dict[tuple[str, int], bool] = {}
        self.settings: dict[str, dict] = {}
        self.live_scene: str | None = None
        # The shapes OBS 33.0.3 reports for monitor_capture: an opaque id plus a name that embeds geometry.
        self.monitors: list[dict] = [
            {"itemName": "[Select a display to capture]", "itemValue": "DUMMY"},
            {"itemName": "DELL E2414H: 1920x1080 @ 0,0 (Primary Monitor)", "itemValue": "MON-PRIMARY"},
            {"itemName": "DELL S2415H: 1920x1080 @ -828,-1080", "itemValue": "MON-ABOVE"},
        ]

    def __call__(self, request):
        name = type(request).__name__
        payload = request.data()
        self.calls.append((name, payload))
        if name == "GetSceneList":
            return FakeResponse(
                {
                    "scenes": [{"sceneName": s} for s in self.scenes],
                    "currentProgramSceneName": self.live_scene,
                }
            )
        if name == "SetCurrentProgramScene":
            self.live_scene = payload["sceneName"]
            return FakeResponse()
        if name == "CreateScene":
            self.scenes.append(payload["sceneName"])
            self.items.setdefault(payload["sceneName"], [])
            return FakeResponse()
        if name == "GetInputList":
            return FakeResponse(
                {"inputs": [{"inputName": n, "inputKind": k} for n, k in self.inputs.items()]}
            )
        if name == "CreateInput":
            self.inputs[payload["inputName"]] = payload["inputKind"]
            self.items.setdefault(payload["sceneName"], []).append(payload["inputName"])
            return FakeResponse()
        if name == "SetInputSettings":
            self.settings.setdefault(payload["inputName"], {}).update(payload["inputSettings"])
            return FakeResponse()
        if name == "GetInputPropertiesListPropertyItems":
            return FakeResponse({"propertyItems": list(self.monitors)})
        if name == "RemoveInput":
            self.inputs.pop(payload["inputName"], None)
            for sources in self.items.values():
                if payload["inputName"] in sources:
                    sources.remove(payload["inputName"])
            return FakeResponse()
        if name == "GetSceneItemList":
            return FakeResponse(
                {
                    "sceneItems": [
                        {"sourceName": source, "sceneItemId": index}
                        for index, source in enumerate(
                            self.items.get(payload["sceneName"], []), start=1
                        )
                    ]
                }
            )
        if name == "CreateSceneItem":
            self.items.setdefault(payload["sceneName"], []).append(payload["sourceName"])
            return FakeResponse()
        if name == "SetSceneItemEnabled":
            self.enabled[(payload["sceneName"], payload["sceneItemId"])] = bool(
                payload["sceneItemEnabled"]
            )
            return FakeResponse()
        if name == "SetInputMute":
            target = payload["inputName"]
            if target not in self.audio_inputs:
                return FakeResponse({"error": "no such input"}, status=False)
            self.muted[target] = bool(payload["inputMuted"])
            return FakeResponse()
        raise AssertionError(f"unexpected OBS request {name}")

    def names(self) -> list[str]:
        return [name for name, _ in self.calls]


WINDOW = WindowInfo(hwnd=0x10D34, pid=1234, title="Zoom Webinar",
                    cls="ConfMultiTabContentWndClass", visible=True, width=1550, height=830)


class CompositeValueTests(unittest.TestCase):
    def test_composite_is_title_class_exe(self) -> None:
        self.assertEqual(
            scene.composite(WINDOW), "Zoom Webinar:ConfMultiTabContentWndClass:Zoom.exe"
        )

    def test_window_settings_pin_dxgi_and_full_match(self) -> None:
        settings = scene.window_settings(WINDOW)
        self.assertEqual(settings["method"], 2, "WGC renders black for Zoom; DXGI is pinned")
        self.assertEqual(settings["priority"], 0, "the full title:class:exe value is required")
        self.assertEqual(settings["capture_mode"], "window")
        self.assertFalse(settings["cursor"])

    def test_audio_settings_target_the_zoom_window(self) -> None:
        self.assertEqual(
            scene.audio_settings(WINDOW),
            {"window": "Zoom Webinar:ConfMultiTabContentWndClass:Zoom.exe"},
        )


class PrepareTests(unittest.TestCase):
    def test_creates_scene_sources_and_items_on_empty_obs(self) -> None:
        obs = FakeOBS()
        result = scene.prepare(obs, WINDOW)
        self.assertEqual(result["scene"], scene.SCENE_NAME)
        self.assertIn(scene.SCENE_NAME, obs.scenes)
        self.assertEqual(obs.inputs[scene.WINDOW_SOURCE], scene.WINDOW_KIND)
        self.assertEqual(obs.inputs[scene.AUDIO_SOURCE], scene.AUDIO_KIND)
        self.assertIn(scene.WINDOW_SOURCE, obs.items[scene.SCENE_NAME])
        self.assertIn(scene.AUDIO_SOURCE, obs.items[scene.SCENE_NAME])

    def test_global_audio_is_muted_so_zoom_is_not_recorded_twice(self) -> None:
        # OBS mixes "Desktop Audio" into every scene; it already contains Zoom, so leaving it on doubles the
        # remote voices (heard as echo / double voice).
        obs = FakeOBS()
        result = scene.prepare(obs, WINDOW)
        self.assertEqual(obs.muted, {"Desktop Audio": True, "Mic/Aux": True})
        self.assertCountEqual(result["muted"], ["Desktop Audio", "Mic/Aux"])

    def test_deleted_global_device_is_not_an_error(self) -> None:
        obs = FakeOBS(audio_inputs=())
        result = scene.prepare(obs, WINDOW)
        self.assertEqual(result["muted"], [])

    def test_repointing_is_idempotent(self) -> None:
        obs = FakeOBS()
        scene.prepare(obs, WINDOW)
        obs.calls.clear()
        scene.prepare(obs, WINDOW)
        names = obs.names()
        self.assertNotIn("CreateScene", names)
        self.assertNotIn("CreateInput", names)
        self.assertNotIn("CreateSceneItem", names)
        self.assertEqual(names.count("SetInputSettings"), 2)

    def test_prepare_makes_its_own_scene_the_live_one(self) -> None:
        # OBS records the live scene, not the scene this app built. With the user's scene live, the recording was
        # the user's capture (black on this machine: luma 0 with it live, 255 for ours).
        obs = FakeOBS()
        obs.scenes.append("Zoom Meet")
        obs.live_scene = "Zoom Meet"
        scene.prepare(obs, WINDOW)
        self.assertEqual(obs.live_scene, scene.SCENE_NAME)

    def test_an_already_live_scene_is_not_switched_again(self) -> None:
        obs = FakeOBS()
        obs.live_scene = scene.SCENE_NAME
        obs.scenes.append(scene.SCENE_NAME)
        scene.prepare(obs, WINDOW)
        self.assertNotIn("SetCurrentProgramScene", obs.names())

    def test_title_change_updates_the_capture_target(self) -> None:
        obs = FakeOBS()
        scene.prepare(obs, WINDOW)
        obs.calls.clear()
        renamed = WindowInfo(hwnd=WINDOW.hwnd, pid=WINDOW.pid, title="Weekly sync",
                             cls=WINDOW.cls, visible=True, width=1550, height=830)
        scene.prepare(obs, renamed)
        window_updates = [
            payload["inputSettings"]
            for name, payload in obs.calls
            if name == "SetInputSettings" and payload["inputName"] == scene.WINDOW_SOURCE
        ]
        self.assertEqual(window_updates[-1]["window"], "Weekly sync:ConfMultiTabContentWndClass:Zoom.exe")

    def test_wrong_input_kind_is_a_loud_error(self) -> None:
        obs = FakeOBS()
        obs.inputs[scene.WINDOW_SOURCE] = "monitor_capture"
        with self.assertRaises(scene.SceneError):
            scene.prepare(obs, WINDOW)

    def test_rejected_request_raises(self) -> None:
        def call(request):
            return FakeResponse({"error": "no"}, status=False)

        with self.assertRaises(scene.SceneError):
            scene.prepare(call, WINDOW)


class MicrophoneTests(unittest.TestCase):
    def test_a_mic_entry_creates_the_microphone_and_turns_it_on(self) -> None:
        obs = FakeOBS()
        result = scene.prepare(obs, WINDOW, mic=True)
        self.assertEqual(obs.inputs[scene.MIC_SOURCE], scene.MIC_KIND)
        self.assertIn(scene.MIC_SOURCE, obs.items[scene.SCENE_NAME])
        self.assertEqual(result["mic"], "on")

    def test_remote_only_entries_leave_the_mic_alone(self) -> None:
        obs = FakeOBS()
        result = scene.prepare(obs, WINDOW)
        self.assertNotIn(scene.MIC_SOURCE, obs.inputs)
        self.assertEqual(result["mic"], "off")

    def test_turning_the_mic_off_disables_the_item_without_deleting_it(self) -> None:
        obs = FakeOBS()
        scene.prepare(obs, WINDOW, mic=True)
        result = scene.prepare(obs, WINDOW, mic=False)
        mic_id = obs.items[scene.SCENE_NAME].index(scene.MIC_SOURCE) + 1
        self.assertIn(scene.MIC_SOURCE, obs.inputs, "the OBS input must survive")
        self.assertIs(obs.enabled[(scene.SCENE_NAME, mic_id)], False)
        self.assertEqual(result["mic"], "off")

    def test_a_mic_input_with_the_wrong_kind_is_a_loud_error(self) -> None:
        obs = FakeOBS()
        obs.inputs[scene.MIC_SOURCE] = "wasapi_output_capture"
        with self.assertRaises(scene.SceneError):
            scene.prepare(obs, WINDOW, mic=True)


class CaptureProbeTests(unittest.TestCase):
    @staticmethod
    def _response(image) -> FakeResponse:
        import base64
        import io

        buffer = io.BytesIO()
        image.save(buffer, "PNG")
        data = "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()
        return FakeResponse({"imageData": data})

    def test_black_frame_is_reported_as_black(self) -> None:
        from PIL import Image

        def call(_request):
            return self._response(Image.new("RGB", (32, 32), (0, 0, 0)))

        self.assertEqual(scene.source_luma(call), 0)
        self.assertTrue(scene.looks_black(0))

    def test_picture_is_not_black(self) -> None:
        from PIL import Image

        def call(_request):
            return self._response(Image.new("RGB", (32, 32), (200, 200, 200)))

        luma = scene.source_luma(call)
        self.assertIsNotNone(luma)
        assert luma is not None
        self.assertGreater(luma, scene.BLACK_LUMA)
        self.assertFalse(scene.looks_black(luma))

    def test_missing_image_data_is_unknown_not_black(self) -> None:
        self.assertIsNone(scene.source_luma(lambda _request: FakeResponse({})))
        self.assertFalse(scene.looks_black(None), "unknown must never be treated as a failure")

    def test_a_failing_request_never_raises(self) -> None:
        def call(_request):
            raise RuntimeError("socket gone")

        self.assertIsNone(scene.source_luma(call))


if __name__ == "__main__":
    unittest.main()


class BrowserSceneTests(unittest.TestCase):
    """A browser recording is captured from the browser window and its own audio, under its own source names."""

    BROWSE = WindowInfo(
        hwnd=0x2222, pid=4321, title="Meet - abc-defg-hij",
        cls="Chrome_WidgetWin_1", visible=True, width=1600, height=900,
    )

    def test_the_window_value_names_the_browser_exe(self) -> None:
        self.assertEqual(
            scene.window_settings(self.BROWSE, "chrome.exe")["window"],
            "Meet - abc-defg-hij:Chrome_WidgetWin_1:chrome.exe",
        )
        self.assertEqual(
            scene.audio_settings(self.BROWSE, "msedge.exe"),
            {"window": "Meet - abc-defg-hij:Chrome_WidgetWin_1:msedge.exe"},
        )

    def test_platforms_do_not_share_scene_or_source_names(self) -> None:
        zoom = scene.names(platforms.ZOOM)
        demio = scene.names(platforms.DEMIO)
        self.assertEqual(zoom["window_source"], scene.WINDOW_SOURCE)
        self.assertNotEqual(zoom["scene"], demio["scene"])
        self.assertNotEqual(zoom["window_source"], demio["window_source"])
        self.assertNotEqual(zoom["audio_source"], demio["audio_source"])

    def test_prepare_creates_the_browser_scene_and_source(self) -> None:
        obsserver = FakeOBS()
        scene.prepare(
            obsserver, self.BROWSE, exe="chrome.exe",
            capture=platforms.CAPTURE_DISPLAY, rect=(0, 0, 1920, 1080), **scene.names(platforms.MEET),
        )
        self.assertIn("Google Meet recorder", obsserver.scenes)
        self.assertIn("Google Meet display", obsserver.inputs)
        self.assertNotIn("Google Meet audio", obsserver.inputs, "the application capture is silent on Chromium")


class MonitorChoiceTests(unittest.TestCase):
    MONITORS = [
        {"itemName": "[Select a display to capture]", "itemValue": "DUMMY"},
        {"itemName": "DELL E2414H: 1920x1080 @ 0,0 (Primary Monitor)", "itemValue": "MON-PRIMARY"},
        {"itemName": "DELL S2415H: 1920x1080 @ -828,-1080", "itemValue": "MON-ABOVE"},
    ]

    def test_the_monitor_under_the_window_wins(self) -> None:
        self.assertEqual(scene.monitor_choice(self.MONITORS, (100, 100, 900, 700)), "MON-PRIMARY")
        self.assertEqual(scene.monitor_choice(self.MONITORS, (-800, -1000, 0, -200)), "MON-ABOVE")

    def test_a_window_on_no_known_monitor_falls_back_to_primary(self) -> None:
        self.assertEqual(scene.monitor_choice(self.MONITORS, (5000, 5000, 6000, 6000)), "MON-PRIMARY")
        self.assertEqual(scene.monitor_choice(self.MONITORS), "MON-PRIMARY")

    def test_the_placeholder_and_an_empty_list_choose_nothing(self) -> None:
        self.assertIsNone(scene.monitor_choice(self.MONITORS[:1]))
        self.assertIsNone(scene.monitor_choice([]))


class DisplayCaptureTests(unittest.TestCase):
    """Chromium windows record black through every window-capture method (2026-12-29), so a browser session
    captures the monitor its window is maximised on."""

    BROWSE = WindowInfo(
        hwnd=0x2222, pid=4321, title="Demio - webinar",
        cls="Chrome_WidgetWin_1", visible=True, width=1920, height=1040,
    )

    def test_a_browser_session_captures_the_display(self) -> None:
        obsserver = FakeOBS()
        scene.prepare(
            obsserver, self.BROWSE, exe="msedge.exe",
            capture=platforms.CAPTURE_DISPLAY, rect=(0, 0, 1920, 1080),
        )
        self.assertEqual(obsserver.inputs[scene.WINDOW_SOURCE], scene.MONITOR_KIND)
        self.assertEqual(obsserver.settings[scene.WINDOW_SOURCE]["monitor_id"], "MON-PRIMARY")
        self.assertNotIn("window", obsserver.settings[scene.WINDOW_SOURCE])

    def test_a_browser_page_is_heard_through_the_desktop_device(self) -> None:
        # Measured 2026-12-29: "Demio audio" (wasapi_process_output_capture on the Edge window) read -91 dB while
        # the same minute of the desktop device held -13.5 dB. The microphone global stays muted either way.
        obsserver = FakeOBS()
        obsserver.muted["Desktop Audio"] = True  # left muted by an earlier Zoom run
        result = scene.prepare(
            obsserver, self.BROWSE, exe="msedge.exe", capture=platforms.CAPTURE_DISPLAY,
            rect=(0, 0, 1920, 1080), **scene.names(platforms.DEMIO),
        )
        self.assertFalse(obsserver.muted["Desktop Audio"], "the page's audio is the desktop device")
        self.assertTrue(obsserver.muted["Mic/Aux"])
        self.assertEqual(result["audio_source"], scene.DESKTOP_AUDIO)

    def test_a_browser_picture_source_is_never_a_window_capture(self) -> None:
        # OBS applies RemoveInput ~2 s late, so a removed source cannot be recreated under the same name; the
        # browser picture source has a name of its own.
        obsserver = FakeOBS()
        obsserver.inputs["Google Meet window"] = scene.WINDOW_KIND  # left behind by the first, black attempt
        scene.prepare(
            obsserver, self.BROWSE, exe="msedge.exe", capture=platforms.CAPTURE_DISPLAY,
            rect=(0, 0, 1920, 1080), **scene.names(platforms.MEET),
        )
        self.assertEqual(obsserver.inputs["Google Meet display"], scene.MONITOR_KIND)

    def test_zoom_keeps_the_window_capture(self) -> None:
        obsserver = FakeOBS()
        scene.prepare(obsserver, WINDOW)
        self.assertEqual(obsserver.inputs[scene.WINDOW_SOURCE], scene.WINDOW_KIND)
        self.assertNotIn("monitor_id", obsserver.settings.get(scene.WINDOW_SOURCE, {}))
