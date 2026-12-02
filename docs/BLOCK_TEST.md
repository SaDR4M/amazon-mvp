# Block probe — measuring Amazon limits per proxy

`scripts/block_probe.py` is an opt-in experiment. It deliberately drives one
local proxy until Amazon blocks it, then probes until the block clears.

**This triggers blocking.** Use a dedicated egress, not the one serving live
traffic. The probe does not update the service's cooldown or usage counters.

## Run

```bash
cd /home/dante/Desktop/amazon-ae-mvp

.venv/bin/python scripts/block_probe.py \
  --egress proxy \
  --start-delay 300 \
  --interval 120 \
  --max-requests 6 \
  --release \
  --release-initial-delay 30 \
  --release-interval 60 \
  --max-wait 3600 \
  --yes
```

For a no-release threshold test:

```bash
.venv/bin/python scripts/block_probe.py \
  --egress proxy \
  --start-delay 300 \
  --interval 60 \
  --max-requests 10 \
  --no-release \
  --yes
```

Results:

- PostgreSQL: `block_probe_runs` and `block_probe_attempts` tables
- JSON: `data/block_probe/<run-id>.json` and `latest.json`
- UI: **Block lab** section on `http://127.0.0.1:3000`

## What is measured

| Field | Meaning |
|---|---|
| `successes_before_block` | Number of valid product pages before the first block |
| `attempts_before_block` | All threshold attempts including the blocking one |
| `first_block_at` | Timestamp of the block response |
| `released_at` | First successful response after the block |
| `block_duration_s` | `released_at - first_block_at` |
| `block_reason` | HTTP status and block marker |
| per-attempt `classification` | `success`, `blocked`, `error`, `not_found`, `invalid_page` |

The threshold phase rotates through multiple product ASINs. The release phase
uses a fresh cookie jar for every probe so it measures the IP/session recovery,
not a stale blocked cookie.

## Test matrix

Run each interval from a quiet egress, with a long start delay (5–15 minutes):

| Interval | What it tells you |
|---|---|
| 120 s | Sustainable low-rate interval |
| 60 s | Medium-rate limit |
| 30 s | Aggressive limit |
| 10 s | Burst limit; usually blocks quickly |

Do not run the matrix back-to-back on one proxy. A block or rate-limit window
from the previous run can contaminate the next one. Wait for a confirmed release
and then add a quiet period before the next run.

## Observed results

Initial run on `proxy` (formerly `local-xray`, `socks5h://127.0.0.1:10808`, exit IPv6
`2604:a00:50:1dc:3e::1`), November 11 2026 UTC:

| Run | Start delay | Interval | Products | Result | Block duration |
|---|---|---|---|---|---|
| 1 | none | 10 s | rotating | blocked on request #1 | 61.3 s |
| 2 | none | 10 s | rotating | blocked on request #1 | 63.0 s |
| 3 | 300 s | 120 s | 6 different ASINs | **6/6 success, no block** | — |
| 4 | 300 s | 60 s | 10 rotating ASINs | **10/10 success, no block** | — |
| 5 | 300 s | 10 s | rotating | blocked on request #1 | 92.6 s |

Interpretation so far:

- **60-second spacing passed 10/10 requests** after a 5-minute quiet period,
  including repeated ASINs later in the sequence. This is the current default.
- **2-minute spacing passed 6/6** across different products.
- The **10-second run still blocked on request #1 even after a 5-minute quiet
  period**, then released after **92.6 s**. That means the block was already
  active on the shared exit IP (or triggered independently of our interval), not
  simply caused by 10-second spacing.
- Earlier immediate blocks cleared at **~61–63 s**; this one at **~93 s**.
  The block is short and clears with a fresh session, so it behaves like a
  rate/IP-level soft block.
- Because the VPN exit may be shared, the trigger is not a clean per-client
  request count. Another user or process on the same exit IP can put it into a
  blocked state before your first request.
- **Practical policy:** use **120 s per real exit IP** with jitter, 150
  requests/day per IP, and rotate on a block. The one-hour stress test at
  60 s/port showed only ~51% success; the service now uses the 120 s per-IP
  default, exponential cooldown and retirement.
- **Shared ports are not shared IPs:** always group proxies by their real exit
  IP before applying a rate limit. Two local ports can have different server
  addresses but the same public exit IP (and vice versa).

## Interpreting results

- A block on the **first** attempt usually means the proxy is already inside a
  rate-limit window from earlier traffic, or the IP is flagged.
- A short block (~60 s) that clears on the first release probe may be a
  rate-limit/soft block, not a long IP ban.
- A block that persists for tens of minutes is closer to an IP-level block.
- Results are per egress IP, not universal. A different VPN server, residential
  IP, or marketplace can have a very different threshold.
- The probe uses system `curl` and the same headers as the service. The service's
  120 s default gap may still be conservative or aggressive for a given exit IP; use this data to set
  `min_gap_seconds` in `config/egresses.yaml`.
