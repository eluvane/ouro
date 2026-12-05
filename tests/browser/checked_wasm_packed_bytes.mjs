import { compileBrowserModule, instantiateBrowserExports } from "../../runtime/browser/abi.mjs";
import { equal, equalSequence, requireCondition } from "./wasm_conformance_assert.mjs";

const schema = {
  abiVersion: 1,
  imports: [],
  exports: [
    { name: "packed_size", parameters: [], result: "u32" },
    { name: "packed_storage_bytes", parameters: [], result: "u64" },
    { name: "packed_check_prefix", parameters: [], result: "bool" },
    { name: "packed_read_byte", parameters: ["u32"], result: "u32" },
  ],
};
const functionExports = schema.exports.map(({ name }) => JSON.stringify([name, "function"])).sort();
const expected = new Uint8Array(64);
expected.set([0, 1, 2, 127, 128, 255, 42]);
expected[63] = 90;

function readSnapshot(exports) {
  const size = exports.packed_size();
  equal(size, expected.length, "packed byte count");
  return Uint8Array.from({ length: size }, (_, index) => {
    const byte = exports.packed_read_byte(index);
    requireCondition(byte >= 0 && byte < 256, `packed byte ${index} is out of range`);
    return byte;
  });
}

function exportsOf(module) {
  return WebAssembly.Module.exports(module).map(({ name, kind }) => JSON.stringify([name, kind])).sort();
}

export async function checkPackedBytes(privateBytes, diagnosticBytes, memoryName) {
  const module = await compileBrowserModule(privateBytes);
  equal(WebAssembly.Module.imports(module).length, 0, "packed imports");
  equalSequence(exportsOf(module), functionExports, "packed private exports");
  const library = instantiateBrowserExports(schema, module);
  try {
    const packed = library.exports;
    equal(packed.packed_check_prefix(), true, "checked byte prefix");
    equalSequence(readSnapshot(packed), expected, "private packed snapshot");
    let failure;
    try {
      packed.packed_read_byte(-1);
    } catch (error) {
      failure = error;
    }
    equal(failure?.code, "argument", "negative input rejection");
  } finally {
    library.close();
  }

  const diagnostic = await compileBrowserModule(diagnosticBytes);
  equal(WebAssembly.Module.imports(diagnostic).length, 0, "diagnostic imports");
  const diagnosticExports = [...functionExports, JSON.stringify([memoryName, "memory"])].sort();
  equalSequence(exportsOf(diagnostic), diagnosticExports, "diagnostic exports");
  const { exports: packed } = await WebAssembly.instantiate(diagnostic);
  const memory = packed[memoryName];
  const storage = packed.packed_storage_bytes();
  requireCondition(storage >= BigInt(expected.length) && storage < BigInt(expected.length + 128),
    `packed storage is out of budget: ${storage} bytes`);
  equal(packed.packed_check_prefix(), 1, "diagnostic checked prefix");
  equal(packed.packed_read_byte(expected.length), 256, "end of allocation");
  equal(packed.packed_read_byte(0xFFFF_FFFF), 256, "maximum offset");

  for (const pages of [0, 1]) {
    const view = new Uint8Array(memory.buffer);
    const snapshot = readSnapshot(packed);
    const before = view.byteLength;
    equal(memory.grow(pages), before / 65536, "old page count");
    equal(view.byteLength, 0, "detached view length");
    const fresh = new Uint8Array(memory.buffer);
    requireCondition(fresh.buffer !== view.buffer, "memory growth must replace the buffer");
    const after = before + 65536 * pages;
    equal(fresh.byteLength, after, "new view length");
    equalSequence(snapshot, expected, "retained snapshot");
    for (let index = 0; index < 2048; ++index) {
      equal(packed.packed_check_prefix(), 1, "checked prefix after growth");
    }
    equal(memory.buffer.byteLength, after, "linear memory after repeated checked calls");
    equalSequence(readSnapshot(packed), expected, "packed source after growth");
    snapshot.fill(0);
    equalSequence(readSnapshot(packed), expected, "packed source after snapshot mutation");
  }
}
