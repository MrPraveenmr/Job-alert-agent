# Remote Job Alerts for India

Monitor public Greenhouse career boards and get Telegram alerts for early-career software roles whose listings indicate that you can work remotely from India.

## Run locally

Use Python 3.10 or later. The worker has no third-party dependencies. From the workspace root, run:

```powershell
python job_alerts/worker.py once
python job_alerts/worker.py once
python job_alerts/worker.py report
python -m unittest job_alerts.test_worker -v
```

The first successful poll for each board saves its current listings without sending alerts. A repeat poll reports zero new jobs if the listings are unchanged. The report shows active matches, listings to review manually, pending alerts, and the last successful sync for each board.

Edit `boards.json` to select employers. The starter boards are GitLab, Cloudflare, and Twilio. Each key is a Greenhouse board token and each value is the employer's display name. Set `--max-years` to adjust the experience threshold.

## Telegram and deployment

Create your bot with [@BotFather](https://t.me/BotFather) using `/newbot`. From a terminal in the project root, run:

```powershell
python job_alerts/worker.py watch --link-telegram
```

Paste your token at the hidden prompt. Open the bot link printed by the worker, tap **Start**, and send the displayed link code in that private chat. Press Enter in the terminal. The worker sends a test message, then starts monitoring. The credentials are kept for that run. For unattended runs, set `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` in the host's environment. Without them, eligible alerts stay queued in SQLite.

On an always-on host, set the worker command to:

```text
python job_alerts/worker.py watch --db /data/jobs.sqlite3
```

Mount persistent storage at `/data`, or point `--db` at a persistent directory on your host. Configure the host to restart the worker on failure. Polls run every 30 minutes by default. You can also use your host's scheduler to run `once` every 30 minutes with the same database path instead.

The interactive setup sends a test message immediately. The automated tests exercise the delivery path with a mocked Telegram response.

## How alerts work

Jobs are keyed by board and posting ID. An alert is queued when a new listing matches, when a meaningful change leaves a listing matching, or when a match reappears. The email-style text contains the title, employer, eligibility evidence, any detected experience requirement, changed fields when applicable, and the application link. Unsent alerts for removed or superseded listings are cleared on the next successful sync. Failed polls preserve existing data.

Matching uses conservative text rules. Remote roles with ambiguous geography go to the review list. A worldwide or India match is based on the wording the worker recognizes. Check the original posting before applying. The worker checks only the configured Greenhouse boards. Changes become visible after a successful poll, and a Telegram delivery may repeat if Telegram accepts it before the local database can record success.

[Greenhouse Job Board API](https://docs.greenhouse.io/job-board.html) · [Telegram Bot API](https://core.telegram.org/bots/api)
