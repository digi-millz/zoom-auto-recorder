"""Registration walls: fill a page's name/email fields, then submit — decided from OCR words, pure.

A webinar registration page (the Zoom-webinar shape: First name / Last name / Email + "Register") sits between the
recorder and the join control. This module turns one window's OCR words into at most one effect:

* ``Fill`` — click one located field and type a configured value into it;
* ``Submit`` — every field the page asks for is verified, so click the registration button;
* ``Open`` — a landing page with only "Register now": follow it once to reach the form;
* ``Blocked`` — say why it cannot proceed (no name configured, a field that will not take the value).

Nothing is guessed: a field or button is only ever a located OCR word, the watcher proves a typed value landed
before the submit button is considered, and ``max_attempts`` turns a stubborn field into ``needs_attention``
rather than a blind retry loop.

Google's sign-in wall is deliberately *not* handled — it needs a password. The dedicated browser profile is signed
in once by the person; this module never types a credential or clicks "Sign In" (it is on the denylist).
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import dialogs
from ocr import Word

log = logging.getLogger(__name__)

# Fill order: top-to-bottom on the page, and the email is the field that also appears on email-only walls.
ORDER = ("first", "last", "name", "email")

DEFAULT_FIELDS: dict[str, tuple[str, ...]] = {
    "email": ("Email address", "Email", "E-mail address", "E-mail", "Your email"),
    "first": ("First name",),
    "last": ("Last name",),
    "name": ("Full name", "Your name"),
}
DEFAULT_OPEN = ("Register", "Register now", "Sign up", "Reserve my spot", "Save my spot")
DEFAULT_SUBMIT = ("Register", "Register now", "Submit", "Complete registration", "Sign up")


@dataclass(frozen=True)
class Registration:
    """The labels that make a page a registration wall, and how hard to try."""

    enabled: bool = True
    fields: Mapping[str, tuple[str, ...]] = field(default_factory=lambda: dict(DEFAULT_FIELDS))
    open: tuple[str, ...] = DEFAULT_OPEN
    submit: tuple[str, ...] = DEFAULT_SUBMIT
    threshold: float = 0.9
    max_attempts: int = 2

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> Registration:
        raw_fields = data.get("fields")
        fields = dict(DEFAULT_FIELDS)
        if isinstance(raw_fields, Mapping):
            for kind, labels in raw_fields.items():
                if isinstance(labels, (list, tuple)) and labels:
                    fields[str(kind)] = tuple(str(label) for label in labels)
        return cls(
            enabled=bool(data.get("enabled", True)),
            fields=fields,
            open=_labels(data.get("open"), DEFAULT_OPEN),
            submit=_labels(data.get("submit"), DEFAULT_SUBMIT),
            threshold=_number(data.get("threshold"), 0.9),
            max_attempts=max(1, int(_number(data.get("max_attempts"), 2.0))),
        )


def _number(value: object, fallback: float) -> float:
    try:
        return float(str(value))
    except (TypeError, ValueError):
        return fallback


def _labels(value: object, fallback: tuple[str, ...]) -> tuple[str, ...]:
    if isinstance(value, (list, tuple)) and value:
        return tuple(str(item) for item in value)
    return fallback


def load_config(path: str | Path | None = None) -> Registration:
    """Read ``rules.json`` -> ``"registration"``; a missing file or section keeps the defaults."""
    if path is None:
        path = Path(__file__).with_name("rules.json")
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        log.debug("using the default registration config (%s)", exc)
        return Registration()
    section = payload.get("registration") if isinstance(payload, dict) else None
    if not isinstance(section, Mapping):
        return Registration()
    return Registration.from_dict(section)


@dataclass(frozen=True)
class Identity:
    """What may be typed into a registration form. The person configures it; nothing here is discovered."""

    name: str = ""
    email: str = ""

    @property
    def first(self) -> str:
        return self.name.split(" ")[0] if self.name else ""

    @property
    def last(self) -> str:
        parts = self.name.split(" ") if self.name else []
        return parts[-1] if len(parts) > 1 else ""

    def value(self, kind: str) -> str:
        if kind == "email":
            return self.email
        if kind == "first":
            return self.first
        if kind == "last":
            return self.last
        if kind == "name":
            return self.name
        return ""


def identity(name: str | None, email: str | None) -> Identity | None:
    """The registration identity, or ``None`` when the person configured neither a name nor an email."""
    clean_name = " ".join((name or "").split())
    clean_email = (email or "").strip()
    if not clean_name and not clean_email:
        return None
    return Identity(name=clean_name, email=clean_email)


@dataclass
class State:
    """What has already happened on one window (owned by the watcher, keyed by hwnd)."""

    filled: dict[str, str] = field(default_factory=dict)
    attempts: dict[str, int] = field(default_factory=dict)
    submitted: bool = False
    opened: bool = False
    submit_attempts: int = 0
    field_seen: bool = False


@dataclass(frozen=True)
class Fill:
    kind: str
    click: dialogs.Click
    value: str
    attempt: int


@dataclass(frozen=True)
class Submit:
    click: dialogs.Click


@dataclass(frozen=True)
class Open:
    click: dialogs.Click


@dataclass(frozen=True)
class Blocked:
    reason: str


Step = Fill | Submit | Open | Blocked


def squash(text: str) -> str:
    """Drop whitespace: OCR splits "me@example.com" into pieces and a substring test would miss it."""
    return "".join(text.split()).lower()


def shows_value(words: Sequence[Word], y: int, value: str, tolerance: int = 25) -> bool:
    """True when *value* appears on the OCR line at *y* — proof that typing landed in the field clicked."""
    needle = squash(value)
    if not needle:
        return False
    for line in dialogs.lines_of(words):
        centre = line.box.y + line.box.height / 2
        if abs(centre - y) > tolerance:
            continue
        return needle in squash(line.text)
    return False


def _match(
    words: Sequence[Word],
    labels: Iterable[str],
    *,
    threshold: float,
    deny: Sequence[str],
) -> dialogs.Click | None:
    """Best located label, using the matcher the dialog rules already ship (spans, denylist, exactness)."""
    labels = tuple(labels)
    if not labels:
        return None
    rule = dialogs.Rule(
        name="registration", labels=labels, scope="browser", max_fires=10**6, threshold=threshold
    )
    return dialogs.pick(words, dialogs.Rules(rules=(rule,), deny=tuple(deny)), scope="browser")


def _present(
    words: Sequence[Word], registration: Registration, deny: Sequence[str]
) -> dict[str, dialogs.Click]:
    found: dict[str, dialogs.Click] = {}
    for kind, labels in registration.fields.items():
        click = _match(words, labels, threshold=registration.threshold, deny=deny)
        if click is not None:
            found[kind] = click
    # A form with separate first/last names does not need the combined field, and vice versa: filling both
    # would type "John Smith" into a "Full name" box and split it again in single-name boxes.
    if "first" in found or "last" in found:
        found.pop("name", None)
    elif "name" in found:
        found.pop("first", None)
        found.pop("last", None)
    return found


def decide(
    words: Sequence[Word],
    registration: Registration,
    who: Identity | None,
    state: State,
    deny: Sequence[str] = dialogs.DEFAULT_DENY,
) -> Step | None:
    """The next effect for this window, or ``None`` when a registration wall is not being negotiated."""
    if not registration.enabled or not words:
        return None

    present = _present(words, registration, deny)
    button = _match(
        words, (*registration.submit, *registration.open), threshold=registration.threshold, deny=deny
    )
    # A lone "Email" line is a footer, not a wall: require a registration button, or both a name and an email
    # field, before typing anything.
    if button is None and len(present) < 2:
        return None
    if present:
        state.field_seen = True

    if present:
        wanted = [kind for kind in ORDER if kind in present]
        for kind in wanted:
            click = present[kind]
            value = who.value(kind) if who else ""
            if not value:
                return Blocked(_missing_reason(kind))
            if state.filled.get(kind) == value or shows_value(words, click.box.center[1], value):
                state.filled[kind] = value
                continue
            attempt = state.attempts.get(kind, 0)
            if attempt >= registration.max_attempts:
                return Blocked(
                    f"the {kind} field did not take the value after {attempt} attempt(s); "
                    "not submitting an incomplete registration"
                )
            return Fill(kind=kind, click=click, value=value, attempt=attempt)

        return _submit(words, registration, state, deny)

    # The inputs now show their values instead of their placeholders, so no field label is left to find. If this
    # window was already seen as a wall, the form is complete and the button is a submit, not a landing-page link.
    if state.field_seen:
        return _submit(words, registration, state, deny)

    # No field on the page: a landing page's "Register now" reaches the form. One click per window, and only for
    # a person who configured an identity — otherwise the wall raises needs_attention instead.
    if who is None or state.opened or state.submitted:
        return None
    opener = _match(words, registration.open, threshold=registration.threshold, deny=deny)
    if opener is None:
        return None
    return Open(click=opener)


def _submit(
    words: Sequence[Word],
    registration: Registration,
    state: State,
    deny: Sequence[str],
) -> Step | None:
    """Click the registration button once every field is done — never before, never twice on a capped attempt."""
    if state.submitted:
        return None
    submit = _match(words, registration.submit, threshold=registration.threshold, deny=deny)
    if submit is None:
        return None
    if state.submit_attempts >= registration.max_attempts:
        return Blocked("the registration button did not submit the form")
    return Submit(click=submit)


def _missing_reason(kind: str) -> str:
    if kind == "email":
        return "this registration form asks for an email; set one (--name/--email, or the UI)"
    return (
        "this registration form asks for a name; set a full name (--name, or the entry/settings in the UI) "
        "so first and last can be filled"
    )
