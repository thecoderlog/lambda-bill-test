'use strict';

// Entry point for running the app as a classic Lambda function (handler `lambda.handler`) behind a
// Function URL with invoke mode RESPONSE_STREAM. The unchanged Express app listens on a private
// loopback port inside the execution environment; each Function URL event (payload 2.0) is replayed
// to it as a plain HTTP request and the response is piped back through Lambda's response stream as it
// arrives, so /chat tokens are forwarded live and every endpoint behaves exactly as under index.js.

process.env.UV_THREADPOOL_SIZE ||= '16'; // same reason as in index.js

const http = require('node:http');
const { pipeline } = require('node:stream/promises');
const { createApp } = require('./src/app');

const app = createApp({
  apiKey: process.env.API_KEY,
  tableName: process.env.TABLE_NAME,
  region: process.env.SHOP_REGION,
  modelUrl: process.env.MODEL_URL,
  ddbEndpoint: process.env.DDB_ENDPOINT,
});

const server = http.createServer(app);
server.requestTimeout = 0;
server.keepAliveTimeout = 0; // one loopback connection per invocation; nothing survives a freeze
const ready = new Promise((resolve, reject) => {
  server.once('error', reject);
  server.listen(0, '127.0.0.1', () => {
    server.unref();
    console.log(`app ready on 127.0.0.1:${server.address().port}`);
    resolve(server.address().port);
  });
});
ready.catch((err) => console.error('failed to start server', err));

process.on('unhandledRejection', (err) => console.error('unhandledRejection', err));

// Hop-by-hop headers that belong to the loopback connection, not to the client's.
const HOP = new Set(['connection', 'keep-alive', 'transfer-encoding', 'content-length', 'upgrade',
  'proxy-connection', 'te', 'trailer']);

function toRequest(event) {
  const ctx = (event.requestContext && event.requestContext.http) || {};
  const method = ctx.method || 'GET';
  const rawPath = event.rawPath || ctx.path || '/';
  const path = rawPath + (event.rawQueryString ? `?${event.rawQueryString}` : '');
  const headers = {};
  for (const [k, v] of Object.entries(event.headers || {})) {
    if (v !== undefined && v !== null) headers[k.toLowerCase()] = String(v);
  }
  if (Array.isArray(event.cookies) && event.cookies.length) headers.cookie = event.cookies.join('; ');
  for (const h of HOP) delete headers[h];
  let body = null;
  if (event.body !== undefined && event.body !== null && event.body !== '') {
    body = Buffer.from(event.body, event.isBase64Encoded ? 'base64' : 'utf8');
  }
  if (body) headers['content-length'] = String(body.length);
  else if (method !== 'GET' && method !== 'HEAD') headers['content-length'] = '0';
  return { method, path, headers, body };
}

function toMetadata(res) {
  const headers = {};
  let cookies;
  for (const [k, v] of Object.entries(res.headers)) {
    if (HOP.has(k)) continue;
    if (k === 'set-cookie') cookies = [].concat(v);
    else headers[k] = Array.isArray(v) ? v.join(', ') : v;
  }
  const meta = { statusCode: res.statusCode, headers };
  if (cookies) meta.cookies = cookies;
  return meta;
}

function sendError(responseStream, statusCode, error) {
  const out = awslambda.HttpResponseStream.from(responseStream, {
    statusCode,
    headers: { 'content-type': 'application/json; charset=utf-8' },
  });
  out.end(JSON.stringify({ error }));
}

async function handle(event, responseStream) {
  let port;
  try {
    port = await ready;
  } catch {
    return sendError(responseStream, 500, 'internal');
  }
  const { method, path, headers, body } = toRequest(event);

  return new Promise((resolve) => {
    let settled = false;
    let started = false;
    const done = () => {
      if (settled) return;
      settled = true;
      resolve();
    };
    const req = http.request({ host: '127.0.0.1', port, method, path, headers, agent: false }, async (res) => {
      started = true;
      const out = awslambda.HttpResponseStream.from(responseStream, toMetadata(res));
      try {
        // pipeline ends `out` when the app finishes, and if the client goes away (out errors/closes) it
        // destroys `res`, which drops the loopback connection so the app sees the disconnect.
        await pipeline(res, out);
      } catch {
        if (!out.destroyed && !out.writableEnded) out.end();
      }
      done();
    });
    req.on('error', (err) => {
      if (settled) return;
      console.error('loopback request failed', err.message);
      if (!started && !responseStream.writableEnded && !responseStream.destroyed) {
        sendError(responseStream, 500, 'internal');
      }
      done();
    });
    // If the client disconnects before the app answered, abort the loopback request too.
    const onGone = () => {
      if (!settled) req.destroy();
    };
    responseStream.once('close', onGone);
    responseStream.once('error', onGone);
    req.end(body || undefined);
  });
}

exports.handler = awslambda.streamifyResponse(handle);
