'use strict';

const crypto = require('node:crypto');
const { promisify } = require('node:util');
const { GetCommand } = require('@aws-sdk/lib-dynamodb');
const { HttpError, bad, requireObjectBody } = require('./errors');

const scrypt = promisify(crypto.scrypt);
const SCRYPT_OPTS = { N: 16384, r: 8, p: 1, maxmem: 64 * 1024 * 1024 };
const KEYLEN = 64;
const DUMMY_SALT = Buffer.from('6c7766333864756d6d7973616c743031', 'hex');
const DUMMY_HASH = Buffer.alloc(KEYLEN);

function createLogin(doc, table) {
  return async function login(req, res) {
    const { username, password } = requireObjectBody(req);
    if (typeof username !== 'string' || username.length < 1 || username.length > 256) {
      throw bad('username must be a non-empty string');
    }
    if (typeof password !== 'string' || password.length > 1024) {
      throw bad('password must be a string');
    }

    const r = await doc.send(new GetCommand({
      TableName: table,
      Key: { pk: `USER#${username}`, sk: 'USER' },
    }));
    const user = r.Item;

    let salt = DUMMY_SALT;
    let expected = DUMMY_HASH;
    const valid = !!(user && typeof user.salt === 'string' && typeof user.hash === 'string');
    if (valid) {
      salt = Buffer.from(user.salt, 'hex');
      expected = Buffer.from(user.hash, 'hex');
    }

    const derived = await scrypt(password, salt, KEYLEN, SCRYPT_OPTS);
    const sameLen = expected.length === derived.length;
    const match = crypto.timingSafeEqual(derived, sameLen ? expected : derived) && sameLen && valid;

    if (!match) throw new HttpError(401, 'invalid credentials');
    res.json({ token: crypto.randomBytes(32).toString('hex') });
  };
}

module.exports = { createLogin };
