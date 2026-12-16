import assert from 'node:assert/strict';
import { readFileSync, statSync } from 'node:fs';
import { test } from 'node:test';
import { compilerKeywords } from '../../tests/compiler-keywords.mjs';
import { code_tokens } from '../src/docs-enhancements.js';

const root = new URL('../../', import.meta.url);
const template = (name) => readFileSync(new URL(`site/src/components/${name}.jqhtml`, root), 'utf8');

test('documentation highlights the compiler keyword table', () => {
  const highlighted = [...code_tokens(compilerKeywords.join(' '), 'ouro')];
  assert.deepEqual(highlighted.filter(token => token.kind === 'keyword').map(token => token.text), compilerKeywords);
});

test('documentation distinguishes contextual keywords, identifiers and operators', () => {
  const source = [
    'private static def table := for i in rows with total := 0 do total end;',
    'let? (Left, Right) match! action let! item if x??y then x else y',
    "for static for i instead static deficit ack'if private' ?then Map.for x in rows",
    'import "core.ouro" as Core; def as := open Core in 0;',
    'r#"else "static def" ??"# -- if then else',
  ].join('\n');
  const tokens = [...code_tokens(source, 'ouro')];
  assert.deepEqual(tokens.filter(token => token.kind === 'keyword').map(token => token.text), [
    'private', 'static', 'def', 'for', 'in', 'with', 'do', 'end',
    'let?', 'match!', 'let!', 'if', 'then', 'else', 'in', 'import', 'as', 'def', 'open', 'in',
  ]);
  assert.equal(tokens.filter(token => token.text === '??' && token.kind === 'operator').length, 1);
  for (const { index, text } of tokens) {
    assert.equal(source.slice(index, index + text.length), text);
  }
});

test('comments can separate tokens in a fold or static definition', () => {
  const source = "static -- declaration\r\ndef result := for -- binder\n i' -- separator\n in rows";
  assert.deepEqual([...code_tokens(source, 'ouro')].filter(token => token.kind === 'keyword').map(token => token.text),
    ['static', 'def', 'for', 'in']);
});

test('static starts a definition only at the lexer declaration boundary', () => {
  const source = 'def static : Nat := 1;\ndef old : Nat :=\nstatic\ndef next : Nat := 2;';
  const highlighted = (code) => [...code_tokens(code, 'ouro')].some(token => token.text === 'static' && token.kind === 'keyword');
  assert.equal(highlighted(source), false);
  for (const prefix of ['', 'def first := 0;', 'private']) {
    assert.ok(highlighted(`${prefix} -- before\r\nstatic -- after\ndef next := 2;`), prefix);
  }
  assert.ok(highlighted('; -- ignored\ridentifier\nstatic def next := 2;'));
  for (const prefix of [':=', '; name', 'private (', '?private', 'Mod.private', '";"', 'if']) {
    assert.equal(highlighted(`${prefix} -- before\nstatic -- after\ndef next := 2;`), false, prefix);
  }
});

test('import selectors and named directives highlight contextual alias clauses', () => {
  const source = [
    'import r#"pkg "part".ouro"# as P exposing (first as left, next,);',
    '#derive Signal as display;',
    '#reflect Signal as shape;',
    'def as (exposing : Nat) : Nat := as exposing;',
  ].join('\n');
  const keywords = [...code_tokens(source, 'ouro')].filter(token => token.kind === 'keyword');
  assert.deepEqual(keywords.map(token => token.text),
    ['import', 'as', 'exposing', 'as', '#derive', 'as', '#reflect', 'as', 'def']);
});

test('signed machine literals, subtraction and quoted code keep their boundaries', () => {
  const source = ['-0xAC x-25 f -25 x*-0.25 0..=2 x-0b10_01', 'b"if" \'?\' r#"then "else" "#', '"""', '  if ??', '  """'].join('\n');
  const tokens = [...code_tokens(source, 'ouro')];
  assert.deepEqual(tokens.filter(token => token.kind === 'number').map(token => token.text),
    ['-0xAC', '25', '-25', '-0.25', '0', '2', '0b10_01']);
  assert.deepEqual(tokens.filter(token => token.kind === 'operator').map(token => token.text), ['-', '*', '..=', '-']);
  assert.equal(tokens.filter(token => token.kind === 'string').length, 4);
  assert.ok(tokens.every(token => token.kind !== 'keyword'));
});

test('Quick Start imports resolve from the tutorial directory', () => {
  const snippets = [...template('quick_start_guide').matchAll(/<pre class="docs-code"><code>([\s\S]*?)<\/code>/gu)];
  const imports = snippets.flatMap(([, source]) => [...source.matchAll(/^import "([^"]+)"/gmu)]);
  assert.ok(imports.length > 0);
  for (const [, path] of imports) {
    assert.ok(statSync(new URL(path, new URL('samples/tutorial/', root))).isFile(), path);
  }
});

test('the Quick Start IO program matches the checked hello sample', () => {
  const sample = readFileSync(new URL('samples/demo/01_hello.ouro', root), 'utf8').replaceAll('\r\n', '\n');
  const program = /^import [\s\S]+/mu.exec(sample)?.[0].trimEnd();
  assert.ok(program);
  assert.ok(template('quick_start_guide').replaceAll('\r\n', '\n').includes(`<code>${program}</code>`));
});

test('the feature reference links to the repository checker, trust and native build contracts', () => {
  const source = template('feature_reference');
  for (const path of ['docs/kernel_design.md', 'docs/tcb.md', 'docs/tooling.md#native-program-compile']) {
    assert.ok(source.includes(`href="https://github.com/eluvane/ouro/blob/main/${path}"`), path);
    assert.ok(statSync(new URL(path.split('#')[0], root)).isFile(), path);
  }
});
