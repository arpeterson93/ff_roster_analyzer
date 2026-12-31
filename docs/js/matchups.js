import { fmt, escapeHtml, getYourTeam } from "./state.js";
import { colorForRatio, ratioForRank, chartTeamColor, assignTeamColors, teamCode } from "./colors.js";
import { openPointsAgainstModal } from "./pointsagainstmodal.js";

// Sort indicator + clickable <th>, same convention rankings.js's own
// sortableThHtml uses - kept as a tiny local twin rather than sharing an
// import since these tables build their header cells inline as part of a
// single big template string, not from a column-definition list.
function sortIndicator(sortState, key) {
  if (sortState.key !== key) return "";
  return sortState.dir === 1 ? " ▲" : " ▼";
}
function sortTh(label, key, sortState, extraAttrs = "") {
  return `<th data-sort-key="${key}"${extraAttrs}>${escapeHtml(label)}${sortIndicator(sortState, key)}</th>`;
}
// First click on a column sorts ascending; clicking the SAME column again
// flips direction - "team" (name) is the only column defaulting to alpha via
// localeCompare, everything else is numeric.
function toggleSort(sortState, key) {
  sortState.key = key;
  sortState.dir = sortState.dir === 1 && sortState.lastKey === key ? -1 : 1;
  sortState.lastKey = key;
}
function sortRows(rows, sortState, valueFor) {
  if (!sortState.key) return rows;
  return rows.slice().sort((a, b) => {
    const av = valueFor(a, sortState.key);
    const bv = valueFor(b, sortState.key);
    if (typeof av === "string" || typeof bv === "string") return String(av).localeCompare(String(bv)) * sortState.dir;
    const an = av === null || av === undefined ? -Infinity : av;
    const bn = bv === null || bv === undefined ? -Infinity : bv;
    return (an - bn) * sortState.dir;
  });
}

// "ALL" is not a real position: it is the TOTAL of every offensive position
// (QB+RB+WR+TE+K - whichever the league has), so a team's overall fantasy
// points allowed. DST is excluded: its data is keyed by the OFFENSE (points
// the opposing D/ST scored against it), a different side of the matchup that
// can't be added to what a defense allows. Because every position's number is
// per-game over the same games, the total of per-game averages (and of the
// +/- differences) is exactly the average of the per-game totals.
const ALL_POS = "ALL";
const offensePositionsOf = (data) => Object.keys(data.matchups).filter((p) => p !== "_expected" && p !== "DST" && p !== ALL_POS);

// points_against.json-shaped {current, prior} for ALL: per defense/week, the
// sum of every offensive position's points (null if ANY position still has no
// points that week - i.e. a future week), with that week's opponent.
function allPositionsDetail(data) {
  const out = { current: {}, prior: {} };
  const positions = offensePositionsOf(data);
  ["current", "prior"].forEach((key) => {
    const teams = new Set();
    positions.forEach((p) => Object.keys(((data.pointsAgainst || {})[p] || {})[key] || {}).forEach((t) => teams.add(t)));
    teams.forEach((t) => {
      const weeks = new Set();
      positions.forEach((p) => Object.keys((((data.pointsAgainst || {})[p] || {})[key] || {})[t] || {}).forEach((w) => weeks.add(w)));
      const byWeek = {};
      weeks.forEach((w) => {
        let total = 0;
        let complete = true;
        let opponent = null;
        let home = null;
        positions.forEach((p) => {
          const e = ((((data.pointsAgainst || {})[p] || {})[key] || {})[t] || {})[w];
          if (!e) return;
          if (e.points === null || e.points === undefined) complete = false;
          else total += e.points;
          if (opponent === null && e.opponent) {
            opponent = e.opponent;
            home = e.home;
          }
        });
        byWeek[w] = { points: complete ? Math.round(total * 10) / 10 : null, opponent, home, stats: {}, players: [] };
      });
      out[key][t] = byWeek;
    });
  });
  return out;
}

// recent_results.by_position-shaped {team: {current, prior, pa_factor,
// opp_avg_excl}} for ALL (feeds the PA by Week table). pa_factor is chosen so
// that rawAvg * pa_factor equals the SUM of each position's own adjusted
// average - the existing "Avg Adjusted" formula then needs no special case.
function allPositionsByWeek(data) {
  const byPos = (data.recentResults || { by_position: {} }).by_position;
  const positions = offensePositionsOf(data);
  const teams = new Set();
  positions.forEach((p) => Object.keys(byPos[p] || {}).forEach((t) => teams.add(t)));
  const mean = (obj) => {
    const v = Object.values(obj);
    return v.length ? v.reduce((a, b) => a + b, 0) / v.length : 0;
  };
  const out = {};
  teams.forEach((t) => {
    const entry = { current: {}, prior: {}, pa_factor: 1.0, opp_avg_excl: 0 };
    ["current", "prior"].forEach((key) => {
      const weeks = new Set();
      positions.forEach((p) => Object.keys((((byPos[p] || {})[t] || {})[key]) || {}).forEach((w) => weeks.add(w)));
      weeks.forEach((w) => {
        entry[key][w] = positions.reduce((a, p) => a + (((((byPos[p] || {})[t] || {})[key]) || {})[w] ?? 0), 0);
      });
    });
    const useKey = Object.keys(entry.current).length ? "current" : "prior";
    let raw = 0;
    let adj = 0;
    positions.forEach((p) => {
      const pt = (byPos[p] || {})[t];
      if (!pt) return;
      const avg = mean(pt[useKey] || {});
      raw += avg;
      adj += avg * (pt.pa_factor ?? 1.0);
      entry.opp_avg_excl += pt.opp_avg_excl ?? 0;
    });
    entry.pa_factor = raw > 0 ? adj / raw : 1.0;
    out[t] = entry;
  });
  return out;
}

// Small line-graph icon next to a team name: opens the PA Chart view for that
// team at the position currently selected (see renderMatchups' wiring).
function chartIconHtml(team) {
  return `<span class="chart-icon" data-chart-team="${escapeHtml(team)}" role="button" tabindex="0" title="Weekly points-against chart" aria-label="Weekly points-against chart for ${escapeHtml(teamCode(team))}"><svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2 2v12h12"/><path d="M4.5 10.5l3-3.5 2.5 2 3.5-5"/></svg></span>`;
}

// Expected-source twin of recent_results' opp_avg_excl, which only exists for ACTUAL points.
// matchups.json's pa_factor is league_avg / opp_avg_excl for whichever points it was built from
// (engine/matchups.py), and the league average is just the mean of every team's allowed_ppg - so
// the opponents' average is recoverable as league_avg / pa_factor (verified against the actual
// data's opp_avg_excl to within 0.002). Lets Opp-Adjusted (+/-) work on the Expected source too.
function expectedOppAvg(source, pos, team) {
  const byTeam = source[pos] || {};
  const m = byTeam[team];
  if (!m || !m.pa_factor) return null;
  const vals = Object.values(byTeam).map((x) => x.allowed_ppg).filter((v) => v !== null && v !== undefined);
  if (!vals.length) return null;
  return vals.reduce((a, b) => a + b, 0) / vals.length / m.pa_factor;
}

// All positions at once: one row per team, one column per position, each
// cell stacking that position's points-allowed figure over its rank - same
// visual language as strength.js's positionValueLeagueTable (total + a
// dimmer sub-line via .heat-sub). Basis (season/last-5) and Type
// (raw/opp-adjusted) both recompute the value AND its rank/color together -
// rank is never the site-wide precomputed blended-index rank, always
// recomputed HERE from whichever value is currently showing, so the numbers
// on screen and the rank/color next to them always agree with each other.
// "Opp-Adjusted" reuses the same season-long pa_factor recentResultsTable's
// own Avg Adjusted column multiplies by (raw * pa_factor) - there's no
// separate last-5-scoped factor computed server-side, so Last 5 + Opp-
// Adjusted applies that same season factor to the l5 raw number, same
// "single season-long factor, whichever average it's scaling" convention
// the rest of the tab already uses. Clicking any cell still opens the full
// points-against detail (including the real blended index) via
// openPointsAgainstModal.
function paByPositionTable(matchups, positions, basis, type, sortState, oppAvgFor = () => null) {
  const teams = new Set();
  positions.forEach((pos) => Object.keys(matchups[pos] || {}).forEach((t) => teams.add(t)));
  const fptsFor = (pos, team) => {
    const m = (matchups[pos] || {})[team];
    if (!m) return null;
    const raw = basis === "l5" ? m.l5_allowed_ppg : m.allowed_ppg;
    if (raw === null || raw === undefined) return null;
    if (type === "adj") return raw * (m.pa_factor ?? 1.0);
    // "add": points allowed minus the points those opponents normally score
    // at the position (their other games) - "+3.2" = gives up 3.2 more than
    // the offenses it faced usually score. Same season-long Opp Avg the
    // multiplicative factor is built from, applied to whichever basis is showing.
    if (type === "add") {
      const opp = oppAvgFor(pos, team);
      return opp === null || opp === undefined ? null : raw - opp;
    }
    return raw;
  };
  const showValue = (v) => (type === "add" ? `${v > 0 ? "+" : ""}${fmt(v, 1)}` : fmt(v, 1));
  // The ALL column (right of the positions): the sum of every offensive
  // position's value for the basis/type showing - needs EVERY offensive
  // position the table has data for, so a team missing one isn't under-counted.
  const fptsForPos = fptsFor;
  const offense = positions.filter((p) => p !== "DST" && p !== ALL_POS);
  const offenseWithData = offense.filter((p) => [...teams].some((t) => fptsForPos(p, t) !== null));
  const fptsAll = (team) => {
    if (!offenseWithData.length) return null;
    let total = 0;
    for (const p of offenseWithData) {
      const v = fptsForPos(p, team);
      if (v === null || v === undefined) return null;
      total += v;
    }
    return total;
  };
  const cols = offenseWithData.length ? [...positions, ALL_POS] : positions;
  const fpts = (pos, team) => (pos === ALL_POS ? fptsAll(team) : fptsForPos(pos, team));
  const rankByPos = {};
  cols.forEach((pos) => {
    const ranked = [...teams]
      .map((t) => ({ t, v: fpts(pos, t) }))
      .filter((x) => x.v !== null && x.v !== undefined)
      .sort((a, b) => b.v - a.v);
    rankByPos[pos] = new Map(ranked.map((x, i) => [x.t, i + 1]));
  });
  const totalFor = (t) => positions.reduce((acc, pos) => acc + (fptsFor(pos, t) || 0), 0);

  const valueFor = (t, key) => (key === "team" ? t : fpts(key, t));
  const defaultOrder = [...teams].sort((a, b) => totalFor(b) - totalFor(a));
  const sortedTeams = sortState.key ? sortRows(defaultOrder, sortState, valueFor) : defaultOrder;

  const header = `<tr>${sortTh("Team", "team", sortState)}${cols.map((p) => sortTh(p, p, sortState, p === ALL_POS ? ` title="Total across QB+RB+WR+TE+K (D/ST excluded)"` : "")).join("")}</tr>`;
  const rows = sortedTeams
    .map((t) => {
      const cells = cols
        .map((pos) => {
          const v = fpts(pos, t);
          const rank = rankByPos[pos].get(t);
          if (v === null || v === undefined || rank === undefined) return `<td class="muted cell-center">-</td>`;
          const ratio = ratioForRank(rank, teams.size);
          // ALL has no points-against detail to open, so its cells aren't clickable.
          const clickAttrs = pos === ALL_POS ? 'class="heat-cell"' : `data-team="${escapeHtml(t)}" data-pos="${pos}" class="heat-cell clickable-row"`;
          return `<td ${clickAttrs} style="background:${colorForRatio(ratio)}">
            <div>${showValue(v)}</div>
            <div class="heat-sub">#${rank}</div>
          </td>`;
        })
        .join("");
      return `<tr><td>${escapeHtml(teamCode(t))} ${chartIconHtml(t)}</td>${cells}</tr>`;
    })
    .join("");
  return `<table><thead>${header}</thead><tbody>${rows}</tbody></table>`;
}

function paByWeekTable(byPositionForPos, sortState, clickable = true) {
  const teams = Object.keys(byPositionForPos).sort();
  const anyCurrent = teams.some((t) => Object.keys(byPositionForPos[t].current).length > 0);
  const key = anyCurrent ? "current" : "prior";
  const allWeeks = new Set();
  teams.forEach((t) => Object.keys(byPositionForPos[t][key]).forEach((w) => allWeeks.add(Number(w))));
  const weeks = [...allWeeks].sort((a, b) => a - b);

  if (!weeks.length) {
    return `<p class="muted small">No weekly results available yet.</p>`;
  }

  // Weekly cells always show raw actuals; Raw/Opp/Adjusted are all shown as
  // their own leading columns instead of a toggle - Opp Avg and the factor
  // behind Avg Adjusted are both single season-long numbers, not recomputed
  // per week.
  const rawAvgByTeam = {};
  const adjAvgByTeam = {};
  const addAvgByTeam = {};
  teams.forEach((t) => {
    const vals = weeks.map((w) => byPositionForPos[t][key][String(w)] ?? 0);
    const rawAvg = vals.reduce((a, b) => a + b, 0) / (vals.length || 1);
    rawAvgByTeam[t] = rawAvg;
    adjAvgByTeam[t] = rawAvg * (byPositionForPos[t].pa_factor ?? 1.0);
    addAvgByTeam[t] = rawAvg - (byPositionForPos[t].opp_avg_excl ?? 0);
  });
  const leagueAverage = Object.values(rawAvgByTeam).reduce((a, b) => a + b, 0) / (teams.length || 1);

  const valueFor = (t, k) => {
    if (k === "team") return t;
    if (k === "avg_raw") return rawAvgByTeam[t];
    if (k === "opp_avg") return byPositionForPos[t].opp_avg_excl ?? 0;
    if (k === "avg_adj") return adjAvgByTeam[t];
    if (k === "avg_add") return addAvgByTeam[t];
    return byPositionForPos[t][key][String(k)];
  };
  const defaultOrder = teams.slice().sort((a, b) => adjAvgByTeam[b] - adjAvgByTeam[a]);
  const sortedTeams = sortState.key ? sortRows(defaultOrder, sortState, valueFor) : defaultOrder;

  // Rank = a team's place in the order the table is CURRENTLY sorted by (the default order - Avg
  // Adjusted, highest first - until a header is clicked). Teams tied on the sorted value, compared at
  // the precision the table shows, share the rank of the topmost one: it is printed on that row and the
  // rows below it in the tie are left blank. Bye weeks (no value) tie with each other.
  const rankKey = sortState.key || "avg_adj";
  const rankValue = (t) => {
    const v = valueFor(t, rankKey);
    return typeof v === "number" && !Number.isNaN(v) ? Math.round(v * 10) / 10 : v === undefined ? null : v;
  };
  const rankByTeam = new Map();
  sortedTeams.forEach((t, i) => {
    const tied = i > 0 && rankValue(t) === rankValue(sortedTeams[i - 1]);
    rankByTeam.set(t, tied ? "" : i + 1);
  });

  const header = `<tr><th title="Place in the current sort - ties share the topmost team's rank, with the rows below left blank">Rank</th>${sortTh("Team", "team", sortState)}${sortTh("Raw Avg", "avg_raw", sortState)}${sortTh("Opp Avg", "opp_avg", sortState, ` title="What this defense's actual opponents scored on average against everyone ELSE, excluding their own game against this defense - how tough/weak the offenses it actually faced were."`)}${sortTh("Avg Adjusted", "avg_adj", sortState)}${sortTh("vs Opp Avg (+/-)", "avg_add", sortState, ` title="Raw Avg minus Opp Avg: how many more (+) or fewer (-) points per game this defense allows than the offenses it faced normally score at this position."`)}${weeks.map((w) => sortTh(`Wk ${w}`, w, sortState)).join("")}</tr>`;
  const rows = sortedTeams
    .map((t) => {
      const cells = weeks
        .map((w) => {
          const v = byPositionForPos[t][key][String(w)];
          if (v === undefined) return `<td class="muted cell-center">-</td>`;
          const ratio = leagueAverage > 0 ? Math.max(0, Math.min(1, 0.5 + (v - leagueAverage) / leagueAverage)) : 0.5;
          return `<td class="heat-cell" style="background:${colorForRatio(ratio)}">${fmt(v, 1)}</td>`;
        })
        .join("");
      const factorNote = ` <span class="muted small" title="Opponent-adjustment factor: league average / Opp Avg - Raw Avg &times; this = Avg Adjusted">(&times;${fmt(byPositionForPos[t].pa_factor ?? 1.0, 2)})</span>`;
      // ALL has no per-position detail to open, so its rows aren't clickable (the chart icon still works).
      return `<tr ${clickable ? `data-team="${escapeHtml(t)}" class="clickable-row"` : ""}><td class="cell-center">${rankByTeam.get(t)}</td><td>${escapeHtml(teamCode(t))} ${chartIconHtml(t)}</td><td class="cell-center">${fmt(rawAvgByTeam[t], 1)}</td><td class="cell-center">${fmt(byPositionForPos[t].opp_avg_excl ?? 0, 1)}${factorNote}</td><td class="cell-center"><strong>${fmt(adjAvgByTeam[t], 1)}</strong></td><td class="cell-center"><strong>${addAvgByTeam[t] > 0 ? "+" : ""}${fmt(addAvgByTeam[t], 1)}</strong></td>${cells}</tr>`;
    })
    .join("");
  return `<table>${header}<tbody>${rows}</tbody></table>`;
}

// Stats + this-week matchup rows for the PA Compare table, one per selected team.
// Rank: 1 = most points allowed (softest) / scored (offense side) among every team at the position.
function compareTableHtml(chosen, pos, data, mode, lastN = 0) {
  if (!chosen.length) return "";
  // Team abbreviations take the team color when it reads on the card (else its secondary), like the chart labels.
  const cardBg = getComputedStyle(document.documentElement).getPropertyValue("--card").trim() || "#ffffff";
  const all = chartSeriesFor("", pos, data, mode).teams;
  const leagueW = lastN > 0 ? chartSeriesFor("", pos, data, mode, lastN).leagueAvg : null;
  const stat = (t) => {
    const s = chartSeriesFor(t, pos, data, mode, lastN);
    const v = s.points.filter((x) => x !== null && x !== undefined);
    const avg = v.length ? v.reduce((a, b) => a + b, 0) / v.length : null;
    const sorted = v.slice().sort((a, b) => a - b);
    const med = sorted.length ? (sorted.length % 2 ? sorted[(sorted.length - 1) / 2] : (sorted[sorted.length / 2 - 1] + sorted[sorted.length / 2]) / 2) : null;
    const last3 = v.slice(-3);
    const l3 = last3.length ? last3.reduce((a, b) => a + b, 0) / last3.length : null;
    // In a game window the opponent baseline comes from the window's own games (the season-long numbers would mix eras).
    const oa = s.oppAvg.filter((x, i) => x !== null && x !== undefined && s.points[i] !== null && s.points[i] !== undefined);
    const oppMean = lastN > 0 && oa.length ? oa.reduce((a, b) => a + b, 0) / oa.length : null;
    return { avg, med, l3, max: sorted.length ? sorted[sorted.length - 1] : null, min: sorted.length ? sorted[0] : null, oppMean };
  };
  const stats = new Map(all.map((t) => [t, stat(t)]));
  const ranked = all.filter((t) => stats.get(t).avg !== null).sort((a, b) => stats.get(b).avg - stats.get(a).avg);
  const rankOf = new Map(ranked.map((t, i) => [t, i + 1]));
  const detail = pos === ALL_POS ? allPositionsDetail(data) : (data.pointsAgainst || {})[pos] || { current: {}, prior: {} };
  const hasCurrent = Object.values(detail.current || {}).some((w) => Object.keys(w).length > 0);
  const bySeason = hasCurrent ? detail.current : {};
  const cw = String(data.meta?.current_week);
  const byPos = (data.recentResults || { by_position: {} }).by_position;
  const factors = pos === ALL_POS ? allPositionsByWeek(data) : byPos[pos] || {};
  const posSet = pos === ALL_POS ? offensePositionsOf(data) : [pos];
  const topPlayer = (nflTeam) => {
    const c = (data.players || []).filter((p) => p.nfl_team === nflTeam && posSet.includes(p.position));
    if (!c.length) return null;
    return pos === ALL_POS
      ? c.reduce((a, b) => ((b.this_week ?? 0) > (a.this_week ?? 0) ? b : a))
      : c.slice().sort((a, b) => (a.week_pos_rank ?? 9999) - (b.week_pos_rank ?? 9999))[0];
  };
  const offense = mode === "offense";
  // Same order as the distribution chart: median points, highest first.
  const rows = chosen
    .slice()
    .sort((a, b) => (stats.get(b)?.med ?? -1) - (stats.get(a)?.med ?? -1))
    .map((t) => {
      const st = stats.get(t);
      // This week's opponent: a defense's entry names the offense it faces; for the offense side find the
      // defense whose entry names this team.
      let opp = null;
      let away = false;
      if (offense) {
        for (const [d, weeks] of Object.entries(bySeason)) {
          if (weeks[cw]?.opponent === t) { opp = d; away = weeks[cw].home === true; break; }
        }
      } else {
        const e = (bySeason[t] || {})[cw];
        if (e?.opponent) { opp = e.opponent; away = e.home === false; }
      }
      let matchup = `<span class="muted">${hasCurrent ? "BYE" : "-"}</span>`;
      if (opp) {
        const shooter = offense ? t : opp; // the offense whose top player we show
        const pl = pos === "DST" ? null : topPlayer(shooter);
        const who = pl ? escapeHtml(pl.name) : `<span class="muted">-</span>`;
        matchup = `${away ? "@" : "vs"} ${escapeHtml(teamCode(opp))}: ${who}`;
      }
      let f = offense ? null : factors[t];
      if (lastN > 0 && f) f = st.oppMean !== null && leagueW !== null ? { opp_avg_excl: st.oppMean, pa_factor: leagueW / st.oppMean } : { opp_avg_excl: null, pa_factor: null };
      const factor = f ? (lastN > 0 ? f.pa_factor : (f.pa_factor ?? 1)) : null;
      const adj = factor !== null && st.avg !== null ? st.avg * factor : null;
      const diff = f && st.avg !== null && (lastN === 0 || f.opp_avg_excl !== null) ? st.avg - (f.opp_avg_excl ?? 0) : null;
      const c = (v, d = 1) => `<td class="cell-center">${v === null || v === undefined ? "-" : fmt(v, d)}</td>`;
      // Full-precision baseline and +/- for tools that restyle the table (e.g. tools/pa_distribution_images.py).
      const oppAvgAttr = f && f.opp_avg_excl !== null && f.opp_avg_excl !== undefined ? f.opp_avg_excl : "";
      return `<tr data-opp-avg="${oppAvgAttr}" data-diff="${diff === null ? "" : diff}"><td><strong style="color:${chartTeamColor(t, cardBg)}">${escapeHtml(teamCode(t))}</strong></td><td>${matchup}</td><td class="cell-center">${rankOf.get(t) ?? "-"}</td>${c(st.avg)}${c(st.med)}${c(st.l3)}${c(st.max)}${c(st.min)}${c(factor, 2)}${c(adj)}<td class="cell-center">${diff === null ? "-" : (diff > 0 ? "+" : "") + fmt(diff, 1)}</td></tr>`;
    })
    .join("");
  const th = (l, tip) => `<th class="cell-center" title="${tip}">${l}</th>`;
  return `<div class="table-wrap"><table><thead><tr><th>Team</th><th>Wk ${escapeHtml(cw)} matchup</th>${th("Rank", "1 = most points " + (offense ? "scored" : "allowed") + " among all teams")}${th("Avg", "Mean points per game")}${th("Med", "Median points per game")}${th("L3", "Average of the last 3 games")}${th("High", "Best single game")}${th("Low", "Worst single game")}${th("Factor", "Opponent-adjustment factor: league average / Opp Avg (defense side only)")}${th("Adj", "Avg x Factor")}${th("+/-", "Avg minus what the opponents normally score elsewhere (defense side only)")}</tr></thead><tbody>${rows}</tbody></table></div>`;
}

// Distribution view for PA Compare: one row per team on a shared points axis - a dot per game, the
// interquartile box, the median tick, the mean diamond, min-max whiskers - plus the league average as a
// dotted vertical line. Hand-built SVG (scales to the card's width via viewBox), built for ~5 teams.
function distributionSvg(rows, leagueAvg, nameOf, allLogos = false) {
  const quant = (sorted, q) => {
    const pos = (sorted.length - 1) * q;
    const lo = Math.floor(pos);
    return sorted[lo] + (sorted[Math.min(lo + 1, sorted.length - 1)] - sorted[lo]) * (pos - lo);
  };
  // Two logo columns at the right edge: the opponent in each team's most recent game (the star) and the
  // upcoming one. `side` is the room they take.
  const side = 64;
  const W = 680, left = 52, right = 16 + side, top = 22, rowH = 54, axisH = 34;
  const logoUrl = (code) => `https://a.espncdn.com/i/teamlogos/nfl/500/${teamCode(code).toLowerCase()}.png`;
  const newestWeek = Math.max(0, ...rows.flatMap((r) => r.games.map((g) => Number(g.week))));
  const lastCx = W - 16 - side + 17, nextCx = W - 16 - 17;
  const vals = rows.flatMap((r) => r.games.map((g) => g.points)).concat(leagueAvg !== null ? [leagueAvg] : []);
  // A severe outlier (past the pooled Tukey fence, Q3 + 1.5 x IQR) must not stretch the whole axis: the
  // scale stops at the largest ordinary value and outliers sit in a marked "break" zone at the right edge,
  // labeled with their true value.
  const pooled = vals.slice().sort((a, b) => a - b);
  const fence = pooled.length >= 8 ? quant(pooled, 0.75) + 1.5 * (quant(pooled, 0.75) - quant(pooled, 0.25)) : Infinity;
  const ordinary = pooled.filter((v) => v <= fence);
  const max = ordinary[ordinary.length - 1];
  const hasBreak = pooled[pooled.length - 1] > max;
  const step = max > 120 ? 20 : max > 60 ? 10 : max > 30 ? 5 : 2;
  const hi = Math.ceil((max + 1) / step) * step;
  const breakW = hasBreak ? 34 : 0;
  const plotR = W - right - breakW;
  const xOut = W - right - 10;
  // D/ST (and the occasional kicker or QB game) can score below zero: extend the axis down to the lowest game.
  const lo = Math.min(0, Math.floor(pooled[0] / step) * step);
  const x = (v) => (v > hi ? xOut : left + ((v - lo) / (hi - lo)) * (plotR - left));
  const ticks = [];
  for (let v = lo; v <= hi + 1e-9; v += step) ticks.push(v);
  // Every-game logo mode: logos whose scores are close stack into lanes (centre first, then alternating
  // above / below) and a row grows to fit its stack, so no logo hides another.
  const logoR = 11, laneH = 24, laneOrder = [0, 1, -1, 2, -2];
  const lanesOf = rows.map((r) => {
    const m = new Map();
    if (!allLogos) return m;
    const lastX = {};
    r.games.slice().sort((a, b) => a.points - b.points).forEach((g) => {
      const gx = x(g.points);
      let ln = laneOrder.find((l) => lastX[l] === undefined || gx - lastX[l] >= logoR * 2 + 1);
      if (ln === undefined) ln = laneOrder.reduce((a, b) => ((lastX[a] ?? -1e9) <= (lastX[b] ?? -1e9) ? a : b));
      lastX[ln] = gx;
      m.set(g, ln);
    });
    return m;
  });
  const rowHs = lanesOf.map((m) => (allLogos ? Math.max(rowH, laneH * (2 * Math.max(0, ...[...m.values()].map(Math.abs)) + 1) + 30) : rowH));
  const cys = rowHs.map((h, i) => top + rowHs.slice(0, i).reduce((a, b) => a + b, 0) + h / 2);
  const H = top + rowHs.reduce((a, b) => a + b, 0) + axisH;
  let out = `<svg viewBox="0 0 ${W} ${H}" width="100%" role="img" aria-label="Distribution of points per game" style="display:block;max-width:${W * 1.4}px;font-size:11px">`;
  ticks.forEach((v) => {
    out += `<line x1="${x(v)}" x2="${x(v)}" y1="${top - 8}" y2="${H - axisH + 4}" style="stroke:var(--border)" stroke-width="1"/>`;
    out += `<text x="${x(v)}" y="${H - axisH + 18}" text-anchor="middle" style="fill:var(--ink-700)">${v}</text>`;
  });
  if (hasBreak) {
    const bx = plotR + 8;
    out += `<rect x="${bx}" y="${top - 8}" width="${W - right - bx}" height="${H - axisH + 12 - top}" style="fill:var(--border)" fill-opacity="0.35" rx="3"/>`;
    out += `<text x="${(bx + W - right) / 2}" y="${H - axisH + 18}" text-anchor="middle" style="fill:var(--ink-700)">&#8284;</text>`;
  }
  out += `<text x="${(left + plotR) / 2}" y="${H - 4}" text-anchor="middle" style="fill:var(--ink-700)">Fantasy points per game</text>`;
  rows.forEach((r, i) => {
    const cy = cys[i];
    const sorted = r.games.map((g) => g.points).sort((a, b) => a - b);
    out += `<text x="${left - 8}" y="${cy + 4}" text-anchor="end" font-weight="700" style="fill:${r.color}">${escapeHtml(nameOf(r.team))}</text>`;
    const colText = (cx, label, title) => `<text x="${cx}" y="${cy + 4}" text-anchor="middle" font-size="10" style="fill:var(--ink-700)"><title>${title}</title>${label}</text>`;
    const lastG = r.games.length ? r.games.reduce((a, b) => (Number(b.week) > Number(a.week) ? b : a)) : null;
    if (lastG && lastG.opp) {
      // The week is only spelled out for a team whose last game is older than everyone else's (a bye).
      const stale = Number(lastG.week) < newestWeek;
      out += `<image href="${logoUrl(lastG.opp)}" x="${lastCx - 12}" y="${cy - (stale ? 15 : 12)}" width="24" height="24" preserveAspectRatio="xMidYMid meet"><title>Most recent game (the star): Wk ${lastG.week} vs ${escapeHtml(nameOf(lastG.opp))}</title></image>`;
      if (stale) out += `<text x="${lastCx}" y="${cy + 21}" text-anchor="middle" font-size="9" style="fill:var(--ink-700)">Wk ${lastG.week}</text>`;
    } else out += colText(lastCx, "-", "No games yet");
    if (r.next) out += `<image href="${logoUrl(r.next)}" x="${nextCx - 12}" y="${cy - 12}" width="24" height="24" preserveAspectRatio="xMidYMid meet"><title>Upcoming: vs ${escapeHtml(nameOf(r.next))}</title></image>`;
    else out += colText(nextCx, "BYE", "No game this week");
    if (!sorted.length) return;
    const q1 = quant(sorted, 0.25), med = quant(sorted, 0.5), q3 = quant(sorted, 0.75);
    const mean = sorted.reduce((a, b) => a + b, 0) / sorted.length;
    out += `<line x1="${x(sorted[0])}" x2="${x(sorted[sorted.length - 1])}" y1="${cy}" y2="${cy}" stroke="${r.color}" stroke-width="1.5" opacity="0.7"/>`;
    out += `<rect x="${x(q1)}" y="${cy - 14}" width="${Math.max(x(q3) - x(q1), 1)}" height="28" fill="${r.color}" fill-opacity="0.16" stroke="${r.color}" stroke-width="1.5" rx="2"/>`;
    // Every-game mode: logos fill the middle of the row, so the median runs the full row height (logos sit on
    // top of it) and the mean diamond moves to the row's bottom edge, with a faint guide line behind the logos.
    const halfH = allLogos ? rowHs[i] / 2 - 2 : 14;
    out += `<line x1="${x(med)}" x2="${x(med)}" y1="${cy - halfH}" y2="${cy + halfH}" stroke="${r.color}" stroke-width="3"/>`;
    if (allLogos) out += `<line x1="${x(mean)}" x2="${x(mean)}" y1="${cy - halfH}" y2="${cy + halfH}" stroke="${r.color}" stroke-width="1" stroke-dasharray="2 3" opacity="0.6"/>`;
    // Dots: spread vertically by a fixed pattern so games with near-equal points don't hide each other.
    const order = r.games.map((g, k) => ({ g, k })).sort((a, b) => a.g.points - b.g.points);
    // Outliers share one spot in the break zone, so they stack evenly (with room for each value label)
    // instead of using the 3-step pattern, which put their labels on top of each other.
    const nOut = order.filter(({ g }) => g.points > hi).length;
    let outSeen = 0;
    let logos = "";  // drawn after the dots so a logo is never hidden under a neighbor
    // Best and worst game (first one on a tie) that has an opponent to show a logo for.
    const withOpp = r.games.filter((g) => g.opp);
    const extremes = withOpp.length
      ? { hi: withOpp.reduce((a, b) => (b.points > a.points ? b : a)), lo: withOpp.reduce((a, b) => (b.points < a.points ? b : a)) }
      : {};
    const latestWeek = Math.max(...r.games.map((g) => Number(g.week)));  // the team's most recent game gets a star
    order.forEach(({ g }, n) => {
      let dy = ((n % 3) - 1) * 7;
      if (allLogos && lanesOf[i].has(g)) dy = lanesOf[i].get(g) * laneH;
      else if (g.points > hi) {
        dy = (outSeen - (nOut - 1) / 2) * (nOut > 3 ? 14 : 22);
        outSeen += 1;
      }
      const tip = `<title>Wk ${g.week}${g.opp ? " vs " + escapeHtml(nameOf(g.opp)) : ""}: ${fmt(g.points, 1)}${Number(g.week) === latestWeek ? " (most recent)" : ""}</title>`;
      const starAt = (sx, sy, big) => {
        const pts = Array.from({ length: 10 }, (_, k) => { const a = -Math.PI / 2 + (k * Math.PI) / 5, rad = (k % 2 ? 3.1 : 7.2) * (big ? 0.8 : 1); return `${(sx + rad * Math.cos(a)).toFixed(1)},${(sy + rad * Math.sin(a)).toFixed(1)}`; }).join(" ");
        return `<polygon points="${pts}" fill="${r.color}" stroke="var(--card)" stroke-width="1.2" stroke-linejoin="round"/>`;
      };
      const isLatest = Number(g.week) === latestWeek;
      const isLogo = allLogos ? !!g.opp : g === extremes.hi || g === extremes.lo;
      if (isLogo) {
        // The team's best and worst game (every game, in "Every game" mode) wear the opposing NFL team's logo instead of a dot.
        const lx = x(g.points), ly = cy + dy, R = 11;
        logos += `<g>${tip}<circle cx="${lx}" cy="${ly}" r="${R}" fill="var(--card)" stroke="${r.color}" stroke-width="1.8"/><image href="https://a.espncdn.com/i/teamlogos/nfl/500/${teamCode(g.opp).toLowerCase()}.png" x="${lx - 8.5}" y="${ly - 8.5}" width="17" height="17" preserveAspectRatio="xMidYMid meet"/>${isLatest ? starAt(lx + R - 1, ly - R + 1, true) : ""}</g>`;
      } else if (isLatest) {
        out += `<g>${tip}${starAt(x(g.points), cy + dy, false)}</g>`;
      } else {
        out += `<circle cx="${x(g.points)}" cy="${cy + dy}" r="3.2" fill="${r.color}" stroke="var(--card)" stroke-width="1">${tip}</circle>`;
      }
      if (g.points > hi) {
        const lblStyle = 'font-size="10" style="fill:var(--ink-700);stroke:var(--card);stroke-width:3px;paint-order:stroke"';
        // Every-game mode puts the true value to the left of the logo (the break zone squeezes the axis).
        out += allLogos
          ? `<text x="${x(g.points) - logoR - 4}" y="${cy + dy + 3}" text-anchor="end" ${lblStyle}>${fmt(g.points, 1)}</text>`
          : `<text x="${x(g.points)}" y="${cy + dy - (isLogo ? 14 : 8)}" text-anchor="middle" ${lblStyle}>${fmt(g.points, 1)}</text>`;
      }
    });
    out += logos;
    const my = allLogos ? cy + halfH - 6 : cy;  // inside the extra bottom padding, clear of the lowest logo lane
    out += `<path d="M${x(mean)} ${my - 7} l6 7 l-6 7 l-6 -7 z" fill="var(--card)" stroke="${r.color}" stroke-width="1.8"><title>Mean ${fmt(mean, 1)} &middot; Median ${fmt(med, 1)} &middot; middle half ${fmt(q1, 1)}-${fmt(q3, 1)}</title></path>`;
  });
  out += `<text x="${lastCx}" y="${top - 11}" text-anchor="middle" font-weight="700" style="fill:var(--ink-900)">Last</text><text x="${nextCx}" y="${top - 11}" text-anchor="middle" font-weight="700" style="fill:var(--ink-900)">Next</text>`;
  if (leagueAvg !== null) {
    out += `<line x1="${x(leagueAvg)}" x2="${x(leagueAvg)}" y1="${top - 8}" y2="${H - axisH + 4}" style="stroke:var(--ink-900)" stroke-width="1.2" stroke-dasharray="2 4"/>`;
    out += `<text x="${x(leagueAvg)}" y="${top - 11}" text-anchor="middle" style="fill:var(--ink-900)">League avg ${fmt(leagueAvg, 1)}</text>`;
  }
  return out + "</svg>";
}

// "Odd shapes": distributions whose SHAPE stands out from the other teams at the position - not just the best
// or worst. Level is regressed out (a high median naturally lifts the floor), so what is left is shape:
//  - high floor / low ceiling: nearly every game is on one side of the LEAGUE average (at most ~15% below it /
//    above it) AND the 10th / 90th-percentile game is unusually high / low for the team's level;
//  - one big (or one awful) game dragging the mean away from the median;
//  - a very wide or very tight middle 80% of games.
// Each flag is a robust z-score against the other teams (median / MAD), so ~14 games per team can't fake much.
function oddShapes(pos, mode, data, teams, lastN = 0) {
  const q = (s, p) => { const k = (s.length - 1) * p, lo = Math.floor(k); return s[lo] + (s[Math.min(lo + 1, s.length - 1)] - s[lo]) * (k - lo); };
  const avg = (a) => a.reduce((x, y) => x + y, 0) / a.length;
  const stats = [];
  teams.forEach((t) => {
    const pts = chartSeriesFor(t, pos, data, mode, lastN).points.filter((v) => v !== null && v !== undefined).slice().sort((a, b) => a - b);
    if (pts.length < 8) return;
    stats.push({ team: t, pts, n: pts.length, min: pts[0], max: pts[pts.length - 1], second: pts[pts.length - 2], med: q(pts, 0.5), p10: q(pts, 0.1), p90: q(pts, 0.9), q3: q(pts, 0.75), mean: avg(pts) });
  });
  if (stats.length < 8) return [];
  const all = stats.flatMap((x) => x.pts).sort((a, b) => a - b);
  const L = avg(all); // league average per team-week at this position
  const sigma = (q(all, 0.75) - q(all, 0.25)) / 1.349 || Math.sqrt(avg(all.map((v) => (v - L) ** 2))) || 1;
  const median = (a) => q(a.slice().sort((x, y) => x - y), 0.5);
  const robustZ = (arr) => {
    const m = median(arr);
    const d = median(arr.map((v) => Math.abs(v - m))) * 1.4826 || Math.sqrt(avg(arr.map((v) => (v - m) ** 2))) || 1;
    return arr.map((v) => (v - m) / d);
  };
  const resid = (ys, xs) => {
    const mx = avg(xs), my = avg(ys);
    let sxx = 0, sxy = 0;
    xs.forEach((x, i) => { sxx += (x - mx) ** 2; sxy += (x - mx) * (ys[i] - my); });
    const b = sxx ? sxy / sxx : 0;
    return ys.map((y, i) => y - (my + b * (xs[i] - mx)));
  };
  const meds = stats.map((x) => x.med);
  const zFloor = robustZ(resid(stats.map((x) => x.p10), meds));
  const zCeil = robustZ(resid(stats.map((x) => x.p90), meds));
  const zWidth = robustZ(resid(stats.map((x) => x.p90 - x.p10), meds));
  const zSkew = robustZ(stats.map((x) => (x.mean - x.med) / sigma));
  const out = [];
  stats.forEach((x, i) => {
    const below = x.pts.filter((v) => v < L).length, above = x.pts.filter((v) => v > L).length;
    const tags = [];
    // Floor / ceiling are judged against the LEAGUE average: at most ~15% of the games on the wrong side of it,
    // and a floor / ceiling that is also unusual for the team's level (so it isn't just "best" or "worst").
    const few = Math.max(1, Math.floor(0.15 * x.n));
    if (zFloor[i] >= 1 && below <= few)
      tags.push({ label: "High floor", z: zFloor[i], text: `only ${below} of ${x.n} games below the league avg (${fmt(L, 1)}); worst game ${fmt(x.min, 1)}` });
    if (zCeil[i] <= -1 && above <= few)
      tags.push({ label: "Low ceiling", z: -zCeil[i], text: `only ${above} of ${x.n} games above the league avg (${fmt(L, 1)}); best game ${fmt(x.max, 1)}` });
    if (zSkew[i] >= 1.6 && x.max - x.q3 >= sigma)
      tags.push({ label: "One big game", z: zSkew[i], text: `mean ${fmt(x.mean, 1)} vs median ${fmt(x.med, 1)}: top game ${fmt(x.max, 1)} (next best ${fmt(x.second, 1)})` });
    if (zSkew[i] <= -1.6 && x.p10 - x.min >= sigma)
      tags.push({ label: "One awful game", z: -zSkew[i], text: `mean ${fmt(x.mean, 1)} vs median ${fmt(x.med, 1)}: worst game ${fmt(x.min, 1)}` });
    if (zWidth[i] >= 1.8)
      tags.push({ label: "Boom or bust", z: zWidth[i], text: `middle 80% of games spans ${fmt(x.p10, 1)} to ${fmt(x.p90, 1)}, far wider than other teams at this level` });
    if (zWidth[i] <= -1.8)
      tags.push({ label: "Very consistent", z: -zWidth[i], text: `middle 80% of games spans only ${fmt(x.p10, 1)} to ${fmt(x.p90, 1)}, far tighter than other teams at this level` });
    if (tags.length) {
      tags.sort((a, b) => b.z - a.z);
      out.push({ team: x.team, score: tags[0].z, tags: tags.slice(0, 2) });
    }
  });
  return out.sort((a, b) => b.score - a.score).slice(0, 5);
}

function oddShapesHtml(items, cardBg) {
  if (!items.length) return "";
  const rows = items
    .map((it) => `<li><button type="button" class="odd-item" data-odd-team="${escapeHtml(it.team)}" title="Zoom in on ${escapeHtml(teamCode(it.team))}"><b style="color:${chartTeamColor(it.team, cardBg)}">${escapeHtml(teamCode(it.team))}</b>${it.tags.map((t) => `<span class="odd-tag">${escapeHtml(t.label)}</span>`).join("")}<span class="odd-text">${it.tags.map((t) => escapeHtml(t.text)).join(" &middot; ")}</span><span class="odd-go">Zoom &rarr;</span></button></li>`)
    .join("");
  return `<div class="odd-shapes"><div class="odd-head"><strong>Odd shapes</strong> <span class="muted small">distributions that stand out from the other teams at this position by shape, not by being best or worst. Tap one to zoom in.</span></div><ul>${rows}</ul></div>`;
}

// Zoom view for PA Compare: one panel per team (a few at a time) - points each week as a line with the
// opponent's logo on every game, against what that opponent usually produces (dashed gray). The faded logo
// past the last game is the upcoming opponent, drawn at what it normally produces. Hand-built SVG.
function zoomSvg(rows, nameOf) {
  const W = 680, left = 44, right = 22, ph = 170, gapY = 40, topPad = 30, axisPad = 16;
  const logoUrl = (code) => `https://a.espncdn.com/i/teamlogos/nfl/500/${teamCode(code).toLowerCase()}.png`;
  const R = 11;
  const nums = rows.flatMap((r) => r.games.flatMap((g) => [g.points, g.exp]).concat([r.nextExp])).filter((v) => v !== null && v !== undefined);
  const yMin = Math.min(0, Math.floor(Math.min(...nums) / 10) * 10);
  const yMaxRaw = Math.max(...nums);
  const step = yMaxRaw - yMin > 60 ? 20 : 10;
  const yMax = Math.ceil((yMaxRaw + 1) / step) * step;
  const weeks = rows.flatMap((r) => r.games.map((g) => Number(g.week)));
  const wkLo = Math.min(...weeks);
  const wkHi = Math.max(...weeks, ...rows.map((r) => (r.next ? Number(r.nextWeek) : 0)));
  const x = (w) => left + ((w - wkLo + 0.7) / (wkHi - wkLo + 1.4)) * (W - left - right);
  const panelH = ph + gapY + axisPad;
  const H = topPad + rows.length * panelH;
  let out = `<svg viewBox="0 0 ${W} ${H}" width="100%" role="img" aria-label="Points per week with the opponent's logo on every game" style="display:block;max-width:${W * 1.4}px;font-size:11px">`;
  out += `<text x="${left}" y="14" style="fill:var(--ink-700)" font-size="10.5">Line = points each week &middot; dashed gray = what that opponent usually produces elsewhere &middot; faded logo = upcoming opponent</text>`;
  rows.forEach((r, i) => {
    const top = topPad + i * panelH + 18;
    const y = (v) => top + ph - ((v - yMin) / (yMax - yMin)) * ph;
    out += `<text x="${left}" y="${top - 6}" font-weight="700" font-size="13" style="fill:${r.color}">${escapeHtml(nameOf(r.team))}</text>`;
    for (let v = yMin; v <= yMax + 1e-9; v += step) {
      out += `<line x1="${left}" x2="${W - right}" y1="${y(v)}" y2="${y(v)}" style="stroke:var(--border)" stroke-width="1"/>`;
      out += `<text x="${left - 6}" y="${y(v) + 4}" text-anchor="end" style="fill:var(--ink-700)">${v}</text>`;
    }
    for (let w = wkLo; w <= wkHi; w += 1) out += `<text x="${x(w)}" y="${top + ph + 14}" text-anchor="middle" font-size="9.5" style="fill:var(--ink-700)">${w}</text>`;
    const gs = r.games.slice().sort((a, b) => Number(a.week) - Number(b.week));
    const exp = gs.filter((g) => g.exp !== null && g.exp !== undefined);
    if (exp.length) {
      out += `<polyline fill="none" stroke="#6b7280" stroke-width="1.8" stroke-dasharray="5 4" points="${exp.map((g) => `${x(Number(g.week))},${y(g.exp)}`).join(" ")}"/>`;
      exp.forEach((g) => { out += `<rect x="${x(Number(g.week)) - 2.5}" y="${y(g.exp) - 2.5}" width="5" height="5" fill="#6b7280"/>`; });
    }
    out += `<polyline fill="none" stroke="${r.color}" stroke-width="2.4" stroke-linejoin="round" points="${gs.map((g) => `${x(Number(g.week))},${y(g.points)}`).join(" ")}"/>`;
    gs.forEach((g) => {
      const cx = x(Number(g.week)), cy = y(g.points);
      const diff = g.exp !== null && g.exp !== undefined ? ` (opponent usually ${fmt(g.exp, 1)}, ${g.points - g.exp >= 0 ? "+" : ""}${fmt(g.points - g.exp, 1)})` : "";
      out += `<g><title>Wk ${g.week}${g.opp ? " vs " + escapeHtml(nameOf(g.opp)) : ""}: ${fmt(g.points, 1)}${diff}</title><circle cx="${cx}" cy="${cy}" r="${R}" fill="var(--card)" stroke="${r.color}" stroke-width="2"/>${g.opp ? `<image href="${logoUrl(g.opp)}" x="${cx - 8.5}" y="${cy - 8.5}" width="17" height="17" preserveAspectRatio="xMidYMid meet"/>` : ""}</g>`;
    });
    if (r.next && r.nextExp !== null && r.nextExp !== undefined) {
      const cx = x(Number(r.nextWeek)), cy = y(r.nextExp);
      out += `<g opacity="0.6"><title>Wk ${r.nextWeek} vs ${escapeHtml(nameOf(r.next))} (upcoming): they normally produce ${fmt(r.nextExp, 1)}</title><circle cx="${cx}" cy="${cy}" r="${R}" fill="var(--card)" stroke="${r.color}" stroke-width="1.4"/><image href="${logoUrl(r.next)}" x="${cx - 8.5}" y="${cy - 8.5}" width="17" height="17" preserveAspectRatio="xMidYMid meet"/></g>`;
    }
  });
  return out + "</svg>";
}

// PA Compare's preset: the NFL teams on the other side of this week's games for the user's own rostered
// players at the position - the defenses those players face (offense side: the players' own teams).
// Empty when no "your team" is picked, for DST (no players), or for a bye.
function presetCompareTeams(pos, mode, data) {
  const yourId = getYourTeam(data.meta?.slug);
  if (yourId === null || yourId === undefined) return [];
  const cw = data.meta?.current_week;
  const posSet = pos === ALL_POS ? offensePositionsOf(data) : [pos];
  const out = new Set();
  (data.players || []).forEach((p) => {
    if (p.fantasy_team_id !== yourId || !posSet.includes(p.position)) return;
    const g = (p.weekly || []).find((w) => w.week === cw);
    if (!g || !g.opponent) return;
    out.add(mode === "offense" ? p.nfl_team : g.opponent);
  });
  return [...out];
}

// Per-week chart data for one defense at one position: points it allowed
// (from points_against.json, the same weekly rows the points-against modal
// shows) vs. the average of the offense it faced that week in that offense's
// OTHER games at this position (leave-one-out, same definition as the PA by
// Week table's "Opp Avg" - a defense never gets graded against its own game).
// A unit's weekly output at the position is read off the same rows: it is
// every entry across all defenses whose `opponent` is that unit.
// Index where the last `n` played games (entries with points) begin; 0 when fewer than n were played.
function firstOfLastN(points, n) {
  const idx = [];
  points.forEach((v, i) => { if (v !== null && v !== undefined) idx.push(i); });
  return idx.length > n ? idx[idx.length - n] : 0;
}

// lastN > 0 limits everything to each team's last N GAMES (not weeks, so a bye doesn't shorten anyone's window): the
// team's series, and the league average (built from every team's own last N games). Entries after the last played
// game (the upcoming opponent) stay. oppAvg stays season-long: it is what that opponent usually produces.
function chartSeriesFor(team, position, data, mode = "defense", lastN = 0) {
  const detail = position === ALL_POS ? allPositionsDetail(data) : (data.pointsAgainst || {})[position] || { current: {}, prior: {} };
  const hasCurrent = Object.values(detail.current || {}).some((weeks) => Object.keys(weeks).length > 0);
  const bySeason = hasCurrent ? detail.current : detail.prior || {};
  const season = hasCurrent ? data.recentResults?.current_season : data.recentResults?.prior_season;
  // League benchmark for the flat line: the average points per team-week at this position over every
  // game played so far this season (every team, every week). The same number serves both views - a
  // league's average points scored equals its average points allowed.
  const played = [];
  const lastNOf = (pairs) => (lastN > 0 ? pairs.sort((a, b) => a[0] - b[0]).slice(-lastN) : pairs);
  const windowUnits = [];  // each team's own games (by the side being charted), for the windowed league average
  if (lastN > 0 && mode === "offense") {
    const byOff = {};
    Object.values(bySeason).forEach((weeksMap) =>
      Object.entries(weeksMap).forEach(([w, e]) => {
        if (e.opponent && e.points !== null && e.points !== undefined) (byOff[e.opponent] = byOff[e.opponent] || []).push([Number(w), e.points]);
      })
    );
    Object.values(byOff).forEach((pairs) => windowUnits.push(pairs));
  } else if (lastN > 0) {
    Object.values(bySeason).forEach((weeksMap) =>
      windowUnits.push(Object.entries(weeksMap).filter(([, e]) => e.points !== null && e.points !== undefined).map(([w, e]) => [Number(w), e.points]))
    );
  }
  if (lastN > 0) windowUnits.forEach((pairs) => lastNOf(pairs).forEach(([, v]) => played.push(v)));
  else
    Object.values(bySeason).forEach((weeksMap) =>
      Object.values(weeksMap).forEach((e) => {
        if (e.points !== null && e.points !== undefined) played.push(e.points);
      })
    );
  const leagueAvg = played.length ? played.reduce((a, b) => a + b, 0) / played.length : null;
  const unitWeeks = {};
  Object.values(bySeason).forEach((weeks) => {
    Object.entries(weeks).forEach(([w, e]) => {
      if (!e.opponent || e.points === null || e.points === undefined) return;  // future weeks carry no points yet
      (unitWeeks[e.opponent] = unitWeeks[e.opponent] || {})[w] = e.points;
    });
  });
  if (mode === "offense") {
    // The same rows from the OTHER side: what this team's position group
    // scored each week (every defense's entry whose opponent is this team)
    // vs. the average that week's opposing defense allows at the position in
    // its other games (leave-one-out, same convention as the defense view).
    const rows = [];
    Object.entries(bySeason).forEach(([defense, weeksMap]) => {
      Object.entries(weeksMap).forEach(([w, e]) => {
        if (e.opponent === team) rows.push({ week: Number(w), defense, points: e.points });
      });
    });
    rows.sort((a, b) => a.week - b.week);
    const cutO = lastN > 0 ? firstOfLastN(rows.map((r) => r.points), lastN) : 0;
    rows.splice(0, cutO);
    const defAvg = rows.map((r) => {
      const others = Object.entries(bySeason[r.defense] || {})
        .filter(([w, e]) => Number(w) !== r.week && e.points !== null && e.points !== undefined)
        .map(([, e]) => e.points);
      return others.length ? others.reduce((a, b) => a + b, 0) / others.length : null;
    });
    return {
      weeks: rows.map((r) => r.week), points: rows.map((r) => r.points), opponents: rows.map((r) => r.defense),
      oppAvg: defAvg, leagueAvg, season, teams: Object.keys(bySeason).filter((t) => Object.keys(bySeason[t]).length).sort(),
    };
  }
  const mine = bySeason[team] || {};
  let weeks = Object.keys(mine).map(Number).sort((a, b) => a - b);
  if (lastN > 0) weeks = weeks.slice(firstOfLastN(weeks.map((w) => mine[w].points), lastN));
  const points = weeks.map((w) => mine[w].points);
  const opponents = weeks.map((w) => mine[w].opponent);
  const oppAvg = weeks.map((w, i) => {
    const others = Object.entries(unitWeeks[opponents[i]] || {}).filter(([k]) => Number(k) !== w).map(([, v]) => v);
    return others.length ? others.reduce((a, b) => a + b, 0) / others.length : null;
  });
  return { weeks, points, opponents, oppAvg, leagueAvg, season, teams: Object.keys(bySeason).filter((t) => Object.keys(bySeason[t]).length).sort() };
}

// Schedule strength from the OFFENSE's side: for each team's position group,
// the average of the opposing defenses' season-long numbers over a window of
// weeks - already faced, the rest of the regular fantasy season, or the
// fantasy playoffs. Per defense the number is its raw points allowed per game
// at the position, or that minus what the offenses it faced normally score
// (the PA tab's +/- type). Rank 1 = softest schedule. For DST (keyed by
// offense in the data) the row is the team's defense, facing offenses.
// Weeks covered by a PA Schedule window: already completed NFL weeks, the rest of the regular fantasy
// season, or the fantasy playoffs.
function scheduleWindow(meta, windowKey) {
  return {
    faced: [1, meta.weeks_complete ?? 0],
    reg: [(meta.weeks_complete ?? 0) + 1, meta.reg_season_count],
    playoffs: [meta.reg_season_count + 1, meta.final_week],
  }[windowKey];
}

// A defense's number for the PA Schedule views: its raw points allowed per game at a position, or that
// minus what the offenses it faced normally score ("+/-"). ALL = the sum over every offensive position.
function scheduleMetric(data, metric) {
  const byPos = (data.recentResults || { by_position: {} }).by_position;
  const valueFor = (pos, rated) => {
    const m = (data.matchups[pos] || {})[rated];
    if (!m || m.allowed_ppg === null || m.allowed_ppg === undefined) return null;
    if (metric === "raw") return m.allowed_ppg;
    const opp = ((byPos[pos] || {})[rated] || {}).opp_avg_excl;
    return opp === null || opp === undefined ? null : m.allowed_ppg - opp;
  };
  const offense = offensePositionsOf(data);
  const valueForAll = (rated) => {
    let total = 0;
    for (const p of offense) {
      const v = valueFor(p, rated);
      if (v === null) return null;
      total += v;
    }
    return offense.length ? total : null;
  };
  return { valueFor, valueForAll, offense };
}

function scheduleStrengthRows(data, positions, windowKey, metric) {
  const [lo, hi] = scheduleWindow(data.meta, windowKey);
  const { valueFor, valueForAll, offense } = scheduleMetric(data, metric);
  const columns = offense.length ? [...positions, ALL_POS] : positions;
  const table = {}; // team -> {games, avg: {col: value}, rank: {col: rank}}
  columns.forEach((col) => {
    const detail = col === ALL_POS ? allPositionsDetail(data) : (data.pointsAgainst || {})[col] || { current: {}, prior: {} };
    const hasCurrent = Object.values(detail.current || {}).some((w) => Object.keys(w).length > 0);
    const bySeason = hasCurrent ? detail.current : detail.prior || {};
    const vals = {}; // unit team -> [value per week in window]
    Object.entries(bySeason).forEach(([rated, weeks]) => {
      Object.entries(weeks).forEach(([w, e]) => {
        const wk = Number(w);
        if (!e.opponent || wk < lo || wk > hi) return;
        const v = col === ALL_POS ? valueForAll(rated) : valueFor(col, rated);
        if (v === null) return;
        (vals[e.opponent] = vals[e.opponent] || []).push(v);
      });
    });
    Object.entries(vals).forEach(([team, list]) => {
      const row = (table[team] = table[team] || { team, games: 0, avg: {}, rank: {} });
      row.avg[col] = list.reduce((a, b) => a + b, 0) / list.length;
      row.games = Math.max(row.games, list.length);
    });
    Object.values(table)
      .filter((r) => r.avg[col] !== undefined)
      .sort((a, b) => b.avg[col] - a.avg[col])
      .forEach((r, i) => (r.rank[col] = i + 1));
  });
  return { rows: Object.values(table), columns, lo, hi };
}

// One position's schedule week by week - the Rankings Schedule tab's opponent grid, but for every team's
// position group: each cell is the opponent (@ = away) with that defense's number (+/- or raw points
// allowed per game, per the Metric) and its rank among the defenses at the position (1 = softest, i.e.
// allows the most), colored by that rank. A bye is a muted BYE. Avg = the window's average number.
function scheduleWeeklyGrid(data, pos, windowKey, metric, sortState) {
  const { valueFor, valueForAll } = scheduleMetric(data, metric);
  const [lo, hi] = scheduleWindow(data.meta, windowKey);
  if (hi < lo) return `<p class="muted small">No games in this window.</p>`;
  const detail = pos === ALL_POS ? allPositionsDetail(data) : (data.pointsAgainst || {})[pos] || { current: {}, prior: {} };
  const hasCurrent = Object.values(detail.current || {}).some((w) => Object.keys(w).length > 0);
  const bySeason = hasCurrent ? detail.current : detail.prior || {};
  const metricOf = (rated) => (pos === ALL_POS ? valueForAll(rated) : valueFor(pos, rated));

  // Every defense ranked at this position by the number: 1 = highest = softest matchup.
  const ranked = Object.keys(bySeason)
    .map((t) => ({ t, v: metricOf(t) }))
    .filter((x) => x.v !== null)
    .sort((a, b) => b.v - a.v);
  const rankOf = new Map(ranked.map((x, i) => [x.t, i + 1]));
  const valueOfDef = new Map(ranked.map((x) => [x.t, x.v]));
  const n = ranked.length;

  // Each team's own schedule (it is the "unit" in a defense's entry: entry.opponent). `home` on an entry is the
  // DEFENSE's home flag, so the unit is the road team exactly when it is true.
  const sched = {};
  Object.entries(bySeason).forEach(([rated, weeks]) => {
    if (!rankOf.has(rated)) return;
    Object.entries(weeks).forEach(([w, e]) => {
      const wk = Number(w);
      if (!e.opponent || wk < lo || wk > hi) return;
      (sched[e.opponent] = sched[e.opponent] || {})[wk] = { opp: rated, away: e.home === true, value: valueOfDef.get(rated), rank: rankOf.get(rated) };
    });
  });
  const weeks = [];
  for (let w = lo; w <= hi; w++) weeks.push(w);
  const rows = Object.entries(sched).map(([team, byWeek]) => {
    const vals = Object.values(byWeek).map((c) => c.value);
    return { team, byWeek, avg: vals.length ? vals.reduce((a, b) => a + b, 0) / vals.length : null };
  });
  rows.filter((r) => r.avg !== null).sort((a, b) => b.avg - a.avg).forEach((r, i) => (r.avgRank = i + 1));

  const valueFor2 = (r, key) => (key === "team" ? r.team : key === "avg" ? r.avg : r.byWeek[key]?.value ?? null);
  const ordered = rows.slice().sort((a, b) => (a.avgRank ?? 99) - (b.avgRank ?? 99));
  const sorted = sortState.key ? sortRows(ordered, sortState, valueFor2) : ordered;
  const fmtV = (v) => (metric === "diff" ? `${v > 0 ? "+" : ""}${fmt(v, 1)}` : fmt(v, 1));
  const header = `<tr>${sortTh("Team", "team", sortState)}${sortTh("Avg", "avg", sortState, ` title="Average over the window's games"`)}${weeks.map((w) => sortTh(`Wk ${w}`, w, sortState)).join("")}</tr>`;
  const body = sorted
    .map((r) => {
      const avgCell = r.avg === null ? `<td class="muted cell-center">-</td>` : `<td class="heat-cell" style="background:${colorForRatio(ratioForRank(r.avgRank, rows.length))}"><div>${fmtV(r.avg)}</div><div class="heat-sub">#${r.avgRank}</div></td>`;
      const cells = weeks
        .map((w) => {
          const c = r.byWeek[w];
          if (!c) return `<td class="muted cell-center">BYE</td>`;
          const tip = `Wk ${w}: ${c.away ? "at" : "vs"} ${teamCode(c.opp)} - allows ${fmtV(c.value)} (${metric === "diff" ? "+/- vs expected" : "pts/g"}), #${c.rank} of ${n}`;
          // Click the opponent's cell -> that defense's points-against modal for this position (none exists for ALL).
          const clickAttrs = pos === ALL_POS ? 'class="heat-cell ros-cell"' : `class="heat-cell ros-cell clickable-row" data-team="${escapeHtml(c.opp)}" data-pos="${pos}"`;
          return `<td ${clickAttrs} style="background:${colorForRatio(ratioForRank(c.rank, n))}" title="${escapeHtml(tip)}"><div class="ros-opp">${c.away ? "@" : ""}${escapeHtml(teamCode(c.opp))}</div><div class="heat-sub">${fmtV(c.value)} &middot; #${c.rank}</div></td>`;
        })
        .join("");
      return `<tr><td>${escapeHtml(teamCode(r.team))}</td>${avgCell}${cells}</tr>`;
    })
    .join("");
  return `<table><thead>${header}</thead><tbody>${body}</tbody></table>`;
}

function scheduleStrengthTable(data, positions, windowKey, metric, sortState) {
  const { rows, columns, lo, hi } = scheduleStrengthRows(data, positions, windowKey, metric);
  if (!rows.length || hi < lo) return `<p class="muted small">No games in this window.</p>`;
  const valueFor = (r, key) => (key === "team" ? r.team : key === "games" ? r.games : r.avg[key] ?? null);
  // Default order: the ALL rank (softest total schedule first); without ALL, the first position's rank.
  const orderCol = columns.includes(ALL_POS) ? ALL_POS : columns[0];
  const ordered = rows.slice().sort((a, b) => (a.rank[orderCol] ?? 99) - (b.rank[orderCol] ?? 99));
  const sorted = sortState.key ? sortRows(ordered, sortState, valueFor) : ordered;
  const n = rows.length;
  const fmtV = (v) => (metric === "diff" ? `${v > 0 ? "+" : ""}${fmt(v, 1)}` : fmt(v, 1));
  const header = `<tr>${sortTh("Team", "team", sortState)}${sortTh("G", "games", sortState)}${columns.map((p) => sortTh(p, p, sortState, p === ALL_POS ? ` title="Total across QB+RB+WR+TE+K (D/ST excluded)"` : "")).join("")}</tr>`;
  const body = sorted
    .map((r) => {
      const cells = columns
        .map((col) => {
          if (r.avg[col] === undefined) return `<td class="muted cell-center">-</td>`;
          return `<td class="heat-cell" style="background:${colorForRatio(ratioForRank(r.rank[col], n))}"><div>${fmtV(r.avg[col])}</div><div class="heat-sub">#${r.rank[col]}</div></td>`;
        })
        .join("");
      return `<tr><td>${escapeHtml(teamCode(r.team))}</td><td class="cell-center">${r.games}</td>${cells}</tr>`;
    })
    .join("");
  return `<table><thead>${header}</thead><tbody>${body}</tbody></table>`;
}

export function renderMatchups(container, data) {
  // "_expected" (see engine/pipeline.py's matchups.json build) is a sibling
  // data source, not a real position - excluded from the position list/
  // dropdown the same way lineups.json's "_unrostered_players" is excluded
  // from being treated as a real fantasy team elsewhere on the site.
  const positions = Object.keys(data.matchups).filter((p) => p !== "_expected");
  container.innerHTML = `
    <div class="card">
      <div class="select-row">
        <span class="filter-group"><label class="filter-label">View</label>
        <select id="matchups-view-select">
          <option value="position">PA by Position</option>
          <option value="week">PA by Week</option>
          <option value="chart">PA Chart</option>
          <option value="compare">PA Compare</option>
          <option value="schedule">PA Schedule</option>
        </select></span>
        <span class="filter-group" id="matchups-pos-wrap"><label class="filter-label">Position</label>
          <select id="matchups-pos-select">${[...positions, ...(offensePositionsOf(data).length ? [ALL_POS] : [])].map((p) => `<option value="${p}">${p}</option>`).join("")}</select>
        </span>
        <span class="filter-wrap" id="matchups-team-wrap" hidden>
          <span class="filter-group" id="matchups-team-group"><label class="filter-label">Team</label><select id="matchups-team-select"></select></span>
          <span class="filter-group" id="matchups-cstyle-group"><label class="filter-label">Chart</label><select id="matchups-cstyle" title="Weekly line or distribution of points allowed">
            <option value="weekly">By week</option>
            <option value="dist">Distribution</option>
            <option value="zoom">Zoom (logo per game)</option>
          </select></span>
          <span class="filter-group" id="matchups-logos-group"><label class="filter-label">Logos</label><select id="matchups-logos" title="Distribution chart: how many games wear the opponent's logo">
            <option value="extremes">Best &amp; worst game</option>
            <option value="all">Every game</option>
          </select></span>
          <span class="filter-group" id="matchups-lastn-group"><label class="filter-label" for="matchups-lastn">Games</label><input type="range" id="matchups-lastn" min="3" max="17" step="1" value="17" style="width:9rem;vertical-align:middle" title="Limit the chart and tables to each team's last N games (games, not weeks, so a bye doesn't shorten anyone's window)"> <output id="matchups-lastn-out" class="small">All</output></span>
          <span class="filter-group"><label class="filter-label">Side</label><select id="matchups-chart-mode" title="Which side of the matchup to chart">
            <option value="defense">Defense: points allowed</option>
            <option value="offense">Offense: points scored</option>
          </select></span>
        </span>
        <span class="filter-wrap" id="matchups-sched-wrap" hidden>
          <span class="filter-group"><label class="filter-label">Position</label>
          <select id="matchups-sched-pos-select">${[["summary", "All positions"], ...positions.map((p) => [p, p]), ...(offensePositionsOf(data).length ? [[ALL_POS, ALL_POS]] : [])].map(([v, l]) => `<option value="${v}">${l}</option>`).join("")}</select></span>
          <span class="filter-group"><label class="filter-label">Window</label>
          <select id="matchups-window-select">
            <option value="faced">Faced to date</option>
            <option value="reg">Rest of regular season</option>
            <option value="playoffs">Fantasy playoffs</option>
          </select></span>
          <span class="filter-group"><label class="filter-label">Metric</label>
          <select id="matchups-metric-select">
            <option value="diff">+/- vs expected</option>
            <option value="raw">Raw pts allowed/g</option>
          </select></span>
        </span>
        <span class="filter-group" id="matchups-basis-wrap"><label class="filter-label">Basis</label>
          <select id="matchups-basis-select">
            <option value="season">Season</option>
            <option value="l5">Last 5 weeks</option>
          </select>
        </span>
        <span class="filter-group" id="matchups-type-wrap"><label class="filter-label">Type</label>
          <select id="matchups-type-select">
            <option value="raw">Raw</option>
            <option value="adj">Opp-Adjusted (&times;)</option>
            <option value="add">Opp-Adjusted (+/-)</option>
          </select>
        </span>
        <span class="filter-group" id="matchups-source-wrap"><label class="filter-label">Data</label>
          <select id="matchups-source-select">
            <option value="actual">Actual</option>
            <option value="expected">Expected</option>
          </select>
        </span>
      </div>
      <p id="matchups-help" class="muted small"></p>
      <div class="table-wrap" id="matchups-table-wrap"></div>
    </div>
  `;
  const wrap = container.querySelector("#matchups-table-wrap");
  const help = container.querySelector("#matchups-help");
  const posSelect = container.querySelector("#matchups-pos-select");
  const posWrap = container.querySelector("#matchups-pos-wrap");
  const viewSelect = container.querySelector("#matchups-view-select");
  const basisSelect = container.querySelector("#matchups-basis-select");
  const basisWrap = container.querySelector("#matchups-basis-wrap");
  const typeSelect = container.querySelector("#matchups-type-select");
  const typeWrap = container.querySelector("#matchups-type-wrap");
  const sourceSelect = container.querySelector("#matchups-source-select");
  const sourceWrap = container.querySelector("#matchups-source-wrap");
  const teamSelect = container.querySelector("#matchups-team-select");
  const teamWrap = container.querySelector("#matchups-team-wrap");
  const chartModeSelect = container.querySelector("#matchups-chart-mode");
  const schedWrap = container.querySelector("#matchups-sched-wrap");
  const windowSelect = container.querySelector("#matchups-window-select");
  const schedPosSelect = container.querySelector("#matchups-sched-pos-select");
  let lastSchedKey = null; // position|window - a different one resets the sort (a "Wk 9" key means nothing elsewhere)
  const metricSelect = container.querySelector("#matchups-metric-select");
  let chartInstance = null;
  const teamGroup = container.querySelector("#matchups-team-group");
  const cstyleSelect = container.querySelector("#matchups-cstyle");
  const cstyleGroup = container.querySelector("#matchups-cstyle-group");
  const logosSelect = container.querySelector("#matchups-logos");
  const logosGroup = container.querySelector("#matchups-logos-group");
  const lastnGroup = container.querySelector("#matchups-lastn-group");
  const lastnInput = container.querySelector("#matchups-lastn");
  const lastnOut = container.querySelector("#matchups-lastn-out");
  const compareTeams = new Set(); // teams toggled onto the PA Compare chart
  let comparePresetKey = null; // position|side the current selection was last preset for
  let pendingChartTeam = null; // set by a table row's chart icon, consumed by the next chart draw

  // One sort state per view - switching views/position/basis/type resets it
  // (a "Wk 4" sort key from PA by Week means nothing on PA by Position), but
  // re-clicking within the same view keeps toggling as expected.
  let sortState = { key: null, dir: 1, lastKey: null };
  let lastView = viewSelect.value;

  const draw = () => {
    const pos = posSelect.value;
    const view = viewSelect.value;
    if (view !== lastView) {
      sortState = { key: null, dir: 1, lastKey: null };
      lastView = view;
    }
    if (chartInstance) {
      chartInstance.destroy();
      chartInstance = null;
    }
    posWrap.hidden = view === "position" || view === "schedule";
    teamWrap.hidden = view !== "chart" && view !== "compare";
    teamGroup.hidden = view === "compare";
    cstyleGroup.hidden = view !== "compare";
    logosGroup.hidden = view !== "compare" || cstyleSelect.value !== "dist";
    lastnGroup.hidden = view !== "compare" || cstyleSelect.value !== "dist";
    schedWrap.hidden = view !== "schedule";
    basisWrap.hidden = view !== "position";
    typeWrap.hidden = view !== "position";
    sourceWrap.hidden = view !== "position";

    if (view === "compare") {
      const mode = chartModeSelect.value;
      const teams = chartSeriesFor("", pos, data, mode).teams;
      // Entering a new position/side re-presets the selection to the user's matchups; later taps stick until then.
      if (comparePresetKey !== `${pos}|${mode}`) {
        comparePresetKey = `${pos}|${mode}`;
        compareTeams.clear();
        presetCompareTeams(pos, mode, data).forEach((t) => compareTeams.add(t));
      }
      [...compareTeams].forEach((t) => { if (!teams.includes(t)) compareTeams.delete(t); });
      const chosen = teams.filter((t) => compareTeams.has(t));
      // Games slider: the most games any team has played at this position is its right end ("All"); anything less
      // limits every chart and table below to each team's last N games.
      const maxGames = Math.max(3, ...teams.map((t) => chartSeriesFor(t, pos, data, mode).points.filter((v) => v !== null && v !== undefined).length));
      if (Number(lastnInput.max) !== maxGames) {
        const wasAll = Number(lastnInput.value) >= Number(lastnInput.max);
        lastnInput.max = String(maxGames);
        lastnInput.value = String(wasAll ? maxGames : Math.min(Number(lastnInput.value), maxGames));
      }
      const style = cstyleSelect.value;
      // The slider belongs to the Distribution view only (its chart, the odd-shapes box and the table under it); Zoom and
      // By week always use the whole season.
      const lastN = style !== "dist" || Number(lastnInput.value) >= maxGames ? 0 : Number(lastnInput.value);
      lastnOut.textContent = Number(lastnInput.value) >= maxGames ? "All" : `Last ${lastnInput.value}`;
      const isSvgStyle = style === "dist" || style === "zoom";
      help.textContent =
        (mode === "offense"
          ? "Points each team's position group scored each week"
          : "Points each defense allowed each week at the position") +
        (style === "zoom"
          ? ". One panel per team (the first five picked): points each week with the opponent's logo on every game, against what that opponent usually produces elsewhere (dashed gray). The faded logo is the upcoming opponent, drawn at what it normally produces. Hover a logo for the numbers. Tap teams to add or remove them."
          : style === "dist"
          ? ". One row per team: each dot is a game (the star is the most recent one; " + (logosSelect.value === "all" ? "every game is the opponent's logo, and close scores stack so none hide each other" : "the logo marks the best and worst game, against that team") + "), the box is the middle half of games, the thick tick the median, the diamond the mean, the thin line min to max. Rows are ordered by median, most points first. Hover a dot for the week and opponent. Tap teams to add or remove them; the dotted line is the league average per team-week."
          : ". Starts with " + (mode === "offense" ? "the teams your players belong to" : "the defenses your players face this week") + " at the position; tap teams to add or remove them. The dotted line is the league average per team-week.") +
        (pos === "DST" ? (mode === "offense" ? " For DST the team shown is the defense." : " For DST the team shown is the offense.") : "");
      const cs = getComputedStyle(document.documentElement);
      const ink = cs.getPropertyValue("--ink-700").trim() || "#555";
      const grid = cs.getPropertyValue("--border").trim() || "#ddd";
      const leagueColor = cs.getPropertyValue("--ink-900").trim() || "#1b1b18";
      // Weekly lines can sit on top of each other, so look-alike teams get primary/secondary combos. The
      // distribution view gives every team its own row, so each keeps its primary color.
      const cardBg = cs.getPropertyValue("--card");
      const colorMap = isSvgStyle
        ? new Map(chosen.map((t) => [t, chartTeamColor(t, cardBg)]))
        : assignTeamColors(chosen, cardBg);
      const oddHtml = lastN && lastN < 8
        ? `<p class="muted small">Odd shapes needs at least 8 games per team - widen the Games slider.</p>`
        : oddShapesHtml(oddShapes(pos, mode, data, teams, lastN), cardBg);
      const chips = teams
        .map((t) => {
          const on = compareTeams.has(t);
          const col = colorMap.get(t);
          return `<button class="player-chip ${on ? "selected" : ""}" data-compare-team="${escapeHtml(t)}"${on ? ` style="background:${col};border-color:${col};color:#fff"` : ""}>${escapeHtml(teamCode(t))}</button>`;
        })
        .join("");
      let distHtml = "";
      if (isSvgStyle) {
        const rows = chosen.map((t) => {
          const sr = chartSeriesFor(t, pos, data, mode, lastN);
          const games = sr.weeks.map((w, i) => ({ week: w, opp: sr.opponents[i], points: sr.points[i], exp: sr.oppAvg[i] })).filter((g) => g.points !== null && g.points !== undefined);
          // Upcoming opponent: this week's entry (it has an opponent but no points yet); none = bye.
          const cwk = Number(data.meta?.current_week);
          const ni = sr.weeks.findIndex((w, i) => Number(w) === cwk && (sr.points[i] === null || sr.points[i] === undefined));
          return { team: t, color: colorMap.get(t), games, next: ni >= 0 ? sr.opponents[ni] : null, nextWeek: ni >= 0 ? sr.weeks[ni] : null, nextExp: ni >= 0 ? sr.oppAvg[ni] : null };
        });
        // Most points first (by median): the softest defenses / hottest offenses sit at the top.
        const med = (r) => {
          const v = r.games.map((g) => g.points).sort((a, b) => a - b);
          return v.length ? (v.length % 2 ? v[(v.length - 1) / 2] : (v[v.length / 2 - 1] + v[v.length / 2]) / 2) : -1;
        };
        rows.sort((a, b) => med(b) - med(a));
        distHtml = rows.length
          ? (style === "zoom"
            ? zoomSvg(rows.filter((r) => r.games.length).slice(0, 5), teamCode)
            : distributionSvg(rows, chartSeriesFor("", pos, data, mode, lastN).leagueAvg, teamCode, logosSelect.value === "all"))
          : `<p class="muted small">Pick one or more teams above.</p>`;
      }
      wrap.innerHTML = `<div class="player-picker">${chips}</div>${oddHtml}${isSvgStyle ? distHtml : `<div class="matchups-chart" style="position:relative;height:320px"><canvas id="matchups-chart-canvas"></canvas></div>`}${compareTableHtml(chosen, pos, data, mode, lastN)}`;
      wrap.querySelectorAll("[data-compare-team]").forEach((b) =>
        b.addEventListener("click", () => {
          const t = b.dataset.compareTeam;
          if (compareTeams.has(t)) compareTeams.delete(t);
          else compareTeams.add(t);
          draw();
        })
      );
      wrap.querySelectorAll("[data-odd-team]").forEach((b) =>
        b.addEventListener("click", () => {
          // Jump to the zoomed view of just that team (the chips above bring the others back).
          compareTeams.clear();
          compareTeams.add(b.dataset.oddTeam);
          cstyleSelect.value = "zoom";
          draw();
          wrap.querySelector("svg")?.scrollIntoView({ behavior: "smooth", block: "start" });
        })
      );
      const canvas = wrap.querySelector("#matchups-chart-canvas");
      if (canvas && window.Chart) {
        const all = chosen.map((t) => ({ t, s: chartSeriesFor(t, pos, data, mode, lastN) }));
        const base = chartSeriesFor("", pos, data, mode, lastN);
        const weekSet = new Set();
        all.forEach(({ s: x }) => x.weeks.forEach((w) => weekSet.add(w)));
        // With nothing picked yet, still span the season so the league line shows.
        if (!all.length) {
          const detail = pos === ALL_POS ? allPositionsDetail(data) : (data.pointsAgainst || {})[pos] || { current: {}, prior: {} };
          const hasCur = Object.values(detail.current || {}).some((m) => Object.keys(m).length > 0);
          Object.values(hasCur ? detail.current : detail.prior || {}).forEach((m) =>
            Object.entries(m).forEach(([w, e]) => { if (e.points !== null && e.points !== undefined) weekSet.add(Number(w)); })
          );
        }
        const weeks = [...weekSet].sort((a, b) => a - b);
        // Colors are chosen jointly (primary vs secondary per team, best-separated combination - see
        // assignTeamColors); every line also gets its own point shape and, past six teams, a dash pattern.
        const STYLES = ["circle", "rect", "triangle", "rectRot", "star", "crossRot"];
        const DASHES = [[], [8, 4], [2, 3], [10, 3, 2, 3]];
        const datasets = all.map(({ t, s: x }, idx) => {
          const col = colorMap.get(t);
          const byWeek = new Map(x.weeks.map((w, i) => [w, i]));
          return {
            label: teamCode(t), borderColor: col, backgroundColor: col, tension: 0.2, spanGaps: true,
            borderWidth: 1.5, pointStyle: STYLES[idx % STYLES.length], pointRadius: 3, pointHoverRadius: 5, borderDash: DASHES[Math.floor(idx / STYLES.length) % DASHES.length].length ? DASHES[Math.floor(idx / STYLES.length) % DASHES.length] : [],
            data: weeks.map((w) => (byWeek.has(w) ? x.points[byWeek.get(w)] : null)),
            opps: weeks.map((w) => (byWeek.has(w) ? x.opponents[byWeek.get(w)] : null)),
          };
        });
        if (base.leagueAvg !== null) {
          datasets.push({
            label: "League Avg", data: weeks.map(() => base.leagueAvg),
            borderColor: leagueColor, backgroundColor: leagueColor, borderDash: [2, 4], borderWidth: 1, pointRadius: 0, pointHoverRadius: 0, tension: 0,
          });
        }
        chartInstance = new window.Chart(canvas.getContext("2d"), {
          type: "line",
          data: { labels: weeks.map((w) => String(w)), datasets },
          options: {
            maintainAspectRatio: false,
            color: ink,
            interaction: { mode: "index", intersect: false },
            plugins: {
              legend: { labels: { color: ink, usePointStyle: true } },
              tooltip: {
                callbacks: {
                  title: (items) => (items.length ? `Wk ${items[0].label}` : ""),
                  label: (c) => {
                    const o = c.dataset.opps?.[c.dataIndex];
                    return `${c.dataset.label}: ${fmt(c.parsed.y, 1)}${o ? ` (vs ${teamCode(o)})` : ""}`;
                  },
                },
              },
            },
            scales: {
              x: { ticks: { color: ink, autoSkip: false }, grid: { color: grid }, title: { display: true, text: "Week", color: ink } },
              y: { ticks: { color: ink }, grid: { color: grid }, title: { display: true, text: "Fantasy points", color: ink } },
            },
          },
        });
      }
      return;
    }

    if (view === "chart") {
      const mode = chartModeSelect.value;
      const probe = chartSeriesFor("", pos, data, mode);
      const prevTeam = teamSelect.value;
      teamSelect.innerHTML = probe.teams.map((t) => `<option value="${escapeHtml(t)}">${escapeHtml(teamCode(t))}</option>`).join("");
      if (probe.teams.includes(prevTeam)) teamSelect.value = prevTeam;
      if (pendingChartTeam && probe.teams.includes(pendingChartTeam)) teamSelect.value = pendingChartTeam;
      pendingChartTeam = null;
      const series = chartSeriesFor(teamSelect.value, pos, data, mode);
      help.textContent =
        mode === "offense"
          ? "Points this team's position group scored each week, vs. the average that week's opposing defense allows at the position in its other games - above the dashed line means the offense beat what that defense usually gives up. " +
            (pos === "DST" ? "For DST the team shown is the defense." : "")
          : "Points this defense allowed each week at the position, vs. the average that week's opponent scores at the position in its other games - above the dashed line means the defense gave up more than that offense usually does. " +
            (pos === "DST" ? "For DST the team shown is the offense." : "");
      wrap.innerHTML = series.weeks.length
        ? `<div class="matchups-chart" style="position:relative;height:320px"><canvas id="matchups-chart-canvas"></canvas></div>`
        : `<p class="muted small">No weekly results available yet.</p>`;
      const canvas = wrap.querySelector("#matchups-chart-canvas");
      if (canvas && window.Chart) {
        const cs = getComputedStyle(document.documentElement);
        const ink = cs.getPropertyValue("--ink-700").trim() || "#555";
        const grid = cs.getPropertyValue("--border").trim() || "#ddd";
        // The charted team's own color for its line; the opponent-average line is a neutral gray.
        const teamColor = chartTeamColor(teamSelect.value, cs.getPropertyValue("--card"));
        const avgColor = cs.getPropertyValue("--ink-500").trim() || "#7a7a73";
        const leagueColor = cs.getPropertyValue("--ink-900").trim() || "#1b1b18"; // flat benchmark: dotted, no markers
        chartInstance = new window.Chart(canvas.getContext("2d"), {
          type: "line",
          data: {
            labels: series.weeks.map((w, i) => `${w} ${teamCode(series.opponents[i])}`),
            datasets: [
              { label: `${teamSelect.value} ${pos} points ${mode === "offense" ? "scored" : "allowed"}`, data: series.points, borderColor: teamColor, backgroundColor: teamColor, tension: 0.2, borderWidth: 1.5, pointRadius: 3 },
              {
                label: mode === "offense" ? "Opponent defense's avg allowed (their other games)" : "Opponent's season avg (their other games)",
                data: series.oppAvg, borderColor: avgColor, backgroundColor: avgColor, borderDash: [6, 4], tension: 0.2, borderWidth: 1.5, pointRadius: 3,
              },
              ...(series.leagueAvg === null
                ? []
                : [
                    {
                      label: "League Avg",
                      data: series.weeks.map(() => series.leagueAvg),
                      borderColor: leagueColor, backgroundColor: leagueColor, borderDash: [2, 4], borderWidth: 1, pointRadius: 0, pointHoverRadius: 0, tension: 0,
                    },
                  ]),
            ],
          },
          options: {
            maintainAspectRatio: false,
            color: ink,
            plugins: { legend: { labels: { color: ink } } },
            scales: {
              // Every week gets its own label ("Wk N OPP"), written vertically (perpendicular to the axis) so none are skipped on a phone.
              x: { ticks: { color: ink, autoSkip: false, minRotation: 90, maxRotation: 90 }, grid: { color: grid } },
              y: { ticks: { color: ink }, grid: { color: grid }, title: { display: true, text: "Fantasy points", color: ink } },
            },
          },
        });
      }
      return;
    }

    if (view === "schedule") {
      help.textContent =
        "Each team's position group's schedule: the average of the opposing defenses' season numbers (+/- vs. what the offenses they faced normally score, or raw points allowed per game) over the window. Rank 1 = softest schedule. For DST the row is the team's defense, facing offenses. Fantasy playoff weeks come from this league's settings.";
      const schedKey = `${schedPosSelect.value}|${windowSelect.value}`;
      if (schedKey !== lastSchedKey) {
        sortState = { key: null, dir: 1, lastKey: null };
        lastSchedKey = schedKey;
      }
      if (schedPosSelect.value === "summary") {
        wrap.innerHTML = scheduleStrengthTable(data, positions, windowSelect.value, metricSelect.value, sortState);
      } else {
        help.textContent =
          "Each team's position group, week by week: the opponent (@ = away), that defense's number (+/- vs. what the offenses it faces normally score, or raw points allowed per game) and its rank among defenses at the position - 1 = softest matchup. Avg is the window's average. BYE = no game. Click a cell for that defense's points-against detail. Pick All positions for the summary table.";
        wrap.innerHTML = scheduleWeeklyGrid(data, schedPosSelect.value, windowSelect.value, metricSelect.value, sortState);
      }
    } else if (view === "week") {
      help.textContent = '"Opp Avg" is what this defense\'s opponents scored on average against everyone ELSE (excluding their own game against this defense) - "Adjusted" scales Raw Avg by that same strength-of-opponent factor.';
      wrap.innerHTML =
        pos === ALL_POS
          ? paByWeekTable(allPositionsByWeek(data), sortState, false)
          : paByWeekTable((data.recentResults || { by_position: {} }).by_position[pos] || {}, sortState);
    } else {
      // "Expected" reads matchups.json's "_expected" sibling (see
      // engine/pipeline.py) - built the same way as the real table, just fed
      // ffopportunity's expected-stat rows instead of actual ones. It has no
      // K/DST entries at all (no ffopportunity model for either - see
      // engine/expected_points.py) - those columns simply render as "-" via
      // paByPositionTable's own existing missing-data handling, same as any
      // other position/team with no data this week.
      help.textContent =
        sourceSelect.value === "expected"
          ? "1 = easiest matchup, higher = tougher (expected, based on opponent-faced opportunity; kickers use each kick's NFL-wide make probability - no DST model exists, so that column shows no data)"
          : "1 = easiest matchup, higher = tougher" +
            (typeSelect.value === "add" ? ". Opp-Adjusted (+/-) = points allowed minus what the offenses faced normally score at the position (their other games); +3.2 means this defense gives up 3.2 more per game than expected." : "");
      const source = sourceSelect.value === "expected" ? data.matchups._expected || {} : data.matchups;
      // The opponents' average each team's +/- is measured against: the actual Opp Avg for the Actual
      // source; for Expected, recovered from that source's own pa_factor (see expectedOppAvg).
      const oppAvgFor = (p, t) =>
        sourceSelect.value === "expected"
          ? expectedOppAvg(source, p, t)
          : (((data.recentResults || { by_position: {} }).by_position[p] || {})[t] || {}).opp_avg_excl ?? null;
      wrap.innerHTML = paByPositionTable(source, positions, basisSelect.value, typeSelect.value, sortState, oppAvgFor);
    }

    wrap.querySelectorAll("tr[data-team], td[data-team]").forEach((el) => {
      el.addEventListener("click", () => {
        const team = el.dataset.team;
        const p = el.dataset.pos || pos;
        if (team) openPointsAgainstModal(team, p, data);
      });
    });
    // Chart icon: jump to the PA Chart for this team at the position now selected.
    wrap.querySelectorAll("[data-chart-team]").forEach((icon) => {
      const go = (e) => {
        e.stopPropagation();
        pendingChartTeam = icon.dataset.chartTeam;
        viewSelect.value = "chart";
        draw();
      };
      icon.addEventListener("click", go);
      icon.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          go(e);
        }
      });
    });
    wrap.querySelectorAll("th[data-sort-key]").forEach((th) => {
      th.addEventListener("click", () => {
        toggleSort(sortState, th.dataset.sortKey);
        draw();
      });
    });
  };
  posSelect.addEventListener("change", draw);
  viewSelect.addEventListener("change", draw);
  basisSelect.addEventListener("change", draw);
  typeSelect.addEventListener("change", draw);
  sourceSelect.addEventListener("change", draw);
  teamSelect.addEventListener("change", draw);
  chartModeSelect.addEventListener("change", draw);
  cstyleSelect.addEventListener("change", draw);
  logosSelect.addEventListener("change", draw);
  lastnInput.addEventListener("input", draw);
  windowSelect.addEventListener("change", draw);
  schedPosSelect.addEventListener("change", draw);
  metricSelect.addEventListener("change", draw);
  draw();
}
