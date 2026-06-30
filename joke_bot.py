"""
Discord Joke Scheduler — Web Dashboard
A local Flask web app that lets you schedule jokes to post to Discord
via a webhook. Uses Mistral AI for joke generation and APScheduler
for timed delivery.

Run:  python joke_bot.py
Open: http://localhost:5000
"""

import requests
import json
import os
import sys
import io
import uuid
from datetime import datetime, timedelta

from flask import Flask, render_template, request, jsonify
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger
from dotenv import load_dotenv

# Fix Windows console encoding
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace", line_buffering=True)
sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace", line_buffering=True)

# Load environment variables
load_dotenv()

# --- Configuration -----------------------------------------------------------

DISCORD_WEBHOOK_URL = os.getenv("DISCORD_WEBHOOK_URL")
if not DISCORD_WEBHOOK_URL:
    print("[ERROR] DISCORD_WEBHOOK_URL not found in .env file.")
    sys.exit(1)

MISTRAL_API_KEY = os.getenv("MISTRAL_API_KEY")
if not MISTRAL_API_KEY:
    print("[ERROR] MISTRAL_API_KEY not found in .env file.")
    sys.exit(1)

MISTRAL_API_URL = "https://api.mistral.ai/v1/chat/completions"

BOT_USERNAME = "Joke Bot"
BOT_AVATAR_URL = (
    "https://em-content.zobj.net/source/apple/391/"
    "rolling-on-the-floor-laughing_1f923.png"
)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SCHEDULES_FILE = os.path.join(BASE_DIR, "schedules.json")

# --- Flask & Scheduler Setup -------------------------------------------------

app = Flask(__name__)
scheduler = BackgroundScheduler(daemon=True)

# In-memory log of recently posted jokes (last 10)
recent_posts = []


# --- Core Functions ----------------------------------------------------------

def generate_joke() -> str:
    """Call the Mistral API to generate a single joke."""
    print("[*] Calling Mistral API...")
    headers = {
        "Authorization": f"Bearer {MISTRAL_API_KEY}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": "mistral-small-latest",
        "messages": [
            {
                "role": "system",
                "content": (
                    "You are a world-class comedian. "
                    "Reply with ONE short, funny, and original joke. "
                    "Do not include any preamble, labels, or extra commentary - "
                    "just the joke itself."
                ),
            },
            {"role": "user", "content": "Tell me a joke."},
        ],
        "temperature": 1.0,
        "max_tokens": 200,
    }
    response = requests.post(
        MISTRAL_API_URL, headers=headers, json=payload, timeout=30
    )
    response.raise_for_status()
    data = response.json()
    joke = data["choices"][0]["message"]["content"].strip()
    print(f"[+] Mistral returned joke: {joke[:60]}...")
    return joke


def post_joke_to_discord(schedule_id=None, raise_on_error=False):
    """Generate a joke and post it to Discord.

    Args:
        schedule_id: If set, identifies the schedule that triggered this.
        raise_on_error: If True, re-raise exceptions (used by API routes).
                        If False, catch silently (used by APScheduler background jobs).
    """
    try:
        joke = generate_joke()

        print("[*] Posting to Discord webhook...")
        payload = {
            "username": BOT_USERNAME,
            "avatar_url": BOT_AVATAR_URL,
            "embeds": [
                {
                    "title": "Joke of the Moment",
                    "description": joke,
                    "color": 0xFFD700,
                    "footer": {
                        "text": "Powered by Mistral AI | React if you laughed!",
                    },
                    "timestamp": datetime.utcnow().isoformat(),
                }
            ],
        }
        response = requests.post(DISCORD_WEBHOOK_URL, json=payload, timeout=15)
        response.raise_for_status()

        # Track in recent posts
        recent_posts.insert(0, {
            "joke": joke,
            "posted_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "schedule_id": schedule_id,
        })
        if len(recent_posts) > 10:
            recent_posts.pop()

        print(f"[+] Joke posted successfully!")

        # If this was a one-time schedule, remove it from storage
        if schedule_id:
            schedules = load_schedules()
            schedule = next((s for s in schedules if s["id"] == schedule_id), None)
            if schedule and not schedule.get("recurring", False):
                schedules = [s for s in schedules if s["id"] != schedule_id]
                save_schedules(schedules)
                print(f"[*] One-time schedule {schedule_id} completed and removed.")

        return joke

    except Exception as e:
        print(f"[ERROR] Failed to post joke: {e}")
        import traceback
        traceback.print_exc()
        if raise_on_error:
            raise


# --- Schedule Persistence ----------------------------------------------------

def load_schedules():
    """Load schedules from disk."""
    if os.path.exists(SCHEDULES_FILE):
        try:
            with open(SCHEDULES_FILE, "r") as f:
                return json.load(f)
        except (json.JSONDecodeError, IOError):
            return []
    return []


def save_schedules(schedules):
    """Save schedules to disk."""
    with open(SCHEDULES_FILE, "w") as f:
        json.dump(schedules, f, indent=2)


def restore_schedules():
    """Restore all saved schedules into APScheduler on startup."""
    schedules = load_schedules()
    valid_schedules = []

    for s in schedules:
        hour, minute = map(int, s["time"].split(":"))
        sid = s["id"]

        if s.get("recurring", False):
            # Daily cron job
            scheduler.add_job(
                post_joke_to_discord,
                CronTrigger(hour=hour, minute=minute),
                id=sid,
                kwargs={"schedule_id": sid},
                replace_existing=True,
            )
            valid_schedules.append(s)
            print(f"[*] Restored daily schedule '{sid}' at {s['time']}")
        else:
            # One-time — figure out the next run date
            now = datetime.now()
            run_date = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if run_date <= now:
                run_date += timedelta(days=1)

            scheduler.add_job(
                post_joke_to_discord,
                DateTrigger(run_date=run_date),
                id=sid,
                kwargs={"schedule_id": sid},
                replace_existing=True,
            )
            valid_schedules.append(s)
            print(f"[*] Restored one-time schedule '{sid}' at {run_date}")

    save_schedules(valid_schedules)


# --- API Routes --------------------------------------------------------------

@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/schedules", methods=["GET"])
def get_schedules():
    """Return all active schedules."""
    schedules = load_schedules()
    # Enrich with next run time from APScheduler
    for s in schedules:
        job = scheduler.get_job(s["id"])
        if job and job.next_run_time:
            s["next_run"] = job.next_run_time.strftime("%Y-%m-%d %H:%M:%S")
        else:
            s["next_run"] = None
    return jsonify(schedules)


@app.route("/api/schedule", methods=["POST"])
def add_schedule():
    """Add a new scheduled joke."""
    data = request.json
    time_str = data.get("time", "").strip()
    recurring = data.get("recurring", False)

    # Validate time format
    try:
        hour, minute = map(int, time_str.split(":"))
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise ValueError()
    except (ValueError, AttributeError):
        return jsonify({"error": "Invalid time format. Use HH:MM (24-hour)."}), 400

    schedule_id = uuid.uuid4().hex[:8]

    if recurring:
        scheduler.add_job(
            post_joke_to_discord,
            CronTrigger(hour=hour, minute=minute),
            id=schedule_id,
            kwargs={"schedule_id": schedule_id},
        )
    else:
        now = datetime.now()
        run_date = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if run_date <= now:
            run_date += timedelta(days=1)
        scheduler.add_job(
            post_joke_to_discord,
            DateTrigger(run_date=run_date),
            id=schedule_id,
            kwargs={"schedule_id": schedule_id},
        )

    schedule = {
        "id": schedule_id,
        "time": time_str,
        "recurring": recurring,
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }

    schedules = load_schedules()
    schedules.append(schedule)
    save_schedules(schedules)

    # Add next_run for the response
    job = scheduler.get_job(schedule_id)
    if job and job.next_run_time:
        schedule["next_run"] = job.next_run_time.strftime("%Y-%m-%d %H:%M:%S")

    print(f"[+] New {'daily' if recurring else 'one-time'} schedule: {time_str} (id: {schedule_id})")
    return jsonify(schedule), 201


@app.route("/api/cancel/<schedule_id>", methods=["DELETE"])
def cancel_schedule(schedule_id):
    """Cancel and remove a scheduled joke."""
    try:
        scheduler.remove_job(schedule_id)
    except Exception:
        pass  # Job may have already fired

    schedules = load_schedules()
    schedules = [s for s in schedules if s["id"] != schedule_id]
    save_schedules(schedules)

    print(f"[-] Cancelled schedule: {schedule_id}")
    return jsonify({"status": "cancelled", "id": schedule_id})


@app.route("/api/post-now", methods=["POST"])
def post_now():
    """Post a joke immediately."""
    print("[*] /api/post-now called")
    try:
        joke = post_joke_to_discord(raise_on_error=True)
        return jsonify({"status": "posted", "joke": joke})
    except requests.exceptions.HTTPError as e:
        error_detail = f"HTTP {e.response.status_code}: {e.response.text[:200]}"
        print(f"[ERROR] post-now failed: {error_detail}")
        return jsonify({"error": error_detail}), 500
    except Exception as e:
        print(f"[ERROR] post-now failed: {e}")
        return jsonify({"error": str(e)}), 500


@app.route("/api/recent", methods=["GET"])
def get_recent():
    """Return recently posted jokes."""
    return jsonify(recent_posts)


# --- Main --------------------------------------------------------------------

if __name__ == "__main__":
    print("=" * 56)
    print("   Discord Joke Scheduler")
    print("   Dashboard: http://localhost:5000")
    print("=" * 56)

    scheduler.start()
    restore_schedules()

    print("[*] Scheduler running. Open the dashboard to manage jokes.\n")

    try:
        app.run(host="0.0.0.0", port=5000, debug=False, use_reloader=False)
    except KeyboardInterrupt:
        print("\n[*] Shutting down...")
        scheduler.shutdown()
