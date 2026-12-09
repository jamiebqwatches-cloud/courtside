# Courtside for Encourt Padel

QR entry, divisions and Americano draws for Encourt's tournaments.

A player scans the QR code at the desk, gives their name and their Playtomic
level (the 0–7 number on their profile), and they're in. No Playtomic? They tap
"No app" and answer two quick questions instead; the answer is mapped onto the
same 0–7 scale so everyone seeds together. The organiser watches the list fill
live, then presses one button to draw an Americano across the courts booked for
the event. Players get a shareable draw link; the venue screens get a
full-screen current-round view. Every entry and draw is also pushed to the
club's existing tournament software.

## Run it

```bash
python -m venv .venv
.venv/Scripts/pip install -r requirements.txt        # macOS/Linux: .venv/bin/pip
.venv/Scripts/python run.py
```

Open <http://localhost:8000>. QR codes and share links use the machine's LAN
address automatically; set `PUBLIC_BASE_URL=https://your-domain` once deployed.

Tests: `.venv/Scripts/python -m pytest`.

## Put it online

The app is one container: Flask + SQLite, served by waitress on `$PORT`. It
needs a persistent disk for the database and two environment variables.

| Variable | Value |
| --- | --- |
| `SECRET_KEY` | any long random string |
| `STAFF_PASSWORD` | the password for the staff pages and the API (`Authorization: Bearer …`). Required online. |
| `DATABASE` | a path on the persistent disk, e.g. `/data/courtside.sqlite` (the Dockerfile's default) |
| `WEBHOOK_SECRET` | optional; signs webhooks to the tournament software |
| `PUBLIC_BASE_URL` | optional; only if the host hides the real address (the Dockerfile sets `HOSTED=1` so links use the request's own host) |

**Railway** (recommended: volumes on the Hobby plan, deploys from GitHub):
New Project → Deploy from GitHub repo → add a Volume mounted at `/data` →
Variables: `SECRET_KEY` → Settings → Generate Domain. Railway detects the
Dockerfile.

**Fly.io**: `fly launch` (accept the Dockerfile), `fly volumes create data
--size 1`, add `[mounts] source="data" destination="/data"` to `fly.toml`,
`fly secrets set SECRET_KEY=…`, `fly deploy`.

**Render**: Web Service from the repo, Docker runtime, add a Disk mounted at
`/data` (paid plans only; the free tier wipes the database on every deploy).

Set `STAFF_PASSWORD` and the staff pages (`/events`, `/host/*`) ask for it
once per browser; the API asks for it as a bearer token. Player pages
(`/`, `/join`, `/d`, `/tv`) stay public. Leave it unset only on a laptop at
the venue.

## Pages

| URL | Who | What |
| --- | --- | --- |
| `/` | public | the handbill: tonight's open events, the club, directions |
| `/join` | player | type the 5-letter code if the camera won't scan |
| `/join/<CODE>` | player | the entry sheet (QR target), with a ticket that fills in as they type |
| `/joined/<token>` | player | their stamped ticket, player number and the draw link |
| `/d/<CODE>` | anyone | the draw, clock, scores and standings, phone-first; share on WhatsApp |
| `/tv/<CODE>` | venue screen | current round, clock and scores full-screen; podium at the end; refreshes every 30 s |
| `/events` | staff | the day book: every event |
| `/events/new` | staff | create an event |
| `/host/<CODE>` | staff | players tab: live roster, divisions, import/export, draw |
| `/host/<CODE>/signin` | staff | QR code, print sheet, share links |
| `/host/<CODE>/fixtures` | staff | run the night: clock, scores per court, standings, finish |
| `/host/<CODE>/settings` | staff | courts, rounds, divisions, venue, webhook, delete |

## How an event runs

1. **Create it** with only the courts booked for it (e.g. `3, 5, 6`); the
   other courts stay on Playtomic. Optionally split into divisions by level
   range, set a minimum-match guarantee, and ask member/guest when they join.
2. **Players join** by QR. With divisions on, each lands in the division
   for their level; the organiser can override anyone from the roster.
   A pre-registered list can be imported from CSV (`name`, `level`, optional
   `phone`, `division`, `membership`).
3. **Generate the draw.** Courts are shared between divisions in proportion
   to numbers (a division under four players is flagged, not drawn). Each
   division runs its own Americano. Entries close.
4. **Run the night from the Draw tab.** The run bar at the top always shows
   one state and one button: *Ready* and **Start the event**; then *On court*
   with the clock and **End round 1**; then *Round 1 done* and **Start round
   2**; and so on. Round length is in Settings (default 12 minutes); the clock
   shows on the staff page, on every player's phone at `/d/<CODE>` and big on
   the venue screen, turning red for the last minute and reading *Time* at
   zero. As courts finish, type the points into the two boxes under each court
   and press *Save*; the winning pair lights up and the standings update.
   Ending a round with unscored courts asks first; scores can still be added
   afterwards. If someone doesn't show, mark them *Absent* on the Players tab
   and *Redraw*: played rounds are kept exactly, only the remaining rounds
   change, and partners already used are avoided.
5. **Finish.** After the last round, **End the night** turns the draw page
   into final standings and the venue screen into a podium. The draw page
   flags anyone who finished under the minimum-match guarantee.

Americano scoring: each match is played for points (to a total, or to the
clock); a pair's points go to both its players. The table sorts by points,
then points difference, then wins. `GET /api/events/<CODE>/standings.json`
has the clock and the tables.

## Integrating with the tournament software

Two channels; use either or both.

**Push (webhook).** Set the webhook URL on the event. Courtside POSTs JSON on
every entry and again when a draw is made. If `WEBHOOK_SECRET` is set,
each request carries `X-Courtside-Signature: <hex HMAC-SHA256 of the body>`.
Delivery state (synced / failed + HTTP code) is shown per player with a Retry.

```json
{ "type": "player.registered",
  "event": { "code": "K7PX2", "name": "Friday Night Americano" },
  "player": { "id": 12, "token": "…", "name": "Ana Pérez", "level": 3.42,
              "division": "Intermediate", "source": "playtomic", "confidence": "certain",
              "membership": "member", "phone": "", "registered_at": "2026-11-01T18:02:11+00:00" } }
```

```json
{ "type": "fixtures.generated",
  "event": { "code": "K7PX2", "name": "…", "courts": ["3", "5", "6"] },
  "fixtures": { "format": "americano", "played": 0,
    "divisions": [ { "name": "Intermediate", "courts": ["3", "5"], "players": 10,
      "rounds": [ { "number": 1, "matches": [ { "court": "3",
         "home": [ {"id": 3, "name": "…", "level": 3.4}, {"id": 9, "…": "…"} ],
         "away": [ … ], "balance": 0.5 } ], "resting": [ … ] } ], "unplaced": [] } ] } }
```

**Pull (API).** Always available, no auth (run it behind the club's network or
add a reverse-proxy rule if the roster must be private):

- `GET /api/events/<CODE>/players.json`
- `GET /api/events/<CODE>/players.csv`
- `GET /api/events/<CODE>/fixtures.json`

Playtomic's own club API is read-only and limited to bookings, so there is no
Playtomic integration here beyond the level players type in.

If their software would rather generate the draw itself, `app/fixtures.py`
has no dependencies and can be copied straight in. `level` is always on
Playtomic's 0–7 scale. `source` says where it came from (`playtomic`,
`self` or `import`). `confidence` is the trust signal: a "guessing" level is
blended 50/50 with the field median before seeding; "fairly sure" 80/20;
"certain" is taken as-is. A Playtomic level is always "certain".

## Format

Americano: every player gets a new partner each round (circle rotation, so with
`n` players nobody repeats a partner for `n-1` rounds). Pairs are ranked by
combined level and neighbours play each other, so the first court listed is
always the strongest game. Players beyond `courts × 4`, or the remainder when
the count isn't a multiple of four, rest; whoever has rested least goes first.

## Photos and manual entries

- **Add player** on the Players tab enters a walk-up by hand (name, Playtomic level, optional division and mobile). They're marked "Added at desk".
- **Photos** tab: upload phone photos (resized on the way in, stored next to the database under `media/<code>/`, so they persist on the Railway volume). The first upload becomes the cover; change it with "Make cover". The cover appears beside the ticket on the join page, in the draw header and on the venue screen before the draw; the rest show under "From the night" on the public draw and as a photo wall on the venue screen when the event finishes.
- **Print** (`/host/<code>/print`) is an A4 sheet: QR, the typed fallback (`<host>/join` + code) and three steps.

## Design

A printed handbill for a padel night, in Encourt's own cream and espresso.
The rules, so new screens stay in the family:

- **Type.** Fraunces at 900 for anything that should feel signwritten, with
  the sand block shade (`.shade`). Barlow Condensed, uppercase and
  letter-spaced, for labels. Barlow for reading. Caveat for a handwritten
  caption. All bundled in `app/static/fonts`, no network fonts.
- **Colour.** `--paper` and `--ink` carry everything. `--rust` is the pop:
  prices, court numbers, the stamp, the button. `--court` blue only for the
  court floor and focus rings. `--ball` only on the ball and on dark screens.
- **Surfaces.** Paper grain over everything (`body::after`). Buttons are
  enamel plates with a hard offset shadow that press in (`.btn`). Panels and
  fields have 2px ink borders. No gradients, no blur, no rounded cards.
- **Motion.** Content is uncovered with a razor wipe (`data-wipe`). The ball
  bounces along the court floor in the hero and rolls along the chalk line
  between sections (`data-cut`). The ticket stub tears and the stamp comes
  down. Everything respects `prefers-reduced-motion`.
- **The ticket.** The player's confirmation is a perforated ticket
  (`.ticket`); it also sits beside the entry form and fills in live.
- **Photos** are the club's own, from encourtpadel.co.uk, taped down at an
  angle with a handwritten caption. Swap them in `app/static/img`.
- **Staff pages** are the day book: ink bar, enamel tabs, panels with sand
  shadows, an ink-headed table. Same type, same colours, denser.

## Scanning from the code page

`/join` has a **Scan the QR code** button that opens the phone's camera and
reads the code on the sheet (Chrome and Android use the built-in
`BarcodeDetector`; iPhones fall back to the bundled jsQR). Browsers only
allow the live camera over **https** or on localhost, so on a plain
`http://192.168…` address the same button opens the phone's own camera to take
a photo of the code, and the page reads the photo. Once the app is hosted with
https the live viewfinder is used everywhere.
