// Standings' "Bracket" view - the playoff bracket as it stands: seeded from the projected regular-season finish
// (or today's standings) until the regular season ends, then from the real final seeds. Every matchup carries a win
// chance from each team's projected score that week (lineups.json mean/sd - the same normal-difference model the
// playoff sim uses), switching to the schedule's live-blended probability and then the real result once the game is
// underway / finished. Later rounds are exact: every possible way the earlier rounds can play out is enumerated
// (a few dozen at most), so each slot shows who can land there and how likely it is.

import { fmt, escapeHtml, getYourTeam } from "./state.js";
import { teamLabel } from "./colors.js";

// ---------- pure core (no DOM) ----------

function erf(x) {
  const t = 1 / (1 + 0.3275911 * Math.abs(x));
  const y = 1 - (((((1.061405429 * t - 1.453152027) * t) + 1.421413741) * t - 0.284496736) * t + 0.254829592) * t * Math.exp(-x * x);
  return x >= 0 ? y : -y;
}

// P(a outscores b) when each score is Normal(mean, sd). sd 0 on both sides -> a coin flip unless the means differ.
export function normalWinProb(meanA, sdA, meanB, sdB) {
  const sd = Math.sqrt(sdA * sdA + sdB * sdB);
  if (sd <= 0) return meanA === meanB ? 0.5 : meanA > meanB ? 1 : 0;
  return 0.5 * (1 + erf((meanA - meanB) / (sd * Math.SQRT2)));
}

// Round-1 slots in bracket-tree order (adjacent slots meet; a seed past the field size is an empty slot, so
// its opponent has a bye) - the same layout engine/standings.py's _bracket_slots uses.
export function bracketSlots(n) {
  let size = 1;
  while (size < n) size *= 2;
  let order = [1];
  while (order.length < size) {
    const m = order.length * 2;
    order = order.flatMap((sd) => [sd, m + 1 - sd]);
  }
  return order.map((sd) => (sd <= n ? sd : null));
}

export function bracketRounds(n) {
  let size = 1, r = 0;
  while (size < n) { size *= 2; r++; }
  return Math.max(r, 1);
}

// seeds: team ids in seed order. pWin(a, b, round) -> P(a beats b). Returns per round r and matchup k the
// marginal distribution of who occupies each side ({a: Map team->prob, b: Map}), and the champion distribution.
export function enumerateBracket(seeds, reseed, pWin) {
  const n = seeds.length;
  const rounds = bracketRounds(n);
  const seedOf = new Map(seeds.map((t, i) => [t, i + 1]));
  let states = new Map();
  const start = bracketSlots(n).map((sd) => (sd === null ? null : seeds[sd - 1]));
  states.set(start.join(","), { alive: start, p: 1 });
  const matchups = [];
  for (let r = 0; r < rounds; r++) {
    const ms = [];
    const next = new Map();
    for (const { alive: alive0, p } of states.values()) {
      let alive = alive0;
      if (r > 0 && reseed) {
        const ts = alive.filter((t) => t !== null).sort((a, b) => seedOf.get(a) - seedOf.get(b));
        alive = [];
        for (let k = 0; k < ts.length / 2; k++) alive.push(ts[k], ts[ts.length - 1 - k]);
      }
      const pairs = [];
      for (let k = 0; k < alive.length; k += 2) pairs.push([alive[k], alive[k + 1]]);
      pairs.forEach(([a, b], k) => {
        const m = (ms[k] = ms[k] || { a: new Map(), b: new Map() });
        if (a !== null) m.a.set(a, (m.a.get(a) || 0) + p);
        if (b !== null) m.b.set(b, (m.b.get(b) || 0) + p);
      });
      // Every combination of results across this round's real games.
      let outcomes = [{ winners: [], p }];
      pairs.forEach(([a, b]) => {
        if (a === null || b === null) {
          outcomes = outcomes.map((o) => ({ winners: [...o.winners, a === null ? b : a], p: o.p }));
          return;
        }
        const pa = pWin(a, b, r);
        const out = [];
        outcomes.forEach((o) => {
          if (pa > 0) out.push({ winners: [...o.winners, a], p: o.p * pa });
          if (pa < 1) out.push({ winners: [...o.winners, b], p: o.p * (1 - pa) });
        });
        outcomes = out;
      });
      outcomes.forEach((o) => {
        const key = o.winners.join(",");
        const cur = next.get(key);
        if (cur) cur.p += o.p;
        else next.set(key, { alive: o.winners, p: o.p });
      });
    }
    matchups.push(ms);
    states = next;
  }
  const champ = new Map();
  for (const { alive, p } of states.values()) if (alive[0] !== null && alive[0] !== undefined) champ.set(alive[0], (champ.get(alive[0]) || 0) + p);
  return { rounds, matchups, champ };
}

// Seeds for a regular season still in progress: projected finish (record, then points for, then points against), with
// division winners first when the league seeds that way. rows: [{team_id, division, wins, pf, pa}].
export function projectedSeeds(rows, divisionWinnersFirst) {
  const cmp = (a, b) => b.wins - a.wins || b.pf - a.pf || a.pa - b.pa;
  const sorted = rows.slice().sort(cmp);
  if (!divisionWinnersFirst) return sorted.map((r) => r.team_id);
  const seenDiv = new Set();
  const winners = [];
  sorted.forEach((r) => {
    if (!seenDiv.has(r.division)) { seenDiv.add(r.division); winners.push(r); }
  });
  const rest = sorted.filter((r) => !winners.includes(r));
  return [...winners, ...rest].map((r) => r.team_id);
}

// Rebuild a finished season's championship bracket from its game rows alone (the history data flags playoff weeks but
// not which games were the title bracket vs. consolation, and historical seeds/tiebreaks aren't recorded). It works
// backwards from the final week: a candidate championship game needs both teams to have won a game the week before,
// those games' four teams to have each won in the round before (or had no game there - a first-round bye), and so on
// to the first playoff week. Of the candidates that chain all the way back, the one whose field has the best
// regular-season records is the title bracket. rows: [{week, team, opp, pf, pa}], each game from both sides.
// Returns {N, rounds: [{week, slots: [{game} | {bye}]}], champion, runnerUp, record: Map(team -> {w, l, t, pf})}.
export function reconstructSeason(rows, regWeeks, finalWeek) {
  const record = new Map();
  rows.filter((g) => g.week <= regWeeks).forEach((g) => {
    const s = record.get(g.team) || { w: 0, l: 0, t: 0, pf: 0 };
    if (g.pf > g.pa) s.w++; else if (g.pf < g.pa) s.l++; else s.t++;
    s.pf += g.pf;
    record.set(g.team, s);
  });
  const winsOf = (t) => (record.get(t)?.w || 0) + 0.5 * (record.get(t)?.t || 0);
  const gameAt = new Map(); // `${week}|${team}` -> {a, b, sa, sb, winner}
  let lastWeek = 0;
  rows.filter((g) => g.week > regWeeks && g.week <= finalWeek && g.opp !== null && g.opp !== undefined).forEach((g) => {
    const winner = g.pf > g.pa ? g.team : g.pf < g.pa ? g.opp : null;
    gameAt.set(`${g.week}|${g.team}`, { a: g.team, b: g.opp, sa: g.pf, sb: g.pa, winner });
    lastWeek = Math.max(lastWeek, g.week);
  });
  if (!lastWeek || lastWeek <= regWeeks) return null;
  const firstWeek = regWeeks + 1;
  const tryFinal = (finalGame) => {
    if (finalGame.winner === null) return null;
    // Walk back one round at a time. `field` = teams alive going into the round after `week`.
    const rounds = [{ week: lastWeek, games: [finalGame], byes: [] }];
    let field = [finalGame.a, finalGame.b];
    for (let week = lastWeek - 1; week >= firstWeek; week--) {
      const games = new Map(), byes = [];
      for (const t of field) {
        const g = gameAt.get(`${week}|${t}`);
        if (!g) {
          if (week !== firstWeek) return null; // only the first round has byes
          byes.push(t);
        } else if (g.winner !== t) return null; // an advancing team must have won
        else games.set([g.a, g.b].sort((x, y) => x - y).join("|"), g);
      }
      const gl = [...games.values()];
      if (!gl.length) return null;
      rounds.unshift({ week, games: gl, byes });
      field = [...gl.flatMap((g) => [g.a, g.b]), ...byes];
    }
    return { rounds, field };
  };
  let best = null;
  for (const [key, fg] of gameAt) {
    if (!key.startsWith(`${lastWeek}|`) || fg.a > fg.b) continue; // each last-week game once
    const r = tryFinal(fg);
    if (!r) continue;
    const strength = r.field.reduce((sum, t) => sum + winsOf(t), 0) / r.field.length;
    if (!best || strength > best.strength) best = { ...r, strength, finalGame: fg };
  }
  if (!best) return null;
  // Order each round's slots in bracket-tree order (a game sits between the two games its teams came from).
  const rounds = best.rounds;
  const place = (r, team) => {
    // The slot in round r holding `team`: the game it played there, or its first-round bye.
    const g = rounds[r].games.find((x) => x.a === team || x.b === team);
    return g ? { game: g } : { bye: team };
  };
  const slotsByRound = rounds.map(() => []);
  const walk = (r, slot) => {
    slotsByRound[r].push(slot);
    if (r === 0 || slot.bye !== undefined) return;
    walk(r - 1, place(r - 1, slot.game.a));
    walk(r - 1, place(r - 1, slot.game.b));
  };
  walk(rounds.length - 1, { game: best.finalGame });
  const out = rounds.map((rd, r) => ({ week: rd.week, slots: slotsByRound[r] }));
  const fg = best.finalGame;
  return { N: best.field.length, rounds: out, champion: fg.winner, runnerUp: fg.winner === fg.a ? fg.b : fg.a, record };
}

// ---------- rendering ----------

// One grid for the whole bracket so every later-round game sits vertically centered between the two games feeding it:
// round r's k-th card spans 2^r rows of the first round's row count. columns: [{title, cards: [html]}] in round order.
export function bracketGridHtml(columns) {
  const leaves = Math.max(1, columns[0].cards.length);
  const head = columns.map((c, r) => `<div class="bk-round" style="grid-column:${r + 1};grid-row:1">${c.title}</div>`).join("");
  const cells = columns
    .map((c, r) => {
      const span = 2 ** r;
      return c.cards.map((html, k) => `<div class="bk-cell" style="grid-column:${r + 1};grid-row:${k * span + 2} / span ${span}">${html}</div>`).join("");
    })
    .join("");
  return `<div class="bk-scroll"><div class="bk-grid" style="grid-template-columns:repeat(${columns.length}, 270px);grid-template-rows:auto repeat(${leaves}, minmax(84px, auto))">${head}${cells}</div></div>`;
}

const pct = (x) => `${fmt(x * 100, 0)}%`;
const stateBySlug = new Map();

function roundName(r, rounds) {
  const left = rounds - 1 - r;
  return left === 0 ? "Championship" : left === 1 ? "Semifinals" : left === 2 ? "Quarterfinals" : `Round ${r + 1}`;
}

export function renderBracket(container, data, slug, finishFor) {
  const meta = data.meta;
  const N = meta.playoff_team_count;
  const reg = meta.reg_season_count;
  const regDone = (meta.weeks_complete ?? 0) >= reg;
  const st = stateBySlug.get(slug) || { basis: "projected" };
  stateBySlug.set(slug, st);
  const yours = getYourTeam(slug);
  const settings = meta.settings || {};
  const reseed = !!settings.playoff_reseed;
  const label = (id) => teamLabel(data.teamsById.get(id)) || String(id);
  const rounds = bracketRounds(N);
  const weekOf = (r) => reg + r + 1;

  const draw = () => {
    // --- seeds ---
    const standings = data.standings.slice();
    let seeds;
    let basisNote;
    if (regDone || st.basis === "current") {
      seeds = standings.slice().sort((a, b) => (a.seed ?? 99) - (b.seed ?? 99)).slice(0, N).map((s) => s.team_id);
      basisNote = regDone ? "Final regular-season seeds." : "Today's standings.";
    } else {
      const rows = standings.map((s) => {
        const f = finishFor(s.team_id);
        return { team_id: s.team_id, division: s.division, wins: s.wins + f.wins + (s.ties || 0) * 0.5, pf: s.points_for + f.pf, pa: s.points_against + f.pa };
      });
      seeds = projectedSeeds(rows, !!settings.division_winners_first && (meta.division_count ?? 1) > 1).slice(0, N);
      basisNote = "Projected regular-season finish (each remaining game goes to its favorite; ties broken by points for, then points against).";
    }
    const seedOf = new Map(seeds.map((t, i) => [t, i + 1]));

    // --- one game's information: real result / live probability / projected score ---
    const info = (a, b, r) => {
      const week = weekOf(r);
      const m = (data.schedule || []).find((g) => g.week === week && ((g.home_team_id === a && g.away_team_id === b) || (g.home_team_id === b && g.away_team_id === a)));
      const aHome = m ? m.home_team_id === a : false;
      if (m && m.played && m.home_score !== null && m.away_score !== null) {
        const sa = aHome ? m.home_score : m.away_score, sb = aHome ? m.away_score : m.home_score;
        const p = sa > sb ? 1 : sa < sb ? 0 : seedOf.get(a) < seedOf.get(b) ? 1 : 0;
        return { p, state: "final", sa, sb };
      }
      const lw = (t) => (data.lineups[String(t)] || {}).weeks?.[String(week)];
      const la = lw(a), lb = lw(b);
      const proj = la && lb ? { ma: la.total, mb: lb.total } : null;
      if (m && m.home_win_pct !== null && m.home_win_pct !== undefined) {
        const p = aHome ? m.home_win_pct : m.away_win_pct;
        return { p, state: m.live ? "live" : "proj", sa: aHome ? m.home_score : m.away_score, sb: aHome ? m.away_score : m.home_score, proj };
      }
      if (proj) return { p: normalWinProb(la.total, la.sd || 0, lb.total, lb.sd || 0), state: "proj", proj };
      return { p: 0.5, state: "none" };
    };
    const pWin = (a, b, r) => info(a, b, r).p;
    const br = enumerateBracket(seeds, reseed, pWin);

    const teamLine = (id, extra = "", dim = false) =>
      `<div class="bk-team${id === yours ? " you" : ""}${dim ? " dim" : ""}"><span class="bk-seed">${seedOf.get(id) ?? ""}</span><span class="bk-name">${escapeHtml(label(id))}</span>${extra}</div>`;
    const projOf = (t, r) => {
      const w = (data.lineups[String(t)] || {}).weeks?.[String(weekOf(r))];
      return w ? `<span class="bk-projcell" title="Projected score">${fmt(w.total, 1)}</span>` : "";
    };
    const sideHtml = (dist, r) => {
      const e = [...dist.entries()].sort((a, b) => b[1] - a[1]);
      if (!e.length) return `<div class="bk-team dim"><span class="bk-seed"></span><span class="bk-name">TBD</span></div>`;
      if (e.length === 1 && e[0][1] > 0.9995) return null; // definite - drawn by the caller with scores
      return e.slice(0, 3).map(([id, p]) => teamLine(id, `${projOf(id, r)}<span class="bk-pct">${p < 0.005 ? "<1%" : pct(p)}</span>`, p < 0.15)).join("") +
        (e.length > 3 ? `<div class="bk-more">+${e.length - 3} more</div>` : "");
    };
    const only = (dist) => (dist.size === 1 && [...dist.values()][0] > 0.9995 ? [...dist.keys()][0] : null);

    const cols = br.matchups.map((ms, r) => {
        const cards = ms
          .map((m, k) => {
            const a = only(m.a), b = only(m.b);
            if (r === 0 && (m.a.size === 0 || m.b.size === 0)) {
              const lone = [...m.a.keys(), ...m.b.keys()][0];
              return lone === undefined ? "" : `<div class="bk-match bye">${teamLine(lone, `<span class="bk-pct">bye</span>`)}</div>`;
            }
            if (a !== null && b !== null) {
              const i = info(a, b, r);
              const fa = i.p, fb = 1 - i.p;
              const scored = i.state === "final" || (i.state === "live" && i.sa !== undefined && i.sa !== null);
              // Per team, in the row: projected score (not once final), the live score so far, then the win chance.
              const right = (p, s, win, pr) => {
                if (i.state === "final") return `<span class="bk-pct${win ? " fav" : ""}">${fmt(s, 1)}</span>`;
                const projCell = pr === null || pr === undefined ? "" : `<span class="bk-projcell" title="Projected score">${fmt(pr, 1)}</span>`;
                const liveCell = i.state === "live" && s !== undefined && s !== null ? `<span class="bk-livecell" title="Score so far">${fmt(s, 1)}</span>` : "";
                return `${projCell}${liveCell}<span class="bk-pct${win ? " fav" : ""}">${pct(p)}</span>`;
              };
              const badge = i.state === "final" ? `<span class="bk-badge">Final</span>` : i.state === "live" ? `<span class="bk-badge live">Live</span>` : "";
              return `<div class="bk-match">${badge}${teamLine(a, right(fa, i.sa, fa >= 0.5, i.proj ? i.proj.ma : null), i.state === "final" && fa < 0.5)}${teamLine(b, right(fb, i.sb, fb > 0.5, i.proj ? i.proj.mb : null), i.state === "final" && fa >= 0.5)}</div>`;
            }
            return `<div class="bk-match tbd">${a !== null ? teamLine(a, projOf(a, r)) : sideHtml(m.a, r)}<div class="bk-vs">vs</div>${b !== null ? teamLine(b, projOf(b, r)) : sideHtml(m.b, r)}</div>`;
          })
          ;
        return { title: `${roundName(r, br.rounds)} <span class="muted small">Wk ${weekOf(r)}</span>`, cards };
      });

    // Odds table: everyone in the bracket, from this exact bracket (champion), with the sim's own title odds beside it.
    const reach = (team, r) => (r === 0 ? 1 : br.matchups[r].reduce((s, m) => s + (m.a.get(team) || 0) + (m.b.get(team) || 0), 0));
    const simTitle = new Map(data.standings.map((s) => [s.team_id, s.title_odds]));
    const rows = seeds
      .map((t, i) => {
        const cells = [];
        for (let r = 1; r < br.rounds; r++) cells.push(`<td>${pct(reach(t, r))}</td>`);
        const sim = simTitle.get(t);
        return `<tr class="${t === yours ? "your-team-row" : ""}"><td>${i + 1}</td><td>${t === yours ? "<strong>" : ""}${escapeHtml(label(t))}${t === yours ? "</strong>" : ""}</td>${cells.join("")}<td><strong>${pct(br.champ.get(t) || 0)}</strong></td><td class="muted">${sim === null || sim === undefined ? "–" : pct(sim)}</td></tr>`;
      })
      .join("");
    const heads = Array.from({ length: br.rounds - 1 }, (_, i) => `<th>${i + 2 === br.rounds ? "Title game" : "Reach " + roundName(i + 1, br.rounds).toLowerCase()}</th>`).join("");

    container.innerHTML = `
      <div class="card">
        <h2>Playoff bracket${reseed ? ' <span class="muted small">(reseeded each round)</span>' : ""}</h2>
        ${regDone ? "" : `<div class="select-row"><div class="filter-group"><span class="filter-label">Seeds from</span>
          <select id="bk-basis"><option value="projected" ${st.basis === "projected" ? "selected" : ""}>Projected finish</option><option value="current" ${st.basis === "current" ? "selected" : ""}>Current standings</option></select></div></div>`}
        <p class="small muted">${basisNote} Percentages are each team's chance to win that game, from projected lineup scores; they turn live once a game starts and into the final score when it ends. Rounds after the first show who can land in each slot.</p>
        ${bracketGridHtml(cols)}
      </div>
      <div class="card">
        <h2>Odds from this bracket</h2>
        <div class="table-wrap"><table class="path-ladder"><thead><tr><th>Seed</th><th>Team</th>${heads}<th title="Chance to win the title if the bracket is exactly as shown above (seeds locked in)">Title odds (this bracket)</th><th title="Chance from the full season simulation, which also lets seeds change and includes teams that may miss the bracket">Title odds (season sim)</th></tr></thead><tbody>${rows}</tbody></table></div>
      </div>`;
    const sel = container.querySelector("#bk-basis");
    if (sel) sel.addEventListener("change", (e) => { st.basis = e.target.value; draw(); });
  };
  draw();
}
