import { invokePackagedExport, runPackagedProbe } from "./probe.mjs";
import { installExtensionListener } from "./protocol.mjs";

const runtime = globalThis.browser?.runtime ?? globalThis.chrome.runtime;
installExtensionListener(runtime, {
  page: "webextension/probe.html",
  runProbe: () => runPackagedProbe(runtime),
  invoke: (name, args) => invokePackagedExport(runtime, name, args),
});
