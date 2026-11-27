"""Dosy - did I take my medicine today?"""
import hashlib
import json
import os
import sqlite3
import threading
import time
import tomllib
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from cryptography.hazmat.primitives import serialization
from flask import Flask, abort, g, jsonify, request
from py_vapid import Vapid01
from py_vapid.utils import b64urlencode
from pywebpush import WebPushException, webpush

TZ = ZoneInfo(os.environ.get("DOSY_TZ", "Europe/Stockholm"))
DB_PATH = os.environ.get("DOSY_DB", "/data/dosy.db")
USERS_PATH = os.environ.get("DOSY_USERS", "/app/users.toml")
# Login is handled by tinyauth in front of the app; this is its logout page.
LOGOUT_URL = os.environ.get("DOSY_LOGOUT_URL", "")
MAX_MEDS = 20
# Push reminders: sent once a day from REMIND_AT until REMIND_UNTIL to anyone not done yet.
REMIND_AT = os.environ.get("DOSY_REMIND_AT", "12:00")
REMIND_UNTIL = "21:00"
VAPID_PATH = os.path.join(os.path.dirname(DB_PATH), "vapid.pem")

app = Flask(__name__, static_folder="static", static_url_path="")

SCHEMA = """
-- Login is handled by tinyauth in front of the app; drop the old PIN login tables.
DROP TABLE IF EXISTS sessions;
DROP TABLE IF EXISTS settings;
CREATE TABLE IF NOT EXISTS meds (
    id INTEGER PRIMARY KEY, user_id TEXT NOT NULL, name TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1, created INTEGER NOT NULL);
-- One row per user, day and medicine. med_id 0 = "my medicine" for users without a list.
CREATE TABLE IF NOT EXISTS doses (
    user_id TEXT NOT NULL, day TEXT NOT NULL, med_id INTEGER NOT NULL,
    med_name TEXT NOT NULL, taken INTEGER NOT NULL, at INTEGER NOT NULL,
    PRIMARY KEY (user_id, day, med_id));
-- Web push: one row per device subscription and person that device wants reminders for.
CREATE TABLE IF NOT EXISTS push_subs (
    endpoint TEXT NOT NULL, user_id TEXT NOT NULL, p256dh TEXT NOT NULL,
    auth TEXT NOT NULL, created INTEGER NOT NULL, origin TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (endpoint, user_id));
CREATE TABLE IF NOT EXISTS reminders_sent (
    user_id TEXT NOT NULL, day TEXT NOT NULL, PRIMARY KEY (user_id, day));
"""


def db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def load_users():
    # Read on every request so edits to users.toml apply without a restart.
    with open(USERS_PATH, "rb") as f:
        return {u["id"]: u for u in tomllib.load(f)["users"]}


def public_user(u):
    return {"id": u["id"], "name": u["name"], "emoji": u.get("emoji", "🙂"),
            "color": u.get("color", "#6c63ff")}


def today():
    return datetime.now(TZ).date()


def get_user(user_id):
    return load_users().get(user_id) or abort(404)


def active_meds(user_id):
    return db().execute(
        "SELECT id, name FROM meds WHERE user_id = ? AND active = 1 ORDER BY id",
        (user_id,)).fetchall()


def day_states(user_id):
    """Map of ISO day -> 'done' | 'partial' for every day with records."""
    rows = db().execute(
        "SELECT day, MIN(taken) AS all_taken, MAX(taken) AS any_taken FROM doses "
        "WHERE user_id = ? GROUP BY day", (user_id,)).fetchall()
    states = {r["day"]: "done" if r["all_taken"] else "partial"
              for r in rows if r["any_taken"]}
    t = today().isoformat()
    states.pop(t, None)
    state = today_state(user_id)["state"]
    if state != "none":
        states[t] = state
    return states


def today_state(user_id):
    rows = {r["med_id"]: r for r in db().execute(
        "SELECT med_id, taken, at FROM doses WHERE user_id = ? AND day = ?",
        (user_id, today().isoformat()))}
    meds = [{"id": m["id"], "name": m["name"],
             "taken": bool(rows.get(m["id"]) and rows[m["id"]]["taken"])}
            for m in active_meds(user_id)]
    taken_rows = [r for r in rows.values() if r["taken"]]
    if meds:
        taken = sum(m["taken"] for m in meds)
        state = "done" if taken == len(meds) else "partial" if taken else "none"
    else:
        state = "done" if taken_rows else "none"
    first = min((r["at"] for r in taken_rows), default=None)
    taken_at = datetime.fromtimestamp(first, TZ).strftime("%H:%M") if first else None
    return {"state": state, "meds": meds, "takenAt": taken_at}


def streaks(states):
    done = {d for d, s in states.items() if s == "done"}
    # Today not done yet doesn't break the streak - it's still alive until midnight.
    day = today() if today().isoformat() in done else today() - timedelta(days=1)
    current = 0
    while day.isoformat() in done:
        current += 1
        day -= timedelta(days=1)
    best = run = 0
    prev = None
    for d in sorted(date.fromisoformat(x) for x in done):
        run = run + 1 if prev and d - prev == timedelta(days=1) else 1
        best = max(best, run)
        prev = d
    return current, best


def history_start():
    t = today()
    return t - timedelta(days=t.weekday() + 28)


def history(states):
    """Calendar from the Monday four weeks back through today."""
    t = today()
    start = history_start()
    first = min(states, default=None)
    out = []
    day = start
    while day <= t:
        iso = day.isoformat()
        state = states.get(iso)
        if not state:
            state = "missed" if first and first <= iso < t.isoformat() else "empty"
        out.append({"date": iso, "day": day.day, "state": state, "today": day == t})
        day += timedelta(days=1)
    return out


def build_index():
    """index.html with a content hash on the CSS/JS links, so a changed file is always refetched.
    Also returns a version for the whole frontend, so open pages can tell they're outdated."""
    html = open(os.path.join(app.static_folder, "index.html"), encoding="utf-8").read()
    digests = []
    for name in ("style.css", "app.js"):
        with open(os.path.join(app.static_folder, name), "rb") as f:
            digest = hashlib.sha256(f.read()).hexdigest()[:10]
        digests.append(digest)
        html = html.replace(f'"{name}"', f'"{name}?v={digest}"')
    version = hashlib.sha256((html + "".join(digests)).encode()).hexdigest()[:10]
    return html.replace("__VERSION__", version), version


# Static files are baked into the image, so once per start is enough.
INDEX_HTML, VERSION = build_index()


@app.get("/")
def index():
    return INDEX_HTML, {"Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-cache"}


@app.after_request
def cache_headers(resp):
    # Hashed URLs never change content, so they can be cached for good.
    if request.args.get("v") and resp.status_code == 200:
        resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    elif request.path in ("/sw.js", "/manifest.webmanifest"):
        resp.headers["Cache-Control"] = "no-cache"
    if request.path.startswith("/api/"):
        resp.headers["X-Dosy-Version"] = VERSION  # app.js reloads when this differs from its own
    return resp


def summary(u):
    states = day_states(u["id"])
    t = today_state(u["id"])
    return {**public_user(u), "state": t["state"], "takenAt": t["takenAt"],
            "taken": sum(m["taken"] for m in t["meds"]), "total": len(t["meds"]),
            "streak": streaks(states)[0]}


@app.get("/api/overview")
def overview():
    return jsonify(date=today().isoformat(), logoutUrl=LOGOUT_URL,
                   users=[summary(u) for u in load_users().values()])


@app.get("/api/u/<user_id>")
def state(user_id):
    u = get_user(user_id)
    states = day_states(u["id"])
    current, best = streaks(states)
    return jsonify(user=public_user(u), date=today().isoformat(), **today_state(u["id"]),
                   streak=current, best=best, history=history(states))


@app.post("/api/u/<user_id>/take")
def take(user_id):
    u = get_user(user_id)
    now = int(time.time())
    meds = active_meds(u["id"]) or [{"id": 0, "name": "My medicine"}]
    db().executemany(
        "INSERT INTO doses VALUES (?, ?, ?, ?, 1, ?) ON CONFLICT DO UPDATE "
        "SET taken = 1, at = CASE WHEN taken = 1 THEN at ELSE excluded.at END",
        [(u["id"], today().isoformat(), m["id"], m["name"], now) for m in meds])
    db().commit()
    return state(user_id)


@app.post("/api/u/<user_id>/undo")
def undo(user_id):
    u = get_user(user_id)
    db().execute("DELETE FROM doses WHERE user_id = ? AND day = ?", (u["id"], today().isoformat()))
    db().commit()
    return state(user_id)


@app.post("/api/u/<user_id>/day/<day>")
def set_past_day(user_id, day):
    """Fill in (or clear) a past day from the calendar, e.g. when the app was down."""
    u = get_user(user_id)
    try:
        d = date.fromisoformat(day)
    except ValueError:
        abort(400)
    if not history_start() <= d < today():
        return jsonify(error="Only past days in the calendar can be changed"), 400
    if (request.get_json(silent=True) or {}).get("taken"):
        noon = int(datetime(d.year, d.month, d.day, 12, tzinfo=TZ).timestamp())
        meds = active_meds(u["id"]) or [{"id": 0, "name": "My medicine"}]
        db().execute("UPDATE doses SET taken = 1 WHERE user_id = ? AND day = ?", (u["id"], day))
        db().executemany(
            "INSERT INTO doses VALUES (?, ?, ?, ?, 1, ?) ON CONFLICT DO UPDATE SET taken = 1",
            [(u["id"], day, m["id"], m["name"], noon) for m in meds])
    else:
        db().execute("DELETE FROM doses WHERE user_id = ? AND day = ?", (u["id"], day))
    db().commit()
    return state(user_id)


@app.post("/api/u/<user_id>/meds/<int:med_id>/toggle")
def toggle(user_id, med_id):
    u = get_user(user_id)
    med = db().execute("SELECT id, name FROM meds WHERE id = ? AND user_id = ? AND active = 1",
                       (med_id, u["id"])).fetchone() or abort(404)
    db().execute(
        "INSERT INTO doses VALUES (?, ?, ?, ?, 1, ?) ON CONFLICT DO UPDATE SET taken = 1 - taken",
        (u["id"], today().isoformat(), med["id"], med["name"], int(time.time())))
    db().commit()
    return state(user_id)


@app.post("/api/u/<user_id>/meds")
def add_med(user_id):
    u = get_user(user_id)
    name = str((request.get_json(silent=True) or {}).get("name", "")).strip()[:60]
    if not name:
        return jsonify(error="Name is required"), 400
    if len(active_meds(u["id"])) >= MAX_MEDS:
        return jsonify(error=f"Max {MAX_MEDS} medicines"), 400
    db().execute("INSERT INTO meds (user_id, name, created) VALUES (?, ?, ?)",
                 (u["id"], name, int(time.time())))
    db().commit()
    return state(user_id)


@app.delete("/api/u/<user_id>/meds/<int:med_id>")
def remove_med(user_id, med_id):
    u = get_user(user_id)
    # Soft delete keeps history intact; drop today's record so the day status stays right.
    db().execute("UPDATE meds SET active = 0 WHERE id = ? AND user_id = ?", (med_id, u["id"]))
    db().execute("DELETE FROM doses WHERE user_id = ? AND day = ? AND med_id = ?",
                 (u["id"], today().isoformat(), med_id))
    db().commit()
    return state(user_id)


# ---------- Push reminders ----------

def load_vapid():
    """VAPID key pair, created on first start and kept next to the database."""
    if not os.path.exists(VAPID_PATH):
        key = Vapid01()
        key.generate_keys()
        key.save_key(VAPID_PATH)
    return Vapid01.from_file(VAPID_PATH)


def send_push(rows, payload):
    """Send payload to the given push_subs rows; drop subscriptions the push service says are gone."""
    sent = 0
    for r in rows:
        try:
            webpush({"endpoint": r["endpoint"], "keys": {"p256dh": r["p256dh"], "auth": r["auth"]}},
                    json.dumps(payload), vapid_private_key=VAPID,
                    # The push "sub" contact is the app's own https address, no email needed.
                    # Fresh dict each time: pywebpush adds exp to it.
                    vapid_claims={"sub": r["origin"] or "https://localhost"},
                    ttl=4 * 3600, timeout=10)
            sent += 1
        except WebPushException as e:
            code = e.response.status_code if e.response is not None else None
            if code in (404, 410):
                db().execute("DELETE FROM push_subs WHERE endpoint = ?", (r["endpoint"],))
                db().commit()
            app.logger.warning("Push to %s failed: %s", r["user_id"], e)
        except Exception as e:  # network errors etc.; try again next time
            app.logger.warning("Push to %s failed: %s", r["user_id"], e)
    return sent


def reminder(u, st):
    body = (f"{st['taken']} of {st['total']} taken – don't forget the rest."
            if st["state"] == "partial" else "Not taken yet today. Tap to tick them off.")
    return {"title": f"💊 Pill time, {u['name']}!", "body": body,
            "tag": f"remind-{u['id']}", "url": f"/#/{u['id']}"}


def send_due_reminders():
    now = datetime.now(TZ)
    if not REMIND_AT <= now.strftime("%H:%M") < REMIND_UNTIL:
        return
    day = now.date().isoformat()
    users = load_users()
    for (user_id,) in db().execute("SELECT DISTINCT user_id FROM push_subs").fetchall():
        u = users.get(user_id)
        if not u or db().execute("SELECT 1 FROM reminders_sent WHERE user_id = ? AND day = ?",
                                 (user_id, day)).fetchone():
            continue
        st = today_state(user_id)
        if st["state"] != "done":
            st = {**st, "taken": sum(m["taken"] for m in st["meds"]), "total": len(st["meds"])}
            rows = db().execute("SELECT * FROM push_subs WHERE user_id = ?", (user_id,)).fetchall()
            sent = send_push(rows, reminder(u, st))
            app.logger.info("Reminded %s on %d of %d device(s)", user_id, sent, len(rows))
            if not sent:
                continue  # push service unreachable: try again next minute
        # Mark the day even when done, so someone who undoes later isn't nagged.
        db().execute("INSERT OR IGNORE INTO reminders_sent VALUES (?, ?)", (user_id, day))
        db().commit()


def reminder_loop():
    while True:
        try:
            with app.app_context():
                send_due_reminders()
        except Exception:
            app.logger.exception("Reminder check failed")
        time.sleep(60)


@app.get("/api/push/key")
def push_key():
    raw = VAPID.public_key.public_bytes(serialization.Encoding.X962,
                                        serialization.PublicFormat.UncompressedPoint)
    return jsonify(key=b64urlencode(raw), remindAt=REMIND_AT)


def endpoint_users(endpoint):
    return [r["user_id"] for r in db().execute(
        "SELECT user_id FROM push_subs WHERE endpoint = ? ORDER BY rowid", (endpoint,))]


@app.post("/api/push/status")
def push_status():
    body = request.get_json(silent=True) or {}
    return jsonify(users=endpoint_users(str(body.get("endpoint", ""))))


@app.post("/api/push/subscribe")
def push_subscribe():
    body = request.get_json(silent=True) or {}
    sub = body.get("subscription") or {}
    endpoint, keys = str(sub.get("endpoint", "")), sub.get("keys") or {}
    users = load_users()
    chosen = [users[i] for i in body.get("users", []) if i in users]
    if not endpoint.startswith("https://") or not keys.get("p256dh") or not keys.get("auth"):
        return jsonify(error="Invalid push subscription"), 400
    if not chosen:
        return jsonify(error="Pick at least one person"), 400
    now = int(time.time())
    origin = "https://" + request.headers.get("X-Forwarded-Host", request.host).split(",")[0].strip()
    db().execute("DELETE FROM push_subs WHERE endpoint = ?", (endpoint,))
    db().executemany("INSERT INTO push_subs VALUES (?, ?, ?, ?, ?, ?)",
                     [(endpoint, u["id"], keys["p256dh"], keys["auth"], now, origin)
                      for u in chosen])
    db().commit()
    # Confirmation push, so it's obvious right away that notifications work on this phone.
    names = " & ".join(u["name"] for u in chosen)
    rows = db().execute("SELECT * FROM push_subs WHERE endpoint = ? LIMIT 1", (endpoint,)).fetchall()
    if not send_push(rows, {"title": "🔔 Reminders are on",
                            "body": f"You'll get a nudge at {REMIND_AT} if {names} "
                                    f"{'haven' if len(chosen) > 1 else 'hasn'}'t taken their pills.",
                            "tag": "welcome", "url": "/"}):
        db().execute("DELETE FROM push_subs WHERE endpoint = ?", (endpoint,))
        db().commit()
        return jsonify(error="Couldn't send a test notification. Try again."), 502
    return jsonify(users=endpoint_users(endpoint))


@app.post("/api/push/unsubscribe")
def push_unsubscribe():
    body = request.get_json(silent=True) or {}
    db().execute("DELETE FROM push_subs WHERE endpoint = ?", (str(body.get("endpoint", "")),))
    db().commit()
    return jsonify(users=[])


with sqlite3.connect(DB_PATH) as _conn:
    _conn.executescript(SCHEMA)
    if "origin" not in [c[1] for c in _conn.execute("PRAGMA table_info(push_subs)")]:
        _conn.execute("ALTER TABLE push_subs ADD COLUMN origin TEXT NOT NULL DEFAULT ''")
VAPID = load_vapid()
threading.Thread(target=reminder_loop, daemon=True).start()
