"""Launch the Zoom client, locate its meeting window and maximise it (Windows only).

A browser platform (Demio, Google Meet) has no client to launch: ``browser.py`` opens the page in its own profile
and its windows are enumerated by the ``--user-data-dir`` in the process command line (``iter_profile_windows``).

The Windows API is bound lazily and with explicit prototypes: passing an ``HWND``
as a plain Python int truncates it on 64-bit builds, so every function used here
has ``argtypes``/``restype`` set.

Window selection is a pure function over :class:`WindowInfo` values so it can be
tested without a live Zoom instance.
"""

from __future__ import annotations

import ctypes
import logging
import os
import sys
import time
from contextlib import contextmanager
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator, Sequence
from urllib.parse import parse_qs, quote, urlencode, urlparse

import psutil

import platforms

log = logging.getLogger(__name__)

SW_RESTORE = 9
SW_MAXIMIZE = 3
SW_SHOW = 5

# Zoom's window facts live in platforms.ZOOM (one source for the client, the browser platforms and the UI).
PRIMARY_MEETING_CLASSES = platforms.ZOOM.primary_classes
SECONDARY_CLASSES = platforms.ZOOM.secondary_classes
EXCLUDED_CLASSES = platforms.ZOOM.excluded_classes
HOME_TITLES = platforms.ZOOM.home_titles
MEETING_TITLE_MARKERS = platforms.ZOOM.title_markers
BROWSER_WINDOW_CLASSES = platforms.BROWSER_WINDOW_CLASSES
ZOOM_PROCESS = platforms.ZOOM.process_names[0]


class WindowNotFound(RuntimeError):
    """Raised when no meeting window appears before the deadline."""


@dataclass(frozen=True)
class WindowInfo:
    hwnd: int
    pid: int
    title: str
    cls: str
    visible: bool = True
    width: int = 0
    height: int = 0

    @property
    def area(self) -> int:
        return self.width * self.height


# --------------------------------------------------------------------------- #
# URL handling (pure)
# --------------------------------------------------------------------------- #

def to_zoommtg(url: str, passcode: str | None = None) -> str | None:
    """Convert a Zoom join link into a ``zoommtg://`` protocol URL.

    Returns ``None`` when *url* is not a recognisable Zoom join link, in which
    case the caller should fall back to opening it in the browser. Already
    ``zoommtg://`` URLs pass through untouched.
    """
    url = url.strip()
    if url.lower().startswith("zoommtg://"):
        return url

    parsed = urlparse(url if "://" in url else f"https://{url}")
    host = (parsed.hostname or "").lower()
    if "zoom.us" not in host:
        return None

    parts = [p for p in parsed.path.split("/") if p]
    if len(parts) < 2 or parts[0] not in {"j", "s", "w"} or not parts[1].isdigit():
        return None

    params = {"action": "join", "confno": parts[1]}
    pwd = passcode or parse_qs(parsed.query).get("pwd", [None])[0]
    if pwd:
        params["pwd"] = pwd
    return "zoommtg://zoom.us/join?" + urlencode(params, quote_via=quote)


def select_meeting_window(
    windows: Iterable[WindowInfo],
    *,
    platform: platforms.Platform = platforms.ZOOM,
    extra_classes: Iterable[str] = (),
    title_pattern=None,
    allow_hidden: bool = False,
) -> WindowInfo | None:
    """Pick the most likely meeting window from *windows*.

    The meeting frame class outweighs everything so a pop-out video window
    (which is also titled "Zoom Meeting") can never win; ties break on area.

    *allow_hidden* keeps a meeting window that Zoom has hidden (``ShowWindow(SW_HIDE)``) instead of destroyed.
    The join path leaves it off — Zoom shows a window before anyone can join — but the recording monitor turns
    it on, because a hidden meeting window still means the meeting is running (measured 2026-11-28: two hidden
    ``ConfMultiTabContentWndClass`` windows, capture black, and the recorder could not find the meeting at all).

    A browser platform has none of these classes or titles: its window is found by the profile it was launched
    with, so any qualifying Chromium frame from that profile is the meeting.
    """
    if platform.kind == platforms.BROWSER:
        return select_browser_window(windows, allow_hidden=allow_hidden)

    primary = platform.primary_classes or PRIMARY_MEETING_CLASSES
    secondary = platform.secondary_classes or SECONDARY_CLASSES
    excluded = platform.excluded_classes or EXCLUDED_CLASSES
    home_titles = platform.home_titles or HOME_TITLES
    markers = platform.title_markers or MEETING_TITLE_MARKERS

    best: WindowInfo | None = None
    best_key: tuple[int, bool, int] = (0, False, 0)
    for window in windows:
        if (not window.visible and not allow_hidden) or not window.title.strip():
            continue
        if window.cls in excluded:
            continue

        title = window.title.strip().lower()
        score = 0
        if window.cls in primary or window.cls in extra_classes:
            score += 10
        elif window.cls in secondary:
            score += 3
        if title_pattern is not None and title_pattern.search(window.title):
            score += 10
        if any(marker in title for marker in markers):
            score += 1
        if title in home_titles:
            # A *hidden* frame titled "Zoom Workplace" is the meeting window Zoom leaves behind after the call;
            # recording it produces black frames for as long as nobody notices (measured 2026-11-28: 4.16 GB of
            # black after the meeting ended). A visible one can be the waiting room, which is deliberately kept
            # recording until the host admits us or --waiting-room-timeout expires.
            if not window.visible:
                continue
            score -= 5
        if score <= 0:
            continue

        key = (score, window.visible, window.area)
        if key > best_key:
            best, best_key = window, key
    return best


def select_browser_window(
    windows: Iterable[WindowInfo], *, allow_hidden: bool = False
) -> WindowInfo | None:
    """Largest titled Chromium frame (visible beats hidden, larger beats smaller).

    Callers enumerate one dedicated profile (``iter_profile_windows``), so every window seen here belongs to the
    recorder; Chrome's helper windows are untitled and drop out. Nothing is scored on the page title because the
    title is the webinar's, not the platform's.
    """
    best: WindowInfo | None = None
    best_key: tuple[bool, int] = (False, 0)
    for window in windows:
        if window.cls not in BROWSER_WINDOW_CLASSES:
            continue
        if not window.visible and not allow_hidden:
            continue
        if not window.title.strip():
            continue
        key = (window.visible, window.area)
        if best is None or key > best_key:
            best, best_key = window, key
    return best


# --------------------------------------------------------------------------- #
# Win32 bindings
# --------------------------------------------------------------------------- #

if sys.platform == "win32":
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    _user32.EnumWindows.argtypes = [_EnumWindowsProc, wintypes.LPARAM]
    _user32.EnumWindows.restype = wintypes.BOOL
    _user32.IsWindow.argtypes = [wintypes.HWND]
    _user32.IsWindow.restype = wintypes.BOOL
    _user32.IsWindowVisible.argtypes = [wintypes.HWND]
    _user32.IsWindowVisible.restype = wintypes.BOOL
    _user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    _user32.GetWindowTextLengthW.restype = ctypes.c_int
    _user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.GetWindowTextW.restype = ctypes.c_int
    _user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.GetClassNameW.restype = ctypes.c_int
    _user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    _user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    _user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    _user32.GetWindowRect.restype = wintypes.BOOL
    _user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.ShowWindow.restype = wintypes.BOOL
    _user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    _user32.SetForegroundWindow.restype = wintypes.BOOL
    _user32.BringWindowToTop.argtypes = [wintypes.HWND]
    _user32.BringWindowToTop.restype = wintypes.BOOL
    _user32.GetForegroundWindow.argtypes = []
    _user32.GetForegroundWindow.restype = wintypes.HWND
    _user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
    _user32.AttachThreadInput.restype = wintypes.BOOL
    _user32.keybd_event.argtypes = [
        ctypes.c_ubyte, ctypes.c_ubyte, wintypes.DWORD, ctypes.c_size_t
    ]
    _user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    _user32.PostMessageW.restype = wintypes.BOOL
    _user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
    _user32.SetCursorPos.restype = wintypes.BOOL
    _user32.mouse_event.argtypes = [
        wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_size_t
    ]
else:  # pragma: no cover - exercised only off Windows
    _user32 = None


def is_windows() -> bool:
    return _user32 is not None


def _require_windows() -> None:
    if _user32 is None:
        raise RuntimeError("window automation requires Windows")


def _window_text(hwnd: int) -> str:
    length = _user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buffer = ctypes.create_unicode_buffer(length + 1)
    _user32.GetWindowTextW(hwnd, buffer, length + 1)
    return buffer.value


def _class_name(hwnd: int) -> str:
    buffer = ctypes.create_unicode_buffer(256)
    _user32.GetClassNameW(hwnd, buffer, len(buffer))
    return buffer.value


def _process_names(pids: Sequence[int]) -> dict[int, str]:
    """Map pid -> lowercased image name; unknown pids are omitted."""

    names: dict[int, str] = {}
    for pid in dict.fromkeys(pids):
        if not pid:
            continue
        try:
            names[pid] = (psutil.Process(pid).name() or "").lower()
        except Exception:  # AccessDenied / NoSuchProcess / zombie
            continue
    return names


def iter_windows(
    process_names: str | Iterable[str] = ZOOM_PROCESS,
    *,
    pids: Iterable[int] | None = None,
) -> list[WindowInfo]:
    """Enumerate top-level windows owned by *process_names*, or by *pids* when those are given.

    Browsers are found by pid: every Chrome window has the same image name, so the launched profile's process
    command lines (``profile_pids``) are the only thing that distinguishes the recorder's window from the user's
    own browsing.
    """
    _require_windows()
    wanted_pids = set(pids or ())
    if wanted_pids:
        wanted_names: set[str] = set()
    else:
        wanted_names = (
            {process_names.lower()}
            if isinstance(process_names, str)
            else {str(name).lower() for name in process_names}
        )
        if not wanted_names:
            return []
    handles: list[int] = []

    @_EnumWindowsProc
    def _collect(hwnd, _lparam):
        handles.append(hwnd)
        return True

    _user32.EnumWindows(_collect, 0)

    owners: dict[int, int] = {}
    for hwnd in handles:
        pid = wintypes.DWORD()
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value:
            owners[hwnd] = pid.value
    names = {} if wanted_pids else _process_names(list(owners.values()))

    windows: list[WindowInfo] = []
    for hwnd, pid in owners.items():
        if pid not in wanted_pids and names.get(pid) not in wanted_names:
            continue
        rect = wintypes.RECT()
        _user32.GetWindowRect(hwnd, ctypes.byref(rect))
        windows.append(
            WindowInfo(
                hwnd=int(hwnd),
                pid=pid,
                title=_window_text(hwnd),
                cls=_class_name(hwnd),
                visible=bool(_user32.IsWindowVisible(hwnd)),
                width=max(rect.right - rect.left, 0),
                height=max(rect.bottom - rect.top, 0),
            )
        )
    return windows


# Reading every process's command line costs ~55 ms here; the watcher asks once per poll (0.7 s) and the monitor
# once per second, so the answer is cached for one poll interval. Two seconds is well inside the join timeout and
# the close grace, and it keeps a long webinar from burning a core on process enumeration.
PROFILE_CACHE_TTL = 2.0
_profile_cache: dict[str, tuple[float, set[int]]] = {}


def profile_pids(profile_dir: str | Path) -> set[int]:
    """Pids of browser processes launched with *profile_dir* in their command line."""
    needle = str(Path(profile_dir)).lower()
    if not needle:
        return set()
    now = time.monotonic()
    cached = _profile_cache.get(needle)
    if cached is not None and now - cached[0] < PROFILE_CACHE_TTL:
        return set(cached[1])
    found: set[int] = set()
    for proc in psutil.process_iter(["pid", "cmdline"]):
        try:
            command_line = proc.info.get("cmdline") or []
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
        if any(needle in str(part).lower() for part in command_line):
            try:
                found.add(int(proc.info["pid"]))
            except (KeyError, TypeError, ValueError):
                continue
    _profile_cache[needle] = (now, found)
    return set(found)


def iter_profile_windows(profile_dir: str | Path) -> list[WindowInfo]:
    """Top-level windows of the browser processes using *profile_dir*."""
    return iter_windows((), pids=profile_pids(profile_dir))


def close_extra_profile_windows(profile_dir: str | Path, keep_hwnd: int) -> int:
    """Close the profile's visible windows other than *keep_hwnd* (first-run flyouts, promos).

    The profile belongs to the recorder, so anything else in it is browser chrome nobody asked for. Leaving such
    a flyout up is not cosmetic: it is a top-level window that steals the foreground between the click into a form
    field and the keystrokes meant for it (measured 2026-12-29, Edge's sync flyout).
    """
    _require_windows()
    closed = 0
    for window in iter_profile_windows(profile_dir):
        if not window.visible or window.hwnd == keep_hwnd:
            continue
        close_window(window.hwnd)
        closed += 1
    return closed


def close_profile_windows(profile_dir: str | Path) -> int:
    """Ask every visible window of *profile_dir* to close (WM_CLOSE); returns how many were asked."""
    return close_extra_profile_windows(profile_dir, keep_hwnd=0)


def find_process(process_name: str = ZOOM_PROCESS) -> int | None:
    """Return the pid of the first process with *process_name*, else ``None``."""

    target = process_name.lower()
    for proc in psutil.process_iter(["pid", "name"]):
        try:
            if (proc.info.get("name") or "").lower() == target:
                return int(proc.info["pid"])
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return None


def _live_windows(
    platform: platforms.Platform,
    profile_dir: str | Path | None,
    process_name: str | None = None,
) -> list[WindowInfo]:
    """Windows worth selecting from for this platform: the client's processes, or the launched browser profile."""
    if platform.kind == platforms.BROWSER:
        return iter_profile_windows(profile_dir) if profile_dir else []
    return iter_windows(process_name or platform.process_names)


def current_meeting_window(
    process_name: str | None = None,
    *,
    platform: platforms.Platform = platforms.ZOOM,
    profile_dir: str | Path | None = None,
    extra_classes: Iterable[str] = (),
    title_pattern=None,
    allow_hidden: bool = False,
) -> WindowInfo | None:
    """Snapshot of the meeting window right now, or ``None``.

    Used by the recording monitor: re-enumerating avoids treating a window
    recreation (screen share, fullscreen toggle) as the meeting ending.
    """
    _require_windows()
    return select_meeting_window(
        _live_windows(platform, profile_dir, process_name),
        platform=platform,
        extra_classes=extra_classes,
        title_pattern=title_pattern,
        allow_hidden=allow_hidden,
    )


def find_meeting_window(
    *,
    process_name: str | None = None,
    platform: platforms.Platform = platforms.ZOOM,
    profile_dir: str | Path | None = None,
    timeout: float = 300.0,
    poll: float = 1.0,
    extra_classes: Iterable[str] = (),
    title_pattern=None,
) -> WindowInfo:
    """Poll for the meeting window until *timeout* seconds elapse."""
    _require_windows()
    deadline = time.monotonic() + timeout
    last_dump = -1.0

    while True:
        windows = _live_windows(platform, profile_dir, process_name)
        match = select_meeting_window(
            windows,
            platform=platform,
            extra_classes=extra_classes,
            title_pattern=title_pattern,
        )
        if match is not None:
            log.info(
                "found the %s window hwnd=%#x pid=%s class=%r title=%r",
                platform.label,
                match.hwnd,
                match.pid,
                match.cls,
                match.title,
            )
            return match

        now = time.monotonic()
        if windows and now - last_dump >= 5.0:
            last_dump = now
            log.debug(
                "candidate %s windows: %s",
                platform.label,
                [(w.cls, w.title, w.visible) for w in windows],
            )
        if now >= deadline:
            seen = [(w.cls, w.title, w.visible) for w in windows]
            raise WindowNotFound(
                f"no {platform.label} meeting window after {timeout:.0f}s "
                f"(windows seen: {seen})"
            )
        time.sleep(poll)


def is_minimized(hwnd: int) -> bool:
    """True when *hwnd* is minimised (a minimised window captures black)."""
    _require_windows()
    _user32.IsIconic.argtypes = [wintypes.HWND]
    _user32.IsIconic.restype = wintypes.BOOL
    return bool(_user32.IsIconic(hwnd))


def window_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    """Screen-pixel ``(left, top, right, bottom)`` of *hwnd*, or ``None`` when Windows cannot say."""
    _require_windows()
    rect = wintypes.RECT()
    if not _user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return None
    return int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)


def restore_window(hwnd: int) -> bool:
    """Un-minimise *hwnd* without touching a maximised window. Returns whether it was minimised."""
    if not is_minimized(hwnd):
        return False
    _user32.ShowWindow(hwnd, SW_RESTORE)
    return True


def show_window(hwnd: int) -> bool:
    """Make a hidden *hwnd* visible. Returns whether it was hidden."""
    _require_windows()
    if _user32.IsWindowVisible(hwnd):
        return False
    _user32.ShowWindow(hwnd, SW_SHOW)
    return True

def maximize(hwnd: int) -> None:
    """Restore, maximise and raise *hwnd* to the foreground (best effort)."""
    _require_windows()
    _user32.ShowWindow(hwnd, SW_RESTORE)
    if not _user32.ShowWindow(hwnd, SW_MAXIMIZE):
        raise OSError(ctypes.get_last_error(), "ShowWindow(SW_MAXIMIZE) failed")
    force_foreground(hwnd)


def force_foreground(hwnd: int) -> None:
    """Windows may refuse SetForegroundWindow; attach to the FG thread and retry."""
    if _user32.SetForegroundWindow(hwnd):
        return
    foreground = _user32.GetForegroundWindow()
    foreground_tid = _user32.GetWindowThreadProcessId(foreground, None) if foreground else 0
    target_tid = _user32.GetWindowThreadProcessId(hwnd, None)
    if foreground_tid and foreground_tid != target_tid:
        _user32.AttachThreadInput(foreground_tid, target_tid, True)
        try:
            _user32.SetForegroundWindow(hwnd)
            _user32.BringWindowToTop(hwnd)
        finally:
            _user32.AttachThreadInput(foreground_tid, target_tid, False)
    else:  # pragma: no cover - depends on desktop state
        _user32.BringWindowToTop(hwnd)


def is_foreground(hwnd: int) -> bool:
    """True when Windows delivers keyboard input to *hwnd*."""
    _require_windows()
    return _user32.GetForegroundWindow() == hwnd


def bring_to_front(hwnd: int) -> bool:
    """Show, un-minimise and raise *hwnd*, then prove it owns the foreground.

    A synthetic click at absolute coordinates hits whatever is topmost at that point. Windows is allowed to
    refuse a foreground request, so the caller must retry this rather than click and hope.
    """
    _require_windows()
    show_window(hwnd)
    restore_window(hwnd)
    force_foreground(hwnd)
    return is_foreground(hwnd)




MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004


def click_at(x: int, y: int, settle: float = 0.06) -> None:
    """Left-click at absolute screen pixels.

    The caller is responsible for the target: this never decides *where* to click, only that a click happens
    (see ``dialogs.pick`` / ``watcher.DialogWatcher``).
    """
    _require_windows()
    _user32.SetCursorPos(int(x), int(y))
    time.sleep(settle)
    _user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
    time.sleep(0.04)
    _user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
VK_BACK = 0x08
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004


def type_text(text: str, per_char: float = 0.012) -> None:
    """Type *text* into whatever has keyboard focus (Unicode keystrokes, so ``@`` and ``.`` work).

    Used for Zoom's "Enter your email and name" prejoin prompt, which CEF renders as one surface — there is no
    control to set a value on, only the focused field.
    """
    _require_windows()
    for char in text:
        code = ord(char)
        _user32.keybd_event(0, code, KEYEVENTF_UNICODE, 0)
        _user32.keybd_event(0, code, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, 0)
        if per_char:
            time.sleep(per_char)


def clear_field(presses: int = 60) -> None:
    """Empty the focused field by pressing Backspace, so typing never appends to what is already there.

    Measured need: a retry typed the address after a previous attempt had landed, leaving
    "me@example.comme@example.com…" in Zoom's prejoin email box. Backspace in an empty field is a no-op, so this is
    safe even when the field is already clear.
    """
    _require_windows()
    for _ in range(max(0, presses)):
        _user32.keybd_event(VK_BACK, 0, 0, 0)
        _user32.keybd_event(VK_BACK, 0, KEYEVENTF_KEYUP, 0)
        time.sleep(0.004)


def close_window(hwnd: int) -> None:
    """Ask a window to close (WM_CLOSE), used by `probe --leave`."""
    _require_windows()
    _user32.PostMessageW(hwnd, 0x0010, 0, 0)


def is_alive(hwnd: int) -> bool:
    """True while the window handle still refers to a live window."""
    _require_windows()
    return bool(_user32.IsWindow(hwnd))


ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
ES_DISPLAY_REQUIRED = 0x00000002
DESKTOP_READOBJECTS = 0x0001
DESKTOP_SWITCHDESKTOP = 0x0100


def desktop_locked() -> bool:
    """True when the interactive session is locked.

    ``OpenInputDesktop`` fails with access-denied while the workstation is locked, which is exactly the state that
    makes every window capture black — the recording would be a black rectangle with audio. Unknown failures are
    reported as *not* locked: a diagnostic must never block a recording by itself.
    """
    _require_windows()
    _user32.OpenInputDesktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _user32.OpenInputDesktop.restype = ctypes.c_void_p
    _user32.CloseDesktop.argtypes = [ctypes.c_void_p]
    handle = _user32.OpenInputDesktop(0, False, DESKTOP_READOBJECTS | DESKTOP_SWITCHDESKTOP)
    if handle:
        _user32.CloseDesktop(handle)
        return False
    error = ctypes.get_last_error()
    return error in (5, 0x522)  # ERROR_ACCESS_DENIED, ERROR_REQUIRES_INTERACTIVE_WINDOWSTATION


def keep_display_awake(enabled: bool) -> bool:
    """Ask Windows not to blank the display or sleep while a recording is running.

    Returns whether the call succeeded; a failure is logged by the caller, not raised — a stubborn power plan is a
    warning, not a reason to skip a meeting.
    """
    _require_windows()
    set_state = ctypes.windll.kernel32.SetThreadExecutionState  # kernel32, not user32
    set_state.argtypes = [wintypes.DWORD]
    set_state.restype = wintypes.DWORD
    flags = ES_CONTINUOUS | ES_DISPLAY_REQUIRED | ES_SYSTEM_REQUIRED if enabled else ES_CONTINUOUS
    return bool(set_state(flags))


@contextmanager
def display_awake() -> Iterator[bool]:
    """Keep the display on for the duration of the block; yields whether that was granted."""
    ok = keep_display_awake(True)
    try:
        yield ok
    finally:
        keep_display_awake(False)


def launch_meeting(
    url: str, mode: str = "zoommtg", passcode: str | None = None
) -> str:
    """Open *url* with the Zoom client (default) or the default browser.

    Returns the URL that was actually handed to the OS.
    """
    if mode == "zoommtg":
        target = to_zoommtg(url, passcode=passcode)
        if target and hasattr(os, "startfile"):
            try:
                os.startfile(target)  # noqa: S606 - shell protocol handler by design
                log.info("launched Zoom via the zoommtg protocol handler")
                return target
            except OSError as exc:
                log.warning("zoommtg launch failed (%s); falling back to the browser", exc)
        elif target is None:
            log.warning("could not convert %r to a zoommtg URL; using the browser", url)

    import webbrowser

    if not webbrowser.open(url):
        raise RuntimeError(f"could not open {url}")
    log.info("opened the meeting link in the default browser")
    return url
