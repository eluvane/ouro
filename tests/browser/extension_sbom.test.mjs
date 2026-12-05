import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import fs, { link, mkdir, mkdtemp, readFile, realpath, rm, symlink, writeFile } from "node:fs/promises";
import { syncBuiltinESMExports } from "node:module";
import { tmpdir } from "node:os";
import { join, sep } from "node:path";
import { fileURLToPath } from "node:url";
import test from "node:test";

import { extensionSbom } from "../../scripts/browser_extension_sbom.mjs";

const entry = fileURLToPath(new URL("../../scripts/browser_extension.mjs", import.meta.url));
const digest = (bytes) => createHash("sha256").update(bytes).digest("hex");
const json = async (path) => JSON.parse(await readFile(path, "utf8"));
const put = (path, value) => writeFile(path, JSON.stringify(value));
const run = (...args) => spawnSync(process.execPath, [entry, ...args], { encoding: "utf8", timeout: 10000 });
const noticeHash = digest("not an SPDX claim");

async function fixture(t, modern = true) {
  const root = await mkdtemp(join(await realpath(tmpdir()), "ouro-app-sbom-"));
  t.after(() => rm(root, { recursive: true }));
  const library = join(root, "library");
  const app = join(root, "app");
  const packaged = join(root, "packaged");
  await mkdir(library);
  await mkdir(join(app, "styles"), { recursive: true });
  await put(join(app, "app.json"), { name: "Sample application", version: "1.2", assets: ["styles/theme.css"] });
  for (const name of ["popup.html", "popup.mjs", "background.mjs", "styles/theme.css"]) {
    await writeFile(join(app, name), `fixture for ${name}`);
  }
  const artifacts = {
    "module.wasm": Buffer.from("0061736d0100000001060160017e017e0302010007060102696400000a0601040020000b", "hex"),
    "abi.json": Buffer.from(JSON.stringify({
      abiVersion: 1, imports: [], exports: [{ name: "id", parameters: ["u64"], result: "u64" }],
    })),
    "abi.mjs": await readFile(new URL("../../runtime/browser/abi.mjs", import.meta.url)),
  };
  for (const [name, bytes] of Object.entries(artifacts)) await writeFile(join(library, name), bytes);
  const receipt = {
    kind: "ouro.browser-library.v1",
    target: { profile: "wasm32-browser-u64-v1", abi_version: 1 },
    artifacts: Object.fromEntries(Object.entries(artifacts).map(([name, bytes]) => [name, { sha256: digest(bytes) }])),
    packageLock: { lockVersion: 2, sha256: digest("lock"), packages: { demo: `sha256:${digest("package")}` } },
  };
  if (modern) {
    receipt.packageLock.components = { demo: { version: "2.0.0", notices: { "legal/LICENSE.txt": noticeHash } } };
    receipt.toolchain = { llvmVersion: "21.1.5", clangSha256: digest("compiler") };
    receipt.notices = { "ouro/LICENSE": { status: "present", sha256: noticeHash } };
  }
  const compiler = join(library, "manifest.json");
  await put(compiler, receipt);
  const result = run("app", "chrome", library, app, packaged);
  assert.equal(result.status, 0, result.stderr || String(result.error));
  return { root, packaged, compiler, receipt, build: join(packaged, "build.json") };
}

function rejected(data, message) {
  const result = run("sbom", data.packaged, data.compiler);
  assert.equal(result.status, 1, result.stderr || String(result.error));
  assert.equal(result.stdout, "");
  assert.match(result.stderr, message);
}

async function updateCompilerReceipt(data) {
  await put(data.compiler, data.receipt);
  const build = await json(data.build);
  build.compilerReceiptSha256 = digest(await readFile(data.compiler));
  await put(data.build, build);
}

test("emits a deterministic CycloneDX inventory of actual packaged bytes", async (t) => {
  const data = await fixture(t);
  const first = run("sbom", data.packaged, data.compiler);
  const second = run("sbom", data.packaged, data.compiler);
  assert.equal(first.status, 0, first.stderr);
  assert.equal(first.stderr, "");
  assert.equal(second.stdout, first.stdout);
  const bom = JSON.parse(first.stdout);
  assert.equal(bom.bomFormat, "CycloneDX");
  assert.equal(bom.specVersion, "1.6");
  assert.deepEqual(bom.metadata.component, {
    type: "application", "bom-ref": "extension", name: "Sample application", version: "1.2",
  });
  const app = await json(data.build);
  const expected = { ...app.sha256, "build.json": digest(await readFile(data.build)) };
  const shipped = bom.components.filter((component) => component.type === "file");
  assert.deepEqual(shipped.map((component) => component.name), Object.keys(expected).sort());
  for (const { name, hashes } of shipped) {
    assert.deepEqual(hashes, [{ alg: "SHA-256", content: expected[name] }]);
    assert.equal(hashes[0].content, digest(await readFile(join(data.packaged, name))));
  }
  const library = bom.components.find((component) => component.type === "library");
  assert.equal(library.version, "2.0.0");
  assert.deepEqual(library.properties, [
    { name: "ouro:package:treeDigest", value: data.receipt.packageLock.packages.demo },
    { name: "ouro:package:noticeSha256:legal/LICENSE.txt", value: noticeHash },
  ]);
  assert.equal(library.licenses, undefined);
  assert.deepEqual(bom.dependencies[1], { ref: "file:module.wasm", dependsOn: ["library:demo"] });
  assert.ok(bom.metadata.properties.some(({ name, value }) => name === "ouro:build:compilerReceiptSha256" &&
    value === app.compilerReceiptSha256));
  const clang = bom.metadata.tools.components.find(({ name }) => name === "Clang");
  assert.equal(clang.version, "21.1.5");
  assert.ok(!bom.components.some(({ name }) => name === "Clang" || name === "ouro/LICENSE"));
});

test("retains a legacy package tree digest without inventing version or notice data", async (t) => {
  const data = await fixture(t, false);
  const result = run("sbom", data.packaged, data.compiler);
  assert.equal(result.status, 0, result.stderr);
  const bom = JSON.parse(result.stdout);
  const library = bom.components.find((component) => component.type === "library");
  assert.equal(library.version, undefined);
  assert.deepEqual(library.properties, [
    { name: "ouro:package:treeDigest", value: data.receipt.packageLock.packages.demo },
  ]);
  assert.equal(bom.metadata.tools, undefined);
  assert.equal(bom.formulation, undefined);
});

test("records the complete mixed C input closure as formulation evidence", async (t) => {
  const data = await fixture(t);
  const inputs = {
    "runtime/ouro_rt.c": ["runtime/ouro_rt.c", "runtime/ouro_rt.h", "clang-resource/include/stdint.h"],
    "generated/checked.c": ["generated/checked.c", "runtime/ouro_rt.h"],
    "generated/entry.c": ["generated/entry.c", "runtime/ouro_rt.h"],
    "emscripten/system/lib/libc/musl/src/string/memcpy.c": ["emscripten/system/lib/libc/musl/src/string/memcpy.c"],
    "emscripten/system/lib/dlmalloc.c": ["emscripten/system/lib/dlmalloc.c", "emscripten/cache/sysroot/include/stdlib.h"],
  };
  const hashes = Object.fromEntries(Object.values(inputs).flat().map((path) => [path, digest(path)]));
  data.receipt.cInputs = { files: hashes, translationUnits: inputs };
  const main = "src/main.ouro";
  const dependency = "_ouro_pkgs/demo/src/lib.ouro";
  data.receipt.sourceUnits = { [main]: digest("main"), [dependency]: digest("import") };
  data.receipt.source = { path: main, sha256: data.receipt.sourceUnits[main] };
  const muslNotice = "emscripten/system/lib/libc/musl/COPYRIGHT";
  data.receipt.notices[muslNotice] = { status: "present", sha256: digest(muslNotice) };
  data.receipt.notices["emscripten/LICENSE"] = { status: "present", sha256: digest("emscripten notice") };

  await updateCompilerReceipt(data);
  const result = run("sbom", data.packaged, data.compiler);
  assert.equal(result.status, 0, result.stderr);
  const bom = JSON.parse(result.stdout);
  const [formula] = bom.formulation;
  const groups = new Map(formula.components.map((group) => [group.name, group]));
  assert.deepEqual([...groups.keys()], ["Ouro runtime", "musl", "Emscripten system C and headers",
    "Generated C", "Clang resource headers", "Checked Ouro sources"]);
  const ouroSources = groups.get("Checked Ouro sources").components;
  assert.deepEqual(ouroSources.map(({ name }) => name), [dependency, main]);
  for (const input of ouroSources) {
    assert.deepEqual(input.hashes, [{ alg: "SHA-256", content: data.receipt.sourceUnits[input.name] }]);
    assert.ok(!bom.components.some(({ name }) => name === input.name));
  }
  assert.deepEqual(ouroSources[1].properties, [{ name: "ouro:build:sourceRole", value: "entry" }]);
  assert.deepEqual(groups.get("musl").components.map(({ name }) => name),
    ["emscripten/system/lib/libc/musl/src/string/memcpy.c"]);
  assert.deepEqual(groups.get("musl").properties, [{
    name: `ouro:build:noticeSha256:${muslNotice}`, value: digest(muslNotice),
  }]);
  assert.deepEqual(groups.get("Ouro runtime").properties,
    [{ name: "ouro:build:noticeSha256:ouro/LICENSE", value: noticeHash }]);
  assert.deepEqual(groups.get("Emscripten system C and headers").properties,
    [{ name: "ouro:build:noticeSha256:emscripten/LICENSE", value: digest("emscripten notice") }]);
  const observed = formula.components.filter(({ name }) => name !== "Checked Ouro sources")
    .flatMap((group) => group.components);
  assert.deepEqual(observed.map(({ name }) => name).sort(), Object.keys(hashes).sort());
  for (const input of observed) {
    assert.deepEqual(input.hashes, [{ alg: "SHA-256", content: hashes[input.name] }]);
    assert.equal(input.properties?.[0].value === "translation-unit", Object.hasOwn(inputs, input.name));
    assert.ok(!bom.components.some(({ name }) => name === input.name));
  }
  const refs = [bom.metadata.component, ...bom.components, formula, ...formula.components, ...observed, ...ouroSources]
    .map((component) => component["bom-ref"]);
  assert.equal(new Set(refs).size, refs.length);

  data.receipt.cInputs = { files: hashes };
  await updateCompilerReceipt(data);
  rejected(data, /requires both files and translationUnits/);
  data.receipt.cInputs = { translationUnits: inputs };
  await updateCompilerReceipt(data);
  rejected(data, /requires both files and translationUnits/);
  data.receipt.cInputs = { files: hashes, translationUnits: { ...inputs, "generated/entry.c": ["not-recorded.c"] } };
  await updateCompilerReceipt(data);
  rejected(data, /incomplete C input evidence/);
});

test("accepts source-only evidence and rejects inconsistent or nonlogical Ouro source entries", async (t) => {
  const data = await fixture(t, false);
  data.receipt.sourceUnits = { "main.ouro": digest("source") };
  await updateCompilerReceipt(data);
  const result = run("sbom", data.packaged, data.compiler);
  assert.equal(result.status, 0, result.stderr);
  const [formula] = JSON.parse(result.stdout).formulation;
  assert.deepEqual(formula.components.map(({ name }) => name), ["Checked Ouro sources"]);
  assert.equal(formula.components[0].components[0].properties, undefined);

  data.receipt.source = { path: "main.ouro", sha256: digest("different") };
  await updateCompilerReceipt(data);
  rejected(data, /Ouro entry source hash differs from sourceUnits/);
  data.receipt.source = { path: "other.ouro", sha256: digest("source") };
  await updateCompilerReceipt(data);
  rejected(data, /Ouro entry source hash differs from sourceUnits/);

  delete data.receipt.source;
  data.receipt.sourceUnits = { "../outside.ouro": digest("outside") };
  await updateCompilerReceipt(data);
  rejected(data, /invalid recorded Ouro source/);
});

test("accepts aliased ancestors of caller-selected inputs", async (t) => {
  const data = await fixture(t);
  const alias = join(data.root, "alias");
  const mocks = [];
  if (process.platform === "win32") {
    const throughAlias = (path) => path === alias || path.startsWith(`${alias}${sep}`)
      ? data.root + path.slice(alias.length) : path;
    const readCanonical = fs.realpath;
    const statEntry = fs.lstat;
    mocks.push(t.mock.method(fs, "realpath", (path, ...args) => readCanonical(throughAlias(path), ...args)));
    mocks.push(t.mock.method(fs, "lstat", (path, ...args) => statEntry(throughAlias(path), ...args)));
    syncBuiltinESMExports();
  } else {
    await symlink(data.root, alias, "dir");
  }
  try {
    const bom = await extensionSbom(join(alias, "packaged"), join(alias, "library", "manifest.json"));
    assert.deepEqual(bom, await extensionSbom(data.packaged, data.compiler));
  } finally {
    for (const mock of mocks) mock.mock.restore();
    syncBuiltinESMExports();
  }
});

test("rejects changed payload, manifest, compiler receipt, and inconsistent library hashes", async (t) => {
  const data = await fixture(t);
  const manifest = join(data.packaged, "manifest.json");
  const manifestBytes = await readFile(manifest);
  await writeFile(manifest, "changed");
  rejected(data, /manifest\.json: hash differs from build\.json/);
  await writeFile(manifest, manifestBytes);
  const receiptBytes = await readFile(data.compiler);
  await writeFile(data.compiler, Buffer.concat([receiptBytes, Buffer.from("\n")]));
  rejected(data, /compiler receipt hash differs/);
  await writeFile(data.compiler, receiptBytes);
  const wasm = join(data.packaged, "module.wasm");
  await writeFile(wasm, "changed");
  rejected(data, /module\.wasm: hash differs from build\.json/);
  const build = await json(data.build);
  build.sha256["module.wasm"] = digest("changed");
  await put(data.build, build);
  rejected(data, /module\.wasm: hash differs from the compiler receipt/);
});

test("rejects extra files, hard links, and traversal in a receipt", async (t) => {
  const data = await fixture(t);
  const extra = join(data.packaged, "extra.txt");
  await writeFile(extra, "not shipped");
  rejected(data, /inventory differs/);
  await rm(extra);
  await link(join(data.packaged, "popup.html"), extra);
  rejected(data, /without links/);
  await rm(extra);
  const build = await json(data.build);
  build.sha256["../outside.txt"] = build.sha256["styles/theme.css"];
  delete build.sha256["styles/theme.css"];
  await put(data.build, build);
  rejected(data, /expected a portable asset path/);
});
