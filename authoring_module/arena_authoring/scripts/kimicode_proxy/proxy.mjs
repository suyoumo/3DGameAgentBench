#!/usr/bin/env node
import { timingSafeEqual } from "node:crypto";
import http from "node:http";
import https from "node:https";
import fs from "node:fs/promises";
import path from "node:path";
// Arena-owned single-file build of the kimicode failover proxy.
//
// Vendored on 2026-09-12 from the local kimicode launcher project
// (claude_continue/kimicode), including its quota-wording fix: upstream
// api.kimi.com answers a spent 5-hour window with HTTP 403
// access_terminated_error ("You've reached your 5-hour usage limit. Your
// quota will reset ..."), which earlier markers never matched, so the proxy
// passed the 403 through without rotating keys.  Run it with:
//
//   node proxy.mjs --credentials keys.json --state state.json \
//       --upstream https://api.kimi.com/coding/v1 --client-token <token> \
//       --host 127.0.0.1 --port 17837
//
// keys.json: {"version":1,"keys":["<key1>","<key2>"]} (mode 600)
// state.json is created on demand.  See README.md in this directory.


const CREDENTIALS_VERSION = 1;
const STATE_VERSION = 1;

class KimicodeConfigError extends Error {
  constructor(message) {
    super(message);
    this.name = "KimicodeConfigError";
  }
}

async function loadCredentials(filePath) {
  let raw;
  try {
    raw = await readJson(filePath, "KimiCode key configuration");
  } catch (error) {
    if (error?.code === "ENOENT") {
      throw new KimicodeConfigError("KimiCode is not configured yet. Run `kimicode setup` to enter exactly two authorized keys.");
    }
    throw error;
  }
  if (raw.version !== CREDENTIALS_VERSION || !Array.isArray(raw.keys)) {
    throw new KimicodeConfigError("KimiCode key configuration has an unsupported format. Run `kimicode setup` again.");
  }

  const keys = raw.keys.map((key) => typeof key === "string" ? key.trim() : "");
  if (keys.length !== 2 || keys.some((key) => key.length === 0)) {
    throw new KimicodeConfigError("KimiCode requires exactly two non-empty keys. Run `kimicode setup`.");
  }
  if (keys[0] === keys[1]) {
    throw new KimicodeConfigError("The two KimiCode keys are identical. Configure two different authorized keys.");
  }

  return keys;
}

async function saveCredentials(filePath, keys) {
  const normalized = keys.map((key) => typeof key === "string" ? key.trim() : "");
  if (normalized.length !== 2 || normalized.some((key) => key.length === 0)) {
    throw new KimicodeConfigError("Exactly two non-empty keys are required.");
  }
  if (normalized[0] === normalized[1]) {
    throw new KimicodeConfigError("The two keys must be different.");
  }

  await writePrivateJson(filePath, {
    version: CREDENTIALS_VERSION,
    keys: normalized
  });
}

function initialState() {
  return {
    version: STATE_VERSION,
    activeKeyIndex: 0,
    exhausted: [null, null]
  };
}

async function loadState(filePath) {
  try {
    const raw = await readJson(filePath, "KimiCode state");
    return normalizeState(raw);
  } catch (error) {
    if (error.code === "ENOENT") {
      return initialState();
    }
    if (error instanceof KimicodeConfigError) {
      return initialState();
    }
    throw error;
  }
}

async function saveState(filePath, state) {
  await writePrivateJson(filePath, normalizeState(state));
}

function normalizeState(raw) {
  const state = initialState();
  if (!raw || typeof raw !== "object") {
    return state;
  }

  if (raw.activeKeyIndex === 0 || raw.activeKeyIndex === 1) {
    state.activeKeyIndex = raw.activeKeyIndex;
  }
  if (Array.isArray(raw.exhausted)) {
    state.exhausted = [0, 1].map((index) => normalizeExhaustedEntry(raw.exhausted[index]));
  }
  return state;
}

function selectAvailableKey(state, excludedIndex = null) {
  const order = [state.activeKeyIndex, 0, 1];
  for (const index of [...new Set(order)]) {
    if (index !== excludedIndex && state.exhausted[index] === null) {
      return index;
    }
  }
  return null;
}

function markKeyExhausted(state, keyIndex, reason = "quota_exhausted") {
  const next = normalizeState(state);
  next.exhausted[keyIndex] = {
    at: new Date().toISOString(),
    reason
  };
  const replacement = selectAvailableKey(next, keyIndex);
  if (replacement !== null) {
    next.activeKeyIndex = replacement;
  }
  return next;
}

function setActiveKey(state, keyIndex) {
  const next = normalizeState(state);
  if (keyIndex === 0 || keyIndex === 1) {
    next.activeKeyIndex = keyIndex;
  }
  return next;
}

function selectKeyManually(state, keyIndex) {
  const next = setActiveKey(state, keyIndex);
  if (keyIndex === 0 || keyIndex === 1) {
    // A deliberate selection is also an explicit request to try this key again.
    next.exhausted[keyIndex] = null;
  }
  return next;
}

async function readJson(filePath, label) {
  let text;
  try {
    text = await fs.readFile(filePath, "utf8");
  } catch (error) {
    if (error.code === "ENOENT") {
      error.code = "ENOENT";
    }
    throw error;
  }

  try {
    return JSON.parse(text);
  } catch {
    throw new KimicodeConfigError(`${label} is not valid JSON: ${filePath}`);
  }
}

async function writePrivateJson(filePath, value) {
  const directory = path.dirname(filePath);
  await fs.mkdir(directory, { recursive: true, mode: 0o700 });

  const temporary = `${filePath}.${process.pid}.${Date.now()}.tmp`;
  await fs.writeFile(temporary, `${JSON.stringify(value, null, 2)}\n`, {
    encoding: "utf8",
    mode: 0o600
  });
  await fs.chmod(temporary, 0o600);
  await fs.rename(temporary, filePath);
  await fs.chmod(filePath, 0o600);
}

function normalizeExhaustedEntry(value) {
  if (!value || typeof value !== "object") {
    return null;
  }
  const at = typeof value.at === "string" ? value.at : new Date().toISOString();
  const reason = typeof value.reason === "string" ? value.reason : "quota_exhausted";
  return { at, reason };
}


const MAX_REQUEST_BODY_BYTES = 64 * 1024 * 1024;
const MAX_ERROR_BODY_BYTES = 4 * 1024 * 1024;

async function startProxy(options) {
  const credentials = await loadCredentials(options.credentialsPath);
  const stateStore = new StateStore(options.statePath);
  const upstreamBaseUrl = normalizeBaseUrl(options.upstreamBaseUrl);
  const logger = options.logger ?? (() => {});
  const sockets = new Set();

  const server = http.createServer((request, response) => {
    handleRequest({ request, response, credentials, stateStore, upstreamBaseUrl, clientToken: options.clientToken, logger })
      .catch((error) => {
        logger(`request failed: ${error.message}`);
        if (!response.headersSent) {
          sendJson(response, error.statusCode ?? 502, {
            error: {
              message: error.publicMessage ?? "KimiCode could not reach the upstream provider.",
              type: "kimicode_proxy_error"
            }
          });
        } else {
          response.destroy(error);
        }
      });
  });
  server.on("connection", (socket) => {
    sockets.add(socket);
    socket.once("close", () => sockets.delete(socket));
  });

  await listen(server, options.host ?? "127.0.0.1", options.port ?? 0);
  const address = server.address();
  if (!address || typeof address === "string") {
    throw new Error("KimiCode proxy did not receive a TCP address.");
  }

  return {
    host: address.address,
    port: address.port,
    async close() {
      await new Promise((resolve, reject) => {
        server.close((error) => error ? reject(error) : resolve());
        // Kimi may leave a keep-alive connection open after its child process exits.
        server.closeAllConnections?.();
        for (const socket of sockets) {
          socket.destroy();
        }
      });
    }
  };
}

async function handleRequest(context) {
  const { request, response, clientToken, logger } = context;
  const requestPath = new URL(request.url ?? "/", "http://127.0.0.1").pathname;

  if (request.method === "GET" && requestPath === "/healthz") {
    const state = await context.stateStore.read();
    sendJson(response, 200, {
      status: "ok",
      activeKey: state.activeKeyIndex + 1,
      exhaustedKeys: state.exhausted.map((entry) => entry !== null)
    });
    return;
  }

  if (!hasValidClientToken(request.headers.authorization, clientToken)) {
    sendJson(response, 401, {
      error: {
        message: "KimiCode proxy authentication failed.",
        type: "authentication_error"
      }
    });
    return;
  }

  const body = await readRequestBody(request, MAX_REQUEST_BODY_BYTES);
  const state = await context.stateStore.read();
  const initialKeyIndex = selectAvailableKey(state);
  if (initialKeyIndex === null) {
    sendJson(response, 429, {
      error: {
        message: "Both KimiCode keys are marked quota-exhausted. Wait for a quota refresh, then run `kimicode reset`.",
        type: "insufficient_quota",
        code: "kimicode_all_keys_exhausted"
      }
    });
    return;
  }
  const initial = await forwardRequest(context, body, initialKeyIndex);

  if (!isClientError(initial.response.statusCode)) {
    pipeUpstreamResponse(response, initial.response);
    return;
  }

  const initialBody = await readResponseBody(initial.response, MAX_ERROR_BODY_BYTES);
  if (!isQuotaExhausted(initial.response.statusCode, initial.response.headers, initialBody)) {
    sendBufferedResponse(response, initial.response, initialBody);
    return;
  }

  const exhaustedState = await context.stateStore.markExhausted(initialKeyIndex);
  const replacementKeyIndex = selectAvailableKey(exhaustedState, initialKeyIndex);
  if (replacementKeyIndex === null) {
    logger(`Key ${initialKeyIndex + 1} reported quota exhaustion; both configured keys are exhausted.`);
    sendBufferedResponse(response, initial.response, initialBody);
    return;
  }

  await context.stateStore.setActive(replacementKeyIndex);
  logger(`Key ${initialKeyIndex + 1} reported quota exhaustion; retrying with Key ${replacementKeyIndex + 1}.`);
  const retry = await forwardRequest(context, body, replacementKeyIndex);

  if (!isClientError(retry.response.statusCode)) {
    pipeUpstreamResponse(response, retry.response);
    return;
  }

  const retryBody = await readResponseBody(retry.response, MAX_ERROR_BODY_BYTES);
  if (isQuotaExhausted(retry.response.statusCode, retry.response.headers, retryBody)) {
    await context.stateStore.markExhausted(replacementKeyIndex);
    logger(`Key ${replacementKeyIndex + 1} also reported quota exhaustion.`);
  }
  sendBufferedResponse(response, retry.response, retryBody);
}

async function forwardRequest(context, body, keyIndex) {
  const target = buildUpstreamUrl(context.upstreamBaseUrl, context.request.url ?? "/");
  const headers = buildUpstreamHeaders(context.request.headers, context.credentials[keyIndex], body.length);
  const response = await requestUpstream(target, {
    method: context.request.method ?? "POST",
    headers,
    body
  });
  return { response, keyIndex };
}

function buildUpstreamHeaders(incomingHeaders, apiKey, contentLength) {
  const headers = {};
  const hopByHop = new Set([
    "authorization",
    "connection",
    "content-length",
    "host",
    "keep-alive",
    "proxy-authorization",
    "proxy-connection",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade"
  ]);

  for (const [name, value] of Object.entries(incomingHeaders)) {
    if (hopByHop.has(name.toLowerCase()) || value === undefined) {
      continue;
    }
    headers[name] = Array.isArray(value) ? value.join(", ") : value;
  }

  headers.authorization = `Bearer ${apiKey}`;
  headers["content-length"] = String(contentLength);
  // Error payloads must be inspectable before a retry decision is made.
  headers["accept-encoding"] = "identity";
  return headers;
}

function requestUpstream(target, options) {
  const client = target.protocol === "https:" ? https : http;
  return new Promise((resolve, reject) => {
    const upstream = client.request(target, {
      method: options.method,
      headers: options.headers
    }, resolve);
    upstream.once("error", reject);
    upstream.end(options.body);
  });
}

function buildUpstreamUrl(baseUrl, requestUrl) {
  const incoming = new URL(requestUrl, "http://127.0.0.1");
  let requestPath = incoming.pathname;
  if (requestPath === "/v1") {
    requestPath = "/";
  } else if (requestPath.startsWith("/v1/")) {
    requestPath = requestPath.slice(3);
  }

  const base = new URL(baseUrl);
  const basePath = base.pathname.replace(/\/+$/, "");
  return new URL(`${base.protocol}//${base.host}${basePath}${requestPath}${incoming.search}`);
}

function normalizeBaseUrl(value) {
  const parsed = new URL(value);
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    throw new Error("KimiCode upstream URL must use http or https.");
  }
  parsed.hash = "";
  return parsed.toString().replace(/\/+$/, "");
}

function hasValidClientToken(authorization, expectedToken) {
  if (typeof authorization !== "string" || !expectedToken) {
    return false;
  }
  const match = authorization.match(/^Bearer\s+(.+)$/i);
  if (!match) {
    return false;
  }
  const received = Buffer.from(match[1]);
  const expected = Buffer.from(expectedToken);
  return received.length === expected.length && timingSafeEqual(received, expected);
}

async function readRequestBody(request, maximumBytes) {
  const chunks = [];
  let total = 0;
  for await (const chunk of request) {
    total += chunk.length;
    if (total > maximumBytes) {
      const error = new Error("KimiCode request body is too large to retry safely.");
      error.statusCode = 413;
      error.publicMessage = "KimiCode request body is too large to retry safely.";
      throw error;
    }
    chunks.push(chunk);
  }
  return Buffer.concat(chunks);
}

async function readResponseBody(response, maximumBytes) {
  const chunks = [];
  let total = 0;
  for await (const chunk of response) {
    total += chunk.length;
    if (total > maximumBytes) {
      const error = new Error("Upstream error response is too large to inspect.");
      error.statusCode = 502;
      throw error;
    }
    chunks.push(chunk);
  }
  return Buffer.concat(chunks);
}

function isClientError(statusCode) {
  return typeof statusCode === "number" && statusCode >= 400 && statusCode < 500;
}

// Generic rate-limit responses are intentionally excluded. Only explicit quota exhaustion can rotate keys.
function isQuotaExhausted(statusCode, _headers, body) {
  if (!isClientError(statusCode)) {
    return false;
  }

  const text = body.toString("utf8", 0, Math.min(body.length, 256 * 1024)).toLowerCase();
  const markers = [
    /insufficient[_\s-]?quota/,
    /quota[_\s-]?(?:exceeded|exhausted|depleted)/,
    /billing[_\s-]?(?:hard[_\s-]?limit|limit[_\s-]?reached)/,
    /(?:insufficient|not enough)[_\s-]?(?:balance|credit)/,
    /you(?:'|\u2019)?ve reached your (?:[^.]{0,24})?usage limit/,
    /quota will (?:be refreshed|reset)/,
    /access_terminated_error/,
    /(?:额度|配额|余额).{0,12}(?:不足|耗尽|用尽|已达|上限)/,
    /(?:用量|使用量).{0,12}(?:不足|耗尽|用尽|已达|上限)/
  ];
  return markers.some((marker) => marker.test(text));
}

function pipeUpstreamResponse(response, upstream) {
  response.writeHead(upstream.statusCode ?? 502, responseHeaders(upstream.headers));
  upstream.once("error", (error) => response.destroy(error));
  upstream.pipe(response);
}

function sendBufferedResponse(response, upstream, body) {
  response.writeHead(upstream.statusCode ?? 502, responseHeaders(upstream.headers));
  response.end(body);
}

function responseHeaders(headers) {
  const result = {};
  const hopByHop = new Set(["connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailer", "transfer-encoding", "upgrade"]);
  for (const [name, value] of Object.entries(headers)) {
    if (!hopByHop.has(name.toLowerCase()) && value !== undefined) {
      result[name] = value;
    }
  }
  return result;
}

function sendJson(response, statusCode, body) {
  const payload = Buffer.from(`${JSON.stringify(body)}\n`);
  response.writeHead(statusCode, {
    "content-type": "application/json; charset=utf-8",
    "content-length": String(payload.length)
  });
  response.end(payload);
}

function listen(server, host, port) {
  return new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(port, host, () => {
      server.off("error", reject);
      resolve();
    });
  });
}

class StateStore {
  constructor(filePath) {
    this.filePath = filePath;
    this.tail = Promise.resolve();
  }

  async read() {
    return loadState(this.filePath);
  }

  async markExhausted(keyIndex) {
    return this.update((state) => markKeyExhausted(state, keyIndex));
  }

  async setActive(keyIndex) {
    return this.update((state) => setActiveKey(state, keyIndex));
  }

  async update(mutator) {
    const previous = this.tail;
    let release;
    this.tail = new Promise((resolve) => {
      release = resolve;
    });
    await previous;
    try {
      const next = mutator(await loadState(this.filePath));
      await saveState(this.filePath, next);
      return next;
    } finally {
      release();
    }
  }
}


async function main() {
  const options = parseArguments(process.argv.slice(2));
  if (options.help) {
    printUsage();
    return;
  }

  for (const required of ["credentials", "state", "upstream", "client-token"]) {
    if (!options[required]) {
      throw new Error(`Missing required --${required} option.`);
    }
  }

  const proxy = await startProxy({
    credentialsPath: options.credentials,
    statePath: options.state,
    upstreamBaseUrl: options.upstream,
    clientToken: options["client-token"],
    host: options.host ?? "127.0.0.1",
    port: options.port === undefined ? 0 : Number(options.port),
    logger(message) {
      process.stderr.write(`KimiCode proxy: ${message}\n`);
    }
  });

  process.stdout.write(`${JSON.stringify({ type: "ready", host: proxy.host, port: proxy.port })}\n`);

  let closing = false;
  const close = async () => {
    if (closing) {
      return;
    }
    closing = true;
    await proxy.close();
  };
  process.on("SIGTERM", () => close().then(() => process.exit(0)).catch(() => process.exit(1)));
  process.on("SIGINT", () => close().then(() => process.exit(0)).catch(() => process.exit(1)));
}

function parseArguments(argumentsList) {
  const options = {};
  for (let index = 0; index < argumentsList.length; index += 1) {
    const item = argumentsList[index];
    if (item === "--help" || item === "-h") {
      options.help = true;
      continue;
    }
    if (!item.startsWith("--")) {
      throw new Error(`Unexpected argument: ${item}`);
    }
    const name = item.slice(2);
    const value = argumentsList[index + 1];
    if (!value || value.startsWith("--")) {
      throw new Error(`Option --${name} requires a value.`);
    }
    options[name] = value;
    index += 1;
  }
  return options;
}

function printUsage() {
  process.stdout.write("Usage: proxy.mjs --credentials PATH --state PATH --upstream URL --client-token TOKEN [--host HOST] [--port PORT]\n");
}

main().catch((error) => {
  process.stderr.write(`KimiCode proxy failed: ${error.message}\n`);
  process.exitCode = 1;
});