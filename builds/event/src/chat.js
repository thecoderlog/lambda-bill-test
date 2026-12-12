'use strict';

const { bad, requireObjectBody } = require('./errors');

const CONNECT_TIMEOUT_MS = 10_000; // time allowed until the model sends its first event
const IDLE_TIMEOUT_MS = 15_000; // time allowed between events once streaming

function createChat(config) {
  const base = (config.modelUrl || '').replace(/\/+$/, '');

  return async function chat(req, res) {
    const { message } = requireObjectBody(req);
    if (typeof message !== 'string' || message.length < 1 || message.length > 2000) {
      throw bad('message must be a string of 1 to 2000 characters');
    }

    const ac = new AbortController();
    let clientGone = false;
    const onClose = () => {
      if (!res.writableFinished) {
        clientGone = true;
        ac.abort();
      }
    };
    res.on('close', onClose);

    let timer;
    const arm = (ms) => {
      clearTimeout(timer);
      timer = setTimeout(() => ac.abort(new Error('model timeout')), ms);
    };

    let started = false;
    const start = () => {
      if (started) return;
      started = true;
      res.statusCode = 200;
      // setHeader (not res.set) so Express doesn't append a charset.
      res.setHeader('content-type', 'text/event-stream');
      res.setHeader('cache-control', 'no-cache');
      res.setHeader('x-accel-buffering', 'no');
      if (res.socket) res.socket.setNoDelay(true);
      res.flushHeaders();
    };
    const fail = () => {
      if (clientGone || res.writableEnded) return;
      if (!started) {
        res.status(502).json({ error: 'model unavailable' });
      } else {
        res.end();
      }
    };

    arm(CONNECT_TIMEOUT_MS);
    try {
      let upstream;
      try {
        upstream = await fetch(`${base}/v1/stream`, {
          method: 'POST',
          headers: { 'content-type': 'application/json', 'x-lwf38-key': config.apiKey || '' },
          body: JSON.stringify({ prompt: message }),
          signal: ac.signal,
        });
      } catch (err) {
        if (!clientGone) console.error('model request failed', err.message);
        return fail();
      }
      if (upstream.status !== 200 || !upstream.body) {
        console.error('model answered', upstream.status);
        upstream.body?.cancel().catch(() => {});
        return fail();
      }

      const decoder = new TextDecoder();
      let buf = '';
      let done = false;
      try {
        for await (const chunk of upstream.body) {
          arm(IDLE_TIMEOUT_MS);
          buf += decoder.decode(chunk, { stream: true });
          buf = buf.replace(/\r\n?/g, '\n');
          let idx;
          while ((idx = buf.indexOf('\n\n')) !== -1) {
            const event = buf.slice(0, idx);
            buf = buf.slice(idx + 2);
            const data = event
              .split('\n')
              .filter((l) => l.startsWith('data:'))
              .map((l) => l.slice(5).replace(/^ /, ''))
              .join('\n');
            if (!data) continue;
            if (data === '[DONE]') {
              done = true;
              break;
            }
            let token;
            try {
              token = JSON.parse(data).token;
            } catch {
              continue;
            }
            if (typeof token !== 'string') continue;
            start();
            res.write(`data: ${JSON.stringify({ token })}\n\n`);
          }
          if (done || clientGone) break;
        }
      } catch (err) {
        if (!clientGone) console.error('model stream failed', err.message);
        return fail();
      }

      if (clientGone) return;
      if (!done) {
        console.error('model stream ended without [DONE]');
        return fail();
      }
      start();
      res.end('data: [DONE]\n\n');
      ac.abort(); // release the upstream connection if anything follows [DONE]
    } finally {
      clearTimeout(timer);
      res.off('close', onClose);
    }
  };
}

module.exports = { createChat };
