import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

const [, , directory, ...extra] = process.argv;
if (!directory || extra.length) {
  throw new Error("usage: node tests/browser/checked_wasm_u64_arithmetic.mjs <artifact-dir>");
}

const maxU64 = (1n << 64n) - 1n;
const power32 = 1n << 32n;
const power53 = 1n << 53n;
const power63 = 1n << 63n;
const alternating = 0x5555_5555_5555_5555n;
const complement = 0xaaaa_aaaa_aaaa_aaaan;
const operands = [
  0n, 1n, 2n,
  power32 - 1n, power32, power32 + 1n,
  power53 - 1n, power53, power53 + 1n,
  power63 - 1n, power63, power63 + 1n,
  maxU64 - 1n, maxU64, alternating, complement,
];

const schema = JSON.parse(readFileSync(join(directory, "abi.json"), "utf8"));
const fixture = new URL("./checked_wasm_u64_arithmetic_abi.json", import.meta.url);
assert.deepEqual(schema, JSON.parse(readFileSync(fixture, "utf8")));
const { compileBrowserModule, instantiateBrowserExports } = await import(
  pathToFileURL(join(directory, "abi.mjs")).href
);
const module = await compileBrowserModule(readFileSync(join(directory, "module.wasm")));
const library = instantiateBrowserExports(schema, module);

function u64OrNull(value) {
  return value >= 0n && value <= maxU64 ? value : null;
}

function checkOperandPair(left, right) {
  const sum = left + right;
  const difference = left - right;
  const product = left * right;
  const totalOperations = {
    wrap_add: BigInt.asUintN(64, sum),
    wrap_sub: BigInt.asUintN(64, difference),
    wrap_mul: BigInt.asUintN(64, product),
    bit_and: left & right,
    bit_or: left | right,
    bit_xor: left ^ right,
    word_equal: left === right,
    word_less: left < right,
  };
  const checked = {
    add: u64OrNull(sum),
    sub: u64OrNull(difference),
    mul: u64OrNull(product),
    div: right === 0n ? null : left / right,
    rem: right === 0n ? null : left % right,
  };
  for (const [name, expected] of Object.entries(totalOperations)) {
    assert.equal(library.exports[name](left, right), expected, `${name}(${left}, ${right})`);
  }
  const fallback = left === 0n ? alternating : complement;
  for (const [operation, expected] of Object.entries(checked)) {
    const presentExport = `${operation}_present`;
    const valueExport = `${operation}_value`;
    assert.equal(library.exports[presentExport](left, right), expected !== null, `${presentExport}(${left}, ${right})`);
    assert.equal(library.exports[valueExport](left, right, fallback), expected ?? fallback,
      `${valueExport}(${left}, ${right}, ${fallback})`);
  }
}

try {
  for (const left of operands) {
    for (const right of operands) checkOperandPair(left, right);
  }
} finally {
  library.close();
}

console.log(`U64_ARITHMETIC_OK ${operands.length ** 2} operand pairs, ${schema.exports.length} exports`);
