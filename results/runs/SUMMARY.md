# Week 38 runs: classic Lambda (A) vs Lambda Web Function (B)

2026-12-10T18:13:54.808Z · us-east-2 · Arm · list prices, no free tier · medians across runs · metered total $0.356

## chat (3 runs, 120/min for 10 min)

| | AWS's maths | A classic (measured) | B Web (measured) |
|---|---|---|---|
| per 1,000 requests | $0.0202 vs $0.0068 | $0.0209 | $0.0015 ($0.0067 if 2 GB) |
| median / p95 time | | 3,426 ms / 3,676 ms | 3,412 ms / 3,606 ms |
| requests (logs) | | 1,173 | 1,172 |
| errors 5xx / 429 | | 0 / 0 | 0 / 0 |
| shape | | billed 3,112 ms/req, 5 cold starts, peak 8 | 1 envs, peak 9/env, CPU 18.3 ms/req, 232 MB used |
| B's bill split | | | CPU 34%, memory 45%, requests 20%; memory after traffic 36% |

**B costs 0.07x A** (B (Web) cheaper). AWS's own example (LLM streaming endpoint) says Web/classic = 0.336x.
Stand-in model (not in either bill): $0.0022 a run.

## shop (3 runs, 1200/min for 10 min)

| | AWS's maths | A classic (measured) | B Web (measured) |
|---|---|---|---|
| per 1,000 requests | $0.0010 vs $0.0020 | $0.0003 | $0.0007 ($0.0019 if 2 GB) |
| median / p95 time | | 334 ms / 1,200 ms | 320 ms / 1,186 ms |
| requests (logs) | | 11,693 | 11,730 |
| errors 5xx / 429 | | 0 / 0 | 0 / 0 |
| shape | | billed 12 ms/req, 3 cold starts, peak 4 | 4 envs, peak 2/env, CPU 3.3 ms/req, 411 MB used |
| B's bill split | | | CPU 14%, memory 41%, requests 45%; memory after traffic 39% |

**B costs 2.41x A** (A (classic) cheaper). AWS's own example (I/O-heavy API backend) says Web/classic = 2.015x.

## login (3 runs, 1200/min for 10 min)

| | AWS's maths | A classic (measured) | B Web (measured) |
|---|---|---|---|
| per 1,000 requests | $0.0003 vs $0.0006 | $0.0011 | $0.0014 ($0.0023 if 2 GB) |
| median / p95 time | | 427 ms / 489 ms | 321 ms / 365 ms |
| requests (logs) | | 11,729 | 11,729 |
| errors 5xx / 429 | | 0 / 0 | 0 / 0 |
| shape | | billed 139 ms/req, 3 cold starts, peak 5 | 3 envs, peak 3/env, CPU 28.1 ms/req, 597 MB used |
| B's bill split | | | CPU 56%, memory 23%, requests 21%; memory after traffic 41% |

**B costs 1.24x A** (A (classic) cheaper). AWS's own example (Authorization middleware) says Web/classic = 2.201x.

## quiet (1 run, one request every 7 min for 60 min)

| | AWS's maths | A classic (measured) | B Web (measured) |
|---|---|---|---|
| per 1,000 requests | - vs - | $0.0056 | $0.2664 ($2.7168 if 2 GB) |
| median / p95 time | | 1,286 ms / 1,422 ms | 918 ms / 1,078 ms |
| requests (logs) | | 9 | 9 |
| errors 5xx / 429 | | 0 / 0 | 0 / 0 |
| shape | | billed 804 ms/req, 9 cold starts, peak 1 | 9 envs, peak 1/env, CPU 1,079.4 ms/req, 185 MB used |
| B's bill split | | | CPU 11%, memory 89%, requests 0%; memory after traffic 5% |

**B costs 47.89x A** (A (classic) cheaper). AWS's own example (-) says Web/classic = -x.
