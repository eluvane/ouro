const maximum = 16 * 1024;
const exportName = "probe_byte_view";

function fullInput(selector, index = 0) {
  const input = Uint8Array.from({ length: maximum }, (_, position) =>
    (position * 137 + (position >>> 6) + index) % 251);
  input[0] = selector;
  input[1] = index;
  // Only the endpoint is 255. Reading it checks the full view extent.
  input[input.length - 1] = 255;
  return input;
}

export function byteViewCases() {
  const parent = Uint8Array.of(2, 10, 0, 255, 42, 7, 91);
  const child = parent.subarray(1, 5);
  const sibling = parent.subarray(4, 6);
  const nested = child.subarray(1, 3);
  const bounded = Uint8Array.of(3, 71, 0, 64);
  const extent = bounded.length;
  const cases = [
    ["empty view and empty slice", new Uint8Array(), [0, 0, 0, 0, 0]],
    ["read a valid zero byte", Uint8Array.of(0), [0, 1, 0]],
    ["invalid octet at index one", Uint8Array.of(1), [1, 1]],
    ["nested slice preserves parent and sibling", parent,
      [2, parent.length, child.length, sibling.length, nested.length,
        nested[1], nested[0], child[0], sibling[1], parent[6], parent[0]]],
    ["exact slice and index bounds and zero-length slice at end", bounded,
      [3, extent + 1, 0, extent, extent - 1, 2, extent, extent, 1, extent, extent, extent, 0, 0, 0]],
    ["one source octet over the construction limit", fullInput(5), [5]],
  ];
  for (const index of [7, 2, 5, 0]) {
    const input = fullInput(4, index);
    const tail = input.subarray(input.length - 8);
    cases.push([`16 KiB near-end index ${index}`, input, [4, tail.length, tail[index]]]);
  }
  return cases.map(([name, input, expected]) => ({ name, input, expected: Uint8Array.from(expected) }));
}

export async function checkByteViewCases(call) {
  const cases = byteViewCases();
  for (const { name, input, expected } of cases) {
    const actual = await call(input);
    if (!(actual instanceof Uint8Array) && !Array.isArray(actual)) {
      throw new Error(`${name}: an octet sequence was expected`);
    }
    if (actual.length !== expected.length) {
      throw new Error(`${name}: expected ${expected.length} bytes, got ${actual.length}`);
    }
    for (let index = 0; index < expected.length; index += 1) {
      if (!Object.is(actual[index], expected[index])) {
        throw new Error(`${name}: unexpected byte at ${index}`);
      }
    }
  }
  return cases.length;
}

async function checkBundle(directory) {
  const { readFile } = await import("node:fs/promises");
  const { resolve } = await import("node:path");
  const { pathToFileURL } = await import("node:url");
  const { compileBrowserModule, instantiateBrowserExports } = await import(
    pathToFileURL(resolve(directory, "abi.mjs")).href
  );
  const schema = JSON.parse(await readFile(resolve(directory, "abi.json"), "utf8"));
  if (schema.maxBytes !== maximum || schema.exports.length !== 1 || schema.exports[0].name !== exportName) {
    throw new Error("unexpected byte view ABI");
  }
  const module = await compileBrowserModule(await readFile(resolve(directory, "module.wasm")));
  const library = instantiateBrowserExports(schema, module);
  try {
    return await checkByteViewCases(library.exports[exportName]);
  } finally {
    library.close();
  }
}

if (typeof process !== "undefined" && process.argv[1]) {
  const { pathToFileURL } = await import("node:url");
  if (pathToFileURL(process.argv[1]).href === import.meta.url) {
    const directory = process.argv[2];
    if (!directory) throw new Error("expected a checked byte view artifact directory");
    console.log(`BROWSER_BYTE_VIEW_TEST_OK ${await checkBundle(directory)} cases`);
  }
}
