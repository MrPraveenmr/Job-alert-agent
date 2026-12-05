# Remote Job Alerts for India

Monitor public careers sites and get Telegram alerts for fresher software, data engineering, data science, and AI roles. The worker includes on-site and hybrid roles based in India, work-from-home roles in India, and remote roles open to applicants working from India.

## Run locally

Use Python 3.10 or later. The worker has no third-party dependencies. From the workspace root, run:

```powershell
python job_alerts/worker.py once
python job_alerts/worker.py once
python job_alerts/worker.py report
python -m unittest job_alerts.test_worker -v
```

The first successful poll for each board saves its current listings without sending alerts. A repeat poll reports zero new jobs if the listings are unchanged. The report shows active matches, listings to review manually, pending alerts, and the last successful sync for each board.

Edit `boards.json` to select employers. GitLab, Cloudflare, and Twilio use Greenhouse. American Express uses Oracle Recruiting, Apple uses its public careers pages, Cisco uses Phenom, and Micron is configured through its Workday careers board. The default experience threshold is zero required years. The filter accepts roles with a zero-year minimum or early-career wording without a detected positive minimum. Set `--max-years 2` if you also want roles that require up to two years of experience.

For a new Greenhouse employer, add `"board-token": "Company Name"`. For an employer on one of the other supported platforms, copy the corresponding object in `boards.json` and update its company, URLs, and site identifier where applicable. Restart the worker after saving. A new careers platform needs an adapter in `career_sources.py`.

The company-specific adapters scan a limited number of search pages each poll. Adjust `pages` in the source configuration to widen coverage. An older job can fall outside that window, so the worker does not infer closures from missing results for those sources. Check the original posting for availability. If a source fails, the worker logs the error and continues with the other sources. Micron's Workday board failed TLS certificate validation during live verification, so its monitoring has not yet been verified.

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

### Run while your computer is off

**Free GitHub Actions option.** Open the repository's **Settings > Secrets and variables > Actions** and create repository secrets named `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`. Then open **Actions > Job alerts > Run workflow** on `main` and check **Send a Telegram test message before polling**. Use the chat ID instructions below if needed. After you receive the test message and see successful syncs in the run log, stop the local worker.

Runs are scheduled at minutes 13 and 43 of each hour and can start late if GitHub is busy. The workflow saves SQLite in GitHub's Actions cache between runs. If the cache is evicted, the next run builds a fresh baseline. GitHub may disable scheduled workflows in a public repository after 60 days without repository activity.

A source returning HTTP 429 enters a cooldown. The worker waits at least one hour, honors longer `Retry-After` values, and increases the delay on repeated rate limits. Other sources continue syncing and sending alerts. The run fails if every source misses its sync or Telegram delivery fails. Check the log for each source's status.

**Paid Render option.**

The repository root contains `render.yaml` for a paid Render background worker in Singapore. It runs the existing 30-minute polling loop and stores SQLite on a 1 GB persistent disk. Review the service and disk charges in Render before creating it.

1. In [Render](https://dashboard.render.com/), select **New > Blueprint**, connect the GitHub repository, and choose its `main` branch.
2. Enter the existing BotFather token and private Telegram chat ID in the two secret prompts. Enter them directly in Render. The Blueprint stores only their names.
3. After the service starts, open its **Logs** and check for successful source syncs. A new cloud database creates its own baseline without sending alerts for existing postings.
4. In the worker's **Shell**, send a one-time test message using the service's configured secrets:

```sh
python -c 'import os; from job_alerts.worker import send_message; send_message(os.environ["TELEGRAM_BOT_TOKEN"], os.environ["TELEGRAM_CHAT_ID"], "Cloud job alerts are connected.")'
```

After the message arrives, stop the local worker to avoid overlapping polls from two databases. You can then shut down your computer.

If you need your chat ID, send a fresh message to your bot and run the following in local PowerShell. Paste the token at the hidden prompt, then take the ID from the private chat whose message you just sent.

```powershell
$tokenInput = Read-Host 'BotFather token' -AsSecureString
$botToken = [System.Net.NetworkCredential]::new('', $tokenInput).Password
$updates = Invoke-RestMethod "https://api.telegram.org/bot$botToken/getUpdates"
$updates.result | ForEach-Object { $_.message } |
    Where-Object { $_.chat.type -eq 'private' } |
    Select-Object @{Name='ChatId'; Expression={$_.chat.id}}, text
Remove-Variable botToken, tokenInput
```

## How alerts work

Jobs are keyed by board and posting ID. An alert is queued when a new listing matches, when a meaningful change leaves a listing matching, or when a match reappears. The email-style text contains the title, employer, eligibility evidence, any detected experience requirement, changed fields when applicable, and the application link. Unsent alerts for removed or superseded listings are cleared on the next successful sync. Failed polls preserve existing data.

Matching uses conservative text rules. Remote roles with ambiguous geography go to the review list. A worldwide or India match is based on the wording the worker recognizes. Check the original posting before applying. Changes become visible after a successful poll, and a Telegram delivery may repeat if Telegram accepts it before the local database can record success.

[Greenhouse Job Board API](https://docs.greenhouse.io/job-board.html) · [Telegram Bot API](https://core.telegram.org/bots/api)
