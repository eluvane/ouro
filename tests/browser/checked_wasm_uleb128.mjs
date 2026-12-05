import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

const directory = process.argv[2];
const { compileBrowserModule, instantiateBrowserExports } = await import(
  pathToFileURL(join(directory, "abi.mjs")).href
);
const schema = JSON.parse(readFileSync(join(directory, "abi.json"), "utf8"));
const module = await compileBrowserModule(readFileSync(join(directory, "module.wasm")));
const library = instantiateBrowserExports(schema, module);
const probe = library.exports.probe_uleb128;
const error = { truncated: 1, tooLong: 2, overflow: 3, nonCanonical: 4, invalidOctet: 5 };
let cases = 0;

function unsignedDigits(word) {
  const digits = [];
  do {
    digits.push(Number(word % 128n));
    word /= 128n;
  } while (word > 0n);
  return digits;
}

function encodeToken(digits) {
  return digits.map((digit, index) => (index + 1 === digits.length ? digit : digit + 128));
}

function expectValue(label, request, word, digits, suffix) {
  const output = probe(Uint8Array.from(request));
  const count = output[1];
  assert.equal(output[0], 0, label);
  assert.equal(count, digits.length, label);
  const actualDigits = output.subarray(2, 2 + count);
  assert.deepEqual(actualDigits, Uint8Array.from(digits), label);
  const value = actualDigits.reduceRight((sum, digit) => sum * 128n + BigInt(digit), 0n);
  assert.equal(value, word, label);
  assert.deepEqual(output.subarray(2 + count), Uint8Array.from(suffix), label);
  cases += 1;
}

function expectError(label, request, tag, offset) {
  assert.deepEqual(probe(Uint8Array.from(request)), Uint8Array.of(tag, offset), label);
  cases += 1;
}

try {
  let seed = 0x4d595df4d0f33173n;
  for (const [mode, width, groupLimit, lastDigit] of [[0, 32, 5, 15], [1, 64, 10, 1]]) {
    const offset = 31 + mode * 37;
    const head = [mode, offset];
    const suffix = [0, 255, 128, 42];
    const max = (1n << BigInt(width)) - 1n;
    const values = [0n, 127n, 128n, 624485n, max];
    for (let bit = 14; bit < width; bit += 7) {
      const boundary = 1n << BigInt(bit);
      values.push(boundary - 1n, boundary);
    }
    for (let sample = 0; sample < 24; sample += 1) {
      seed = BigInt.asUintN(64, seed * 6364136223846793005n + 1442695040888963407n);
      values.push((seed & max) >> BigInt(sample % width));
    }
    for (const value of values) {
      const label = `u${width} ${value}`;
      const digits = unsignedDigits(value);
      const token = encodeToken(digits);
      expectValue(label, [...head, ...token, ...suffix], value, digits, suffix);
      const continued = token.map((byte) => byte | 128);
      if (token.length === groupLimit) {
        expectError(`${label} continued at limit`, [...head, ...continued, 0], error.tooLong, offset + groupLimit - 1);
      } else {
        expectError(`${label} redundant group`, [...head, ...continued, 0], error.nonCanonical, offset + token.length);
      }
    }
    const prefix = new Array(groupLimit - 1).fill(128);
    expectError(`u${width} empty`, head, error.truncated, offset);
    expectError(`u${width} missing terminator`, [...head, 128, 129], error.truncated, offset + 2);
    expectError(`u${width} overflow`, [...head, ...prefix, lastDigit + 1], error.overflow, offset + groupLimit - 1);
    expectError(`u${width} overflow before continuation limit`,
      [...head, ...prefix, lastDigit + 129, 0], error.overflow, offset + groupLimit - 1);
  }
  expectError("invalid first octet", [2, 41, 0], error.invalidOctet, 41);
  expectError("invalid final octet before overflow and continuation limit",
    [2, 73, 4, 128, 128, 128, 128, 0], error.invalidOctet, 77);
  expectValue("invalid suffix octet preserved", [2, 9, 1, 7, 64, 128, 0], 7n, [7], [255, 64, 128, 0]);

  assert.equal(schema.maxBytes, 16 * 1024);
  const maximumTail = Uint8Array.from({ length: schema.maxBytes - 3 }, (_, index) => index % 256);
  const maximumInput = [1, 11, 3, ...maximumTail];
  assert.equal(maximumInput.length, schema.maxBytes);
  expectValue("maximum byte transfer with short token", maximumInput, 3n, [3], maximumTail);
} finally {
  library.close();
}
console.log(`BROWSER_ULEB128_TEST_OK ${cases} cases`);
