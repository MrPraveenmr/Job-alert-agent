import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from job_alerts.career_sources import phenom, workday
from job_alerts.worker import classify, connect, deliver, poll, setup_telegram, sync


def posting(location, content="1–2 years of software development experience.", title="Software Engineer I"):
    return classify({
        "title": title, "location": {"name": location}, "content": content,
        "absolute_url": "https://example.com/jobs/1",
    }, max_years=2)


class MatchingTests(unittest.TestCase):
    def test_data_and_ai_titles_use_the_same_eligibility_rules(self):
        for title in (
            "Data Engineer I", "Associate Data Scientist", "Machine Learning Engineer I",
            "Junior AI Engineer", "Deep Learning Engineer I",
        ):
            with self.subTest(title=title):
                self.assertEqual(posting("Remote - India", title=title).status, "match")
                self.assertEqual(posting("Remote - US", title=title).status, "skip")
        self.assertEqual(posting("Remote - India", title="Senior Data Engineer").status, "skip")

    def test_eligibility(self):
        for location, expected in [
            ("Remote - India", "match"), ("Remote - Worldwide", "match"),
            ("Remote - APAC", "review"), ("Remote - US", "skip"), ("Remote - Estonia", "skip"),
            ("Bengaluru (Hybrid)", "match"),
        ]:
            with self.subTest(location=location):
                self.assertEqual(posting(location).status, expected)
        self.assertEqual(posting("Remote - Worldwide", "Excluding India.").status, "skip")
        self.assertEqual(posting("Remote - India", "3+ years of experience.").status, "skip")
        self.assertEqual(posting("Remote - India", title="Staff Software Engineer").status, "skip")

    def test_freshers_across_work_arrangements(self):
        for location in ("Bengaluru (Hybrid)", "Pune - On-site", "Mumbai - Work from office",
                         "Gurugram, India", "Work from home - India", "Remote - Worldwide"):
            with self.subTest(location=location):
                self.assertEqual(posting(location, "0 to 2 years of experience.").status, "match")
                raw = {"title": "Data Engineer", "location": {"name": location},
                       "absolute_url": "https://example.com/1", "content": "Freshers may apply."}
                self.assertEqual(classify(raw, 0).status, "match")
                raw["content"] = "1–2 years of experience."
                self.assertEqual(classify(raw, 0).status, "skip")
        self.assertEqual(posting("London (Hybrid)").status, "skip")
        self.assertEqual(posting("New York - On-site").status, "skip")
        self.assertEqual(posting("Work from home").status, "review")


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

    def test_rate_limit_defers_one_board_and_other_boards_keep_syncing(self):
        boards = {"micron": "Micron", "other": "Other"}
        rate_limit = HTTPError("https://example.com", 429, "Too Many Requests", {"Retry-After": "7200"}, None)
        with (
            patch("job_alerts.worker.fetch", side_effect=[rate_limit, {}, {}, {}, {}]) as fetch,
            patch("job_alerts.worker.time.time") as now,
            patch("job_alerts.worker.deliver") as deliver,
            self.assertLogs(level="WARNING"),
        ):
            now.return_value = 100
            self.assertTrue(poll(self.db, boards, 2))
            self.assertEqual(self.db.execute("SELECT * FROM board_backoff").fetchone(), ("micron", 7300, 1))
            now.return_value = 1900
            self.assertTrue(poll(self.db, boards, 2))
            self.assertEqual([call.args[0] for call in fetch.call_args_list], ["micron", "other", "other"])
            now.return_value = 7300
            self.assertTrue(poll(self.db, boards, 2))
            self.assertIsNone(self.db.execute("SELECT * FROM board_backoff").fetchone())
            self.assertEqual(deliver.call_count, 3)

    def test_bounded_source_uses_the_same_queue_without_realerting_returned_jobs(self):
        boards = {"test": {"company": "Example", "provider": "workday"}}
        row = {"id": "1", "title": "Data Engineer I", "location": {"name": "Remote - India"},
               "absolute_url": "https://example.com/1"}
        with (
            patch.dict("os.environ", {"TELEGRAM_BOT_TOKEN": "", "TELEGRAM_CHAT_ID": ""}),
            patch.dict("job_alerts.worker.PROVIDERS", {"workday": lambda *_: []}),
        ):
            self.assertTrue(poll(self.db, boards, 2))
        with patch.dict("os.environ", {"TELEGRAM_BOT_TOKEN": "", "TELEGRAM_CHAT_ID": ""}):
            for rows in ([row], [], [row]):
                with patch.dict("job_alerts.worker.PROVIDERS", {"workday": lambda *_: rows}):
                    self.assertTrue(poll(self.db, boards, 2))
        alerts = self.db.execute("SELECT message FROM alerts").fetchall()
        self.assertEqual(len(alerts), 1)
        self.assertIn("Data Engineer I at Example", alerts[0][0])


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


class CareerSourceTests(unittest.TestCase):
    def test_cisco_reads_posting_data_after_the_tracking_configuration(self):
        listing = {"status": 200, "totalHits": 1, "data": {"jobs": [{
            "title": "Data Engineer I", "jobId": "1", "jobSeqNo": "CISCO1",
            "location": "Bangalore, India", "RemoteType": "Hybrid",
        }]}}
        detail = {"status": 200, "data": {"job": {"jobId": "1", "description": "Python development."}}}
        pages = [
            '"eagerLoadRefineSearch":' + json.dumps(listing),
            '"jobDetail":"data.job"; "jobDetail":' + json.dumps(detail),
        ]
        with patch("job_alerts.career_sources.read", side_effect=pages):
            first, = phenom({"url": "https://example.com", "pages": 1}, lambda _: True)
        self.assertEqual(classify(first, 2).status, "match")
        self.assertEqual(first["content"], "Python development.")

    def test_workday_normalizes_remote_location_and_description(self):
        listing = {"total": 1, "jobPostings": [{
            "title": "AI Engineer I", "externalPath": "/job/India/AI-Engineer_1",
        }]}
        detail = {"jobPostingInfo": {
            "jobReqId": "1", "location": "Bangalore, India", "remoteType": "Remote",
            "externalUrl": "https://example.com/job/India/AI-Engineer_1",
            "jobDescription": "1 year of development experience.",
        }}
        with patch("job_alerts.career_sources.read", side_effect=map(json.dumps, (listing, detail))) as read:
            first, = workday({"url": "https://example.com/api", "pages": 1}, lambda _: True)
        self.assertEqual(classify(first, 2).status, "match")
        self.assertEqual(read.call_args_list[0].args[1]["offset"], 0)
