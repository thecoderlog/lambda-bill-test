#!/usr/bin/env python3
# Week 38 stage 04: small real extracts the scene reads (captures/extracts/), from the raw captures (kept out of data.js).
# Every line is the real text, masked (account id, Function URL ids, his paths); nothing retyped.
import json, os, re, glob
HERE = os.path.dirname(os.path.abspath(__file__)); CAP = os.path.normpath(os.path.join(HERE, '..', 'captures'))
OUT = os.path.join(CAP, 'extracts'); os.makedirs(OUT, exist_ok=True)
def mask(s):
    s = re.sub(r'https://[a-z0-9]+\.(0c7\.)?lambda-(web|url)\.', lambda m: 'https://<url-id>.' + (m.group(1) or '') + 'lambda-' + m.group(2) + '.', s)
    s = re.sub(r'(?<![\d.])\d{12}(?!\.?\d)', '<account>', s)
    s = re.sub(r'/private/tmp/w38[^\s"\']*', '…', s); s = re.sub(r'/Users/you[^\s"\']*', '…', s)
    s = re.sub(r'(?m)^(chat|shop|login|quiet) [a-z0-9.]{10,}:', r'\1 <url-id>:', s)
    return s
def save(name, obj): json.dump(obj, open(os.path.join(OUT, name), 'w'), indent=1)

# 1. the kit's deploy lines (kit.log)
kit = open(os.path.join(CAP, 'kit.log')).read().splitlines()
save('deploy.json', [mask(l) for l in kit if re.search(r'deploy lwf38-(web|event):', l)])
# 2. the two builds: tool calls + last message (stream-json), the port's last message
def session(side):
    L = [json.loads(l) for l in open(os.path.join(CAP, 'build', side, 'round-1', 'events.jsonl'))]
    rows, last = [], ''
    for x in L:
        e, t = x.get('e', {}), x.get('t', 0)
        if e.get('type') == 'assistant':
            for c in e['message']['content']:
                if c.get('type') == 'tool_use':
                    i = c.get('input', {}); arg = i.get('command') or i.get('file_path') or i.get('pattern') or i.get('description') or ''
                    rows.append({'t': round(t, 1), 'line': mask(f"● {c['name']}({str(arg).splitlines()[0][:90] if arg else ''})")})
                elif c.get('type') == 'text' and c['text'].strip():
                    last = c['text'].strip()
        if 'total_cost_usd' in e: end = {'t': round(t, 1), 'cost': e['total_cost_usd'], 'turns': e.get('num_turns')}
    return {'rows': rows, 'last': mask(last), 'end': end}
save('build-web.json', session('web')); save('build-event.json', session('event'))
save('diff.json', json.load(open(os.path.join(CAP, 'build', 'diff.json'))))
# 3. k6 summary lines (the real text the kit printed)
k6 = {}
for f in sorted(glob.glob(os.path.join(CAP, 'runs', '*', 'k6-*.txt'))):
    rid = f.split(os.sep)[-2]; side = f[-5]
    k6[f'{rid}.{side}'] = mask([l for l in open(f).read().strip().splitlines() if ' requests, ' in l][-1])
save('k6.json', k6)
# 4. CUR lines: the Gate 1 probe (Tokyo, 07:54 read) and the Ohio runs (09:09 read), summed per resource + usage type + line type
def cur(path, keep):
    rows = json.load(open(path)); agg = {}
    for r in rows:
        if not keep(r): continue
        k = (r.get('line_item_resource_id', ''), r['line_item_usage_type'], r['line_item_line_item_type'])
        a = agg.setdefault(k, {'resource': mask(k[0]), 'usage_type': k[1], 'type': k[2], 'amount': 0.0, 'cost': 0.0})
        a['amount'] += float(r.get('line_item_usage_amount') or 0); a['cost'] += float(r.get('line_item_unblended_cost') or 0)
    return list(agg.values())
save('cur-probe.json', cur(os.path.join(CAP, 'bill', 'cur-lines-20261211T0754.json'), lambda r: 'lwf38-probe' in r.get('line_item_resource_id', '')))
save('cur-ohio.json', cur(os.path.join(CAP, 'bill', 'cur-lines-20261211T0909.json'), lambda r: re.search(r'lwf38-(web|event)$', r.get('line_item_resource_id', '')) is not None))
print(open(os.path.join(OUT, 'deploy.json')).read()[:600])
for n in ('cur-probe.json', 'cur-ohio.json'): print(n, open(os.path.join(OUT, n)).read()[:1800])
w = json.load(open(os.path.join(OUT, 'build-web.json'))); print(len(w['rows']), w['rows'][:4], w['end'], w['last'][:200])
e = json.load(open(os.path.join(OUT, 'build-event.json'))); print(e['last'])
print(json.load(open(os.path.join(OUT, 'k6.json'))))
