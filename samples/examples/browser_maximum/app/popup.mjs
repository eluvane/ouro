import { bindTextForm } from "./webextension/dom.mjs";
import { requestExtensionCall } from "./webextension/protocol.mjs";

const runtime = globalThis.browser?.runtime ?? globalThis.chrome.runtime;
const form = document.querySelector("form");
bindTextForm({
  form,
  inputs: [form.elements.left, form.elements.right],
  button: form.querySelector("button"),
  output: form.querySelector("output"),
  errorText: "The calculation could not be completed.",
  async onSubmit({ left, right }) {
    try {
      const id = crypto.randomUUID().replaceAll("-", "");
      return await requestExtensionCall(runtime, id, "maximum_u64", [left, right]);
    } catch (error) {
      if (error.code === "protocol" || error.code === "argument") {
        return "Enter two decimal integers from 0 to 18446744073709551615 without leading zeros.";
      }
      throw error;
    }
  },
});
