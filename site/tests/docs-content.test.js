import assert from 'node:assert/strict';
import { readFileSync, statSync } from 'node:fs';
import { test } from 'node:test';

const root = new URL('../../', import.meta.url);
const template = (name) => readFileSync(new URL(`site/src/components/${name}.jqhtml`, root), 'utf8');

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
