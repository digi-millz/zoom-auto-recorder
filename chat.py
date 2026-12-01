"""Zoom's in-meeting chat panel: open it, follow the newest message, transcribe what it shows.

Zoom exposes no API for the chat, so this reads the same frame the dialog watcher already captures:

* OPEN vs CLOSED comes from chrome that exists in exactly one state. The composer ("Everyone … Type a message
  here") only exists while the panel is open; the toolbar button is always there. Anything else is UNKNOWN.
* The panel is opened by clicking the **located** "Chat" label in the meeting toolbar — never a window fraction.
* Zoom scrolls the panel by itself while it is pinned at the bottom. When it is not, Zoom shows a "new
  messages" indicator, and that indicator is clicked by label. No wheel, no PageDown, no Ctrl+End: keystrokes
  without a located target are what `AGENTS.md` rule 4 forbids.
* Every line inside the pane is appended once to a sidecar transcript, so the chat survives even if the recorded
  pixels are unreadable. The merge tolerates the overlap between two 700 ms polls.

Labels, bands and limits are data (`rules.json` -> `"chat"`), because Zoom's layout is version-dependent. A window
this module cannot classify makes the watcher do nothing and warn once, never click and hope.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Sequence

import dialogs
from ocr import Word

log = logging.getLogger(__name__)

OPEN = "open"
CLOSED = "closed"
UNKNOWN = "unknown"

# Lines remembered from previous views: enough to overlap a scrolled pane, small enough to stay trivial.
TRANSCRIPT_TAIL = 400


@dataclass(frozen=True)
class ChatConfig:
    """Where the panel's pieces sit. Values are fractions of the window or OCR labels (data, not code)."""

    enabled: bool = True
    open_labels: tuple[str, ...] = ("Chat",)
    header_labels: tuple[str, ...] = ("Chat",)
    composer_labels: tuple[str, ...] = ("Type a message here", "Type a message", "Send to", "Everyone")
    new_message_labels: tuple[str, ...] = (
        "New messages",
        "New message",
        "1 new message",
        "Jump to latest",
    )
    chrome_labels: tuple[str, ...] = (
        "Chat",
        "Everyone",
        "Send",
        "Send to",
        "Type a message here",
        "Type a message",
    )
    # A panel header is in the top band; the meeting toolbar and the composer are in the bottom band.
    header_bottom: float = 0.35
    toolbar_top: float = 0.55
    composer_top: float = 0.6
    # Padding from the composer's left edge to the pane's left edge.
    indent: int = 12
    # How often the panel may be clicked open per run. A toggle clicked twice closes it again.
    max_opens: int = 2

    @classmethod
    def from_dict(cls, raw: dict[str, object]) -> "ChatConfig":
        """Build from the ``"chat"`` object of ``rules.json``; bad or missing fields keep the default."""
        base = cls()

        def labels(key: str, default: tuple[str, ...]) -> tuple[str, ...]:
            value = raw.get(key)
            if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
                return default
            cleaned = tuple(item for item in value if item.strip())
            return cleaned or default

        def fraction(key: str, default: float) -> float:
            value = raw.get(key)
            if isinstance(value, (int, float)) and 0.0 < float(value) < 1.0:
                return float(value)
            return default

        def count(key: str, default: int) -> int:
            value = raw.get(key)
            if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 20:
                return value
            return default

        enabled = raw.get("enabled", base.enabled)
        return cls(
            enabled=enabled if isinstance(enabled, bool) else base.enabled,
            open_labels=labels("open_labels", base.open_labels),
            header_labels=labels("header_labels", base.header_labels),
            composer_labels=labels("composer_labels", base.composer_labels),
            new_message_labels=labels("new_message_labels", base.new_message_labels),
            chrome_labels=labels("chrome_labels", base.chrome_labels),
            header_bottom=fraction("header_bottom", base.header_bottom),
            toolbar_top=fraction("toolbar_top", base.toolbar_top),
            composer_top=fraction("composer_top", base.composer_top),
            indent=count("indent", base.indent),
            max_opens=count("max_opens", base.max_opens),
        )


@dataclass(frozen=True)
class Target:
    """A click in frame pixels, for a label that was actually read."""

    x: int
    y: int
    label: str


@dataclass(frozen=True)
class Probe:
    state: str
    header: dialogs.Line | None = None
    composer: dialogs.Line | None = None
    pane_left: int | None = None


def _contains(text: str, label: str) -> bool:
    wanted = dialogs.normalize(label)
    return bool(wanted) and wanted in dialogs.normalize(text)


@dataclass(frozen=True)
class Decision:
    state: str
    open_target: Target | None = None
    scroll_target: Target | None = None
    lines: tuple[str, ...] = ()


def _same(text: str, label: str) -> bool:
    wanted = dialogs.normalize(label)
    return bool(wanted) and dialogs.normalize(text) == wanted


def _starts(text: str, label: str) -> bool:
    wanted = dialogs.normalize(label)
    return bool(wanted) and dialogs.normalize(text).startswith(wanted)


def _header_line(
    lines: Sequence[dialogs.Line], config: ChatConfig, size: tuple[int, int]
) -> dialogs.Line | None:
    limit = config.header_bottom * size[1]
    for line in lines:
        if line.box.y < limit and any(_same(line.text, label) for label in config.header_labels):
            return line
    return None


def _composer_line(
    lines: Sequence[dialogs.Line], config: ChatConfig, size: tuple[int, int]
) -> dialogs.Line | None:
    floor = config.composer_top * size[1]
    found: dialogs.Line | None = None
    for line in lines:
        if line.box.y < floor:
            continue
        if any(_starts(line.text, label) for label in config.composer_labels):
            found = line
    return found


def _toolbar_word(
    words: Sequence[Word], config: ChatConfig, size: tuple[int, int]
) -> Word | None:
    floor = config.toolbar_top * size[1]
    for word in words:
        if word.y >= floor and any(_same(word.text, label) for label in config.open_labels):
            return word
    return None


def probe(words: Sequence[Word], size: tuple[int, int], config: ChatConfig) -> Probe:
    """Classify the meeting window as chat OPEN / CLOSED / UNKNOWN.

    OPEN requires the composer, not just a "Chat" heading: Zoom's meeting chrome can carry the word in a tab or
    toolbar even while the panel is closed, and a wrong ``open`` would suppress the click that opens it.
    """
    if not words:
        return Probe(UNKNOWN)
    lines = dialogs.lines_of(words)
    header = _header_line(lines, config, size)
    composer = _composer_line(lines, config, size)
    if composer is not None:
        return Probe(OPEN, header=header, composer=composer, pane_left=composer.box.x - config.indent)
    if _toolbar_word(words, config, size) is not None:
        return Probe(CLOSED)
    return Probe(UNKNOWN, header=header)


def open_target(words: Sequence[Word], size: tuple[int, int], config: ChatConfig) -> Target | None:
    """The toolbar label that opens the panel, or ``None`` when it was not read."""
    word = _toolbar_word(words, config, size)
    if word is None:
        return None
    return Target(word.x + word.width // 2, word.y + word.height // 2, word.text)


def _pane_lines(
    lines: Sequence[dialogs.Line], state: Probe, config: ChatConfig
) -> list[dialogs.Line]:
    """Lines that are chat content: right of the pane edge, between the header and the composer."""
    if state.pane_left is None or state.composer is None:
        return []
    top = (state.header.box.y + state.header.box.height) if state.header is not None else 0
    bottom = state.composer.box.y
    result: list[dialogs.Line] = []
    for line in lines:
        if line.box.y < top or line.box.y + line.box.height > bottom:
            continue
        if line.box.x < state.pane_left - config.indent:
            continue
        if any(_starts(line.text, label) for label in config.chrome_labels):
            continue
        if not line.text.strip():
            continue
        result.append(line)
    return result


def transcript(
    words: Sequence[Word], size: tuple[int, int], config: ChatConfig, state: Probe | None = None
) -> tuple[str, ...]:
    """The chat lines currently visible, top to bottom. Empty unless the panel is clearly open."""
    state = state or probe(words, size, config)
    if state.state != OPEN:
        return ()
    return tuple(
        line.text
        for line in _pane_lines(dialogs.lines_of(words), state, config)
        if not any(_contains(line.text, label) for label in config.new_message_labels)
    )


def scroll_target(
    words: Sequence[Word], size: tuple[int, int], config: ChatConfig, state: Probe | None = None
) -> Target | None:
    """Zoom's "new messages" indicator, if OCR can see it. Clicking it returns the pane to the newest line."""
    state = state or probe(words, size, config)
    if state.state != OPEN:
        return None
    for line in _pane_lines(dialogs.lines_of(words), state, config):
        if len(line.words) > 5:
            continue
        if not any(_contains(line.text, label) for label in config.new_message_labels):
            continue
        box = line.box
        return Target(box.x + box.width // 2, box.y + box.height // 2, line.text)
    return None


def decide(words: Sequence[Word], size: tuple[int, int], config: ChatConfig) -> Decision:
    """One poll's chat work: transcript lines, plus at most one click (open, or jump to newest)."""
    if not config.enabled or not words:
        return Decision(UNKNOWN)
    state = probe(words, size, config)
    if state.state == CLOSED:
        return Decision(CLOSED, open_target=open_target(words, size, config))
    if state.state != OPEN:
        return Decision(UNKNOWN)
    return Decision(
        OPEN,
        scroll_target=scroll_target(words, size, config, state),
        lines=transcript(words, size, config, state),
    )


def merge(seen: Sequence[str], view: Sequence[str]) -> list[str]:
    """Lines at the end of ``view`` that were not in ``seen``.

    Two polls show overlapping windows of the same conversation, so the largest suffix of ``seen`` that is also a
    prefix of ``view`` is the overlap and only the remainder is new. Without any overlap the pane moved somewhere
    else, and the whole view is treated as new rather than silently dropped.
    """
    old = list(seen)
    new = [line for line in view if line.strip()]
    if not new:
        return []
    if not old:
        return new
    for size in range(min(len(old), len(new)), 0, -1):
        if old[-size:] == new[:size]:
            return new[size:]
    return new


@dataclass
class ChatLog:
    """Append-only transcript of what the pane showed, one line per first sighting."""

    path: Path
    seen: list[str] = field(default_factory=list)
    written: int = 0

    def record(self, lines: Sequence[str], when: datetime) -> int:
        """Append the new lines and return how many were written. Raises ``OSError`` for the caller to report."""
        view = [line.strip() for line in lines if line.strip()]
        new = merge(self.seen, view)
        if not new:
            return 0
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fresh = not self.path.exists()
        stamp = when.strftime("%H:%M:%S")
        with self.path.open("a", encoding="utf-8") as handle:
            if fresh:
                handle.write(
                    "# Zoom chat transcript — OCR from the meeting window; times are when a line first appeared.\n"
                )
            for line in new:
                handle.write(f"[{stamp}] {line}\n")
        self.seen = (self.seen + new)[-TRANSCRIPT_TAIL:]
        self.written += len(new)
        return len(new)


def load_config(path: str | Path | None = None) -> ChatConfig:
    """Read ``rules.json`` -> ``"chat"``; a missing file or section keeps the defaults (chat on)."""
    if path is None:
        path = Path(__file__).with_name("rules.json")
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        log.debug("using the default chat config (%s)", exc)
        return ChatConfig()
    section = payload.get("chat") if isinstance(payload, dict) else None
    if not isinstance(section, dict):
        return ChatConfig()
    return ChatConfig.from_dict(section)
