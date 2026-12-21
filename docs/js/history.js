// History tab - all-time records, win-confidence curves, power rankings,
// every-possible-schedule records, MER and position points, built from
// history.json (engine/history.py). Rank 1 is always the best (most points
// for, fewest points against). A trailing * on a schedule record marks a
// result that includes a substituted week: when the other team's schedule
// had your own team as the opponent, your score was compared against the
// rest of the league's average that week instead.

import { escapeHtml, fmt, getYourTeam } from "./state.js";
import { reconstructSeason, bracketGridHtml } from "./bracket.js";

const VIEW_LIST = [
  ["alltime", "All-Time"],
  ["brackets", "Brackets"],
  ["wc", "Win Confidence"],
  ["power", "Power Rankings"],
  ["sched", "Schedules"],
  ["mer", "MER"],
  ["pos", "Positions"],
  ["league", "League Scoring"],
];
const SCOPED = new Set(["power", "sched", "mer", "pos"]); // views that can show one season or all seasons
const PALETTE = ["#2563eb", "#dc2626", "#059669", "#d97706", "#7c3aed", "#db2777", "#0891b2", "#65a30d"];
const ALL = "all";

const pct = (x, d = 1) => (x === null || x === undefined ? "–" : (x * 100).toFixed(d) + "%");
const rec = (w, l, t) => `${w}-${l}${t ? `-${t}` : ""}`;
const sum = (xs) => xs.reduce((a, b) => a + (b || 0), 0);
const avg = (xs) => {
  const v = xs.filter((x) => x !== null && x !== undefined);
  return v.length ? sum(v) / v.length : null;
};

// Green (good) ... red (bad) background for a value within [lo, hi]; invert
// when a LOW value is the good one (ranks, points against).
function heat(v, lo, hi, invert = false) {
  if (v === null || v === undefined || hi === lo) return "";
  let t = (v - lo) / (hi - lo);
  if (invert) t = 1 - t;
  const color = t >= 0.5 ? "var(--green-600)" : "var(--red-600)";
  const strength = Math.round(Math.abs(t - 0.5) * 2 * 38);
  return `style="background:color-mix(in srgb, ${color} ${strength}%, transparent)"`;
}

function themeColors() {
  const cs = getComputedStyle(document.documentElement);
  return { ink: cs.getPropertyValue("--ink-700").trim() || "#555", grid: cs.getPropertyValue("--border").trim() || "#ddd" };
}


// All-Time rows for a season range, computed from the per-game rows in
// history.json (same definitions as engine/history.py's all_time, which is
// the unfiltered version) so any From/To season pair works.
function computeAllTime(h, fromS, toS, includePlayoffs) {
  const cols = h.games_cols;
  const ix = Object.fromEntries(cols.map((c, i) => [c, i]));
  const rows = h.games.filter((g) => g[ix.season] >= fromS && g[ix.season] <= toS && (includePlayoffs || !g[ix.playoff]));
  const activeSet = new Set(rows.filter((g) => g[ix.season] === toS).map((g) => h.meta.managers[g[ix.manager]]));
  const by = new Map();
  rows.forEach((g) => {
    const name = h.meta.managers[g[ix.manager]];  // games store an index into meta.managers
    if (!by.has(name)) by.set(name, []);
    by.get(name).push(g);
  });
  const median = (xs) => { const v = xs.slice().sort((a, b) => a - b); const n = v.length; return n % 2 ? v[(n - 1) / 2] : (v[n / 2 - 1] + v[n / 2]) / 2; };
  const sd = (xs) => { if (xs.length < 2) return null; const m = avg(xs); return Math.sqrt(sum(xs.map((x) => (x - m) ** 2)) / xs.length); };
  const bands = (xs) => (xs.length ? [[0, 0.25], [0.25, 0.5], [0.5, 0.75], [0.75, 1.0001]].map(([lo, hi]) => xs.filter((x) => x >= lo && x < hi).length / xs.length) : null);
  const stat = (xs) => ({ avg: avg(xs), med: median(xs), sd: sd(xs), cov: sd(xs) ? sd(xs) / avg(xs) : null, min: Math.min(...xs), max: Math.max(...xs) });
  const out = [];
  by.forEach((gs, manager) => {
    const res = gs.map((g) => g[ix.result]);
    const w = res.filter((r) => r === "W").length, l = res.filter((r) => r === "L").length, t = res.filter((r) => r === "T").length;
    const pf = gs.map((g) => g[ix.pf]);
    const pa = gs.map((g) => g[ix.pa]).filter((x) => x !== null);
    const wcPa = gs.map((g) => g[ix.wc_pa]).filter((x) => x !== null);
    const winsPf = gs.filter((g, i) => res[i] === "W").map((g) => g[ix.pf]);
    const lossPf = gs.filter((g, i) => res[i] === "L").map((g) => g[ix.pf]);
    out.push({
      manager, active: activeSet.has(manager), games: gs.length, w, l, t, win_pct: (w + 0.5 * t) / gs.length,
      avg_wc_pf: avg(gs.map((g) => g[ix.wc_pf])), avg_wc_pa: avg(wcPa),
      pf: { ...stat(pf), lowest_win: winsPf.length ? Math.min(...winsPf) : null, highest_loss: lossPf.length ? Math.max(...lossPf) : null },
      wc_bins: bands(gs.map((g) => g[ix.wc_pf])), wc_pa_bins: bands(wcPa), pa: pa.length ? stat(pa) : null,
    });
  });
  return out.sort((a, b) => b.win_pct - a.win_pct);
}

export function renderHistory(container, data, slug) {
  const h = data.history;
  if (!h || !h.meta) {
    container.innerHTML = `<div class="card"><h2>History</h2><p class="muted">No league history has been imported for this league yet.</p></div>`;
    return;
  }
  const managers = h.meta.managers;
  const seasonKeys = h.meta.seasons;
  const yourTeamId = getYourTeam(slug);
  const yourTeam = yourTeamId === null ? null : data.teamsById.get(yourTeamId);
  const yourManager = yourTeam && managers.includes(yourTeam.manager) ? yourTeam.manager : null;
  if (!container._historyState || container._historyState.slug !== slug) {
    container._historyState = { slug, view: "alltime", scope: ALL, playoffs: false, focus: yourManager || managers[0], wcPoints: 100, charts: [] };
  }
  const state = container._historyState;

  function destroyCharts() {
    state.charts.forEach((c) => c.destroy());
    state.charts = [];
  }
  function chart(canvasId, config) {
    const canvas = container.querySelector(`#${canvasId}`);
    if (!canvas || !window.Chart) return;
    const { ink, grid } = themeColors();
    config.options = config.options || {};
    config.options.maintainAspectRatio = false;
    config.options.color = ink;
    const scales = config.options.scales || {};
    Object.values(scales).forEach((s) => {
      s.ticks = { color: ink, ...(s.ticks || {}) };
      s.grid = { color: grid, ...(s.grid || {}) };
      if (s.title) s.title.color = ink;
    });
    config.options.scales = scales;
    config.options.plugins = { legend: { labels: { color: ink } }, ...(config.options.plugins || {}) };
    state.charts.push(new window.Chart(canvas.getContext("2d"), config));
  }
  const chartBox = (id, height = 280) => `<div class="history-chart" style="position:relative;height:${height}px"><canvas id="${id}"></canvas></div>`;
  const mgrLabel = (m) => (m === yourManager ? `<strong>${escapeHtml(m)}</strong>` : escapeHtml(m));
  const rowClass = (m) => (m === yourManager ? ` class="your-team-row"` : "");
  const focusSelect = () =>
    `<div class="select-row"><span class="filter-group"><label class="filter-label">Team</label><select data-focus>${managers.map((m) => `<option ${m === state.focus ? "selected" : ""}>${escapeHtml(m)}</option>`).join("")}</select></span></div>`;

  // Seasons that actually contain a block for the current scope.
  const scopedSeasons = () => (state.scope === ALL ? seasonKeys : [state.scope]);

  // ------------------------------------------------------------- All-Time
  // One definition per column drives the header, the cells and the sort.
  const bandCols = (prefix, field) => [0, 1, 2, 3].map((i) => ({ key: `${prefix}${i}`, label: ["0-25%", "25-50%", "50-75%", "75-100%"][i], val: (r) => (r[field] ? r[field][i] : null), fmt: (v) => (v === null ? "–" : pct(v, 0)) }));
  const pfStat = (k, label, d = 1) => ({ key: `pf_${k}`, label, val: (r) => r.pf[k], fmt: (v) => fmt(v, d) });
  const paStat = (k, label) => ({ key: `pa_${k}`, label, val: (r) => (r.pa ? r.pa[k] : null), fmt: (v) => fmt(v) });
  const ALLTIME_COLS = [
    { group: null, cols: [
      { key: "manager", label: "Team", val: (r) => r.manager, text: true },
      { key: "games", label: "Games", val: (r) => r.games, fmt: (v) => v },
      { key: "record", label: "Record", val: (r) => r.win_pct, fmt: null, cell: (r) => rec(r.w, r.l, r.t) },
      { key: "win_pct", label: "Win %", val: (r) => r.win_pct, fmt: pct },
    ] },
    { group: "Avg Win Conf", cols: [
      { key: "wc_pf", label: "PF", val: (r) => r.avg_wc_pf, fmt: pct },
      { key: "wc_pa", label: "PA", val: (r) => r.avg_wc_pa, fmt: pct },
    ] },
    { group: "Points For", cols: [pfStat("avg", "Avg"), pfStat("med", "Med"), pfStat("sd", "SD"), pfStat("cov", "COV", 2), pfStat("min", "Min"), pfStat("max", "Max"), pfStat("lowest_win", "Lowest Win"), pfStat("highest_loss", "Highest Loss")] },
    { group: "PF Win-Conf bands", cols: bandCols("pfb", "wc_bins") },
    { group: "Points Against", cols: [paStat("avg", "Avg"), paStat("med", "Med"), paStat("sd", "SD"), paStat("min", "Min"), paStat("max", "Max")] },
    { group: "PA Win-Conf bands (opp. score)", cols: bandCols("pab", "wc_pa_bins") },
  ];
  const ALL_COLS = ALLTIME_COLS.flatMap((g) => g.cols);

  const lastSeason = Number(seasonKeys[seasonKeys.length - 1]);
  const firstSeason = Number(seasonKeys[0]);
  function alltimeRows() {
    const from = state.atFrom ?? firstSeason, to = state.atTo ?? lastSeason;
    return computeAllTime(h, Math.min(from, to), Math.max(from, to), state.playoffs);
  }
  function viewAllTime() {
    const rows = alltimeRows();
    const sort = state.atSort;
    const col = sort && ALL_COLS.find((c) => c.key === sort.key);
    const ordered = (list) => {
      if (!col) return list;
      return list.slice().sort((x, y) => {
        const a = col.val(x), b = col.val(y);
        if (col.text) return String(a).localeCompare(String(b)) * sort.dir;
        // Missing values always sort last, whichever direction.
        if (a === null || a === undefined) return 1;
        if (b === null || b === undefined) return -1;
        return (a - b) * sort.dir;
      });
    };
    const body = (list) =>
      ordered(list)
        .map((r) => `<tr${rowClass(r.manager)}>${ALL_COLS.map((c) => {
          if (c.key === "manager") return `<td>${mgrLabel(r.manager)}</td>`;
          return `<td>${c.cell ? c.cell(r) : c.fmt(c.val(r))}</td>`;
        }).join("")}</tr>`)
        .join("");
    const arrow = (c) => (sort && sort.key === c.key ? (sort.dir === 1 ? " ▲" : " ▼") : "");
    const th = (c, extra = "") => `<th data-at-sort="${c.key}" style="cursor:pointer" ${extra}>${c.label}${arrow(c)}</th>`;
    const head = `<thead>
      <tr class="group-header-row">${ALLTIME_COLS.map((g) => (g.group ? `<th colspan="${g.cols.length}">${g.group}</th>` : g.cols.map((c) => th(c, `rowspan="2"`)).join(""))).join("")}</tr>
      <tr>${ALLTIME_COLS.filter((g) => g.group).flatMap((g) => g.cols).map((c) => th(c)).join("")}</tr></thead>`;
    const active = rows.filter((r) => r.active);
    const inactive = rows.filter((r) => !r.active);
    return `<div class="card">
      <h2>All-Time</h2>
      <div class="select-row">
        <span class="filter-group"><label class="filter-label">From</label><select data-at-from>${seasonKeys.map((y) => `<option ${Number(y) === (state.atFrom ?? firstSeason) ? "selected" : ""}>${y}</option>`).join("")}</select></span>
        <span class="filter-group"><label class="filter-label">To</label><select data-at-to>${seasonKeys.map((y) => `<option ${Number(y) === (state.atTo ?? lastSeason) ? "selected" : ""}>${y}</option>`).join("")}</select></span>
        <label class="muted small select-row-check"><input type="checkbox" data-playoffs ${state.playoffs ? "checked" : ""}> include playoff/consolation games</label>
      </div>
      <div class="table-wrap"><table class="history-alltime-table">${head}<tbody>${body(active)}${inactive.length ? `<tr><td colspan="${ALL_COLS.length}" class="muted small">Inactive managers</td></tr>${body(inactive)}` : ""}</tbody></table></div>
    </div>
    <div class="card"><h2>Win % vs average win confidence</h2>
      <p class="muted small">Above the line = won more than their scoring "deserved" (lucky schedule); below = unlucky.</p>${chartBox("hc-alltime", 320)}</div>`;
  }
  function afterAllTime() {
    const rows = alltimeRows().filter((r) => r.games >= Math.min(10, Math.max(...alltimeRows().map((x) => x.games)) / 2));
    chart("hc-alltime", {
      type: "scatter",
      data: { datasets: [{ label: "Managers", data: rows.map((r) => ({ x: r.avg_wc_pf * 100, y: r.win_pct * 100, m: r.manager })), backgroundColor: PALETTE[0], pointRadius: 5 }] },
      options: {
        plugins: { legend: { display: false }, tooltip: { callbacks: { label: (c) => `${c.raw.m}: WC ${c.raw.x.toFixed(1)}%, win ${c.raw.y.toFixed(1)}%` } } },
        scales: { x: { title: { display: true, text: "Avg PF win confidence (%)" } }, y: { title: { display: true, text: "Win %" } } },
      },
    });
  }

  // ----------------------------------------------------- Win Confidence
  function wcAt(curve, x) {
    const pts = curve.points;
    if (!pts.length) return null;
    if (x <= pts[0][0]) return pts[0][1] * Math.max(0, x / (pts[0][0] || 1));
    for (let i = 1; i < pts.length; i++) {
      if (x <= pts[i][0]) {
        const [x0, y0] = pts[i - 1];
        const [x1, y1] = pts[i];
        return x1 === x0 ? y1 : y0 + ((y1 - y0) * (x - x0)) / (x1 - x0);
      }
    }
    return 1;
  }
  function viewWc() {
    const eras = h.meta.eras.filter((e) => h.wc_curves[e.id] && h.wc_curves[e.id].n);
    return `<div class="card">
      <h2>Win Confidence curves</h2>
      <p class="muted small">How often a score of X has beaten the rest of the league's weekly scores, using this league's own history. Scoring/lineup changes shift the whole distribution, so each scoring era has its own curve.</p>
      <label class="muted small">If my team scores <input type="number" data-wc-points value="${state.wcPoints}" step="1" style="width:5em"> points:</label>
      <ul class="wc-readout">${eras.map((e) => `<li>${escapeHtml(h.wc_curves[e.id].label)}: <strong>${pct(wcAt(h.wc_curves[e.id], state.wcPoints))}</strong> win confidence <span class="muted small">(${h.wc_curves[e.id].n} games)</span></li>`).join("")}</ul>
      ${chartBox("hc-wc", 340)}
    </div>`;
  }
  function afterWc() {
    const eras = h.meta.eras.filter((e) => h.wc_curves[e.id] && h.wc_curves[e.id].n);
    chart("hc-wc", {
      type: "line",
      data: {
        datasets: eras.map((e, i) => ({
          label: h.wc_curves[e.id].label, data: h.wc_curves[e.id].points.map(([x, y]) => ({ x, y: y * 100 })),
          borderColor: PALETTE[i], backgroundColor: PALETTE[i], pointRadius: 0, tension: 0.2,
        })),
      },
      options: {
        parsing: false, interaction: { mode: "nearest", intersect: false },
        scales: { x: { type: "linear", title: { display: true, text: "Points scored" } }, y: { min: 0, max: 100, title: { display: true, text: "Win confidence (%)" } } },
      },
    });
  }

  // -------------------------------------------------------- Power Rankings
  function viewPower() {
    const seasons = scopedSeasons().filter((s) => h.seasons[s].power.weeks.length);
    if (state.scope !== ALL) {
      const p = h.seasons[state.scope].power;
      const teams = Object.entries(p.teams).sort((a, b) => a[1].avg_pf_rank - b[1].avg_pf_rank);
      const maxRank = teams.length;
      const rankCells = (arr) => arr.map((r) => `<td ${heat(r, 1, maxRank, true)}>${r ?? "–"}</td>`).join("");
      return `<div class="card"><h2>Power rankings – ${state.scope}</h2>
        <p class="muted small">Rank within the league each week by points scored (PF) and points allowed (PA); 1 = best (most PF, fewest PA). Exp. wins = weekly share of the league you outscored.</p>
        <div class="table-wrap"><table><thead><tr><th rowspan="2">Team</th><th colspan="${p.weeks.length}">PF rank by week</th><th rowspan="2">Avg PF rk</th><th rowspan="2">Avg PA rk</th><th rowspan="2">Exp. wins</th></tr>
        <tr>${p.weeks.map((w) => `<th>${w}</th>`).join("")}</tr></thead><tbody>
        ${teams.map(([m, t]) => `<tr${rowClass(m)}><td>${mgrLabel(m)}</td>${rankCells(t.pf_rank)}<td>${fmt(t.avg_pf_rank, 1)}</td><td>${fmt(t.avg_pa_rank, 1)}</td><td>${fmt(t.exp_wins, 1)}</td></tr>`).join("")}
        </tbody></table></div>
        <div class="table-wrap" style="margin-top:12px"><table><thead><tr><th>Team</th><th colspan="${p.weeks.length}">PA rank by week</th></tr><tr><th></th>${p.weeks.map((w) => `<th>${w}</th>`).join("")}</tr></thead><tbody>
        ${teams.map(([m, t]) => `<tr${rowClass(m)}><td>${mgrLabel(m)}</td>${rankCells(t.pa_rank)}</tr>`).join("")}
        </tbody></table></div></div>
        <div class="card"><h2>Weekly rank – ${escapeHtml(state.focus)}</h2>${focusSelect()}${chartBox("hc-power", 280)}</div>`;
    }
    // All seasons: one row per manager, one column per season (avg PF rank), plus totals.
    const agg = managers.map((m) => {
      const per = seasons.map((s) => h.seasons[s].power.teams[m] || null);
      const have = per.filter(Boolean);
      return { m, per, seasons: have.length, pfRk: avg(have.map((t) => t.avg_pf_rank)), paRk: avg(have.map((t) => t.avg_pa_rank)), exp: sum(have.map((t) => t.exp_wins)) };
    }).filter((r) => r.seasons).sort((a, b) => a.pfRk - b.pfRk);
    return `<div class="card"><h2>Power rankings – all seasons</h2>
      <p class="muted small">Average weekly PF rank per season (1 = best).</p>
      <div class="table-wrap"><table><thead><tr><th>Team</th>${seasons.map((s) => `<th>${s}</th>`).join("")}<th>Avg PF rk</th><th>Avg PA rk</th><th>Exp. wins</th><th>Seasons</th></tr></thead><tbody>
      ${agg.map((r) => `<tr${rowClass(r.m)}><td>${mgrLabel(r.m)}</td>${r.per.map((t) => `<td ${t ? heat(t.avg_pf_rank, 1, 12, true) : ""}>${t ? fmt(t.avg_pf_rank, 1) : "–"}</td>`).join("")}<td>${fmt(r.pfRk, 2)}</td><td>${fmt(r.paRk, 2)}</td><td>${fmt(r.exp, 1)}</td><td>${r.seasons}</td></tr>`).join("")}
      </tbody></table></div></div>
      <div class="card"><h2>Avg PF rank by season – ${escapeHtml(state.focus)}</h2>${focusSelect()}${chartBox("hc-power", 280)}</div>`;
  }
  function afterPower() {
    if (state.scope !== ALL) {
      const t = h.seasons[state.scope].power.teams[state.focus];
      if (!t) return;
      const weeks = h.seasons[state.scope].power.weeks;
      chart("hc-power", {
        type: "line",
        data: { labels: weeks, datasets: [
          { label: "PF rank", data: t.pf_rank, borderColor: PALETTE[0], backgroundColor: PALETTE[0], tension: 0.2 },
          { label: "PA rank", data: t.pa_rank, borderColor: PALETTE[1], backgroundColor: PALETTE[1], tension: 0.2 },
        ] },
        options: { scales: { y: { reverse: true, min: 1, title: { display: true, text: "Rank (1 = best)" } }, x: { title: { display: true, text: "Week" } } } },
      });
      return;
    }
    const seasons = seasonKeys.filter((s) => h.seasons[s].power.teams[state.focus]);
    chart("hc-power", {
      type: "line",
      data: { labels: seasons, datasets: [
        { label: "Avg PF rank", data: seasons.map((s) => h.seasons[s].power.teams[state.focus].avg_pf_rank), borderColor: PALETTE[0], backgroundColor: PALETTE[0] },
        { label: "Avg PA rank", data: seasons.map((s) => h.seasons[s].power.teams[state.focus].avg_pa_rank), borderColor: PALETTE[1], backgroundColor: PALETTE[1] },
      ] },
      options: { scales: { y: { reverse: true, title: { display: true, text: "Avg rank (1 = best)" } } } },
    });
  }

  // ------------------------------------------------------------ Schedules
  function schedAggregate() {
    // {team: {actual, avg, luck, cells: {sched: {w,l,t,star}}, best, worst}} across the scoped seasons
    const out = {};
    scopedSeasons().forEach((s) => {
      const sc = h.seasons[s].schedules;
      if (!sc) return;
      Object.entries(sc).forEach(([t, v]) => {
        const o = (out[t] = out[t] || { actual: 0, avg: 0, luck: 0, best: 0, worst: 0, seasons: 0, cells: {} });
        o.actual += v.actual; o.avg += v.avg; o.luck += v.luck; o.best += v.best; o.worst += v.worst; o.seasons += 1;
        Object.entries(v.by_schedule).forEach(([x, c]) => {
          const cell = (o.cells[x] = o.cells[x] || { w: 0, l: 0, t: 0, star: false });
          cell.w += c.w; cell.l += c.l; cell.t += c.t; cell.star = cell.star || c.subbed.length > 0;
        });
      });
    });
    return out;
  }
  // Same-week scores head to head: how often each team outscored each other
  // team, whoever they were actually scheduled against. Regular season only.
  function outscoreAggregate() {
    const out = {}; // team -> other -> {w, l, t}
    scopedSeasons().forEach((s) => {
      const teams = Object.entries(h.seasons[s].power.teams);
      teams.forEach(([a, va]) => {
        const row = (out[a] = out[a] || {});
        teams.forEach(([b, vb]) => {
          if (a === b) return;
          va.pf.forEach((x, i) => {
            const y = vb.pf[i];
            if (x === null || y === null || y === undefined) return;
            const c = (row[b] = row[b] || { w: 0, l: 0, t: 0 });
            c[x > y ? "w" : x < y ? "l" : "t"] += 1;
          });
        });
      });
    });
    return out;
  }
  function outscoreCard() {
    const agg = outscoreAggregate();
    const total = (t) => Object.values(agg[t]).reduce((o, c) => ({ w: o.w + c.w, l: o.l + c.l, t: o.t + c.t }), { w: 0, l: 0, t: 0 });
    const share = (c) => (c.w + c.t / 2) / (c.w + c.l + c.t);
    const teams = Object.keys(agg).filter((t) => Object.keys(agg[t]).length).sort((a, b) => share(total(b)) - share(total(a)));
    if (!teams.length) return "";
    const cell = (a, b) => {
      if (a === b) return `<td class="muted">–</td>`;
      const c = agg[a][b];
      return c ? `<td ${heat(share(c), 0.2, 0.8)}>${rec(c.w, c.l, c.t)}</td>` : "<td>–</td>";
    };
    return `<div class="card"><h2>Weekly score vs each team – ${state.scope === ALL ? "all seasons" : state.scope}</h2>
      <p class="muted small">How often the row team outscored the column team in the same week, whether or not they played each other. Regular season only. Total = the row team's record against everyone.</p>
      <div class="table-wrap"><table><thead><tr><th>Team</th><th>Total</th><th>Win %</th>${teams.map((c) => `<th title="vs ${escapeHtml(c)}">${escapeHtml(c.split(" ")[0])}</th>`).join("")}</tr></thead><tbody>
      ${teams.map((a) => { const c = total(a); return `<tr${rowClass(a)}><td>${mgrLabel(a)}</td><td>${rec(c.w, c.l, c.t)}</td><td ${heat(share(c), 0.2, 0.8)}>${pct(share(c))}</td>${teams.map((b) => cell(a, b)).join("")}</tr>`; }).join("")}
      </tbody></table></div></div>`;
  }
  function viewSched() {
    const agg = schedAggregate();
    const teams = Object.keys(agg).sort((a, b) => agg[b].luck - agg[a].luck);
    if (!teams.length) return `<div class="card"><h2>Schedules</h2><p class="muted">No opponent data for this scope.</p></div>${outscoreCard()}`;
    const cols = teams;
    const cellHtml = (t, x) => {
      const c = agg[t].cells[x];
      if (!c) return "<td>–</td>";
      const games = c.w + c.l + c.t;
      return `<td ${x === t ? `class="block-end"` : ""} ${heat((c.w + c.t / 2) / games, 0.2, 0.8)}>${rec(c.w, c.l, c.t)}${c.star && x !== t ? "*" : ""}</td>`;
    };
    return `<div class="card"><h2>Record under every other team's schedule – ${state.scope === ALL ? "all seasons" : state.scope}</h2>
      <p class="muted small">Rows: whose scores. Columns: whose schedule they'd have played. * = includes a week where that schedule's opponent was the row team itself, so the rest of the league's average score (excluding the row team) was used. The column with the row team's own name is its actual record. Luck = actual wins − average wins across every schedule (their own included).</p>
      <div class="table-wrap"><table><thead><tr><th>Team</th><th>Actual</th><th>Best</th><th>Worst</th><th>Avg</th><th>Luck</th>${cols.map((c) => `<th title="${escapeHtml(c)}'s schedule">${escapeHtml(c.split(" ")[0])}</th>`).join("")}</tr></thead><tbody>
      ${teams.map((t) => `<tr${rowClass(t)}><td>${mgrLabel(t)}</td><td>${fmt(agg[t].actual, 1)}</td><td>${fmt(agg[t].best, 1)}</td><td>${fmt(agg[t].worst, 1)}</td><td>${fmt(agg[t].avg, 1)}</td><td ${heat(agg[t].luck / agg[t].seasons, -2, 2)}>${agg[t].luck > 0 ? "+" : ""}${fmt(agg[t].luck, 1)}</td>${cols.map((x) => cellHtml(t, x)).join("")}</tr>`).join("")}
      </tbody></table></div></div>
      ${outscoreCard()}
      <div class="card"><h2>Schedule luck (wins above/below average schedule)</h2>${chartBox("hc-sched", 300)}</div>`;
  }
  function afterSched() {
    const agg = schedAggregate();
    const teams = Object.keys(agg).sort((a, b) => agg[b].luck - agg[a].luck);
    chart("hc-sched", {
      type: "bar",
      data: { labels: teams, datasets: [{ label: "Luck (wins)", data: teams.map((t) => Number(agg[t].luck.toFixed(2))), backgroundColor: teams.map((t) => (agg[t].luck >= 0 ? "#2f9e5c" : "#c0392b")) }] },
      options: { plugins: { legend: { display: false } } },
    });
  }

  // ------------------------------------------------------------------ MER
  function merAggregate() {
    const out = {};
    scopedSeasons().forEach((s) => {
      const e = h.seasons[s].effic;
      if (!e) return;
      Object.entries(e.mer).forEach(([m, v]) => {
        const o = (out[m] = out[m] || { actual: 0, optimal: 0, seasons: [] });
        o.actual += v.total_actual; o.optimal += v.total_optimal; o.seasons.push([s, v.mer]);
      });
    });
    return out;
  }
  function viewMer() {
    const agg = merAggregate();
    const teams = Object.keys(agg).sort((a, b) => agg[b].actual / agg[b].optimal - agg[a].actual / agg[a].optimal);
    if (!teams.length) return `<div class="card"><h2>MER</h2><p class="muted">No lineup data for this scope (per-player history needs ESPN box scores, 2019 onward).</p></div>`;
    return `<div class="card"><h2>Manager Efficiency Rating – ${state.scope === ALL ? "all seasons" : state.scope}</h2>
      <p class="muted small">Actual starting-lineup points ÷ the best lineup possible from that week's own roster under the league's lineup structure. 100% = perfect lineups.</p>
      <div class="table-wrap"><table><thead><tr><th>Team</th><th>MER</th><th>Actual pts</th><th>Optimal pts</th><th>Left on bench</th></tr></thead><tbody>
      ${teams.map((t) => { const a = agg[t]; return `<tr${rowClass(t)}><td>${mgrLabel(t)}</td><td ${heat(a.actual / a.optimal, 0.8, 1)}>${pct(a.actual / a.optimal)}</td><td>${fmt(a.actual, 1)}</td><td>${fmt(a.optimal, 1)}</td><td>${fmt(a.optimal - a.actual, 1)}</td></tr>`; }).join("")}
      </tbody></table></div></div>
      <div class="card"><h2>${state.scope === ALL ? "MER by season" : "MER by week"} – ${escapeHtml(state.focus)}</h2>${focusSelect()}${chartBox("hc-mer", 280)}</div>`;
  }
  function afterMer() {
    let labels, points;
    if (state.scope === ALL) {
      const seasons = merAggregate()[state.focus]?.seasons || [];
      labels = seasons.map((s) => s[0]); points = seasons.map((s) => s[1] * 100);
    } else {
      const e = h.seasons[state.scope].effic;
      if (!e || !e.mer[state.focus]) return;
      labels = e.weeks.slice(0, e.mer[state.focus].weeks.length); points = e.mer[state.focus].weeks.map((x) => x * 100);
    }
    chart("hc-mer", {
      type: "line",
      data: { labels, datasets: [{ label: "MER %", data: points, borderColor: PALETTE[0], backgroundColor: PALETTE[0], tension: 0.2 }] },
      options: { plugins: { legend: { display: false } }, scales: { y: { max: 100, title: { display: true, text: "MER (%)" } } } },
    });
  }

  // ------------------------------------------------------------ Positions
  function posAggregate() {
    const out = {}; // manager -> pos -> {for, against, weeks}
    const positions = new Set();
    scopedSeasons().forEach((s) => {
      const e = h.seasons[s].effic;
      if (!e) return;
      e.positions.forEach((p) => positions.add(p));
      Object.entries(e.pos).forEach(([m, byPos]) => {
        Object.entries(byPos).forEach(([p, v]) => {
          const o = ((out[m] = out[m] || {})[p] = out[m][p] || { for: 0, against: 0, weeks: 0 });
          o.for += sum(v.for); o.against += sum(v.against); o.weeks += v.for.filter((x) => x !== null).length;
        });
      });
    });
    return { out, positions: ["QB", "RB", "WR", "TE", "DST", "K"].filter((p) => positions.has(p)) };
  }
  function viewPos() {
    const { out, positions } = posAggregate();
    const teams = Object.keys(out);
    if (!teams.length) return `<div class="card"><h2>Positions</h2><p class="muted">No lineup data for this scope (per-player history needs ESPN box scores, 2019 onward).</p></div>`;
    const per = (m, p, k) => (out[m][p] && out[m][p].weeks ? out[m][p][k] / out[m][p].weeks : null);
    const range = (p, k) => { const v = teams.map((m) => per(m, p, k)).filter((x) => x !== null); return [Math.min(...v), Math.max(...v)]; };
    const table = (k, title, invert) => `<div class="card"><h2>${title} – ${state.scope === ALL ? "all seasons" : state.scope} <span class="muted small">(per week, starters only)</span></h2>
      <div class="table-wrap"><table><thead><tr><th>Team</th>${positions.map((p) => `<th>${p}</th>`).join("")}<th>Total</th></tr></thead><tbody>
      ${teams.map((m) => `<tr${rowClass(m)}><td>${mgrLabel(m)}</td>${positions.map((p) => { const v = per(m, p, k); const [lo, hi] = range(p, k); return `<td ${heat(v, lo, hi, invert)}>${fmt(v, 1)}</td>`; }).join("")}<td>${fmt(sum(positions.map((p) => per(m, p, k) || 0)), 1)}</td></tr>`).join("")}
      </tbody></table></div></div>`;
    return `${table("for", "Points for by position", false)}${table("against", "Points against by position", true)}
      <div class="card"><h2>${escapeHtml(state.focus)} vs league average</h2>${focusSelect()}${chartBox("hc-pos", 280)}</div>`;
  }
  function afterPos() {
    const { out, positions } = posAggregate();
    const teams = Object.keys(out);
    if (!out[state.focus]) return;
    const per = (m, p, k) => (out[m][p] && out[m][p].weeks ? out[m][p][k] / out[m][p].weeks : 0);
    const lg = (p, k) => avg(teams.map((m) => per(m, p, k)));
    chart("hc-pos", {
      type: "bar",
      data: { labels: positions, datasets: [
        { label: `${state.focus} PF`, data: positions.map((p) => per(state.focus, p, "for")), backgroundColor: PALETTE[0] },
        { label: "League avg PF", data: positions.map((p) => lg(p, "for")), backgroundColor: "#9aa7bd" },
        { label: `${state.focus} PA`, data: positions.map((p) => per(state.focus, p, "against")), backgroundColor: PALETTE[1] },
        { label: "League avg PA", data: positions.map((p) => lg(p, "against")), backgroundColor: "#c7a3a0" },
      ] },
      options: { scales: { y: { title: { display: true, text: "Points per week" } } } },
    });
  }

  // --------------------------------------------------------- League scoring
  function viewLeague() {
    return `<div class="card"><h2>League scoring over time</h2>${chartBox("hc-league-trend", 260)}</div>
      <div class="card"><h2>Distribution of weekly team scores by era</h2><p class="muted small">The curve of historical points: how many team-weeks landed in each 10-point band.</p>${chartBox("hc-league-hist", 300)}</div>`;
  }
  function afterLeague() {
    const ss = h.league.seasons;
    chart("hc-league-trend", {
      type: "line",
      data: { labels: ss.map((s) => s.season), datasets: [
        { label: "Mean", data: ss.map((s) => s.mean), borderColor: PALETTE[0], backgroundColor: PALETTE[0] },
        { label: "Median", data: ss.map((s) => s.median), borderColor: PALETTE[2], backgroundColor: PALETTE[2], borderDash: [6, 4] },
        { label: "Max", data: ss.map((s) => s.max), borderColor: PALETTE[3], backgroundColor: PALETTE[3], borderDash: [2, 2] },
        { label: "Min", data: ss.map((s) => s.min), borderColor: PALETTE[1], backgroundColor: PALETTE[1], borderDash: [2, 2] },
      ] },
      options: { scales: { y: { title: { display: true, text: "Points per team-week" } } } },
    });
    const eras = h.meta.eras.filter((e) => h.league.hist[e.id]);
    const maxBins = Math.max(...eras.map((e) => h.league.hist[e.id].counts.length));
    chart("hc-league-hist", {
      type: "bar",
      data: { labels: Array.from({ length: maxBins }, (_, i) => `${i * 10}-${i * 10 + 9}`), datasets: eras.map((e, i) => {
        const hist = h.league.hist[e.id];
        return { label: e.label || e.id, data: Array.from({ length: maxBins }, (_, b) => ((hist.counts[b] || 0) / hist.n) * 100), backgroundColor: PALETTE[i] + "99" };
      }) },
      options: { scales: { y: { title: { display: true, text: "% of team-weeks" } } } },
    });
  }

  // -------------------------------------------------------------- Brackets
  // Every finished season's championship bracket, rebuilt from the per-game rows (see bracket.js's reconstructSeason).
  function bracketsBySeason() {
    if (state.brackets) return state.brackets;
    const ix = Object.fromEntries(h.games_cols.map((c, i) => [c, i]));
    const out = new Map();
    seasonKeys.forEach((sKey) => {
      const rows = h.games.filter((g) => String(g[ix.season]) === String(sKey));
      const playoffWeeks = rows.filter((g) => g[ix.playoff]).map((g) => g[ix.week]);
      if (!playoffWeeks.length) return; // season still in its regular season
      const reg = Math.min(...playoffWeeks) - 1;
      const r = reconstructSeason(rows.map((g) => ({ week: g[ix.week], team: g[ix.manager], opp: g[ix.opp], pf: g[ix.pf], pa: g[ix.pa] })), reg, Math.max(...playoffWeeks));
      if (r) out.set(String(sKey), r);
    });
    state.brackets = out;
    return out;
  }
  function viewBrackets() {
    const all = bracketsBySeason();
    const seasons = [...all.keys()].reverse();
    if (!seasons.length) return `<div class="card"><h2>Playoff brackets</h2><p class="muted">No completed playoffs in this league's history yet.</p></div>`;
    if (!state.bkSeason || !all.has(state.bkSeason)) state.bkSeason = seasons[0];
    const name = (t) => managers[t];
    const r = all.get(state.bkSeason);
    const recOf = (t) => { const x = r.record.get(t); return x ? rec(x.w, x.l, x.t) : ""; };
    const line = (t, score, won, lost) =>
      `<div class="bk-team${t === (yourManager === null ? -1 : managers.indexOf(yourManager)) ? " you" : ""}${lost ? " dim" : ""}${won ? " bk-win" : ""}"><span class="bk-name">${escapeHtml(name(t))} <span class="muted small">${recOf(t)}</span></span>${score === null ? "" : `<span class="bk-pct${won ? " fav" : ""}">${fmt(score, 1)}</span>`}</div>`;
    const cols = r.rounds.map((rd, i) => {
      const left = r.rounds.length - 1 - i;
      const title = left === 0 ? "Championship" : left === 1 ? "Semifinals" : left === 2 ? "Quarterfinals" : `Round ${i + 1}`;
      const cards = rd.slots.map((sl) => {
        if (sl.bye !== undefined) return `<div class="bk-match bye">${line(sl.bye, null, false, false).replace("</div>", `<span class="bk-pct">bye</span></div>`)}</div>`;
        const g = sl.game;
        return `<div class="bk-match">${line(g.a, g.sa, g.winner === g.a, g.winner === g.b)}${line(g.b, g.sb, g.winner === g.b, g.winner === g.a)}</div>`;
      });
      return { title: `${title} <span class="muted small">Wk ${rd.week}</span>`, cards };
    });
    // Champions by season + a manager leaderboard (titles, title games, playoff trips, playoff game record).
    const champRows = [...all.entries()].reverse().map(([sKey, b]) => {
      const fg = b.rounds[b.rounds.length - 1].slots[0].game;
      const cs = fg.winner === fg.a ? fg.sa : fg.sb, rs = fg.winner === fg.a ? fg.sb : fg.sa;
      return `<tr data-bk-season="${sKey}" class="clickable-row${sKey === state.bkSeason ? " your-team-row" : ""}"><td>${sKey}</td><td>${mgrLabel(name(b.champion))}</td><td>${mgrLabel(name(b.runnerUp))}</td><td>${fmt(cs, 1)}-${fmt(rs, 1)}</td><td>${b.N}</td></tr>`;
    }).join("");
    const lb = new Map();
    const lbRow = (t) => { if (!lb.has(t)) lb.set(t, { titles: 0, finals: 0, trips: 0, w: 0, l: 0 }); return lb.get(t); };
    all.forEach((b) => {
      b.rounds.forEach((rd, i) => {
        rd.slots.forEach((sl) => {
          if (sl.bye !== undefined) { lbRow(sl.bye).trips += i === 0 ? 1 : 0; return; }
          const g = sl.game;
          [g.a, g.b].forEach((t) => { const x = lbRow(t); if (i === 0) x.trips++; if (g.winner === t) x.w++; else x.l++; });
        });
      });
      const fg = b.rounds[b.rounds.length - 1].slots[0].game;
      lbRow(fg.winner).titles++;
      lbRow(fg.winner === fg.a ? fg.b : fg.a).finals++;
      lbRow(fg.winner).finals++;
    });
    const lbRows = [...lb.entries()].sort((a, b) => b[1].titles - a[1].titles || b[1].finals - a[1].finals || b[1].trips - a[1].trips || b[1].w - a[1].w)
      .map(([t, x]) => `<tr${rowClass(name(t))}><td>${mgrLabel(name(t))}</td><td>${x.titles}</td><td>${x.finals}</td><td>${x.trips}</td><td>${x.w}-${x.l}</td></tr>`).join("");
    return `<div class="card">
        <h2>Playoff bracket <span class="muted small">(${state.bkSeason}: ${r.N} teams)</span></h2>
        <div class="select-row"><span class="filter-group"><label class="filter-label">Season</label><select data-bk-select>${seasons.map((y) => `<option ${y === state.bkSeason ? "selected" : ""}>${y}</option>`).join("")}</select></span></div>
        <p class="small muted">Rebuilt from each season's playoff results (records shown are regular-season). Champion: <strong>${escapeHtml(name(r.champion))}</strong>, over ${escapeHtml(name(r.runnerUp))}.</p>
        ${bracketGridHtml(cols)}
      </div>
      <div class="card"><h2>Champions</h2>
        <div class="table-wrap"><table class="path-ladder"><thead><tr><th>Season</th><th>Champion</th><th>Runner-up</th><th>Final score</th><th>Teams</th></tr></thead><tbody>${champRows}</tbody></table></div>
        <p class="small muted">Tap a season to see its bracket.</p></div>
      <div class="card"><h2>Playoff history by manager</h2>
        <div class="table-wrap"><table class="path-ladder"><thead><tr><th>Manager</th><th>Titles</th><th>Title games</th><th>Playoff trips</th><th>Playoff games W-L</th></tr></thead><tbody>${lbRows}</tbody></table></div></div>`;
  }
  function afterBrackets() {
    const sel = container.querySelector("[data-bk-select]");
    if (sel) sel.addEventListener("change", () => { state.bkSeason = sel.value; render(); });
    container.querySelectorAll("[data-bk-season]").forEach((tr) => tr.addEventListener("click", () => { state.bkSeason = tr.dataset.bkSeason; render(); }));
  }

  const VIEW_FNS = {
    brackets: [viewBrackets, afterBrackets],
    alltime: [viewAllTime, afterAllTime], wc: [viewWc, afterWc], power: [viewPower, afterPower],
    sched: [viewSched, afterSched], mer: [viewMer, afterMer], pos: [viewPos, afterPos], league: [viewLeague, afterLeague],
  };

  function render() {
    destroyCharts();
    const [view, after] = VIEW_FNS[state.view];
    const scopeSel = SCOPED.has(state.view)
      ? `<span class="filter-group"><label class="filter-label">Season</label><select data-scope><option value="${ALL}" ${state.scope === ALL ? "selected" : ""}>All seasons</option>${seasonKeys.slice().reverse().map((s) => `<option ${s === state.scope ? "selected" : ""}>${s}</option>`).join("")}</select></span>`
      : "";
    container.innerHTML = `<div class="history-tabs">
      ${VIEW_LIST.map(([k, label]) => `<button type="button" class="${k === state.view ? "active" : ""}" data-hview="${k}">${label}</button>`).join("")}
      ${scopeSel ? `<span class="history-scope">${scopeSel}</span>` : ""}</div>${view()}`;
    container.querySelectorAll("[data-hview]").forEach((b) => b.addEventListener("click", () => { state.view = b.dataset.hview; render(); }));
    const scope = container.querySelector("[data-scope]");
    if (scope) scope.addEventListener("change", () => { state.scope = scope.value; render(); });
    container.querySelectorAll("[data-focus]").forEach((s) => s.addEventListener("change", () => { state.focus = s.value; render(); }));
    container.querySelectorAll("[data-at-sort]").forEach((el) =>
      el.addEventListener("click", () => {
        const key = el.dataset.atSort;
        const cur = state.atSort;
        // First click: best-first (descending, or A-Z for the name); click again to flip.
        state.atSort = cur && cur.key === key ? { key, dir: -cur.dir } : { key, dir: key === "manager" ? 1 : -1 };
        render();
      })
    );
    [["[data-at-from]", "atFrom"], ["[data-at-to]", "atTo"]].forEach(([sel, key]) => {
      const el = container.querySelector(sel);
      if (el) el.addEventListener("change", () => { state[key] = Number(el.value); render(); });
    });
    const po = container.querySelector("[data-playoffs]");
    if (po) po.addEventListener("change", () => { state.playoffs = po.checked; render(); });
    const wcp = container.querySelector("[data-wc-points]");
    if (wcp) wcp.addEventListener("change", () => { state.wcPoints = Number(wcp.value) || 0; render(); });
    after();
  }
  render();
}
