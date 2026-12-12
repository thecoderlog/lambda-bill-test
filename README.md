# lambda-bill-test

One small API, built twice by Claude Code and deployed on AWS twice: once as a classic Lambda (an Event Function) and once as a Lambda Web Function. Then the same traffic goes to both, and each side's bill is read from AWS's own logs and checked against the real bill.

AWS's product page for Web Functions says: "Billed per ms of active compute. I/O wait is not billed." A post on AWS's Builder Center is titled "You don't pay for the wait". Web Functions also charge for the memory an environment uses for as long as it is up, idle time included, and $0.30 per million requests against classic Lambda's $0.20. This kit measures which of those wins for three kinds of request.

Video: Does AWS Lambda's New Billing Really Cut Your Bill? I Tested It. (The Coderlog, YouTube)

## What I got

10 December 2026, us-east-2 (Ohio), Arm, Node.js 26, an AWS account on the Free plan. Each lane ran 10 minutes, 3 times, against both sides at once. Cost is per 1,000 requests at list price with no free tier, median of the 3 runs.

| request | AWS's own maths (Web vs classic) | classic Lambda, 512 MB | Web Function | Web vs classic |
|---|---|---|---|---|
| AI chat (streams for about 3 s) | about 3x cheaper | $0.0209 | $0.0015 | 14 times cheaper |
| shop API on DynamoDB | about 2x more | $0.00028 | $0.00067 | 2.4 times more |
| login (scrypt) | about 2.2x more | $0.00113 | $0.00140 | 1.24 times more |
| quiet hour, 1 request every 7 min | not priced | $0.00005 for the hour | $0.0024 for the hour | 48 times more |

"AWS's own maths" is AWS's four Web Function pricing examples, priced again as Event Functions by the Builder Center post above. Full tables: `results/runs/SUMMARY.md`.

On the real bill (Cost and Usage Report, read 11 December): the classic side cost $0.00, because its free tier covered it. The Web side was charged about $0.09, and AWS credit paid it. The Web Function memory on the bill is what the app used (about 150 to 600 MB), not the 2 GB an environment has. The CUR matched the log meter within 0.1% for CPU and within 5% for memory (the meter is a little high).

What decided each lane:

- AI chat: a chat used 18 ms of CPU out of about 3.1 s, and one Web environment carried every chat of a run, 8 to 10 at once, in about 232 MB. The classic side billed the whole 3.1 s at 512 MB, within 4% of AWS's own Event maths. My stand-in model only streams words, so the chat does almost no work. At AWS's assumed 200 ms of CPU a chat, Web comes out about 3.2 times cheaper, close to AWS's figure.
- Shop API: a classic request billed about 12 ms, so the whole classic cost was about $0.28 per million. Web's request fee alone is $0.30 per million. AWS also spread these fast requests over 4 environments, each with 1 or 2 at once.
- Login: classic Lambda gets CPU in proportion to memory (one vCPU at 1,769 MB), so at 512 MB a login billed 139 ms. A Web environment has 2 vCPUs and did the same work in 28 ms of CPU. Web was also faster (median 321 ms against 427 ms, both including the trip from India to Ohio). It still cost a quarter more.
- Quiet hour: every request started its own Web environment, which stayed up about 6 minutes, used a little CPU each idle minute and kept billing memory.

Claude Code (Opus 5.5, medium effort) built the Web version from `spec/SPEC.md` in 3.5 minutes and ported it to classic Lambda in 1.8 minutes. Both passed all 22 checks on AWS on the first try. The port added 238 lines (`lambda.js`, an adapter that passes each event to the same Express app, plus its test) and changed none of the app's code: `results/build/diff.patch`.

## Is Web cheaper for your API?

`calc38.py` takes numbers from your own logs and prices both sides at list price:

```
python3 calc38.py --per-min 120 --billed-ms 3112 --cpu-ms 18.3 --web-mb 232 --per-env 9
```

- `--billed-ms`: Billed Duration from your classic REPORT lines, and `--classic-mb` your memory setting (512 by default).
- `--cpu-ms`: CPU time per request. The Web side bills only this, plus memory and requests.
- `--per-min`: your traffic.
- `--web-mb` and `--envs` (or `--per-env`): from a Web Function's `platform.invokeSummary` log lines if you have them. AWS put my fast requests on more environments than they needed, so the default guess can be low.

It prices steady traffic and leaves out the 5 to 6 minutes an environment stays up after the last request. That tail was 36 to 41% of Web's memory cost in my 10-minute runs, which is why the chat lane reads 16.8 times cheaper in the calculator and 14 in the runs. The other lanes land within a few percent of what I measured. `python3 calc38.py -h` lists every option.

## How it works

- `spec/SPEC.md`: the API. Express on Node.js 26 with three routes: `POST /chat` streams an answer from a slow model, a shop API (search, product, place order, get order, a customer's orders) on one DynamoDB table, and `POST /login`, which checks a scrypt hash.
- `model/`: the stand-in "AI model", a Web Function that streams words over about 3 seconds. No real model or tokens, and its cost is in neither side's numbers.
- Side A (teal in the video): classic Lambda `lwf38-event`, 512 MB, Arm, a Function URL with response streaming. Side B (purple): Web Function `lwf38-web`, deployed with `lambda-web` in boto3 1.44.22.
- `load/lane.js`: k6. Chat at 120 a minute, shop and login at 1,200 a minute, the same rate to both sides at the same moment. Classic Lambda on a new account runs only 10 at once, so the rates stay under that.
- After each run the kit waits until the Web environments spin down (about 6 minutes), so each run's bill holds its own idle tail.
- Metering: classic from each request's REPORT line (billed duration × memory + requests); Web from `platform.invokeSummary` and `platform.invokeReport` (CPU seconds, memory used × lifetime, requests). Then `bill` reads Cost Explorer and the CUR export the next day.

## Run it

You need a Mac or Linux box, Python 3, k6 (`brew install k6`), an AWS account where you can make an IAM user, and a Claude sign-in for the builds. All the test traffic came to about $0.21 at list price. The kit stops before a run once its metered cost passes $3. New results go to `out/`, or to `W38_OUT`.

1. IAM, once: `iam/PROMPT-iam-setup.md` is the step-by-step I used. It makes user `lwf38-agent` (`iam/lwf38-agent-policy.json`, limited to `lwf38-*` in us-east-2) and the functions' role `lwf38-fn-role`. Download the user's access key CSV and run `python3 iam/keys-from-csv.py` (it finds the CSV in ~/Downloads); the keys go to `~/.config/coderlog/w38/`.
2. For `bill`, turn on a CUR 2.0 export with resource ids and set `W38_CUR_BUCKET` to its bucket.
3. Then:

```
bash w38.sh venv          # .venv with boto3 1.44.22 (the first with lambda-web), certifi, pyarrow
bash w38.sh setup         # Claude Code for the builds, k6, the AWS profile, the quotas, your Claude sign-in
bash w38.sh up            # table lwf38-shop (filled), the code bucket and the stand-in model (creates things on AWS)
bash w38.sh build         # Claude Code builds the Web version, then ports a copy to classic; both deployed + checked
bash w38.sh probe         # 2 minutes per lane on both sides, metered
bash w38.sh runs          # 3 lanes x 3 runs x 10 min on both sides, plus the quiet hour (about 2.5 hours)
bash w38.sh summary       # out/runs/SUMMARY.md
bash w38.sh bill          # the next day: Cost Explorer + CUR lines
bash w38.sh down --yes    # delete the functions, the table and the code bucket
```

`W38_OUT=results bash w38.sh summary` rebuilds my `SUMMARY.md` from my runs. The builds use their own Claude Code install and config folder, so your own settings aren't touched, and they stop when any `/usage` bar reaches 92%.

## What's here

- `lwf38.py`, `w38.sh`: the kit. `extract38.py`, `logline38.py`, `curlines38.py`: what I used to pull numbers and log lines for the video.
- `calc38.py`: the calculator.
- `spec/`: the spec and the prompts Claude Code got (`PROMPT-web.md`, `PROMPT-event.md`, `PROMPT-fix.md`).
- `builds/web`, `builds/event`: the two apps as Claude Code left them.
- `model/`, `data/gen38.py`, `load/`, `iam/`, `fake/` (stand-ins for AWS, Claude and k6 so the kit can be tested offline), `vendor/` (pyte and wcwidth, MIT, for reading the `/usage` screen).
- `results/runs/`: every run (`run.json` with both meters, k6 summaries) and `SUMMARY.md`. `results/bill/`: the Cost Explorer and CUR lines. `results/build/`: build times, turns and the diff.

It's one API on one account, three lanes at one traffic level, 10 December 2026. At real scale, with dozens of chats on one environment, I'd expect Web to get cheaper still for the chat lane, but I haven't measured it.

## Links

- Product page: https://aws.amazon.com/lambda/lambda-web-functions/
- Pricing: https://aws.amazon.com/lambda/pricing/
- Launch post: https://aws.amazon.com/blogs/aws/announcing-aws-lambda-web-functions-for-fast-consistent-web-app-performance-anywhere/
- Builder Center, "You don't pay for the wait": https://builder.aws.com/content/3KVvIb9GOBUUwLwDHQiiLSgkPZo/you-dont-pay-for-the-wait-lambda-web-functions-for-ai
- Environment lifecycle: https://docs.aws.amazon.com/lambda/latest/dg/web-functions-env-lifecycle.html
- Classic Lambda memory and CPU: https://docs.aws.amazon.com/lambda/latest/dg/configuration-memory.html
- The shop API and k6 mix come from https://github.com/thecoderlog/agent-load-test

MIT licence (`LICENSE`).
