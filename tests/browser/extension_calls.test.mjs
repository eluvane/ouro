import assert from "node:assert/strict";
import test from "node:test";

import { BrowserAbiError } from "../../runtime/browser/abi.mjs";
import {
  ExtensionCallError,
  installExtensionListener,
  requestExtensionCall,
} from "../../runtime/browser/webextension/protocol.mjs";

const page = "extension/panel.html";
const maxOctets = 16 * 1024;
const exportName = "transform";
const maxU64 = "18446744073709551615";
const minI64 = "-9223372036854775808";

function channel() {
  let listener;
  const getURL = (path) => new URL(path, "chrome-extension://test/").href;
  const sender = { id: "test", url: getURL(page) };
  const runtime = {
    id: sender.id,
    getURL,
    onMessage: { addListener: (callback) => { listener = callback; } },
    sendMessage: (message) => new Promise((resolve) => listener(message, sender, resolve)),
  };
  return {
    runtime,
    sender,
    get listener() { return listener; },
  };
}

function call(id, args = [], name = exportName) {
  return { version: 1, id, operation: "call", export: name, arguments: args };
}

function errorReply(id, error) {
  return { version: 1, id, error };
}

function resultReply(id, result) {
  return { version: 1, id, result };
}

function callError(code) {
  return { name: ExtensionCallError.name, code, message: `extension call: ${code}` };
}

test("registers synchronously and round-trips encoded scalar, void and byte results", async () => {
  const link = channel();
  const seen = [];
  installExtensionListener(link.runtime, {
    page,
    invoke: (name, wireArgs) => {
      seen.push([name, wireArgs]);
      return wireArgs[0];
    },
  });
  assert.equal(typeof link.listener, "function");
  assert.deepEqual(seen, []);
  for (const [id, value] of [
    ["wide", maxU64], ["signed", minI64], ["unit", null], ["bytes", [0, 128, 255]], ["empty", []],
  ]) {
    const args = [value];
    const result = await requestExtensionCall(link.runtime, id, exportName, args);
    assert.deepEqual(seen.at(-1), [exportName, args]);
    assert.notEqual(seen.at(-1)[1], args);
    assert.deepEqual(result, value);
    if (Array.isArray(value)) {
      assert.notEqual(seen.at(-1)[1][0], value);
      assert.notEqual(result, seen.at(-1)[1][0]);
      assert.notEqual(result, value);
    }
  }
});

test("early sender checks deny other extensions, pages and framed tab senders", () => {
  const link = channel();
  let invoked = false;
  installExtensionListener(link.runtime, {
    page,
    invoke: () => { invoked = true; return null; },
  });
  const access = [];
  const inspect = (reply) => { access.push(reply); };
  for (const sender of [
    null, { ...link.sender, id: "other" }, { ...link.sender, url: link.runtime.getURL("different.html") },
    { ...link.sender, url: `${link.sender.url}#fragment` },
    { ...link.sender, tab: { id: 1 }, frameId: 1 },
    { ...link.sender, url: "https://example.test/panel.html" },
  ]) {
    const unreadable = new Proxy({}, { getPrototypeOf() { throw new Error("unexpected access"); } });
    assert.equal(link.listener(unreadable, sender, inspect), false);
  }
  assert.deepEqual(access, []);
  assert.equal(invoked, false);
  assert.equal(link.listener(call("top"), { ...link.sender, tab: { id: 1 }, frameId: 0 }, inspect), true);
  assert.equal(invoked, true);
});

test("rejects malformed envelopes and bounded wire violations before invoking", () => {
  const link = channel();
  let calls = 0;
  installExtensionListener(link.runtime, { page, invoke: () => { calls += 1; return null; } });
  let getterRan = false;
  const getter = Object.defineProperty(call("call"), "arguments", {
    enumerable: true,
    get() { getterRan = true; return []; },
  });
  const arrayGetter = Object.defineProperty([], "0", {
    enumerable: true,
    get() { getterRan = true; return 1; },
  });
  const badArguments = [
    null, {}, Array(1), Array(33).fill(0), [1.25], [NaN], [Infinity], [0x1_0000_0000],
    [0n], ["000"], ["9".repeat(21)], ["18446744073709551616"], ["-9223372036854775809"],
    [{ value: 0 }], [Uint8Array.of(1)],
    [[256]], [[-1]], [["1"]], [[[]]], [Array(1)], [arrayGetter],
    [Array(maxOctets + 1).fill(0)], [Array(maxOctets).fill(0), [0]],
  ];
  for (const malformed of [
    ...badArguments.map((args) => call("call", args)),
    { ...call("call"), version: 0 }, { ...call("call"), operation: "other" },
    { ...call("call"), sender: link.sender }, call("call", [], "bad-name"), getter,
    Object.defineProperty(call("call"), "hidden", { value: 0 }),
  ]) {
    const replies = [];
    assert.equal(link.listener(malformed, link.sender, (reply) => replies.push(reply)), false);
    assert.deepEqual(replies, [errorReply("call", "protocol")]);
  }
  assert.equal(link.listener(call(""), link.sender, (reply) => {
    assert.deepEqual(reply, errorReply(null, "protocol"));
  }), false);
  assert.equal(getterRan, false);
  assert.equal(calls, 0);
});

test("negative zero cannot produce different wire values under JSON and structured clone", async () => {
  const link = channel();
  installExtensionListener(link.runtime, { page, invoke: () => [-0] });
  for (const value of [-0, [-0]]) {
    assert.notDeepEqual(JSON.parse(JSON.stringify(value)), structuredClone(value));
    await assert.rejects(requestExtensionCall(link.runtime, "zero", exportName, [value]), callError("protocol"));
    assert.deepEqual(await link.runtime.sendMessage(call("zero", [value])), errorReply("zero", "protocol"));
  }
  assert.deepEqual(await link.runtime.sendMessage(call("zero")), errorReply("zero", "result"));
});

test("serializes probes and asynchronous calls and releases a closed reply channel", async () => {
  const link = channel();
  let completeCall;
  let completeProbe;
  let calls = 0;
  let probes = 0;
  installExtensionListener(link.runtime, {
    page,
    invoke: async () => {
      calls += 1;
      return await new Promise((resolve) => { completeCall = resolve; });
    },
    runProbe: async () => {
      probes += 1;
      return await new Promise((resolve) => { completeProbe = resolve; });
    },
  });
  const abandoned = new Promise((resolve) => {
    assert.equal(link.listener(call("abandoned"), link.sender, (reply) => {
      resolve(reply);
      throw new Error("closed response port");
    }), true);
  });
  await assert.rejects(requestExtensionCall(link.runtime, "duringcall", exportName, []), callError("busy"));
  assert.deepEqual(await link.runtime.sendMessage({ version: 1, id: "probe", operation: "run-probe" }),
    errorReply("probe", "busy"));
  assert.equal(calls, 1);
  assert.equal(probes, 0);
  completeCall([42]);
  assert.deepEqual(await abandoned, resultReply("abandoned", [42]));

  const probing = link.runtime.sendMessage({ version: 1, id: "probe", operation: "run-probe" });
  assert.equal(probes, 1);
  await assert.rejects(requestExtensionCall(link.runtime, "duringprobe", exportName, []), callError("busy"));
  completeProbe(null);
  assert.deepEqual(await probing, resultReply("probe", "pass"));

  const later = requestExtensionCall(link.runtime, "later", exportName, []);
  assert.equal(calls, 2);
  completeCall(false);
  assert.equal(await later, false);
});

test("serializes errors as fixed protocol codes and rejects absent operations", async () => {
  const link = channel();
  installExtensionListener(link.runtime, {
    page,
    invoke: (name, args) => {
      if (name !== exportName) throw new BrowserAbiError("argument", "non-public detail");
      if (args[0] === false) return Uint8Array.of(9);
      throw new Error("non-public detail");
    },
  });
  assert.deepEqual(await link.runtime.sendMessage(call("denied", [], "other_export")),
    errorReply("denied", "argument"));
  assert.deepEqual(await link.runtime.sendMessage(call("thrown")), errorReply("thrown", "internal"));
  assert.deepEqual(await link.runtime.sendMessage(call("raw", [false])), errorReply("raw", "result"));
  assert.deepEqual(await link.runtime.sendMessage({ version: 1, id: "probe", operation: "run-probe" }),
    errorReply("probe", "protocol"));
  assert.throws(() => installExtensionListener(channel().runtime, { page }), TypeError);
  assert.throws(() => installExtensionListener(channel().runtime, { page, invoke: 0 }), TypeError);
  assert.throws(() => installExtensionListener(channel().runtime, { page: "https://example.test/", invoke() {} }),
    TypeError);
});

test("client snapshots inputs and validates closed channels, correlation and exact reply shapes", async () => {
  let sent;
  const wire = [Array(maxOctets).fill(255)];
  const runtime = {
    sendMessage(message) {
      sent = message;
      return resultReply(message.id, message.arguments[0]);
    },
  };
  const result = requestExtensionCall(runtime, "call", exportName, wire);
  wire[0][0] = 0;
  assert.equal(sent.arguments[0][0], 255);
  assert.equal((await result)[0], 255);
  assert.equal((await result).length, maxOctets);
  assert.notEqual(await result, sent.arguments[0]);
  sent = undefined;
  await assert.rejects(requestExtensionCall(runtime, "bad id", exportName, []), callError("protocol"));
  await assert.rejects(requestExtensionCall(runtime, "call", "", []), callError("protocol"));
  await assert.rejects(requestExtensionCall(runtime, "call", exportName, [Array(1)]), callError("protocol"));
  assert.equal(sent, undefined);

  runtime.sendMessage = async () => { throw new Error("message port closed"); };
  await assert.rejects(requestExtensionCall(runtime, "call", exportName, []), callError("messaging"));
  runtime.sendMessage = () => { throw new Error("message port closed"); };
  await assert.rejects(requestExtensionCall(runtime, "call", exportName, []), callError("messaging"));

  let getterRan = false;
  const getter = Object.defineProperty(resultReply("call", null), "result", {
    enumerable: true,
    get() { getterRan = true; return null; },
  });
  const unreadable = new Proxy({}, { getPrototypeOf() { throw new ExtensionCallError("busy"); } });
  for (const [reply, code] of [
    [undefined, "reply"], [null, "reply"], [resultReply("wrong", null), "correlation"],
    [{ ...resultReply("call", null), version: 2 }, "correlation"],
    [{ ...resultReply("call", null), error: "busy" }, "reply"],
    [{ ...resultReply("call", null), extra: 0 }, "reply"],
    [resultReply("call", undefined), "reply"], [resultReply("call", [999]), "reply"],
    [resultReply("call", new Uint8Array()), "reply"], [getter, "reply"], [unreadable, "reply"],
    [errorReply("call", "arbitrary detail"), "reply"], [errorReply("call", "input-limit"), "input-limit"],
    [errorReply("call", "busy"), "busy"],
  ]) {
    runtime.sendMessage = () => reply;
    await assert.rejects(requestExtensionCall(runtime, "call", exportName, []), callError(code));
  }
  assert.equal(getterRan, false);
});
