import assert from 'node:assert/strict';
import { once } from 'node:events';
import { createServer } from 'node:http';
import { test } from 'node:test';
import { runInNewContext } from 'node:vm';
import { createBrowserTransport } from './network.mjs';
import { createCancelToken, createTaskScheduler } from './tasks.mjs';

const httpUrl = 'http://127.0.0.1:8123/rpc';
const socketUrl = 'ws://[::1]:8124/rpc';

function fixture(t, options = {}) {
  const scheduler = createTaskScheduler();
  const transport = createBrowserTransport({
    scheduler,
    authority: scheduler.grant('Network'),
    clock: scheduler.grant('Clock'),
    endpoints: { rpc: httpUrl, events: socketUrl },
    allowLoopback: true,
    fetchImpl: () => { throw new Error('test has no Fetch fixture'); },
    ...options,
  });
  t.after(() => scheduler.close());
  return { scheduler, transport };
}

function deferred() {
  let resolve;
  const promise = new Promise((notify) => { resolve = notify; });
  return { promise, resolve };
}

function body(chunks, cancel) {
  return new ReadableStream({
    pull(controller) {
      if (chunks.length === 0) controller.close();
      else controller.enqueue(new Uint8Array(chunks.shift()));
    },
    cancel,
  });
}

test('Fetch chooses one configured endpoint and captures only valid request data', async (t) => {
  let calls = 0;
  const { scheduler, transport } = fixture(t, {
    maxResponseBytes: 3,
    async fetchImpl(url, options) {
      calls += 1;
      assert.equal(url, httpUrl);
      assert.equal(options.credentials, 'omit');
      assert.equal(options.redirect, 'manual');
      assert.equal(options.referrerPolicy, 'no-referrer');
      assert.equal(options.method, 'POST');
      assert.equal(options.headers.get('content-type'), 'application/json');
      assert.deepEqual(options.body, Uint8Array.of(17));
      assert.equal(options.signal.aborted, false);
      return new Response(body([[0xe2], [0x82, 0xac]]), { headers: { 'x-source': 'fixture' } });
    },
  });
  const input = Uint8Array.of(17);
  const task = transport.request('rpc', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: input,
  });
  input[0] = 99;
  assert.equal(calls, 0);
  assert.deepEqual(await scheduler.join(task), {
    state: 'completed',
    value: { kind: 'response', status: 200, headers: [['x-source', 'fixture']], text: '€' },
  });
  assert.equal(calls, 1);

  for (const id of ['http://127.0.0.1:8123/other', 'missing', 'events']) {
    assert.deepEqual(await scheduler.join(transport.request(id)),
      { state: 'failed', code: 'permission-denied' });
  }
  for (const spec of [
    { headers: { Authorization: 'test-token' } },
    { headers: { Cookie: 'test-cookie' } },
    { method: 'CONNECT' },
    { body: input },
  ]) {
    assert.deepEqual(await scheduler.join(transport.request('rpc', spec)),
      { state: 'failed', code: 'invalid-request' });
  }
  assert.equal(calls, 1);
});

test('Fetch POST copies a cross-realm view within the byte limit', async (t) => {
  const sent = [];
  const { scheduler, transport } = fixture(t, {
    maxRequestBytes: 2,
    fetchImpl(_url, options) {
      sent.push(options.body);
      return new Response(null, { status: 204 });
    },
  });
  const input = runInNewContext('Uint8Array.of(9, 17, 23, 10).subarray(1, 3)');
  const task = transport.request('rpc', { method: 'POST', body: input });
  input.fill(99);

  assert.equal((await scheduler.join(task)).state, 'completed');
  assert.deepEqual(sent, [Uint8Array.of(17, 23)]);
  assert.equal(sent[0].buffer.byteLength, 2);
});

test('Fetch POST rejects shared, detached and oversized views', async (t) => {
  let calls = 0;
  const { scheduler, transport } = fixture(t, {
    maxRequestBytes: 2,
    fetchImpl() {
      calls += 1;
      return new Response(null, { status: 204 });
    },
  });
  const detached = Uint8Array.of(17);
  structuredClone(detached.buffer, { transfer: [detached.buffer] });
  for (const [input, code] of [
    [new Uint8Array(new SharedArrayBuffer(3)), 'invalid-request'],
    [detached, 'invalid-request'],
    [Uint8Array.of(9, 17, 23, 42).subarray(1), 'resource-limit'],
  ]) {
    const task = transport.request('rpc', { method: 'POST', body: input });
    assert.deepEqual(await scheduler.join(task), { state: 'failed', code });
  }
  assert.equal(calls, 0);
});

test('network accepts trusted TLS endpoints and needs explicit local configuration', async (t) => {
  let calls = 0;
  for (const url of [
    'http://example.invalid/rpc', 'http://localhost/rpc', 'file:///rpc',
    'https://token@example.invalid/rpc', 'https://example.invalid/rpc#token',
  ]) {
    assert.throws(() => createBrowserTransport({ endpoints: { rpc: url }, allowLoopback: true }),
      { message: 'invalid network endpoint' });
  }
  for (const endpoint of [httpUrl, socketUrl]) {
    assert.throws(() => createBrowserTransport({ endpoints: { endpoint } }),
      { message: 'invalid network endpoint' });
  }

  const https = 'https://example.invalid/rpc?test=1';
  const endpoints = { rpc: https };
  const external = fixture(t, {
    allowLoopback: false,
    endpoints,
    fetchImpl(url) {
      calls += 1;
      assert.equal(url, https);
      return new Response(null, { status: 204 });
    },
  });
  endpoints.rpc = 'https://invalid.example/changed';
  assert.equal((await external.scheduler.join(external.transport.request('rpc'))).value.status, 204);
  assert.deepEqual(await external.scheduler.join(external.transport.request(https)),
    { state: 'failed', code: 'permission-denied' });
  assert.equal(calls, 1);
});

test('network rejects a non-Network grant before invoking either adapter', (t) => {
  let calls = 0;
  const { scheduler } = fixture(t);
  const transport = createBrowserTransport({
    scheduler,
    authority: scheduler.grant('Crypto'),
    clock: scheduler.grant('Clock'),
    endpoints: { rpc: httpUrl, events: socketUrl },
    allowLoopback: true,
    fetchImpl: () => { calls += 1; },
    openSocket: () => { calls += 1; },
  });
  assert.throws(() => transport.request('rpc'), { code: 'invalid-capability' });
  assert.throws(() => transport.connect('events'), { code: 'invalid-capability' });
  assert.equal(calls, 0);
});

test('Fetch reads empty response chunks until EOF', async (t) => {
  const { scheduler, transport } = fixture(t, {
    maxResponseBytes: 3,
    fetchImpl: () => new Response(body([[], [0xe2], [], [0x82, 0xac], []])),
  });
  assert.deepEqual(await scheduler.join(transport.request('rpc')), {
    state: 'completed',
    value: { kind: 'response', status: 200, headers: [], text: '€' },
  });
});

test('Fetch distinguishes HTTP status, redirects, transport errors, UTF-8 and limits', async (t) => {
  let cancellations = 0;
  const deferredRead = () => { cancellations += 1; };
  const responses = [
    () => new Response('bad', { status: 503, headers: { 'content-type': 'text/plain' } }),
    () => { throw new Error('http://fake-user:fake-secret@127.0.0.1/?token=abc'); },
    () => new Response(new ReadableStream({
      pull(controller) { controller.error(new Error('fixture disconnect')); },
    })),
    () => new Response(body([[1], [2], [3]], deferredRead), { status: 302 }),
    () => Object.defineProperty(new Response(), 'type', { value: 'opaqueredirect' }),
    () => Object.defineProperty(new Response(), 'url', { value: 'http://127.0.0.1:8123/other' }),
    () => new Response(body([[0xe2], [0x82]])),
    () => new Response(body([[0x61, 0x62], [0x63, 0x64], [0x65]], deferredRead), {
      headers: { 'content-length': '1' },
    }),
    () => new Response(body([[1], [2], [3]], deferredRead), { headers: { 'x-huge': 'x'.repeat(65) } }),
  ];
  const { scheduler, transport } = fixture(t, {
    maxResponseBytes: 3, maxHeaderBytes: 64, fetchImpl: () => responses.shift()(),
  });
  assert.deepEqual(await scheduler.join(transport.request('rpc')), {
    state: 'completed',
    value: { kind: 'http-error', status: 503, headers: [['content-type', 'text/plain']], text: 'bad' },
  });
  for (const code of ['transport-error', 'transport-error', 'redirect-denied', 'redirect-denied', 'redirect-denied',
    'decode-failure', 'resource-limit', 'resource-limit']) {
    assert.deepEqual(await scheduler.join(transport.request('rpc')), { state: 'failed', code });
  }
  assert.equal(cancellations, 3);
});

test('Fetch cancellation and deadline stop the active stream', { timeout: 1000 }, async (t) => {
  for (const trigger of ['cancelled', 'timeout']) {
    const reading = deferred();
    const cancelled = deferred();
    const cancellation = createCancelToken();
    const { scheduler, transport } = fixture(t, {
      fetchImpl(_url, { signal }) {
        return new Response(new ReadableStream({
          pull() { reading.resolve(); },
          cancel() { cancelled.resolve(signal.aborted); },
        }));
      },
    });
    const task = transport.request('rpc', {}, {
      cancelToken: cancellation.token,
      timeoutMs: trigger === 'timeout' ? 30 : 1000,
    });
    await reading.promise;
    if (trigger === 'cancelled') cancellation.cancel();
    assert.deepEqual(await scheduler.join(task), { state: 'cancelled', code: trigger });
    assert.equal(await cancelled.promise, true);
  }
});

test('default Fetch enforces the transport policy on loopback HTTP', { timeout: 5000 }, async (t) => {
  const requests = [];
  const started = deferred();
  const aborted = deferred();
  const server = createServer((request, response) => {
    requests.push(request.url);
    switch (request.url) {
      case '/utf8':
        response.writeHead(200, { 'Content-Type': 'text/plain; charset=utf-8' });
        response.write(Uint8Array.of(0xe2));
        response.end(Uint8Array.of(0x82, 0xac));
        break;
      case '/redirect':
        response.writeHead(302, { Location: '/destination' }).end();
        break;
      case '/oversize':
        // The byte limit must fire while the response is still open.
        response.write('ab');
        response.write('cd');
        break;
      case '/abort':
        response.once('close', () => aborted.resolve(!response.writableEnded));
        response.write('a', started.resolve);
        break;
      default:
        response.writeHead(404).end();
    }
  });
  t.after(async () => {
    if (!server.listening) return;
    const closed = once(server, 'close');
    server.close();
    server.closeAllConnections();
    await closed;
  });
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');

  const origin = `http://127.0.0.1:${server.address().port}`;
  const { scheduler, transport } = fixture(t, {
    endpoints: Object.fromEntries(['utf8', 'redirect', 'oversize', 'abort'].map((id) => [id, `${origin}/${id}`])),
    fetchImpl: undefined,
    maxResponseBytes: 3,
  });
  const result = await scheduler.join(transport.request('utf8'));
  assert.equal(result.state, 'completed');
  const { kind, status, headers, text } = result.value;
  assert.deepEqual({ kind, status, text }, { kind: 'response', status: 200, text: '€' });
  assert.equal(Object.fromEntries(headers)['content-type'], 'text/plain; charset=utf-8');
  assert.deepEqual(await scheduler.join(transport.request('redirect')), { state: 'failed', code: 'redirect-denied' });
  assert.deepEqual(await scheduler.join(transport.request('oversize')), { state: 'failed', code: 'resource-limit' });

  const cancellation = createCancelToken();
  const task = transport.request('abort', {}, { cancelToken: cancellation.token });
  await started.promise;
  cancellation.cancel();
  assert.deepEqual(await scheduler.join(task), { state: 'cancelled', code: 'cancelled' });
  assert.equal(await aborted.promise, true);
  assert.deepEqual(requests, ['/utf8', '/redirect', '/oversize', '/abort']);
});

class Socket extends EventTarget {
  readyState = 0;
  bufferedAmount = 0;
  sent = [];

  open() {
    this.readyState = 1;
    this.dispatchEvent(new Event('open'));
  }

  send(text) {
    this.sent.push(text);
  }

  message(data) {
    this.dispatchEvent(new MessageEvent('message', { data }));
  }

  close() {
    this.readyState = 2;
  }

  disconnected(code) {
    this.readyState = 3;
    this.dispatchEvent(Object.assign(new Event('close'), { code }));
  }
}

function socketFixture(t, options, endpoint = socketUrl) {
  let connected = deferred();
  const { scheduler, transport } = fixture(t, {
    endpoints: { events: endpoint },
    openSocket(url, options) {
      assert.equal(url, endpoint);
      assert.deepEqual(options, { credentials: 'omit', redirect: 'error' });
      const socket = new Socket();
      connected.resolve(socket);
      return socket;
    },
    ...options,
  });
  return {
    scheduler,
    transport,
    async start(options) {
      connected = deferred();
      const task = transport.connect('events', options);
      const socket = await connected.promise;
      return { task, socket };
    },
  };
}

test('WebSocket requires explicit host setup and limits send and receive queues', { timeout: 1000 }, async (t) => {
  const disabled = fixture(t);
  assert.deepEqual(await disabled.scheduler.join(disabled.transport.connect('events')),
    { state: 'failed', code: 'permission-denied' });
  const { scheduler, transport, start } = socketFixture(t, {
    maxMessageBytes: 4, maxQueueBytes: 4, maxQueueEntries: 2, maxChannels: 1,
  });
  const { task, socket } = await start();
  socket.open();
  const { value: channel } = await scheduler.join(task);
  assert.deepEqual(channel.receive(), { state: 'empty' });
  assert.deepEqual(channel.send('😀'), { state: 'sent' });
  assert.deepEqual(socket.sent, ['😀']);
  socket.bufferedAmount = 3;
  assert.deepEqual(channel.send('é'), { state: 'failed', code: 'backpressure' });
  assert.deepEqual(channel.send('\ud800'), { state: 'failed', code: 'decode-failure' });
  assert.deepEqual(channel.send('hello'), { state: 'failed', code: 'resource-limit' });

  socket.message('é');
  socket.message('é');
  assert.deepEqual(channel.receive(), { state: 'message', text: 'é' });
  socket.message('€');
  assert.deepEqual(channel.receive(), { state: 'closed', code: 'resource-limit', closeCode: undefined });
  assert.equal(socket.readyState, 2);
  assert.deepEqual(await scheduler.join(transport.connect('events')),
    { state: 'failed', code: 'resource-limit' });
  socket.disconnected(1000);

  const second = await start();
  second.socket.open();
  const { value: channel2 } = await scheduler.join(second.task);
  for (const message of ['', '', '']) second.socket.message(message);
  assert.equal(channel2.receive().code, 'resource-limit');
  second.socket.disconnected(1000);
});

test('WebSocket cancellation and disconnect invalidate the channel', { timeout: 1000 }, async (t) => {
  const { scheduler, start } = socketFixture(t, { allowLoopback: false }, 'wss://example.invalid/rpc');
  const pending = await start();
  scheduler.cancel(pending.task);
  assert.deepEqual(await scheduler.join(pending.task), { state: 'cancelled', code: 'cancelled' });
  assert.equal(pending.socket.readyState, 2);
  pending.socket.disconnected(1000);

  const remote = await start();
  remote.socket.open();
  const { value: remoteChannel } = await scheduler.join(remote.task);
  remote.socket.message('stale');
  remote.socket.disconnected(1001);
  assert.deepEqual(remoteChannel.receive(), { state: 'closed', code: 'disconnected', closeCode: 1001 });
  assert.deepEqual(remoteChannel.send('test'), remoteChannel.receive());

  const owner = new AbortController();
  const owned = await start({ ownerSignal: owner.signal });
  owned.socket.open();
  const { value: ownedChannel } = await scheduler.join(owned.task);
  owner.abort();
  assert.equal(ownedChannel.receive().code, 'cancelled');
  owned.socket.disconnected(1000);
});
