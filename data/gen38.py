#!/usr/bin/env python3
"""gen38.py: the shop's data for week 38, the same every time (fixed random seed 38). Items in the table layout of
spec/SPEC.md: 2,000 products in 12 categories, 20,000 orders over 365 days from 1,000 customers, 200 login users with
scrypt hashes (N=16384, r=8, p=1, 64 bytes: Node's default cost). Passwords are test values: pass-<n>-lwf38.

  python3 gen38.py <out.jsonl>     one DynamoDB item per line (plain JSON, numbers as numbers)
  import gen38; gen38.items()      the same, as a generator
"""
import hashlib, json, random, sys
from datetime import datetime, timedelta, timezone

ADJ = ['red', 'blue', 'green', 'black', 'white', 'oak', 'steel', 'linen', 'cotton', 'glass', 'stone', 'copper', 'wool',
       'bamboo', 'velvet', 'matte', 'glossy', 'tiny', 'large', 'classic', 'modern', 'rustic', 'soft', 'heavy']
NOUN = ['mug', 'bowl', 'plate', 'lamp', 'chair', 'table', 'towel', 'pillow', 'blanket', 'vase', 'basket', 'shelf',
        'clock', 'mirror', 'candle', 'jar', 'teapot', 'kettle', 'spoon', 'knife', 'board', 'rug', 'stool', 'frame']
CATS = ['kitchen', 'dining', 'bath', 'bedroom', 'living', 'garden', 'office', 'kids', 'lighting', 'storage', 'decor',
        'textiles']
PRODUCTS, ORDERS, CUSTOMERS, USERS = 2000, 20000, 1000, 200
STOCK = 1_000_000
END_DAY = datetime(2026, 12, 9, tzinfo=timezone.utc)
SEED_VERSION = 'gen38-v1'


def sku(n):
    return f'P{n:06d}'


def password(n):
    return f'pass-{n}-lwf38'


def items():
    rnd = random.Random(38)
    prices = {}
    for i in range(1, PRODUCTS + 1):
        s, cat = sku(i), CATS[(i - 1) % len(CATS)] if i <= 24 else rnd.choice(CATS)
        price = rnd.randint(199, 19999)
        prices[s] = price
        yield {'pk': f'PRODUCT#{s}', 'sk': 'PRODUCT', 'sku': s,
               'name': f'{rnd.choice(ADJ).capitalize()} {rnd.choice(ADJ)} {rnd.choice(NOUN)} {rnd.randint(1, 999)}',
               'category': cat, 'price_cents': price, 'stock': STOCK, 'gsi1pk': f'CATEGORY#{cat}', 'gsi1sk': s}
    start = END_DAY - timedelta(days=365)
    times = sorted(rnd.randrange(365 * 86400) for _ in range(ORDERS))
    for n, t in enumerate(times, start=1):
        oid = f'O{n:06d}'
        picks = set()
        k = rnd.choice([1, 1, 2, 2, 3, 4])
        while len(picks) < k:
            picks.add(min(PRODUCTS, int(PRODUCTS * rnd.random() ** 2.2) + 1))
        lines = []
        for p in sorted(picks):
            lines.append({'sku': sku(p), 'qty': rnd.randint(1, 4), 'price_cents': prices[sku(p)]})
        created = (start + timedelta(seconds=t)).strftime('%Y-%m-%dT%H:%M:%S.000Z')
        cust = rnd.randint(1, CUSTOMERS)
        yield {'pk': f'ORDER#{oid}', 'sk': 'ORDER', 'id': oid, 'customer_id': cust, 'created_at': created,
               'total_cents': sum(x['qty'] * x['price_cents'] for x in lines), 'lines': lines,
               'gsi1pk': f'CUSTOMER#{cust}', 'gsi1sk': f'{created}#{oid}'}
    for n in range(1, USERS + 1):
        salt = hashlib.sha256(f'lwf38-salt-{n}'.encode()).digest()[:16]
        h = hashlib.scrypt(password(n).encode(), salt=salt, n=16384, r=8, p=1, dklen=64, maxmem=64 * 1024 * 1024)
        name = f'user{n:04d}'
        yield {'pk': f'USER#{name}', 'sk': 'USER', 'username': name, 'salt': salt.hex(), 'hash': h.hex()}
    # one product with no stock, for the kit's out-of-stock check (never picked by the traffic)
    yield {'pk': 'PRODUCT#P009999', 'sk': 'PRODUCT', 'sku': 'P009999', 'name': 'Sold out test lamp 1',
           'category': 'storage', 'price_cents': 999, 'stock': 0, 'gsi1pk': 'CATEGORY#storage', 'gsi1sk': 'P009999'}
    yield {'pk': 'META#seed', 'sk': 'META', 'version': SEED_VERSION, 'products': PRODUCTS, 'orders': ORDERS,
           'customers': CUSTOMERS, 'users': USERS}


if __name__ == '__main__':
    with open(sys.argv[1], 'w') as f:
        n = 0
        for it in items():
            f.write(json.dumps(it) + '\n')
            n += 1
    print(n, 'items')
