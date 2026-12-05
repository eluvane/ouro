#!/usr/bin/env python3
"""Check the Chromium RSS sampler with local process and CDP inputs."""

from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

import measure_extension


class ChromiumRssTests(unittest.TestCase):
    def test_gets_browser_pid_from_browser_level_session(self):
        browser = Mock()
        session = browser.new_browser_cdp_session.return_value
        session.send.return_value = {"processInfo": [{"id": 23, "type": "renderer"}, {"id": 17, "type": "browser"}]}
        self.assertEqual(measure_extension.chromium_browser_pid(SimpleNamespace(browser=browser)), 17)
        session.send.assert_called_once_with("SystemInfo.getProcessInfo")
        session.detach.assert_called_once_with()

    def test_rejects_missing_or_ambiguous_browser_pid(self):
        with self.assertRaisesRegex(RuntimeError, "browser-level CDP session"):
            measure_extension.chromium_browser_pid(SimpleNamespace(browser=None))
        browser = Mock()
        session = browser.new_browser_cdp_session.return_value
        for processes in ([], [{"type": "browser", "id": True}],
                          [{"type": "browser", "id": 17}, {"type": "browser", "id": 18}]):
            with self.subTest(processes=processes):
                session.send.return_value = {"processInfo": processes}
                with self.assertRaisesRegex(RuntimeError, "exactly one valid browser PID"):
                    measure_extension.chromium_browser_pid(SimpleNamespace(browser=browser))

    def test_counts_maximum_of_tree_samples_instead_of_sum_of_process_peaks(self):
        reader = Mock()
        reader.process_tree.return_value = [17, 23]
        reader.read_rss_kb.side_effect = [100, 10, 10, 101]
        with (patch.object(measure_extension, "browser_rss_reader", return_value=(reader, "test RSS source")),
              patch.object(measure_extension, "chromium_browser_pid", return_value=17),
              patch.object(measure_extension, "RSS_INTERVAL_SECONDS", 60),
              measure_extension.sampled_browser_rss(object()) as report):
            self.assertEqual(report, {})
        self.assertEqual(report["browserPid"], 17)
        self.assertEqual(report["sampleCount"], 2)
        self.assertEqual(report["samplesRssBytes"], [110 * 1024, 111 * 1024])
        self.assertEqual(report["peakSampledRssBytes"], 111 * 1024)
        self.assertEqual(reader.process_tree.call_args_list, [call(17), call(17)])

    def test_reports_unreadable_tree_and_ignores_an_exited_child(self):
        reader = Mock()
        reader.process_tree.return_value = [17]
        with self.assertRaisesRegex(RuntimeError, "could not enumerate descendants"):
            measure_extension.browser_tree_rss_kib(reader, 17)
        reader.read_rss_kb.assert_not_called()

        reader.process_tree.return_value = [17, 23]
        reader.read_rss_kb.side_effect = [0, 10]
        with self.assertRaisesRegex(RuntimeError, "browser PID 17"):
            measure_extension.browser_tree_rss_kib(reader, 17)

        for active in ([17, 23, 29], [17]):
            with self.subTest(active=active):
                reader.process_tree.side_effect = [[17, 23, 29], active]
                reader.read_rss_kb.side_effect = [100, 0, 25]
                with self.assertRaisesRegex(RuntimeError, "could not read RSS for Chromium descendants"):
                    measure_extension.browser_tree_rss_kib(reader, 17)

        reader.process_tree.side_effect = [[17, 23, 29], [17, 29]]
        reader.read_rss_kb.side_effect = [100, 0, 25]
        self.assertEqual(measure_extension.browser_tree_rss_kib(reader, 17), 125)

    def test_requires_chromium_and_a_browser_executable_before_reading_package(self):
        for profile, executable in (("firefox", Path("example.exe")), ("chrome", None)):
            with self.subTest(profile=profile, executable=executable), self.assertRaisesRegex(
                ValueError, "--browser-rss requires chrome and --executable",
            ):
                measure_extension.measure(profile, Path("missing"), Path("missing"), executable, browser_rss=True)


if __name__ == "__main__":
    unittest.main()
