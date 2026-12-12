# Web UI (`pb serve`)

A read-only local web view over the same engine the CLI uses: same config
parser, same price cache, same drift math (`drift.py`), same rebalance planner
(`rebalance.py`), same alert-state verdicts (`alerting.py`). No new math —
every number on a page is produced by the functions `pb check`, `pb plan`, and
`pb alert` call.

## Starting it

```sh
uv run pb serve                 # binds 127.0.0.1:8377
uv run pb serve --port 9000     # different port
uv run pb serve --config ~/my-portfolio.yaml
```

If the port is already in use, `pb serve` prints
`error: cannot serve on <host>:<port> — address already in use` and exits `1`.
Note the trial bind catches **any** `OSError`, so this message is also printed
for other bind failures — e.g. a privileged port (needs root, `EACCES`) or an
unresolvable `--host` — and can be misleading when the cause is not a busy port.

## Security model

**There is no authentication.** The security model is that the server binds to
`127.0.0.1` only, so nothing outside the machine can reach it. Overriding
`--host` (e.g. `--host 0.0.0.0`) exposes the UI to the network **at your own
risk** — anyone who can reach the port can read your portfolio and trigger
price fetches. Do not do that without a front proxy that authenticates.

## Reaching it from another machine (SSH tunnel)

Run the server on the homelab box, then from your laptop:

```sh
ssh -L 8377:127.0.0.1:8377 <user>@<lxc-host>
```

and browse `http://127.0.0.1:8377` on the laptop. The tunnel keeps the
localhost-only binding intact.

## Troubleshooting: another device on the LAN cannot reach it

`pb serve` binds `127.0.0.1` by default, so only the server machine itself can
reach it. If another device on the LAN gets no response:

1. **Rebind to the network.** Start the server with `--host 0.0.0.0` (or the
   server's LAN IP) instead of the `127.0.0.1` default:
   `uv run pb serve --host 0.0.0.0`.
2. **Use the right URL.** From the other device, browse
   `http://<server LAN IP>:<port>` — port 8377 unless you passed `--port`.
3. **Check the firewall and subnet.** On the server, `nft list ruleset` or
   `iptables -L` should show no rule blocking the port; both devices must be
   on the same LAN/subnet.
4. **Quick server-side check.** On the server itself:
   `curl http://<server LAN IP>:<port>/` — if that works but the other device
   still cannot connect, the problem is between the devices (firewall, subnet,
   VLAN).
5. **Remember the exposure.** There is no authentication: binding beyond
   localhost exposes the UI to anyone who can reach the port, at your own risk
   (see Security model above).

## Page tour

| Page | What it shows |
|---|---|
| **Dashboard** (`/`) | Invested value (parked cash excluded — shown as its own figure), per-asset effective weight vs. target, signed drift points, and a breach marker when absolute drift is ≥ `drift_threshold_points`. A STALE badge appears when any price came from the cache instead of a live fetch. |
| **Plan** (`/plan`) | The same two-line contribution guidance `pb plan` prints: dollars into each underweight to restore targets, plus the pro-rata split of the remainder. |
| **Paycheck** (`/paycheck`) | Enter a paycheck amount to recompute the plan against that income (the same math as `pb plan --income X`). The result is shown in the page only — nothing is persisted. |
| **Alerts** (`/alerts`) | One row per asset: current drift, the alert-state record (when it last alerted), and the live `should_alert` verdict with its reason — the dry-run story, the same one `pb alert --dry-run` tells. |
| **History** (`/history`) | The last 20 runs from the local history file, newest first, with BREACH markers; the same data `pb history` reads. |

## Paycheck form behavior

- **Server-side validation**: the server rejects an income that is `<= 0` **or
  non-finite** (`nan`/`Infinity`) with the form error
  `Enter a positive income amount` (HTTP 200, no plan). The form's `min="0"`
  attribute is client-side only — the server check is the real gate.
- **No repopulation**: on a validation failure the paycheck page is
  re-rendered with the error in the result area, but the income input is
  deliberately **not** repopulated (the POST context carries
  `submitted_income` per the web contract, but `paycheck.html` never renders
  it) — retype the amount.
- **Server errors and htmx**: if the POST hits a server-error path (bad
  config, or no price available), the server answers HTTP 500 with the error
  message. htmx (vendored 1.9.12) does not swap 4xx/5xx responses by default,
  so the paycheck area can appear unresponsive after such a POST; reload the
  page to see the error.

## What it does NOT do

- **No writes** to `portfolio.yaml`, the history file, or the alert-state
  file. The only write any request performs is refreshing the price cache with
  fresh quotes.
- **No trading, no notifications, no cron changes.** The nightly `pb alert`
  cron path is untouched and continues to run independently.
- **No accounts, sessions, or auth.** See the security model above.
