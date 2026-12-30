"""Platform layer tests: which link belongs to which recorder, and which mismatches must be loud."""

from __future__ import annotations

import unittest

import platforms


class CaptureKindTests(unittest.TestCase):
    def test_a_browser_page_is_captured_from_the_display(self):
        for platform in (platforms.DEMIO, platforms.MEET):
            with self.subTest(platform=platform.id):
                self.assertEqual(platform.capture, platforms.CAPTURE_DISPLAY)

    def test_zoom_is_captured_from_its_window(self):
        self.assertEqual(platforms.ZOOM.capture, platforms.CAPTURE_WINDOW)


class DetectionTests(unittest.TestCase):
    def test_zoom_links_of_every_shape(self):
        for url in (
            "https://us06web.zoom.us/j/81234567890?pwd=abcDEF123",
            "zoom.us/j/81234567890",
            "zoommtg://zoom.us/join?action=join&confno=1",
            "https://company.zoom.us/w/85330823611",
        ):
            with self.subTest(url=url):
                self.assertEqual(platforms.for_url(url), platforms.ZOOM)

    def test_demio_unique_join_link(self):
        self.assertEqual(platforms.for_url("https://my.demio.com/ref/AbCdEf123"), platforms.DEMIO)

    def test_google_meet_link(self):
        self.assertEqual(platforms.for_url("https://meet.google.com/abc-defg-hij"), platforms.MEET)

    def test_an_unrelated_link_is_not_guessed(self):
        self.assertIsNone(platforms.for_url("https://example.com/webinar/123"))
        self.assertIsNone(platforms.for_url(""))
        self.assertIsNone(platforms.for_url("   "))


class ResolveTests(unittest.TestCase):
    def test_auto_reads_the_link(self):
        self.assertEqual(platforms.resolve(None, "https://my.demio.com/ref/x"), platforms.DEMIO)
        self.assertEqual(platforms.resolve("auto", "https://meet.google.com/a-b-c"), platforms.MEET)
        self.assertEqual(platforms.resolve("", "https://zoom.us/j/1"), platforms.ZOOM)

    def test_an_explicit_id_wins_for_an_unrecognised_host(self):
        self.assertEqual(
            platforms.resolve("demio", "https://webinars.example.com/ref/x"), platforms.DEMIO
        )

    def test_a_link_that_contradicts_the_id_is_refused(self):
        with self.assertRaises(ValueError):
            platforms.resolve("zoom", "https://meet.google.com/abc-defg-hij")

    def test_a_typo_in_the_id_is_not_silently_ignored(self):
        with self.assertRaises(ValueError):
            platforms.resolve("demoi", "https://my.demio.com/ref/x")

    def test_id_for_persists_only_what_it_can_prove(self):
        self.assertEqual(platforms.id_for(None, "https://meet.google.com/a-b-c"), "meet")
        self.assertIsNone(platforms.id_for(None, "https://example.com/webinar"))
        self.assertEqual(platforms.id_for("demio", "https://example.com/webinar"), "demio")


class ShapeTests(unittest.TestCase):
    def test_browser_platforms_have_no_client_process_or_classes(self):
        for platform in (platforms.DEMIO, platforms.MEET):
            self.assertEqual(platform.kind, platforms.BROWSER)
            self.assertEqual(platform.scope, "browser")
            self.assertEqual(platform.process_names, ())
            self.assertFalse(platform.chat, "a page's chat is not captured by the Zoom toolbar logic")
            self.assertFalse(platform.email_prompt)

    def test_zoom_keeps_its_client_facts(self):
        self.assertEqual(platforms.ZOOM.kind, platforms.CLIENT)
        self.assertEqual(platforms.ZOOM.process_names, ("zoom.exe",))
        self.assertEqual(platforms.ZOOM.scope, "meeting")
        self.assertTrue(platforms.ZOOM.chat)
        self.assertIn("ConfMultiTabContentWndClass", platforms.ZOOM.primary_classes)

    def test_every_platform_has_a_choice_id(self):
        self.assertEqual(set(platforms.CHOICES), {"zoom", "demio", "meet"})
        for platform in platforms.PLATFORMS:
            self.assertIs(platforms.get(platform.id), platform)


if __name__ == "__main__":
    unittest.main()
