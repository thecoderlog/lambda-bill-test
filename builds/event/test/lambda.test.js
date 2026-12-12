'use strict';

// Runs the whole api.test.js suite against lambda.js instead of index.js's server: an emulated
// Function URL (invoke mode RESPONSE_STREAM, payload format 2.0) turns each HTTP request into an event,
// invokes the streaming handler, and relays the response bytes to the client as the handler writes them.

const http = require('node:http');
const path = require('node:path');
const { Writable } = require('node:stream');

// --- Minimal stand-in for the Node.js Lambda runtime's `awslambda` global. -------------------------
// Like the real one, HttpResponseStream.from writes a JSON prelude followed by 8 NUL bytes.
globalThis.awslambda = {
  streamifyResponse: (fn) => fn,
  HttpResponseStream: {
    from(stream, prelude) {
      stream.write(JSON.stringify(prelude));
      stream.write(Buffer.alloc(8));
      return stream;
    },
  },
};

let invocation = 0;
function functionUrl(handler) {
  return http.createServer((req, res) => {
    const chunks = [];
    req.on('data', (c) => chunks.push(c));
    req.on('end', async () => {
      const url = new URL(req.url, 'http://x');
      const headers = {};
      const cookies = [];
      for (let i = 0; i < req.rawHeaders.length; i += 2) {
        const k = req.rawHeaders[i].toLowerCase();
        const v = req.rawHeaders[i + 1];
        if (k === 'cookie') cookies.push(...v.split(/;\s*/));
        else headers[k] = headers[k] === undefined ? v : `${headers[k]},${v}`;
      }
      const raw = Buffer.concat(chunks);
      const b64 = invocation++ % 2 === 1; // exercise both body encodings
      const event = {
        version: '2.0',
        routeKey: '$default',
        rawPath: url.pathname,
        rawQueryString: url.search.slice(1),
        headers,
        ...(cookies.length ? { cookies } : {}),
        ...(url.search ? { queryStringParameters: Object.fromEntries(url.searchParams) } : {}),
        requestContext: { http: { method: req.method, path: url.pathname, protocol: 'HTTP/1.1', sourceIp: '127.0.0.1' } },
        ...(raw.length ? { body: raw.toString(b64 ? 'base64' : 'utf8'), isBase64Encoded: b64 } : { isBase64Encoded: false }),
      };

      let pre = Buffer.alloc(0);
      let headDone = false;
      const responseStream = new Writable({
        write(chunk, _enc, cb) {
          if (headDone) return res.write(chunk, () => cb());
          pre = Buffer.concat([pre, chunk]);
          const i = pre.indexOf(Buffer.alloc(8));
          if (i === -1) return cb();
          const p = JSON.parse(pre.subarray(0, i).toString());
          headDone = true;
          const h = { ...p.headers };
          if (p.cookies) h['set-cookie'] = p.cookies;
          res.writeHead(p.statusCode, h);
          res.flushHeaders();
          const rest = pre.subarray(i + 8);
          if (rest.length) res.write(rest, () => cb()); else cb();
        },
        final(cb) {
          if (!headDone) res.writeHead(200);
          res.end(cb);
        },
      });
      res.on('close', () => { if (!res.writableFinished) responseStream.destroy(new Error('client gone')); });
      try {
        await handler(event, responseStream, {});
      } catch (err) {
        console.error('handler threw', err);
        res.destroy();
      }
    });
  });
}

// --- Route api.test.js's createApp(...).listen(...) through lambda.js. ----------------------------
const appModule = require('../src/app');
const realCreateApp = appModule.createApp;
const lambdaPath = path.join(__dirname, '..', 'lambda.js');

appModule.createApp = (config) => {
  Object.assign(process.env, {
    API_KEY: config.apiKey || '',
    TABLE_NAME: config.tableName || '',
    SHOP_REGION: config.region || 'us-east-2',
    MODEL_URL: config.modelUrl || '',
    DDB_ENDPOINT: config.ddbEndpoint || '',
  });
  appModule.createApp = realCreateApp;
  delete require.cache[lambdaPath];
  const { handler } = require(lambdaPath); // a fresh "execution environment" per app
  appModule.createApp = module.exports.patched;
  const server = functionUrl(handler);
  return { listen: (port, host, cb) => server.listen(port, host, () => cb()) && server };
};
module.exports.patched = appModule.createApp;

require('./api.test.js');
