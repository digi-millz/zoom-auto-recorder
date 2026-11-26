"""Chat panel decisions and transcript merge — pure, no desktop.

The fixtures are OCR word lists shaped like a Zoom meeting window: chrome in the top band, the composer in the
bottom band, messages to the right of the pane edge. Until a live meeting confirms the real labels, these tests
pin the *logic* (state, located click, pane geometry, merge) rather than any one Zoom build's wording.
"""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime
from pathlib import Path

import chat
from ocr import Word

SIZE = (800, 600)


def word(text: str, x: int, y: int, line: int = 0) -> Word:
    return Word(text=text, x=x, y=y, width=120, height=30, line=line)


def closed_words() -> list[Word]:
    return [word("Alice", 100, 200, 0), word("Chat", 400, 560, 1), word("Mute", 200, 560, 1)]


def open_words() -> list[Word]:
    return [
        word("Chat", 620, 40, 0),
        word("Alice", 620, 100, 1),
        word("10:41", 760, 100, 1),
        word("hello", 620, 140, 2),
        word("Bob", 620, 180, 3),
        word("10:42", 760, 180, 3),
        word("Everyone", 620, 540, 4),
        word("Type", 700, 540, 4),
        word("a", 760, 540, 4),
        word("message", 790, 540, 4),
        word("here", 880, 540, 4),
    ]


def with_indicator() -> list[Word]:
    return open_words() + [
        word("2", 620, 380, 5),
        word("new", 650, 380, 5),
        word("messages", 720, 380, 5),
    ]


class ProbeTests(unittest.TestCase):
    def test_composer_means_open(self) -> None:
        state = chat.probe(open_words(), SIZE, chat.ChatConfig())
        self.assertEqual(state.state, chat.OPEN)
        self.assertIsNotNone(state.composer)
        self.assertEqual(state.pane_left, 620 - chat.ChatConfig().indent)

    def test_toolbar_label_without_composer_means_closed(self) -> None:
        self.assertEqual(chat.probe(closed_words(), SIZE, chat.ChatConfig()).state, chat.CLOSED)

    def test_a_chat_word_anywhere_else_is_not_evidence(self) -> None:
        # A participant tile or a caption in the video area must not be mistaken for the panel or its button.
        words = [word("Chat", 200, 200, 0), word("with", 340, 200, 0), word("us", 460, 200, 0)]
        self.assertEqual(chat.probe(words, SIZE, chat.ChatConfig()).state, chat.UNKNOWN)

    def test_no_words_is_unknown(self) -> None:
        self.assertEqual(chat.probe([], SIZE, chat.ChatConfig()).state, chat.UNKNOWN)


class ClickTargetTests(unittest.TestCase):
    def test_closed_panel_targets_the_toolbar_label(self) -> None:
        target = chat.open_target(closed_words(), SIZE, chat.ChatConfig())
        self.assertIsNotNone(target)
        self.assertEqual((target.x, target.y), (400 + 60, 560 + 15))

    def test_open_panel_is_never_clicked_open(self) -> None:
        decision = chat.decide(open_words(), SIZE, chat.ChatConfig())
        self.assertEqual(decision.state, chat.OPEN)
        self.assertIsNone(decision.open_target)

    def test_unknown_layout_produces_no_click(self) -> None:
        decision = chat.decide([word("Weekly", 100, 300, 0), word("sync", 220, 300, 0)], SIZE, chat.ChatConfig())
        self.assertEqual(decision.state, chat.UNKNOWN)
        self.assertIsNone(decision.open_target)
        self.assertIsNone(decision.scroll_target)

    def test_indicator_is_a_located_scroll_target_and_not_a_message(self) -> None:
        decision = chat.decide(with_indicator(), SIZE, chat.ChatConfig())
        self.assertEqual(decision.state, chat.OPEN)
        self.assertIsNotNone(decision.scroll_target)
        self.assertEqual(decision.scroll_target.label, "2 new messages")
        self.assertNotIn("2 new messages", decision.lines)
        self.assertIn("hello", decision.lines)

    def test_disabled_config_does_nothing(self) -> None:
        decision = chat.decide(closed_words(), SIZE, chat.ChatConfig(enabled=False))
        self.assertEqual(decision.state, chat.UNKNOWN)
        self.assertIsNone(decision.open_target)


class TranscriptTests(unittest.TestCase):
    def test_pane_lines_exclude_header_and_composer(self) -> None:
        self.assertEqual(
            chat.transcript(open_words(), SIZE, chat.ChatConfig()),
            ("Alice 10:41", "hello", "Bob 10:42"),
        )

    def test_text_left_of_the_pane_is_not_chat(self) -> None:
        words = open_words() + [word("Mute", 100, 200, 6)]
        self.assertNotIn("Mute", chat.transcript(words, SIZE, chat.ChatConfig()))

    def test_closed_panel_has_no_transcript(self) -> None:
        self.assertEqual(chat.transcript(closed_words(), SIZE, chat.ChatConfig()), ())


class MergeTests(unittest.TestCase):
    def test_overlapping_views_append_only_the_tail(self) -> None:
        self.assertEqual(chat.merge(["a", "b", "c"], ["b", "c", "d"]), ["d"])

    def test_identical_view_appends_nothing(self) -> None:
        self.assertEqual(chat.merge(["a", "b"], ["a", "b"]), [])

    def test_first_view_is_all_new(self) -> None:
        self.assertEqual(chat.merge([], ["a", "b"]), ["a", "b"])

    def test_no_overlap_is_treated_as_new(self) -> None:
        self.assertEqual(chat.merge(["a", "b"], ["x", "y"]), ["x", "y"])


class ChatLogTests(unittest.TestCase):
    def test_lines_are_written_once_with_the_time_they_appeared(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "nested" / "chat.txt"
            log = chat.ChatLog(path)
            first = datetime(2026, 11, 20, 10, 41, 7)
            second = datetime(2026, 11, 20, 10, 42, 9)
            self.assertEqual(log.record(["Alice 10:41", "hello"], first), 2)
            self.assertEqual(log.record(["hello", "Bob 10:42"], second), 1)
            self.assertEqual(log.record(["hello", "Bob 10:42"], second), 0)
            text = path.read_text(encoding="utf-8")
            self.assertTrue(text.startswith("# Zoom chat transcript"))
            self.assertIn("[10:41:07] Alice 10:41", text)
            self.assertIn("[10:41:07] hello", text)
            self.assertIn("[10:42:09] Bob 10:42", text)
            self.assertEqual(text.count("hello"), 1)
            self.assertEqual(log.written, 3)


class ConfigTests(unittest.TestCase):
    def test_bad_values_fall_back_to_the_default(self) -> None:
        config = chat.ChatConfig.from_dict(
            {"enabled": "yes", "toolbar_top": 2.0, "max_opens": -1, "open_labels": "Chat"}
        )
        self.assertEqual(config, chat.ChatConfig())

    def test_good_values_are_taken(self) -> None:
        config = chat.ChatConfig.from_dict({"enabled": False, "max_opens": 1, "open_labels": ["Talk"]})
        self.assertFalse(config.enabled)
        self.assertEqual(config.max_opens, 1)
        self.assertEqual(config.open_labels, ("Talk",))


if __name__ == "__main__":
    unittest.main()
