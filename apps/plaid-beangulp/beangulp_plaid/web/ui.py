"""The single-page UI (served at /). No external dependencies.

Information architecture for day-to-day use:

- **Dashboard** (default) — the glance view: money in/out, top categories,
  recent rows with their categories, what needs review, transfer health.
- **Top-right actions** — environment switch, Accounts, Rules, Review,
  Sync now.
- **Accounts** — management: your banks, add a bank, beancount mapping.
- **Rules** — user rules (edit/add with amount conditions) + the bundled
  defaults (read-only) + a live preview against real recent rows.
- **Review** — the edge-case queue: rows nothing categorized, and
  unpaired transfer legs. One click creates the rule; the pipeline
  recomputes the whole dataset with it.
- **Sync / Ledger** — the machinery: cursor sync, backfill, recompute,
  the raw-log stats, and the generated files.
"""

PAGE = r"""<!doctype html>
<html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>beangulp · plaid</title>
<style>
  :root {
    color-scheme: light;
    --bg:#f5f6f8; --card:#ffffff; --ink:#16181d; --muted:#69707d;
    --line:#e6e8ee; --accent:#0f766e; --accent-ink:#0d5f58; --accent-soft:#e6f4f2;
    --ok:#15803d; --ok-soft:#e8f5ec; --err:#b42318; --err-soft:#fdecea;
    --warn:#92600a; --warn-soft:#fdf3e2;
    --shadow:0 1px 2px rgba(16,24,40,.05), 0 1px 6px rgba(16,24,40,.04);
  }
  * { box-sizing: border-box; }
  body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto,
         "Helvetica Neue", Arial, sans-serif;
         background: var(--bg); color: var(--ink);
         max-width: 72rem; margin: 0 auto; padding: 0 1.25rem 3rem;
         line-height: 1.5; -webkit-font-smoothing: antialiased; }
  header { display: flex; align-items: center; justify-content: space-between;
           flex-wrap: wrap; gap: .75rem; padding: 1.1rem 0 .4rem; }
  .hdr-actions { display: flex; align-items: center; gap: .5rem; flex-wrap: wrap; }
  h1 { font-size: 1.15rem; margin: 0; font-weight: 650; letter-spacing: -.01em; }
  h1 small { font-weight: 450; color: var(--muted); font-size: .8rem; }
  .envtoggle { display: inline-flex; border: 1px solid var(--line); border-radius: 99px;
               overflow: hidden; background: var(--card); }
  .envtoggle button { font: inherit; font-size: .75rem; padding: .28rem .7rem;
                      border: 0; background: transparent; cursor: pointer;
                      color: var(--muted); font-weight: 550; }
  .envtoggle button.on { background: var(--ink); color: #fff; }
  nav { display: flex; gap: .3rem; padding: .9rem 0 1rem; flex-wrap: wrap; }
  nav button { font: inherit; font-size: .88rem; font-weight: 550;
               padding: .45rem 1rem; border: 0; border-radius: 99px;
               background: transparent; cursor: pointer; color: var(--muted); }
  nav button:hover { background: #00000008; color: var(--ink); }
  nav button.on { background: var(--card); color: var(--accent-ink);
                  box-shadow: var(--shadow); font-weight: 600; }
  section.view { display: none; }
  section.view.on { display: block; animation: fade .25s ease-out; }
  @keyframes fade { from { opacity: 0; transform: translateY(4px); } to { opacity: 1; } }
  .card { background: var(--card); border: 1px solid var(--line); border-radius: 14px;
          padding: 1.15rem 1.3rem; margin: 0 0 1rem; box-shadow: var(--shadow); }
  .card h3 { margin: 0 0 .65rem; font-size: .95rem; font-weight: 650;
             letter-spacing: -.01em; }
  .card .sub { color: var(--muted); font-size: .78rem; margin: -.45rem 0 .7rem; }
  .grid2 { display: grid; grid-template-columns: 1fr 1fr; gap: 1rem;
          align-items: start; }
  @media (max-width: 50rem) { .grid2 { grid-template-columns: 1fr; } }
  /* A grid track's automatic minimum is its content's min-content width, and
     an ECharts canvas reports the pixel width it was created at — so the two
     dashboard cards used to fight over the row: the Investments canvas pinned
     the right track wide and squeezed the donut card to 386px on some months
     and 548px on others, which is far too little room for a category label.
     min-width:0 lets the tracks stay 1fr 1fr and the canvases size to them. */
  .grid2 > .card { margin-bottom: 1rem; min-width: 0; }
  /* hero + KPIs */
  .hero { display: flex; gap: 1.5rem; align-items: center; flex-wrap: wrap; }
  .hero-label { font-size: .8rem; font-weight: 600; text-transform: uppercase;
                letter-spacing: .07em; color: var(--muted); }
  .hero-num { font-size: 2.7rem; font-weight: 700; letter-spacing: -.03em;
              font-variant-numeric: tabular-nums; line-height: 1.15; }
  .hero-delta { font-size: .9rem; font-weight: 600; font-variant-numeric: tabular-nums; }
  .hero-delta.up { color: var(--ok); } .hero-delta.down { color: var(--err); }
  .hero-chart { flex: 1; min-width: 260px; height: 130px; }
  .kpis { display: grid; grid-template-columns: repeat(3, 1fr); gap: 1rem; margin-bottom: 1rem; }
  @media (max-width: 50rem) { .kpis { grid-template-columns: 1fr; } }
  .kpi { background: var(--card); border: 1px solid var(--line); border-radius: 14px;
         padding: .95rem 1.15rem; box-shadow: var(--shadow); margin: 0; }
  .kpi .k { font-size: .75rem; font-weight: 600; text-transform: uppercase;
            letter-spacing: .06em; color: var(--muted); }
  .kpi .v { font-size: 1.45rem; font-weight: 700; letter-spacing: -.02em;
            font-variant-numeric: tabular-nums; margin-top: .15rem; }
  .kpi .d { font-size: .78rem; color: var(--muted); font-variant-numeric: tabular-nums; }
  .kpi .v.pos { color: var(--ok); } .kpi .v.neg { color: var(--err); }
  button.act { font: inherit; font-size: .85rem; font-weight: 600; padding: .5rem 1rem;
               border-radius: 9px; border: 1px solid transparent;
               background: var(--accent); color: #fff; cursor: pointer; }
  button.act:hover { background: var(--accent-ink); }
  button.act:disabled { opacity: .5; cursor: default; }
  button.ghost { font: inherit; font-size: .83rem; font-weight: 550;
                 padding: .45rem .9rem; border-radius: 9px;
                 border: 1px solid var(--line); background: var(--card);
                 color: var(--ink); cursor: pointer; }
  button.ghost:hover { border-color: #c9cdd6; }
  button.ghost.danger { border-color: var(--err); color: var(--err); }
  button.mini { font: inherit; font-size: .76rem; padding: .22rem .6rem;
                border-radius: 7px; border: 1px solid var(--line);
                background: var(--card); color: var(--ink); cursor: pointer; }
  button.mini:hover { border-color: #c9cdd6; }
  button.mini.on { background: var(--ink); color: #fff; border-color: var(--ink); }
  button.mini:disabled { opacity: .35; cursor: default; border-color: var(--line); }
  /* month navigation for the spending views */
  .monthnav { display: flex; align-items: center; gap: .45rem; margin-bottom: .9rem; }
  .monthnav button { width: 2rem; height: 1.7rem; font-size: 1rem; line-height: 1;
                     padding: 0; }
  .monthnav .label { font-weight: 650; font-size: .95rem; min-width: 7.2rem;
                     text-align: center; font-variant-numeric: tabular-nums; }
  a.linkbtn { display: inline-block; font: inherit; font-weight: 600;
              padding: .5rem 1rem; border-radius: 9px; background: var(--ink);
              color: #fff; text-decoration: none; }
  .status { font-variant-numeric: tabular-nums; font-size: .9rem; }
  .ok { color: var(--ok); } .err { color: var(--err); } .wait { color: var(--warn); }
  .muted { color: var(--muted); font-size: .85rem; }
  .trunc { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  code, pre { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
  code { background: #0000000d; padding: .08rem .35rem; border-radius: 5px; font-size: .85em; }
  pre.ledger { background: #14161c; color: #dfe3ea; padding: 1rem; border-radius: 12px;
        overflow-x: auto; font-size: .8rem; line-height: 1.55; max-height: 30rem; }
  pre.cron { background: #0000000a; padding: .7rem .9rem; border-radius: 9px;
             font-size: .8rem; overflow-x: auto; }
  table { width: 100%; border-collapse: collapse; font-size: .87rem; }
  th, td { text-align: left; padding: .55rem .6rem;
           border-bottom: 1px solid var(--line); vertical-align: middle; }
  th { font-size: .7rem; font-weight: 650; text-transform: uppercase;
       letter-spacing: .07em; color: var(--muted); }
  tr:last-child td { border-bottom: 0; }
  tbody tr:hover td { background: #00000004; }
  input[type=text], input[type=date], input[list], select {
    font: inherit; font-size: .85rem; padding: .35rem .55rem;
    border: 1px solid var(--line); border-radius: 8px; background: var(--card);
    color: var(--ink); }
  td input { min-width: 14rem; }
  .row { display: flex; gap: .75rem; align-items: center; flex-wrap: wrap; }
  .kv { font-size: .86rem; }
  .kv b { font-variant-numeric: tabular-nums; }
  .chips { display: flex; gap: .4rem; flex-wrap: wrap; margin: .4rem 0 .9rem; }
  .chip { cursor: pointer; color: var(--ink); font-weight: 550; }
  .chip .dot { width: .55rem; height: .55rem; border-radius: 50%; display: inline-block; }
  .chip:hover { border-color: #c9cdd6; }
  .chip.on { background: var(--accent-soft); border-color: var(--accent); color: var(--accent-ink); font-weight: 650; }
  .steps { margin: .3rem 0 .9rem; padding-left: 1.35rem; }
  .steps li { margin: .3rem 0; font-size: .88rem; }
  .dz { border: 2px dashed var(--line); border-radius: 12px; padding: 1rem;
        text-align: center; background: #fafbfd; margin-top: .7rem; }
  .dz.over { border-color: var(--accent); background: var(--accent-soft); }
  .dz-text { font-size: .88rem; color: var(--muted); }
  .dz a { color: var(--accent-ink); font-weight: 650; }
  .sel, .inp { font: inherit; font-size: .85rem; padding: .38rem .6rem;
               border: 1px solid var(--line); border-radius: 8px;
               background: var(--card); color: var(--ink); }
  .maptable { width: 100%; border-collapse: collapse; margin: .5rem 0; }
  .maptable th, .maptable td { text-align: left; font-size: .82rem;
               padding: .35rem .5rem; border-bottom: 1px solid var(--line); }
  .maptable th { color: var(--muted); font-weight: 600; }
  .chip { display: inline-flex; align-items: center; gap: .4rem; border: 1px solid var(--line);
          border-radius: 99px; padding: .22rem .7rem; margin: .15rem .3rem .15rem 0;
          font-size: .82rem; background: var(--card); }
  .filelist { list-style: none; margin: 0 0 .8rem; padding: 0; }
  .filelist li { padding: .45rem .7rem; border: 1px solid var(--line); border-radius: 10px;
                 margin-bottom: .35rem; font-size: .87rem; cursor: pointer;
                 display: flex; justify-content: space-between; gap: 1rem;
                 background: var(--card); }
  .filelist li:hover { border-color: var(--accent); }
  .filelist li.cur { border-color: var(--accent); background: var(--accent-soft); }
  .attention { border: 1px solid #f0d9a8; background: var(--warn-soft);
               border-radius: 12px; padding: .65rem 1.1rem; margin: 0 0 1rem;
               font-size: .88rem; color: #6b4a08; box-shadow: var(--shadow); }
  .attention a { color: var(--warn); font-weight: 650; }
  .allclear { border: 1px solid #bfe3cb; background: var(--ok-soft); border-radius: 12px;
              padding: .8rem 1.15rem; font-size: .92rem; color: #14532d;
              font-weight: 550; box-shadow: var(--shadow); margin-bottom: 1rem; }
  .big { font-size: 1.5rem; font-weight: 650; font-variant-numeric: tabular-nums; }
  .txrow { display: grid; grid-template-columns: 5.2rem 1fr auto auto; gap: .6rem;
           align-items: baseline; padding: .4rem 0;
           border-bottom: 1px solid var(--line); font-size: .86rem; }
  .txrow:last-child { border-bottom: 0; }
  .txrow .amt { font-variant-numeric: tabular-nums; white-space: nowrap; font-weight: 550; }
  .txrow .amt.neg { color: var(--ink); } .txrow .amt.pos { color: var(--ok); }
  .badge { display: inline-block; font-size: .7rem; font-weight: 600;
           padding: .1rem .55rem; border-radius: 99px; white-space: nowrap; }
  .badge.cat { background: var(--ok-soft); color: var(--ok); }
  .badge.nocat { background: var(--warn-soft); color: var(--warn); }
  .badge.transfer { background: var(--accent-soft); color: var(--accent-ink); }
  .badge.income { background: var(--ok-soft); color: var(--ok); }
  .badge.pending { background: #eef0f4; color: var(--muted); }
  .badge.default { opacity: .75; }
  /* the credit card's computed reading — a direction, not a verdict */
  .badge.cc-down { background: var(--ok-soft); color: var(--ok); }
  .badge.cc-up { background: var(--err-soft); color: var(--err); }
  .badge.cc-flat { background: #eef0f4; color: var(--muted); }
  .preview { border: 1px solid var(--line); border-radius: 12px; overflow: hidden;
             display: flex; flex-direction: column; background: var(--card); }
  .preview-head { padding: .6rem .9rem; font-size: .85rem; border-bottom: 1px solid var(--line);
                  background: #00000004; display: flex; justify-content: space-between; gap: 1rem; }
  .preview-list { overflow-y: auto; max-height: 34rem; }
  .prow { padding: .5rem .9rem; border-bottom: 1px solid var(--line); font-size: .85rem; }
  .prow:last-child { border-bottom: 0; }
  #spendDialog[hidden] { display: none !important; }
  .prow .desc { font-weight: 500; }
  .prow .meta { color: var(--muted); font-size: .78rem; font-variant-numeric: tabular-nums; }
  a { color: var(--accent); text-decoration: none; font-weight: 550; }
  a:hover { text-decoration: underline; }
  footer { margin-top: 2rem; font-size: .78rem; color: var(--muted);
           font-variant-numeric: tabular-nums; text-align: center; }
  /* completeness: progress bar + month×account heatmap */
  .cmpbar { height: .55rem; border-radius: 99px; background: #e9ebf0;
            overflow: hidden; margin-top: .35rem; }
  .cmpbar > div { height: 100%; background: var(--ok); border-radius: 99px;
                  min-width: 0; }
  .cmpdot { display: inline-block; width: .65rem; height: .65rem;
            border-radius: 3px; vertical-align: baseline; }
  .cmpscroll { overflow-x: auto; padding-bottom: .3rem; }
  .cmpgrid { display: grid; gap: 3px; min-width: max-content; }
  .cmprowlabel { min-width: 15rem; max-width: 15rem; padding-right: .6rem;
                 font-size: .78rem; line-height: 1.3; }
  .cmprowlabel .nm { font-weight: 600; display: block; overflow: hidden;
                     text-overflow: ellipsis; white-space: nowrap; }
  .cmprowlabel .pt { color: var(--muted); font-size: .7rem; display: block;
                     overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .cmphead { font-size: .6rem; color: var(--muted); text-align: center;
             font-variant-numeric: tabular-nums; line-height: 1.2;
             align-self: end; }
  .cmpcell { width: 1.55rem; height: 1.55rem; border-radius: 4px; }
  .cmpcell.verified { background: var(--ok); }
  .cmpcell.live { background: #2563eb; }
  .cmpcell.statement { background: #d97706; }
  .cmpcell.gap { background: #e4e7ec; border: 1px dashed #aeb5c2; }
  .cmpcell.current { background: repeating-linear-gradient(45deg,
       #b9c0cc 0 3px, #e8ebf0 3px 6px); }
  .cmpcell.none { background: transparent; }
  .cmplegend { display: inline-flex; align-items: center; gap: .3rem;
               color: var(--muted); white-space: nowrap; }
  .goalcard { border: 1px solid var(--line); border-radius: 12px;
              padding: .7rem .95rem; margin-bottom: .6rem; background: var(--card); }
  .goalcard summary { cursor: pointer; font-size: .8rem; color: var(--muted); }
  .goalcard pre { margin: .5rem 0 0; font-size: .76rem; background: #0000000a;
                  padding: .6rem .8rem; border-radius: 8px; overflow-x: auto;
                  white-space: pre-wrap; }
</style>
<script src="/static/echarts.min.js"></script>
</head>
<body>
<header>
  <h1>beangulp <small>personal finance</small></h1>
  <div class="hdr-actions">
    <span class="status" id="hdrSyncStatus"></span>
    <button class="act" id="hdrSync" onclick="hdrSync()">Sync now</button>
  </div>
</header>

<nav id="tabs">
  <button data-tab="dashboard" class="on">Dashboard</button>
  <button data-tab="spending">Spending</button>
  <button data-tab="completeness">Completeness</button>
  <button data-tab="accounts">Accounts</button>
  <button data-tab="import">Import</button>
  <button data-tab="transfers">Transfers</button>
  <button data-tab="review">Review</button>
  <button data-tab="rules">Rules</button>
  <button data-tab="sync">Data</button>
  <button data-tab="ledger">History</button>
</nav>

<!-- DASHBOARD -->
<section id="tab-dashboard" class="view on">
  <div id="attention" class="attention" hidden></div>
  <div id="dashEmpty" class="card" hidden>
    <h3>Welcome</h3>
    <p class="kv">No data in <b id="dashEnvName"></b> yet.</p>
    <div class="row">
      <button class="act" onclick="showTab('accounts')">Add your first bank</button>
      <button class="ghost" onclick="backfill()">Import full history</button>
    </div>
  </div>
  <div id="dashBody" hidden>
    <div class="card hero">
      <div>
        <div class="hero-label">Net worth · <span id="heroNwDate"></span></div>
        <div class="hero-num" id="heroNw">—</div>
        <div class="hero-delta" id="heroDelta"></div>
      </div>
      <div class="hero-chart" id="heroNwChart"></div>
    </div>
    <!-- credit card status: balance, trend vs the previous snapshot day,
         days since the last posted payment (hidden when there is no
         credit-type account) -->
    <div class="card" id="dashCredit" hidden>
      <h3 style="margin:0">Credit card</h3>
      <div class="sub">from balance snapshots and posted payments &middot; the
        feed carries no due date, so none is invented</div>
      <div id="dashCreditRows"></div>
    </div>
    <div class="monthnav" id="dashMonthNav" hidden>
      <button class="mini" id="dashMonthPrev" title="Previous month"
              aria-label="Previous month">&#8249;</button>
      <span class="label" id="dashMonthLabel">—</span>
      <button class="mini" id="dashMonthNext" title="Next month"
              aria-label="Next month">&#8250;</button>
      <span class="muted" id="dashMonthNote" style="font-size:.78rem"></span>
    </div>
    <div class="kpis">
      <div class="kpi"><div class="k" id="kpiSpendK">Spent this month</div>
        <div class="v" id="kpiSpend">—</div><div class="d" id="kpiSpendD"></div></div>
      <div class="kpi"><div class="k" id="kpiIncomeK">Income this month</div>
        <div class="v pos" id="kpiIncome">—</div><div class="d" id="kpiIncomeD"></div></div>
      <div class="kpi"><div class="k" id="kpiNetK">Cash flow this month</div>
        <div class="v" id="kpiNet">—</div><div class="d" id="kpiNetD"></div></div>
    </div>
    <div class="card" id="dashStatus" style="display:flex;flex-wrap:wrap;
      gap:.4rem 2rem;align-items:center;font-size:.87rem;margin-top:1rem"></div>
    <div class="grid2">
      <div class="card">
        <h3 style="margin:0">Spending by category</h3>
        <div class="sub" id="dashCatSub"></div>
        <div id="dashCategories"></div>
        <div style="text-align:right;margin-top:.2rem">
          <a href="#" onclick="showTab('spending');return false"
             style="font-size:.83rem;font-weight:600">Spending details →</a>
        </div>
      </div>
      <div class="card">
        <h3>Investments</h3>
        <div class="sub" id="dashPfSub"></div>
        <div id="dashPortfolio" style="width:100%;height:230px"></div>
      </div>
    </div>
    <div class="grid2">
      <div class="card">
        <div class="row" style="justify-content:space-between">
          <h3 style="margin:0">Recent activity</h3>
          <div class="row" style="gap:.7rem">
            <a href="#" onclick="showTab('completeness');return false"
               style="font-size:.83rem;font-weight:600">Completeness →</a>
            <button class="ghost" onclick="showTab('ledger')">History</button>
          </div>
        </div>
        <div id="dashRecent" style="margin-top:.5rem"></div>
      </div>
      <div class="card">
        <h3>Cash flow by month</h3>
        <div id="dashCashflow" style="width:100%;height:230px"></div>
        <div class="muted" style="font-size:.75rem;margin-top:.5rem">
          the 6 months up to the selected month
          · a month with no transactions shows 0 · † partial month</div>
      </div>
    </div>
    <div class="card">
      <div class="row" style="justify-content:space-between">
        <h3 style="margin:0">Accounts</h3>
        <button class="ghost" onclick="showTab('accounts')">Manage</button>
      </div>
      <div id="dashAccounts" style="margin-top:.5rem"></div>
    </div>
  </div>
</section>

<!-- TRANSFERS (unpaired legs) -->
<section id="tab-transfers" class="view">
  <div class="card" style="margin-bottom:1rem">
    <h3>Unpaired legs</h3>
    <p class="muted" style="font-size:.85em;margin-top:0">
      One side of a transfer whose counterparty the matcher could not
      find. <b>Pair</b> two legs (same amount, opposite direction) to
      render them as one direct transfer. <b>One-sided</b> acknowledges
      a leg with no visible counterparty — family money, an unlinked
      card's autopay — it stops counting as an open leg.
    </p>
    <div id="transferUnpaired"></div>
  </div>
  <div class="card">
    <h3>One-sided (acknowledged)</h3>
    <div class="muted" style="font-size:.83em;margin:-.3rem 0 .6rem">
      Money with no counterparty in the data — family, payroll, unlinked accounts. Amounts are as seen in the listed account (− out, + in). Expand a row for the individual legs.</div>
    <div id="transferOneSided"></div>
  </div>
  <div class="card">
    <h3>Paired transfers</h3>
    <div class="muted" style="font-size:.83em;margin:-.3rem 0 .6rem">
      Both sides found — rendered as one direct transfer in the ledger. Showing the 12 most recent.</div>
    <div id="transferPaired"></div>
  </div>
</section>

<!-- SPENDING (charts) -->
<section id="tab-spending" class="view">
  <div class="card" style="margin-bottom:1rem">
    <div class="row" style="justify-content:space-between;align-items:center">
      <div>
        <h3 style="margin:0">Spending by category</h3>
        <div class="sub" id="spendPeriod" style="margin:.15rem 0 0"></div>
      </div>
      <div class="row" style="gap:1rem">
        <div class="envtoggle" id="spendRange">
          <button data-m="6" class="on">6M</button>
          <button data-m="12">1Y</button>
          <button data-m="0">All</button>
        </div>
        <label class="muted" style="font-size:.83rem">
          <input type="checkbox" id="spendInv" onchange="loadSpending()">
          include investments
        </label>
      </div>
    </div>
  </div>
  <div class="card" style="margin-bottom:1rem">
    <div class="muted" style="font-size:.8em;margin-bottom:.3rem">
      Click a cell for the complete transaction history</div>
    <div id="spendTreemap" style="width:100%;height:380px"></div>
    <div id="spendLegend" style="margin-top:.7rem;display:flex;flex-wrap:wrap;gap:.35rem .9rem"></div>
  </div>
  <div class="card">
    <h3>Monthly trend</h3>
    <div class="sub">total + top 3 categories; the rest roll into “Other” <span id="trendPartial"></span></div>
    <div class="sub" id="trendYoyNote" style="margin:.15rem 0 0"></div>
    <div id="spendLines" style="width:100%;height:380px"></div>
  </div>
</section>

<!-- category transaction dialog -->
<div id="spendDialog" hidden
     style="position:fixed;inset:0;background:rgba(0,0,0,.45);z-index:50;
            display:flex;align-items:center;justify-content:center">
  <div style="background:var(--card,#fff);border:1px solid var(--line,#ddd);
              border-radius:10px;max-width:760px;width:92%;max-height:82vh;
              display:flex;flex-direction:column">
    <div class="row" style="justify-content:space-between;padding:1rem 1rem .4rem">
      <h3 id="spendDialogTitle" style="margin:0"></h3>
      <button class="ghost" onclick="closeSpendDialog()">close ✕</button>
    </div>
    <div id="spendDialogBody" style="overflow:auto;padding:0 1rem 1rem">
    </div>
  </div>
</div>

<!-- COMPLETENESS (data-coverage heatmap + goals) -->
<section id="tab-completeness" class="view">
  <div class="card">
    <div class="hero" style="align-items:flex-start">
      <div style="min-width:15rem">
        <div class="hero-label">100% verified</div>
        <div class="hero-num" id="cmpThrough" style="font-size:2rem">—</div>
        <div class="sub" id="cmpThroughSub" style="margin:0"></div>
      </div>
      <div style="flex:1;min-width:17rem">
        <div class="row" style="justify-content:space-between;font-size:.85rem">
          <span class="muted">verified share of all in-scope account-months</span>
          <b id="cmpPct" style="font-variant-numeric:tabular-nums">—</b>
        </div>
        <div class="cmpbar"><div id="cmpBarFill" style="width:0"></div></div>
        <div class="row" id="cmpCounts" style="gap:1rem;margin-top:.55rem;font-size:.8rem"></div>
      </div>
    </div>
  </div>
  <div class="card">
    <div class="row" style="justify-content:space-between;align-items:flex-start">
      <div>
        <h3 style="margin:0">Coverage heatmap</h3>
        <div class="sub" id="cmpHeatSub"></div>
      </div>
      <div class="row" id="cmpLegend" style="gap:.8rem;font-size:.74rem;flex-wrap:wrap;justify-content:flex-end"></div>
    </div>
    <div id="cmpHeat" class="cmpscroll"></div>
  </div>
  <div class="card">
    <h3>Goals</h3>
    <div class="sub">what would move the heatmap: download the bank statements
      behind live-only months; chase a source for months neither feed reaches.
      The newest data month is never a goal — its statement cannot exist yet.</div>
    <div id="cmpGoals"></div>
  </div>
</section>

<!-- ACCOUNTS (management) -->
<section id="tab-accounts" class="view">
  <div class="card">
    <h3>Your banks</h3>
    <div id="itemsList"></div>
    <p class="muted" style="margin-top:.6rem">Disconnecting a bank clears its stored
      token, cursor, and account cache (the raw log and generated files are kept).
      The Plaid item itself is removed in the Plaid dashboard if ever needed.</p>
  </div>
  <div class="card" id="addBankCard">
    <h3>Add a bank</h3>
    <div class="row">
      <input type="text" id="products" value="transactions" style="width:13rem"
             title="comma-separated: transactions,investments,liabilities">
      <button class="act" id="startBtn" onclick="startLink()">Start Plaid Link</button>
      <span class="status" id="startStatus"></span>
    </div>
    <p class="muted">Products: <code>transactions</code> (add <code>investments</code>,
       <code>liabilities</code> for card and loan accounts). The link is single-use and
       expires in 30 minutes. Plaid hosts the login page. You can log into
       <b>several institutions in one session</b>; each becomes its own connection.</p>
    <div id="linkCard" hidden>
      <div class="row" style="margin-top:.5rem">
        <a class="linkbtn" id="linkUrl" target="_blank" rel="noopener">Open Plaid Link</a>
        <span class="status wait" id="waitStatus">Waiting… (auto-detects)</span>
        <span class="muted" id="linkExpires"></span>
      </div>
      <details style="margin-top:.8rem">
        <summary class="muted">Fallback: paste the public token</summary>
        <div class="row" style="margin-top:.5rem">
          <textarea id="pt" rows="2" placeholder="public_token…"
                    style="width:22rem;font:inherit;padding:.5rem;border:1px solid var(--line);border-radius:6px"></textarea>
          <button class="ghost" onclick="exchangeManual()">Exchange</button>
          <span class="status" id="manualStatus"></span>
        </div>
      </details>
    </div>
  </div>
  <div class="card">
    <div class="row" style="justify-content:space-between">
      <h3 style="margin:0">Accounts &amp; beancount mapping</h3>
      <div class="row">
        <button class="ghost" onclick="initMap()">Draft paths for unmapped</button>
        <button class="ghost" onclick="loadAccounts()">Reload</button>
      </div>
    </div>
    <p class="status" id="accountsStatus" style="margin:.6rem 0"></p>
    <table id="accountsTable" hidden>
      <thead><tr><th>Account</th><th>Bank</th><th>Mask</th><th>Type</th>
      <th>Balance</th><th>Beancount path</th><th></th></tr></thead>
      <tbody></tbody>
    </table>
    <p class="muted" id="accountsHint" hidden>✓ All accounts mapped —
      <a href="#" onclick="showTab('sync');return false">run the pipeline →</a></p>
  </div>
</section>

<!-- IMPORT -->
<section id="tab-import" class="view">
  <div class="card">
    <h3>Import a file</h3>
    <p class="sub">For sources without automatic sync — and for deep history:
        download the file from the institution's own online banking
        (CSV export, or a statement PDF), follow the steps, drop it here.
        The first import for an account confirms the mapping (CSV columns
        or the PDF table layout) once; after that it is drop-and-go.</p>
    <div id="srcChips" class="chips"></div>
    <p class="muted" id="srcSetupHint" hidden>No sources configured yet. Create
       <code>config/sources.json</code> next to the app (see
       <code>config.example.json</code> in the repo) listing each source: id,
       name, access mode (<code>csv</code> / <code>fetch</code> /
       <code>plaid</code> / <code>truthifi</code>) and its accounts.</p>
    <div id="importWizard" hidden>
      <div class="row" style="justify-content:space-between;align-items:center">
        <h3 id="wizTitle" style="margin:0"></h3>
        <span class="badge" id="wizStats"></span>
      </div>
      <ol id="wizGuide" class="steps"></ol>
      <div class="row" style="flex-wrap:wrap" id="wizCsvRow">
        <label class="muted">Account
          <select id="wizAccount" class="sel"></select>
        </label>
        <label class="muted" id="wizBalanceLabel">Balance at the export date (optional — anchors the opening)
          <input type="text" id="wizBalance" class="inp" placeholder="e.g. 1234.56">
        </label>
      </div>
      <div id="dropzone" class="dz">
        <input type="file" id="wizFile" accept=".csv,text/csv,.pdf,application/pdf" hidden>
        <div class="dz-text" id="dzText">Drop a CSV or statement PDF here, or
          <a href="#" onclick="pickFile();return false">choose a file</a></div>
        <span class="status" id="wizStatus"></span>
      </div>
      <div id="mapSetup" class="kv" style="margin-top:.8rem" hidden></div>
      <div class="row" style="margin-top:.7rem">
        <button class="act" id="wizGo" onclick="doImport()" disabled>Import</button>
      </div>
    </div>
  </div>
  <div class="card">
    <h3>Agent fetch (fetch-only)</h3>
    <p class="muted">For retailers with no file export, an agent logs into the
       web property in a real browser session and downloads the raw pages —
       <b>fetch only</b>: it parses nothing, judges nothing, and writes no
       data store. The bytes land in the same raw log: stored verbatim with
       their hash, extracted by the standard code, recomputed.</p>
    <div class="row" style="flex-wrap:wrap">
      <label class="muted">Source <select id="fetchSource" class="sel"></select></label>
      <label class="muted">Artifact kind
        <select id="fetchKind" class="sel">
          <option value="amazon-order-list">amazon-order-list</option>
          <option value="amazon-order-detail">amazon-order-detail</option>
          <option value="kroger-receipts">kroger-receipts</option>
          <option value="raw">raw (store only)</option>
        </select>
      </label>
    </div>
    <div class="dz" id="fetchZone" style="margin-top:.7rem">
      <input type="file" id="fetchFiles" multiple hidden>
      <div class="dz-text">Drop the fetched file(s), or
        <a href="#" onclick="$('fetchFiles').click();return false">choose files</a></div>
      <span class="status" id="fetchStatus"></span>
    </div>
  </div>
  <div class="card">
    <h3>Latest details</h3>
    <p class="sub">Item-level enrichments from the fetch artifacts (orders /
       receipts). These are NOT booked to the ledger — they break down
       payments the bank feed already carries.</p>
    <div id="detailsList" class="kv"></div>
  </div>
</section>

<!-- RULES -->
<section id="tab-rules" class="view">
  <div class="grid2" style="align-items:start">
    <div>
      <div class="card">
        <h3>Your rules</h3>
        <p class="muted" style="margin-top:-.3rem">These win over the bundled
           defaults (first match wins). Add one when the review queue shows a
           payee you see often — or just use the queue's one-click button.</p>
        <table id="rulesTable">
          <thead><tr><th>Name</th><th>Match (regex)</th><th>Account</th><th>Bounds</th><th></th></tr></thead>
          <tbody></tbody>
        </table>
        <p class="muted" id="rulesEmpty">No rules of your own yet — the bundled
           defaults handle the common cases.</p>
      </div>
      <div class="card">
        <h3>Add a rule</h3>
        <div class="row">
          <input type="text" id="ruleName" placeholder="name (optional)" style="width:9rem">
          <input type="text" id="ruleMatch" placeholder="regex, e.g. (interest paid)"
                 style="width:13rem">
          <input type="text" id="ruleAccount" placeholder="e.g. Income:Interest"
                 style="width:11rem">
          <button class="act" onclick="addRule()">Add</button>
          <span class="status" id="ruleStatus"></span>
        </div>
        <div class="row" style="margin-top:.5rem">
          <label class="muted">amount ≤</label>
          <input type="text" id="ruleLte" placeholder="12.00 (optional)" style="width:7rem">
          <label class="muted">&gt;</label>
          <input type="text" id="ruleGt" placeholder="50.00 (optional)" style="width:7rem">
          <span class="muted">— e.g. gas station ≤ $12 → convenience store</span>
        </div>
        <p class="muted" style="margin-top:.6rem">First match wins, case-insensitive,
           tested against the full description. The preview on the right updates
           as you type (your draft rule is applied with top priority, as it would
           be after adding).</p>
      </div>
      <details class="card">
        <summary style="cursor:pointer"><b>Bundled defaults</b>
          <span class="muted">(applied after your rules — read-only)</span></summary>
        <table id="defaultsTable" style="margin-top:.6rem">
          <thead><tr><th>Name</th><th>Match</th><th>Account</th><th>Bounds</th></tr></thead>
          <tbody></tbody>
        </table>
      </details>
    </div>
    <div>
      <div class="preview">
        <div class="preview-head">
          <span><b>Live preview</b> — real recent rows</span>
          <span class="muted" id="previewCount"></span>
        </div>
        <div class="preview-list" id="previewList"></div>
      </div>
      <p class="muted" style="margin-top:.6rem">Matches your current rules — plus
         the rule you're drafting — against recent rows from the raw log. The
         server's matcher is authoritative at recompute time.</p>
      <div class="row" style="margin-top:.5rem">
        <input type="text" id="testSample" placeholder="test: paste a description…"
               style="width:16rem">
        <input type="text" id="testAmount" placeholder="$ (optional)" style="width:6rem">
        <button class="ghost" onclick="testRule()">Server test</button>
        <span class="status" id="testStatus"></span>
      </div>
    </div>
  </div>
</section>

<!-- REVIEW (the edge-case queue) -->
<section id="tab-review" class="view">
  <div class="card">
    <h3>Uncategorized rows</h3>
    <p class="muted" style="margin-top:-.3rem">Nothing matched — these book to
       <code>Uncategorized</code> until you decide. Pick a category and the rule
       is created and the whole dataset recomputed. <span id="reviewCount"></span></p>
    <div id="reviewList"></div>
  </div>
  <div class="card">
    <h3>Unpaired transfer legs</h3>
    <p class="muted" style="margin-top:-.3rem">Transfer rows with no matching
       partner in your data. Ones with a known destination (card payments,
       loan payments) post there directly; the rest sit in
       <code>Assets:InTransit</code> until the partner row appears.</p>
    <div id="unpairedList"></div>
  </div>
</section>

<!-- SYNC / PIPELINE -->
<section id="tab-sync" class="view">
  <div class="card">
    <div class="row" style="justify-content:space-between;align-items:center">
      <h3 style="margin:0">Pipeline</h3>
      <div class="envtoggle" id="envtoggle">
        <button data-env="sandbox">sandbox</button>
        <button data-env="production" class="on">production</button>
      </div>
    </div>
    <div class="row">
      <button class="act" id="syncBtn" onclick="runSync('cursor')">Fetch new rows</button>
      <button class="ghost" onclick="doRecompute()">Recompute (no API)</button>
      <button class="ghost" onclick="backfill()">Import full history</button>
      <span class="status" id="syncStatus"></span>
    </div>
    <p class="muted">Fetch appends Plaid's response to the <b>raw log</b>
       (append-only, never modified) and then recomputes. Recompute rebuilds
       everything — categories, transfer pairs, ledger — from raw log + your
       rules and account map, with no API calls: that's how a rule change
       applies to the entire history.</p>
    <div id="rawStats" class="kv" style="margin-top:.6rem"></div>
    <div id="syncResult" class="kv" style="margin-top:.8rem"></div>
  </div>
  <div class="card">
    <h3>Connections &amp; data</h3>
    <div class="row" style="justify-content:space-between">
      <div id="dashItems" class="kv"></div>
    </div>
    <div id="dashDataLine" class="muted" style="margin-top:.8rem"></div>
    <div style="margin-top:1rem">
      <h3 style="margin-bottom:.4rem">Reconciliation</h3>
      <div id="dashRecon" class="kv"></div>
    </div>
  </div>
  <div class="card">
    <h3>Re-fetch a date range</h3>
    <div class="row">
      <input type="date" id="rangeStart">
      <button class="act" onclick="runSync('range')">Re-fetch range</button>
      <span class="status" id="rangeStatus"></span>
    </div>
    <p class="muted">Re-downloads a range into the raw log and recomputes — use
       this after adding rules to pick up rows that changed at the bank.</p>
  </div>
  <div class="card">
    <h3>On a schedule</h3>
    <p class="muted">Add this to crontab (daily at 06:30) once the flow looks right:</p>
    <pre class="cron" id="cronLine">—</pre>
  </div>
</section>

<!-- LEDGER -->
<section id="tab-ledger" class="view">
  <div class="card">
    <h3>Generated files</h3>
    <ul class="filelist" id="fileList"></ul>
    <p class="muted" id="ledgerFile"></p>
    <pre class="ledger" id="ledgerPre">—</pre>
    <p class="muted">The current ledger is recomputed from the raw log; the
       timestamped files are past snapshots. Validate with
       <code>bean-check &lt;file&gt;</code> (beancount 3.x).</p>
  </div>
</section>

<footer id="footer" style="display:flex;justify-content:space-between;align-items:center;gap:1rem;flex-wrap:wrap">
  <span id="footerText">—</span>
</footer>

<script>
let ENV = 'production';
let pollTimer = null;
let STATE = null;
let USER_RULES = [];
let RECENT = [];
let DASH = null;        // the last /dashboard payload
let DASH_MONTH = null;  // 'YYYY-MM' the month-driven views are showing
const $ = id => document.getElementById(id);
const fmtMoney = v => {
  const n = Number(v);
  return n.toLocaleString(undefined, {minimumFractionDigits: 2, maximumFractionDigits: 2});
};
const esc = s => String(s ?? '').replace(/[&<>"']/g,
  c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
// one coherent, desaturated palette for every chart (calm, professional —
// the top two colors are also the app's accent colors)
const PALETTE = ['#0f766e','#3b6ea5','#c98a2c','#b0564a','#7d6b9e',
                 '#5a8a4a','#5b6b7a','#8a6d4a','#9e5a7d','#4a8a9e',
                 '#7a8450','#6e6259'];
// the roll-up cell is deliberately neutral gray (it is not a category)
const OTHER_COLOR = '#b6bac2';
// the prior-year line is muted on purpose: it is context, not the number
// the eye should land on (that is the solid ink Total line)
const YOY_COLOR = '#9aa1ad';
const fmtDate = d => {
  const m = String(d || '').match(/^(\d{4})-(\d{2})-(\d{2})/);
  if (!m) return String(d || '');
  return `${MONTHS[+m[2] - 1] || m[2]} ${+m[3]}, ${m[1]}`;
};
// display-only fund-name cleanup: "Vanguard Index Funds - Vanguard
// Total Market Index Fund" -> "Vanguard Total Market Index Fund"
// (the family prefix repeats the house name; data stays untouched)
const cleanFund = n => {
  let s = String(n || '');
  const m = s.match(/^([A-Za-z ]+) - \1 /);
  if (m) s = s.slice(m[1].length + 3);
  return s;
};
// display-only payee cleanup (raw data is never touched): strip merchant
// card suffixes, order hashes, URLs, and asterisk masks
const ACRONYMS = new Set(['IRA','HSA','FAFSA','RTP','LLC','401K','ATM','CR','DR','PMT','ACH',
  'MA','TX','CA','NY','CO','VA','WA','OR','NC','SC',
  'FL','GA','AZ','NM','NV','UT','WI','IL','IN','OH','MI','PA','MD','MO','LA','TN','KS','NE',
  'IA','MN','MT','ID','WY','ND','SD','NH','VT','ME','RI','DE','CT','HI','AK','DC']);
const titleCase = w => {
  const u = w.toUpperCase();
  // short ALL-CAPS tokens are abbreviations, not words to de-shout
  if (ACRONYMS.has(u) || (u.length <= 3 && u === u.toUpperCase() && /\w/.test(u))) return u;
  return w.split('-').map(x => x.charAt(0).toUpperCase() + x.slice(1).toLowerCase()).join('-');
};
const cleanName = n => {
  let t = String(n || '')
    .replace(/https?:\/\/\S+/gi, '')
    .replace(/\*\*[A-Z0-9]{4,}/g, '')
    .replace(/\*+\d{4,}/g, '')
    .replace(/#\d{4,}/g, ' ')
    .replace(/\s*\*+\s*/g, ' ')
    .replace(/\s{2,}/g, ' ')
    .replace(/\s+[0-9A-Z]{8,}$/i, '')
    .trim();
  // ALL-CAPS bank strings -> Title Case (a database dump is not a product)
  if (/[A-Z]{3,}/.test(t) && t === t.toUpperCase()) {
    t = t.split(' ').map(titleCase).join(' ');
  }
  return t;
};
// friendly account display: Assets:Bank:USAA:Holly-Personal -> "USAA · Holly Personal"
const dispPath = p => {
  if (!p) return '';
  const seg = String(p).split(':');
  if (seg[1] === 'InTransit') return 'In transit';
  if (seg[1] === 'Clearing') return 'Clearing';
  const nice = s => s.split('-').filter(Boolean)
      .map(w => w[0].toUpperCase() + w.slice(1)).join(' ');
  const inst = nice(seg[2] || '');
  const tail = nice(seg.slice(3).join('-'));
  return tail ? `${inst} · ${tail}` : inst;
};
const MONTHS = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'];
const fmtYM = ym => { const [y, m] = String(ym).split('-');
  return `${MONTHS[+m - 1] || m} ${y}`; };
const pl = (n, word, plural) => `${n} ${n === 1 ? word : (plural || word + 's')}`;

function showTab(name){
  document.querySelectorAll('#tabs button').forEach(b =>
    b.classList.toggle('on', b.dataset.tab === name));
  document.querySelectorAll('section.view').forEach(s =>
    s.classList.toggle('on', s.id === 'tab-' + name));
  if (name === 'dashboard') loadDashboard();
  if (name === 'spending') loadSpending();
  if (name === 'completeness') loadCompleteness();
  if (name === 'accounts') { loadItems(); loadAccounts(); }
  if (name === 'import') { loadSources(); loadDetails(); }
  if (name === 'rules') { loadRules(); loadPreview(); }
  if (name === 'review') loadReview();
  if (name === 'transfers') loadTransfers();
  if (name === 'sync') loadCron();
  if (name === 'ledger') loadFiles();
}
document.querySelectorAll('#tabs button').forEach(b =>
  b.addEventListener('click', () => showTab(b.dataset.tab)));
// month navigation for the spending views (the buttons live in the
// dashboard markup; the range they walk is the payload's own months)
$('dashMonthPrev').onclick = () => dashStep(-1);
$('dashMonthNext').onclick = () => dashStep(1);

function setEnv(env){
  ENV = env;
  document.querySelectorAll('#envtoggle button').forEach(b =>
    b.classList.toggle('on', b.dataset.env === env));
  poll();
  const on = document.querySelector('section.view.on')?.id;
  if (on === 'tab-dashboard') loadDashboard();
  if (on === 'tab-completeness') loadCompleteness();
}
document.querySelectorAll('#envtoggle button').forEach(b =>
  b.addEventListener('click', () => setEnv(b.dataset.env)));
document.querySelectorAll('#spendRange button').forEach(b =>
  b.addEventListener('click', () => {
    document.querySelectorAll('#spendRange button').forEach(x =>
      x.classList.toggle('on', x === b));
    loadSpending();
  }));

async function api(path, body){
  const r = await fetch(path, {
    method: body ? 'POST' : 'GET',
    headers: {'Content-Type':'application/json'},
    body: body ? JSON.stringify(body) : undefined,
  });
  if (r.status === 401) {  // login enabled and the session ended: back to the login page
    location.href = '/login?next=' + encodeURIComponent(location.pathname + location.search);
    throw new Error('login required');
  }
  const j = await r.json();
  if (!r.ok) throw new Error(j.error || r.status);
  return j;
}

/* --- state + link-session polling ------------------------------------------- */

async function poll(){
  let st;
  try { st = await api(`/status?env=${ENV}`); } catch(e){ return; }
  STATE = st;
  const s = st.link;
  $('startBtn').disabled = (s.state === 'waiting');
  if (s.state === 'waiting' && s.link_url){
    $('linkCard').hidden = false;
    $('linkUrl').href = s.link_url;
    $('waitStatus').textContent = 'Waiting for you to finish… (auto-detects)';
    $('waitStatus').className = 'status wait';
    $('linkExpires').textContent = s.expiration
      ? 'expires ' + new Date(s.expiration).toLocaleTimeString() : '';
    if (!pollTimer) pollTimer = setInterval(poll, 3000);
  } else {
    if (pollTimer){ clearInterval(pollTimer); pollTimer = null; }
    $('linkCard').hidden = (s.state !== 'expired' && s.state !== 'error');
    if (s.state === 'expired' || s.state === 'error'){
      $('waitStatus').textContent = (s.state === 'expired'
        ? 'Session expired — start a new one.' : 'Error: ' + (s.error || 'unknown'));
      $('waitStatus').className = 'status err';
    }
  }
  renderItems(st.items || []);
  const n = (st.items || []).length;
  $('footerText').textContent =
    `${n} connection${n === 1 ? '' : 's'}` +
    (n ? ' · ' + (st.items || []).map(i => {
      const name = i.institution || i.item_id;
      return name === 'Truthifi' ? 'Truthifi (Fidelity source)' : name;
    }).join(', ') : '');
}

function renderItems(items){
  const box = $('itemsList');
  if (!box) return;
  box.innerHTML = '';
  if (!items.length){
    box.innerHTML = '<span class="muted">No banks connected yet.</span>';
    return;
  }
  for (const it of items){
    const div = document.createElement('div');
    div.className = 'kv';
    div.style.marginBottom = '.5rem';
    div.innerHTML =
      `<span class="ok">✓</span> <b>${esc(it.institution || it.item_id)}</b>` +
      ` <span class="muted">· item ${esc(it.item_id)} · linked ${esc(it.linked || '?')} · ` +
      `${it.accounts} account(s) · cursor ${it.has_cursor ? 'set' : '—'}</span>` +
      ` <button class="mini" style="margin-left:.5rem" ` +
      `onclick="startUpdateLink('${esc(it.item_id)}')">add investments</button>` +
      ` <button class="mini" style="margin-left:.5rem" ` +
      `onclick="disconnect('${esc(it.item_id)}')">disconnect</button>`;
    box.appendChild(div);
  }
}

async function startLink(){
  const s = $('startStatus');
  s.textContent = 'creating session…'; s.className = 'status wait';
  try {
    await api('/link/start',
      {env: ENV, products: $('products').value.trim() || 'transactions'});
    s.textContent = 'ready — open the link below'; s.className = 'status ok';
    poll();
  } catch(e){ s.textContent = e.message; s.className = 'status err'; }
}

async function startUpdateLink(item_id){
  const s = $('startStatus');
  s.textContent = 'creating update session…'; s.className = 'status wait';
  try {
    await api('/link/start',
      {env: ENV, item_id: item_id, additional_products: 'investments'});
    s.textContent = 'ready — open the link below (add investments to this bank)';
    s.className = 'status ok';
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
               'account cache)? The raw log and generated files are kept.')) return;
  try {
    await api('/disconnect', {env: ENV, item_id});
    poll();
  } catch(e){ alert(e.message); }
}

/* --- dashboard ---------------------------------------------------------------- */

// Month navigation. The selector drives three views — the KPI row, the
// "Spending by category" donut and the "Cash flow by month" card — all
// from the single /dashboard payload, so stepping back a month costs no
// round trip. Everything else on the page stays anchored to the newest
// data: net worth is a point in time, not a month, and the attention
// strip is about now.
const dashMonths = () => {
  const d = DASH || {};
  const ms = (d.months || []).filter(m => /^\d{4}-\d{2}$/.test(String(m)));
  return ms.length ? ms : Object.keys(d.cashflow || {}).sort();
};
// a month the data has no rows for is a real zero, not a blank
const dashEntry = ym => {
  const e = ((DASH || {}).cashflow || {})[ym];
  return e || {income: '0', expense_total: '0', net: '0', expenses: {}};
};
const dashIsPartial = ym => {
  const p = (DASH || {}).partial;
  return !!(p && p.month === ym);
};

function dashClampMonth(){
  const ms = dashMonths();
  if (!ms.length){ DASH_MONTH = null; return; }
  // default to the newest month; keep a selection the new payload still covers
  if (!DASH_MONTH || ms.indexOf(DASH_MONTH) < 0) DASH_MONTH = ms[ms.length - 1];
}

function dashStep(delta){
  const ms = dashMonths();
  if (!DASH || !ms.length) return;
  const i = ms.indexOf(DASH_MONTH);
  const from = i < 0 ? ms.length - 1 : i;
  const j = Math.max(0, Math.min(ms.length - 1, from + delta));
  if (j === from) return;   // the bounds are the data's bounds
  DASH_MONTH = ms[j];
  renderDashMonth();
}

function renderDashMonth(){
  renderDashNav();
  renderDashKpis();
  renderDashDonut();
  renderDashCashflow();
  renderDashStatus(DASH, []);
}

// Credit card status, computed server-side in views.credit_card_status.
// The feed has no reliable due date, so this says what the data CAN say
// for each credit-type account: the amount owed and the day it was
// snapshotted, the change against the previous snapshot day (both dates
// shown), the direction as a word, and how long ago a payment posted.
// Every gap is stated rather than skipped — a first snapshot has no
// trend, and a card with no payment in the log says so.
function renderDashCredit(d){
  const cc = d.credit_cards || [];
  const card = $('dashCredit');
  card.hidden = !cc.length;
  if (!cc.length) return;
  const money = v => '$' + fmtMoney(Math.abs(Number(v)));
  // a credit balance is the amount OWED, so a negative one is an
  // overpayment — the bank owing the household. Keep the sign (the hero
  // composition does too) rather than folding it into a debt.
  const owed = v => (Number(v) < 0 ? '−' : '') + money(v);
  const CHIP = {paying_down: '<span class="badge cc-down">paying down</span>',
                growing: '<span class="badge cc-up">growing</span>',
                unchanged: '<span class="badge cc-flat">unchanged</span>'};
  $('dashCreditRows').innerHTML = cc.map((a, i) => {
    const label = [a.institution, a.name].filter(Boolean).join(' · ')
      || dispPath(a.path) || 'Credit card';
    const right = a.balance == null
      ? '<span class="muted">no balance snapshot yet</span>'
      : `<b>${owed(a.balance)}</b> ` +
        `<span class="muted">as of ${fmtDate(a.as_of)}</span>`;
    let trend = '';
    if (a.balance != null) {
      trend = a.prev
        ? `<span class="${a.reading === 'paying_down' ? 'ok'
              : a.reading === 'growing' ? 'err' : 'muted'}">` +
          (a.reading === 'unchanged' ? 'no change'
           : `${a.reading === 'paying_down' ? 'down' : 'up'} ` +
             money(a.delta)) +
          `</span> <span class="muted">from ${money(a.prev.balance)} on ` +
          `${fmtDate(a.prev.as_of)}</span> ${CHIP[a.reading] || ''}`
        : '<span class="muted">no prior snapshot to compare yet</span>';
    }
    const lp = a.last_payment;
    const pay = !lp
      ? '<span class="muted">no payment in the data</span>'
      : lp.days_since == null
        ? `Last payment ${fmtDate(lp.date)}`
        : lp.days_since < 0
          ? `Payment posted ${pl(-lp.days_since, 'day')} after the last snapshot`
          : lp.days_since === 0
            ? `Last payment posted on the snapshot day ` +
              `<span class="muted">(${fmtDate(lp.date)})</span>`
            : `${pl(lp.days_since, 'day')} since last payment ` +
              `<span class="muted">(${fmtDate(lp.date)})</span>`;
    return `<div style="padding:.5rem 0;${i < cc.length - 1
        ? 'border-bottom:1px solid var(--line)' : ''}">
      <div class="row" style="justify-content:space-between;align-items:baseline">
        <span style="font-weight:600">${esc(label)}</span>
        <span style="font-variant-numeric:tabular-nums;white-space:nowrap">
          ${right}</span>
      </div>
      ${trend ? `<div style="font-size:.83rem;margin-top:.15rem">${trend}</div>` : ''}
      <div style="font-size:.83rem;margin-top:.15rem">${pay}</div>
    </div>`;
  }).join('');
}

function renderDashNav(){
  const ms = dashMonths();
  const nav = $('dashMonthNav');
  if (!ms.length){ nav.hidden = true; return; }
  nav.hidden = false;
  const i = ms.indexOf(DASH_MONTH);
  $('dashMonthLabel').textContent = fmtYM(DASH_MONTH);
  // next is dead at the newest month — the selector cannot walk past the
  // latest month the data covers; prev is dead at the oldest
  $('dashMonthPrev').disabled = i <= 0;
  $('dashMonthNext').disabled = i >= ms.length - 1;
  $('dashMonthNote').textContent = dashIsPartial(DASH_MONTH) ? '† partial month' : '';
}

// The pace clause appended to the Spent caption, from /dashboard's `pace`.
// A budget-lite comparison — the household's own history is the baseline,
// nobody was ever asked for a budget. The word 'projected' and the '~' are
// the honesty: a partial month scaled to a full one is an estimate, not a
// promise. Returns '' for a payload with no pace, or a pace that is not
// about the month on screen, so the caption falls back to the old text.
function dashPaceNote(pace, sel){
  if (!pace || pace.month !== sel) return '';
  let s = ` · projected ~$${fmtMoney(Number(pace.projected))}`;
  const a = pace.avg3, y = pace.yoy;
  if (a && (a.months_used || []).length){
    const n = a.months_used.length;
    const word = a.direction === 'above' ? 'above'
               : a.direction === 'below' ? 'below' : 'in line with';
    // no percentage for 'in line' (the band is the point, not the number)
    // and none when the baseline was zero and there is no ratio to take
    const pct = (a.direction === 'in_line' || a.delta_pct == null)
      ? '' : `${Math.abs(Number(a.delta_pct))}% `;
    s += ` — ${pct}${word} your ${n}-month average`;
  } else if (y){
    s += ` — vs $${fmtMoney(Number(y.total))} in ${fmtYM(y.month)} (same month last year)`;
  } else {
    s += ' — no prior history to compare';
  }
  return s;
}

function renderDashKpis(){
  const d = DASH || {};
  const ms = dashMonths();
  if (!ms.length) return;
  const sel = DASH_MONTH;
  const cur = dashEntry(sel);
  const cs = Number(cur.expense_total), ci = Number(cur.income);
  const cn = Number(cur.net);
  $('kpiSpend').textContent = '$' + fmtMoney(cs);
  $('kpiIncome').textContent = '$' + fmtMoney(ci);
  // "Net" duplicates "Spent" whenever income is ~0 — the third slot
  // does real work as the period-over-period comparison
  const kn = $('kpiNet');
  kn.textContent = (cn >= 0 ? '+$' : '−$') + fmtMoney(Math.abs(cn));
  kn.className = 'v ' + (cn >= 0 ? 'pos' : 'neg');
  // the captions name the period on screen, so a past month never reads
  // as "this month"
  const when = sel === ms[ms.length - 1] ? 'this month' : fmtYM(sel);
  $('kpiSpendK').textContent = `Spent ${when}`;
  $('kpiIncomeK').textContent = `Income ${when}`;
  $('kpiNetK').textContent = `Cash flow ${when}`;
  const part = d.partial;
  if (part && part.month === sel) {
    // compare against the SAME period of the previous month (day-for-day)
    // when the current month is partial — 9 days vs a full month misleads
    const cfYms = Object.keys(d.cashflow || {}).sort();
    const prevYm = cfYms[cfYms.length - 2];
    const dd = `day ${part.day} of ${part.days}`;
    $('kpiSpendD').textContent =
      `vs $${fmtMoney(Number(part.prev_spent))} same days in ${fmtYM(prevYm || '')} · ${dd}` +
      dashPaceNote(d.pace, sel);
    const inc = Number(part.income);
    const pinc = Number(part.prev_income);
    const pincStr = (pinc < 0 ? '−' : '') + '$' + fmtMoney(Math.abs(pinc));
    const pincNote = pinc < 0
      ? 'no income recorded in the same period last month'
      : `vs ${pincStr} same days in ${fmtYM(prevYm || '')}`;
    $('kpiIncomeD').textContent = inc < 100
      ? `${dd} · no payroll recorded yet (${pincNote})`
      : `${pincNote} · ${dd}`;
    $('kpiNetD').textContent = dd + ' · pace, not final';
  } else {
    // a full month, measured against the full month before it
    const cf = d.cashflow || {};
    const i = ms.indexOf(sel);
    const prevYm = i > 0 ? ms[i - 1] : null;
    const prev = prevYm && cf[prevYm] ? cf[prevYm] : null;
    // a previous month with no rows is a gap in the data, not a zero month:
    // say so rather than printing a comparison that implies otherwise
    const spendNote = prev
      ? `vs $${fmtMoney(Number(prev.expense_total))} in ${fmtYM(prevYm)}`
      : (prevYm ? `no data in ${fmtYM(prevYm)}` : fmtYM(sel));
    const incomeNote = prev
      ? `vs $${fmtMoney(Number(prev.income))} in ${fmtYM(prevYm)}`
      : (prevYm ? `no data in ${fmtYM(prevYm)}` : fmtYM(sel));
    $('kpiSpendD').textContent = spendNote;
    $('kpiIncomeD').textContent = incomeNote;
    $('kpiNetD').textContent = fmtYM(sel);
  }
}

function renderDashDonut(){
  const sel = DASH_MONTH;
  // no month range at all (a store whose rows are all pending): say so in
  // the words the old frame used, rather than formatting a null month
  if (!sel){
    window.__lastSpendCats = [];
    $('dashCatSub').textContent = 'no categorized spending yet';
    if (window.__dashPieChart) { window.__dashPieChart.dispose(); window.__dashPieChart = null; }
    $('dashCategories').innerHTML =
      '<div class="muted" style="padding:4.5rem 0;text-align:center">' +
      'no categorized spending yet</div>';
    return;
  }
  const entry = dashEntry(sel);
  // the same top-8 + 'Other' roll-up and palette as before, now framed on
  // the selected month instead of a rolling 6M/1Y/All window
  const cats = Object.entries(entry.expenses || {})
    .map(([name, v]) => ({ name, total: String(v) }))
    .sort((a, b) => Number(b.total) - Number(a.total));
  // the status strip's 'Other' note describes this donut, so it follows it
  window.__lastSpendCats = cats;
  const catTotal = cats.reduce((s, c) => s + Number(c.total), 0);
  const top = cats.slice(0, 8);
  const restTotal = cats.slice(8).reduce((s, c) => s + Number(c.total), 0);
  const pieData = top.map(c => ({
    name: c.name, value: Number(c.total),
    share: (Number(c.total) / Math.max(1, catTotal) * 100).toFixed(1),
  }));
  if (restTotal > 0) pieData.push({
    name: 'Other', value: restTotal,
    share: (restTotal / Math.max(1, catTotal) * 100).toFixed(1),
  });
  $('dashCatSub').textContent = cats.length
    ? `${fmtYM(sel)} · $${fmtMoney(catTotal)} spent · top 8 shown, rest roll into Other`
    : `no spending recorded in ${fmtYM(sel)}`;
  if (window.__dashPieChart) { window.__dashPieChart.dispose(); window.__dashPieChart = null; }
  // Panel round 11: the donut is the primary chart on this tab, and it was
  // the least legible thing on the page. Half a dozen ~7px leader labels
  // stacked on top of each other on one side of the ring, and every slice
  // said only "x%", so reading the actual money meant walking to the
  // Spending tab. Two changes:
  //
  //   - a slice worth >= 5% of the month keeps a leader label, and that
  //     label now carries the dollar amount next to the share;
  //   - a slice below that is too thin to label honestly, so it loses its
  //     leader line and moves to a legend row under the donut, in the same
  //     idiom as the Spending tab's #spendLegend. The tooltip still has
  //     full detail for every slice.
  //
  // The pie gets more height so the remaining leaders have room to breathe.
  // Colors, the top-8 + Other roll-up, and the subtext line are untouched.
  $('dashCategories').innerHTML = pieData.length
    ? `<div id="dashCatPie" style="width:100%;height:300px"></div>` +
      `<div id="dashCatLegend" style="margin-top:.55rem;display:flex;` +
      `flex-wrap:wrap;gap:.35rem .9rem"></div>`
    : `<div class="muted" style="padding:4.5rem 0;text-align:center">` +
      `no spending recorded in ${fmtYM(sel)}</div>`;
  if (!pieData.length) return;
  // the legend lists exactly the slices that lost their leader label; the
  // swatch color is keyed on rank (the same index the palette is applied in)
  const small = pieData.map((c, i) => ({ ...c, rank: i }))
    .filter(c => Number(c.share) < 5);
  const legend = $('dashCatLegend');
  legend.style.display = small.length ? 'flex' : 'none';
  legend.innerHTML = small.map(c =>
    `<span style="display:inline-flex;align-items:center;gap:.4rem;
      font-size:.78rem;color:#3c4250">
      <span style="width:.65rem;height:.65rem;border-radius:3px;
        background:${c.name === 'Other' ? OTHER_COLOR : PALETTE[c.rank % PALETTE.length]}"></span>
      ${esc(c.name)} <span class="muted">$${fmtMoney(c.value)} · ${c.share}%</span>
    </span>`).join('');
  window.__dashPieChart = echarts.init($('dashCatPie'));
  window.__dashPieChart.setOption({
    color: PALETTE,
    tooltip: {
      trigger: 'item',
      formatter: p => `${esc(p.name)}<br>$${fmtMoney(p.value)} (${p.data.share}%)`,
    },
    series: [{
      type: 'pie',
      radius: ['42%', '72%'],
      center: ['50%', '50%'],
      itemStyle: { borderRadius: 4, borderColor: '#fff', borderWidth: 2 },
      // safety net: if two kept labels still collide at some month's
      // distribution, hide the later one rather than overprint it
      labelLayout: { hideOverlap: true },
      data: pieData.map((c, i) => {
        const share = Number(c.share);
        const item = {
          ...c,
          label: share >= 5
            ? {
                show: true, fontSize: 12, color: '#3c4250',
                // Name over amount+share, not on one line: the card gives a
                // label about 140px beside the ring, and a single-line
                // "Name  $x,xxx.xx · y.y%" needs about 200px, so ECharts
                // truncated it back to "Name ..." — the money hidden all
                // over again. Two lines fit, and the second line is the same
                // shape the Spending treemap labels use. `width` is what
                // lifts ECharts' truncation cap; alignTo/edgeDistance pin
                // the text to the card edges so it cannot grow back over
                // the ring.
                width: 130, alignTo: 'edge', edgeDistance: 8, overflow: 'truncate',
                formatter: p => `${p.name}\n$${fmtMoney(p.value)} · ${p.data.share}%`,
              }
            : { show: false },
        };
        return c.name === 'Other'
          ? { ...item, itemStyle: { color: OTHER_COLOR } } : item;
      }),
    }],
  });
}

function renderDashCashflow(){
  const box = $('dashCashflow');
  // same dispose/re-init idiom as the donut: one live chart per container,
  // disposed before the container is reused for the empty-state text
  if (window.__dashCashflowChart) {
    window.__dashCashflowChart.dispose(); window.__dashCashflowChart = null;
  }
  if (!dashMonths().length){
    // the box is a fixed 230px now, so the empty state centers inside it
    // rather than sitting at the top of a tall card
    box.innerHTML = '<div class="muted" style="height:100%;display:flex;' +
      'align-items:center;justify-content:center">no categorized activity yet</div>';
    return;
  }
  // Panel round: this card was a single line of signed text and the most
  // scannable real estate on the dashboard was spent on prose. It is now a
  // grouped bar chart — income up, spending down, a thin net line over the
  // pair — showing the 6 calendar months ending at the selected month, so
  // the month navigation slides it the way it already slides the KPI row
  // and the donut.
  //
  // The window is computed from DASH_MONTH, not from the newest data month:
  // stepping back must move the six bars, not leave them frozen on "now".
  // dashMonths() is the gap-filled range, so a month with no rows still
  // gets a bar — an honest zero (muted label, no ink) rather than a hole in
  // the axis the reader has to notice is missing.
  const ms = dashMonths();
  const at = ms.indexOf(DASH_MONTH);
  const end = at < 0 ? ms.length : at + 1;
  const win = ms.slice(Math.max(0, end - 6), end);
  const rows = win.map(ym => {
    const e = dashEntry(ym);
    return { ym, e, inc: Number(e.income), exp: Number(e.expense_total),
             net: Number(e.net) };
  });
  const empty = r => r.inc === 0 && r.exp === 0;
  // axis ticks are round money, so thousands read as "$2k"; below a
  // thousand the k rounding would flatten everything to "$0k"
  const kfmt = v => {
    const s = v < 0 ? '−' : '', a = Math.abs(v);
    return a >= 1000 ? `${s}$${Math.round(a / 100) / 10}k` : `${s}$${Math.round(a)}`;
  };
  box.innerHTML = '';
  const chart = echarts.init(box);
  window.__dashCashflowChart = chart;
  chart.setOption({
    grid: { left: 48, right: 8, top: 10, bottom: 34 },
    legend: {
      bottom: 0, left: 'center', itemWidth: 10, itemHeight: 8, itemGap: 14,
      textStyle: { fontSize: 9, color: '#69707d' },
      data: ['Income', 'Spending', 'Net'],
    },
    // The tooltip carries the detail the removed text rows used to: exact
    // Decimal amounts formatted from the payload strings (never from the
    // float the bars are drawn with) plus the month's top-2 categories.
    tooltip: {
      trigger: 'axis',
      axisPointer: { type: 'shadow' },
      formatter: ps => {
        const r = rows[ps && ps[0] ? ps[0].dataIndex : 0] || rows[0];
        const cats = Object.entries(r.e.expenses || {}).slice(0, 2)
          .map(([k, v]) => `${esc(k)} $${fmtMoney(v)}`).join(' · ');
        const line = (label, v, color) =>
          `<div style="display:flex;gap:.8rem;justify-content:space-between">` +
          `<span style="color:${color}">${label}</span>` +
          `<b style="font-variant-numeric:tabular-nums">${v}</b></div>`;
        return `<div style="font-weight:650;margin-bottom:.2rem">` +
               `${fmtYM(r.ym)}${dashIsPartial(r.ym) ? ' †' : ''}</div>` +
          line('Income', (r.inc > 0 ? '+' : '') + '$' + fmtMoney(r.e.income), '#0f766e') +
          line('Spending', (r.exp > 0 ? '−' : '') + '$' + fmtMoney(r.e.expense_total), '#b0564a') +
          line('Net', (r.net > 0 ? '+' : r.net < 0 ? '−' : '') + '$' + fmtMoney(Math.abs(r.net)), '#3c4250') +
          `<div style="color:#69707d;margin-top:.25rem;font-size:.85em">` +
          `${cats || 'no categorized spending'}</div>`;
      },
    },
    xAxis: {
      type: 'category',
      // per-label color: a month with nothing in it is grayed out on the
      // axis, so the zero reads as "no data", not "no money"
      data: rows.map(r => ({
        value: fmtYM(r.ym) + (dashIsPartial(r.ym) ? ' †' : ''),
        textStyle: { color: empty(r) ? '#aeb5c2' : '#69707d' },
      })),
      axisTick: { alignWithLabel: true, lineStyle: { color: '#d7dae0' } },
      axisLine: { lineStyle: { color: '#d7dae0' } },
      // the label interval is left on its automatic default: on a narrow
      // card six "Sep 2026" labels do not fit side by side, and ECharts
      // then thins them to every other month rather than overprinting them
      axisLabel: { fontSize: 9, hideOverlap: true },
    },
    yAxis: {
      type: 'value',
      axisLabel: { fontSize: 9, color: '#69707d', formatter: kfmt },
      splitLine: { lineStyle: { color: '#eceef1' } },
    },
    series: [
      { name: 'Income', type: 'bar', data: rows.map(r => r.inc),
        maxBarWidth: 24, barGap: '12%', barCategoryGap: '38%',
        itemStyle: { color: '#0f766e', borderRadius: [3, 3, 0, 0] } },
      { name: 'Spending', type: 'bar', data: rows.map(r => r.exp ? -r.exp : 0),
        maxBarWidth: 24,
        itemStyle: { color: '#b0564a', borderRadius: [0, 0, 3, 3] } },
      { name: 'Net', type: 'line', data: rows.map(r => r.net),
        z: 3, showSymbol: false, symbol: 'circle', symbolSize: 5,
        lineStyle: { width: 1.5, type: 'dashed', color: '#3c4250' },
        itemStyle: { color: '#3c4250' } },
    ],
  });
}

function renderDashStatus(d, bits){
  // one slim status strip: two all-clear cards taking a full row of the
  // page is dead space — a single line of truth instead
  const s = d.summary || {};
  const rev = d.review_count || 0;
  const up = d.unpaired_transfers || [];
  const statusBits = [];
  statusBits.push(rev
    ? `<span class="wait"><b>${pl(rev, "row")}</b> with no category — ` +
      `<a href="#" onclick="showTab('review');return false">decide the edge cases →</a></span>`
    : '<span class="ok">✓ everything categorized</span>');
  bits.push(up.length
    ? `<span class="wait"><b>${pl(up.length, "unpaired leg")}</b> — ` +
      `<a href="#" onclick="showTab('transfers');return false">resolve →</a></span>`
    : `<span class="ok">✓ ${s.transfers_paired ?? 0} transfers paired, no open legs</span>`);
  if (d.partial && Number(d.partial.prev_income) > 500
      && Number(d.partial.income) < 0.1 * Number(d.partial.prev_income)) {
    statusBits.push(`<span class="wait"><b>No income recorded yet</b> ` +
      `(by day ${d.partial.day} last month: $${fmtMoney(Number(d.partial.prev_income))})` +
      ` — payroll may post later.</span>`);
  }
  // the donut's 'Other' is the long tail (top-8 roll-up) — when it is a
  // large share, that is the actionable signal, not the uncategorized bucket
  const allCatsAll = (window.__lastSpendCats || []).slice()
    .sort((a, b) => Number(b.total) - Number(a.total));
  if (allCatsAll.length) {
    const tot = allCatsAll.reduce((x, c) => x + Number(c.total), 0);
    const tail = allCatsAll.slice(8).reduce((x, c) => x + Number(c.total), 0);
    if (tot > 0 && tail / tot > 0.15) {
      statusBits.push(`<span class="muted"><b>${(tail / tot * 100).toFixed(0)}% of ` +
        `spending sits in ${pl(allCatsAll.length - 8, "small category", "small categories")}</b> ` +
        `(the “Other” roll-up) — see the Spending tab for the tail.</span>`);
    }
  }
  const lt = d.largest_transfer;
  if (lt && Math.abs(Number(lt.amount)) >= 5000) {
    const to = lt.to_account_path ? ` → ${esc(dispPath(lt.to_account_path))}` : '';
    statusBits.push(`<span class="muted">largest single transfer, last 30 days: ` +
      `<b>$${fmtMoney(Math.abs(Number(lt.amount)))}</b> ` +
      `(${esc(dispPath(lt.account_path))}${to}, ${fmtDate(lt.date)})</span>`);
  }
  $('dashStatus').innerHTML = statusBits.join('');
}

async function loadDashboard(){
  let d;
  try { d = await api(`/dashboard?env=${ENV}`); } catch(e){ return; }
  DASH = d;   // the month-driven views render from this payload
  const s = d.summary || {};
  const items = d.items || [];
  $('dashEnvName').textContent = ENV;
  $('dashEmpty').hidden = !!(d.raw && d.raw.current_rows);
  $('dashBody').hidden = !(d.raw && d.raw.current_rows);
  if (!d.raw || !d.raw.current_rows){
    $('attention').hidden = true;
    return;
  }

  // attention strip
  const unmapped = (d.accounts || []).filter(a => !a.mapped).length;
  const bits = [];
  if (unmapped) bits.push(`<a href="#" onclick="showTab('accounts');return false">${pl(unmapped, "account")} unmapped →</a>`);
  if (d.review_count) bits.push(`<a href="#" onclick="showTab('review');return false">${pl(d.review_count, "row")} need review →</a>`);
  if ((d.unpaired_transfers || []).length) bits.push(`<a href="#" onclick="showTab('review');return false">${pl(d.unpaired_transfers.length, "unpaired transfer leg")} →</a>`);
  const att = $('attention');
  // one data-driven "worth a look": a category running far above its
  // recent average this month (the dashboard reports AND advises)
  const cfAllIns = d.cashflow || {};
  const ymsIns = Object.keys(cfAllIns).sort();
  const curIns = ymsIns[ymsIns.length - 1];
  const prev3 = ymsIns.slice(-4, -1);
  if (curIns && prev3.length >= 2) {
    const catsIns = new Set();
    prev3.concat(curIns).forEach(m =>
      Object.keys(cfAllIns[m].expenses || {}).forEach(k => catsIns.add(k)));
    let best = null;
    for (const c of catsIns) {
      const now = Number((cfAllIns[curIns].expenses || {})[c] || 0);
      if (now < 200) continue;
      const avg = prev3.reduce((s, m) =>
        s + Number((cfAllIns[m].expenses || {})[c] || 0), 0) / prev3.length;
      if (avg < 50) continue;
      const ratio = now / avg;
      if (!best || ratio > best.ratio) best = { c, ratio, now };
    }
    if (best && best.ratio >= 1.8) {
      bits.push(`<span><b>Worth a look:</b> ${esc(best.c)} is running ` +
        `${best.ratio.toFixed(1)}× its recent monthly average this month ` +
        `($${fmtMoney(best.now)}).</span>`);
    }
  }
  if (bits.length){
    att.innerHTML = '<b>Needs attention:</b> ' + bits.join(' &nbsp;·&nbsp; ');
    att.hidden = false;
  } else att.hidden = true;

  const byCat = d.by_category || {};

  // hero: net worth headline + 30-day delta
  const nw = d.networth || [];
  if (nw.length) {
    const last = nw[nw.length - 1];
    $('heroNw').textContent = '$' + fmtMoney(Number(last.total));
    $('heroNwDate').textContent = fmtDate(last.date);
    const t = new Date(last.date + 'T00:00:00Z');
    t.setUTCDate(t.getUTCDate() - 30);
    const target = t.toISOString().slice(0, 10);
    let ref = null;
    for (const p of nw) {
      if (p.date <= target) ref = p; else break;
    }
    const dl = $('heroDelta');
    if (ref) {
      const diff = Number(last.total) - Number(ref.total);
      dl.className = 'hero-delta ' + (diff >= 0 ? 'up' : 'down');
      dl.textContent = `${diff >= 0 ? '▲' : '▼'} $${fmtMoney(Math.abs(diff))} vs ${ref.date}`;
    }
    // right half: the trend once history exists; until then, the
    // composition of the number (what the net worth is made of)
    if (nw.length < 2) {
      let cash = 0, inv = 0, credit = 0;
      for (const a of (d.accounts || [])) {
        if (!a.mapped || a.balance == null) continue;
        const bal = Number(a.balance);
        // bucket by the account's TYPE (Plaid), not by path parsing:
        // retirement accounts are not spendable cash
        if (a.type === 'credit') credit += bal;
        else if (a.type === 'investment') inv += bal;
        else cash += bal;
      }
      // three stat lines (no bar: a cash-dominated composition draws as
      // one solid teal band and hides the other two — lines always read)
      const line = (label, v, color) =>
        `<div style="display:flex;align-items:center;gap:.5rem;
            font-size:.85rem;margin:.45rem 0">
            <span style="width:.6rem;height:.6rem;border-radius:3px;
              background:${color}"></span>
            <span>${label}</span>
            <span style="margin-left:auto;font-variant-numeric:tabular-nums;
              font-weight:650">${v < 0 ? '−' : ''}$${fmtMoney(Math.abs(v))}</span>
          </div>`;
      $('heroNwChart').innerHTML =
        `<div style="padding:.5rem 0 0">` +
        line('Cash & savings — available to spend', cash, '#0f766e') +
        line('Investments', inv, '#3b6ea5') +
        line('Credit card', -credit, '#b0564a') +
        `<div class="muted" style="font-size:.75rem;margin-top:.8rem">
          snapshot 1 of 1 · cash + investments − credit ≈ net worth (accounts without a balance feed are excluded)
          · the trend line appears as daily syncs accumulate
        </div></div>`;
    } else {
    if (window.__heroNw) window.__heroNw.dispose();
    window.__heroNw = echarts.init($('heroNwChart'));
    window.__heroNw.setOption({
      grid: { left: 48, right: 4, top: 6, bottom: 18 },
      tooltip: {
        trigger: 'axis',
        formatter: p => `${esc(p[0].axisValue)}<br>$${fmtMoney(p[0].value)}`,
      },
      xAxis: { type: 'category', data: nw.map(p => p.date),
               boundaryGap: false,
               axisLabel: { fontSize: 9, color: '#69707d' } },
      yAxis: { type: 'value',
               axisLabel: { fontSize: 9, color: '#69707d',
                           formatter: v => '$' + Math.round(v / 1000) + 'k' } },
      series: [{
        type: 'line', data: nw.map(p => Number(p.total)),
        showSymbol: false, smooth: 0.2,
        lineStyle: { width: 2.5, color: '#0f766e' },
        areaStyle: { color: new echarts.graphic.LinearGradient(0, 0, 0, 1,
          [{ offset: 0, color: '#0f766e22' }, { offset: 1, color: '#0f766e02' }]) },
      }],
    });
    }
  }

  // credit card status: a point-in-time reading of the snapshots and the
  // payment log, like the hero — not driven by the month selector
  renderDashCredit(d);

  // The month selector drives the KPI row, the "Spending by category"
  // donut and the "Cash flow by month" card. Everything else on this page
  // stays anchored to the newest data: net worth is a point in time, not a
  // month, and the attention strip is about now, not about October.
  dashClampMonth();
  renderDashMonth();

  // recent
  $('dashRecent').innerHTML = (d.recent || []).length
    ? d.recent.slice(0, 15).map(txRow).join('')
    : '<span class="muted">no rows yet</span>';

  // reconciliation: derived opening balances (ledger vs reported balance)
  const opens = d.openings || [];
  const oWarn = opens.filter(o => o.warning);
  $('dashRecon').innerHTML = opens.length
    ? `<div><b>${pl(opens.length, "account")}</b> reconciled to reported balance via derived openings</div>` +
      opens.slice(0, 3).map(o =>
        `<div class="muted">· ${esc(dispPath(o.path))} — opening $${fmtMoney(o.amount)} @ ${esc(o.date)} (reported $${fmtMoney(o.reported)})</div>`).join('') +
      (oWarn.length ? `<div class="err">⚠ ${pl(oWarn.length, "implausible opening")} — shallow history, expected</div>` : '')
    : '<div class="muted">no balance snapshots yet (run a sync)</div>';

  // accounts: grouped by institution (a flat 19-row list with five
  // $0.00 rows is a spreadsheet, not a dashboard)
  const groups = {};
  for (const a of (d.accounts || [])) {
    if (!a.mapped) continue;
    const inst = String(a.path).split(':')[2] || 'Other';
    (groups[inst] = groups[inst] || []).push(a);
  }
  const glist = Object.entries(groups).map(([inst, list]) => ({
    inst,
    list: list.slice().sort((a, b) =>
      Math.abs(Number(b.balance)) - Math.abs(Number(a.balance))),
    noFeed: list.filter(a => a.balance == null).length,
    total: list.reduce((s, a) => a.balance == null ? s :
      s + (String(a.path).startsWith('Liabilities:')
        ? -Number(a.balance) : Number(a.balance)), 0),
  })).sort((a, b) => Math.abs(b.total) - Math.abs(a.total));
  $('dashAccounts').innerHTML = glist.length
    ? glist.map(g => `
      <details ${Math.abs(g.total) >= 1 ? 'open' : ''} style="margin-bottom:.15rem">
        <summary style="cursor:pointer;list-style:none;display:flex;
          align-items:center;gap:.5rem;padding:.35rem 0;
          border-bottom:1px solid var(--line);font-size:.87rem">
          <b>${esc(g.inst)}</b>
          <span class="muted" style="font-size:.8em">
            ${pl(g.list.length, "account")}${g.noFeed ? ` · ${g.noFeed} without balance feed` : ''}</span>
          <span style="margin-left:auto;font-variant-numeric:tabular-nums;
            font-weight:600">${g.noFeed === g.list.length ? '—'
              : (g.total < 0 ? '−' : '') + '$' + fmtMoney(Math.abs(g.total))}</span>
        </summary>
        <div style="padding:.2rem 0 .3rem">
          ${g.list.filter(a => a.balance != null && Math.abs(Number(a.balance)) >= 1).map(a => {
            const bal = a.balance == null ? null : Number(a.balance);
            const owed = String(a.path).startsWith('Liabilities:') && bal > 0;
            return `<div class="row" style="justify-content:space-between;
              padding:.22rem 0 .22rem 1rem;font-size:.82rem">
              <span class="muted" title="${esc(a.path)}">${esc(dispPath(a.path).split('·').pop().trim())}</span>
              <span style="font-variant-numeric:tabular-nums;white-space:nowrap">
                ${bal == null ? '—' : (owed ? '−' : bal < 0 ? '−' : '') + '$' + fmtMoney(Math.abs(bal))}
              </span>
            </div>`;
          }).join('') +
          (() => {
            const dormant = g.list.filter(a => a.balance == null
              || Math.abs(Number(a.balance)) < 1);
            return dormant.length
              ? `<div class="row" style="justify-content:space-between;
                 padding:.22rem 0 .22rem 1rem;font-size:.82rem">
                 <span class="muted">· ${pl(dormant.length, "dormant account")} (under $1)</span>
                 <span class="muted"></span>
               </div>` : '';
          })()}
        </div>
      </details>`).join('')
    : '<div class="muted">no mapped accounts yet</div>';

  // investments: sorted fund list (a donut is the wrong chart for a
  // concentrated allocation — one 95% slice with three truncated labels)
  const pf = d.portfolio || [];
  if (pf.length) {
    const pfTotal = pf.reduce((s, x) => s + Number(x.net_cost), 0);
    $('dashPfSub').textContent =
      `$${fmtMoney(pfTotal)} cost basis of tracked fund flows · not account balances`;
    const max = Math.max(...pf.map(x => Number(x.net_cost)));
    const row = x => {
      const v = Number(x.net_cost);
      const pct = pfTotal > 0 ? (v / pfTotal * 100) : 0;
      return `<div class="row" style="justify-content:space-between;
          gap:.8rem;padding:.3rem 0;border-bottom:1px solid var(--line);
          font-size:.85rem">
            <span class="trunc" style="flex:1;min-width:0" title="${esc(x.security)}">${esc(cleanFund(x.security))}</span>
            <span style="font-variant-numeric:tabular-nums;white-space:nowrap">
              <b>$${fmtMoney(v)}</b>
              <span class="muted" style="margin-left:.5rem">${pct.toFixed(1)}%</span>
            </span>
          </div>`;
    };
    // cap the visible rows (3) with a "+N more" expander — a long list
    // must never be able to push content past the card's bottom border
    const sorted = pf.slice().sort((a, b) => Number(b.net_cost) - Number(a.net_cost));
    $('dashPortfolio').innerHTML =
      sorted.slice(0, 3).map(row).join('') +
      (sorted.length > 3
        ? `<details style="margin-top:.2rem">
             <summary style="cursor:pointer;font-size:.8rem;
               color:var(--accent);font-weight:550;list-style:none">
               + ${sorted.length - 3} more</summary>
             <div>${sorted.slice(3).map(row).join('')}</div>
           </details>`
        : '');
  } else {
    $('dashPortfolio').innerHTML =
      '<div class="muted" style="padding-top:4rem;text-align:center">no fund-level activity yet</div>';
  }

  // connections + data
  const di = $('dashItems');
  const tf = d.truthifi || {};
  di.innerHTML = (items || []).map(it =>
    `<span class="ok">✓</span> <b>${esc(it.institution || it.item_id)}</b> ` +
    `<span class="muted">· ${pl(it.accounts, "account")} · linked ${esc(it.linked || "?")}</span>  `
  ).join('')
    + (tf.connected
      ? `<div style="margin-top:.4rem"><span class="ok">✓</span> <b>Truthifi</b> ` +
        `<span class="muted">· connected (Fidelity data source)</span></div>`
      : `<div style="margin-top:.4rem"><b>Truthifi</b> ` +
        `<span class="muted">· data source for accounts Plaid can't reach (e.g. Fidelity)</span> ` +
        `<a href="/truthifi/login" style="margin-left:.5rem">Connect →</a></div>`);
  // provenance line: what the numbers are built from
  $('dashDataLine').innerHTML =
    `${s.rows ?? 0} rows · ${s.posted ?? 0} posted · ${s.pending ?? 0} pending · ` +
    `${s.transfers_paired ?? 0} paired transfers · ` +
    `raw log: ${pl(d.raw.batches, "batch", "batches")}, ${pl(d.raw.raw_rows, "raw row")}` +
    (d.last_recompute
      ? ` · last recompute ${new Date(d.last_recompute.at).toLocaleString()} ` +
        `(hash ${esc(d.last_recompute.hash)})` : '');
}

function txRow(r){
  const amt = Number(r.amount);
  const label = r.kind === 'transfer-paired' ? 'paired transfer'
    : r.kind === 'transfer' ? 'transfer'
    : r.category ? r.category.split(':').slice(1).join(':') : 'Uncategorized';
  const cls = r.kind === 'transfer-paired' || r.kind === 'transfer' ? 'transfer'
    : (r.category && r.category.startsWith('Income:')) ? 'income'
    : r.category ? 'cat' : 'nocat';
  // category pills carry the same hue as the charts, so the palette
  // becomes a learnable vocabulary (deterministic hash per category)
  let pillStyle = '';
  if (cls === 'cat' && r.category) {
    let h = 0;
    for (const ch of label) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
    const c = PALETTE[h % PALETTE.length];
    pillStyle = ` style="background:${c}1a;color:${c}"`;
  }
  const src = r.rule_source === 'default' ? ' (default)' : '';
  return `<div class="txrow">` +
    `<span class="muted">${fmtDate(r.date)}</span>` +
    `<span title="${esc(r.name || '')}${src}">${esc(cleanName(r.name) || '(no description)')}</span>` +
    `<span class="badge ${cls}"${pillStyle}>${esc(label)}</span>` +
    `<span class="amt">${amt >= 0 ? '−' : '+'}$${fmtMoney(Math.abs(amt))}</span>` +
    `</div>`;
}

/* --- accounts ------------------------------------------------------------------- */

async function loadAccounts(){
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
      tr.innerHTML =
        `<td>${esc(a.name || a.id)}</td><td>${esc(a.institution || '')}</td>` +
        `<td>${esc(a.mask || '')}</td>` +
        `<td>${esc(a.type || '')}/${esc(a.subtype || '')}</td><td>${fmtMoney(a.balance)}</td>` +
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
  try {
    const r = await api('/accounts/map', {env: ENV, account_id: id, path});
    await api('/recompute', {env: ENV});
  } catch(e){ alert(e.message); }
}

async function initMap(){
  try {
    const r = await api('/accounts/init', {env: ENV});
    $('accountsStatus').textContent = 'drafted ' + r.drafted + ' path(s) — edit to taste';
    loadAccounts();
  } catch(e){ $('accountsStatus').textContent = e.message; $('accountsStatus').className = 'status err'; }
}

/* --- rules + live preview ---------------------------------------------------------- */

async function loadRules(){
  try {
    const r = await api(`/rules?env=${ENV}`);
    USER_RULES = r.rules.filter(x => x._source === 'user');
    const defaults = r.rules.filter(x => x._source === 'default');
    const tb = $('rulesTable').querySelector('tbody');
    tb.innerHTML = '';
    $('rulesEmpty').style.display = USER_RULES.length ? 'none' : 'block';
    for (const rule of USER_RULES){
      const tr = document.createElement('tr');
      tr.innerHTML =
        `<td>${esc(rule.name)}</td><td><code>${esc(rule.match)}</code></td>` +
        `<td>${esc(rule.account)}</td><td>${boundsTxt(rule)}</td>` +
        `<td><button class="mini" onclick="deleteRule('${esc(rule.name)}')">delete</button></td>`;
      tb.appendChild(tr);
    }
    const dtb = $('defaultsTable').querySelector('tbody');
    dtb.innerHTML = '';
    for (const rule of defaults){
      const tr = document.createElement('tr');
      tr.innerHTML =
        `<td>${esc(rule.name)}</td><td><code>${esc(rule.match)}</code></td>` +
        `<td>${esc(rule.account)}</td><td>${boundsTxt(rule)}</td>`;
      dtb.appendChild(tr);
    }
  } catch(e){ /* non-fatal */ }
}
const boundsTxt = r => (r['amount-lte'] ? '≤ ' + esc(r['amount-lte']) : '') +
                      (r['amount-lte'] && r['amount-gt'] ? ' · ' : '') +
                      (r['amount-gt'] ? '> ' + esc(r['amount-gt']) : '');

async function addRule(){
  const s = $('ruleStatus');
  const body = {env: ENV,
    name: $('ruleName').value.trim(),
    match: $('ruleMatch').value.trim(),
    account: $('ruleAccount').value.trim()};
  const lte = $('ruleLte').value.trim(), gt = $('ruleGt').value.trim();
  if (lte) body['amount-lte'] = lte;
  if (gt) body['amount-gt'] = gt;
  try {
    const r = await api('/rules/add', body);
    s.textContent = 'added ✓ · recomputed ' + (r.review ?? '?') + ' now need review';
    s.className = 'status ok';
    $('ruleName').value = $('ruleMatch').value = $('ruleAccount').value =
      $('ruleLte').value = $('ruleGt').value = '';
    loadRules(); loadPreview(); loadDashboard();
  } catch(e){ s.textContent = e.message; s.className = 'status err'; }
}

async function deleteRule(name){
  if (!confirm('Delete rule "' + name + '"?')) return;
  try { await api('/rules/delete', {env: ENV, name}); loadRules(); loadPreview(); }
  catch(e){ alert(e.message); }
}

async function testRule(){
  const s = $('testStatus');
  const sample = $('testSample').value.trim();
  if (!sample) return;
  try {
    const r = await api('/rules/test',
      {env: ENV, sample, amount: $('testAmount').value.trim()});
    if (r.matched)
      { s.textContent = '→ ' + r.matched + ' · ' + r.account; s.className = 'status ok'; }
    else
      { s.textContent = 'no match (would need review)'; s.className = 'status wait'; }
  } catch(e){ s.textContent = e.message; s.className = 'status err'; }
}

// --- live preview: match rules (incl. the in-progress draft) against real rows ----

function activeRules(){
  const m = $('ruleMatch').value.trim();
  const a = $('ruleAccount').value.trim();
  const lte = $('ruleLte').value.trim();
  const gt = $('ruleGt').value.trim();
  const out = [
    ...USER_RULES.map(r => ({...r, _source: 'user'})),
    ...loadRulesCache().map(r => ({...r, _source: 'default'})),
  ];
  if (m && a){
    try { new RegExp(m, 'i'); out.unshift({name: '(draft)', match: m, account: a,
      'amount-lte': lte || undefined, 'amount-gt': gt || undefined}); }
    catch(e){ /* draft regex not valid yet */ }
  }
  return out;
}
let DEFAULTS_CACHE = [];
function loadRulesCache(){ return DEFAULTS_CACHE; }

function matchAny(rules, text, amount){
  for (const r of rules){
    try { if (!new RegExp(r.match, 'i').test(text)) continue; } catch(e){ continue; }
    if (r['amount-lte'] != null && amount != null && amount > Number(r['amount-lte'])) continue;
    if (r['amount-gt'] != null && amount != null && amount <= Number(r['amount-gt'])) continue;
    return r;
  }
  return null;
}

async function loadPreview(){
  let r;
  try { r = await api(`/recent?env=${ENV}`); } catch(e){ return; }
  RECENT = r.rows;
  // refresh defaults cache for the preview's matching
  try {
    const rr = await api(`/rules?env=${ENV}`);
    DEFAULTS_CACHE = rr.rules.filter(x => x._source === 'default');
    if (!USER_RULES.length) loadRules();
  } catch(e){}
  renderPreview();
}

function renderPreview(){
  const list = $('previewList');
  $('previewCount').textContent = RECENT.length ? RECENT.length + ' rows' : '';
  if (!RECENT.length){
    list.innerHTML = '<div class="prow"><span class="muted">No transaction data yet.</span><br>' +
      'Run a sync — or <b>Import full history</b> from the Sync tab — and the ' +
      'preview fills with your real rows.</div>';
    return;
  }
  const rules = activeRules();
  list.innerHTML = '';
  for (const row of RECENT){
    const text = [row.name, row.official_name, row.payee].filter(Boolean).join(' ');
    const amt = Math.abs(Number(row.amount));
    const m = matchAny(rules, text, amt);
    const div = document.createElement('div');
    div.className = 'prow';
    div.innerHTML =
      `<div class="desc">${esc(text || '(no description)')}</div>` +
      `<div class="meta">${esc(row.date || '')} · $${fmtMoney(amt)} · ` +
      `${esc(row.account_id || '')}</div>` +
      (m
        ? `<span class="badge ${m._source === 'default' ? 'cat default' : 'cat'}">→ ` +
          `${esc(m.account)}${m._source === 'default' ? ' (default)' : ''}</span>`
        : `<span class="badge nocat">→ needs review</span>`);
    list.appendChild(div);
  }
}

for (const id of ['ruleMatch', 'ruleAccount', 'ruleLte', 'ruleGt'])
  $(id).addEventListener('input', renderPreview);

/* --- review queue ----------------------------------------------------------------- */

// --- transfers tab ---------------------------------------------------------
let TRANSFERS = { unpaired: [], one_sided: [] };

async function loadTransfers(){
  const d = await api(`/transfers?env=${ENV}`);
  TRANSFERS = d;
  renderTransfers();
}

function legRow(l, extra = ''){
  const sign = Number(l.amount) < 0 ? '+' : '−';
  return `<tr>
    <td>${fmtDate(l.date)}</td>
    <td>${esc(cleanName(l.name))}</td>
    <td style="text-align:right;font-variant-numeric:tabular-nums">${sign}$${fmtMoney(Math.abs(Number(l.amount)))}</td>
    <td class="muted" style="font-size:.8em">${esc(dispPath(l.account_path))}</td>
    <td style="white-space:nowrap">${extra}</td>
  </tr>`;
}

function renderTransfers(){
  const up = TRANSFERS.unpaired || [];
  const paired = TRANSFERS.paired || 0;
  const osAll = TRANSFERS.one_sided || [];
  const byAmount = {};
  up.forEach(l => {
    const k = Math.abs(Number(l.amount)).toFixed(2);
    (byAmount[k] = byAmount[k] || []).push(l);
  });
  $('transferUnpaired').innerHTML = up.length ?
    `<table>
      <tr>
        <th>date</th><th>name</th>
        <th style="text-align:right">amount</th>
        <th>account</th>
        <th style="text-align:right">resolve</th>
      </tr>` +
    up.map(l => {
      const k = Math.abs(Number(l.amount)).toFixed(2);
      const cands = (byAmount[k] || []).filter(x => x.id !== l.id);
      const pairCtl = cands.length ?
        `<select id="pairSel-${l.id}" style="font-size:.85em">` +
        cands.map(c =>
          `<option value="${c.id}">${esc(c.date)} ${esc(c.name)}</option>`).join('') +
        `</select> ` +
        `<button class="act" onclick="pairLegs('${l.id}', 'pairSel-${l.id}')">Pair</button>`
        : '<span class="muted" style="font-size:.85em">no matching amount</span>';
      return legRow(l, pairCtl +
        ` <button class="ghost" onclick="markOneSided('${l.id}')">One-sided</button>`);
    }).join('') + `</table>`
    : `<div class="allclear">✓ All transfer legs are accounted for — ` +
      `<b>${paired}</b> paired as direct transfers, <b>${osAll.length}</b> acknowledged one-sided.</div>`;

  // one-sided: grouped by payee (the same 17 identical HSA legs are one row,
  // not 17 rows each demanding an undo)
  const groups = {};
  osAll.forEach(l => {
    (groups[l.name] = groups[l.name] || []).push(l);
  });
  $('transferOneSided').innerHTML = osAll.length ?
    Object.entries(groups).map(([name, legs]) => {
      const total = legs.reduce((s, l) => s + Number(l.amount), 0);
      const accts = [...new Set(legs.map(l => dispPath(l.account_path)))];
      const n = legs.length;
      const inner = legs.map(l => legRow(l,
        `<button class="mini" onclick="unmarkOneSided('${l.id}')">undo</button>`)).join('');
      return `<details style="margin-bottom:.4rem">
        <summary style="cursor:pointer;padding:.5rem .6rem;list-style:none;
          display:grid;grid-template-columns:1fr auto auto auto;gap:.8rem;
          align-items:center;background:#00000004;border-radius:10px;font-size:.87rem">
          <span><b>${esc(cleanName(name))}</b> <span class="muted">× ${n}</span></span>
          <span class="muted" style="font-size:.8em">${esc(accts.join(', '))}</span>
          <span style="text-align:right;font-variant-numeric:tabular-nums;font-weight:600">
            ${total >= 0 ? '+' : '−'}$${fmtMoney(Math.abs(total))}</span>
          <span class="muted">▾</span>
        </summary>
        <div style="padding:.4rem .6rem 0"><table>${inner}</table></div>
      </details>`;
    }).join('')
    : '<div class="muted">none acknowledged yet</div>';

  // paired: the actual content of this tab — recent direct transfers
  const pl = TRANSFERS.paired_list || [];
  $('transferPaired').innerHTML = pl.length ?
    `<table>
      <tr>
        <th>date</th><th>from → to</th>
        <th style="text-align:right">amount</th>
      </tr>` +
    pl.map(l => {
      const to = l.to_account_path
        ? ` → ${esc(dispPath(l.to_account_path))}`
        : ` → <span class="muted">?</span>`;
      const gap = (l.to_date && l.date && l.to_date !== l.date)
        ? ` <span class="muted">(${l.date.slice(8)} → ${l.to_date.slice(8)})</span>` : '';
      return `<tr title="${esc(l.name)}">
        <td>${fmtDate(l.date)}</td>
        <td>${esc(dispPath(l.account_path))}${to}${gap}</td>
        <td style="text-align:right;font-variant-numeric:tabular-nums;font-weight:600">$${fmtMoney(Math.abs(Number(l.amount)))}</td>
      </tr>`;
    }).join('') + `</table>`
    : '<div class="muted">no paired transfers yet</div>';
}

async function pairLegs(a, selId){
  const b = $(selId).value;
  const r = await api('/transfers/pair', { env: ENV, a, b });
  if (r.error) { alert(r.error); return; }
  loadTransfers();
}
async function markOneSided(id){
  const r = await api('/transfers/onesided', { env: ENV, id });
  if (r.error) { alert(r.error); return; }
  loadTransfers();
}
async function unmarkOneSided(id){
  const r = await api('/transfers/unmark', { env: ENV, id });
  if (r.error) { alert(r.error); return; }
  loadTransfers();
}

// --- spending tab (ECharts) ---------------------------------------------
let SPEND_DATA = null;
let spendTreemapChart = null;
let spendLinesChart = null;

async function loadSpending(){
  const inc = $('spendInv').checked ? '1' : '0';
  const m = (document.querySelector('#spendRange button.on') || {}).dataset
    ? document.querySelector('#spendRange button.on').dataset.m : '12';
  const d = await api(`/spending?env=${ENV}&investments=${inc}&months=${m}`);
  SPEND_DATA = d;
  const total = (d.categories || []).reduce((s, c) => s + Number(c.total), 0);
  $('spendPeriod').textContent = d.months && d.months.length
    ? `${fmtYM(d.months[0])} – ${fmtYM(d.months[d.months.length - 1])} · ` +
      `$${fmtMoney(total)} spent` : '';
  renderSpendTreemap(d);
  renderSpendLines(d, Number(m));
}

function renderSpendTreemap(d){
  const el = $('spendTreemap');
  if (!spendTreemapChart) spendTreemapChart = echarts.init(el);
  let cats = d.categories || [];
  // ONE roll-up definition everywhere: top 8 + "Other", exactly like the
  // dashboard donut and the monthly trend — the same word means the
  // same thing in every chart
  if (cats.length > 8) {
    const ranked = [...cats].sort((a, b) => Number(b.total) - Number(a.total));
    const tail = ranked.slice(8);
    cats = ranked.slice(0, 8).concat([{
      name: 'Other',
      total: tail.reduce((s, c) => s + Number(c.total), 0).toFixed(2),
      series: {}, rows: tail.flatMap(t => t.rows || []),
    }]);
  }
  const total = cats.reduce((s, c) => s + Number(c.total), 0) || 1;
  spendTreemapChart.setOption({
    color: PALETTE,
    tooltip: {
      formatter: p => `<b>${esc(p.name)}</b><br>$${fmtMoney(p.value)}` +
        (p.data && p.data.share ? ` (${p.data.share}%)` : ''),
    },
    series: [{
      type: 'treemap',
      roam: false,
      nodeClick: false,
      breadcrumb: { show: false },
      label: {
        show: true,
        formatter: p => `${p.name}\n$${fmtMoney(p.value)}`,
      },
      upperLabel: { show: false },
      itemStyle: { borderColor: '#fff', borderWidth: 2, gapWidth: 2 },
      data: cats.map((c, i) => {
        const v = Number(c.total);
        // EXPLICIT color per item, keyed on rank — the implicit palette
        // is consumed by the treemap's root node and shifts every cell
        return {
          name: c.name,
          value: v,
          share: (v / total * 100).toFixed(1),
          itemStyle: { color: c.name === 'Other'
            ? OTHER_COLOR : PALETTE[i % PALETTE.length] },
          label: v / total < 0.02
            ? { show: false }
            : { show: true, formatter: `${c.name}\n$${fmtMoney(v)}` },
        };
      }),
    }],
  }, true);
  spendTreemapChart.off('click');
  spendTreemapChart.on('click', p => {
    if (p.componentType === 'series' && SPEND_DATA) {
      const c = (SPEND_DATA.categories || []).find(x => x.name === p.name);
      if (c) showSpendDialog(c);
    }
  });
  // legend: color key for EVERY cell (nothing may be anonymous)
  $('spendLegend').innerHTML = cats.map((c, i) =>
    `<span style="display:inline-flex;align-items:center;gap:.4rem;
      font-size:.78rem;color:#3c4250">
      <span style="width:.65rem;height:.65rem;border-radius:3px;
        background:${c.name === 'Other' ? OTHER_COLOR : PALETTE[i % PALETTE.length]}"></span>
      ${esc(c.name)} <span class="muted">$${fmtMoney(Number(c.total))}</span>
    </span>`).join('');
}

function renderSpendLines(d, frameMonths){
  const el = $('spendLines');
  if (!spendLinesChart) spendLinesChart = echarts.init(el);
  const rawMonths = d.months || [];
  // the year-over-year overlay needs a window at least a year wide to
  // mean anything; the 6M frame stays the clean recent-terms view
  const showYoy = frameMonths === 12 || frameMonths === 0;
  const py = d.prior_year || {};
  const priorYm = ym => { const [y, m] = String(ym).split('-');
    return `${+y - 1}-${m}`; };
  // the newest month is partial by construction (data ends mid-month) —
  // plot it with a † marker instead of letting every line fake a cliff
  const partialYm = rawMonths.length ? rawMonths[rawMonths.length - 1] : null;
  const nowYm = new Date().toISOString().slice(0, 7);
  $('trendPartial').textContent =
    (partialYm === nowYm
      ? `· † ${fmtYM(partialYm)} is partial (through the last synced day)`
      : (partialYm ? `· † ${fmtYM(partialYm)} is partial` : ''))
    + ' · shaded months had no transactions';
  const months = rawMonths.map(m =>
    m === partialYm ? fmtYM(m) + ' †' : fmtYM(m));
  const cats = d.categories || [];
  const ranked = [...cats].sort((a, b) => Number(b.total) - Number(a.total));
  // total + top 3: 9 overlapping lines read as noise; the treemap and
  // the donut carry the full category picture
  const top = ranked.slice(0, 3);
  const rest = ranked.slice(3);
  const series = top.map(c => ({
    name: c.name,
    type: 'line',
    smooth: 0.15,
    symbol: 'circle',
    symbolSize: 3,
    lineStyle: { width: 2 },
    data: rawMonths.map(m => Number((c.series || {})[m] || 0)),
  }));
  if (rest.length) series.push({
    name: 'Other',
    type: 'line',
    smooth: 0,
    symbol: 'none',
    lineStyle: { width: 1.5, type: 'dashed', color: OTHER_COLOR },
    itemStyle: { color: OTHER_COLOR },
    data: rawMonths.map(m =>
      rest.reduce((s, c) => s + Number((c.series || {})[m] || 0), 0)),
  });
  // the total line: bold, solid, ink — the number the eye should land on
  series.push({
    name: 'Total',
    type: 'line',
    smooth: 0,
    symbol: 'none',
    z: 10,
    lineStyle: { width: 3, color: '#16181d' },
    itemStyle: { color: '#16181d' },
    data: rawMonths.map(m =>
      cats.reduce((s, c) => s + Number((c.series || {})[m] || 0), 0)),
  });
  // Year over year: the same calendar months one year earlier, muted and
  // dashed so it reads as context beside the solid Total. A month whose
  // prior year the record never covered is null, not 0 — connectNulls
  // stays off, so the line holds only the months that can be compared
  // and never draws a cliff into a hole in the data.
  const yoyMonths = showYoy ? rawMonths.filter(m => py[m]) : [];
  if (showYoy) {
    series.push({
      name: 'Total (prior year)',
      type: 'line',
      smooth: 0,
      symbol: 'circle',
      symbolSize: 4,
      z: 9,
      lineStyle: { width: 1.5, type: 'dashed', color: YOY_COLOR },
      itemStyle: { color: YOY_COLOR },
      data: rawMonths.map(m => (py[m] ? Number(py[m].total) : null)),
    });
  }
  $('trendYoyNote').textContent = !showYoy ? '' : (yoyMonths.length
    ? `· dashed gray is the same month one year earlier — the comparison ` +
      `covers ${pl(yoyMonths.length, 'month')} of the ${rawMonths.length} ` +
      `shown (${yoyMonths.map(m => fmtYM(priorYm(m))).join(', ')}), the ` +
      `months where both years have data`
    : '· no prior-year data in this window, so there is nothing to compare ' +
      'year over year yet');
  // shade months before the data exists (history starts partway through)
  let dataStart = null;
  for (let i = 0; i < rawMonths.length; i++) {
    const v = cats.reduce((s, c) =>
      s + Number((c.series || {})[rawMonths[i]] || 0), 0);
    if (v > 0) { dataStart = rawMonths[i]; break; }
  }
  spendLinesChart.setOption({
    color: PALETTE,
    tooltip: {
      trigger: 'axis',
      // one row per series, except where a prior year exists: then the
      // two totals read as a labelled pair (this month vs the same
      // month last year) instead of two anonymous numbers
      formatter: ps => {
        const items = Array.isArray(ps) ? ps : [ps];
        if (!items.length) return '';
        const idx = items[0].dataIndex;
        const ym = rawMonths[idx];
        // gated on the frame like the series itself: in the 6M view there
        // is no prior-year line to explain, so the tooltip says nothing
        // about one
        const pyRow = showYoy && ym ? py[ym] : null;
        const lines = [`<b>${esc(months[idx] ?? '')}</b>`];
        for (const p of items) {
          if (p.seriesName === 'Total (prior year)') continue;
          const val = '$' + fmtMoney(Number(p.value || 0));
          if (p.seriesName === 'Total' && pyRow) {
            lines.push(`${p.marker}${esc(fmtYM(ym))}: ${val}`);
            lines.push(`<span style="color:${YOY_COLOR}">●</span>` +
              `${esc(fmtYM(priorYm(ym)))}: ` +
              `$${fmtMoney(Number(pyRow.total))} (prior year)`);
            continue;
          }
          lines.push(`${p.marker}${esc(p.seriesName)}: ${val}`);
        }
        return lines.join('<br/>');
      },
    },
    legend: {
      type: 'scroll',
      bottom: 0,
      textStyle: { fontSize: 10.5, color: '#69707d' },
      data: series.map(s => s.name),
    },
    grid: { left: 56, right: 34, top: 16, bottom: 56 },
    xAxis: {
      type: 'category',
      data: months,
      boundaryGap: false,
      axisLabel: { color: '#69707d', hideOverlap: true },
    },
    yAxis: {
      type: 'value',
      axisLabel: { color: '#69707d',
                   formatter: v => '$' + Number(v).toLocaleString() },
      splitLine: { lineStyle: { color: '#e6e8ee' } },
    },
    series,
    ...(dataStart ? {
      graphic: [{
        type: 'rect',
        left: 56,
        top: 16,
        shape: {
          width: (spendLinesChart.getWidth() - 72) *
                 (rawMonths.indexOf(dataStart) / Math.max(1, rawMonths.length - 1)),
          height: spendLinesChart.getHeight() - 72,
        },
        style: { fill: '#00000006' },
        silent: true,
        z: -1,
      }],
    } : {}),
  }, true);
}

function showSpendDialog(c){
  $('spendDialogTitle').textContent =
    `${c.name} — $${fmtMoney(Number(c.total))} · ${c.rows.length} transaction(s)`;
  const rows = c.rows.map(r =>
    `<tr><td>${esc(r.date)}</td><td>${esc(r.name)}</td>` +
    `<td style="text-align:right;font-variant-numeric:tabular-nums">$${fmtMoney(Number(r.amount))}</td>` +
    `<td class="muted" style="font-size:.8em">${esc(r.account_path)}</td>` +
    `<td class="muted" style="font-size:.8em">${esc(r.category)}</td></tr>`
  ).join('');
  $('spendDialogBody').innerHTML =
    `<table style="width:100%;border-collapse:collapse;font-size:.88em">` +
    `<tr style="border-bottom:2px solid var(--line,#ccc);text-align:left">` +
    `<th style="padding:.3rem .4rem">date</th><th style="padding:.3rem .4rem">payee</th>` +
    `<th style="padding:.3rem .4rem;text-align:right">amount</th>` +
    `<th style="padding:.3rem .4rem">account</th><th style="padding:.3rem .4rem">category</th></tr>` +
    rows + `</table>`;
  $('spendDialog').hidden = false;
}
function closeSpendDialog(){ $('spendDialog').hidden = true; }
$('spendDialog').addEventListener('click', e => {
  if (e.target === $('spendDialog')) closeSpendDialog();
});

/* --- completeness (data-coverage heatmap + goals) ------------------------------ */

const CMP_STATUS = {
  verified:  { label: 'verified',       text: 'live feed + bank statement' },
  live:      { label: 'live only',      text: 'the statement for this month is still owed' },
  statement: { label: 'statement only', text: 'the statement covers it, no live rows' },
  gap:       { label: 'gap',            text: 'neither source reaches this month' },
  current:   { label: 'current',        text: 'newest data month — its statement cannot exist yet' },
  none:      { label: 'no data',        text: 'outside this account\u2019s data span' },
};
const CMP_COLORS = { verified: 'var(--ok)', live: '#2563eb', statement: '#d97706',
                     gap: '#e4e7ec', current: '#cdd3dc', none: 'transparent' };

async function loadCompleteness(){
  let d;
  try { d = await api(`/completeness?env=${ENV}`); }
  catch(e){ $('cmpHeat').innerHTML = `<span class="err">${esc(e.message)}</span>`; return; }
  renderCompleteness(d);
}

function renderCompleteness(d){
  const o = d.overall || {};
  const months = d.months || [];
  const current = d.current_month || null;
  const prev = months.length > 1 ? months[months.length - 2] : null;
  // the headline claim, stated honestly: the contiguous run of months
  // where every account with data is double-attested, reaching the
  // month before the newest data month (None until such a run exists)
  if (o.verified_through && prev) {
    $('cmpThrough').textContent =
      `${fmtYM(o.verified_through)} → ${fmtYM(prev)}`;
    $('cmpThroughSub').textContent =
      `every account with data is verified from ${fmtYM(o.verified_through)} ` +
      `through ${fmtYM(prev)}` +
      (current ? ` · ${fmtYM(current)} is the newest data month — its ` +
       'statement cannot exist yet' : '');
  } else {
    $('cmpThrough').textContent = '—';
    $('cmpThroughSub').textContent =
      'no month is verified across every account yet — the goals below drain this';
  }
  const pct = Number(o.pct || '0');
  $('cmpPct').textContent = `${o.pct || '0.00'}%`;
  $('cmpBarFill').style.width = `${Math.min(100, Math.max(0, pct))}%`;
  const dot = c => `<span class="cmpdot" style="background:${c};` +
    (c === '#e4e7ec' ? 'border:1px dashed #aeb5c2;' : '') + '"></span>';
  $('cmpCounts').innerHTML =
    `<span>${dot(CMP_COLORS.verified)} ${o.verified || 0} verified</span>` +
    `<span>${dot(CMP_COLORS.live)} ${o.live_only || 0} live only</span>` +
    `<span>${dot(CMP_COLORS.statement)} ${o.statement_only || 0} statement only</span>` +
    `<span>${dot(CMP_COLORS.gap)} ${o.gap || 0} gap</span>` +
    `<span class="muted">${(d.goals || []).length} open goal(s)</span>`;

  // legend: every cell color the heatmap can paint, named
  $('cmpLegend').innerHTML = Object.keys(CMP_STATUS).map(k =>
    `<span class="cmplegend"><span class="cmpcell ${k}" ` +
    `style="width:.8rem;height:.8rem;display:inline-block"></span>` +
    `${CMP_STATUS[k].label}</span>`).join('');

  const heat = $('cmpHeat');
  if (!months.length){
    $('cmpHeatSub').textContent = '';
    heat.innerHTML = '<span class="muted">no data in this environment yet — ' +
      'sync a source or import a bank CSV first.</span>';
  } else {
    $('cmpHeatSub').textContent =
      `${fmtYM(months[0])} – ${fmtYM(months[months.length - 1])} · ` +
      `${(d.accounts || []).length} account(s) · hover a cell for detail`;
    const cols = `15rem repeat(${months.length}, 1.55rem)`;
    let html = `<div class="cmpgrid" style="grid-template-columns:${cols}">`;
    html += '<div></div>' + months.map(m => {
      const [y, mm] = m.split('-');
      return `<div class="cmphead" title="${esc(fmtYM(m))}">` +
        `${MONTHS[+mm - 1] || mm}<br>${y.slice(2)}</div>`;
    }).join('');
    for (const a of d.accounts || []) {
      const badge = a.verified_through
        ? ` <span class="badge cat" title="verified from ` +
          `${esc(fmtYM(a.verified_through))} through the month before ` +
          `the newest data month">✓ ${esc(fmtYM(a.verified_through))} →</span>` : '';
      html += `<div class="cmprowlabel" title="${esc(a.name)} · ${esc(a.path || 'unmapped')}">` +
        `<span class="nm">${esc(a.name)}</span>` +
        `<span class="pt">${esc(dispPath(a.path) || 'unmapped')}</span>${badge}</div>`;
      html += months.map(m => {
        const s = CMP_STATUS[(a.cells || {})[m]] ? (a.cells || {})[m] : 'none';
        const tip = `${fmtYM(m)} · ${a.name} · ${CMP_STATUS[s].label} — ` +
          CMP_STATUS[s].text;
        return `<div class="cmpcell ${s}" title="${esc(tip)}"></div>`;
      }).join('');
    }
    heat.innerHTML = html + '</div>';
  }

  // goals: one card per (account, kind), collapsed month ranges, and a
  // generic CLI hint (placeholders only — Rule 1 keeps real names out)
  const goals = d.goals || [];
  const hint =
    `# 1. download the account's statement CSVs from the bank's website\n` +
    `# 2. import them into the raw log (idempotent — re-imports dedup):\n` +
    `python3 -m beangulp_plaid --env <env> csv-import <statements.csv> \\\n` +
    `  --item <source-item-id> --account <account-slug> \\\n` +
    `  --name "<Account Name>" --type <depository|credit|investment> \\\n` +
    `  --map <mapping.json>\n` +
    `# for months no live source reaches, link that source first:\n` +
    `#   the Accounts tab (Plaid Link) or: python3 -m beangulp_plaid backfill`;
  $('cmpGoals').innerHTML = goals.length ? goals.map(g => {
    const ranges = (g.ranges || []).map(r => r[0] === r[1]
      ? fmtYM(r[0]) : `${fmtYM(r[0])} – ${fmtYM(r[1])}`).join(', ');
    const kindBadge = g.kind === 'statements-needed'
      ? '<span class="badge transfer">statements needed</span>'
      : '<span class="badge nocat">no data</span>';
    return `<div class="goalcard">` +
      `<div class="row" style="justify-content:space-between">` +
      `<span><b>${esc(g.name)}</b> ${kindBadge}</span>` +
      `<span class="muted" style="font-size:.8rem">${pl(g.months, 'month')}</span></div>` +
      `<div class="kv" style="margin-top:.25rem">${esc(ranges)}</div>` +
      `<details style="margin-top:.4rem"><summary>how to fill this in</summary>` +
      `<pre>${esc(hint)}</pre></details></div>`;
  }).join('')
    : '<div class="allclear">Nothing owed — every in-scope month is ' +
      'verified by both the live feed and a statement.</div>';
}


async function loadReview(){
  let d;
  try { d = await api(`/review?env=${ENV}`); } catch(e){ return; }
  $('reviewCount').textContent = d.count
    ? d.count + ' row(s)' : '— empty, nothing to decide';
  const knownCats = [...new Set(RECENT.map(r => r.category).filter(Boolean))]
    .sort();
  const dl = document.createElement('datalist');
  dl.id = 'catList';
  dl.innerHTML = [...new Set([...knownCats,
    'Expenses:Groceries','Expenses:Gas','Expenses:Convenience',
    'Expenses:FastFood','Expenses:Restaurants','Expenses:Shopping',
    'Expenses:Utilities','Expenses:Insurance','Expenses:Phone',
    'Expenses:Fitness','Expenses:Medical','Expenses:Auto','Expenses:Travel',
    'Income:Payroll','Income:Interest','Liabilities:CreditCard',
    'Liabilities:Mortgage','Liabilities:StudentLoan',
    'Assets:InTransit'])].map(c => `<option value="${esc(c)}">`).join('');
  $('reviewList').innerHTML = '';
  if (dl.parentNode) dl.remove();
  $('reviewList').appendChild(dl);
  if (!d.rows.length){
    $('reviewList').innerHTML =
      '<span class="ok">✓ nothing waiting</span>';
  }
  for (const r of d.rows){
    const div = document.createElement('div');
    div.style.marginBottom = '.6rem';
    div.innerHTML =
      `<div class="txrow" style="border:0">` +
      `<span class="muted">${esc((r.date || '').slice(0, 10))}</span>` +
      `<span>${esc(r.name || '(no description)')}</span>` +
      `<span></span>` +
      `<span class="amt">−$${fmtMoney(Math.abs(Number(r.amount)))}</span></div>` +
      `<div class="row" style="margin:-.3rem 0 0 5.2rem">` +
      `<input list="catList" type="text" placeholder="category, e.g. Expenses:Groceries" ` +
      `class="revAcct" style="width:18rem" value="">` +
      `<button class="mini" onclick="assignReview(this)">Categorize</button>` +
      `<span class="status revStatus"></span></div>`;
    $('reviewList').appendChild(div);
  }
  const ul = $('unpairedList');
  ul.innerHTML = (d.unpaired_transfers || []).length
    ? d.unpaired_transfers.map(t =>
        `<div class="kv" style="margin:.3rem 0">· ${esc(t.date)} ${esc(t.name)} ` +
        `$${fmtMoney(Math.abs(Number(t.amount)))} — ${esc(t.account_path)}</div>`).join('')
    : '<span class="muted">none</span>';
}

async function assignReview(btn){
  // the generated row is: outer div > (.txrow, .row > (input, button, status))
  const div = btn.parentElement.parentElement;
  const row = div.querySelector('.txrow');
  const acct = div.querySelector('.revAcct').value.trim();
  const status = div.querySelector('.revStatus');
  if (!acct){ status.textContent = 'pick a category first'; status.className = 'status wait'; return; }
  const payee = row.children[1].textContent;
  btn.disabled = true;
  status.textContent = 'creating rule + recomputing…'; status.className = 'status wait';
  try {
    const r = await api('/review/assign', {env: ENV, payee, account: acct});
    status.textContent = 'done — ' + (r.review ?? '?') + ' left to review';
    status.className = 'status ok';
    loadReview(); loadDashboard();
  } catch(e){
    status.textContent = e.message; status.className = 'status err';
    btn.disabled = false;
  }
}

/* --- sync / pipeline ----------------------------------------------------------------- */

function loadCron(){
  api(`/state?env=${ENV}`).then(st => {
    $('cronLine').textContent =
      `30 6 * * * cd ${st.app_dir} && python3 -m beangulp_plaid --env ${ENV} fetch >> out/server.log 2>&1`;
    loadRawStats();
  }).catch(() => {});
}

async function loadRawStats(){
  try {
    const d = await api(`/dashboard?env=${ENV}`);
    const r = d.raw || {};
    $('rawStats').innerHTML = r.batches
      ? `<b>raw log:</b> ${r.batches} batch(es) · ${r.raw_rows} raw row(s) · ` +
        `${r.current_rows} current row(s) — append-only, never modified. ` +
        `Derived: ${d.summary?.posted ?? 0} posted, ${d.review_count ?? 0} to review.`
      : '<span class="muted">raw log is empty — fetch or import full history first.</span>';
  } catch(e){}
}

async function doRecompute(){
  const s = $('syncStatus');
  s.textContent = 'recomputing…'; s.className = 'status wait';
  try {
    const r = await api('/recompute', {env: ENV});
    s.textContent = `done ✓ ${r.rows} rows, ${r.review} to review, ` +
      `${r.transfers_paired} paired — ${r.changed ? 'ledger changed' : 'no change'}`;
    s.className = 'status ok';
    showPipelineResult(r);
    loadRawStats(); loadDashboard();
  } catch(e){ s.textContent = e.message; s.className = 'status err'; }
}

async function backfill(){
  const s = $('syncStatus');
  s.textContent = 'importing full history (this can take a minute)…';
  s.className = 'status wait';
  try {
    const r = await api('/backfill', {env: ENV});
    s.textContent = `done ✓ ${r.fetched} rows imported — ${r.report}`;
    s.className = 'status ok';
    showPipelineResult(r);
    loadRawStats(); loadDashboard();
  } catch(e){ s.textContent = e.message; s.className = 'status err'; }
}

function showPipelineResult(r){
  $('syncResult').innerHTML =
    `<div>${esc(r.report || 'no rows')}</div>` +
    (r.changed === false ? '<div>nothing changed — no rewrite</div>'
      : `<div>ledger: <code>${esc((r.ledger || '').split('/').pop())}</code></div>`) +
    (r.review != null ? `<div>${r.review} row(s) need review</div>` : '') +
    (r.transfers_paired != null ? `<div>${r.transfers_paired} paired transfer(s), ` +
      `${r.transfers_unpaired} unpaired leg(s)</div>` : '');
}

async function runSync(mode){
  const s = $(mode === 'range' ? 'rangeStatus' : 'syncStatus');
  const h = $('hdrSyncStatus');
  const btn = mode === 'range' ? null : $('syncBtn');
  if (btn) btn.disabled = true;
  s.textContent = 'running…'; s.className = 'status wait';
  h.textContent = 'syncing…'; h.className = 'status wait';
  const body = {env: ENV, mode};
  if (mode === 'range') body.start = $('rangeStart').value;
  try {
    const r = await api('/sync', body);
    s.textContent = 'done ✓'; s.className = 'status ok';
    h.textContent = 'sync done ✓'; h.className = 'status ok';
    setTimeout(() => { h.textContent = ''; }, 4000);
    showPipelineResult(r);
    loadRawStats(); poll(); loadDashboard();
  } catch(e){
    s.textContent = e.message; s.className = 'status err';
    h.textContent = 'sync failed'; h.className = 'status err';
  }
  if (btn) btn.disabled = false;
}

async function hdrSync(){
  await runSync('cursor');
}

/* --- ledger ------------------------------------------------------------------------ */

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
      li.innerHTML = `<span>${esc(f.name)}${f.derived ? ' <span class="badge cat">current</span>' : ''}</span>` +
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

// default range start: 90 days ago
(() => {
  const d = new Date(Date.now() - 90*86400000);
  $('rangeStart').value = d.toISOString().slice(0, 10);
})();

// --- Import tab ------------------------------------------------------------------
// The guided manual flow: pick a source, follow its steps, drop the file.
// First import for an account confirms the column mapping (the "what to
// enter" part); after that the same drop zone is drop-and-go.
let SOURCES = [];
let WIZ = null;        // the selected source
let WIZ_FILE = null;   // the picked File, awaiting import
let WIZ_PREVIEW = null;
const ACCESS_DOT = {plaid:'#15803d', truthifi:'#7d6b9e', csv:'#c98a2c', fetch:'#3b6ea5'};

async function loadSources(){
  let d;
  try { d = await api(`/sources?env=${ENV}`); }
  catch(e){ $('srcChips').innerHTML = `<span class="err">${esc(e.message)}</span>`; return; }
  SOURCES = d.sources || [];
  $('srcSetupHint').hidden = SOURCES.length > 0;
  $('srcChips').innerHTML = SOURCES.map(s =>
    `<button class="chip${WIZ && WIZ.id === s.id ? ' on' : ''}" ` +
    `onclick="selectSource('${s.id}')">` +
    `<span class="dot" style="background:${ACCESS_DOT[s.access] || '#b6bac2'}" ` +
    `title="access: ${s.access}"></span>${esc(s.name)}</button>`).join('');
  const fsrc = SOURCES.filter(s => s.access === 'fetch');
  $('fetchSource').innerHTML = fsrc.length
    ? fsrc.map(s => `<option value="${s.id}">${esc(s.name)}</option>`).join('')
    : '<option value="">(no fetch sources configured)</option>';
  if (WIZ) renderWizard();
}

function selectSource(id){
  WIZ = SOURCES.find(s => s.id === id) || null;
  WIZ_FILE = null; WIZ_PREVIEW = null;
  renderWizard();
  loadSources();  // refresh the chip highlight
}

function renderWizard(){
  const w = $('importWizard');
  if (!WIZ) { w.hidden = true; return; }
  w.hidden = false;
  $('wizTitle').textContent = WIZ.name + (WIZ.role ? ` · ${WIZ.role}` : '');
  const st = WIZ.stats || {};
  $('wizStats').textContent = st.last
    ? `${st.rows} row(s) · last ${String(st.last).slice(0,10)}` : 'no data yet';
  $('wizGuide').innerHTML = (WIZ.guide || []).map(g => `<li>${esc(g)}</li>`).join('');
  // the file drop zone is for any source with accounts: CSV exports for
  // csv sources, statement PDFs for any source (the institution's own
  // document is the deep-history source). plaid/truthifi also connect
  // from the Accounts tab.
  const isCsv = WIZ.access === 'csv';
  const accts = Object.entries(WIZ.accounts || {});
  const canImport = accts.length > 0;
  $('wizCsvRow').style.display = canImport ? '' : 'none';
  // a statement PDF carries its own balances; the entered balance is a
  // CSV-export anchor
  $('wizBalanceLabel').style.display = isCsv ? '' : 'none';
  $('dropzone').style.display = canImport ? '' : 'none';
  $('wizGo').style.display = canImport ? '' : 'none';
  $('wizAccount').innerHTML = accts.map(([slug, a]) =>
    `<option value="${slug}">${esc(a.name)} (${a.type})</option>`).join('')
    || '<option value="">(no accounts)</option>';
  $('wizBalance').value = '';
  $('mapSetup').hidden = true;
  $('mapSetup').innerHTML = '';
  $('dzText').innerHTML = 'Drop a CSV or statement PDF here, or ' +
    '<a href="#" onclick="pickFile();return false">choose a file</a>';
  $('wizStatus').textContent = '';
  $('wizGo').disabled = true;
}

function pickFile(){ $('wizFile').click(); }

$('wizFile').addEventListener('change', () => {
  const f = $('wizFile').files[0];
  if (f) onWizFile(f);
});
function wireDrop(zone, input, onFiles){
  zone.addEventListener('dragover', e => { e.preventDefault(); zone.classList.add('over'); });
  zone.addEventListener('dragleave', () => zone.classList.remove('over'));
  zone.addEventListener('drop', e => {
    e.preventDefault(); zone.classList.remove('over');
    if (e.dataTransfer && e.dataTransfer.files.length) onFiles(e.dataTransfer.files);
  });
  if (input) input.addEventListener('change', () => {
    if (input.files.length) onFiles(input.files);
    input.value = '';
  });
}
wireDrop($('dropzone'), null, fs => onWizFile(fs[0]));

function onWizFile(file){
  if (!WIZ) return;
  WIZ_FILE = file;
  const isPdf = /\.pdf$/i.test(file.name);
  const acct = $('wizAccount').value;
  $('dzText').textContent = `📄 ${file.name} (${Math.max(1, Math.round(file.size/1024))} KB)`;
  $('wizStatus').textContent = '';
  // a statement PDF replaces the access-mode steps with the statement steps
  $('wizGuide').innerHTML = (isPdf && WIZ.statement_guide ? WIZ.statement_guide
    : (WIZ.guide || [])).map(g => `<li>${esc(g)}</li>`).join('');
  if (!acct) { $('wizStatus').textContent = 'pick an account first'; return; }
  if (!isPdf && WIZ.mapping && WIZ.mapping[acct]) {
    $('wizGo').disabled = false;
    $('wizStatus').innerHTML = '<span class="ok">mapping on file — ready to import</span>';
    return;
  }
  // first time for this account (or any PDF: a cheap ready-check that also
  // shows the parsed figure): preview the shape
  $('wizStatus').innerHTML = '<span class="wait">first import here — checking the file shape…</span>';
  const fd = new FormData();
  fd.append('env', ENV); fd.append('source', WIZ.id);
  fd.append('account', acct); fd.append('file', file);
  fetch('/import/preview', {method: 'POST', body: fd})
    .then(r => r.json().then(j => ({ok: r.ok, j})))
    .then(({ok, j}) => {
      if (!ok) { $('wizStatus').innerHTML = `<span class="err">${esc(j.error || 'preview failed')}</span>`; return; }
      WIZ_PREVIEW = j;
      renderMapSetup(j);
    })
    .catch(e => { $('wizStatus').innerHTML = `<span class="err">${esc(e.message)}</span>`; });
}

function renderMapSetup(p){
  const box = $('mapSetup');
  box.hidden = false;
  const pv = p.preview || {};
  if (pv.kind === 'investment') {
    const ss = (pv.summaries || []).map(s =>
      `<div class="txrow"><b>${esc(s.as_of)}</b>` +
      `<span>${esc(pv.format)}${s.account_ref ? ` · ····${esc(s.account_ref)}` : ''}</span>` +
      `<span class="amt">$${fmtMoney(s.total || 0)}</span></div>`).join('');
    const notes = (pv.summaries || []).flatMap(s => s.warnings || [])
      .map(w => `<div class="muted" style="font-size:.8rem">${esc(w)}</div>`).join('');
    box.innerHTML = `<h3>Statement — ${esc(WIZ.name)}</h3>` +
      `<p class="muted">The document states its own balance; nothing to confirm. ` +
      `It will be stored verbatim with its hash and the figure recorded as a ` +
      `statement balance.</p>` + ss + notes +
      `<div class="row" style="margin-top:.6rem">` +
      `<button class="act" onclick="armWiz('statement summary ready — press Import')">Use this statement</button></div>`;
    return;
  }
  if (pv.kind === 'bank-table' && !pv.needs_layout) {
    box.innerHTML = `<h3>Statement — ${esc(WIZ.name)}</h3>` +
      `<p class="muted">Layout on file. Parsed: <b>${pv.transactions}</b> row(s), ` +
      `period ${esc(pv.period_start || '?')} → ${esc(pv.period_end || '?')}, ` +
      `ending balance ${pv.closing ? '$' + fmtMoney(pv.closing) : 'n/a'} ` +
      `(${esc(pv.arithmetic)}).</p>` +
      (pv.warnings || []).map(w => `<div class="muted" style="font-size:.8rem">${esc(w)}</div>`).join('') +
      `<div class="row" style="margin-top:.6rem">` +
      `<button class="act" onclick="armWiz('statement ready — press Import')">Use this statement</button></div>`;
    return;
  }
  if (pv.kind === 'bank-table' && pv.needs_layout) {
    renderLayoutSetup(pv);
    return;
  }
  const sug = p.suggested || {};
  const cols = sug.columns || {};
  const roleOpts = role => (p.preview.headers || []).map(h =>
    `<option value="${esc(h)}"${h === cols[role] ? ' selected' : ''}>${esc(h)}</option>`).join('');
  let html = `<h3>Confirm the column mapping — ${esc(WIZ.name)}</h3>` +
    `<p class="muted">This is the file's own vocabulary, saved once for this account. ` +
    `Check each column; the first rows below are a sample of the file.</p>` +
    `<table class="maptable"><tr><th>Field</th><th>Column in your file</th></tr>` +
    `<tr><td>date</td><td><select id="mp_date">${roleOpts('date')}</select></td></tr>` +
    (p.preview.type_values && p.preview.type_values.length
      ? `<tr><td>type</td><td><select id="mp_type">${roleOpts('type')}</select></td></tr>`
      : `<tr><td>type</td><td class="muted">file has no type column — every row is a regular transaction</td></tr>`) +
    `<tr><td>description</td><td><select id="mp_description">${roleOpts('description')}</select></td></tr>` +
    `<tr><td>amount</td><td><select id="mp_amount">${roleOpts('amount')}</select></td></tr></table>` +
    `<div class="row" style="flex-wrap:wrap">` +
    `<label class="muted">date format <input class="inp" id="mp_datefmt" value="${esc(sug.date_format || '%m/%d/%Y')}"></label>` +
    `<label class="muted"><input type="radio" name="mp_sign" value="outflow_positive" checked> money OUT is positive</label>` +
    `<label class="muted"><input type="radio" name="mp_sign" value="inflow_positive"> money IN is positive</label>` +
    `</div>`;
  if (p.preview.type_values && p.preview.type_values.length) {
    const optFor = v => (p.type_choices || []).map(([t, st, label]) =>
      `<option value="${t}|${st || ''}"${(v === 'cash') ? ' selected' : ''}>${esc(label)}</option>`).join('');
    html += `<table class="maptable"><tr><th>Type value in your file</th><th>Means</th></tr>` +
      p.preview.type_values.map(v =>
        `<tr><td>${esc(v)}</td><td><select data-mp-type="${esc(v)}">${optFor(v)}</select></td></tr>`
      ).join('') + `</table>`;
  }
  html += `<details><summary class="muted">Sample rows</summary><table class="maptable">` +
    `<tr>${(p.preview.headers || []).map(h => `<th>${esc(h)}</th>`).join('')}</tr>` +
    (p.preview.rows || []).map(r =>
      `<tr>${(p.preview.headers || []).map(h => `<td>${esc(r[h] || '')}</td>`).join('')}</tr>`).join('') +
    `</table></details>` +
    `<div class="row" style="margin-top:.6rem">` +
    `<button class="act" onclick="saveMapping()">Save mapping &amp; continue</button>` +
    `<span class="status" id="mpStatus"></span></div>`;
  box.innerHTML = html;
}

function armWiz(msg){
  $('mapSetup').hidden = true;
  $('wizGo').disabled = false;
  $('wizStatus').innerHTML = `<span class="ok">${esc(msg)}</span>`;
}

// --- statement PDF: first-time bank-table layout -------------------------------

function draftLayout(headerWords){
  // a starting point from the header words the preview found: the user
  // confirms or edits it, the server validates it
  const find = re => (headerWords || []).find(w => re.test(w)) || '';
  const cols = {};
  const d = find(/\bdate\b/i); if (d) cols.date = d;
  const ds = find(/description|details|memo|payee|name/i); if (ds) cols.description = ds;
  const c = find(/credit/i); if (c) cols.credits = c;
  const db = find(/debit/i); if (db) cols.debits = db;
  const a = find(/amount/i); if (a) cols.amount = a;
  const b = find(/balance/i); if (b) cols.balance = b;
  const layout = {
    format: 'bank-table',
    columns: cols,
    amount_style: (c && db) ? 'credit_debit' : 'signed',
    amount_sign: 'outflow_positive',
    running_balance: Boolean(b),
    date_style: 'md',
  };
  return layout;
}

function renderLayoutSetup(pv){
  const box = $('mapSetup');
  const draft = draftLayout(pv.header_words);
  box.innerHTML = `<h3>Statement — ${esc(WIZ.name)}</h3>` +
    `<p class="muted">This statement's table needs a one-time layout (its column ` +
    `vocabulary, saved for this account). A draft from the header is below — ` +
    `check it against the sample, edit if needed.</p>` +
    `<textarea id="lyJson" class="inp" rows="12" style="width:100%;font-family:monospace;font-size:.8rem">${esc(JSON.stringify(draft, null, 2))}</textarea>` +
    `<details style="margin-top:.5rem"><summary class="muted">Sample (first page text)</summary>` +
    `<pre style="font-size:.75rem;white-space:pre-wrap">${esc(pv.first_page_text || '')}</pre></details>` +
    `<div class="row" style="margin-top:.6rem">` +
    `<button class="act" onclick="saveLayout()">Save layout &amp; continue</button>` +
    `<span class="status" id="lyStatus"></span></div>`;
}

async function saveLayout(){
  const acct = $('wizAccount').value;
  let layout;
  try { layout = JSON.parse($('lyJson').value); }
  catch(e) { $('lyStatus').innerHTML = `<span class="err">not valid JSON: ${esc(e.message)}</span>`; return; }
  $('lyStatus').innerHTML = '<span class="wait">saving…</span>';
  try {
    await api('/import/statement/layout', {
      env: ENV, source: WIZ.id, account: acct, layout});
    // re-check the file against the saved layout
    $('lyStatus').innerHTML = '<span class="wait">re-checking the file…</span>';
    const fd = new FormData();
    fd.append('env', ENV); fd.append('source', WIZ.id);
    fd.append('account', acct); fd.append('file', WIZ_FILE);
    const r = await fetch('/import/preview', {method: 'POST', body: fd})
      .then(x => x.json().then(j => ({ok: x.ok, j})));
    if (!r.ok) throw new Error(r.j.error || 'layout check failed');
    armWiz(`layout saved — ${r.j.preview.transactions} row(s) ready, press Import`);
  } catch(e) {
    $('lyStatus').innerHTML = `<span class="err">${esc(e.message)}</span>`;
  }
}

function collectMapping(){
  const p = WIZ_PREVIEW;
  const m = {
    source: WIZ.id,
    date_format: $('mp_datefmt').value.trim() || '%m/%d/%Y',
    amount_sign: document.querySelector('input[name=mp_sign]:checked').value,
    columns: {
      date: $('mp_date').value,
      description: $('mp_description').value,
      amount: $('mp_amount').value,
    },
  };
  if ($('mp_type')) {
    m.columns.type = $('mp_type').value;
    m.types = {};
    document.querySelectorAll('select[data-mp-type]').forEach(sel => {
      const [t, st] = sel.value.split('|');
      m.types[sel.dataset.mpType] = st ? {type: t, subtype: st} : {type: t};
    });
  } else {
    m.type_constant = {type: 'cash', subtype: null};
  }
  return m;
}

async function saveMapping(){
  const m = collectMapping();
  $('mpStatus').innerHTML = '<span class="wait">saving…</span>';
  try {
    const r = await api('/import/mapping', {
      env: ENV, source: WIZ.id, account: $('wizAccount').value, mapping: m});
    $('mpStatus').innerHTML = '<span class="ok">mapping saved</span>';
    WIZ.mapping = {...(WIZ.mapping || {}), [$('wizAccount').value]: true};
    setTimeout(() => { $('mapSetup').hidden = true;
      $('wizGo').disabled = false;
      $('wizStatus').innerHTML = '<span class="ok">ready — press Import</span>'; }, 400);
  } catch(e) {
    $('mpStatus').innerHTML = `<span class="err">${esc(e.message)}</span>`;
  }
}

async function doImport(){
  if (!WIZ || !WIZ_FILE) return;
  $('wizGo').disabled = true;
  $('wizStatus').innerHTML = '<span class="wait">importing…</span>';
  const fd = new FormData();
  fd.append('env', ENV); fd.append('source', WIZ.id);
  fd.append('account', $('wizAccount').value);
  const bal = $('wizBalance').value.trim();
  if (bal) fd.append('balance', bal);
  fd.append('file', WIZ_FILE);
  try {
    const r = await fetch('/import', {method: 'POST', body: fd}).then(x =>
      x.json().then(j => ({ok: x.ok, j})));
    if (!r.ok) throw new Error(r.j.error || 'import failed');
    const what = r.j.rows != null
      ? `${r.j.rows} row(s) imported`
      : `statement imported — ${r.j.transactions} row(s), ${r.j.balances} balance(s), ` +
        `period end ${esc(r.j.period_end)}`;
    const rc = r.j.recompute || {};
    $('wizStatus').innerHTML =
      `<span class="ok">✓ ${what}` +
      (rc.rows != null ? ` · ${rc.rows} total rows` +
        (rc.changed ? ' · ledger updated' : ' · no ledger change') : '') +
      (rc.dedup_dropped ? ` · ${rc.dedup_dropped} duplicate(s) already had a live-feed copy` : '') +
      `</span>`;
    WIZ_FILE = null;
    $('dzText').innerHTML = 'Drop a CSV or statement PDF here, or ' +
      '<a href="#" onclick="pickFile();return false">choose a file</a>';
    loadSources();
  } catch(e) {
    $('wizStatus').innerHTML = `<span class="err">${esc(e.message)}</span>`;
  } finally { $('wizGo').disabled = false; }
}

wireDrop($('fetchZone'), null, fs => doFetch(fs));
$('fetchFiles').addEventListener('change', () => {
  const f = $('fetchFiles');
  if (f.files.length) doFetch(f.files);
  f.value = '';
});

async function doFetch(files){
  const sid = $('fetchSource').value;
  if (!sid) { $('fetchStatus').innerHTML = '<span class="err">no fetch source configured</span>'; return; }
  $('fetchStatus').innerHTML = '<span class="wait">ingesting…</span>';
  const fd = new FormData();
  fd.append('env', ENV); fd.append('source', sid);
  fd.append('kind', $('fetchKind').value);
  for (const f of files) fd.append('files', f, f.name);
  try {
    const r = await fetch('/fetch/artifact', {method: 'POST', body: fd})
      .then(x => x.json().then(j => ({ok: x.ok, j})));
    if (!r.ok) throw new Error(r.j.error || 'fetch ingest failed');
    const notes = (r.j.skipped || []).slice(0, 3)
      .map(s => `<div class="err" style="font-size:.8rem">${esc(s)}</div>`).join('');
    $('fetchStatus').innerHTML =
      `<span class="ok">✓ ${r.j.artifacts} artifact(s) · ${r.j.orders} order(s) · ` +
      `${r.j.receipts} receipt(s)` +
      (r.j.recompute && r.j.recompute.changed ? ' · ledger recomputed' : '') +
      `</span>${notes}`;
    loadDetails();
  } catch(e) {
    $('fetchStatus').innerHTML = `<span class="err">${esc(e.message)}</span>`;
  }
}

async function loadDetails(){
  let d;
  try { d = await api(`/orders?env=${ENV}`); } catch(e) { return; }
  const box = $('detailsList');
  const rows = [];
  for (const o of d.orders || []) rows.push({
    kind: 'order', date: o.date, id: o.order_id, total: o.total,
    extra: `${(o.items || []).length} item(s)`, o});
  for (const r of d.receipts || []) rows.push({
    kind: 'receipt', date: r.date, id: r.receipt_id, total: r.total,
    extra: `${r.store ? esc(r.store) + ' · ' : ''}${(r.items || []).length} item(s)`, r});
  rows.sort((a, b) => (b.date || '').localeCompare(a.date || ''));
  if (!rows.length) { box.innerHTML = '<span class="muted">no fetch details yet — ' +
    'import artifacts above and they will appear here.</span>'; return; }
  box.innerHTML = rows.slice(0, 30).map(x => {
    const items = (x.r.items || x.o.items || []).slice(0, 4)
      .map(i => esc(i.name || i.title || i.upc || ''))
      .filter(Boolean).join(', ');
    return `<div class="txrow"><b>${fmtDate(x.date)}</b>` +
      `<span>${x.kind} <code>${esc(x.id)}</code>` +
      (items ? ` — ${items}${(x.r.items || x.o.items || []).length > 4 ? '…' : ''}` : '') +
      `</span><span class="muted">${x.extra}</span>` +
      `<span class="amt">$${fmtMoney(x.total || 0)}</span></div>`;
  }).join('');
}
// deep link: /?tab=spending&range=12 pins the view, so a bookmark — or a
// scripted screenshot — lands on the same thing every time. The range is
// applied before the spending tab loads, and an unknown or missing value
// changes nothing (the default dashboard + 6M view still wins).
(() => {
  const q = new URLSearchParams(location.search);
  const r = q.get('range');
  if (['6', '12', '0'].includes(r)) {
    document.querySelectorAll('#spendRange button').forEach(b =>
      b.classList.toggle('on', b.dataset.m === r));
  }
  const t = q.get('tab');
  if (t && document.getElementById('tab-' + t)) showTab(t);
})();

poll();
loadDashboard();
</script>
</body></html>
"""
