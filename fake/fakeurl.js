// fakeurl.js: a fake classic Lambda behind a Function URL (RESPONSE_STREAM), for cloud tests of lwf38.py only.
//   node fakeurl.js <code dir> <port> <log file> <memory MB> <function name>
// Each HTTP request becomes a Function URL event (payload 2.0) for lambda.js's handler; awslambda.streamifyResponse
// and awslambda.HttpResponseStream behave like the Node.js runtime's. START / END / REPORT lines go to the log file
// (Init Duration on the first request, billed duration rounded up to 1 ms and including init, as since Aug 2025).
'use strict';
const http = require('http');
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');

const [dir, port, logf, mem, name] = process.argv.slice(2);
const STREAM = Symbol.for('aws.lambda.runtime.handler.streaming');

function log(message) {
  fs.appendFileSync(logf, JSON.stringify({ timestamp: Date.now(), message }) + '\n');
}

class ResponseStream {
  constructor(res) { this.res = res; this.prelude = null; this.started = false; this.ended = false; }
  setPrelude(p) { this.prelude = p; }
  head() {
    if (this.started) return;
    this.started = true;
    const p = this.prelude || { statusCode: 200, headers: { 'content-type': 'application/octet-stream' } };
    const h = { ...(p.headers || {}) };
    if (p.cookies && p.cookies.length) h['set-cookie'] = p.cookies;
    delete h['content-length'];
    this.res.writeHead(p.statusCode || 200, h);
  }
  write(chunk, enc, cb) { this.head(); this.res.write(chunk, enc, cb); return true; }
  end(chunk, enc, cb) { if (this.ended) return; this.head(); this.ended = true; this.res.end(chunk, enc, cb); this.done && this.done(); }
  on(ev, fn) { if (ev === 'finish' || ev === 'close') this.res.on(ev, fn); return this; }
  once(ev, fn) { return this.on(ev, fn); }
  emit() { return true; }
  get writable() { return !this.ended; }
}

global.awslambda = {
  streamifyResponse(fn) { fn[STREAM] = true; return fn; },
  HttpResponseStream: { from(stream, prelude) { stream.setPrelude(prelude); return stream; } },
};

let handler = null;
let initMs = null;

function load() {
  if (handler) return;
  const t = process.hrtime.bigint();
  handler = require(path.join(dir, 'lambda.js')).handler;
  initMs = Number(process.hrtime.bigint() - t) / 1e6;
  if (typeof handler !== 'function') throw new Error('lambda.js does not export handler');
}

http.createServer((req, res) => {
  const chunks = [];
  req.on('data', (c) => chunks.push(c));
  req.on('end', async () => {
    const id = crypto.randomUUID();
    const t0 = process.hrtime.bigint();
    let init = null;
    try {
      if (!handler) { load(); init = initMs; }
    } catch (e) {
      res.writeHead(502, { 'content-type': 'application/json' }); res.end('{"Message":"Internal Server Error"}');
      log(`INIT_REPORT error ${e.message}`);
      return;
    }
    log(`START RequestId: ${id} Version: $LATEST`);
    const u = new URL(req.url, `http://${req.headers.host}`);
    const headers = {};
    for (const [k, v] of Object.entries(req.headers)) headers[k.toLowerCase()] = Array.isArray(v) ? v.join(',') : v;
    const body = Buffer.concat(chunks);
    const q = {};
    for (const [k, v] of u.searchParams) q[k] = q[k] ? `${q[k]},${v}` : v;
    const event = {
      version: '2.0', routeKey: '$default', rawPath: u.pathname, rawQueryString: u.search.replace(/^\?/, ''),
      headers, queryStringParameters: Object.keys(q).length ? q : undefined,
      requestContext: { accountId: 'anonymous', apiId: 'fakeurl', domainName: req.headers.host, domainPrefix: 'fakeurl',
        http: { method: req.method, path: u.pathname, protocol: 'HTTP/1.1', sourceIp: '127.0.0.1', userAgent: headers['user-agent'] || '' },
        requestId: id, routeKey: '$default', stage: '$default', time: new Date().toISOString(), timeEpoch: Date.now() },
      body: body.length ? body.toString('base64') : undefined, isBase64Encoded: body.length > 0,
    };
    if (headers.cookie) event.cookies = headers.cookie.split(/;\s*/);
    const finish = () => {
      const ms = Number(process.hrtime.bigint() - t0) / 1e6;
      const used = Math.round(process.memoryUsage().rss / 1048576);
      const billed = Math.ceil(ms + (init || 0));
      log(`END RequestId: ${id}`);
      log(`REPORT RequestId: ${id}\tDuration: ${ms.toFixed(2)} ms\tBilled Duration: ${billed} ms\tMemory Size: ${mem} MB\t` +
        `Max Memory Used: ${used} MB` + (init !== null ? `\tInit Duration: ${init.toFixed(2)} ms` : '') + '\t');
    };
    const ctx = { awsRequestId: id, functionName: name, memoryLimitInMB: mem, getRemainingTimeInMillis: () => 30000 };
    try {
      if (handler[STREAM]) {
        const s = new ResponseStream(res);
        let finished = false;
        s.done = () => { if (!finished) { finished = true; finish(); } };
        await handler(event, s, ctx);
        if (!s.ended) s.end();
      } else {
        const r = await handler(event, ctx);
        const out = typeof r === 'object' && r && r.statusCode ? r : { statusCode: 200, body: JSON.stringify(r) };
        res.writeHead(out.statusCode, out.headers || {});
        res.end(out.isBase64Encoded ? Buffer.from(out.body || '', 'base64') : out.body || '');
        finish();
      }
    } catch (e) {
      console.error(e);
      if (!res.headersSent) res.writeHead(502, { 'content-type': 'application/json' });
      res.end('{"Message":"Internal Server Error"}');
      finish();
    }
  });
}).listen(Number(port), '127.0.0.1');
