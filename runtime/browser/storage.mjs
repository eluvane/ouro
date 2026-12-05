import { defineAsync } from './tasks.mjs';

const storageVersion = 1;
const storeName = 'records';
const valueLimit = 1024 * 1024;
const typedArrayPrototype = Object.getPrototypeOf(Uint8Array.prototype);
const typedArrayTag = Object.getOwnPropertyDescriptor(typedArrayPrototype, Symbol.toStringTag).get;
const typedArrayBuffer = Object.getOwnPropertyDescriptor(typedArrayPrototype, 'buffer').get;
const typedArrayLength = Object.getOwnPropertyDescriptor(typedArrayPrototype, 'byteLength').get;
const arrayBufferLength = Object.getOwnPropertyDescriptor(ArrayBuffer.prototype, 'byteLength').get;

function validRevision(value) {
  return Number.isSafeInteger(value) && value > 0;
}

function validKey(value) {
  return typeof value === 'string' && value.length > 0 && value.length <= 256;
}

function snapshot(value, limit, invalidCode) {
  if (typedArrayTag.call(value) !== 'Uint8Array') return { code: invalidCode };
  if (typedArrayLength.call(value) > limit) return { code: 'resource-limit' };
  try {
    arrayBufferLength.call(typedArrayBuffer.call(value));
    return { bytes: new Uint8Array(value) };
  } catch {
    return { code: invalidCode };
  }
}

function decode(cursor, limit) {
  if (cursor === null) return { revision: null };
  const record = cursor.value;
  if (record === null || typeof record !== 'object' || !Object.hasOwn(record, 'formatVersion')
      || !validRevision(record.formatVersion)) return { code: 'storage-corrupt' };
  if (record.formatVersion !== storageVersion) return { code: 'unsupported-storage-version' };
  if (Object.keys(record).length !== 3 || !Object.hasOwn(record, 'revision')
      || !validRevision(record.revision) || !Object.hasOwn(record, 'bytes')) {
    return { code: 'storage-corrupt' };
  }
  return { revision: record.revision, ...snapshot(record.bytes, limit, 'storage-corrupt') };
}

function storageFailure(error) {
  switch (error?.name) {
    case 'VersionError': return 'unsupported-storage-version';
    case 'QuotaExceededError': return 'storage-quota';
    case 'AbortError':
    case undefined: return 'storage-aborted';
    case 'SecurityError':
    case 'NotAllowedError': return 'storage-unavailable';
    default: return 'storage-failed';
  }
}

function transactionTask(indexedDB, name, key, write, limit, { signal, complete, fail }) {
  let request;
  let db;
  let transaction;
  let stopped = false;
  let failureCode;
  let result;
  let resultBytes = 0;

  function closeDatabase() {
    if (!db) return;
    db.onversionchange = null;
    db.close();
    db = undefined;
  }

  function stop() {
    if (stopped) return false;
    stopped = true;
    signal.removeEventListener('abort', onCancel);
    return true;
  }

  function finish(code) {
    if (!stop()) return;
    closeDatabase();
    if (code) fail(code);
    else complete(result, resultBytes);
  }

  function onCancel() {
    if (!stop()) return;
    try {
      transaction?.abort();
    } catch (error) {
      if (error?.name !== 'InvalidStateError') throw error;
    } finally {
      closeDatabase();
    }
  }

  function abortWith(code) {
    failureCode = code;
    transaction.abort();
  }

  try {
    const factory = indexedDB === undefined ? globalThis.indexedDB : indexedDB;
    if (typeof factory?.open !== 'function') return fail('storage-unavailable');
    request = factory.open(name, storageVersion);
  } catch (error) {
    return fail(storageFailure(error));
  }

  signal.addEventListener('abort', onCancel, { once: true });
  request.onblocked = () => finish('storage-blocked');
  request.onerror = () => finish(failureCode ?? storageFailure(request.error));
  request.onupgradeneeded = ({ oldVersion }) => {
    if (stopped) {
      // An open request cannot be cancelled before the upgrade transaction exists.
      const lateDatabase = request.result;
      request.transaction.abort();
      lateDatabase.close();
      return;
    }
    db = request.result;
    transaction = request.transaction;
    if (oldVersion !== 0) return abortWith('unsupported-storage-version');
    try {
      db.createObjectStore(storeName);
    } catch (error) {
      abortWith(storageFailure(error));
    }
  };
  request.onsuccess = () => {
    if (stopped) {
      request.result.close();
      return;
    }
    db = request.result;
    db.onversionchange = () => db.close();
    transaction = undefined;
    if (db.version !== storageVersion) return finish('unsupported-storage-version');
    if (db.objectStoreNames.length !== 1 || !db.objectStoreNames.contains(storeName)) {
      return finish('storage-corrupt');
    }

    try {
      transaction = db.transaction(storeName, write ? 'readwrite' : 'readonly');
      transaction.onabort = () => finish(failureCode ?? storageFailure(transaction.error));
      transaction.oncomplete = () => finish();
      const store = transaction.objectStore(storeName);
      if (store.keyPath !== null || store.autoIncrement || store.indexNames.length !== 0) {
        return abortWith('storage-corrupt');
      }

      const lookup = store.openCursor(key);
      lookup.onsuccess = () => {
        if (stopped) return;
        try {
          const current = decode(lookup.result, limit);
          if (current.code) return abortWith(current.code);
          const { revision, bytes } = current;
          if (!write) {
            result = revision === null
              ? Object.freeze({ kind: 'missing' })
              : Object.freeze({ kind: 'record', revision, get bytes() { return new Uint8Array(bytes); } });
            resultBytes = bytes?.byteLength ?? 0;
          } else if (revision !== write.expectedRevision) {
            result = Object.freeze({ kind: 'conflict', revision });
          } else {
            if (revision === Number.MAX_SAFE_INTEGER) return abortWith('revision-exhausted');
            const nextRevision = (revision ?? 0) + 1;
            store.put({ formatVersion: storageVersion, revision: nextRevision, bytes: write.bytes }, key);
            result = Object.freeze({ kind: 'written', revision: nextRevision });
          }
        } catch (error) {
          abortWith(storageFailure(error));
        }
      };
    } catch (error) {
      if (transaction) abortWith(storageFailure(error));
      else finish(storageFailure(error));
    }
  };
}

export function createBrowserStorage({ authority, name, indexedDB, maxValueBytes = valueLimit }) {
  if (!validKey(name)) throw new TypeError('invalid storage name');
  if (!Number.isSafeInteger(maxValueBytes) || maxValueBytes < 0 || maxValueBytes > valueLimit) {
    throw new TypeError('invalid storage limit');
  }

  return Object.freeze({
    read(key) {
      return defineAsync(authority, (controls) => {
        if (!validKey(key)) return controls.fail('invalid-input');
        transactionTask(indexedDB, name, key, undefined, maxValueBytes, controls);
      }, 'Storage');
    },

    compareAndSwap(key, expectedRevision, bytes) {
      const description = defineAsync(authority, (controls) => {
        if (write.code) return controls.fail(write.code);
        transactionTask(indexedDB, name, key, write, maxValueBytes, controls);
      }, 'Storage');
      const write = !validKey(key) || (expectedRevision !== null && !validRevision(expectedRevision))
        ? { code: 'invalid-input' }
        : { expectedRevision, ...snapshot(bytes, maxValueBytes, 'invalid-input') };
      return description;
    },
  });
}
