# Deployment runbook: nightly alert on a homelab LXC

How the M8 homelab deployment works: a Proxmox LXC (Debian 12) runs `pb alert`
unattended every night at 22:00 UTC and pushes a drift-breach alert to ntfy.
This runbook is the full from-zero recipe — the box is disposable in principle
(see [Teardown & recreate](#teardown--recreate)), so every step is documented
well enough to rebuild it on a fresh container.

Placeholders used throughout: `<user>`, `<CTID>`, `<storage>`, `<lxc-host>`
(the LXC's address on the homelab network). Real private hostnames, IPs,
topics, and credentials never appear in this repo.

The repo side ships two scripts, a crontab fragment, and an optional systemd
unit under `deploy/`:

- `deploy/bootstrap.sh` — idempotent first-run setup inside the LXC
  (installs uv if missing, clones or updates the repo, `uv sync`, smoke run).
- `deploy/nightly-alert.sh` — tiny wrapper the cron entry calls (resolves uv
  under cron's minimal PATH, `git pull --ff-only`, runs `pb alert`, exits with
  pb's exit code).
- `deploy/crontab.example` — the crontab fragment for the 22:00 UTC nightly run.
- `deploy/pb-serve.service` — optional systemd unit template for `pb serve`,
  the web UI (§5); the nightly cron path is untouched by it.

## 1. Prerequisites

### Create the LXC on Proxmox

A minimal sizing suggestion — the nightly job is a short Python run with light
dependencies: 1 core, 512 MiB RAM, 4 GiB disk is comfortably enough.

Example `pct create` invocation with placeholders (run on the Proxmox host):

```sh
pct create <CTID> local:vztmpl/debian-12-standard_<version>_amd64.tar.zst \
  --hostname portfolio-alert \
  --unprivileged 1 \
  --cores 1 --memory 512 --swap 512 \
  --rootfs <storage>:4 \
  --net0 name=eth0,bridge=vmbr0,ip=dhcp \
  --onboot 1
pct start <CTID>
```

Use a Debian 12 (bookworm) template, unprivileged container, and DHCP (or a
static lease) on the homelab network.

### First boot inside the LXC

```sh
apt update && apt install -y git curl   # curl is needed by bootstrap.sh's uv installer
```

Set the timezone to UTC — the 22:00 cron schedule assumes UTC:

```sh
timedatectl set-timezone UTC
```

Do **not** rely on `CRON_TZ` to fix a non-UTC timezone instead: Debian 12's
vixie cron does not support it. If the container ever drifts off UTC, the
nightly run fires at local time, not 22:00 UTC.

Create a dedicated non-root user to run the job (do not run it as root):

```sh
adduser --disabled-password --gecos "" pb
usermod -aG sudo pb   # optional, for admin convenience
```

### Repository access: none needed

The repo is mirrored publicly on GitHub at
`https://github.com/MysteriousJose/portfolio_balancer`. The LXC clones and
pulls over anonymous HTTPS: no deploy key, no credentials on the box, and
nothing to configure here. `portfolio.yaml` is gitignored, so your real
holdings are not in the mirror.

A private remote can still be used by overriding `PB_REPO_URL` (see §2) with
whatever auth that remote needs (token HTTPS, SSH key). The deploy scripts
never create keys or touch ssh config.

## 2. One-time setup inside the LXC

Switch to the service user and get the repo onto the box. `bootstrap.sh` lives
*inside* the repo, so a from-zero box needs one manual clone first (bootstrap
is idempotent: its own clone-or-pull step then takes over):

```sh
su - pb
git clone https://github.com/MysteriousJose/portfolio_balancer.git ~/portfolio_balancer
```

Copy the config into the container **before** bootstrapping — the bootstrap
smoke run needs it. Run this from the Proxmox host (the container has no
sshd; `pct push` needs only the container to be running):

```sh
pct push <CTID> portfolio.yaml /home/pb/portfolio_balancer/portfolio.yaml
```

`portfolio.yaml` is gitignored (it holds your real holdings and `ntfy_topic`)
and must never be committed. Without `ntfy_topic` in the config, `pb alert`
cannot send a firing alert (exit `2`); `pb alert --dry-run` works without it.

Now run the bootstrap script:

```sh
~/portfolio_balancer/deploy/bootstrap.sh
```

It is idempotent: it installs [uv](https://docs.astral.sh/uv/) via the official
installer only if missing, pulls the existing checkout (`git pull --ff-only`;
would clone from `PB_REPO_URL` — default: the public GitHub mirror — if the
directory were absent), runs `uv sync`, seeds the alert-state file with
`pb alert state-create` (idempotent — an
existing file is left untouched, so re-running is safe), and finishes with a
smoke run of `pb alert --dry-run` — that last step needs
the copied `portfolio.yaml` **and** outbound internet (a from-zero box has no
price cache to fall back on).

Notes:

- The repo location defaults to `$HOME/portfolio_balancer`; override with the
  script's positional argument or `PB_REPO_DIR`.
- `PB_REPO_URL` defaults to the public GitHub mirror; override it only when
  cloning from a private remote.
- `uv.lock` is gitignored in this repo, so a fresh clone has no lockfile and
  `uv sync` resolves dependency versions fresh — a rebuild from zero can get
  slightly different versions than the previous box.

## 3. Smoke test

Inside the repo, as the service user:

```sh
uv run pb alert --dry-run
```

`--dry-run` prints the per-asset ALERT/suppress decisions, sends nothing, and
writes no alert state. (It is not fully write-free: a successful price fetch
still refreshes the price cache `~/.cache/portfolio_balancer/prices.json`.)
A dry run never exits `2`: the `ntfy_topic` check is only reached on the
non-dry-run path, so `pb alert --dry-run` works without it. Exit-code
meanings are tabled in §7 (`0` success, `1` config/price/alert-state error,
`2` notification failure, `3` never).

Then rehearse the real path once by hand:

```sh
uv run pb alert
```

Exit `0` means a successful run — no breach, breaches suppressed by dedupe, or
an alert actually sent.

## 4. Nightly schedule

Install the crontab fragment **as the `pb` service user** — `crontab -`
installs into the calling user's crontab and the `$HOME` substitution below is
per-user; run as root the job lands in root's crontab with the wrong HOME and
fails silently. `deploy/crontab.example` ships with a
`<repo-dir>` placeholder; substitute it into a copy outside the checkout (do
**not** edit the tracked file in place — a locally-modified tracked file makes
the nightly `git pull --ff-only` fail, see §7) and load it into cron:

```sh
cd <repo-dir>
sed "s|<repo-dir>|$HOME/portfolio_balancer|" deploy/crontab.example | crontab -
crontab -l   # confirm the installed line
```

The fragment installs a 22:00 UTC line calling `deploy/nightly-alert.sh`,
which resolves `uv` robustly under cron's minimal `PATH=/usr/bin:/bin` (uv
installs to `$HOME/.local/bin`; the wrapper checks that plus PATH), cds into
the repo, does `git pull --ff-only`, and runs `uv run pb alert`, exiting with
pb's exit code.

If you bootstrapped the checkout to a non-default directory (positional arg or
`PB_REPO_DIR`), `nightly-alert.sh` only honors the same override: prefix the
installed crontab command with `PB_REPO_DIR=<dir> ` or add a `PB_REPO_DIR=<dir>`
env line to the crontab, or the nightly run fails with "repo directory … does
not exist".

Design points, deliberately:

- **No `MAILTO`** in the crontab. Cron swallows the job's exit code anyway, so
  a MAILTO would be the only (and redundant) failure channel — the design puts
  observability in `pb history` instead.
- **Run outcomes are recorded by `pb` itself**: every non-dry-run `pb alert`
  appends one record (status `ok`/`error`) to the local history file. Verify
  the schedule is alive with:

```sh
uv run pb history
```

You should see one entry per night, newest first.

### The watchdog cron line

Cron swallows exit codes and there is no MAILTO, so a nightly job that stops
recording successes is invisible unless something else watches. That is what
`pb watchdog` is for: a second cron line, later in the night, that reads
`pb history` and sends one ntfy message (priority 4) when the newest
successful run is 3 or more days old — or when no successful run is recorded
at all. It catches the failure modes that leave the history quiet: repeated
price-fetch failures, corrupt alert state, a missing `ntfy_topic`, failed
deliveries — and failed `git pull`s too, because the watchdog line chains
with `;` on purpose: a broken pull (network, remote unavailable) must not
skip the watchdog, which reads the local history file and needs no fresh code. The
watchdog never appends to the history file itself: a self-recorded `ok`
entry would reset the last-successful-run clock and silence the watchdog
forever.

Two failure modes are out of reach by construction:

- **Bad config**: `ntfy_topic` lives inside the very config that failed to
  parse, so `pb watchdog` cannot load it and exits 1 without pinging. The
  failure is still recorded — every non-dry-run `pb alert` logs config
  failures as `status: error` history entries — but nothing pings. Check
  `pb history` after config changes.
- **A dead host**: if the watchdog cron line lives in the same container as
  the nightly job, it dies with it. Container death needs separate
  monitoring.

The crontab fragment ships the line commented out, at 22:30 UTC (after the
22:00 alert). `nightly-alert.sh` hardcodes `pb alert`, so the watchdog calls
`pb` directly — `git pull --ff-only;` (semicolon: pull failures must not
skip it), then uv from `$HOME/.local/bin` (assumes bootstrap.sh's default
install location; edit the line if uv lives elsewhere, since cron's PATH
does not include `~/.local/bin`). Treat this line as **required**, not
optional — it is the only external alert channel for pre-`pb` failures
(missing uv or repo, failed pull): uncomment it in `deploy/crontab.example`
*before* the `sed | crontab -` step above, or add it by hand:

```cron
30 22 * * * cd <repo-dir> && git pull --ff-only; $HOME/.local/bin/uv run pb watchdog
```

Verify it before trusting it: `uv run pb watchdog --dry-run` prints the
last-successful-run status and exactly what it would send (it sends nothing
and needs no `ntfy_topic`). Watchdog failures follow the same exit codes as
`pb alert`: `0` on any successful run, `1` config error, `2` notification
problem (missing `ntfy_topic` or failed delivery).

## 5. Serve the web UI (optional)

Optional companion to the nightly job: run `pb serve` as a long-running
process on the LXC and browse a web view of the portfolio.
Nothing in this section changes the nightly cron path — `pb alert` and the
watchdog keep running exactly as in §4, and the UI neither sends
notifications nor touches alert state. For the page tour and the full
feature list, see [docs/web-ui.md](web-ui.md); this section covers only the
homelab side.

**Security model, stated explicitly:** `pb serve` has **no authentication**.
It is safe only because it binds to `127.0.0.1` by default — nothing off the
machine can reach it. The unit below pins `--host 127.0.0.1` for exactly
that reason; do not bind a routable interface without an authenticating
front proxy. Loading a page never writes `portfolio.yaml`, the history file,
or the alert-state file — the only write a plain page load performs is
refreshing the price cache with fresh quotes.

Two explicit confirm actions **do** write `portfolio.yaml` (**Record
paycheck** and **Buy from cash → Confirm and record**), and they carry the
same absence of authentication as every other route. A routable bind would
therefore let anyone who can reach the port edit your config, not just read
it — which is why the unit pins `--host 127.0.0.1`.

### Run it as a systemd unit

`deploy/pb-serve.service` ships as a template with `<user>` placeholders.
Substitute it into a copy under `/etc/systemd/system/` — do **not** edit the
tracked file in place (same dirty-tracked-file reason as §4) — then enable
it, as root:

```sh
sed "s|<user>|pb|g" deploy/pb-serve.service | sudo tee /etc/systemd/system/pb-serve.service
sudo systemctl daemon-reload
sudo systemctl enable --now pb-serve
```

The unit runs `uv run pb serve --host 127.0.0.1 --port 8377` from the repo
checkout as the same unprivileged service user the cron job uses, with
`Restart=on-failure`. Logs go to the systemd journal (no extra setup):

```sh
journalctl -u pb-serve
```

If the checkout is not at `/home/<user>/portfolio_balancer` (see the
`PB_REPO_DIR` note in §4), edit `WorkingDirectory` and the `ExecStart` path
in your installed copy accordingly; the `uv` path assumes bootstrap.sh's
default install location (`$HOME/.local/bin`).

### Reach it from a laptop

From your laptop, tunnel the port and browse `http://127.0.0.1:8377`:

```sh
ssh -L 8377:127.0.0.1:8377 <user>@<lxc-host>
```

The tunnel keeps the localhost-only binding intact. One caveat: the runbook's
default LXC has no sshd (§2), so this command assumes you have given the
container an sshd (e.g. `apt install -y openssh-server` inside it, on the
homelab network only) or you tunnel through whatever access path you already
use to reach the container.

**Status — do not treat as verified:** the `ssh -L` reachability check on the
homelab box is still pending; the unit and the tunnel command above are
documented but not yet confirmed end-to-end on the real LXC (M12's done
criterion — UI reachable from the laptop and agreeing with the nightly cron's
view of the world — is unverified). Until that check runs, treat this
section as the intended setup.

## 6. Verification / done criteria

M8 is done when the job runs unattended and either alerts correctly for a week
or stays correctly quiet for a week. Concretely, check after several nights:

- `uv run pb history` shows a nightly record around 22:00 UTC (timestamp,
  per-asset weights and signed drift, cash share, and a `BREACH` marker on a
  breaching night; no record on a night at all means cron or the wrapper is
  broken). When a run looks wrong, check `status` in
  `~/.cache/portfolio_balancer/history.json` — the formatted history line does
  not print it.
- A manual `uv run pb alert --dry-run` shows sane per-asset decisions
  (drift values consistent with the price table).
- The watchdog cron line is installed and verified (`pb watchdog --dry-run`
  prints the last-successful-run status and what it would send). It is the
  only alert channel for failures that happen before `pb` runs — do not skip
  it.
- On a breaching night, the ntfy notification arrives (priority 3/4/5 scaled
  with the worst drift); on a quiet week, no notifications arrive and nothing
  looks wrong.

Dedupe note: a breaching asset alerts only on its first breach, then at most
once per 14 days, or early if drift grew ≥ 1 point — so a quiet week *with* a
breach is normal behavior, not a failure. `pb history` is the ground truth.

## 7. Troubleshooting

### `pb alert` exit codes

| Code | Meaning |
|---|---|
| `0` | Any successful run — no breach, breaches suppressed by dedupe, or an alert sent. |
| `1` | Config error, price error (a ticker has neither a fresh nor a cached price), or an alert-state file error. Reason on stderr. |
| `2` | A firing alert with no `ntfy_topic` configured, or the ntfy POST failed. |
| `3` | Never — `pb alert` never exits `3` (a fired or suppressed alert is a successful run). |

Because cron swallows exit codes, diagnose failures by re-running by hand
inside the repo and reading stderr, plus `uv run pb history` for the recorded
status of the last nightly run.

### `git pull --ff-only` failure under cron

The wrapper chains `git pull --ff-only && uv run pb alert`: if the pull fails,
`pb alert` does not run that night and the failure is invisible in cron's
output (no MAILTO). Typical cause: local divergence on the box — a local
commit or a locally-modified tracked file — which makes a fast-forward
impossible. The pull failing also usually means the network or the remote
broke. The failed pull leaves no history entry, so it surfaces as
a history gap — and once the gap reaches 3 days the watchdog line (§4) pings
ntfy, because it chains with `;` and still runs against the last-good
checkout. Fix by hand: `cd <repo-dir> && git pull --ff-only` (resolve
any divergence manually), verify `uv run pb alert --dry-run` works, and check
`pb history` the next morning for the restored nightly record.

### Stale price cache

Prices are cached in `~/.cache/portfolio_balancer/prices.json` (see
[docs/prices.md](prices.md)). If Yahoo fetches fail on a night, `pb alert`
falls back to the cached price and marks it `stale` — the run still succeeds
(exit `0`), but the drift report is computed on the last known prices. A
ticker with neither a fresh nor a cached price is a hard error (exit `1`,
recorded as `status: error` in history). Persistent staleness means the LXC
has lost outbound network to Yahoo — check connectivity from the container.

## 8. Teardown & recreate

The box is disposable: if the LXC is corrupted or you want to start clean,
destroy it on the Proxmox host and redo from step 1:

```sh
pct stop <CTID>
pct destroy <CTID> --purge
```

**State location (read this before destroying anything).** The repo checkout
itself is fully reconstructible (code from the public GitHub mirror;
`portfolio.yaml` is backed up on your workstation or the LXC and must be
copied out first). But pb's local
state lives in the **service user's home cache**, not the repo:

- `~/.cache/portfolio_balancer/alert_state.json` — alert-state records
  (`alerting.py`); drives the 14-day/+1-point dedupe. Losing it does **not**
  silently re-alert: a missing file is a loud exit-`1` error until you restore
  it or re-seed it with `pb alert state-create` (equivalent to `{}`; a
  re-seed makes every currently-breaching asset
  re-alert on the first night). Lifecycle: [alert-state.md](alert-state.md).
- `~/.cache/portfolio_balancer/history.json` — run history (`history.py`);
  loses your record of nightly runs.
- `~/.cache/portfolio_balancer/prices.json` — price cache (`state.py`);
  losing it only costs resilience to the first fetch failure after recreate.

Back up the state off the box before `pct destroy` if you care about
continuity — run from the Proxmox host, the step-2 `pct push` mechanism in
reverse:

```sh
pct pull <CTID> /home/pb/.cache/portfolio_balancer ./portfolio_balancer-state
pct pull <CTID> /home/pb/portfolio_balancer/portfolio.yaml ./
```

If your PVE version's `pct pull`/`pct push` handle only single files, stream
the cache directory through `pct exec` instead:
`pct exec <CTID> tar -C /home/pb/.cache -czf - portfolio_balancer > portfolio_balancer-state.tar.gz`
(restore into the recreated container by pushing the tarball in with
`pct push` and extracting with `tar -C /home/pb/.cache -xzf` inside it, and
use per-file `pct push` for `portfolio.yaml`).

Restore the state into the new container's service user home afterwards (again
via `pct push`), then re-run step 1 through step 4: the recreate is otherwise
the exact same runbook.
