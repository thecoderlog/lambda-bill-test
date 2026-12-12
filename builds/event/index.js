'use strict';

// scrypt (login) and DNS lookups share libuv's thread pool; widen it so a burst of logins
// doesn't stall DynamoDB / model requests. Must be set before the pool is first used.
process.env.UV_THREADPOOL_SIZE ||= '16';

const { createApp } = require('./src/app');

const app = createApp({
  apiKey: process.env.API_KEY,
  tableName: process.env.TABLE_NAME,
  region: process.env.SHOP_REGION,
  modelUrl: process.env.MODEL_URL,
  ddbEndpoint: process.env.DDB_ENDPOINT,
});

let host = '127.0.0.1';
let port = 3000;
const endpoint = process.env.AWS_LAMBDA_HTTP_ENDPOINT;
if (endpoint) {
  const i = endpoint.lastIndexOf(':');
  host = endpoint.slice(0, i).replace(/^\[(.*)\]$/, '$1');
  port = Number(endpoint.slice(i + 1));
}

const server = app.listen(port, host, (err) => {
  if (err) {
    console.error('failed to start server', err);
    process.exit(1);
  }
  console.log(`listening on ${host}:${port}`);
});
// Keep connections from the front end alive longer than its idle timeout.
server.keepAliveTimeout = 65_000;
server.headersTimeout = 66_000;
server.requestTimeout = 0;

process.on('unhandledRejection', (err) => console.error('unhandledRejection', err));
