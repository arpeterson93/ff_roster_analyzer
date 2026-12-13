// Playoff Paths - the Standings page's "Paths" view. Reads sim_paths.json
// (engine.standings.encode_paths): for every one of the playoff sim's
// iterations, who won each remaining game and what seed each team finished
// with. Everything here is just filtering those iterations ("sims where Team X
// beats Team Y in Wk 10") and counting, so no sim is re-run in the browser.

import { fmt, escapeHtml, getYourTeam } from "./state.js";
import { colorForRatio, teamLabel } from "./colors.js";
import { currentWeekTotal } from "./schedule.js";

// ---------- pure core (no DOM; exercised directly by the node smoke test) ----------

function b64ToBytes(b64) {
  const bin = atob(b64);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}

// Decoded sims: games[g].homeWon[i] = 1 if the home side won game g in sim i;
// seeds.get(teamId)[i] = that team's seed in sim i (0 = missed the playoffs);
// wins2.get(teamId)[i] = final wins x2 (so a tie's half-win stays an integer),
// rebuilt from the current record plus the game results.
export function decodePaths(raw) {
  if (!raw || !raw.games || !raw.seeds || !raw.iterations) return null;
  const n = raw.iterations;
  const games = raw.games.map((g) => {
    const bytes = b64ToBytes(g.bits);
    const homeWon = new Uint8Array(n);
    for (let i = 0; i < n; i++) homeWon[i] = (bytes[i >> 3] >> (7 - (i & 7))) & 1;
    return { week: g.week, home: g.home, away: g.away, homeWon };
  });
  const seeds = new Map();
  raw.team_ids.forEach((tid) => seeds.set(tid, b64ToBytes(raw.seeds[String(tid)])));
  const wins2 = new Map();
  raw.team_ids.forEach((tid, k) => wins2.set(tid, new Uint16Array(n).fill(Math.round(raw.base_wins[k] * 2))));
  games.forEach((g) => {
    const h = wins2.get(g.home), a = wins2.get(g.away);
    for (let i = 0; i < n; i++) {
      if (g.homeWon[i]) h[i] += 2;
      else a[i] += 2;
    }
  });
  // Final points scored per sim (tenths, little-endian uint16) - only present in newer builds.
  let pf = null, basePf = null;
  if (raw.pf) {
    pf = new Map();
    raw.team_ids.forEach((tid) => {
      const b = b64ToBytes(raw.pf[String(tid)]);
      const arr = new Float32Array(n);
      for (let i = 0; i < n; i++) arr[i] = (b[2 * i] | (b[2 * i + 1] << 8)) / 10;
      pf.set(tid, arr);
    });
    basePf = new Map(raw.team_ids.map((tid, k) => [tid, raw.base_pf[k]]));
  }
  // The last seed is decided by points scored (not record) when its first tiebreak is points_for.
  const pfDecidesLast = !!(pf && raw.last_seed_tiebreak && raw.last_seed_tiebreak[0] === "points_for");
  return { n, games, seeds, wins2, pf, basePf, pfDecidesLast, teamIds: raw.team_ids, playoffCount: raw.playoff_team_count, byeSeeds: raw.bye_seeds };
}

// picks: Map gameIndex -> "home" | "away". Returns {mask, count} of the sims
// consistent with every pick except `exceptGame` (so a picked game can still
// show what its own other side would have meant).
export function conditionMask(sim, picks, exceptGame = -1) {
  // sim.base (optional) is a pre-filter, e.g. the points-for scenario, that every pick narrows further.
  const mask = sim.base ? Uint8Array.from(sim.base) : new Uint8Array(sim.n).fill(1);
  picks.forEach((side, g) => {
    if (g === exceptGame) return;
    const want = side === "home" ? 1 : 0;
    const hw = sim.games[g].homeWon;
    for (let i = 0; i < sim.n; i++) if (hw[i] !== want) mask[i] = 0;
  });
  let count = 0;
  for (let i = 0; i < sim.n; i++) count += mask[i];
  return { mask, count };
}

// Plain win probability for a game's home side: share of ALL sims it won
// (ignores picks, so it stays the pre-scenario number).
export function homeWinProb(sim, gi) {
  const hw = sim.games[gi].homeWon;
  let c = 0;
  for (let i = 0; i < sim.n; i++) c += hw[i];
  return sim.n ? c / sim.n : null;
}

// Seed distribution (index 0 = out) plus playoff/bye odds for one team over a mask.
export function teamOdds(sim, teamId, mask) {
  const seeds = sim.seeds.get(teamId);
  const dist = new Array(sim.playoffCount + 1).fill(0);
  let count = 0;
  for (let i = 0; i < sim.n; i++) {
    if (!mask[i]) continue;
    count++;
    dist[seeds[i]]++;
  }
  if (!count) return { count: 0, playoff: null, bye: null, dist: dist.map(() => 0) };
  let bye = 0;
  for (let s = 1; s <= sim.byeSeeds; s++) bye += dist[s];
  return { count, playoff: 1 - dist[0] / count, bye: bye / count, dist: dist.map((c) => c / count) };
}

// Metric of one team given each side of one game, over a mask. {home, away}
// are each null when no remaining sim has that side winning.
export function gameSplit(sim, teamId, gameIdx, mask, metric) {
  const g = sim.games[gameIdx];
  const seeds = sim.seeds.get(teamId);
  const c = [0, 0], hit = [0, 0];
  for (let i = 0; i < sim.n; i++) {
    if (!mask[i]) continue;
    const side = g.homeWon[i];
    c[side]++;
    const s = seeds[i];
    if (metric === "bye" ? s >= 1 && s <= sim.byeSeeds : s > 0) hit[side]++;
  }
  const total = c[0] + c[1];
  return {
    home: c[1] ? hit[1] / c[1] : null,
    away: c[0] ? hit[0] / c[0] : null,
    homeWinPct: total ? c[1] / total : null,
    nHome: c[1],
    nAway: c[0],
  };
}

// ---- leverage ----
// A result is "must" when NOT getting it leaves odds at/below max(10%, half
// of the current odds) and it is a big swing; "big" is a 15+ pt swing; "minor"
// 1-15 pt; "flat" under 1 pt. A side backed by fewer than MIN_SIMS sims is
// never labeled (too noisy to claim "you need this").
export const MUST_ABS = 0.10, MUST_REL = 0.5, BIG_SWING = 0.15, MIN_SIMS = 30;

export function classifyResult(withIt, without, baseline, nWith, nWithout) {
  if (withIt === null || without === null || nWith < MIN_SIMS || nWithout < MIN_SIMS) return "flat";
  const swing = withIt - without;
  if (swing < 0.01) return "flat";
  if (swing >= BIG_SWING && without <= Math.max(MUST_ABS, MUST_REL * (baseline ?? 0))) return "must";
  return swing >= BIG_SWING ? "big" : "minor";
}

// One row per remaining game for `teamId` under `picks`: odds if each side
// wins, the side to root for (`best`), and its tier. A picked game is scored
// against the OTHER picks only, so its alternative stays readable.
export function leverageRows(sim, teamId, picks, metric) {
  const { mask, count } = conditionMask(sim, picks);
  const o = teamOdds(sim, teamId, mask);
  const baseline = metric === "bye" ? o.bye : o.playoff;
  const rows = sim.games.map((g, gi) => {
    const picked = picks.get(gi) || null;
    const m = picked ? conditionMask(sim, picks, gi).mask : mask;
    const sp = gameSplit(sim, teamId, gi, m, metric);
    // A side that almost never happens (a 0%-to-win team "winning") leaves a handful of sims,
    // so its odds are noise - e.g. 1 sim where you missed reads as "0%" and a fake 78-pt swing.
    // Treat it as unavailable rather than showing/ranking a number we can't back.
    if (sp.nHome < MIN_SIMS) sp.home = null;
    if (sp.nAway < MIN_SIMS) sp.away = null;
    const both = sp.home !== null && sp.away !== null;
    const swing = both ? Math.abs(sp.home - sp.away) : 0;
    const best = both && swing >= 0.01 ? (sp.home > sp.away ? "home" : "away") : null;
    let tier = "flat", bestOdds = null, worstOdds = null;
    if (best) {
      const other = best === "home" ? "away" : "home";
      bestOdds = sp[best];
      worstOdds = sp[other];
      tier = classifyResult(bestOdds, worstOdds, baseline, best === "home" ? sp.nHome : sp.nAway, other === "home" ? sp.nHome : sp.nAway);
    }
    return { gi, g, picked, sp, swing, best, tier, bestOdds, worstOdds, own: g.home === teamId || g.away === teamId };
  });
  return { rows, baseline, count, odds: o };
}

// Must-have results (for the strip), biggest loss-if-missed first, unpicked games only.
export function mustHaves(rows) {
  return rows.filter((r) => r.tier === "must" && !r.picked).sort((a, b) => a.worstOdds - b.worstOdds);
}

// "If you slip" branches: for each of the team's own unpicked games, assume it
// LOSES, and list what is still a must-have afterwards. Skipped when that
// branch leaves under MIN_BRANCH_SIMS sims or barely moves the odds.
export const MIN_BRANCH_SIMS = 100;
export function slipBranches(sim, teamId, picks, metric, baseline) {
  const out = [];
  sim.games.forEach((g, gi) => {
    if (picks.has(gi) || (g.home !== teamId && g.away !== teamId)) return;
    const lossSide = g.home === teamId ? "away" : "home";
    const p2 = new Map(picks).set(gi, lossSide);
    const { count } = conditionMask(sim, p2);
    if (count < MIN_BRANCH_SIMS) return;
    const lv = leverageRows(sim, teamId, p2, metric);
    if (baseline - lv.baseline < 0.05) return;
    out.push({ gi, g, odds: lv.baseline, count, needs: mustHaves(lv.rows).slice(0, 4) });
  });
  return out.sort((a, b) => a.g.week - b.g.week);
}

// Final-win-total ladder for one team over a mask: [{wins, share, playoff, bye, dist}].
export function winsLadder(sim, teamId, mask) {
  const seeds = sim.seeds.get(teamId), w2 = sim.wins2.get(teamId);
  const buckets = new Map();
  let total = 0;
  for (let i = 0; i < sim.n; i++) {
    if (!mask[i]) continue;
    total++;
    let b = buckets.get(w2[i]);
    if (!b) buckets.set(w2[i], (b = { n: 0, dist: new Array(sim.playoffCount + 1).fill(0) }));
    b.n++;
    b.dist[seeds[i]]++;
  }
  return [...buckets.entries()]
    .sort((a, b) => a[0] - b[0])
    .map(([w2v, b]) => {
      let bye = 0;
      for (let s = 1; s <= sim.byeSeeds; s++) bye += b.dist[s];
      return { wins: w2v / 2, n: b.n, share: b.n / total, playoff: 1 - b.dist[0] / b.n, bye: bye / b.n, dist: b.dist.map((c) => c / b.n) };
    });
}

// ---- points-for scenarios ----
// A team's average score over its remaining games in each sim (final PF minus
// what it has now, per game left). Null when the build has no PF or no games left.
export function restAvgPf(sim, teamId) {
  if (!sim.pf) return null;
  const games = sim.games.filter((g) => g.home === teamId || g.away === teamId).length;
  if (!games) return null;
  const pf = sim.pf.get(teamId), base = sim.basePf.get(teamId);
  const avg = new Float32Array(sim.n);
  for (let i = 0; i < sim.n; i++) avg[i] = (pf[i] - base) / games;
  return { avg, games };
}

// Mask of sims where `teamId` averages at least / at most `thr` points a game from here on.
export function pfFilterMask(sim, teamId, mode, thr) {
  const r = restAvgPf(sim, teamId);
  if (!r || (mode !== "atleast" && mode !== "atmost") || !Number.isFinite(thr)) return null;
  const mask = new Uint8Array(sim.n);
  for (let i = 0; i < sim.n; i++) mask[i] = mode === "atleast" ? (r.avg[i] >= thr ? 1 : 0) : (r.avg[i] <= thr ? 1 : 0);
  return mask;
}

// Playoff/bye odds by rest-of-season scoring average, in `step`-point buckets, over a mask.
export function pfAvgLadder(sim, teamId, mask, step = 5) {
  const r = restAvgPf(sim, teamId);
  if (!r) return [];
  const seeds = sim.seeds.get(teamId);
  const buckets = new Map();
  let total = 0;
  for (let i = 0; i < sim.n; i++) {
    if (!mask[i]) continue;
    total++;
    const lo = Math.floor(r.avg[i] / step) * step;
    let b = buckets.get(lo);
    if (!b) buckets.set(lo, (b = { n: 0, dist: new Array(sim.playoffCount + 1).fill(0) }));
    b.n++;
    b.dist[seeds[i]]++;
  }
  return [...buckets.entries()]
    .sort((a, b) => a[0] - b[0])
    .map(([lo, b]) => {
      let bye = 0;
      for (let s = 1; s <= sim.byeSeeds; s++) bye += b.dist[s];
      return { lo, hi: lo + step, n: b.n, share: b.n / total, playoff: 1 - b.dist[0] / b.n, bye: bye / b.n, dist: b.dist.map((c) => c / b.n) };
    });
}

// Median rest-of-season average over a mask (null if nothing matches).
export function pfAvgMedian(sim, teamId, mask) {
  const r = restAvgPf(sim, teamId);
  if (!r) return null;
  const v = [];
  for (let i = 0; i < sim.n; i++) if (mask[i]) v.push(r.avg[i]);
  return v.length ? summarize(v).p50 : null;
}

// The points-for race for the LAST seed. Where that seed goes to the most
// points scored among everyone outside the other seeds, the bar a team must
// clear is different in every sim (it depends on who ends up in seeds 1..N-1).
// For each sim where `teamId` finishes outside seeds 1..N-1, the bar is the
// highest final PF among the OTHER teams outside seeds 1..N-1: the team makes
// the last seed exactly when it beats that bar. Returns null if the sims carry no PF.
export function pfRace(sim, teamId, mask) {
  if (!sim.pf) return null;
  const last = sim.playoffCount;
  const mySeeds = sim.seeds.get(teamId), myPf = sim.pf.get(teamId);
  const others = sim.teamIds.filter((t) => t !== teamId);
  let count = 0, top = 0, viaLast = 0, outside = 0;
  const bars = [], mine = [], gaps = [];
  const holders = new Map(); // team -> sims (of those where I'm outside the top seeds) in which it takes the last seed
  const teamPf = new Map(others.map((t) => [t, []])), teamGap = new Map(others.map((t) => [t, []]));
  for (let i = 0; i < sim.n; i++) {
    if (!mask[i]) continue;
    count++;
    const s = mySeeds[i];
    if (s >= 1 && s < last) { top++; continue; }
    outside++;
    if (s === last) viaLast++;
    let holder = s === last ? teamId : null;
    for (const t of others) {
      const pfv = sim.pf.get(t)[i];
      teamPf.get(t).push(pfv); teamGap.get(t).push(pfv - myPf[i]);
      if (holder === null && sim.seeds.get(t)[i] === last) holder = t;
    }
    if (holder !== null) holders.set(holder, (holders.get(holder) || 0) + 1);
    let barPf = -Infinity, barTeam = null;
    for (const t of others) {
      const ts = sim.seeds.get(t)[i];
      if (ts >= 1 && ts < last) continue; // in the top seeds: not part of this race
      const v = sim.pf.get(t)[i];
      if (v > barPf) { barPf = v; barTeam = t; }
    }
    if (barTeam === null) continue;
    bars.push(barPf); mine.push(myPf[i]); gaps.push(barPf - myPf[i]);
  }
  const base = sim.basePf.get(teamId);
  const myGames = sim.games.filter((g) => g.home === teamId || g.away === teamId).length;
  return {
    count, outside, top: count ? top / count : null, viaLast: count ? viaLast / count : null,
    madeWhenOutside: outside ? viaLast / outside : null,
    bar: summarize(bars), mine: summarize(mine), basePf: base, myGames,
    // Everyone's share of seed `last` across the sims where I'm outside the top seeds (me included, so the shares sum to 100%).
    race: [teamId, ...others]
      .map((t) => ({
        team_id: t, share: outside ? (holders.get(t) || 0) / outside : 0, basePf: sim.basePf.get(t),
        finalPf: t === teamId ? summarize(mine) : summarize(teamPf.get(t)), gap: t === teamId ? null : summarize(teamGap.get(t)),
      }))
      .sort((a, b) => b.share - a.share),
  };
}

// ---- path to a seed ----
// What the sims where `teamId` lands on `seed` (0 = misses the playoffs) have in common, against all
// sims in `mask`: the share, the usual win totals, each remaining game's side-by-side lift (how much more
// often one result happens in those sims than overall), who sits at the neighbouring seeds, and - for the last
// seed when points scored decide it - how often it's a points tiebreak against a team that misses out.
export const MIN_SEED_SIMS = 100;
export function seedPath(sim, teamId, seed, mask) {
  const mine = sim.seeds.get(teamId), w2 = sim.wins2.get(teamId), G = sim.games.length, last = sim.playoffCount;
  const homeAll = new Float64Array(G), homeSeed = new Float64Array(G);
  const winCt = new Map(), above = new Map(), below = new Map();
  let nAll = 0, nSeed = 0, tied = 0;
  const bump = (m, k) => m.set(k, (m.get(k) || 0) + 1);
  for (let i = 0; i < sim.n; i++) {
    if (!mask[i]) continue;
    nAll++;
    for (let g = 0; g < G; g++) homeAll[g] += sim.games[g].homeWon[i];
    if (mine[i] !== seed) continue;
    nSeed++;
    for (let g = 0; g < G; g++) homeSeed[g] += sim.games[g].homeWon[i];
    bump(winCt, w2[i]);
    let isTied = false;
    for (const t of sim.teamIds) {
      if (t === teamId) continue;
      const s2 = sim.seeds.get(t)[i];
      if (seed >= 2 && s2 === seed - 1) bump(above, t);
      if (seed >= 1 && seed < last && s2 === seed + 1) bump(below, t);
      if (seed === 0 && s2 === last) bump(below, t); // who takes the last seed instead of you
      if (seed === last && s2 === 0 && sim.wins2.get(t)[i] === w2[i]) isTied = true;
    }
    if (isTied) tied++;
  }
  const wins = [...winCt.entries()].sort((a, b) => b[1] - a[1]).slice(0, 3).map(([v, c]) => ({ wins: v / 2, share: c / nSeed }));
  const top = (m) => [...m.entries()].sort((a, b) => b[1] - a[1]).slice(0, 3).filter(([, c]) => c / nSeed >= 0.05).map(([t, c]) => ({ team_id: t, share: c / nSeed }));
  const lifts = [];
  if (nSeed) sim.games.forEach((g, gi) => {
    const pa = homeAll[gi] / nAll, ps = homeSeed[gi] / nSeed;
    const homeSide = ps >= pa;
    const diff = Math.abs(ps - pa);
    if (diff < 0.05) return;
    lifts.push({ gi, g, winner: homeSide ? g.home : g.away, loser: homeSide ? g.away : g.home, inSeed: homeSide ? ps : 1 - ps, overall: homeSide ? pa : 1 - pa, diff, own: g.home === teamId || g.away === teamId });
  });
  lifts.sort((a, b) => b.diff - a.diff);
  return { nAll, nSeed, share: nAll ? nSeed / nAll : 0, wins, lifts: lifts.slice(0, 6), above: top(above), below: top(below), tieShare: nSeed ? tied / nSeed : 0 };
}

function summarize(values) {
  const s = Array.from(values).sort((a, b) => a - b);
  if (!s.length) return { n: 0, p25: null, p50: null, p75: null };
  const q = (f) => { const pos = (s.length - 1) * f, lo = Math.floor(pos), hi = Math.ceil(pos); return s[lo] + (s[hi] - s[lo]) * (pos - lo); };
  return { n: s.length, p25: q(0.25), p50: q(0.5), p75: q(0.75) };
}

// ---------- rendering ----------

const pct = (x) => (x === null || x === undefined ? "–" : `${fmt(x * 100, 0)}%`);

function distBar(dist, height = 18) {
  const segs = dist
    .map((p, s) => {
      if (p < 0.004) return "";
      const label = s === 0 ? "Out" : `Seed ${s}`;
      const bg = s === 0 ? "var(--border)" : colorForRatio(1 - (s - 1) / Math.max(1, dist.length - 2));
      const text = p >= 0.07 ? `<span>${s === 0 ? "" : s}</span>` : "";
      return `<div class="path-seg" style="width:${p * 100}%; background:${bg};" title="${label}: ${fmt(p * 100, 0)}%">${text}</div>`;
    })
    .join("");
  return `<div class="path-distbar" style="height:${height}px">${segs}</div>`;
}

// Per-container UI state, kept across re-renders of the same league so a
// team/scenario survives switching Table <-> Paths.
const stateBySlug = new Map();

export function renderPaths(container, data, slug, { teamId } = {}) {
  const simAll = decodePaths(data.simPaths);
  if (!simAll) {
    container.innerHTML = `<div class="card"><h2>Playoff paths</h2><p class="muted">No simulation paths in this build yet - they appear after the next data refresh.</p></div>`;
    return;
  }
  const st = stateBySlug.get(slug) || { teamId: null, metric: "playoff", sortBy: "swing", picks: new Map(), pfMode: "off", pfThr: null, seedSel: null };
  stateBySlug.set(slug, st);
  if (teamId !== undefined && teamId !== null) st.teamId = teamId;
  if (st.teamId === null || !simAll.seeds.has(st.teamId)) {
    const yours = getYourTeam(slug);
    st.teamId = simAll.seeds.has(yours) ? yours : simAll.teamIds[0];
  }

  const teamName = (id) => {
    const t = data.teamsById.get(id);
    return t ? teamLabel(t) : String(id);
  };
  const teamOrder = data.standings.slice().sort((a, b) => (a.seed ?? 99) - (b.seed ?? 99)).map((s) => s.team_id).filter((id) => simAll.seeds.has(id));

  const draw = () => {
    const tid = st.teamId;
    // Points-for scenario: narrows the sims to those where this team averages >= / <= a score from here on.
    // Everything below reads `sim`, which carries that filter as its base mask, so picks and the PF scenario combine.
    const rest = restAvgPf(simAll, tid);
    const pfMask = rest ? pfFilterMask(simAll, tid, st.pfMode, st.pfThr) : null;
    const sim = pfMask ? { ...simAll, base: pfMask } : simAll;
    const picksOnly = conditionMask(simAll, st.picks).mask;
    const pfLadder = rest ? pfAvgLadder(simAll, tid, picksOnly) : [];
    const medAvg = rest ? pfAvgMedian(simAll, tid, picksOnly) : null;
    const pfLabel = pfMask ? `${escapeHtml(teamName(tid))} averages ${st.pfMode === "atleast" ? "at least" : "at most"} ${fmt(st.pfThr, 1)} a game` : "";
    const metricLabel = st.metric === "bye" ? "Bye" : "Playoff";
    const { mask, count } = conditionMask(sim, st.picks);
    const odds = teamOdds(sim, tid, mask);
    const baseline = st.metric === "bye" ? odds.bye : odds.playoff;
    const ladder = count ? winsLadder(sim, tid, mask) : [];
    const lowSample = count > 0 && count < 200;

    // Wins needed: the lowest final win total whose playoff odds clear 50% / 90%.
    const need = (thr) => ladder.find((r) => r.playoff >= thr && r.n >= 5);
    const need50 = need(0.5), need90 = need(0.9);
    const wf = (r) => fmt(r.wins, r.wins % 1 ? 1 : 0);
    let needLine = "";
    if (ladder.length) {
      if (!need50) needLine = "No final win total gets above a coin flip in this scenario.";
      else {
        const prev = ladder[ladder.indexOf(need50) - 1];
        needLine = `<strong>${wf(need50)} wins</strong> is the line: ${pct(need50.playoff)} to make it${prev && prev.n >= 5 ? `, vs ${pct(prev.playoff)} with ${wf(prev)}` : ""}.${need90 && need90 !== need50 ? ` Safe (90%+) at <strong>${wf(need90)}</strong>.` : ""}`;
      }
    }

    const pfr = sim.pfDecidesLast && count ? pfRace(sim, tid, mask) : null;
    const lev = leverageRows(sim, tid, st.picks, st.metric);
    const rows = lev.rows;
    const musts = mustHaves(rows);
    const branches = count ? slipBranches(sim, tid, st.picks, st.metric, baseline) : [];
    const sideName = (r, side) => escapeHtml(teamName(side === "home" ? r.g.home : r.g.away));
    const mustText = (r) => `<strong>${sideName(r, r.best)}</strong> wins Wk ${r.g.week}`;
    const mustStrip = !count ? "" : musts.length || branches.length
      ? `<div class="path-needs">
          <div class="path-needs-title">What has to happen</div>
          ${musts.length
            ? `<ul>${musts.map((r) => `<li class="must">${mustText(r)} <span class="muted small">- miss it and you're down to <strong>${pct(r.worstOdds)}</strong> (from ${pct(baseline)})</span></li>`).join("")}</ul>`
            : `<p class="small muted">No single result is an absolute must - nothing drops ${escapeHtml(teamName(tid))} below ${pct(Math.max(MUST_ABS, MUST_REL * baseline))} on its own.</p>`}
          ${branches.length
            ? `<div class="path-needs-title sub">If you slip</div><ul>${branches.map((b) => `<li>Lose Wk ${b.g.week} <span class="muted small">(${pct(b.odds)}, ${b.count.toLocaleString()} sims)</span>${b.needs.length
                ? ` - then you also need: ${b.needs.map((r) => `${mustText(r)} <span class="muted small">(else ${pct(r.worstOdds)})</span>`).join("; ")}`
                : ` <span class="muted small">- and nothing single is a must after that</span>`}</li>`).join("")}</ul>`
            : ""}
        </div>`
      : "";
    const sorted = rows.slice().sort((a, b) =>
      st.sortBy === "week" ? a.g.week - b.g.week || b.swing - a.swing : b.swing - a.swing || a.g.week - b.g.week
    );


    // Points-for race card: shown when the last seed is decided by points scored and this team actually lives in that race.
    let pfCard = "";
    if (pfr && pfr.outside >= 50 && (pfr.viaLast >= 0.03 || (odds.playoff ?? 0) < 0.97)) {
      const lastSeed = sim.playoffCount;
      const viaTopShare = odds.playoff ? pfr.top / odds.playoff : 0;
      const viaPfShare = odds.playoff ? pfr.viaLast / odds.playoff : 0;
      const gamesLeft = pfr.myGames;
      const need = pfr.bar.p50 - pfr.basePf;
      const projMine = pfr.mine.p50 - pfr.basePf;
      const perGame = gamesLeft ? need / gamesLeft : null;
      const projPerGame = gamesLeft ? projMine / gamesLeft : null;
      // This week's total for teams whose week is underway: points scored so far plus the
      // projection for players still to play (same number as the Schedule tab's header).
      // ESPN's own points_for only adds a week once it is over.
      const liveBy = new Map();
      (data.schedule || []).forEach((m) => {
        if (!m.live) return;
        liveBy.set(m.home_team_id, currentWeekTotal(m, "home", data) ?? m.home_score ?? 0);
        liveBy.set(m.away_team_id, currentWeekTotal(m, "away", data) ?? m.away_score ?? 0);
      });
      const anyLive = liveBy.size > 0;
      const withLive = (id, base) => base + (liveBy.get(id) || 0);
      const myLive = withLive(tid, pfr.basePf);
      const signed = (v) => `${v >= 0 ? "+" : "−"}${fmt(Math.abs(v), 1)}`;
      const liveCell = (id, base) => (anyLive
        ? `<td title="Points for in finished games plus this week's total (points scored so far plus projection for players still to play)">${fmt(withLive(id, base), 1)} <span class="muted small">(${id === tid ? "you" : signed(withLive(id, base) - myLive) + " vs you"})</span></td>`
        : "");
      // Everyone's share of seed N, you included (shares add up to 100% across the sims where you miss the top seeds).
      const raceTeams = pfr.race.filter((r, i) => r.team_id === tid || (i < 7 && r.share >= 0.005));
      const rivalRows = raceTeams.map((r) => {
        const me = r.team_id === tid;
        return `
        <tr${me ? ' class="your-team-row"' : ""}><td>${me ? `<strong>${escapeHtml(teamName(r.team_id))}</strong> <span class="muted small">(you)</span>` : escapeHtml(teamName(r.team_id))}</td><td>${pct(r.share)}</td>
          <td>${fmt(r.basePf, 1)}${anyLive || me ? "" : ` <span class="muted small">(${signed(r.basePf - pfr.basePf)} vs you)</span>`}</td>${liveCell(r.team_id, r.basePf)}
          <td>${fmt(r.finalPf.p50, 0)}</td>
          ${me ? '<td class="muted">–</td>' : `<td title="Median points they finish ahead of (+) or behind (−) you, across the sims where you miss the top ${lastSeed - 1}">${r.gap.p50 >= 0 ? "+" : "−"}${fmt(Math.abs(r.gap.p50), 0)}</td>`}</tr>`;
      }).join("");
      pfCard = `
      <div class="card">
        <h2>The points-for race <span class="muted small">(seed ${lastSeed} goes to the most points scored outside seeds 1-${lastSeed - 1}, not to the best record)</span></h2>
        <p>You finish outside the top ${lastSeed - 1} in <strong>${pct(pfr.outside / pfr.count)}</strong> of sims, and take seed ${lastSeed} in <strong>${pct(pfr.madeWhenOutside)}</strong> of those.
          Of your playoff odds, about <strong>${pct(viaTopShare)}</strong> come from finishing in the top ${lastSeed - 1} and <strong>${pct(viaPfShare)}</strong> from winning the points race.</p>
        ${viaPfShare >= 0.4 ? `<p class="small"><strong>This is mostly a points race for ${escapeHtml(teamName(tid))}.</strong> Wins still matter, but mainly because they come with the points that clear the bar, and because they shape who else lands in the top ${lastSeed - 1}.</p>` : ""}
        <p>The bar moves from sim to sim with who occupies seeds 1-${lastSeed - 1}: projected median <strong>${fmt(pfr.bar.p50, 0)}</strong> final points (middle half ${fmt(pfr.bar.p25, 0)}-${fmt(pfr.bar.p75, 0)}).
          You have <strong>${fmt(pfr.basePf, 1)}</strong> in finished games${anyLive ? ` (<strong>${fmt(myLive, 1)}</strong> counting this week's points so far and projection)` : ""}, so you need roughly <strong>${fmt(Math.max(0, need), 0)}</strong> more over your last ${gamesLeft} game${gamesLeft === 1 ? "" : "s"}${perGame !== null ? ` (<strong>${fmt(Math.max(0, perGame), 1)}</strong>/game; the sim has you scoring ${fmt(projPerGame, 1)}/game)` : ""}.</p>
        <h3>Who takes seed ${lastSeed} when you miss the top ${lastSeed - 1}</h3>
        <div class="table-wrap"><table class="path-ladder"><thead><tr><th>Team</th><th title="Of the sims where you miss the top ${lastSeed - 1}, how often this team ends up with seed ${lastSeed} (the most points among teams outside the top ${lastSeed - 1}). Adds up to 100% including you.">Takes seed ${lastSeed}</th><th title="Points for in finished games (what ESPN has recorded)">PF now</th>${anyLive ? `<th title="Finished games plus this week's total: points scored so far plus the projection for players still to play">PF + this week</th>` : ""}<th title="Projected final points for, median across the sims (includes this week's games and the rest of the season)">Projected final PF</th><th title="Median points they finish ahead of (+) or behind (−) you, in the sims where you miss the top ${lastSeed - 1}">Gap on you</th></tr></thead><tbody>${rivalRows}</tbody></table></div>
        <p class="small muted">Computed from the same sims, so it follows your what-if picks above. Tiebreaks beyond points scored (points against) are included in the sim; head-to-head is not.</p>
      </div>`;
    }

    // Path to a seed: chips for every outcome (seed 1..N, out) with their odds, and the selected one's story.
    let seedCard = "";
    if (count) {
      const last = sim.playoffCount;
      const dist = odds.dist;
      let sel = st.seedSel;
      if (sel === null || sel > last || !(dist[sel] > 0)) sel = dist.reduce((bi, v, i) => (v > dist[bi] ? i : bi), 0);
      const lbl = (sd) => (sd === 0 ? "Out" : `#${sd}`);
      const chips = dist
        .map((v, sd) => ({ v, sd }))
        .sort((a, b) => (a.sd === 0 ? last + 1 : a.sd) - (b.sd === 0 ? last + 1 : b.sd))
        .map(({ v, sd }) => `<button class="player-chip ${sd === sel ? "selected" : ""}" data-seed="${sd}" ${v > 0 ? "" : "disabled"} title="${sd === 0 ? "Misses the playoffs" : `Finishes as seed ${sd}`}">${lbl(sd)} <span class="small">${v > 0 && v < 0.005 ? "<1%" : pct(v)}</span></button>`)
        .join("");
      const sp = seedPath(sim, tid, sel, mask);
      const me = escapeHtml(teamName(tid));
      const ord = (n) => `${n}${n % 100 >= 11 && n % 100 <= 13 ? "th" : ["th", "st", "nd", "rd"][n % 10 < 4 ? n % 10 : 0]}`;
      const what = sel === 0 ? "misses the playoffs" : `finishes as the ${ord(sel)} seed`;
      let body;
      if (sp.nSeed < MIN_SEED_SIMS) {
        body = `<p class="small muted">${me} ${what} in only ${sp.nSeed.toLocaleString()} of ${sp.nAll.toLocaleString()} sims - too few to say reliably what drives it.</p>`;
      } else {
        const wl = sp.wins.map((w) => `<strong>${fmt(w.wins, w.wins % 1 ? 1 : 0)} wins</strong> (${pct(w.share)})`).join(", ");
        const liftRows = sp.lifts.map((l) => `<li>${l.diff >= 0.15 ? "<strong>" : ""}${escapeHtml(teamName(l.winner))} beats ${escapeHtml(teamName(l.loser))}${l.diff >= 0.15 ? "</strong>" : ""} <span class="muted small">Wk ${l.g.week}${l.own ? " - your game" : ""}: ${pct(l.inSeed)} of these sims, vs ${pct(l.overall)} overall</span></li>`).join("");
        const nb = (list) => list.map((r) => `${escapeHtml(teamName(r.team_id))} (${pct(r.share)})`).join(", ");
        const neighbours = [
          sp.above.length ? `<li>Seed ${sel - 1} is usually ${nb(sp.above)}.</li>` : "",
          sp.below.length ? `<li>${sel === 0 ? `Whoever takes seed ${last} instead of you: ` : `Seed ${sel + 1} is usually `}${nb(sp.below)}${sel === 0 ? "" : "."}</li>` : "",
        ].join("");
        const tie = sel === last && sim.pfDecidesLast && sp.tieShare >= 0.05
          ? `<li>Seed ${last} goes to points scored: in <strong>${pct(sp.tieShare)}</strong> of these sims ${me} ties a team that misses out on wins and wins the points tiebreak.</li>`
          : "";
        body = `<p class="small">${me} ${what} in <strong>${pct(sp.share)}</strong> of ${st.picks.size || pfMask ? "the matching" : "all"} sims (${sp.nSeed.toLocaleString()}). Usually with ${wl}.</p>
          ${liftRows ? `<div class="path-needs-title">What's different in those sims</div><ul>${liftRows}</ul>` : `<p class="small muted">No single remaining game stands out - this outcome comes from a mix of results.</p>`}
          ${neighbours || tie ? `<div class="path-needs-title sub">Around you</div><ul>${neighbours}${tie}</ul>` : ""}`;
      }
      seedCard = `<div class="card">
        <h2>Path to a seed <span class="muted small">(pick an outcome for ${escapeHtml(teamName(tid))}; follows your what-if picks above)</span></h2>
        <div class="player-picker" id="paths-seeds">${chips}</div>
        ${body}
      </div>`;
    }

    const sideBtn = (r, side) => {
      const id = side === "home" ? r.g.home : r.g.away;
      const v = r.sp[side];
      const other = r.sp[side === "home" ? "away" : "home"];
      const best = r.best === side;
      const isMe = id === tid;
      const delta = v === null || baseline === null ? "" : v - baseline > 0.005 ? "up" : v - baseline < -0.005 ? "down" : "";
      const hwp = homeWinProb(sim, r.gi);
      const wp = hwp === null ? null : side === "home" ? hwp : 1 - hwp;
      return `<button class="path-side ${r.picked === side ? "picked" : ""} ${best ? "root" : ""} ${isMe ? "me" : ""}" data-game="${r.gi}" data-side="${side}" title="${escapeHtml(teamName(id))} wins (sims: ${wp === null ? "–" : fmt(wp * 100, 0) + "% chance"}) - your ${metricLabel.toLowerCase()} odds: ${pct(v)}">
        <span class="path-name">${best ? "★ " : ""}${escapeHtml(teamName(id))}<span class="path-wp" title="Chance to win this matchup (from the sims)">${wp === null ? "" : fmt(wp * 100, 0) + "% to win"}</span></span>
        <span class="path-pct ${delta}">${pct(v)}${v === null || baseline === null || Math.abs(v - baseline) < 0.005 ? "" : `<small>${v > baseline ? "+" : "−"}${fmt(Math.abs(v - baseline) * 100, 0)}</small>`}</span>
      </button>`;
    };

    const rowHtml = (r) => `
      <div class="path-game ${r.own ? "own" : ""} ${r.swing < 0.01 ? "flat" : ""} tier-${r.tier}">
        <span class="path-wk">Wk ${r.g.week}</span>
        ${sideBtn(r, "home")}
        <span class="path-at">vs</span>
        ${sideBtn(r, "away")}
        <span class="path-swing tier-${r.tier}" title="Swing: how far this game moves ${escapeHtml(teamName(tid))}'s ${metricLabel.toLowerCase()} odds">${r.tier === "must" ? "MUST " : ""}${r.swing < 0.01 ? "–" : fmt(r.swing * 100, 0) + " pt"}</span>
      </div>`;
    const live = sorted.filter((r) => r.swing >= 0.01 || r.picked);
    const flat = sorted.filter((r) => !(r.swing >= 0.01 || r.picked));
    const gameRows = live.map(rowHtml).join("") +
      (flat.length ? `<details class="path-flat"><summary class="muted small">${flat.length} other game${flat.length > 1 ? "s" : ""} with no real effect on ${escapeHtml(teamName(tid))}</summary>${flat.map(rowHtml).join("")}</details>` : "");

    const pickList = [...st.picks.entries()]
      .map(([gi, side]) => {
        const g = sim.games[gi];
        return `Wk ${g.week}: ${escapeHtml(teamName(side === "home" ? g.home : g.away))} wins`;
      })
      .join(" · ");

    const ladderRows = ladder
      .filter((r) => r.share >= 0.005)
      .map((r) => `
        <tr>
          <td><strong>${fmt(r.wins, r.wins % 1 ? 1 : 0)}</strong></td>
          <td>${pct(r.share)}</td>
          <td style="background:${colorForRatio(r.playoff)}33;">${pct(r.playoff)}</td>
          <td>${pct(r.bye)}</td>
          <td>${distBar(r.dist, 14)}</td>
        </tr>`)
      .join("");

    container.innerHTML = `
      <div class="card">
        <h2>Playoff paths</h2>
        <div class="select-row">
          <div class="filter-group"><span class="filter-label">Team</span>
            <select id="paths-team">${teamOrder.map((id) => `<option value="${id}" ${id === tid ? "selected" : ""}>${escapeHtml(teamName(id))}</option>`).join("")}</select></div>
          <div class="filter-group"><span class="filter-label">Odds for</span>
            <select id="paths-metric"><option value="playoff" ${st.metric === "playoff" ? "selected" : ""}>Making playoffs</option><option value="bye" ${st.metric === "bye" ? "selected" : ""}>Getting a bye</option></select></div>
          <div class="filter-group"><span class="filter-label">Order games</span>
            <select id="paths-sort"><option value="swing" ${st.sortBy === "swing" ? "selected" : ""}>Biggest swing</option><option value="week" ${st.sortBy === "week" ? "selected" : ""}>By week</option></select></div>
          ${rest ? `<div class="filter-group"><span class="filter-label" title="What if this team averages this many points a game for the rest of the season? Combines with the game picks below.">Avg points/game from here</span>
            <span><select id="paths-pfmode"><option value="off" ${st.pfMode === "off" ? "selected" : ""}>Any</option><option value="atleast" ${st.pfMode === "atleast" ? "selected" : ""}>At least</option><option value="atmost" ${st.pfMode === "atmost" ? "selected" : ""}>At most</option></select>
            ${st.pfMode !== "off" ? `<input type="number" id="paths-pfthr" step="1" min="0" max="300" value="${Number.isFinite(st.pfThr) ? st.pfThr : ""}" style="width:5em">` : ""}</span></div>` : ""}
        </div>
        ${count === 0
          ? `<p class="muted">No simulations match that combination of results - clear a pick or loosen the points threshold.</p>`
          : `<div class="path-headline">
              <div><div class="path-big">${pct(odds.playoff)}</div><div class="muted small">make playoffs</div></div>
              <div><div class="path-big">${pct(odds.bye)}</div><div class="muted small">get a bye</div></div>
              <div class="path-dist">${distBar(odds.dist, 22)}<div class="muted small">Seed distribution (gray = out)</div></div>
            </div>
            <p class="small">${needLine}</p>${mustStrip}`}
        <p class="small muted">${st.picks.size || pfMask
          ? `Scenario: ${[pickList, pfLabel].filter(Boolean).join(" · ")} - <strong>${count.toLocaleString()}</strong> of ${sim.n.toLocaleString()} sims match. <a href="#" id="paths-clear">Clear scenario</a>`
          : `All ${sim.n.toLocaleString()} sims. Tap a team below to assume it wins that game${rest ? ", or set an average points/game above" : ""}.`}
          ${lowSample ? `<span class="seed-down"> Few sims match - treat these odds as rough.</span>` : ""}</p>
      </div>

      ${seedCard}

      ${pfCard}

      ${pfLadder.length ? `<div class="card">
        <h2>Scoring pace needed <span class="muted small">(average points per game over ${escapeHtml(teamName(tid))}'s last ${rest.games} game${rest.games === 1 ? "" : "s"}${st.picks.size ? ", with your game picks applied" : ""})</span></h2>
        <p class="small">The sim has ${escapeHtml(teamName(tid))} averaging about <strong>${fmt(medAvg, 1)}</strong> from here. Playoff odds in each scoring range, across the sims that land there:</p>
        <div class="table-wrap"><table class="path-ladder"><thead><tr><th>Avg pts/game</th><th>Likelihood</th><th>Playoffs</th><th>Bye</th><th>Seed mix</th><th></th></tr></thead><tbody>${pfLadder
          .filter((r) => r.share >= 0.005 && r.n >= 5)
          .map((r) => `<tr><td><strong>${r.lo}-${r.hi}</strong></td><td>${pct(r.share)}</td><td style="background:${colorForRatio(r.playoff)}33;">${pct(r.playoff)}</td><td>${pct(r.bye)}</td><td>${distBar(r.dist, 14)}</td><td><a href="#" class="paths-pfset" data-thr="${r.lo}">${r.lo}+</a></td></tr>`).join("")}</tbody></table></div>
        <p class="small muted">Higher scoring also tends to win more games, so these odds include the extra wins that come with the points. Tap a row's link to apply its lower bound as an "at least" scenario above.</p>
      </div>` : ""}

      <div class="card">
        <h2>Who to root for <span class="muted small">(${metricLabel.toLowerCase()} odds for ${escapeHtml(teamName(tid))} if each side wins, and the change from now · ★ = root for · MUST = missing it leaves ${pct(Math.max(MUST_ABS, MUST_REL * (baseline ?? 0)))} or less)</span></h2>
        <div class="path-games">${gameRows || `<p class="muted">No regular-season games left.</p>`}</div>
      </div>

      <div class="card">
        <h2>Wins needed <span class="muted small">(final win total ${st.picks.size ? "in this scenario" : "across all sims"})</span></h2>
        ${ladderRows
          ? `<div class="table-wrap"><table class="path-ladder"><thead><tr><th>Wins</th><th>Likelihood</th><th>Playoffs</th><th>Bye</th><th>Seed mix</th></tr></thead><tbody>${ladderRows}</tbody></table></div>`
          : `<p class="muted">No data.</p>`}
        <p class="small muted">Uses the sim's tiebreaks (wins, then points scored); real seeding also looks at head-to-head and points against, so razor-thin calls can differ.</p>
      </div>`;

    container.querySelector("#paths-team").addEventListener("change", (e) => { st.teamId = Number(e.target.value); st.pfMode = "off"; st.pfThr = null; st.seedSel = null; draw(); });
    container.querySelectorAll("#paths-seeds [data-seed]").forEach((b) => b.addEventListener("click", () => { st.seedSel = Number(b.dataset.seed); draw(); }));
    const pfModeSel = container.querySelector("#paths-pfmode");
    if (pfModeSel) pfModeSel.addEventListener("change", (e) => {
      st.pfMode = e.target.value;
      if (st.pfMode !== "off" && !Number.isFinite(st.pfThr)) st.pfThr = medAvg === null ? 100 : Math.round(medAvg);
      draw();
    });
    const pfThrIn = container.querySelector("#paths-pfthr");
    if (pfThrIn) pfThrIn.addEventListener("change", (e) => { const v = parseFloat(e.target.value); st.pfThr = Number.isFinite(v) ? v : null; if (st.pfThr === null) st.pfMode = "off"; draw(); });
    container.querySelectorAll(".paths-pfset").forEach((a) => a.addEventListener("click", (e) => { e.preventDefault(); st.pfMode = "atleast"; st.pfThr = Number(a.dataset.thr); draw(); }));
    container.querySelector("#paths-metric").addEventListener("change", (e) => { st.metric = e.target.value; draw(); });
    container.querySelector("#paths-sort").addEventListener("change", (e) => { st.sortBy = e.target.value; draw(); });
    const clear = container.querySelector("#paths-clear");
    if (clear) clear.addEventListener("click", (e) => { e.preventDefault(); st.picks.clear(); st.pfMode = "off"; st.pfThr = null; draw(); });
    container.querySelectorAll(".path-side").forEach((btn) => {
      btn.addEventListener("click", () => {
        const gi = Number(btn.dataset.game), side = btn.dataset.side;
        if (st.picks.get(gi) === side) st.picks.delete(gi);
        else st.picks.set(gi, side);
        draw();
      });
    });
  };
  draw();
}
