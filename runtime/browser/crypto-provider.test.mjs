import assert from 'node:assert/strict';
import { webcrypto } from 'node:crypto';
import { test } from 'node:test';
import { createPublicCryptoProvider } from './crypto-provider.mjs';
import { createTaskScheduler } from './tasks.mjs';

const abc = new Uint8Array([0x61, 0x62, 0x63]);

function setup(crypto, options) {
  const scheduler = createTaskScheduler(options);
  const provider = createPublicCryptoProvider({ authority: scheduler.grant('Crypto'), crypto });
  async function run(description) {
    const task = scheduler.start(description);
    try {
      return await scheduler.join(task);
    } finally {
      scheduler.closeTask(task);
    }
  }
  return { scheduler, provider, run };
}

test('public digests match the NIST SHA-256 and SHA-512 examples', async () => {
  const { provider, run } = setup(webcrypto);
  assert.deepEqual(provider.info.digestAlgorithms, ['SHA-256', 'SHA-512']);
  assert.equal(provider.info.profile, 'public-test');

  // NIST SHA-256 and SHA-512 one-block message samples for "abc".
  const vectors = [
    ['SHA-256', 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad'],
    ['SHA-512', 'ddaf35a193617abacc417349ae20413112e6fa4e89a97ea20a9eeee64b55d39a'
      + '2192992a274fc1a836ba3c23a3feebbd454d4423643ce80e2a9ac94fa54ca49f'],
  ];
  for (const [algorithm, expected] of vectors) {
    const input = new Uint8Array([0xff, ...abc, 0xff]);
    const description = provider.digestPublic(algorithm, input.subarray(1, 4));
    input.fill(0);
    const first = await run(description);
    assert.equal(first.state, 'completed');
    assert.equal(Buffer.from(first.value).toString('hex'), expected);
    first.value.fill(0);
    const again = await run(description);
    assert.equal(again.state, 'completed');
    assert.equal(Buffer.from(again.value).toString('hex'), expected);
  }
});

test('WebCrypto returns exactly the requested random byte count', async () => {
  const { provider, run } = setup(webcrypto);
  assert.equal(provider.info.randomAvailable, true);
  for (const size of [0, 1, 65536, 65537]) {
    const result = await run(provider.randomBytes(size));
    assert.equal(result.state, 'completed');
    assert.equal(result.value.byteLength, size);
  }
});

test('random generation rejects a failed later chunk without returning partial bytes', async () => {
  const calls = [];
  const { provider, run } = setup({
    getRandomValues(bytes) {
      calls.push(bytes.byteLength);
      if (calls.length > 1) throw new DOMException('host detail', 'OperationError');
      return bytes.fill(1);
    },
  });
  assert.deepEqual(await run(provider.randomBytes(65539)), { state: 'failed', code: 'random-failed' });
  assert.deepEqual(calls, [65536, 3]);
});

test('random generation rejects invalid lengths and charges the completion queue', async () => {
  const { provider, run } = setup(webcrypto, { maxQueueBytes: 1 });
  for (const size of [-1, 0.5, '2', Infinity, 2n]) {
    assert.deepEqual(await run(provider.randomBytes(size)), { state: 'failed', code: 'invalid-input' });
  }
  assert.deepEqual(await run(provider.randomBytes(provider.info.maxRandomBytes + 1)),
    { state: 'failed', code: 'resource-limit' });
  assert.deepEqual(await run(provider.randomBytes(2)), { state: 'failed', code: 'completion-queue-full' });

  const malformed = setup({ getRandomValues: (bytes) => new Uint8Array(bytes.byteLength) });
  assert.deepEqual(await malformed.run(malformed.provider.randomBytes(1)),
    { state: 'failed', code: 'invalid-provider-output' });
});

test('missing WebCrypto operations fail closed', async () => {
  const { provider, run } = setup(null);
  assert.equal(provider.info.randomAvailable, false);
  assert.equal(provider.info.digestAvailable, false);
  assert.deepEqual(await run(provider.randomBytes(0)), { state: 'failed', code: 'random-unavailable' });
  assert.deepEqual(await run(provider.digestPublic('SHA-256', abc)),
    { state: 'failed', code: 'digest-unavailable' });
});

test('digest validates algorithm, type, byte limit and buffer lifetime before dispatch', async () => {
  const { provider, run } = setup({ subtle: { digest: () => assert.fail('invalid request dispatched') } });
  for (const algorithm of ['SHA-1', 'sha-256', { name: 'SHA-256' }]) {
    assert.deepEqual(await run(provider.digestPublic(algorithm, abc)),
      { state: 'failed', code: 'unsupported-algorithm' });
  }
  const detached = new Uint8Array(1);
  structuredClone(detached, { transfer: [detached.buffer] });
  for (const input of ['abc', new Uint8ClampedArray(1), new Uint8Array(new SharedArrayBuffer(1)), detached]) {
    assert.deepEqual(await run(provider.digestPublic('SHA-256', input)),
      { state: 'failed', code: 'invalid-input' });
  }
  const large = new Uint8Array(provider.info.maxDigestBytes + 1);
  Object.defineProperty(large, 'byteLength', { value: 1 });
  assert.deepEqual(await run(provider.digestPublic('SHA-256', large)),
    { state: 'failed', code: 'resource-limit' });
});

test('digest rejects unsupported and malformed provider results', async () => {
  const scenarios = [
    [() => { throw new DOMException('host detail', 'NotSupportedError'); }, 'unsupported-algorithm'],
    [() => Promise.reject(new Error('host detail')), 'digest-failed'],
    [() => new ArrayBuffer(31), 'invalid-provider-output'],
    [() => new Uint8Array(32), 'invalid-provider-output'],
  ];
  for (const [digest, code] of scenarios) {
    const { provider, run } = setup({ subtle: { digest } });
    assert.deepEqual(await run(provider.digestPublic('SHA-256', abc)), { state: 'failed', code });
  }
});

test('a late digest cannot complete a cancelled task', async () => {
  let markEntered;
  let finishDigest;
  const entered = new Promise((resolve) => { markEntered = resolve; });
  const pending = new Promise((resolve) => { finishDigest = resolve; });
  const { provider, scheduler } = setup({
    subtle: {
      digest() {
        markEntered();
        return pending;
      },
    },
  });
  const task = scheduler.start(provider.digestPublic('SHA-256', abc));
  await entered;
  assert.equal(scheduler.cancel(task), true);
  finishDigest(new ArrayBuffer(32));
  await pending;
  assert.deepEqual(await scheduler.join(task), { state: 'cancelled', code: 'cancelled' });
  scheduler.closeTask(task);
});

test('crypto descriptions require a Crypto capability owned by the scheduler', () => {
  const { provider } = setup(webcrypto);
  const otherScheduler = createTaskScheduler();
  const invalid = createPublicCryptoProvider({ authority: otherScheduler.grant('Network'), crypto: webcrypto });
  assert.throws(() => invalid.randomBytes(1), { code: 'invalid-capability' });
  assert.throws(() => invalid.digestPublic('SHA-256', abc), { code: 'invalid-capability' });
  assert.throws(() => otherScheduler.start(provider.randomBytes(1)), { code: 'invalid-description' });
});

test('public digest keeps its snapshot across WASM growth and rejects detached inputs', async () => {
  const { scheduler, provider, run } = setup(webcrypto);
  const memory = new WebAssembly.Memory({ initial: 1, maximum: 2 });
  const offset = memory.buffer.byteLength - abc.byteLength;
  const expected = 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad';
  try {
    for (const pages of [0, 1]) {
      const input = new Uint8Array(memory.buffer, offset, abc.byteLength);
      input.set(abc);
      const description = provider.digestPublic('SHA-256', input);
      memory.grow(pages);
      assert.equal(input.byteLength, 0);
      new Uint8Array(memory.buffer, offset, abc.byteLength).fill(0);

      const digest = await run(description);
      assert.equal(digest.state, 'completed');
      assert.equal(Buffer.from(digest.value).toString('hex'), expected);
      assert.deepEqual(await run(provider.digestPublic('SHA-256', input)),
        { state: 'failed', code: 'invalid-input' });
    }
  } finally {
    scheduler.close();
  }
});
