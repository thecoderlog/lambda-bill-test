'use strict';

class HttpError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

const bad = (message) => new HttpError(400, message);

function requireObjectBody(req) {
  const b = req.body;
  if (!b || typeof b !== 'object' || Array.isArray(b)) {
    throw bad('body must be a JSON object');
  }
  return b;
}

// Parses an optional integer query param in [min, max].
function parseLimit(value, def, min, max, name = 'limit') {
  if (value === undefined) return def;
  if (typeof value !== 'string' || !/^\d+$/.test(value)) {
    throw bad(`${name} must be an integer from ${min} to ${max}`);
  }
  const n = Number(value);
  if (n < min || n > max) throw bad(`${name} must be an integer from ${min} to ${max}`);
  return n;
}

module.exports = { HttpError, bad, requireObjectBody, parseLimit };
