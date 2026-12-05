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
const maximum = 16 * 1024;
assert.equal(schema.maxBytes, maximum);

function mixed(length, first = 173) {
  const values = Uint8Array.from({ length }, (_, index) => (index * 137 + (index >>> 8)) & 255);
  values[0] = first;
  return values;
}

function powers(count) {
  const result = [];
  for (let shift = 14; shift >= 0; --shift) {
    if ((count & (1 << shift)) !== 0) result.push(shift);
  }
  return result;
}

const maximumMixed = mixed(maximum);
assert.equal(new Set(maximumMixed).size, 256);
const cases = [
  ["empty", new Uint8Array(), 0, 0],
  ...[255, 256, 1024, 16383].map((count) => [`exact ${count}`, mixed(count), 0, count]),
  ["mixed full 16 KiB", maximumMixed, 0, maximum],
  ["all 255 full 16 KiB", new Uint8Array(maximum).fill(255), 0, maximum],
  ["early invalid 256", Uint8Array.of(1, 82), 1, 0],
  ["invalid octet in last admissible position", Uint8Array.of(2), 1, maximum - 1],
  ["last admissible invalid octet before excess", Uint8Array.of(2, 82), 1, maximum - 1],
  ["16385 valid octets", mixed(maximum, 3), 2, maximum],
  ["invalid octet beyond limit", Uint8Array.of(4), 2, maximum],
];
const library = instantiateBrowserExports(schema, module);
try {
  const validate = library.exports.probe_byte_validation;
  for (const [name, input, tag, count] of cases) {
    const expected = Uint8Array.of(tag, ...powers(count));
    assert.deepEqual(validate(input), expected, name);
  }
} finally {
  library.close();
}
console.log(`BROWSER_BYTE_VALIDATION_TEST_OK ${cases.length} cases`);
