"""Run a webinar page in its own browser profile, and close it when the recording ends.

Demio and Google Meet are websites: there is no client window to locate. ``--app=<url>`` gives a window without
tabs or an address bar, and ``--user-data-dir=<profile>`` gives it a process whose command line names that
profile. That is what ``window_manager.iter_profile_windows`` matches on, and it keeps OBS's per-process audio
capture limited to this webinar — no other tab, no other application.

The profile is per platform and per user (``%LOCALAPPDATA%\\zoom-recorder\\browser\\<platform>``), not inside the
recordings folder: it persists a login between sessions, and it must never be mistaken for an output file.
"""

from __future__ import annotations

import logging
import os
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

import psutil

import window_manager

log = logging.getLogger(__name__)

# Relative to the usual install roots; the first one that exists wins. Chrome first (its --app window is what the
# adapter is written against), Edge second because it is present on every supported Windows and is the same engine.
_CHROME = ("Google", "Chrome", "Application", "chrome.exe")
_EDGE = ("Microsoft", "Edge", "Application", "msedge.exe")
_ROOTS = ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")

# Closing a browser is a courtesy first: WM_CLOSE lets Chrome flush the profile, then the profile's processes are
# terminated only if they are still there.
CLOSE_GRACE = 5.0
TERMINATE_GRACE = 3.0


def candidate_paths() -> list[Path]:
    """Every browser install path worth trying, in preference order."""
    roots = [Path(os.environ[root]) for root in _ROOTS if os.environ.get(root)]
    return [root.joinpath(*parts) for parts in (_CHROME, _EDGE) for root in roots]


@dataclass(frozen=True)
class Browser:
    exe: Path


def find_browser(preferred: str | Path | None = None, candidates=None) -> Browser | None:
    """The browser to record with: *preferred* when it exists, else the first install found."""
    if preferred:
        path = Path(preferred)
        return Browser(path) if path.is_file() else None
    for candidate in candidate_paths() if candidates is None else candidates:
        path = Path(candidate)
        if path.is_file():
            return Browser(path)
    return None


def profile_root() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("TEMP") or "."
    return Path(base) / "zoom-recorder" / "browser"


def profile_dir(platform_id: str, root: Path | None = None) -> Path:
    """A stable profile per platform, so a Google sign-in survives from one webinar to the next."""
    return (root or profile_root()) / platform_id


def command(browser: Browser, url: str, profile: Path) -> list[str]:
    """argv for an isolated app window. ``--app=`` is what removes tabs, bookmarks bar and address bar."""
    return [
        str(browser.exe),
        f"--app={url}",
        f"--user-data-dir={profile}",
        "--no-first-run",
        "--no-default-browser-check",
        # A hard kill marks the profile crashed; without this flag the next launch greets the user with a bubble.
        "--disable-session-crashed-bubble",
        # Edge opens a "We are now syncing your browsing data…" flyout in a fresh profile. It is a separate
        # top-level window that takes the foreground, so a click into a form field loses its keystrokes to the
        # flyout (measured 2026-12-29). These flags keep the first-run experience and sync promos out of the way;
        # window_manager.close_extra_profile_windows is the belt-and-braces for anything that still appears.
        "--disable-sync",
        "--disable-background-networking",
        "--no-service-autorun",
        "--disable-component-update",
        "--disable-features=msEdgeFirstRunExperience,msEdgeSidebarV2",
    ]


@dataclass
class BrowserSession:
    """The browser process this session started, and the profile it belongs to."""

    browser: Browser
    profile: Path
    popen: subprocess.Popen
    closed: bool = False

    def close(self) -> None:
        """Close this session's windows and, if they linger, its processes. Idempotent."""
        if self.closed:
            return
        self.closed = True
        asked = 0
        try:
            asked = window_manager.close_profile_windows(self.profile)
        except OSError as exc:  # noqa: BLE001 - closing must never raise out of a finally block
            log.debug("could not ask the browser windows to close: %s", exc)
        log.info("closing the recording browser (%d window(s) asked to close)", asked)
        if self._wait_gone(CLOSE_GRACE):
            return
        for pid in window_manager.profile_pids(self.profile):
            try:
                psutil.Process(pid).terminate()
            except Exception as exc:  # noqa: BLE001 - NoSuchProcess/AccessDenied are both fine here
                log.debug("could not terminate browser pid %s: %s", pid, exc)
        if self._wait_gone(TERMINATE_GRACE):
            return
        for pid in window_manager.profile_pids(self.profile):
            try:
                psutil.Process(pid).kill()
            except Exception as exc:  # noqa: BLE001 - nothing left to try
                log.debug("could not kill browser pid %s: %s", pid, exc)
        log.warning("the recording browser did not exit; closed what it could")

    def _wait_gone(self, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not window_manager.profile_pids(self.profile):
                try:
                    self.popen.wait(timeout=1.0)
                except (subprocess.TimeoutExpired, OSError):
                    pass
                return True
            time.sleep(0.25)
        return not window_manager.profile_pids(self.profile)


def launch(browser: Browser, url: str, profile: Path) -> BrowserSession:
    """Open *url* as an app window in *profile* and return the handle that closes it."""
    profile.mkdir(parents=True, exist_ok=True)
    args = command(browser, url, profile)
    log.info("opening %s in %s (profile %s)", url, browser.exe.name, profile)
    popen = subprocess.Popen(args)
    return BrowserSession(browser=browser, profile=profile, popen=popen)
