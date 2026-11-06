"""The single-page UI (served at /). No external dependencies."""

PAGE = r"""<!doctype html>
<html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>beangulp · plaid</title>
<style>
  :root { color-scheme: light dark; --accent:#2563eb; --ok:#1a7f37; --err:#b42318;
          --warn:#8a6d00; --line:#8884; }
  * { box-sizing: border-box; }
  body { font-family: system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
         max-width: 62rem; margin: 0 auto; padding: 1.5rem 1.25rem 3rem;
         line-height: 1.5; }
  header { display: flex; align-items: baseline; justify-content: space-between;
           flex-wrap: wrap; gap: .75rem; margin-bottom: 1rem; }
  h1 { font-size: 1.3rem; margin: 0; }
  h1 small { font-weight: 400; opacity: .6; font-size: .8rem; }
  .envtoggle { display: inline-flex; border: 1px solid var(--line); border-radius: 99px;
               overflow: hidden; }
  .envtoggle button { font: inherit; font-size: .85rem; padding: .35rem .9rem;
                      border: 0; background: transparent; cursor: pointer; opacity: .6; }
  .envtoggle button.on { background: var(--accent); color: #fff; opacity: 1; }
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
  a.linkbtn { display: inline-block; font: inherit; padding: .55rem 1rem;
              border-radius: 8px; background: #111; color: #fff;
              text-decoration: none; }
  .status { font-variant-numeric: tabular-nums; font-size: .92rem; }
  .ok { color: var(--ok); } .err { color: var(--err); } .wait { color: var(--warn); }
  .muted { opacity: .65; font-size: .88rem; }
  code, pre { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
  code { background: #8882; padding: .08rem .35rem; border-radius: 4px; font-size: .85em; }
  pre { background: #14161c; color: #dfe3ea; padding: 1rem; border-radius: 10px;
        overflow-x: auto; font-size: .8rem; line-height: 1.55; max-height: 30rem; }
  table { width: 100%; border-collapse: collapse; font-size: .9rem; }
  th, td { text-align: left; padding: .5rem .6rem; border-bottom: 1px solid var(--line);
           vertical-align: middle; }
  th { font-size: .75rem; text-transform: uppercase; letter-spacing: .06em; opacity: .7; }
  input[type=text] { font: inherit; font-size: .85rem; padding: .35rem .5rem;
                     border: 1px solid var(--line); border-radius: 6px; width: 100%; }
  td input { min-width: 16rem; }
  textarea { width: 100%; font: inherit; font-size: .85rem; padding: .5rem;
             border: 1px solid var(--line); border-radius: 6px; }
  .row { display: flex; gap: .75rem; align-items: center; flex-wrap: wrap; }
  .kv { font-size: .88rem; }
  .kv b { font-variant-numeric: tabular-nums; }
  footer { margin-top: 2rem; font-size: .8rem; opacity: .6;
           font-variant-numeric: tabular-nums; }
</style></head>
<body>
<header>
  <h1>beangulp · plaid <small>ingestion front end</small></h1>
  <div class="envtoggle" id="envtoggle">
    <button data-env="sandbox" class="on">sandbox</button>
    <button data-env="production">production</button>
  </div>
</header>

<nav id="tabs">
  <button data-tab="connect" class="on">Connect</button>
  <button data-tab="accounts">Accounts</button>
  <button data-tab="sync">Sync</button>
  <button data-tab="ledger">Ledger</button>
</nav>

<!-- CONNECT -->
<section id="tab-connect" class="on">
  <div class="card">
    <h3>1 · Start a Plaid Link session</h3>
    <div class="row">
      <input type="text" id="products" value="transactions" style="width:14rem"
             title="comma-separated: transactions,investments,liabilities">
      <button class="act" id="startBtn" onclick="startLink()">Start Plaid Link</button>
      <span class="status" id="startStatus"></span>
    </div>
    <p class="muted">Products: <code>transactions</code> (plus <code>investments</code>,
       <code>liabilities</code> once enabled on your Plaid account). The link URL is
       single-use and expires in 30 minutes. Hosted by Plaid — this page never
       sees your bank credentials.</p>
  </div>
  <div class="card" id="linkCard" hidden>
    <h3>2 · Log in to your bank</h3>
    <div class="row">
      <a class="linkbtn" id="linkUrl" target="_blank" rel="noopener">Open Plaid Link</a>
      <span class="status wait" id="waitStatus">Waiting for you to finish… (auto-detects)</span>
    </div>
    <details style="margin-top:.8rem">
      <summary class="muted">Fallback: paste the public token</summary>
      <div class="row" style="margin-top:.5rem">
        <textarea id="pt" rows="2" placeholder="public_token…"></textarea>
        <button class="ghost" onclick="exchangeManual()">Exchange</button>
        <span class="status" id="manualStatus"></span>
      </div>
    </details>
  </div>
  <div class="card" id="doneCard" hidden>
    <h3>Connected</h3>
    <p class="ok" id="doneMsg"></p>
    <p class="muted">Next: map the accounts, then run a sync.</p>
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
      <thead><tr><th>Account</th><th>Mask</th><th>Type</th><th>Balance</th>
      <th>Beancount path</th><th></th></tr></thead>
      <tbody></tbody>
    </table>
  </div>
</section>

<!-- SYNC -->
<section id="tab-sync">
  <div class="card">
    <h3>Run a cursor sync</h3>
    <div class="row">
      <button class="act" id="syncBtn" onclick="runSync()">Fetch now</button>
      <span class="status" id="syncStatus"></span>
    </div>
    <p class="muted">Pulls only rows newer than the stored cursor (plus corrections),
       writes <code>out/sync-&lt;env&gt;-&lt;stamp&gt;.bean</code>, and advances the cursor.
       Safe to run from cron.</p>
    <div id="syncResult" class="kv" style="margin-top:.8rem"></div>
  </div>
</section>

<!-- LEDGER -->
<section id="tab-ledger">
  <div class="card">
    <div class="row" style="justify-content:space-between">
      <h3 style="margin:0">Latest generated ledger</h3>
      <button class="ghost" onclick="loadLedger()">Reload</button>
    </div>
    <p class="muted" id="ledgerFile"></p>
    <pre id="ledgerPre">—</pre>
  </div>
</section>

<footer id="footer">not connected</footer>

<script>
let ENV = 'sandbox';
let pollTimer = null;
const $ = id => document.getElementById(id);

function setEnv(env){
  ENV = env;
  document.querySelectorAll('#envtoggle button').forEach(b =>
    b.classList.toggle('on', b.dataset.env === env));
  refreshConnect(); refreshFooter();
}
document.querySelectorAll('#envtoggle button').forEach(b =>
  b.addEventListener('click', () => setEnv(b.dataset.env)));

document.querySelectorAll('#tabs button').forEach(b =>
  b.addEventListener('click', () => {
    document.querySelectorAll('#tabs button').forEach(x => x.classList.toggle('on', x === b));
    document.querySelectorAll('section').forEach(s => s.classList.toggle('on', s.id === 'tab-' + b.dataset.tab));
    if (b.dataset.tab === 'accounts') loadAccounts();
    if (b.dataset.tab === 'ledger') loadLedger();
  }));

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

function refreshConnect(){
  // Called on env change / load; the poll loop drives the waiting state.
  poll();
}

async function poll(){
  let st;
  try { st = await api(`/status?env=${ENV}`); } catch(e){ return; }
  refreshFooter(st);
  const s = st.link;
  $('startBtn').disabled = (s.state === 'waiting');
  if (s.state === 'waiting' && s.link_url){
    $('linkCard').hidden = false;
    $('doneCard').hidden = true;
    $('linkUrl').href = s.link_url;
    $('waitStatus').textContent = 'Waiting for you to finish… (auto-detects)';
    $('waitStatus').className = 'status wait';
    if (!pollTimer) pollTimer = setInterval(poll, 3000);
  } else if (s.state === 'connected' || st.has_token){
    if (pollTimer){ clearInterval(pollTimer); pollTimer = null; }
    $('linkCard').hidden = true;
    $('doneCard').hidden = !st.has_token;
    if (st.has_token){
      $('doneMsg').textContent = 'Connected · item ' + (st.item_id || '?') +
        ' · linked ' + (st.linked || '?') + ' · cursor ' + (st.cursor || '(none)');
    }
  } else if (s.state === 'expired' || s.state === 'error'){
    if (pollTimer){ clearInterval(pollTimer); pollTimer = null; }
    $('linkCard').hidden = false;
    $('waitStatus').textContent = (s.state === 'expired'
      ? 'Link session expired — start a new one.' : 'Error: ' + (s.error || 'unknown'));
    $('waitStatus').className = 'status err';
  } else {
    if (pollTimer){ clearInterval(pollTimer); pollTimer = null; }
    $('linkCard').hidden = true;
  }
}

async function startLink(){
  const s = $('startStatus');
  s.textContent = 'creating link token…'; s.className = 'status wait';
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
    const r = await api('/link/exchange', {env: ENV, public_token: pt});
    s.textContent = 'connected ✓'; s.className = 'status ok';
    $('pt').value = '';
    poll();
  } catch(e){ s.textContent = e.message; s.className = 'status err'; }
}

async function loadAccounts(force){
  const s = $('accountsStatus');
  s.textContent = force ? 'loading…' : s.textContent;
  try {
    const r = await api(`/accounts?env=${ENV}`);
    s.textContent = r.accounts.length + ' account(s)'; s.className = 'status ok';
    const tb = $('accountsTable').querySelector('tbody');
    tb.innerHTML = '';
    $('accountsTable').hidden = false;
    for (const a of r.accounts){
      const tr = document.createElement('tr');
      const bal = a.balance == null ? '—' :
        Number(a.balance).toLocaleString(undefined, {minimumFractionDigits: 2});
      tr.innerHTML =
        `<td>${esc(a.name || a['official-name'] || a.id)}</td>` +
        `<td>${esc(a.mask || '')}</td>` +
        `<td>${esc(a.type || '')}/${esc(a.subtype || '')}</td>` +
        `<td>${bal}</td>` +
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
  try { await api('/accounts/map', {env: ENV, account_id: id, path}); }
  catch(e){ alert(e.message); }
}

async function initMap(){
  try {
    const r = await api('/accounts/init', {env: ENV});
    $('accountsStatus').textContent = 'drafted ' + r.drafted + ' path(s) — edit to taste';
    $('accountsStatus').className = 'status ok';
    loadAccounts(true);
  } catch(e){ $('accountsStatus').textContent = e.message; $('accountsStatus').className = 'status err'; }
}

async function runSync(){
  const s = $('syncStatus');
  $('syncBtn').disabled = true;
  s.textContent = 'syncing…'; s.className = 'status wait';
  try {
    const r = await api('/sync', {env: ENV});
    s.textContent = 'done ✓'; s.className = 'status ok';
    $('syncResult').innerHTML =
      `<div>seen <b>${r.seen}</b> · removed <b>${r.removed}</b> · pages <b>${r.pages}</b></div>` +
      (r.file ? `<div>wrote <code>${esc(r.file)}</code></div>` :
               '<div>nothing new — cursor advanced</div>') +
      (r.report ? `<div>${esc(r.report)}</div>` : '') +
      `<div>cursor <code>${esc(r.cursor || '(unchanged)')}</code></div>`;
  } catch(e){ s.textContent = e.message; s.className = 'status err'; }
  $('syncBtn').disabled = false;
}

async function loadLedger(){
  try {
    const r = await api(`/ledger?env=${ENV}`);
    if (r.text == null){ $('ledgerPre').textContent = '— no sync output yet —';
                         $('ledgerFile').textContent = ''; return; }
    $('ledgerPre').textContent = r.text;
    $('ledgerFile').textContent = r.file;
  } catch(e){ $('ledgerPre').textContent = e.message; }
}

function refreshFooter(st){
  st = st || null;
  $('footer').textContent = st
    ? `item ${st.item_id || '—'} · linked ${st.linked || '—'} · cursor ${st.cursor || '—'} · env ${ENV}`
    : `env ${ENV}`;
}

function esc(s){ return String(s ?? '').replace(/[&<>"']/g,
  c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }

poll();
</script>
</body></html>
"""
