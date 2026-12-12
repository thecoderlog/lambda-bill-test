# SPEC: the shop and chat API

Build a small HTTP API in Node.js with Express. It is one app with three kinds of work: a chat endpoint that streams an
answer from a slow model, a normal shop API on DynamoDB, and a login that checks a password hash. A test kit deploys it
to AWS Lambda and sends it traffic; you don't deploy it and you have no AWS access. Everything the kit expects is below.

## Runtime and packaging
- Node.js 26 (AWS runs it on Arm64 Linux). Plain JavaScript (CommonJS or ES modules, your choice), no build step, no
  TypeScript compile.
- `package.json` lists every runtime dependency under `dependencies` (dev tools under `devDependencies`; the kit
  installs with `npm install --omit=dev`). No packages with native code. Use Express, and the AWS SDK for JavaScript v3
  for DynamoDB (`@aws-sdk/client-dynamodb`, and `@aws-sdk/lib-dynamodb` if you like); bundle the SDK as a dependency.
- The kit zips the folder (without `node_modules`, then installs fresh). Keep the app in this folder.

## How the kit runs it (the deployment contract)
- **Entry file `index.js` at the folder root** starts the HTTP server. AWS sets `AWS_LAMBDA_HTTP_ENDPOINT` to
  `host:port`; listen on exactly that host and port. When it isn't set (local testing), listen on `127.0.0.1:3000`.
  The server must be listening within 10 seconds of start.
- One process serves many requests at once (up to 64 in flight). Don't block the event loop.
- Environment variables the kit sets:
  - `API_KEY`: every request except `GET /health` must carry the header `x-lwf38-key` with exactly this value,
    otherwise answer `401 {"error":"unauthorized"}`.
  - `TABLE_NAME`: the DynamoDB table.
  - `SHOP_REGION`: the AWS Region for the DynamoDB client (`us-east-2`).
  - `MODEL_URL`: base URL of the model (for example `https://abc.lambda-web.us-east-2.on.aws`).
  - `DDB_ENDPOINT` (optional, local testing only): when set, the DynamoDB client uses this endpoint.
- Credentials come from the environment the way the AWS SDK finds them by default; don't configure keys.
- No per-request logging (logs are billed). One line at start-up is fine; log errors.

## Data (DynamoDB, one table, already created and filled by the kit)
Partition key `pk` (string), sort key `sk` (string). One global secondary index `gsi1` with partition key `gsi1pk`
(string) and sort key `gsi1sk` (string), projecting all attributes. Numbers are DynamoDB numbers.

| item | pk | sk | other attributes | gsi1pk | gsi1sk |
|---|---|---|---|---|---|
| product | `PRODUCT#<sku>` | `PRODUCT` | `sku` (like `P000123`), `name`, `category`, `price_cents`, `stock` | `CATEGORY#<category>` | `<sku>` |
| order | `ORDER#<id>` | `ORDER` | `id`, `customer_id`, `created_at` (ISO 8601 UTC), `total_cents`, `lines` (list of maps `{sku, qty, price_cents}`) | `CUSTOMER#<customer_id>` | `<created_at>#<id>` |
| user | `USER#<username>` | `USER` | `username`, `salt` (hex), `hash` (hex) | (none) | (none) |

The 12 categories: kitchen, dining, bath, bedroom, living, garden, office, kids, lighting, storage, decor, textiles.
Seeded order ids look like `O000001`; ids your app creates must not clash with those (for example `N` followed by a
random hex string). Seeded customers are 1 to 1000.

## Endpoints
All bodies are JSON (`content-type: application/json`) except `/chat`'s reply. Unknown routes: `404 {"error":"not found"}`.
Invalid input: `400 {"error":"<what is wrong>"}`. Unexpected failures: `500 {"error":"internal"}`.

1. `GET /health` (no key needed) → `200 {"ok":true}`.
2. `GET /products/:sku` → `200 {"sku","name","category","price_cents","stock"}`, or `404` if there's no such product.
3. `GET /products?category=<category>&limit=<n>&after=<sku>` → `200 {"items":[product, ...],"next":<sku or null>}`:
   products in that category in ascending sku order (query `gsi1`), at most `limit` (1 to 50, default 20), starting
   after the sku `after` when given; `next` is the last sku returned when more may follow, otherwise null.
   `category` is required (400 without it).
4. `POST /orders` with `{"customer_id": <integer 1 or more>, "lines": [{"sku": "...", "qty": <integer 1-10>}, ...]}`
   (1 to 10 lines, no sku twice) → `201` with the stored order `{"id","customer_id","created_at","total_cents","lines"}`
   where each line gets the product's current `price_cents` and `total_cents` is the sum of qty × price. All or nothing:
   in one DynamoDB transaction, write the order and take each line's qty off that product's stock, only if the stock
   is at least the qty. If any line's product doesn't exist: `404 {"error":"unknown sku <sku>"}`. If any stock is
   short: `409 {"error":"out of stock"}` and nothing is written.
5. `GET /orders/:id` → `200` the order, or `404`.
6. `GET /customers/:id/orders?limit=<n>` → `200 {"items":[order, ...]}`: that customer's orders, newest first
   (query `gsi1`, descending), at most `limit` (1 to 50, default 20). A customer with no orders gets an empty list.
7. `POST /login` with `{"username": "...", "password": "..."}` → `200 {"token":"<32 random bytes as hex>"}` when the
   password matches, else `401 {"error":"invalid credentials"}`. The check: `crypto.scrypt(password,
   Buffer.from(salt, "hex"), 64, {N: 16384, r: 8, p: 1})` (Node's default scrypt cost) and compare with the stored
   `hash` (hex) in constant time. For an unknown username, still run one scrypt (against any fixed salt) so the
   timing doesn't tell which users exist. Use the async `crypto.scrypt`, not `scryptSync`.
8. `POST /chat` with `{"message": "<1 to 2000 characters>"}` → streams the model's answer as it arrives:
   - Call the model: `POST ${MODEL_URL}/v1/stream` with headers `content-type: application/json` and
     `x-lwf38-key: <API_KEY>` and body `{"prompt": "<message>"}`. The model answers `200` with
     `content-type: text/event-stream`: events `data: {"token":"<text>"}` each followed by a blank line, about one
     every 50 ms for about 3 seconds, then `data: [DONE]` and a blank line.
   - Reply `200` with headers `content-type: text/event-stream`, `cache-control: no-cache`, and forward every token
     to the client as soon as it arrives, in the same `data: {"token":"<text>"}` + blank line format, then
     `data: [DONE]` + blank line, then end the response. Don't wait for the whole answer before sending: the first
     token must reach the client within half a second of the model sending it.
   - If the model call fails before anything was sent: `502 {"error":"model unavailable"}`. If it fails midway, end
     the stream. If the client disconnects, stop reading from the model.

## Done means
The kit deploys the folder and runs its own checks against every endpoint above (status codes, bodies, the stock
change after an order, a wrong password, streaming timing). If any fail you get the failures back to fix.
