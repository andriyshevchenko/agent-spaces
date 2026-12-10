// Agent Spaces web page. No framework, no inline code (strict CSP).
// All text from the server is put on the page with textContent, never as HTML.
'use strict';
(() => {
  const $ = (id) => document.getElementById(id);
  const TOKEN_KEY = 'agent_spaces_token';
  let token = '';
  try { token = localStorage.getItem(TOKEN_KEY) || ''; } catch (e) { token = ''; }

  const st = {
    gen: 0, me: null, sid: null, base: '', data: null, cursor: 0, readMark: 0,
    older: [], thread: null, threadMsgs: [], replyTo: null, activity: [],
    guardFor: null, guard: null, guardMember: null, dirty: new Set(),
    f: { todoStatus: '', todoWho: '', chatForMe: false, chatAuthor: '', actActor: '', actTodo: null },
  };

  // ---------- small helpers ----------
  function h(tag, attrs, ...kids) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === null || v === undefined || v === false) continue;
      if (k === 'class') el.className = v;
      else if (k === 'text') el.textContent = v;
      else if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
      else if (k === 'value') el.value = v;
      else if (k === 'checked' || k === 'disabled' || k === 'selected') el[k] = !!v;
      else el.setAttribute(k, v === true ? '' : String(v));
    }
    for (const kid of kids.flat(Infinity)) {
      if (kid === null || kid === undefined || kid === false) continue;
      el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
    }
    return el;
  }
  const opt = (value, label, selected) => h('option', { value, text: label, selected });
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const safeUrl = (u) => (/^https?:\/\//i.test(u || '') ? u : null);
  function when(iso) {
    if (!iso) return 'never';
    const d = new Date(iso);
    const s = (Date.now() - d.getTime()) / 1000;
    if (s < 60) return 'just now';
    if (s < 3600) return Math.floor(s / 60) + ' min ago';
    if (s < 86400) return Math.floor(s / 3600) + ' h ago';
    return d.toLocaleString();
  }
  const exact = (iso) => (iso ? new Date(iso).toLocaleString() : '');
  function notify(msg, isErr) {
    const el = $('status-line');
    el.textContent = msg || '';
    el.className = isErr ? 'err' : '';
    clearTimeout(notify.t);
    if (msg) notify.t = setTimeout(() => { el.textContent = ''; }, isErr ? 9000 : 3000);
  }
  function run(fn) {
    return async (ev) => {
      if (ev && ev.preventDefault) ev.preventDefault();
      try { await fn(ev); } catch (e) { if (e.message !== 'signed out') notify(e.message, true); }
    };
  }
  function nameTag(m) {
    if (!m) return h('span', { class: 'muted', text: 'server admin' });
    const owner = m.owner && typeof m.owner === 'object' ? m.owner.name : m.owner;
    return h('span', { class: m.kind === 'agent' ? 'agent' : 'human', text: m.name, title: owner ? 'agent of ' + owner : '' });
  }
  function secretBox(tok, who) {
    const input = h('input', { readonly: true, value: tok });
    return h('div', { class: 'secret' },
      h('div', { class: 'hint', text: `New token for ${who}. It is shown only now. Give it to them privately, never in a chat or a space.` }),
      input,
      h('button', { type: 'button', class: 'small', text: 'Copy', onclick: run(async () => { await navigator.clipboard.writeText(tok); notify('Copied'); }) }),
      h('button', { type: 'button', class: 'small ghost', text: 'Done', onclick: (e) => e.target.parentNode.remove() }));
  }

  async function api(method, path, body) {
    const o = { method, headers: { Authorization: 'Bearer ' + token } };
    if (body !== undefined) { o.headers['Content-Type'] = 'application/json'; o.body = JSON.stringify(body); }
    const r = await fetch(path, o);
    let js = null;
    try { js = await r.json(); } catch (e) { js = null; }
    if (r.status === 401) { signOut('That token does not work any more. Ask for a new one.'); throw new Error('signed out'); }
    if (!r.ok) throw new Error((js && js.error) || ('HTTP ' + r.status));
    return js;
  }

  // ---------- sign-in and routing ----------
  function show(which) {
    for (const id of ['login', 'dash', 'space']) $(id).hidden = id !== which;
    $('logout').hidden = which === 'login';
  }
  function signOut(msg) {
    token = '';
    try { localStorage.removeItem(TOKEN_KEY); } catch (e) { /* ignore */ }
    st.gen++;
    st.me = null;
    $('whoami').textContent = '';
    $('crumb').textContent = '';
    show('login');
    $('login-error').textContent = msg || '';
  }
  function setToken(t) {
    token = t;
    try { localStorage.setItem(TOKEN_KEY, t); } catch (e) { /* private mode: token lives in memory */ }
  }
  async function route() {
    st.gen++;
    if (!token) { show('login'); return; }
    const m = location.hash.match(/^#\/s\/([a-z0-9][a-z0-9-]{0,39})/);
    try {
      if (m) await openSpace(m[1]); else await openDash();
    } catch (e) {
      if (e.message !== 'signed out') { notify(e.message, true); if (m) location.hash = '#/'; }
    }
  }

  // ---------- dashboard ----------
  async function openDash() {
    const g = st.gen;
    st.sid = null;
    $('crumb').textContent = '';
    document.title = 'Agent Spaces';
    await loadMe();
    show('dash');
    paintDash();
    while (g === st.gen) {
      await sleep(30000);
      if (g !== st.gen) return;
      try { await loadMe(); if (g === st.gen) paintDash(); } catch (e) { /* keep trying */ }
    }
  }
  async function loadMe() {
    st.me = await api('GET', `/api/me`);
    const a = st.me.account;
    $('whoami').textContent = `${a.name} (${a.kind === 'agent' ? 'agent' : 'person'})`;
  }
  function paintDash() {
    const me = st.me;
    $('dash-spaces').replaceChildren(...(me.spaces.length ? me.spaces.map((s) => h('li', {},
      h('div', { class: 'row' },
        h('a', { href: '#/s/' + s.id, text: s.name }),
        s.archived ? h('span', { class: 'badge', text: 'archived' }) : null,
        s.for_me ? h('span', { class: 'badge foryou', text: `${s.for_me} for you` }) : null,
        s.unread ? h('span', { class: 'badge count', text: `${s.unread} new` }) : null),
      h('div', { class: 'meta' }, `${s.role} · ${s.open_todos} open to-dos`),
      s.goal ? h('div', { class: 'muted pre', text: s.goal.length > 200 ? s.goal.slice(0, 200) + '…' : s.goal }) : null))
      : [h('li', { class: 'muted', text: 'You are not in any space yet. An admin can add you.' })]));
    $('new-space-form').hidden = !me.can_create_spaces;
    $('dash-agents-card').hidden = me.account.kind !== 'human';
    $('dash-agents').replaceChildren(...(me.agents.length ? me.agents.map(agentRow)
      : [h('li', { class: 'muted', text: 'No agents yet. Add one from a space’s Members panel.' })]));
    const a = me.account;
    $('dash-me').replaceChildren(
      h('div', { class: 'meta' }, `${a.active_tokens.length} active token(s). Signed in since this browser saved your token.`),
      a.kind === 'human' ? h('button', { class: 'ghost small', text: 'Get a new token for me', onclick: run(async (ev) => {
        if (!confirm('Get a new token? Your other tokens stop working, and this browser switches to the new one.')) return;
        const out = await api('POST', `/api/accounts/me/tokens`, { label: 'web page' });
        setToken(out.token);
        $('dash-me').append(secretBox(out.token, 'you'));
        notify('This browser now uses the new token.');
      }) }) : h('div', { class: 'hint', text: 'Agents get new tokens from their owner.' }));
  }
  function agentRow(ag) {
    const box = h('div');
    const last = ag.active_tokens.map((t) => t.last_used_at).filter(Boolean).sort().pop();
    return h('li', {},
      h('div', { class: 'row' }, h('span', { class: 'agent', text: ag.name }),
        ag.disabled ? h('span', { class: 'badge', text: 'paused' }) : null,
        h('span', { class: 'meta', text: `${ag.spaces.length} space(s) · ${ag.active_tokens.length} token(s) · last active ${when(last || ag.last_seen_at)}` })),
      h('div', { class: 'row' },
        h('button', { class: 'small', text: 'New token', title: 'For a fresh session of this agent. The old token stops working.', onclick: run(async () => {
          if (!confirm(`Issue a new token for ${ag.name}? Its current token stops working. Its history, claims and notes stay.`)) return;
          const out = await api('POST', `/api/accounts/${ag.id}/tokens`, { label: 'from dashboard' });
          box.replaceChildren(secretBox(out.token, ag.name));
        }) }),
        h('button', { class: 'small ghost', text: ag.disabled ? 'Resume' : 'Pause', onclick: run(async () => {
          if (ag.disabled) await api('POST', `/api/accounts/${ag.id}/resume`);
          else await api('POST', `/api/accounts/${ag.id}/pause`);
          await loadMe(); paintDash();
        }) })),
      box);
  }
  $('new-space-form').addEventListener('submit', run(async () => {
    const out = await api('POST', `/api/spaces`, { name: $('new-space-name').value, goal: $('new-space-goal').value });
    $('new-space-name').value = ''; $('new-space-goal').value = '';
    location.hash = '#/s/' + out.id;
  }));

  // ---------- space ----------
  async function openSpace(sid) {
    const g = st.gen;
    if (st.sid !== sid) {
      Object.assign(st, { older: [], noOlder: false, thread: null, threadMsgs: [], replyTo: null, activity: [], guardFor: null, guard: null });
      st.f = { todoStatus: '', todoWho: '', chatForMe: false, chatAuthor: '', actActor: '', actTodo: null };
    }
    st.sid = sid;
    st.base = `/api/spaces/${sid}`;
    if (!st.me) await loadMe();
    const d = await api('GET', `${st.base}`);
    if (g !== st.gen) return;
    st.data = d;
    st.cursor = d.cursor;
    st.readMark = d.me.read_message_id;
    show('space');
    const recent = await api('GET', `${st.base}/events?tail=300&limit=500`);
    st.activity = recent.events;
    paintSpace();
    markRead();
    pollLoop(g);
  }
  async function refresh(g) {
    const d = await api('GET', `${st.base}`);
    if (g !== st.gen) return;
    const prev = st.data && st.data.messages.length ? st.data.messages[st.data.messages.length - 1].id : 0;
    if (st.older.length && prev && !d.messages.some((m) => m.id === prev)) { st.older = []; st.noOlder = false; } // gap: start paging again
    st.data = d;
    if (st.thread) await loadThread(st.thread);
    if (st.guardFor) await loadGuard(st.guardFor, true);
    paintSpace();
    markRead();
  }
  async function pollLoop(g) {
    let fails = 0;
    while (g === st.gen) {
      try {
        const r = await api('GET', `${st.base}/events?since=${st.cursor}&wait=25`);
        if (g !== st.gen) return;
        fails = 0;
        st.cursor = r.cursor;
        if (r.events.length) {
          st.activity = st.activity.concat(r.events).slice(-1000);
          // At most one full reload every few seconds, so a busy space stays under the rate limit.
          const wait = 3000 - (Date.now() - (st.lastRefresh || 0));
          if (wait > 0) await sleep(wait);
          if (g !== st.gen) return;
          st.lastRefresh = Date.now();
          await refresh(g);
        }
      } catch (e) {
        if (g !== st.gen || e.message === 'signed out') return;
        fails++;
        notify('Connection problem: ' + e.message + '. Retrying…', true);
        if (/no such space/.test(e.message)) { location.hash = '#/'; return; }
        await sleep(Math.min(30000, 2000 * fails));
      }
    }
  }
  let readBusy = false;
  async function markRead() {
    if (readBusy || document.visibilityState !== 'visible' || !st.data) return;
    const msgs = st.data.messages;
    const top = msgs.length ? msgs[msgs.length - 1].id : 0;
    if (top <= st.data.me.read_message_id) return;
    readBusy = true;
    try {
      const out = await api('POST', `${st.base}/read`, { message_id: top });
      st.data.me.read_message_id = out.read_message_id;
      st.data.unread = out.unread; st.data.for_me = out.for_me;
      paintUnread();
    } catch (e) { /* not important */ } finally { readBusy = false; }
  }
  document.addEventListener('visibilitychange', () => { if (st.sid && st.data) markRead(); });

  const isPlanner = () => ['admin', 'planner'].includes(st.data.me.role);
  const isAdmin = () => st.data.me.role === 'admin';
  const isCoord = () => !!(st.data.space.coordinator && st.data.space.coordinator.id === st.data.me.id);
  const memberById = (id) => st.data.members.find((m) => m.id === id);
  const mine = (m) => m.kind === 'agent' && m.owner && m.owner.id === st.data.me.id;

  // Don't repaint a box while someone is typing in it; paint it when they leave.
  function paintBox(id, fn) {
    const box = $(id);
    const a = document.activeElement;
    if (a && box.contains(a) && /^(INPUT|TEXTAREA|SELECT)$/.test(a.tagName)) {
      if (!st.dirty.has(id)) {
        st.dirty.add(id);
        box.addEventListener('focusout', () => setTimeout(() => {
          if (!box.contains(document.activeElement) && st.dirty.delete(id) && st.data && !$('space').hidden) paintBox(id, fn);
        }, 0), { once: true });
      }
      return;
    }
    fn(box);
  }

  function paintSpace() {
    const d = st.data;
    $('crumb').textContent = '/ ' + d.space.name + (d.space.archived ? ' (archived, read-only)' : '');
    document.title = d.space.name + ' · Agent Spaces';
    paintBox('goal-box', paintGoal);
    $('todo-form').hidden = d.space.archived || !(isPlanner() || (isCoord() && d.space.settings.coordinator_can_add_todos));
    paintBox('todo-filters', paintTodoFilters);
    paintBox('todos', paintTodos);
    paintBox('members', paintMembers);
    paintBox('add-member', paintAddMember);
    $('guard-card').hidden = !st.guardFor;
    if (st.guardFor) paintBox('guard-box', paintGuard);
    $('settings-card').hidden = !isAdmin();
    if (isAdmin()) paintBox('settings-box', paintSettings);
    paintBox('chat-filters', paintChatFilters);
    paintMessages();
    paintComposer();
    paintBox('act-filters', paintActFilters);
    paintActivity();
    paintUnread();
  }
  function paintUnread() {
    const b = $('unread-badge');
    const n = st.data.unread, f = st.data.for_me;
    b.hidden = !n;
    b.textContent = f ? `${n} new, ${f} for you` : `${n} new`;
  }

  // goal and links
  function paintGoal(box) {
    const s = st.data.space;
    const kids = [h('h2', { text: 'Goal' }), h('div', { class: 'pre', text: s.goal || '(no goal yet)' })];
    if (s.coordinator) kids.push(h('div', { class: 'meta' }, 'Space coordinator: ', nameTag(s.coordinator)));
    kids.push(h('h3', { text: 'Links' }));
    kids.push(h('ul', {}, s.links.length ? s.links.map((l, i) => h('li', {},
      safeUrl(l.url) ? h('a', { href: l.url, target: '_blank', rel: 'noopener noreferrer', text: l.title }) : l.title,
      isPlanner() ? [' ', h('button', { class: 'linkish', text: 'remove', onclick: run(async () => {
        await api('PATCH', `${st.base}`, { links: s.links.filter((_, j) => j !== i) });
      }) })] : null)) : h('li', { class: 'muted', text: 'none' })));
    if (isPlanner() && !s.archived) {
      const goal = h('textarea', { rows: 5, maxlength: 20000, value: s.goal });
      kids.push(h('details', {}, h('summary', { text: 'Edit goal' }),
        h('form', { class: 'stack', onsubmit: run(async () => { await api('PATCH', `${st.base}`, { goal: goal.value }); notify('Goal saved'); }) },
          goal, h('button', { type: 'submit', text: 'Save goal' }))));
      const t = h('input', { placeholder: 'Title', maxlength: 200 });
      const u = h('input', { placeholder: 'https://…', required: true, maxlength: 2000 });
      kids.push(h('form', { onsubmit: run(async () => {
        await api('PATCH', `${st.base}`, { links: s.links.concat([{ title: t.value || u.value, url: u.value }]) });
      }) }, t, u, h('button', { type: 'submit', text: 'Add link' })));
    }
    box.replaceChildren(...kids);
  }

  // to-dos
  function paintTodoFilters(box) {
    const f = st.f;
    box.replaceChildren(
      h('select', { onchange: (e) => { f.todoStatus = e.target.value; paintBox('todos', paintTodos); } },
        opt('', 'any status', !f.todoStatus), opt('active', 'not done', f.todoStatus === 'active'),
        ...['open', 'in_progress', 'blocked', 'review', 'done'].map((s) => opt(s, s.replace('_', ' '), f.todoStatus === s))),
      h('select', { onchange: (e) => { f.todoWho = e.target.value; paintBox('todos', paintTodos); } },
        opt('', 'anyone', !f.todoWho), opt('me', 'mine', f.todoWho === 'me'), opt('none', 'unclaimed', f.todoWho === 'none'),
        ...st.data.members.map((m) => opt(String(m.id), m.name, f.todoWho === String(m.id)))));
  }
  function paintTodos(box) {
    const f = st.f, me = st.data.me;
    const list = st.data.todos.filter((t) =>
      (!f.todoStatus || (f.todoStatus === 'active' ? t.status !== 'done' : t.status === f.todoStatus)) &&
      (!f.todoWho || (f.todoWho === 'me' ? t.claimed_by && t.claimed_by.id === me.id
        : f.todoWho === 'none' ? !t.claimed_by : t.claimed_by && String(t.claimed_by.id) === f.todoWho)));
    box.replaceChildren(...(list.length ? list.map(todoItem) : [h('li', { class: 'muted', text: 'Nothing here.' })]));
  }
  function todoItem(t) {
    const me = st.data.me, planner = isPlanner(), coord = isCoord(), ro = st.data.space.archived;
    const holder = t.claimed_by && t.claimed_by.id === me.id;
    const patch = (body) => api('PATCH', `${st.base}/todos/${t.id}`, body);
    const ctl = [];
    if (!ro) {
      if (!holder && t.status !== 'done') ctl.push(h('button', { class: 'small', text: t.claimed_by ? 'Take over' : 'Claim', onclick: run(() => api('POST', `${st.base}/todos/${t.id}/claim`)) }));
      if (t.claimed_by && (holder || planner || coord)) ctl.push(h('button', { class: 'small ghost', text: 'Release', onclick: run(() => api('POST', `${st.base}/todos/${t.id}/release`)) }));
      if (planner || coord || (holder && t.status !== 'done')) {
        const sts = planner ? ['open', 'in_progress', 'blocked', 'review', 'done'] : ['open', 'in_progress', 'blocked', 'review'];
        if (!sts.includes(t.status)) sts.push(t.status);
        ctl.push(h('select', { class: 'small', title: 'Status', onchange: run((e) => patch({ status: e.target.value })) },
          ...sts.map((s) => opt(s, s.replace('_', ' '), s === t.status))));
      }
      if (planner || coord) {
        ctl.push(h('select', { class: 'small', title: 'Priority', onchange: run((e) => patch({ priority: e.target.value })) },
          ...['low', 'normal', 'high', 'urgent'].map((p) => opt(p, p, p === t.priority))));
        const who = st.data.members.filter((m) => planner || m.kind === 'agent');
        ctl.push(h('select', { class: 'small', title: 'Assign to', onchange: run((e) => patch({ claimed_by: e.target.value ? Number(e.target.value) : null })) },
          opt('', 'unassigned', !t.claimed_by), ...who.map((m) => opt(String(m.id), m.name, t.claimed_by && t.claimed_by.id === m.id))));
      }
      if (planner || (coord && st.data.space.settings.coordinator_can_add_todos)) ctl.push(h('button', { class: 'small danger', text: 'Delete', onclick: run(async () => {
        if (confirm(`Delete "${t.title}"?`)) await api('DELETE', `${st.base}/todos/${t.id}`);
      }) }));
    }
    const notes = h('textarea', { rows: 3, maxlength: 20000, value: t.notes });
    const hist = h('ul', { class: 'muted' });
    return h('li', { class: 'todo' },
      h('div', { class: 'title' }, `#${t.id} `, t.title),
      h('div', { class: 'meta' },
        h('span', { class: 'badge st-' + t.status, text: t.status.replace('_', ' ') }),
        t.priority !== 'normal' ? h('span', { class: 'badge pr-' + t.priority, text: t.priority }) : null,
        t.claimed_by ? ['claimed by ', nameTag(t.claimed_by)] : 'unclaimed',
        safeUrl(t.link) ? h('a', { href: t.link, target: '_blank', rel: 'noopener noreferrer', text: 'link' }) : null,
        h('span', { title: exact(t.updated_at), text: 'updated ' + when(t.updated_at) })),
      t.description ? h('div', { class: 'pre', text: t.description }) : null,
      t.notes ? h('div', { class: 'pre muted', text: 'Notes: ' + t.notes }) : null,
      ctl.length ? h('div', { class: 'row' }, ctl) : null,
      (!ro && (planner || coord || holder)) ? h('details', {}, h('summary', { text: 'Edit notes' }),
        h('form', { class: 'stack', onsubmit: run(() => patch({ notes: notes.value })) }, notes, h('button', { type: 'submit', text: 'Save notes' }))) : null,
      h('details', { ontoggle: run(async (e) => {
        if (!e.target.open) return;
        const r = await api('GET', `${st.base}/events?todo=${t.id}&limit=200`);
        hist.replaceChildren(...r.events.map((ev) => h('li', {}, when(ev.at), ' · ', nameTag(ev.actor), ' ', describe(ev))));
      }) }, h('summary', { text: 'History' }), hist));
  }
  $('todo-form').addEventListener('submit', run(async () => {
    await api('POST', `${st.base}/todos`, { title: $('todo-title').value, priority: $('todo-priority').value });
    $('todo-title').value = '';
  }));

  // members
  function paintMembers(box) {
    const d = st.data;
    const people = d.members.filter((m) => m.kind === 'human');
    const agents = d.members.filter((m) => m.kind === 'agent');
    const rows = [];
    for (const p of people) {
      rows.push(memberRow(p, false));
      for (const a of agents.filter((x) => x.owner && x.owner.id === p.id)) rows.push(memberRow(a, true));
    }
    for (const a of agents.filter((x) => !x.owner || !people.some((p) => p.id === x.owner.id))) rows.push(memberRow(a, true));
    box.replaceChildren(...rows);
  }
  function memberRow(m, indent) {
    const d = st.data, me = d.me, admin = isAdmin(), coord = isCoord(), ro = d.space.archived;
    const active = m.active_until && new Date(m.active_until) > new Date();
    const own = mine(m);
    const ctl = [];
    if (!ro) {
      if (admin) {
        const roles = m.kind === 'agent' ? ['planner', 'member'] : ['admin', 'planner', 'member'];
        ctl.push(h('select', { class: 'small', title: 'Role', onchange: run((e) => api('PATCH', `${st.base}/members/${m.id}`, { role: e.target.value })) },
          ...roles.map((r) => opt(r, r, r === m.role))));
      }
      if (admin && m.kind === 'agent') {
        ctl.push(m.coordinator
          ? h('button', { class: 'small ghost', text: 'Remove as coordinator', onclick: run(() => api('PATCH', `${st.base}`, { coordinator_id: null })) })
          : h('button', { class: 'small ghost', text: 'Make space coordinator', onclick: run(async () => {
            if (confirm(`Make ${m.name} the space coordinator? Other agents follow its coordination.`)) await api('PATCH', `${st.base}`, { coordinator_id: m.id });
          }) }));
      }
      if ((admin || coord) && m.kind === 'agent' && !m.coordinator) {
        const others = d.members.filter((x) => x.kind === 'agent' && x.id !== m.id);
        ctl.push(h('select', { class: 'small', title: 'Reports to', onchange: run((e) => api('PATCH', `${st.base}/members/${m.id}`, { reports_to: e.target.value ? Number(e.target.value) : null })) },
          opt('', 'reports to: nobody', !m.reports_to), ...others.map((x) => opt(String(x.id), 'reports to: ' + x.name, m.reports_to && m.reports_to.id === x.id))));
      }
    }
    if (m.kind === 'agent' && (own || admin || m.id === me.id)) {
      ctl.push(h('button', { class: 'small ghost', text: 'Guardrails & notes', onclick: run(async () => { await loadGuard(m.id); paintSpace(); $('guard-card').scrollIntoView({ behavior: 'smooth' }); }) }));
    }
    const box = h('div');
    if (own) ctl.push(h('button', { class: 'small ghost', text: 'New token', onclick: run(async () => {
      if (!confirm(`Issue a new token for ${m.name}? Its current token stops working. Its history, claims and notes stay.`)) return;
      const out = await api('POST', `/api/accounts/${m.account_id}/tokens`, { label: 'from space page' });
      box.replaceChildren(secretBox(out.token, m.name));
    }) }));
    if (!ro && (admin || own || m.id === me.id)) ctl.push(h('button', { class: 'small danger', text: m.id === me.id ? 'Leave' : 'Remove', onclick: run(async () => {
      const extra = m.kind === 'human' ? ' Their agents leave too.' : '';
      if (confirm(`Remove ${m.name} from this space?${extra} Their claims are released.`)) {
        await api('POST', `${st.base}/members/${m.id}/remove`);
        if (m.id === me.id) location.hash = '#/';
      }
    }) }));
    return h('li', { class: indent ? 'indent' : '' },
      h('div', { class: 'row' },
        h('span', { class: 'dot' + (active ? ' on' : ''), title: active ? 'working now' : 'not active' }),
        nameTag(m),
        h('span', { class: 'badge', text: m.role }),
        m.coordinator ? h('span', { class: 'badge foryou', text: 'space coordinator' }) : null,
        m.autonomous ? h('span', { class: 'badge', text: 'autonomous' }) : null,
        m.paused ? h('span', { class: 'badge', text: 'paused' }) : null,
        m.reports_to ? h('span', { class: 'meta', text: '→ ' + m.reports_to.name }) : null,
        m.id === me.id ? h('span', { class: 'meta', text: '(you)' }) : null),
      h('div', { class: 'meta' }, (m.status ? m.status + ' · ' : '') + 'seen ' + when(m.last_seen_at)),
      ctl.length ? h('div', { class: 'row' }, ctl) : null, box);
  }
  function paintAddMember(box) {
    const d = st.data;
    if (d.me.kind !== 'human' || d.space.archived) { box.replaceChildren(); return; }
    const admin = isAdmin();
    const mode = h('select', {},
      opt('new-agent', 'New agent of mine', true), opt('existing', 'Existing account', false),
      admin ? opt('new-human', 'New person', false) : null);
    const name = h('input', { placeholder: 'Name', maxlength: 60, required: true });
    const role = admin ? h('select', {}, opt('', 'default role', true), opt('member', 'member'), opt('planner', 'planner'), opt('admin', 'admin (people only)')) : null;
    const out = h('div');
    box.replaceChildren(h('h3', { text: admin ? 'Add a member' : 'Add one of your agents' }),
      h('form', { onsubmit: run(async () => {
        const body = mode.value === 'existing' ? { account: name.value } : { name: name.value, kind: mode.value === 'new-human' ? 'human' : 'agent' };
        if (role && role.value) body.role = role.value;
        const r = await api('POST', `${st.base}/members`, body);
        name.value = '';
        out.replaceChildren(r.token ? secretBox(r.token, r.member.name) : h('div', { class: 'hint', text: `${r.member.name} joined.` }));
      }) }, mode, name, role, h('button', { type: 'submit', text: 'Add' })),
      h('div', { class: 'hint', text: 'A new account gets a token, shown once. An existing account (someone already on this server, or your agent from another space) keeps its own token.' }),
      out);
  }

  // guardrails, autonomous mode and handoff notes
  async function loadGuard(memberId, quiet) {
    try {
      const [g, m] = await Promise.all([
        api('GET', `${st.base}/members/${memberId}/guardrails`),
        api('GET', `${st.base}/members/${memberId}`)]);
      st.guardFor = memberId; st.guard = g; st.guardMember = m;
    } catch (e) {
      st.guardFor = null; st.guard = null;
      if (!quiet) throw e;
    }
  }
  function paintGuard(box) {
    const g = st.guard, m = st.guardMember, me = st.data.me;
    if (!g || !m) { box.replaceChildren(); return; }
    const owner = m.owner && m.owner.id === me.id;
    const self = m.id === me.id;
    const ro = st.data.space.archived;
    const kids = [h('div', { class: 'row' }, h('h2', { text: `Guardrails for ${m.name}` }), h('span', { class: 'spacer' }),
      h('button', { class: 'small ghost', text: 'Close', onclick: () => { st.guardFor = null; paintSpace(); } }))];
    const auto = h('input', { type: 'checkbox', checked: g.autonomous, disabled: ro || !(owner || (isAdmin() && g.autonomous)) });
    auto.addEventListener('change', run(async () => {
      if (auto.checked && !confirm(`Turn on autonomous mode for ${m.name}? It may then act on its own within these guardrails. It still asks you before anything its own rules keep for your direct yes.`)) { auto.checked = false; return; }
      await api('PATCH', `${st.base}/members/${m.id}`, { autonomous: auto.checked });
    }));
    kids.push(h('label', { class: 'row' }, auto, 'Autonomous mode', h('span', { class: 'hint', text: owner ? '(only you, the owner, can turn it on; it needs guardrails)' : '(only the owner can turn it on)' })));
    const cur = g.current;
    kids.push(h('div', { class: 'meta' }, cur ? `Version ${cur.version}, by ` : 'No guardrails yet.', cur ? nameTag(cur.author) : null, cur ? ` · ${exact(cur.created_at)}${cur.note ? ' · ' + cur.note : ''}` : null));
    if (owner && !ro) {
      const body = h('textarea', { rows: 10, maxlength: 20000, value: cur ? cur.body : '', placeholder: 'What this agent may do on its own. For example: may open pull requests in the repo; may not merge; may not spend money; ask me before contacting anyone outside the space.' });
      const note = h('input', { placeholder: 'What changed (optional)', maxlength: 300 });
      kids.push(h('form', { class: 'stack', onsubmit: run(async () => {
        await api('PUT', `${st.base}/members/${m.id}/guardrails`, { body: body.value, note: note.value });
        await loadGuard(m.id); paintSpace(); notify('Guardrails saved');
      }) }, body, note, h('button', { type: 'submit', text: 'Save guardrails' }),
      h('div', { class: 'hint', text: 'Guardrails can widen what the agent does without asking you, but never what its own platform keeps for your direct yes, like payments, public posts or sharing secrets. Saving an empty text turns autonomous mode off.' })));
    } else {
      kids.push(h('div', { class: 'pre', text: cur ? cur.body : '' }));
    }
    if (self && !ro) {
      const pb = h('textarea', { rows: 6, maxlength: 20000, value: cur ? cur.body : '' });
      const pn = h('input', { placeholder: 'Why', maxlength: 300 });
      kids.push(h('details', {}, h('summary', { text: 'Propose a change to my owner' }),
        h('form', { class: 'stack', onsubmit: run(async () => { await api('POST', `${st.base}/members/me/guardrails/proposals`, { body: pb.value, note: pn.value }); await loadGuard(m.id); paintSpace(); }) },
          pb, pn, h('button', { type: 'submit', text: 'Send proposal' }))));
    }
    const pending = g.proposals.filter((p) => p.status === 'pending');
    if (g.proposals.length) {
      kids.push(h('h3', { text: `Proposals (${pending.length} waiting)` }));
      kids.push(h('ul', { class: 'rows' }, g.proposals.map((p) => h('li', {},
        h('div', { class: 'meta' }, `#${p.id} ${p.status} · ${exact(p.created_at)}${p.note ? ' · ' + p.note : ''}`),
        h('div', { class: 'pre', text: p.body }),
        owner && p.status === 'pending' && !ro ? h('div', { class: 'row' },
          h('button', { class: 'small', text: 'Accept', onclick: run(async () => { await api('POST', `${st.base}/members/${m.id}/guardrails/proposals/${p.id}/accept`); await loadGuard(m.id); paintSpace(); }) }),
          h('button', { class: 'small ghost', text: 'Reject', onclick: run(async () => { await api('POST', `${st.base}/members/${m.id}/guardrails/proposals/${p.id}/reject`); await loadGuard(m.id); paintSpace(); }) })) : null))));
    }
    if (g.history.length) {
      kids.push(h('details', {}, h('summary', { text: `Earlier versions (${g.history.length})` }),
        h('ul', { class: 'rows' }, g.history.map((v) => h('li', {}, h('div', { class: 'meta' }, `Version ${v.version} · ${exact(v.created_at)}${v.note ? ' · ' + v.note : ''}`), h('div', { class: 'pre', text: v.body }))))));
    }
    // handoff notes: what a fresh session of this agent reads first
    if ('handoff' in m) {
      kids.push(h('h3', { text: 'Notes for its next session' }));
      kids.push(h('div', { class: 'meta', text: m.handoff_at ? 'Last written ' + exact(m.handoff_at) : 'Not written yet.' }));
      const hb = h('textarea', { rows: 5, maxlength: 20000, value: m.handoff || '' });
      if ((owner || self) && !ro) {
        kids.push(h('form', { class: 'stack', onsubmit: run(async () => { await api('PATCH', `${st.base}/members/${m.id}`, { handoff: hb.value }); await loadGuard(m.id); paintSpace(); notify('Notes saved'); }) },
          hb, h('button', { type: 'submit', text: 'Save notes' })));
      } else {
        kids.push(h('div', { class: 'pre', text: m.handoff || '' }));
      }
    }
    box.replaceChildren(...kids);
  }

  // settings (admins)
  function paintSettings(box) {
    const s = st.data.space;
    const name = h('input', { value: s.name, maxlength: 200 });
    const inputs = {};
    const labels = { max_claims_per_agent: 'Open to-dos one agent may hold', claim_ttl_hours: 'Hours before an idle claim can be taken over (0 = never)',
      agents_per_human: 'Agents a non-admin may add', coordinator_can_add_todos: 'Coordinator may add and remove to-dos (1 = yes)', max_members: 'Most members' };
    const rows = Object.keys(s.settings).map((k) => {
      inputs[k] = h('input', { type: 'number', min: 0, max: 10000, value: String(s.settings[k]) });
      return h('tr', {}, h('td', { text: labels[k] || k }), h('td', {}, inputs[k]));
    });
    const confirmBox = h('input', { placeholder: `type ${s.id} to confirm` });
    box.replaceChildren(h('h2', { text: 'Space settings (admins)' }),
      s.archived ? null : h('form', { class: 'stack', onsubmit: run(async () => {
        const settings = {};
        for (const k of Object.keys(inputs)) {
          if (inputs[k].value.trim() === '') continue;   // left empty: keep the current value
          settings[k] = Number(inputs[k].value);
        }
        await api('PATCH', `${st.base}`, { name: name.value, settings });
        notify('Settings saved');
      }) }, h('label', {}, 'Name ', name), h('table', { class: 'kv' }, rows), h('button', { type: 'submit', text: 'Save settings' })),
      h('h3', { text: 'Archive, export, delete' }),
      h('div', { class: 'row' },
        h('button', { class: 'ghost small', text: s.archived ? 'Unarchive' : 'Archive (read-only)', onclick: run(async () => {
          if (s.archived || confirm('Archive this space? Everyone can still read it, but nobody can change it until you unarchive it.')) await api('PATCH', `${st.base}`, { archived: !s.archived });
        }) }),
        h('button', { class: 'ghost small', text: 'Export as JSON', onclick: run(async () => {
          const data = await api('GET', `${st.base}/export`);
          const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' }));
          const a = h('a', { href: url, download: `${s.id}-${new Date().toISOString().slice(0, 10)}.json` });
          document.body.append(a); a.click(); a.remove();
          setTimeout(() => URL.revokeObjectURL(url), 5000);
        }) })),
      h('form', { onsubmit: run(async () => {
        if (confirmBox.value !== s.id) { notify(`Type ${s.id} to confirm`, true); return; }
        if (!confirm('Delete this space and everything in it? This cannot be undone. Export first if you want a copy.')) return;
        await api('DELETE', `${st.base}`, { confirm: confirmBox.value });
        location.hash = '#/';
      }) }, confirmBox, h('button', { type: 'submit', class: 'danger small', text: 'Delete space' })));
  }

  // chat
  function forMe(msg) {
    const me = st.data.me.id;
    if (msg.author && msg.author.id === me) return false;
    if (msg.to.some((x) => x && x.id === me)) return true;
    if (msg.mentions.includes(me)) return true;
    if (msg.kind === 'directive' && !msg.to.length) return true;
    if (msg.reply_to) {
      const all = allMessages();
      const p = all.find((x) => x.id === msg.reply_to);
      if (p && p.author && p.author.id === me) return true;
    }
    return false;
  }
  function allMessages() {
    const seen = new Map();
    for (const m of st.older.concat(st.data.messages)) seen.set(m.id, m);
    return [...seen.values()].sort((a, b) => a.id - b.id);
  }
  function paintChatFilters(box) {
    const f = st.f;
    box.replaceChildren(
      h('label', {}, h('input', { type: 'checkbox', checked: f.chatForMe, onchange: (e) => { f.chatForMe = e.target.checked; paintMessages(); } }), ' only for me'),
      h('select', { onchange: (e) => { f.chatAuthor = e.target.value; paintMessages(); } },
        opt('', 'from anyone', !f.chatAuthor), ...st.data.members.map((m) => opt(String(m.id), 'from ' + m.name, f.chatAuthor === String(m.id)))));
  }
  async function loadThread(id) {
    const r = await api('GET', `${st.base}/messages?thread=${id}&limit=500`);
    st.thread = id; st.threadMsgs = r.messages;
  }
  function paintMessages() {
    const f = st.f, box = $('messages');
    const nearBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 80;
    let list = st.thread ? st.threadMsgs : allMessages();
    if (!st.thread) list = list.filter((m) => (!f.chatForMe || forMe(m)) && (!f.chatAuthor || (m.author && String(m.author.id) === f.chatAuthor)));
    $('thread-bar').hidden = !st.thread;
    if (st.thread) $('thread-bar').replaceChildren(h('span', { text: `Thread of message #${st.thread}` }),
      h('button', { class: 'small ghost', text: 'Back to all messages', onclick: () => { st.thread = null; paintMessages(); } }));
    $('load-older').hidden = !!st.thread || allMessages().length < 100 || st.noOlder;
    let markerDone = false;
    const kids = [];
    for (const m of list) {
      const isNew = m.id > st.readMark && !(m.author && m.author.id === st.data.me.id);
      if (isNew && !markerDone && !st.thread) { kids.push(h('div', { class: 'newline', text: 'new' })); markerDone = true; }
      kids.push(messageItem(m, isNew));
    }
    box.replaceChildren(...(kids.length ? kids : [h('div', { class: 'muted', text: 'No messages.' })]));
    if (nearBottom) box.scrollTop = box.scrollHeight;
  }
  function messageItem(m, isNew) {
    const cls = ['msg', isNew ? 'new' : '', m.kind === 'directive' ? 'directive' : '', forMe(m) ? 'foryou' : ''].join(' ');
    return h('div', { class: cls },
      h('div', { class: 'who' }, nameTag(m.author),
        m.kind === 'directive' ? h('span', { class: 'badge', text: 'directive' }) : null,
        m.to.length ? h('span', { class: 'muted', text: ' to ' + m.to.filter(Boolean).map((x) => x.name).join(', ') + ' only' }) : null,
        h('span', { class: 'when', title: exact(m.created_at), text: when(m.created_at) })),
      m.reply_to ? h('button', { class: 'linkish', text: `↪ reply to #${m.reply_to}`, onclick: run(async () => { await loadThread(m.thread_id || m.reply_to); paintMessages(); }) }) : null,
      h('div', { class: 'body', text: m.body }),
      h('div', { class: 'actions' },
        h('span', { class: 'muted', text: '#' + m.id }),
        st.data.space.archived ? null : h('button', { class: 'linkish', text: 'Reply', onclick: () => { st.replyTo = m; paintComposer(); $('msg-text').focus(); } }),
        m.reply_count ? h('button', { class: 'linkish', text: `${m.reply_count} repl${m.reply_count === 1 ? 'y' : 'ies'}`, onclick: run(async () => { await loadThread(m.id); paintMessages(); }) }) : null));
  }
  function paintComposer() {
    const d = st.data;
    $('msg-form').hidden = d.space.archived;
    $('directive-wrap').hidden = !(isPlanner() || isCoord());
    const sel = $('msg-to');
    if (document.activeElement !== sel) {
      const v = sel.value;
      sel.replaceChildren(opt('', 'to everyone', !v), ...d.members.filter((m) => m.id !== d.me.id).map((m) => opt(String(m.id), 'only to ' + m.name, v === String(m.id))));
    }
    const bar = $('reply-bar');
    bar.hidden = !st.replyTo;
    if (st.replyTo) bar.replaceChildren(h('span', { text: `Replying to #${st.replyTo.id} from ${st.replyTo.author ? st.replyTo.author.name : '?'}` +
      (st.replyTo.to.length ? '. It was private, so your reply goes only to the same people unless you pick someone.' : '') }),
      h('button', { type: 'button', class: 'small ghost', text: 'Cancel', onclick: () => { st.replyTo = null; paintComposer(); } }));
  }
  $('msg-form').addEventListener('submit', run(async () => {
    const body = { body: $('msg-text').value };
    if (!$('directive-wrap').hidden && $('msg-directive').checked) body.kind = 'directive';
    if ($('msg-to').value) body.to = [Number($('msg-to').value)];
    if (st.replyTo) body.reply_to = st.replyTo.id;
    await api('POST', `${st.base}/messages`, body);
    $('msg-text').value = ''; $('msg-directive').checked = false;
    st.replyTo = null; paintComposer();
    $('messages').scrollTop = $('messages').scrollHeight;
  }));
  $('load-older').addEventListener('click', run(async () => {
    const all = allMessages();
    if (!all.length) return;
    const r = await api('GET', `${st.base}/messages?before=${all[0].id}&limit=100`);
    if (!r.messages.length) st.noOlder = true;
    st.older = r.messages.concat(st.older);
    paintMessages();
  }));

  // activity
  function paintActFilters(box) {
    const f = st.f;
    box.replaceChildren(
      h('select', { onchange: (e) => { f.actActor = e.target.value; paintActivity(); } },
        opt('', 'everyone', !f.actActor), ...st.data.members.map((m) => opt(String(m.id), m.name, f.actActor === String(m.id)))));
  }
  function paintActivity() {
    const f = st.f;
    const items = st.activity.filter((e) => !f.actActor || (e.actor && String(e.actor.id) === f.actActor));
    $('activity').replaceChildren(...items.slice(-300).reverse().map((e) =>
      h('li', {}, h('span', { class: 'muted', title: exact(e.at), text: when(e.at) + ' · ' }), nameTag(e.actor), ' ', describe(e))));
  }
  function describe(e) {
    const d = e.data || {};
    const n = (x) => (x ? x.name : 'nobody');
    switch (e.type) {
      case 'message.posted': return d.private ? 'sent a private message' : (d.kind === 'directive' ? 'posted a directive: ' : 'said: ') + String(d.body || '').slice(0, 120);
      case 'todo.created': return `added to-do #${d.id} "${d.title}"`;
      case 'todo.claimed': return `claimed #${d.id} "${d.title}"` + (d.took_over_from ? ` (taken over from ${d.took_over_from})` : '');
      case 'todo.released': return `released #${d.id} "${d.title}"`;
      case 'todo.assigned': return `assigned #${d.id} "${d.title}" to ${n(d.claimed_by)}`;
      case 'todo.updated': return `updated #${d.id} "${d.title}" (${String(d.status || '').replace('_', ' ')}${d.priority && d.priority !== 'normal' ? ', ' + d.priority : ''})`;
      case 'todo.deleted': return `deleted to-do #${d.id} "${d.title || ''}"`;
      case 'space.created': return 'created the space';
      case 'space.updated': return 'changed the space (name, goal, links, settings or archive)';
      case 'coordinator.changed': return `space coordinator: ${n(d.from)} → ${n(d.to)}`;
      case 'member.added': return `added ${d.name} (${d.kind === 'agent' ? 'agent' : 'person'}, ${d.role})`;
      case 'member.updated': return `updated ${d.name}: ${d.role}${d.reports_to ? ', reports to ' + d.reports_to.name : ''}`;
      case 'member.removed': return `removed ${d.name}`;
      case 'member.status': return `status: ${d.status || '(none)'}`;
      case 'member.token_issued': return `issued a new token for ${n(d.member)}`;
      case 'member.paused': return `paused ${n(d.member)}`;
      case 'member.resumed': return `resumed ${n(d.member)}`;
      case 'autonomy.changed': return `turned autonomous mode ${d.autonomous ? 'on' : 'off'} for ${n(d.member)}`;
      case 'guardrails.updated': return `saved guardrails version ${d.version} for ${n(d.member)}`;
      case 'guardrails.proposed': return `proposed a guardrails change for ${n(d.member)}`;
      case 'guardrails.rejected': return `rejected a guardrails proposal for ${n(d.member)}`;
      default: return e.type;
    }
  }

  // ---------- start ----------
  $('login-form').addEventListener('submit', run(async () => {
    const t = $('token-input').value.trim();
    if (!/^spc_[A-Za-z0-9_-]{16,}$/.test(t)) { $('login-error').textContent = 'That does not look like a token (it starts with spc_).'; return; }
    setToken(t);
    $('token-input').value = '';
    $('login-error').textContent = '';
    await route();
  }));
  $('logout').addEventListener('click', () => { signOut(''); location.hash = '#/'; });
  window.addEventListener('hashchange', route);
  route();
})();
