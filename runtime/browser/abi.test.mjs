import assert from "node:assert/strict";
import test from "node:test";

import {
  BrowserAbiError,
  MAX_BROWSER_MODULE_BYTES,
  compileBrowserModule,
  instantiateBrowserExports,
  isBrowserScalar,
  validateBrowserAbiSchema,
  validateBrowserModuleSurface,
} from "./abi.mjs";

const I32 = 0x7f;
const I64 = 0x7e;
const F64 = 0x7c;
const LOCAL_GET = [0x20, 0];

function fixtureLength(value) {
  return value < 128 ? [value] : [(value % 128) + 128, Math.floor(value / 128)];
}

function wasmFixtureBytes(parameters, results, instructions, options = {}) {
  const { names = ["id"], extraMemory = false, start = false } = options;
  const type = [1, 0x60, parameters.length, ...parameters, results.length, ...results];
  const exports = [names.length + Number(extraMemory)];
  for (const name of names) {
    exports.push(...fixtureLength(name.length), ...Buffer.from(name, "ascii"), 0, 0);
  }
  if (extraMemory) exports.push(6, 109, 101, 109, 111, 114, 121, 2, 0);
  const body = [0, ...instructions, 0x0b];
  const code = [1, body.length, ...body];
  return Uint8Array.from([
    0, 97, 115, 109, 1, 0, 0, 0,
    1, type.length, ...type,
    3, 2, 1, 0,
    ...(extraMemory ? [5, 3, 1, 0, 1] : []),
    7, ...fixtureLength(exports.length), ...exports,
    ...(start ? [8, 1, 0] : []),
    10, code.length, ...code,
  ]);
}

function wasmFixture(parameters, results, instructions, options) {
  return new WebAssembly.Module(wasmFixtureBytes(parameters, results, instructions, options));
}

function scalarSchema(parameters, result) {
  return { abiVersion: 1, imports: [], exports: [{ name: "id", parameters, result }] };
}

function throwsAbi(code, action) {
  assert.throws(action, (error) => error instanceof BrowserAbiError && error.code === code);
}

test("extension code can load library bytes independently of the caller's buffer", async () => {
  const bytes = wasmFixtureBytes([I32], [I32], LOCAL_GET);
  const compiled = compileBrowserModule(bytes);
  bytes.fill(0);
  const library = instantiateBrowserExports(scalarSchema(["bool"], "bool"), await compiled);
  assert.equal(library.exports.id(true), true);
  library.close();

  await assert.rejects(compileBrowserModule(bytes), { code: "module" });
  const start = wasmFixtureBytes([], [], [], { start: true });
  await assert.rejects(compileBrowserModule(start), { code: "startup" });
});

test("module byte limits use the actual typed array extent", async () => {
  assert.equal(MAX_BROWSER_MODULE_BYTES, 2 * 1024 * 1024);
  const atLimit = new Uint8Array(MAX_BROWSER_MODULE_BYTES);
  const oversized = new Uint8Array(MAX_BROWSER_MODULE_BYTES + 1);
  for (const bytes of [atLimit, oversized]) {
    const customSectionSize = bytes.length - 12;
    bytes.set([
      0, 97, 115, 109, 1, 0, 0, 0,
      0, 0x80 | (customSectionSize & 0x7f), 0x80 | ((customSectionSize >> 7) & 0x7f), customSectionSize >> 14,
    ]);
    assert.equal(WebAssembly.validate(bytes), true);
    Object.defineProperty(bytes, "byteLength", { value: 0 });
  }
  assert.ok(await compileBrowserModule(atLimit) instanceof WebAssembly.Module);
  await assert.rejects(compileBrowserModule(oversized), { name: "BrowserAbiError", code: "module" });
  for (const impostor of [Object.create(Uint8Array.prototype), new Int8Array(atLimit)]) {
    await assert.rejects(compileBrowserModule(impostor), { name: "BrowserAbiError", code: "module" });
  }
});

test("schema v1 accepts only bounded scalar signatures", () => {
  const schema = scalarSchema(["u8", "u32", "i32", "u64", "i64", "bool"], null);
  const canonical = validateBrowserAbiSchema(schema);
  assert.deepEqual(canonical, schema);
  schema.exports[0].parameters.push("u8");
  assert.equal(canonical.exports[0].parameters.length, 6);
  assert.throws(() => { canonical.exports[0].name = "other"; }, TypeError);

  throwsAbi("version", () => validateBrowserAbiSchema({ ...schema, abiVersion: 2 }));
  throwsAbi("version", () => validateBrowserAbiSchema({ ...schema, abiVersion: "1" }));
  throwsAbi("imports", () => validateBrowserAbiSchema({ ...schema, imports: [{ name: "effect" }] }));
  throwsAbi("schema", () => validateBrowserAbiSchema({ ...schema, exports: [] }));
  throwsAbi("schema", () => validateBrowserAbiSchema({ ...schema, exports: Array(65).fill(schema.exports[0]) }));
  throwsAbi("schema", () => validateBrowserAbiSchema({ ...schema, exports: [schema.exports[0], schema.exports[0]] }));
  throwsAbi("schema", () => validateBrowserAbiSchema({ ...schema, rawPointer: true }));
  throwsAbi("schema", () => validateBrowserAbiSchema(scalarSchema(Array(33).fill("u8"), null)));
  throwsAbi("schema", () => validateBrowserAbiSchema(scalarSchema(new Array(1), null)));
  for (const type of ["number", "bytes", "handle", "callback", undefined, 0, ["u8"]]) {
    throwsAbi("schema", () => validateBrowserAbiSchema(scalarSchema([type], null)));
    throwsAbi("schema", () => validateBrowserAbiSchema(scalarSchema([], type)));
  }
  for (const name of ["", "a.b", "symbol\n", "é", "x".repeat(129)]) {
    throwsAbi("schema", () => validateBrowserAbiSchema({ ...schema, exports: [{ ...schema.exports[0], name }] }));
  }

  const accessor = { abiVersion: 1, imports: [] };
  Object.defineProperty(accessor, "exports", {
    enumerable: true,
    get() { assert.fail("schema must not evaluate accessors"); },
  });
  throwsAbi("schema", () => validateBrowserAbiSchema(accessor));
});

test("Wasm integer boundaries reject JS coercions", () => {
  const binary = wasmFixture([I32], [I32], LOCAL_GET);
  const unsigned = instantiateBrowserExports(scalarSchema(["u32"], "u32"), binary).exports.id;
  for (const value of [0, 1, 0x7fff_ffff, 0x8000_0000, 0xffff_ffff]) {
    assert.equal(unsigned(value), value);
  }
  const coercible = { valueOf() { assert.fail("argument validator must not coerce objects"); } };
  for (const value of [-1, 0x1_0000_0000, "7", 0n, null, false, NaN, Infinity, -Infinity, 1.5, coercible]) {
    throwsAbi("argument", () => unsigned(value));
  }
  throwsAbi("argument", () => unsigned());
  throwsAbi("argument", () => unsigned(1, 2));

  const signed = instantiateBrowserExports(scalarSchema(["i32"], "i32"), binary).exports.id;
  for (const value of [-0x8000_0000, -1, 0, 1, 0x7fff_ffff]) assert.equal(signed(value), value);
  throwsAbi("argument", () => signed(-0x8000_0001));
  throwsAbi("argument", () => signed(0x8000_0000));

  const byte = instantiateBrowserExports(scalarSchema(["u8"], "u8"), binary).exports.id;
  assert.equal(byte(255), 255);
  throwsAbi("argument", () => byte(256));
  throwsAbi("argument", () => byte(-1));
  assert.equal(isBrowserScalar("u64", 1n << 63n), true);
  assert.equal(isBrowserScalar("u64", 1), false);
  assert.equal(isBrowserScalar("bytes", Uint8Array.of(1)), false);
});

test("signed and unsigned i64 preserve BigInt exactly", () => {
  const binary = wasmFixture([I64], [I64], LOCAL_GET);
  const signed = instantiateBrowserExports(scalarSchema(["i64"], "i64"), binary).exports.id;
  const unsigned = instantiateBrowserExports(scalarSchema(["u64"], "u64"), binary).exports.id;
  for (const value of [-0x8000_0000_0000_0000n, -1n, 0n, 0x7fff_ffff_ffff_ffffn]) {
    assert.equal(signed(value), value);
  }
  for (const value of [0n, 1n, (1n << 53n) + 1n, 0x8000_0000_0000_0000n, 0xffff_ffff_ffff_ffffn]) {
    assert.equal(unsigned(value), value);
  }
  for (const value of [0, Number.MAX_SAFE_INTEGER, "1", -1n, 0x1_0000_0000_0000_0000n]) {
    throwsAbi("argument", () => unsigned(value));
  }
  throwsAbi("argument", () => signed(-0x8000_0000_0000_0001n));
  throwsAbi("argument", () => signed(0x8000_0000_0000_0000n));
});

test("schema signatures must match native function signatures", () => {
  const schema = scalarSchema(["u32"], "u32");
  const mismatches = [
    wasmFixture([F64], [F64], LOCAL_GET),
    wasmFixture([I32], [I32, I32], [...LOCAL_GET, ...LOCAL_GET]),
    wasmFixture([I32], [], []),
    wasmFixture([I32, I32], [I32], LOCAL_GET),
    wasmFixture([], [I32], [0x41, 0]),
  ];
  for (const mismatch of mismatches) {
    throwsAbi("signature", () => instantiateBrowserExports(schema, mismatch));
  }
  const unit = instantiateBrowserExports(scalarSchema([], null), wasmFixture([], [], []));
  assert.equal(unit.exports.id(), undefined);
  throwsAbi("module", () => instantiateBrowserExports(schema, { exports: { id: (v) => v } }));
  const extraMemory = wasmFixture([I32], [I32], LOCAL_GET, { extraMemory: true });
  throwsAbi("exports", () => instantiateBrowserExports(schema, extraMemory));
  const missing = { ...schema, exports: [{ ...schema.exports[0], name: "other" }] };
  throwsAbi("exports", () => instantiateBrowserExports(missing, wasmFixture([I32], [I32], LOCAL_GET)));

  const withImport = new WebAssembly.Module(Uint8Array.from([
    0, 97, 115, 109, 1, 0, 0, 0,
    1, 4, 1, 0x60, 0, 0,
    2, 9, 1, 2, 106, 115, 2, 105, 100, 0, 0,
    7, 6, 1, 2, 105, 100, 0, 0,
  ]));
  throwsAbi("imports", () => instantiateBrowserExports(scalarSchema([], null), withImport));
});

test("surface validation performs no startup execution", () => {
  const schema = scalarSchema([], null);
  const binary = wasmFixture([], [], [0x00], { start: true });
  assert.deepEqual(validateBrowserModuleSurface(schema, binary), schema);
  throwsAbi("startup", () => instantiateBrowserExports(schema, binary));
});

test("signature checks handle the schema's largest supported arity and export set", () => {
  const names = ["x".repeat(128), ...Array.from({ length: 63 }, (_element, index) => `f${index}`)];
  const parameters = Array(32).fill("u32");
  const schema = {
    abiVersion: 1,
    imports: [],
    exports: names.map((name) => ({ name, parameters, result: "u32" })),
  };
  const binary = wasmFixture(Array(32).fill(I32), [I32], LOCAL_GET, { names });
  const instance = instantiateBrowserExports(schema, binary);
  assert.equal(Object.keys(instance.exports).length, 64);
  for (const name of names) {
    assert.equal(instance.exports[name](0xffff_ffff, ...Array(31).fill(0)), 0xffff_ffff);
  }
});

test("invalid result encodings and fatal Wasm traps disable later calls", () => {
  const binary = wasmFixture([I32], [I32], LOCAL_GET);
  const bool = instantiateBrowserExports(scalarSchema(["bool"], "bool"), binary);
  assert.equal(bool.exports.id(false), false);
  assert.equal(bool.exports.id(true), true);
  throwsAbi("argument", () => bool.exports.id(1));
  bool.close();
  bool.close();
  throwsAbi("closed", () => bool.exports.id(true));

  const sibling = instantiateBrowserExports(scalarSchema(["bool"], "bool"), binary);
  assert.equal(sibling.exports.id(true), true);
  for (const [result, badTag] of [["bool", 2], ["u8", 256]]) {
    const invalid = instantiateBrowserExports(scalarSchema(["u32"], result), binary);
    throwsAbi("result", () => invalid.exports.id(badTag));
    throwsAbi("failed", () => invalid.exports.id(0));
  }
  const fatal = instantiateBrowserExports(scalarSchema([], null), wasmFixture([], [], [0x00]));
  throwsAbi("trap", fatal.exports.id);
  throwsAbi("failed", fatal.exports.id);
  assert.equal(sibling.exports.id(false), false);
});

test("Bool and U64 schema combinations agree with exact engine signatures", () => {
  const scalarTypes = ["bool", "u64"];
  const carriers = { bool: I32, u64: I64 };
  const constants = { bool: 0x41, u64: 0x42 };
  const values = { bool: true, u64: 1n };
  for (let arity = 0; arity <= 4; arity += 1) {
    for (let mask = 0; mask < 2 ** arity; mask += 1) {
      const parameters = Array.from({ length: arity }, (_, slot) => scalarTypes[(mask >> slot) & 1]);
      for (const result of scalarTypes) {
        const schema = scalarSchema(parameters, result);
        const module = wasmFixture(parameters.map((type) => carriers[type]), [carriers[result]], [constants[result], 1]);
        assert.deepEqual(validateBrowserAbiSchema(schema), schema);
        const library = instantiateBrowserExports(schema, module);
        assert.equal(library.exports.id(...parameters.map((type) => values[type])), values[result]);
        library.close();

        const signature = [...parameters, result];
        for (let changed = 0; changed < signature.length; changed += 1) {
          const mismatched = signature.map((type, slot) => slot === changed
            ? scalarTypes[1 - scalarTypes.indexOf(type)] : type);
          const wrongResult = mismatched.pop();
          const wrongSchema = scalarSchema(mismatched, wrongResult);
          assert.deepEqual(validateBrowserAbiSchema(wrongSchema), wrongSchema);
          throwsAbi("signature", () => instantiateBrowserExports(wrongSchema, module));
        }
      }
    }
  }
});

test("mixed Bool and U64 arguments preserve independent input words", () => {
  const schema = scalarSchema(["bool", "u64", "u64"], "u64");
  const select = [0x20, 1, 0x20, 2, 0x20, 0, 0x1b];
  const module = wasmFixture([I32, I64, I64], [I64], select);
  const library = instantiateBrowserExports(schema, module);
  const limit = 1n << 64n;
  let seed = 0x0123_4567_89ab_cdefn;
  const nextWord = () => {
    seed = (seed * 6364136223846793005n + 1442695040888963407n) % limit;
    return seed;
  };
  for (let pair = 0; pair < 256; pair += 1) {
    const left = nextWord();
    const right = nextWord();
    assert.equal(library.exports.id(true, left, right), left, `first word of pair ${pair}`);
    assert.equal(library.exports.id(false, left, right), right, `second word of pair ${pair}`);
  }
  library.close();

  const trapped = instantiateBrowserExports(schema, wasmFixture([I32, I64, I64], [I64], [0x00]));
  const valid = [true, 0n, 1n];
  const coercible = { valueOf() { assert.fail("the ABI must validate before coercion"); } };
  const invalid = [null, undefined, "1", 1, NaN, Infinity, Symbol("value"), coercible];
  const invalidBooleans = [...invalid, 0, 0n, 1n, Object(true)];
  const invalidWords = [...invalid, false, -1n, limit, Object(1n), -0];
  for (const [slot, values] of [[0, invalidBooleans], [1, invalidWords], [2, invalidWords]]) {
    for (const value of values) {
      const supplied = [...valid];
      supplied[slot] = value;
      throwsAbi("argument", () => trapped.exports.id(...supplied));
    }
  }
  for (const supplied of [[], valid.slice(0, 2), [...valid, 0n]]) {
    throwsAbi("argument", () => trapped.exports.id(...supplied));
  }
  throwsAbi("trap", () => trapped.exports.id(...valid));
  throwsAbi("failed", () => trapped.exports.id(...valid));
});

test("noncanonical Bool tags retire the instance across the i32 bit range", () => {
  const schema = scalarSchema(["u64"], "bool");
  const wrapI64 = [0xa7];
  const module = wasmFixture([I64], [I32], [...LOCAL_GET, ...wrapI64]);
  const valid = instantiateBrowserExports(schema, module);
  assert.equal(valid.exports.id(0n), false);
  assert.equal(valid.exports.id(1n), true);

  const tags = [3n, 0xffff_fffen, 0xffff_ffffn, ...Array.from({ length: 31 }, (_, bit) => 2n << BigInt(bit))];
  for (const tag of tags) {
    const library = instantiateBrowserExports(schema, module);
    throwsAbi("result", () => library.exports.id(tag));
    throwsAbi("failed", () => library.exports.id(1n));
  }
  assert.equal(valid.exports.id(1n), true);
  valid.close();
});
