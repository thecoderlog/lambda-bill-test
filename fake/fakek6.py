#!/usr/bin/env python3
"""fakek6.py: a stand-in for `k6 run ... load/lane.js` in cloud tests of lwf38.py only (no k6 in the cloud).

Reads the same -e settings as lane.js, sends the lane's requests at PER_MIN x W38_FAKE_RATE (0.05) a minute for
DURATION, and writes a summary with k6's JSON shape (metrics.<name>.values) to SUMMARY.
"""
import http.client, json, os, random, statistics, sys, threading, time, urllib.parse

if sys.argv[1:2] == ['inspect']:
    print('{}')
    sys.exit(0)
if sys.argv[1:2] == ['version']:
    print('k6 v2.4.0 (fake for cloud tests)')
    sys.exit(0)
E = {}
a = sys.argv[1:]
for i, x in enumerate(a):
    if x == '-e':
        k, _, v = a[i + 1].partition('=')
        E[k] = v
LANE, TARGET, KEY = E.get('LANE', 'shop'), E['TARGET'].rstrip('/'), E.get('KEY', '')
SCALE = float(os.environ.get('W38_FAKE_RATE', '0.05'))
dur = E.get('DURATION', '60s')
DUR = float(dur[:-1]) * (60 if dur.endswith('m') else 1)
QMIN = float(E.get('QUIET_MIN', '7'))
per_s = 1 / (QMIN * 60) if LANE == 'quiet' else float(E.get('PER_MIN', '60')) / 60 * SCALE
CATS = ['kitchen', 'dining', 'bath', 'bedroom', 'living', 'garden', 'office', 'kids', 'lighting', 'storage', 'decor', 'textiles']
res, lock = [], threading.Lock()


def pad(n):
    return f'P{n:06d}'


def popular():
    return min(2000, int(2000 * random.random() ** 2.2) + 1)


def req(method, path, body=None):
    u = urllib.parse.urlsplit(TARGET)
    c = http.client.HTTPConnection(u.netloc, timeout=20)
    h = {'x-lwf38-key': KEY}
    if body is not None:
        h['content-type'] = 'application/json'
        body = json.dumps(body)
    t0 = time.time()
    try:
        c.request(method, path, body=body, headers=h)
        r = c.getresponse()
        tw = time.time() - t0
        data = r.read()
        st = r.status
    except Exception:  # noqa: BLE001
        tw, data, st = time.time() - t0, b'', 0
    t = time.time() - t0
    toks = data.count(b'data: {') if LANE == 'chat' else None
    ok = {'chat': st == 200 and (toks or 0) >= 50, 'login': st in (200, 401), 'shop': st in (200, 201),
          'quiet': st == 200}[LANE]
    with lock:
        res.append({'st': st, 'd': t * 1000, 'w': tw * 1000, 'ok': ok, 'tok': toks})


def one():
    if LANE == 'chat':
        req('POST', '/chat', {'message': f'How much does waiting cost? ({random.randint(1, 10**6)})'})
    elif LANE == 'login':
        n = random.randint(1, 200)
        req('POST', '/login', {'username': f'user{n:04d}', 'password': f'pass-{n}-lwf38' if random.random() < 0.9 else 'x'})
    elif LANE == 'quiet':
        req('GET', f'/products/{pad(popular())}')
    else:
        x = random.random() * 100
        if x < 20:
            req('GET', f'/products?category={random.choice(CATS)}&limit=20')
        elif x < 55:
            req('GET', f'/products/{pad(popular())}')
        elif x < 65:
            req('GET', f'/orders/O{random.randint(1, 20000):06d}')
        elif x < 85:
            req('POST', '/orders', {'customer_id': random.randint(1, 1000), 'lines': [{'sku': pad(popular()), 'qty': 1}]})
        else:
            req('GET', f'/customers/{random.randint(1, 1000)}/orders?limit=20')


t0 = time.time()
th = []
i = 0
while True:
    at = t0 + i / per_s
    if at >= t0 + DUR:
        break
    while time.time() < at:
        time.sleep(min(0.05, at - time.time()))
    t = threading.Thread(target=one, daemon=True)
    t.start()
    th.append(t)
    i += 1
for t in th:
    t.join(30)
wall = time.time() - t0


def trend(xs):
    xs = sorted(xs) or [0]
    n = len(xs)
    return {'avg': statistics.mean(xs), 'med': statistics.median(xs), 'p(95)': xs[min(n - 1, int(n * 0.95))],
            'p(99)': xs[min(n - 1, int(n * 0.99))], 'max': xs[-1], 'count': n}


def cnt(f):
    return {'values': {'count': sum(1 for r in res if f(r))}}


m = {'http_reqs': {'values': {'count': len(res), 'rate': len(res) / wall}},
     'http_req_duration': {'values': trend([r['d'] for r in res])},
     'http_req_waiting': {'values': trend([r['w'] for r in res])},
     'checks': {'values': {'rate': sum(r['ok'] for r in res) / max(1, len(res))}},
     'status_2xx': cnt(lambda r: 200 <= r['st'] < 300), 'status_429': cnt(lambda r: r['st'] == 429),
     'status_5xx': cnt(lambda r: r['st'] >= 500), 'status_0': cnt(lambda r: r['st'] == 0),
     'status_4xx_other': cnt(lambda r: 400 <= r['st'] < 500 and r['st'] != 429)}
if LANE == 'chat':
    m['chat_tokens'] = {'values': trend([r['tok'] or 0 for r in res])}
if E.get('SUMMARY'):
    json.dump({'metrics': m, 'state': {'testRunDurationMs': wall * 1000}}, open(E['SUMMARY'], 'w'), indent=1)
v = m['http_req_duration']['values']
print(f"{LANE} {TARGET[7:31]}: {len(res)} requests, 2xx {m['status_2xx']['values']['count']}, 5xx "
      f"{m['status_5xx']['values']['count']}, median {v['med']:.0f} ms, p95 {v['p(95)']:.0f} ms")
