import { loadPackagedCall, matchPackagedResult } from "./probe.mjs";
import { protocolVersion, requestExtensionCall } from "./protocol.mjs";

const runtime = globalThis.browser?.runtime ?? globalThis.chrome.runtime;
const status = document.getElementById("status");
const errorCodes = new Set([
  "busy", "asset", "probe", "module", "imports", "exports", "signature", "startup",
  "execution", "trap", "argument", "result", "assertion", "internal", "closed", "memory",
  "input-limit", "invalid-output", "output-limit",
]);

async function request(version, id) {
  const reply = await runtime.sendMessage({ version, id, operation: "run-probe" });
  if (reply?.version !== protocolVersion || reply.id !== id) {
    throw new Error("correlation");
  }
  return reply;
}

async function report() {
  const run = await request(protocolVersion, "run");
  if (run.result !== "pass") {
    status.textContent = `FAIL ${errorCodes.has(run.error) ? run.error : "reply"}`;
    return;
  }
  const call = await loadPackagedCall(runtime);
  const result = await requestExtensionCall(runtime, "call", call.name, call.arguments);
  if (!matchPackagedResult(call.expected, result)) {
    status.textContent = "FAIL result";
    return;
  }
  const invalid = await request(0, "negative");
  status.textContent = invalid.error === "protocol" ? "PASS" : "FAIL protocol";
}

void report().catch(() => { status.textContent = "FAIL messaging"; });
