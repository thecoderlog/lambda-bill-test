// lane.js: week 38 traffic (k6), one lane against one side at a steady rate, the same for both sides.
//   k6 run -e LANE=chat|shop|login|quiet -e TARGET=https://... -e KEY=... -e PER_MIN=150 -e DURATION=10m \
//          -e SUMMARY=out.json lane.js
// chat:  POST /chat (one streamed answer, ~3 s)                     shop: the week 27 mix on DynamoDB
// login: POST /login (9 in 10 right passwords; scrypt)              quiet: GET /products/:sku, PER_MIN=1/7 per minute
import http from 'k6/http';
import { check } from 'k6';
import { Counter, Trend } from 'k6/metrics';

const LANE = __ENV.LANE || 'shop';
const TARGET = (__ENV.TARGET || 'http://127.0.0.1:3000').replace(/\/$/, '');
const KEY = __ENV.KEY || '';
const DURATION = __ENV.DURATION || '10m';
// quiet: one request every QUIET_MIN minutes (rate 1 per QUIET_MIN m)
const QUIET_MIN = Number(__ENV.QUIET_MIN || 7);
const PER_MIN = Number(__ENV.PER_MIN || 1200);
const PRODUCTS = 2000, ORDERS = 20000, CUSTOMERS = 1000, USERS = 200;
const CATS = ['kitchen', 'dining', 'bath', 'bedroom', 'living', 'garden', 'office', 'kids', 'lighting', 'storage', 'decor', 'textiles'];
const LONG = LANE === 'chat' ? 4 : 0.6;  // seconds a request is expected to take (with the trip to Ohio), for the VU pool
const perSec = LANE === 'quiet' ? 1 / (QUIET_MIN * 60) : PER_MIN / 60;
const vus = Math.max(4, Math.ceil(perSec * LONG * 3));
// the first RAMP seconds climb from a tenth of the rate to the full rate, the same on both sides, so a cold start
// burst on the first second does not decide the run (classic Lambda here may run only 10 requests at once)
const secs = (d) => (/m$/.test(d) ? parseFloat(d) * 60 : parseFloat(d));
const TOTAL = secs(DURATION);
const RAMP = Math.min(Number(__ENV.RAMP || 30), Math.floor(TOTAL / 2));

export const options = {
  scenarios: {
    lane: LANE === 'quiet'
      ? { executor: 'constant-arrival-rate', rate: 1, timeUnit: `${QUIET_MIN}m`, duration: DURATION, preAllocatedVUs: 2, maxVUs: 4, exec: 'run' }
      : RAMP > 0
        ? { executor: 'ramping-arrival-rate', startRate: Math.max(1, Math.round(PER_MIN / 10)), timeUnit: '1m', preAllocatedVUs: vus, maxVUs: vus * 4, exec: 'run',
            stages: [{ target: PER_MIN, duration: `${RAMP}s` }, { target: PER_MIN, duration: `${Math.round(TOTAL - RAMP)}s` }] }
        : { executor: 'constant-arrival-rate', rate: PER_MIN, timeUnit: '1m', duration: DURATION, preAllocatedVUs: vus, maxVUs: vus * 4, exec: 'run' },
  },
  discardResponseBodies: LANE !== 'chat',
  summaryTrendStats: ['avg', 'med', 'p(95)', 'p(99)', 'max', 'count'],
  insecureSkipTLSVerify: false,
};

const s2xx = new Counter('status_2xx');
const s4xx = new Counter('status_4xx_other');
const s429 = new Counter('status_429');
const s5xx = new Counter('status_5xx');
const s0 = new Counter('status_0');
const tokens = new Trend('chat_tokens');

const pad = (n) => `P${String(n).padStart(6, '0')}`;
const rint = (lo, hi) => lo + Math.floor(Math.random() * (hi - lo + 1));
const popular = () => Math.min(PRODUCTS, Math.floor(PRODUCTS * Math.random() ** 2.2) + 1);
const H = { 'x-lwf38-key': KEY };
const HJ = { 'x-lwf38-key': KEY, 'content-type': 'application/json' };

function count(r) {
  const s = r.status;
  if (s >= 200 && s < 300) s2xx.add(1);
  else if (s === 429) s429.add(1);
  else if (s >= 500) s5xx.add(1);
  else if (s === 0) s0.add(1);
  else s4xx.add(1);
}

http.setResponseCallback(http.expectedStatuses(200, 201, 401, 409));

function chat() {
  const r = http.post(`${TARGET}/chat`, JSON.stringify({ message: `How much does waiting cost? (${rint(1, 1e6)})` }),
    { headers: HJ, timeout: '20s', tags: { name: 'POST /chat' } });
  count(r);
  const n = r.body ? (r.body.match(/data: \{/g) || []).length : 0;
  tokens.add(n);
  check(r, { 'chat 200 and streamed': (x) => x.status === 200 && n >= 50 && /\[DONE\]/.test(x.body || '') });
}

function shop() {
  const x = Math.random() * 100;
  let r;
  if (x < 20) {
    r = http.get(`${TARGET}/products?category=${CATS[rint(0, CATS.length - 1)]}&limit=20`, { headers: H, timeout: '10s', tags: { name: 'GET /products' } });
  } else if (x < 55) {
    r = http.get(`${TARGET}/products/${pad(popular())}`, { headers: H, timeout: '10s', tags: { name: 'GET /products/:sku' } });
  } else if (x < 65) {
    r = http.get(`${TARGET}/orders/O${String(rint(1, ORDERS)).padStart(6, '0')}`, { headers: H, timeout: '10s', tags: { name: 'GET /orders/:id' } });
  } else if (x < 85) {
    const lines = [];
    const seen = new Set();
    const k = rint(1, 3);
    while (lines.length < k) {
      const s = pad(popular());
      if (seen.has(s)) continue;
      seen.add(s);
      lines.push({ sku: s, qty: rint(1, 4) });
    }
    r = http.post(`${TARGET}/orders`, JSON.stringify({ customer_id: rint(1, CUSTOMERS), lines }), { headers: HJ, timeout: '10s', tags: { name: 'POST /orders' } });
  } else {
    r = http.get(`${TARGET}/customers/${rint(1, CUSTOMERS)}/orders?limit=20`, { headers: H, timeout: '10s', tags: { name: 'GET /customers/:id/orders' } });
  }
  count(r);
  check(r, { 'shop ok': (y) => y.status === 200 || y.status === 201 });
}

function login() {
  const n = rint(1, USERS);
  const good = Math.random() < 0.9;
  const r = http.post(`${TARGET}/login`, JSON.stringify({ username: `user${String(n).padStart(4, '0')}`, password: good ? `pass-${n}-lwf38` : `wrong-${n}` }),
    { headers: HJ, timeout: '10s', tags: { name: 'POST /login' } });
  count(r);
  check(r, { 'login as expected': (y) => y.status === (good ? 200 : 401) });
}

function quiet() {
  const r = http.get(`${TARGET}/products/${pad(popular())}`, { headers: H, timeout: '15s', tags: { name: 'GET /products/:sku' } });
  count(r);
  check(r, { 'quiet 200': (y) => y.status === 200 });
}

export function run() {
  if (LANE === 'chat') chat();
  else if (LANE === 'login') login();
  else if (LANE === 'quiet') quiet();
  else shop();
}

export function handleSummary(data) {
  const out = {};
  if (__ENV.SUMMARY) out[__ENV.SUMMARY] = JSON.stringify(data, null, 1);
  const m = data.metrics;
  const v = (k, f) => (m[k] && m[k].values && m[k].values[f] !== undefined ? m[k].values[f] : null);
  out.stdout = `${LANE} ${TARGET.replace(/^https?:\/\//, '').slice(0, 24)}: ${v('http_reqs', 'count')} requests, ` +
    `2xx ${v('status_2xx', 'count') || 0}, 429 ${v('status_429', 'count') || 0}, 5xx ${v('status_5xx', 'count') || 0}, ` +
    `median ${Math.round(v('http_req_duration', 'med') || 0)} ms, p95 ${Math.round(v('http_req_duration', 'p(95)') || 0)} ms\n`;
  return out;
}
