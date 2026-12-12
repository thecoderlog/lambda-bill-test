#!/usr/bin/env python3
# Week 38 stage 04: fetch the real CloudWatch log lines the scene shows (setup.logs, setup.summary, wrap.first).
# Reads only (filter_log_events), with the kit's own profile; writes masked lines to ../captures/logs/.
# Run on the Mac: cd .../04_scene/runs && .venv/bin/python logline38.py
import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lwf38 as K

OUT = os.path.join(K.CAPTURES, 'logs')
os.makedirs(OUT, exist_ok=True)


def run_window(rid):
    d = json.load(open(os.path.join(K.CAPTURES, 'runs', rid, 'run.json')))
    return int(d['t0'] * 1000), int(d['t1'] * 1000)


def grab(group, start, end, want, n=3):
    logs = K.client('logs')
    out, tok = [], None
    while len(out) < n:
        kw = {'logGroupName': group, 'startTime': start + 120000, 'endTime': end, 'limit': 500}
        if tok:
            kw['nextToken'] = tok
        r = logs.filter_log_events(**kw)
        for e in r.get('events', []):
            m = e.get('message', '').strip()
            if want(m):
                out.append({'ts': e['timestamp'], 'stream': K.mask(e.get('logStreamName', '')), 'message': K.mask(m)})
                if len(out) >= n:
                    break
        tok = r.get('nextToken')
        if not tok:
            break
    return out


res = {}
for rid in ('chat-1', 'shop-1'):
    s, e = run_window(rid)
    res[f'{rid}.report'] = grab('/aws/lambda/lwf38-event', s, e, lambda m: m.startswith('REPORT '))
    res[f'{rid}.summary'] = grab('/aws/lambda/web/lwf38-web', s, e, lambda m: '"platform.invokeSummary"' in m)
json.dump(res, open(os.path.join(OUT, 'loglines.json'), 'w'), indent=1)
for k, v in res.items():
    print(k, len(v), (v[0]['message'][:160] if v else '(none)'))
print('wrote', os.path.join(OUT, 'loglines.json'))
