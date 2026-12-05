import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { createHash, webcrypto } from "node:crypto";
import fs, { mkdir, mkdtemp, readFile, readdir, realpath, rm, symlink, writeFile } from "node:fs/promises";
import { syncBuiltinESMExports } from "node:module";
import { tmpdir } from "node:os";
import { dirname, join, sep } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import test from "node:test";

import { appPackagePaths, readAppFiles } from "../../scripts/browser_extension_app.mjs";

const packager = fileURLToPath(new URL("../../scripts/browser_extension.mjs", import.meta.url));
const scalarTarget = "wasm32-browser-u64-v1";
const bytesTarget = "wasm32-browser-bytes-v1";
const scalarWasm = "0061736d0100000001060160017e017e0302010007060102696400000a0601040020000b";
const bytesWasm = "0061736d01000000010a026000017f60017f017f03050400000001050401010440075d050c696e7075" +
  "745f6f666673657400000d6f75747075745f6f666673657400010c6275666665725f6c696d697400020c696e766f6b65" +
  "5f627974657300031c6f75726f5f62726f777365725f696e7465726e616c5f6d656d6f727902000a2904060041808004" +
  "0b0600418080050b0600418080010b1200418080054180800428020036020020000b";

function digest(data) {
  return createHash("sha256").update(data).digest("hex");
}

async function fixture(t, profile = scalarTarget) {
  const parent = await realpath(tmpdir());
  const root = await mkdtemp(join(parent, "ouro-extension-app-"));
  assert.equal(dirname(root), parent);
  t.after(() => rm(root, { recursive: true }));
  const library = join(root, "library");
  const app = join(root, "app");
  const output = join(root, "extension");
  await mkdir(library);
  await mkdir(join(app, "styles"), { recursive: true });
  const config = { name: "Author application", version: "1.0.0", assets: ["styles/popup.css"] };
  const files = new Map([
    ["popup.html", "<link rel='stylesheet' href='styles/popup.css'><script type='module' src='popup.mjs'></script>"],
    ["popup.mjs", "export const page = 'popup';"],
    ["background.mjs", "export const page = 'background';"],
    ["styles/popup.css", "body { color: green; }"],
  ]);
  for (const [name, content] of files) await writeFile(join(app, name), content);
  await writeFile(join(app, "private.txt"), "not declared");
  const configPath = join(app, "app.json");
  await writeFile(configPath, JSON.stringify(config));
  const isBytes = profile === bytesTarget;
  const type = isBytes ? "bytes" : "u64";
  const schema = {
    abiVersion: 1, imports: [], exports: [{ name: "id", parameters: [type], result: type }],
    ...(isBytes ? { maxBytes: 16384 } : {}),
  };
  const wasm = Buffer.from(isBytes ? bytesWasm : scalarWasm, "hex");
  const loader = await readFile(new URL(`../../runtime/browser/${isBytes ? "bytes" : "abi"}.mjs`, import.meta.url));
  const abi = Buffer.from(JSON.stringify(schema));
  const artifacts = new Map([["module.wasm", wasm], ["abi.json", abi], ["abi.mjs", loader]]);
  for (const [name, data] of artifacts) await writeFile(join(library, name), data);
  const receipt = {
    kind: "ouro.browser-library.v1",
    target: { profile, abi_version: 1, ...(isBytes ? { max_buffer_bytes: schema.maxBytes } : {}) },
    artifacts: Object.fromEntries([...artifacts].map(([name, bytes]) => [name, { sha256: digest(bytes) }])),
  };
  const receiptPath = join(library, "manifest.json");
  await writeFile(receiptPath, JSON.stringify(receipt));
  return { root, app, library, output, config, configPath, files, receipt, receiptPath, artifacts };
}

function build(data, profile = "chrome", output = data.output) {
  return spawnSync(process.execPath, [packager, "app", profile, data.library, data.app, output], {
    encoding: "utf8", timeout: 10000,
  });
}

test("packages and invokes a local scalar or byte app without probe data", async (t) => {
  for (const [engine, profile, argument] of [
    ["chrome", scalarTarget, "18446744073709551615"],
    ["firefox", bytesTarget, [0, 127, 128, 255]],
  ]) {
    await t.test(engine, async (caseTest) => {
      const data = await fixture(caseTest, profile);
      const result = build(data, engine);
      assert.equal(result.status, 0, result.stderr || String(result.error));
      const manifest = JSON.parse(await readFile(join(data.output, "manifest.json"), "utf8"));
      assert.deepEqual(manifest, {
        manifest_version: 3,
        name: data.config.name,
        version: data.config.version,
        background: engine === "chrome" ? { service_worker: "background.mjs", type: "module" }
          : { scripts: ["background.mjs"], type: "module" },
        action: { default_popup: "popup.html" },
        content_security_policy: {
          extension_pages: "default-src 'none'; script-src 'self' 'wasm-unsafe-eval'; connect-src 'self'; " +
            "object-src 'none'; style-src 'self'; img-src 'self'",
        },
      });
      const receipt = JSON.parse(await readFile(join(data.output, "build.json"), "utf8"));
      assert.equal(receipt.kind, "ouro.browser-extension-app.v1");
      assert.equal(receipt.profile, engine);
      assert.equal(receipt.libraryProfile, profile);
      assert.equal(receipt.compilerReceiptSha256, digest(await readFile(data.receiptPath)));
      const expected = [...data.files.keys(), ...data.artifacts.keys(), "webextension/probe.mjs",
        "webextension/protocol.mjs", "manifest.json"].sort();
      assert.deepEqual(Object.keys(receipt.sha256).sort(), expected);
      for (const name of expected) {
        const copied = await readFile(join(data.output, name));
        assert.equal(receipt.sha256[name], digest(copied));
        if (data.files.has(name)) assert.equal(copied.toString("utf8"), data.files.get(name));
        if (data.artifacts.has(name)) assert.deepEqual(copied, data.artifacts.get(name));
      }
      const outputFiles = await readdir(data.output, { recursive: true });
      assert.deepEqual(outputFiles.map((name) => name.split(sep).join("/")).sort(),
        [...expected, "build.json", "styles", "webextension"].sort());
      const runtime = {
        getURL(name) {
          assert.ok(name === "module.wasm" || name === "abi.json", name);
          return `data:application/octet-stream;base64,${data.artifacts.get(name).toString("base64")}`;
        },
      };
      const { bindPackagedExport } = await import(pathToFileURL(join(data.output, "webextension/probe.mjs")));
      const invoke = bindPackagedExport(runtime, "id");
      assert.deepEqual(await invoke("id", [argument]), argument);
      await assert.rejects(invoke("other", [argument]), /not authorized/);
    });
  }
});

test("packages the DOM adapter without the task scheduler", async (t) => {
  const data = await fixture(t);
  await writeFile(data.configPath, JSON.stringify({ ...data.config, adapters: ["dom"] }));
  const result = build(data);
  assert.equal(result.status, 0, result.stderr);
  const folder = join(data.output, "webextension");
  assert.deepEqual((await readdir(folder)).sort(), ["dom.mjs", "probe.mjs", "protocol.mjs"]);
  const { bindTextForm } = await import(pathToFileURL(join(folder, "dom.mjs")));
  assert.equal(typeof bindTextForm, "function");
  const receipt = JSON.parse(await readFile(join(data.output, "build.json")));
  assert.equal(receipt.sha256["webextension/dom.mjs"], digest(await readFile(join(folder, "dom.mjs"))));
});

test("packages only selected adapters and runs public SHA-256 through the packaged scheduler", async (t) => {
  const data = await fixture(t);
  const original = build(data);
  assert.equal(original.status, 0, original.stderr);
  const empty = join(data.root, "empty");
  await writeFile(data.configPath, JSON.stringify({ ...data.config, adapters: [] }));
  const withEmpty = build(data, "chrome", empty);
  assert.equal(withEmpty.status, 0, withEmpty.stderr);
  assert.deepEqual((await readdir(empty, { recursive: true })).sort(),
    (await readdir(data.output, { recursive: true })).sort());
  assert.deepEqual(await readFile(join(empty, "build.json")), await readFile(join(data.output, "build.json")));
  const originalManifest = JSON.parse(await readFile(join(data.output, "manifest.json"), "utf8"));

  for (const [profile, requested, expected] of [
    ["chrome", ["storage", "crypto-provider"], ["tasks", "crypto-provider", "storage"]],
    ["firefox", ["crypto-provider"], ["tasks", "crypto-provider"]],
  ]) {
    await writeFile(data.configPath, JSON.stringify({ ...data.config, adapters: requested }));
    const output = join(data.root, profile);
    const result = build(data, profile, output);
    assert.equal(result.status, 0, result.stderr);
    const runtime = join(output, "webextension");
    const modules = expected.map((name) => `${name}.mjs`);
    assert.deepEqual((await readdir(runtime)).sort(), ["probe.mjs", "protocol.mjs", ...modules].sort());
    const receipt = JSON.parse(await readFile(join(output, "build.json"), "utf8"));
    const recordedAdapters = Object.keys(receipt.sha256).filter((path) =>
      path.startsWith("webextension/") && !path.endsWith("/probe.mjs") && !path.endsWith("/protocol.mjs"));
    assert.deepEqual(recordedAdapters, modules.map((name) => `webextension/${name}`));
    for (const name of modules) {
      const bytes = await readFile(join(runtime, name));
      assert.deepEqual(bytes, await readFile(new URL(`../../runtime/browser/${name}`, import.meta.url)));
      assert.equal(receipt.sha256[`webextension/${name}`], digest(bytes));
    }
    const manifest = JSON.parse(await readFile(join(output, "manifest.json"), "utf8"));
    assert.deepEqual(Object.keys(manifest).sort(),
      ["action", "background", "content_security_policy", "manifest_version", "name", "version"]);
    assert.deepEqual(manifest.content_security_policy, originalManifest.content_security_policy);

    const { createTaskScheduler } = await import(pathToFileURL(join(runtime, "tasks.mjs")));
    const { createPublicCryptoProvider } = await import(pathToFileURL(join(runtime, "crypto-provider.mjs")));
    const scheduler = createTaskScheduler();
    const provider = createPublicCryptoProvider({ authority: scheduler.grant("Crypto"), crypto: webcrypto });
    const task = scheduler.start(provider.digestPublic("SHA-256", new TextEncoder().encode("abc")));
    try {
      const completion = await scheduler.join(task);
      assert.equal(completion.state, "completed");
      assert.equal(Buffer.from(completion.value).toString("hex"),
        "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
    } finally {
      scheduler.closeTask(task);
    }
    if (expected.includes("storage")) {
      const { createBrowserStorage } = await import(pathToFileURL(join(runtime, "storage.mjs")));
      assert.equal(typeof createBrowserStorage, "function");
    }
  }
});

test("rejects forged loader, incomplete receipt and mismatched Wasm ABI before publishing", async (t) => {
  const data = await fixture(t);
  const loader = Buffer.from("export const untrusted = true;");
  const loaderPath = join(data.library, "abi.mjs");
  async function reject(message) {
    const result = build(data);
    assert.equal(result.status, 1, result.stderr || String(result.error));
    assert.match(result.stderr, message);
    assert.ok(!(await readdir(data.root)).includes("extension"));
  }
  await writeFile(loaderPath, loader);
  await reject(/abi\.mjs hash differs/);
  data.receipt.artifacts["abi.mjs"].sha256 = digest(loader);
  await writeFile(data.receiptPath, JSON.stringify(data.receipt));
  await reject(/loader differs from the selected Ouro adapter/);
  await writeFile(loaderPath, data.artifacts.get("abi.mjs"));
  delete data.receipt.artifacts["abi.mjs"];
  await writeFile(data.receiptPath, JSON.stringify(data.receipt));
  await reject(/abi\.mjs hash differs/);
  data.receipt.artifacts["abi.mjs"] = { sha256: digest(data.artifacts.get("abi.mjs")) };
  const mistakenAbi = JSON.parse(data.artifacts.get("abi.json"));
  mistakenAbi.exports[0].name = "unavailable";
  const serialized = JSON.stringify(mistakenAbi);
  data.receipt.artifacts["abi.json"] = { sha256: digest(serialized) };
  await writeFile(join(data.library, "abi.json"), serialized);
  await writeFile(data.receiptPath, JSON.stringify(data.receipt));
  await reject(/WASM exports differ/);
});

test("checks portable app metadata, explicit asset limits, and link boundaries", async (t) => {
  const data = await fixture(t);
  for (const [settings, message] of [
    [{ assets: ["../private.txt"] }, /portable asset path/],
    [{ assets: ["webextension/wire.mjs"] }, /reserved asset path/],
    [{ assets: ["MODULE.WASM"] }, /reserved asset path/],
    [{ assets: ["styles/popup.css", "Styles/other.css"] }, /conflicting asset path/],
    [{ assets: ["styles", "styles/popup.css"] }, /conflicting asset path/],
    [{ assets: Array.from({ length: 33 }, (_, i) => `item${i}`) }, /at most 32 relative paths/],
    [{ permissions: [] }, /expected app metadata/],
    [{ adapters: "tasks" }, /adapters must be a list/],
    [{ adapters: ["network"] }, /adapters must be a list/],
    [{ adapters: ["tasks", "tasks"] }, /duplicate app adapter/],
    [{ version: "0.0.0" }, /nonzero component/],
    [{ version: "65536.1" }, /0 to 65535/],
  ]) {
    await writeFile(data.configPath, JSON.stringify({ ...data.config, ...settings }));
    await assert.rejects(readAppFiles(data.app), message);
  }
  for (const config of [
    '{"name":"first","version":"1","name":"second"}',
    '{"name":"first","version":"1","na\\u006de":"second"}',
    '{"name":"app","version":"1","assets":[],"assets":[]}',
  ]) {
    await writeFile(data.configPath, config);
    await assert.rejects(readAppFiles(data.app), /duplicate app metadata field/);
  }
  const name = 'An app with "name": and "version": in its title';
  await writeFile(data.configPath, JSON.stringify({ name, version: "1" }));
  assert.equal((await readAppFiles(data.app)).name, name);
  await writeFile(data.configPath, JSON.stringify({ ...data.config, assets: [] }));
  const original = data.files.get("background.mjs");
  await writeFile(join(data.app, "background.mjs"), Buffer.alloc(256 * 1024 + 1));
  await assert.rejects(readAppFiles(data.app), /regular file of at most 262144 bytes/);
  await writeFile(join(data.app, "background.mjs"), original);
  const asset = join(data.app, "styles/popup.css");
  const normalRealpath = fs.realpath;
  const normalOpen = fs.open;
  const resolveAsset = t.mock.method(fs, "realpath", (path, ...args) =>
    path === asset ? Promise.resolve(join(data.root, "outside.txt")) : normalRealpath(path, ...args));
  const openAsset = t.mock.method(fs, "open", (path, ...args) => {
    assert.notEqual(path, asset, "a redirected asset must be rejected before opening it");
    return normalOpen(path, ...args);
  });
  await writeFile(data.configPath, JSON.stringify(data.config));
  syncBuiltinESMExports();
  try {
    await assert.rejects(readAppFiles(data.app), /links and redirected paths/);
  } finally {
    openAsset.mock.restore();
    resolveAsset.mock.restore();
    syncBuiltinESMExports();
  }
});

test("preserves existing output and refuses output inside an input", async (t) => {
  const data = await fixture(t);
  await mkdir(data.output);
  await writeFile(join(data.output, "owner.txt"), "unrelated");
  const exists = build(data);
  assert.equal(exists.status, 1, exists.stderr);
  assert.match(exists.stderr, /EEXIST/);
  assert.deepEqual(await readdir(data.output), ["owner.txt"]);
  for (const root of [data.app, data.library]) {
    const result = build(data, "chrome", join(root, "nested"));
    assert.equal(result.status, 1, result.stderr);
    assert.match(result.stderr, /output must be outside/);
    assert.ok(!(await readdir(root)).includes("nested"));
  }
});

test("accepts aliased ancestors of selected directories and checks canonical output containment", async (t) => {
  const data = await fixture(t);
  const alias = join(data.root, "alias");
  const mocks = [];
  if (process.platform === "win32") {
    const mapAlias = (path) => path === alias || path.startsWith(`${alias}${sep}`)
      ? data.root + path.slice(alias.length) : path;
    const normalRealpath = fs.realpath;
    const normalLstat = fs.lstat;
    mocks.push(t.mock.method(fs, "realpath", (path, ...args) => normalRealpath(mapAlias(path), ...args)));
    mocks.push(t.mock.method(fs, "lstat", (path, ...args) => path === alias
      ? Promise.resolve({ isDirectory: () => false }) : normalLstat(mapAlias(path), ...args)));
    syncBuiltinESMExports();
  } else {
    await symlink(data.root, alias, "dir");
  }
  try {
    const library = join(alias, "library");
    const app = join(alias, "app");
    assert.deepEqual(await appPackagePaths(library, app, join(alias, "extension")), {
      libraryRoot: data.library,
      appRoot: data.app,
      destination: data.output,
    });
    await assert.rejects(appPackagePaths(library, app, join(alias, "app", "nested")), /output must be outside/);
    await assert.rejects(appPackagePaths(library, alias, data.output), /expected a regular directory/);
  } finally {
    for (const mock of mocks) mock.mock.restore();
    syncBuiltinESMExports();
  }
});
