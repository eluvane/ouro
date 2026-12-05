import { copyWireArguments, copyWireValue, dataField, isWireExportName, probeErrorCode } from "./probe.mjs";

export const protocolVersion = 1;
const REQUEST_ID = /^[a-z0-9]{1,32}$/;
const REPLY_ERRORS = new Set([
  "protocol", "busy", "asset", "probe", "module", "imports", "exports", "signature", "startup",
  "execution", "trap", "argument", "result", "assertion", "internal", "closed", "memory",
  "input-limit", "invalid-output", "output-limit",
]);

export class ExtensionCallError extends Error {
  constructor(code) {
    super(`extension call: ${code}`);
    this.name = "ExtensionCallError";
    this.code = code;
  }
}

function validRequestId(value) {
  return typeof value === "string" && REQUEST_ID.test(value);
}

function isRecord(value) {
  if (value === null || typeof value !== "object") return false;
  const prototype = Object.getPrototypeOf(value);
  return prototype === Object.prototype || prototype === null;
}

function fixedError(code) {
  return REPLY_ERRORS.has(code) ? code : "internal";
}

function prepareCommand(message, runProbe, invoke) {
  const operation = dataField(message, "operation");
  const fields = Reflect.ownKeys(message).length;
  if (operation === "run-probe" && runProbe && fields === 3) {
    return async () => {
      const error = await runProbe();
      return error === null ? { result: "pass" } : { error: fixedError(error) };
    };
  }
  if (operation === "call" && invoke && fields === 5) {
    const name = dataField(message, "export");
    if (!isWireExportName(name)) throw new TypeError("invalid export name");
    const args = copyWireArguments(dataField(message, "arguments"));
    return async () => {
      const result = await invoke(name, args);
      try {
        return { result: copyWireValue(result) };
      } catch {
        return { error: "result" };
      }
    };
  }
  throw new TypeError("unknown operation or fields");
}

function sendReply(sendResponse, id, outcome) {
  try {
    sendResponse({ version: protocolVersion, id, ...outcome });
  } catch {
    // The extension page can close before the background can reply.
  }
}

function failureOutcome(error) {
  try {
    return { error: fixedError(probeErrorCode(error)) };
  } catch {
    return { error: "internal" };
  }
}

export function installExtensionListener(runtime, { page, runProbe, invoke } = {}) {
  if (typeof page !== "string" || page.length === 0 ||
      (runProbe !== undefined && typeof runProbe !== "function") ||
      (invoke !== undefined && typeof invoke !== "function") || (!runProbe && !invoke)) {
    throw new TypeError("expected an extension page and at least one operation");
  }
  const extensionId = runtime.id;
  const baseUrl = runtime.getURL("");
  const pageUrl = runtime.getURL(page);
  if (typeof extensionId !== "string" || extensionId.length === 0 ||
      !pageUrl.startsWith(baseUrl) || pageUrl === baseUrl) {
    throw new TypeError("expected a page in the current extension");
  }

  let running = false;
  runtime.onMessage.addListener((message, sender, sendResponse) => {
    if (sender?.id !== extensionId || sender.url !== pageUrl ||
        (sender.tab !== undefined && sender.frameId !== 0)) {
      return false;
    }

    let id = null;
    let command;
    try {
      if (isRecord(message)) {
        const candidate = dataField(message, "id");
        if (validRequestId(candidate)) id = candidate;
        if (id !== null && dataField(message, "version") === protocolVersion) {
          command = prepareCommand(message, runProbe, invoke);
        }
      }
    } catch {
      // A malformed request has no validated command to execute.
    }
    if (!command) {
      sendReply(sendResponse, id, { error: "protocol" });
      return false;
    }
    if (running) {
      sendReply(sendResponse, id, { error: "busy" });
      return false;
    }

    running = true;
    const respond = async () => {
      let outcome;
      try {
        outcome = await command();
      } catch (failure) {
        outcome = failureOutcome(failure);
      } finally {
        running = false;
      }
      sendReply(sendResponse, id, outcome);
    };
    void respond();
    return true;
  });
}

export function installProbeListener(runtime, runProbe) {
  installExtensionListener(runtime, { page: "webextension/probe.html", runProbe });
}

export async function requestExtensionCall(runtime, id, name, wireArgs) {
  if (!validRequestId(id) || !isWireExportName(name)) throw new ExtensionCallError("protocol");
  let args;
  try {
    args = copyWireArguments(wireArgs);
  } catch {
    throw new ExtensionCallError("protocol");
  }

  let response;
  try {
    response = await runtime.sendMessage({
      version: protocolVersion, id, operation: "call", export: name, arguments: args,
    });
  } catch {
    throw new ExtensionCallError("messaging");
  }

  let errorCode = "reply";
  try {
    if (isRecord(response) && Reflect.ownKeys(response).length === 3) {
      if (dataField(response, "version") !== protocolVersion || dataField(response, "id") !== id) {
        errorCode = "correlation";
      } else if (Object.hasOwn(response, "result")) {
        return copyWireValue(dataField(response, "result"));
      } else {
        const code = dataField(response, "error");
        if (REPLY_ERRORS.has(code)) errorCode = code;
      }
    }
  } catch {
    errorCode = "reply";
  }
  throw new ExtensionCallError(errorCode);
}
