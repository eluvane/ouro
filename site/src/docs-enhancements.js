const OURO_LAYOUT = /(?:[ \t\r\n]|--[^\n]*\n)+/u.source;
const OURO_KEYWORDS = [
  /#(?:derive|reflect|macro|assert|eval)(?![A-Za-z0-9_'])/u.source,
  /(?:let|match)!|let\?(?![?A-Za-z_])/u.source,
  /(?:def|axiom|inductive|record|effect|intrinsic|extern|representation|private|import|open|where|if|then|else|match|with|end|do|handle|perform|let|in|fix|fun)(?![A-Za-z0-9_'])/u.source,
  `static(?=${OURO_LAYOUT}def(?![A-Za-z0-9_']))`,
  `for(?=${OURO_LAYOUT}[A-Za-z_][A-Za-z0-9_']*${OURO_LAYOUT}in(?![A-Za-z0-9_']))`,
].join('|');

const OURO_TOKENS_RE = new RegExp([
  /(?<comment>--[^\n]*)/u.source,
  /(?<string>(?<![A-Za-z0-9_'])(?:r#"[\s\S]*?"#|b"(?:\\.|[^"\\])*"|'(?:\\u\{[A-Fa-f0-9]+\}|\\.|[^'\\\r\n])')|"""(?=\r?\n)[\s\S]*?^[ \t]*"""|"(?:\\.|[^"\\])*")/u.source,
  `(?<keyword>(?<![A-Za-z0-9_'.#])(?:${OURO_KEYWORDS}))`,
  /(?<clause>(?<![A-Za-z0-9_'.#])(?:as|exposing)(?![A-Za-z0-9_']))/u.source,
  /(?<type>(?<![A-Za-z0-9_'])[A-Z][A-Za-z0-9_']*)/u.source,
  /(?<number>(?:(?<![A-Za-z0-9_'"#?)\]}])-|(?<![A-Za-z0-9_']))(?:0[xX][0-9A-Fa-f](?:_?[0-9A-Fa-f])*|0[bB][01](?:_?[01])*|[0-9](?:_?[0-9])*(?:\.[0-9](?:_?[0-9])*)?)(?![A-Za-z0-9_']))/u.source,
  /(?<operator>\?\?|:=|->|=>|<-|\|>|\|\||&&|\.\.=?|<=|>=|==|[+*/%<>|:;,-])/u.source,
  /\??[A-Za-z_][A-Za-z0-9_']*|[^ \t\r\n]/u.source,
].join('|'), 'gmu');
const TERMINAL_TOKENS_RE = /(?<string>"(?:\\.|[^"\\])*"|'[^']*')|(?<comment>^\s*#[^\r\n]*)|(?<keyword>^(?:git|cd|sh)\b)|(?<option>--[\w-]+)/gmu;
const REGEXP_SPECIAL_RE = /[.*+?^${}()|[\]\\]/gu;

function token_kind(groups, head, at_declaration_start) {
  if (groups.keyword === 'static' && !at_declaration_start) {
    return null;
  }
  if (groups.clause) {
    if (head === 'import' || (groups.clause === 'as' && (head === '#reflect' || head === '#derive'))) {
      return 'keyword';
    }
    return null;
  }
  return Object.keys(groups).find((name) => groups[name] !== undefined);
}

function* code_tokens(source, language) {
  let pattern = OURO_TOKENS_RE;
  if (language === 'terminal') {
    pattern = TERMINAL_TOKENS_RE;
  }
  let head = '';
  let at_declaration_start = true;
  for (const match of source.matchAll(pattern)) {
    const [text] = match;
    const kind = token_kind(match.groups, head, at_declaration_start);
    if (kind !== 'comment') {
      at_declaration_start = text === ';' || match.groups.keyword === 'private';
    }
    if (text === ';' || (kind === 'keyword' && !match.groups.clause)) {
      head = text;
    }
    if (kind) {
      yield { kind, index: match.index, text };
    }
  }
}

function highlight_code(code, language) {
  const source = code.textContent;
  const fragment = document.createDocumentFragment();
  let offset = 0;
  for (const { kind, index, text } of code_tokens(source, language)) {
    fragment.append(source.slice(offset, index));
    const token = document.createElement('span');
    token.className = `syntax-${kind}`;
    token.textContent = text;
    fragment.append(token);
    offset = index + text.length;
  }

  fragment.append(source.slice(offset));
  code.replaceChildren(fragment);
}

function mark_text_node(node, block_offset, matches) {
  const source = node.textContent;
  const fragment = document.createDocumentFragment();
  let unmarked_from = 0;
  for (const match of matches) {
    const start = Math.max(0, match.index - block_offset);
    const end = Math.min(source.length, match.index + match[0].length - block_offset);
    if (start < end) {
      fragment.append(source.slice(unmarked_from, start));
      const mark = document.createElement('mark');
      mark.dataset.searchMatch = '';
      mark.textContent = source.slice(start, end);
      fragment.append(mark);
      unmarked_from = end;
    }
  }
  if (unmarked_from > 0) {
    fragment.append(source.slice(unmarked_from));
    node.replaceWith(fragment);
  }
}

function highlight_block(block, pattern) {
  const walker = document.createTreeWalker(block, NodeFilter.SHOW_TEXT, {
    acceptNode(node) {
      if (node.parentElement.closest('[data-search-ignore]')) {
        return NodeFilter.FILTER_REJECT;
      }
      return NodeFilter.FILTER_ACCEPT;
    },
  });
  const nodes = [];
  let block_text = '';
  while (walker.nextNode()) {
    const node = walker.currentNode;
    nodes.push({ node, block_offset: block_text.length });
    block_text += node.textContent;
  }
  // Match across inline markup, then mark the matching slice of each text node.
  const matches = Array.from(block_text.matchAll(pattern));
  for (const { node, block_offset } of nodes) {
    mark_text_node(node, block_offset, matches);
  }
}

function highlight_search(section, query) {
  for (const mark of section.querySelectorAll('mark[data-search-match]')) {
    mark.replaceWith(document.createTextNode(mark.textContent));
  }
  section.normalize();
  if (!query) {
    return;
  }
  const pattern = new RegExp(query.replace(REGEXP_SPECIAL_RE, '\\$&'), 'giu');
  for (const block of section.querySelectorAll('h1, h2, p, pre code')) {
    highlight_block(block, pattern);
  }
}

async function copy_text(text) {
  if (globalThis.navigator?.clipboard?.writeText) {
    await globalThis.navigator.clipboard.writeText(text);
    return;
  }

  const active_element = document.activeElement;
  const selection = document.getSelection();
  const ranges = [];
  for (let index = 0; index < (selection?.rangeCount ?? 0); index += 1) {
    ranges.push(selection.getRangeAt(index).cloneRange());
  }
  const textarea = document.createElement('textarea');
  textarea.className = 'clipboard-buffer';
  textarea.value = text;
  textarea.setAttribute('aria-label', 'Text to copy');
  document.body.append(textarea);
  try {
    textarea.select();
    if (!document.execCommand('copy')) {
      throw new Error('The browser could not copy to the clipboard.');
    }
  } finally {
    textarea.remove();
    active_element?.focus({ preventScroll: true });
    selection?.removeAllRanges();
    for (const range of ranges) {
      selection?.addRange(range);
    }
  }
}

export { code_tokens, highlight_code, highlight_search, copy_text };
