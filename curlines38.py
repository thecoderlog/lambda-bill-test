#!/usr/bin/env python3
# Week 38 stage 04 (payoff.cents): the real Ohio bill lines for the scene, from the CUR 2.0 export that `bash w38.sh bill`
# saved (captures/bill/cur-lines-<stamp>.json, newest). Sums each function's lines per usage type (the export has one row per
# hour) for lwf38-event (classic) and lwf38-web (Web), plus the account's Lambda Web Credit lines (they carry no resource id:
# they cover every Web Function, incl. the stand-in model and the quiet copy). Masks any 12-digit account id as <account>.
# Writes captures/extracts/cur-ohio-lines.json. Run: python3 runs/curlines38.py
import glob, json, os, re

HERE = os.path.dirname(os.path.abspath(__file__))
CAP = os.path.join(HERE, '..', 'captures')
src = sorted(glob.glob(os.path.join(CAP, 'bill', 'cur-lines-*.json')))[-1]
rows = json.load(open(src))
mask = lambda s: re.sub(r'\b\d{12}\b', '<account>', s or '')
UNIT = {'GB-Second': 'GB-s', 'vCPU-Second': 'vCPU-s', 'Request': 'requests'}
unit = lambda t: next((u for k, u in UNIT.items() if k in t), '')

agg = {}
for r in rows:
    if r['line_item_product_code'] != 'AWSLambda' or r['product_region_code'] not in ('us-east-2', None, ''):
        continue
    res = (r['line_item_resource_id'] or '').split(':')[-1].replace('web-function/', '')
    kind = r['line_item_line_item_type']
    t = r['line_item_usage_type']
    if 'DataTransfer' in t:
        continue
    if kind == 'Usage' and res not in ('lwf38-event', 'lwf38-web'):
        continue
    if kind == 'Credit':
        res = '(credit)'
    k = (res, t, kind)
    a = agg.setdefault(k, {'fn': res, 'type': mask(t), 'kind': kind, 'unit': unit(t), 'amount': 0.0, 'cost': 0.0, 'rows': 0})
    a['amount'] += r['line_item_usage_amount'] or 0
    a['cost'] += r['line_item_unblended_cost'] or 0
    a['rows'] += 1
order = {'lwf38-event': 0, 'lwf38-web': 1, '(credit)': 2}
tord = lambda t: 0 if 'vCPU' in t else 1 if 'GB-Second' in t else 2
lines = sorted(agg.values(), key=lambda a: (order[a['fn']], tord(a['type'])))
for a in lines:
    a['amount'] = round(a['amount'], 3)
    a['cost'] = round(a['cost'], 6)
tot = lambda fn, kind=None: round(sum(a['cost'] for a in lines if a['fn'] == fn and (kind is None or a['kind'] == kind)), 6)
out = {
    'source': 'captures/bill/' + os.path.basename(src),
    'period': rows[0].get('line_item_usage_start_date', '')[:10] if rows else '',
    'region': 'us-east-2',
    'lines': lines,
    'totals': {'event': tot('lwf38-event'), 'web': tot('lwf38-web'), 'credit': tot('(credit)')},
}
os.makedirs(os.path.join(CAP, 'extracts'), exist_ok=True)
json.dump(out, open(os.path.join(CAP, 'extracts', 'cur-ohio-lines.json'), 'w'), indent=1)
for a in lines:
    print(f"{a['fn']:<14}{a['type']:<38}{a['kind']:<8}{a['amount']:>12,.3f} {a['unit']:<9}${a['cost']:>9.4f}")
print('totals', out['totals'])
