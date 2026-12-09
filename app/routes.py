from __future__ import annotations

import csv
import io
import json
import re
import sqlite3
from collections import Counter

import segno
import hmac
from urllib.parse import urlsplit
import os
import pathlib

from flask import (
    Blueprint,
    Response,
    abort,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)

from . import integration
from .db import get_db, new_event_code, new_token, now_iso
from .fixtures import (
    CONFIDENCE,
    DEFAULT_DIVISIONS,
    LEVEL_MAX,
    LEVEL_MIN,
    OPEN_DIVISION,
    SELF_LEVELS,
    Player,
    allocate_courts,
    assign_division,
    generate_americano,
    matches_per_player,
    rounds_from_dict,
    rounds_to_dict,
    standings,
)

bp = Blueprint("main", __name__)

DEFAULT_VENUE = "Encourt, Radlett"

# Everything under these paths is for staff (or the tournament software).
STAFF_PREFIXES = ("/events", "/host/", "/api/")


@bp.before_app_request
def _canonical_host():
    """With PUBLIC_BASE_URL set, every other hostname (the *.up.railway.app one, say) bounces
    to it, so QR codes, print sheets and shared links always carry the real domain."""
    base = current_app.config["PUBLIC_BASE_URL"].rstrip("/")
    if not base or current_app.testing or request.method != "GET":
        return None
    canon = urlsplit(base)
    if canon.netloc and request.host != canon.netloc and not request.host.startswith(("localhost", "127.")):
        return redirect(f"{base}{request.full_path.rstrip('?')}", code=301)
    return None


@bp.before_app_request
def _staff_gate():
    """One shared password for the staff side. Player pages stay open."""
    pw = current_app.config["STAFF_PASSWORD"]
    if not pw or session.get("staff") or request.endpoint in ("main.login", "static"):
        return None
    if not request.path.startswith(STAFF_PREFIXES):
        return None
    if request.path.startswith("/api/"):
        # the tournament software may call the API with the password as a bearer token
        auth = request.headers.get("Authorization", "")
        if auth.startswith("Bearer ") and hmac.compare_digest(auth[7:], pw):
            return None
        return jsonify({"error": "staff password required"}), 401
    return redirect(url_for("main.login", next=request.full_path.rstrip("?")))


@bp.route("/staff", methods=["GET", "POST"])
def login():
    error = ""
    if request.method == "POST":
        pw = current_app.config["STAFF_PASSWORD"]
        if pw and hmac.compare_digest(request.form.get("password", ""), pw):
            session.permanent = True
            session["staff"] = True
            nxt = request.form.get("next") or url_for("main.events")
            return redirect(nxt if nxt.startswith("/") else url_for("main.events"))
        error = "That's not the staff password."
    if not current_app.config["STAFF_PASSWORD"] or session.get("staff"):
        return redirect(url_for("main.events"))
    return render_template("login.html", error=error, next=request.args.get("next", "")), (401 if error else 200)


@bp.post("/staff/logout")
def logout():
    session.clear()
    return redirect(url_for("main.home"))


# ---------------------------------------------------------------- helpers

def _event_or_404(code: str) -> sqlite3.Row:
    row = get_db().execute("SELECT * FROM events WHERE code=?", (code.upper(),)).fetchone()
    if row is None:
        abort(404)
    return row


def _players(event_id: int, active_only: bool = False) -> list[sqlite3.Row]:
    sql = "SELECT * FROM players WHERE event_id=?"
    if active_only:
        sql += " AND status='in'"
    return get_db().execute(sql + " ORDER BY created_at, id", (event_id,)).fetchall()


def _courts(event: sqlite3.Row) -> list[str]:
    return [c.strip() for c in event["court_list"].split(",") if c.strip()]


def _divisions(event: sqlite3.Row) -> list[dict]:
    return json.loads(event["divisions"]) if event["divisions"] else []


def _division_of(player: sqlite3.Row, divisions: list[dict]) -> str:
    return player["division"] or assign_division(player["level"], divisions)


def _scores(event_id: int) -> dict[tuple[str, int, str], tuple[int, int]]:
    rows = get_db().execute("SELECT division, round, court, home, away FROM scores WHERE event_id=?", (event_id,)).fetchall()
    return {(r["division"], r["round"], r["court"]): (r["home"], r["away"]) for r in rows}


def _media_dir(code: str) -> pathlib.Path:
    """Uploaded photos live beside the database, so they sit on the same volume."""
    d = pathlib.Path(current_app.config["DATABASE"]).parent / "media" / code
    d.mkdir(parents=True, exist_ok=True)
    return d


def _photos(event_id: int) -> list[sqlite3.Row]:
    return get_db().execute(
        "SELECT * FROM photos WHERE event_id=? ORDER BY is_cover DESC, id DESC", (event_id,)
    ).fetchall()


def _latest_fixtures(event_id: int) -> dict | None:
    row = get_db().execute(
        "SELECT payload FROM fixtures WHERE event_id=? ORDER BY id DESC LIMIT 1", (event_id,)
    ).fetchone()
    return json.loads(row["payload"]) if row else None


def _public_url(endpoint: str, code: str) -> str:
    base = current_app.config["PUBLIC_BASE_URL"].rstrip("/")
    path = url_for(endpoint, code=code)
    return f"{base}{path}" if base else url_for(endpoint, code=code, _external=True)


def _join_url(code: str) -> str:
    return _public_url("main.join", code)


def _venue(form) -> str:
    """The club's own address unless 'another venue' is ticked and typed."""
    if form.get("other_venue"):
        return (form.get("venue") or "").strip()[:80] or DEFAULT_VENUE
    return DEFAULT_VENUE


def _clamp_int(raw: str | None, lo: int, hi: int, default: int) -> int:
    try:
        return max(lo, min(hi, int(raw or default)))
    except ValueError:
        return default


def _parse_courts(raw: str | None, default: str = "1,2,3,4") -> str:
    names = [c.strip()[:12] for c in re.split(r"[,\s]+", raw or "") if c.strip()]
    seen: list[str] = []
    for n in names:
        if n not in seen:
            seen.append(n)
    return ",".join(seen[:24]) or default


_DIV_LINE = re.compile(r"^\s*(.+?)\s+(\d+(?:\.\d+)?)\s*(?:-|–|to)\s*(\d+(?:\.\d+)?)\s*$")


def _parse_divisions(raw: str | None) -> str:
    """One per line: 'Beginner 0-2.5'. Empty → no divisions (one open draw)."""
    out: list[dict] = []
    for line in (raw or "").splitlines():
        m = _DIV_LINE.match(line)
        if not m:
            continue
        name, lo, hi = m.group(1)[:30], float(m.group(2)), float(m.group(3))
        if lo < hi and LEVEL_MIN <= lo and hi <= LEVEL_MAX:
            out.append({"name": name, "min": lo, "max": hi})
    out.sort(key=lambda d: d["min"])
    return json.dumps(out) if out else ""


def _divisions_text(divisions: list[dict]) -> str:
    return "\n".join(f"{d['name']} {d['min']:g}-{d['max']:g}" for d in divisions)


def _player_json(r: sqlite3.Row, divisions: list[dict]) -> dict:
    return {
        "id": r["id"], "name": r["name"], "level": r["level"],
        "division": _division_of(r, divisions) if divisions else "",
        "division_fixed": bool(r["division"]),
        "source": r["source"], "confidence": r["confidence"],
        "membership": r["membership"], "status": r["status"], "phone": r["phone"],
        "registered_at": r["created_at"], "sync_state": r["sync_state"], "sync_note": r["sync_note"],
    }


# ------------------------------------------------------------- organiser

def _events_with_counts(only_open: bool = False) -> list[sqlite3.Row]:
    where = "WHERE e.status = 'open'" if only_open else ""
    return get_db().execute(
        f"""SELECT e.*, COUNT(p.id) AS player_count
            FROM events e LEFT JOIN players p ON p.event_id = e.id AND p.status = 'in'
            {where} GROUP BY e.id ORDER BY e.id DESC"""
    ).fetchall()


@bp.get("/")
def home():
    """The public handbill: tonight's events and the club."""
    return render_template("index.html", events=_events_with_counts(only_open=True))


@bp.get("/events")
def events():
    """Staff: every event."""
    return render_template("events.html", events=_events_with_counts())


@bp.get("/events/new")
def new_event():
    return render_template("new_event.html", default_divisions=_divisions_text(DEFAULT_DIVISIONS), default_venue=DEFAULT_VENUE)


@bp.post("/events")
def create_event():
    name = (request.form.get("name") or "").strip()
    if not name:
        flash("Give the tournament a name.", "error")
        return redirect(url_for("main.new_event"))
    db = get_db()
    code = new_event_code()
    while db.execute("SELECT 1 FROM events WHERE code=?", (code,)).fetchone():
        code = new_event_code()
    court_list = _parse_courts(request.form.get("courts"))
    db.execute(
        """INSERT INTO events (code, name, venue, starts_at, courts, court_list, rounds, divisions,
                               min_matches, ask_member, webhook_url, created_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            code,
            name,
            _venue(request.form),
            (request.form.get("starts_at") or "").strip(),
            len(court_list.split(",")),
            court_list,
            _clamp_int(request.form.get("rounds"), 1, 20, 5),
            _parse_divisions(request.form.get("divisions")) if request.form.get("use_divisions") else "",
            _clamp_int(request.form.get("min_matches"), 0, 20, 0),
            1 if request.form.get("ask_member") else 0,
            (request.form.get("webhook_url") or "").strip(),
            now_iso(),
        ),
    )
    db.execute("UPDATE events SET round_minutes=? WHERE code=?", (_clamp_int(request.form.get("round_minutes"), 1, 90, 12), code))
    db.commit()
    return redirect(url_for("main.host", code=code))


def _host_ctx(event: sqlite3.Row, tab: str) -> dict:
    """Everything the organiser pages share: the event header, tabs and counts."""
    players = _players(event["id"])
    divisions = _divisions(event)
    active = [p for p in players if p["status"] == "in"]
    return {
        "event": event,
        "tab": tab,
        "players": players,
        "active_count": len(active),
        "courts": _courts(event),
        "divisions": divisions,
        "divisions_text": _divisions_text(divisions) or _divisions_text(DEFAULT_DIVISIONS),
        "division_names": [d["name"] for d in divisions],
        "auto_div": {p["id"]: _division_of(p, divisions) for p in players},
        "counts": Counter(_division_of(p, divisions) for p in active),
        "join_url": _join_url(event["code"]),
        "draw_url": _public_url("main.public_draw", event["code"]),
        "tv_url": _public_url("main.tv", event["code"]),
        "fixtures": _latest_fixtures(event["id"]),
        "default_venue": DEFAULT_VENUE,
        "photos": _photos(event["id"]),
    }


@bp.get("/host/<code>")
def host(code: str):
    return render_template("host.html", **_host_ctx(_event_or_404(code), "players"))


@bp.get("/host/<code>/signin")
def host_signin(code: str):
    return render_template("host_signin.html", **_host_ctx(_event_or_404(code), "signin"))


@bp.get("/host/<code>/settings")
def host_settings(code: str):
    return render_template("host_settings.html", **_host_ctx(_event_or_404(code), "settings"))


@bp.post("/host/<code>/settings")
def settings(code: str):
    event = _event_or_404(code)
    court_list = _parse_courts(request.form.get("courts"), event["court_list"])
    db = get_db()
    db.execute(
        """UPDATE events SET courts=?, court_list=?, rounds=?, divisions=?, min_matches=?, ask_member=?,
                             webhook_url=?, venue=?, starts_at=?, round_minutes=? WHERE id=?""",
        (
            len(court_list.split(",")),
            court_list,
            _clamp_int(request.form.get("rounds"), 1, 20, event["rounds"]),
            _parse_divisions(request.form.get("divisions")) if request.form.get("use_divisions") else "",
            _clamp_int(request.form.get("min_matches"), 0, 20, 0),
            1 if request.form.get("ask_member") else 0,
            (request.form.get("webhook_url") or "").strip(),
            _venue(request.form),
            (request.form.get("starts_at") or "").strip(),
            _clamp_int(request.form.get("round_minutes"), 1, 90, event["round_minutes"]),
            event["id"],
        ),
    )
    db.commit()
    flash("Settings saved.", "ok")
    return redirect(url_for("main.host_settings", code=code))


@bp.post("/host/<code>/delete")
def delete_event(code: str):
    """Removes the event with its players and draws (cascade). Guarded by a
    typed confirmation so a stray click can't wipe a live tournament."""
    event = _event_or_404(code)
    if (request.form.get("confirm") or "").strip().upper() != event["code"]:
        flash(f"Type the event code {event['code']} to confirm deleting it.", "error")
        return redirect(url_for("main.host_settings", code=code))
    db = get_db()
    db.execute("DELETE FROM events WHERE id=?", (event["id"],))
    db.commit()
    flash(f"Deleted {event['name']}.", "ok")
    return redirect(url_for("main.events"))


@bp.post("/host/<code>/status")
def set_status(code: str):
    event = _event_or_404(code)
    status = "closed" if request.form.get("status") == "closed" else "open"
    db = get_db()
    db.execute("UPDATE events SET status=? WHERE id=?", (status, event["id"]))
    db.commit()
    return redirect(url_for("main.host", code=code))


@bp.post("/host/<code>/played")
def set_played(code: str):
    """Advance (or wind back) the number of rounds played. Redraws keep played rounds.
    The clock stops; pass start=1 to start the next round's clock straight away."""
    event = _event_or_404(code)
    delta = -1 if request.form.get("delta") == "-1" else 1
    played = max(0, min(event["rounds"], event["played"] + delta))
    started = now_iso() if request.form.get("start") and played < event["rounds"] else ""
    db = get_db()
    db.execute("UPDATE events SET played=?, round_started_at=? WHERE id=?", (played, started, event["id"]))
    db.commit()
    return redirect(url_for("main.fixtures", code=code))


@bp.post("/host/<code>/reset")
def reset_event(code: str):
    """Back to the start of the night: scores wiped, clock stopped, round 1 up.
    Players and the draw are kept; pass redraw=1 to throw the draw away too."""
    event = _event_or_404(code)
    db = get_db()
    db.execute("DELETE FROM scores WHERE event_id=?", (event["id"],))
    db.execute("UPDATE events SET played=0, round_started_at='' WHERE id=?", (event["id"],))
    if request.form.get("redraw"):
        db.execute("DELETE FROM fixtures WHERE event_id=?", (event["id"],))
        db.execute("UPDATE events SET status='open' WHERE id=?", (event["id"],))
    db.commit()
    flash("Event restarted. Scores cleared, clock stopped." + (" Entries are open again." if request.form.get("redraw") else ""), "ok")
    return redirect(url_for("main.host", code=code) if request.form.get("redraw") else url_for("main.fixtures", code=code))


@bp.post("/host/<code>/round/start")
def start_round(code: str):
    """Start (or restart) the clock for the current round."""
    event = _event_or_404(code)
    db = get_db()
    db.execute("UPDATE events SET round_started_at=? WHERE id=?", ("" if request.form.get("stop") else now_iso(), event["id"]))
    db.commit()
    return redirect(url_for("main.fixtures", code=code))


@bp.post("/host/<code>/score")
def save_score(code: str):
    """Points for one court in one round. Americano: a pair's points go to both players."""
    event = _event_or_404(code)
    f = request.form
    try:
        rnd = int(f.get("round", "")); home = int(f.get("home", "")); away = int(f.get("away", ""))
        if not (0 <= home <= 999 and 0 <= away <= 999):
            raise ValueError
    except ValueError:
        flash("Scores are whole numbers of points.", "error")
        return redirect(url_for("main.fixtures", code=code))
    division, court = (f.get("division") or "").strip()[:30], (f.get("court") or "").strip()[:12]
    db = get_db()
    db.execute(
        """INSERT INTO scores (event_id, division, round, court, home, away, updated_at) VALUES (?,?,?,?,?,?,?)
           ON CONFLICT(event_id, division, round, court) DO UPDATE SET home=excluded.home, away=excluded.away, updated_at=excluded.updated_at""",
        (event["id"], division, rnd, court, home, away, now_iso()),
    )
    db.commit()
    if request.headers.get("Accept", "").startswith("application/json"):
        return jsonify({"ok": True})
    return redirect(url_for("main.fixtures", code=code, _anchor=f"r{rnd}"))


@bp.post("/host/<code>/players/add")
def add_player(code: str):
    """Staff add someone by hand: a walk-up, a phone booking, a player whose phone died."""
    event = _event_or_404(code)
    f = request.form
    name = (f.get("name") or "").strip()[:60]
    if len(name) < 2:
        flash("Give the player a name.", "error")
        return redirect(url_for("main.host", code=code))
    try:
        level = round(float((f.get("level") or "").replace(",", ".")), 2)
        if not LEVEL_MIN <= level <= LEVEL_MAX:
            raise ValueError
    except ValueError:
        flash("Level is a number from 0 to 7 (their Playtomic level).", "error")
        return redirect(url_for("main.host", code=code))
    division = (f.get("division") or "").strip()
    if division not in {d["name"] for d in _divisions(event)}:
        division = ""
    membership = (f.get("membership") or "").strip().lower()
    db = get_db()
    db.execute(
        """INSERT INTO players (event_id, token, name, level, confidence, source, division, membership,
                                phone, sync_state, created_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (
            event["id"], new_token(), name, level, "certain", "staff", division,
            membership if membership in ("member", "guest") else "",
            (f.get("phone") or "").strip()[:30], "local", now_iso(),
        ),
    )
    db.commit()
    if event["webhook_url"]:
        player = db.execute("SELECT * FROM players WHERE event_id=? ORDER BY id DESC LIMIT 1", (event["id"],)).fetchone()
        _push_player(event, player)
    flash(f"Added {name}.", "ok")
    return redirect(url_for("main.host", code=code))


@bp.get("/host/<code>/photos")
def host_photos(code: str):
    return render_template("host_photos.html", **_host_ctx(_event_or_404(code), "photos"))


@bp.post("/host/<code>/photos")
def upload_photos(code: str):
    """Photos go on the volume next to the database, resized to a sensible web size."""
    from PIL import Image, ImageOps

    event = _event_or_404(code)
    files = [f for f in request.files.getlist("photos") if f and f.filename]
    if not files:
        flash("Choose one or more photos first.", "error")
        return redirect(url_for("main.host_photos", code=code))
    folder = _media_dir(event["code"])
    db = get_db()
    saved = skipped = 0
    for f in files[:20]:
        try:
            im = Image.open(f.stream)
            im = ImageOps.exif_transpose(im).convert("RGB")
            im.thumbnail((1800, 1800))
        except Exception:  # noqa: BLE001 - not an image, or a broken one
            skipped += 1
            continue
        name = f"{new_token()}.jpg"
        im.save(folder / name, "JPEG", quality=84, optimize=True)
        db.execute(
            "INSERT INTO photos (event_id, filename, caption, is_cover, created_at) VALUES (?,?,?,?,?)",
            (event["id"], name, (request.form.get("caption") or "").strip()[:80], 0, now_iso()),
        )
        saved += 1
    # the first photo an event gets becomes its cover
    if saved and not db.execute("SELECT 1 FROM photos WHERE event_id=? AND is_cover=1", (event["id"],)).fetchone():
        db.execute("UPDATE photos SET is_cover=1 WHERE id=(SELECT MIN(id) FROM photos WHERE event_id=?)", (event["id"],))
    db.commit()
    flash(f"Added {saved} photo{'' if saved == 1 else 's'}" + (f", skipped {skipped} that weren't images." if skipped else "."), "ok" if saved else "error")
    return redirect(url_for("main.host_photos", code=code))


@bp.post("/host/<code>/photos/<int:pid>/caption")
def caption_photo(code: str, pid: int):
    event = _event_or_404(code)
    db = get_db()
    db.execute("UPDATE photos SET caption=? WHERE id=? AND event_id=?", ((request.form.get("caption") or "").strip()[:80], pid, event["id"]))
    db.commit()
    return redirect(url_for("main.host_photos", code=code))


@bp.post("/host/<code>/photos/<int:pid>/cover")
def cover_photo(code: str, pid: int):
    event = _event_or_404(code)
    db = get_db()
    db.execute("UPDATE photos SET is_cover=0 WHERE event_id=?", (event["id"],))
    db.execute("UPDATE photos SET is_cover=1 WHERE id=? AND event_id=?", (pid, event["id"]))
    db.commit()
    return redirect(url_for("main.host_photos", code=code))


@bp.post("/host/<code>/photos/<int:pid>/delete")
def delete_photo(code: str, pid: int):
    event = _event_or_404(code)
    db = get_db()
    row = db.execute("SELECT filename, is_cover FROM photos WHERE id=? AND event_id=?", (pid, event["id"])).fetchone()
    if row:
        db.execute("DELETE FROM photos WHERE id=?", (pid,))
        if row["is_cover"]:
            db.execute("UPDATE photos SET is_cover=1 WHERE id=(SELECT MIN(id) FROM photos WHERE event_id=?)", (event["id"],))
        db.commit()
        try:
            (_media_dir(event["code"]) / row["filename"]).unlink()
        except OSError:
            pass
    return redirect(url_for("main.host_photos", code=code))


@bp.get("/media/<code>/<path:filename>")
def media(code: str, filename: str):
    if "/" in filename or not filename.endswith(".jpg"):
        abort(404)
    resp = send_from_directory(_media_dir(code.upper()), filename, max_age=60 * 60 * 24 * 30)
    resp.headers["Cache-Control"] = "public, max-age=2592000"
    return resp


@bp.post("/host/<code>/players/<int:pid>/remove")
def remove_player(code: str, pid: int):
    event = _event_or_404(code)
    db = get_db()
    db.execute("DELETE FROM players WHERE id=? AND event_id=?", (pid, event["id"]))
    db.commit()
    return redirect(url_for("main.host", code=code))


@bp.post("/host/<code>/players/<int:pid>/absent")
def toggle_absent(code: str, pid: int):
    """No-show or withdrawal: keep the record, drop them from rounds not yet played."""
    event = _event_or_404(code)
    db = get_db()
    db.execute(
        "UPDATE players SET status = CASE status WHEN 'in' THEN 'absent' ELSE 'in' END WHERE id=? AND event_id=?",
        (pid, event["id"]),
    )
    db.commit()
    return redirect(url_for("main.host", code=code))


@bp.post("/host/<code>/players/<int:pid>/division")
def set_division(code: str, pid: int):
    event = _event_or_404(code)
    name = (request.form.get("division") or "").strip()
    if name and name not in {d["name"] for d in _divisions(event)}:
        name = ""
    db = get_db()
    db.execute("UPDATE players SET division=? WHERE id=? AND event_id=?", (name, pid, event["id"]))
    db.commit()
    return redirect(url_for("main.host", code=code))


@bp.post("/host/<code>/players/<int:pid>/retry")
def retry_sync(code: str, pid: int):
    event = _event_or_404(code)
    player = get_db().execute(
        "SELECT * FROM players WHERE id=? AND event_id=?", (pid, event["id"])
    ).fetchone()
    if player and event["webhook_url"]:
        _push_player(event, player)
    return redirect(url_for("main.host", code=code))


@bp.post("/host/<code>/import")
def import_players(code: str):
    """CSV with a header row. Columns (any order, case-insensitive):
    name, level, phone, division, membership. Level on the 0–7 scale."""
    event = _event_or_404(code)
    f = request.files.get("file")
    if not f or not f.filename:
        flash("Choose a CSV file first.", "error")
        return redirect(url_for("main.host", code=code))
    text = f.read().decode("utf-8-sig", errors="replace")
    reader = csv.DictReader(io.StringIO(text))
    cols = {(c or "").strip().lower(): c for c in (reader.fieldnames or [])}
    if "name" not in cols or "level" not in cols:
        flash("The CSV needs at least 'name' and 'level' columns.", "error")
        return redirect(url_for("main.host", code=code))

    def cell(row: dict, key: str) -> str:
        return (row.get(cols[key]) or "").strip() if key in cols else ""

    division_names = {d["name"].lower(): d["name"] for d in _divisions(event)}
    db = get_db()
    added = skipped = 0
    for row in reader:
        name = cell(row, "name")[:60]
        try:
            level = round(float(cell(row, "level").replace(",", ".")), 2)
            if not LEVEL_MIN <= level <= LEVEL_MAX or len(name) < 2:
                raise ValueError
        except ValueError:
            skipped += 1
            continue
        membership = cell(row, "membership").lower()
        db.execute(
            """INSERT INTO players (event_id, token, name, level, confidence, source, division, membership,
                                    phone, sync_state, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (
                event["id"], new_token(), name, level, "certain", "import",
                division_names.get(cell(row, "division").lower(), ""),
                membership if membership in ("member", "guest") else "",
                cell(row, "phone")[:30], "local", now_iso(),
            ),
        )
        added += 1
    db.commit()
    note = f"Imported {added} player{'' if added == 1 else 's'}" + (f", skipped {skipped}." if skipped else ".")
    flash(note, "ok" if added else "error")
    return redirect(url_for("main.host", code=code))


# ---------------------------------------------------------------- draw

def _build_draw(event: sqlite3.Row) -> dict:
    """Draw every division on its share of the courts. Rounds already played
    (event.played) are copied from the previous draw and extended, so a
    withdrawal mid-event only changes what hasn't happened yet."""
    divisions = _divisions(event)
    courts = _courts(event)
    if not courts:
        raise ValueError("add at least one court in settings")
    rows = _players(event["id"], active_only=True)
    by_div: dict[str, list[Player]] = {}
    for r in rows:
        by_div.setdefault(_division_of(r, divisions), []).append(
            Player(r["id"], r["name"], r["level"], r["confidence"])
        )
    order = [d["name"] for d in divisions] if divisions else [OPEN_DIVISION]
    for name in by_div:
        if name not in order:
            order.append(name)
    counts = {name: len(by_div.get(name, [])) for name in order}
    if sum(counts.values()) < 4:
        raise ValueError("need at least four players")
    allocation = allocate_courts(counts, courts)

    previous = _latest_fixtures(event["id"]) or {}
    prev_rounds = {d["name"]: d["rounds"] for d in previous.get("divisions", [])}
    played = min(event["played"], event["rounds"])

    out: list[dict] = []
    for name in order:
        players = by_div.get(name, [])
        div_courts = allocation.get(name, [])
        entry = {"name": name, "courts": div_courts, "players": len(players), "rounds": [], "unplaced": []}
        if not div_courts:
            entry["unplaced"] = [p.name for p in players]
            out.append(entry)
            continue
        prior_dicts = prev_rounds.get(name, [])[:played]
        new_rounds = generate_americano(players, div_courts, event["rounds"], prior=rounds_from_dict(prior_dicts))
        entry["rounds"] = prior_dicts + rounds_to_dict(new_rounds)
        out.append(entry)
    return {"format": "americano", "played": played, "generated_at": now_iso(), "divisions": out}


@bp.post("/host/<code>/fixtures")
def make_fixtures(code: str):
    event = _event_or_404(code)
    try:
        payload = _build_draw(event)
    except ValueError as e:
        flash(str(e).capitalize() + ".", "error")
        return redirect(url_for("main.host", code=code))
    db = get_db()
    db.execute(
        "INSERT INTO fixtures (event_id, payload, created_at) VALUES (?,?,?)",
        (event["id"], json.dumps(payload), now_iso()),
    )
    db.execute("UPDATE events SET status='closed', round_started_at='' WHERE id=?", (event["id"],))  # a redraw never leaves a clock running
    db.commit()
    if event["webhook_url"]:
        integration.deliver_async(
            current_app.config["DATABASE"], -1, event["webhook_url"],
            integration.fixtures_payload(event, payload), current_app.config["WEBHOOK_SECRET"],
        )
    return redirect(url_for("main.fixtures", code=code))


def _draw_context(event: sqlite3.Row, data: dict) -> dict:
    """Per-player match counts and the minimum-match check for a draw."""
    names: dict[int, str] = {}
    counts: Counter = Counter()
    for d in data["divisions"]:
        counts.update(matches_per_player(d["rounds"]))
        for rd in d["rounds"]:
            for m in rd["matches"]:
                for p in m["home"] + m["away"]:
                    names[p["id"]] = p["name"]
            for p in rd["resting"]:
                names[p["id"]] = p["name"]
    short = sorted(
        ((names[pid], counts[pid]) for pid in names if event["min_matches"] and counts[pid] < event["min_matches"]),
        key=lambda x: (x[1], x[0]),
    )
    scores = _scores(event["id"])
    by_div: dict = {}
    for (dv, rnd, court), (h, a) in scores.items():
        by_div.setdefault(dv, {}).setdefault(rnd, {})[court] = {"home": h, "away": a}
    current = min(event["played"] + 1, event["rounds"])
    return {
        "match_counts": counts, "short": short, "current_round": current,
        "finished": event["played"] >= event["rounds"],
        "scores": by_div, "standings": standings(data["divisions"], scores),
        "clock": {"started_at": event["round_started_at"], "minutes": event["round_minutes"]},
    }


@bp.get("/host/<code>/fixtures")
def fixtures(code: str):
    event = _event_or_404(code)
    data = _latest_fixtures(event["id"])
    if data is None:
        return redirect(url_for("main.host", code=code))
    return render_template("fixtures.html", data=data, public=False, **_host_ctx(event, "draw"), **_draw_context(event, data))


@bp.get("/d/<code>")
def public_draw(code: str):
    """Read-only draw for players' phones; share the link on WhatsApp."""
    event = _event_or_404(code)
    data = _latest_fixtures(event["id"])
    if data is None:
        return render_template("draw_pending.html", event=event, photos=_photos(event["id"]))
    return render_template("fixtures.html", event=event, data=data, public=True, photos=_photos(event["id"]), **_draw_context(event, data))


@bp.get("/tv/<code>")
def tv(code: str):
    """Full-screen current round for the venue screens. Refreshes itself."""
    event = _event_or_404(code)
    data = _latest_fixtures(event["id"])
    ctx = _draw_context(event, data) if data else {"current_round": 1, "match_counts": Counter(), "short": [], "finished": False, "scores": {}, "standings": [], "clock": {"started_at": "", "minutes": event["round_minutes"]}}
    return render_template("tv.html", event=event, data=data, photos=_photos(event["id"]), **ctx)


@bp.get("/qr/<code>.svg")
def qr(code: str):
    event = _event_or_404(code)
    buf = io.BytesIO()
    segno.make(_join_url(event["code"]), error="m").save(
        buf, kind="svg", scale=8, border=0, dark="#3e140a", light=None, xmldecl=False, svgns=True
    )
    return Response(buf.getvalue(), mimetype="image/svg+xml")


@bp.get("/host/<code>/print")
def print_sheet(code: str):
    event = _event_or_404(code)
    return render_template("print.html", event=event, join_url=_join_url(event["code"]), photos=_photos(event["id"]), host=_join_url(event["code"]).split("//")[-1].split("/")[0])


# ---------------------------------------------------------------- player

@bp.route("/join", methods=["GET", "POST"])
def join_code():
    """Fallback for phones whose camera won't scan: type the 5-letter code."""
    error = ""
    if request.method == "POST":
        code = (request.form.get("code") or "").strip().upper().replace(" ", "")
        if get_db().execute("SELECT 1 FROM events WHERE code=?", (code,)).fetchone():
            return redirect(url_for("main.join", code=code))
        error = "No event with that code. Check the sheet at the desk."
    return render_template("join_code.html", error=error), (400 if error else 200)


@bp.route("/join/<code>", methods=["GET", "POST"])
def join(code: str):
    event = _event_or_404(code)
    if event["status"] != "open":
        return render_template("closed.html", event=event, photos=_photos(event["id"])), 410

    errors: dict[str, str] = {}
    form = {
        "name": "", "source": "", "playtomic_level": "",
        "self_level": "", "confidence": "", "membership": "", "phone": "",
    }
    if request.method == "POST":
        form = {k: (request.form.get(k) or "").strip() for k in form}
        level: float | None = None
        confidence = ""

        if len(form["name"]) < 2:
            errors["name"] = "We need a name for the fixture sheet."

        if form["source"] == "playtomic":
            try:
                level = round(float(form["playtomic_level"].replace(",", ".")), 2)
                if not LEVEL_MIN <= level <= LEVEL_MAX:
                    raise ValueError
            except ValueError:
                errors["playtomic_level"] = "Enter the number from your Playtomic profile, between 0 and 7."
            confidence = "certain"  # the app's rating is taken as-is
        elif form["source"] == "self":
            try:
                level = SELF_LEVELS[int(form["self_level"])][0]
            except (ValueError, KeyError):
                errors["self_level"] = "Pick the level that sounds most like you."
            confidence = form["confidence"]
            if confidence not in CONFIDENCE:
                errors["confidence"] = "How sure are you?"
        else:
            errors["source"] = "Tell us whether you're on Playtomic."

        if event["ask_member"] and form["membership"] not in ("member", "guest"):
            errors["membership"] = "Member or guest?"
        membership = form["membership"] if form["membership"] in ("member", "guest") else ""

        if not errors:
            db = get_db()
            token = new_token()
            db.execute(
                """INSERT INTO players
                   (event_id, token, name, level, confidence, source, membership, phone, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (
                    event["id"], token, form["name"][:60], level, confidence,
                    form["source"], membership, form["phone"][:30], now_iso(),
                ),
            )
            db.commit()
            player = db.execute("SELECT * FROM players WHERE token=?", (token,)).fetchone()
            if event["webhook_url"]:
                _push_player(event, player)
            else:
                db.execute("UPDATE players SET sync_state='local' WHERE id=?", (player["id"],))
                db.commit()
            return redirect(url_for("main.joined", token=token))

    return render_template("join.html", event=event, form=form, errors=errors, photos=_photos(event["id"]))


@bp.get("/joined/<token>")
def joined(token: str):
    db = get_db()
    player = db.execute("SELECT * FROM players WHERE token=?", (token,)).fetchone()
    if player is None:
        abort(404)
    event = db.execute("SELECT * FROM events WHERE id=?", (player["event_id"],)).fetchone()
    position = db.execute(
        "SELECT COUNT(*) FROM players WHERE event_id=? AND (created_at < ? OR (created_at = ? AND id <= ?))",
        (event["id"], player["created_at"], player["created_at"], player["id"]),
    ).fetchone()[0]
    divisions = _divisions(event)
    return render_template(
        "joined.html", event=event, player=player, position=position,
        division=_division_of(player, divisions) if divisions else "",
        draw_url=_public_url("main.public_draw", event["code"]),
    )


def _push_player(event: sqlite3.Row, player: sqlite3.Row) -> None:
    divisions = _divisions(event)
    integration.deliver_async(
        current_app.config["DATABASE"],
        player["id"],
        event["webhook_url"],
        integration.player_payload(event, player, _division_of(player, divisions) if divisions else ""),
        current_app.config["WEBHOOK_SECRET"],
    )


# ------------------------------------------------------------------- api

@bp.get("/api/events/<code>/players.json")
def api_players(code: str):
    event = _event_or_404(code)
    divisions = _divisions(event)
    return jsonify(
        {
            "event": {
                "code": event["code"], "name": event["name"], "status": event["status"],
                "courts": _courts(event), "rounds": event["rounds"], "played": event["played"],
                "divisions": divisions,
            },
            "players": [_player_json(r, divisions) for r in _players(event["id"])],
        }
    )


@bp.get("/api/events/<code>/players.csv")
def api_players_csv(code: str):
    event = _event_or_404(code)
    divisions = _divisions(event)
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["id", "name", "level", "division", "source", "confidence", "membership", "status", "phone", "registered_at"])
    for r in _players(event["id"]):
        w.writerow([
            r["id"], r["name"], r["level"], _division_of(r, divisions) if divisions else "", r["source"],
            r["confidence"], r["membership"], r["status"], r["phone"], r["created_at"],
        ])
    return Response(
        out.getvalue(), mimetype="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{event["code"]}-players.csv"'},
    )


@bp.get("/api/events/<code>/standings.json")
def api_standings(code: str):
    event = _event_or_404(code)
    data = _latest_fixtures(event["id"])
    if data is None:
        return jsonify({"error": "no fixtures generated yet"}), 404
    ctx = _draw_context(event, data)
    return jsonify({
        "event": {"code": event["code"], "name": event["name"], "played": event["played"], "rounds": event["rounds"], "finished": ctx["finished"]},
        "clock": ctx["clock"], "standings": ctx["standings"],
    })


@bp.get("/api/events/<code>/fixtures.json")
def api_fixtures(code: str):
    event = _event_or_404(code)
    data = _latest_fixtures(event["id"])
    if data is None:
        return jsonify({"error": "no fixtures generated yet"}), 404
    return jsonify({"event": {"code": event["code"], "name": event["name"]}, **data})
