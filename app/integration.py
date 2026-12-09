"""Outbound integration with the club's tournament software.

Two complementary channels, so the other system can choose push or pull:

  push:  a JSON webhook fires the moment a player registers (and when fixtures
          are generated). Signed with HMAC-SHA256 if WEBHOOK_SECRET is set.
  pull:  /api/events/<code>/players.json, players.csv and fixtures.json are
          always available for polling or a one-off import.

Webhook delivery runs on a background thread so a slow receiver never delays
the player's confirmation screen.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import sqlite3
import threading
import urllib.error
import urllib.request

TIMEOUT_S = 6


def player_payload(event: sqlite3.Row, player: sqlite3.Row, division: str) -> dict:
    return {
        "type": "player.registered",
        "event": {"code": event["code"], "name": event["name"]},
        "player": {
            "id": player["id"],
            "token": player["token"],
            "name": player["name"],
            "level": player["level"],
            "division": division,
            "source": player["source"],  # "playtomic" (typed from the app), "self" or "import"
            "confidence": player["confidence"],
            "membership": player["membership"],
            "phone": player["phone"],
            "registered_at": player["created_at"],
        },
    }


def fixtures_payload(event: sqlite3.Row, fixtures: dict) -> dict:
    return {
        "type": "fixtures.generated",
        "event": {"code": event["code"], "name": event["name"], "courts": event["court_list"].split(",")},
        "fixtures": fixtures,
    }


def _sign(body: bytes, secret: str) -> str:
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def deliver(url: str, payload: dict, secret: str = "") -> tuple[bool, str]:
    """Synchronous POST. Returns (ok, note); note is short enough to show in a table."""
    body = json.dumps(payload, separators=(",", ":")).encode()
    headers = {"Content-Type": "application/json", "User-Agent": "Courtside/1.0"}
    if secret:
        headers["X-Courtside-Signature"] = _sign(body, secret)
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
            return True, f"HTTP {resp.status}"
    except urllib.error.HTTPError as e:
        return False, f"HTTP {e.code}"
    except urllib.error.URLError as e:
        return False, f"unreachable: {getattr(e, 'reason', e)}"
    except Exception as e:  # noqa: BLE001, surface anything to the organiser
        return False, type(e).__name__


def deliver_async(db_path: str, player_id: int, url: str, payload: dict, secret: str) -> None:
    def run() -> None:
        ok, note = deliver(url, payload, secret)
        conn = sqlite3.connect(db_path)
        try:
            conn.execute(
                "UPDATE players SET sync_state=?, sync_note=? WHERE id=?",
                ("synced" if ok else "failed", note, player_id),
            )
            conn.commit()
        finally:
            conn.close()

    threading.Thread(target=run, daemon=True).start()
