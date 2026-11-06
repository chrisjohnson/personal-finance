"""The single-page UI (served at /). No external dependencies.

Design goal: a person with no accounting background drives the whole flow
from this page — connect a bank, map accounts, add payee rules, sync, and
read the ledger — without touching a terminal.
"""

PAGE = r"""<!doctype html>
<html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>beangulp · plaid</title>
<style>
  :root { color-scheme: light dark; --accent:#2563eb; --ok:#1a7f37; --err:#b42318;
          --warn:#8a6d00; --line:#8884; }
  * { box-sizing: border-box; }
  body { font-family: system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
         max-width: 64rem; margin: 0 auto; padding: 1.5rem 1.25rem 3rem;
         line-height: 1.5; }
  header { display: flex; align-items: baseline; justify-content: space-between;
           flex-wrap: wrap; gap: .75rem; margin-bottom: .75rem; }
  h1 { font-size: 1.3rem; margin: 0; }
  h1 small { font-weight: 400; opacity: .6; font-size: .8rem; }
  .envtoggle { display: inline-flex; border: 1px solid var(--line); border-radius: 99px;
               overflow: hidden; }
  .envtoggle button { font: inherit; font-size: .85rem; padding: .35rem .9rem;
                      border: 0; background: transparent; cursor: pointer; opacity: .6; }
  .envtoggle button.on { background: var(--accent); color: #fff; opacity: 1; }
  #nextStep { border: 1px solid var(--accent); background: #2563eb11;
              border-radius: 10px; padding: .6rem 1rem; margin: 0 0 1rem;
              font-size: .95rem; }
  #nextStep b { color: var(--accent); }
  nav { display: flex; gap: .25rem; border-bottom: 1px solid var(--line);
        margin-bottom: 1.25rem; flex-wrap: wrap; }
  nav button { font: inherit; font-size: .9rem; padding: .5rem .9rem; border: 0;
               background: transparent; cursor: pointer; color: inherit; opacity: .65;
               border-bottom: 2px solid transparent; margin-bottom: -1px; }
  nav button.on { opacity: 1; border-bottom-color: var(--accent); font-weight: 600; }
  section { display: none; }
  section.on { display: block; animation: fade .25s ease-out; }
  @keyframes fade { from { opacity: 0; transform: translateY(4px); } to { opacity: 1; } }
  .card { border: 1px solid var(--line); border-radius: 12px; padding: 1.1rem 1.25rem;
          margin: 0 0 1rem; }
  .card h3 { margin: 0 0 .6rem; font-size: 1rem; }
  button.act { font: inherit; padding: .55rem 1rem; border-radius: 8px;
               border: 1px solid transparent; background: var(--accent); color: #fff;
               cursor: pointer; }
  button.act:disabled { opacity: .5; cursor: default; }
  button.ghost { font: inherit; padding: .5rem .9rem; border-radius: 8px;
                 border: 1px solid var(--line); background: transparent;
                 color: inherit; cursor: pointer; }
  button.ghost.danger { border-color: var(--err); color: var(--err); }
  button.mini { font: inherit; font-size: .78rem; padding: .2rem .55rem;
                border-radius: 6px; border: 1px solid var(--line);
                background: transparent; color: inherit; cursor: pointer; }
  a.linkbtn { display: inline-block; font: inherit; padding: .55rem 1rem;
              border-radius: 8px; background: #111; color: #fff;
              text-decoration: none; }
  .status { font-variant-numeric: tabular-nums; font-size: .92rem; }
  .ok { color: var(--ok); } .err { color: var(--err); } .wait { color: var(--warn); }
  .muted { opacity: .65; font-size: .88rem; }
  code, pre { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
  code { background: #8882; padding: .08rem .35rem; border-radius: 4px; font-size: .85em; }
  pre.ledger { background: #14161c; color: #dfe3ea; padding: 1rem; border-radius: 10px;
        overflow-x: auto; font-size: .8rem; line-height: 1.55; max-height: 30rem; }
  pre.cron { background: #8882; padding: .7rem .9rem; border-radius: 8px;
             font-size: .8rem; overflow-x: auto; }
  table { width: 100%; border-collapse: collapse; font-size: .9rem; }
  th, td { text-align: left; padding: .5rem .6rem; border-bottom: 1px solid var(--line);
           vertical-align: middle; }
  th { font-size: .75rem; text-transform: uppercase; letter-spacing: .06em; opacity: .7; }
  input[type=text], input[type=date] { font: inherit; font-size: .85rem;
                     padding: .35rem .5rem; border: 1px solid var(--line);
                     border-radius: 6px; }
  td input { min-width: 15rem; }
  textarea { width: 100%; font: inherit; font-size: .85rem; padding: .5rem;
             border: 1px solid var(--line); border-radius: 6px; }
  .row { display: flex; gap: .75rem; align-items: center; flex-wrap: wrap; }
  .kv { font-size: .88rem; }
  .kv b { font-variant-numeric: tabular-nums; }
  .chip { display: inline-flex; align-items: center; gap: .4rem; border: 1px solid var(--line);
          border-radius: 99px; padding: .25rem .7rem; margin: .15rem .3rem .15rem 0;
          font-size: .85rem; }
  .chip button { font: inherit; font-size: .8rem; border: 0; background: var(--accent);
                 color: #fff; border-radius: 99px; width: 1.4rem; height: 1.4rem;
                 cursor: pointer; line-height: 1; }
  .filelist { list-style: none; margin: 0 0 .8rem; padding: 0; }
  .filelist li { padding: .4rem .6rem; border: 1px solid var(--line); border-radius: 8px;
                 margin-bottom: .35rem; font-size: .88rem; cursor: pointer;
                 display: flex; justify-content: space-between; gap: 1rem; }
  .filelist li:hover { border-color: var(--accent); }
  .filelist li.cur { border-color: var(--accent); background: #2563eb11; }
  footer { margin-top: 2rem; font-size: .8rem; opacity: .6;
           font-variant-numeric: tabular-nums; }
</style></head>
<body>
<header>
  <h1>beangulp · plaid <small>ingestion front end</small></h1>
  <div class="envtoggle" id="envtoggle">
    <button data-env="sandbox">sandbox</button>
    <button data-env="production" class="on">production</button>
  </div>
</header>

<div id="nextStep">loading…</div>

<nav id="tabs">
  <button data-tab="connect" class="on">1 · Connect</button>
  <button data-tab="accounts">2 · Accounts</button>
  <button data-tab="rules">3 · Rules</button>
  <button data-tab="sync">4 · Sync</button>
  <button data-tab="ledger">Ledger</button>
</nav>

<!-- CONNECT -->
<section id="tab-connect" class="on">
  <div class="card" id="connectCard">
    <h3>Start a Plaid Link session</h3>
    <div class="row">
      <input type="text" id="products" value="transactions" style="width:13rem"
             title="comma-separated: transactions,investments,liabilities">
      <button class="act" id="startBtn" onclick="startLink()">Start Plaid Link</button>
      <span class="status" id="startStatus"></span>
    </div>
    <p class="muted">Products: <code>transactions</code> (add <code>investments</code>,
       <code>liabilities</code> once enabled). The link is single-use and expires in
       30 minutes. Plaid hosts the login page — your bank credentials never touch
       this app. You can log into <b>several institutions in one session</b> —
       each becomes its own connection.</p>
  </div>
  <div class="card" id="linkCard" hidden>
    <h3>Log in to your bank</h3>
    <div class="row">
      <a class="linkbtn" id="linkUrl" target="_blank" rel="noopener">Open Plaid Link</a>
      <span class="status wait" id="waitStatus">Waiting… (auto-detects)</span>
      <span class="muted" id="linkExpires"></span>
    </div>
    <details style="margin-top:.8rem">
      <summary class="muted">Fallback: paste the public token</summary>
      <div class="row" style="margin-top:.5rem">
        <textarea id="pt" rows="2" placeholder="public_token…" style="width:22rem"></textarea>
        <button class="ghost" onclick="exchangeManual()">Exchange</button>
        <span class="status" id="manualStatus"></span>
      </div>
    </details>
  </div>
  <div class="card" id="doneCard" hidden>
    <h3>Your connections</h3>
    <div id="itemsList"></div>
    <p class="muted" style="margin-top:.6rem">Disconnecting removes the stored
      token &amp; cursor for that bank only (generated files are kept). The item
      itself is removed in the Plaid dashboard if ever needed.</p>
  </div>
</section>

<!-- ACCOUNTS -->
<section id="tab-accounts">
  <div class="card">
    <div class="row" style="justify-content:space-between">
      <h3 style="margin:0">Accounts &amp; beancount mapping</h3>
      <div class="row">
        <button class="ghost" onclick="initMap()">Draft paths for unmapped</button>
        <button class="ghost" onclick="loadAccounts(true)">Reload</button>
      </div>
    </div>
    <p class="status" id="accountsStatus" style="margin:.6rem 0"></p>
    <table id="accountsTable" hidden>
      <thead><tr><th>Account</th><th>Bank</th><th>Mask</th><th>Type</th>
      <th>Balance</th><th>Beancount path</th><th></th></tr></thead>
      <tbody></tbody>
    </table>
    <p class="muted" id="accountsHint" hidden>✓ All accounts mapped —
      <a href="#" onclick="showTab('sync');return false">run your first sync →</a></p>
  </div>
</section>

<!-- RULES -->
<section id="tab-rules">
  <div class="card">
    <h3>Unruled payees from the last run</h3>
    <p class="muted">These landed in <code>Uncategorized</code>. Click ＋ to draft a
       rule for one — first matching rule wins, so put the most specific rules first
       in the file if order matters to you.</p>
    <div id="unruledChips" class="row"><span class="muted">— no last run recorded —</span></div>
  </div>
  <div class="card">
    <h3>Rules</h3>
    <table id="rulesTable">
      <thead><tr><th>Name</th><th>Match (regex)</th><th>Account</th><th></th></tr></thead>
      <tbody></tbody>
    </table>
    <p class="muted" id="rulesEmpty">No rules yet — everything books to
       <code>Uncategorized</code> until you add some.</p>
  </div>
  <div class="card">
    <h3>Add a rule</h3>
    <div class="row">
      <input type="text" id="ruleName" placeholder="name (optional)" style="width:11rem">
      <input type="text" id="ruleMatch" placeholder="regex, e.g. (interest paid)"
             style="width:18rem">
      <input type="text" id="ruleAccount" placeholder="account, e.g. Income:Interest"
             style="width:16rem">
      <button class="act" onclick="addRule()">Add</button>
      <span class="status" id="ruleStatus"></span>
    </div>
    <div class="row" style="margin-top:.7rem">
      <input type="text" id="testSample" placeholder="test: paste a description…"
             style="width:24rem">
      <button class="ghost" onclick="testRule()">Test match</button>
      <span class="status" id="testStatus"></span>
    </div>
    <p class="muted" style="margin-top:.7rem">Rules apply when a file is generated.
       After adding rules for old payees, use
       <a href="#" onclick="showTab('sync');return false">Re-fetch range</a> in the
       Sync tab to re-render the history with the new rules.</p>
  </div>
</section>

<!-- SYNC -->
<section id="tab-sync">
  <div class="card">
    <h3>Cursor sync</h3>
    <div class="row">
      <button class="act" id="syncBtn" onclick="runSync('cursor')">Fetch new rows</button>
      <span class="status" id="syncStatus"></span>
    </div>
    <p class="muted">The first sync after linking downloads the full history for this
       connection; later syncs pick up only new (and corrected) rows. Safe for cron.</p>
    <div id="syncResult" class="kv" style="margin-top:.8rem"></div>
  </div>
  <div class="card">
    <h3>Re-fetch a date range</h3>
    <div class="row">
      <input type="date" id="rangeStart">
      <button class="act" onclick="runSync('range')">Re-fetch range</button>
      <span class="status" id="rangeStatus"></span>
    </div>
    <p class="muted">Re-downloads from Plaid and writes a fresh file with your
       <i>current</i> rules applied — use this after adding payee rules. It does not
       move the sync cursor.</p>
  </div>
  <div class="card">
    <h3>On a schedule</h3>
    <p class="muted">Add this to crontab (daily at 06:30) once the flow looks right:</p>
    <pre class="cron" id="cronLine">—</pre>
  </div>
</section>

<!-- LEDGER -->
<section id="tab-ledger">
  <div class="card">
    <h3>Generated files</h3>
    <ul class="filelist" id="fileList"></ul>
    <p class="muted" id="ledgerFile"></p>
    <pre class="ledger" id="ledgerPre">—</pre>
    <p class="muted">Validate with: <code>bean-check &lt;file&gt;</code> (beancount 3.x).
       Bank balances are in the header comments for reconciliation.</p>
  </div>
</section>

<footer id="footer">—</footer>

<script>
let ENV = 'production';
let pollTimer = null;
const $ = id => document.getElementById(id);

function showTab(name){
  document.querySelectorAll('#tabs button').forEach(b =>
    b.classList.toggle('on', b.dataset.tab === name));
  document.querySelectorAll('section').forEach(s =>
    s.classList.toggle('on', s.id === 'tab-' + name));
  if (name === 'accounts') loadAccounts();
  if (name === 'rules') loadRules();
  if (name === 'sync') loadCron();
  if (name === 'ledger') loadFiles();
}
document.querySelectorAll('#tabs button').forEach(b =>
  b.addEventListener('click', () => showTab(b.dataset.tab)));

function setEnv(env){
  ENV = env;
  document.querySelectorAll('#envtoggle button').forEach(b =>
    b.classList.toggle('on', b.dataset.env === env));
  poll();
}
document.querySelectorAll('#envtoggle button').forEach(b =>
  b.addEventListener('click', () => setEnv(b.dataset.env)));

async function api(path, body){
  const r = await fetch(path, {
    method: body ? 'POST' : 'GET',
    headers: {'Content-Type':'application/json'},
    body: body ? JSON.stringify(body) : undefined,
  });
  const j = await r.json();
  if (!r.ok) throw new Error(j.error || r.status);
  return j;
}

/* --- next-step guidance ------------------------------------------------------ */

async function refreshNextStep(){
  let st;
  try { st = await api(`/state?env=${ENV}`); } catch(e){ return; }
  let msg;
  const unmapped = (st.accounts || []).filter(a => !a.mapped);
  if (!st.has_token)
    msg = `<b>Step 1 of 4</b> · Connect a bank — start a Plaid Link session below.`;
  else if (unmapped.length)
    msg = `<b>Step 2 of 4</b> · ${unmapped.length} account(s) unmapped — ` +
          `<a href="#" onclick="showTab('accounts');return false">map them →</a>`;
  else if (!st.last_sync)
    msg = `<b>Step 3 of 4</b> · Run your first sync — ` +
          `<a href="#" onclick="showTab('sync');return false">fetch now →</a>`;
  else if ((st.last_sync.unruled || []).length)
    msg = `<b>Step 4 of 4</b> · ${st.last_sync.unruled.length} unruled payee(s) — ` +
          `<a href="#" onclick="showTab('rules');return false">add rules →</a> then ` +
          `<a href="#" onclick="showTab('sync');return false">re-fetch the range</a>`;
  else
    msg = `✓ All caught up — sync picks up new rows; schedule it on the ` +
          `<a href="#" onclick="showTab('sync');return false">Sync tab</a>.`;
  $('nextStep').innerHTML = msg;
}

/* --- connect ------------------------------------------------------------------ */

async function poll(){
  let st;
  try { st = await api(`/status?env=${ENV}`); } catch(e){ return; }
  refreshNextStep();
  const s = st.link;
  $('startBtn').disabled = (s.state === 'waiting');
  if (s.state === 'waiting' && s.link_url){
    $('linkCard').hidden = false;
    $('doneCard').hidden = true;
    $('linkUrl').href = s.link_url;
    $('waitStatus').textContent = 'Waiting for you to finish… (auto-detects)';
    $('waitStatus').className = 'status wait';
    $('linkExpires').textContent = s.expiration ? 'expires ' + new Date(s.expiration).toLocaleTimeString() : '';
    if (!pollTimer) pollTimer = setInterval(poll, 3000);
  } else if (s.state === 'connected' || st.has_token){
    if (pollTimer){ clearInterval(pollTimer); pollTimer = null; }
    $('linkCard').hidden = true;
    $('doneCard').hidden = !st.has_token;
    if (st.has_token) renderItems(st.items || []);
  } else if (s.state === 'expired' || s.state === 'error'){
    if (pollTimer){ clearInterval(pollTimer); pollTimer = null; }
    $('linkCard').hidden = false;
    $('waitStatus').textContent = (s.state === 'expired'
      ? 'Session expired — start a new one.' : 'Error: ' + (s.error || 'unknown'));
    $('waitStatus').className = 'status err';
  } else {
    if (pollTimer){ clearInterval(pollTimer); pollTimer = null; }
    $('linkCard').hidden = true;
  }
  const n = (st.items || []).length;
  $('footer').textContent =
    `env ${ENV} · ${n} connection${n === 1 ? '' : 's'}` +
    (n ? ' · ' + (st.items || []).map(i => i.institution || i.item_id).join(', ') : '');
}

function renderItems(items){
  const box = $('itemsList');
  box.innerHTML = '';
  for (const it of items){
    const div = document.createElement('div');
    div.className = 'kv';
    div.style.marginBottom = '.5rem';
    div.innerHTML =
      `<span class="ok">✓</span> <b>${esc(it.institution || it.item_id)}</b>` +
      ` <span class="muted">· item ${esc(it.item_id)} · linked ${esc(it.linked || '?')} · ` +
      `${it.accounts} account(s) · cursor ${it.has_cursor ? 'set' : '—'}</span>` +
      ` <button class="mini" style="margin-left:.5rem" ` +
      `onclick="disconnect('${esc(it.item_id)}')">disconnect</button>`;
    box.appendChild(div);
  }
}

async function startLink(){
  const s = $('startStatus');
  s.textContent = 'creating session…'; s.className = 'status wait';
  try {
    const r = await api('/link/start',
      {env: ENV, products: $('products').value.trim() || 'transactions'});
    s.textContent = 'ready — open the link below'; s.className = 'status ok';
    poll();
  } catch(e){ s.textContent = e.message; s.className = 'status err'; }
}

async function exchangeManual(){
  const pt = $('pt').value.trim();
  const s = $('manualStatus');
  if (!pt){ s.textContent = 'paste a token first'; return; }
  s.textContent = 'exchanging…'; s.className = 'status wait';
  try {
    await api('/link/exchange', {env: ENV, public_token: pt});
    s.textContent = 'connected ✓'; s.className = 'status ok';
    $('pt').value = '';
    poll();
  } catch(e){ s.textContent = e.message; s.className = 'status err'; }
}

async function disconnect(item_id){
  if (!confirm('Disconnect this bank (clear its stored token, cursor, ' +
               'account cache)? Generated files are kept.')) return;
  try {
    await api('/disconnect', {env: ENV, item_id});
    poll();
  } catch(e){ alert(e.message); }
}

/* --- accounts ----------------------------------------------------------------- */

async function loadAccounts(force){
  const s = $('accountsStatus');
  try {
    const r = await api(`/accounts?env=${ENV}`);
    const unmapped = r.accounts.filter(a => !a.mapped).length;
    s.textContent = r.accounts.length + ' account(s)' +
      (unmapped ? ' · ' + unmapped + ' unmapped' : ' · all mapped');
    s.className = unmapped ? 'status wait' : 'status ok';
    $('accountsHint').hidden = !!unmapped;
    const tb = $('accountsTable').querySelector('tbody');
    tb.innerHTML = '';
    $('accountsTable').hidden = !r.accounts.length;
    for (const a of r.accounts){
      const tr = document.createElement('tr');
      const bal = a.balance == null ? '—' :
        Number(a.balance).toLocaleString(undefined, {minimumFractionDigits: 2});
      tr.innerHTML =
        `<td>${esc(a.name || a.id)}</td><td>${esc(a.institution || '')}</td>` +
        `<td>${esc(a.mask || '')}</td>` +
        `<td>${esc(a.type || '')}/${esc(a.subtype || '')}</td><td>${bal}</td>` +
        `<td><input type="text" id="path-${esc(a.id)}" value="${esc(a.path || '')}" ` +
          `placeholder="${a.mapped ? '' : '(unmapped)'}"></td>` +
        `<td><button class="ghost" onclick="saveMap('${esc(a.id)}')">Save</button></td>`;
      tb.appendChild(tr);
    }
  } catch(e){ s.textContent = e.message; s.className = 'status err'; }
}

async function saveMap(id){
  const path = $('path-' + id).value.trim();
  if (!path) return;
  try { await api('/accounts/map', {env: ENV, account_id: id, path}); refreshNextStep(); }
  catch(e){ alert(e.message); }
}

async function initMap(){
  try {
    const r = await api('/accounts/init', {env: ENV});
    $('accountsStatus').textContent = 'drafted ' + r.drafted + ' path(s) — edit to taste';
    loadAccounts(true);
  } catch(e){ $('accountsStatus').textContent = e.message; $('accountsStatus').className = 'status err'; }
}

/* --- rules --------------------------------------------------------------------- */

async function loadRules(){
  try {
    const r = await api(`/rules?env=${ENV}`);
    const tb = $('rulesTable').querySelector('tbody');
    tb.innerHTML = '';
    $('rulesEmpty').style.display = r.rules.length ? 'none' : 'block';
    for (const rule of r.rules){
      const tr = document.createElement('tr');
      tr.innerHTML =
        `<td>${esc(rule.name)}</td><td><code>${esc(rule.match)}</code></td>` +
        `<td>${esc(rule.account)}</td>` +
        `<td><button class="mini" onclick="deleteRule('${esc(rule.name)}')">delete</button></td>`;
      tb.appendChild(tr);
    }
    const chips = $('unruledChips');
    chips.innerHTML = '';
    const unruled = (r.last_sync && r.last_sync.unruled) || [];
    if (!unruled.length){
      chips.innerHTML = r.last_sync
        ? '<span class="muted">✓ nothing unruled in the last run</span>'
        : '<span class="muted">— no last run recorded —</span>';
    }
    for (const payee of unruled){
      const span = document.createElement('span');
      span.className = 'chip';
      span.innerHTML = `<span>${esc(payee)}</span>`;
      const b = document.createElement('button');
      b.textContent = '+'; b.title = 'draft a rule for this payee';
      b.onclick = () => prefillRule(payee);
      span.appendChild(b);
      chips.appendChild(span);
    }
  } catch(e){ /* non-fatal */ }
}

function prefillRule(payee){
  $('ruleMatch').value = '\\' + payee.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  $('ruleAccount').focus();
  $('ruleAccount').scrollIntoView({behavior: 'smooth', block: 'center'});
}

async function addRule(){
  const s = $('ruleStatus');
  const body = {env: ENV,
    name: $('ruleName').value.trim(),
    match: $('ruleMatch').value.trim(),
    account: $('ruleAccount').value.trim()};
  try {
    const r = await api('/rules/add', body);
    s.textContent = 'added ' + r.name + ' ✓'; s.className = 'status ok';
    $('ruleName').value = ''; $('ruleMatch').value = ''; $('ruleAccount').value = '';
    loadRules();
  } catch(e){ s.textContent = e.message; s.className = 'status err'; }
}

async function deleteRule(name){
  if (!confirm('Delete rule "' + name + '"?')) return;
  try { await api('/rules/delete', {env: ENV, name}); loadRules(); }
  catch(e){ alert(e.message); }
}

async function testRule(){
  const s = $('testStatus');
  const sample = $('testSample').value.trim();
  if (!sample) return;
  try {
    const r = await api('/rules/test', {env: ENV, sample});
    if (r.matched)
      { s.textContent = '→ ' + r.matched + ' · ' + r.account; s.className = 'status ok'; }
    else
      { s.textContent = 'no match (would book to Uncategorized)'; s.className = 'status wait'; }
  } catch(e){ s.textContent = e.message; s.className = 'status err'; }
}

/* --- sync ----------------------------------------------------------------------- */

function loadCron(){
  api(`/state?env=${ENV}`).then(st => {
    $('cronLine').textContent =
      `30 6 * * * cd ${st.app_dir} && python3 -m beangulp_plaid --env ${ENV} fetch >> out/cron.log 2>&1`;
  }).catch(() => {});
}

async function runSync(mode){
  const s = $(mode === 'range' ? 'rangeStatus' : 'syncStatus');
  const btn = $(mode === 'range' ? null : 'syncBtn');
  if (btn) btn.disabled = true;
  s.textContent = 'running…'; s.className = 'status wait';
  const body = {env: ENV, mode};
  if (mode === 'range') body.start = $('rangeStart').value;
  try {
    const r = await api('/sync', body);
    s.textContent = 'done ✓'; s.className = 'status ok';
    $('syncResult').innerHTML =
      `<div>${esc(r.report || 'no rows')}</div>` +
      (r.file ? `<div>wrote <code>${esc(r.file)}</code></div>`
              : '<div>nothing new — cursor advanced</div>') +
      (r.count != null ? `<div>${r.count} rows in range</div>` : '');
    refreshNextStep();
  } catch(e){ s.textContent = e.message; s.className = 'status err'; }
  if (btn) btn.disabled = false;
}

/* --- ledger ----------------------------------------------------------------------- */

async function loadFiles(){
  try {
    const r = await api(`/files?env=${ENV}`);
    const ul = $('fileList');
    ul.innerHTML = '';
    if (!r.files.length){
      ul.innerHTML = '<li style="cursor:default">no files yet — run a sync</li>';
      return;
    }
    for (const f of r.files){
      const li = document.createElement('li');
      li.innerHTML = `<span>${esc(f.name)}</span>` +
        `<span class="muted">${new Date(f.mtime*1000).toLocaleString()} · ${Math.max(1, Math.round(f.size/1024))} KB</span>`;
      li.onclick = () => showFile(f.name, li);
      ul.appendChild(li);
    }
    showFile(r.files[0].name, ul.firstChild);
  } catch(e){ /* non-fatal */ }
}

async function showFile(name, li){
  document.querySelectorAll('#fileList li').forEach(x => x.classList.remove('cur'));
  if (li) li.classList.add('cur');
  try {
    const r = await api(`/ledger?env=${ENV}&file=${encodeURIComponent(name)}`);
    $('ledgerPre').textContent = r.text;
    $('ledgerFile').textContent = r.file;
  } catch(e){ $('ledgerPre').textContent = e.message; }
}

function esc(s){ return String(s ?? '').replace(/[&<>"']/g,
  c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }

// default range start: 90 days ago
(() => {
  const d = new Date(Date.now() - 90*86400000);
  $('rangeStart').value = d.toISOString().slice(0, 10);
})();

poll();
</script>
</body></html>
"""
