#!/usr/bin/env python3
"""calc38.py: classic Lambda (Event Function) or Lambda Web Function, which costs less for YOUR API?

Plug in numbers from your own logs:
  classic REPORT line  -> --billed-ms (Billed Duration) and --classic-mb (Memory Size)
  your request timing  -> --cpu-ms (time spent computing, not waiting on a database, model or API)
  your traffic         -> --per-min (requests a minute)

AWS spread my fast requests over more environments than they needed (shop: 4, login: 3), so if you have
Web Function logs, pass --envs with what they show.

Examples (the three lanes from the video, Ohio Arm list prices, no free tier):
  python3 calc38.py --per-min 120  --billed-ms 3112 --cpu-ms 18.3 --web-mb 232 --per-env 9    # AI chat
  python3 calc38.py --per-min 1200 --billed-ms 12   --cpu-ms 3.3  --web-mb 411 --envs 4       # shop API
  python3 calc38.py --per-min 1200 --billed-ms 139  --cpu-ms 28.1 --web-mb 597 --envs 3       # login (scrypt)
  python3 calc38.py --per-min 0.143 --billed-ms 804 --cpu-ms 300  --web-mb 185                # one request every 7 min

The model is simple on purpose. It prices steady traffic. Each Web environment is billed for the memory it
actually uses for as long as it is up, plus its CPU time, plus $0.30 per million requests. A small amount of
idle CPU per environment-minute is included. When requests come more than --tail-min apart, every request
starts its own environment, which then stays up about --tail-min minutes. Prices are list prices for
us-east-2 / us-east-1 on Arm, read 2026-12-10 (https://aws.amazon.com/lambda/pricing/). Check them for your Region.
"""
import argparse, math

PRICE = {'web_cpu_s': 0.0000276944, 'web_gb_s': 0.0000036667, 'web_req': 0.30 / 1e6,
         'event_gb_s': 0.0000133334, 'event_req': 0.20 / 1e6}
FREE = {'event_req': 1_000_000, 'event_gb_s': 400_000}   # classic free tier a month; Web Functions list none
MONTH_MIN = 30 * 24 * 60


def money(x):
    return f'${x:,.2f}' if x >= 1 else f'${x:,.4f}'


def main():
    p = argparse.ArgumentParser(description=__doc__.split('\n\n')[0], formatter_class=argparse.RawDescriptionHelpFormatter,
                                epilog=__doc__.split('\n\n', 1)[1])
    p.add_argument('--per-min', type=float, required=True, help='requests a minute (steady)')
    p.add_argument('--billed-ms', type=float, required=True, help='classic Billed Duration per request, from your REPORT lines')
    p.add_argument('--classic-mb', type=float, default=512, help='classic memory setting (default 512)')
    p.add_argument('--cpu-ms', type=float, required=True, help='CPU time per request (the Web side bills only this)')
    p.add_argument('--duration-ms', type=float, help='how long a request is open on the Web side (default: --billed-ms)')
    p.add_argument('--web-mb', type=float, default=250, help='memory one Web environment actually uses (default 250)')
    p.add_argument('--per-env', type=float, default=4,
                   help='requests open at once on one Web environment (default 4; my runs saw 2 to 9, the limit is 64-128)')
    p.add_argument('--envs', type=int, help='Web environments your traffic really used (from the invokeSummary logs); overrides --per-env')
    p.add_argument('--idle-cpu-ms', type=float, default=100, help='CPU an environment uses each minute even idle (default 100; I saw 50-150)')
    p.add_argument('--tail-min', type=float, default=6, help='minutes an environment stays up after its last request (default 6)')
    p.add_argument('--free-tier', action='store_true', help='take the classic free tier off the monthly figure')
    a = p.parse_args()

    dur_ms = a.duration_ms or a.billed_ms
    per_s = a.per_min / 60

    # classic: memory setting x billed duration, plus the request fee
    c_req = a.classic_mb / 1024 * a.billed_ms / 1000 * PRICE['event_gb_s'] + PRICE['event_req']

    # Web
    gap_min = 1 / a.per_min if a.per_min else math.inf
    if gap_min > a.tail_min:          # quiet: every request gets its own environment for about tail-min minutes
        life_min = a.tail_min + dur_ms / 60000
        w_mem = a.web_mb / 1024 * life_min * 60 * PRICE['web_gb_s']
        w_cpu = (a.cpu_ms + a.idle_cpu_ms * life_min) / 1000 * PRICE['web_cpu_s']
        w_req = w_mem + w_cpu + PRICE['web_req']
        envs, mode = 1, f'quiet: requests {gap_min:.1f} min apart, so each one starts its own environment'
    else:
        open_at_once = per_s * dur_ms / 1000
        envs = a.envs or max(1, math.ceil(open_at_once / a.per_env))
        env_s_per_req = envs / per_s          # environment-seconds of rent each request carries
        w_mem = a.web_mb / 1024 * env_s_per_req * PRICE['web_gb_s']
        w_cpu = (a.cpu_ms + a.idle_cpu_ms * envs / a.per_min) / 1000 * PRICE['web_cpu_s']
        w_req = w_mem + w_cpu + PRICE['web_req']
        mode = (f'steady: about {open_at_once:.1f} open at once on {envs} environment(s)' if a.envs else
                f'steady: about {open_at_once:.1f} open at once, so {envs} environment(s) at {a.per_env:g} each')

    month_n = a.per_min * MONTH_MIN
    c_month = c_req * month_n
    if a.free_tier:
        gb_s = a.classic_mb / 1024 * a.billed_ms / 1000 * month_n
        c_month = (max(0, gb_s - FREE['event_gb_s']) * PRICE['event_gb_s']
                   + max(0, month_n - FREE['event_req']) * PRICE['event_req'])
    w_month = w_req * month_n
    busy = a.cpu_ms / dur_ms if dur_ms else 0

    print(f'{mode}; CPU is {busy:.1%} of each request\'s time')
    print(f'                 per million requests   a month at {a.per_min:g}/min ({month_n:,.0f} requests)')
    print(f'classic Lambda   {money(c_req * 1e6):>20}   {money(c_month):>12}' + ('  (after free tier)' if a.free_tier else ''))
    print(f'Web Function     {money(w_req * 1e6):>20}   {money(w_month):>12}')
    print(f'  Web split: memory {w_mem / w_req:.0%}, CPU {w_cpu / w_req:.0%}, requests {PRICE["web_req"] / w_req:.0%}')
    r = w_req / c_req
    print(f'Web costs {r:.2f}x classic: ' + (f'about {1 / r:.1f} times cheaper, worth a look.' if r < 1
                                              else f'{r:.1f} times more, stay on classic.'))
    if c_req * 1e6 < 0.30:
        print('Your classic cost is under 30 cents per million. Web\'s request fee alone is 30 cents per million.')


if __name__ == '__main__':
    main()
