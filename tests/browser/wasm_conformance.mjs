import { checkRetainedClosure } from "./checked_wasm_closure.mjs";
import { checkPackedBytes } from "./checked_wasm_packed_bytes.mjs";
import { checkExtensionHost } from "./extension_host_conformance.mjs";

export async function checkWasmConformance(readBytes) {
  await checkRetainedClosure(await readBytes("retained-closure.wasm"));
  await checkPackedBytes(
    await readBytes("packed-bytes.wasm"),
    await readBytes("packed-diagnostic.wasm"),
    new TextDecoder().decode(await readBytes("memory-export.txt")),
  );
}

if (typeof document !== "undefined") {
  const status = document.getElementById("status");
  try {
    const readBytes = async (name) => {
      const response = await fetch(new URL(`../../${name}`, import.meta.url), { redirect: "error" });
      if (!response.ok) throw new Error(`${name}: HTTP status ${response.status}`);
      return new Uint8Array(await response.arrayBuffer());
    };
    await checkWasmConformance(readBytes);
    await checkExtensionHost(readBytes);
    status.textContent = "PASS";
  } catch (error) {
    status.textContent = `FAIL ${error.stack ?? error}`;
  }
}
