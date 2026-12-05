"""Poll public career sites for fresher roles that can be worked from India."""

import argparse
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from email.utils import parsedate_to_datetime
from getpass import getpass
import html
import json
import logging
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time
from urllib.parse import urlencode
from urllib.error import HTTPError
from urllib.request import Request, urlopen

if __package__:
    from .career_sources import PROVIDERS, validate_source
else:
    from career_sources import PROVIDERS, validate_source


TITLE = (
    r"\b(?:(?:software|back[ -]?end|front[ -]?end|full[ -]?stack) (?:engineer|developer)"
    r"|(?:data(?: science)?|machine[ -]learning|deep[ -]learning|artificial intelligence|AI|ML|MLOps|NLP"
    r"|computer vision|applied AI|generative AI) (?:engineer|developer|scientist)"
    r"|applied scientist)\b"
)
JUNIOR = r"\b(?:junior|associate|entry.level|freshers?|graduate|new grad|(?:engineer|developer|scientist) i|trainee)\b"
FRESHER = re.compile(
    r"\b(?:no (?:prior |professional |work )?experience (?:is )?required"
    r"|(?:open to|welcome|welcomes|suitable for) (?:freshers|(?:recent |new )?graduates)"
    r"|(?:freshers|recent graduates) (?:are welcome|may apply|can apply))\b", re.I
)
SENIOR = r"\b(?:senior|sr\.?|staff|principal|lead|manager|architect|ii|iii|iv)\b"
YEARS = re.compile(
    r"\b(\d+)\s*(?:(?:[-–]|\bto\b)\s*\d+)?\s*\+?\s*years?\b"
    r"[^.!?;\n]{0,65}\b(?:experience|development|engineering|programming)\b", re.I
)
EXCLUDED = re.compile(
    r"\b(?:excluding|except|outside of|cannot hire in|not (?:open|available) (?:in|to))\s+India\b"
    r"|\b(?:must (?:be based|reside|live|be located) in|remote\s*[-:(]?\s*)\s*(?:the )?"
    r"(?:US|USA|UK|Canada|Europe|EMEA|LATAM|EU|United States|United Kingdom)\b"
    r"|\b(?:US|USA|UK|Canada|Europe|EMEA|LATAM|EU|United States|United Kingdom)\s+only\b",
    re.I,
)
INDIAN_LOCATION = re.compile(
    r"\b(?:India|Bengaluru|Bangalore|Hyderabad|Chennai|Mumbai|Pune|New Delhi|Delhi|"
    r"Noida|Gurugram|Gurgaon|Kolkata|Ahmedabad|Kochi|Coimbatore|Chandigarh|"
    r"Thiruvananthapuram|Trivandrum|Indore|Bhubaneswar|Jaipur|Mysuru|Mysore)\b",
    re.I,
)
REMOTE = re.compile(r"\b(?:remote(?:ly)?|work from (?:home|anywhere)|WFH|home.based)\b", re.I)
OFFICE = re.compile(r"\b(?:hybrid|on[ -]?site|in[ -]office|work from office|WFO)\b", re.I)
INDIA = re.compile(
    r"\bremote\s*(?:[-:,(]\s*)?India\b|\bIndia\s*[-:,(]?\s*remote\b"
    r"|\b(?:based|located|residing|work|hire|hiring)\s+(?:remotely\s+)?(?:in|from)\s+India\b"
    r"|\b(?:eligible locations?|hiring locations?|open to candidates in)[: ]+India\b",
    re.I,
)
WORLDWIDE = re.compile(
    r"\b(?:work from anywhere|worldwide remote|remote\s*(?:[-:,(]\s*)?worldwide)\b", re.I
)
COUNTRY_SCOPED_REMOTE = re.compile(
    r"^remote\s*[-:(,]\s*(?:Australia|Brazil|Estonia|France|Germany|Ireland|Japan|"
    r"Mexico|Netherlands|Poland|Singapore|Spain|Sweden|Switzerland)\s*\)?$",
    re.I,
)


@dataclass(frozen=True)
class Job:
    title: str
    location: str
    url: str
    status: str
    evidence: str
    experience: str


def classify(raw, max_years):
    title = raw["title"].strip()
    location = raw["location"]["name"].strip()
    description = html.unescape(raw.get("content") or "")
    description = re.sub(r"(?i)</(?:p|li|div)>|<br\s*/?>", "\n", description)
    description = html.unescape(re.sub(r"<[^>]*>", "", description))
    lines = [" ".join(line.split()) for line in re.split(r"\n|(?<=[.!?])\s+", description)]
    lines = [location, *filter(None, lines)]
    experience = list(YEARS.finditer("\n".join(lines[1:])))
    requirement = max(experience, key=lambda match: int(match[1]), default=None)
    junior = (
        relevant_title(title)
        and (re.search(JUNIOR, title, re.I) or requirement or any(FRESHER.search(line) for line in lines))
        and (requirement is None or int(requirement[1]) <= max_years)
    )
    remote = any(REMOTE.search(line) for line in lines)
    office = OFFICE.search(location)
    local = bool(INDIAN_LOCATION.search(location))
    excluded = next((line for line in lines if EXCLUDED.search(line)), "")
    india = next((line for line in lines if INDIA.search(line)), "")
    worldwide = next((line for line in lines if WORLDWIDE.search(line)), "")
    if not junior:
        status, evidence = "skip", ""
    elif excluded:
        status, evidence = ("review" if india or local else "skip"), excluded
    elif office or not remote:
        status, evidence = ("match", location) if local else ("skip", location)
    elif COUNTRY_SCOPED_REMOTE.fullmatch(location) and not (india or worldwide):
        status, evidence = "skip", location
    elif local or india or worldwide:
        status, evidence = "match", location if local else india or worldwide
    else:
        status, evidence = "review", "Hiring eligibility for India is unclear."
    return Job(title, location, raw["absolute_url"], status, evidence,
               requirement[0] if requirement else "")


def request_json(url, data=None):
    request = Request(url, data=data, headers={"User-Agent": "personal-job-alerts/1.0"})
    with urlopen(request, timeout=15) as response:
        return json.load(response)


def fetch(board, max_years):
    url = f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs?content=true"
    payload = request_json(url)
    rows = payload["jobs"]
    jobs = {str(row["id"]): classify(row, max_years) for row in rows}
    if len(jobs) != len(rows) or payload.get("meta", {}).get("total", len(rows)) != len(rows):
        raise ValueError("Incomplete board response")
    return jobs


def connect(path):
    db = sqlite3.connect(path, timeout=30)
    db.executescript("""
        CREATE TABLE IF NOT EXISTS boards (
            board TEXT PRIMARY KEY, synced_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS board_backoff (
            board TEXT PRIMARY KEY, retry_at INTEGER NOT NULL, failures INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS jobs (
            board TEXT NOT NULL, posting_id TEXT NOT NULL, record TEXT NOT NULL,
            first_seen TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, active INTEGER NOT NULL,
            PRIMARY KEY (board, posting_id)
        );
        CREATE TABLE IF NOT EXISTS alerts (
            id INTEGER PRIMARY KEY, board TEXT NOT NULL, posting_id TEXT NOT NULL,
            message TEXT NOT NULL, sent_at TEXT
        );
    """)
    return db


@contextmanager
def transaction(db):
    with db:
        db.execute("BEGIN IMMEDIATE")
        yield


def alert_message(company, job, previous):
    parts = [f"{'Updated' if previous else 'New'} job: {job.title} at {company}",
             f"Location: {job.location}", f"Eligibility: {job.evidence[:400]}"]
    if job.experience:
        parts.append(f"Experience: {job.experience}")
    if previous:
        for field in ("title", "location", "evidence", "experience"):
            old, new = previous[field], getattr(job, field)
            if old != new:
                parts.append(f"{field.title()} changed: {old[:250] or 'unspecified'} → {new[:250] or 'unspecified'}")
    parts.append(job.url)
    return "\n".join(parts)


def sync(db, board, company, jobs, *, complete=True):
    new = queued = 0
    with transaction(db):
        baseline = db.execute("SELECT 1 FROM boards WHERE board = ?", (board,)).fetchone() is None
        existing = {
            posting_id: (json.loads(record), active)
            for posting_id, record, active in db.execute(
                "SELECT posting_id, record, active FROM jobs WHERE board = ?", (board,)
            )
        }
        removed = existing.keys() - jobs.keys() if complete else ()
        for posting_id in removed:
            db.execute("UPDATE jobs SET active = 0 WHERE board = ? AND posting_id = ?", (board, posting_id))
            db.execute("DELETE FROM alerts WHERE board = ? AND posting_id = ? AND sent_at IS NULL",
                       (board, posting_id))
        for posting_id, job in jobs.items():
            previous, active = existing.get(posting_id, (None, False))
            record = asdict(job)
            new += previous is None
            changed = not active or any(
                record[field] != previous[field]
                for field in ("title", "location", "status", "evidence", "experience")
            )
            db.execute("""
                INSERT INTO jobs (board, posting_id, record, active) VALUES (?, ?, ?, 1)
                ON CONFLICT(board, posting_id) DO UPDATE SET record = excluded.record, active = 1
            """, (board, posting_id, json.dumps(record)))
            if changed:
                db.execute("DELETE FROM alerts WHERE board = ? AND posting_id = ? AND sent_at IS NULL",
                           (board, posting_id))
                if not baseline and job.status == "match":
                    db.execute("INSERT INTO alerts (board, posting_id, message) VALUES (?, ?, ?)",
                               (board, posting_id, alert_message(company, job, previous if active else None)))
                    queued += 1
        db.execute("INSERT OR REPLACE INTO boards VALUES (?, CURRENT_TIMESTAMP)", (board,))
    return new, queued


def telegram_request(token, method, fields=None):
    data = urlencode(fields).encode() if fields is not None else None
    payload = request_json(f"https://api.telegram.org/bot{token}/{method}", data)
    if payload.get("ok") is not True:
        raise ValueError("Telegram rejected the request")
    return payload["result"]


def send_message(token, chat_id, message):
    telegram_request(token, "sendMessage", {
        "chat_id": chat_id, "text": message, "disable_web_page_preview": "true",
    })


def setup_telegram():
    token = getpass("Telegram bot token from BotFather: ").strip()
    if not re.fullmatch(r"\d+:[A-Za-z0-9_-]+", token):
        raise ValueError("Copy the complete bot token from BotFather.")

    bot = telegram_request(token, "getMe")
    code = f"link-{secrets.token_hex(4)}"
    print(f"Open https://t.me/{bot['username']}, tap Start, and send this message: {code}")
    input("Press Enter here after sending the message. ")
    updates = telegram_request(token, "getUpdates", {"allowed_updates": '["message"]'})
    for update in reversed(updates):
        message = update.get("message", {})
        chat = message.get("chat", {})
        if message.get("text") == code and chat.get("type") == "private":
            chat_id = str(chat["id"])
            send_message(token, chat_id, "Remote Job Alerts is connected.")
            return token, chat_id
    raise ValueError("Link message not found. Run setup again and send the new code to the bot shown.")


def deliver(db, token, chat_id):
    if not token or not chat_id:
        return
    while True:
        with transaction(db):
            row = db.execute("SELECT id, message FROM alerts WHERE sent_at IS NULL ORDER BY id LIMIT 1").fetchone()
            if row is None:
                return
            alert_id, message = row
            send_message(token, chat_id, message)
            db.execute("UPDATE alerts SET sent_at = CURRENT_TIMESTAMP WHERE id = ?", (alert_id,))


def rate_limit_retry_at(error, now, failures):
    """Back off for an hour initially, up to a day, or longer if requested."""
    retry_at = now + min(3600 * 2 ** min(failures - 1, 5), 86400)
    retry_after = error.headers.get("Retry-After") if error.headers else None
    if retry_after:
        try:
            server_retry = now + int(retry_after)
        except ValueError:
            try:
                server_retry = int(parsedate_to_datetime(retry_after).timestamp())
            except (TypeError, ValueError, OverflowError):
                server_retry = now
        retry_at = max(retry_at, server_retry)
    return retry_at


def poll(db, boards, max_years):
    synced = 0
    for board, source in boards.items():
        greenhouse = isinstance(source, str)
        company = source if greenhouse else source["company"]
        backoff = db.execute(
            "SELECT retry_at, failures FROM board_backoff WHERE board = ?", (board,)
        ).fetchone()
        if backoff and backoff[0] > time.time():
            logging.warning("%s sync deferred after HTTP 429 until %s UTC",
                            company, time.strftime("%Y-%m-%d %H:%M", time.gmtime(backoff[0])))
            continue
        try:
            if greenhouse:
                jobs = fetch(board, max_years)
            else:
                adapter = PROVIDERS[source["provider"]]
                jobs = {
                    row["id"]: classify(row, max_years)
                    for row in adapter(source, relevant_title)
                }
            new, queued = sync(db, board, company, jobs, complete=greenhouse)
            if backoff:
                with db:
                    db.execute("DELETE FROM board_backoff WHERE board = ?", (board,))
            synced += 1
            matches = sum(job.status == "match" for job in jobs.values())
            review = sum(job.status == "review" for job in jobs.values())
            logging.info(
                "%s: %d listings checked, %d first seen, %d eligible, %d to review, %d alerts queued",
                company, len(jobs), new, matches, review, queued,
            )
        except HTTPError as error:
            if error.code != 429:
                logging.error("%s sync failed: %s", company, error)
                continue
            failures = backoff[1] + 1 if backoff else 1
            retry_at = rate_limit_retry_at(error, int(time.time()), failures)
            with db:
                db.execute("INSERT OR REPLACE INTO board_backoff VALUES (?, ?, ?)",
                           (board, retry_at, failures))
            logging.warning("%s returned HTTP 429; next attempt after %s UTC",
                            company, time.strftime("%Y-%m-%d %H:%M", time.gmtime(retry_at)))
        except (OSError, ValueError, KeyError, IndexError, TypeError, sqlite3.Error) as error:
            logging.error("%s sync failed: %s", company, error)
    try:
        deliver(db, os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID"))
    except (OSError, ValueError, sqlite3.Error) as error:
        # Telegram URLs contain the bot token. Log only the error type.
        logging.error("Telegram delivery failed (%s); alert remains queued", type(error).__name__)
        return False
    if not synced:
        logging.error("No career boards synced successfully")
    return synced > 0


def relevant_title(title):
    return bool(re.search(TITLE, title, re.I) and not re.search(SENIOR, title, re.I))


def report(db):
    for board, synced_at in db.execute("SELECT board, synced_at FROM boards ORDER BY board"):
        print(f"{board} last successful sync: {synced_at} UTC")
    pending = db.execute("SELECT count(*) FROM alerts WHERE sent_at IS NULL").fetchone()[0]
    print(f"Pending alerts: {pending}")
    for board, record in db.execute("SELECT board, record FROM jobs WHERE active = 1 ORDER BY board"):
        job = Job(**json.loads(record))
        if job.status in {"match", "review"}:
            print(f"[{job.status}] {job.title} ({board}) | {job.location} | {job.evidence[:300]} | {job.url}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("once", "watch", "report"))
    parser.add_argument("--config", type=Path, default=Path(__file__).with_name("boards.json"))
    parser.add_argument("--db", type=Path, default=Path(__file__).with_name("jobs.sqlite3"))
    parser.add_argument("--interval", type=int, default=1800, help="Seconds between completed polls")
    parser.add_argument("--max-years", type=int, default=0,
                        help="Highest required minimum years of experience (default: 0, freshers)")
    parser.add_argument("--link-telegram", action="store_true", help="Connect and test Telegram before polling")
    args = parser.parse_args()
    if args.interval <= 0 or args.max_years < 0:
        parser.error("interval must be positive and max-years must be nonnegative")
    if args.link_telegram and args.command == "report":
        parser.error("--link-telegram requires once or watch")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    with closing(connect(args.db)) as db:
        if args.command == "report":
            report(db)
            return 0
        boards = json.loads(args.config.read_text(encoding="utf-8"))
        if not isinstance(boards, dict) or not boards or any(
            not re.fullmatch(r"[a-zA-Z0-9_-]+", key)
            or not (bool(source.strip()) if isinstance(source, str) else validate_source(source))
            for key, source in boards.items()
        ):
            parser.error("config must contain valid Greenhouse board tokens or career source settings")
        if args.link_telegram:
            try:
                token, chat_id = setup_telegram()
            except HTTPError as error:
                hints = {
                    401: "Check your token with BotFather.",
                    404: "Check your token with BotFather.",
                    409: "Use a bot without an active webhook or another process reading its messages.",
                    429: "Wait a moment and try again.",
                }
                parser.exit(1, f"Telegram returned HTTP {error.code}. {hints.get(error.code, 'Try again.') }\n")
            except (OSError, EOFError, KeyError):
                parser.exit(1, "Telegram setup could not complete. Check your connection and try again.\n")
            except ValueError as error:
                parser.exit(1, f"Telegram setup: {error}\n")
            os.environ["TELEGRAM_BOT_TOKEN"] = token
            os.environ["TELEGRAM_CHAT_ID"] = chat_id
            print("Test message sent. Starting the job-alert worker.")
        elif not (os.getenv("TELEGRAM_BOT_TOKEN") and os.getenv("TELEGRAM_CHAT_ID")):
            logging.info("Telegram credentials are missing; alerts will remain queued")
        try:
            while True:
                success = poll(db, boards, args.max_years)
                if args.command == "once":
                    return 0 if success else 1
                time.sleep(args.interval)
        except KeyboardInterrupt:
            return 0


if __name__ == "__main__":
    raise SystemExit(main())
