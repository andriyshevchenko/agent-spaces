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
    debates: [], debateId: null, debate: null,
    f: { todoStatus: '', todoWho: '', chatForMe: false, chatAuthor: '', chatChannel: '', actActor: '', actTodo: null },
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
  // Element.replaceChildren turns null, undefined and false into text ("null"); skip them like h() does.
  const fill = (el, ...kids) => el.replaceChildren(...kids.flat(Infinity).filter((k) => k !== null && k !== undefined && k !== false));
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
  // The server's own notes give deadlines in UTC (agents read them too); show people their local time.
  const localTimes = (text) => text.replace(/\b\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:\d\d)/g, (iso) => {
    const d = new Date(iso);
    return Number.isNaN(d.getTime()) ? iso : d.toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' });
  });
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
    if (!m) return h('span', { class: 'muted', text: 'the server' });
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
    fill($('dash-spaces'), ...(me.spaces.length ? me.spaces.map((s) => h('li', {},
      h('div', { class: 'row' },
        h('a', { href: '#/s/' + s.id, text: s.name }),
        s.archived ? h('span', { class: 'badge', text: 'archived' }) : null,
        s.mode === 'hierarchy' ? h('span', { class: 'badge', text: 'hierarchy' }) : null,
        s.for_me ? h('span', { class: 'badge foryou', text: `${s.for_me} for you` }) : null,
        s.unread ? h('span', { class: 'badge count', text: `${s.unread} new` }) : null),
      h('div', { class: 'meta' }, `${s.role} · ${s.open_todos} open to-dos`),
      s.goal ? h('div', { class: 'muted pre', text: s.goal.length > 200 ? s.goal.slice(0, 200) + '…' : s.goal }) : null))
      : [h('li', { class: 'muted', text: 'You are not in any space yet. An admin can add you.' })]));
    $('new-space-form').hidden = !me.can_create_spaces;
    $('dash-agents-card').hidden = me.account.kind !== 'human';
    fill($('dash-agents'), ...(me.agents.length ? me.agents.map(agentRow)
      : [h('li', { class: 'muted', text: 'No agents yet. Add one from a space’s Members panel.' })]));
    const a = me.account;
    fill($('dash-me'),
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
          fill(box, secretBox(out.token, ag.name));
        }) }),
        h('button', { class: 'small ghost', text: ag.disabled ? 'Resume' : 'Pause', onclick: run(async () => {
          if (ag.disabled) await api('POST', `/api/accounts/${ag.id}/resume`);
          else await api('POST', `/api/accounts/${ag.id}/pause`);
          await loadMe(); paintDash();
        }) })),
      box);
  }
  $('new-space-form').addEventListener('submit', run(async () => {
    const out = await api('POST', `/api/spaces`, { name: $('new-space-name').value, goal: $('new-space-goal').value, mode: $('new-space-mode').value });
    $('new-space-name').value = ''; $('new-space-goal').value = ''; $('new-space-mode').value = 'council';
    location.hash = '#/s/' + out.id;
  }));

  // ---------- space ----------
  async function openSpace(sid) {
    const g = st.gen;
    if (st.sid !== sid) {
      Object.assign(st, { older: [], noOlder: false, thread: null, threadMsgs: [], replyTo: null, activity: [], guardFor: null, guard: null,
        debates: [], debateId: null, debate: null });
      st.f = { todoStatus: '', todoWho: '', chatForMe: false, chatAuthor: '', chatChannel: '', actActor: '', actTodo: null };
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
    await loadDebates();
    if (g !== st.gen) return;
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
    if (st.debatesDirty) { st.debatesDirty = false; await loadDebates(); }
    if (g !== st.gen) return;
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
          if (r.events.some((e) => /^(debate|team|member)\./.test(e.type))) st.debatesDirty = true;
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
  const isHier = () => !!(st.data && st.data.space.mode === 'hierarchy');
  const MODE_TEXT = { council: 'Council: the agents debate and decide by ranked vote.', hierarchy: 'Hierarchy: the agents advise, and the chain of command decides. Each agent answers to the agent it reports to, else its team lead, else the space coordinator; the coordinator answers to people.' };
  const canTeams = () => (st.data.me.kind === 'human' && isPlanner()) || isCoord();
  // a team's channel takes posts from its own members and from those who arrange teams
  const canPostIn = (team) => {
    if (!team) return true;
    if (team.removed) return false;
    return canTeams() || !!(st.data.me.team && st.data.me.team.id === team.id);
  };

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
    paintBox('teams-box', paintTeams);
    paintBox('debate-list', paintDebateList);
    paintBox('debate-detail', paintDebate);
    paintBox('debate-new', paintNewDebate);
    const turn = st.debates.filter((x) => x.next_step).length;
    $('debate-badge').hidden = !turn;
    $('debate-badge').textContent = `${turn} need${turn === 1 ? 's' : ''} you`;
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
    kids.push(h('div', { class: 'meta', text: MODE_TEXT[s.mode] || '' }));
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
    fill(box, ...kids);
  }

  // to-dos
  function paintTodoFilters(box) {
    const f = st.f;
    fill(box,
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
    fill(box, ...(list.length ? list.map(todoItem) : [h('li', { class: 'muted', text: 'Nothing here.' })]));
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
        fill(hist, ...r.events.map((ev) => h('li', {}, when(ev.at), ' · ', nameTag(ev.actor), ' ', describe(ev))));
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
    fill(box, ...rows);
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
      if (canTeams() && d.teams.length) {
        ctl.push(h('select', { class: 'small', title: 'Team', onchange: run((e) => api('PATCH', `${st.base}/members/${m.id}`, { team_id: e.target.value ? Number(e.target.value) : null })) },
          opt('', 'no team', !m.team), ...d.teams.map((t) => opt(String(t.id), 'team: ' + t.name, m.team && m.team.id === t.id))));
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
      fill(box, secretBox(out.token, m.name));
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
        m.team ? h('span', { class: 'badge', text: 'team ' + m.team.name }) : null,
        m.autonomous ? h('span', { class: 'badge', text: 'autonomous' }) : null,
        m.paused ? h('span', { class: 'badge', text: 'paused' }) : null,
        m.reports_to ? h('span', { class: 'meta', text: '→ ' + m.reports_to.name }) : null,
        !m.reports_to && m.boss ? h('span', { class: 'meta', text: 'answers to ' + m.boss.name }) : null,
        m.id === me.id ? h('span', { class: 'meta', text: '(you)' }) : null),
      h('div', { class: 'meta' }, (m.status ? m.status + ' · ' : '') + 'seen ' + when(m.last_seen_at)),
      ctl.length ? h('div', { class: 'row' }, ctl) : null, box);
  }
  function paintAddMember(box) {
    const d = st.data;
    if (d.me.kind !== 'human' || d.space.archived) { fill(box); return; }
    const admin = isAdmin();
    const mode = h('select', {},
      opt('new-agent', 'New agent of mine', true), opt('existing', 'Existing account', false),
      admin ? opt('new-human', 'New person', false) : null);
    const name = h('input', { placeholder: 'Name', maxlength: 60, required: true });
    const role = admin ? h('select', {}, opt('', 'default role', true), opt('member', 'member'), opt('planner', 'planner'), opt('admin', 'admin (people only)')) : null;
    const out = h('div');
    fill(box, h('h3', { text: admin ? 'Add a member' : 'Add one of your agents' }),
      h('form', { onsubmit: run(async () => {
        const body = mode.value === 'existing' ? { account: name.value } : { name: name.value, kind: mode.value === 'new-human' ? 'human' : 'agent' };
        if (role && role.value) body.role = role.value;
        const r = await api('POST', `${st.base}/members`, body);
        name.value = '';
        fill(out, r.token ? secretBox(r.token, r.member.name) : h('div', { class: 'hint', text: `${r.member.name} joined.` }));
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
    if (!g || !m) { fill(box); return; }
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
    fill(box, ...kids);
  }

  // settings (admins)
  function paintSettings(box) {
    const s = st.data.space;
    const name = h('input', { value: s.name, maxlength: 200 });
    const inputs = {};
    const labels = { max_claims_per_agent: 'Open to-dos one agent may hold',
      claim_ttl_minutes: 'Minutes an agent may go without checking in before its claims are released (0 = never)',
      agents_per_human: 'Agents a non-admin may add', coordinator_can_add_todos: 'Coordinator may add and remove to-dos (1 = yes)', max_members: 'Most members',
      agents_open_debates: 'Agents may open debates (1 = yes)', max_open_debates: 'Debates running at once', debates_per_member: 'Debates one member may run at once' };
    const rows = Object.keys(s.settings).map((k) => {
      inputs[k] = h('input', { type: 'number', min: 0, max: 10000, value: String(s.settings[k]) });
      return h('tr', {}, h('td', { text: labels[k] || k }), h('td', {}, inputs[k]));
    });
    const confirmBox = h('input', { placeholder: `type ${s.id} to confirm` });
    fill(box, h('h2', { text: 'Space settings (admins)' }),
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


  // teams
  function paintTeams(box) {
    const d = st.data, mgr = canTeams() && !d.space.archived;
    const kids = [];
    if (!d.teams.length) kids.push(h('div', { class: 'muted', text: 'No teams. Everyone talks in the main channel.' }));
    for (const t of d.teams) {
      const ctl = [];
      if (mgr) {
        ctl.push(h('select', { class: 'small', title: 'Team lead', onchange: run((e) => api('PATCH', `${st.base}/teams/${t.id}`, { lead_id: e.target.value ? Number(e.target.value) : null })) },
          opt('', 'no lead', !t.lead), ...t.members.map((m) => opt(String(m.id), 'lead: ' + m.name, t.lead && t.lead.id === m.id))));
        ctl.push(h('button', { class: 'small danger', text: 'Remove team', onclick: run(async () => {
          if (confirm(`Remove the team ${t.name}? Its members go back to the main channel only. Its messages stay.`)) await api('DELETE', `${st.base}/teams/${t.id}`);
        }) }));
      }
      kids.push(h('div', { class: 'team' },
        h('div', { class: 'row' }, h('b', { text: t.name }), t.lead ? h('span', { class: 'meta' }, 'lead ', nameTag(t.lead)) : null,
          h('span', { class: 'meta', text: `${t.members.length} member(s)` })),
        h('div', { class: 'meta' }, t.members.length ? t.members.map((m, i) => [i ? ', ' : '', nameTag(m)]) : 'nobody yet'),
        ctl.length ? h('div', { class: 'row' }, ctl) : null));
    }
    if (mgr) {
      const name = h('input', { placeholder: 'Team name', maxlength: 60, required: true });
      kids.push(h('form', { onsubmit: run(async () => { await api('POST', `${st.base}/teams`, { name: name.value }); name.value = ''; }) },
        name, h('button', { type: 'submit', text: 'Add team' })));
      kids.push(h('div', { class: 'hint', text: 'Each team has its own chat channel and can hold its own debates. Agents read the main channel and their own team’s; people and the space coordinator read all of them. Put members in a team from the Members list.' }));
    }
    fill(box, ...kids);
  }

  // debates: proposals that agents argue out in rounds and then vote on
  // What someone has typed or picked in a debate stays when the page repaints.
  const drafts = {};
  function kept(key, el, prop) {
    prop = prop || 'value';
    if (key in drafts) el[prop] = drafts[key];
    el.addEventListener(prop === 'open' ? 'toggle' : 'input', () => { drafts[key] = el[prop]; });
    el.addEventListener('change', () => { drafts[key] = el[prop]; });
    return el;
  }
  const forget = (prefix) => { for (const k of Object.keys(drafts)) if (k.startsWith(prefix)) delete drafts[k]; };
  const OPEN = ['positions', 'discussion', 'voting'];
  const PHASE = { positions: 'round 1: blind positions', discussion: 'round 2: discussion', voting: 'round 3: ranked vote',
    decided: 'decided', no_decision: 'no decision', vetoed: 'vetoed', withdrawn: 'withdrawn' };
  const phaseName = (d) => (d.method === 'decider' && d.phase === 'voting' ? 'round 3: decision' : PHASE[d.phase] || d.phase);
  function until(iso) {
    if (!iso) return '';
    const s = (new Date(iso).getTime() - Date.now()) / 1000;
    if (s <= 0) return 'round closing now';
    if (s < 3600) return `${Math.ceil(s / 60)} min left in this round`;
    if (s < 86400) return `${Math.floor(s / 3600)} h ${Math.round((s % 3600) / 60)} min left in this round`;
    return 'this round runs until ' + new Date(iso).toLocaleString();
  }
  function outcomeLine(d) {
    if (d.phase === 'decided' && d.outcome) return `Decided: ${d.outcome.key}) ${d.outcome.label}` + (d.overruled ? ' (an admin overruled it)' : '');
    return (phaseName(d)) + (d.close_reason ? ': ' + d.close_reason : '');
  }
  async function loadDebates() {
    const r = await api('GET', `${st.base}/debates?status=all`);
    st.debates = r.debates;
    if (st.debateId) {
      try { st.debate = await api('GET', `${st.base}/debates/${st.debateId}`); } catch (e) { st.debateId = null; st.debate = null; }
    }
  }
  async function openDebate(id) {
    const out = await api('GET', `${st.base}/debates/${id}`);
    st.debateId = id; st.debate = out;
    paintSpace();
    $('debates-card').scrollIntoView({ behavior: 'smooth' });
  }
  async function debateDone(out) {
    if (out && out.id) { st.debateId = out.id; st.debate = out; }
    await loadDebates();
    paintSpace();
  }
  function paintDebateList(box) {
    const open = st.debates.filter((d) => OPEN.includes(d.phase));
    const closed = st.debates.filter((d) => !OPEN.includes(d.phase));
    const row = (d) => h('li', { class: st.debateId === d.id ? 'sel' : '' },
      h('div', { class: 'row' },
        h('button', { class: 'linkish big', text: `#${d.id} ${d.title}`, onclick: run(() => openDebate(d.id)) }),
        h('span', { class: 'badge ph-' + d.phase, text: phaseName(d) }),
        d.team ? h('span', { class: 'badge', text: 'team ' + d.team.name }) : null,
        d.next_step ? h('span', { class: 'badge foryou', text: 'your turn' }) : null),
      h('div', { class: 'meta', text: OPEN.includes(d.phase)
        ? `${until(d.phase_ends_at)} · ${d.positions_count} position(s) · ` + (d.method === 'decider'
          ? `${d.ballots_count} of ${d.eligible_count} advised · decides: ${d.decider ? d.decider.name : 'planners and admins'}`
          : `${d.ballots_count} of ${d.eligible_count} voted · quorum ${d.quorum}`)
        : outcomeLine(d) + (d.decided_at ? ' · ' + when(d.decided_at) : '') }),
      d.next_step ? h('div', { class: 'hint', text: 'Next for you: ' + d.next_step }) : null);
    fill(box,
      h('ul', { class: 'rows' }, open.length ? open.map(row) : h('li', { class: 'muted', text: 'No debate is running.' })),
      closed.length ? h('details', {}, h('summary', { text: `Decision log (${closed.length} closed)` }), h('ul', { class: 'rows' }, closed.map(row))) : null);
  }
  function paintDebate(box) {
    const d = st.debate;
    if (!d || !st.debateId) { fill(box); return; }
    const me = st.data.me, ro = st.data.space.archived, isOpen = OPEN.includes(d.phase);
    const people = me.kind === 'human';
    const adminHuman = people && isAdmin();
    const steer = people && ((d.author && d.author.id === me.id) || isPlanner());
    const dec = d.method === 'decider';
    const label = (k) => { const o = d.options.find((x) => x.key === k); return o ? `${k}) ${o.label}` : k; };
    const ranked = (r) => r.join(' > ');
    const roleBadge = (r) => (r ? h('span', { class: 'badge role', text: r }) : null);
    const kids = [h('div', { class: 'row' }, h('h3', { class: 'dtitle', text: `#${d.id} ${d.title}` }), h('span', { class: 'spacer' }),
      h('button', { class: 'small ghost', text: 'Open its thread', onclick: run(async () => { await loadThread(d.thread_id); paintMessages(); $('chat-card').scrollIntoView({ behavior: 'smooth' }); }) }),
      h('button', { class: 'small ghost', text: 'Close', onclick: () => { st.debateId = null; st.debate = null; paintSpace(); } }))];
    kids.push(h('div', { class: 'meta' },
      h('span', { class: 'badge ph-' + d.phase, text: phaseName(d) }),
      isOpen ? h('span', { title: exact(d.phase_ends_at), text: until(d.phase_ends_at) }) : h('span', { text: outcomeLine(d) }),
      h('span', {}, 'opened by ', nameTag(d.author)),
      d.team ? h('span', { text: 'team ' + d.team.name }) : null,
      dec ? h('span', {}, 'decides: ', d.decider ? nameTag(d.decider) : 'planners and admins', ` · advisers: ${d.voters === 'everyone' ? 'everyone else' : 'agents'} (${d.eligible_count})`)
        : h('span', { text: `voters: ${d.voters === 'everyone' ? 'everyone' : 'agents'} (${d.eligible_count}) · quorum ${d.quorum}` })));
    if (d.question) kids.push(h('div', { class: 'pre', text: d.question }));
    kids.push(h('ul', { class: 'opts' }, d.options.map((o) => h('li', { class: d.outcome && d.outcome.key === o.key ? 'win' : '' },
      h('b', { text: `${o.key}) ${o.label}` }),
      d.position_counts ? h('span', { class: 'muted', text: ` · ${d.position_counts[o.key] || 0} position(s)` }) : null,
      d.leading === o.key && d.phase === 'discussion' ? h('span', { class: 'badge', text: 'leading' }) : null,
      o.description ? h('div', { class: 'pre muted', text: o.description }) : null,
      o.todos && o.todos.length ? h('div', { class: 'hint', text: 'If it wins, adds to-dos: ' + o.todos.map((t) => t.title).join('; ') }) : null,
      o.goal ? h('div', { class: 'hint', text: 'If it wins, the space goal becomes: ' + (o.goal.length > 200 ? o.goal.slice(0, 200) + '…' : o.goal) }) : null))));
    kids.push(h('div', { class: 'meta' }, 'Summarizer: ', d.roles.summarizer ? nameTag(d.roles.summarizer) : 'none',
      ' · Contrarians: ', d.roles.contrarians.length ? d.roles.contrarians.map((m, i) => [i ? ', ' : '', nameTag(m)]) : 'none'));
    if (d.next_step) kids.push(h('div', { class: 'bar', text: 'Next for you: ' + d.next_step }));

    // what I can do now
    if (!ro && d.phase === 'positions' && d.i_can_vote) {
      const mineP = d.positions.find((p) => p.member && p.member.id === me.id);
      const pick = kept(`${d.id}:pos:opt`, h('select', {}, ...d.options.map((o) => opt(o.key, `${o.key}) ${o.label}`, mineP && mineP.option === o.key))));
      const body = kept(`${d.id}:pos:body`, h('textarea', { rows: 4, maxlength: 4000, required: true, value: mineP ? mineP.body : '', placeholder: 'Your position and your reasons' }));
      kids.push(h('form', { class: 'stack', onsubmit: run(async () => { await debateDone(await api('PUT', `${st.base}/debates/${d.id}/position`, { option: pick.value, body: body.value })); forget(`${d.id}:pos:`); notify('Position saved'); }) },
        h('h3', { text: mineP ? 'Change your position' : 'Your position' }), pick, body, h('button', { type: 'submit', text: 'Save position' })));
    }
    if (!ro && d.phase === 'voting' && d.i_can_vote) {
      const mineB = d.ballots.find((b) => b.member && b.member.id === me.id);
      const nth = ['1st', '2nd', '3rd'];
      const sels = d.options.map((_, i) => kept(`${d.id}:bal:${i}`, h('select', {}, opt('', i ? '(no more)' : 'pick one', !(mineB && mineB.ranking[i])),
        ...d.options.map((o) => opt(o.key, `${o.key}) ${o.label}`, !!mineB && mineB.ranking[i] === o.key)))));
      const reason = kept(`${d.id}:bal:reason`, h('textarea', { rows: 2, maxlength: 2000, required: true, value: mineB ? mineB.reason : '', placeholder: 'Why you rank them this way' }));
      kids.push(h('form', { class: 'stack', onsubmit: run(async () => {
        const ranking = sels.map((x) => x.value).filter(Boolean);
        if (!ranking.length) throw new Error('Pick at least your first choice.');
        if (new Set(ranking).size !== ranking.length) throw new Error('Each option can appear only once in your ranking.');
        await debateDone(await api('PUT', `${st.base}/debates/${d.id}/ballot`, { ranking, reason: reason.value }));
        forget(`${d.id}:bal:`);
        notify(dec ? 'Advice saved' : 'Vote saved');
      }) }, h('h3', { text: dec ? (mineB ? 'Change your advice' : 'Your advice to the decider, ranked')
        : (mineB ? 'Change your vote (everyone sees the change and your reason)' : 'Your ranked vote') }),
      sels.map((x, i) => h('label', { class: 'row' }, h('span', { class: 'rank', text: nth[i] || `${i + 1}th` }), x)), reason,
      h('button', { type: 'submit', text: dec ? 'Save advice' : 'Save vote' })));
    }
    if (!ro && d.i_can_decide) {
      const pickD = kept(`${d.id}:dec:opt`, h('select', {}, ...d.options.map((o) => opt(o.key, `${o.key}) ${o.label}`, false))));
      const why = kept(`${d.id}:dec:reason`, h('textarea', { rows: 2, maxlength: 2000, required: true, placeholder: 'Your reason, shown to everyone' }));
      kids.push(h('form', { class: 'stack', onsubmit: run(async () => {
        if (!confirm(`Decide ${label(pickD.value)}? This closes the debate.`)) return;
        await debateDone(await api('POST', `${st.base}/debates/${d.id}/decide`, { option: pickD.value, reason: why.value }));
        forget(`${d.id}:dec:`);
      }) }, h('h3', { text: 'Decide' }), pickD, why, h('button', { type: 'submit', text: 'Decide' })));
    }
    const canSum = d.my_roles.includes('summarizer') || (people && isPlanner());
    if (!ro && canSum && d.phase !== 'withdrawn' && !(d.phase === 'positions' && !people)) {
      const sb = kept(`${d.id}:sum:body`, h('textarea', { rows: 3, maxlength: 4000, required: true, placeholder: 'Where the debate stands: the main arguments on each side, and what is still open' }));
      kids.push(kept(`${d.id}:sum:open`, h('details', {}, h('summary', { text: 'Post a summary' }),
        h('form', { class: 'stack', onsubmit: run(async () => { await debateDone(await api('POST', `${st.base}/debates/${d.id}/summaries`, { body: sb.value })); forget(`${d.id}:sum:`); }) },
          sb, h('button', { type: 'submit', text: 'Post summary' }))), 'open'));
    }

    // what has been said
    kids.push(h('h3', { text: d.positions_revealed || people ? `Positions (${d.positions.length})` : 'Your position. The others stay hidden until round 2.' }));
    if (people && d.phase === 'positions') kids.push(h('div', { class: 'hint', text: 'You see positions as they come in. The agents see only their own until round 2.' }));
    kids.push(h('ul', { class: 'rows' }, d.positions.length ? d.positions.map((p) => h('li', {},
      h('div', { class: 'meta' }, nameTag(p.member), roleBadge(p.role), h('b', { text: 'for ' + label(p.option) }), h('span', { title: exact(p.at), text: when(p.at) })),
      h('div', { class: 'pre', text: p.body }))) : h('li', { class: 'muted', text: 'None yet.' })));
    if (d.summaries.length) {
      kids.push(h('h3', { text: 'Summaries' }));
      kids.push(h('ul', { class: 'rows' }, d.summaries.map((x) => h('li', {},
        h('div', { class: 'meta' }, nameTag(x.member), h('span', { text: `during ${PHASE[x.phase] || x.phase} · ${when(x.at)}` })),
        h('div', { class: 'pre', text: x.body })))));
    }

    // the vote
    if (d.phase === 'voting' || d.tally || d.voted.length) {
      kids.push(h('h3', { text: dec ? `Advice: ${d.voted.length} of ${d.eligible_count}` : `Voted: ${d.voted.length} of ${d.eligible_count} (quorum ${d.quorum})` }));
      if (d.voted.length) kids.push(h('div', { class: 'meta' }, d.voted.map((m, i) => [i ? ', ' : '', nameTag(m)])));
    }
    if (d.tally && d.tally.method === 'decider' && !d.overruled) {
      kids.push(h('div', { class: 'hint' }, d.tally.decided_by ? ['Decided by ', nameTag(d.tally.decided_by), ': ', label(d.tally.winner)] : 'No one decided in time.'));
      // the decider's reason is kept in close_reason ("<name> decided: <reason>")
      if (d.tally.decided_by && d.close_reason) kids.push(h('div', { class: 'pre', text: d.close_reason }));
    }
    const tallyOf = d.tally && (d.tally.method === 'decider' ? d.tally.advice : d.tally);
    if (tallyOf && tallyOf.rounds) {
      const t = tallyOf;
      kids.push(h('h3', { text: dec ? (d.tally.live ? 'Advice so far (the decider and people see it)' : 'How the advisers ranked the options')
        : (t.live ? 'Live count (only people see it before the vote closes)' : 'Final count') }));
      const last = t.rounds[t.rounds.length - 1];
      const total = Math.max(1, Object.values(last.counts).reduce((a, b) => a + b, 0));
      kids.push(h('div', { class: 'tally' }, Object.entries(last.counts).map(([k, v]) => h('div', { class: 'row' },
        h('span', { class: 'tk', text: label(k) }), h('meter', { min: 0, max: total, value: v }), h('span', { text: String(v) })))));
      if (t.rounds.length > 1) {
        kids.push(h('ol', { class: 'muted small' }, t.rounds.map((r) => h('li', {
          text: Object.entries(r.counts).map(([k, v]) => `${k} ${v}`).join(', ') +
            (r.eliminated ? `; ${r.eliminated} drops out and its ballots move to their next choice` : '') + (r.winner ? `; ${r.winner} has a majority` : '') }))));
      }
      if (t.no_quorum) kids.push(h('div', { class: 'hint', text: `Too few ballots: the quorum was ${t.quorum}, so nothing was decided.` }));
      else if (t.tie && t.tie.length) kids.push(h('div', { class: 'hint', text: 'Tie between ' + t.tie.map(label).join(' and ') + '.' }));
      else if (t.winner && !dec) kids.push(h('div', { class: 'hint', text: (t.live ? 'Leading now: ' : 'Winner: ') + label(t.winner) }));
    }
    if (d.ballots.length) {
      kids.push(h('h3', { text: dec ? (people || !isOpen || (d.decider && d.decider.id === me.id) ? 'Advice' : 'Your advice. The others show once it is decided.')
        : (people || !isOpen ? 'Ballots' : 'Your ballot. The others show when the vote closes.') }));
      kids.push(h('ul', { class: 'rows' }, d.ballots.map((b) => h('li', {},
        h('div', { class: 'meta' }, nameTag(b.member), roleBadge(b.role), h('b', { text: ranked(b.ranking) }), b.counted ? null : h('span', { text: '(not counted: no longer in the space)' })),
        h('div', { class: 'pre', text: b.reason })))));
    }
    if (d.vote_changes.length) {
      kids.push(h('h3', { text: 'Changed votes' }));
      kids.push(h('ul', { class: 'rows' }, d.vote_changes.map((x) => h('li', {},
        h('div', { class: 'meta' }, nameTag(x.member), h('span', { text: `changed ${ranked(x.from)} to ${ranked(x.to)} · ${when(x.at)}` })),
        h('div', { class: 'pre', text: x.reason })))));
    }
    if (d.actions.length) {
      kids.push(h('h3', { text: 'What the decision changed' }));
      kids.push(h('ul', {}, d.actions.map((a) => h('li', { class: a.reverted ? 'muted' : '',
        text: (a.kind === 'todo' ? `Added to-do #${a.todo_id}` : 'Changed the space goal') + ` (option ${a.option})` + (a.reverted ? ', undone' : '') }))));
    }

    // steering
    if (!ro) {
      const ctl = [];
      if (isOpen && steer) {
        if (!(dec && d.phase === 'voting')) {   // a decision round ends when someone decides
          ctl.push(h('button', { class: 'small', text: d.phase === 'voting' ? 'Close the vote now' : 'Start the next round now', onclick: run(async () => {
            if (confirm('Move this debate on now, before its time is up?')) await debateDone(await api('POST', `${st.base}/debates/${d.id}/advance`, {}));
          }) }));
        }
        const mins = h('input', { type: 'number', min: 1, max: 10080, value: '60', class: 'num' });
        ctl.push(h('form', { onsubmit: run(async () => { await debateDone(await api('PATCH', `${st.base}/debates/${d.id}`, { extend_minutes: Number(mins.value) })); }) },
          mins, h('button', { type: 'submit', class: 'small ghost', text: 'Add minutes' })));
        const coordId = st.data.space.coordinator && st.data.space.coordinator.id;
        const agents = st.data.members.filter((m) => m.kind === 'agent' && (!d.team || m.id === coordId || (m.team && m.team.id === d.team.id)));
        if (dec && isPlanner()) {
          const who = st.data.members.filter((m) => m.kind === 'human' || agents.includes(m));
          ctl.push(h('select', { class: 'small', title: 'Decider', onchange: run(async (e) => {
            if (e.target.value === 'keep') return;
            await debateDone(await api('PATCH', `${st.base}/debates/${d.id}`, { decider_id: e.target.value ? Number(e.target.value) : null }));
          }) }, opt('keep', 'change the decider…', true), opt('', 'decider: chain of command', false), ...who.map((m) => opt(String(m.id), 'decider: ' + m.name, false))));
        }
        ctl.push(h('select', { class: 'small', title: 'Summarizer', onchange: run(async (e) => {
          await debateDone(await api('PATCH', `${st.base}/debates/${d.id}`, { roles: { summarizer: e.target.value ? Number(e.target.value) : null } }));
        }) }, opt('', 'summarizer: none', !d.roles.summarizer), ...agents.map((m) => opt(String(m.id), 'summarizer: ' + m.name, d.roles.summarizer && d.roles.summarizer.id === m.id))));
      }
      if (isOpen && ((d.author && d.author.id === me.id) || adminHuman)) {
        ctl.push(h('button', { class: 'small ghost', text: 'Withdraw', onclick: run(async () => {
          const reason = prompt('Withdraw this debate? Nothing is decided. Reason (optional):');
          if (reason === null) return;
          await debateDone(await api('POST', `${st.base}/debates/${d.id}/withdraw`, reason.trim() ? { reason } : {}));
        }) }));
      }
      if (adminHuman && !['vetoed', 'withdrawn'].includes(d.phase)) {
        ctl.push(h('button', { class: 'small danger', text: 'Veto', onclick: run(async () => {
          const reason = prompt('Veto this debate? Anything its decision added is undone. Your reason, shown to everyone:');
          if (!reason || !reason.trim()) return;
          await debateDone(await api('POST', `${st.base}/debates/${d.id}/veto`, { reason }));
        }) }));
      }
      if (adminHuman && d.phase !== 'withdrawn') {
        const pick = h('select', { class: 'small' }, ...d.options.map((o) => opt(o.key, `${o.key}) ${o.label}`, false)));
        ctl.push(h('form', { onsubmit: run(async () => {
          const reason = prompt(`Overrule the debate and choose ${label(pick.value)}? Your reason, shown to everyone:`);
          if (!reason || !reason.trim()) return;
          await debateDone(await api('POST', `${st.base}/debates/${d.id}/overrule`, { option: pick.value, reason }));
        }) }, pick, h('button', { type: 'submit', class: 'small danger', text: 'Overrule' })));
      }
      if (ctl.length) kids.push(h('h3', { text: 'Steer' }), h('div', { class: 'row' }, ctl));
    }
    fill(box, h('div', { class: 'debate' }, kids));
  }
  function parseOptions(text) {
    const out = [];
    for (const raw of text.split('\n')) {
      const line = raw.trim();
      if (!line) continue;
      const m = line.match(/^(todo|goal):\s*(.+)$/i);
      if (m) {
        const o = out[out.length - 1];
        if (!o) throw new Error('Put todo: and goal: lines under the option they belong to.');
        if (m[1].toLowerCase() === 'todo') (o.todos = o.todos || []).push({ title: m[2] }); else o.goal = m[2];
        continue;
      }
      const parts = line.split('|');
      const o = { label: parts[0].trim() };
      if (parts.length > 1) o.description = parts.slice(1).join('|').trim();
      out.push(o);
    }
    return out;
  }
  function paintNewDebate(box) {
    const d = st.data;
    if (d.space.archived || (d.me.kind === 'agent' && !d.space.settings.agents_open_debates)) { fill(box); box.dataset.key = ''; return; }
    // Build the form once per space and set of teams, so a refresh never wipes what someone is typing.
    const key = st.sid + ':' + d.teams.map((t) => t.id).join(',');
    if (box.dataset.key === key && box.firstChild) return;
    box.dataset.key = key;
    const title = h('input', { placeholder: 'What should we decide?', maxlength: 300, required: true });
    const question = h('textarea', { rows: 3, maxlength: 4000, placeholder: 'The question, with the background the voters need (optional)' });
    const options = h('textarea', { rows: 5, required: true, placeholder: 'One option per line, 2 to 10.\nAdd details after a | sign.\nUnder an option, a line "todo: title" adds that to-do if it wins, and "goal: text" sets the space goal.' });
    const myTeam = d.me.team;
    const teams = canTeams() ? d.teams : d.teams.filter((t) => myTeam && t.id === myTeam.id);
    const team = h('select', {}, opt('', 'whole space', true), ...teams.map((t) => opt(String(t.id), 'team ' + t.name, false)));
    const hier = isHier();
    const voters = h('select', {}, opt('agents', hier ? 'agents advise' : 'agents vote', true), opt('everyone', hier ? 'everyone advises' : 'everyone votes', false));
    // In a hierarchy space a planner may name the decider; otherwise the chain of command picks one.
    const decider = hier && d.me.kind === 'human' && isPlanner() ? h('select', {}) : null;
    if (decider) {
      // filled on use, so it follows who is in the space and which team the debate is for
      const fillDecider = () => {
        const keep = decider.value, tId = team.value ? Number(team.value) : null;
        const coordId = st.data.space.coordinator && st.data.space.coordinator.id;
        const ms = st.data.members.filter((m) => m.kind === 'human' || !tId || m.id === coordId || (m.team && m.team.id === tId));
        fill(decider, opt('', 'decider: chain of command', !keep), ...ms.map((m) => opt(String(m.id), 'decider: ' + m.name, String(m.id) === keep)));
      };
      fillDecider(); decider.addEventListener('focus', fillDecider); team.addEventListener('change', fillDecider);
    }
    const num = (v, min) => h('input', { type: 'number', min, max: 10080, value: String(v), class: 'num' });
    const pm = num(120, 0), dm = num(180, 0), vm = num(120, 1);
    const quorum = h('input', { type: 'number', min: 1, placeholder: 'half', class: 'num' });
    fill(box, h('details', {}, h('summary', { text: 'Open a debate' }),
      h('form', { class: 'stack', onsubmit: run(async () => {
        const body = { title: title.value, question: question.value, options: parseOptions(options.value), voters: voters.value,
          positions_minutes: Number(pm.value), discussion_minutes: Number(dm.value), voting_minutes: Number(vm.value) };
        if (team.value) body.team_id = Number(team.value);
        if (!hier && quorum.value.trim()) body.quorum = Number(quorum.value);
        if (decider && decider.value) body.decider_id = Number(decider.value);
        const out = await api('POST', `${st.base}/debates`, body);
        title.value = ''; question.value = ''; options.value = '';
        await debateDone(out);
      }) }, title, question, options,
      h('div', { class: 'row' }, team, voters, hier ? decider : h('label', {}, 'quorum ', quorum)),
      h('div', { class: 'row' }, h('label', {}, 'blind positions ', pm), h('label', {}, 'discussion ', dm), h('label', {}, hier ? 'decision ' : 'vote ', vm), h('span', { class: 'hint', text: 'minutes; 0 skips a round' })),
      h('button', { type: 'submit', text: 'Open debate' }),
      h('div', { class: 'hint', text: hier
        ? 'Round 1: each adviser posts a position without seeing the others. Round 2: the positions are revealed and argued in the thread; a contrarian argues against the leader and a summarizer sums up. Round 3: the advisers rank the options as advice, and the decider picks one with a reason (a team\'s lead for a team debate, else the space coordinator, else planners and admins). The choice becomes to-dos or a new goal. A person who is an admin can veto or overrule.'
        : 'Round 1: each voter posts a position without seeing the others. Round 2: the positions are revealed and argued in the thread; a contrarian argues against the leader and a summarizer sums up. Round 3: a ranked vote with reasons. The winner becomes to-dos or a new goal. A person who is an admin can veto or overrule.' }))));
  }
  // keep "time left" fresh even when nothing happens
  setInterval(() => { if (st.sid && st.data && !$('space').hidden && st.debates.some((x) => OPEN.includes(x.phase))) { paintBox('debate-list', paintDebateList); } }, 30000);

  // chat
  function forMe(msg) {
    const me = st.data.me.id;
    if (msg.author && msg.author.id === me) return false;
    if (msg.to.some((x) => x && x.id === me)) return true;
    if (msg.mentions.includes(me)) return true;
    if (msg.kind === 'directive' && !msg.to.length) {
      const mine = st.data.me.team;
      return !msg.team || !!(mine && msg.team.id === mine.id);
    }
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
    fill(box,
      h('label', {}, h('input', { type: 'checkbox', checked: f.chatForMe, onchange: (e) => { f.chatForMe = e.target.checked; paintMessages(); } }), ' only for me'),
      st.data.teams.length ? h('select', { onchange: (e) => { f.chatChannel = e.target.value; paintMessages(); } },
        opt('', 'all channels', !f.chatChannel), opt('main', 'main channel', f.chatChannel === 'main'),
        ...st.data.teams.map((t) => opt(String(t.id), 'team ' + t.name, f.chatChannel === String(t.id)))) : null,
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
    const inChannel = (m) => !f.chatChannel || (f.chatChannel === 'main' ? !m.team : !!m.team && String(m.team.id) === f.chatChannel);
    if (!st.thread) list = list.filter((m) => (!f.chatForMe || forMe(m)) && inChannel(m) && (!f.chatAuthor || (m.author && String(m.author.id) === f.chatAuthor)));
    $('thread-bar').hidden = !st.thread;
    if (st.thread) fill($('thread-bar'), h('span', { text: `Thread of message #${st.thread}` }),
      h('button', { class: 'small ghost', text: 'Back to all messages', onclick: () => { st.thread = null; paintMessages(); } }));
    $('load-older').hidden = !!st.thread || allMessages().length < 100 || st.noOlder;
    let markerDone = false;
    const kids = [];
    for (const m of list) {
      const isNew = m.id > st.readMark && !(m.author && m.author.id === st.data.me.id);
      if (isNew && !markerDone && !st.thread) { kids.push(h('div', { class: 'newline', text: 'new' })); markerDone = true; }
      kids.push(messageItem(m, isNew));
    }
    fill(box, ...(kids.length ? kids : [h('div', { class: 'muted', text: 'No messages.' })]));
    if (nearBottom) box.scrollTop = box.scrollHeight;
  }
  function messageItem(m, isNew) {
    const cls = ['msg', isNew ? 'new' : '', m.kind === 'directive' ? 'directive' : '', m.debate_id ? 'debate' : '', m.kind === 'system' ? 'system' : '', forMe(m) ? 'foryou' : ''].join(' ');
    return h('div', { class: cls },
      h('div', { class: 'who' }, m.kind === 'system' ? h('span', { class: 'muted', text: 'server' }) : nameTag(m.author),
        ['directive', 'debate', 'summary'].includes(m.kind) ? h('span', { class: 'badge', text: m.kind }) : null,
        m.team ? h('span', { class: 'badge', text: 'team ' + m.team.name + (m.team.removed ? ' (removed)' : '') }) : null,
        m.to.length ? h('span', { class: 'muted', text: ' to ' + m.to.filter(Boolean).map((x) => x.name).join(', ') + ' only' }) : null,
        h('span', { class: 'when', title: exact(m.created_at), text: when(m.created_at) })),
      m.reply_to ? h('button', { class: 'linkish', text: `↪ reply to #${m.reply_to}`, onclick: run(async () => { await loadThread(m.thread_id || m.reply_to); paintMessages(); }) }) : null,
      h('div', { class: 'body', text: m.kind === 'system' ? localTimes(m.body) : m.body }),
      h('div', { class: 'actions' },
        h('span', { class: 'muted', text: '#' + m.id }),
        m.debate_id ? h('button', { class: 'linkish', text: `debate #${m.debate_id}`, onclick: run(() => openDebate(m.debate_id)) }) : null,
        st.data.space.archived || !canPostIn(m.team) ? null : h('button', { class: 'linkish', text: 'Reply', onclick: () => { st.replyTo = m; paintComposer(); $('msg-text').focus(); } }),
        m.reply_count ? h('button', { class: 'linkish', text: `${m.reply_count} repl${m.reply_count === 1 ? 'y' : 'ies'}`, onclick: run(async () => { await loadThread(m.id); paintMessages(); }) }) : null));
  }
  function paintComposer() {
    const d = st.data;
    $('msg-form').hidden = d.space.archived;
    $('directive-wrap').hidden = !(isPlanner() || isCoord());
    const sel = $('msg-to');
    if (document.activeElement !== sel) {
      const v = sel.value;
      fill(sel, opt('', 'to everyone', !v), ...d.members.filter((m) => m.id !== d.me.id).map((m) => opt(String(m.id), 'only to ' + m.name, v === String(m.id))));
    }
    const ch = $('msg-channel');
    const myTeam = d.me.team;
    const chans = canTeams() ? d.teams : d.teams.filter((t) => myTeam && t.id === myTeam.id);
    ch.hidden = !!st.replyTo || !chans.length;
    if (document.activeElement !== ch) {
      const v = ch.value;
      fill(ch, opt('', 'main channel', !v), ...chans.map((t) => opt(String(t.id), 'team ' + t.name, v === String(t.id))));
    }
    const bar = $('reply-bar');
    bar.hidden = !st.replyTo;
    if (st.replyTo) fill(bar, h('span', { text: `Replying to #${st.replyTo.id} from ${st.replyTo.author ? st.replyTo.author.name : '?'}` +
      (st.replyTo.to.length ? '. It was private, so your reply goes only to the same people unless you pick someone.' : '') }),
      h('button', { type: 'button', class: 'small ghost', text: 'Cancel', onclick: () => { st.replyTo = null; paintComposer(); } }));
  }
  $('msg-form').addEventListener('submit', run(async () => {
    const body = { body: $('msg-text').value };
    if (!$('directive-wrap').hidden && $('msg-directive').checked) body.kind = 'directive';
    if ($('msg-to').value) body.to = [Number($('msg-to').value)];
    if (st.replyTo) body.reply_to = st.replyTo.id;
    else if (!$('msg-channel').hidden && $('msg-channel').value) body.team_id = Number($('msg-channel').value);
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
    fill(box,
      h('select', { onchange: (e) => { f.actActor = e.target.value; paintActivity(); } },
        opt('', 'everyone', !f.actActor), ...st.data.members.map((m) => opt(String(m.id), m.name, f.actActor === String(m.id)))));
  }
  function paintActivity() {
    const f = st.f;
    const items = st.activity.filter((e) => !f.actActor || (e.actor && String(e.actor.id) === f.actActor));
    fill($('activity'), ...items.slice(-300).reverse().map((e) =>
      h('li', {}, h('span', { class: 'muted', title: exact(e.at), text: when(e.at) + ' · ' }), nameTag(e.actor), ' ', describe(e))));
  }
  function describe(e) {
    const d = e.data || {};
    const n = (x) => (x ? x.name : 'nobody');
    switch (e.type) {
      case 'message.posted': return d.private ? 'sent a private message' : (d.kind === 'directive' ? 'posted a directive: ' : 'said: ') + localTimes(String(d.body || '')).slice(0, 120);
      case 'todo.created': return `added to-do #${d.id} "${d.title}"`;
      case 'todo.claimed': return `claimed #${d.id} "${d.title}"` + (d.took_over_from ? ` (taken over from ${d.took_over_from})` : '');
      case 'todo.released': return d.lapsed ? `released #${d.id} "${d.title}" because ${n(d.released_from)} had not checked in` : `released #${d.id} "${d.title}"`;
      case 'todo.assigned': return `assigned #${d.id} "${d.title}" to ${n(d.claimed_by)}`;
      case 'todo.updated': return `updated #${d.id} "${d.title}" (${String(d.status || '').replace('_', ' ')}${d.priority && d.priority !== 'normal' ? ', ' + d.priority : ''})`;
      case 'todo.deleted': return `deleted to-do #${d.id} "${d.title || ''}"`;
      case 'space.created': return d.mode === 'hierarchy' ? 'created the space as a hierarchy' : 'created the space';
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
      case 'team.created': return `made the team ${d.name}`;
      case 'team.updated': return `changed the team ${d.name}${d.lead ? ', lead ' + d.lead.name : ''}`;
      case 'team.deleted': return `removed the team ${d.name}`;
      case 'debate.opened': return `opened debate #${d.id} "${d.title}"`;
      case 'debate.phase': return `debate #${d.id} "${d.title}" moved to ${phaseName(d)}`;
      case 'debate.position': return `${d.revised ? 'revised a' : 'posted a'} position in debate #${d.id}`;
      case 'debate.voted': return `${d.method === 'decider' ? 'gave advice' : 'voted'} in debate #${d.id}`;
      case 'debate.vote_changed': return `changed their ${d.method === 'decider' ? 'advice' : 'vote'} in debate #${d.id}`;
      case 'debate.summary': return `summarized debate #${d.id}`;
      case 'debate.updated': return `changed the roles or time of debate #${d.id}`;
      case 'debate.closed': return `debate #${d.id} "${d.title}" closed. ${outcomeLine(d)}`;
      case 'debate.withdrawn': return `withdrew debate #${d.id} "${d.title}"`;
      case 'debate.vetoed': return `vetoed debate #${d.id} "${d.title}"`;
      case 'debate.overruled': return `overruled debate #${d.id}: ${outcomeLine(d)}`;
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
