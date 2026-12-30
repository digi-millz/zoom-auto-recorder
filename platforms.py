"""Which conferencing platform an entry records, and the facts that differ between them.

Pure data plus URL parsing: the Windows edges (window enumeration in ``window_manager``, launching in
``browser``) read these values instead of hard-coding Zoom. Three platforms exist:

* **Zoom** — a desktop client. One ``zoommtg://`` URL, windows owned by ``zoom.exe`` with Zoom's window classes.
* **Demio** and **Google Meet** — websites. Recorded from an ``--app=`` browser window opened in a dedicated
  profile (see ``browser``), which is what makes the window identifiable and lets OBS capture one process's audio.

The rule scope of the live window comes from here too: Zoom dialogs use ``dialog``/``prejoin``/``meeting``,
a web page uses ``browser`` so the client's dialog rules can never fire on a page full of ordinary text.
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlparse

# Browser top-level window class. Chrome and Edge both build on Chromium and use the same class name, which is
# why the recording window is selected by *profile* (browser.py) and this set is only a sanity filter.
BROWSER_WINDOW_CLASSES = frozenset({"Chrome_WidgetWin_1", "Chrome_WidgetWin_0"})

CLIENT = "client"
BROWSER = "browser"

# How OBS gets a picture of the meeting. Zoom's client windows render through DXGI/BitBlt window capture;
# Chromium windows render black through *every* window-capture method (measured on Edge + OBS 33.0.3,
# 2026-12-29: luma 0 at methods 0/1/2/3), so a browser session captures the monitor the window is maximised on.
CAPTURE_WINDOW = "window"
CAPTURE_DISPLAY = "display"


@dataclass(frozen=True)
class Platform:
    """Everything platform-specific that the recorder needs to know."""

    id: str
    label: str
    kind: str  # CLIENT or BROWSER
    hosts: tuple[str, ...]  # URL host suffixes that belong to this platform
    obs_exe: str  # "<exe>" in OBS's "title:class:exe" window value (browser sessions use the launched browser)
    scope: str  # rule scope of the live window (rules.json)
    chat: bool  # Zoom's toolbar chat OCR — a page's chat is not captured by that logic
    email_prompt: bool  # Zoom's "Enter your email and name" prejoin field
    capture: str = CAPTURE_WINDOW  # how OBS captures this platform's window
    process_names: tuple[str, ...] = ()
    primary_classes: frozenset[str] = frozenset()
    secondary_classes: frozenset[str] = frozenset()
    excluded_classes: frozenset[str] = frozenset()
    home_titles: frozenset[str] = frozenset()
    title_markers: tuple[str, ...] = ()


ZOOM = Platform(
    id="zoom",
    label="Zoom",
    kind=CLIENT,
    hosts=("zoom.us",),
    obs_exe="Zoom.exe",
    scope="meeting",
    chat=True,
    email_prompt=True,
    process_names=("zoom.exe",),
    primary_classes=frozenset(
        {
            "ZPContentViewWndClass",        # meeting content/frame (older builds)
            "ZPMeetingMainWndClass",        # meeting frame
            "ConfMultiTabContentWndClass",  # in-meeting window (Zoom Workplace 7.x)
            "zWaitingRoomWndClass",         # waiting room
            "zChangeNameWndClass",          # pre-join name prompt
        }
    ),
    secondary_classes=frozenset({"zVideoShowWndClass"}),  # fullscreen/pop-out video
    excluded_classes=frozenset({"ZPPTMainFrmWndClass"}),  # Zoom home/Workplace window
    home_titles=frozenset({"zoom", "zoom workplace", "zoom cloud meetings", "zoom meetings"}),
    title_markers=("zoom meeting", "zoom webinar"),
)

DEMIO = Platform(
    id="demio",
    label="Demio",
    kind=BROWSER,
    hosts=("demio.com",),
    obs_exe="chrome.exe",
    scope="browser",
    chat=False,
    email_prompt=False,
    capture=CAPTURE_DISPLAY,
)

MEET = Platform(
    id="meet",
    label="Google Meet",
    kind=BROWSER,
    hosts=("meet.google.com",),
    obs_exe="chrome.exe",
    scope="browser",
    chat=False,
    email_prompt=False,
    capture=CAPTURE_DISPLAY,
)

PLATFORMS = (ZOOM, DEMIO, MEET)
BY_ID = {platform.id: platform for platform in PLATFORMS}
CHOICES = tuple(BY_ID)
AUTO = "auto"


def host_of(url: str) -> str:
    """Lowercased hostname of a link; ``zoom.us/j/1`` (no scheme) works like a URL."""
    text = (url or "").strip()
    if not text:
        return ""
    parsed = urlparse(text if "://" in text else f"https://{text}")
    return (parsed.hostname or "").lower()


def for_url(url: str) -> Platform | None:
    """The platform a join link belongs to, or ``None`` when no host is recognised."""
    text = (url or "").strip()
    if text.lower().startswith("zoommtg://"):
        return ZOOM
    host = host_of(text)
    if not host:
        return None
    for platform in PLATFORMS:
        if any(host == suffix or host.endswith("." + suffix) for suffix in platform.hosts):
            return platform
    return None


def get(platform_id: str | None) -> Platform | None:
    """A platform by id (``None``/``auto``/empty → ``None``). Raises on a typo, so a config error is loud."""
    text = (platform_id or "").strip().lower()
    if not text or text == AUTO:
        return None
    platform = BY_ID.get(text)
    if platform is None:
        raise ValueError(f"unknown platform {platform_id!r}; use {AUTO}, " + ", ".join(CHOICES))
    return platform


def resolve(platform_id: str | None, url: str) -> Platform | None:
    """The platform to record *url* with.

    An explicit id wins, but must not contradict a link that clearly belongs to another platform: recording a
    Meet link "as Demio" would open the wrong page and then fail with no window. An unknown host with an explicit
    id is allowed (a self-hosted or renamed domain).
    """
    chosen = get(platform_id)
    detected = for_url(url)
    if chosen is None:
        return detected
    if detected is not None and detected.id != chosen.id:
        raise ValueError(f"{url!r} is a {detected.label} link, not {chosen.label}")
    return chosen


def id_for(platform_id: str | None, url: str) -> str | None:
    """The id to persist on an entry: detected when known, ``None`` when the link is unrecognised."""
    platform = resolve(platform_id, url)
    return platform.id if platform else None
