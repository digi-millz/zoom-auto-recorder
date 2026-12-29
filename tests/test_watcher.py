"""Watcher loop tests — fake windows/frames/words, no desktop.

These cover the behaviour that replaced the old blind Enter: exactly one click at the location of the matched
label, verification by re-reading the window, no click on unknown dialogs, and a single alert when a dialog stays
unhandled.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import chat
import dialogs
import forms
import watcher as watcher_module
from ocr import Word
from watcher import DialogWatcher
from window_manager import WindowInfo
from win_capture import Capture
from PIL import Image


FRAME = Image.new("RGB", (800, 600), (20, 20, 20))


def word(text: str, x: int, y: int, line: int = 0) -> Word:
    return Word(text=text, x=x, y=y, width=120, height=30, line=line)


def window(cls: str = "zRichMsgBoxClass", title: str = "Zoom") -> WindowInfo:
    return WindowInfo(hwnd=0xABCD, pid=42, title=title, cls=cls, visible=True, width=800, height=600)


class FakeDesktop:
    """Mutable stand-in for the desktop: a frame per call, a word list per call, a recorded call order."""

    def __init__(self, word_sets: list[list[Word]]) -> None:
        self.word_sets = word_sets
        self.reads = 0
        self.clicks: list[tuple[int, int]] = []
        self.typed: list[str] = []
        self.windows = [window()]
        self.order: list[str] = []
        self.focus_calls = 0
        self.foreground_results: list[bool] = []
        self.foreground_ok = True

    def grab(self, hwnd: int) -> Capture:
        return Capture(image=FRAME, origin=(100, 200), hwnd=hwnd, method="test")

    def read(self, image) -> list[Word]:
        index = min(self.reads, len(self.word_sets) - 1)
        self.reads += 1
        return self.word_sets[index]

    def focus(self, hwnd: int) -> bool:
        self.order.append("focus")
        self.focus_calls += 1
        return True

    def is_foreground(self, hwnd: int) -> bool:
        if self.foreground_results:
            return self.foreground_results.pop(0)
        return self.foreground_ok

    def click(self, x: int, y: int) -> None:
        self.order.append("click")
        self.clicks.append((x, y))

    def clear(self) -> None:
        self.order.append("clear")

    def type_text(self, text: str) -> None:
        self.order.append("type")
        self.typed.append(text)

    def alive(self, hwnd: int) -> bool:
        return True


def make_watcher(desktop: FakeDesktop, rules=None, **kwargs) -> DialogWatcher:
    # Every desktop effect is injected: DialogWatcher's defaults are the real Win32 ones, and a forgotten keyword
    # here sends live keystrokes and clicks to whatever window happens to have focus on the developer's screen.
    return DialogWatcher(
        rules=rules or dialogs.load_rules(),
        grab=desktop.grab,
        read_words=desktop.read,
        click=desktop.click,
        clear=desktop.clear,
        type_text=desktop.type_text,
        alive=desktop.alive,
        focus=desktop.focus,
        foreground=desktop.is_foreground,
        windows=lambda _process: desktop.windows,
        sleep=lambda _s: None,
        **kwargs,
    )


ACK = [word("This", 60, 40), word("meeting", 150, 40), word("is", 250, 40), word("recorded", 280, 40),
       word("Acknowledge", 60, 300), word("Cancel", 400, 300, 1)]
AFTER = [word("You", 60, 40), word("are", 100, 40), word("muted", 150, 40)]


class FocusOrderTests(unittest.TestCase):
    def test_dialog_is_raised_before_the_click(self) -> None:
        desktop = FakeDesktop([ACK, AFTER])
        make_watcher(desktop).poll_once()
        self.assertEqual(
            desktop.order[:2],
            ["focus", "click"],
            "an absolute click lands on whatever is on top, so the dialog must be raised first",
        )

    def test_the_prejoin_topic_is_remembered_for_the_file_name(self) -> None:
        prompt = [word("Your", 60, 40), word("email", 130, 40)]
        desktop = FakeDesktop([prompt, prompt])
        desktop.windows = [window(cls="VideoPreviewWndClass", title="Day 1 of Wealth Workshop")]
        watcher = make_watcher(desktop, email="me@example.com")
        watcher.poll_once()
        self.assertEqual(watcher.prejoin_title, "Day 1 of Wealth Workshop")

    def test_a_generic_title_is_not_used_as_the_topic(self) -> None:
        prompt = [word("Your", 60, 40), word("email", 130, 40)]
        desktop = FakeDesktop([prompt, prompt])
        desktop.windows = [window(cls="VideoPreviewWndClass", title="Zoom Workplace")]
        watcher = make_watcher(desktop, email="me@example.com")
        watcher.poll_once()
        self.assertIsNone(watcher.prejoin_title)


class ClickTests(unittest.TestCase):
    def test_clicks_the_acknowledge_label_once(self) -> None:
        desktop = FakeDesktop([ACK, AFTER])
        watcher = make_watcher(desktop)
        self.assertEqual(watcher.poll_once(), 1)
        x, y = desktop.clicks[0]
        # the "Acknowledge" word: origin (100, 200) + its own centre (60+60, 300+15)
        self.assertEqual((x, y), (220, 515))
        self.assertEqual(watcher.stats.verified, 1)
        self.assertEqual(watcher.stats.unverified, 0)
        self.assertEqual([c.label for c in watcher.logbook.clicks], ["Acknowledge"])

    def test_unverified_click_is_counted_and_logged(self) -> None:
        desktop = FakeDesktop([ACK, ACK])  # same text after the click: nothing happened
        watcher = make_watcher(desktop)
        watcher.poll_once()
        self.assertEqual(watcher.stats.unverified, 1)
        self.assertEqual(watcher.stats.verified, 0)


    def test_unknown_dialog_never_clicks(self) -> None:
        desktop = FakeDesktop([[word("Your", 60, 40), word("connection", 150, 40), word("is", 300, 40)]])
        watcher = make_watcher(desktop, alert_after=0.0)
        watcher.poll_once()
        watcher.poll_once()
        self.assertEqual(desktop.clicks, [])
        self.assertEqual(watcher.stats.alerts, 1, "alert once, not on every poll")
        self.assertIn("connection", watcher.alerts[0].text)

    def test_the_email_prompt_is_raised_before_clicking_the_field(self) -> None:
        # 2026-11-16 09:00: the click landed on whatever was on top, the field never focused, the keystrokes went
        # nowhere, Zoom kept Join disabled and the entry ended exit 4.
        prompt = [
            word("Enter", 60, 40), word("your", 120, 40), word("email", 170, 40), word("and", 230, 40),
            word("name", 270, 40), word("Your", 60, 120), word("email", 130, 120),
        ]
        desktop = FakeDesktop([prompt, prompt])
        desktop.windows = [window(cls="zWaitingMeetingIDWndClass", title="Zoom Workplace")]
        watcher = make_watcher(desktop, email="me@example.com")
        watcher.poll_once()
        self.assertEqual(desktop.order[:2], ["focus", "click"])

    def test_email_typing_without_focus_is_not_counted_as_typed(self) -> None:
        prompt = [word("Enter", 60, 40), word("your", 120, 40), word("Your", 60, 120), word("email", 130, 120)]
        desktop = FakeDesktop([prompt, prompt])
        desktop.windows = [window(cls="zWaitingMeetingIDWndClass", title="Zoom Workplace")]
        watcher = make_watcher(desktop, email="me@example.com")
        watcher.poll_once()
        # Nothing came back from the field in this fake, so it must not claim success.
        self.assertEqual(watcher.stats.typed, 0)

    def test_an_unchanged_unknown_dialog_alerts_once_not_every_alert_after(self) -> None:
        # 346 screenshots / 18 MB in 20 minutes on the 2026-11-15 prejoin window: it re-alerted every ~7 s.
        desktop = FakeDesktop([[word("Your", 60, 40), word("connection", 150, 40)]] * 6)
        watcher = make_watcher(desktop, alert_after=0.0)
        for _ in range(6):
            watcher.poll_once()
        self.assertEqual(watcher.stats.alerts, 1)

    def test_a_dialog_whose_text_changes_alerts_again(self) -> None:
        desktop = FakeDesktop(
            [
                [word("Your", 60, 40), word("connection", 150, 40)],
                [word("Your", 60, 40), word("connection", 150, 40)],
                [word("Meeting", 60, 40), word("expired", 150, 40)],
                [word("Meeting", 60, 40), word("expired", 150, 40)],
            ]
        )
        watcher = make_watcher(desktop, alert_after=0.0)
        for _ in range(4):
            watcher.poll_once()
        self.assertEqual(watcher.stats.alerts, 2)

    def test_home_window_is_not_a_dialog(self) -> None:
        desktop = FakeDesktop([[word("Home", 60, 40), word("Calendar", 150, 40)]])
        desktop.windows = [window(cls="ZPPTMainFrmWndClassEx", title="Zoom Workplace")]
        watcher = make_watcher(desktop, alert_after=0.0)
        watcher.poll_once()
        watcher.poll_once()
        self.assertEqual(desktop.clicks, [])
        self.assertEqual(watcher.stats.alerts, 0)

    def test_dry_run_never_clicks(self) -> None:
        desktop = FakeDesktop([ACK])
        watcher = make_watcher(desktop, dry_run=True)
        self.assertEqual(watcher.poll_once(), 0)
        self.assertEqual(desktop.clicks, [])
        self.assertEqual(watcher.stats.skipped, 1)

    def test_max_fires_stops_a_looping_dialog(self) -> None:
        desktop = FakeDesktop([ACK])  # text never changes
        watcher = make_watcher(desktop)
        for _ in range(6):
            watcher.poll_once()
        self.assertLessEqual(len(desktop.clicks), 3, "a rule may not click forever")

    def test_invisible_and_tiny_windows_are_skipped(self) -> None:
        desktop = FakeDesktop([ACK])
        desktop.windows = [
            WindowInfo(hwnd=1, pid=1, title="Zoom", cls="zRichMsgBoxClass", visible=False, width=800, height=600),
            WindowInfo(hwnd=2, pid=1, title="Zoom", cls="zRichMsgBoxClass", visible=True, width=10, height=10),
        ]
        watcher = make_watcher(desktop)
        self.assertEqual(watcher.poll_once(), 0)
        self.assertEqual(desktop.clicks, [])

    def test_screenshots_written_when_asked(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            desktop = FakeDesktop([ACK, AFTER])
            watcher = make_watcher(desktop, shots_dir=Path(tmp))
            watcher.poll_once()
            files = sorted(p.name for p in Path(tmp).glob("*.png"))
            self.assertEqual(len(files), 2, files)
            self.assertTrue(any("before" in f for f in files))
            self.assertTrue(any("after" in f for f in files))


class ForegroundTests(unittest.TestCase):
    """A click is sent only after the window is proven to own the foreground."""

    def test_the_raise_is_retried_before_a_click(self) -> None:
        desktop = FakeDesktop([ACK, AFTER])
        desktop.foreground_results = [False, True]
        watcher = make_watcher(desktop)
        self.assertEqual(watcher.poll_once(), 1)
        self.assertEqual(desktop.focus_calls, 2)
        self.assertEqual(desktop.clicks, [(220, 515)])

    def test_no_click_when_the_window_never_becomes_foreground(self) -> None:
        # 2026-12-08: the Join box was located exactly, but the click went to whatever covered the prejoin window.
        # Sending it anyway only lets the verification read discover the miss after the event has gone elsewhere.
        desktop = FakeDesktop([ACK, AFTER])
        desktop.foreground_results = [False, False]
        watcher = make_watcher(desktop)
        self.assertEqual(watcher.poll_once(), 0)
        self.assertEqual(desktop.focus_calls, 2)
        self.assertEqual(desktop.clicks, [])
        self.assertEqual(desktop.reads, 1, "no verification read when no click was sent")

    def test_no_email_click_when_the_prompt_is_not_foreground(self) -> None:
        prompt = [
            word("Enter", 60, 40), word("your", 120, 40), word("email", 170, 40), word("and", 230, 40),
            word("name", 270, 40), word("Your", 60, 120), word("email", 130, 120),
        ]
        desktop = FakeDesktop([prompt, prompt])
        desktop.windows = [window(cls="zWaitingMeetingIDWndClass", title="Zoom Workplace")]
        desktop.foreground_results = [False, False]
        watcher = make_watcher(desktop, email="me@example.com")
        watcher.poll_once()
        self.assertEqual(desktop.clicks, [])
        self.assertEqual(desktop.typed, [])


class PrejoinEmailTests(unittest.TestCase):
    """The field must be cleared, and the address must land on the line that was clicked — exactly once."""

    PROMPT = [word("Your", 60, 120, 1), word("email", 130, 120, 1)]

    def _watcher(self, after: list[Word]):
        desktop = FakeDesktop([self.PROMPT, after])
        desktop.windows = [window(cls="zWaitingMeetingIDWndClass", title="Zoom Workplace")]
        return desktop, make_watcher(desktop, email="me@example.com")

    def test_the_field_is_cleared_before_typing(self) -> None:
        desktop, watcher = self._watcher([word("me@example.com", 60, 120, 1)])
        watcher.poll_once()
        self.assertIn("clear", desktop.order, "an existing value must be erased, never appended to")
        self.assertLess(desktop.order.index("clear"), desktop.order.index("type"))
        self.assertEqual(
            desktop.typed,
            ["me@example.com"],
            "the address is typed once, through the injected keyboard; the real one hits the focused window",
        )

    def test_an_address_in_the_wrong_field_is_not_accepted(self) -> None:
        # Keystrokes went into the name field: the address exists, but not on the clicked line.
        _desktop, watcher = self._watcher([word("me@example.com", 60, 300, 3)])
        watcher.poll_once()
        self.assertEqual(watcher.stats.typed, 0)

    def test_a_doubled_address_is_not_accepted(self) -> None:
        _desktop, watcher = self._watcher([word("me@example.comme@example.com", 60, 120, 1)])
        watcher.poll_once()
        self.assertEqual(watcher.stats.typed, 0)

    def test_one_clean_address_is_accepted(self) -> None:
        _desktop, watcher = self._watcher([word("me@example.com", 60, 120, 1)])
        watcher.poll_once()
        self.assertEqual(watcher.stats.typed, 1)

class ChatPanelTests(unittest.TestCase):
    """The chat half of the meeting window: open it once, transcribe it, never toggle it shut again."""

    MEETING = window(cls="ConfMultiTabContentWndClass", title="Weekly sync")
    CLOSED = [word("Alice", 100, 200, 0), word("Chat", 400, 560, 1)]
    OPEN = [
        word("Chat", 620, 40, 0),
        word("Alice", 620, 100, 1),
        word("10:41", 760, 100, 1),
        word("Everyone", 620, 540, 2),
        word("Type", 700, 540, 2),
        word("a", 760, 540, 2),
        word("message", 790, 540, 2),
        word("here", 880, 540, 2),
    ]

    def _watcher(self, desktop, log=None, **kwargs):
        desktop.windows = [self.MEETING]
        return make_watcher(
            desktop,
            chat_config=chat.ChatConfig(**kwargs),
            chat_log=log,
        )

    def test_a_closed_panel_is_opened_by_the_located_toolbar_label(self) -> None:
        desktop = FakeDesktop([self.CLOSED, self.OPEN, self.OPEN])
        watcher = self._watcher(desktop)
        self.assertEqual(watcher.poll_once(), 1)
        # frame centre of "Chat" (460, 575) plus the capture origin (100, 200)
        self.assertEqual(desktop.clicks, [(560, 775)])
        self.assertEqual(watcher.stats.chat_clicks, 1)

    def test_the_toggle_is_not_clicked_twice(self) -> None:
        desktop = FakeDesktop([self.CLOSED])  # the panel never appears
        watcher = self._watcher(desktop, max_opens=1)
        watcher.poll_once()
        watcher.poll_once()
        self.assertEqual(len(desktop.clicks), 1, "a second click on the toggle would close an open panel")
        self.assertTrue(watcher._chat_closed_warned, "the failure is logged, not silent")

    def test_an_open_panel_is_transcribed_and_not_clicked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log = chat.ChatLog(Path(tmp) / "chat.txt")
            desktop = FakeDesktop([self.OPEN])
            watcher = self._watcher(desktop, log=log)
            watcher.poll_once()
            self.assertEqual(desktop.clicks, [])
            self.assertEqual(watcher.stats.chat_lines, 1)
            text = log.path.read_text(encoding="utf-8")
            self.assertIn("Alice 10:41", text)
            self.assertNotIn("Type a message", text)

    def test_dialogs_are_not_treated_as_a_meeting(self) -> None:
        # The same words in a dialog window must not turn into chat work: scope gates it.
        desktop = FakeDesktop([self.OPEN])
        desktop.windows = [window(cls="zRichMsgBoxClass", title="Zoom")]
        watcher = make_watcher(desktop, chat_config=chat.ChatConfig(), chat_log=None)
        watcher.poll_once()
        self.assertEqual(desktop.clicks, [])
        self.assertEqual(watcher.stats.chat_lines, 0)

    def test_a_denylisted_label_is_never_clicked(self) -> None:
        desktop = FakeDesktop([self.CLOSED])
        rules = dialogs.Rules(rules=(), deny=("Chat",))
        watcher = make_watcher(desktop, rules=rules, chat_config=chat.ChatConfig(), chat_log=None)
        watcher.poll_once()
        self.assertEqual(desktop.clicks, [], "the denylist outranks a chat label as it does an allowlist")

    def test_a_verified_open_is_not_toggled_shut_when_the_composer_goes_unreadable(self) -> None:
        # Poll 1 opens the panel (verified), poll 2 sees the toolbar again but no composer: clicking now would close
        # the very panel the recording needs.
        desktop = FakeDesktop([self.CLOSED, self.OPEN, self.CLOSED])
        watcher = self._watcher(desktop)
        watcher.poll_once()
        watcher.poll_once()
        self.assertEqual(len(desktop.clicks), 1)
        self.assertTrue(watcher._chat_closed_warned, "the unreadable composer is logged, not clicked")


PAGE = [word("Join", 600, 500), word("now", 700, 500)]
PAGE_JOINED = [word("Waiting", 200, 80), word("for", 300, 80), word("the", 340, 80), word("host", 380, 80)]


class BrowserScopeTests(unittest.TestCase):
    """A browser platform scans a Chromium page with its own rules, and never with Zoom's."""

    def page(self) -> WindowInfo:
        return WindowInfo(
            hwnd=0x5151, pid=99, title="Meet - abc-defg-hij",
            cls="Chrome_WidgetWin_1", visible=True, width=1280, height=720,
        )

    def watcher(self, desktop: FakeDesktop) -> DialogWatcher:
        desktop.windows = [self.page()]
        return make_watcher(desktop, scope="browser", alert_after=0.0)

    def test_join_now_is_clicked_and_verified(self) -> None:
        desktop = FakeDesktop([PAGE, PAGE_JOINED])
        watcher = self.watcher(desktop)
        self.assertEqual(watcher.poll_once(), 1)
        self.assertEqual([c.label.lower() for c in watcher.logbook.clicks], ["join now"])
        self.assertEqual(watcher.stats.verified, 1)

    def test_zoom_dialog_words_on_a_page_are_not_clicked(self) -> None:
        page = [word("Continue", 200, 300), word("OK", 400, 300, 1)]
        desktop = FakeDesktop([page])
        watcher = self.watcher(desktop)
        watcher.poll_once()
        self.assertEqual(desktop.clicks, [], "Zoom's consent rule must not fire on a web page")

    def test_a_page_with_no_control_raises_one_alert_instead_of_recording_silently(self) -> None:
        login = [word("Sign", 200, 300), word("in", 280, 300), word("to", 340, 300), word("continue", 380, 300)]
        desktop = FakeDesktop([login])
        watcher = self.watcher(desktop)
        capture = desktop.grab(self.page().hwnd)
        window = self.page()
        with patch.object(watcher_module, "BROWSER_ALERT_AFTER", 0.0):
            watcher._alert_page(window, 1000.0, login, capture)
            watcher._alert_page(window, 1001.0, login, capture)
        self.assertEqual(len(watcher.alerts), 1, "one alert per window, not one per changing page")
        self.assertEqual(watcher.stats.alerts, 1)
        self.assertIn("sign in", watcher.alerts[0].text)


if __name__ == "__main__":
    unittest.main()


REG_FORM = [word("Email", 100, 300, 0), word("Register", 500, 520, 1)]
REG_FILLED = [word("ada@example.com", 100, 300, 0), word("Register", 500, 520, 1)]
REG_DONE = [word("Join", 600, 500, 0), word("now", 700, 500, 0)]


class RegistrationWallTests(unittest.TestCase):
    """A browser page that asks for a name/email is filled, verified, and only then submitted."""

    def page(self) -> WindowInfo:
        return WindowInfo(
            hwnd=0x6161, pid=98, title="Register | Demio",
            cls="Chrome_WidgetWin_1", visible=True, width=1280, height=720,
        )

    def watcher(self, desktop: FakeDesktop, **kwargs) -> DialogWatcher:
        desktop.windows = [self.page()]
        options = dict(
            scope="browser",
            registration=forms.Registration(),
            identity=forms.Identity(name="", email="ada@example.com"),
        )
        options.update(kwargs)
        return make_watcher(desktop, **options)

    def test_the_email_is_typed_then_register_is_clicked(self) -> None:
        desktop = FakeDesktop([REG_FORM, REG_FILLED, REG_FILLED, REG_DONE])
        watcher = self.watcher(desktop)
        self.assertEqual(watcher.poll_once(), 1)   # fill the email
        self.assertEqual(watcher.poll_once(), 1)   # the form now shows the value -> submit
        self.assertEqual(desktop.typed, ["ada@example.com"])
        self.assertEqual(len(desktop.clicks), 2)
        field_x, _ = desktop.clicks[0]
        submit_x, _ = desktop.clicks[1]
        self.assertEqual(field_x, 100 + 60 + 100, "the email placeholder, plus the window origin")
        self.assertEqual(submit_x, 500 + 60 + 100, "the Register button, not the field")
        state = watcher._forms[self.page().hwnd]
        self.assertTrue(state.submitted)

    def test_a_field_that_never_takes_the_value_is_never_submitted(self) -> None:
        desktop = FakeDesktop([REG_FORM] * 6)
        watcher = self.watcher(desktop)
        for _ in range(3):
            watcher.poll_once()
        self.assertEqual(len(desktop.clicks), 2, "two attempts at the field, and no submit")
        self.assertNotIn(500 + 60 + 100, [x for x, _ in desktop.clicks])
        self.assertEqual(len(watcher.alerts), 1)
        self.assertIn("not submitting", watcher.alerts[0].text)

    def test_a_zoom_dialog_is_never_treated_as_a_registration_form(self) -> None:
        desktop = FakeDesktop([REG_FORM])
        desktop.windows = [window(cls="zRichMsgBoxClass", title="Zoom")]
        watcher = make_watcher(
            desktop,
            registration=forms.Registration(),
            identity=forms.Identity(name="", email="ada@example.com"),
        )
        watcher.poll_once()
        self.assertEqual(desktop.clicks, [])

    def test_without_an_identity_the_wall_alerts_and_is_left_alone(self) -> None:
        desktop = FakeDesktop([REG_FORM])
        watcher = self.watcher(desktop, identity=None)
        watcher.poll_once()
        self.assertEqual(desktop.clicks, [])
        self.assertEqual(desktop.typed, [])
        self.assertEqual(len(watcher.alerts), 1)
        self.assertIn("email", watcher.alerts[0].text)
