"""The recording session: preflight, join, OBS control, monitor, stop, file and log.

Everything that happens between "a meeting is due" and "a verified mp4 exists" lives here, together with the pure
helpers it uses (``free_gb``, ``disk_is_low``, ``waiting_room_expired``, ``_recording_title``). ``cli.py`` owns the
Click surface and imports these names; ``runner.py`` owns the per-entry loop that calls ``_record_session_awake``.
"""

from __future__ import annotations

import logging
import re
import shutil
import time
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

from rich.console import Console

import chat
import dialogs
import invite
import notify
import postprocess
import report
import scene
import zoom_account
from obs_controller import (
    ObsConfig,
    ObsController,
    ObsError,
    RECORDING_SUFFIXES,
    clear_crash_flag,
    find_obs_exe,
    find_recent_recording,
    is_obs_running,
    launch_obs,
    wait_for_websocket,
)
from scheduler import format_delta, render_countdown, seconds_until
from store import Entry, ScheduleStore, StoreError, append_run, next_action, stop_requested
from watcher import DialogWatcher
from window_manager import (
    WindowInfo,
    WindowNotFound,
    current_meeting_window,
    desktop_locked,
    display_awake,
    find_meeting_window,
    find_process,
    is_windows,
    launch_meeting,
    maximize,
    restore_window,
    show_window,
    to_zoommtg,
)

console = Console()
log = logging.getLogger("recorder")

EXIT_OK = 0
EXIT_OBS = 3
EXIT_NO_WINDOW = 4
EXIT_RECORD = 5
EXIT_LOST = 6
EXIT_NO_FILE = 7
EXIT_DISK = 8
EXIT_SESSION = 9


def _obs_password(flag_value: str | None) -> str:
    """``--obs-password``/``OBS_PASSWORD`` minus the line ending a Windows environment value carries.

    Set as a registry value the password arrives as ``"secret\r"``; OBS answers the handshake with an empty response
    and the only message is "password may be incorrect", so the CR is trimmed where the value enters.
    """
    return (flag_value or "").rstrip("\r\n")


def _recording_title(window_title: str, url: str, preferred: str | None = None) -> str:
    """A name for the file: the meeting topic when Zoom exposes one, else the meeting id.

    The waiting room and webinar windows are titled "Zoom Workplace" / "Zoom Webinar", which would name every
    recording the same thing. Before falling back to the meeting id, *preferred* is used — the topic the prejoin
    window showed ("Day 1 of Wealth Workshop"), which is what a person would have named the file.
    """
    title = (window_title or "").strip()
    if title.lower() not in dialogs.GENERIC_TITLES:
        return title
    hint = (preferred or "").strip()
    if hint.lower() not in dialogs.GENERIC_TITLES:
        return hint
    target = to_zoommtg(url) or ""
    match = re.search(r"confno=(\d+)", target)
    return f"zoom-{match.group(1)}" if match else (title or "meeting")


def _part_title(title: str, part: int) -> str:
    """``"Weekly sync"`` for the first part, ``"Weekly sync (part 2)"`` after an OBS resume."""
    return title if part <= 1 else f"{title} (part {part})"


def free_gb(path: Path) -> float | None:
    """Free space in GB for *path*, or ``None`` when it cannot be read."""
    try:
        return shutil.disk_usage(path).free / 1_000_000_000
    except OSError as exc:
        log.debug("cannot read free space for %s: %s", path, exc)
        return None


def disk_is_low(path: Path, min_free_gb: float) -> bool:
    """True when the volume holding *path* has less than *min_free_gb* left.

    An unreadable path is **not** treated as low: a transient stat failure must not end a recording.
    """
    if not min_free_gb:
        return False
    available = free_gb(path)
    return available is not None and available < min_free_gb


DISK_CHECK_INTERVAL = 30.0

# First capture check a few seconds in (OBS needs a frame or two to start rendering), then periodically.
BLACK_FIRST_CHECK = 10.0
BLACK_RECHECK = 60.0
# Three black checks in a row (~2 min after the first) means the window is gone, not merely recreated: stop and
# file what was captured rather than writing gigabytes of black (measured 2026-11-28: 80 min / 4.16 GB).
BLACK_STOP_STREAK = 3

# How many times a crashed OBS is relaunched mid-meeting. Two is enough to survive a bad driver update; beyond
# that the machine is unhealthy and the parts on disk are the recording.
MAX_OBS_RESUMES = 2

# Canvas + output resolution presets. "auto" leaves whatever OBS has configured, which is what earlier runs used.
QUALITY_SIZES = {"720p": (1280, 720), "1080p": (1920, 1080)}

WAITING_ROOM_CLASS = "zWaitingRoomWndClass"

def waiting_room_expired(entered: float | None, now: float, timeout: float) -> bool:
    """True when we have been in Zoom's waiting room longer than *timeout* (0 = never)."""
    return bool(timeout) and entered is not None and now - entered >= timeout


def _monitor(
    controller: ObsController,
    max_duration: float,
    close_grace: float,
    should_stop: Callable[[], bool] = lambda: False,
    extra_classes: tuple[str, ...] = (),
    title_pattern=None,
    on_window_change: Callable[[object], None] | None = None,
    waiting_room_timeout: float = 0.0,
    output_path: Path | None = None,
    min_free_gb: float = 0.0,
    capture_luma: Callable[[], int | None] | None = None,
    on_black: Callable[[str], None] | None = None,
    repoint_capture: Callable[[], None] | None = None,
) -> int:
    """Record until the meeting window goes away for *close_grace* seconds.

    Re-enumerates every second instead of trusting one HWND: Zoom recreates its meeting window on
    screen-share/fullscreen changes, and the waiting room is replaced by the real meeting window on admission.
    Both would otherwise leave OBS pointed at a window that no longer exists (black frames for the rest of the
    recording), so a change is reported through *on_window_change*.

    There is no time limit by default: the recording ends when the host closes the meeting. ``max_duration`` and
    ``waiting_room_timeout`` are the two opt-in exceptions — the second one exists because a host who never starts
    the meeting leaves us recording a waiting-room screen indefinitely.

    ``capture_luma`` is sampled shortly after the start and then periodically: a black frame means a minimised
    window or a locked session, which produce a file of pure black. That is reported through *on_black*, and one
    re-point of the capture is attempted before giving up.
    """
    started = time.monotonic()
    gone_since: float | None = None
    waiting_since: float | None = None
    current: tuple[int, str, str] | None = None
    next_disk_check = started
    next_luma_check = started + BLACK_FIRST_CHECK if capture_luma else None
    black_streak = 0
    while True:
        now = time.monotonic()
        if should_stop():
            log.info("stop requested; ending the recording")
            return EXIT_OK

        window = current_meeting_window(
            extra_classes=extra_classes, title_pattern=title_pattern, allow_hidden=True
        )
        if window is None:
            current = None
            waiting_since = None
            if find_process() is None:
                log.info("Zoom process exited")
                return EXIT_OK
            if gone_since is None:
                gone_since = now
                log.info(
                    "no Zoom meeting window; stopping in %.0fs unless it returns",
                    close_grace,
                )
            elif now - gone_since >= close_grace:
                log.info("Zoom meeting window closed")
                return EXIT_OK
        else:
            gone_since = None
            identity = (window.hwnd, window.cls, window.title)
            if identity != current:
                current = identity
                if on_window_change is not None:
                    try:
                        on_window_change(window)
                    except Exception as exc:  # noqa: BLE001 - never end a recording over this
                        log.warning("could not re-point the capture: %s", exc)

            if window.cls == WAITING_ROOM_CLASS:
                if waiting_since is None:
                    waiting_since = now
                    if waiting_room_timeout:
                        log.info(
                            "in Zoom's waiting room; giving the host up to %.0f min to admit us",
                            waiting_room_timeout / 60,
                        )
                elif waiting_room_expired(waiting_since, now, waiting_room_timeout):
                    log.warning(
                        "still in the waiting room after %s; stopping the recording "
                        "(the waiting-room window is left open — closing it opens Zoom's "
                        "'End meeting or leave meeting?' dialog, which nobody should click blind)",
                        format_delta(now - waiting_since),
                    )
                    return EXIT_OK
            else:
                waiting_since = None

        if output_path is not None and now >= next_disk_check:
            next_disk_check = now + DISK_CHECK_INTERVAL
            if disk_is_low(output_path, min_free_gb):
                log.error(
                    "free space in %s dropped below %.1f GB; stopping the recording to keep the file usable",
                    output_path,
                    min_free_gb,
                )
                return EXIT_DISK

        if next_luma_check is not None and now >= next_luma_check:
            next_luma_check = now + BLACK_RECHECK
            luma = capture_luma()  # type: ignore[misc]
            if scene.looks_black(luma):
                black_streak += 1
                log.warning(
                    "capture is black (max luminance %s, streak %d) — the Zoom window is probably "
                    "minimised or the session locked",
                    luma,
                    black_streak,
                )
                if black_streak == 1 and repoint_capture is not None:
                    try:
                        repoint_capture()
                        log.info("re-pointed the capture once; will check again in %.0fs", BLACK_RECHECK)
                    except Exception as exc:  # noqa: BLE001 - never end a recording over a retry
                        log.warning("could not re-point the capture: %s", exc)
                if on_black is not None:
                    on_black(f"capture black for {black_streak} checks (max luminance {luma})")
                if black_streak >= BLACK_STOP_STREAK:
                    log.error(
                        "capture has been black for %d checks; stopping the recording instead of "
                        "writing more black frames",
                        black_streak,
                    )
                    return EXIT_OK
            else:
                if black_streak:
                    log.info("capture is producing frames again (max luminance %s)", luma)
                black_streak = 0

        if max_duration and now - started >= max_duration:
            log.warning("maximum recording duration (%.0fs) reached", max_duration)
            return EXIT_OK

        try:
            recording = controller.is_recording()
        except ObsError as exc:
            log.error("lost the OBS WebSocket connection: %s", exc)
            return EXIT_LOST
        if not recording:
            log.error("OBS stopped recording by itself")
            return EXIT_RECORD

        time.sleep(1.0)


def _wait_until_ready(
    schedule: ScheduleStore, entry: Entry, poll: float, max_late: float
) -> None:
    """Wait for *entry* to start, re-reading the schedule every *poll* seconds.

    Returns early when the schedule changes, so a meeting added during a long
    wait is picked up immediately instead of being recorded late.
    """
    from rich.live import Live

    target = entry.start_at
    remaining = seconds_until(target)
    if remaining <= 0:
        return

    next_reload = time.monotonic() + poll
    with Live(
        render_countdown(remaining, target), console=console, refresh_per_second=4
    ) as live:
        while True:
            remaining = seconds_until(target)
            if remaining <= 0:
                return
            if stop_requested(schedule.path):
                log.info("stop requested while waiting for %s", entry.id)
                return
            live.update(render_countdown(remaining, target))
            time.sleep(min(1.0, remaining))
            if stop_requested(schedule.path):
                log.info("stop requested while waiting for %s", entry.id)
                return
            if time.monotonic() < next_reload:
                continue
            next_reload = time.monotonic() + poll
            try:
                schedule.reload()
            except StoreError as exc:
                log.warning("cannot re-read the schedule: %s", exc)
                continue
            _, candidate = next_action(schedule.entries, datetime.now(), max_late)
            if candidate is not None and candidate.id != entry.id:
                log.info("schedule changed; re-evaluating before %s", entry.id)
                return


def _check_orphan_recording(config: ObsConfig, stop_orphan: bool) -> None:
    """Warn about, or optionally stop, an OBS recording no entry owns."""
    controller = ObsController(config)
    try:
        controller.connect()
    except ObsError as exc:
        log.debug("skipping the orphan-recording check: %s", exc)
        return
    try:
        if not controller.is_recording():
            return
        if stop_orphan:
            path = controller.stop_record(timeout=15.0)
            log.warning(
                "stopped an untracked OBS recording (file: %s)", path or "unknown"
            )
        else:
            log.warning(
                "OBS is already recording but no schedule entry owns it; leaving it "
                "running (pass --stop-orphan-recording to stop it)"
            )
    except ObsError as exc:
        log.warning("could not inspect the active OBS recording: %s", exc)
    finally:
        controller.close()


def _preflight(
    url: str,
    zoom_target: str | None,
    target: datetime,
    output_dir: Path,
    config: ObsConfig,
    obs_exe: str | None,
) -> int:
    console.rule("[bold]preflight")
    rows = [
        ("zoom url", url),
        ("zoommtg url", zoom_target or "(browser fallback)"),
        ("start", f"{target:%Y-%m-%d %H:%M}"),
        ("output dir", str(output_dir)),
        ("obs endpoint", f"{config.host}:{config.port}"),
        ("obs password", "set" if config.password else "(empty)"),
        ("obs process", "running" if is_obs_running() else "not running"),
        ("obs exe", str(find_obs_exe(obs_exe) or "(not found)")),
        ("windows", "yes" if is_windows() else "no (recording drive unavailable)"),
    ]
    for label, value in rows:
        console.print(f"{label:<14}: {value}")

    controller = ObsController(config)
    try:
        version = controller.connect()
        console.print(f"{'obs version':<14}: {version}")
        console.print(f"{'obs recording':<14}: {controller.is_recording()}")
    except ObsError as exc:
        console.print(f"[red]OBS check failed: {exc}[/]")
        return EXIT_OBS
    finally:
        controller.close()

    console.print("[green]preflight OK[/]")
    return EXIT_OK


@dataclass(frozen=True)
class SessionResult:
    exit_code: int
    path: str | None = None
    interrupted: bool = False
    shots_dir: Path | None = None
    chat_log: Path | None = None


def _sweep_empty_recordings(directory: Path, since: datetime) -> int:
    """Delete zero-byte recordings this session produced.

    A crash between ``StartRecord`` and the first flushed frame leaves a 0-byte file (an mp4 that never got its
    footer, or an mkv killed inside its first second). They are unusable, they clutter the folder, and a later
    ``find_recent_recording`` could otherwise pick one as "the" recording.
    """
    removed = 0
    cutoff = since.timestamp() - 5
    try:
        entries = list(directory.iterdir())
    except OSError:
        return 0
    for entry in entries:
        if entry.suffix.lower() not in RECORDING_SUFFIXES:
            continue
        try:
            stat = entry.stat()
        except OSError:
            continue
        if stat.st_size == 0 and stat.st_mtime >= cutoff:
            try:
                entry.unlink()
                removed += 1
            except OSError:
                continue
    return removed


def _verify_recording(
    controller: ObsController,
    reported: str | None,
    output_path: Path,
    since: datetime,
) -> str | None:
    """Confirm a non-empty file exists, waiting briefly for OBS to flush it.

    Falls back to OBS's own configured folder when it ignored --output-dir.
    """
    directories = [output_path]
    try:
        obs_directory = controller.record_directory()
    except ObsError:
        # OBS died (the usual reason we are here); its own folder is simply unknown.
        obs_directory = None
    if obs_directory:
        directories.append(obs_directory)

    deadline = time.monotonic() + 5.0
    while True:
        if reported:
            candidate = Path(reported)
            try:
                if candidate.is_file() and candidate.stat().st_size > 0:
                    return str(candidate)
            except OSError:
                pass
        found = find_recent_recording(directories, since)
        if found is not None:
            return str(found)
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.5)


def _record_session(
    *,
    url: str,
    output_path: Path,
    config: ObsConfig,
    obs_exe: str | None,
    launch_mode: str,
    join_timeout: float,
    join_delay: float,
    max_duration: float,
    close_grace: float,
    keep_recording_on_interrupt: bool,
    min_free_gb: float = 2.0,
    should_stop: Callable[[], bool] | None = None,
    window_classes: tuple[str, ...] = (),
    window_title: str | None = None,
    passcode: str | None = None,
    email: str | None = None,
    auto_accept: bool = False,
    auto_accept_seconds: float = 20.0,
    waiting_room_timeout: float = 0.0,
    notify_url: str | None = None,
    steal_meeting: bool = True,
    quality: str = "auto",
    mic: bool = False,
) -> SessionResult:
    """Open the meeting, record it, stop when the window closes. Never raises Exit."""
    should_stop = should_stop or (lambda: False)
    title_pattern = None
    if window_title:
        try:
            title_pattern = re.compile(window_title, re.IGNORECASE)
        except re.error as exc:
            log.error("invalid --window-title %r: %s", window_title, exc)
            return SessionResult(1)

    session_started = datetime.now()
    if min_free_gb:
        try:
            output_path.mkdir(parents=True, exist_ok=True)
            free_gb = shutil.disk_usage(output_path).free / 1_000_000_000
        except OSError as exc:
            log.error("cannot check free space in %s: %s", output_path, exc)
            return SessionResult(EXIT_DISK)
        if free_gb < min_free_gb:
            log.error(
                "only %.1f GB free in %s; need %.1f GB (lower --min-free-gb to override)",
                free_gb,
                output_path,
                min_free_gb,
            )
            return SessionResult(EXIT_DISK)

    if not is_windows():
        log.error("this tool drives the Windows Zoom client; Windows is required")
        return SessionResult(1)

    # A locked session makes every window capture black, so this is caught before anything is launched rather
    # than ten seconds into the file. Unknown failures report "not locked": a diagnostic must not block a meeting.
    if desktop_locked():
        log.error(
            "the Windows session is locked: window capture would record a black rectangle with audio; "
            "unlock and run again (the entry stays pending)"
        )
        return SessionResult(EXIT_SESSION)

    # A pasted invite carries the passcode in prose; canonicalise once so the URI has ?pwd= and no dialog is
    # needed. An unparseable URL is left exactly as given (the browser fallback may still handle it).
    room = invite.parse(url)
    join_url = room.url or url
    effective_passcode = passcode or room.passcode
    if join_url != url.strip():
        log.info("using join link %s (from the pasted invitation)", join_url)

    # A stale .sentinel makes OBS open a "Crash Detected / safe mode" modal that blocks the WebSocket server.
    clear_crash_flag()
    log.info("launching Zoom: %s", join_url)
    try:
        launch_meeting(join_url, mode=launch_mode, passcode=effective_passcode)
    except (OSError, RuntimeError) as exc:
        log.error("could not launch Zoom: %s", exc)
        return SessionResult(1)

    shots_dir = output_path / "_shots" / session_started.strftime("%Y%m%d-%H%M%S")
    chat_log = chat.ChatLog(output_path / f"{session_started:%Y%m%d-%H%M%S}_chat.txt")

    def on_alert(alert) -> None:
        log.error(
            "needs_attention: unhandled Zoom dialog %s %r (shot: %s)",
            alert.cls,
            alert.title,
            alert.screenshot or "none",
        )
        notify.send(
            notify_url,
            notify.Event(
                notify.NEEDS_ATTENTION,
                meeting=alert.title or alert.cls,
                detail=(alert.text or "")[:300],
            ),
        )

    rules = dialogs.load_rules()
    if not steal_meeting:
        rules = rules.without("leave-and-join")
        log.info("--no-steal-meeting: leaving a meeting Zoom is already in will raise needs_attention")

    watcher = DialogWatcher(
        rules=rules,
        dry_run=not auto_accept,
        shots_dir=shots_dir,
        email=email or zoom_account.discover(),
        on_alert=on_alert,
        chat_config=chat.load_config(),
        chat_log=chat_log,
    )
    watcher.start()

    try:
        window = find_meeting_window(
            timeout=join_timeout,
            extra_classes=window_classes,
            title_pattern=title_pattern,
        )
    except WindowNotFound as exc:
        log.error("%s", exc)
        return SessionResult(EXIT_NO_WINDOW)

    try:
        maximize(window.hwnd)
    except OSError as exc:
        log.warning("could not maximise the Zoom window: %s", exc)
    else:
        log.info("Zoom window hwnd=%#x is maximised", window.hwnd)

    if join_delay > 0:
        log.info("waiting %.0fs for Zoom to settle before recording", join_delay)
        try:
            time.sleep(join_delay)
        except KeyboardInterrupt:
            console.print("[yellow]cancelled before the recording started[/]")
            return SessionResult(EXIT_OK, interrupted=True)

    controller = ObsController(config)
    try:
        controller.connect()
    except ObsError as exc:
        log.warning("%s", exc)
        if is_obs_running():
            # The process exists but the server is not listening *yet* — Windows is slow to start OBS, and a
            # scheduled run often begins seconds after login. Give it the same grace as a launch we do ourselves.
            log.info("OBS is running but not listening yet; waiting up to %.0fs for its WebSocket", 45.0)
            try:
                wait_for_websocket(controller)
            except ObsError:
                controller.close()
                log.error(
                    "OBS is running but its WebSocket server never came up; enable "
                    "Tools > WebSocket Server Settings (port 4455) and pass --obs-password "
                    "when authentication is on"
                )
                return SessionResult(EXIT_OBS)
            log.info("OBS is reachable now; continuing")
        else:
            exe = find_obs_exe(obs_exe)
            if exe is None:
                controller.close()
                log.error("OBS is not running and obs64.exe could not be found; pass --obs-exe")
                return SessionResult(EXIT_OBS)
            log.info("OBS is not running; launching %s", exe)
            launch_obs(exe, start_recording=False)
            try:
                wait_for_websocket(controller)
            except ObsError as late:
                controller.close()
                log.error("%s; OBS was launched but is not recording", late)
                return SessionResult(EXIT_OBS)

    recording_format = controller.recording_format()
    if recording_format and recording_format.lower() in {"mp4", "mov"}:
        log.warning(
            "OBS is recording to %s; a crash or forced kill can leave the file "
            "unplayable — set OBS's recording format to mkv",
            recording_format,
        )

    recording_started = False
    keep_recording = False
    saved_path: str | None = None
    interrupted = False
    exit_code = EXIT_OK
    try:
        if controller.is_recording():
            log.error("OBS is already recording; refusing to take over an existing recording")
            return SessionResult(1)
        if not controller.ensure_record_dir(output_path):
            log.warning("OBS keeps its configured recording directory")
        # mkv is written incrementally, so a crash still leaves a playable file (an mp4 does not — measured
        # 0 bytes); postprocess remuxes it to mp4 after the stop.
        controller.ensure_recording_format("mkv")
        if quality in QUALITY_SIZES:
            controller.set_video_size(*QUALITY_SIZES[quality])
        try:
            scene.prepare(controller.call, window, mic=mic)
        except Exception as exc:  # noqa: BLE001 - never block a recording on scene setup
            log.warning(
                "could not configure the OBS scene (%s); recording whatever OBS has selected", exc
            )
        try:
            controller.start_record()
        except ObsError as exc:
            log.error("could not start the OBS recording: %s", exc)
            return SessionResult(EXIT_RECORD)
        except KeyboardInterrupt:
            # OBS may have accepted StartRecord before the interrupt landed.
            with suppress(ObsError):
                controller.stop_record(timeout=10.0)
            console.print("[yellow]interrupted while starting the recording[/]")
            return SessionResult(EXIT_OK, interrupted=True)
        recording_started = True

        if max_duration:
            log.info("recording until the meeting ends (safety cap %.0fs)", max_duration)
        else:
            log.info("recording until the host closes the meeting (no time limit)")

        def repoint(new_window) -> None:
            """Keep OBS pointed at the current meeting window (waiting room → meeting, recreations)."""
            log.info(
                "meeting window changed to %s (%r); re-pointing the OBS capture",
                new_window.cls,
                new_window.title,
            )
            scene.prepare(controller.call, new_window, mic=mic)

        def capture_luma() -> int | None:
            return scene.source_luma(controller.call)

        def report_black(detail: str) -> None:
            log.error("needs_attention: %s", detail)
            notify.send(
                notify_url,
                notify.Event(
                    notify.NEEDS_ATTENTION,
                    meeting=_recording_title(window.title, url),
                    detail=detail,
                ),
            )

        def repair_capture() -> None:
            """A black frame usually means a minimised, hidden or recreated window: reveal it, then re-point.

            Re-pointing at a window that is not visible would capture black again, so the reveal comes first and
            the window is looked up again afterwards (revealing can recreate the capture handle). Zoom sometimes
            hides the meeting window outright instead of minimising it (2026-11-28: two hidden
            ``ConfMultiTabContentWndClass`` windows, every frame black, and the visible-only lookup found none).
            """

            def live_window() -> WindowInfo | None:
                return current_meeting_window(
                    extra_classes=window_classes,
                    title_pattern=title_pattern,
                    allow_hidden=True,
                )

            target = live_window() or window
            if target is None:
                return
            revealed = show_window(target.hwnd)
            restored = restore_window(target.hwnd)
            if revealed or restored:
                log.info(
                    "the meeting window was %s; restored it",
                    "hidden" if revealed else "minimised",
                )
                time.sleep(0.4)
                target = live_window() or target
            scene.prepare(controller.call, target, mic=mic)

        def monitor_once() -> int:
            return _monitor(
                controller,
                max_duration,
                close_grace,
                should_stop,
                window_classes,
                title_pattern,
                on_window_change=repoint,
                waiting_room_timeout=waiting_room_timeout,
                output_path=output_path,
                min_free_gb=min_free_gb,
                capture_luma=capture_luma,
                on_black=report_black,
                # Re-point at the *current* window, not the one captured at start: a black frame usually means
                # the window was recreated or minimised, and re-preparing a stale handle would not help.
                repoint_capture=repair_capture,
            )

        exit_code = monitor_once()
        part_index = 1
        resumes = 0
        # A clean "OBS stopped the recording" and a dead WebSocket look different from the outside, but both mean
        # the same thing: the recording ended while the meeting did not. A force-killed OBS is always EXIT_LOST.
        def attempt_resume() -> int | None:
            """Relaunch OBS and restart the recording. Returns the new exit code, or ``None`` to stop trying."""
            nonlocal controller, part_index
            alive = current_meeting_window(
                extra_classes=window_classes, title_pattern=title_pattern, allow_hidden=True
            )
            if alive is None:
                log.error("OBS stopped and the meeting window is gone; nothing left to record")
                return None
            log.warning(
                "OBS stopped recording on its own (exit %s); resuming as part %d (OBS will be relaunched)",
                exit_code,
                part_index + 1,
            )
            notify.send(
                notify_url,
                notify.Event(
                    notify.NEEDS_ATTENTION,
                    meeting=_recording_title(alive.title, url),
                    detail=f"OBS stopped mid-meeting; resumed as part {part_index + 1}",
                ),
            )
            # Close the orphaned part properly and file it before starting a new one.
            with suppress(ObsError):
                controller.stop_record(timeout=5.0)
            partial = _verify_recording(controller, None, output_path, session_started)
            with suppress(ObsError):
                controller.close()
            if partial:
                part_recording = postprocess.finalize(
                    Path(partial),
                    output_path,
                    session_started,
                    _part_title(_recording_title(alive.title, url, watcher.prejoin_title), part_index),
                )
                log.info(
                    "part %d kept: %s (%.0fs)",
                    part_index,
                    part_recording.path,
                    part_recording.duration_sec,
                )
            else:
                swept = _sweep_empty_recordings(output_path, session_started)
                if swept:
                    log.warning(
                        "part %d was too short to keep (killed before OBS flushed a frame); "
                        "removed %d empty file(s)",
                        part_index,
                        swept,
                    )
            part_index += 1

            exe = find_obs_exe(obs_exe)
            if exe is None:
                log.error("OBS is not installed any more; the rest of the meeting will not be recorded")
                return None
            clear_crash_flag()
            launch_obs(exe, start_recording=False)
            controller = ObsController(config)
            try:
                wait_for_websocket(controller)
            except ObsError as exc:
                log.error("relaunched OBS but its WebSocket never came up: %s", exc)
                return None
            try:
                if not controller.ensure_record_dir(output_path):
                    log.warning("OBS keeps its configured recording directory")
                controller.ensure_recording_format("mkv")
                scene.prepare(controller.call, alive, mic=mic)
                controller.start_record()
            except (ObsError, scene.SceneError) as exc:
                log.error("could not restart the recording after the OBS crash: %s", exc)
                return None
            log.info("recording resumed with a new OBS instance (part %d)", part_index)
            return monitor_once()

        while exit_code in (EXIT_RECORD, EXIT_LOST) and resumes < MAX_OBS_RESUMES:
            resumes += 1
            try:
                resumed = attempt_resume()
            except Exception as exc:  # noqa: BLE001 - a failed resume must not skip the finalize below
                log.error("could not resume after the OBS failure: %s: %s", type(exc).__name__, exc)
                break
            if resumed is None:
                break
            exit_code = resumed
    except KeyboardInterrupt:
        interrupted = True
        if keep_recording_on_interrupt:
            keep_recording = True
            log.warning("interrupted; leaving the OBS recording running")
        else:
            log.info("interrupted; stopping the recording")
    finally:
        watcher.stop()
        log.info("dialog watcher: %s", watcher.summary())
        if not keep_recording and recording_started:
            reported: str | None = None
            try:
                reported = controller.stop_record()
            except ObsError as exc:
                log.error("could not stop the OBS recording: %s", exc)
                exit_code = exit_code or EXIT_LOST
            saved_path = _verify_recording(
                controller, reported, output_path, session_started
            )
            if saved_path:
                recording = postprocess.finalize(
                    Path(saved_path),
                    output_path,
                    session_started,
                    _part_title(_recording_title(window.title, url, watcher.prejoin_title), part_index),
                )
                saved_path = str(recording.path)
                picture = postprocess.sample_luma(recording.path)
                tail = postprocess.sample_luma(
                    recording.path, at=max(recording.duration_sec - 2.0, 0.0)
                )
                log.info(
                    "recording ready: %s (%.0fs, %.1f MB, video=%s audio=%s, picture=%s%s, tail=%s)",
                    recording.path,
                    recording.duration_sec,
                    recording.size_bytes / 1_000_000,
                    recording.has_video,
                    recording.has_audio,
                    "unknown" if picture is None else picture,
                    ", remuxed" if recording.remuxed else "",
                    "unknown" if tail is None else tail,
                )
                worst = min(
                    (value for value in (picture, tail) if value is not None), default=None
                )
                if not recording.ok:
                    exit_code = exit_code or EXIT_NO_FILE
                elif worst is not None and worst <= postprocess.BLACK_FRAME_LUMA:
                    # Valid streams, valid duration, black picture: exactly the file that slipped through on
                    # 2026-11-15 because nothing looked at the frames after the session. The tail is checked
                    # because a meeting that ends leaves OBS pointed at a dead window (measured 2026-11-28).
                    log.error(
                        "needs_attention: the finished file is black (max luma %s, tail %s): %s",
                        picture,
                        tail,
                        recording.path,
                    )
                    notify.send(
                        notify_url,
                        notify.Event(
                            notify.NEEDS_ATTENTION,
                            meeting=_recording_title(window.title, url, watcher.prejoin_title),
                            path=str(recording.path),
                            detail=f"recording is black (max luma {worst})",
                        ),
                    )
            else:
                log.error(
                    "no recording file found in %s or OBS's folder", output_path
                )
                exit_code = exit_code or EXIT_NO_FILE
            # A crash before OBS flushed a frame leaves a 0-byte file; never leave it behind.
            _sweep_empty_recordings(output_path, session_started)
        controller.close()

    return SessionResult(
        exit_code,
        saved_path,
        interrupted,
        shots_dir,
        chat_log.path if chat_log.written else None,
    )


def _record_session_awake(**kwargs) -> SessionResult:
    """`_record_session` with the display held awake; Windows clears the flag when this process ends."""
    with display_awake() as granted:
        if not granted:
            log.warning("could not keep the display awake; a screen blank would record black")
        return _record_session(**kwargs)


def _write_report(
    schedule_path: str | Path, record: dict[str, object], shots_dir: Path | None
) -> Path | None:
    """Write ``logs/reports/<stamp>-<entry>.html`` for this session, or ``None`` without a shots folder.

    A session that never saw a dialog has no screenshots — the recorder only creates that folder when it writes
    one — and that used to raise here, so every clean join logged "could not write the run report".
    """
    if shots_dir is None:
        return None
    shots: list[Path] = []
    if Path(shots_dir).is_dir():
        shots = sorted(path for path in Path(shots_dir).iterdir() if path.is_file())
    try:
        directory = Path(schedule_path).expanduser().resolve().with_name("logs") / "reports"
        directory.mkdir(parents=True, exist_ok=True)
        stamp = str(record["ts"]).replace(":", "").replace("-", "")
        target = directory / f"{stamp}-{record.get('entry') or 'manual'}.html"
        target.write_text(report.render(record, shots), encoding="utf-8")
        return target
    except OSError as exc:
        log.warning("could not write the run report: %s", exc)
        return None


def _log_session(
    schedule_path: str | Path,
    *,
    entry_id: str | None,
    meeting: str,
    scheduled: str,
    result: SessionResult,
    seconds: int,
) -> None:
    """Append the outcome to ``logs/runs.jsonl``. Bookkeeping never fails a recording."""
    record: dict[str, object] = {
        "ts": datetime.now().isoformat(timespec="seconds"),
        "entry": entry_id,
        "meeting": meeting,
        "scheduled": scheduled,
        "status": "done" if result.exit_code == EXIT_OK else "failed",
        "exit_code": result.exit_code,
        "seconds": seconds,
        "path": str(result.path) if result.path else "",
        "detail": "interrupted" if result.interrupted else "",
    }
    if result.chat_log is not None:
        record["chat"] = str(result.chat_log)
    written = _write_report(schedule_path, record, result.shots_dir)
    if written is not None:
        record["report"] = str(written)
    try:
        append_run(schedule_path, record)
    except OSError as exc:
        log.warning("could not append to the run log: %s", exc)

