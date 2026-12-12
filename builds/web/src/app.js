'use strict';

const express = require('express');
const { createShop } = require('./shop');
const { createLogin } = require('./login');
const { createChat } = require('./chat');
const { HttpError } = require('./errors');

function createApp(config) {
  const shop = createShop(config);
  const login = createLogin(shop.doc, config.tableName);
  const chat = createChat(config);

  const app = express();
  app.disable('x-powered-by');
  app.disable('etag');
  app.set('query parser', 'simple');

  app.get('/health', (req, res) => res.json({ ok: true }));

  app.use((req, res, next) => {
    const key = req.get('x-lwf38-key');
    if (!config.apiKey || key !== config.apiKey) {
      return res.status(401).json({ error: 'unauthorized' });
    }
    next();
  });

  app.use(express.json({ limit: '64kb' }));

  app.get('/products/:sku', shop.getProduct);
  app.get('/products', shop.listProducts);
  app.post('/orders', shop.createOrder);
  app.get('/orders/:id', shop.getOrder);
  app.get('/customers/:id/orders', shop.listCustomerOrders);
  app.post('/login', login);
  app.post('/chat', chat);

  app.use((req, res) => res.status(404).json({ error: 'not found' }));

  // eslint-disable-next-line no-unused-vars
  app.use((err, req, res, next) => {
    if (res.headersSent) {
      res.destroy();
      return;
    }
    if (err instanceof HttpError) {
      return res.status(err.status).json({ error: err.message });
    }
    if (err && err.type === 'entity.parse.failed') {
      return res.status(400).json({ error: 'body must be valid JSON' });
    }
    if (err && err.type === 'entity.too.large') {
      return res.status(400).json({ error: 'body too large' });
    }
    if (err && typeof err.status === 'number' && err.status >= 400 && err.status < 500) {
      return res.status(400).json({ error: 'bad request' });
    }
    console.error('request failed', req.method, req.path, err);
    res.status(500).json({ error: 'internal' });
  });

  return app;
}

module.exports = { createApp };
