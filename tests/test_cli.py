import ast
import inspect
import json
import os
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import MagicMock, patch

from click.testing import CliRunner

import cli
from window_manager import WindowInfo


MEETING = WindowInfo(7, 1, "Weekly sync", "ZPContentViewWndClass", True, 1280, 720)
WAITING = WindowInfo(8, 1, "Zoom Meeting", cli.WAITING_ROOM_CLASS, True, 1280, 720)


class SessionCallSiteTests(unittest.TestCase):
    """A new session option must be wired into both entry points, or it silently does nothing."""

    def test_record_and_the_runner_pass_every_session_parameter(self):
        source = Path(cli.__file__).read_text(encoding="utf-8")
        calls = [
            node
            for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "_record_session_awake"
        ]
        self.assertEqual(len(calls), 2, "expected the single-shot recorder and the runner")
        parameters = {
            name
            for name in inspect.signature(cli._record_session).parameters
            if name != "should_stop"  # only the runner polls the stop marker
        }
        for call in calls:
            self.assertFalse(
                [kw for kw in call.keywords if kw.arg is None],
                "a **splat hides missing options from this check",
            )
            keywords = {kw.arg for kw in call.keywords}
            self.assertEqual(
                parameters - keywords,
                set(),
                f"line {call.lineno}: a _record_session parameter is not passed here",
            )


class FakeController:
    """Counts polls so a test can stop the loop without touching OBS."""

    def __init__(self, recording=True):
        self.recording = recording
        self.calls = 0

    def is_recording(self):
        self.calls += 1
        return self.recording


class MonitorLoopTests(unittest.TestCase):
    def monitor(self, windows, **kwargs):
        """Drive `_monitor` with a scripted window sequence; sleeps are removed."""
        options = dict(
            controller=FakeController(),
            max_duration=0.0,
            close_grace=0.0,
            should_stop=lambda: False,
            output_path=None,
            min_free_gb=0.0,
            extra_classes=(),
            title_pattern=None,
        )
        options.update(kwargs)
        with patch.object(cli, "current_meeting_window", side_effect=windows), patch.object(
            cli, "find_process", return_value=1234
        ), patch.object(cli.time, "sleep", return_value=None):
            return cli._monitor(**options)

    def test_it_stops_after_the_window_is_gone_for_the_grace_period(self):
        code = self.monitor([MEETING, MEETING, None, None])
        self.assertEqual(code, cli.EXIT_OK)

    def test_a_stop_request_ends_the_loop_before_touching_windows(self):
        with patch.object(cli, "current_meeting_window") as lookup:
            code = cli._monitor(
                None, 0.0, 0.0, should_stop=lambda: True, extra_classes=()
            )
        self.assertEqual(code, cli.EXIT_OK)
        lookup.assert_not_called()

    def test_low_disk_stops_the_recording(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(cli, "disk_is_low", return_value=True):
                code = self.monitor(
                    [MEETING] * 5,
                    output_path=Path(tmp),
                    min_free_gb=1.0,
                    should_stop=lambda: False,
                )
        self.assertEqual(code, cli.EXIT_DISK)

    def test_a_black_capture_repoints_once_then_alerts(self):
        repoints = []
        alerts = []
        controller = FakeController()
        with patch.object(cli, "BLACK_FIRST_CHECK", 0.0), patch.object(
            cli, "BLACK_RECHECK", 0.0
        ):
            code = self.monitor(
                [MEETING] * 8,
                controller=controller,
                should_stop=lambda: controller.calls >= 4,
                capture_luma=lambda: 0,
                repoint_capture=lambda: repoints.append(1),
                on_black=alerts.append,
            )
        self.assertEqual(code, cli.EXIT_OK)
        self.assertEqual(len(repoints), 1, "re-point exactly once, then alarm")
        self.assertGreaterEqual(len(alerts), 2)

    def test_sustained_black_stops_instead_of_recording_it_forever(self):
        alerts = []
        controller = FakeController()
        with patch.object(cli, "BLACK_FIRST_CHECK", 0.0), patch.object(
            cli, "BLACK_RECHECK", 0.0
        ):
            code = self.monitor(
                [MEETING] * 20,
                controller=controller,
                capture_luma=lambda: 0,
                repoint_capture=lambda: None,
                on_black=alerts.append,
            )
        self.assertEqual(code, cli.EXIT_OK)
        # The iteration that stops the loop returns before polling OBS, so one fewer call than alerts.
        self.assertEqual(controller.calls, cli.BLACK_STOP_STREAK - 1)
        self.assertEqual(len(alerts), cli.BLACK_STOP_STREAK)

    def test_an_expired_waiting_room_stops_the_recording(self):
        with patch.object(cli, "waiting_room_expired", return_value=True):
            code = self.monitor(
                [WAITING] * 6, waiting_room_timeout=60.0, should_stop=lambda: False
            )
        self.assertEqual(code, cli.EXIT_OK)


class SchtasksCommandTests(unittest.TestCase):
    def test_create_command_targets_the_runner_at_logon(self):
        with tempfile.TemporaryDirectory() as temp:
            args = cli.build_schtasks_args(
                name="ZoomRecorder",
                schedule_path=Path(temp) / "schedule.json",
                output_dir=Path(temp) / "rec",
                log_file=Path(temp) / "runner.log",
                python_exe="pythonw.exe",
            )

        self.assertEqual(args[:3], ["schtasks", "/Create", "/TN"])
        self.assertIn("ONLOGON", args)
        self.assertEqual(args[args.index("/TN") + 1], "ZoomRecorder")

        command = args[args.index("/TR") + 1]
        self.assertIn(" run ", f" {command} ")
        self.assertIn("--schedule", command)
        self.assertIn("--log-file", command)
        self.assertIn("main.py", command)
        self.assertTrue(command.startswith("pythonw.exe "))

    def test_paths_are_absolute(self):
        args = cli.build_schtasks_args(
            name="ZoomRecorder",
            schedule_path="schedule.json",
            output_dir="recordings",
            python_exe="pythonw.exe",
        )
        command = args[args.index("/TR") + 1]
        self.assertNotIn('"schedule.json"', command)
        self.assertNotIn('"recordings"', command)

    def test_drain_mode_reaches_the_registered_command(self):
        args = cli.build_schtasks_args(
            name="ZoomRecorder",
            schedule_path="schedule.json",
            output_dir="recordings",
            drain=True,
        )
        self.assertIn("--drain", args[args.index("/TR") + 1])

    def test_watchdog_runs_drain_every_five_minutes_inside_max_late(self):
        # Registered from XML: `schtasks /SC MINUTE /TR` rejects a command over 261 characters, which is what the
        # absolute drain command is (measured live 2026-11-20).
        xml = cli.build_watchdog_xml(
            schedule_path="schedule.json",
            output_dir="recordings",
            python_exe="pythonw.exe",
            minutes=5,
            start_boundary="2026-11-20T13:00:00",
        )
        task = ET.fromstring(xml)
        trigger = task.find("t:Triggers/t:TimeTrigger", NS)
        self.assertIsNotNone(trigger)
        assert trigger is not None
        self.assertEqual(trigger.findtext("t:Repetition/t:Interval", namespaces=NS), "PT5M")
        self.assertEqual(trigger.findtext("t:StartBoundary", namespaces=NS), "2026-11-20T13:00:00")
        arguments = task.findtext("t:Actions/t:Exec/t:Arguments", namespaces=NS) or ""
        self.assertIn("run", arguments)
        self.assertIn("--drain", arguments)
        self.assertLess(len(arguments), 261, "the XML path exists precisely because /TR is capped")

    def test_watchdog_refuses_an_interval_it_could_not_catch(self):
        with self.assertRaises(ValueError):
            cli.build_watchdog_xml(
                schedule_path="schedule.json",
                output_dir="recordings",
                minutes=cli.WATCHDOG_MAX_MINUTES + 1,
            )


class ShortcutTests(unittest.TestCase):
    def test_shortcuts_go_where_windows_expects_them(self) -> None:
        start = cli.shortcut_dir("start")
        desktop = cli.shortcut_dir("desktop")
        self.assertEqual(start.parts[-2:], ("Start Menu", "Programs"))
        self.assertEqual(desktop.name, "Desktop")
        self.assertNotEqual(start, desktop)

    def test_the_shipped_icon_carries_several_sizes(self) -> None:
        from PIL import Image

        icon = cli.app_icon()
        self.assertIsNotNone(icon)
        assert icon is not None
        self.assertEqual(icon.suffix, ".ico")
        with Image.open(icon) as image:
            sizes = image.ico.sizes()
        self.assertIn((16, 16), sizes, "Windows lists 16 px first; it must exist or Explorer blurs the icon")
        self.assertIn((256, 256), sizes)


NS = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}


class TaskXmlTests(unittest.TestCase):
    def build(self, **overrides):
        options = dict(
            schedule_path="schedule.json",
            output_dir="recordings",
            python_exe="pythonw.exe",
        )
        options.update(overrides)
        return ET.fromstring(cli.build_task_xml(**options))

    def test_it_starts_at_logon_and_restarts_a_crashed_runner(self):
        root = self.build()
        self.assertIsNotNone(root.find(".//t:LogonTrigger", NS))
        restart = root.find(".//t:RestartOnFailure", NS)
        assert restart is not None
        self.assertEqual(restart.find("t:Interval", NS).text, "PT1M")
        self.assertEqual(restart.find("t:Count", NS).text, "3")

    def test_the_task_is_not_killed_after_a_few_days(self):
        root = self.build()
        self.assertEqual(root.find(".//t:ExecutionTimeLimit", NS).text, "PT0S")
        self.assertEqual(
            root.find(".//t:MultipleInstancesPolicy", NS).text, "IgnoreNew"
        )

    def test_the_logon_trigger_names_this_account(self):
        # A LogonTrigger without UserId fires "at logon of any user", and registering that needs elevation; the
        # install is per-user, so the account that runs it must be named. Registering on 2026-11-20 read back
        # <UserId>COMMAND_CENTER\myerm</UserId>.
        root = self.build()
        user = root.find(".//t:LogonTrigger/t:UserId", NS)
        assert user is not None, "a per-user logon trigger needs a UserId"
        self.assertEqual(user.text, cli.current_account())
        self.assertTrue(user.text, "an empty USERNAME would silently fall back to any-user")

    def test_the_action_runs_the_resident_runner(self):
        root = self.build()
        action = root.find(".//t:Exec", NS)
        assert action is not None
        self.assertEqual(action.find("t:Command", NS).text, "pythonw.exe")
        arguments = action.find("t:Arguments", NS).text
        self.assertIn("main.py run", arguments)
        self.assertIn("--schedule", arguments)
        self.assertTrue(Path(action.find("t:WorkingDirectory", NS).text).is_dir())

    def test_drain_is_added_only_when_asked(self):
        def arguments(**overrides):
            action = self.build(**overrides).find(".//t:Exec", NS)
            assert action is not None
            return action.find("t:Arguments", NS).text

        self.assertNotIn("--drain", arguments())
        self.assertIn("--drain", arguments(drain=True))

    def test_arguments_with_xml_metacharacters_are_escaped(self):
        root = self.build(python_exe="C:/odd & dir/pythonw.exe")
        self.assertEqual(
            root.find(".//t:Command", NS).text, "C:/odd & dir/pythonw.exe"
        )


class DiskPreflightTests(unittest.TestCase):
    def test_refuses_to_start_below_the_free_space_threshold(self):
        with tempfile.TemporaryDirectory() as temp:
            result = cli._record_session(
                url="https://zoom.us/j/1",
                output_path=Path(temp),
                config=cli.ObsConfig(),
                obs_exe=None,
                launch_mode="zoommtg",
                join_timeout=1.0,
                join_delay=0.0,
                max_duration=0.0,
                close_grace=0.0,
                keep_recording_on_interrupt=False,
                min_free_gb=1_000_000.0,
            )
        self.assertEqual(result.exit_code, cli.EXIT_DISK)


class WatcherLifecycleTests(unittest.TestCase):
    """A failed join must not leave the dialog watcher polling the desktop."""

    class FakeWatcher:
        instances: list["WatcherLifecycleTests.FakeWatcher"] = []

        def __init__(self, **kwargs) -> None:
            self.started = False
            self.stopped = False
            self.prejoin_title = None
            type(self).instances.append(self)

        def start(self) -> None:
            self.started = True

        def stop(self) -> None:
            self.stopped = True

        def summary(self) -> dict:
            return {}

    def setUp(self) -> None:
        self.FakeWatcher.instances.clear()

    def record(self, tmp: str, **overrides):
        options = dict(
            url="https://zoom.us/j/123456789",
            output_path=Path(tmp),
            config=cli.ObsConfig(),
            obs_exe=None,
            launch_mode="zoommtg",
            join_timeout=0.01,
            join_delay=0.0,
            max_duration=0.0,
            close_grace=0.0,
            keep_recording_on_interrupt=False,
            min_free_gb=0.0,
            email="me@example.com",
        )
        options.update(overrides)
        with patch.object(cli, "DialogWatcher", self.FakeWatcher), patch.object(
            cli, "desktop_locked", return_value=False
        ), patch.object(cli, "is_windows", return_value=True), patch.object(
            cli, "clear_crash_flag"
        ), patch.object(cli, "launch_meeting"):
            return cli._record_session(**options)

    def test_a_join_timeout_stops_the_watcher(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(
                cli, "find_meeting_window", side_effect=cli.WindowNotFound("no meeting")
            ):
                result = self.record(tmp)
        self.assertEqual(result.exit_code, cli.EXIT_NO_WINDOW)
        watcher = self.FakeWatcher.instances[0]
        self.assertTrue(watcher.started)
        self.assertTrue(watcher.stopped, "the watcher outlived a 2026-12-08 join timeout and kept clicking")

    def test_an_obs_failure_before_recording_stops_the_watcher(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(cli, "find_meeting_window", return_value=MEETING), patch.object(
                cli, "maximize"
            ), patch.object(cli, "ObsController") as controller, patch.object(
                cli, "is_obs_running", return_value=False
            ), patch.object(cli, "find_obs_exe", return_value=None):
                controller.return_value.connect.side_effect = cli.ObsError("down")
                result = self.record(tmp)
        self.assertEqual(result.exit_code, cli.EXIT_OBS)
        self.assertTrue(self.FakeWatcher.instances[0].stopped)


class RecordingNameTests(unittest.TestCase):
    def test_generic_window_title_falls_back_to_the_meeting_id(self) -> None:
        # The waiting room and webinar windows are both titled "Zoom Workplace" / "Zoom Webinar".
        self.assertEqual(
            cli._recording_title("Zoom Workplace", "https://us06web.zoom.us/j/85330823611"),
            "zoom-85330823611",
        )
        self.assertEqual(
            cli._recording_title("Zoom Webinar", "https://zoom.us/j/81234567890?pwd=abc"),
            "zoom-81234567890",
        )

    def test_real_topic_is_kept(self) -> None:
        self.assertEqual(
            cli._recording_title("Live Chart Watching", "https://us06web.zoom.us/j/85330823611"),
            "Live Chart Watching",
        )

    def test_the_prejoin_topic_names_the_file_when_the_window_is_generic(self) -> None:
        # 2026-11-16 18:00: the meeting window said "Zoom Workplace", so a real recording was named after its id even
        # though the prejoin window had shown "Day 1 of Wealth Workshop".
        self.assertEqual(
            cli._recording_title(
                "Zoom Workplace", "https://us02web.zoom.us/j/89538600487", "Day 1 of Wealth Workshop"
            ),
            "Day 1 of Wealth Workshop",
        )

    def test_a_real_window_title_beats_the_hint(self) -> None:
        self.assertEqual(
            cli._recording_title(
                "ConfMultiTabContentWndClass", "https://us02web.zoom.us/j/89538600487", "Day 1"
            ),
            "ConfMultiTabContentWndClass",
        )

    def test_a_generic_hint_still_falls_back_to_the_meeting_id(self) -> None:
        self.assertEqual(
            cli._recording_title(
                "Zoom Workplace", "https://us02web.zoom.us/j/89538600487", "Zoom Workplace"
            ),
            "zoom-89538600487",
        )

    def test_unparseable_link_still_names_the_file(self) -> None:
        self.assertEqual(cli._recording_title("", "https://example.com/whatever"), "meeting")


class RollForwardTests(unittest.TestCase):
    """A repeating entry must be re-armed after a run, whatever kind of rule it carries."""

    def test_an_rrule_entry_is_rolled(self) -> None:
        # The UI's repeat builder writes `rrule` and leaves `repeat` empty; checking only `repeat` stopped the daily
        # "Road to Payouts" meeting after its first failure (2026-11-17).
        entry = cli.Entry(id="a", url="u", start="2026-11-17 09:00", rrule="FREQ=DAILY")
        self.assertTrue(cli._should_roll(entry, False, False))

    def test_a_legacy_repeat_entry_is_still_rolled(self) -> None:
        entry = cli.Entry(id="b", url="u", start="2026-11-17 09:00", repeat="weekly")
        self.assertTrue(cli._should_roll(entry, False, False))

    def test_a_one_off_entry_is_not_rolled(self) -> None:
        entry = cli.Entry(id="c", url="u", start="2026-11-17 09:00")
        self.assertFalse(cli._should_roll(entry, False, False))

    def test_an_interrupted_or_stopping_run_is_not_rolled(self) -> None:
        entry = cli.Entry(id="d", url="u", start="2026-11-17 09:00", rrule="FREQ=DAILY")
        self.assertFalse(cli._should_roll(entry, True, False))
        self.assertFalse(cli._should_roll(entry, False, True))


class WaitingRoomTimeoutTests(unittest.TestCase):
    def test_zero_timeout_waits_forever(self) -> None:
        self.assertFalse(cli.waiting_room_expired(0.0, 99999.0, 0))

    def test_still_within_the_window(self) -> None:
        self.assertFalse(cli.waiting_room_expired(100.0, 150.0, 60.0))

    def test_expires_at_the_limit(self) -> None:
        self.assertTrue(cli.waiting_room_expired(100.0, 160.0, 60.0))

    def test_not_in_the_waiting_room_is_never_expired(self) -> None:
        self.assertFalse(cli.waiting_room_expired(None, 99999.0, 60.0))


class FinishedVerdictTests(unittest.TestCase):
    """A finished recording that cannot be watched must not end the entry as `done` (measured 2026-12-29: 131 s of
    black picture with valid streams, filed as done, exit 0)."""

    def test_a_good_recording_passes(self):
        self.assertIsNone(cli.finished_exit_code(True, 255, 255))

    def test_an_unknown_frame_is_not_a_failure(self):
        self.assertIsNone(cli.finished_exit_code(True, None, None))

    def test_a_black_picture_makes_the_file_unusable(self):
        self.assertEqual(cli.finished_exit_code(True, 255, 0), cli.EXIT_NO_FILE)
        self.assertEqual(cli.finished_exit_code(True, 3, 255), cli.EXIT_NO_FILE)

    def test_a_file_without_streams_is_unusable_whatever_its_frames(self):
        self.assertEqual(cli.finished_exit_code(False, 255, 255), cli.EXIT_NO_FILE)


class DiskGuardTests(unittest.TestCase):
    def test_unlimited_threshold_is_never_low(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(cli.disk_is_low(Path(tmp), 0))

    def test_impossible_threshold_is_low(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertTrue(cli.disk_is_low(Path(tmp), 1_000_000))

    def test_unreadable_path_is_not_treated_as_low(self) -> None:
        # A transient stat failure must not end a recording.
        self.assertFalse(cli.disk_is_low(Path("Z:/no-such-volume"), 1))

    def test_free_gb_reads_a_real_volume(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            available = cli.free_gb(Path(tmp))
        self.assertIsNotNone(available)
        assert available is not None
        self.assertGreater(available, 0)


class PartTitleTests(unittest.TestCase):
    def test_first_part_has_no_suffix(self) -> None:
        self.assertEqual(cli._part_title("Weekly sync", 1), "Weekly sync")

    def test_resumed_parts_are_numbered(self) -> None:
        self.assertEqual(cli._part_title("Weekly sync", 2), "Weekly sync (part 2)")
        self.assertEqual(cli._part_title("zoom-85330823611", 3), "zoom-85330823611 (part 3)")


class StopCommandTests(unittest.TestCase):
    def test_without_a_runner_it_says_so(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            schedule = Path(tmp) / "schedule.json"
            result = CliRunner().invoke(cli.cli, ["stop", "--schedule", str(schedule), "--wait", "0"])
        self.assertEqual(result.exit_code, 1)
        self.assertIn("no runner", result.output)

    def test_it_writes_the_stop_marker(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            schedule = Path(tmp) / "schedule.json"
            schedule.write_text('{"version": 1, "settings": {}, "entries": []}', encoding="utf-8")
            # A live pid in the lock makes this process look like the runner.
            Path(str(schedule) + ".lock").write_text(str(os.getpid()), encoding="utf-8")

            result = CliRunner().invoke(cli.cli, ["stop", "--schedule", str(schedule), "--wait", "0"])

            self.assertEqual(result.exit_code, 0, result.output)
            self.assertTrue(
                Path(str(schedule) + ".stop").exists(),
                "the runner polls a marker file, it is never killed",
            )


class SessionGuardTests(unittest.TestCase):
    def test_a_locked_session_is_refused_before_launching(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(cli, "desktop_locked", return_value=True), patch.object(
                cli, "launch_meeting"
            ) as launch:
                result = cli._record_session(
                    url="https://zoom.us/j/123456789",
                    output_path=Path(tmp),
                    config=cli.ObsConfig(),
                    obs_exe=None,
                    launch_mode="browser",
                    join_timeout=1.0,
                    join_delay=0.0,
                    max_duration=0.0,
                    close_grace=0.0,
                    keep_recording_on_interrupt=True,
                )
        self.assertEqual(result.exit_code, cli.EXIT_SESSION)
        launch.assert_not_called()


class RunLogCommandTests(unittest.TestCase):
    def test_an_empty_log_says_so(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            result = CliRunner().invoke(
                cli.cli, ["runs", "--schedule", str(Path(tmp) / "schedule.json")]
            )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("no runs recorded yet", result.output)

    def test_records_print_newest_first_and_as_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            schedule = Path(tmp) / "schedule.json"
            cli.append_run(schedule, {"ts": "t1", "status": "done", "seconds": 60, "meeting": "A"})
            cli.append_run(schedule, {"ts": "t2", "status": "failed", "seconds": 5, "meeting": "B"})
            human = CliRunner().invoke(cli.cli, ["runs", "--schedule", str(schedule)])
            machine = CliRunner().invoke(cli.cli, ["runs", "--schedule", str(schedule), "--json"])
        self.assertLess(human.output.index("t2"), human.output.index("t1"))
        parsed = [json.loads(line) for line in machine.output.splitlines() if line.strip()]
        self.assertEqual([record["ts"] for record in parsed], ["t2", "t1"])

    def test_a_session_outcome_is_recorded(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            schedule = Path(tmp) / "schedule.json"
            cli._log_session(
                schedule,
                entry_id="abc",
                meeting="Weekly sync",
                scheduled="2026-11-14 10:00",
                result=cli.SessionResult(cli.EXIT_OK, Path("E:/rec/x.mp4"), False),
                seconds=90,
            )
            record = cli.read_runs(schedule)[0]
        self.assertEqual(Path(record["path"]), Path("E:/rec/x.mp4"))
        self.assertEqual(record["entry"], "abc")
        self.assertEqual(record["meeting"], "Weekly sync")
        self.assertEqual(record["status"], "done")
        self.assertEqual(record["exit_code"], 0)
        self.assertEqual(record["seconds"], 90)

    def test_a_session_with_screenshots_gets_an_html_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            schedule = Path(tmp) / "schedule.json"
            shots = Path(tmp) / "shots"
            shots.mkdir()
            (shots / "dialog.png").write_bytes(b"fake png")
            cli._log_session(
                schedule,
                entry_id="abc",
                meeting="Weekly sync",
                scheduled="2026-11-14 10:00",
                result=cli.SessionResult(cli.EXIT_OK, Path("E:/rec/x.mp4"), False, shots),
                seconds=90,
            )
            record = cli.read_runs(schedule)[0]
            report_file = Path(record["report"])
            page = report_file.read_text(encoding="utf-8")
        self.assertEqual(report_file.parent.name, "reports")
        self.assertIn("Weekly sync", page)
        self.assertIn("data:image/png;base64,", page)

    def test_a_session_without_screenshots_still_writes_a_report(self) -> None:
        # The shots folder only exists when a dialog was captured; a clean join has none and must not log an error.
        with tempfile.TemporaryDirectory() as tmp:
            schedule = Path(tmp) / "schedule.json"
            missing = Path(tmp) / "_shots" / "20261115-135619"
            cli._log_session(
                schedule,
                entry_id="abc",
                meeting="Weekly sync",
                scheduled="2026-11-14 10:00",
                result=cli.SessionResult(cli.EXIT_OK, Path("E:/rec/x.mp4"), False, missing),
                seconds=12,
            )
            record = cli.read_runs(schedule)[0]
            page = Path(record["report"]).read_text(encoding="utf-8")
        self.assertIn("Weekly sync", page)
        self.assertNotIn("data:image/png;base64,", page)


class ObsPasswordTests(unittest.TestCase):
    """A secret set as an environment value arrives with a trailing CR on Windows; OBS rejects it silently."""

    def test_environment_password_loses_its_line_ending(self) -> None:
        self.assertEqual(cli._obs_password("Fd13WlkZ2f4y7wlc\r\n"), "Fd13WlkZ2f4y7wlc")
        self.assertEqual(cli._obs_password("Fd13WlkZ2f4y7wlc\n"), "Fd13WlkZ2f4y7wlc")



if __name__ == "__main__":
    unittest.main()


class PlatformResolutionTests(unittest.TestCase):
    """An unknown or contradictory link fails before anything is launched."""

    def record(self, url, **overrides):
        with tempfile.TemporaryDirectory() as temp:
            options = dict(
                url=url,
                output_path=Path(temp),
                config=cli.ObsConfig(),
                obs_exe=None,
                launch_mode="zoommtg",
                join_timeout=1.0,
                join_delay=0.0,
                max_duration=0.0,
                close_grace=0.0,
                keep_recording_on_interrupt=False,
                min_free_gb=0.0,
            )
            options.update(overrides)
            with patch.object(cli, "desktop_locked", return_value=False), patch.object(
                cli, "is_windows", return_value=True
            ), patch.object(cli, "clear_crash_flag"):
                return cli._record_session(**options)

    def test_a_link_no_platform_claims_fails_loudly(self):
        with patch.object(cli, "launch_meeting") as launch, patch.object(
            cli, "browser"
        ) as browser_module:
            result = self.record("https://example.com/webinar")
        self.assertEqual(result.exit_code, 1)
        launch.assert_not_called()
        browser_module.launch.assert_not_called()

    def test_an_explicit_platform_that_contradicts_the_link_is_refused(self):
        with patch.object(cli, "launch_meeting") as launch:
            result = self.record("https://meet.google.com/abc-defg-hij", platform="zoom")
        self.assertEqual(result.exit_code, 1)
        launch.assert_not_called()

    def test_a_failed_watcher_setup_closes_the_browser(self):
        session = MagicMock()
        with patch.object(cli.browser, "find_browser", return_value=cli.browser.Browser(Path("chrome.exe"))), patch.object(
            cli.browser, "launch", return_value=session
        ), patch.object(cli.dialogs, "load_rules", side_effect=RuntimeError("bad rules")):
            with self.assertRaises(RuntimeError):
                self.record("https://meet.google.com/abc-defg-hij")
        session.close.assert_called_once()

    def test_a_zoom_registration_page_is_refused_not_waited_on(self):
        with patch.object(cli, "launch_meeting") as launch, patch.object(
            cli.browser, "launch"
        ) as browser_launch:
            result = self.record("https://zoom.us/webinar/register/WN_abc123")
        self.assertEqual(result.exit_code, 1)
        launch.assert_not_called()
        browser_launch.assert_not_called()

    def test_a_pasted_zoom_invitation_is_recognised_as_zoom(self):
        text = "Join Zoom Meeting\nhttps://us06web.zoom.us/j/81234567890?pwd=abc"
        watcher = MagicMock()
        with patch.object(cli, "launch_meeting") as launch, patch.object(
            cli, "DialogWatcher", return_value=watcher
        ), patch.object(cli, "find_meeting_window", side_effect=cli.WindowNotFound("none")):
            result = self.record(text)
        self.assertEqual(result.exit_code, cli.EXIT_NO_WINDOW)
        launch.assert_called_once()
        self.assertIn("/j/81234567890", launch.call_args.args[0])


class BrowserScanTests(unittest.TestCase):
    def test_only_the_meeting_window_is_scanned_not_a_browser_bubble(self):
        page = WindowInfo(31, 77, "Meet - abc-defg-hij", "Chrome_WidgetWin_1", True, 1280, 900)
        bubble = WindowInfo(32, 77, "Translate page from Russian?", "Chrome_WidgetWin_1", True, 420, 200)
        with patch.object(cli, "iter_profile_windows", return_value=[bubble, page]):
            windows = cli._browser_windows(Path("C:/profiles/meet"))
        self.assertEqual([w.hwnd for w in windows], [page.hwnd])

    def test_no_window_yields_an_empty_scan(self):
        empty = WindowInfo(33, 77, "", "Chrome_WidgetWin_0", True, 0, 0)
        with patch.object(cli, "iter_profile_windows", return_value=[empty]):
            self.assertEqual(cli._browser_windows(Path("C:/profiles/meet")), [])


class RunLogClearTests(unittest.TestCase):
    def test_clear_removes_the_history_and_the_reports(self):
        with tempfile.TemporaryDirectory() as temp:
            schedule = Path(temp) / "schedule.json"
            schedule.write_text("{}", encoding="utf-8")
            cli.append_run(schedule, {"ts": "2026-12-29T10:00:00", "status": "done"})
            cli.append_run(schedule, {"ts": "2026-12-29T11:00:00", "status": "failed"})
            reports = Path(temp) / "logs" / "reports"
            reports.mkdir(parents=True)
            (reports / "a.html").write_text("x", encoding="utf-8")
            (reports / "b.html").write_text("x", encoding="utf-8")
            result = CliRunner().invoke(
                cli.cli, ["runs", "--clear", "--reports", "--schedule", str(schedule)]
            )
            self.assertEqual(result.exit_code, 0, result.output)
            self.assertIn("cleared 2 run record(s)", result.output)
            self.assertIn("cleared 2 report(s)", result.output)
            self.assertFalse((Path(temp) / "logs" / "runs.jsonl").exists())
            self.assertEqual(list(reports.glob("*.html")), [])

    def test_reports_without_clear_is_a_usage_error(self):
        result = CliRunner().invoke(cli.cli, ["runs", "--reports", "--schedule", "x.json"])
        self.assertEqual(result.exit_code, 2)
        self.assertIn("--clear", result.output)
