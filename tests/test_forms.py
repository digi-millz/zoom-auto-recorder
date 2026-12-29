"""Registration-wall tests: what gets typed, in what order, and when submitting is refused."""

from __future__ import annotations

import unittest

import forms
from ocr import Word


def word(text: str, x: int, y: int, width: int = 120, line: int = 0) -> Word:
    return Word(text=text, x=x, y=y, width=width, height=28, line=line)


def form(*items: tuple[str, int, int]) -> list[Word]:
    """Words grouped by y, which is how OCR reports one control per line."""
    return [word(text, x, y, line=y) for text, x, y in items]


EMAIL_ONLY = form(("Email", 100, 300), ("Register", 500, 520))
EMAIL_WITH_VALUE = form(("ada@example.com", 100, 300), ("Register", 500, 520))
FIRST_LAST_EMAIL = form(
    ("First", 100, 240), ("name", 170, 240),
    ("Last", 100, 300), ("name", 160, 300),
    ("Email", 100, 360),
    ("Register", 500, 520),
)
JUST_EMAIL_LINE = form(("Email", 100, 700))


class ConfigTests(unittest.TestCase):
    def test_the_repo_rules_file_carries_the_labels(self) -> None:
        registration = forms.load_config()
        self.assertTrue(registration.enabled)
        self.assertIn("email", registration.fields)
        self.assertIn("Register", registration.open)
        self.assertIn("Register", registration.submit)

    def test_a_broken_section_falls_back_to_defaults(self) -> None:
        registration = forms.Registration.from_dict({"threshold": "not a number", "max_attempts": None})
        self.assertEqual(registration.threshold, 0.9)
        self.assertEqual(registration.max_attempts, 2)


class DecideTests(unittest.TestCase):
    def setUp(self) -> None:
        self.registration = forms.Registration()
        self.me = forms.Identity(name="Ada Lovelace", email="ada@example.com")

    def test_an_email_only_wall_fills_then_submits(self) -> None:
        state = forms.State()
        step = forms.decide(EMAIL_ONLY, self.registration, self.me, state)
        self.assertIsInstance(step, forms.Fill)
        assert isinstance(step, forms.Fill)
        self.assertEqual((step.kind, step.value), ("email", "ada@example.com"))

        state.filled["email"] = "ada@example.com"
        step = forms.decide(EMAIL_ONLY, self.registration, self.me, state)
        self.assertIsInstance(step, forms.Submit)

        state.submitted = True
        self.assertIsNone(forms.decide(EMAIL_ONLY, self.registration, self.me, state))

    def test_separate_name_fields_are_filled_before_the_email(self) -> None:
        state = forms.State()
        kinds = []
        for _ in range(3):
            step = forms.decide(FIRST_LAST_EMAIL, self.registration, self.me, state)
            self.assertIsInstance(step, forms.Fill)
            assert isinstance(step, forms.Fill)
            kinds.append(step.kind)
            state.filled[step.kind] = step.value
        self.assertEqual(kinds, ["first", "last", "email"])
        self.assertEqual(state.filled["first"], "Ada")
        self.assertEqual(state.filled["last"], "Lovelace")
        self.assertIsInstance(
            forms.decide(FIRST_LAST_EMAIL, self.registration, self.me, state), forms.Submit
        )

    def test_a_form_asking_for_a_name_without_one_configured_is_blocked(self) -> None:
        email_only = forms.Identity(email="ada@example.com")
        step = forms.decide(FIRST_LAST_EMAIL, self.registration, email_only, forms.State())
        self.assertIsInstance(step, forms.Blocked)
        assert isinstance(step, forms.Blocked)
        self.assertIn("name", step.reason)

    def test_a_value_already_on_the_page_is_not_typed_again(self) -> None:
        # The window was seen with its placeholder; now it shows the value, so no label is left to match.
        state = forms.State(field_seen=True)
        step = forms.decide(EMAIL_WITH_VALUE, self.registration, self.me, state)
        self.assertIsInstance(step, forms.Submit)

    def test_a_lone_email_line_is_not_a_registration_wall(self) -> None:
        self.assertIsNone(
            forms.decide(JUST_EMAIL_LINE, self.registration, self.me, forms.State())
        )

    def test_a_landing_page_register_button_is_followed_once(self) -> None:
        landing = form(("Register", 300, 500), ("now", 390, 500))
        state = forms.State()
        step = forms.decide(landing, self.registration, self.me, state)
        self.assertIsInstance(step, forms.Open)
        state.opened = True
        self.assertIsNone(forms.decide(landing, self.registration, self.me, state))

    def test_without_an_identity_a_wall_is_blocked_but_a_landing_page_is_not_followed(self) -> None:
        step = forms.decide(EMAIL_ONLY, self.registration, None, forms.State())
        self.assertIsInstance(step, forms.Blocked, "the person must know a wall needs their details")
        self.assertIsNone(
            forms.decide(form(("Register", 300, 500)), self.registration, None, forms.State())
        )

    def test_attempts_are_capped_instead_of_looping(self) -> None:
        state = forms.State(attempts={"email": 2})
        step = forms.decide(EMAIL_ONLY, self.registration, self.me, state)
        self.assertIsInstance(step, forms.Blocked)
        assert isinstance(step, forms.Blocked)
        self.assertIn("not submitting", step.reason)


class ShowsValueTests(unittest.TestCase):
    def test_a_typed_value_is_seen_on_its_own_line(self) -> None:
        self.assertTrue(forms.shows_value(EMAIL_WITH_VALUE, 314, "ada@example.com"))
        self.assertFalse(forms.shows_value(EMAIL_ONLY, 314, "ada@example.com"))

    def test_ocr_spacing_does_not_break_the_check(self) -> None:
        words = form(("ada@", 100, 300), ("example.com", 170, 300))
        self.assertTrue(forms.shows_value(words, 314, "ada@example.com"))


if __name__ == "__main__":
    unittest.main()
