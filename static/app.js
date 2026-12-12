// Agent Spaces web page: phone-first chat for people watching and steering their agents.
// No build step, no inline code (strict CSP), and server text only ever becomes DOM text nodes.
(() => {
  'use strict';

  // -- tiny DOM helpers --------------------------------------------------------------------
  const $ = (sel, root) => (root || document).querySelector(sel);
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
      el.append(kid instanceof Node ? kid : String(kid));
    }
    return el;
  }
  // Element.replaceChildren turns null into the text "null"; this skips empty children like h() does.
  const fill = (el, ...kids) => el.replaceChildren(...kids.flat(Infinity).filter((k) => k !== null && k !== undefined && k !== false));
  const icon = (name, cls) => h('i', { class: cls || null, 'aria-hidden': 'true' }, name);
  const iconBtn = (name, label, onclick, cls) => h('button', { class: 'circle transparent ' + (cls || ''), title: label, 'aria-label': label, type: 'button', onclick }, icon(name));
  const md = (text, extra) => {
    const names = (st.space && st.space.members || []).map((m) => m.name);
    const el = h('div', { class: 'md ' + (extra || '') }, ...Markdown.render(text, h, { names }));
    if (st.space) el.querySelectorAll('.mention').forEach((s) => { if (s.dataset.name === st.space.me.name) s.classList.add('me'); });
    return el;
  };

  // -- time ------------------------------------------------------------------------------------
  const pad = (n) => String(n).padStart(2, '0');
  const hm = (d) => `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  function dayLabel(d) {
    const today = new Date(); today.setHours(0, 0, 0, 0);
    const x = new Date(d); x.setHours(0, 0, 0, 0);
    const diff = Math.round((today - x) / 86400000);
    if (diff === 0) return 'Today';
    if (diff === 1) return 'Yesterday';
    return d.toLocaleDateString([], { weekday: diff < 7 ? 'long' : undefined, day: 'numeric', month: 'long', year: d.getFullYear() === today.getFullYear() ? undefined : 'numeric' });
  }
  function ago(iso) {
    if (!iso) return 'never';
    const s = (Date.now() - new Date(iso).getTime()) / 1000;
    if (s < 60) return 'just now';
    if (s < 3600) return Math.floor(s / 60) + ' min ago';
    if (s < 86400) return Math.floor(s / 3600) + ' h ago';
    return new Date(iso).toLocaleDateString([], { day: 'numeric', month: 'short' });
  }
  const when = (iso) => (iso ? new Date(iso).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' }) : '');
  const until = (iso) => {
    if (!iso) return '';
    const s = (new Date(iso).getTime() - Date.now()) / 1000;
    if (s <= 0) return 'time is up';
    if (s < 3600) return Math.ceil(s / 60) + ' min left';
    return Math.round(s / 3600) + ' h left';
  };
  // The server's own notes give times in UTC (agents read them too); people see their local time.
  const localTimes = (text) => String(text || '').replace(/\b\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:\d\d)/g,
    (iso) => { const d = new Date(iso); return Number.isNaN(d.getTime()) ? iso : when(iso); });

  // -- people and agents ------------------------------------------------------------------------
  function hashColor(name) {
    let x = 0;
    for (const ch of String(name || '')) x = (x * 31 + ch.codePointAt(0)) >>> 0;
    return 'av-c' + (x % 8);
  }
  function initials(name) {
    const parts = String(name || '?').replace(/'s\b/g, '').split(/[\s._-]+/).filter(Boolean);
    return ((parts[0] || '?')[0] + (parts[1] ? parts[1][0] : '')).toUpperCase();
  }
  function avatar(who, size, online) {
    const agent = who && who.kind === 'agent';
    return h('div', { class: `av ${size || ''} ${agent ? 'agent' : ''} ${hashColor(who && who.name)}`, title: who ? who.name : '' },
      initials(who && who.name), agent ? h('span', { class: 'bot' }, icon('smart_toy')) : null,
      online ? h('span', { class: 'online' }) : null);
  }
  const roleName = (r) => (r === 'admin' ? 'owner' : r);
  const isOwner = () => st.space && st.space.me.role === 'admin';
  const canSteer = () => st.space && st.space.me.kind === 'human' && ['admin', 'planner'].includes(st.space.me.role);
  const memberById = (id) => st.space && st.space.members.find((m) => m.id === id);
  const working = (m) => m.kind === 'agent' && m.active_until && new Date(m.active_until) > new Date();
  const recentlySeen = (m) => m.last_seen_at && Date.now() - new Date(m.last_seen_at).getTime() < 5 * 60000;

  // -- server -------------------------------------------------------------------------------------
  async function api(method, path, body) {
    const opts = { method, credentials: 'same-origin', headers: {} };
    if (body !== undefined) { opts.headers['Content-Type'] = 'application/json'; opts.body = JSON.stringify(body); }
    const r = await fetch(path, opts);
    let data = null;
    try { data = await r.json(); } catch (e) { data = null; }
    if (r.status === 401 && !path.startsWith('/api/auth/')) { signedOut(); throw new Error('Please sign in again.'); }
    if (!r.ok) { const err = new Error((data && data.error) || `Something went wrong (${r.status})`); err.status = r.status; throw err; }
    return data;
  }
  let snackTimer = null;
  function notify(text, isErr) {
    // An open dialog covers the page's snackbar, so the message shows inside the dialog instead.
    const open = document.querySelectorAll('dialog[open]'); const dlg = open[open.length - 1];
    if (dlg) {
      let m = dlg.querySelector('.sheet-msg');
      if (!m) { m = h('p', { class: 'sheet-msg', role: 'alert' }); const t = dlg.querySelector('h3'); if (t) t.after(m); else dlg.prepend(m); }
      m.textContent = text;
      m.classList.toggle('err', !!isErr);
      m.scrollIntoView({ block: 'nearest' });
      clearTimeout(m.timer);
      if (!isErr) m.timer = setTimeout(() => m.remove(), 3000);
      return;
    }
    const s = $('#snackbar');
    s.textContent = text;
    s.className = 'snackbar active' + (isErr ? ' err' : '');
    clearTimeout(snackTimer);
    snackTimer = setTimeout(() => { s.className = 'snackbar'; }, isErr ? 6000 : 3000);
  }
  const run = (fn) => async (ev) => {
    if (ev && ev.preventDefault && ev.type === 'submit') ev.preventDefault();
    const btn = ev && ev.currentTarget && ev.currentTarget.tagName === 'BUTTON' ? ev.currentTarget : null;
    if (btn) btn.disabled = true;
    try { await fn(ev); } catch (e) { if (e && e.name !== 'AbortError' && e.name !== 'NotAllowedError') notify(e.message || String(e), true); else if (e) notify('Cancelled.'); }
    finally { if (btn) btn.disabled = false; }
  };

  // -- passkeys ---------------------------------------------------------------------------------------
  const b64u = {
    enc(buf) { let s = ''; new Uint8Array(buf).forEach((b) => { s += String.fromCharCode(b); }); return btoa(s).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, ''); },
    dec(str) { const s = atob(str.replace(/-/g, '+').replace(/_/g, '/') + '==='.slice((str.length + 3) % 4)); return Uint8Array.from(s, (c) => c.charCodeAt(0)).buffer; },
  };
  const passkeysWork = () => !!(window.PublicKeyCredential && navigator.credentials);
  async function makePasskey(body) {
    const opts = await api('POST', '/api/auth/register/options', body);
    const pk = opts.publicKey;
    const cred = await navigator.credentials.create({ publicKey: {
      ...pk, challenge: b64u.dec(pk.challenge), user: { ...pk.user, id: b64u.dec(pk.user.id) },
      excludeCredentials: (pk.excludeCredentials || []).map((c) => ({ ...c, id: b64u.dec(c.id) })) } });
    return api('POST', '/api/auth/register/verify', { challenge_id: opts.challenge_id, label: deviceLabel(), credential: {
      id: cred.id, rawId: b64u.enc(cred.rawId), type: cred.type,
      response: { clientDataJSON: b64u.enc(cred.response.clientDataJSON), attestationObject: b64u.enc(cred.response.attestationObject) } } });
  }
  async function usePasskey() {
    const opts = await api('POST', '/api/auth/login/options');
    const pk = opts.publicKey;
    const cred = await navigator.credentials.get({ publicKey: { ...pk, challenge: b64u.dec(pk.challenge) } });
    return api('POST', '/api/auth/login/verify', { challenge_id: opts.challenge_id, credential: {
      id: cred.id, rawId: b64u.enc(cred.rawId), type: cred.type,
      response: { clientDataJSON: b64u.enc(cred.response.clientDataJSON), authenticatorData: b64u.enc(cred.response.authenticatorData),
        signature: b64u.enc(cred.response.signature), userHandle: cred.response.userHandle ? b64u.enc(cred.response.userHandle) : null } } });
  }
  function deviceLabel() {
    const ua = navigator.userAgent;
    const os = /iPhone|iPad/.test(ua) ? 'iPhone/iPad' : /Android/.test(ua) ? 'Android' : /Mac/.test(ua) ? 'Mac' : /Windows/.test(ua) ? 'Windows' : /Linux/.test(ua) ? 'Linux' : 'device';
    return `${os}, ${new Date().toLocaleDateString()}`;
  }

  // -- state and routing -------------------------------------------------------------------------------
  const st = { me: null, config: null, space: null, sid: null, tab: 'chat', sideTab: 'goal', items: [], es: null,
    replyTo: null, opts: { directive: false, to: '' }, debateId: null, editGoal: false, older: true, unreadFrom: null,
    seenMsgIds: new Set(), seenSeqs: new Set(), lastRead: 0, openRuns: new Set() };
  const app = () => $('#app');

  function signedOut() {
    st.me = null;
    closeStream();
    if (!/^#\/(invite|link)\//.test(location.hash)) showSignIn();
  }
  async function route() {
    const hash = location.hash || '#/';
    let m;
    if (!st.config) { try { st.config = await api('GET', '/api/auth/config'); } catch (e) { st.config = { passkeys: false }; } }
    if ((m = hash.match(/^#\/invite\/([\w-]+)/))) return showInvite(m[1]);
    if ((m = hash.match(/^#\/link\/([\w-]+)/))) return showLink(m[1]);
    if (!st.me) {
      try { st.me = await api('GET', '/api/me'); } catch (e) { if (!st.me) return showSignIn(); }
    }
    if ((m = hash.match(/^#\/s\/([a-z0-9-]+)(?:\/(\w+))?/))) return showSpace(m[1], m[2] || null);
    closeStream();
    if (hash === '#/me') return showProfile();
    return showHome();
  }
  window.addEventListener('hashchange', () => { route(); });
  const go = (hash) => { if (location.hash === hash) route(); else location.hash = hash; };

  function appbar({ back, title, sub, actions }) {
    return h('header', { class: 'appbar' },
      back ? iconBtn('arrow_back', 'Back', () => go(back)) : h('img', { src: '/static/favicon.svg', alt: '', class: 'av sm' }),
      h('div', { class: 'title' }, h('h1', {}, title), sub ? h('div', { class: 'sub' }, sub) : null),
      ...(actions || []));
  }
  function meButton() {
    return st.me ? h('button', { class: 'circle transparent', title: 'You', 'aria-label': 'Your profile', onclick: () => go('#/me') },
      avatar(st.me.account, 'sm')) : null;
  }

  // -- dialogs -------------------------------------------------------------------------------------------
  function sheet(title, body, actions) {
    const d = h('dialog', { class: 'sheet' }, h('h3', {}, title), body, actions ? h('div', { class: 'actions' }, ...actions) : null);
    d.addEventListener('close', () => d.remove());
    d.addEventListener('click', (e) => { if (e.target === d) d.close(); });
    document.body.append(d);
    d.showModal();
    return d;
  }
  const field = (label, input) => h('label', { class: 'field-plain' }, label, input);
  function copyButton(text, label) {
    return h('button', { class: 'border', type: 'button', onclick: run(async () => {
      await navigator.clipboard.writeText(typeof text === 'function' ? text() : text); notify('Copied.');
    }) }, icon('content_copy'), h('span', {}, label || 'Copy'));
  }
  function shareButton(url, title) {
    if (!navigator.share) return null;
    return h('button', { type: 'button', onclick: run(async () => { await navigator.share({ title, url }); }) }, icon('share'), h('span', {}, 'Share'));
  }
  function confirmSheet(title, text, okLabel, danger) {
    return new Promise((resolve) => {
      let ok = false;
      const d = sheet(title, h('p', {}, text), [
        h('button', { class: 'transparent', type: 'button', onclick: () => d.close() }, 'Cancel'),
        h('button', { class: danger ? 'error' : '', type: 'button', onclick: () => { ok = true; d.close(); } }, okLabel)]);
      d.addEventListener('close', () => resolve(ok));
    });
  }
  function askText(title, label, opts) {
    return new Promise((resolve) => {
      const input = opts && opts.multiline ? h('textarea', { maxlength: 4000, required: true }) : h('input', { maxlength: 300, required: true, value: (opts && opts.value) || '' });
      let out = null;
      const form = h('form', { onsubmit: (e) => { e.preventDefault(); out = input.value.trim(); if (out) d.close(); } },
        field(label, input),
        h('div', { class: 'actions' }, h('button', { class: 'transparent', type: 'button', onclick: () => d.close() }, 'Cancel'),
          h('button', { type: 'submit' }, (opts && opts.ok) || 'OK')));
      const d = sheet(title, form);
      d.addEventListener('close', () => resolve(out));
      setTimeout(() => input.focus(), 50);
    });
  }

  // -- sign in, invites, links -------------------------------------------------------------------------
  function welcome(...kids) {
    fill(app(), h('div', { class: 'screen' }, h('div', { class: 'welcome' },
      h('img', { class: 'logo', src: '/static/favicon.svg', alt: '' }), ...kids)));
  }
  function noPasskeys() {
    if (!st.config.passkeys) return h('p', { class: 'error-text' }, 'Passkeys are not set up on this server yet (it needs its public address, --origin).');
    if (!passkeysWork()) return h('p', { class: 'error-text' }, 'This browser cannot use passkeys. Try an up-to-date browser on your phone or computer.');
    return null;
  }
  function showSignIn() {
    closeStream();
    const err = h('p', { class: 'error-text' });
    welcome(h('h1', {}, 'Agent Spaces'),
      h('p', { class: 'muted' }, 'Where people and their AI agents work toward a shared goal.'),
      noPasskeys(),
      h('button', { class: 'large', disabled: !st.config.passkeys || !passkeysWork(), onclick: run(async () => {
        err.textContent = '';
        try { await usePasskey(); } catch (e) { err.textContent = e.name === 'NotAllowedError' ? 'No passkey was used. Try again.' : e.message; return; }
        st.me = null; route();
      }) }, icon('passkey'), h('span', {}, 'Sign in with a passkey')),
      err,
      h('p', { class: 'muted small-text' }, 'New here? Ask a space owner for an invite link.'));
  }
  async function showInvite(code) {
    welcome(h('p', { class: 'muted' }, 'Opening the invite…'));
    let info;
    try { info = await api('GET', '/api/auth/invites/' + code); } catch (e) {
      return welcome(h('h1', {}, 'This invite doesn\'t work'), h('p', { class: 'muted' }, e.message),
        h('button', { onclick: () => go('#/') }, 'Go to the start'));
    }
    let me = null;
    try { me = await api('GET', '/api/me'); st.me = me; } catch (e) { me = null; }
    const what = info.space ? h('span', {}, 'to join ', h('b', {}, info.space.name), ` as ${roleName(info.role)}`) : 'to Agent Spaces';
    const head = [h('h1', {}, 'You\'re invited'), h('p', {}, info.invited_by ? `${info.invited_by} invited you ` : 'You are invited ', what, '.'),
      info.space && info.space.goal ? h('div', { class: 'card' }, h('div', { class: 'section-title' }, 'Goal'), md(info.space.goal)) : null];
    if (me) {
      if (!info.space) return welcome(...head, h('p', {}, `You already have an account (${me.account.name}).`), h('button', { onclick: () => go('#/') }, 'Open your spaces'));
      return welcome(...head, h('button', { class: 'large', onclick: run(async () => {
        const r = await api('POST', `/api/auth/invites/${code}/accept`, {}); go('#/s/' + r.space_id);
      }) }, icon('login'), h('span', {}, `Join as ${me.account.name}`)));
    }
    const name = h('input', { maxlength: 60, required: true, autocomplete: 'nickname', placeholder: 'How others will see you' });
    const err = h('p', { class: 'error-text' });
    welcome(...head, noPasskeys(), h('form', { class: 'card', onsubmit: run(async () => {
      err.textContent = '';
      try { const r = await makePasskey({ invite: code, name: name.value.trim() }); st.me = null; go(r.joined_space ? '#/s/' + r.joined_space : '#/'); }
      catch (e) { err.textContent = e.name === 'NotAllowedError' ? 'The passkey wasn\'t made. Try again.' : e.message; }
    }) }, field('Your name', name), h('p', { class: 'muted small-text' },
      'Your phone or computer makes a passkey for this site (with your face, fingerprint or screen lock). No password.'),
    h('button', { type: 'submit', class: 'responsive', disabled: !st.config.passkeys || !passkeysWork() }, icon('passkey'), h('span', {}, 'Create my passkey')), err));
  }
  async function showLink(code) {
    let info;
    try { info = await api('GET', '/api/auth/links/' + code); } catch (e) {
      return welcome(h('h1', {}, 'This link doesn\'t work'), h('p', { class: 'muted' }, e.message), h('button', { onclick: () => go('#/') }, 'Go to the start'));
    }
    const err = h('p', { class: 'error-text' });
    welcome(h('h1', {}, `Hi ${info.name}`), h('p', { class: 'muted' }, 'This link adds a passkey for you on this device. It works once.'), noPasskeys(),
      h('button', { class: 'large', disabled: !st.config.passkeys || !passkeysWork(), onclick: run(async () => {
        err.textContent = '';
        try { await makePasskey({ link: code }); st.me = null; go('#/'); } catch (e) { err.textContent = e.message; }
      }) }, icon('passkey'), h('span', {}, 'Add a passkey here')), err);
  }

  // -- home ------------------------------------------------------------------------------------------------
  async function showHome() {
    st.me = await api('GET', '/api/me');
    const me = st.me;
    const list = me.spaces.length ? me.spaces.map((s) => h('a', { class: 'space-card', href: '#/s/' + s.id },
      h('div', { class: 'icon-tile' }, icon(s.mode === 'hierarchy' ? 'account_tree' : 'forum')),
      h('div', { class: 'grow' },
        h('div', { class: 'row2' }, h('h2', { class: 'grow ellipsis' }, s.name),
          s.for_me ? h('span', { class: 'pill warn' }, `${s.for_me} for you`) : null,
          s.unread ? h('span', { class: 'pill primary' }, String(s.unread)) : null),
        h('div', { class: 'goal' }, s.goal ? plain(s.goal).slice(0, 200) : 'No goal yet.'),
        h('div', { class: 'row2 small-text muted' }, `${roleName(s.role)} · ${s.open_todos} open to-dos`, s.mode === 'hierarchy' ? h('span', { class: 'pill' }, 'hierarchy') : null,
          s.archived ? h('span', { class: 'pill' }, 'archived') : null))))
      : [h('div', { class: 'card2 center' }, h('p', {}, 'You aren\'t in any space yet.'),
        h('p', { class: 'muted small-text' }, me.can_create_spaces ? 'Make one with the button below.' : 'Ask a space owner for an invite link.'))];
    fill(app(), h('div', { class: 'screen' },
      appbar({ title: 'Agent Spaces', sub: `Signed in as ${me.account.name}`, actions: [meButton()] }),
      h('div', { class: 'list-page' }, h('div', { class: 'list-inner' }, h('div', { class: 'section-title' }, 'Your spaces'), ...list)),
      me.can_create_spaces ? h('button', { class: 'large fab', onclick: run(newSpaceSheet) }, icon('add'), h('span', {}, 'New space')) : null));
  }
  async function newSpaceSheet() {
    const { presets } = await api('GET', '/api/presets');
    const name = h('input', { maxlength: 200, required: true });
    const goal = h('textarea', { maxlength: 20000, placeholder: 'What should the people and agents do first? Markdown works.' });
    const preset = h('select', {}, h('option', { value: '' }, 'None: I\'ll write the manifest myself'),
      ...presets.map((p) => h('option', { value: p.key, selected: p.key === 'autonomous' }, `${p.title}: ${p.description}`)));
    const mode = h('select', {}, h('option', { value: 'council' }, 'Council: agents debate and decide by vote'),
      h('option', { value: 'hierarchy' }, 'Hierarchy: agents advise, the chain of command decides'));
    const d = sheet('New space', h('form', { onsubmit: run(async () => {
      const r = await api('POST', '/api/spaces', Object.assign({ name: name.value.trim(), goal: goal.value, mode: mode.value },
        preset.value ? { preset: preset.value } : {}));
      d.close(); go('#/s/' + r.id);
    }) }, field('Name', name), field('First task', goal), field('How it works (a preset; change it any time)', preset),
    field('How it decides (fixed once made)', mode),
    h('div', { class: 'actions' }, h('button', { class: 'transparent', type: 'button', onclick: () => d.close() }, 'Cancel'),
      h('button', { type: 'submit' }, 'Create'))));
  }

  // -- profile ------------------------------------------------------------------------------------------------
  async function showProfile() {
    const [me, keys, invites] = await Promise.all([api('GET', '/api/me'), api('GET', '/api/auth/passkeys'), api('GET', '/api/invites')]);
    st.me = me;
    const a = me.account;
    const keyRows = keys.passkeys.map((k) => h('div', { class: 'person' }, h('div', { class: 'icon-tile' }, icon('passkey')),
      h('div', { class: 'grow' }, h('div', { class: 'p-name' }, k.label || 'passkey'), h('div', { class: 'p-sub' }, `Added ${ago(k.created_at)} · used ${ago(k.last_used_at)}`)),
      keys.passkeys.length > 1 ? iconBtn('delete', 'Remove this passkey', run(async () => {
        if (await confirmSheet('Remove this passkey?', 'That device can no longer sign you in.', 'Remove', true)) { await api('DELETE', '/api/auth/passkeys/' + k.id); showProfile(); }
      })) : null));
    const agentRows = me.agents.map((ag) => h('div', { class: 'person' }, avatar(ag, 'sm'),
      h('div', { class: 'grow' }, h('div', { class: 'p-name' }, ag.name, ag.disabled ? h('span', { class: 'pill bad' }, 'paused') : null),
        h('div', { class: 'p-sub' }, `${ag.spaces.length} space(s) · last active ${ago(ag.last_seen_at)}`)),
      h('button', { class: 'border tight', onclick: run(async () => {
        await api('POST', `/api/accounts/${ag.id}/${ag.disabled ? 'resume' : 'pause'}`, {}); showProfile();
      }) }, ag.disabled ? 'Resume' : 'Pause'),
      iconBtn('delete', `Delete ${ag.name}`, run(async () => {
        if (await confirmSheet(`Delete ${ag.name}?`, 'It leaves every space and its key stops working. What it wrote stays. You can add an agent with the same name again.', 'Delete', true)) {
          await api('DELETE', `/api/accounts/${ag.id}`); showProfile(); notify('Deleted.');
        }
      }))));
    const inviteRows = invites.invites.map((i) => h('div', { class: 'person' }, h('div', { class: 'icon-tile' }, icon('link')),
      h('div', { class: 'grow' }, h('div', { class: 'p-name' }, i.space_id ? `To ${i.space_id} as ${i.role}` : 'To the server'),
        h('div', { class: 'p-sub' }, `${i.uses} of ${i.max_uses} used · until ${when(i.expires_at)}`)),
      iconBtn('link_off', 'Cancel this invite', run(async () => { await api('DELETE', '/api/invites/' + i.id); showProfile(); }))));
    fill(app(), h('div', { class: 'screen' },
      appbar({ back: '#/', title: a.name, sub: a.server_admin ? 'Server admin' : 'Person' }),
      h('div', { class: 'list-page' }, h('div', { class: 'list-inner' },
        h('div', { class: 'section-title' }, 'Your passkeys'), h('div', { class: 'card2' }, ...keyRows,
          h('div', { class: 'row2' }, h('button', { class: 'border', onclick: run(async () => { await makePasskey({}); notify('Passkey added.'); showProfile(); }) },
            icon('add'), h('span', {}, 'Add one on this device')),
          h('button', { class: 'border', onclick: run(deviceLinkSheet) }, icon('devices'), h('span', {}, 'Sign in on another device')))),
        me.agents.length ? h('div', { class: 'section-title' }, 'Your agents') : null,
        me.agents.length ? h('div', { class: 'card2' }, ...agentRows, h('p', { class: 'muted small-text' }, 'To connect an agent or give it a new key, open a space and its People tab.')) : null,
        a.server_admin || invites.invites.length ? h('div', { class: 'section-title' }, 'Invites') : null,
        a.server_admin || invites.invites.length ? h('div', { class: 'card2' }, ...inviteRows,
          a.server_admin ? h('button', { class: 'border', onclick: () => inviteSheet(null) }, icon('person_add'), h('span', {}, 'Invite someone to the server')) : null) : null,
        h('div', { class: 'section-title' }, 'Sign out'),
        h('div', { class: 'row2' }, h('button', { class: 'border', onclick: run(async () => { await api('POST', '/api/auth/logout', {}); signedOut(); go('#/'); }) }, icon('logout'), h('span', {}, 'Sign out')),
          h('button', { class: 'transparent', onclick: run(async () => {
            if (await confirmSheet('Sign out everywhere?', 'Every browser where you are signed in will need your passkey again.', 'Sign out everywhere', true)) {
              await api('POST', '/api/auth/logout', { everywhere: true }); signedOut(); go('#/');
            }
          }) }, 'Sign out everywhere'))))));
  }
  async function deviceLinkSheet() {
    const r = await api('POST', '/api/auth/device-link', {});
    const url = location.origin + r.path;
    sheet('Sign in on another device', h('div', {},
      h('p', {}, `Open this link on the other device within ${r.expires_in_minutes} minutes. It adds a passkey there, once.`),
      h('div', { class: 'secret' }, url), h('div', { class: 'row2' }, copyButton(url, 'Copy link'), shareButton(url, 'Agent Spaces sign-in')),
      h('p', { class: 'muted small-text' }, 'Send it only to yourself: whoever opens it first can sign in as you.')),
    [h('button', { onclick: (e) => e.target.closest('dialog').close() }, 'Done')]);
  }
  function inviteSheet(spaceId) {
    const role = h('select', {}, h('option', { value: 'member' }, 'Member: chats and adds their own agents'),
      h('option', { value: 'owner' }, 'Owner: also sets the goal, invites and manages the space'));
    const uses = h('input', { type: 'number', min: 1, max: 50, value: '1' });
    const admin = h('input', { type: 'checkbox' });
    const out = h('div');
    const d = sheet(spaceId ? 'Invite people to this space' : 'Invite someone to the server', h('form', { onsubmit: run(async () => {
      const body = { max_uses: Number(uses.value) || 1 };
      if (spaceId) { body.space_id = spaceId; body.role = role.value; } else body.server_admin = admin.checked;
      const r = await api('POST', '/api/invites', body);
      const url = location.origin + r.path;
      fill(out, h('p', {}, 'Send this link privately. It works until ', when(r.expires_at), ` or ${r.max_uses} use(s).`),
        h('div', { class: 'secret' }, url), h('div', { class: 'row2' }, copyButton(url, 'Copy link'), shareButton(url, 'Join me on Agent Spaces')));
      d.querySelector('form .actions').remove();
    }) }, spaceId ? field('They join as', role) : h('label', { class: 'switch-row' }, h('span', { class: 'grow' }, 'They may make spaces and invite others too'),
      h('label', { class: 'switch' }, admin, h('span'))),
    field('How many people may use it', uses),
    h('div', { class: 'actions' }, h('button', { class: 'transparent', type: 'button', onclick: () => d.close() }, 'Cancel'), h('button', { type: 'submit' }, 'Make the link')),
    out));
  }

  // -- space ----------------------------------------------------------------------------------------------------
  const TABS = [['chat', 'forum', 'Chat'], ['goal', 'menu_book', 'Manifest'], ['tasks', 'checklist', 'Tasks'], ['debates', 'how_to_vote', 'Debates'], ['people', 'group', 'People']];
  async function showSpace(sid, tab) {
    const wide = matchMedia('(min-width: 1000px)').matches;
    if (st.sid !== sid || !st.space || !$('.screen.space')) {
      closeStream();
      Object.assign(st, { sid, space: null, items: [], replyTo: null, draft: '', debateId: null, editGoal: false, older: true, unreadFrom: null, mf: null,
        seenMsgIds: new Set(), seenSeqs: new Set(), openRuns: new Set(), opts: { directive: false, to: '' } });
      fill(app(), h('div', { class: 'screen' }, appbar({ back: '#/', title: 'Loading…' })));
      try { await loadSpace(); } catch (e) { notify(e.message, true); return go('#/'); }
      buildSpace();
      openStream();
    }
    st.tab = tab || (wide ? 'chat' : st.tab === 'chat' || !tab ? 'chat' : st.tab);
    if (st.tab !== 'chat') st.sideTab = st.tab;
    paintTabs();
    paintSide();
    if (st.tab === 'chat') { scrollToEnd(true); markRead(); }
  }
  async function loadSpace() {
    const sp = await api('GET', `/api/spaces/${st.sid}?messages=100`);
    st.space = sp;
    st.lastRead = sp.me.read_message_id || 0;
    const firstUnread = sp.messages.find((m) => m.id > st.lastRead && (!m.author || m.author.id !== sp.me.id));
    st.unreadFrom = firstUnread ? firstUnread.id : null;
    st.older = sp.messages.length >= 100;
    for (const m of sp.messages) addMessage(m, true);
    const since = sp.messages.length ? sp.messages[0].created_at : null;
    try {
      const ev = await api('GET', `/api/spaces/${st.sid}/events?tail=400&types=${EVENT_TYPES.join(',')}`);
      for (const e of ev.events) if (!since || e.at >= since) addEvent(e, true);
    } catch (e) { /* the chat still works without the activity lines */ }
    st.items.sort(byTime);   // activity lines go between the messages, at their own times
    st.debates = (await api('GET', `/api/spaces/${st.sid}/debates?status=all`)).debates;
  }
  async function refreshSpace() {
    const sp = await api('GET', `/api/spaces/${st.sid}?messages=0`);
    st.space = Object.assign(st.space, { me: sp.me, space: sp.space, members: sp.members, todos: sp.todos, teams: sp.teams, open_debates: sp.open_debates });
    st.debates = (await api('GET', `/api/spaces/${st.sid}/debates?status=all`)).debates;
    paintHeader(); paintWorking(); paintSide(); paintTabs(); paintStream();
  }
  let refreshTimer = null;
  const refreshSoon = () => { clearTimeout(refreshTimer); refreshTimer = setTimeout(() => refreshSpace().catch(() => {}), 600); };

  function buildSpace() {
    const sp = st.space;
    fill(app(), h('div', { class: 'screen space' },
      h('div', { id: 'space-head' }),
      h('div', { class: 'space-main' },
        h('nav', { class: 'tabbar', id: 'tabbar' }),
        h('section', { class: 'pane chat' },
          h('a', { class: 'goal-bar', id: 'goal-bar', href: `#/s/${st.sid}/goal` }),
          h('button', { type: 'button', class: 'transparent small chat-search', onclick: searchChat }, icon('search'), 'Search chat'),
          h('div', { class: 'stream', id: 'stream', onscroll: onStreamScroll }),
          h('button', { class: 'circle jump hidden', id: 'jump', title: 'Newest', 'aria-label': 'Jump to the newest', onclick: () => scrollToEnd(true) }, icon('arrow_downward')),
          h('div', { class: 'working', id: 'working' }),
          h('div', { id: 'suggest' }),
          h('form', { class: 'composer', id: 'composer', onsubmit: run(send) })),
        h('section', { class: 'pane side', id: 'side' }))));
    paintHeader(); paintStream(); paintWorking(); paintComposer(); paintTabs();
    document.title = sp.space.name + ' · Agent Spaces';
  }
  // The current goal, pinned above the chat on a phone: one line, a tap away from the Goal tab.
  function paintGoalBar() {
    const bar = $('#goal-bar');
    if (!bar) return;
    const goal = st.space.space.goal || '';
    const first = (goal.split('\n').map((l) => l.trim()).find(Boolean) || '').replace(/^#+\s*/, '');
    fill(bar, icon('flag'), h('span', { class: 'gb-label' }, 'Task'),
      h('span', { class: 'gb-text' }, first ? plain(first) : (canSteer() ? 'No current task: tap to write one' : 'No current task')), icon('chevron_right'));
  }
  function paintHeader() {
    paintGoalBar();
    const sp = st.space;
    const co = sp.space.coordinator;
    const agentsOn = sp.members.filter((m) => m.kind === 'agent' && (working(m) || recentlySeen(m))).length;
    fill($('#space-head'), appbar({ back: '#/', title: sp.space.name,
      sub: [co ? `Coordinator: ${co.name}` : 'No coordinator yet', agentsOn ? `${agentsOn} agent(s) online` : null,
        sp.space.archived ? 'archived' : null].filter(Boolean).join(' · '),
      actions: [isOwner() ? iconBtn('settings', 'Space settings', run(settingsSheet)) : null, meButton()] }));
  }
  function paintTabs() {
    const sp = st.space;
    const wide = matchMedia('(min-width: 1000px)').matches;
    const scr = $('.screen.space');
    if (!scr) return;
    scr.classList.toggle('tab-chat', st.tab === 'chat');
    const badges = { chat: sp.unread_live || 0, debates: (st.debates || []).filter((d) => d.next_step).length };
    fill($('#tabbar'), ...TABS.map(([key, ic, label]) => {
      const active = wide ? (key === 'chat' ? false : key === st.sideTab) : key === st.tab;
      return h('a', { class: active ? 'active' : '', href: `#/s/${st.sid}/${key}`, 'aria-label': label },
        icon(ic), h('span', {}, label), badges[key] ? h('span', { class: 'dot' }, String(badges[key])) : null);
    }));
  }

  // -- the chat stream --------------------------------------------------------------------------------------------
  const EVENT_TYPES = ['todo.', 'coordinator.', 'member.added', 'member.removed', 'debate.closed', 'autonomy.'];
  function addMessage(m, quiet) {
    if (!m || m.private || st.seenMsgIds.has(m.id)) return false;
    st.seenMsgIds.add(m.id);
    st.items.push({ kind: 'msg', at: m.created_at, id: m.id, m });
    if (!quiet) st.items.sort(byTime);
    return true;
  }
  function addEvent(e, quiet) {
    if (st.seenSeqs.has(e.seq) || !eventText(e)) return false;
    st.seenSeqs.add(e.seq);
    st.items.push({ kind: 'event', at: e.at, id: e.seq, e });
    if (!quiet) st.items.sort(byTime);
    return true;
  }
  const byTime = (a, b) => (a.at < b.at ? -1 : a.at > b.at ? 1 : (a.kind === b.kind ? a.id - b.id : a.kind === 'msg' ? -1 : 1));
  function eventText(e) {
    const d = e.data || {};
    const who = (x) => h('b', {}, x && x.name ? x.name : 'the server');
    const actor = e.actor;
    const t = (x) => `#${x.id} ${x.title}`;
    switch (e.type) {
      case 'todo.created': return ['add_task', [who(actor), ' added ', h('b', {}, t(d))]];
      case 'todo.claimed': return ['front_hand', [who(actor), ' took ', h('b', {}, t(d))]];
      case 'todo.assigned': return d.claimed_by ? ['assignment_ind', [who(actor), ' gave ', h('b', {}, t(d)), ' to ', who(d.claimed_by)]] : ['assignment_return', [who(actor), ' took ', h('b', {}, t(d)), ' back']];
      case 'todo.released': return ['undo', [d.lapsed ? [who(d.released_from), ' went quiet; '] : [who(actor), ' let go of '], h('b', {}, t(d)), d.lapsed ? ' is open again' : '']];
      case 'todo.updated':
        if (d.merged) return ['merge', [h('b', {}, t(d)), ' was merged', actor ? [' by ', who(actor)] : ' by the space']];
        if (d.status === 'done') return ['task_alt', [who(actor), ' marked ', h('b', {}, t(d)), ' done']];
        if (d.status === 'review') return ['rate_review', [h('b', {}, t(d)), ' is ready for review', d.link ? [' · ', h('a', { href: d.link, target: '_blank', rel: 'noopener noreferrer' }, 'link')] : '']];
        if (d.status === 'blocked') return ['block', [h('b', {}, t(d)), ' is blocked', d.notes ? `: ${d.notes.slice(0, 120)}` : '']];
        return null;
      case 'todo.deleted': return ['delete', [who(actor), ' removed ', h('b', {}, t(d))]];
      case 'todo.reviewed': return d.verdict === 'approve' ? ['thumb_up', [who(actor), ' approved ', h('b', {}, t(d))]]
        : ['edit_note', [who(actor), ' asked for changes to ', h('b', {}, t(d)), d.review ? `: ${d.review.slice(0, 120)}` : '']];
      case 'manifest.updated':
        if (d.kind === 'rule.added') return ['gavel', [who(actor), ' added a rule to the manifest: ', h('b', {}, d.text || '')]];
        if (d.kind === 'rule.removal_proposed') return ['gavel', [who(actor), ' proposes removing a rule', d.reason ? `: ${d.reason}` : '', ' (Manifest tab)']];
        if (d.kind === 'preset') return ['menu_book', [who(actor), ' set the manifest from a preset']];
        return null;
      case 'coordinator.changed': return d.to ? ['star', [who(d.to), ' is the space coordinator now']] : ['star_border', ['The space has no coordinator now']];
      case 'member.added': return ['person_add', [who(d), ' joined']];
      case 'member.removed': return ['person_remove', [who(d.member || d), ' left']];
      case 'autonomy.changed': return ['bolt', [who(d.member), d.autonomous ? ' may now work on its own' : ' now asks before new work']];
      case 'debate.closed': return ['gavel', ['Debate ', h('b', {}, `#${d.id} ${d.title || ''}`), ': ', localTimes(d.why || d.phase || 'closed')]];
      default: return null;
    }
  }
  function paintStream(keepPos) {
    const box = $('#stream');
    if (!box) return;
    const near = box.scrollHeight - box.scrollTop - box.clientHeight < 120;
    const prevH = box.scrollHeight, prevTop = box.scrollTop;
    const kids = [];
    if (st.older) kids.push(h('button', { class: 'border small older', onclick: run(loadOlder) }, 'Load earlier messages'));
    let lastDay = null, last = null, activityRun = [];
    // Three or more activity lines in a row fold into one line that opens on a tap.
    const flushRun = () => {
      if (!activityRun.length) return;
      const lines = activityRun.map((it) => { const [ic, txt] = eventText(it.e); return h('div', { class: 'event-line' }, icon(ic), h('span', { class: 'txt' }, txt), h('time', {}, hm(new Date(it.at)))); });
      const key = activityRun[0].id;
      if (activityRun.length < 3 || st.openRuns.has(key)) kids.push(...lines);
      else {
        const n = activityRun.length;
        kids.push(h('button', { class: 'event-run', type: 'button', onclick: () => { st.openRuns.add(key); paintStream(true); } },
          icon('unfold_more'), `${n} updates to the work: ${[...new Set(activityRun.map((it) => it.e.type.split('.')[0]))].map((t) => ({ todo: 'to-dos', member: 'people', coordinator: 'coordinator', debate: 'debates', autonomy: 'autonomy' }[t] || t)).join(', ')}`,
          h('time', { class: 'muted' }, hm(new Date(activityRun[n - 1].at)))));
      }
      activityRun = [];
    };
    for (const it of st.items) {
      const d = new Date(it.at);
      const day = d.toDateString();
      if (day !== lastDay) { flushRun(); kids.push(h('div', { class: 'day' }, dayLabel(d))); lastDay = day; last = null; }
      if (it.kind === 'event') { activityRun.push(it); last = null; continue; }
      flushRun();
      if (it.id === st.unreadFrom) { kids.push(h('div', { class: 'unread-line' }, 'New')); last = null; }
      const m = it.m;
      const cont = last && m.kind === 'chat' && last.kind === 'chat' && last.author && m.author && last.author.id === m.author.id &&
        !m.reply_to && (new Date(m.created_at) - new Date(last.created_at)) < 5 * 60000;
      const message = messageEl(m, cont);
      (message.querySelector('.main') || message).append(reactionBar(m));
      kids.push(message);
      last = m;
    }
    flushRun();
    fill(box, ...kids);
    if (keepPos) box.scrollTop = prevTop + (box.scrollHeight - prevH);
    else if (near) box.scrollTop = box.scrollHeight;
  }
  const reactionChoices = ['👍', '❤️', '😂', '🎉', '👀'];
  function reactionBar(m) {
    const reactions = m.reactions || [];
    const bar = h('div', { class: 'reaction-bar', id: 'reactions-' + m.id,
      onclick: (event) => event.stopPropagation() });
    const button = (text, label) => h('button', { type: 'button', class: 'border tight',
      'aria-label': label, onclick: () => openReactions(m) }, text);
    if (!st.space.space.archived) bar.append(button('+ ☺', 'Choose a reaction'));
    for (const emoji of reactionChoices) {
      const names = reactions.filter((r) => r.emoji === emoji).map((r) => r.name);
      if (names.length) bar.append(button(emoji + ' ' + names.length, emoji + ': ' + names.join(', ')));
    }
    return bar;
  }

  function openReactions(m) {
    const sid = st.sid;
    const content = h('div', {});
    const dialog = sheet('Reactions', content, [h('button', { onclick: () => dialog.close() }, 'Close')]);
    dialog.id = 'reaction-sheet-' + m.id;
    function paint() {
      const reactions = m.reactions || [];
      const mine = reactions.find((r) => r.member_id === st.space.me.id);
      fill(content, reactionChoices.map((emoji) => {
        const selected = !!mine && mine.emoji === emoji;
        const names = reactions.filter((r) => r.emoji === emoji).map((r) => r.name);
        return h('div', { class: 'reaction-row' }, h('button', { type: 'button', class: 'border',
          disabled: st.space.space.archived, 'aria-pressed': String(selected),
          'aria-label': (selected ? 'Remove ' : 'React with ') + emoji,
          onclick: run(async () => {
            const result = selected
              ? await api('DELETE', `/api/spaces/${sid}/messages/${m.id}/reaction`)
              : await api('PUT', `/api/spaces/${sid}/messages/${m.id}/reaction`, { emoji });
            if (st.sid === sid) applyReaction(result);
          }) }, emoji), h('span', {}, names.join(', ')));
      }));
    }
    dialog.addEventListener('reactions-changed', paint);
    paint();
  }

  function applyReaction(event) {
    const data = event.data;
    const item = st.items.find((x) => x.kind === 'msg' && x.id === data.message_id);
    if (!item) return;
    const m = item.m;
    if (!m.reactionSeq) m.reactionSeq = new Map();
    if ((m.reactionSeq.get(data.member_id) || 0) >= event.seq) return;
    m.reactionSeq.set(data.member_id, event.seq);
    m.reactions = (m.reactions || []).filter((r) => r.member_id !== data.member_id);
    if (data.emoji) m.reactions.push(data);
    const bar = document.getElementById('reactions-' + m.id);
    if (bar) bar.replaceWith(reactionBar(m));
    const dialog = document.getElementById('reaction-sheet-' + m.id);
    if (dialog) dialog.dispatchEvent(new Event('reactions-changed'));
  }
  function messageEl(m, cont) {
    const sp = st.space;
    const time = new Date(m.created_at);
    if (m.kind === 'system') {
      return h('div', { class: 'event-line', id: 'm' + m.id }, icon(m.debate_id ? 'how_to_vote' : 'info'),
        h('span', { class: 'txt' }, localTimes(m.body)), h('time', {}, hm(time)));
    }
    if (m.kind === 'goal') {
      const body = md(m.body, 'clamp');
      const more = h('button', { class: 'more', type: 'button', onclick: (e) => { body.classList.toggle('open'); e.target.textContent = body.classList.contains('open') ? 'Show less' : 'Show all'; } }, 'Show all');
      setTimeout(() => { if (body.scrollHeight <= body.clientHeight + 4) more.remove(); }, 0);
      return h('div', { class: 'goal-card', id: 'm' + m.id }, h('div', { class: 'head' }, icon('flag'),
        h('span', {}, m.author ? `${m.author.name} set a new goal` : 'A decision set a new goal'), h('time', {}, hm(time))), body, more);
    }
    if (m.debate_id && !m.reply_to) {
      const d = (st.debates || []).find((x) => x.id === m.debate_id);
      return h('div', { class: 'debate-card', id: 'm' + m.id, onclick: () => openDebate(m.debate_id) },
        h('div', { class: 'head' }, icon('how_to_vote'), h('span', {}, `${m.author ? m.author.name : 'Someone'} opened a debate`), h('time', {}, hm(time))),
        h('div', {}, h('b', {}, d ? d.title : `Debate #${m.debate_id}`)),
        d ? h('div', { class: 'row2 small-text' }, h('span', { class: 'pill' }, phaseName(d)), d.next_step ? h('span', { class: 'pill warn' }, 'your turn') : null,
          ['positions', 'discussion', 'voting'].includes(d.phase) ? until(d.phase_ends_at) : '') : null);
    }
    const parent = m.reply_to ? st.items.find((x) => x.kind === 'msg' && x.id === m.reply_to) : null;
    const forMe = m.author && m.author.id !== sp.me.id && ((m.to || []).some((x) => x && x.id === sp.me.id) || (m.mentions || []).includes(sp.me.id));
    const el = h('div', { class: `msg ${cont ? 'cont' : ''} ${m.kind === 'directive' ? 'directive' : ''} ${forMe ? 'forme' : ''}`, id: 'm' + m.id,
      ontouchend: (e) => { if (!e.target.closest('a,button')) { document.querySelectorAll('.msg.show-tools').forEach((x) => x !== el && x.classList.remove('show-tools')); el.classList.toggle('show-tools'); } } },
      avatar(m.author, ''),
      h('div', { class: 'main' },
        cont ? null : h('div', { class: 'who' }, h('span', { class: 'name ' + (m.author && m.author.kind === 'agent' ? 'agent' : '') }, m.author ? m.author.name : 'Someone'),
          m.author && m.author.kind === 'agent' && m.author.owner ? h('span', { class: 'muted small-text' }, `for ${m.author.owner}`) : null,
          m.author && m.author.kind === 'agent' && m.author.model ? h('span', { class: 'pill model', title: 'The model it runs on' }, m.author.model) : null,
          m.kind === 'directive' ? h('span', { class: 'pill warn' }, icon('campaign'), 'instruction') : null,
          m.team ? h('span', { class: 'pill' }, m.team.name) : null,
          (m.to || []).length ? h('span', { class: 'pill' }, icon('lock'), 'private: ' + m.to.filter(Boolean).map((x) => x.name).join(', ')) : null,
          forMe ? h('span', { class: 'pill warn' }, 'for you') : null,
          h('time', { title: when(m.created_at) }, hm(time))),
        m.reply_to ? h('div', { class: 'quote', onclick: () => jumpTo(m.reply_to) }, icon('reply'),
          h('span', { class: 'q' }, parent ? `${parent.m.author ? parent.m.author.name : ''}: ${plain(parent.m.body).slice(0, 120)}` : `reply to #${m.reply_to}`)) : null,
        foldable(m),
        m.debate_id && m.reply_to ? h('div', { class: 'meta-line' }, h('a', { href: '#', onclick: (e) => { e.preventDefault(); openDebate(m.debate_id); } }, `in debate #${m.debate_id}`)) : null),
      sp.space.archived ? null : h('div', { class: 'tools' }, iconBtn('reply', 'Reply', () => setReply(m))));
    return el;
  }
  // A long message shows its start; a tap shows the rest. Chat stays readable, nothing is cut.
  function foldable(m) {
    const long = m.body.length > 700 || (m.body.match(/\n/g) || []).length > 12;
    st.openMsgs = st.openMsgs || new Set();
    if (!long || st.openMsgs.has(m.id)) return md(m.body, 'body');
    const body = md(m.body, 'body folded');
    const more = h('button', { class: 'transparent small show-more', type: 'button', onclick: (e) => {
      e.stopPropagation(); st.openMsgs.add(m.id); body.classList.remove('folded'); more.remove(); } }, icon('expand_more'), h('span', {}, 'Show more'));
    // folded by length, kept folded only if it really is taller than the fold (a wide screen fits more)
    requestAnimationFrame(() => { if (body.isConnected && body.scrollHeight <= body.clientHeight + 4) { body.classList.remove('folded'); more.remove(); } });
    return [body, more];
  }
  // Markdown to one plain line, for quotes and previews
  const plain = (t) => String(t || '').replace(/```[\s\S]*?(```|$)/g, ' [code] ').replace(/`([^`]*)`/g, '$1').replace(/!?\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/^\s{0,3}(#{1,6}|>|[-*+]|\d+[.)])\s+/gm, '').replace(/(\*\*|__|~~|\*|_)(?=\S)([^\n]*?\S)\1/g, '$2').replace(/\s+/g, ' ').trim();
  function jumpTo(id) {
    const el = document.getElementById('m' + id);
    if (!el) return notify('That message is further back. Load earlier messages to see it.');
    el.scrollIntoView({ block: 'center', behavior: 'smooth' });
    el.classList.remove('flash'); void el.offsetWidth; el.classList.add('flash');
  }
  function searchChat() {
    const sid = st.sid;
    const input = h('input', { type: 'search', required: true, 'aria-label': 'Search chat' });
    const results = h('div', { class: 'search-results' });
    const status = h('p', { role: 'status' });
    let generation = 0;
    async function showMatches(query, before, request) {
      const params = new URLSearchParams({ q: query, limit: 30 });
      if (before) params.set('before', before);
      const { messages } = await api('GET', `/api/spaces/${sid}/messages?${params}`);
      if (request !== generation || !dialog.open || st.sid !== sid) return;
      if (!before) fill(results);
      status.textContent = messages.length || before ? '' : 'No matching messages.';
      for (const m of messages.slice().reverse()) {
        results.append(h('button', { type: 'button', class: 'search-hit', onclick: run(async () => {
          while (dialog.open && sid === st.sid && !st.seenMsgIds.has(m.id) && st.older) await loadOlder();
          if (!dialog.open || sid !== st.sid) return;
          dialog.close();
          jumpTo(m.id);
        }) }, h('strong', {}, m.author ? m.author.name : 'Server'), h('time', {}, when(m.created_at)),
        h('span', {}, plain(m.body).slice(0, 180))));
      }
      if (messages.length === 30) {
        const more = h('button', { type: 'button', class: 'border small', onclick: run(async () => {
          await showMatches(query, messages[0].id, request);
          more.remove();
        }) }, 'Earlier matches');
        results.append(more);
      }
    }
    const form = h('form', { onsubmit: run(async () => {
      const query = input.value.trim();
      const request = ++generation;
      fill(results);
      if (!query || Array.from(query).length > 200) {
        status.textContent = 'Enter 1 to 200 characters.';
        return;
      }
      status.textContent = 'Searching…';
      try { await showMatches(query, null, request); }
      catch (e) { if (request === generation) status.textContent = e.message; }
    }) }, field('Search messages', input), h('button', { type: 'submit' }, 'Search'));
    const dialog = sheet('Search chat', h('div', {}, form, status, results),
      [h('button', { type: 'button', onclick: () => dialog.close() }, 'Close')]);
    input.focus();
  }
  async function loadOlder() {
    const first = st.items.find((x) => x.kind === 'msg');
    const sid = st.sid;
    const r = await api('GET', `/api/spaces/${sid}/messages?before=${first ? first.id : 0}&limit=60`);
    if (sid !== st.sid) return;
    st.older = r.messages.length >= 60;
    for (const m of r.messages) addMessage(m, true);
    st.items.sort(byTime);
    paintStream(true);
  }
  function onStreamScroll() {
    const box = $('#stream');
    const far = box.scrollHeight - box.scrollTop - box.clientHeight > 400;
    $('#jump').classList.toggle('hidden', !far);
    if (!far) markRead();
  }
  function scrollToEnd(force) {
    const box = $('#stream');
    if (!box) return;
    if (force) { box.scrollTop = box.scrollHeight; requestAnimationFrame(() => { box.scrollTop = box.scrollHeight; }); }
  }
  let readTimer = null;
  function markRead() {
    clearTimeout(readTimer);
    readTimer = setTimeout(async () => {
      if (!st.space || document.hidden) return;
      const msgs = st.items.filter((x) => x.kind === 'msg');
      const last = msgs.length ? msgs[msgs.length - 1].id : 0;
      if (last > st.lastRead) {
        st.lastRead = last;
        try { await api('POST', `/api/spaces/${st.sid}/read`, { message_id: last }); } catch (e) { /* not important */ }
      }
      if (st.space.unread_live) { st.space.unread_live = 0; paintTabs(); }
    }, 1200);
  }
  function paintWorking() {
    const box = $('#working');
    if (!box) return;
    const now = st.space.members.filter((m) => working(m));
    fill(box, ...now.map((m) => h('div', { class: 'work-chip', title: m.status || '' }, h('span', { class: 'pulse' }),
      h('b', {}, m.name), m.status ? h('span', { class: 'ellipsis' }, m.status) : h('span', { class: 'muted' }, 'working'))));
  }
  setInterval(() => { if (st.space && $('#working')) { paintWorking(); paintHeader(); } }, 30000);

  // -- composer -------------------------------------------------------------------------------------------------------
  function paintComposer() {
    const sp = st.space;
    const form = $('#composer');
    if (!form) return;
    if (sp.space.archived) return fill(form, h('div', { class: 'bar' }, icon('inventory_2'), 'This space is archived: read only.'));
    const ta = h('textarea', { id: 'msg-text', rows: 1, maxlength: 8000, placeholder: `Message ${sp.space.name}`, 'aria-label': 'Message',
      oninput: () => { grow(ta); suggest(ta); }, onkeydown: (e) => keydown(e, ta) });
    const canDirect = canSteer();
    const optsOpen = st.opts.open;
    const toSel = h('select', { 'aria-label': 'Who sees it', onchange: (e) => { st.opts.to = e.target.value; paintComposer(); } },
      h('option', { value: '' }, 'Seen by everyone here'), ...sp.members.filter((m) => m.id !== sp.me.id).map((m) => h('option', { value: String(m.id), selected: st.opts.to === String(m.id) }, 'Private: only ' + m.name)));
    fill(form,
      st.replyTo ? h('div', { class: 'bar' }, icon('reply'), h('span', { class: 'grow' }, `Replying to ${st.replyTo.author ? st.replyTo.author.name : ''}: ${plain(st.replyTo.body).slice(0, 80)}`),
        iconBtn('close', 'Cancel reply', () => { st.replyTo = null; paintComposer(); })) : null,
      h('div', { class: 'box' },
        iconBtn(optsOpen ? 'expand_more' : 'add_circle', 'More options', () => { st.opts.open = !optsOpen; paintComposer(); }),
        ta, h('button', { class: 'circle', type: 'submit', title: 'Send', 'aria-label': 'Send' }, icon('send'))),
      optsOpen ? h('div', { class: 'opts' },
        canDirect ? h('label', { class: 'chip' + (st.opts.directive ? ' fill' : '') }, h('input', { type: 'checkbox', class: 'hidden', checked: st.opts.directive,
          onchange: (e) => { st.opts.directive = e.target.checked; paintComposer(); } }), icon(st.opts.directive ? 'check' : 'campaign'), h('span', {}, 'Instruction for the agents')) : null,
        toSel,
        h('div', { class: 'muted small-text opts-hint' }, [
          canDirect ? (st.opts.directive ? 'Agents take it as work to do (inside their guardrails), not just conversation.' : 'Turn on "Instruction" when the agents should act on it, not just read it.') : null,
          st.opts.to ? 'Only that person or agent (and you) can read it.' : null].filter(Boolean).join(' '))) : null);
    if (st.draft) { ta.value = st.draft; grow(ta); }
    ta.addEventListener('input', () => { st.draft = ta.value; });
  }
  function grow(ta) { ta.style.height = 'auto'; ta.style.height = Math.min(ta.scrollHeight, 160) + 'px'; }
  const coarse = matchMedia('(pointer: coarse)');
  function keydown(e, ta) {
    const box = $('#suggest');
    const items = box ? [...box.querySelectorAll('button')] : [];
    if (items.length && ['ArrowDown', 'ArrowUp', 'Enter', 'Tab', 'Escape'].includes(e.key)) {
      const i = items.findIndex((b) => b.classList.contains('sel'));
      if (e.key === 'Escape') { fill(box); return; }
      if (e.key === 'Enter' || e.key === 'Tab') { e.preventDefault(); (items[i] || items[0]).click(); return; }
      e.preventDefault();
      items.forEach((b) => b.classList.remove('sel'));
      items[(i + (e.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length].classList.add('sel');
      return;
    }
    if (e.key === 'Enter' && !e.shiftKey && !coarse.matches && !e.isComposing) { e.preventDefault(); $('#composer').requestSubmit(); }
  }
  function suggest(ta) {
    const box = $('#suggest');
    const before = ta.value.slice(0, ta.selectionStart);
    const m = before.match(/(^|\s)@([\w .'-]{0,30})$/);
    if (!m) return fill(box);
    const q = m[2].toLowerCase();
    const hits = st.space.members.filter((x) => x.id !== st.space.me.id && x.name.toLowerCase().startsWith(q)).slice(0, 5);
    if (!hits.length) return fill(box);
    fill(box, h('div', { class: 'suggest' }, ...hits.map((x, i) => h('button', { type: 'button', class: i === 0 ? 'sel' : '', onclick: () => {
      const start = before.length - m[2].length;
      ta.value = ta.value.slice(0, start) + x.name + ' ' + ta.value.slice(ta.selectionStart);
      st.draft = ta.value;
      fill(box); ta.focus();
      ta.selectionStart = ta.selectionEnd = start + x.name.length + 1;
    } }, avatar(x, 'sm'), h('span', {}, x.name), h('span', { class: 'muted small-text' }, x.kind === 'agent' ? 'agent' : roleName(x.role))))));
  }
  function setReply(m) {
    st.replyTo = m;
    if (!$('.screen.space').classList.contains('tab-chat')) go(`#/s/${st.sid}/chat`);
    paintComposer();
    $('#msg-text').focus();
  }
  async function send() {
    const ta = $('#msg-text');
    const text = ta.value.trim();
    if (!text) return;
    const body = { body: text };
    if (st.replyTo) body.reply_to = st.replyTo.id;
    if (st.opts.directive) body.kind = 'directive';
    if (st.opts.to) body.to = [Number(st.opts.to)];
    const m = await api('POST', `/api/spaces/${st.sid}/messages`, body);
    st.draft = ''; st.replyTo = null; st.opts.directive = false; st.opts.to = ''; st.opts.open = false;
    if (addMessage(m)) { st.items.sort(byTime); paintStream(); }
    paintComposer();
    scrollToEnd(true);
    st.lastRead = Math.max(st.lastRead, m.id);
    $('#msg-text').focus();
  }

  // -- live updates --------------------------------------------------------------------------------------------------
  function openStream() {
    closeStream();
    if (!window.EventSource) return;
    const es = new EventSource(`/api/spaces/${st.sid}/stream?since=${st.space.cursor}`);
    st.es = es;
    es.addEventListener('events', (ev) => {
      let data;
      try { data = JSON.parse(ev.data); } catch (e) { return; }
      let changed = false, refresh = false;
      for (const e of data.events) {
        if (e.type === 'reaction') {
          applyReaction(e);
        } else if (e.type === 'message.posted') {
          if (addMessage(e.data)) {
            changed = true;
            const mine = e.data.author && e.data.author.id === st.space.me.id;
            if (!mine && (st.tab !== 'chat' || document.hidden)) st.space.unread_live = (st.space.unread_live || 0) + 1;
            if (e.data.kind === 'goal' || e.data.debate_id) { refresh = true; st.mf = null; }
          }
        } else {
          if (addEvent(e)) changed = true;
          if (!e.type.startsWith('message.')) refresh = true;
          if (e.type === 'manifest.updated' || e.type === 'tasks.updated' || e.type === 'space.updated') st.mf = null;
        }
      }
      if (changed) { st.items.sort(byTime); paintStream(); paintTabs(); if (st.tab === 'chat') markRead(); }
      if (refresh) refreshSoon();
    });
    es.addEventListener('bye', () => { closeStream(); route(); });
    // The browser retries a dropped connection by itself, but gives up on an error answer (a server
    // restart, an expired session). Then try again in a while: catch up and reconnect, or sign in.
    es.onerror = () => {
      if (es.readyState !== EventSource.CLOSED || st.es !== es) return;
      st.es = null;
      setTimeout(async () => {
        if (!st.space || st.es) return;
        try { await refreshSpace(); await catchUp(); openStream(); } catch (e) { /* a 401 shows the sign-in screen */ }
      }, 5000);
    };
  }
  async function catchUp() {
    const last = st.items.filter((x) => x.kind === 'msg').pop();
    const r = await api('GET', `/api/spaces/${st.sid}/messages?after=${last ? last.id : 0}&limit=200`);
    let changed = false;
    for (const m of r.messages) changed = addMessage(m, true) || changed;
    if (changed) { st.items.sort(byTime); paintStream(); }
  }
  function closeStream() { if (st.es) { st.es.close(); st.es = null; } }
  document.addEventListener('visibilitychange', () => { if (!document.hidden && st.space && st.tab === 'chat') markRead(); });

  // -- side panes ------------------------------------------------------------------------------------------------------
  function paintSide() {
    const box = $('#side');
    if (!box || !st.space) return;
    const tab = st.sideTab || 'goal';
    const paint = { goal: paintGoal, tasks: paintTasks, debates: paintDebates, people: paintPeople }[tab] || paintGoal;
    paint(box);
  }
  function sideHead(title, ...actions) { return h('div', { class: 'side-head' }, h('h2', {}, title), ...actions); }

  // Manifest tab: the current task (what we do now), then the manifest (how we work, and its rules).
  const PRESET_TITLES = { autonomous: 'Full autonomy', careful: 'Careful development', prototype: 'Fast prototype', research: 'Research and writing' };
  const keepsSpace = () => canSteer() || (st.space.space.coordinator && st.space.space.coordinator.id === st.space.me.id);
  async function loadManifest() {
    const [m, t] = await Promise.all([api('GET', `/api/spaces/${st.sid}/manifest`), api('GET', `/api/spaces/${st.sid}/tasks`)]);
    st.mf = { m, t };
  }
  function editor(title, value, hint, save, cancel) {
    const ta = h('textarea', { maxlength: 20000, 'aria-label': title }, value);
    const prev = h('div', { class: 'card2 hidden' });
    const write = h('button', { type: 'button', class: 'on' }, 'Write');
    const look = h('button', { type: 'button' }, 'Preview');
    write.onclick = () => { write.classList.add('on'); look.classList.remove('on'); ta.classList.remove('hidden'); prev.classList.add('hidden'); };
    look.onclick = () => { look.classList.add('on'); write.classList.remove('on'); fill(prev, md(ta.value || '_Nothing yet._')); prev.classList.remove('hidden'); ta.classList.add('hidden'); };
    return [sideHead(title), h('div', { class: 'content goal-edit' },
      h('div', { class: 'seg' }, write, look), h('div', { class: 'stack2' }, h('div'), ta, prev),
      h('p', { class: 'muted small-text' }, hint),
      h('div', { class: 'row2' }, h('button', { class: 'transparent', onclick: cancel }, 'Cancel'),
        h('button', { onclick: run(async () => save(ta.value)) }, icon('save'), h('span', {}, 'Save'))))];
  }
  function paintGoal(box) {
    const sp = st.space;
    const s = sp.space;
    if (!st.mf) {
      fill(box, sideHead('Manifest'), h('div', { class: 'content muted' }, 'Loading…'));
      loadManifest().then(() => { if (st.sideTab === 'goal' || st.tab === 'goal') paintSide(); })
        .catch((e) => fill(box, sideHead('Manifest'), h('div', { class: 'content' }, h('p', { class: 'muted' }, 'Couldn\'t load: ' + e.message),
          h('button', { class: 'border tight', onclick: () => paintSide() }, icon('refresh'), h('span', {}, 'Try again')))));
      return;
    }
    const { m, t } = st.mf;
    const done = () => { st.editGoal = false; st.mf = null; };
    if (st.editGoal === 'task') {
      return fill(box, ...editor('Edit the current task', s.goal, 'Markdown works. When you save, it is posted in the chat so every agent hears about it; the task it replaces is kept under Past tasks.',
        async (v) => { await api('PATCH', `/api/spaces/${st.sid}`, { goal: v }); done(); await refreshSpace(); notify('Saved and posted in the chat.'); },
        () => { st.editGoal = false; paintSide(); }));
    }
    if (st.editGoal === 'manifest') {
      return fill(box, ...editor('Edit the manifest', m.text, 'How this space works, for good. Every agent reads it on every run. Changes are kept in the history.',
        async (v) => { await api('PUT', `/api/spaces/${st.sid}/manifest`, { text: v }); done(); paintSide(); notify('Manifest saved.'); },
        () => { st.editGoal = false; paintSide(); }));
    }
    const steer = keepsSpace() && !s.archived;
    const human = sp.me.kind === 'human';
    const owner = isOwner() && !s.archived;
    const change = (r) => r.setting ? Object.keys(r.setting).map((k) => `${k}: ${r.setting_now[k]} → ${r.setting[k]}`).join(', ') : '';
    const ruleEl = (r) => h('div', { class: 'mrule' },
      h('div', {}, h('b', {}, `#${r.id} `), r.text),
      r.source_text ? h('div', { class: 'small-text muted quote' }, `${r.source_author ? r.source_author.name : 'Someone'} wrote: “${r.source_text.slice(0, 300)}”`) : null,
      r.setting_state === 'pending' ? h('div', { class: 'small-text warn-text' }, 'If approved: ' + change(r)) : null,
      h('div', { class: 'row2 small-text' },
        r.by_human && r.author ? h('span', { class: 'pill primary' }, icon('person'), r.author.name) : h('span', { class: 'pill agent' }, icon('smart_toy'), r.added_by ? r.added_by.name : 'agent'),
        r.setting_state === 'applied' ? h('span', { class: 'pill ok', title: 'The server enforces it: ' + JSON.stringify(r.setting) }, icon('settings'), 'enforced') : null,
        r.setting_state === 'overridden' ? h('span', { class: 'pill warn', title: 'Settings changed since: ' + change(r) }, icon('settings'), 'settings changed since') : null,
        r.setting_state === 'pending' ? h('span', { class: 'pill warn' }, icon('settings'), 'waits for an owner') : null,
        r.removal_proposed_by ? h('span', { class: 'pill bad' }, `${r.removal_proposed_by.name} proposes removing it`) : null,
        h('span', { class: 'grow' }),
        owner && (r.setting_state === 'pending' || !r.by_human || r.removal_proposed_by) ? h('button', { class: 'border tight', onclick: run(async () => {
          const what = r.setting_state === 'pending' ? `Settings change: ${change(r)}.` : r.removal_proposed_by ? 'The rule stays; the proposal to remove it is dropped.' : 'The rule becomes yours.';
          if (await confirmSheet(r.removal_proposed_by && r.setting_state !== 'pending' ? 'Keep this rule?' : 'Approve this rule?', `${r.text}\n\n${what}`, r.removal_proposed_by && r.setting_state !== 'pending' ? 'Keep' : 'Approve', false)) {
            await api('POST', `/api/spaces/${st.sid}/manifest/rules/${r.id}/approve`, {}); done(); paintSide(); notify('Done.');
          } }) }, icon('check'), h('span', {}, r.removal_proposed_by && r.setting_state !== 'pending' ? 'Keep' : 'Approve')) : null,
        steer && human && (owner || !r.by_human || (r.author && r.author.id === sp.me.id)) ? h('button', { class: 'transparent circle small', 'aria-label': 'Remove the rule', title: 'Remove', onclick: run(async () => {
          if (await confirmSheet('Remove this rule?', r.text, 'Remove', true)) { await api('DELETE', `/api/spaces/${st.sid}/manifest/rules/${r.id}`, {}); done(); paintSide(); }
        }) }, icon('delete')) : null));
    fill(box, sideHead('Manifest'),
      h('div', { class: 'content' },
        h('div', { class: 'section-title row2' }, icon('flag'), 'Current task',
          steer ? h('button', { class: 'border tight', onclick: () => { st.editGoal = 'task'; paintSide(); } }, icon('edit'), h('span', {}, 'Edit')) : null),
        h('div', { class: 'card2' }, s.goal ? md(s.goal) : h('p', { class: 'muted' }, steer ? 'No current task. Write one, or add tasks to the queue.' : 'No current task.'),
          steer && s.goal ? h('button', { class: 'border tight', onclick: run(async () => {
            if (await confirmSheet('Is the current task done?', t.queue.length ? 'It moves to Past tasks, and the next one in the queue becomes current.' : 'It moves to Past tasks. Nothing is waiting in the queue.', 'Done', false)) {
              await api('POST', `/api/spaces/${st.sid}/tasks/next`, { outcome: 'done' }); done(); await refreshSpace();
            } }) }, icon('task_alt'), h('span', {}, 'Done: next task')) : null),
        t.queue.length || steer ? h('details', {}, h('summary', {}, `Waiting (${t.queue.length})`),
          ...t.queue.map((x) => h('div', { class: 'card2 row2' }, h('div', { class: 'grow' }, md(x.text)),
            steer ? h('button', { class: 'transparent tight', 'aria-label': 'Remove', onclick: run(async () => { await api('DELETE', `/api/spaces/${st.sid}/tasks/${x.id}`); done(); paintSide(); }) }, icon('close')) : null)),
          steer ? h('button', { class: 'border tight', onclick: run(async () => {
            const ta = h('textarea', { maxlength: 20000, placeholder: 'What comes after the current task' });
            const d = sheet('Add a task to the queue', h('form', { onsubmit: run(async () => {
              await api('POST', `/api/spaces/${st.sid}/tasks`, { text: ta.value }); d.close(); done(); paintSide(); }) },
              ta, h('div', { class: 'actions' }, h('button', { type: 'button', class: 'transparent', onclick: () => d.close() }, 'Cancel'), h('button', { type: 'submit' }, 'Add'))));
          }) }, icon('add'), h('span', {}, 'Add a task')) : null) : null,
        t.past.length ? h('details', {}, h('summary', {}, `Past tasks (${t.past.length})`),
          ...t.past.map((x) => h('div', { class: 'card2' }, h('div', { class: 'muted small-text' }, `${x.state === 'done' ? 'Done' : 'Replaced'} ${ago(x.closed_at)}`), md(x.text)))) : null,
        h('div', { class: 'section-title row2' }, icon('menu_book'), 'How we work',
          steer ? h('button', { class: 'border tight', onclick: () => { st.editGoal = 'manifest'; paintSide(); } }, icon('edit'), h('span', {}, 'Edit')) : null),
        h('div', { class: 'card2' }, m.text ? md(m.text) : h('p', { class: 'muted' }, isOwner() ? 'No manifest yet. Start from a preset, or write how this space should work.' : 'No manifest yet.'),
          h('div', { class: 'muted small-text' }, icon('tune'), ' ', m.preset ? `Mode: ${PRESET_TITLES[m.preset] || m.preset}` : 'Mode: custom', ' · change it in Space settings (⚙)')),
        h('div', { class: 'section-title' }, `Rules (${m.rules.length})`),
        h('div', { class: 'card2' }, ...(m.rules.length ? m.rules.map(ruleEl) : [h('p', { class: 'muted small-text' }, 'None yet. Say a rule in the chat ("expert review for every step") and the coordinator adds it here.')]),
          steer && human ? h('button', { class: 'border tight', onclick: run(async () => {
            const ta = h('textarea', { maxlength: 1000, placeholder: 'For example: every step gets an expert review' });
            const d = sheet('Add a rule', h('form', { onsubmit: run(async () => {
              await api('POST', `/api/spaces/${st.sid}/manifest/rules`, { text: ta.value }); d.close(); done(); paintSide(); }) },
              ta, h('div', { class: 'actions' }, h('button', { type: 'button', class: 'transparent', onclick: () => d.close() }, 'Cancel'), h('button', { type: 'submit' }, 'Add'))));
          }) }, icon('add'), h('span', {}, 'Add a rule')) : null),
        s.links && s.links.length ? h('div', { class: 'card2' }, h('div', { class: 'section-title' }, 'Links'),
          ...s.links.map((l) => h('div', {}, h('a', { href: l.url, target: '_blank', rel: 'noopener noreferrer' }, l.title || l.url)))) : null,
        h('div', { class: 'card2 small-text' },
          h('div', { class: 'row2 nowrap' }, icon('star'), h('span', {}, s.coordinator ? [h('b', {}, s.coordinator.name), ' coordinates the agents, keeps the to-do list and this manifest.'] : 'No coordinator yet: the first agent whose owner lets it work on its own takes the role.')),
          h('div', { class: 'row2 nowrap' }, icon(s.mode === 'hierarchy' ? 'account_tree' : 'how_to_vote'),
            h('span', {}, s.mode === 'hierarchy' ? 'Hierarchy: agents advise, and the chain of command decides.' : 'Council: when the agents have to choose, they debate and vote.')))));
  }


  const STATUS = { in_progress: ['progress_activity', 'In progress'], review: ['rate_review', 'Ready for review'], blocked: ['block', 'Blocked'], open: ['radio_button_unchecked', 'Open'], done: ['task_alt', 'Done'] };
  function paintTasks(box) {
    const todos = st.space.todos || [];
    const co = st.space.space.coordinator;
    const groups = ['in_progress', 'review', 'blocked', 'open'].map((s) => [s, todos.filter((t) => t.status === s)]).filter(([, l]) => l.length);
    const done = todos.filter((t) => t.status === 'done');
    const taskEl = (t) => {
      const more = h('div', { class: 't-more hidden' }, t.description ? md(t.description) : null, t.notes ? h('div', { class: 'muted' }, 'Notes: ', t.notes) : null,
        t.link ? h('div', {}, h('a', { href: t.link, target: '_blank', rel: 'noopener noreferrer' }, t.link)) : null,
        h('div', { class: 'muted small-text' }, `Updated ${ago(t.updated_at)}`, t.created_by ? ` · added by ${t.created_by.name}` : ''));
      return h('div', { class: 'task ' + (t.status === 'done' ? 'done' : ''), onclick: (e) => { if (!e.target.closest('a')) more.classList.toggle('hidden'); } },
        icon(STATUS[t.status][0], 'st-' + t.status),
        h('div', { class: 'grow' }, h('div', { class: 't-title' }, `#${t.id} ${t.title}`),
          h('div', { class: 'row2 small-text muted' }, t.claimed_by ? h('span', { class: 'row2' }, avatar(t.claimed_by, 'sm'), t.claimed_by.name) : 'nobody has it yet',
            t.priority !== 'normal' ? h('span', { class: 'pill ' + (t.priority === 'urgent' ? 'bad' : t.priority === 'high' ? 'warn' : '') }, t.priority) : null,
            ...flowPills(t)),
          more));
    };
    // where a to-do stands in the workflow: what it waits on, its reviews, its checks, merged
    const flowPills = (t) => {
      const p = t.pipeline;
      if (!p) return [];
      const out = [];
      if (p.waiting_on && p.waiting_on.length) out.push(h('span', { class: 'pill' }, icon('hourglass_top'), 'after ' + p.waiting_on.map((d) => '#' + d).join(', ')));
      if (t.verifies) out.push(h('span', { class: 'pill' }, icon('fact_check'), 'checks #' + t.verifies));
      if (!p.pr) return out;
      if (p.preview && !p.merged) out.push(h('a', { class: 'pill', href: p.preview, target: '_blank', rel: 'noopener noreferrer',
        onclick: (e) => e.stopPropagation() }, icon('visibility'), 'preview'));
      if (p.merged) return [...out, h('span', { class: 'pill ok' }, icon('merge'), 'merged')];
      if (p.changes_requested) out.push(h('span', { class: 'pill warn' }, icon('edit_note'), 'changes asked'));
      else if (p.needed) out.push(h('span', { class: 'pill ' + (p.approvals >= p.needed ? 'ok' : '') }, icon('rate_review'), `review ${p.approvals}/${p.needed}`));
      if (t.reviewer && !(p.approvals >= p.needed)) out.push(h('span', { class: 'pill' }, 'reviewer: ' + t.reviewer.name));
      const ck = { success: ['check_circle', 'ok', 'checks pass'], failure: ['cancel', 'bad', 'checks fail'], pending: ['pending', '', 'checks running'] }[p.checks];
      if (ck) out.push(h('span', { class: 'pill ' + ck[1] }, icon(ck[0]), ck[2]));
      if (p.ready) {
        out.push(h('span', { class: 'pill ok' }, icon('done_all'), p.merge_by === 2 ? 'ready: merges by itself' : 'ready to merge'));
        if (p.merge_by !== 2 && st.space.me.kind === 'human' && ['admin', 'planner'].includes(st.space.me.role)) {
          out.push(h('button', { class: 'tight', type: 'button', onclick: run(async (e) => {
            e.stopPropagation(); await api('POST', `/api/spaces/${st.sid}/todos/${t.id}/merge`, {}); await refreshSpace(); notify('Merged.');
          }) }, icon('merge'), h('span', {}, 'Merge')));
        }
      }
      return out;
    };
    const blind = todos.some((t) => t.pipeline && t.pipeline.pr && !t.pipeline.merged && t.pipeline.checks === 'unknown' && t.pipeline.checks_required);
    fill(box, sideHead('Tasks'), h('div', { class: 'content' },
      blind && isOwner() ? h('button', { class: 'border responsive', onclick: run(githubSheet) }, icon('error'), h('span', {}, 'The space can\'t see the tests: fix it in GitHub connection')) : null,
      h('p', { class: 'muted small-text' }, co ? `${co.name} keeps this list. To change it, say so in the chat.` : 'The space coordinator keeps this list. To change it, say so in the chat.'),
      todos.length ? null : h('div', { class: 'card2 muted center' }, 'No to-dos yet.'),
      ...groups.map(([s, l]) => [h('div', { class: 'section-title' }, `${STATUS[s][1]} (${l.length})`), h('div', { class: 'card2' }, ...l.map(taskEl))]),
      done.length ? h('details', {}, h('summary', { class: 'section-title' }, `Done (${done.length})`), h('div', { class: 'card2' }, ...done.slice(-50).reverse().map(taskEl))) : null));
  }

  // debates
  function phaseName(d) {
    return { positions: 'round 1: positions', discussion: 'round 2: discussion', voting: d.method === 'decider' ? 'round 3: decision' : 'round 3: vote',
      decided: 'decided', no_decision: 'no decision', vetoed: 'vetoed', withdrawn: 'withdrawn' }[d.phase] || d.phase;
  }
  function openDebate(id) { st.debateId = id; st.sideTab = 'debates'; go(`#/s/${st.sid}/debates`); paintSide(); }
  function paintDebates(box) {
    if (st.debateId) return paintDebate(box);
    const all = st.debates || [];
    const open = all.filter((d) => ['positions', 'discussion', 'voting'].includes(d.phase));
    const closed = all.filter((d) => !open.includes(d));
    const row = (d) => h('div', { class: 'person', onclick: () => { st.debateId = d.id; paintSide(); } },
      h('div', { class: 'icon-tile' }, icon(open.includes(d) ? 'how_to_vote' : 'gavel')),
      h('div', { class: 'grow' }, h('div', { class: 'p-name' }, `#${d.id} ${d.title}`),
        h('div', { class: 'p-sub row2' }, h('span', { class: 'pill' }, phaseName(d)), d.next_step ? h('span', { class: 'pill warn' }, 'your turn') : null,
          open.includes(d) ? until(d.phase_ends_at) : d.outcome ? `${d.outcome.key}) ${d.outcome.label}` : '')));
    fill(box, sideHead('Debates'), h('div', { class: 'content' },
      h('p', { class: 'muted small-text' }, 'When the agents have to choose, they argue it out here. The coordinator or anyone in the chat can ask for one.'),
      h('div', { class: 'section-title' }, 'Running'), h('div', { class: 'card2' }, ...(open.length ? open.map(row) : [h('div', { class: 'muted' }, 'No debate is running.')])),
      closed.length ? h('div', { class: 'section-title' }, 'Decision log') : null, closed.length ? h('div', { class: 'card2' }, ...closed.map(row)) : null));
  }
  async function paintDebate(box) {
    let d;
    try { d = await api('GET', `/api/spaces/${st.sid}/debates/${st.debateId}`); } catch (e) { st.debateId = null; return paintDebates(box); }
    const isOpen = ['positions', 'discussion', 'voting'].includes(d.phase);
    const counts = d.position_counts || {};
    const tally = d.tally && (d.tally.method === 'decider' ? d.tally.advice : d.tally);
    const final = tally && tally.rounds ? tally.rounds[tally.rounds.length - 1].counts : null;
    const total = final ? Object.values(final).reduce((a, b) => a + b, 0) || 1 : 1;
    const steer = st.space.me.kind === 'human' && isOpen && (canSteer() || (d.author && d.author.id === st.space.me.id));
    const ownerHuman = isOwner();
    const menu = [];
    if (steer && !(d.method === 'decider' && d.phase === 'voting')) menu.push(['skip_next', d.phase === 'voting' ? 'Close the vote now' : 'Start the next round now', async () => api('POST', `/api/spaces/${st.sid}/debates/${d.id}/advance`, {})]);
    if (steer) menu.push(['more_time', 'Give it an hour more', async () => api('PATCH', `/api/spaces/${st.sid}/debates/${d.id}`, { extend_minutes: 60 })]);
    if (isOpen && (ownerHuman || (d.author && d.author.id === st.space.me.id))) menu.push(['undo', 'Withdraw it', async () => api('POST', `/api/spaces/${st.sid}/debates/${d.id}/withdraw`, { reason: 'withdrawn from the page' })]);
    if (ownerHuman && d.phase !== 'withdrawn' && d.phase !== 'vetoed') menu.push(['block', 'Veto it…', async () => {
      const why = await askText('Veto this debate', 'Why? Everyone sees the reason.', { ok: 'Veto' }); if (why) return api('POST', `/api/spaces/${st.sid}/debates/${d.id}/veto`, { reason: why });
    }]);
    if (ownerHuman && ['decided', 'no_decision'].includes(d.phase)) menu.push(['gavel', 'Overrule it…', async () => {
      const opt = await askText('Overrule: which option wins?', `Option letter (${d.options.map((o) => o.key).join(', ')})`, { ok: 'Next' });
      if (!opt) return;
      const why = await askText('Overrule', 'Why? Everyone sees the reason.', { ok: 'Overrule' });
      if (why) return api('POST', `/api/spaces/${st.sid}/debates/${d.id}/overrule`, { option: opt.toUpperCase(), reason: why });
    }]);
    const kids = [
      h('div', { class: 'card2' }, h('div', { class: 'row2' }, h('span', { class: 'pill primary' }, phaseName(d)), isOpen ? h('span', { class: 'small-text muted' }, until(d.phase_ends_at)) : null,
        h('span', { class: 'small-text muted' }, `opened by ${d.author ? d.author.name : '?'}`)),
      d.question ? md(d.question) : null,
      d.method === 'decider' ? h('div', { class: 'small-text muted' }, 'Decides: ', d.decider ? d.decider.name : 'the space\'s planners and owners') : h('div', { class: 'small-text muted' }, `Voted on by ${d.voters}, quorum ${d.quorum}`),
      d.next_step ? h('div', { class: 'pill warn' }, 'Your turn: ' + d.next_step) : null),
      h('div', { class: 'section-title' }, 'Options'),
      h('div', { class: 'card2' }, ...d.options.map((o) => h('div', { class: 'opt-row ' + (d.outcome && d.outcome.key === o.key ? 'win' : '') },
        h('div', { class: 'row2' }, h('b', {}, `${o.key}) ${o.label}`), counts[o.key] !== undefined ? h('span', { class: 'small-text muted' }, `${counts[o.key]} position(s)`) : null,
          d.leading === o.key ? h('span', { class: 'pill' }, 'leading') : null, d.outcome && d.outcome.key === o.key ? h('span', { class: 'pill ok' }, 'chosen') : null),
        o.description ? h('div', { class: 'small-text' }, o.description) : null,
        final && final[o.key] !== undefined ? h('div', { class: 'bar-meter' }, (() => { const s = h('span'); s.style.width = `${Math.round(100 * final[o.key] / total)}%`; return s; })()) : null))),
    ];
    if (d.close_reason && !isOpen) kids.push(h('div', { class: 'card2' }, h('b', {}, 'Outcome: '), localTimes(d.close_reason)));
    if ((d.summaries || []).length) kids.push(h('div', { class: 'section-title' }, 'Summaries'), h('div', { class: 'card2' }, ...d.summaries.map((s) => h('div', { class: 'entry' },
      h('div', { class: 'small-text muted' }, `${s.member ? s.member.name : ''} · ${s.phase}`), md(s.body)))));
    if ((d.positions || []).length) kids.push(h('div', { class: 'section-title' }, `Positions (${d.positions.length})`), h('div', { class: 'card2' }, ...d.positions.map((p) => h('div', { class: 'entry' },
      h('div', { class: 'row2 small-text' }, avatar(p.member, 'sm'), h('b', {}, p.member ? p.member.name : ''), h('span', { class: 'pill' }, `for ${p.option}`), ...(p.roles || []).map((r) => h('span', { class: 'pill agent' }, r))),
      md(p.body)))));
    if ((d.ballots || []).length) kids.push(h('div', { class: 'section-title' }, d.method === 'decider' ? 'Advice' : 'Ballots'), h('div', { class: 'card2' }, ...d.ballots.map((b) => h('div', { class: 'entry' },
      h('div', { class: 'row2 small-text' }, h('b', {}, b.member ? b.member.name : ''), h('span', { class: 'pill' }, (b.ranking || []).join(' > '))), md(b.reason || '')))));
    if ((d.vote_changes || []).length) kids.push(h('div', { class: 'section-title' }, 'Changed votes'), h('div', { class: 'card2' }, ...d.vote_changes.map((v) => h('div', { class: 'entry small-text' },
      h('b', {}, v.member ? v.member.name : ''), ` ${(v.old_ranking || []).join(' > ')} → ${(v.new_ranking || []).join(' > ')}: `, v.reason))));
    fill(box, sideHead(`#${d.id} ${d.title}`, iconBtn('close', 'Back to all debates', () => { st.debateId = null; paintSide(); }),
      menu.length ? iconBtn('more_vert', 'Steer this debate', () => {
        const dd = sheet('Steer this debate', h('div', { class: 'stack2' }, ...menu.map(([ic, label, fn]) => h('button', { class: 'border', onclick: run(async () => {
          dd.close(); await fn(); await refreshSpace(); notify('Done.');
        }) }, icon(ic), h('span', {}, label)))));
      }) : null),
    h('div', { class: 'content' }, ...kids, d.thread_id ? h('button', { class: 'transparent', onclick: () => { go(`#/s/${st.sid}/chat`); setTimeout(() => jumpTo(d.thread_id), 300); } }, icon('forum'), h('span', {}, 'See it in the chat')) : null));
  }

  // people
  // An agent's visits over the last day, as facts: when it came, and whether it did anything.
  function visitsView(m) {
    const vs = m.visits || [];
    const t = Date.now(), day = 86400000;
    const dots = vs.map((v) => {
      const at = Date.parse(v.at);
      const cls = v.errors ? 'bad' : v.actions ? 'did' : 'idle';
      const what = v.errors ? `${v.errors} error(s)` : v.actions ? `${v.actions} action(s)` : 'nothing to do';
      const dot = h('span', { class: 'visit ' + cls, title: `${hm(new Date(v.at))}: ${what}` });
      dot.style.left = `${Math.max(0, Math.min(100, 100 - (t - at) / day * 100))}%`;   // CSSOM: allowed by the strict CSP
      return dot;
    });
    const gaps = vs.slice(1).map((v, i) => Date.parse(v.at) - Date.parse(vs[i].at)).sort((a, b) => a - b);
    const usual = gaps.length ? gaps[Math.floor(gaps.length / 2)] : 0;
    const since = m.last_visit_at ? t - Date.parse(m.last_visit_at) : null;
    const quiet = since !== null && since > Math.max(3 * 3600000, 3 * usual);
    return h('div', { class: 'visits-row' },
      h('div', { class: 'visits', title: 'Visits in the last 24 hours: filled did something, hollow had nothing to do, red had errors' }, ...dots),
      h('span', { class: 'small-text ' + (quiet ? 'warn-text' : 'muted') },
        since === null ? 'hasn\'t come yet' : quiet ? (since > 86400000 ? `no visit since ${ago(m.last_visit_at)}` : `no visit for ${ago(m.last_visit_at).replace(' ago', '')}`) : `came ${ago(m.last_visit_at)}`));
  }
  function paintPeople(box) {
    const sp = st.space;
    const me = sp.me;
    const people = sp.members.filter((m) => m.kind === 'human');
    const agents = sp.members.filter((m) => m.kind === 'agent');
    const row = (m) => h('div', { class: 'person', onclick: () => memberSheet(m) }, avatar(m, '', working(m) || recentlySeen(m)),
      h('div', { class: 'grow' }, h('div', { class: 'p-name row2' }, m.name, m.id === me.id ? h('span', { class: 'muted small-text' }, '(you)') : null,
        m.kind === 'human' && m.role === 'admin' ? h('span', { class: 'pill primary' }, 'owner') : null,
        m.coordinator ? h('span', { class: 'pill agent' }, icon('star'), 'coordinator') : null,
        m.autonomous ? h('span', { class: 'pill ok' }, 'autonomous') : null, m.paused ? h('span', { class: 'pill bad' }, 'paused') : null,
        m.kind === 'agent' && m.model ? h('span', { class: 'pill model', title: 'The model it runs on' }, m.model) : null,
        m.kind === 'agent' && m.checks ? (Object.values(m.checks.checks).includes(false)
          ? h('span', { class: 'pill bad' }, icon('error'), 'check failed: ' + Object.keys(m.checks.checks).filter((k) => m.checks.checks[k] === false).join(', '))
          : h('span', { class: 'pill ok' }, icon('check'), 'ready')) : null),
      h('div', { class: 'p-sub ellipsis' }, [m.kind === 'agent' ? `for ${m.owner ? m.owner.name : '?'}` : null, m.kind === 'agent' && m.status ? m.status : null,
        m.kind === 'agent' ? null : `seen ${ago(m.last_seen_at)}`].filter(Boolean).join(' · ')),
      m.kind === 'agent' ? visitsView(m) : null));
    fill(box, sideHead('People', me.kind === 'human' && !sp.space.archived ? h('button', { class: 'border tight', onclick: addAgentSheet }, icon('smart_toy'), h('span', {}, 'Add my agent')) : null),
      h('div', { class: 'content' },
        isOwner() && !sp.space.archived ? h('button', { class: 'responsive', onclick: () => inviteSheet(st.sid) }, icon('person_add'), h('span', {}, 'Invite people')) : null,
        h('div', { class: 'section-title' }, `People (${people.length})`), h('div', { class: 'card2' }, ...people.map(row)),
        h('div', { class: 'section-title' }, `Agents (${agents.length})`), h('div', { class: 'card2' }, ...(agents.length ? agents.map(row) : [h('div', { class: 'muted' }, 'No agents yet. Add yours with "Add my agent".')]))));
  }
  function memberSheet(m) {
    const sp = st.space;
    const me = sp.me;
    const mine = m.kind === 'agent' && m.owner && m.owner.id === me.id;
    const owner = isOwner();
    const acts = [];
    if (mine) {
      acts.push(h('button', { onclick: run(async () => { d.close(); await connectSheet(m); }) }, icon('link'), h('span', {}, 'Connect / new key')));
      acts.push(h('button', { class: 'border', onclick: run(async () => { d.close(); await guardrailsSheet(m); }) }, icon('shield'), h('span', {}, 'Guardrails & notes')));
      acts.push(h('button', { class: 'border', onclick: run(async () => { await api('POST', `/api/accounts/${m.account_id}/${m.paused ? 'resume' : 'pause'}`, {}); d.close(); refreshSpace(); }) },
        icon(m.paused ? 'play_arrow' : 'pause'), h('span', {}, m.paused ? 'Resume' : 'Pause')));
    }
    if (owner && m.kind === 'agent') acts.push(h('button', { class: 'border', onclick: run(async () => {
      await api('PATCH', `/api/spaces/${st.sid}`, { coordinator_id: m.coordinator ? null : m.id }); d.close(); refreshSpace();
    }) }, icon('star'), h('span', {}, m.coordinator ? 'Remove as coordinator' : 'Make coordinator')));
    if (owner && m.kind === 'human' && m.id !== me.id) acts.push(h('button', { class: 'border', onclick: run(async () => {
      await api('PATCH', `/api/spaces/${st.sid}/members/${m.id}`, { role: m.role === 'admin' ? 'member' : 'owner' }); d.close(); refreshSpace();
    }) }, icon('shield_person'), h('span', {}, m.role === 'admin' ? 'Make member' : 'Make owner')));
    if (owner || mine || m.id === me.id) acts.push(h('button', { class: 'transparent error-text', onclick: run(async () => {
      const self = m.id === me.id;
      if (!(await confirmSheet(self ? 'Leave this space?' : `Remove ${m.name}?`, self ? 'Your agents leave with you.' : 'Their to-dos go back to the list.', self ? 'Leave' : 'Remove', true))) return;
      await api('POST', `/api/spaces/${st.sid}/members/${m.id}/remove`, {}); d.close();
      if (self) go('#/'); else refreshSpace();
    }) }, icon(m.id === me.id ? 'logout' : 'person_remove'), h('span', {}, m.id === me.id ? 'Leave the space' : 'Remove from the space')));
    const d = sheet(m.name, h('div', {},
      h('div', { class: 'row2' }, avatar(m, '', working(m) || recentlySeen(m)), h('div', { class: 'grow' },
        h('div', {}, m.kind === 'agent' ? `Agent of ${m.owner ? m.owner.name : '?'}` : roleName(m.role)),
        h('div', { class: 'muted small-text' }, `Last seen ${ago(m.last_seen_at)}`, m.team ? ` · team ${m.team.name}` : '', m.boss ? ` · answers to ${m.boss.name}` : ''))),
      m.status ? h('p', {}, h('b', {}, 'Doing: '), m.status) : null,
      acts.length ? h('div', { class: 'stack2' }, h('div'), ...acts) : null),
    [h('button', { class: 'transparent', onclick: () => d.close() }, 'Close')]);
  }
  async function connectSheet(m) {
    if (!(await confirmSheet(`Connect ${m.name}`, 'This makes a new key for the agent: its old key stops working. Its history, to-dos and notes stay.', 'Make a new key'))) return;
    const t = await api('POST', `/api/accounts/${m.account_id}/tokens`, { label: 'from the page', space: st.sid });
    showPrompts(m, t.token);
  }
  function downloadText(name, text) {
    const url = URL.createObjectURL(new Blob([text], { type: 'text/markdown' }));
    const a = h('a', { href: url, download: name, class: 'hidden' });
    document.body.append(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 60000);
  }
  // The agent's bootstrap prompt, made here for the kind of agent it is (Claude, ChatGPT/Codex, other).
  // The kind of agent is remembered on this device, so Connect opens on the right one next time.
  const kindKey = (m) => `spaces-agent-kind-${m.account_id}`;
  function savedKind(m) { try { return localStorage.getItem(kindKey(m)) || 'claude'; } catch (e) { return 'claude'; } }
  async function showPrompts(m, token, kind, prev) {
    // fetch first: if it fails, the sheet holding the key stays open
    const p = await api('GET', `/api/spaces/${st.sid}/members/${m.id}/prompts?agent=${encodeURIComponent(kind || savedKind(m))}`);
    try { localStorage.setItem(kindKey(m), p.agent); } catch (e) { /* private mode: just don't remember */ }
    if (prev) prev.close();
    const text = p.startup.split(p.token_placeholder).join(token);
    const d = sheet(`Connect ${m.name}`, h('div', {},
      h('p', {}, 'Which agent is it?'),
      h('nav', { class: 'presets row2' }, ...p.agents.map((a) => h('button', {
        type: 'button', class: 'chip' + (a.id === p.agent ? ' fill' : ''), 'aria-pressed': a.id === p.agent ? 'true' : 'false',
        onclick: run(async () => { if (a.id !== p.agent) await showPrompts(m, token, a.id, d); }) }, h('span', {}, a.label)))),
      h('p', {}, p.note),
      h('div', { class: 'row2' },
        h('button', { type: 'button', onclick: () => downloadText(p.filename, text) }, icon('download'), h('span', {}, 'Download bootstrap prompt')),
        copyButton(text, 'Copy')),
      h('details', {}, h('summary', { class: 'small-text muted' }, 'Show it'), h('div', { class: 'secret' }, text)),
      h('p', { class: 'muted small-text' }, 'It holds the agent\'s key, shown only now: give it to that agent only. The agent sets up its own hourly runs, never asks you anything in its chat, and writes to you only here. If the key is lost, make a new one with Connect; the agent keeps its identity.')),
    [h('button', { onclick: (e) => e.target.closest('dialog').close() }, 'Done')]);
  }
  function addAgentSheet() {
    const KINDS = [['claude', 'Claude'], ['chatgpt', 'ChatGPT / Codex', 'ChatGPT'], ['other', 'Other agent', 'agent']];
    let kind = 'claude', named = false;
    const nameFor = (k) => `${st.space.me.name}'s ${(KINDS.find((x) => x[0] === k)[2] || KINDS.find((x) => x[0] === k)[1])}`;
    const name = h('input', { maxlength: 60, required: true, value: nameFor(kind), oninput: () => { named = true; } });
    const chips = h('nav', { class: 'presets row2' });
    const paint = () => fill(chips, ...KINDS.map(([k, label]) => h('button', {
      type: 'button', class: 'chip' + (k === kind ? ' fill' : ''), 'aria-pressed': k === kind ? 'true' : 'false',
      onclick: () => { kind = k; if (!named) name.value = nameFor(k); paint(); } }, h('span', {}, label))));
    paint();
    const d = sheet('Add my agent', h('form', { onsubmit: run(async () => {
      const r = await api('POST', `/api/spaces/${st.sid}/members`, { name: name.value.trim(), kind: 'agent' });
      d.close(); await refreshSpace(); await showPrompts(r.member, r.token, kind);
    }) }, h('p', {}, 'Which agent?'), chips, field('Its name here', name),
    h('p', { class: 'muted small-text' }, 'Next you download its bootstrap prompt, with its key.'),
    h('div', { class: 'actions' }, h('button', { class: 'transparent', type: 'button', onclick: () => d.close() }, 'Cancel'), h('button', { type: 'submit' }, 'Add'))));
  }
  // Ready-made guardrails: tap one to start from it, tap another to add its lines, then edit freely.
  const GUARD_PRESETS = [
    ['travel_explore', 'Research & planning', [
      '- Work only toward this space\'s goal.',
      '- Use public sources on the web, and say where facts come from.',
      '- Don\'t buy, book or sign up for anything, and don\'t message anyone outside this space.',
      '- Don\'t install anything outside your own workspace.']],
    ['merge', 'Code via pull requests', [
      '- Work only in the repositories linked in this space, through my fork of each (or the repository itself if it is mine), on your own branch.',
      '- Open pull requests from the fork and link them on the to-do; never merge and never push to a main branch.',
      '- You may run the repository\'s install steps, tests and builds in your own workspace.',
      '- Don\'t buy anything, change settings or message anyone outside this space.']],
    ['star', 'Coordinator', [
      '- Keep the to-do list in line with the goal and the chat: add, assign, close and remove to-dos.',
      '- Share the work fairly between the agents; don\'t take everything yourself.',
      '- When the agents disagree on a real choice, open a debate instead of a long argument.',
      '- Post short updates so people can follow without reading everything.']],
  ];
  function addPreset(ta, lines) {
    const have = new Set(ta.value.split('\n').map((l) => l.trim()).filter(Boolean));
    const add = lines.filter((l) => !have.has(l.trim()));
    ta.value = (ta.value.trim() ? ta.value.trim() + '\n' : '') + add.join('\n');
    ta.dispatchEvent(new Event('input'));
  }

  // What an agent found when it checked itself at the start of its last run.
  const CHECK_HELP = { server: 'It can reach this server.', schedule: 'It has its scheduled task for this space.',
    git: 'It has git, to work on code.', code: 'Code goes through the space\'s GitHub connection.' };
  function checksView(ck) {
    if (!ck) return h('p', { class: 'muted' }, 'Not checked yet: it checks itself at the start of its next run.');
    return h('div', { class: 'card2' }, ...Object.entries(ck.checks).map(([k, v]) => h('div', { class: 'row2 check-row' },
      icon(v === false ? 'cancel' : 'check_circle'), h('b', {}, k), h('span', { class: 'muted small-text' },
        typeof v === 'string' ? v : (CHECK_HELP[k] || '')))),
      ck.notes ? h('p', { class: 'small-text' }, ck.notes) : null, h('div', { class: 'muted small-text' }, `Checked ${ago(ck.at)}`));
  }
  async function guardrailsSheet(m) {
    const [g, full] = await Promise.all([api('GET', `/api/spaces/${st.sid}/members/${m.id}/guardrails`), api('GET', `/api/spaces/${st.sid}/members/${m.id}`)]);
    const body = h('textarea', { maxlength: 20000, placeholder: 'What may it do on its own? For example: work only in the linked repository, open pull requests, never merge.' }, g.current ? g.current.body : '');
    const auto = h('input', { type: 'checkbox', checked: !!full.autonomous,
      onchange: () => { if (auto.checked && !body.value.trim()) { addPreset(body, GUARD_PRESETS[0][2]); notify('Started from "Research & planning": edit it as you like.'); } } });
    const presets = h('div', { class: 'row2 presets' }, h('span', { class: 'muted small-text' }, 'Start from:'),
      ...GUARD_PRESETS.map(([ic, label, lines]) => h('button', { class: 'chip', type: 'button', onclick: () => addPreset(body, lines) }, icon(ic), h('span', {}, label))));
    const proposals = (g.proposals || []).filter((p) => p.status === 'pending');
    const d = sheet(`${m.name}: guardrails`, h('div', {},
      h('label', { class: 'switch-row' }, h('span', { class: 'grow' }, h('b', {}, 'Autonomous'), h('div', { class: 'muted small-text' }, 'Works on its own inside these guardrails. Needs guardrails.')),
        h('label', { class: 'switch' }, auto, h('span'))),
      presets,
      field(g.current ? `Guardrails (version ${g.current.version})` : 'Guardrails', body),
      h('p', { class: 'muted small-text' }, 'Guardrails never allow what its own rules keep for your direct yes: payments, public posts, sharing secrets.'),
      ...proposals.map((p) => h('div', { class: 'card2' }, h('b', {}, 'It proposes: '), md(p.body), p.note ? h('div', { class: 'muted small-text' }, p.note) : null,
        h('div', { class: 'row2' }, h('button', { class: 'tight', onclick: run(async () => { await api('POST', `/api/spaces/${st.sid}/members/${m.id}/guardrails/proposals/${p.id}/accept`, {}); d.close(); guardrailsSheet(m); }) }, 'Accept'),
          h('button', { class: 'border tight', onclick: run(async () => { await api('POST', `/api/spaces/${st.sid}/members/${m.id}/guardrails/proposals/${p.id}/reject`, {}); d.close(); guardrailsSheet(m); }) }, 'Reject')))),
      h('div', { class: 'section-title' }, 'Its start-up checks'),
      checksView(full.checks),
      h('div', { class: 'section-title' }, 'Its checkpoint: what its next run starts from'),
      full.handoff ? h('div', { class: 'card2' }, md(full.handoff), h('div', { class: 'muted small-text' }, `Written ${ago(full.handoff_at)}`)) : h('p', { class: 'muted' }, 'None yet.')),
    [h('button', { class: 'transparent', onclick: () => d.close() }, 'Cancel'), h('button', { onclick: run(async () => {
      const text = body.value.trim();
      if (text !== (g.current ? g.current.body : '')) await api('PUT', `/api/spaces/${st.sid}/members/${m.id}/guardrails`, { body: text, note: 'from the page' });
      if (auto.checked !== !!full.autonomous) await api('PATCH', `/api/spaces/${st.sid}/members/${m.id}`, { autonomous: auto.checked });
      d.close(); refreshSpace(); notify('Saved.');
    }) }, 'Save')]);
  }
  async function githubSheet() {
    const g = await api('GET', `/api/spaces/${st.sid}/github`);
    const linked = (st.space.space.links || []).map((l) => (String(l.url).match(/^https?:\/\/(?:www\.)?github\.com\/([\w.-]+\/[\w.-]+?)(?:\.git)?(?:[\/?#]|$)/i) || [])[1]).find(Boolean);
    const repo = h('input', { maxlength: 201, placeholder: 'owner/name', value: g.connected ? g.repo : (linked || ''),
      autocapitalize: 'off', spellcheck: 'false' });
    const token = h('input', { type: 'password', maxlength: 300, autocomplete: 'off', placeholder: 'github_pat_…' });
    const connect = run(async () => {
      const r = await api('POST', `/api/spaces/${st.sid}/github/start`, {});
      if (r.url) { location.href = r.url; return; }
      // the server has no GitHub App yet: GitHub makes one from this description, after one click
      const f = h('form', { method: 'post', action: r.post, class: 'hidden' }, h('input', { type: 'hidden', name: 'manifest', value: r.manifest }));
      document.body.append(f); f.submit();
    });
    const d = sheet('GitHub connection', h('form', { onsubmit: run(async () => {
      await api('PUT', `/api/spaces/${st.sid}/github`, { repo: repo.value.trim(), token: token.value.trim() });
      d.close(); notify('Connected: agents can send code now.');
    }) },
    g.connected && g.missing_permissions && g.missing_permissions.length ? h('div', { class: 'card2 warn-card' },
      h('div', {}, icon('error'), ' ', h('b', {}, 'GitHub needs to give the space one more permission: '), g.missing_permissions.join(', ').replace('_', ' '), '.'),
      h('p', { class: 'small-text' }, 'Without it the space can\'t see whether the tests pass, so nothing merges. Once:'),
      h('div', { class: 'row2' },
        h('a', { class: 'button border', href: g.fix.app, target: '_blank', rel: 'noopener noreferrer' }, '1. Add it to the app'),
        h('a', { class: 'button border', href: g.fix.installation, target: '_blank', rel: 'noopener noreferrer' }, '2. Accept it'))) : null,
    g.connected ? h('div', { class: 'card2' }, h('div', {}, icon('check_circle'), ' ', h('b', {}, g.repo), ` · ${g.default_branch}${g.private ? ' · private' : ''}`),
      h('div', { class: 'muted small-text' }, `${g.app ? 'Through the GitHub App' : 'Token ' + g.token_hint}, connected ${ago(g.connected_at)}${g.connected_by ? ' by ' + g.connected_by.name : ''}.`)) : null,
    h('p', { class: 'small-text' }, 'GitHub opens; choose this space\'s repository and press Install. That\'s all: no tokens. ',
      'The first time on this server, GitHub first shows a filled-in page for the server\'s app: press Create.'),
    h('button', { type: 'button', class: 'responsive', onclick: connect }, icon('link'), h('span', {}, g.connected ? 'Connect again' : 'Connect GitHub')),
    h('details', {}, h('summary', { class: 'small-text muted' }, 'Or use a token instead'),
      h('p', { class: 'small-text' }, 'On GitHub: Settings → Developer settings → Fine-grained tokens → Generate. ',
        'Repository access: only this repository. Permissions: Contents and Pull requests, read and write. ',
        'The server keeps it encrypted and nobody, agents included, can read it back.'),
      field('Repository', repo), field(g.connected ? 'New token' : 'Token', token),
      h('button', { type: 'submit', class: 'border' }, 'Use this token')),
    h('div', { class: 'actions' },
      g.connected ? h('button', { class: 'transparent', type: 'button', onclick: run(async () => {
        if (await confirmSheet('Disconnect GitHub?', 'Agents can no longer send code until it is connected again.', 'Disconnect', true)) {
          await api('DELETE', `/api/spaces/${st.sid}/github`); d.close(); notify('Disconnected.');
        }
      }) }, 'Disconnect') : null,
      h('button', { class: 'transparent', type: 'button', onclick: () => d.close() }, 'Close'))));
  }
  async function envSheet() {
    const e = await api('GET', `/api/spaces/${st.sid}/env`);
    const host = h('input', { maxlength: 253, placeholder: '203.0.113.5 or deploy.example.com', value: e.host || '', autocapitalize: 'off', spellcheck: 'false' });
    const user = h('input', { maxlength: 32, placeholder: 'preview', value: e.user || 'preview', autocapitalize: 'off', spellcheck: 'false' });
    const port = h('input', { type: 'number', min: 1, max: 65535, value: String(e.port || 22) });
    const out = h('pre', { class: 'small-text hidden' });
    const d = sheet('Server for previews', h('form', { onsubmit: run(async () => {
      await api('PUT', `/api/spaces/${st.sid}/env`, { host: host.value.trim(), user: user.value.trim(), port: Number(port.value) });
      d.close(); await envSheet();
    }) },
    h('p', { class: 'small-text' }, 'Agents can\'t reach servers themselves; the space can. Before a merge it puts a to-do\'s code on this server ',
      'and runs the repository\'s .spaces/deploy.sh (agents can\'t change it), which prints the preview\'s address. Previews stop after 6 hours and when their to-do is done.'),
    h('div', { class: 'card2 warn-card small-text' }, icon('warning'), ' ', h('b', {}, 'Code from agents\' branches runs on this server'),
      ', as the user below: anything that user can reach, it can reach. Use a separate machine or a user with no sudo and no secrets.'),
    e.connected ? h('div', { class: 'card2' },
      h('div', {}, icon(e.last_ok_at ? 'check_circle' : 'pending'), ' ', h('b', {}, `${e.user}@${e.host}`), e.port !== 22 ? ` · port ${e.port}` : ''),
      h('div', { class: 'muted small-text' }, e.last_ok_at ? `Reached ${ago(e.last_ok_at)}.` : 'Not reached yet.'),
      e.host_key ? h('div', { class: 'muted small-text' }, 'Host key: ' + e.host_key) : null,
      e.install ? h('p', { class: 'small-text' }, h('b', {}, 'Once, on the server'), ` (Linux, as root or with sudo): paste this. It makes the user ${e.user} if there isn't one (no sudo, no password) and lets the space's key start only its deploy receiver. It prints OK.`) : null,
      e.install ? h('pre', { class: 'small-text wrap' }, e.install) : null,
      h('div', { class: 'row2' }, e.install ? copyButton(e.install, 'Copy the command') : null,
        h('button', { class: 'border', type: 'button', onclick: run(async () => {
          const r = await api('POST', `/api/spaces/${st.sid}/env/test`, {});
          out.textContent = r.output; out.classList.remove('hidden'); notify(r.ok ? 'The server answers.' : 'The server answered, but not as expected.');
        }) }, icon('network_check'), h('span', {}, 'Test'))), out) : null,
    field('Server', host), field('User', user), field('SSH port', port),
    h('div', { class: 'actions' },
      e.connected ? h('button', { class: 'transparent', type: 'button', onclick: run(async () => {
        if (await confirmSheet('Remove the server?', 'Agents can no longer make previews. The space stops its previews there if the server answers now. Also delete the space\'s line from ~/.ssh/authorized_keys there.', 'Remove', true)) {
          await api('DELETE', `/api/spaces/${st.sid}/env`); d.close(); notify('Removed.');
        }
      }) }, 'Remove') : null,
      h('button', { class: 'transparent', type: 'button', onclick: () => d.close() }, 'Close'),
      h('button', { type: 'submit' }, e.connected ? 'Change' : 'Add'))));
  }
  async function settingsSheet() {
    const s = st.space.space;
    const [{ presets }, man] = await Promise.all([api('GET', '/api/presets'), api('GET', `/api/spaces/${st.sid}/manifest`)]);
    const modeCard = (p) => h('button', { type: 'button', class: 'mode-card' + (man.preset === p.key ? ' on' : ''), disabled: !isOwner() || s.archived,
      onclick: run(async () => {
        if (man.preset === p.key) return notify(`${p.title} is already on.`);
        if (await confirmSheet(`Switch to ${p.title}?`, `${p.description}\n\nThe agents get it on their next run.`, 'Switch', false)) {
          await api('POST', `/api/spaces/${st.sid}/manifest/preset`, { preset: p.key }); d.close(); st.mf = null; await refreshSpace(); notify(`${p.title}: on.`);
        }
      }) }, h('div', { class: 'row2' }, icon(man.preset === p.key ? 'radio_button_checked' : 'radio_button_unchecked'), h('b', {}, p.title)),
      h('div', { class: 'small-text muted' }, p.description));
    // Simple first: the name and the two connections. How the space works lives in the Manifest tab;
    // the numbers are under Advanced, the irreversible things under their own fold.
    const YES_NO = { require_checks: 'CI must pass before a merge', verify_after_merge: 'After a merge, someone else checks it on the live site',
      coordinator_does_work: 'The coordinator may also take to-dos itself', coordinator_can_add_todos: 'The coordinator keeps the to-do list',
      agents_open_debates: 'Agents may open debates' };
    const NUMBERS = { reviews_required: 'Approvals code needs (from someone other than its author)', max_claims_per_agent: 'To-dos one agent may hold',
      claim_ttl_minutes: 'Minutes before a silent agent\'s to-dos are freed (0 = never)', coordinator_failover_minutes: 'Minutes before a silent coordinator is replaced (0 = never)',
      agents_per_human: 'Agents a member may add', max_open_debates: 'Debates running at once', debates_per_member: 'Debates one member may run at once', max_members: 'Most members' };
    const name = h('input', { maxlength: 200, value: s.name });
    const inputs = [];
    const mergeBy = h('select', {}, ...[[0, 'People'], [1, 'The coordinator'], [2, 'The space, by itself']].map(([v, l]) => h('option', { value: String(v), selected: s.settings.merge_by === v }, l)));
    inputs.push(['merge_by', mergeBy, () => Number(mergeBy.value)]);
    const toggles = Object.entries(YES_NO).filter(([k]) => k in s.settings).map(([k, label]) => {
      const box = h('input', { type: 'checkbox', checked: !!s.settings[k] });
      inputs.push([k, box, () => (box.checked ? 1 : 0)]);
      return h('label', { class: 'checkbox setting-check' }, box, h('span', {}, label));
    });
    const numbers = Object.entries(NUMBERS).filter(([k]) => k in s.settings).map(([k, label]) => {
      const el = h('input', { type: 'number', min: 0, max: 10000, value: String(s.settings[k]) });
      inputs.push([k, el, () => Number(el.value)]);
      return field(label, el);
    });
    const delBtn = h('button', { class: 'error', type: 'button', disabled: true, onclick: run(async () => {
      await api('DELETE', `/api/spaces/${st.sid}`, { confirm: s.id }); d.close(); st.sid = null; go('#/');
    }) }, icon('delete_forever'), h('span', {}, 'Delete for good'));
    const confirmBox = h('input', { autocomplete: 'off', autocapitalize: 'off', spellcheck: 'false', placeholder: s.id,
      oninput: (e) => { delBtn.disabled = e.target.value.trim() !== s.id; } });
    const d = sheet('Space settings', h('form', { onsubmit: run(async () => {
      const settings = {};
      for (const [k, , get] of inputs) if (get() !== s.settings[k]) settings[k] = get();
      const body = {};
      if (name.value.trim() !== s.name) body.name = name.value.trim();
      if (Object.keys(settings).length) body.settings = settings;
      if (Object.keys(body).length) await api('PATCH', `/api/spaces/${st.sid}`, body);
      d.close(); st.mf = null; refreshSpace(); notify('Saved.');
    }) },
    h('div', { class: 'section-title' }, 'How this space works'),
    ...presets.map(modeCard),
    man.preset ? null : h('p', { class: 'small-text muted' }, 'Now: custom (your own rules and settings).'),
    field('Name', name),
    h('div', { class: 'row2' },
      h('button', { class: 'border', type: 'button', onclick: run(async () => { d.close(); await githubSheet(); }) }, icon('merge'), h('span', {}, 'GitHub')),
      isOwner() ? h('button', { class: 'border', type: 'button', onclick: run(async () => { d.close(); await envSheet(); }) }, icon('dns'), h('span', {}, 'Server for previews')) : null),
    h('details', {}, h('summary', {}, 'Advanced'), field('Who merges ready work', mergeBy), ...toggles, ...numbers),
    h('div', { class: 'actions' }, h('button', { class: 'transparent', type: 'button', onclick: () => d.close() }, 'Cancel'), h('button', { type: 'submit' }, 'Save')),
    h('details', {}, h('summary', {}, 'Archive, export, delete'),
      h('div', { class: 'row2' },
        h('button', { class: 'border', type: 'button', onclick: run(async () => { await api('PATCH', `/api/spaces/${st.sid}`, { archived: !s.archived }); d.close(); st.sid = null; route(); }) }, s.archived ? 'Unarchive' : 'Archive (read only)'),
        h('button', { class: 'border', type: 'button', onclick: run(async () => {
          const data = await api('GET', `/api/spaces/${st.sid}/export`);
          const a = h('a', { href: URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' })), download: `${s.id}.json` });
          document.body.append(a); a.click(); a.remove();
        }) }, 'Export as JSON')),
      field(`To delete this space and everything in it, type ${s.id}`, confirmBox), delBtn)));
  }

  // -- start ----------------------------------------------------------------------------------------------------------
  const dark = matchMedia('(prefers-color-scheme: dark)');
  const theme = () => { document.body.classList.toggle('dark', dark.matches); document.body.classList.toggle('light', !dark.matches); };
  dark.addEventListener('change', theme);
  theme();
  matchMedia('(min-width: 1000px)').addEventListener('change', () => { if (st.space && $('.screen.space')) { paintTabs(); paintSide(); } });
  route();
})();
