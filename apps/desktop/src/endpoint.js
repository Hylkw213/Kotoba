// Where one of the Python processes (the api, an engine) listens. On Linux
// that's a unix socket path (ADR 0030): a plain string. Windows has no unix
// sockets that Python's asyncio and uvicorn can serve on, so there it's
// `{ host: "127.0.0.1", port }`, a loopback TCP port that only answers
// requests carrying the launch token (ADR 0037). Everything that connects
// (src/scheme.js, src/procs.js, src/phone/) passes an endpoint through
// connectOpts() into node:http's request options.
"use strict";

const net = require("node:net");

const LOOPBACK = "127.0.0.1";

// node:http request options for `endpoint`. A function is called first:
// a long-lived user (the phone service) gets `() => current endpoint`, since
// on Windows a Retry restarts the api on a different port.
function connectOpts(endpoint) {
  if (typeof endpoint === "function") return connectOpts(endpoint());
  if (typeof endpoint === "string") return { socketPath: endpoint };
  if (endpoint && typeof endpoint === "object" && Number.isInteger(endpoint.port)) return { host: endpoint.host || LOOPBACK, port: endpoint.port };
  throw new Error(`not an endpoint: ${JSON.stringify(endpoint)}`);
}

function isTcp(endpoint) {
  return typeof endpoint === "object" && endpoint !== null;
}

// http://127.0.0.1:<port> for a TCP endpoint (the api's ENGINE_URL_KOKORO).
function tcpUrl(endpoint) {
  return `http://${endpoint.host || LOOPBACK}:${endpoint.port}`;
}

// A loopback port nothing listens on right now. The OS picks it; we close
// the listener again and hand the number to the process that will bind it.
// Another program could grab it in between (and then receive the launch
// token), so the app only uses this for dev mode's uvicorn --reload; the
// release build has the api and engine bind port 0 themselves and report it
// (`{ port: 0 }` endpoints, see src/procs.js).
function freePort({ createServer = net.createServer } = {}) {
  return new Promise((resolve, reject) => {
    const srv = createServer();
    srv.unref?.();
    srv.on("error", reject);
    srv.listen(0, LOOPBACK, () => {
      const { port } = /** @type {net.AddressInfo} */ (srv.address());
      srv.close(() => resolve(port));
    });
  });
}

module.exports = { LOOPBACK, connectOpts, isTcp, tcpUrl, freePort };
