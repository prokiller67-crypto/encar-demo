# AGENTS.md — encar-demo

Guidance for AI coding agents (Codex, Claude Code, etc.) working in this repo.

## Project

Scraper for Encar.com (Korean used-car marketplace), built for a car-import client.
Two independent components:

- `scraper.py` — live demo pipeline. ~80 cars, 2x/day via launchd
  (`com.encar.scraper.plist` + `run.sh`), DIRECT connection (no proxy), static HTML
  deployed to Vercel from `web/`. **Deliberately frozen** as an unattended survival
  test. Do NOT modify unless explicitly asked.
- `backfill.py` — resumable full-inventory loader (~222k cars) via Korean residential
  proxy (IPRoyal). Checkpoint state in `backfill_checkpoint.db` (SQLite).
  This is the active work front.

Other files: `test_backfill.py` (44 tests, fixtures use fake creds
`FAKEUSER`/`proxy.invalid`), `view.py` (read-only report generator from `encar.db`,
stdlib only), `pilot.py` (legacy measurement script, likely stale — verify before touching).

## Stack

- Python 3, venv at `.venv/` (invoke as `.venv/bin/python3 ...`)
- `curl_cffi` with Chrome impersonation (TLS fingerprint), `Accept-Language: ko-KR`
  headers, jitter/backoff pacing, session reuse
- SQLite for checkpoint and demo DB
- macOS host (launchd for scheduling); repo path on the owner's machine:
  `/Users/nikitanizhevyasov/Projects/encar-demo`

## Session protocol (mandatory)

1. **First action of every session**: read `docs/PROJECT_CONTEXT.md` in full.
   It is the source of truth for project state between sessions. Items tagged
   `VERIFY` are unconfirmed reconstructions — check against code/disk before
   relying on them.
2. **End of every session**: update `docs/PROJECT_CONTEXT.md` with what changed.
   - Surgical edits only (targeted insertions/replacements), never regenerate
     the file from scratch.
   - The file must never get shorter as a result of an update.
   - Show the raw diff of the doc update to the user before finishing.

## Honesty rules

- Never claim "done" / "fixed" / "tests pass" without showing the raw evidence:
  actual diff, actual test output, actual command output.
- Anything not confirmed by running code or reading files on disk is marked
  `VERIFY`, not stated as fact.
- If a task assumption is wrong (missing file, stale premise), say so directly
  and propose the realistic alternative — then still deliver a result.
- Files on disk are the source of truth, not conversation memory.

## Confirmed commands

Run backfill on the test window (from repo root; VPN must be OFF — see below):

    BACKFILL_PRICE_MIN=1000 BACKFILL_PRICE_MAX=1200 BACKFILL_MAX_CARS=100 .venv/bin/python3 backfill.py

Progress monitor (second terminal; run twice ~60s apart, counters must grow;
"database is locked" is harmless — retry):

    sqlite3 backfill_checkpoint.db ".tables" | tr -s ' ' '\n' | while read t; do [ -n "$t" ] && echo "$t: $(sqlite3 backfill_checkpoint.db "select count(*) from \"$t\"")"; done

Tests: pytest is used in this repo, but the exact invocation is not confirmed
in project history. Verify once (`.venv/bin/python3 -m pytest -q` is the likely
form), then record the confirmed command in `docs/PROJECT_CONTEXT.md`.
Do not invent other commands (make, tox, etc.) — none are confirmed.

## Operational constraints

- **VPN vs proxy conflict**: the owner's VPN (V2Box/Happ, fake-IP mode,
  `198.18.0.x`/`240.0.0.x` on utun4) breaks the residential proxy. Live proxy
  runs require VPN off. Agents do NOT toggle VPN or launch production runs —
  that is the operator's job. Agents write/fix code and run offline tests.
- **Checkpoint staleness**: after rewriting backfill logic, `backfill_checkpoint.db`
  may hold state from the old algorithm. Flag this and have the operator reset it
  before re-runs.
- **Coverage invariant**: a search slice is a valid leaf only if collected ≈ Count;
  otherwise bisect further (price, then other dims, then ModifiedDate). Plateaus
  that cannot be resolved must fail loudly (`NeedMoreDimensions`), never silently
  under-collect.
- Known failure mode: stalled connections (bytes received, then stream hangs),
  not timeouts. Low-speed-timeout (100 B/s over 2 s) is the mitigation — keep it.

## Secrets

- Real proxy credentials live only in `.env` (`BACKFILL_PROXY_URL`,
  `PILOT_PROXY_URL`). Never print `.env` contents, never echo proxy URLs with
  embedded credentials into logs, terminal output, or markdown.
- `.gitignore` already covers `.env`, `.env.bak*`, `backfill_checkpoint*`,
  `encar.db`, `*.log`, `report.html`, `.venv/`, `__pycache__/`, `.pytest_cache/`,
  `*.db.old*`, and `docs/PROJECT_CONTEXT.md`. Keep it that way.
- Before any commit, scan the working tree for credential markers:

      grep -rniE 'iproyal|:12321|//[^ ]*:[^ ]*@' . 2>/dev/null | grep -viE 'proxy\.invalid|FAKEUSER|example|\.git/'

  Expected output: empty or only obvious fakes.

## Communication style

- Discussion with the user: informal Russian. Code, identifiers, comments,
  commit messages: English. No Cyrillic inside command blocks.
- Deliver complete, ready-to-use results immediately. No option menus, no
  "you could do this yourself". If the premise is flawed, say so directly,
  then deliver anyway.
- Push back on weak engineering; prefer empirical checks (run it, measure it)
  over speculation.
