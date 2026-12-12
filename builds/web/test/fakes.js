'use strict';

// Test-only stand-ins for DynamoDB and the model. Not used by the app at runtime.
const http = require('node:http');
const { marshall, unmarshall } = require('@aws-sdk/util-dynamodb');

function listen(server) {
  return new Promise((resolve) => server.listen(0, '127.0.0.1', () => resolve(`http://127.0.0.1:${server.address().port}`)));
}

function readBody(req) {
  return new Promise((resolve, reject) => {
    let s = '';
    req.setEncoding('utf8');
    req.on('data', (c) => (s += c));
    req.on('end', () => resolve(s));
    req.on('error', reject);
  });
}

// Supports exactly the operations and expressions the app uses.
function createFakeDynamo() {
  const items = new Map(); // "pk|sk" -> plain JS item
  const key = (pk, sk) => `${pk}|${sk}`;
  const stats = { calls: {} };

  function put(item) {
    items.set(key(item.pk, item.sk), structuredClone(item));
  }

  function error(res, type, message, extra = {}) {
    res.writeHead(400, { 'content-type': 'application/x-amz-json-1.0' });
    res.end(JSON.stringify({ __type: `com.amazonaws.dynamodb.v20120810#${type}`, message, ...extra }));
  }

  const handlers = {
    GetItem(body) {
      const k = unmarshall(body.Key);
      const it = items.get(key(k.pk, k.sk));
      return it ? { Item: marshall(it, { removeUndefinedValues: true }) } : {};
    },
    Query(body) {
      if (body.IndexName !== 'gsi1') throw new Error('only gsi1 supported');
      const vals = unmarshall(body.ExpressionAttributeValues);
      const kce = body.KeyConditionExpression;
      let filter;
      if (kce === 'gsi1pk = :pk') filter = (it) => it.gsi1pk === vals[':pk'];
      else if (kce === 'gsi1pk = :pk AND gsi1sk > :after') {
        filter = (it) => it.gsi1pk === vals[':pk'] && it.gsi1sk > vals[':after'];
      } else throw new Error(`unsupported KeyConditionExpression ${kce}`);
      let list = [...items.values()].filter((it) => it.gsi1pk !== undefined && filter(it));
      list.sort((a, b) => (a.gsi1sk < b.gsi1sk ? -1 : a.gsi1sk > b.gsi1sk ? 1 : 0));
      if (body.ScanIndexForward === false) list.reverse();
      if (body.ExclusiveStartKey) {
        const s = unmarshall(body.ExclusiveStartKey);
        const i = list.findIndex((it) => it.pk === s.pk && it.sk === s.sk);
        list = list.slice(i + 1);
      }
      const limit = body.Limit || Infinity;
      const page = list.slice(0, limit);
      const out = { Items: page.map((it) => marshall(it)), Count: page.length };
      if (list.length >= limit && page.length) {
        const last = page[page.length - 1];
        out.LastEvaluatedKey = marshall({ pk: last.pk, sk: last.sk, gsi1pk: last.gsi1pk, gsi1sk: last.gsi1sk });
      }
      return out;
    },
    TransactWriteItems(body, res) {
      const reasons = [];
      const ops = [];
      for (const ti of body.TransactItems) {
        if (ti.Put) {
          const item = unmarshall(ti.Put.Item);
          if (ti.Put.ConditionExpression !== 'attribute_not_exists(pk)') throw new Error('unsupported put cond');
          const ok = !items.has(key(item.pk, item.sk));
          reasons.push({ Code: ok ? 'None' : 'ConditionalCheckFailed' });
          ops.push(() => put(item));
        } else if (ti.Update) {
          const k = unmarshall(ti.Update.Key);
          const vals = unmarshall(ti.Update.ExpressionAttributeValues);
          if (ti.Update.UpdateExpression !== 'SET stock = stock - :qty' ||
            ti.Update.ConditionExpression !== 'attribute_exists(pk) AND stock >= :qty') {
            throw new Error('unsupported update');
          }
          const it = items.get(key(k.pk, k.sk));
          const ok = !!it && it.stock >= vals[':qty'];
          reasons.push({ Code: ok ? 'None' : 'ConditionalCheckFailed' });
          ops.push(() => { it.stock -= vals[':qty']; });
        } else throw new Error('unsupported transact item');
      }
      if (reasons.some((r) => r.Code !== 'None')) {
        error(res, 'TransactionCanceledException',
          `Transaction cancelled, please refer cancellation reasons for specific reasons [${reasons.map((r) => r.Code).join(', ')}]`,
          { CancellationReasons: reasons });
        return undefined;
      }
      ops.forEach((f) => f());
      return {};
    },
  };

  const server = http.createServer(async (req, res) => {
    const body = JSON.parse(await readBody(req));
    const op = String(req.headers['x-amz-target']).split('.')[1];
    stats.calls[op] = (stats.calls[op] || 0) + 1;
    const h = handlers[op];
    if (!h) return error(res, 'UnknownOperationException', op);
    try {
      const out = h(body, res);
      if (out === undefined) return;
      res.writeHead(200, { 'content-type': 'application/x-amz-json-1.0' });
      res.end(JSON.stringify(out));
    } catch (e) {
      error(res, 'ValidationException', e.message);
    }
  });

  return { server, items, put, stats, listen: () => listen(server), get: (pk, sk) => items.get(key(pk, sk)) };
}

// Model: prompt "fail" -> 500, "midway" -> drops after 3 tokens, otherwise `count` tokens 50 ms apart.
function createFakeModel(apiKey, { count = 10, interval = 50 } = {}) {
  const state = { closedEarly: 0, finished: 0, sent: 0 };
  const server = http.createServer(async (req, res) => {
    if (req.method !== 'POST' || req.url !== '/v1/stream') { res.writeHead(404); return res.end(); }
    if (req.headers['x-lwf38-key'] !== apiKey || req.headers['content-type'] !== 'application/json') {
      res.writeHead(401); return res.end();
    }
    const { prompt } = JSON.parse(await readBody(req));
    if (prompt === 'fail') { res.writeHead(500); return res.end('boom'); }
    res.writeHead(200, { 'content-type': 'text/event-stream' });
    let i = 0;
    let stopped = false;
    res.on('close', () => {
      if (!res.writableFinished) { stopped = true; state.closedEarly++; }
    });
    const tick = () => {
      if (stopped) return;
      if (prompt === 'midway' && i === 3) { res.destroy(); return; }
      if (i < count) {
        res.write(`data: ${JSON.stringify({ token: `t${i}"\n` })}\n\n`);
        state.sent++;
        i++;
        setTimeout(tick, interval);
      } else {
        res.end('data: [DONE]\n\n');
        state.finished++;
      }
    };
    setTimeout(tick, interval);
  });
  return { server, state, listen: () => listen(server) };
}

module.exports = { createFakeDynamo, createFakeModel };
