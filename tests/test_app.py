import io

from PIL import Image

import pytest

from app import create_app


@pytest.fixture
def client(tmp_path):
    app = create_app({"TESTING": True, "DATABASE": str(tmp_path / "t.sqlite"), "PUBLIC_BASE_URL": "https://padel.example"})
    with app.test_client() as c:
        yield c


def make_event(client, **kw):
    data = {"name": "Friday Night Americano", "courts": "3, 5", "rounds": 3}
    data.update(kw)
    r = client.post("/events", data=data)
    return r.headers["Location"].rsplit("/", 1)[-1]


def join_self(client, code, name, level_idx):
    return client.post(f"/join/{code}", data={"name": name, "source": "self", "self_level": str(level_idx), "confidence": "fairly"})


def test_join_flow_and_api(client):
    code = make_event(client)
    assert client.get(f"/join/{code}").status_code == 200

    bad = client.post(f"/join/{code}", data={"name": "A", "source": "self", "self_level": "9", "confidence": "x"})
    assert bad.status_code == 200 and b"Pick the level" in bad.data
    bad = client.post(f"/join/{code}", data={"name": "Ana", "source": "playtomic", "playtomic_level": "8.1"})
    assert bad.status_code == 200 and b"between 0 and 7" in bad.data
    assert b"on Playtomic" in client.post(f"/join/{code}", data={"name": "Ana"}).data

    for i in range(4):
        r = join_self(client, code, f"Player {i}", 1 + i)
        assert r.status_code == 302 and "/joined/" in r.headers["Location"]
    for i in range(4, 8):
        r = client.post(f"/join/{code}", data={"name": f"Player {i}", "source": "playtomic", "playtomic_level": "3,42"})
        assert r.status_code == 302

    confirm = client.get(r.headers["Location"])
    assert b"Player 7" in confirm.data and b"3.42" in confirm.data and b"Playtomic" in confirm.data
    assert f"/d/{code}".encode() in confirm.data

    data = client.get(f"/api/events/{code}/players.json").get_json()
    assert data["event"]["courts"] == ["3", "5"]
    assert len(data["players"]) == 8
    assert data["players"][0]["sync_state"] == "local"
    assert data["players"][0] | {"level": 0.5, "source": "self", "status": "in"} == data["players"][0]
    assert data["players"][7] | {"level": 3.42, "source": "playtomic", "confidence": "certain"} == data["players"][7]

    csv = client.get(f"/api/events/{code}/players.csv")
    assert csv.data.count(b"\n") == 9 and b"3.42,,playtomic,certain" in csv.data

    assert client.get(f"/qr/{code}.svg").data.startswith(b"<svg")


def test_venue_defaults_to_the_club(client):
    code = make_event(client)
    assert b"Encourt, Radlett" in client.get(f"/join/{code}").data
    code = make_event(client, other_venue="1", venue="Padel Hub, Barnet")
    assert b"Padel Hub, Barnet" in client.get(f"/join/{code}").data
    code = make_event(client, other_venue="1", venue="   ")   # ticked but blank falls back
    assert b"Encourt, Radlett" in client.get(f"/join/{code}").data


def test_organiser_pages_split(client):
    code = make_event(client)
    for path in ("", "/signin", "/settings"):
        r = client.get(f"/host/{code}{path}")
        assert r.status_code == 200 and b'aria-current' in r.data
    assert b"Scan to join" in client.get(f"/host/{code}/signin").data
    assert b"Courts in use" in client.get(f"/host/{code}/settings").data


def test_delete_event_needs_the_code_and_cascades(client):
    code = make_event(client)
    join_self(client, code, "Ana", 3)
    r = client.post(f"/host/{code}/delete", data={"confirm": "nope"})
    assert r.status_code == 302 and r.headers["Location"].endswith(f"/host/{code}/settings")
    assert client.get(f"/host/{code}").status_code == 200
    r = client.post(f"/host/{code}/delete", data={"confirm": code.lower()})
    assert r.status_code == 302 and r.headers["Location"].endswith("/events")
    assert client.get(f"/host/{code}").status_code == 404
    assert client.get(f"/api/events/{code}/players.json").status_code == 404


def test_public_site_lists_open_events_only(client):
    open_code = make_event(client, name="Friday Night Americano")
    closed_code = make_event(client, name="Last Week")
    client.post(f"/host/{closed_code}/status", data={"status": "closed"})
    page = client.get("/")
    assert page.status_code == 200 and b"Friday Night Americano" in page.data and b"Last Week" not in page.data
    assert f"/join/{open_code}".encode() in page.data
    staff = client.get("/events")
    assert b"Last Week" in staff.data


def test_clock_scores_and_standings(client):
    code = make_event(client, courts="1", rounds=2, round_minutes=10)
    for i in range(4):
        client.post(f"/join/{code}", data={"name": f"P{i}", "source": "playtomic", "playtomic_level": "3"})
    client.post(f"/host/{code}/fixtures")
    fx = client.get(f"/api/events/{code}/fixtures.json").get_json()
    m = fx["divisions"][0]["rounds"][0]["matches"][0]

    assert client.post(f"/host/{code}/round/start").status_code == 302
    st = client.get(f"/api/events/{code}/standings.json").get_json()
    assert st["clock"]["started_at"] and st["clock"]["minutes"] == 10
    assert b"data-clock" in client.get(f"/d/{code}").data

    r = client.post(f"/host/{code}/score", data={"division": "Open", "round": 1, "court": m["court"], "home": 21, "away": 11}, headers={"Accept": "application/json"})
    assert r.get_json() == {"ok": True}
    table = client.get(f"/api/events/{code}/standings.json").get_json()["standings"][0]["table"]
    assert table[0]["points"] == 21 and table[0]["rank"] == 1 and table[0]["diff"] == 10
    assert {t["name"] for t in table[:2]} == {p["name"] for p in m["home"]}
    assert table[2]["points"] == 11 and table[3]["played"] == 1

    # finishing a round stops the clock, or starts the next one when asked
    client.post(f"/host/{code}/played", data={"delta": "1", "start": "1"})
    st = client.get(f"/api/events/{code}/standings.json").get_json()
    assert st["event"]["played"] == 1 and st["clock"]["started_at"]
    client.post(f"/host/{code}/played", data={"delta": "1", "start": "1"})
    st = client.get(f"/api/events/{code}/standings.json").get_json()
    assert st["event"]["finished"] and st["clock"]["started_at"] == ""
    assert b"Final standings" in client.get(f"/d/{code}").data
    assert b"podium" in client.get(f"/tv/{code}").data

    # a redraw stops any running clock, so the run bar offers Start again
    client.post(f"/host/{code}/played", data={"delta": "-1"})
    client.post(f"/host/{code}/round/start")
    assert client.get(f"/api/events/{code}/standings.json").get_json()["clock"]["started_at"]
    client.post(f"/host/{code}/fixtures")
    assert client.get(f"/api/events/{code}/standings.json").get_json()["clock"]["started_at"] == ""
    assert b"Start round 2" in client.get(f"/host/{code}/fixtures").data


def test_restart_event(client):
    code = make_event(client, courts="1", rounds=2)
    for i in range(4):
        client.post(f"/join/{code}", data={"name": f"P{i}", "source": "playtomic", "playtomic_level": "3"})
    client.post(f"/host/{code}/fixtures")
    court = client.get(f"/api/events/{code}/fixtures.json").get_json()["divisions"][0]["rounds"][0]["matches"][0]["court"]
    client.post(f"/host/{code}/round/start")
    client.post(f"/host/{code}/score", data={"division": "Open", "round": 1, "court": court, "home": 20, "away": 12})
    client.post(f"/host/{code}/played", data={"delta": "1"})
    assert client.post(f"/host/{code}/reset").status_code == 302
    st = client.get(f"/api/events/{code}/standings.json").get_json()
    assert st["event"]["played"] == 0 and st["clock"]["started_at"] == ""
    assert all(r["points"] == 0 and r["played"] == 0 for r in st["standings"][0]["table"])
    assert b"Start the event" in client.get(f"/host/{code}/fixtures").data
    # and with the draw thrown away, entries reopen
    client.post(f"/host/{code}/reset", data={"redraw": "1"})
    assert client.get(f"/api/events/{code}/fixtures.json").status_code == 404
    assert client.get(f"/join/{code}").status_code == 200


def test_staff_password_gates_staff_pages_and_api(tmp_path):
    app = create_app({"TESTING": True, "DATABASE": str(tmp_path / "t.sqlite"), "STAFF_PASSWORD": "pa55", "PUBLIC_BASE_URL": "https://padel.example"})
    with app.test_client() as c:
        assert c.get("/").status_code == 200                       # public
        assert c.get("/join").status_code == 200
        r = c.get("/events")
        assert r.status_code == 302 and "/staff" in r.headers["Location"]
        assert c.get("/api/events/XXXXX/players.json").status_code == 401
        assert c.post("/staff", data={"password": "nope"}).status_code == 401
        r = c.post("/staff", data={"password": "pa55", "next": "/events"})
        assert r.status_code == 302 and r.headers["Location"].endswith("/events")
        assert c.get("/events").status_code == 200
        assert c.get("/events/new").status_code == 200
        c.post("/staff/logout")
        assert c.get("/events").status_code == 302
    with app.test_client() as api:
        assert api.get("/api/events/XXXXX/players.json", headers={"Authorization": "Bearer pa55"}).status_code == 404


def test_staff_can_add_a_player_by_hand(client):
    code = make_event(client, use_divisions="1", divisions="Beginner 0-2.5\nAdvanced 2.5-7")
    r = client.post(f"/host/{code}/players/add", data={"name": "Walk Up", "level": "4,2", "phone": "07700 1"})
    assert r.status_code == 302
    p = client.get(f"/api/events/{code}/players.json").get_json()["players"][0]
    assert p["name"] == "Walk Up" and p["level"] == 4.2 and p["source"] == "staff" and p["division"] == "Advanced"
    r = client.post(f"/host/{code}/players/add", data={"name": "Bad", "level": "9"}, follow_redirects=True)
    assert b"Level is a number" in r.data


def test_event_photos_upload_cover_and_show(client, tmp_path):
    code = make_event(client)
    def jpeg(colour):
        buf = io.BytesIO(); Image.new("RGB", (2400, 1600), colour).save(buf, "JPEG"); buf.seek(0); return buf
    r = client.post(f"/host/{code}/photos", data={"photos": [(jpeg("red"), "a.jpg"), (jpeg("blue"), "b.jpg"), (io.BytesIO(b"nope"), "c.jpg")], "caption": "Court 3"},
                    content_type="multipart/form-data", follow_redirects=True)
    assert b"Added 2 photos, skipped 1" in r.data
    page = client.get(f"/host/{code}/photos")
    assert page.data.count(b"/media/") == 2 and b"Cover" in page.data
    src = "/media/" + page.data.split(b'src="/media/')[1].split(b'"')[0].decode()
    img = client.get(src)
    assert img.status_code == 200 and img.mimetype == "image/jpeg"
    assert Image.open(io.BytesIO(img.data)).size[0] <= 1800          # resized on the way in
    assert src.encode() in client.get(f"/join/{code}").data           # cover taped beside the ticket
    assert b"/media/" in client.get(f"/tv/{code}").data
    pid = int(page.data.split(b"/photos/")[2].split(b"/")[0])
    client.post(f"/host/{code}/photos/{pid}/delete")
    assert client.get(f"/host/{code}/photos").data.count(b"/media/") == 1


def test_typed_code_fallback(client):
    code = make_event(client)
    r = client.post("/join", data={"code": code.lower()})
    assert r.status_code == 302 and r.headers["Location"].endswith(f"/join/{code}")
    assert client.post("/join", data={"code": "ZZZZZ"}).status_code == 400
    assert client.get("/join").headers["Cache-Control"] == "no-store"


def test_membership_question(client):
    code = make_event(client, ask_member="1")
    page = client.get(f"/join/{code}")
    assert b'name="membership"' in page.data
    r = client.post(f"/join/{code}", data={"name": "Ana", "source": "playtomic", "playtomic_level": "3"})
    assert b"Member or guest?" in r.data
    r = client.post(f"/join/{code}", data={"name": "Ana", "source": "playtomic", "playtomic_level": "3", "membership": "member"})
    assert r.status_code == 302
    assert client.get(f"/api/events/{code}/players.json").get_json()["players"][0]["membership"] == "member"


def test_fixtures_close_registration_and_use_named_courts(client):
    code = make_event(client)
    for i in range(8):
        client.post(f"/join/{code}", data={"name": f"P{i}", "source": "playtomic", "playtomic_level": "2.5"})
    assert client.post(f"/host/{code}/fixtures").status_code == 302
    fx = client.get(f"/api/events/{code}/fixtures.json").get_json()
    assert [d["name"] for d in fx["divisions"]] == ["Open"]
    assert len(fx["divisions"][0]["rounds"]) == 3
    assert {m["court"] for rd in fx["divisions"][0]["rounds"] for m in rd["matches"]} == {"3", "5"}
    assert client.get(f"/join/{code}").status_code == 410
    assert client.get(f"/d/{code}").status_code == 200
    assert b"Court" in client.get(f"/tv/{code}").data


def test_divisions_import_and_min_matches(client):
    code = make_event(client, use_divisions="1", divisions="Beginner 0-2.5\nAdvanced 2.5-7", courts="1,2,3", rounds=2, min_matches=3)
    csv_body = "name,level,division,membership\n" + "\n".join(f"B{i},1.{i},,guest" for i in range(8)) + "\n" + "\n".join(f"A{i},4.{i},,member" for i in range(4)) + "\nbad,9,,\n"
    r = client.post(f"/host/{code}/import", data={"file": (io.BytesIO(csv_body.encode()), "players.csv")}, content_type="multipart/form-data")
    assert r.status_code == 302
    players = client.get(f"/api/events/{code}/players.json").get_json()["players"]
    assert len(players) == 12 and {p["division"] for p in players} == {"Beginner", "Advanced"}
    assert players[0]["source"] == "import" and players[0]["membership"] == "guest"

    # organiser moves one beginner up a division by hand
    pid = players[0]["id"]
    client.post(f"/host/{code}/players/{pid}/division", data={"division": "Advanced"})
    assert client.get(f"/api/events/{code}/players.json").get_json()["players"][0]["division"] == "Advanced"

    client.post(f"/host/{code}/fixtures")
    fx = client.get(f"/api/events/{code}/fixtures.json").get_json()
    by_name = {d["name"]: d for d in fx["divisions"]}
    # 7 beginners can only fill one court (4 play, 3 rest); 5 advanced likewise; the third court stays free
    assert len(by_name["Beginner"]["courts"]) == 1 and len(by_name["Advanced"]["courts"]) == 1
    assert by_name["Beginner"]["courts"] != by_name["Advanced"]["courts"]
    # 2 rounds < 3-match minimum → every player is flagged on the organiser page
    page = client.get(f"/host/{code}/fixtures")
    assert b"Below the 3-match minimum" in page.data


def test_absent_redraw_keeps_played_rounds(client):
    code = make_event(client, courts="1,2", rounds=4)
    for i in range(8):
        client.post(f"/join/{code}", data={"name": f"P{i}", "source": "playtomic", "playtomic_level": str(1 + i * 0.7)})
    client.post(f"/host/{code}/fixtures")
    first = client.get(f"/api/events/{code}/fixtures.json").get_json()["divisions"][0]["rounds"]

    client.post(f"/host/{code}/played", data={"delta": "1"})  # round 1 played
    pid = client.get(f"/api/events/{code}/players.json").get_json()["players"][0]["id"]
    client.post(f"/host/{code}/players/{pid}/absent")
    client.post(f"/host/{code}/fixtures")
    second = client.get(f"/api/events/{code}/fixtures.json").get_json()
    rounds = second["divisions"][0]["rounds"]
    assert second["played"] == 1
    assert rounds[0] == first[0]                                  # round 1 untouched
    later_ids = {p["id"] for rd in rounds[1:] for m in rd["matches"] for p in m["home"] + m["away"]}
    assert pid not in later_ids and len(rounds) == 4            # absent player gone from rounds 2–4
    assert all(len(rd["resting"]) == 3 for rd in rounds[1:])     # 7 left: 4 play, 3 rest


def test_other_hostnames_redirect_to_the_real_domain(tmp_path):
    app = create_app({"DATABASE": str(tmp_path / "t.sqlite"), "PUBLIC_BASE_URL": "https://encourtplay.com"})
    with app.test_client() as c:
        r = c.get("/join?x=1", base_url="https://web-production-abc.up.railway.app")
        assert r.status_code == 301 and r.headers["Location"] == "https://encourtplay.com/join?x=1"
        assert c.get("/join", base_url="https://encourtplay.com").status_code == 200
        assert c.get("/join", base_url="http://localhost:8000").status_code == 200
