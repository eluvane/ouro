import assert from 'node:assert/strict';
import test from 'node:test';
import { createBrowserStorage } from './storage.mjs';
import { createTaskScheduler, defineAsync } from './tasks.mjs';

function fixture(t, options = {}) {
  const scheduler = createTaskScheduler();
  const authority = scheduler.grant('Storage');
  const storage = createBrowserStorage({ authority, name: 'store-test', ...options });
  t.after(() => scheduler.close());
  function run(description) {
    const task = scheduler.start(description);
    return scheduler.join(task).finally(() => scheduler.closeTask(task));
  }
  return { scheduler, authority, storage, run };
}

test('requires a Storage grant from the scheduler', (t) => {
  const { scheduler, storage } = fixture(t);
  const other = createTaskScheduler();
  t.after(() => other.close());
  assert.throws(() => other.start(storage.read('entry')), { code: 'invalid-description' });
  const wrong = createBrowserStorage({ authority: scheduler.grant('Crypto'), name: 'store-test' });
  assert.throws(() => wrong.read('entry'), { code: 'invalid-capability' });
  assert.throws(() => wrong.compareAndSwap('entry', null, new Uint8Array()), { code: 'invalid-capability' });
});

test('rejects invalid keys, revisions and byte input before opening a database', async (t) => {
  let opens = 0;
  const { storage, run } = fixture(t, { indexedDB: { open() { opens += 1; } }, maxValueBytes: 2 });
  const detached = new Uint8Array(0);
  structuredClone(detached.buffer, { transfer: [detached.buffer] });
  const invalid = { state: 'failed', code: 'invalid-input' };
  for (const key of ['', 123, 'x'.repeat(257)]) assert.deepEqual(await run(storage.read(key)), invalid);
  for (const revision of [undefined, 0, -1, 1n, 1.5, '1', NaN, Number.MAX_SAFE_INTEGER + 1]) {
    assert.deepEqual(await run(storage.compareAndSwap('key', revision, new Uint8Array())), invalid);
  }
  for (const bytes of [[], new Uint16Array(), detached, new Uint8Array(new SharedArrayBuffer(2))]) {
    assert.deepEqual(await run(storage.compareAndSwap('key', null, bytes)), invalid);
  }
  assert.deepEqual(await run(storage.compareAndSwap('key', null, new Uint8Array(3))),
    { state: 'failed', code: 'resource-limit' });
  assert.equal(opens, 0);
});

test('maps unavailable and rejected opens to stable error codes', async (t) => {
  const unavailable = fixture(t, { indexedDB: null });
  assert.deepEqual(await unavailable.run(unavailable.storage.read('key')),
    { state: 'failed', code: 'storage-unavailable' });
  const cases = [
    ['SecurityError', 'storage-unavailable'],
    ['VersionError', 'unsupported-storage-version'],
    ['QuotaExceededError', 'storage-quota'],
    ['AbortError', 'storage-aborted'],
    ['UnknownError', 'storage-failed'],
  ];
  for (const [name, code] of cases) {
    const storage = fixture(t, {
      indexedDB: {
        open() {
          const request = { error: new DOMException('private host detail', name) };
          queueMicrotask(() => request.onerror());
          return request;
        },
      },
    });
    assert.deepEqual(await storage.run(storage.storage.read('key')), { state: 'failed', code });
  }
});

test('closes a delayed connection when cancel or blocked retires the task', async (t) => {
  for (const event of ['cancel', 'blocked']) {
    const request = {};
    let started;
    const opened = new Promise((resolve) => { started = resolve; });
    const { scheduler, storage } = fixture(t, {
      indexedDB: { open() { started(); return request; } },
    });
    const task = scheduler.start(storage.read('key'));
    await opened;
    if (event === 'cancel') {
      assert.equal(scheduler.cancel(task), true);
      assert.deepEqual(await scheduler.join(task), { state: 'cancelled', code: 'cancelled' });
    } else {
      request.onblocked();
      assert.deepEqual(await scheduler.join(task), { state: 'failed', code: 'storage-blocked' });
    }

    let closes = 0;
    request.result = { close() { closes += 1; } };
    request.onsuccess();
    assert.equal(closes, 1);
  }
});

test('uses transaction completion for writes and maps transaction quota failure', async (t) => {
  for (const event of ['complete', 'abort']) {
    let started;
    const opened = new Promise((resolve) => { started = resolve; });
    const { scheduler, authority, storage, run } = fixture(t, {
      indexedDB: { open() { started(); return request; } },
    });
    const lookup = { result: null };
    const store = {
      keyPath: null,
      autoIncrement: false,
      indexNames: [],
      openCursor(key) { assert.equal(key, 'key'); return lookup; },
      put(record, key) {
        assert.deepEqual(record, { formatVersion: 1, revision: 1, bytes: Uint8Array.of(9) });
        assert.equal(key, 'key');
      },
    };
    const transaction = { objectStore() { return store; } };
    let closes = 0;
    const request = {
      result: {
        version: 1,
        objectStoreNames: { length: 1, contains: (name) => name === 'records' },
        transaction(name, mode) {
          assert.equal(name, 'records');
          assert.equal(mode, 'readwrite');
          return transaction;
        },
        close() { closes += 1; },
      },
    };
    const task = scheduler.start(storage.compareAndSwap('key', null, Uint8Array.of(9)));
    let result;
    const joined = scheduler.join(task).then((value) => { result = value; });
    await opened;
    request.onsuccess();
    lookup.onsuccess();
    await run(defineAsync(authority, ({ complete }) => { complete(); }, 'Storage'));
    assert.equal(result, undefined);
    assert.equal(closes, 0);

    if (event === 'complete') {
      transaction.oncomplete();
      await joined;
      assert.deepEqual(result, { state: 'completed', value: { kind: 'written', revision: 1 } });
    } else {
      transaction.error = new DOMException('private host detail', 'QuotaExceededError');
      transaction.onabort();
      await joined;
      assert.deepEqual(result, { state: 'failed', code: 'storage-quota' });
    }
    assert.equal(closes, 1);
  }
});
