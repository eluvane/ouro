import { defineAsync } from './tasks.mjs';

const randomChunkBytes = 65536;
const maxBytes = 1024 * 1024;
const digestLengths = new Map([['SHA-256', 32], ['SHA-512', 64]]);
const typedArrayPrototype = Object.getPrototypeOf(Uint8Array.prototype);
const typedArrayTag = Object.getOwnPropertyDescriptor(typedArrayPrototype, Symbol.toStringTag).get;
const typedArrayBuffer = Object.getOwnPropertyDescriptor(typedArrayPrototype, 'buffer').get;
const typedArrayLength = Object.getOwnPropertyDescriptor(typedArrayPrototype, 'byteLength').get;
const arrayBufferLength = Object.getOwnPropertyDescriptor(ArrayBuffer.prototype, 'byteLength').get;

function prepareDigest(algorithm, input) {
  const length = digestLengths.get(algorithm);
  if (length === undefined) return { error: 'unsupported-algorithm' };
  if (typedArrayTag.call(input) !== 'Uint8Array') return { error: 'invalid-input' };

  const size = typedArrayLength.call(input);
  if (size > maxBytes) return { error: 'resource-limit' };
  try {
    // Shared buffers can change while the provider copies the input.
    arrayBufferLength.call(typedArrayBuffer.call(input));
    return { length, bytes: new Uint8Array(input) };
  } catch {
    return { error: 'invalid-input' };
  }
}

export function createPublicCryptoProvider({ authority, crypto = globalThis.crypto }) {
  const getRandomValues = crypto?.getRandomValues;
  const subtle = crypto?.subtle;
  const digest = subtle?.digest;
  const randomAvailable = typeof getRandomValues === 'function';
  const digestAvailable = typeof digest === 'function';

  return Object.freeze({
    info: Object.freeze({
      implementation: 'WebCrypto',
      profile: 'public-test',
      version: 1,
      randomAvailable,
      digestAvailable,
      digestAlgorithms: Object.freeze([...digestLengths.keys()]),
      maxRandomBytes: maxBytes,
      maxDigestBytes: maxBytes,
    }),

    randomBytes(count) {
      return defineAsync(authority, ({ signal, complete, fail }) => {
        if (!Number.isSafeInteger(count) || count < 0) return fail('invalid-input');
        if (count > maxBytes) return fail('resource-limit');
        if (!randomAvailable) return fail('random-unavailable');

        const output = new Uint8Array(count);
        for (let offset = 0; offset < count; offset += randomChunkBytes) {
          if (signal.aborted) return;
          const length = Math.min(randomChunkBytes, count - offset);
          const chunk = new Uint8Array(length);
          try {
            if (getRandomValues.call(crypto, chunk) !== chunk || typedArrayLength.call(chunk) !== length) {
              return fail('invalid-provider-output');
            }
          } catch {
            return fail('random-failed');
          }
          output.set(chunk, offset);
        }
        complete(output, count);
      }, 'Crypto');
    },

    digestPublic(algorithm, input) {
      const description = defineAsync(authority, async ({ signal, complete, fail }) => {
        if (request.error !== undefined) return fail(request.error);
        if (!digestAvailable) return fail('digest-unavailable');

        let value;
        try {
          value = await digest.call(subtle, algorithm, request.bytes);
        } catch (error) {
          return fail(error?.name === 'NotSupportedError' ? 'unsupported-algorithm' : 'digest-failed');
        }
        if (signal.aborted) return;

        let output;
        try {
          if (arrayBufferLength.call(value) !== request.length) return fail('invalid-provider-output');
          output = new Uint8Array(new Uint8Array(value));
        } catch {
          return fail('invalid-provider-output');
        }
        complete(output, request.length);
      }, 'Crypto');
      const request = prepareDigest(algorithm, input);
      return description;
    },
  });
}
