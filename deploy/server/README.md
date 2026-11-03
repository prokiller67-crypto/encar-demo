# Encar on the Hunger Games VPS

Target: Ubuntu 24.04 / amd64, `5.252.179.202`, with an existing Nginx and Docker.
Site: `https://encar.5-252-179-202.sslip.io/`. Application port: `127.0.0.1:8018`.
Compose project: `encar`. Runtime directory: `/opt/encar`.

This is a bounded teaching catalog: **at most 100 saved cars per refresh**. The
daily mode may try up to 20 additional candidates to replace unavailable cars. It is not
the full-market backfill. The API and the operator-run collector use the same
Encar-only PostgreSQL database. Starting the site does not start collection.
The existing Hunger Games application, database, volumes and timers are separate.

## Resource budget

| Service | RAM hard limit | CPU hard limit | Normal lifecycle |
| --- | ---: | ---: | --- |
| API + built React | 192 MiB | 0.35 CPU | Always on |
| PostgreSQL 16 | 192 MiB | 0.20 CPU | Always on |
| Collector | 128 MiB | 0.15 CPU | Explicit operator command |

The total RAM cap is 384 MiB idle / 512 MiB during collection. These are caps,
not measured consumption or a guarantee about shared-host peak traffic. All
Encar services have low CPU shares, bounded process counts and log rotation.
There is no public PostgreSQL port. Images are built on the development machine.
Maintain at least 2 GiB free disk; retain one release and seven automatic dumps.
Do not run Docker prune or clean up another project's data to make space.

## Build and package on the development machine

Use Python 3.11+ and Docker with Compose 2.30+ (raw optional env files).
Keep the existing repository-root `.env`: it is not the server configuration.

```bash
python3 deploy/server/manage.py init \
  --domain encar.5-252-179-202.sslip.io --release server-20261017
python3 deploy/server/manage.py build
python3 tests/server_smoke.py --release server-20261017
python3 deploy/server/package.py --release server-20261017
```

`init` creates a mode-600 `deploy/server/.env` with independent random secrets;
it refuses to overwrite an existing configuration. `build` fetches the pinned
PostgreSQL image and builds both application images explicitly for amd64.
The smoke test creates and removes only its own disposable Docker projects,
uses a fake source transport and tests real PostgreSQL backup and restore.

The release archive contains prebuilt images, a runtime file allowlist, image
IDs, source hashes and `SHA256SUMS`. It contains no `.env`, proxy URL, database,
test inventory, user records or working-tree history. Keep the archive checksum
with the release. Never publish a raw copy of this entire working directory.

## First installation on the server

Run as the existing server operator. Before changing the host, confirm its
capacity, the current Hunger Games revision/health and the absence of `/opt/encar`
and the `encar` Nginx site. These steps install a new site on a shared host.
Do not run them as an implicit part of a local build.

Upload `encar-server-20261017.tar` and its `.sha256` sidecar to a private staging
directory. From that directory:

```bash
sha256sum -c encar-server-20261017.tar.sha256
tar -xf encar-server-20261017.tar
cd encar-server-20261017
sha256sum -c SHA256SUMS
docker load --platform linux/amd64 -i images.tar.gz
test ! -e /opt/encar
install -d -m 700 /opt/encar
cp compose.production.yml RELEASE.json SHA256SUMS /opt/encar/
cp -R deploy /opt/encar/
cd /opt/encar
python3 deploy/server/manage.py init \
  --domain encar.5-252-179-202.sslip.io --release server-20261017
python3 deploy/server/manage.py validate
python3 deploy/server/manage.py up
curl --fail http://127.0.0.1:8018/api/health
python3 deploy/server/manage.py render-nginx
```

Compare the loaded image IDs with `RELEASE.json` (`id` for the manifest or
`config_id` for a classic Docker Engine image ID). The initial health response
must report `backend=postgres`, the release revision and zero cars. Empty data
is expected before the operator's first real import. No collector or timer has
started. The root site must serve the built React assets.

### HTTPS through the existing Nginx

The hostname must resolve to this host. Use the existing Certbot account and
renewal timer. Install only the new `encar` vhost; retain all existing sites.

```bash
install -d -m 755 /var/www/encar-acme
install -m 644 deploy/server/generated/nginx-http.conf /etc/nginx/sites-available/encar
ln -s /etc/nginx/sites-available/encar /etc/nginx/sites-enabled/encar
nginx -t
systemctl reload nginx
certbot certonly --webroot -w /var/www/encar-acme \
  --cert-name encar.5-252-179-202.sslip.io \
  -d encar.5-252-179-202.sslip.io --non-interactive
install -m 644 deploy/server/generated/nginx-https.conf /etc/nginx/sites-available/encar
nginx -t
systemctl reload nginx
curl --fail https://encar.5-252-179-202.sslip.io/api/health
curl --fail https://hunger-games.5-252-179-202.sslip.io/api/health
```

Always stop if `nginx -t` fails; do not reload. If certificate issuance fails,
keep the bootstrap site (503 except ACME) and diagnose the error. Do not expose
password login over HTTP. A renewal deploy hook must reload Nginx after a new
certificate; reuse an existing generic Nginx hook if present. The public login
endpoint is rate-limited to five requests/minute per IP with a burst of five.
The application port remains bound to localhost.

### Account and proxy setup

```bash
python3 deploy/server/manage.py create-user --email nikita@encar.local
python3 deploy/server/manage.py set-proxy
```

Both commands prompt privately. Account passwords are stored as salted PBKDF2
hashes; the persistent application secret keeps login tokens valid across
restarts. Proxy credentials are stored only in `deploy/server/proxy.env`, mode
600, and are passed only to the collector. Do not copy `.env` into a report or
run `docker compose config` without `--quiet` in a recorded terminal.

## Operator acceptance: the two real source scenarios

By default the operator verifies the proxy route and starts these live runs.
An agent needs explicit user authorization for a delegated live run. When running
locally, turn off the conflicting VPN yourself;
the server must use its own working proxy route. A block, stale checkpoint or
failed source check is a failure to investigate, never a reason to clear data
or silently switch to a direct connection.

```bash
cd /opt/encar
python3 deploy/server/manage.py check-source
python3 deploy/server/manage.py refresh
python3 deploy/server/manage.py freeze
python3 deploy/server/manage.py refresh-same
python3 deploy/server/manage.py verify
python3 deploy/server/manage.py status
```

The source check reads one list page and one car, without opening the database.
The first refresh saves at most 100 cars. `freeze` preserves the successfully
saved IDs and the before-state. Listings unavailable before this baseline are
explicitly recorded with their IDs and the original sample size; they are not
counted as imported or refreshed. `refresh-same` fetches the frozen IDs again using a separate
checkpoint; `verify` checks newer `last_seen` for each, unchanged `first_seen`,
no duplicate IDs and a successful final run. A price need not change between
two close requests: the result reports the actual number of changes, including
zero. Failed/incomplete cycles never pass. Every frozen car must succeed in the
second cycle; becoming unavailable after the baseline fails the verification.

After a successful command, capture the site on a phone and desktop: correct
inventory, filters, card, favorites/notes, comparison, collection newness and
PDF. Record real elapsed times. Store evidence from the state volume with:

```bash
python3 deploy/server/manage.py evidence --output acceptance.json
```

The saved evidence contains the two cycles and the frozen/result snapshots,
but no credentials. It does not turn offline tests into live source evidence.
Repeat an interrupted command unchanged to resume. If the sample or destination
changes, preserve the old checkpoint first and use a deliberate new acceptance
run; do not erase a failed run to obtain a green result.

### Run independently of the operator's SSH connection

Install `acceptance.sh` alongside `manage.py`, and install the supplied
`encar-acceptance.service` into `/etc/systemd/system/`. After `systemctl daemon-reload`,
start the single run with:

```bash
systemctl start --no-block encar-acceptance.service
systemctl show encar-acceptance.service -p ActiveState -p SubState -p Result
journalctl -u encar-acceptance.service -n 30 --no-pager
```

Do not start it alongside another collector. The service resumes the saved
first-cycle checkpoint, preserves an already completed first cycle, freezes its
available IDs after completion, runs the second
cycle, verifies it and exports the evidence. It preserves an existing baseline.
It has a two-hour deadline, no automatic service restart and no boot schedule.
SSH disconnects do not stop the server-side service. `Result=success` by itself
while the service is still `activating` does not establish completed acceptance;
require the saved verification result and exported evidence.

The refresh transport retries disguised HTML block responses at most three
times with 5/15/45-second delays and fresh connections. Persistent blocking still
stops the cycle and retains the checkpoint; no direct fallback or deletion is
inferred. This policy applies to the bounded refresh, not the frozen legacy demo.

## Optional schedules, only after acceptance

Installation alone does not enable timers. The following is an explicit
operator action after source acceptance. Collection runs once a day at 06:00 UTC
(09:00 Moscow, within one minute); missed runs do not catch up.
Each run stops within 45 minutes and retains a checkpoint if interrupted.

`refresh-daily` refreshes the same available sample using
`/state/daily-refresh.json`. Its first cycle starts with the latest catalog rows;
later cycles start with the preceding cycle's successfully fetched IDs. Only
confirmed unavailable cars are replaced from a bounded discovery pool. A cycle
succeeds only after 100 cars (or the configured smaller target) have been saved.
At most 120 distinct cars are tried for a target of 100. Blocks and other errors
retain the sample and fail visibly; they never imply removal. Historical DB rows
remain available, while the checkpoint identifies the active sample. Completed
daily checkpoints are preserved under `/state/daily-history/`. The original
acceptance checkpoints are independent and are never reset by daily refresh.
If the finite replacement pool is exhausted, the run fails and preserves that
attempt; the next daily run starts a fresh bounded cycle with its surviving IDs.

Disable the previous Mac launch agent before enabling the server timer, so the
server owns the only automated collection schedule. Keep the original plist for
an explicit rollback; do not run both schedules together.

To run the exact scheduled job immediately, detached from SSH:

```bash
systemctl start --no-block encar-refresh.service
systemctl status encar-refresh.service
```

```bash
install -m 644 deploy/server/encar-*.service deploy/server/encar-*.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now encar-backup.timer
systemctl enable --now encar-refresh.timer
systemctl list-timers 'encar-*'
```

The backup timer runs at 04:40 UTC, retains seven timestamp-named dumps and
never prunes a custom `--output` backup. Failed dumps leave no complete-looking
file and do not trigger retention. Copy important backups off this VPS using
an operator-controlled private destination; local dumps alone do not protect
against loss of the whole server.

## Seller-description translation

The default provider is MyMemory, Korean to Russian. It needs no account,
API key, card or paid subscription. Supply an optional contact email through
stdin or the prompt; it is sent only to MyMemory, not included in web assets:

```bash
python3 deploy/server/manage.py set-translation-free
python3 deploy/server/manage.py translation-status
python3 deploy/server/manage.py translate
```

Configuration is private `deploy/server/translation.env` (mode 600). The worker
reserves at most 4500 characters per rolling 24 hours anonymously, or 45000
with a contact email, below the advertised 5000/50000 daily allowance. The
provider remains authoritative: a quota rejection stops requests for 24 hours.
Its documentation pages returned HTTP 403 during setup; live API responses and
quota handling were checked, but the effective quota can change. See
[MyMemory usage limits](https://mymemory.translated.net/doc/usagelimits.php).
No paid fallback, keys, account creation or quota evasion is implemented.

The status command is read-only. `translate` requests only missing uncached
Korean segments, each at most 480 UTF-8 bytes, preserving all input and line
breaks. Non-Korean/telephone/decorative lines remain unchanged. Only results
whose source segment matches exactly are accepted; fuzzy translation-memory
hits are rejected. Full English sentences incorrectly labelled ru-RU are
translated again from English; these requests use the same quota ledger and
cache. The complete result is saved in `cars.description_ru` only
if the original is unchanged. The card exposes the original and UI/PDF label
machine translation. Automotive jargon can still be translated incorrectly.

After a successful scheduled `refresh-daily`, translation runs automatically
when the private configuration exists. Price-only updates retain translations;
changed descriptions invalidate them. Successful chunks survive interruptions.
Expected daily quota/budget/time limits exit successfully with an explicit
limited status. A rejected text is deferred without blocking later cars; a
completed pass with deferred texts reports partial_error and exits nonzero.
Network/service failures stop the job. In every case originals stay intact.
Each invocation is bounded to 15 minutes plus at most one in-flight request
(40-second timeout), fitting the existing 45-minute daily refresh service.

The durable cache and usage ledger live in the existing
`encar_encar_refresh_state` volume under `/state/translation/mymemory`. Preserve
this directory in backups alongside PostgreSQL. Never clear it to reset quotas.
The status estimates required daily batches from uncached source characters;
provider refusals, the rolling window, changed texts and the time bound can
extend this estimate. Existing Google state remains separate and untouched.

Google remains available only as an explicitly selected alternative through
`set-translation-key`, which writes `MT_PROVIDER=google`. It retains its separate
450000-character rolling 31-day cap and requires a working billed project.
Switching providers never automatically replaces already saved translations.

## Backup, recovery and rollback

```bash
python3 deploy/server/manage.py backup
python3 deploy/server/manage.py backup --output /root/encar-before-upgrade.dump
```

Backups include user accounts, favorites and private notes, so keep mode 600.
Save `deploy/server/.env` and `proxy.env` separately and privately. The database
dump does not contain the signing secret or collector checkpoint volume.

Recovery must target a **new empty Encar project/volume**, never the Hunger Games
database or the existing populated Encar database. Create a separate recovery
env file with the previous images and a different localhost port, start only
PostgreSQL, restore, then start the app and check its data before switching the
Encar vhost. Keep the previous `APP_SECRET` if existing sessions should survive.

```bash
python3 deploy/server/manage.py --env-file /opt/encar/recovery/.env \
  --project encar-recovery db-up
python3 deploy/server/manage.py --env-file /opt/encar/recovery/.env \
  --project encar-recovery restore /root/encar-before-upgrade.dump
python3 deploy/server/manage.py --env-file /opt/encar/recovery/.env \
  --project encar-recovery up
```

`restore` refuses any database with existing public tables. Never use `down -v`
on the server. For first-install rollback, stop only the Encar stack, disable
its timers if enabled, remove only its new enabled-site symlink, then run
`nginx -t` and reload Nginx. Keep Encar volumes and the release for recovery.
For later upgrades, make a backup and preserve the previous images/env before
switching image tags. A database-changing upgrade requires its own rollback
review; switching an image alone does not reverse a migration.

```bash
python3 deploy/server/manage.py stop
```

Check Hunger Games health and its deployed revision again after any change.

## Useful checks

Public registration uses `/api/auth/register` and automatically signs the user
in. New passwords require at least eight characters; existing login credentials
remain valid. The HTTPS Nginx template limits registration to three requests per
minute per IP with a burst of five; login retains its separate limit. When
upgrading, install the updated Encar vhost, run `nginx -t`, then reload Nginx.
Email confirmation is not required. The login dialog links forgotten-password
requests to https://t.me/prokiller67. Recovery is a manual operator workflow.

## Password recovery

The user sends their account email to @prokiller67. A matching email or a new
Telegram message alone is not proof of ownership: Telegram is not linked to the
account. Verify through a previously trusted contact or an existing authenticated
session. Do not request their old password. If ownership cannot be established,
do not reset the account; help them create a new account instead.

After verification, reset only that existing account from the server terminal:

```bash
docker exec -it encar-app-1 python backend/reset_password.py --email user@example.com --identity-verified
```

Enter and confirm a new unique password at the hidden prompts. Agree its delivery
through the verified private channel. Never put it in command arguments, tickets,
screenshots or logs. The command refuses unknown users and does not print the
password. It preserves favorites, notes and collections and invalidates all old
sessions; the user then signs in with the new password. There is no public reset
endpoint or automatic Telegram bot. `--password-stdin` is available for controlled
automation without exposing the password in process arguments.

The additive `users.auth_version` migration defaults to zero so existing sessions
survive the upgrade. Once a password has been reset, do not roll back to an older
app that ignores this field: it would accept revoked tokens. Use a compatible
rollback build or explicitly plan a global APP_SECRET rotation (all users sign
in again). A database restore is not an app rollback.

## Service checks

```bash
python3 deploy/server/manage.py status
docker stats --no-stream encar-app-1 encar-postgres-1
journalctl -u encar-refresh.service -n 50 --no-pager
df -h /
```

Do not enable automatic collection until both live source scenarios are proven.
The public deployment, a working source route, device testing and final school
acceptance are separate pieces of evidence.
