// Scenarios view, "Cards" layout: per team, the shortest sets of results that clinch (or eliminate) it, one box per
// route. Same outcome table as the Table layout (see scenarios.js) - only the presentation differs.

import { fmt, escapeHtml } from "./state.js";
import { stats, teamStatus, pctText, statusChipHtml } from "./scenarios.js";

const EPS = 1e-9;
const SHOWN_ROUTES = 4;
const SHORT_STATUS = { "Controls own destiny": "In control", "Clinched division": "Clinched div" }; // phone-width cards
const IMPOSSIBLE = 255;     // a result/points combination that can't happen
const SURE = 0.99;          // points comparisons this lopsided are taken as given, not listed
const MAX_VARS = 14;        // open games + close points comparisons the route search will take on
const SAMPLES = 20000;      // simulated weeks behind each margin route's chance

// ---------- pure core ----------

// Every minimal set of still-open results that guarantees the goal. `need` (0-100) is the PF lock threshold, used
// both ways: points-for odds that good count as in, odds as bad (100 - need or less) count as out.
//   goal "clinch": the metric is at least `need` in every outcome matching the set
//   goal "elim":   the metric is at most 100 - need in every matching outcome
// Returns [{lits: [{g, bit}], min, max}] - bit 1 = game g's home side wins; min/max = the worst/best value (0-1)
// over the matching outcomes, strictly between 0 and 1 where a points-for tiebreak is still part of it.
export function findRoutes(sc, metric, teamId, goal, need = 100) {
  const t = sc.tIdx.get(teamId), arr = sc.A[metric];
  const live = [];
  let decided = 0;
  sc.games.forEach((g, i) => {
    if (g.p > EPS && g.p < 1 - EPS) live.push(i);
    else if (g.p >= 1 - EPS) decided |= 1 << i;
  });
  // Cubes over the open games, base 3: digit 0 = away wins, 1 = home wins, 2 = either. A cube with a free digit is
  // the union of its two children, both of which have smaller indexes.
  const pow = live.map((_, k) => 3 ** k);
  const size = 3 ** live.length;
  const lo = new Uint8Array(size), hi = new Uint8Array(size);
  const digits = new Array(live.length).fill(0);
  for (let c = 0; c < size; c++) {
    const free = digits.indexOf(2);
    if (free === -1) {
      let o = decided;
      for (let k = 0; k < live.length; k++) if (digits[k] === 1) o |= 1 << live[k];
      const v = arr[o * sc.T + t];
      lo[c] = v;
      hi[c] = v === IMPOSSIBLE ? 0 : v;
    } else {
      const a = c - 2 * pow[free], b = c - pow[free];
      lo[c] = Math.min(lo[a], lo[b]);
      hi[c] = Math.max(hi[a], hi[b]);
    }
    for (let k = 0; k < live.length; k++) {
      if (digits[k] < 2) { digits[k]++; break; }
      digits[k] = 0;
    }
  }
  // lo stays IMPOSSIBLE only when nothing in the cube can happen.
  const ok = goal === "elim" ? (c) => lo[c] !== IMPOSSIBLE && hi[c] <= 100 - need : (c) => lo[c] !== IMPOSSIBLE && lo[c] >= need;
  const routes = [];
  for (let c = 0; c < size; c++) {
    if (!ok(c)) continue;
    const lits = [];
    let minimal = true;
    for (let k = 0; k < live.length && minimal; k++) {
      const d = Math.floor(c / pow[k]) % 3;
      if (d === 2) continue;
      if (ok(c + (2 - d) * pow[k])) minimal = false; // that result isn't needed
      else lits.push({ g: live[k], bit: d });
    }
    if (minimal) routes.push({ lits, min: lo[c] / 100, max: hi[c] / 100 });
  }
  return dropCovered(sc, arr, t, routes);
}

// Some combinations can't happen (an opponent can't outscore you by 30 in a game you win), so one route can say
// nothing another doesn't: "Ross outscores them by 29.65+" next to "Loss vs Ross". Keeps only routes whose possible
// outcomes aren't all inside another's, preferring the one worded with game results over points margins.
function dropCovered(sc, arr, t, routes) {
  const possible = [];
  let anyImpossible = false;
  for (let o = 0; o < sc.N; o++) {
    if (arr[o * sc.T + t] === IMPOSSIBLE) anyImpossible = true;
    else possible.push(o);
  }
  if (!anyImpossible) return routes; // minimal routes can't cover one another then
  const margins = (r) => r.lits.filter((l) => sc.games[l.g].rival !== undefined).length;
  const ranked = routes
    .map((r) => ({ r, covers: possible.filter((o) => r.lits.every((l) => ((o >> l.g) & 1) === l.bit)) }))
    .sort((a, b) => b.covers.length - a.covers.length || margins(a.r) - margins(b.r) || a.r.lits.length - b.r.lits.length);
  const kept = [];
  ranked.forEach((x) => {
    const set = new Set(x.covers);
    if (!kept.some((k) => x.covers.every((o) => k.set.has(o)))) kept.push({ ...x, set });
  });
  return kept.map((k) => k.r);
}

function choose(items, k) {
  if (k === 0) return [[]];
  if (items.length < k) return [];
  const [first, ...rest] = items;
  return [...choose(rest, k - 1).map((c) => [first, ...c]), ...choose(rest, k)];
}

function binomial(n, k) {
  let out = 1;
  for (let i = 1; i <= k; i++) out = (out * (n - k + i)) / i;
  return Math.round(out);
}

const litKey = (l) => `${l.g}:${l.bit}`;
const fromKey = (key) => {
  const [g, bit] = key.split(":").map(Number);
  return { g, bit };
};

// Folds routes that differ only in "which k of these results" into one {all, any: {k, pool}} entry, biggest fold
// first. Routes that don't fit a pattern stay as {all, any: null}. Each entry keeps its member routes.
export function compressRoutes(routes) {
  let left = routes.map((r) => ({ ...r, keys: r.lits.map(litKey) }));
  const out = [];
  for (;;) {
    let best = null;
    const longest = Math.max(0, ...left.map((r) => r.keys.length));
    for (let k = 1; k <= longest; k++) {
      const groups = new Map();
      left.forEach((r) => {
        if (r.keys.length < k) return;
        choose(r.keys, r.keys.length - k).forEach((core) => {
          const id = `${r.keys.length}|${core.join(",")}`;
          if (!groups.has(id)) groups.set(id, { core, members: [], pool: new Set() });
          const group = groups.get(id);
          group.members.push(r);
          r.keys.filter((key) => !core.includes(key)).forEach((key) => group.pool.add(key));
        });
      });
      groups.forEach((group) => {
        const n = group.members.length;
        if (n < 2 || group.pool.size <= k || n !== binomial(group.pool.size, k)) return;
        if (!best || n > best.members.length) best = { ...group, k };
      });
    }
    if (!best) break;
    out.push({ all: best.core.map(fromKey), any: { k: best.k, pool: [...best.pool].map(fromKey) }, members: best.members });
    left = left.filter((r) => !best.members.includes(r));
  }
  left.forEach((r) => out.push({ all: r.lits, any: null, members: [r] }));
  return out;
}

// Chance that at least one of these routes happens, and the weakest points-for odds among them.
function scoreEntry(sc, entry) {
  let total = 0, hit = 0;
  for (let o = 0; o < sc.N; o++) {
    const w = sc.W[o];
    if (w <= EPS) continue;
    total += w;
    if (entry.members.some((r) => r.lits.every((l) => ((o >> l.g) & 1) === l.bit))) hit += w;
  }
  return { ...entry, p: total ? hit / total : 0, min: Math.min(...entry.members.map((r) => r.min)), max: Math.max(...entry.members.map((r) => r.max)) };
}

export function routeList(sc, metric, teamId, goal, need) {
  return compressRoutes(findRoutes(sc, metric, teamId, goal, need)).map((e) => scoreEntry(sc, e)).sort((a, b) => b.p - a.p);
}

// Chance the results alone don't settle it: neither a clinch nor out at this threshold.
export function unsettledChance(sc, metric, teamId, need) {
  const t = sc.tIdx.get(teamId), arr = sc.A[metric];
  let total = 0, open = 0;
  for (let o = 0; o < sc.N; o++) {
    const w = sc.W[o];
    if (w <= EPS) continue;
    total += w;
    const v = arr[o * sc.T + t];
    if (v > 100 - need && v < need) open += w;
  }
  return total ? open / total : 0;
}

// ---------- points margins (one week left) ----------

// Seeds for one finished season: team indexes in seed order. Mirrors engine/scenarios.py's _seed_season.
export function seedSeason(rules, divisions, wins, pf, pa) {
  const stat = { wins, points_for: pf, points_against: pa };
  const by = (order) => (a, b) => {
    for (const c of order) {
      const d = stat[c] ? stat[c][b] - stat[c][a] : 0;
      if (d) return d;
    }
    return a - b;
  };
  const divOrder = rules.division_order;
  const everyone = divisions.map((_, i) => i);
  const winners = [...new Set(divisions)].sort((a, b) => a - b).map((d) => everyone.filter((i) => divisions[i] === d).sort(by(divOrder))[0]).sort(by(divOrder));
  const taken = new Set(), seeds = [];
  for (const rule of rules.seeds) {
    while (winners.length && taken.has(winners[0])) winners.shift();
    let pick;
    if (rule.division_priority && winners.length) pick = winners.shift();
    else {
      const pool = everyone.filter((i) => !taken.has(i));
      if (!pool.length) break;
      pick = pool.sort(by(rule.order.length ? rule.order : divOrder))[0];
    }
    seeds.push(pick);
    taken.add(pick);
  }
  return seeds;
}

function normalCdf(x) {
  const t = 1 / (1 + 0.2316419 * Math.abs(x));
  const tail = 0.3989423 * Math.exp((-x * x) / 2) * t * (0.3193815 + t * (-0.3565638 + t * (1.781478 + t * (-1.821256 + t * 1.330274))));
  return x > 0 ? 1 - tail : tail;
}

function seededRandom(seed) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

// An outcome table for one team in which, besides the games, each close points-for race is its own yes/no variable
// ("does this team finish ahead of that rival?"), so the route search can name them. Returns something findRoutes /
// compressRoutes read like `sc`, with the extra variables appended to `games` as {rival, gap, p}; null when it can't
// be built (older data, two weeks left, or too many close races).
export function marginModel(sc, metric, teamId) {
  if (!sc.teams || !sc.seeding || sc.weeks.length !== 1) return null;
  const t = sc.tIdx.get(teamId), me = sc.teams[t], G = sc.games.length;
  const races = sc.teams.map((r, i) => {
    const gap = r.pf - me.pf; // this team finishes ahead when it outscores the rival by more than gap
    const sd = Math.hypot(me.sd, r.sd);
    const p = sd > 0 ? 1 - normalCdf((gap - (me.mean - r.mean)) / sd) : Number(me.mean - r.mean > gap);
    return { i, gap, p };
  }).filter((r) => r.i !== t);
  const close = races.filter((r) => r.p > 1 - SURE && r.p < SURE);
  const live = [];
  let decided = 0;
  sc.games.forEach((g, i) => {
    if (g.p > EPS && g.p < 1 - EPS) live.push(i);
    else if (g.p >= 1 - EPS) decided |= 1 << i;
  });
  if (live.length + close.length > MAX_VARS) return null;

  const V = G + close.length, N = 1 << V;
  const A = new Uint8Array(N).fill(IMPOSSIBLE);
  const home = sc.games.map((g) => sc.tIdx.get(g.home)), away = sc.games.map((g) => sc.tIdx.get(g.away));
  const divisions = sc.teams.map((x) => x.division), pa = sc.teams.map((x) => x.pa);
  // Stand-in points that only carry order: ahead of or behind this team, then by expected finish.
  const standIn = (i, behind) => (behind ? -1000 : 1000) + (sc.teams[i].pf + sc.teams[i].mean) / 1000;
  const pf = sc.teams.map(() => 0); // this team stays at 0
  races.forEach((r) => (pf[r.i] = standIn(r.i, r.p >= SURE)));
  const opp = new Map(); // rival index -> {g, win}: the game this team plays against that rival
  live.forEach((g) => {
    if (home[g] === t) opp.set(away[g], { g, win: 1 });
    else if (away[g] === t) opp.set(home[g], { g, win: 0 });
  });
  for (let m = 0; m < 1 << live.length; m++) {
    let o = decided;
    live.forEach((g, k) => { if ((m >> k) & 1) o |= 1 << g; });
    const wins = sc.teams.map((x) => x.wins);
    for (let g = 0; g < G; g++) wins[(o >> g) & 1 ? home[g] : away[g]] += 1;
    for (let c = 0; c < 1 << close.length; c++) {
      let possible = true;
      close.forEach((r, k) => {
        const ahead = (c >> k) & 1;
        pf[r.i] = standIn(r.i, ahead);
        const head = opp.get(r.i);
        if (!head) return;
        const won = ((o >> head.g) & 1) === head.win;
        if ((won && r.gap < 0 && !ahead) || (!won && r.gap >= 0 && ahead)) possible = false;
      });
      if (!possible) continue;
      const at = seedSeason(sc.seeding, divisions, wins, pf, pa).indexOf(t);
      A[o | (c << G)] = at >= 0 && (metric !== "bye" || at < sc.byeSeeds) ? 100 : 0;
    }
  }

  // How often each combination happens: pick the winners at the games' odds, then draw scores that agree with them.
  const rand = seededRandom(2026 + t);
  const normal = () => Math.sqrt(-2 * Math.log(rand() || 1e-12)) * Math.cos(2 * Math.PI * rand());
  const draw = (i) => sc.teams[i].mean + sc.teams[i].sd * normal();
  const W = new Float64Array(N), score = new Array(sc.teams.length).fill(0);
  for (let s = 0; s < SAMPLES; s++) {
    let o = 0;
    for (let g = 0; g < G; g++) {
      const homeWins = rand() < sc.games[g].p;
      for (let tries = 0; tries < 50; tries++) {
        score[home[g]] = draw(home[g]);
        score[away[g]] = draw(away[g]);
        if (score[home[g]] > score[away[g]] === homeWins) break;
      }
      if (homeWins) o |= 1 << g;
    }
    close.forEach((r, k) => { if (score[t] - score[r.i] > r.gap) o |= 1 << (G + k); });
    W[o] += 1 / SAMPLES;
  }
  const games = [...sc.games, ...close.map((r) => ({ rival: sc.teamIds[r.i], gap: r.gap, p: r.p }))];
  return { T: 1, G: V, N, games, W, A: { [metric]: A }, tIdx: new Map([[teamId, 0]]), weeks: sc.weeks };
}

// ---------- rendering ----------

export function cardsHtml(sc, { order, name, standingOf, yourTeamId, lock }) {
  const need = Math.round(lock * 100);
  const twoWeeks = sc.weeks.length > 1;

  const marginHtml = (g, bit) => {
    const rival = `<strong>${name(g.rival)}</strong>`;
    const odds = ` <span class="muted small">(${pctText(bit ? g.p : 1 - g.p)})</span>`;
    const pts = (v) => fmt(v, 2);
    if (g.gap >= 0) return `${bit ? "Outscore" : "Doesn't outscore"} ${rival} by ${pts(g.gap + 0.01)}+${odds}`;
    return bit ? `Stay within ${pts(-g.gap - 0.01)} of ${rival}${odds}` : `${rival} outscores them by ${pts(0.01 - g.gap)}+${odds}`;
  };

  const litHtml = (teamId, l, model) => {
    const g = model.games[l.g];
    if (g.rival !== undefined) return marginHtml(g, l.bit);
    const winner = l.bit ? g.home : g.away, loser = l.bit ? g.away : g.home;
    const wk = twoWeeks ? ` <span class="muted small">(Wk ${g.week})</span>` : "";
    if (winner === teamId) return `<strong class="scn-good">Win</strong> <span class="muted small">vs ${name(loser)}</span>${wk}`;
    if (loser === teamId) return `<strong class="scn-bad">Loss</strong> <span class="muted small">vs ${name(winner)}</span>${wk}`;
    return `<strong>${name(winner)}</strong> beats ${name(loser)}${wk}`;
  };
  const involves = (teamId, l, model) => model.games[l.g].home === teamId || model.games[l.g].away === teamId;

  const routeHtml = (teamId, entry, goal, model) => {
    const sorted = (lits) => lits.slice().sort((a, b) => Number(involves(teamId, b, model)) - Number(involves(teamId, a, model)) || a.g - b.g);
    const parts = sorted(entry.all).map((l) => litHtml(teamId, l, model));
    if (entry.any) {
      parts.push(`<span class="scn-any">${entry.any.k === 1 ? "any one of" : `any ${entry.any.k} of`}:</span><ul class="scn-pool">${sorted(entry.any.pool).map((l) => `<li>${litHtml(teamId, l, model)}</li>`).join("")}</ul>`);
    }
    // The points-for part, when the results alone don't finish the job.
    const odds = goal === "clinch" ? (entry.min < 1 ? entry.min : null) : entry.max > 0 ? 1 - entry.max : null;
    if (odds !== null) {
      if (!parts.length) parts.push(`<span class="scn-any">any results</span>`);
      parts.push(`<span class="scn-any">${goal === "clinch" ? "wins" : "loses"} the points tiebreak</span> <span class="muted small">(at least ${fmt(odds * 100, 0)}% likely)</span>`);
    }
    // Margin routes with nothing left to list: only a points swing too unlikely to name could change it.
    if (!parts.length) parts.push(`<span class="scn-any">any result</span> <span class="muted small">(short of a points swing under 1% likely)</span>`);
    return `<div class="scn-route"><div>${parts.map((part, i) => `<div>${i ? `<span class="scn-plus">+</span> ` : ""}${part}</div>`).join("")}</div><span class="scn-route-p" title="Chance this route happens">${entry.p > 0 ? pctText(entry.p) : "&lt;1%"}</span></div>`;
  };

  const sectionHtml = (teamId, title, cls, entries, goal, model) => {
    if (!entries.length) return "";
    const join = (list) => list.map((e) => routeHtml(teamId, e, goal, model)).join(`<div class="scn-or">OR</div>`);
    const more = entries.slice(SHOWN_ROUTES);
    return `<div class="scn-sect"><div class="scn-sect-title ${cls}">${title}</div>${join(entries.slice(0, SHOWN_ROUTES))}
      ${more.length ? `<details class="scn-more"><summary>+${more.length} more way${more.length === 1 ? "" : "s"}</summary><div class="scn-or">OR</div>${join(more)}</details>` : ""}</div>`;
  };

  const byeOpen = (teamId, status) => {
    const bye = stats(sc, "bye", teamId, null);
    return Boolean(sc.byeSeeds && status.key !== "out" && bye && bye.max > 0 && bye.min < 1);
  };

  const bodyHtml = (teamId, status) => {
    const parts = [];
    if (status.key !== "clinched" && status.key !== "out") {
      // With margins every route is spelled out; otherwise points-for stays a stated chance at the lock threshold.
      const margins = marginModel(sc, "in", teamId);
      const model = margins || sc, bar = margins ? 100 : need;
      const clinch = routeList(model, "in", teamId, "clinch", bar);
      parts.push(clinch.length
        ? sectionHtml(teamId, "&#10003; Clinches a playoff spot with", "scn-good", clinch, "clinch", model)
        : `<p class="muted small">No set of results locks in a spot on its own.</p>`);
      parts.push(sectionHtml(teamId, "&#10007; Eliminated with", "scn-bad", routeList(model, "in", teamId, "elim", bar), "elim", model));
      const open = margins ? 0 : unsettledChance(sc, "in", teamId, need);
      if (open > EPS) parts.push(`<p class="muted small">${clinch.length ? "Otherwise it" : "It"} comes down to points scored (${pctText(open)} of the time).</p>`);
    }
    if (byeOpen(teamId, status)) {
      const margins = marginModel(sc, "bye", teamId);
      const model = margins || sc;
      parts.push(sectionHtml(teamId, "&#9733; Clinches a bye with", "scn-bye", routeList(model, "bye", teamId, "clinch", margins ? 100 : need), "clinch", model));
    }
    return parts.join("");
  };

  const sorted = order.slice().sort((a, b) => Number(b === yourTeamId) - Number(a === yourTeamId));
  const statusOf = new Map(order.map((id) => [id, teamStatus(sc, id, lock)]));
  const note = sc.teams && !twoWeeks ? `<p class="muted small">Point margins are for Week ${sc.weeks[0]} scores. The percentage after one is its chance on this week's projections; races under 1% to go the other way are left out.</p>` : "";
  // A card's routes are worked out when it is first opened.
  const wire = (root) => root.querySelectorAll("details[data-team-card]").forEach((card) => {
    const fill = () => {
      const body = card.querySelector(".scn-card-body");
      if (!card.open || body.innerHTML) return;
      const id = Number(card.dataset.teamCard);
      body.innerHTML = bodyHtml(id, statusOf.get(id));
    };
    card.addEventListener("toggle", fill);
    fill();
  });
  const html = `${note}<div class="scn-cards">${sorted.map((id) => {
    const s = standingOf.get(id);
    const status = statusOf.get(id);
    const inS = stats(sc, "in", id, null);
    const head = `<span class="scn-card-name">${name(id)}</span>
      <span class="muted small scn-card-record">${s ? `${s.wins}-${s.losses}${s.ties ? "-" + s.ties : ""} &middot; <span class="scn-wide">${escapeHtml(fmt(s.points_for, 1))} PF</span><span class="scn-narrow">${escapeHtml(fmt(s.points_for, 0))}</span>` : ""}</span>
      <span class="scn-card-right">${status.key === "clinched" || status.key === "out" ? "" : `<strong>${inS ? pctText(inS.p) : "–"}</strong> `}<span class="scn-wide">${statusChipHtml(status, lock)}</span><span class="scn-narrow">${statusChipHtml({ ...status, label: SHORT_STATUS[status.label] || status.label }, lock)}</span></span>`;
    const hasBody = (status.key !== "clinched" && status.key !== "out") || byeOpen(id, status);
    const cls = `scn-card${id === yourTeamId ? " scn-card-yours" : ""}`;
    return hasBody
      ? `<details class="${cls}" data-team-card="${id}"${id === yourTeamId ? " open" : ""}><summary class="scn-card-head">${head}</summary><div class="scn-card-body"></div></details>`
      : `<div class="${cls}"><div class="scn-card-head scn-card-flat">${head}</div></div>`;
  }).join("")}</div>`;
  return { html, wire };
}
