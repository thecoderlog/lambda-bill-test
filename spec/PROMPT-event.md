This folder holds a working Express API (SPEC.md describes it) that runs as an AWS Lambda Web Function, started from
index.js. Make the same app also run as a classic AWS Lambda function (an Event Function) behind a Lambda Function URL
whose invoke mode is RESPONSE_STREAM, so that /chat still streams its tokens as they arrive.

How the kit deploys this version: runtime nodejs26.x, Arm64, 512 MB memory, 30 s timeout, handler `lambda.handler`
(so a file `lambda.js` at the folder root that exports `handler`), the same environment variables as in SPEC.md
(Lambda sets AWS_REGION, but there is no AWS_LAMBDA_HTTP_ENDPOINT). Requests arrive as Function URL events (payload
format 2.0). Rules: no Lambda layers, no Lambda Web Adapter, no new npm dependencies (Node's built-ins and the Lambda
runtime's global `awslambda.streamifyResponse` and `awslambda.HttpResponseStream` are fine). Every endpoint must behave
exactly as before. Change as little of the existing code as you can, and keep index.js working as it is. You have no
AWS access; test what you can locally.

The work is done when lambda.js handles every endpoint in SPEC.md, including the streamed /chat, and you've checked
what you could. Don't stop before that. When you finish, say in one line what you changed.
