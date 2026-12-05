import unittest
from unittest.mock import patch

from job_alerts.worker import classify, connect, deliver, poll, setup_telegram, sync


def posting(location, content="1–2 years of software development experience.", title="Software Engineer I"):
    return classify({
        "title": title, "location": {"name": location}, "content": content,
        "absolute_url": "https://example.com/jobs/1",
    }, max_years=2)


class MatchingTests(unittest.TestCase):
    def test_eligibility(self):
        for location, expected in [
            ("Remote - India", "match"), ("Remote - Worldwide", "match"),
            ("Remote - APAC", "review"), ("Remote - US", "skip"), ("Remote - Estonia", "skip"),
            ("Bengaluru (Hybrid)", "skip"),
        ]:
            with self.subTest(location=location):
                self.assertEqual(posting(location).status, expected)
        self.assertEqual(posting("Remote - Worldwide", "Excluding India.").status, "skip")
        self.assertEqual(posting("Remote - India", "3+ years of experience.").status, "skip")
        self.assertEqual(posting("Remote - India", title="Staff Software Engineer").status, "skip")


class PollTests(unittest.TestCase):
    def setUp(self):
        self.db = connect(":memory:")
        self.addCleanup(self.db.close)

    def test_baseline_update_retry_and_deduplication(self):
        boards = {"example": "Example"}
        excluded = {"1": posting("Remote - US")}
        eligible = {"1": posting("Remote - India")}
        self.assertEqual(sync(self.db, "example", "Example", excluded), (1, 0))
        self.assertEqual(sync(self.db, "example", "Example", excluded), (0, 0))
        with patch("job_alerts.worker.fetch", side_effect=OSError("feed unavailable")):
            with self.assertLogs(level="ERROR"):
                self.assertFalse(poll(self.db, boards, 2))
        self.assertEqual(sync(self.db, "example", "Example", eligible), (0, 1))
        self.assertEqual(sync(self.db, "example", "Example", eligible), (0, 0))
        with patch("job_alerts.worker.request_json", side_effect=OSError("timeout")):
            with self.assertRaises(OSError):
                deliver(self.db, "test", "123")
        with patch("job_alerts.worker.request_json", return_value={"ok": True, "result": {}}) as send:
            deliver(self.db, "test", "123")
            deliver(self.db, "test", "123")
            send.assert_called_once()
            self.assertIn(b"Location+changed", send.call_args.args[1])

    def test_new_listing_and_stale_alert_removal(self):
        sync(self.db, "example", "Example", {})
        self.assertEqual(sync(self.db, "example", "Example", {"1": posting("Remote - India")}), (1, 1))
        sync(self.db, "example", "Example", {})
        pending = self.db.execute("SELECT count(*) FROM alerts WHERE sent_at IS NULL").fetchone()[0]
        self.assertEqual(pending, 0)


class TelegramSetupTests(unittest.TestCase):
    def test_links_only_the_chat_that_sent_the_code(self):
        updates = [
            {"message": {"text": "link-abcd", "chat": {"id": 42, "type": "private"}}},
            {"message": {"text": "hello", "chat": {"id": 90, "type": "private"}}},
        ]
        with (
            patch("job_alerts.worker.getpass", return_value="123:fake"),
            patch("job_alerts.worker.secrets.token_hex", return_value="abcd"),
            patch("builtins.print"),
            patch("builtins.input"),
            patch("job_alerts.worker.telegram_request", side_effect=[{"username": "test_bot"}, updates]),
            patch("job_alerts.worker.send_message") as send,
        ):
            self.assertEqual(setup_telegram(), ("123:fake", "42"))
        send.assert_called_once_with("123:fake", "42", "Remote Job Alerts is connected.")
