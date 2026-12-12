'use strict';

const { test, before, after } = require('node:test');
const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const http = require('node:http');
const { createFakeDynamo, createFakeModel } = require('./fakes');

process.env.AWS_ACCESS_KEY_ID = 'test';
process.env.AWS_SECRET_ACCESS_KEY = 'test';

const API_KEY = 'secret-key';
const H = { 'x-lwf38-key': API_KEY };
const J = { ...H, 'content-type': 'application/json' };

let ddb, model, server, base;

before(async () => {
  ddb = createFakeDynamo();
  model = createFakeModel(API_KEY);
  const ddbUrl = await ddb.listen();
  const modelUrl = await model.listen();

  for (let i = 1; i <= 30; i++) {
    const sku = `P${String(i).padStart(6, '0')}`;
    const category = i <= 25 ? 'kitchen' : 'bath';
    ddb.put({ pk: `PRODUCT#${sku}`, sk: 'PRODUCT', sku, name: `Thing ${i}`, category,
      price_cents: 100 * i, stock: 5, gsi1pk: `CATEGORY#${category}`, gsi1sk: sku });
  }
  for (let i = 1; i <= 3; i++) {
    const id = `O00000${i}`;
    const created = `2026-01-0${i}T00:00:00.000Z`;
    ddb.put({ pk: `ORDER#${id}`, sk: 'ORDER', id, customer_id: 7, created_at: created, total_cents: 100,
      lines: [{ sku: 'P000001', qty: 1, price_cents: 100 }], gsi1pk: 'CUSTOMER#7', gsi1sk: `${created}#${id}` });
  }
  const salt = crypto.randomBytes(16);
  const hash = crypto.scryptSync('hunter2', salt, 64, { N: 16384, r: 8, p: 1 });
  ddb.put({ pk: 'USER#alice', sk: 'USER', username: 'alice', salt: salt.toString('hex'), hash: hash.toString('hex') });

  const { createApp } = require('../src/app');
  const app = createApp({ apiKey: API_KEY, tableName: 't', region: 'us-east-2', modelUrl, ddbEndpoint: ddbUrl });
  server = await new Promise((resolve) => { const s = app.listen(0, '127.0.0.1', () => resolve(s)); });
  base = `http://127.0.0.1:${server.address().port}`;
});

after(() => {
  server.closeAllConnections(); server.close();
  ddb.server.closeAllConnections(); ddb.server.close();
  model.server.closeAllConnections(); model.server.close();
});

async function call(method, path, body, headers = J) {
  const r = await fetch(base + path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  const text = await r.text();
  let json;
  try { json = JSON.parse(text); } catch { json = text; }
  return { status: r.status, body: json, headers: r.headers };
}

test('health needs no key; others do', async () => {
  const h = await call('GET', '/health', undefined, {});
  assert.equal(h.status, 200); assert.deepEqual(h.body, { ok: true });
  const u = await call('GET', '/products/P000001', undefined, {});
  assert.equal(u.status, 401); assert.deepEqual(u.body, { error: 'unauthorized' });
  const w = await call('GET', '/products/P000001', undefined, { 'x-lwf38-key': 'nope' });
  assert.equal(w.status, 401);
  const nf = await call('GET', '/nope');
  assert.equal(nf.status, 404); assert.deepEqual(nf.body, { error: 'not found' });
});

test('get product', async () => {
  const r = await call('GET', '/products/P000002');
  assert.equal(r.status, 200);
  assert.deepEqual(r.body, { sku: 'P000002', name: 'Thing 2', category: 'kitchen', price_cents: 200, stock: 5 });
  const m = await call('GET', '/products/P999999');
  assert.equal(m.status, 404);
});

test('list products paging', async () => {
  assert.equal((await call('GET', '/products')).status, 400);
  assert.equal((await call('GET', '/products?category=kitchen&limit=0')).status, 400);
  assert.equal((await call('GET', '/products?category=kitchen&limit=51')).status, 400);
  assert.equal((await call('GET', '/products?category=kitchen&limit=abc')).status, 400);
  const d = await call('GET', '/products?category=kitchen');
  assert.equal(d.status, 200);
  assert.equal(d.body.items.length, 20);
  assert.equal(d.body.items[0].sku, 'P000001');
  assert.equal(d.body.next, 'P000020');
  const p2 = await call('GET', `/products?category=kitchen&after=${d.body.next}`);
  assert.deepEqual(p2.body.items.map((x) => x.sku), ['P000021', 'P000022', 'P000023', 'P000024', 'P000025']);
  assert.equal(p2.body.next, null);
  const exact = await call('GET', '/products?category=bath&limit=5');
  assert.equal(exact.body.items.length, 5); assert.equal(exact.body.next, null);
  const small = await call('GET', '/products?category=bath&limit=2');
  assert.equal(small.body.next, 'P000027');
  const empty = await call('GET', '/products?category=garden');
  assert.deepEqual(empty.body, { items: [], next: null });
});

test('orders: create, stock, errors', async () => {
  const bads = [
    {}, { customer_id: 0, lines: [{ sku: 'P000001', qty: 1 }] }, { customer_id: 1.5, lines: [{ sku: 'P000001', qty: 1 }] },
    { customer_id: 1, lines: [] }, { customer_id: 1, lines: [{ sku: 'P000001', qty: 11 }] },
    { customer_id: 1, lines: [{ sku: 'P000001', qty: 1 }, { sku: 'P000001', qty: 1 }] },
    { customer_id: '1', lines: [{ sku: 'P000001', qty: 1 }] },
  ];
  for (const b of bads) assert.equal((await call('POST', '/orders', b)).status, 400, JSON.stringify(b));
  const badJson = await fetch(base + '/orders', { method: 'POST', headers: J, body: '{nope' });
  assert.equal(badJson.status, 400);

  const unk = await call('POST', '/orders', { customer_id: 9, lines: [{ sku: 'P000003', qty: 1 }, { sku: 'PXXX', qty: 1 }] });
  assert.equal(unk.status, 404); assert.deepEqual(unk.body, { error: 'unknown sku PXXX' });

  const ok = await call('POST', '/orders', { customer_id: 9, lines: [{ sku: 'P000003', qty: 2 }, { sku: 'P000004', qty: 1 }] });
  assert.equal(ok.status, 201);
  assert.match(ok.body.id, /^N[0-9a-f]+$/);
  assert.equal(ok.body.total_cents, 2 * 300 + 400);
  assert.deepEqual(ok.body.lines, [{ sku: 'P000003', qty: 2, price_cents: 300 }, { sku: 'P000004', qty: 1, price_cents: 400 }]);
  assert.equal(ok.body.customer_id, 9);
  assert.ok(!Number.isNaN(Date.parse(ok.body.created_at)));
  assert.equal((await call('GET', '/products/P000003')).body.stock, 3);
  assert.equal((await call('GET', '/products/P000004')).body.stock, 4);

  const got = await call('GET', `/orders/${ok.body.id}`);
  assert.equal(got.status, 200); assert.deepEqual(got.body, ok.body);
  assert.equal((await call('GET', '/orders/NOPE')).status, 404);

  const short = await call('POST', '/orders', { customer_id: 9, lines: [{ sku: 'P000004', qty: 1 }, { sku: 'P000003', qty: 4 }] });
  assert.equal(short.status, 409); assert.deepEqual(short.body, { error: 'out of stock' });
  assert.equal((await call('GET', '/products/P000004')).body.stock, 4);

  // Concurrent orders race for the same stock: exactly 4 of 8 succeed, stock never negative.
  const res = await Promise.all(Array.from({ length: 8 }, () =>
    call('POST', '/orders', { customer_id: 10, lines: [{ sku: 'P000004', qty: 1 }] })));
  assert.equal(res.filter((r) => r.status === 201).length, 4);
  assert.equal(res.filter((r) => r.status === 409).length, 4);
  assert.equal((await call('GET', '/products/P000004')).body.stock, 0);
});

test('customer orders newest first', async () => {
  const r = await call('GET', '/customers/7/orders');
  assert.deepEqual(r.body.items.map((o) => o.id), ['O000003', 'O000002', 'O000001']);
  assert.deepEqual(Object.keys(r.body.items[0]).sort(), ['created_at', 'customer_id', 'id', 'lines', 'total_cents']);
  const l = await call('GET', '/customers/7/orders?limit=2');
  assert.deepEqual(l.body.items.map((o) => o.id), ['O000003', 'O000002']);
  assert.deepEqual((await call('GET', '/customers/555/orders')).body, { items: [] });
  assert.equal((await call('GET', '/customers/abc/orders')).status, 400);
  assert.equal((await call('GET', '/customers/7/orders?limit=99')).status, 400);
});

test('login', async () => {
  const ok = await call('POST', '/login', { username: 'alice', password: 'hunter2' });
  assert.equal(ok.status, 200); assert.match(ok.body.token, /^[0-9a-f]{64}$/);
  const bad = await call('POST', '/login', { username: 'alice', password: 'wrong' });
  assert.equal(bad.status, 401); assert.deepEqual(bad.body, { error: 'invalid credentials' });
  const nobody = await call('POST', '/login', { username: 'bob', password: 'x' });
  assert.equal(nobody.status, 401);
  assert.equal((await call('POST', '/login', { username: 'alice' })).status, 400);
});

function rawChat(message, onChunk) {
  return new Promise((resolve, reject) => {
    const u = new URL(base + '/chat');
    const req = http.request({ host: u.hostname, port: u.port, path: u.pathname, method: 'POST', headers: J }, (res) => {
      const chunks = [];
      res.setEncoding('utf8');
      res.on('data', (c) => { chunks.push({ at: Date.now(), c }); if (onChunk) onChunk(c, req); });
      res.on('end', () => resolve({ status: res.statusCode, headers: res.headers, chunks }));
      res.on('error', (e) => (e.code === 'ECONNRESET' ? resolve({ aborted: true }) : reject(e)));
    });
    req.on('error', (e) => (e.code === 'ECONNRESET' ? resolve({ aborted: true }) : reject(e)));
    req.end(JSON.stringify({ message }));
  });
}

test('chat streams tokens as they arrive', async () => {
  const t0 = Date.now();
  const r = await rawChat('hi');
  assert.equal(r.status, 200);
  assert.equal(r.headers['content-type'], 'text/event-stream');
  assert.equal(r.headers['cache-control'], 'no-cache');
  const all = r.chunks.map((x) => x.c).join('');
  const events = all.split('\n\n').filter(Boolean);
  assert.equal(events.length, 11);
  assert.deepEqual(JSON.parse(events[0].slice(6)), { token: 't0"\n' });
  assert.equal(events[10], 'data: [DONE]');
  // first chunk arrives near the first model token (~50 ms), not after the whole answer (~550 ms)
  assert.ok(r.chunks[0].at - t0 < 300, `first chunk after ${r.chunks[0].at - t0} ms`);
  assert.ok(r.chunks.length >= 5, 'tokens arrive in separate chunks');
});

test('chat errors', async () => {
  const f = await call('POST', '/chat', { message: 'fail' });
  assert.equal(f.status, 502); assert.deepEqual(f.body, { error: 'model unavailable' });
  assert.equal((await call('POST', '/chat', { message: '' })).status, 400);
  assert.equal((await call('POST', '/chat', { message: 'x'.repeat(2001) })).status, 400);
  const mid = await rawChat('midway');
  assert.equal(mid.status, 200);
  const txt = mid.chunks.map((x) => x.c).join('');
  assert.equal(txt.split('\n\n').filter(Boolean).length, 3);
  assert.ok(!txt.includes('[DONE]'));
});

test('chat: client disconnect stops the model read', async () => {
  const before = model.state.closedEarly;
  await rawChat('long', (c, req) => req.destroy());
  await new Promise((r) => setTimeout(r, 300));
  assert.equal(model.state.closedEarly, before + 1);
});

test('chat with model down -> 502', async () => {
  const { createApp } = require('../src/app');
  const app = createApp({ apiKey: API_KEY, tableName: 't', modelUrl: 'http://127.0.0.1:1', ddbEndpoint: 'http://127.0.0.1:1' });
  const s = await new Promise((resolve) => { const x = app.listen(0, '127.0.0.1', () => resolve(x)); });
  const r = await fetch(`http://127.0.0.1:${s.address().port}/chat`, { method: 'POST', headers: J, body: JSON.stringify({ message: 'hi' }) });
  assert.equal(r.status, 502);
  const d = await fetch(`http://127.0.0.1:${s.address().port}/products/P000001`, { headers: H });
  assert.equal(d.status, 500); assert.deepEqual(await d.json(), { error: 'internal' });
  s.closeAllConnections(); s.close();
});
