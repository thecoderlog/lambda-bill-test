'use strict';

const crypto = require('node:crypto');
const http = require('node:http');
const https = require('node:https');
const { DynamoDBClient } = require('@aws-sdk/client-dynamodb');
const {
  DynamoDBDocumentClient,
  GetCommand,
  QueryCommand,
  TransactWriteCommand,
} = require('@aws-sdk/lib-dynamodb');
const { HttpError, bad, requireObjectBody, parseLimit } = require('./errors');

const CATEGORIES = new Set([
  'kitchen', 'dining', 'bath', 'bedroom', 'living', 'garden',
  'office', 'kids', 'lighting', 'storage', 'decor', 'textiles',
]);

const SKU_RE = /^[A-Za-z0-9_-]{1,64}$/;
const ORDER_ID_RE = /^[A-Za-z0-9_-]{1,64}$/;

function createDocClient(config) {
  const agentOpts = { keepAlive: true, maxSockets: 256 };
  const clientConfig = {
    region: config.region || 'us-east-2',
    maxAttempts: 4,
    requestHandler: {
      httpAgent: new http.Agent(agentOpts),
      httpsAgent: new https.Agent(agentOpts),
      connectionTimeout: 3000,
      requestTimeout: 10000,
    },
  };
  if (config.ddbEndpoint) clientConfig.endpoint = config.ddbEndpoint;
  return DynamoDBDocumentClient.from(new DynamoDBClient(clientConfig), {
    marshallOptions: { removeUndefinedValues: true },
  });
}

function toProduct(item) {
  return {
    sku: item.sku,
    name: item.name,
    category: item.category,
    price_cents: item.price_cents,
    stock: item.stock,
  };
}

function toOrder(item) {
  return {
    id: item.id,
    customer_id: item.customer_id,
    created_at: item.created_at,
    total_cents: item.total_cents,
    lines: (item.lines || []).map((l) => ({ sku: l.sku, qty: l.qty, price_cents: l.price_cents })),
  };
}

const isPosInt = (v) => Number.isSafeInteger(v) && v >= 1;

function validateOrder(body) {
  const { customer_id: customerId, lines } = body;
  if (!isPosInt(customerId)) throw bad('customer_id must be an integer 1 or more');
  if (!Array.isArray(lines) || lines.length < 1 || lines.length > 10) {
    throw bad('lines must be a list of 1 to 10 lines');
  }
  const seen = new Set();
  const out = [];
  for (const line of lines) {
    if (!line || typeof line !== 'object' || Array.isArray(line)) throw bad('each line must be an object');
    const { sku, qty } = line;
    if (typeof sku !== 'string' || !SKU_RE.test(sku)) throw bad('each line needs a valid sku');
    if (!Number.isInteger(qty) || qty < 1 || qty > 10) throw bad('qty must be an integer from 1 to 10');
    if (seen.has(sku)) throw bad(`sku ${sku} appears more than once`);
    seen.add(sku);
    out.push({ sku, qty });
  }
  return { customerId, lines: out };
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function createShop(config) {
  const doc = createDocClient(config);
  const table = config.tableName;

  async function fetchProduct(sku) {
    const r = await doc.send(new GetCommand({
      TableName: table,
      Key: { pk: `PRODUCT#${sku}`, sk: 'PRODUCT' },
    }));
    return r.Item;
  }

  async function getProduct(req, res) {
    const { sku } = req.params;
    if (!SKU_RE.test(sku)) throw new HttpError(404, 'not found');
    const item = await fetchProduct(sku);
    if (!item) throw new HttpError(404, 'not found');
    res.json(toProduct(item));
  }

  async function listProducts(req, res) {
    const { category, after } = req.query;
    if (category === undefined || category === '') throw bad('category is required');
    if (typeof category !== 'string' || !CATEGORIES.has(category)) throw bad('unknown category');
    const limit = parseLimit(req.query.limit, 20, 1, 50);
    if (after !== undefined && (typeof after !== 'string' || !SKU_RE.test(after))) {
      throw bad('after must be a sku');
    }

    const params = {
      TableName: table,
      IndexName: 'gsi1',
      KeyConditionExpression: 'gsi1pk = :pk',
      ExpressionAttributeValues: { ':pk': `CATEGORY#${category}` },
      ScanIndexForward: true,
      Limit: limit + 1,
    };
    if (after) {
      params.KeyConditionExpression += ' AND gsi1sk > :after';
      params.ExpressionAttributeValues[':after'] = after;
    }

    // Read one extra item so `next` is only set when more really follow.
    const items = [];
    let startKey;
    do {
      if (startKey) params.ExclusiveStartKey = startKey;
      params.Limit = limit + 1 - items.length;
      const r = await doc.send(new QueryCommand(params));
      items.push(...(r.Items || []));
      startKey = r.LastEvaluatedKey;
    } while (startKey && items.length < limit + 1);

    const more = items.length > limit;
    const page = items.slice(0, limit).map(toProduct);
    res.json({ items: page, next: more && page.length ? page[page.length - 1].sku : null });
  }

  async function createOrder(req, res) {
    const { customerId, lines } = validateOrder(requireObjectBody(req));

    const products = await Promise.all(lines.map((l) => fetchProduct(l.sku)));
    for (let i = 0; i < lines.length; i++) {
      if (!products[i]) throw new HttpError(404, `unknown sku ${lines[i].sku}`);
    }
    for (let i = 0; i < lines.length; i++) {
      if (!(Number(products[i].stock) >= lines[i].qty)) throw new HttpError(409, 'out of stock');
    }

    const orderLines = lines.map((l, i) => ({
      sku: l.sku,
      qty: l.qty,
      price_cents: Number(products[i].price_cents),
    }));
    const total = orderLines.reduce((s, l) => s + l.qty * l.price_cents, 0);
    const id = `N${crypto.randomBytes(8).toString('hex')}`;
    const createdAt = new Date().toISOString();
    const order = {
      id,
      customer_id: customerId,
      created_at: createdAt,
      total_cents: total,
      lines: orderLines,
    };

    const transactItems = [
      {
        Put: {
          TableName: table,
          Item: {
            pk: `ORDER#${id}`,
            sk: 'ORDER',
            gsi1pk: `CUSTOMER#${customerId}`,
            gsi1sk: `${createdAt}#${id}`,
            ...order,
          },
          ConditionExpression: 'attribute_not_exists(pk)',
        },
      },
      ...lines.map((l) => ({
        Update: {
          TableName: table,
          Key: { pk: `PRODUCT#${l.sku}`, sk: 'PRODUCT' },
          UpdateExpression: 'SET stock = stock - :qty',
          ConditionExpression: 'attribute_exists(pk) AND stock >= :qty',
          ExpressionAttributeValues: { ':qty': l.qty },
        },
      })),
    ];

    for (let attempt = 0; ; attempt++) {
      try {
        await doc.send(new TransactWriteCommand({ TransactItems: transactItems }));
        break;
      } catch (err) {
        if (err.name !== 'TransactionCanceledException') throw err;
        const reasons = err.CancellationReasons || [];
        const codes = reasons.map((r) => r && r.Code);
        if (codes.slice(1).includes('ConditionalCheckFailed')) {
          throw new HttpError(409, 'out of stock');
        }
        const retryable = codes.some((c) => c === 'TransactionConflict' || c === 'ThrottlingError' ||
          c === 'ProvisionedThroughputExceeded');
        if (!retryable || attempt >= 6) throw err;
        await sleep(20 * 2 ** attempt + Math.random() * 30);
      }
    }

    res.status(201).json(order);
  }

  async function getOrder(req, res) {
    const { id } = req.params;
    if (!ORDER_ID_RE.test(id)) throw new HttpError(404, 'not found');
    const r = await doc.send(new GetCommand({
      TableName: table,
      Key: { pk: `ORDER#${id}`, sk: 'ORDER' },
    }));
    if (!r.Item) throw new HttpError(404, 'not found');
    res.json(toOrder(r.Item));
  }

  async function listCustomerOrders(req, res) {
    const { id } = req.params;
    if (!/^\d+$/.test(id) || !isPosInt(Number(id))) throw bad('customer id must be an integer 1 or more');
    const limit = parseLimit(req.query.limit, 20, 1, 50);
    const items = [];
    let startKey;
    do {
      const r = await doc.send(new QueryCommand({
        TableName: table,
        IndexName: 'gsi1',
        KeyConditionExpression: 'gsi1pk = :pk',
        ExpressionAttributeValues: { ':pk': `CUSTOMER#${Number(id)}` },
        ScanIndexForward: false,
        Limit: limit - items.length,
        ExclusiveStartKey: startKey,
      }));
      items.push(...(r.Items || []));
      startKey = r.LastEvaluatedKey;
    } while (startKey && items.length < limit);
    res.json({ items: items.slice(0, limit).map(toOrder) });
  }

  return { doc, getProduct, listProducts, createOrder, getOrder, listCustomerOrders };
}

module.exports = { createShop, CATEGORIES };
