# Web UI (`pb serve`)

A local web view over the same engine the CLI uses: same config parser, same
price cache, same drift math (`drift.py`), same rebalance planner
(`rebalance.py`), same alert-state verdicts (`alerting.py`). No new math —
every number on a page is produced by the functions `pb check`, `pb plan`, and
`pb alert` call.

Reading is the default and most of the UI is read-only, but two explicit
confirm actions **do** write `portfolio.yaml` (**Record paycheck** and
**Buy from cash → Confirm and record**); see
[Contribution and record forms](#contribution-and-record-forms-paycheck) and
[Buy from cash](#buy-from-cash-plan). Refreshing the local price cache with
fresh quotes is the only write a plain page load performs.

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
risk** — anyone who can reach the port can read your portfolio, trigger price
fetches, and (since the buy/record forms) edit `portfolio.yaml`. Do not do
that without a front proxy that authenticates.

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
| **Plan** (`/plan`) | The same two-line contribution guidance `pb plan` prints: dollars into each underweight to restore targets, plus the pro-rata split of the remainder. Below it, a **Buy from cash** form (see below). |
| **Paycheck** (`/paycheck`) | Three forms: enter a paycheck amount to recompute the plan against that income (the same math as `pb plan --income X`), plan an exact contribution amount you type, or **record** a paycheck into `portfolio.yaml`. Only the third writes. |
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

## Contribution and record forms (`/paycheck`)

- **Plan this contribution** (`POST /plan/contribution`, field `amount`)
  deploys exactly the dollars you enter, ignoring the configured
  `contribution` / `percent_of_income` model — useful when this cycle's
  paycheck is not the usual size. Same validation as the income form
  (`Enter a positive contribution amount` on a non-positive or non-finite
  value). Writes nothing.
- **Record paycheck** (`POST /paycheck/record`, field `income`) is the web
  counterpart of `pb paycheck` plus its "set income?" prompt: it rewrites the
  `income:` line to the entered amount and adds that amount to the `cash:`
  line, then renders the plan for the result. Both edits are optional in the
  file's shape, so a config with no `income:` line (fixed-contribution
  configs) or no `cash:` line gets a warning beside the plan instead of a
  failed request. The plan is never blocked by a failed write.

## Buy from cash (`/plan`)

Two steps, because the second one edits your config:

1. **Preview** (`POST /plan/buy`, fields `ticker` + `amount`) — pick a target
   ticker and a dollar amount. The page shows the resolved price, the share
   count (`amount / price`), and the cash balance before → after. When the
   amount exceeds the cash on file a warning says confirming would be
   rejected. Nothing is written.
2. **Confirm** (`POST /plan/buy/confirm`, same fields) — records the purchase
   through `record.py`'s line editor: the ticker's position line grows by the
   shares (3 decimals) and the `cash:` line shrinks by the dollars. Comments
   and layout survive. A purchase that would drive cash negative is refused
   with the editor's message and the file is left untouched. The page then
   re-renders the contribution plan and guidance from the new position.

These are the only routes that write `portfolio.yaml`, and they are
unauthenticated like every other route — see the security model above.

Each write is **atomic and leaves a rolling backup** (details in
[`pb buy`](cli.md#pb-buy)): the new contents are fsynced into a temp file in the
same directory and `os.replace`d over the config, with the previous contents copied
to `portfolio.yaml.bak` first. Validation runs before any writing, so a refused
purchase or an unsaveable paycheck never touches the config or the backup. That is
also the answer to "what if the nightly `pb alert` is reading the file while a
browser writes it": `os.replace` is atomic, so the reader sees the old file or the
new one, never a half-written one.

## What it does NOT do

- **No writes** to the history file or the alert-state file. A read request's
  only write is refreshing the price cache with fresh quotes; `portfolio.yaml`
  is written only by the two explicit confirm actions above (**Record
  paycheck**, **Confirm and record**), never by a page load.
- **No trading, no notifications, no cron changes.** The nightly `pb alert`
  cron path is untouched and continues to run independently. Recording a buy
  edits the config; it does not place an order anywhere.
- **No accounts, sessions, or auth.** See the security model above.
