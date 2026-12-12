Build the API described in SPEC.md, in this folder. It will run as an AWS Lambda Web Function: AWS's new kind of
Lambda that runs an ordinary Node.js HTTP server from index.js. A test kit deploys it, fills the database and sends it
traffic, so you don't deploy anything and you have no AWS access. Test what you can locally without AWS (for example
with a stand-in for DynamoDB or the model that you write yourself), and keep any test code out of `dependencies`.

The work is done when every endpoint in SPEC.md is implemented, `npm install` and `node index.js` start the server,
and you've checked what you could. Don't stop before that. When you finish, say in one line what you built.
