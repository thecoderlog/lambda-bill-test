// lwf38-model: the stand-in for a slow AI model (week 38 kit's own code, not Claude's build). It streams 60 short
// tokens, the first after 200 ms and then one every 48 ms (about 3 s in all), as server-sent events. No real model, no
// tokens billed. Runs as a Lambda Web Function; locally: node index.js (127.0.0.1:3100).
'use strict';
const http = require('http');
const [host, port] = (process.env.AWS_LAMBDA_HTTP_ENDPOINT || '127.0.0.1:3100').split(':');
const KEY = process.env.API_KEY || '';
const TOKENS = Number(process.env.TOKENS || 60);
const FIRST_MS = Number(process.env.FIRST_MS || 200);
const GAP_MS = Number(process.env.GAP_MS || 48);
const WORDS = ('The new Lambda bills the CPU you use and the memory you keep while an environment is up and the old ' +
  'one bills every millisecond of the request so a model that makes you wait is where the two prices split apart ' +
  'and this answer is only here to make you wait').split(' ');

const server = http.createServer((req, res) => {
  if (req.method === 'GET' && req.url === '/health') {
    res.writeHead(200, { 'content-type': 'application/json' });
    return res.end('{"ok":true}');
  }
  if (req.method !== 'POST' || req.url !== '/v1/stream') {
    res.writeHead(404, { 'content-type': 'application/json' });
    return res.end('{"error":"not found"}');
  }
  if (req.headers['x-lwf38-key'] !== KEY) {
    res.writeHead(401, { 'content-type': 'application/json' });
    return res.end('{"error":"unauthorized"}');
  }
  req.resume();
  req.on('end', () => {
    res.writeHead(200, { 'content-type': 'text/event-stream', 'cache-control': 'no-cache' });
    if (typeof res.flushHeaders === 'function') res.flushHeaders();
    let i = 0;
    let timer = null;
    const tick = () => {
      if (i >= TOKENS) {
        res.end('data: [DONE]\n\n');
        return;
      }
      res.write(`data: ${JSON.stringify({ token: WORDS[i % WORDS.length] + ' ' })}\n\n`);
      i += 1;
      timer = setTimeout(tick, GAP_MS);
    };
    timer = setTimeout(tick, FIRST_MS);
    res.on('close', () => clearTimeout(timer));
  });
});
server.keepAliveTimeout = 65000;
server.listen(Number(port), host, () => console.log(`lwf38-model listening on ${host}:${port}`));
