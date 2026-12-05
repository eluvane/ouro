import { defineAsync } from './tasks.mjs';
import { openChannel } from './websocket.mjs';

const methods = new Set(['GET', 'HEAD', 'POST']);
const requestHeaderNames = new Set(['accept', 'content-type']);
const redirectStatuses = new Set([301, 302, 303, 307, 308]);
const secureProtocols = new Set(['https:', 'wss:']);
const loopbackProtocols = new Set(['http:', 'ws:']);
const loopbackHosts = new Set(['127.0.0.1', '[::1]']);
const encoder = new TextEncoder();
const typedArrayPrototype = Object.getPrototypeOf(Uint8Array.prototype);
const typedArrayTag = Object.getOwnPropertyDescriptor(typedArrayPrototype, Symbol.toStringTag).get;
const typedArrayBuffer = Object.getOwnPropertyDescriptor(typedArrayPrototype, 'buffer').get;
const typedArrayLength = Object.getOwnPropertyDescriptor(typedArrayPrototype, 'byteLength').get;
const arrayBufferLength = Object.getOwnPropertyDescriptor(ArrayBuffer.prototype, 'byteLength').get;

class NetworkError extends Error {}

function requireNetwork(condition, code) {
  if (!condition) throw new NetworkError(code);
}

function requireLimit(value) {
  if (!Number.isSafeInteger(value) || value < 0) {
    throw new TypeError('invalid network limit');
  }
}

function parseEndpoints(entries, allowLoopback) {
  const endpoints = new Map();
  for (const [id, input] of Object.entries(entries)) {
    if (!/^[a-zA-Z0-9_-]{1,64}$/.test(id) || typeof input !== 'string') {
      throw new TypeError('invalid network endpoint');
    }
    let url;
    try {
      url = new URL(input);
    } catch {
      throw new TypeError('invalid network endpoint');
    }
    const local = allowLoopback && loopbackProtocols.has(url.protocol) && loopbackHosts.has(url.hostname);
    if ((!secureProtocols.has(url.protocol) && !local) || url.username || url.password || url.href.includes('#')) {
      throw new TypeError('invalid network endpoint');
    }
    endpoints.set(id, { url: url.href, socket: url.protocol.startsWith('ws') });
  }
  return endpoints;
}

function prepareRequest({ method = 'GET', headers, body }, maxRequestBytes) {
  requireNetwork(methods.has(method), 'invalid-request');
  let requestBody;
  if (body !== undefined) {
    requireNetwork(method === 'POST' && typedArrayTag.call(body) === 'Uint8Array', 'invalid-request');
    // The ArrayBuffer getter rejects shared backing storage.
    arrayBufferLength.call(typedArrayBuffer.call(body));
    requireNetwork(typedArrayLength.call(body) <= maxRequestBytes, 'resource-limit');
    requestBody = new Uint8Array(body);
  }
  const requestHeaders = new Headers(headers);
  for (const [name, value] of requestHeaders) {
    requireNetwork(requestHeaderNames.has(name), 'invalid-request');
    requireNetwork(value.length <= maxRequestBytes, 'resource-limit');
  }
  return { method, headers: requestHeaders, body: requestBody };
}

function cancelBody(body) {
  if (body !== null) void body.cancel().catch(() => {});
}

async function readText(body, limit, signal) {
  if (body === null) return { text: '', bytes: 0 };
  const reader = body.getReader();
  const cancel = () => cancelBody(reader);
  signal.addEventListener('abort', cancel, { once: true });
  const decoder = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true });
  let bytes = 0;
  let text = '';
  let finished = false;
  try {
    while (true) {
      const { value, done } = await reader.read();
      requireNetwork(!signal.aborted, 'cancelled');
      if (done) break;
      requireNetwork(value instanceof Uint8Array && value.byteLength > 0, 'transport-error');
      requireNetwork(value.byteLength <= limit - bytes, 'resource-limit');
      bytes += value.byteLength;
      try {
        text += decoder.decode(value, { stream: true });
      } catch {
        throw new NetworkError('decode-failure');
      }
    }
    try {
      text += decoder.decode();
    } catch {
      throw new NetworkError('decode-failure');
    }
    finished = true;
    return { text, bytes };
  } finally {
    signal.removeEventListener('abort', cancel);
    if (!finished && !signal.aborted) cancel();
    reader.releaseLock();
  }
}

function responseHeaders(headers, limit) {
  let bytes = 0;
  const fields = [];
  for (const [name, value] of headers) {
    requireNetwork(name.length + value.length + 4 <= limit - bytes, 'resource-limit');
    bytes += encoder.encode(name).byteLength + encoder.encode(value).byteLength + 4;
    requireNetwork(bytes <= limit, 'resource-limit');
    fields.push(Object.freeze([name, value]));
  }
  return { fields: Object.freeze(fields), bytes };
}

async function readResponse(response, endpoint, signal, maxResponseBytes, maxHeaderBytes) {
  let headers;
  try {
    requireNetwork(!signal.aborted, 'cancelled');
    requireNetwork(response.type !== 'opaqueredirect' && !response.redirected &&
      !redirectStatuses.has(response.status) && (!response.url || response.url === endpoint),
    'redirect-denied');
    requireNetwork(Number.isInteger(response.status) && response.status >= 200 && response.status <= 599,
      'transport-error');
    headers = responseHeaders(response.headers, maxHeaderBytes);
  } catch (error) {
    cancelBody(response.body);
    throw error;
  }

  const body = await readText(response.body, maxResponseBytes, signal);
  return {
    value: Object.freeze({
      kind: response.status < 300 ? 'response' : 'http-error',
      status: response.status,
      headers: headers.fields,
      text: body.text,
    }),
    size: headers.bytes + body.bytes,
  };
}

export function createBrowserTransport({
  scheduler,
  authority,
  clock,
  endpoints,
  allowLoopback = false,
  fetchImpl = (url, options) => globalThis.fetch(url, options),
  openSocket,
  maxRequestBytes = 64 * 1024,
  maxResponseBytes = 1024 * 1024,
  maxHeaderBytes = 16 * 1024,
  maxMessageBytes = 64 * 1024,
  maxQueueBytes = 256 * 1024,
  maxQueueEntries = 32,
  maxChannels = 4,
}) {
  for (const value of [maxRequestBytes, maxResponseBytes, maxHeaderBytes, maxMessageBytes,
    maxQueueBytes, maxQueueEntries, maxChannels]) requireLimit(value);
  if (!Number.isSafeInteger(maxResponseBytes + maxHeaderBytes)) {
    throw new TypeError('invalid network limit');
  }
  const allowed = parseEndpoints(endpoints, allowLoopback === true);
  let channels = 0;

  function request(id, spec = {}, { timeoutMs = 15_000, cancelToken } = {}) {
    const endpoint = allowed.get(id);
    let plan;
    let errorCode;
    try {
      requireNetwork(endpoint && !endpoint.socket, 'permission-denied');
      plan = prepareRequest(spec, maxRequestBytes);
    } catch (error) {
      errorCode = error instanceof NetworkError ? error.message : 'invalid-request';
    }

    const operation = defineAsync(authority, async ({ signal, complete, fail }) => {
      if (errorCode) {
        fail(errorCode);
        return;
      }
      try {
        const response = await fetchImpl(endpoint.url, {
          method: plan.method,
          headers: plan.headers,
          body: plan.body,
          credentials: 'omit',
          // Manual mode exposes a redirect result without following the Location header.
          redirect: 'manual',
          referrerPolicy: 'no-referrer',
          signal,
        });
        const { value, size } = await readResponse(response, endpoint.url, signal, maxResponseBytes,
          maxHeaderBytes);
        complete(value, size);
      } catch (error) {
        fail(error instanceof NetworkError ? error.message : 'transport-error');
      }
    }, 'Network');
    return scheduler.start(operation, { timeoutMs, cancelToken, clock });
  }

  function connect(id, { ownerSignal, timeoutMs = 15_000, cancelToken } = {}) {
    const endpoint = allowed.get(id);
    const operation = defineAsync(authority, async ({ signal, complete, fail }) => {
      if (!endpoint?.socket || typeof openSocket !== 'function') {
        fail('permission-denied');
        return;
      }
      if (ownerSignal !== undefined && !(ownerSignal instanceof AbortSignal)) {
        fail('invalid-request');
        return;
      }
      if (channels >= maxChannels) {
        fail('resource-limit');
        return;
      }
      channels += 1;
      const release = () => { channels -= 1; };
      const { channel, code } = await openChannel(openSocket, endpoint.url, {
        signal, ownerSignal, maxMessageBytes, maxQueueBytes, maxQueueEntries, release,
      });
      if (!channel) fail(code);
      else if (!complete(channel)) channel.close();
    }, 'Network');
    return scheduler.start(operation, { timeoutMs, cancelToken, clock });
  }

  return Object.freeze({ request, connect });
}
