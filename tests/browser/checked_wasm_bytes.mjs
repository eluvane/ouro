import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

const directory = process.argv[2];
const { compileBrowserModule, instantiateBrowserExports } = await import(
  pathToFileURL(join(directory, "abi.mjs")).href
);
const schema = JSON.parse(readFileSync(join(directory, "abi.json"), "utf8"));
assert.deepEqual(schema, {
  abiVersion: 1,
  imports: [],
  exports: [{ name: "increment_first", parameters: ["bytes"], result: "bytes" }],
  maxBytes: 16384,
});
const module = await compileBrowserModule(readFileSync(join(directory, "module.wasm")));
assert.deepEqual(WebAssembly.Module.imports(module), []);
const library = instantiateBrowserExports(schema, module);
try {
  assert.deepEqual(Reflect.ownKeys(library).sort(), ["close", "exports"]);
  assert.deepEqual(Reflect.ownKeys(library.exports), ["increment_first"]);
  const increment = library.exports.increment_first;
  assert.deepEqual(increment(new Uint8Array()), new Uint8Array());

  const input = Uint8Array.of(10, 0, 255);
  const first = increment(input);
  input.fill(77);
  const maximum = new Uint8Array(schema.maxBytes).fill(34);
  const second = increment(maximum);
  const expectedMaximum = new Uint8Array(schema.maxBytes).fill(34);
  expectedMaximum[0] = 35;
  maximum.fill(0);
  assert.deepEqual(first, Uint8Array.of(11, 0, 255));
  assert.deepEqual(second, expectedMaximum);
  assert.notEqual(first.buffer, second.buffer);
  assert.equal(first.buffer.byteLength, first.byteLength);
  assert.equal(second.buffer.byteLength, second.byteLength);

  assert.throws(() => increment(new Uint8Array(schema.maxBytes + 1)), {
    name: "BrowserAbiError", code: "input-limit",
  });
  assert.throws(() => increment(Uint8Array.of(255, 1)), {
    name: "BrowserAbiError", code: "invalid-output",
  });
  assert.deepEqual(first, Uint8Array.of(11, 0, 255));
} finally {
  library.close();
}
