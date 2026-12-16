// biome-ignore lint/correctness/noNodejsModules: This test uses Node assertions.
import assert from "node:assert/strict";
// biome-ignore lint/correctness/noNodejsModules: This test reads extension files.
import { lstat, readFile } from "node:fs/promises";
// biome-ignore lint/correctness/noNodejsModules: This test uses the built-in Node test runner.
import { test } from "node:test";
import { compilerKeywords } from "../../../tests/compiler-keywords.mjs";

const extensionRoot = new URL("../", import.meta.url);
const manifest = JSON.parse(await readFile(new URL("package.json", extensionRoot), "utf8"));

async function ouroGrammar() {
	const entry = manifest.contributes.grammars.find((grammar) => grammar.scopeName === "source.ouro");
	if (!entry) {
		throw new Error("The extension manifest must register the source.ouro grammar.");
	}
	return JSON.parse(await readFile(new URL(entry.path, extensionRoot), "utf8"));
}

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
	const { repository } = await ouroGrammar();
	const symbols = ["+", "-", "*", "/", "%", "<", ">", "<=", ">=", "==", "..", "..=", "<-", "->", "=>", "|>", "&&", "||", "??", "|"];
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

test("the grammar covers the compiler keyword table and contextual forms", async () => {
	const { repository, patterns } = await ouroGrammar();
	const rules = repository.keyword.patterns.map(({ match }) => new RegExp(match, "uy"));
	function wordAt(source, index = 0) {
		for (const rule of rules) {
			rule.lastIndex = index;
			const match = rule.exec(source);
			if (match) {
				return match[0];
			}
		}
		return null;
	}
	const qualifier = "Module.";
	for (const word of compilerKeywords) {
		assert.equal(wordAt(word), word);
		assert.equal(wordAt(`${word}'`), null, word);
		assert.equal(wordAt(qualifier + word, qualifier.length), null, word);
	}
	for (const [source, expected] of [
		["open Alias in value", "open"],
		["static def table", "static"], ["static deficit", null], ["static : Nat", null],
		["for row in rows", "for"], ["for row instead", null], ["let? (Left, Right)", "let?"],
		["let??", "let"], ["match! action", "match!"], ["let! result", "let!"],
	]) {
		assert.equal(wordAt(source), expected, source);
	}
	assert.deepEqual(new RegExp(repository.declaration.match, "u").exec("private static def table").slice(1),
		["private", "static", "def", "table"]);
	const imported = new RegExp(repository.import.match, "u").exec('import r#"pkg "part".ouro"# as Names exposing (first)');
	assert.deepEqual(imported.slice(1), ["import", 'r#"pkg "part".ouro"#', "as", "Names", "exposing"]);
	const priority = patterns.map(({ include }) => include);
	assert.ok(priority.indexOf("#operator") >= 0 && priority.indexOf("#operator") < priority.indexOf("#hole"));
	assert.equal(new RegExp(repository.hole.match, "u").exec("?if")[0], "?if");
});

test("string and character escapes follow the compiler's Unicode scalar boundaries", async () => {
	const { repository } = await ouroGrammar();
	const compile = (rules) => rules.flatMap(({ include, match, name }) => {
		if (include) {
			return compile(repository[include.slice(1)].patterns);
		}
		return [{ pattern: new RegExp(match, "uy"), name }];
	});
	const scopes = (rules, source) => {
		const result = [];
		for (let pos = 0; pos < source.length;) {
			const match = rules.find(({ pattern }) => {
				pattern.lastIndex = pos;
				return pattern.test(source);
			});
			if (match?.name) {
				result.push([source.slice(pos, match.pattern.lastIndex), match.name]);
			}
			pos = match?.pattern.lastIndex ?? pos + 1;
		}
		return result;
	};
	const string = compile(repository.string.patterns);
	const char = compile(repository.character.captures["1"].patterns);
	const spelling = new RegExp(repository.character.match, "u");
	for (const value of ["0", "000000", "d7ff", "00E000", "1F600", "10fFff", "0fffff"]) {
		const input = `\\u{${value}}`;
		assert.equal(spelling.exec(`'${input}'`)?.[1], input);
		assert.deepEqual(scopes(string, input), [[input, "constant.character.escape.ouro"]]);
		assert.deepEqual(scopes(char, input), scopes(string, input));
	}
	for (const input of ["\\u{}", "\\u{0000000}", "\\u{D800}", "\\u{00dfff}", "\\u{110000}", "\\u{x}", "\\u{1"]) {
		assert.deepEqual(scopes(string, input), [[input, "invalid.illegal.unicode-escape.ouro"]]);
		assert.deepEqual(scopes(char, input), scopes(string, input));
	}
	assert.deepEqual(scopes(string, "\\\\u{d800}\\q"), [["\\\\", "constant.character.escape.ouro"]]);
	assert.deepEqual(scopes(compile(repository["byte-string"].patterns), "\\u{41}"), [["\\u", "invalid.illegal.unknown-escape.ouro"]]);
});

test("the grammar scopes source directives and macro calls at token boundaries", async () => {
	const { repository } = await ouroGrammar();
	const rules = repository["source-directives"].patterns;
	const [schema, definition, computation, call] = rules.map((rule) => new RegExp(rule.match, "u"));
	for (const keyword of ["#reflect", "#derive"]) {
		assert.deepEqual(schema.exec(`${keyword} Signal as signal_info;`).slice(1), [keyword, "Signal", "as", "signal_info"]);
	}
	assert.deepEqual(definition.exec("#macro twice(x) := x + x;").slice(1), ["#macro", "twice"]);
	assert.equal(computation.exec("#assert eq_nat n 6;")[0], "#assert");
	const macroCall = "#helper' (x)";
	assert.equal(computation.exec(`#eval(${macroCall})`)[0], "#eval");
	assert.equal(call.exec(macroCall)[0], "#helper'");
	assert.equal(call.exec("#twice -- argument on the next line")[0], "#twice");
	assert.equal(call.exec("#twice")[0], "#twice");
	assert.equal(rules[0].captures["1"].name, "keyword.control.directive.ouro");
	assert.equal(rules[1].captures["2"].name, "entity.name.function.ouro");
	assert.equal(rules[2].name, "keyword.control.directive.ouro");
	assert.equal(rules[3].name, "support.function.macro.ouro");
	for (const text of ["reflect T as p", "assert eval macro twice(x)", "#twice;", "p#eval(1)", "x'#twice(3)", "##twice(x)", "#assertion;"]) {
		assert.ok(rules.every((rule) => !new RegExp(rule.match, "u").test(text)), text);
	}
});

test("comments and quoted literals keep directive text inside their scopes", async () => {
	const { patterns, repository } = await ouroGrammar();
	const includes = patterns.map((rule) => rule.include);
	const directive = includes.indexOf("#source-directives");
	for (const key of ["comment", "raw-string", "multiline-string", "byte-string", "string", "character"]) {
		const position = includes.indexOf(`#${key}`);
		assert.ok(position >= 0 && position < directive, key);
		for (const rule of repository[key].patterns ?? []) {
			if (rule.match) {
				assert.ok(!new RegExp(rule.match, "u").test("#macro #assert #eval(x) #f(x)"));
			}
		}
	}
	const raw = repository["raw-string"];
	const path = '"a\\"#f()"';
	assert.equal(new RegExp(repository.import.match, "u").exec(`import ${path}`)[2], path);
	assert.equal(raw.name, repository.string.name);
	assert.equal(new RegExp(raw.begin, "u").exec('r#"a "#')[0], 'r#"');
	const body = 'a " #twice(x) -- #assert False; "#; #eval(2)';
	assert.equal(new RegExp(raw.end, "u").exec(body).index, body.indexOf('"#'));
	const multiline = repository["multiline-string"];
	assert.equal(multiline.name, repository.string.name);
	assert.ok(new RegExp(multiline.begin, "u").test('def s := """'));
	const close = new RegExp(multiline.end, "u");
	assert.ok(!close.test('  inner """ #eval(x)'));
	assert.ok(close.test('  """; #eval(x)'));
});
