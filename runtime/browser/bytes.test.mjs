import assert from "node:assert/strict";
import test from "node:test";

import { compileBrowserModule, instantiateBrowserExports, validateBrowserAbiSchema } from "./bytes.mjs";

const schema = { abiVersion: 1, imports: [], exports: [{ name: "decode", parameters: ["bytes"], result: "bytes" }], maxBytes: 16384 };

function fixture({ memory = [1, 1, 4, 64], imports = false, start = false, invokeType = 1,
                   outputOffset = [0x80, 0x80, 5], invoke = [0x41, 1, 0x40, 0, 0x1a, 0x41, 1] } = {}) {
  const exports = [5];
  ["input_offset", "output_offset", "buffer_limit", "invoke_bytes"].forEach((name, index) => {
    exports.push(name.length, ...Buffer.from(name), 0, index);
  });
  const memoryName = "ouro_browser_internal_memory";
  exports.push(memoryName.length, ...Buffer.from(memoryName), 2, 0);
  const body = (instructions) => [instructions.length + 2, 0, ...instructions, 0x0b];
  const code = [4, ...body([0x41, 0x80, 0x80, 4]), ...body([0x41, ...outputOffset]),
    ...body([0x41, 0x80, 0x80, 1]), ...body(invoke)];
  const data = [1, 0, 0x41, 0x80, 0x80, 5, 0x0b, 1, 37];
  return Uint8Array.from([
    0, 97, 115, 109, 1, 0, 0, 0,
    1, 10, 2, 0x60, 0, 1, 0x7f, 0x60, 1, 0x7f, 1, 0x7f,
    ...(imports ? [2, 1, 0] : []),
    3, 5, 4, 0, 0, 0, invokeType,
    5, memory.length, ...memory,
    7, exports.length, ...exports,
    ...(start ? [8, 1, 0] : []),
    10, code.length, ...code,
    11, data.length, ...data,
  ]);
}

test("the byte ABI has a closed bounded schema", () => {
  assert.deepEqual(validateBrowserAbiSchema(schema), schema);
  const wrongKind = { ...schema, exports: [{ ...schema.exports[0], parameters: ["u64"] }] };
  const internalName = { ...schema, exports: [{ ...schema.exports[0], name: "invoke_bytes" }] };
  for (const value of [wrongKind, internalName, { ...schema, maxBytes: 0 }, { ...schema, pointer: 0 }]) {
    assert.throws(() => validateBrowserAbiSchema(value), { code: "schema" });
  }
});

test("byte modules require exact memory, machine signatures and adapter provenance", async () => {
  assert.throws(() => instantiateBrowserExports(schema, new WebAssembly.Module(fixture())), { code: "module" });
  for (const memory of [[1, 0, 4], [1, 1, 3, 64], [1, 1, 4, 65], [1, 3, 4, 64]]) {
    await assert.rejects(compileBrowserModule(fixture({ memory })), { code: "memory" });
  }
  await assert.rejects(compileBrowserModule(fixture({ start: true })), { code: "startup" });
  await assert.rejects(compileBrowserModule(fixture({ imports: true })), { code: "imports" });
  const wrongSignature = await compileBrowserModule(fixture({ invokeType: 0 }));
  assert.throws(() => instantiateBrowserExports(schema, wrongSignature), { code: "signature" });
  const overlap = await compileBrowserModule(fixture({ outputOffset: [0x80, 0x80, 4] }));
  assert.throws(() => instantiateBrowserExports(schema, overlap), { code: "memory" });
  const stack = await compileBrowserModule(fixture({ outputOffset: [16] }));
  assert.throws(() => instantiateBrowserExports(schema, stack), { code: "memory" });
});

test("byte calls copy after growth and reject invalid caller buffers", async () => {
  const bytes = fixture();
  const pending = compileBrowserModule(bytes);
  bytes.fill(0);
  const library = instantiateBrowserExports(schema, await pending);
  assert.deepEqual(Object.keys(library.exports), ["decode"]);
  const { decode } = library.exports;
  const input = Uint8Array.of(9);
  const first = decode(input);
  assert.deepEqual(first, Uint8Array.of(37));
  assert.deepEqual(input, Uint8Array.of(9));
  first[0] = 0;
  assert.deepEqual(decode(input), Uint8Array.of(37));
  const detached = Uint8Array.of(1);
  structuredClone(detached.buffer, { transfer: [detached.buffer] });
  const resizable = new ArrayBuffer(8, { maxByteLength: 16 });
  const crossed = new Uint8Array(resizable, 4, 4);
  resizable.resize(1);
  for (const value of [Int8Array.of(0), new Uint8Array(new SharedArrayBuffer(1)), detached, crossed]) {
    assert.throws(() => decode(value), { code: "argument" });
  }
  assert.throws(() => decode(input, input), { code: "argument" });
  assert.throws(() => decode(new Uint8Array(schema.maxBytes + 1)), { code: "input-limit" });
  library.close();
  assert.throws(() => decode(input), { code: "closed" });
});

test("typed byte results expose errors and traps retire the receiver", async () => {
  for (const [status, code] of [[0x7f, "invalid-output"], [0x7e, "output-limit"]]) {
    const module = await compileBrowserModule(fixture({ invoke: [0x41, status] }));
    const library = instantiateBrowserExports(schema, module);
    assert.throws(() => library.exports.decode(Uint8Array.of()), { code });
    assert.throws(() => library.exports.decode(Uint8Array.of()), { code });
    library.close();
  }
  const trapped = await compileBrowserModule(fixture({ invoke: [0] }));
  const library = instantiateBrowserExports(schema, trapped);
  assert.throws(() => library.exports.decode(Uint8Array.of()), { code: "trap" });
  assert.throws(() => library.exports.decode(Uint8Array.of()), { code: "closed" });
});

test("caller code cannot observe transfer windows through a later constructor override", async () => {
  const module = await compileBrowserModule(fixture());
  const input = Uint8Array.of(9);
  const NativeBytes = Uint8Array;
  const NativeInstance = WebAssembly.Instance;
  const observed = [];
  let library;
  try {
    globalThis.Uint8Array = class extends NativeBytes {
      constructor(...args) {
        if (args[0] instanceof ArrayBuffer) observed.push(args[0]);
        super(...args);
      }
    };
    WebAssembly.Instance = class extends NativeInstance {
      constructor(...args) {
        super(...args);
        observed.push(this.exports);
      }
    };
    library = instantiateBrowserExports(schema, module);
    assert.equal(library.exports.decode(input)[0], 37);
  } finally {
    globalThis.Uint8Array = NativeBytes;
    WebAssembly.Instance = NativeInstance;
    library?.close();
  }
  assert.equal(observed.length, 0);
});
