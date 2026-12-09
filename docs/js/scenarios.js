// Standings' "Scenarios" view - exact clinch / elimination / "what each team needs" once two or fewer regular-season
// weeks remain. Reads scenarios.json (engine/scenarios.py): one row per combination of the remaining game results,
// one byte per team per outcome for "makes the playoffs", "gets a bye" and "wins the division" (100 = certain,
// 0 = impossible, 1-99 = comes down to a points-for tiebreak, as the chance it goes the team's way). Everything
// here is counting over that table, weighted by each game's win probability - nothing is simulated in the browser.

import { fmt, escapeHtml, getYourTeam } from "./state.js";
import { teamLabel } from "./colors.js";
import { cardsHtml } from "./scenariocards.js";

// ---------- pure core (no DOM; exercised directly by tests/test_scenarios_js.py) ----------

const EPS = 1e-9;
const METRICS = ["in", "bye", "div"];

function b64ToBytes(b64) {
  const bin = atob(b64);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}

// P(home wins) for one game: a finished game is 0/1, otherwise the schedule's live-blended win% (which collapses
// to 0/1 once every starter's game is final), falling back to the number baked in at build time.
function gameProb(g, schedule) {
  const row = (schedule || []).find((m) => m.week === g.week && m.home_team_id === g.home && m.away_team_id === g.away);
  if (row) {
    if (row.played && row.home_score !== null && row.home_score !== undefined) return row.home_score > row.away_score ? 1 : row.home_score < row.away_score ? 0 : 0.5;
    if (row.home_win_pct !== null && row.home_win_pct !== undefined) return row.home_win_pct;
  }
  return g.p_home ?? 0.5;
}

export function decodeScenarios(raw, schedule) {
  if (!raw || !raw.games || !raw.games.length || !raw.team_ids) return null;
  const T = raw.team_ids.length, G = raw.games.length, N = raw.n_outcomes;
  const games = raw.games.map((g) => ({ week: g.week, home: g.home, away: g.away, p: gameProb(g, schedule) }));
  const W = new Float64Array(N);
  for (let o = 0; o < N; o++) {
    let w = 1;
    for (let g = 0; g < G; g++) w *= (o >> g) & 1 ? games[g].p : 1 - games[g].p;
    W[o] = w;
  }
  const A = {};
  METRICS.forEach((m) => (A[m] = b64ToBytes(raw[m])));
  return {
    T, G, N, games, W, A, teamIds: raw.team_ids, tIdx: new Map(raw.team_ids.map((id, i) => [id, i])),
    weeks: raw.weeks, playoffCount: raw.playoff_team_count, byeSeeds: raw.bye_seeds,
    teams: raw.teams || null, seeding: raw.seeding || null,
  };
}

// Counts one team's metric over every outcome that can still happen (weight > 0) and satisfies `picks`
// (Map gameIndex -> 1 if that game's home side wins, 0 if the away side does). null when nothing matches.
// {p: weighted chance (0-1), min, max: the lowest / highest value over the matching outcomes (0-1), w: weight}
export function stats(sc, metric, teamId, picks) {
  const t = sc.tIdx.get(teamId), arr = sc.A[metric];
  let w = 0, wv = 0, min = 100, max = 0, n = 0;
  outer: for (let o = 0; o < sc.N; o++) {
    const wo = sc.W[o];
    if (wo <= EPS) continue;
    if (picks) for (const [g, bit] of picks) if (((o >> g) & 1) !== bit) continue outer;
    const v = arr[o * sc.T + t];
    w += wo;
    wv += wo * v;
    if (v < min) min = v;
    if (v > max) max = v;
    n++;
  }
  return n ? { p: wv / w / 100, min: min / 100, max: max / 100, w, n } : null;
}

// Indexes of the games this team plays (1 = it's the home side).
export function ownGames(sc, teamId) {
  const out = [];
  sc.games.forEach((g, i) => {
    if (g.home === teamId) out.push({ g: i, win: 1 });
    else if (g.away === teamId) out.push({ g: i, win: 0 });
  });
  return out;
}

// Every win/lose combination of a team's own remaining games that can still happen, best (win out) first.
export function ownBranches(sc, teamId) {
  const own = ownGames(sc, teamId);
  const branches = [];
  for (let mask = 0; mask < 1 << own.length; mask++) {
    const picks = new Map();
    const results = own.map((x, i) => {
      const won = !((mask >> i) & 1);
      picks.set(x.g, won ? x.win : 1 - x.win);
      return { g: x.g, won };
    });
    const s = stats(sc, "in", teamId, picks);
    if (s) branches.push({ picks, results, wins: results.filter((r) => r.won).length, s });
  }
  return branches.sort((a, b) => b.wins - a.wins);
}

// Single results that matter inside a branch: "must" = the other result makes the playoffs impossible,
// otherwise ranked by how far the chance moves. Skips the team's own games and games already decided.
export function keyResults(sc, teamId, basePicks, metric = "in") {
  const rows = [];
  for (let g = 0; g < sc.G; g++) {
    if (basePicks.has(g)) continue;
    const gm = sc.games[g];
    if (gm.p <= EPS || gm.p >= 1 - EPS) continue;
    const withHome = new Map(basePicks).set(g, 1), withAway = new Map(basePicks).set(g, 0);
    const h = stats(sc, metric, teamId, withHome), a = stats(sc, metric, teamId, withAway);
    if (!h || !a) continue;
    const best = h.p >= a.p ? "home" : "away";
    const hi = best === "home" ? h : a, lo = best === "home" ? a : h;
    rows.push({ g, best, hi, lo, swing: hi.p - lo.p, must: lo.max === 0 && hi.max > 0 });
  }
  return rows.sort((x, y) => Number(y.must) - Number(x.must) || y.swing - x.swing);
}

// One team's headline status. `lock` = the points-for tiebreak chance (0-1) at or above which a PF-decided spot
// counts as locked.
export function teamStatus(sc, teamId, lock) {
  const all = stats(sc, "in", teamId, null);
  if (!all) return { key: "unknown", label: "–" };
  const bye = stats(sc, "bye", teamId, null), div = stats(sc, "div", teamId, null);
  if (all.min === 1) {
    if (bye && bye.min === 1) return { key: "clinched", label: "Clinched bye" };
    if (div && div.min === 1) return { key: "clinched", label: "Clinched division" };
    return { key: "clinched", label: "Clinched" };
  }
  if (all.max === 0) return { key: "out", label: "Eliminated" };
  const branches = ownBranches(sc, teamId);
  const winOut = branches[0];
  if (winOut && winOut.s.min >= lock) return { key: "control", label: "Controls own destiny", pfSafe: winOut.s.min < 1 };
  if (winOut && winOut.s.max === 0) return { key: "out", label: "Eliminated" };
  return { key: all.p < 0.05 ? "longshot" : "alive", label: all.p < 0.05 ? "Long shot" : "Needs help" };
}

// What a game's result does to everyone else: clinches, eliminations and big swings, for each side winning.
export function gameImpact(sc, g) {
  const base = new Map(sc.teamIds.map((id) => [id, { in: stats(sc, "in", id, null), bye: stats(sc, "bye", id, null), div: stats(sc, "div", id, null) }]));
  const result = {};
  for (const side of ["home", "away"]) {
    const picks = new Map([[g, side === "home" ? 1 : 0]]);
    const chips = [];
    sc.teamIds.forEach((id) => {
      const b = base.get(id);
      const c = { in: stats(sc, "in", id, picks), bye: stats(sc, "bye", id, picks), div: stats(sc, "div", id, picks) };
      if (!c.in) return;
      if (c.in.min === 1 && b.in.min < 1) chips.push({ id, kind: "clinch", text: "clinches a spot", rank: 0 });
      else if (c.in.max === 0 && b.in.max > 0) chips.push({ id, kind: "elim", text: "eliminated", rank: 0 });
      else if (b.in.min < 1 && b.in.max > 0 && Math.abs(c.in.p - b.in.p) >= 0.05 && c.in.max > 0 && c.in.min < 1) {
        chips.push({ id, kind: c.in.p > b.in.p ? "up" : "down", text: `to ${pctText(c.in.p)}`, rank: 2 - Math.abs(c.in.p - b.in.p) });
      }
      if (c.bye && c.bye.min === 1 && b.bye.min < 1) chips.push({ id, kind: "clinch", text: "clinches a bye", rank: 1 });
      if (c.div && c.div.min === 1 && b.div.min < 1) chips.push({ id, kind: "clinch", text: "wins the division", rank: 1 });
    });
    result[side] = chips.sort((x, y) => x.rank - y.rank);
  }
  return result;
}

export function pctText(p) {
  if (p >= 0.995) return ">99%";
  if (p < 0.005) return p === 0 ? "0%" : "<1%";
  return `${fmt(p * 100, 0)}%`;
}

// ---------- rendering ----------

const stateBySlug = new Map();

export function statusChipHtml(st, lock) {
  const cls = { clinched: "scn-clinched", control: "scn-control", alive: "scn-alive", longshot: "scn-longshot", out: "scn-out" }[st.key] || "";
  const title = st.pfSafe ? ` title="Locked only if the points-for tiebreak goes their way - at least ${fmt(lock * 100, 0)}% likely"` : "";
  return `<span class="scn-chip ${cls}"${title}>${escapeHtml(st.label)}${st.pfSafe ? " (PF)" : ""}</span>`;
}

export function renderScenarios(container, data, slug) {
  const sc = decodeScenarios(data.scenarios, data.schedule);
  if (!sc) {
    container.innerHTML = `<div class="card"><h2>Playoff scenarios</h2>
      <p class="muted">Exact clinch / elimination scenarios appear once two or fewer regular-season weeks remain (every combination of results can then be listed instead of simulated). Until then, use the Table and Paths views.</p></div>`;
    return;
  }
  const st = stateBySlug.get(slug) || { lock: 0.9, layout: "table" };
  stateBySlug.set(slug, st);
  const yourTeamId = getYourTeam(slug);
  const name = (id) => {
    const t = data.teamsById.get(id);
    return escapeHtml(t ? teamLabel(t) : String(id));
  };
  const standingOf = new Map(data.standings.map((s) => [s.team_id, s]));
  const order = sc.teamIds.slice().sort((a, b) => (standingOf.get(a)?.seed ?? 99) - (standingOf.get(b)?.seed ?? 99));
  const weekLabel = (w) => `Wk ${w}`;

  const branchText = (teamId, br) => {
    const label = br.results.length
      ? br.results.map((r) => `${r.won ? "Win" : "Lose"} ${weekLabel(sc.games[r.g].week)}`).join(" + ")
      : "As things stand";
    const s = br.s;
    let outcome;
    if (s.min === 1) outcome = `<span class="scn-good">in</span>`;
    else if (s.max === 0) outcome = `<span class="scn-bad">out</span>`;
    else if (s.min >= st.lock) outcome = `<span class="scn-good">in</span> <span class="muted small">(PF tiebreak &ge; ${fmt(st.lock * 100, 0)}%)</span>`;
    else {
      const keys = keyResults(sc, teamId, br.picks);
      const musts = keys.filter((k) => k.must).slice(0, 3);
      const helps = keys.filter((k) => !k.must && k.swing >= 0.1).slice(0, 2);
      const sideName = (k) => name(k.best === "home" ? sc.games[k.g].home : sc.games[k.g].away);
      const oppName = (k) => name(k.best === "home" ? sc.games[k.g].away : sc.games[k.g].home);
      const part = (k) => `${sideName(k)} over ${oppName(k)} <span class="muted small">(${weekLabel(sc.games[k.g].week)})</span>`;
      outcome = `<strong>${pctText(s.p)}</strong>`;
      if (s.max === 0) outcome = `<span class="scn-bad">out</span>`;
      else if (musts.length) outcome += ` - needs ${musts.map(part).join("; ")}${helps.length ? `. Helps: ${helps.map(part).join("; ")}` : ""}`;
      else if (helps.length) outcome += ` - helps: ${helps.map(part).join("; ")}`;
    }
    return `<div class="scn-line"><span class="scn-branch">${label}</span><span class="scn-arrow">&rarr;</span> ${outcome}</div>`;
  };

  const draw = () => {
    const rows = order
      .map((id) => {
        const s = standingOf.get(id);
        const status = teamStatus(sc, id, st.lock);
        const inS = stats(sc, "in", id, null), byeS = stats(sc, "bye", id, null), divS = stats(sc, "div", id, null);
        const branches = ownBranches(sc, id);
        const settled = status.key === "clinched" || status.key === "out";
        const detail = settled
          ? `<span class="muted small">${status.key === "out" ? "No combination of results gets them in." : "Already in whatever happens."}</span>`
          : branches.map((br) => branchText(id, br)).join("");
        return `<tr class="${id === yourTeamId ? "your-team-row" : ""}">
          <td>${s?.seed ?? "–"}</td>
          <td>${id === yourTeamId ? "<strong>" : ""}${name(id)}${id === yourTeamId ? "</strong>" : ""}</td>
          <td>${s ? `${s.wins}-${s.losses}${s.ties ? "-" + s.ties : ""}` : "–"}</td>
          <td>${s ? fmt(s.points_for, 1) : "–"}</td>
          <td>${inS ? pctText(inS.p) : "–"}</td>
          <td>${byeS ? pctText(byeS.p) : "–"}</td>
          <td>${divS ? pctText(divS.p) : "–"}</td>
          <td>${statusChipHtml(status, st.lock)}</td>
          <td class="scn-needs">${detail}</td>
        </tr>`;
      })
      .join("");

    // "What's riding on" - the earliest remaining week's games, each side winning.
    const firstWeek = sc.games.find((g) => g.p > EPS && g.p < 1 - EPS)?.week ?? sc.games[0].week;
    const cards = sc.games
      .map((g, i) => ({ g, i }))
      .filter(({ g }) => g.week === firstWeek && g.p > EPS && g.p < 1 - EPS)
      .map(({ g, i }) => {
        const impact = gameImpact(sc, i);
        const chipHtml = (chips) =>
          chips.length
            ? chips.slice(0, 7).map((c) => `<span class="scn-tag scn-tag-${c.kind}">${name(c.id)} ${escapeHtml(c.text)}</span>`).join(" ")
            : `<span class="muted small">Seeding only</span>`;
        return `<div class="scn-game">
          <div class="scn-game-title"><strong>${name(g.home)}</strong> <span class="muted small">${fmt(g.p * 100, 0)}%</span> vs <strong>${name(g.away)}</strong> <span class="muted small">${fmt((1 - g.p) * 100, 0)}%</span></div>
          <div class="scn-game-row"><span class="scn-game-side">${name(g.home)} wins</span><span>${chipHtml(impact.home)}</span></div>
          <div class="scn-game-row"><span class="scn-game-side">${name(g.away)} wins</span><span>${chipHtml(impact.away)}</span></div>
        </div>`;
      })
      .join("");

    const teamCards = st.layout === "cards" ? cardsHtml(sc, { order, name, standingOf, yourTeamId, lock: st.lock }) : null;
    const weeksLeft = sc.weeks.length;
    container.innerHTML = `
      <div class="card">
        <h2>Playoff scenarios <span class="muted small">(${weeksLeft} week${weeksLeft === 1 ? "" : "s"} left &middot; top ${sc.playoffCount} make it &middot; top ${sc.byeSeeds} get a bye &middot; all ${sc.N.toLocaleString()} result combinations)</span></h2>
        <p class="small muted">Exact, not simulated: every combination of the remaining results is seeded with the league's real tiebreakers. Percentages weight each combination by the games' win probabilities. A spot decided by points scored counts as locked (shown as "PF") once the chance of winning that tiebreak is at least the threshold below.</p>
        <div class="select-row"><span class="filter-group"><label class="filter-label" for="scn-layout">Layout</label><select id="scn-layout"><option value="table"${st.layout === "table" ? " selected" : ""}>Table</option><option value="cards"${st.layout === "cards" ? " selected" : ""}>Cards</option></select></span><span class="filter-group"><label class="filter-label" for="scn-lock">PF lock threshold</label><select id="scn-lock">${[0.8, 0.9, 0.95, 0.99].map((v) => `<option value="${v}"${v === st.lock ? " selected" : ""}>${fmt(v * 100, 0)}%</option>`).join("")}</select></span></div>
        ${teamCards ? teamCards.html : `<div class="table-wrap">
          <table class="standings-table scn-table">
            <thead><tr><th>Seed</th><th>Team</th><th>Record</th><th>PF</th><th>Playoff%</th><th>Bye%</th><th>Div%</th><th>Status</th><th>What it takes</th></tr></thead>
            <tbody>${rows}</tbody>
          </table>
        </div>`}
      </div>
      ${cards ? `<div class="card"><h2>What's riding on ${weekLabel(firstWeek)}</h2><div class="scn-games">${cards}</div></div>` : ""}`;
    teamCards?.wire(container);
    container.querySelector("#scn-layout").addEventListener("change", (e) => {
      st.layout = e.target.value;
      draw();
    });
    container.querySelector("#scn-lock").addEventListener("change", (e) => {
      st.lock = Number(e.target.value);
      draw();
    });
  };
  draw();
}
