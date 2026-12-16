import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const source = readFileSync(new URL("../compiler/token.ouro", import.meta.url), "utf8");
const spellings = new Map(
	Array.from(source.matchAll(/^def (token_kw_chars_\w+) : List Nat := b"([a-z]+)";/gmu),
		([, name, word]) => [name, word]),
);

function keywordsIn(table) {
	const bodies = Array.from(source.matchAll(/^def (token_keyword_\w+) [^;]*? :=([^;]+);/gmu),
		([, name, body]) => table.includes(name) ? body : "").join("\n");
	return Array.from(bodies.matchAll(/\btoken_keyword_entry[\s(]+(token_kw_chars_\w+)/gu), ([, name]) => {
		assert.ok(spellings.has(name), name);
		return spellings.get(name);
	});
}

export const compilerKeywords = keywordsIn(["token_keyword_table_base", "token_keyword_table"]);
const contextual = keywordsIn(["token_keyword_spellings"]);
assert.ok(compilerKeywords.includes("def") && compilerKeywords.includes("else"));
assert.deepEqual(contextual.sort(), ["for", "open", "static"]);
assert.deepEqual([...compilerKeywords, ...contextual].sort(), [...spellings.values()].sort());
