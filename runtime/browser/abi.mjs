const ABI_VERSION = 1;
const MAX_EXPORTS = 64;
const MAX_PARAMETERS = 32;
export const MAX_BROWSER_MODULE_BYTES = 2 * 1024 * 1024;
const EXPORT_NAME = /^[A-Za-z_][A-Za-z0-9_]{0,127}$/;
const WASM_HEADER = [0, 97, 115, 109, 1, 0, 0, 0];
const WASM_I32 = 0x7f;
const WASM_I64 = 0x7e;
const ByteArray = Uint8Array;
const typedArray = Object.getPrototypeOf(ByteArray.prototype);
const arrayTag = Object.getOwnPropertyDescriptor(typedArray, Symbol.toStringTag).get;
const arrayLength = Object.getOwnPropertyDescriptor(typedArray, "byteLength").get;
const arraySet = typedArray.set;
const INTEGER_RANGES = new Map([
  ["u8", [0, 0xff]],
  ["u32", [0, 0xffff_ffff]],
  ["i32", [-0x8000_0000, 0x7fff_ffff]],
  ["u64", [0n, 0xffff_ffff_ffff_ffffn]],
  ["i64", [-0x8000_0000_0000_0000n, 0x7fff_ffff_ffff_ffffn]],
]);

export class BrowserAbiError extends Error {
  constructor(code, message, cause) {
    super(message, { cause });
    this.name = "BrowserAbiError";
    this.code = code;
  }
}

function dataField(value, key, label) {
  const field = Object.getOwnPropertyDescriptor(value, key);
  if (!field?.enumerable || !Object.hasOwn(field, "value")) {
    throw new BrowserAbiError("schema", `${label} must contain data field ${key}`);
  }
  return field.value;
}

function recordFields(value, fields, label) {
  if (value === null || typeof value !== "object") {
    throw new BrowserAbiError("schema", `${label} must be a record`);
  }
  const prototype = Object.getPrototypeOf(value);
  if ((prototype !== Object.prototype && prototype !== null) ||
      Reflect.ownKeys(value).length !== fields.length) {
    throw new BrowserAbiError("schema", `${label} must contain exactly ${fields.join(", ")}`);
  }
  return fields.map((field) => dataField(value, field, label));
}

function listItems(value, limit, label) {
  if (!Array.isArray(value) || value.length > limit ||
      Reflect.ownKeys(value).length !== value.length + 1) {
    throw new BrowserAbiError("schema", `${label} must be a list of at most ${limit} entries`);
  }
  const items = [];
  for (let index = 0; index < value.length; index += 1) {
    items.push(dataField(value, index, label));
  }
  return items;
}

function scalarType(value, label) {
  if (value !== "bool" && !INTEGER_RANGES.has(value)) {
    throw new BrowserAbiError("schema", `${label} must use a supported scalar type`);
  }
  return value;
}

export function validateBrowserAbiSchema(value) {
  const [abiVersion, imports, rawExports] = recordFields(
    value, ["abiVersion", "imports", "exports"], "browser ABI",
  );
  if (abiVersion !== ABI_VERSION) {
    throw new BrowserAbiError("version", `browser ABI requires version ${ABI_VERSION}`);
  }
  if (!Array.isArray(imports) || imports.length !== 0 || Reflect.ownKeys(imports).length !== 1) {
    throw new BrowserAbiError("imports", "browser scalar ABI forbids imports");
  }
  const entries = listItems(rawExports, MAX_EXPORTS, "exports");
  if (entries.length === 0) {
    throw new BrowserAbiError("schema", "browser ABI requires at least one export");
  }
  const names = new Set();
  const exports = entries.map((entry, index) => {
    const [name, rawParameters, rawResult] = recordFields(
      entry, ["name", "parameters", "result"], `export ${index}`,
    );
    if (typeof name !== "string" || !EXPORT_NAME.test(name) || names.has(name)) {
      throw new BrowserAbiError("schema", `export ${index} must have a unique ASCII identifier`);
    }
    names.add(name);
    const parameters = listItems(rawParameters, MAX_PARAMETERS, `${name} parameters`)
      .map((type, parameter) => scalarType(type, `${name} parameter ${parameter}`));
    const result = rawResult === null ? null : scalarType(rawResult, `${name} result`);
    return Object.freeze({ name, parameters: Object.freeze(parameters), result });
  });
  return Object.freeze({
    abiVersion,
    imports: Object.freeze([]),
    exports: Object.freeze(exports),
  });
}

function wasmType(type) {
  return type === "u64" || type === "i64" ? WASM_I64 : WASM_I32;
}

function encodeLength(value) {
  const bytes = [];
  do {
    const part = value % 128;
    value = Math.floor(value / 128);
    bytes.push(value === 0 ? part : part + 128);
  } while (value > 0);
  return bytes;
}

function encodeName(name) {
  return [...encodeLength(name.length), ...Array.from(name, (byte) => byte.charCodeAt(0))];
}

function section(id, payload) {
  return [id, ...encodeLength(payload.length), ...payload];
}

function checkWasmSignatures(entries, wasmExports) {
  const types = encodeLength(entries.length);
  const imports = encodeLength(entries.length);
  const namespace = encodeName("ouro");

  entries.forEach(({ name, parameters, result }, index) => {
    types.push(0x60, ...encodeLength(parameters.length), ...parameters.map(wasmType));
    if (result === null) {
      types.push(0);
    } else {
      types.push(1, wasmType(result));
    }
    imports.push(...namespace, ...encodeName(name), 0, ...encodeLength(index));
  });

  // An import-only module makes the engine compare exact function signatures.
  try {
    const signatureModule = new WebAssembly.Module(Uint8Array.from([
      ...WASM_HEADER, ...section(1, types), ...section(2, imports),
    ]));
    new WebAssembly.Instance(signatureModule, { ouro: wasmExports });
  } catch (cause) {
    if (cause instanceof WebAssembly.LinkError) {
      throw new BrowserAbiError("signature", "WASM export signature differs from the browser ABI", cause);
    }
    throw new BrowserAbiError("startup", "WASM signature check could not run", cause);
  }
}

export function isBrowserScalar(type, value) {
  if (type === "bool") return typeof value === "boolean";
  const range = INTEGER_RANGES.get(type);
  if (range === undefined) return false;
  const [minimum, maximum] = range;
  if (typeof minimum === "bigint") {
    return typeof value === "bigint" && value >= minimum && value <= maximum;
  }
  return Number.isInteger(value) && value >= minimum && value <= maximum;
}

function lowerArgument(type, value, name, index) {
  if (!isBrowserScalar(type, value)) {
    throw new BrowserAbiError("argument", `${name} argument ${index} must be ${type}`);
  }
  switch (type) {
    case "bool": return value ? 1 : 0;
    case "u32": return value > 0x7fff_ffff ? value - 0x1_0000_0000 : value;
    case "u64": return BigInt.asIntN(64, value);
    default: return value;
  }
}

function liftResult(type, value, name) {
  switch (type) {
    case "bool":
      if (value === 0 || value === 1) return value === 1;
      break;
    case "u8":
      if (isBrowserScalar(type, value)) return value;
      break;
    case "u32": return value < 0 ? value + 0x1_0000_0000 : value;
    case "u64": return BigInt.asUintN(64, value);
    default: return value;
  }
  throw new BrowserAbiError("result", `${name} returned a noncanonical ${type}`);
}

export async function compileBrowserModule(source) {
  if (arrayTag.call(source) !== "Uint8Array") {
    throw new BrowserAbiError("module", "expected WASM bytes in a Uint8Array");
  }
  const length = arrayLength.call(source);
  if (length > MAX_BROWSER_MODULE_BYTES) {
    throw new BrowserAbiError("module", "expected up to 2 MiB of WASM bytes");
  }
  let bytes;
  let module;
  try {
    // A fixed destination keeps allocation within the limit if shared memory grows.
    bytes = new ByteArray(length);
    arraySet.call(bytes, source);
    module = await WebAssembly.compile(bytes);
  } catch (cause) {
    throw new BrowserAbiError("module", "could not compile WASM library", cause);
  }

  // The engine validated the sections in this private snapshot. A library starts on its first call.
  let offset = WASM_HEADER.length;
  while (offset < bytes.length) {
    if (bytes[offset++] === 8) {
      throw new BrowserAbiError("startup", "WASM start sections are forbidden");
    }
    let size = 0;
    let multiplier = 1;
    let byte;
    do {
      byte = bytes[offset++];
      size += (byte & 0x7f) * multiplier;
      multiplier *= 128;
    } while (byte & 0x80);
    offset += size;
  }
  return module;
}

export function validateBrowserModuleSurface(value, module) {
  const schema = validateBrowserAbiSchema(value);
  let actualImports;
  try {
    actualImports = WebAssembly.Module.imports(module);
  } catch (cause) {
    throw new BrowserAbiError("module", "browser ABI requires a compiled WASM module", cause);
  }
  if (actualImports.length !== 0) {
    throw new BrowserAbiError("imports", "browser scalar ABI forbids WASM imports");
  }
  const expectedNames = new Set(schema.exports.map(({ name }) => name));
  const actualExports = WebAssembly.Module.exports(module);
  if (actualExports.length !== expectedNames.size ||
      actualExports.some(({ name, kind }) => kind !== "function" || !expectedNames.has(name))) {
    throw new BrowserAbiError("exports", "WASM exports differ from the browser ABI");
  }
  return schema;
}

// The caller approves the artifact and its startup and resource contracts.
export function instantiateBrowserExports(value, module) {
  const schema = validateBrowserModuleSurface(value, module);
  let wasmExports;
  try {
    wasmExports = new WebAssembly.Instance(module).exports;
  } catch (cause) {
    throw new BrowserAbiError("startup", "WASM instance could not start", cause);
  }
  checkWasmSignatures(schema.exports, wasmExports);

  let state = "open";
  const deactivate = (nextState) => {
    state = nextState;
    wasmExports = undefined;
  };
  const exports = Object.create(null);
  for (const { name, parameters, result } of schema.exports) {
    exports[name] = (...values) => {
      if (state !== "open") {
        throw new BrowserAbiError(state, `${name} cannot run in a ${state} WASM instance`);
      }
      if (values.length !== parameters.length) {
        throw new BrowserAbiError("argument", `${name} requires ${parameters.length} arguments`);
      }
      const lowered = parameters.map((type, index) => lowerArgument(type, values[index], name, index));
      const run = wasmExports[name];
      let rawResult;
      try {
        rawResult = run(...lowered);
      } catch (cause) {
        deactivate("failed");
        const code = cause instanceof WebAssembly.RuntimeError ? "trap" : "execution";
        throw new BrowserAbiError(code, `${name} failed during WASM execution`, cause);
      }
      try {
        return liftResult(result, rawResult, name);
      } catch (cause) {
        deactivate("failed");
        throw cause;
      }
    };
  }
  return Object.freeze({
    exports: Object.freeze(exports),
    close() {
      if (state === "open") deactivate("closed");
    },
  });
}
