const HTML_NAMESPACE = "http://www.w3.org/1999/xhtml";
const boundForms = new WeakSet();

function isHtmlElement(node, name) {
  return node?.nodeType === 1 && node.localName === name && node.namespaceURI === HTML_NAMESPACE;
}

function belongsToForm(node, name, form) {
  return isHtmlElement(node, name) && node.ownerDocument === form.ownerDocument && node.form === form;
}

export function bindTextForm({ form, output, button, inputs, onSubmit, errorText }) {
  if (!isHtmlElement(form, "form") || form.ownerDocument?.nodeType !== 9 ||
      !belongsToForm(output, "output", form) || !belongsToForm(button, "button", form) ||
      button.type !== "submit" || typeof onSubmit !== "function" || typeof errorText !== "string" ||
      !Array.isArray(inputs) || inputs.length === 0) {
    throw new TypeError("expected a form with a text output, submit button and named text inputs");
  }
  if (boundForms.has(form)) throw new TypeError("form already has a text binding");

  const fields = new Map();
  for (const input of inputs) {
    if (!belongsToForm(input, "input", form) || input.type !== "text" ||
        typeof input.name !== "string" || input.name === "" || fields.has(input.name)) {
      throw new TypeError("expected distinct named text inputs from the form");
    }
    fields.set(input.name, input);
  }

  let pending = false;
  let disposed = false;
  async function submit(event) {
    if (disposed || event.target !== form) return;
    event.preventDefault();
    if (pending || button.disabled) return;

    pending = true;
    button.disabled = true;
    let text;
    try {
      const values = Object.create(null);
      for (const [name, input] of fields) {
        const value = input.value;
        if (typeof value !== "string") throw new TypeError("expected text input");
        values[name] = value;
      }
      const result = onSubmit(Object.freeze(values));
      const resolved = typeof result === "string" ? result : await Promise.prototype.then.call(result);
      text = typeof resolved === "string" ? resolved : errorText;
    } catch {
      text = errorText;
    }

    if (disposed) return;
    try {
      output.textContent = text;
    } finally {
      pending = false;
      button.disabled = false;
    }
  }

  form.addEventListener("submit", submit);
  boundForms.add(form);
  return () => {
    if (disposed) return;
    disposed = true;
    form.removeEventListener("submit", submit);
    boundForms.delete(form);
    if (pending) button.disabled = false;
  };
}
