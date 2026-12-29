"""Browser launcher tests: argv, profile layout, browser discovery. No browser is started."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import browser


CHROME = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")


class CommandTests(unittest.TestCase):
    def test_app_window_in_the_dedicated_profile(self):
        args = browser.command(
            browser.Browser(CHROME),
            "https://meet.google.com/abc-defg-hij",
            Path(r"C:\profiles\meet"),
        )
        self.assertEqual(args[0], str(CHROME))
        self.assertIn("--app=https://meet.google.com/abc-defg-hij", args)
        self.assertIn(r"--user-data-dir=C:\profiles\meet", args)
        self.assertIn("--no-first-run", args)
        self.assertIn("--no-default-browser-check", args)
        # A hard close marks the profile crashed; the next launch must not show the restore bubble.
        self.assertIn("--disable-session-crashed-bubble", args)

    def test_the_url_is_one_argument_so_it_cannot_be_split(self):
        args = browser.command(
            browser.Browser(CHROME), "https://my.demio.com/ref/a b", Path("C:/p")
        )
        self.assertEqual([arg for arg in args if arg.startswith("--app=")], ["--app=https://my.demio.com/ref/a b"])


class ProfileTests(unittest.TestCase):
    def test_one_profile_per_platform(self):
        root = Path("C:/local/zoom-recorder/browser")
        self.assertEqual(browser.profile_dir("demio", root), root / "demio")
        self.assertNotEqual(
            browser.profile_dir("demio", root), browser.profile_dir("meet", root)
        )

    def test_the_profile_is_outside_the_recordings_folder(self):
        # A profile in ./recordings would be picked up as output and deleted by retention.
        root = browser.profile_root()
        self.assertIn("zoom-recorder", str(root))
        self.assertNotIn("recordings", str(root).lower())


class FindTests(unittest.TestCase):
    def test_preferred_exe_must_exist(self):
        with tempfile.TemporaryDirectory() as temp:
            missing = Path(temp) / "chrome.exe"
            self.assertIsNone(browser.find_browser(missing))
            missing.write_text("", encoding="utf-8")
            found = browser.find_browser(missing)
            self.assertIsNotNone(found)
            assert found is not None
            self.assertEqual(found.exe, missing)

    def test_the_first_existing_candidate_wins(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            edge = root / "msedge.exe"
            edge.write_text("", encoding="utf-8")
            found = browser.find_browser(candidates=[root / "chrome.exe", edge])
            self.assertIsNotNone(found)
            assert found is not None
            self.assertEqual(found.exe, edge)

    def test_no_browser_at_all_is_none_not_an_exception(self):
        with tempfile.TemporaryDirectory() as temp:
            self.assertIsNone(browser.find_browser(candidates=[Path(temp) / "none.exe"]))


if __name__ == "__main__":
    unittest.main()
