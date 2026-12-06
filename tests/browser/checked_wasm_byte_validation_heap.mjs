import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync, writeFileSync } from "node:fs";

assert.equal(process.argv.length, 5, "expected diagnostic Wasm, build identity JSON, and report path");
const [wasmPath, identityPath, reportPath] = process.argv.slice(2);
const payload = readFileSync(wasmPath);
const identity = JSON.parse(readFileSync(identityPath, "utf8"));
assert.equal(createHash("sha256").update(payload).digest("hex"), identity.wasmSha256, "diagnostic Wasm digest");
const module = await WebAssembly.compile(payload);
assert.deepEqual(WebAssembly.Module.imports(module), []);
assert.deepEqual(WebAssembly.Module.exports(module).map(({ name }) => name).sort(), [
  "buffer_limit", "diagnostic_alloc_bytes", "diagnostic_live_bytes", "input_offset", "invoke_bytes",
  "ouro_browser_internal_memory", "output_offset",
]);

const maximumInputBytes = 16 * 1024;
const samplesPerWorkload = 4;
function mixedOctets(length) {
  const input = Uint8Array.from({ length }, (_, index) => (index * 137 + (index >>> 8)) & 255);
  input[0] = 173;
  return input;
}

function expectedValidationReply(inputBytes) {
  // The success tag is followed by the set-bit positions in descending order.
  const bytes = [0];
  for (let power = 14; power >= 0; --power) {
    if ((inputBytes & (1 << power)) !== 0) bytes.push(power);
  }
  return Uint8Array.from(bytes);
}

function counterBytes(counter) {
  assert.equal(typeof counter, "bigint", "expected a Wasm i64 byte counter");
  const bytes = Number(counter);
  assert(Number.isSafeInteger(bytes) && bytes >= 0, "expected an exact byte counter");
  return bytes;
}

const fullMixed = mixedOctets(maximumInputBytes);
assert.equal(new Set(fullMixed).size, 256);
const workloads = [
  ["mixed 3 bytes", mixedOctets(3)],
  ["all 255 3 bytes", new Uint8Array(3).fill(255)],
  ["mixed 16 KiB", fullMixed],
  ["all 255 16 KiB", new Uint8Array(maximumInputBytes).fill(255)],
];
const results = [];
for (const [name, input] of workloads) {
  const { exports } = new WebAssembly.Instance(module);
  const memory = exports.ouro_browser_internal_memory;
  assert.equal(exports.buffer_limit(), maximumInputBytes);
  const inputOffset = exports.input_offset();
  const outputOffset = exports.output_offset();
  const expected = expectedValidationReply(input.length);
  const samples = [];
  for (let index = 0; index < samplesPerWorkload; ++index) {
    new Uint8Array(memory.buffer, inputOffset, input.length).set(input);
    const linearMemoryBeforeBytes = memory.buffer.byteLength;
    const allocatedBeforeBytes = counterBytes(exports.diagnostic_alloc_bytes());
    const liveBeforeBytes = counterBytes(exports.diagnostic_live_bytes());
    const outputBytes = exports.invoke_bytes(input.length);
    const allocatedAfterBytes = counterBytes(exports.diagnostic_alloc_bytes());
    const liveAfterBytes = counterBytes(exports.diagnostic_live_bytes());
    assert.equal(outputBytes, expected.length, name);
    // Read the current buffer because the call can grow linear memory.
    assert.deepEqual(new Uint8Array(memory.buffer, outputOffset, outputBytes), expected, name);
    const grossAllocatedBytes = allocatedAfterBytes - allocatedBeforeBytes;
    const liveDeltaBytes = liveAfterBytes - liveBeforeBytes;
    assert(grossAllocatedBytes > 0, `${name}: allocation counter did not increase`);
    if (index > 0) assert.equal(liveDeltaBytes, 0, `${name}: live heap after release`);
    samples.push({ allocatedBeforeBytes, allocatedAfterBytes, grossAllocatedBytes, liveBeforeBytes, liveAfterBytes,
                   liveDeltaBytes, linearMemoryBeforeBytes, linearMemoryAfterBytes: memory.buffer.byteLength });
  }
  results.push({ workload: name, inputBytes: input.length, inputSha256: createHash("sha256").update(input).digest("hex"),
                 expected: [...expected], samples });
}

const report = {
  kind: "ouro.browser-byte-validation-heap-diagnostic.v1",
  method: "One fresh diagnostic instance per workload. Sample Ouro counters immediately before and after invoke_bytes releases its call scope. The first call can initialize runtime caches.",
  inputGeneration: { mixed: "Byte 0 is 173. Each other byte is (index * 137 + (index >>> 8)) & 255.", all255: "Every byte is 255." },
  samplesPerWorkload,
  host: { node: process.version, v8: process.versions.v8, os: process.platform, arch: process.arch },
  identity,
  results,
};
writeFileSync(reportPath, `${JSON.stringify(report, null, 2)}\n`, { flag: "wx" });
console.log(`BROWSER_BYTE_VALIDATION_HEAP_PASS ${results.length} workloads`);
