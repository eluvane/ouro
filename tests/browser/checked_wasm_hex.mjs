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
assert.deepEqual(WebAssembly.Module.imports(module), []);
const maximum = 4 * 1024;
const abiMaximum = 16 * 1024;
assert.equal(schema.maxBytes, abiMaximum);

function ascii(value) {
  return new Uint8Array(Buffer.from(value, "ascii"));
}

function powers(count) {
  const result = [];
  for (let shift = 12; shift >= 0; --shift) {
    if ((count & (1 << shift)) !== 0) result.push(shift);
  }
  return result;
}

const library = instantiateBrowserExports(schema, module);
const probe = library.exports.probe_hex;
let cases = 0;

function decode(label, input, count) {
  const result = probe(input);
  const delimiter = result.indexOf(255, 1);
  assert.ok(delimiter >= 1, label);
  assert.deepEqual(result.subarray(0, delimiter), Uint8Array.of(0, ...powers(count)), label);
  const bytes = result.subarray(delimiter + 1);
  assert.equal(bytes.length, count, label);
  return bytes;
}

function expectBytes(label, input, octets) {
  assert.deepEqual(decode(label, input, octets.length), octets, label);
  cases += 1;
}

function expectError(label, input, tag, offset) {
  assert.deepEqual(probe(input), Uint8Array.of(tag, ...powers(offset)), label);
  cases += 1;
}

try {
  expectBytes("empty", new Uint8Array(), new Uint8Array());
  expectBytes("browser probe", ascii("00aFff"), Uint8Array.of(0, 175, 255));

  const all = Uint8Array.from({ length: 256 }, (_, index) => index);
  const encoded = Buffer.from(all).toString("hex");
  expectBytes("all 256 octets lower case", ascii(encoded), all);
  expectBytes("all 256 octets upper case", ascii(encoded.toUpperCase()), all);

  const octets = Uint8Array.from({ length: abiMaximum / 2 }, (_, index) => (index * 137 + (index >>> 8)) & 255);
  assert.equal(new Set(octets).size, 256);
  const lower = Buffer.from(octets).toString("hex");
  const mixed = ascii(Array.from(lower, (digit, index) => (index % 3 === 0 ? digit.toUpperCase() : digit)).join(""));
  assert.equal(mixed.length, abiMaximum);
  expectBytes("mixed exact 4 KiB", mixed.subarray(0, maximum), octets.subarray(0, maximum / 2));
  const saturated = new Uint8Array(maximum / 2).fill(255);
  expectBytes("all F/f exact 4 KiB", ascii("Ff".repeat(maximum / 2)), saturated);
  expectBytes("all lowercase f exact 4 KiB", ascii("f".repeat(maximum)), saturated);
  expectBytes("all zero exact 4 KiB", ascii("0".repeat(maximum)), new Uint8Array(maximum / 2));

  const chunks = [];
  for (let offset = 0; offset < mixed.length; offset += maximum) {
    chunks.push(decode("4 KiB chunk", mixed.subarray(offset, offset + maximum), maximum / 2));
  }
  assert.equal(chunks.length, 4);
  assert.deepEqual(Buffer.concat(chunks), Buffer.from(octets));
  cases += 1;
  expectBytes("short call after chunks", ascii("00aFff"), Uint8Array.of(0, 175, 255));

  const error = { digit: 1, odd: 2, limit: 3 };
  expectError("first invalid digit wins", ascii("g0??"), error.digit, 0);
  expectError("last invalid digit", ascii(`${lower.slice(0, maximum - 1)}g`), error.digit, maximum - 1);
  expectError("last invalid digit after lowercase f", ascii(`${"f".repeat(maximum - 1)}g`), error.digit, maximum - 1);
  expectError("valid unmatched digit", ascii("00A"), error.odd, 2);
  expectError("invalid unmatched digit beats odd length", ascii("00?"), error.digit, 2);
  expectError("odd input just below limit", mixed.subarray(0, maximum - 1), error.odd, maximum - 2);
  expectError("non-ASCII octet", Uint8Array.of(48, 255), error.digit, 1);
  expectError("invalid Nat 256", Uint8Array.of(0, 1, 48), error.digit, 0);
  const zeroPrefix = "0".repeat(maximum);
  expectError("4097 valid digits", ascii(`${zeroPrefix}0`), error.limit, maximum);
  expectError("invalid first unread digit", ascii(`${zeroPrefix}?`), error.limit, maximum);
  expectError("last admissible invalid digit before excess", ascii(`${zeroPrefix.slice(1)}?0`), error.digit, maximum - 1);
} finally {
  library.close();
}
console.log(`BROWSER_HEX_TEST_OK ${cases} cases`);
