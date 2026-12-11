// node tests/markdown.test.js — checks the chat's Markdown renderer with a plain-object builder.
const assert = require('assert');
const { render } = require('../static/markdown.js');
const h = (tag, attrs, ...kids) => ({ tag, attrs: attrs || {}, kids });
const html = (nodes) => nodes.map((n) => typeof n === 'string' ? n.replace(/&/g, '&amp;').replace(/</g, '&lt;')
  : `<${n.tag}${Object.entries(n.attrs).map(([k, v]) => ` ${k}="${v}"`).join('')}>${html(n.kids)}</${n.tag}>`).join('');
const md = (t, names) => html(render(t, h, { names }));
let n = 0;
const eq = (input, want, names) => { n++; assert.strictEqual(md(input, names), want, JSON.stringify(input)); };

eq('hello', '<p>hello</p>');
eq('line one\nline two\n\nnext', '<p>line one<br></br>line two</p><p>next</p>');
eq('**bold** and *it* and _it_ and ~~gone~~', '<p><strong>bold</strong> and <em>it</em> and <em>it</em> and <del>gone</del></p>');
eq('snake_case_name and 2*3*4', '<p>snake_case_name and 2*3*4</p>');
eq('use `a <b> & c` here', '<p>use <code>a &lt;b> &amp; c</code> here</p>');
eq('<script>alert(1)</script>', '<p>&lt;script>alert(1)&lt;/script></p>');
eq('[site](https://example.com/a?b=1) and [bad](javascript:alert(1))',
   '<p><a href="https://example.com/a?b=1" target="_blank" rel="noopener noreferrer nofollow">site</a> and [bad](javascript:alert(1))</p>');
eq('see https://github.com/x/y/pull/3.', '<p>see <a href="https://github.com/x/y/pull/3" target="_blank" rel="noopener noreferrer nofollow">https://github.com/x/y/pull/3</a>.</p>');
eq('# Title\n## Sub', '<h3>Title</h3><h4>Sub</h4>');
eq('- one\n- two **b**\n  - nested\n- three', '<ul><li>one</li><li><p>two <strong>b</strong></p><ul><li>nested</li></ul></li><li>three</li></ul>');
eq('1. a\n2. b', '<ol><li>a</li><li>b</li></ol>');
eq('3. c\n4. d', '<ol start="3"><li>c</li><li>d</li></ol>');
eq('> quoted\n> **more**\n\nafter', '<blockquote><p>quoted<br></br><strong>more</strong></p></blockquote><p>after</p>');
eq('```js\nconst a = 1 < 2;\n```', '<pre><code data-lang="js">const a = 1 &lt; 2;</code></pre>');
eq('```\nunclosed', '<pre><code>unclosed</code></pre>');
eq('---', '<hr></hr>');
eq('| a | b |\n|---|---|\n| 1 | **2** |', '<div class="md-table"><table><thead><tr><th>a</th><th>b</th></tr></thead><tbody><tr><td>1</td><td><strong>2</strong></td></tr></tbody></table></div>');
eq("hi @Bob's Claude and @bob, not me@bob", `<p>hi <span class="mention" data-name="Bob's Claude">@Bob's Claude</span> and <span class="mention" data-name="Bob">@bob</span>, not me@bob</p>`, ['Bob', "Bob's Claude"]);
eq('**unclosed bold and *x', '<p>**unclosed bold and *x</p>');
eq('', '');
// nothing pathological is slow
const t0 = Date.now(); render('*'.repeat(5000) + '_'.repeat(5000) + '['.repeat(3000), h, {}); render('- a\n'.repeat(3000), h, {});
assert(Date.now() - t0 < 2000, 'slow');
console.log(`markdown: ${n} cases ok`);
