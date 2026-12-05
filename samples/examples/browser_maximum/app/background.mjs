import { bindPackagedExport } from "./webextension/probe.mjs";
import { installExtensionListener } from "./webextension/protocol.mjs";

const runtime = globalThis.browser?.runtime ?? globalThis.chrome.runtime;
installExtensionListener(runtime, {
  page: "popup.html",
  invoke: bindPackagedExport(runtime, "maximum_u64"),
});
