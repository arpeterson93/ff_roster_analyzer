import { fmt, escapeHtml, getYourTeam, consumePendingTrade } from "./state.js";
import { POSITION_COLOR, sortByPositionOrder, sortSlots, teamLabel } from "./colors.js";
import { openPlayerModal } from "./playermodal.js";

export function buildPlayersMap(data) {
  const map = {};
  data.players.forEach((p) => {
    const weekly = {};
    (p.weekly || []).forEach((w) => {
      weekly[w.week] = w.projected;
    });
    // value_delta rides along for docs/js/trade.js's tradeSuggestions - its
    // cheap pre-filter heuristic reads it (see that function's own comment
    // for why a raw ros_total swing can't substitute here). starting_value/
    // depth_value ride along too, purely for rosterTable's own Starting/
    // Depth/Total display below - nothing else here reads them.
    map[p.id] = {
      position: p.position, weekly, ros_total: p.ros_total, value_delta: p.value_delta,
      starting_value: p.starting_value, depth_value: p.depth_value,
    };
  });
  return map;
}

// Playoff-odds sim context (docs/js/playoffodds.js), one per Trade tab render:
// inputs are built once, the no-trade baseline run is cached (every trade
// compares against the same one). `trade()` returns {a, b, field} for the two
// teams or null when there's nothing to simulate (offseason, regular season
// over) / the odds file didn't load.
function makeOddsContext(data) {
  let inputs;
  let baseline = null;
  const ctx = {
    getInputs() {
      if (inputs === undefined) {
        try {
          inputs = window.FFOdds
            ? window.FFOdds.buildInputs({ meta: data.meta, standings: data.standings, schedule: data.schedule, lineups: data.lineups, live: data.live, players: data.players })
            : null;
        } catch (err) {
          console.error("playoff odds inputs failed", err);
          inputs = null;
        }
      }
      return inputs;
    },
    baseline() {
      if (!baseline) baseline = window.FFOdds.simulate(ctx.getInputs(), null);
      return baseline;
    },
    trade(teamAId, teamBId, result) {
      try {
        if (!ctx.getInputs()) return null;
        const out = window.FFOdds.evaluateTrade(ctx.getInputs(), teamAId, teamBId, result, undefined, ctx.baseline());
        if (!out[teamAId].before || !out[teamBId].before) return null;
        return { a: out[teamAId], b: out[teamBId], field: out.field };
      } catch (err) {
        console.error("playoff odds failed", err);
        return null;
      }
    },
  };
  return ctx;
}

function oddsPct(v) {
  const p = v * 100;
  return `${p >= 10 || p === 0 ? p.toFixed(0) : p.toFixed(1)}%`;
}

// Small signed "+6.3 pts" span, green/red, or a muted "no change".
function oddsDeltaSpan(delta) {
  const d = delta * 100;
  if (Math.abs(d) < 0.05) return `<span class="small muted">no change</span>`;
  return `<span class="small ${d > 0 ? "delta-up" : "delta-down"}">${d > 0 ? "+" : "−"}${Math.abs(d).toFixed(1)} pts</span>`;
}

// New odds with the change beneath it (one table cell's worth).
function oddsCellHtml(side) {
  if (!side) return "–";
  return `${oddsPct(side.after.playoff)}<div>${oddsDeltaSpan(side.after.playoff - side.before.playoff)}</div>`;
}

function rosterIds(data, teamId) {
  return data.players.filter((p) => p.fantasy_team_id === teamId).map((p) => p.id);
}

// {position: [{id, position, weekly, ros_total}]} for every unrostered
// player - the same free-agent pool engine/team_strength.py's trade_targets
// already streams from server-side (see evaluate_with_streaming), now also
// fed into the interactive calculator below so a bye-prone K/DST isn't
// scored as a bigger loss/gain than the wire would actually allow. Built
// once per render, not per evaluate() call - data.players doesn't change
// while the calculator is open.
export function buildFreeAgentsByPos(data) {
  const byPos = {};
  data.players.forEach((p) => {
    if (p.fantasy_team_id !== null) return;
    const weekly = {};
    (p.weekly || []).forEach((w) => {
      weekly[w.week] = w.projected;
    });
    if (!byPos[p.position]) byPos[p.position] = [];
    byPos[p.position].push({ id: p.id, position: p.position, weekly, ros_total: p.ros_total });
  });
  return byPos;
}

// Value = lineup-delta (next-man-down, already waiver-inclusive - see
// engine/team_strength.py's depth_values_by_week), not raw ROS points - a
// player's value to a trade is what your lineup would actually lose without
// them, not just their season point total.
function nmdValue(p) {
  return p.value_delta ?? 0;
}

function sortedRoster(players, sortMode) {
  const list = players.slice();
  if (sortMode === "position") {
    return list.sort((a, b) => sortByPositionOrder(a, b, (p) => p.position) || nmdValue(b) - nmdValue(a));
  }
  return list.sort((a, b) => nmdValue(b) - nmdValue(a));
}

// Row click opens the player modal (same convention as Rankings/Start-Sit) -
// trade "gives" selection stays a dedicated checkbox in its own leading
// column instead, so the two clickable purposes never fight over the same
// click.
// The leading control cycles through three states per player: off ->
// included (locked into every suggestion and the manual evaluation) ->
// excluded (never used in any suggestion) -> off. Excluded players stay
// visible but muted/struck through, so the exclusion is obvious at a glance.
function rosterTable(side, playersList, selected, excluded, sortMode) {
  const rows = sortedRoster(playersList, sortMode)
    .map((p) => {
      const isSelected = selected.has(p.id);
      const isExcluded = !isSelected && excluded.has(p.id);
      const color = POSITION_COLOR[p.position] || "#888";
      const state = isSelected ? "include" : isExcluded ? "exclude" : "off";
      const glyph = isSelected ? "&#10003;" : isExcluded ? "&#10005;" : "";
      const title = isSelected
        ? "Included in the trade - click to exclude from all suggestions"
        : isExcluded
          ? "Excluded from all suggestions - click to clear"
          : "Click to include in the trade";
      return `<tr class="clickable-row ${isSelected ? "selected-row" : ""} ${isExcluded ? "excluded-row" : ""}" data-side="${side}" data-id="${p.id}">
        <td><button type="button" class="trade-pick trade-pick-${state}" data-pick data-side="${side}" data-id="${p.id}" aria-label="${title}" title="${title}">${glyph}</button></td>
        <td><span class="pos-tag" style="background:${color}">${p.position}</span> ${escapeHtml(p.name)}</td>
        <td class="muted small">#${p.ros_pos_rank ?? "–"}</td>
        <td>${fmt(p.ros_total, 0)}</td>
        <td>${fmt(p.starting_value, 0)}</td>
        <td>${fmt(p.depth_value, 0)}</td>
        <td>${fmt(nmdValue(p), 0)}</td>
      </tr>`;
    })
    .join("");
  return `<table><thead><tr><th></th><th>Player</th><th>Rank</th><th>ROS</th><th>Starting</th><th>Depth</th><th>Total</th></tr></thead><tbody>${rows}</tbody></table>`;
}

// One row per generated suggestion - names only (positions/colors would be
// nice but add noise at this density; the picker rows above already show
// that detail once a suggestion is selected). Clicking a row is wired
// separately (see wireSuggestionRows) since it needs the live `suggestions`
// array, not just this HTML.
// Desktop keeps Team A gives/Team B gives/A gain/B gain as their own columns
// (".desktop-col"); mobile folds the two "gives" lists and the two gains
// into stacked divs within one column each (".mobile-col") - same "two
// renderings, one breakpoint decides" pattern as Team Strength's Trade
// Targets table (see strength.js's tradeTargetsTable).
function suggestionsTableHtml(suggestions, playersById) {
  if (!suggestions.length) {
    return `<p class="muted small">No trades found that clear the fairness bar for this pair - try locking a player (click a box above) to search around them, or pick a different partner.</p>`;
  }
  const names = (ids) => ids.map((id) => escapeHtml(playersById.get(id)?.name ?? id)).join(", ");
  const hasOdds = suggestions.some((s) => s.odds);
  const rows = suggestions
    .map((s, i) => {
      const giveA = names(s.giveA);
      const giveB = names(s.giveB);
      const gainA = `${s.gainA >= 0 ? "+" : ""}${fmt(s.gainA, 1)}`;
      const gainB = `${s.gainB >= 0 ? "+" : ""}${fmt(s.gainB, 1)}`;
      const oA = s.odds ? oddsCellHtml(s.odds.a) : "";
      const oB = s.odds ? oddsCellHtml(s.odds.b) : "";
      const oddsMobile = s.odds ? `<div>A odds: ${oddsPct(s.odds.a.after.playoff)} ${oddsDeltaSpan(s.odds.a.after.playoff - s.odds.a.before.playoff)}</div><div>B odds: ${oddsPct(s.odds.b.after.playoff)} ${oddsDeltaSpan(s.odds.b.after.playoff - s.odds.b.before.playoff)}</div>` : "";
      return `<tr class="clickable-row" data-suggestion-index="${i}">
        <td class="desktop-col">${giveA}</td>
        <td class="desktop-col">${giveB}</td>
        <td class="mobile-col small"><div>A gives: ${giveA}</div><div>B gives: ${giveB}</div></td>
        <td class="desktop-col">${gainA}</td>
        <td class="desktop-col">${gainB}</td>
        ${hasOdds ? `<td class="desktop-col">${oA}</td><td class="desktop-col">${oB}</td>` : ""}
        <td class="mobile-col small"><div>A gain: ${gainA}</div><div>B gain: ${gainB}</div>${oddsMobile}</td>
      </tr>`;
    })
    .join("");
  return `<table><thead><tr><th class="desktop-col">Team A gives</th><th class="desktop-col">Team B gives</th><th class="mobile-col">Trade</th><th class="desktop-col">A gain</th><th class="desktop-col">B gain</th>${hasOdds ? `<th class="desktop-col" title="Playoff odds after the trade, and the change">A odds</th><th class="desktop-col" title="Playoff odds after the trade, and the change">B odds</th>` : ""}<th class="mobile-col">Gain</th></tr></thead><tbody>${rows}</tbody></table>`;
}

// Small "(+1.2)"/"(-1.2)" span next to a value, green/red by sign - dropped
// entirely for a near-zero change (nothing checked yet, or a slot the trade
// doesn't touch) so the common case stays as quiet as the old table.
function deltaHtml(delta) {
  if (delta === null || delta === undefined || Math.abs(delta) < 0.05) return "";
  const cls = delta > 0 ? "delta-up" : "delta-down";
  return ` <span class="small ${cls}">(${delta > 0 ? "+" : ""}${fmt(delta, 1)})</span>`;
}

// Position | Starting | Depth | Total, one row per real position in
// window.FFTrade.positionValueMatrix's own order (QB, RB, WR, TE, K for a
// standard league) - see that function's docstring in docs/js/trade.js for
// the full derivation. `matrix` reflects whatever roster is passed in -
// the CURRENT roster when nothing's checked, or the post-trade roster once
// givesA/givesB are set, so checking boxes updates this table live the
// same way it updates the picker and the single-trade detail below it.
// `baseline` (optional) is the same team's UNMODIFIED roster matrix, used
// only to print the small green/red delta next to each value - baseline
// itself is never displayed as its own table.
function positionMatrixTableHtml(matrix, baseline) {
  const labels = Object.keys(matrix);
  const sum = (m, key) => labels.reduce((acc, label) => acc + (m[label] ? m[label][key] : 0), 0);
  const teamStarting = sum(matrix, "startingValue");
  const teamDepth = sum(matrix, "depthValue");
  const teamTotal = sum(matrix, "total");
  const rows = labels
    .map((label) => {
      const m = matrix[label];
      const b = baseline ? baseline[label] : null;
      return `<tr>
        <td>${escapeHtml(label)}</td>
        <td>${m.startingValue >= 0 ? "+" : ""}${fmt(m.startingValue, 1)}${b ? deltaHtml(m.startingValue - b.startingValue) : ""}</td>
        <td>${fmt(m.depthValue, 1)}${b ? deltaHtml(m.depthValue - b.depthValue) : ""}</td>
        <td><strong>${m.total >= 0 ? "+" : ""}${fmt(m.total, 1)}</strong>${b ? deltaHtml(m.total - b.total) : ""}</td>
      </tr>`;
    })
    .join("");
  return `<table><thead><tr><th>Position</th><th>Starting</th><th>Depth</th><th>Total</th></tr></thead><tbody>${rows}</tbody>
    <tfoot><tr>
      <td>Team total</td>
      <td><strong>${teamStarting >= 0 ? "+" : ""}${fmt(teamStarting, 1)}</strong>${baseline ? deltaHtml(teamStarting - sum(baseline, "startingValue")) : ""}</td>
      <td><strong>${fmt(teamDepth, 1)}</strong>${baseline ? deltaHtml(teamDepth - sum(baseline, "depthValue")) : ""}</td>
      <td><strong>${teamTotal >= 0 ? "+" : ""}${fmt(teamTotal, 1)}</strong>${baseline ? deltaHtml(teamTotal - sum(baseline, "total")) : ""}</td>
    </tr></tfoot></table>`;
}

// Renders window.FFTrade.applyRosterConstraints' own transactions list -
// hypothetical moves the calc had to make to keep the post-trade roster
// legal (a forced cut once over the real ESPN roster cap, or a same-
// position free-agent pickup once a position was left with nobody
// rostered at all - see that function's own docstring). Styled distinctly
// (same accent language as rankings.js's live-FAAB override) so these
// never read as an actual player in the trade itself.
function rosterTransactionsHtml(transactions, playersById) {
  if (!transactions.length) return "";
  const rows = transactions.map((t) => {
    const p = playersById.get(t.playerId);
    const name = p ? escapeHtml(p.name) : escapeHtml(t.playerId);
    const pos = p ? ` <span class="muted small">(${escapeHtml(p.position)})</span>` : "";
    return t.type === "add"
      ? `<li class="faab-live" title="Hypothetical: no one was rostered at this position, so the calc added the best available free agent">+ Add (FA): ${name}${pos}</li>`
      : `<li class="delta-down" title="Hypothetical: the roster was over the real ESPN roster cap, so the lowest-value player was cut">&minus; Cut: ${name}${pos}</li>`;
  });
  return `<ul class="small roster-transactions">${rows.join("")}</ul>`;
}

// Runs the (potentially multi-second, fully unlocked) search - see
// docs/js/trade.js's tradeSuggestions for why this can be slow with nothing
// locked, and fast once players are. The setTimeout lets the "Generating..."
// message actually paint before the synchronous search blocks the main
// thread - without it the browser would freeze straight from the click with
// no feedback at all until the search finishes.
function generateSuggestions(suggestionsEl, data, state, rostA, rostB, freeAgentsByPos, playersById, draw, oddsCtx) {
  suggestionsEl.innerHTML = `<p class="muted small">Generating suggestions...</p>`;
  setTimeout(() => {
    const players = buildPlayersMap(data);
    const weeks = [];
    for (let w = data.meta.current_week; w <= data.meta.final_week; w++) weeks.push(w);
    const suggestions = window.FFTrade.tradeSuggestions({
      rosterA: rostA.map((p) => p.id), rosterB: rostB.map((p) => p.id),
      lockedA: [...state.givesA], lockedB: [...state.givesB],
      excludedA: [...state.excludedA], excludedB: [...state.excludedB],
      players, freeAgentsByPos, weeks,
      slots: data.meta.slots, eligibility: data.meta.slot_eligibility,
      rosterSize: data.meta.roster_size,
    });
    // Playoff odds for each suggestion (same lineup-optimizer evaluation + sim
    // the single-trade card uses) - ~15 rows, so cheap enough to do inline.
    if (oddsCtx.getInputs()) {
      suggestions.forEach((sg) => {
        const result = window.FFTrade.evaluateTradeWithStreaming({
          givesA: sg.giveA, givesB: sg.giveB, rosterA: rostA.map((p) => p.id), rosterB: rostB.map((p) => p.id),
          players, freeAgentsByPos, weeks, slots: data.meta.slots, eligibility: data.meta.slot_eligibility,
        });
        sg.odds = oddsCtx.trade(state.teamA, state.teamB, result);
      });
    }
    state.suggestions = suggestions;
    suggestionsEl.innerHTML = suggestionsTableHtml(suggestions, playersById);
    wireSuggestionRows(suggestionsEl, suggestions, state, draw);
  }, 0);
}

// Picking a suggestion sets the SAME givesA/givesB the manual checkboxes
// drive - draw() re-renders the pickers with those boxes checked and the
// single-trade evaluation below updates to match, exactly the "check the
// boxes so you can quickly assess" flow this was built for. It also means
// the next "Refresh" locks in this whole trade, not just the original pick -
// an incremental build-it-up workflow, not a one-shot list.
function wireSuggestionRows(suggestionsEl, suggestions, state, draw) {
  suggestionsEl.querySelectorAll("tr[data-suggestion-index]").forEach((row) => {
    row.addEventListener("click", () => {
      const s = suggestions[Number(row.dataset.suggestionIndex)];
      state.givesA = new Set(s.giveA);
      state.givesB = new Set(s.giveB);
      draw();
    });
  });
}

// League-wide tools (trade block / position needs): one row per partner
// team, best offer first (see window.FFTrade.tradeBlockOffers /
// positionNeedTrades). Rows are clickable (wireLeagueTradeRows) and load that
// exact trade into the calculator above. Same desktop/mobile column pairing
// as suggestionsTableHtml.
function leagueTradesTableHtml(rows, playersById, teamsById, emptyMessage) {
  if (!rows.length) return `<p class="muted small">${emptyMessage}</p>`;
  const names = (ids) => ids.map((id) => escapeHtml(playersById.get(id)?.name ?? id)).join(", ");
  const signed = (v) => `${v >= 0 ? "+" : ""}${fmt(v, 1)}`;
  const hasNeed = rows.some((r) => r.needGain !== undefined);
  const body = rows
    .map((r, i) => {
      const partner = teamsById.get(r.partnerTeamId);
      const give = names(r.giveA);
      const get = names(r.giveB);
      return `<tr class="clickable-row" data-league-trade-index="${i}">
        <td>${escapeHtml(partner ? teamLabel(partner) : r.partnerTeamId)}</td>
        <td class="desktop-col">${give}</td>
        <td class="desktop-col">${get}</td>
        <td class="mobile-col small"><div>Give: ${give}</div><div>Get: ${get}</div></td>
        <td class="desktop-col">${signed(r.gainA)}</td>
        <td class="desktop-col">${signed(r.gainB)}</td>
        <td class="mobile-col small"><div>You: ${signed(r.gainA)}</div><div>Them: ${signed(r.gainB)}</div></td>
        ${hasNeed ? `<td class="${r.needGain > 0 ? "" : "delta-down"}" title="Change in your position value at the positions you picked">${signed(r.needGain)}</td>` : ""}
      </tr>`;
    })
    .join("");
  return `<table><thead><tr><th>Partner</th><th class="desktop-col">You give</th><th class="desktop-col">You get</th><th class="mobile-col">Players</th><th class="desktop-col">Your gain</th><th class="desktop-col">Their gain</th><th class="mobile-col">Gain</th>${hasNeed ? `<th title="Change in your position value at the positions you picked">Need &Delta;</th>` : ""}</tr></thead><tbody>${body}</tbody></table>`;
}

// Runs one of the league-wide searches (one trade search per other team, so
// a few seconds for a full league) - same "paint the message first"
// setTimeout as generateSuggestions. `myTeamId` is always side A.
function runLeagueSearch(el, data, state, myTeamId, kind, playersById, draw) {
  el.innerHTML = `<p class="muted small">Searching every team...</p>`;
  setTimeout(() => {
    const players = buildPlayersMap(data);
    const weeks = [];
    for (let w = data.meta.current_week; w <= data.meta.final_week; w++) weeks.push(w);
    const otherRosters = {};
    data.teams.forEach((t) => {
      if (t.team_id !== myTeamId) otherRosters[t.team_id] = rosterIds(data, t.team_id);
    });
    const common = {
      myRoster: rosterIds(data, myTeamId), otherRosters, players, freeAgentsByPos: buildFreeAgentsByPos(data), weeks,
      slots: data.meta.slots, eligibility: data.meta.slot_eligibility, rosterSize: data.meta.roster_size,
    };
    const rows = kind === "block"
      ? window.FFTrade.tradeBlockOffers({ ...common, blockIds: [...state.blockIds] })
      : window.FFTrade.positionNeedTrades({ ...common, needPositions: [...state.needPositions] });
    if (kind === "block") state.blockResults = rows;
    else state.needResults = rows;
    const empty = kind === "block" ? "No team has a workable offer for those players." : "No trades found that bring back those positions.";
    el.innerHTML = leagueTradesTableHtml(rows, playersById, data.teamsById, empty);
    wireLeagueTradeRows(el, rows, state, myTeamId, draw);
  }, 0);
}

// Playoff-odds trades table: one row per trade, both sides' odds after the
// trade with the change beneath, and the rival the trade hurts most. Rows are
// clickable via wireLeagueTradeRows (they carry partnerTeamId/giveA/giveB).
function oddsTradesTableHtml(rows, playersById, teamsById) {
  if (!rows.length) return `<p class="muted small">No trade found that moves either side's playoff odds - try again later in the season, when each game counts for more.</p>`;
  const names = (ids) => ids.map((id) => escapeHtml(playersById.get(id)?.name ?? id)).join(", ");
  const anyMutual = rows.some((r) => r.mutual);
  const body = rows
    .map((r, i) => {
      const partner = teamsById.get(r.partnerTeamId);
      const give = names(r.giveA);
      const get = names(r.giveB);
      const rival = r.rival && r.rival.delta * 100 <= -0.5
        ? `<span class="small delta-down">${escapeHtml(teamLabel(teamsById.get(r.rival.teamId)))} −${Math.abs(r.rival.delta * 100).toFixed(1)}</span>`
        : `<span class="small muted">–</span>`;
      return `<tr class="clickable-row ${r.mutual ? "" : "muted"}" data-league-trade-index="${i}">
        <td>${escapeHtml(partner ? teamLabel(partner) : r.partnerTeamId)}</td>
        <td class="desktop-col">${give}</td>
        <td class="desktop-col">${get}</td>
        <td class="mobile-col small"><div>Give: ${give}</div><div>Get: ${get}</div></td>
        <td>${oddsCellHtml(r.odds.a)}</td>
        <td>${oddsCellHtml(r.odds.b)}</td>
        <td class="desktop-col">${rival}</td>
      </tr>`;
    })
    .join("");
  const note = anyMutual
    ? ""
    : `<p class="muted small">No trade improves both sides' odds - these are the closest options (one side's odds drop).</p>`;
  return `${note}<table><thead><tr><th>Partner</th><th class="desktop-col">You give</th><th class="desktop-col">You get</th><th class="mobile-col">Players</th><th>Your odds</th><th>Their odds</th><th class="desktop-col" title="The other team whose playoff odds this trade hurts most">Hurts most</th></tr></thead><tbody>${body}</tbody></table>`;
}

// Mutually-beneficial-by-playoff-odds search (from the viewer's team against
// every other team). Stage 1: the existing points-based search proposes ~20
// candidates per partner. Stage 2: each is evaluated with the real lineup
// optimizer and a fast (3k-iteration) playoff sim, ranked by FFOdds.scoreTrade.
// Stage 3: the best dozen are re-simulated at full iterations so the numbers
// shown match the single-trade card. Stage 2 runs in ~40ms slices so the page
// stays responsive and can show progress.
function runOddsSearch(el, data, state, myTeamId, playersById, draw, oddsCtx) {
  const inputs = oddsCtx.getInputs();
  if (!inputs) {
    el.innerHTML = `<p class="muted small">No regular-season games left to simulate.</p>`;
    return;
  }
  const run = (state.oddsRun = (state.oddsRun || 0) + 1);
  el.innerHTML = `<p class="muted small">Generating candidate trades...</p>`;
  setTimeout(() => {
    const players = buildPlayersMap(data);
    const weeks = [];
    for (let w = data.meta.current_week; w <= data.meta.final_week; w++) weeks.push(w);
    const freeAgentsByPos = buildFreeAgentsByPos(data);
    const slots = data.meta.slots;
    const eligibility = data.meta.slot_eligibility;
    const myRoster = rosterIds(data, myTeamId);
    const otherRosters = {};
    data.teams.forEach((t) => {
      if (t.team_id !== myTeamId) otherRosters[t.team_id] = rosterIds(data, t.team_id);
    });
    const candidates = window.FFTrade.perPartnerSuggestions(
      { myRoster, otherRosters, players, freeAgentsByPos, weeks, slots, eligibility, rosterSize: data.meta.roster_size },
      { maxResults: 20 },
    );
    const evalOne = (c, simOpts, baseline) => {
      const result = window.FFTrade.evaluateTradeWithStreaming({
        givesA: c.giveA, givesB: c.giveB, rosterA: myRoster, rosterB: otherRosters[c.partnerTeamId],
        players, freeAgentsByPos, weeks, slots, eligibility,
      });
      const odds = window.FFOdds.evaluateTrade(inputs, myTeamId, c.partnerTeamId, result, simOpts, baseline);
      const sc = window.FFOdds.scoreTrade(odds, myTeamId, c.partnerTeamId, result.sideA.gain, result.sideB.gain);
      return { partnerTeamId: c.partnerTeamId, giveA: c.giveA, giveB: c.giveB, odds: { a: odds[myTeamId], b: odds[c.partnerTeamId] }, ...sc };
    };

    const screen = { iterations: 3000 };
    const screenBase = window.FFOdds.simulate(inputs, null, screen);
    const scored = [];
    let i = 0;
    const step = () => {
      if (!el.isConnected || state.oddsRun !== run) return; // superseded by a newer search / redraw
      const t0 = performance.now();
      while (i < candidates.length && performance.now() - t0 < 40) {
        scored.push(evalOne(candidates[i], screen, screenBase));
        i++;
      }
      if (i < candidates.length) {
        el.innerHTML = `<p class="muted small">Simulating playoff odds... ${i}/${candidates.length} candidate trades</p>`;
        setTimeout(step, 0);
        return;
      }
      const top = window.FFOdds.pickTop(scored, 12, 2);
      const fullBase = oddsCtx.baseline();
      const finals = top.map((c) => evalOne(c, undefined, fullBase));
      finals.sort((x, y) => y.rank - x.rank);
      state.oddsResults = finals;
      el.innerHTML = oddsTradesTableHtml(finals, playersById, data.teamsById);
      wireLeagueTradeRows(el, finals, state, myTeamId, draw);
    };
    step();
  }, 0);
}

// Same hand-off as a Suggested-trades row: set both teams and both sides'
// players, redraw, and scroll the calculator into view.
function wireLeagueTradeRows(el, rows, state, myTeamId, draw) {
  el.querySelectorAll("tr[data-league-trade-index]").forEach((row) => {
    row.addEventListener("click", () => {
      const r = rows[Number(row.dataset.leagueTradeIndex)];
      state.teamA = myTeamId;
      state.teamB = r.partnerTeamId;
      state.givesA = new Set(r.giveA);
      state.givesB = new Set(r.giveB);
      state.excludedA = new Set();
      state.excludedB = new Set();
      state.suggestions = [];
      draw();
      window.scrollTo({ top: document.getElementById("trade-result")?.offsetTop ?? 0, behavior: "smooth" });
    });
  });
}

function weeklyImpactTable(weeklyA, weeklyB, teamAName, teamBName, expandedWeek) {
  const rows = weeklyA
    .map((wa, i) => {
      const wb = weeklyB[i];
      const expanded = expandedWeek === wa.week;
      const summary = `<tr class="clickable-row" data-week="${wa.week}">
        <td class="muted small">${expanded ? "▼" : "▶"}</td>
        <td>${wa.week}</td>
        <td>${fmt(wa.before, 1)} → ${fmt(wa.after, 1)} <span class="${wa.delta >= 0 ? "" : "muted"}">(${wa.delta >= 0 ? "+" : ""}${fmt(wa.delta, 1)})</span></td>
        <td>${fmt(wb.before, 1)} → ${fmt(wb.after, 1)} <span class="${wb.delta >= 0 ? "" : "muted"}">(${wb.delta >= 0 ? "+" : ""}${fmt(wb.delta, 1)})</span></td>
      </tr>`;
      const detail = expanded
        ? `<tr><td colspan="4"><div id="trade-week-lineup-${wa.week}" class="trade-result"></div></td></tr>`
        : "";
      return summary + detail;
    })
    .join("");
  return `<table><thead><tr><th></th><th>Week</th><th>${escapeHtml(teamAName)}</th><th>${escapeHtml(teamBName)}</th></tr></thead><tbody>${rows}</tbody></table>`;
}

// A team's post-trade optimal lineup/bench for one specific week, given the
// exact same streaming-aware DP the totals are computed from
// (window.FFTrade.lineupAssignmentForWeekWithStreaming) - so this always
// agrees with the week-by-week totals shown above it, including which
// position (if any) would actually be streamed from the wire that week
// rather than showing a misleadingly empty slot.
function lineupForWeekHtml(teamName, afterRoster, players, freeAgentsByPos, week, slots, eligibility, playersById) {
  const result = window.FFTrade.lineupAssignmentForWeekWithStreaming(afterRoster, players, freeAgentsByPos, week, slots, eligibility);
  const streamedIds = new Set(result.streamedIds);
  const streamBadge = (id) => (streamedIds.has(id) ? `<span class="pill small stream-badge" title="Not on this roster - the best free agent available that week instead">FA</span>` : "");
  const starterRows = result.starters
    .slice()
    .sort((a, b) => sortSlots(a.instance, b.instance))
    .map((s) => {
      const p = playersById.get(s.id);
      if (!p) return "";
      const color = POSITION_COLOR[p.position] || "#888";
      return `<tr class="${streamedIds.has(s.id) ? "streamed-row" : ""}"><td class="muted small">${s.instance.replace(/\d+$/, "")}</td><td><span class="pos-tag" style="background:${color}">${p.position}</span> ${escapeHtml(p.name)} ${streamBadge(s.id)}</td><td>${fmt((p.weekly || []).find((w) => w.week === week)?.projected, 1)}</td></tr>`;
    })
    .join("");
  const benchRows = result.bench
    .map((id) => playersById.get(id))
    .filter(Boolean)
    .map((p) => `<tr class="muted small"><td></td><td><span class="pos-tag" style="background:${POSITION_COLOR[p.position] || "#888"}">${p.position}</span> ${escapeHtml(p.name)}</td><td>${fmt((p.weekly || []).find((w) => w.week === week)?.projected, 1)}</td></tr>`)
    .join("");
  return `<div class="trade-side"><h3 class="small">${escapeHtml(teamName)} - Wk ${week} (post-trade)</h3><table><tbody>${starterRows}${benchRows}</tbody></table></div>`;
}

// Playoff odds for one side of the trade: the post-trade odds big, and the
// change vs. no trade (plus the old number) beneath in small green/red text.
// `o` is {before: {playoff}, after: {playoff}} from window.FFOdds.evaluateTrade,
// or null when odds can't be computed (offseason / no remaining games).
function playoffOddsHtml(o) {
  if (!o) return "";
  return `<div class="trade-odds" title="Chance of making the playoffs, simulated with this team's weekly projections shifted by the trade (same random draws before and after, so the change is meaningful)">
    <div>Playoff odds: <strong>${oddsPct(o.after.playoff)}</strong></div>
    <div>${oddsDeltaSpan(o.after.playoff - o.before.playoff)} <span class="small muted">(from ${oddsPct(o.before.playoff)})</span></div>
  </div>`;
}

function renderResult(container, result, teamAName, teamBName, ctx) {
  const verdict = result.favors === "even" ? "Roughly even" : result.favors === "a" ? `Favors ${teamAName}` : `Favors ${teamBName}`;
  container.innerHTML = `
    <div class="trade-verdict">${escapeHtml(verdict)}</div>
    <div class="trade-result">
      <div class="trade-side card">
        <h3>${escapeHtml(teamAName)}</h3>
        <div>Lineup total: ${fmt(result.sideA.before, 1)} → ${fmt(result.sideA.after, 1)} (<strong>${result.sideA.gain >= 0 ? "+" : ""}${fmt(result.sideA.gain, 1)}</strong>)</div>
        <div class="muted small">Gives ${fmt(result.sideA.rawGiven, 1)} ROS pts, gets ${fmt(result.sideA.rawReceived, 1)} ROS pts</div>
        ${playoffOddsHtml(ctx.odds && ctx.odds.a)}
      </div>
      <div class="trade-side card">
        <h3>${escapeHtml(teamBName)}</h3>
        <div>Lineup total: ${fmt(result.sideB.before, 1)} → ${fmt(result.sideB.after, 1)} (<strong>${result.sideB.gain >= 0 ? "+" : ""}${fmt(result.sideB.gain, 1)}</strong>)</div>
        <div class="muted small">Gives ${fmt(result.sideB.rawGiven, 1)} ROS pts, gets ${fmt(result.sideB.rawReceived, 1)} ROS pts</div>
        ${playoffOddsHtml(ctx.odds && ctx.odds.b)}
      </div>
    </div>
    <details open>
      <summary class="small">Week-by-week lineup impact - click a week to see the resulting lineup</summary>
      <div class="table-wrap">${weeklyImpactTable(result.sideA.weekly, result.sideB.weekly, teamAName, teamBName, ctx.expandedWeek)}</div>
    </details>
  `;

  if (ctx.expandedWeek !== null) {
    const wrap = container.querySelector(`#trade-week-lineup-${ctx.expandedWeek}`);
    if (wrap) {
      wrap.innerHTML =
        lineupForWeekHtml(teamAName, result.sideA.afterRoster, ctx.players, ctx.freeAgentsByPos, ctx.expandedWeek, ctx.slots, ctx.eligibility, ctx.playersById) +
        lineupForWeekHtml(teamBName, result.sideB.afterRoster, ctx.players, ctx.freeAgentsByPos, ctx.expandedWeek, ctx.slots, ctx.eligibility, ctx.playersById);
    }
  }

  container.querySelectorAll("tr.clickable-row[data-week]").forEach((row) => {
    row.addEventListener("click", () => {
      const w = Number(row.dataset.week);
      ctx.expandedWeek = ctx.expandedWeek === w ? null : w;
      renderResult(container, result, teamAName, teamBName, ctx);
    });
  });
}

export function renderTrade(container, data) {
  const teams = data.teams;
  const playersById = data.playersById;
  const freeAgentsByPos = buildFreeAgentsByPos(data);
  // Team A defaults to the viewer's own team (the trade you're actually
  // considering almost always involves you) - falls back to the first team
  // if this browser hasn't picked one for this league yet (see
  // state.js's getYourTeam).
  const yourTeamId = getYourTeam(data.meta.slug);
  const defaultTeamA = teams.find((t) => t.team_id === yourTeamId)?.team_id ?? teams[0].team_id;
  const defaultTeamB = teams.find((t) => t.team_id !== defaultTeamA)?.team_id ?? defaultTeamA;
  // Team Strength's "Suggested trades" rows queue this (see state.js's
  // setPendingTrade) right before switching to this tab - one-shot, so a
  // later manual visit to this tab doesn't keep re-seeding the same pick.
  const pending = consumePendingTrade();
  const oddsCtx = makeOddsContext(data);

  const state = {
    teamA: pending?.teamA ?? defaultTeamA, teamB: pending?.teamB ?? defaultTeamB,
    givesA: new Set(pending?.givesA || []), givesB: new Set(pending?.givesB || []),
    excludedA: new Set(), excludedB: new Set(),
    sortMode: "position", expandedWeek: null,
    suggestions: [],
    // League-wide tools (always run from the viewer's own team, defaultTeamA).
    blockIds: new Set(), needPositions: new Set(),
    blockResults: [], needResults: [], oddsResults: [], oddsRun: 0,
  };

  function draw(opts) {
    const regenerateSuggestions = !!(opts && opts.regenerateSuggestions);
    const teamA = data.teamsById.get(state.teamA);
    const teamB = data.teamsById.get(state.teamB);
    const rostA = rosterIds(data, state.teamA).map((id) => playersById.get(id)).filter(Boolean);
    const rostB = rosterIds(data, state.teamB).map((id) => playersById.get(id)).filter(Boolean);

    container.innerHTML = `
      <div class="card">
        <h3 style="margin:0 0 8px">League-wide trade tools <span class="muted small">(${escapeHtml(teamLabel(data.teamsById.get(defaultTeamA)))})</span></h3>
        <details ${state.blockResults.length || state.blockIds.size ? "open" : ""}>
          <summary><strong>Trade block</strong> <span class="muted small">- see what each team would offer for your players</span></summary>
          <p class="muted small">Check the players you'd move. Shows the 10 best offers (built from any of the checked players, no incoming player more than twice), plus the best offer from any team not already listed. Click a row to load it into the calculator below.</p>
          <div class="league-pick">${sortedRoster(rosterIds(data, defaultTeamA).map((id) => playersById.get(id)).filter(Boolean), "position")
            .map((p) => `<label class="small" style="margin-right:12px;white-space:nowrap"><input type="checkbox" data-block-pick value="${p.id}" ${state.blockIds.has(p.id) ? "checked" : ""}> ${escapeHtml(p.name)} <span class="muted">${p.position}</span></label>`)
            .join("")}</div>
          <p><button id="league-block-run" type="button">Find offers</button></p>
          <div class="table-wrap" id="league-block-results">${leagueTradesTableHtml(state.blockResults, playersById, data.teamsById, "Pick players and press Find offers.")}</div>
        </details>
        <details ${state.oddsResults.length ? "open" : ""} style="margin-top:8px">
          <summary><strong>Playoff-odds trades</strong> <span class="muted small">- trades that raise both teams' playoff odds</span></summary>
          <p class="muted small">Searches every team for trades where neither side's playoff odds fall (by more than half a point) and at least one rises - ranked by the smaller of the two gains, so balanced deals come first. A team that is already ~0% or ~100% can't move, so it only needs to not lose points. "Hurts most" is the other contender whose odds drop the most. Works best mid-to-late season. Click a row to load it into the calculator below.</p>
          <p><button id="league-odds-run" type="button">Find playoff-odds trades</button></p>
          <div class="table-wrap" id="league-odds-results">${state.oddsResults.length ? oddsTradesTableHtml(state.oddsResults, playersById, data.teamsById) : `<p class="muted small">Press Find playoff-odds trades.</p>`}</div>
        </details>
        <details ${state.needResults.length || state.needPositions.size ? "open" : ""} style="margin-top:8px">
          <summary><strong>Position needs</strong> <span class="muted small">- best trades to upgrade the positions you pick</span></summary>
          <p class="muted small">Pick the positions you want to get stronger at. Each trade brings back at least one player at a picked position. "Need Δ" is the change in your value at those positions (you can send one out if what comes back is better); trades that net a gain rank first, and a team with no gaining trade still shows its closest option in red. Shows the 10 best trades (no incoming player more than twice), plus the best from any team not already listed.</p>
          <div class="league-pick">${data.meta.positions
            .filter((pos) => pos !== "K" && pos !== "DST")
            .map((pos) => `<label class="small" style="margin-right:12px"><input type="checkbox" data-need-pick value="${pos}" ${state.needPositions.has(pos) ? "checked" : ""}> ${pos}</label>`)
            .join("")}</div>
          <p><button id="league-need-run" type="button">Find trades</button></p>
          <div class="table-wrap" id="league-need-results">${leagueTradesTableHtml(state.needResults, playersById, data.teamsById, "Pick positions and press Find trades.")}</div>
        </details>
      </div>
      <div class="card">
        <div class="select-row">
          <span class="filter-group trade-select-group">
            <label class="filter-label">Team A</label>
            <select id="trade-team-a">${teams.map((t) => `<option value="${t.team_id}" ${t.team_id === state.teamA ? "selected" : ""}>${escapeHtml(teamLabel(t))}</option>`).join("")}</select>
          </span>
          <span class="filter-group trade-select-group">
            <label class="filter-label">Team B</label>
            <select id="trade-team-b">${teams.map((t) => `<option value="${t.team_id}" ${t.team_id === state.teamB ? "selected" : ""}>${escapeHtml(teamLabel(t))}</option>`).join("")}</select>
          </span>
          <span class="filter-group trade-select-group">
            <label class="filter-label">Sort</label>
            <select id="trade-sort-mode">
              <option value="position" ${state.sortMode === "position" ? "selected" : ""}>Position</option>
              <option value="value" ${state.sortMode === "value" ? "selected" : ""}>Value</option>
            </select>
          </span>
        </div>
        <div class="trade-result">
          <div class="trade-side">
            <h3>${escapeHtml(teamLabel(teamA))} gives</h3>
            <div class="table-wrap" id="trade-picker-a">${rosterTable("a", rostA, state.givesA, state.excludedA, state.sortMode)}</div>
          </div>
          <div class="trade-side">
            <h3>${escapeHtml(teamLabel(teamB))} gives</h3>
            <div class="table-wrap" id="trade-picker-b">${rosterTable("b", rostB, state.givesB, state.excludedB, state.sortMode)}</div>
          </div>
        </div>
        <div class="card">
          <h3 style="margin:0 0 8px">Team value (starting + depth, per position)</h3>
          <p class="muted small">Points above replacement, per position - reflects the trade as currently checked above, or each team's unmodified roster if nothing's checked yet. Green/red deltas show the change from each team's unmodified roster.</p>
          <div class="trade-result">
            <div class="trade-side">
              <h3>${escapeHtml(teamLabel(teamA))}</h3>
              <div class="table-wrap" id="trade-matrix-a"></div>
            </div>
            <div class="trade-side">
              <h3>${escapeHtml(teamLabel(teamB))}</h3>
              <div class="table-wrap" id="trade-matrix-b"></div>
            </div>
          </div>
        </div>
        <div class="card">
          <div class="select-row">
            <h3 style="margin:0">Suggested trades</h3>
            <button id="trade-suggest-refresh" type="button">Refresh suggestions</button>
          </div>
          <p class="muted small">Click a player's box above once (&#10003;) to lock them into every suggestion below - the rest of each trade is built up around your locks - and click again (&#10005;) to leave them out of all suggestions. "A gain"/"B gain" are Team value totals (above), not the lineup-total numbers shown further down once you pick a trade to inspect in detail.</p>
          <div class="table-wrap" id="trade-suggestions">${suggestionsTableHtml(state.suggestions, playersById)}</div>
        </div>
        <div id="trade-result"></div>
      </div>
    `;

    container.querySelectorAll("[data-block-pick]").forEach((cb) => {
      cb.addEventListener("change", () => {
        if (cb.checked) state.blockIds.add(cb.value);
        else state.blockIds.delete(cb.value);
      });
    });
    container.querySelectorAll("[data-need-pick]").forEach((cb) => {
      cb.addEventListener("change", () => {
        if (cb.checked) state.needPositions.add(cb.value);
        else state.needPositions.delete(cb.value);
      });
    });
    container.querySelector("#league-block-run").addEventListener("click", () => {
      if (!state.blockIds.size) return;
      runLeagueSearch(container.querySelector("#league-block-results"), data, state, defaultTeamA, "block", playersById, draw);
    });
    container.querySelector("#league-need-run").addEventListener("click", () => {
      if (!state.needPositions.size) return;
      runLeagueSearch(container.querySelector("#league-need-results"), data, state, defaultTeamA, "need", playersById, draw);
    });
    container.querySelector("#league-odds-run").addEventListener("click", () => {
      runOddsSearch(container.querySelector("#league-odds-results"), data, state, defaultTeamA, playersById, draw, oddsCtx);
    });
    wireLeagueTradeRows(container.querySelector("#league-odds-results"), state.oddsResults, state, defaultTeamA, draw);
    wireLeagueTradeRows(container.querySelector("#league-block-results"), state.blockResults, state, defaultTeamA, draw);
    wireLeagueTradeRows(container.querySelector("#league-need-results"), state.needResults, state, defaultTeamA, draw);

    container.querySelector("#trade-team-a").addEventListener("change", (e) => {
      state.teamA = Number(e.target.value);
      state.givesA.clear();
      state.excludedA.clear();
      state.suggestions = [];
      draw({ regenerateSuggestions: true });
    });
    container.querySelector("#trade-team-b").addEventListener("change", (e) => {
      state.teamB = Number(e.target.value);
      state.givesB.clear();
      state.excludedB.clear();
      state.suggestions = [];
      draw({ regenerateSuggestions: true });
    });
    container.querySelector("#trade-sort-mode").addEventListener("change", (e) => {
      state.sortMode = e.target.value;
      draw();
    });
    container.querySelector("#trade-suggest-refresh").addEventListener("click", () => {
      generateSuggestions(container.querySelector("#trade-suggestions"), data, state, rostA, rostB, freeAgentsByPos, playersById, draw, oddsCtx);
    });
    if (regenerateSuggestions) {
      generateSuggestions(container.querySelector("#trade-suggestions"), data, state, rostA, rostB, freeAgentsByPos, playersById, draw, oddsCtx);
    } else {
      wireSuggestionRows(container.querySelector("#trade-suggestions"), state.suggestions, state, draw);
    }

    // off -> included -> excluded -> off (see rosterTable's comment).
    function cyclePick(side, id) {
      const gives = side === "a" ? state.givesA : state.givesB;
      const excluded = side === "a" ? state.excludedA : state.excludedB;
      if (gives.has(id)) {
        gives.delete(id);
        excluded.add(id);
      } else if (excluded.has(id)) {
        excluded.delete(id);
      } else {
        gives.add(id);
      }
      draw();
    }
    // Row click opens the player modal (same as Rankings/Start-Sit) - trade
    // "gives" selection is the dedicated leading checkbox's job only (see
    // rosterTable's comment).
    container.querySelectorAll("#trade-picker-a tr[data-id], #trade-picker-b tr[data-id]").forEach((row) => {
      row.addEventListener("click", (e) => {
        if (e.target.closest("[data-pick]")) return; // the pick button handles its own click below
        const player = playersById.get(row.dataset.id);
        if (player) openPlayerModal(player, data);
      });
    });
    container.querySelectorAll("[data-pick]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        cyclePick(btn.dataset.side, btn.dataset.id);
      });
    });

    evaluate();
    renderMatrices();

    // Reflects whatever's currently checked (or the unmodified roster if
    // nothing is) - afterRosters is a no-op when givesA/givesB are empty,
    // so this is always safe to call regardless of evaluate()'s own "pick
    // at least one player" gate above.
    function renderMatrices() {
      const players = buildPlayersMap(data);
      const weeks = [];
      for (let w = data.meta.current_week; w <= data.meta.final_week; w++) weeks.push(w);
      const slots = data.meta.slots;
      const eligibility = data.meta.slot_eligibility;
      const rosterSize = data.meta.roster_size;
      const origA = rostA.map((p) => p.id);
      const origB = rostB.map((p) => p.id);
      const rosters = window.FFTrade.afterRosters([...state.givesA], [...state.givesB], origA, origB);

      // Same constraint resolution on BOTH sides of the before/after
      // comparison (see window.FFTrade.applyRosterConstraints) - a real
      // roster gap (zero players at a startable position) or an over-cap
      // roster is filled/trimmed the same way whether it already existed or
      // this trade just created it, so the delta stays apples-to-apples
      // instead of comparing a "fixed" after against an "as-is" before.
      const baseA = window.FFTrade.applyRosterConstraints({ roster: origA, players, freeAgentsByPos, weeks, slots, eligibility, rosterSize });
      const baseB = window.FFTrade.applyRosterConstraints({ roster: origB, players, freeAgentsByPos, weeks, slots, eligibility, rosterSize });
      const afterA = window.FFTrade.applyRosterConstraints({ roster: rosters.afterRosterA, players, freeAgentsByPos, weeks, slots, eligibility, rosterSize });
      const afterB = window.FFTrade.applyRosterConstraints({ roster: rosters.afterRosterB, players, freeAgentsByPos, weeks, slots, eligibility, rosterSize });

      const baseMatrixA = window.FFTrade.positionValueMatrix({
        teamPlayerIds: baseA.roster, players, freeAgentsByPos, weeks, slots, eligibility,
      });
      const baseMatrixB = window.FFTrade.positionValueMatrix({
        teamPlayerIds: baseB.roster, players, freeAgentsByPos, weeks, slots, eligibility,
      });
      const matrixA = window.FFTrade.positionValueMatrix({
        teamPlayerIds: afterA.roster, players, freeAgentsByPos, weeks, slots, eligibility,
      });
      const matrixB = window.FFTrade.positionValueMatrix({
        teamPlayerIds: afterB.roster, players, freeAgentsByPos, weeks, slots, eligibility,
      });
      // Only the POST-TRADE side's hypothetical moves are shown - what THIS
      // trade requires, not whatever the unmodified roster already lived
      // with (baseline transactions are near-always empty for a real,
      // already-legal roster anyway).
      container.querySelector("#trade-matrix-a").innerHTML =
        positionMatrixTableHtml(matrixA, baseMatrixA) + rosterTransactionsHtml(afterA.transactions, data.playersById);
      container.querySelector("#trade-matrix-b").innerHTML =
        positionMatrixTableHtml(matrixB, baseMatrixB) + rosterTransactionsHtml(afterB.transactions, data.playersById);
    }

    function evaluate() {
      const resultEl = container.querySelector("#trade-result");
      if (!state.givesA.size && !state.givesB.size) {
        resultEl.innerHTML = `<p class="muted small">Pick at least one player from either side.</p>`;
        return;
      }
      const players = buildPlayersMap(data);
      const weeks = [];
      for (let w = data.meta.current_week; w <= data.meta.final_week; w++) weeks.push(w);
      const slots = data.meta.slots;
      const eligibility = data.meta.slot_eligibility;
      const result = window.FFTrade.evaluateTradeWithStreaming({
        givesA: [...state.givesA], givesB: [...state.givesB],
        rosterA: rostA.map((p) => p.id), rosterB: rostB.map((p) => p.id), players, freeAgentsByPos, weeks,
        slots, eligibility,
      });
      const ctx = { expandedWeek: state.expandedWeek, players, freeAgentsByPos, slots, eligibility, playersById: data.playersById, odds: oddsCtx.trade(state.teamA, state.teamB, result) };
      renderResult(resultEl, result, teamLabel(teamA), teamLabel(teamB), ctx);
    }
  }

  draw({ regenerateSuggestions: true });
}
