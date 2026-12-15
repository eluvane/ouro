// biome-ignore lint/correctness/noNodejsModules: This test uses Node assertions.
import assert from "node:assert/strict";
// biome-ignore lint/correctness/noNodejsModules: This test reads extension files.
import { lstat, readFile } from "node:fs/promises";
// biome-ignore lint/correctness/noNodejsModules: This test uses the built-in Node test runner.
import { test } from "node:test";

const extensionRoot = new URL("../", import.meta.url);
const manifest = JSON.parse(await readFile(new URL("package.json", extensionRoot), "utf8"));

async function requireManifestFile(field, path) {
	if (typeof path !== "string" || path.length === 0) {
		throw new Error(`package.json ${field} must name a file`);
	}
	const file = new URL(path, extensionRoot);
	if (!file.href.startsWith(extensionRoot.href)) {
		throw new Error(`package.json ${field}: ${path} resolves outside the extension directory`);
	}
	if (!(await lstat(file)).isFile()) {
		throw new Error(`package.json ${field}: ${path} is not a regular file`);
	}
}

test("the extension entry point is a file", async () => {
	await requireManifestFile("main", manifest.main);
});

test("the TextMate grammar paths are files", async () => {
	const grammars = manifest.contributes?.grammars;
	assert.ok(
		Array.isArray(grammars) && grammars.length > 0,
		"package.json contributes.grammars must list a grammar",
	);
	await Promise.all(
		grammars.map((grammar, index) =>
			requireManifestFile(`contributes.grammars[${index}].path`, grammar?.path),
		),
	);
});

test("the grammar matches fold headers, comparison operators and signed literals", async () => {
	const entry = manifest.contributes.grammars.find((grammar) => grammar.scopeName === "source.ouro");
	assert.ok(entry);
	const { repository } = JSON.parse(await readFile(new URL(entry.path, extensionRoot), "utf8"));
	const symbols = ["+", "-", "*", "/", "%", "<", ">", "<=", ">=", "==", "..", "..=", "<-", "->", "=>", "|>", "&&", "||", "|"];
	assert.deepEqual(symbols.join(" ").match(new RegExp(repository.operator.match, "gu")), symbols);
	const control = repository.keyword.patterns
		.filter((rule) => rule.name === "keyword.control.ouro")
		.map((rule) => new RegExp(rule.match, "u"));
	const isControl = (source) => control.some((pattern) => pattern.test(source));
	assert.equal(isControl("for index' in 0..n"), true);
	assert.equal(isControl("for value in table with total := 0 do total + value end"), true);
	assert.deepEqual("| A _ | B _ => a&&b||c|>f".match(new RegExp(repository.operator.match, "gu")), [
		"|", "|", "=>", "&&", "||", "|>",
	]);
	assert.equal(isControl("for index instead"), false);
	assert.equal(isControl("Map.for index in list"), false);
	assert.equal(isControl("?for index in list"), false);
	assert.deepEqual("x-25; f -25; x*-0.25; 0..=2; -0xFF; x-0b10_01".match(new RegExp(repository.number.match, "gu")), [
		"25", "-25", "-0.25", "0", "2", "-0xFF", "0b10_01",
	]);
});
