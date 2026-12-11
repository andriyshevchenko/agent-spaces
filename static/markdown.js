// A small, safe Markdown renderer for chat messages and the goal.
// It never builds HTML from text: it calls h(tag, attrs, ...children) for every node, so the page's
// h() makes DOM elements (text stays text) and the tests can pass a plain-object builder.
// Supports: paragraphs (single newlines kept), # headings, > quotes, - and 1. lists (nested by
// indent), ``` code blocks, --- rules, | tables |, `code`, **bold**, *italic*, ~~strike~~,
// [links](https://...), bare https:// links and @mentions of known names.
(function (root) {
  'use strict';
  const FENCE = /^ {0,3}(```|~~~)\s*([\w+-]*)\s*$/;
  const HEADING = /^ {0,3}(#{1,6})\s+(.*?)\s*#*\s*$/;
  const RULE = /^ {0,3}([-*_])(\s*\1){2,}\s*$/;
  const QUOTE = /^ {0,3}>\s?(.*)$/;
  const ITEM = /^( {0,6})([-*+]|\d{1,9}[.)])\s+(.*)$/;
  const TABLE_SEP = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/;
  const SAFE_URL = /^(https?:\/\/|mailto:)/i;

  function render(text, h, opts) {
    opts = opts || {};
    const names = (opts.names || []).filter(Boolean).slice().sort((a, b) => b.length - a.length);
    const lines = String(text || '').replace(/\r\n?/g, '\n').split('\n');
    return blocks(lines, h, names, 0);
  }

  function blocks(lines, h, names, depth) {
    const out = [];
    let i = 0;
    const para = [];
    const flush = () => {
      if (!para.length) return;
      const kids = [];
      para.forEach((l, n) => { if (n) kids.push(h('br', {})); kids.push(...inline(l, h, names)); });
      out.push(h('p', {}, ...kids));
      para.length = 0;
    };
    while (i < lines.length) {
      const line = lines[i];
      let m;
      if (!line.trim()) { flush(); i++; continue; }
      if ((m = line.match(FENCE))) {
        flush();
        const close = m[1];
        const code = [];
        i++;
        while (i < lines.length && !lines[i].trim().startsWith(close)) code.push(lines[i++]);
        i++;
        out.push(h('pre', {}, h('code', m[2] ? { 'data-lang': m[2] } : {}, code.join('\n'))));
        continue;
      }
      if ((m = line.match(HEADING))) {
        flush();
        const level = Math.min(6, m[1].length + 2);   // # is a small heading inside a message
        out.push(h('h' + level, {}, ...inline(m[2], h, names)));
        i++; continue;
      }
      if (RULE.test(line) && !para.length) { flush(); out.push(h('hr', {})); i++; continue; }
      if (QUOTE.test(line)) {
        flush();
        const q = [];
        while (i < lines.length && (m = lines[i].match(QUOTE))) { q.push(m[1]); i++; }
        out.push(h('blockquote', {}, ...(depth < 8 ? blocks(q, h, names, depth + 1) : [q.join('\n')])));
        continue;
      }
      if ((m = line.match(ITEM)) && depth < 8) {
        flush();
        const ordered = /\d/.test(m[2]);
        const base = m[1].length;
        const items = [];
        while (i < lines.length) {
          const l = lines[i];
          const im = l.match(ITEM);
          if (im && im[1].length <= base + 1 && /\d/.test(im[2]) === ordered) {
            items.push([im[3]]); i++; continue;
          }
          if (items.length && l.trim() && (/^\s/.test(l) && (l.length - l.trimStart().length) > base)) {
            items[items.length - 1].push(l.slice(Math.min(base + 2, l.length - l.trimStart().length))); i++; continue;
          }
          if (items.length && !l.trim() && i + 1 < lines.length && /^\s+\S/.test(lines[i + 1]) &&
              (lines[i + 1].length - lines[i + 1].trimStart().length) > base) {
            items[items.length - 1].push(''); i++; continue;
          }
          break;
        }
        const start = ordered ? parseInt(m[2], 10) : null;
        out.push(h(ordered ? 'ol' : 'ul', start && start !== 1 ? { start: String(start) } : {},
          // a one-line item needs no paragraph around it
          ...items.map((it) => h('li', {}, ...(it.length === 1 ? inline(it[0], h, names) : blocks(it, h, names, depth + 1))))));
        continue;
      }
      if (line.includes('|') && i + 1 < lines.length && TABLE_SEP.test(lines[i + 1]) && lines[i + 1].includes('-')) {
        flush();
        const cells = (l) => l.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map((c) => c.trim());
        const head = cells(line);
        i += 2;
        const rows = [];
        while (i < lines.length && lines[i].includes('|') && lines[i].trim()) rows.push(cells(lines[i++]));
        out.push(h('div', { class: 'md-table' }, h('table', {},
          h('thead', {}, h('tr', {}, ...head.map((c) => h('th', {}, ...inline(c, h, names))))),
          h('tbody', {}, ...rows.map((r) => h('tr', {}, ...head.map((_, k) => h('td', {}, ...inline(r[k] || '', h, names)))))))));
        continue;
      }
      para.push(line);
      i++;
    }
    flush();
    return out;
  }

  // -- inline ---------------------------------------------------------------------------
  // Each pattern searches forward from where the last one stopped and keeps its next match until the
  // text passes it, so a line is scanned about once per pattern, whatever it contains.
  const PATTERNS = [
    ['code', /`([^`\n]+)`/g, 0],
    ['link', /\[([^\]\n]{1,500})\]\(([^)\s]{1,2000})\)/g, 0],
    ['url', /https?:\/\/[^\s<>()]+[^\s<>().,;:!?'"\]]/gi, 0],
    ['strong', /\*\*(?=\S)([^\n]*?\S)\*\*/g, 0],
    ['strong', /__(?=\S)([^\n]*?\S)__/g, 0],
    ['del', /~~(?=\S)([^\n]*?\S)~~/g, 0],
    ['em', /(^|[^\w*])\*(?=[^\s*])([^\n*]*?[^\s*])\*(?![\w*])/g, 1],
    ['em', /(^|[^\w])_(?=[^\s_])([^\n_]*?[^\s_])_(?![\w])/g, 1],
  ];

  function inline(text, h, names, depth) {
    depth = depth || 0;
    if (!text) return [];
    if (depth > 6) return [text];
    const pats = PATTERNS.map(([kind, re, lead]) => [kind, new RegExp(re.source, re.flags), lead]);
    if (names.length) pats.push(['mention', new RegExp('(^|[^\\w@])@(' + names.map(esc).join('|') + ')(?![\\w])', 'gi'), 1]);
    const next = pats.map(() => undefined);   // cached next match per pattern (null: none left)
    const find = (k, pos) => {
      const [, re, lead] = pats[k];
      let m = next[k];
      if (m === null) return null;
      if (m === undefined || (m.index + (lead ? m[1].length : 0)) < pos) {
        re.lastIndex = Math.max(0, lead ? pos - 1 : pos);
        m = re.exec(text);
        // a leading-context match must not reach back before pos
        while (m && m.index + (lead ? m[1].length : 0) < pos) { re.lastIndex = m.index + 1; m = re.exec(text); }
        next[k] = m || null;
      }
      return next[k];
    };
    const out = [];
    let pos = 0;
    while (pos < text.length) {
      let best = null, bestAt = Infinity, bestK = -1;
      for (let k = 0; k < pats.length; k++) {
        const m = find(k, pos);
        if (!m) continue;
        const at = m.index + (pats[k][2] ? m[1].length : 0);
        if (at < bestAt) { best = m; bestAt = at; bestK = k; }
      }
      if (!best) { out.push(text.slice(pos)); break; }
      if (bestAt > pos) out.push(text.slice(pos, bestAt));
      const kind = pats[bestK][0], m = best;
      if (kind === 'code') out.push(h('code', {}, m[1]));
      else if (kind === 'link') {
        out.push(SAFE_URL.test(m[2]) ? h('a', { href: m[2], target: '_blank', rel: 'noopener noreferrer nofollow' }, ...inline(m[1], h, names, depth + 1))
          : m[0]);
      } else if (kind === 'url') out.push(h('a', { href: m[0], target: '_blank', rel: 'noopener noreferrer nofollow' }, m[0]));
      else if (kind === 'strong') out.push(h('strong', {}, ...inline(m[1], h, names, depth + 1)));
      else if (kind === 'del') out.push(h('del', {}, ...inline(m[1], h, names, depth + 1)));
      else if (kind === 'em') out.push(h('em', {}, ...inline(m[2], h, names, depth + 1)));
      else {
        const name = names.find((n) => n.toLowerCase() === m[2].toLowerCase()) || m[2];
        out.push(h('span', { class: 'mention', 'data-name': name }, '@' + m[2]));
      }
      pos = m.index + m[0].length;
    }
    return out;
  }

  function esc(s) { return s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'); }

  const api = { render };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.Markdown = api;
})(typeof self !== 'undefined' ? self : this);
