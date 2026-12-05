export const MAX_BROWSER_MODULE_BYTES = 2 * 1024 * 1024;

const byteLimit = 16 * 1024;
const memoryName = "ouro_browser_internal_memory";
const wasmHeader = [0, 0x61, 0x73, 0x6d, 1, 0, 0, 0];
const wasmPageBytes = 64 * 1024;
const initialMemoryPages = 4;
const maximumMemoryPages = 64;
const memorySection = [1, 1, initialMemoryPages, maximumMemoryPages];
const functionTypes = new Map([
  ["input_offset", 0],
  ["output_offset", 0],
  ["buffer_limit", 0],
  ["invoke_bytes", 1],
]);
const compiledModules = new WeakSet();
const ByteArray = Uint8Array;
const WasmModule = WebAssembly.Module;
const WasmInstance = WebAssembly.Instance;
const compileWasm = WebAssembly.compile;
const wasmExportsOf = WasmModule.exports;
const instanceExports = Object.getOwnPropertyDescriptor(WasmInstance.prototype, "exports").get;
const apply = Reflect.apply;
const typedArray = Object.getPrototypeOf(ByteArray.prototype);
const arrayTag = Object.getOwnPropertyDescriptor(typedArray, Symbol.toStringTag).get;
const arrayLength = Object.getOwnPropertyDescriptor(typedArray, "byteLength").get;
const arrayBuffer = Object.getOwnPropertyDescriptor(typedArray, "buffer").get;
const arrayValues = typedArray.values;
const arraySet = typedArray.set;
const unsharedLength = Object.getOwnPropertyDescriptor(ArrayBuffer.prototype, "byteLength").get;
const memoryBuffer = Object.getOwnPropertyDescriptor(WebAssembly.Memory.prototype, "buffer").get;

export class BrowserAbiError extends Error {
  constructor(code, message, cause) {
    super(message, { cause });
    this.name = "BrowserAbiError";
    this.code = code;
  }
}

function record(value, fields) {
  if (value === null || typeof value !== "object" || Reflect.ownKeys(value).length !== fields.length) {
    throw new BrowserAbiError("schema", "expected the byte ABI record fields");
  }
  const descriptors = fields.map((field) => Object.getOwnPropertyDescriptor(value, field));
  if (descriptors.some((descriptor) => !descriptor || !Object.hasOwn(descriptor, "value"))) {
    throw new BrowserAbiError("schema", "expected byte ABI data fields");
  }
  return descriptors.map((descriptor) => descriptor.value);
}

function list(value, size) {
  if (!Array.isArray(value) || Object.getOwnPropertyDescriptor(value, "length").value !== size) {
    throw new BrowserAbiError("schema", "expected the byte ABI list length");
  }
  const fields = Array.from({ length: size }, (_, index) => String(index));
  return record(value, ["length", ...fields]).slice(1);
}

export function validateBrowserAbiSchema(value) {
  const [version, imports, exports, limit] = record(value, ["abiVersion", "imports", "exports", "maxBytes"]);
  list(imports, 0);
  const [entry] = list(exports, 1);
  const [name, parameters, result] = record(entry, ["name", "parameters", "result"]);
  const [parameter] = list(parameters, 1);
  if (version !== 1 || limit !== byteLimit || parameter !== "bytes" || result !== "bytes" ||
      typeof name !== "string" || !/^[A-Za-z_][A-Za-z0-9_]{0,127}$/.test(name) ||
      name === memoryName || name === "ouro_browser_typed_entry" || functionTypes.has(name)) {
    throw new BrowserAbiError("schema", "expected one bounded byte input and one bounded byte result");
  }
  const canonical = Object.freeze({ name, parameters: Object.freeze(["bytes"]), result: "bytes" });
  return Object.freeze({
    abiVersion: 1, imports: Object.freeze([]), exports: Object.freeze([canonical]), maxBytes: byteLimit,
  });
}

function byteLength(value, limit, typeCode, limitCode) {
  if (apply(arrayTag, value, []) !== "Uint8Array") {
    throw new BrowserAbiError(typeCode, "expected a Uint8Array");
  }
  const length = apply(arrayLength, value, []);
  if (length > limit) throw new BrowserAbiError(limitCode, "byte limit exceeded");
  try {
    apply(unsharedLength, apply(arrayBuffer, value, []), []);
    apply(arrayValues, value, []);
  } catch (cause) {
    throw new BrowserAbiError(typeCode, "expected an attached, in-bounds Uint8Array on a nonshared buffer", cause);
  }
  return length;
}

function sectionSize(bytes, offset) {
  let size = 0;
  for (let shift = 0; shift <= 28; shift += 7) {
    if (offset >= bytes.length) break;
    const byte = bytes[offset++];
    size += (byte & 127) * (2 ** shift);
    if ((byte & 128) === 0 && size <= 0xffff_ffff) return [size, offset];
  }
  throw new BrowserAbiError("module", "invalid Wasm section length");
}

function checkSections(bytes) {
  if (!wasmHeader.every((byte, index) => bytes[index] === byte)) {
    throw new BrowserAbiError("module", "invalid Wasm header");
  }
  let offset = wasmHeader.length;
  let foundMemory = false;
  while (offset < bytes.length) {
    const id = bytes[offset++];
    const [size, start] = sectionSize(bytes, offset);
    if (size > bytes.length - start) throw new BrowserAbiError("module", "truncated Wasm section");
    if (id === 2) throw new BrowserAbiError("imports", "byte ABI forbids Wasm imports");
    if (id === 8) throw new BrowserAbiError("startup", "Wasm start sections are forbidden");
    if (id === 5) {
      if (foundMemory || size !== memorySection.length ||
          !memorySection.every((byte, index) => bytes[start + index] === byte)) {
        throw new BrowserAbiError("memory", "expected one nonshared wasm32 memory with 4 to 64 pages");
      }
      foundMemory = true;
    }
    offset = start + size;
  }
  if (!foundMemory) throw new BrowserAbiError("memory", "missing byte ABI memory");
}

export async function compileBrowserModule(source) {
  byteLength(source, MAX_BROWSER_MODULE_BYTES, "module", "module");
  const bytes = new ByteArray(source);
  checkSections(bytes);
  let module;
  try {
    module = await compileWasm(bytes);
  } catch (cause) {
    throw new BrowserAbiError("module", "could not compile byte ABI module", cause);
  }
  compiledModules.add(module);
  return module;
}

export function validateBrowserModuleSurface(value, module) {
  const schema = validateBrowserAbiSchema(value);
  if (!compiledModules.has(module)) {
    throw new BrowserAbiError("module", "expected a Wasm module compiled by the byte adapter");
  }
  const exports = wasmExportsOf(module);
  if (exports.length !== functionTypes.size + 1 ||
      !exports.some(({ name, kind }) => name === memoryName && kind === "memory") ||
      [...functionTypes.keys()].some((expected) =>
        !exports.some(({ name, kind }) => name === expected && kind === "function"))) {
    throw new BrowserAbiError("exports", "Wasm exports differ from the byte ABI");
  }
  return schema;
}

function encodeName(name) {
  return [name.length, ...Array.from(name, (character) => character.charCodeAt(0))];
}

function checkSignatures(wasmExports) {
  const types = [2, 0x60, 0, 1, 0x7f, 0x60, 1, 0x7f, 1, 0x7f];
  const imports = [functionTypes.size];
  for (const [name, type] of functionTypes) imports.push(...encodeName("ouro"), ...encodeName(name), 0, type);
  // The engine compares each transfer function's machine signature.
  const validator = new WasmModule(new ByteArray([
    ...wasmHeader, 1, types.length, ...types, 2, imports.length, ...imports,
  ]));
  try {
    new WasmInstance(validator, { ouro: wasmExports });
  } catch (cause) {
    throw new BrowserAbiError("signature", "Wasm exports have incompatible byte ABI signatures", cause);
  }
}

function transferView(wasmExports, offset, length) {
  const buffer = apply(memoryBuffer, wasmExports[memoryName], []);
  const size = apply(unsharedLength, buffer, []);
  if (offset === 0 || offset > size || length > size - offset) {
    throw new BrowserAbiError("memory", "byte transfer window is out of bounds");
  }
  return new ByteArray(buffer, offset, length);
}

export function instantiateBrowserExports(value, module) {
  const schema = validateBrowserModuleSurface(value, module);
  let wasmExports;
  let inputOffset;
  let outputOffset;
  try {
    wasmExports = apply(instanceExports, new WasmInstance(module), []);
    checkSignatures(wasmExports);
    if (wasmExports.buffer_limit() !== byteLimit) throw new BrowserAbiError("memory", "invalid byte limit");
    inputOffset = wasmExports.input_offset() >>> 0;
    outputOffset = wasmExports.output_offset() >>> 0;
    const lastWindowStart = initialMemoryPages * wasmPageBytes - byteLimit;
    // The pinned linker puts the stack in the first page.
    if ([inputOffset, outputOffset].some((offset) => offset < wasmPageBytes || offset > lastWindowStart)) {
      throw new BrowserAbiError("memory", "byte transfer windows are outside the initial data region");
    }
    transferView(wasmExports, inputOffset, byteLimit);
    transferView(wasmExports, outputOffset, byteLimit);
    if (Math.abs(inputOffset - outputOffset) < byteLimit) {
      throw new BrowserAbiError("memory", "byte transfer windows overlap");
    }
  } catch (cause) {
    if (cause instanceof BrowserAbiError) throw cause;
    throw new BrowserAbiError("startup", "could not initialize byte export", cause);
  }

  function transform(input) {
    if (wasmExports === null) throw new BrowserAbiError("closed", "byte module is closed");
    if (arguments.length !== 1) throw new BrowserAbiError("argument", "expected one byte argument");
    const size = byteLength(input, byteLimit, "argument", "input-limit");
    let result;
    try {
      apply(arraySet, transferView(wasmExports, inputOffset, size), [input]);
      result = wasmExports.invoke_bytes(size);
      if (result >= 0 && result <= byteLimit) {
        // Callers receive an owned copy from the current memory after growth.
        return new ByteArray(transferView(wasmExports, outputOffset, result));
      }
    } catch (cause) {
      wasmExports = null;
      if (cause instanceof BrowserAbiError) throw cause;
      throw new BrowserAbiError("trap", "byte module failed during a call", cause);
    }
    if (result === -1) throw new BrowserAbiError("invalid-output", "Ouro result contains an invalid byte sequence");
    if (result === -2) throw new BrowserAbiError("output-limit", "Ouro result exceeds the byte limit");
    wasmExports = null;
    throw new BrowserAbiError("result", "byte module returned an invalid status");
  }

  return Object.freeze({
    exports: Object.freeze({ [schema.exports[0].name]: transform }),
    close() { wasmExports = null; },
  });
}
