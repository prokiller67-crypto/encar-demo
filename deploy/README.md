# Encar bounded runner deployment plan

Status: prepared locally, not executed. This plan is only for the first 100-car SQLite validation
on the production VPN node. It does not authorize installation, service start, or full backfill.

## Fixed safety properties

- runs as unprivileged `encar`, without sudo or Docker access;
- accepts no inbound connections (`SocketBindDeny=any`);
- requires an authenticated HTTP(S) proxy URL and `curl_cffi`;
- exits before storage or Encar work if the HTTP client would fall back to `requests`/`urllib`;
- SQLite state is confined to `/var/lib/encar`;
- exactly one worker and exactly 100 cars in the Price 1000..1200 validation window;
- one-shot, `Restart=no`, not enabled at boot;
- CPU 40% of one core, memory high/max 512/768 MiB, low CPU/IO weights, idle IO class;
- no full discovery and no full backfill.

## Files in the approved release

Copy only these application files to `/srv/encar/app`:

```text
backfill.py
config.py
gating.py
scraper.py
storage.py
storage_sqlite.py
deploy/requirements-runner.txt
```

Copy `deploy/encar-backfill-100.service` separately as the systemd unit. Do not copy the local
`.env`, checkpoint, results, SQLite databases, backend/frontend trees, or proxy credentials.

## Administrator-only installation commands

Run only after Nikita explicitly approves the production change and after the approved release
files have been staged in `/home/encar/encar-release`.

```bash
apt-get update
apt-get install --no-install-recommends -y python3.12-venv

install -d -o root -g root -m 0755 /srv/encar/app/deploy
install -d -o encar -g encar -m 0700 /var/lib/encar
install -d -o root -g root -m 0700 /etc/encar

install -o root -g root -m 0644 /home/encar/encar-release/backfill.py /srv/encar/app/backfill.py
install -o root -g root -m 0644 /home/encar/encar-release/config.py /srv/encar/app/config.py
install -o root -g root -m 0644 /home/encar/encar-release/gating.py /srv/encar/app/gating.py
install -o root -g root -m 0644 /home/encar/encar-release/scraper.py /srv/encar/app/scraper.py
install -o root -g root -m 0644 /home/encar/encar-release/storage.py /srv/encar/app/storage.py
install -o root -g root -m 0644 /home/encar/encar-release/storage_sqlite.py /srv/encar/app/storage_sqlite.py
install -o root -g root -m 0644 /home/encar/encar-release/deploy/requirements-runner.txt /srv/encar/app/deploy/requirements-runner.txt

python3.12 -m venv /srv/encar/venv
/srv/encar/venv/bin/python3 -m pip install --disable-pip-version-check --no-cache-dir -r /srv/encar/app/deploy/requirements-runner.txt

install -o root -g root -m 0600 /home/encar/backfill.env /etc/encar/backfill.env
install -o root -g root -m 0644 /home/encar/encar-release/deploy/encar-backfill-100.service /etc/systemd/system/encar-backfill-100.service

systemd-analyze verify /etc/systemd/system/encar-backfill-100.service
systemctl daemon-reload
```

`/home/encar/backfill.env` must contain only `BACKFILL_PROXY_URL=...` and must be transferred by a
secret-safe channel. Never paste the real value into commands, logs, Git, or chat. Remove the staged
copy after the root-owned file is installed using the administrator's approved recovery policy.

Do not enable or start the unit during installation.

## Separate start authorization

Only after installation evidence is reviewed, Nikita may separately authorize this command:

```bash
systemctl start encar-backfill-100.service
```

Before, during, and after that bounded run, the administrator records VPN service state, load,
memory, eth0 errors/drops, and Docker container restart/OOM counters. A successful exit must also
show 100 completed target cars, zero target remaining, no 403/429 ban signal, proxy-only client
selection, and stable VPN processes. Anything else stops the rollout; no automatic retry and no
full backfill follow from a successful 100-car result.

## Isolated scaling benchmarks after the one-worker PASS

The optional two-worker and four-worker benchmarks reuse the installed application and root-owned
proxy environment, but keep all SQLite/checkpoint/result files isolated from the first run and from
each other:

```text
/var/lib/encar/bench-w2
/var/lib/encar/bench-w4
```

Each unit still processes exactly 100 cars in validation mode, keeps the same CPU/RAM/IO limits,
accepts no inbound connections, is not enabled, never restarts, and must be started at most once.
Install both units without starting either one:

```bash
install -d -o encar -g encar -m 0700 /var/lib/encar/bench-w2
install -d -o encar -g encar -m 0700 /var/lib/encar/bench-w4
install -o root -g root -m 0644 /home/encar/encar-bench/encar-backfill-bench-w2.service /etc/systemd/system/encar-backfill-bench-w2.service
install -o root -g root -m 0644 /home/encar/encar-bench/encar-backfill-bench-w4.service /etc/systemd/system/encar-backfill-bench-w4.service
systemd-analyze verify /etc/systemd/system/encar-backfill-bench-w2.service /etc/systemd/system/encar-backfill-bench-w4.service
systemctl daemon-reload
```

Run only the two-worker unit first:

```bash
systemctl start --no-block encar-backfill-bench-w2.service
```

The four-worker start is conditional on a completed two-worker PASS: 100/100 complete, zero failed
and remaining cars, no 403/429 ban signal, no automatic retry, and stable VPN services/load/memory/
interface counters before, during, and after the run. Only then may the administrator run exactly:

```bash
systemctl start --no-block encar-backfill-bench-w4.service
```

Neither benchmark authorizes a full backfill. Their final result JSON files are used to calculate
measured worker scaling, projected full-catalog duration, and projected IPRoyal traffic before any
traffic purchase decision.
