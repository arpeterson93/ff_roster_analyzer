import { fmt, escapeHtml, getYourTeam } from "./state.js";
import {
  POSITION_COLOR, INJURY_BADGE, impliedTotalCellHtml, opponentCellHtml, sortByPositionOrder, teamLabel,
  pointsWeeksAgo, seasonAvgPoints, seasonTotalPoints, seasonTotalXfp, weatherCellHtml, rosCellHtml, projectedCellHtml,
  snapPct, attPct, tgtPct, airYardPct, shortName, statsWindowStart, statsWindowWeeks, teamCode, formatKickoff,
} from "./colors.js";
import { isIrEligible, waiverLabel, regularWaiverDays, waiverTiming, shortWeekdays } from "./availability.js";
import { openPlayerModal } from "./playermodal.js";
import { openPointsAgainstModal } from "./pointsagainstmodal.js";
import { loadWatchlist, setWatched, WATCHLIST_CHANGED } from "./watchlist.js";
import { STATS_TAB_BLOCKS, blocksForPosition, blockEndIndices, statCellsHtml } from "./statcolumns.js";

const FLEX_POSITIONS = ["RB", "WR", "TE"];

// Overview/Schedule/Stats share one underlying player list, filter row, and
// sort-by-column-header mechanic - only the trailing column set (and, for
// Stats, the header shape) changes per tab. See render() near the bottom
// for how a tab picks its own column set/renderer off this shared base.
const TABS = [
  { key: "overview", label: "Overview" },
  { key: "schedule", label: "Schedule" },
  { key: "projections", label: "Projections" },
  { key: "stats", label: "Stats" },
];

// Stats tab shows the universal skill-position blocks (Passing/Rushing/
// Receiving/Misc) for every filter EXCEPT when narrowed to exactly K or
// DST - those positions' stat vocabulary (FG/PAT, points-allowed/sacks/
// turnovers) doesn't fit that shape at all, so switching to their OWN
// Game-Log block set (blocksForPosition, same one the player modal already
// uses) only makes sense once they're the only thing in view - mixed in
// with skill positions it would just be a wall of "-" for everyone else.
function statsBlocksFor(position) {
  if (position === "K" || position === "DST") return blocksForPosition(position);
  return STATS_TAB_BLOCKS;
}

// The one live WATCHLIST_CHANGED listener (see renderRankings) - replaced on every visit to this tab.
let activeWatchlistListener = null;

function healthBadge(status) {
  const letters = INJURY_BADGE[status];
  return letters ? `<span class="pill small" style="background:var(--red-600)">${letters}</span>` : "";
}

function ownerName(p, teamsById) {
  if (p.fantasy_team_id === null) return waiverLabel(p) || "FA";
  return teamLabel(teamsById.get(p.fantasy_team_id));
}

function weekEntryFor(p, week) {
  return (p.weekly || []).find((w) => w.week === week) || {};
}

function thisWeekEntry(p, currentWeek) {
  return weekEntryFor(p, currentWeek);
}

// Kickoff filter choices: this week's real kickoff times, earliest first, with times within an hour of a window's
// first game folded into it (Sunday's 3:05 and 3:25 are one "or later" choice).
const KICKOFF_WINDOW_MS = 60 * 60 * 1000;
function kickoffWindows(players, currentWeek) {
  const times = players.map((p) => Date.parse(thisWeekEntry(p, currentWeek).kickoff)).filter((t) => !Number.isNaN(t));
  const starts = [];
  [...new Set(times)].sort((a, b) => a - b).forEach((t) => {
    if (!starts.length || t - starts[starts.length - 1] > KICKOFF_WINDOW_MS) starts.push(t);
  });
  return starts.map((t) => new Date(t).toISOString());
}

// filter: "any", "upcoming" (not kicked off yet), or a window's start time (that game or any later one). A player
// with no game this week only passes "any".
function passesKickoff(p, filter, currentWeek) {
  if (filter === "any") return true;
  const t = Date.parse(thisWeekEntry(p, currentWeek).kickoff);
  if (Number.isNaN(t)) return false;
  return filter === "upcoming" ? t > Date.now() : t >= Date.parse(filter);
}

// This league's passing scoring is precise enough (e.g. 0.04/yard) that
// rounding every score to 1 decimal can hide real differences a QB's stat
// line actually earned - but always showing 2 decimals would put a
// pointless trailing zero on every score that doesn't need it. Show 2
// decimals only when the second one is actually nonzero.
function fmtScore(n) {
  if (n === null || n === undefined || Number.isNaN(n)) return "–";
  const twoDp = Number(n).toFixed(2);
  return twoDp.endsWith("0") ? Number(n).toFixed(1) : twoDp;
}

function fmtOrDash(v, d = 1) {
  return v === null || v === undefined ? "–" : fmt(v, d);
}

function fmtPct(v, d = 1) {
  return v === null || v === undefined ? "–" : `${fmt(v * 100, d)}%`;
}

// Star/Rank/Player/Team - identical leftmost columns on every tab (per the
// conversation this was built from). Kept as one shared definition so all
// three tabs render this part pixel-for-pixel the same way.
function commonColumns(data, watched) {
  const yourTeamId = getYourTeam(data.meta.slug);
  return [
    ...(yourTeamId !== null
      ? [{
          key: "_watch", label: "★", sortable: false,
          fmt: (_v, p) => {
            const isWatched = watched.has(p.id);
            return `<span class="watch-star ${isWatched ? "watched" : ""}" data-watch-toggle data-player-id="${p.id}" title="${isWatched ? "Remove from watch list" : "Add to watch list"}">${isWatched ? "★" : "☆"}</span>`;
          },
        }]
      : []),
    {
      key: "ros_overall_rank", label: "RK",
      fmt: (v, p) => (v === null ? "–" : `${v} <span class="muted small">(${p.position}${p.ros_pos_rank ?? "–"})</span>`),
    },
    {
      key: "name", label: "Player", className: "rankings-player-col",
      // full-name/short-name swap to "F. Last" once the Player column has
      // scrolled off the left edge (see #rankings-table-wrap's scroll
      // listener in renderRankings) - same abbreviation Start/Sit's ROS grid
      // and Schedule's symmetric lineup already use on narrow screens, here
      // driven by horizontal SCROLL POSITION instead of viewport width, so
      // the identifying name stays legible a little longer as the row's
      // stat columns scroll into view. rawTd (own complete <td>, not the
      // generic wrapper every other column gets) so the class needed to
      // freeze this column on mobile (see styles.css's ".rankings-player-col")
      // actually lands on the <td>, not just the <th> - the generic wrapper
      // in renderFlatTable/renderStatsTable never applied a column's
      // className to its body cells, only its header.
      rawTd: true,
      fmt: (v, p) => `<td class="rankings-player-col"><span class="pos-tag" style="background:${POSITION_COLOR[p.position] || "#888"}">${p.position}</span> <span class="full-name">${escapeHtml(v)}</span><span class="short-name">${escapeHtml(shortName(v))}</span> ${healthBadge(p.injury_status)}</td>`,
    },
    { key: "nfl_team", label: "Team", fmt: (v) => (v ? teamCode(v) : "–") },
  ];
}

// ---------- Overview ----------

function overviewColumns(data, filters) {
  const cw = data.meta.current_week;
  // Set by engine/pipeline.py's _compute_faab_estimates whenever
  // pull_current_week_bids.py actually ran for this week (reserved "_meta"
  // key, never a real player id) - once true, a player with no same_week
  // entry is a real observed zero (checked ~500 other pooled leagues, none
  // bid on them), not "we don't know" - see the _faab_est/_faab_interest
  // columns below for how that distinction gets used.
  const sameWeekAvailable = !!(data.faabEstimates || {})._meta?.same_week_data_available;
  return [
    {
      key: "_opp", label: "Opp", sortable: false,
      fmt: (_v, p) => `<span data-opp-cell data-team="${escapeHtml(thisWeekEntry(p, cw).opponent || "")}" data-pos="${p.position}">${opponentCellHtml(thisWeekEntry(p, cw))}</span>${filters.kickoff !== "any" ? `<div class="muted small">${formatKickoff(thisWeekEntry(p, cw).kickoff) || ""}</div>` : ""}`,
    },
    {
      // actual is only populated once nflverse has that specific player's
      // real stat line for the week - "-" before their game's been
      // played/ingested, the real number once it has.
      key: "_score", label: "Score",
      fmt: (_v, p) => fmtScore(thisWeekEntry(p, cw).actual?.points),
    },
    // Sorted by the underlying NUMBER (week_pos_rank), not the displayed
    // "RB2"-style label - a string sort would put "RB10" before "RB2".
    { key: "fp_week_pos_rank_label", label: "FP RK", fmt: (v) => v ?? "–" },
    { key: "espn_projected_week", label: "PROJ", fmt: (v) => fmt(v, 1) },
    { key: "_season_avg", label: "Szn", fmt: (_v, p) => fmtOrDash(seasonAvgPoints(p, cw)) },
    { key: "_wk3", label: "3wk", fmt: (_v, p) => fmtOrDash(pointsWeeksAgo(p, 3, cw)) },
    { key: "_wk2", label: "2wk", fmt: (_v, p) => fmtOrDash(pointsWeeksAgo(p, 2, cw)) },
    { key: "_wk1", label: "1wk", fmt: (_v, p) => fmtOrDash(pointsWeeksAgo(p, 1, cw)) },
    {
      key: "_implied_total", label: "ITT", title: "Implied Team Total",
      fmt: (_v, p) => impliedTotalCellHtml(p, thisWeekEntry(p, cw)),
    },
    {
      key: "_weather", label: "Weather", sortable: false,
      fmt: (_v, p) => weatherCellHtml(thisWeekEntry(p, cw)),
    },
    { key: "percent_owned", label: "Own%", fmt: (v) => fmt(v, 1) },
    {
      key: "percent_owned_delta", label: "Own Δ",
      fmt: (v) => (v === null || v === undefined ? "–" : `${v >= 0 ? "+" : ""}${fmt(v, 1)}`),
    },
    { key: "owner", label: "Owner", fmt: (v) => escapeHtml(v) },
    {
      key: "_faab_est", label: "FAAB Est.",
      fmt: (_v, p) => {
        const est = (data.faabEstimates || {})[p.id];
        if (!est) return "–";
        // Real cross-league activity this week beats the historical model
        // outright - it's an observed fact, not an extrapolation - and (per
        // pipeline.py's is_relevant comment) it isn't gated by
        // below_relevance_threshold either: a player too quiet for the k-NN
        // search can still be a real bid target elsewhere.
        if (sameWeekAvailable) {
          const sw = est.same_week;
          if (sw?.conditional_price) {
            // A real median of $0 (common - most winning claims are
            // uncontested) renders as "0.0%" here, one decimal place
            // different from the confirmed-no-activity case's plain "0%"
            // below - not enough on its own to tell the two apart at a
            // glance, so the tooltip spells out the real league count
            // rather than leaving it to that single character.
            const title = `Actual cross-league bid this week - ${sw.leagues_with_activity} other league${sw.leagues_with_activity === 1 ? "" : "s"} had activity on him`;
            return `<span class="faab-live" title="${escapeHtml(title)}">${fmt(sw.conditional_price.median * 100, 1)}%</span>`;
          }
          // Puller ran and found literally nothing on this player - a real
          // zero, not "unknown" - EXCEPT when there's real activity still
          // pending a winner (conditional_price null but sw truthy); that
          // case falls through to the historical estimate below since
          // there's no real price to show yet.
          if (!sw) {
            return `<span class="faab-live" title="No other pooled league had any activity on this player this week">0%</span>`;
          }
        }
        // below_relevance_threshold means the model never actually ran a
        // search for this player (see engine/pipeline.py's is_relevant) -
        // its 0.0 is a hard gate, not a computed estimate.
        if (est.below_relevance_threshold) return `<span class="muted" title="Not enough recent usage to model - see FAAB Lab tab">–</span>`;
        // unranked: FantasyPros ranks him at NEITHER horizon (weekly nor
        // ROS) - no real expert read to model against at all.
        if (est.unranked) return `<span class="muted" title="Not ranked weekly or rest-of-season - no real expert read to model against">–</span>`;
        // single_backing_flag: the WHOLE comp set behind this estimate,
        // however many rows, still traces back to just one real (league,
        // player, week) bid (see engine.pipeline._price_comps_are_single_
        // observation) - one anecdote wearing a k-NN's clothes, not real
        // precedent, so it's masked rather than shown as if it were.
        if (est.single_backing_flag) return `<span class="muted" title="Estimate rests on a single real historical bid - too thin to trust, see FAAB Lab tab">–</span>`;
        // % of effective starting budget IF contested (comp-based MEDIAN
        // method) - not blended with P(bid) (that's the separate INT
        // column below), and not a $ amount.
        const pct = (est.conditional_price || {}).comp_based_median;
        return `${fmt(pct * 100, 1)}%`;
      },
    },
    {
      key: "_faab_interest", label: "INT",
      title: "Leagues with a real winning bid this week / leagues where he was a confirmed free agent this week, across ~500 pooled leagues - falls back to the comp-based P(anyone bids) model when this week's roster snapshot isn't in yet",
      fmt: (_v, p) => {
        const est = (data.faabEstimates || {})[p.id];
        if (!est) return "–";
        // Real leagues_with_bid/leagues_eligible beats the historical model
        // outright, same reasoning as FAAB Est.'s same_week override above -
        // an observed fact, not an extrapolation, and NOT gated by
        // below_relevance_threshold/unranked either (see
        // engine.pipeline._compute_faab_estimates's same_week_availability
        // comment): a player too quiet for the k-NN search can still have a
        // real, confirmed availability count elsewhere. leagues_eligible
        // can be 0 in principle (rostered in every single pooled league) -
        // guarded against here rather than showing a divide-by-zero NaN.
        const avail = est.same_week_availability;
        if (avail && avail.leagues_eligible > 0) {
          const pct = avail.leagues_with_bid / avail.leagues_eligible;
          const title = `${avail.leagues_with_bid} of ${avail.leagues_eligible} pooled leagues where he was a free agent this week had a real winning bid on him`;
          return `<span class="faab-live" title="${escapeHtml(title)}">${fmt(pct * 100, 0)}%</span>`;
        }
        // Only the confirmed-zero case overrides INT below - real activity
        // with no known "eligible leagues" denominator can't produce a real
        // rate (see same_week_signal's own docstring), so INT stays on the
        // historical model whenever there WAS activity this week. In
        // practice this branch is now mostly a defensive fallback for a
        // stale cached run from before same_week_availability existed -
        // both same_week_data_available and same_week_availability_data_
        // available come from the same weekly puller run going forward.
        if (sameWeekAvailable && !est.same_week) {
          return `<span class="faab-live" title="No other pooled league had any activity on this player this week">0%</span>`;
        }
        if (est.below_relevance_threshold) return `<span class="muted" title="Not enough recent usage to model - see FAAB Lab tab">–</span>`;
        if (est.unranked) return `<span class="muted" title="Not ranked weekly or rest-of-season - no real expert read to model against">–</span>`;
        // single_backing_flag is specifically about the PRICE comps (see
        // engine.pipeline._price_comps_are_single_observation) - INT draws
        // from the separate, much larger interest-comp pool, which can be
        // perfectly well-backed even when the price side is this thin, so
        // it's deliberately NOT masked here too (see FAAB Est. above).
        const pct = (est.bid_probability || {}).comp_based_median;
        return `${fmt(pct * 100, 0)}%`;
      },
    },
    {
      key: "_fa_value", label: "Value", title: "Points above replacement - a rostered player's own current starting/depth value, or a free agent's value against the rest of the pool at his position",
      fmt: (_v, p) => (p.value_delta === undefined || p.value_delta === null ? "–" : `${p.value_delta >= 0 ? "+" : ""}${fmt(p.value_delta, 1)}`),
    },
  ];
}

// ---------- Schedule ----------

function scheduleColumns(data) {
  const cw = data.meta.current_week;
  const fw = data.meta.final_week;
  const weeks = [];
  for (let w = cw; w <= fw; w++) weeks.push(w);
  return [
    { key: "reg_schedule_rank", label: "Reg RK", title: "This team's best-remaining-schedule rank at this position, regular season (1 = easiest)", fmt: (v) => v ?? "–" },
    { key: "playoff_schedule_rank", label: "Playoff RK", title: "Same, over the fantasy playoff weeks", fmt: (v) => v ?? "–" },
    { key: "wtd_schedule_rank", label: "Wtd RK", title: "Same, over every remaining week (regular season and fantasy playoffs), with the fantasy playoff weeks counting double", fmt: (v) => v ?? "–" },
    ...weeks.map((w) => ({
      key: `_wk${w}_sched`, label: `Wk ${w}`, rawTd: true,
      fmt: (_v, p) => rosCellHtml(weekEntryFor(p, w), p.position),
    })),
  ];
}

// ---------- Projections ----------

// Same weekly-grid shape as scheduleColumns (one column per remaining week),
// but each cell headlines the actual projected point value (projectedCellHtml)
// instead of the bare matchup rank - "every player's ROS weekly projections
// at a glance" (see the conversation this was built from). ROS total leads
// the grid as a quick summary column, same convention other tabs use.
function projectionsColumns(data) {
  const cw = data.meta.current_week;
  const fw = data.meta.final_week;
  const weeks = [];
  for (let w = cw; w <= fw; w++) weeks.push(w);
  return [
    { key: "ros_total", label: "ROS", fmt: (v) => fmt(v, 0) },
    ...weeks.map((w) => ({
      key: `_wk${w}_proj`, label: `Wk ${w}`, rawTd: true,
      fmt: (_v, p) => projectedCellHtml(weekEntryFor(p, w), p.position),
    })),
  ];
}

// ---------- Stats ----------

// Games actually played inside the Stats tab's range (null for a single
// week, where the column is not shown) - a bye or missed game has no actual.
function gamesPlayed(p, statsWeek, currentWeek) {
  const win = statsWindowWeeks(p, statsWeek, currentWeek);
  if (win === null) return null;
  return (p.weekly || []).filter((w) => win.has(w.week) && w.actual?.stats).length;
}

function statsForWeek(p, statsWeek, currentWeek) {
  const win = statsWindowWeeks(p, statsWeek, currentWeek);
  if (win === null) return weekEntryFor(p, statsWeek).actual?.stats || null;
  // Season = sum of every numeric field across weeks with a real stat row
  // (byes/missed games excluded, same "week < currentWeek with an actual"
  // gate as seasonAvgPoints/seasonTotalPoints) - not position-specific, so
  // a QB's passing totals and a WR's receiving totals both fall out of the
  // exact same loop.
  const played = (p.weekly || []).filter((w) => win.has(w.week) && w.actual?.stats);
  if (!played.length) return null;
  const sum = {};
  for (const w of played) {
    for (const [k, v] of Object.entries(w.actual.stats)) {
      if (typeof v === "number") sum[k] = (sum[k] || 0) + v;
    }
  }
  return sum;
}

function statsFpts(p, statsWeek, currentWeek) {
  const win = statsWindowWeeks(p, statsWeek, currentWeek);
  if (win !== null) return seasonTotalPoints(p, currentWeek, win);
  return weekEntryFor(p, statsWeek).actual?.points ?? null;
}

// Expected-points (xFPTS) twin of statsFpts above - null whenever
// there is no model (DST) or no row for that player-week, same convention as
// statsFpts. Kickers have one (engine/kicker_xpts.py).
function statsXfpts(p, statsWeek, currentWeek) {
  const win = statsWindowWeeks(p, statsWeek, currentWeek);
  if (win !== null) return seasonTotalXfp(p, currentWeek, win);
  return weekEntryFor(p, statsWeek).actual?.xfp_points ?? null;
}

// Points-weighted centroid of WHEN this player's fantasy production
// happened, as a 0-1 fraction of the game's own real length (see engine/
// play_log.py's scoring_time_index, which already normalizes against
// each game's real OT-inclusive duration). A single week reads that
// week's own precomputed centroid_pct straight off data.gameLogPlays;
// "season" rolls every played week's centroid_pct into one figure the
// SAME WAY colors.js's usageShare rolls up Snap%/Tgt%/etc - sum(centroid_pct
// * that week's weight) / sum(weight), weighted by each week's own
// total_points (scoring_time_index's own weight field) so a 30-point week
// counts for more than a token 3-point one, not a plain average of
// already-divided per-week percentages. Returns null (never 0) when
// there's nothing to weight, same as every other stats-tab metric here.
function scoringTimeCentroidPct(p, statsWeek, currentWeek, gameLogPlays) {
  const weeks = (gameLogPlays || {})[p.id] || {};
  const win = statsWindowWeeks(p, statsWeek, currentWeek);
  if (win === null) {
    return weeks[String(statsWeek)]?.scoring_time_index?.centroid_pct ?? null;
  }
  let num = 0, weight = 0;
  for (const [wk, detail] of Object.entries(weeks)) {
    if (!win.has(Number(wk))) continue;
    const sti = detail?.scoring_time_index;
    if (!sti) continue;
    num += sti.centroid_pct * sti.total_points;
    weight += sti.total_points;
  }
  return weight > 0 ? num / weight : null;
}

// G/FPTS/xFPTS: flat columns right after Star/Rank/Player/Team, before the
// grouped stat block - leftmost among the "stats" columns rather than
// trailing after Usage%, so they're visible without scrolling. xFPTS is
// dropped for DST only (no model). Kickers use engine/kicker_xpts.py.
// The TIME (Scoring Time) column lives at the right end of the Usage group
// instead - see statsUsageColumns.
function statsLeadingColumns(data, filters) {
  const cw = data.meta.current_week;
  const sw = filters.statsWeek;
  const fpts = { key: "_fpts", label: "FPTS", fmt: (_v, p) => fmtScore(statsFpts(p, sw, cw)) };
  // Games played - only meaningful across a multi-week range (Season/Last N),
  // so a single-week view drops it.
  const g = { key: "_games", label: "G", title: "Games played in this range (byes and missed games excluded)", fmt: (_v, p) => gamesPlayed(p, sw, cw) ?? "-" };
  const withG = (cols) => (typeof sw === "number" ? cols : [g, ...cols]);
  if (filters.position === "DST") return withG([fpts]);
  const xfpts = { key: "_xfpts", label: "xFPTS", title: "Expected fantasy points - see the implementation plan's D2", fmt: (_v, p) => fmtScore(statsXfpts(p, sw, cw)) };
  const ave = { key: "_ave", label: "AvE", title: "Actual vs expected: FPTS minus xFPTS (positive = outperforming expectation)", fmt: (_v, p) => fmtAve(statsAve(p, sw, cw)) };
  return withG([fpts, xfpts, ave]);
}

// Actual-vs-expected: FPTS - xFPTS over the same window, null when either side is missing.
function statsAve(p, statsWeek, currentWeek) {
  const a = statsFpts(p, statsWeek, currentWeek);
  const x = statsXfpts(p, statsWeek, currentWeek);
  return a === null || a === undefined || x === null || x === undefined ? null : a - x;
}
function fmtAve(v) {
  if (v === null) return "-";
  const r = Math.round(v * 10) / 10;
  return `${r > 0 ? "+" : ""}${r.toFixed(1)}`;
}

// The trailing single-value columns after the grouped stat block (which is
// rendered directly via statCellsHtml, not through this column-def list -
// see renderStatsTable). Snap %/Att %/Tgt % are skill-position usage
// concepts with no K/DST equivalent - dropped entirely (not just blanked)
// once the position filter narrows to one of those, matching the player
// modal's own K/DST game log, which never had a usage row either.
function statsUsageColumns(data, filters) {
  // DST has no per-play attribution at all (see engine/play_log.py), so no
  // TIME either. K keeps TIME (field goals are real timestamped plays) but
  // none of the snap/carry/target shares.
  if (filters.position === "DST") return [];
  const cw = data.meta.current_week;
  const sw = filters.statsWeek;
  const time = {
    key: "_scoring_time", label: "TIME",
    title: "Scoring Time: points-weighted centroid of WHEN this player's fantasy production happened, as a % of the game's real length (including OT). Near 50% is roughly even, centered around halftime; well above that leans on late-game (possibly garbage-time) production. Needs at least 2 real scoring plays to show a value.",
    fmt: (_v, p) => fmtPct(scoringTimeCentroidPct(p, sw, cw, data.gameLogPlays)),
  };
  if (filters.position === "K") return [time];
  return [
    { key: "_snap_pct", label: "Snap%", fmt: (_v, p) => fmtPct(snapPct(p, sw, cw)) },
    { key: "_att_pct", label: "Att%", title: "RB carry share only", fmt: (_v, p) => fmtPct(attPct(p, sw, cw)) },
    { key: "_tgt_pct", label: "Tgt%", fmt: (_v, p) => fmtPct(tgtPct(p, sw, cw)) },
    { key: "_air_yard_pct", label: "AirYd%", fmt: (_v, p) => fmtPct(airYardPct(p, sw, cw)) },
    time,
  ];
}

// ---------- sorting ----------

let sortState = { key: "ros_overall_rank", dir: 1 };

function sortValue(p, key, data, filters) {
  const cw = data.meta.current_week;
  if (key === "owner") return ownerName(p, data.teamsById);
  if (key === "_score") {
    const pts = thisWeekEntry(p, cw).actual?.points;
    return pts === undefined || pts === null ? -Infinity : pts;
  }
  if (key === "fp_week_pos_rank_label") return p.week_pos_rank ?? Infinity;
  // The same number the ITT cell shows (impliedTotalCellHtml): the player's team's implied
  // total this week - for a DST, the opposing offense's. No posted line yet / bye sorts last.
  if (key === "_implied_total") {
    const w = thisWeekEntry(p, cw);
    const total = p.position === "DST" ? w.opponent_implied_total : w.implied_total;
    return total === undefined || total === null ? -Infinity : total;
  }
  if (key === "_season_avg") return seasonAvgPoints(p, cw) ?? -Infinity;
  if (key === "_wk3") return pointsWeeksAgo(p, 3, cw) ?? -Infinity;
  if (key === "_wk2") return pointsWeeksAgo(p, 2, cw) ?? -Infinity;
  if (key === "_wk1") return pointsWeeksAgo(p, 1, cw) ?? -Infinity;
  if (key === "_faab_est" || key === "_faab_interest") {
    const est = (data.faabEstimates || {})[p.id];
    // Mirror the fmt() override in overviewColumns exactly, so sort order
    // always matches what the column actually displays.
    if (key === "_faab_interest" && est?.same_week_availability && est.same_week_availability.leagues_eligible > 0) {
      return est.same_week_availability.leagues_with_bid / est.same_week_availability.leagues_eligible;
    }
    const sameWeekAvailable = !!(data.faabEstimates || {})._meta?.same_week_data_available;
    if (sameWeekAvailable && est) {
      if (key === "_faab_est" && est.same_week?.conditional_price) return est.same_week.conditional_price.median;
      if (!est.same_week) return 0;
    }
    const field = key === "_faab_est" ? "conditional_price" : "bid_probability";
    const pct = est ? (est[field] || {}).comp_based_median : undefined;
    // "-" (no estimate at all, or below the relevance threshold) sorts as
    // a literal 0%, same as a real player estimated at 0% would - not
    // pinned to an extreme, so it interleaves naturally with genuinely low
    // real estimates.
    return pct === undefined || pct === null || Number.isNaN(pct) ? 0 : pct;
  }
  if (key === "_fa_value") {
    return p.value_delta === undefined || p.value_delta === null ? -Infinity : p.value_delta;
  }
  if (key === "_snap_pct") return snapPct(p, filters.statsWeek, cw) ?? -Infinity;
  if (key === "_att_pct") return attPct(p, filters.statsWeek, cw) ?? -Infinity;
  if (key === "_tgt_pct") return tgtPct(p, filters.statsWeek, cw) ?? -Infinity;
  if (key === "_air_yard_pct") return airYardPct(p, filters.statsWeek, cw) ?? -Infinity;
  if (key === "_games") return gamesPlayed(p, filters.statsWeek, cw) ?? -Infinity;
  if (key === "_fpts") return statsFpts(p, filters.statsWeek, cw) ?? -Infinity;
  if (key === "_xfpts") return statsXfpts(p, filters.statsWeek, cw) ?? -Infinity;
  if (key === "_ave") return statsAve(p, filters.statsWeek, cw) ?? -Infinity;
  if (key === "_scoring_time") return scoringTimeCentroidPct(p, filters.statsWeek, cw, data.gameLogPlays) ?? -Infinity;
  // Schedule's per-week heat cells ("_wk12_sched", etc.) - same rank-type
  // convention as fp_week_pos_rank_label above (lower rank = better, so a
  // bye/no-data week sorts as Infinity, the worst possible rank, not 0).
  const schedMatch = /^_wk(\d+)_sched$/.exec(key);
  if (schedMatch) return weekEntryFor(p, Number(schedMatch[1])).rank ?? Infinity;
  // Projections' per-week heat cells ("_wk12_proj", etc.) - a point total,
  // not a rank, so higher is better and a bye/no-data week sorts as
  // -Infinity (the worst possible week), same convention _score/_wk3 etc. use.
  const projMatch = /^_wk(\d+)_proj$/.exec(key);
  if (projMatch) return weekEntryFor(p, Number(projMatch[1])).projected ?? -Infinity;
  // Stats tab's individual grouped-block columns (passing_yards, carries,
  // def_sacks, fg_made_20_29, etc.) - not given their own `if` branches
  // since the key set is large and position-dependent; statsForWeek's own
  // stat dict is authoritative for whatever key the active block set uses.
  // A combined column (a 2-element array key) reaches here as its first
  // element only - see renderStatsTable.
  if (typeof key === "string") {
    const statVal = statsForWeek(p, filters.statsWeek, cw)?.[key];
    if (statVal !== undefined) return statVal;
  }
  return p[key];
}

function sortableThHtml(c) {
  const cls = c.className ? ` class="${c.className}"` : "";
  return `<th data-key="${c.key}"${cls} ${c.title ? `title="${escapeHtml(c.title)}"` : ""}>${c.label}${sortState.key === c.key ? (sortState.dir === 1 ? " ▲" : " ▼") : ""}</th>`;
}

// ---------- row filtering (shared by every tab) ----------

// A three-state filter toggle, same look and cycle as the Trade Calculator's player pickers:
// empty = off, green check = show only these, red cross = hide these. `label` is what shows; `name` is the tooltip.
function triParts(name, value) {
  return {
    state: value === 1 ? "include" : value === -1 ? "exclude" : "off",
    glyph: value === 1 ? "&#10003;" : value === -1 ? "&#10005;" : "",
    hint: value === 1 ? `Showing only ${name} - click to hide them instead` : value === -1 ? `Hiding ${name} - click to clear` : `Click to show only ${name}`,
    aria: `${name}: ${value === 1 ? "only" : value === -1 ? "hidden" : "off"}`,
  };
}
function triFilterHtml(key, label, name, value) {
  const t = triParts(name, value);
  return `<button type="button" class="tri-filter filter-checkbox" data-tri="${key}" data-name="${escapeHtml(name)}" title="${escapeHtml(t.hint)}" aria-label="${escapeHtml(t.aria)}"><span class="trade-pick trade-pick-${t.state}">${t.glyph}</span> ${label}</button>`;
}
// Repaints one toggle in place (the filter row itself is not rebuilt when only the table re-renders).
function triFilterRepaint(btn, value) {
  const t = triParts(btn.dataset.name, value);
  const box = btn.querySelector(".trade-pick");
  box.className = `trade-pick trade-pick-${t.state}`;
  box.innerHTML = t.glyph;
  btn.title = t.hint;
  btn.setAttribute("aria-label", t.aria);
}

function filteredSortedRows(data, filters, watched, targeted) {
  const search = filters.search.trim().toLowerCase();
  const yourTeamId = getYourTeam(data.meta.slug);
  const regularDays = regularWaiverDays(data.players, data.meta);
  let rows = data.players.filter((p) => {
    if (search && !p.name.toLowerCase().includes(search)) return false;
    // My Team is additive, not exclusive: with Ownership (Available/Owned)
    // and/or Watch List/Target also set, show their (AND'd, same as before)
    // match OR My Team's roster - e.g. Available + My Team shows free
    // agents plus your own players, not just whichever filter "wins".
    // The four toggles below are tri-state (see triFilterHtml): 1 = include only those, -1 = exclude them, 0 = off.
    // Excludes are plain ANDs and win over everything (My Team's additive union included).
    if (filters.myTeamOnly === -1 && p.fantasy_team_id === yourTeamId) return false;
    if (filters.watchedOnly === -1 && watched.has(p.id)) return false;
    if (filters.targetOnly === -1 && targeted.has(p.id)) return false;
    if (filters.irOnly === -1 && isIrEligible(p)) return false;
    if (filters.myTeamOnly === 1 || filters.ownership !== "all" || filters.watchedOnly === 1 || filters.targetOnly === 1 || filters.irOnly === 1) {
      const isMyTeam = filters.myTeamOnly === 1 && p.fantasy_team_id === yourTeamId;
      const ownershipOk =
        filters.ownership === "available" ? p.fantasy_team_id === null  // includes players on waivers
        : filters.ownership === "waivers-regular" ? waiverTiming(p, regularDays) === "regular"
        : filters.ownership === "waivers-early" ? waiverTiming(p, regularDays) === "early"
        : filters.ownership === "owned" ? p.fantasy_team_id !== null
        : true;
      const passesAvailWatch =
        (filters.ownership !== "all" || filters.watchedOnly === 1 || filters.targetOnly === 1 || filters.irOnly === 1) &&
        ownershipOk &&
        (filters.irOnly !== 1 || isIrEligible(p)) &&  // rostered or not; stacks with Status (e.g. Available + IR-Eligible)
        (filters.watchedOnly !== 1 || watched.has(p.id)) &&
        (filters.targetOnly !== 1 || targeted.has(p.id));
      if (!isMyTeam && !passesAvailWatch) return false;
    }
    if (filters.team !== "ALL" && p.nfl_team !== filters.team) return false;
    if (!passesKickoff(p, filters.kickoff, data.meta.current_week)) return false;
    if (filters.position === "ALL") return true;
    if (filters.position === "FLEX") return FLEX_POSITIONS.includes(p.position);
    return p.position === filters.position;
  });

  rows = rows.slice().sort((a, b) => {
    let av = sortValue(a, sortState.key, data, filters);
    let bv = sortValue(b, sortState.key, data, filters);
    if (av === null || av === undefined) av = sortState.dir === 1 ? Infinity : -Infinity;
    if (bv === null || bv === undefined) bv = sortState.dir === 1 ? Infinity : -Infinity;
    if (typeof av === "string") return av.localeCompare(bv) * sortState.dir;
    return (av - bv) * sortState.dir;
  });
  return rows;
}

// ---------- table rendering ----------

function wireTableInteractions(wrap, data, watched, onResort) {
  wrap.querySelectorAll("th[data-key]").forEach((th) => {
    th.addEventListener("click", () => {
      const key = th.dataset.key;
      sortState = { key, dir: sortState.key === key ? -sortState.dir : key === "ros_overall_rank" ? 1 : -1 };
      onResort();
    });
  });
  wrap.querySelectorAll("tr[data-player-id]").forEach((row) => {
    row.addEventListener("click", (e) => {
      if (e.target.closest("[data-opp-cell]") || e.target.closest("[data-watch-toggle]")) return;
      const p = data.playersById.get(row.dataset.playerId);
      if (p) openPlayerModal(p, data);
    });
  });
  wrap.querySelectorAll("[data-watch-toggle]").forEach((el) => {
    el.addEventListener("click", (e) => {
      e.stopPropagation();
      const pid = el.dataset.playerId;
      const yourTeamId = getYourTeam(data.meta.slug);
      const nowWatched = !watched.has(pid);
      if (nowWatched) watched.add(pid);
      else watched.delete(pid);
      setWatched(data.meta.slug, yourTeamId, pid, nowWatched);
      onResort();
    });
  });
  wrap.querySelectorAll("[data-opp-cell]").forEach((cell) => {
    cell.addEventListener("click", (e) => {
      e.stopPropagation();
      const team = cell.dataset.team;
      if (team) openPointsAgainstModal(team, cell.dataset.pos, data);
    });
  });
}

// Overview/Schedule: one flat column list, one header row. A column with
// `rawTd: true` (Schedule's weekly heat cells) returns its OWN complete
// <td ...> (background color, data attributes) instead of the plain
// wrapper every other column gets - see colors.js's rosCellHtml.
function renderFlatTable(wrap, data, filters, watched, targeted, cols) {
  const rows = filteredSortedRows(data, filters, watched, targeted);
  const header = cols.map((c) => sortableThHtml(c)).join("");
  const body = rows
    .slice(0, 300)
    .map((p) => {
      const isYours = getYourTeam(data.meta.slug) !== null && p.fantasy_team_id === getYourTeam(data.meta.slug);
      const cells = cols
        .map((c) => {
          const value = c.fmt ? c.fmt(c.key === "owner" ? ownerName(p, data.teamsById) : p[c.key], p) : (p[c.key] ?? "–");
          return c.rawTd ? value : `<td>${value}</td>`;
        })
        .join("");
      return `<tr data-player-id="${p.id}" class="clickable-row ${isYours ? "your-team-row" : ""}">${cells}</tr>`;
    })
    .join("");
  wrap.innerHTML = `<table><thead><tr>${header}</tr></thead><tbody>${body}</tbody></table>`;
}

// Stats: needs a genuinely grouped 2-row header (Passing/Rushing/
// Receiving/Misc block labels over their own columns), which doesn't fit
// the single-row generic header above - built directly here instead,
// reusing the exact same sortableThHtml markup for the columns that ARE
// sortable so click-to-sort still behaves identically.
function renderStatsTable(wrap, container, data, filters, watched, targeted) {
  const cw = data.meta.current_week;
  const common = commonColumns(data, watched);
  const leading = statsLeadingColumns(data, filters);
  const trailing = statsUsageColumns(data, filters);
  const blocks = statsBlocksFor(filters.position);
  const flatColumns = blocks.flatMap(([, cols]) => cols);
  const blockEnds = blockEndIndices(blocks);
  const rows = filteredSortedRows(data, filters, watched, targeted);

  // Carries each common column's own className (Player's "rankings-player-col"
  // in particular) onto its row-1 placeholder too, not just its row-2 label
  // cell - without this, scrolling horizontally left the group-header row's
  // OWN content (PASSING/RUSHING/etc) sliding fully visible over the frozen
  // Player column on mobile instead of hiding behind it, since nothing in
  // row 1 was actually frozen there to hide it (confirmed live).
  const topLead = [...common, ...leading].map((c) => `<th${c.className ? ` class="${c.className}"` : ""}></th>`).join("");
  const topGroups = blocks.map(([group, cols]) => `<th colspan="${cols.length}" class="block-end">${escapeHtml(group)}</th>`).join("");
  // Snap%/Att%/Tgt%/AirYd% (present together, or not at all - see
  // statsUsageColumns) get their own "Usage" group label spanning all four,
  // same as the player modal's Game Log.
  const hasUsage = trailing.length > 0;
  const topTrail = hasUsage ? `<th colspan="${trailing.length}" class="block-end">Usage</th>` : "";
  // Every column sorts by its own stat key. A combined "made/attempts"-style
  // column (an array key - C/A, each kicking distance, PAT) sorts by its
  // FIRST element (completions, makes) - see sortValue's own stat lookup.
  const bottomLabels = flatColumns
    .map(([key, label], i) => {
      const className = blockEnds.has(i) ? "block-end" : "";
      return sortableThHtml({ key: Array.isArray(key) ? key[0] : key, label, className });
    })
    .join("");
  // The Usage group's own boundary (see topTrail above) needs the same
  // continuous line through the label row and every body row, not just the
  // top group-header cell - AirYd% is Usage's last column (Snap%/Att%/Tgt%/
  // AirYd% is a fixed order - see statsUsageColumns).
  const isTrailingBlockEnd = (c) => hasUsage && c === trailing[trailing.length - 1];
  const header = `
    <tr class="group-header-row">${topLead}${topGroups}${topTrail}</tr>
    <tr>${common.map((c) => sortableThHtml(c)).join("")}${leading.map((c) => sortableThHtml(c)).join("")}${bottomLabels}${trailing.map((c) => sortableThHtml(isTrailingBlockEnd(c) ? { ...c, className: "block-end" } : c)).join("")}</tr>
  `;

  const body = rows
    .slice(0, 300)
    .map((p) => {
      const isYours = getYourTeam(data.meta.slug) !== null && p.fantasy_team_id === getYourTeam(data.meta.slug);
      const commonCells = common
        .map((c) => {
          const value = c.fmt ? c.fmt(p[c.key], p) : (p[c.key] ?? "–");
          return c.rawTd ? value : `<td>${value}</td>`;
        })
        .join("");
      const leadingCells = leading.map((c) => `<td>${c.fmt(undefined, p)}</td>`).join("");
      const statCells = statCellsHtml(statsForWeek(p, filters.statsWeek, cw), flatColumns, blockEnds);
      const trailingCells = trailing.map((c) => `<td${isTrailingBlockEnd(c) ? ` class="block-end"` : ""}>${c.fmt(undefined, p)}</td>`).join("");
      return `<tr data-player-id="${p.id}" class="clickable-row ${isYours ? "your-team-row" : ""}">${commonCells}${leadingCells}${statCells}${trailingCells}</tr>`;
    })
    .join("");
  wrap.innerHTML = `<table><thead>${header}</thead><tbody>${body}</tbody></table>`;
  // Row 2 of the sticky header needs to know row 1's real rendered height
  // to sit below it instead of on top of it - see styles.css's
  // "group-header-row + tr th" rule.
  const groupHeaderRow = wrap.querySelector("tr.group-header-row");
  if (groupHeaderRow) container.style.setProperty("--rankings-group-header-h", `${groupHeaderRow.getBoundingClientRect().height}px`);
}

function render(container, data, filters, watched, targeted) {
  const wrap = container.querySelector("#rankings-table-wrap");
  const rerender = () => render(container, data, filters, watched, targeted);

  if (filters.tab === "overview") {
    renderFlatTable(wrap, data, filters, watched, targeted, [...commonColumns(data, watched), ...overviewColumns(data, filters)]);
  } else if (filters.tab === "schedule") {
    renderFlatTable(wrap, data, filters, watched, targeted, [...commonColumns(data, watched), ...scheduleColumns(data)]);
  } else if (filters.tab === "projections") {
    renderFlatTable(wrap, data, filters, watched, targeted, [...commonColumns(data, watched), ...projectionsColumns(data)]);
  } else {
    renderStatsTable(wrap, container, data, filters, watched, targeted);
  }
  wireTableInteractions(wrap, data, watched, rerender);
}

export function renderRankings(container, data, slug) {
  const yourTeamId = getYourTeam(slug);
  const positions = ["ALL", ...[...new Set([...data.meta.positions, "FLEX"])].sort((a, b) => sortByPositionOrder(a, b))];
  const nflTeams = ["ALL", ...new Set(data.players.map((p) => p.nfl_team).filter(Boolean))].sort();
  // Regular waiver-run weekday(s), e.g. "Thu" - labels the two On Waivers sub-options.
  const waiverDayLabel = shortWeekdays(regularWaiverDays(data.players, data.meta));
  const weekOptions = [];
  for (let w = 1; w <= data.meta.current_week; w++) weekOptions.push(w);

  const filters = { tab: "overview", position: "ALL", ownership: "all", team: "ALL", kickoff: "any", watchedOnly: 0, targetOnly: 0, irOnly: 0, myTeamOnly: 0, search: "", statsWeek: "season", lastN: 3 };
  const kickoffs = kickoffWindows(data.players, data.meta.current_week);
  let watched = new Set();
  let targeted = new Set();

  function draw() {
    const isLast = typeof filters.statsWeek === "string" && filters.statsWeek.startsWith("last:");
    container.innerHTML = `
      <div class="card">
        <button class="mobile-filters-toggle" type="button" id="rankings-filters-toggle">Filters ▾</button>
        <div class="select-row rankings-filters" id="rankings-filters">
          <input type="search" id="rankings-search" class="filter-search" placeholder="Search players..." autocomplete="off" value="${escapeHtml(filters.search)}" />
          <span class="filter-group"><label class="filter-label">Position</label><select id="rankings-pos-filter">${positions.map((p) => `<option value="${p}">${p}</option>`).join("")}</select></span>
          <span class="filter-group"><label class="filter-label">Team</label><select id="rankings-team-filter">${nflTeams.map((t) => `<option value="${t}">${teamCode(t)}</option>`).join("")}</select></span>
          ${kickoffs.length ? `<span class="filter-group"><label class="filter-label">Kickoff</label><select id="rankings-kickoff-filter" title="This week's games, in your local time"><option value="any">Any time</option><option value="upcoming">Not started yet</option>${kickoffs.map((k) => `<option value="${k}">${formatKickoff(k)} or later</option>`).join("")}</select></span>` : ""}
          ${filters.tab === "stats" ? `<span class="filter-group filter-stats-week"><label class="filter-label">Week</label><select id="rankings-stats-week"><option value="season">Season</option><option value="last">Last N games</option>${weekOptions.map((w) => `<option value="${w}">Week ${w}</option>`).join("")}</select></span>` : ""}
          ${filters.tab === "stats" && isLast ? `<span class="filter-group filter-stats-week"><label class="filter-label">Games back</label><span class="stepper"><button type="button" class="stepper-btn" data-last-step="-1" aria-label="Fewer weeks">&minus;</button><span class="stepper-val" id="rankings-last-n">${filters.lastN}</span><button type="button" class="stepper-btn" data-last-step="1" aria-label="More weeks">+</button></span></span>` : ""}
          <span class="filter-group"><label class="filter-label">Status</label><select id="rankings-ownership-filter">
            <option value="all">All</option>
            <option value="available">Available</option>
            <option value="waivers-regular" title="On waivers, clears at the weekly${waiverDayLabel ? ` ${waiverDayLabel}` : ""} waiver run">Waivers</option>
            <option value="waivers-early" title="On waivers, clears before the weekly${waiverDayLabel ? ` ${waiverDayLabel}` : ""} waiver run (mid-week drop)">Off-Cycle</option>
            <option value="owned">Owned</option>
          </select></span>
          ${triFilterHtml("irOnly", "IR-Eligible", "IR-Eligible", filters.irOnly)}
          ${yourTeamId !== null ? triFilterHtml("myTeamOnly", "My Team", "My Team", filters.myTeamOnly) : ""}
          ${yourTeamId !== null ? triFilterHtml("watchedOnly", `<span class="watch-filter-star">★</span>`, "Watch List", filters.watchedOnly) : ""}
          ${yourTeamId !== null ? triFilterHtml("targetOnly", "🎯", "Target list", filters.targetOnly) : ""}
        </div>
        <div class="modal-tabs" id="rankings-tabs">
          ${TABS.map((t) => `<button class="modal-tab-btn${filters.tab === t.key ? " active" : ""}" data-rankings-tab="${t.key}">${t.label}</button>`).join("")}
        </div>
        <div class="table-wrap" id="rankings-table-wrap"></div>
      </div>
    `;

    // Keeps the table header's own sticky offset (--rankings-filters-h, see
    // styles.css) in sync with this row's real height - it wraps onto two
    // lines on narrow screens, so a fixed guess would leave a gap or overlap.
    const filtersEl = container.querySelector("#rankings-filters");
    const setFiltersHeightVar = () => document.documentElement.style.setProperty("--rankings-filters-h", `${filtersEl.offsetHeight}px`);
    setFiltersHeightVar();
    new ResizeObserver(setFiltersHeightVar).observe(filtersEl);

    // Swaps the Player column's full name for "F. Last" once it's scrolled
    // out from under the left edge (see the ".name-col-scrolled" rule in
    // styles.css) - the wrap element itself survives re-renders from filter/
    // sort changes (only its innerHTML is replaced - see render()), so one
    // listener attached here covers every tab.
    const tableWrapEl = container.querySelector("#rankings-table-wrap");
    tableWrapEl.addEventListener("scroll", () => {
      tableWrapEl.classList.toggle("name-col-scrolled", tableWrapEl.scrollLeft > 0);
    });

    render(container, data, filters, watched, targeted);

    container.querySelector("#rankings-filters-toggle").addEventListener("click", () => {
      const filtersEl2 = container.querySelector("#rankings-filters");
      const nowOpen = filtersEl2.classList.toggle("open");
      container.querySelector("#rankings-filters-toggle").textContent = nowOpen ? "Filters ▴" : "Filters ▾";
    });

    container.querySelectorAll("[data-rankings-tab]").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (filters.tab === btn.dataset.rankingsTab) return;
        filters.tab = btn.dataset.rankingsTab;
        sortState = { key: "ros_overall_rank", dir: 1 };
        draw();
      });
    });
    container.querySelector("#rankings-search").addEventListener("input", (e) => {
      filters.search = e.target.value;
      render(container, data, filters, watched, targeted);
    });
    container.querySelector("#rankings-pos-filter").value = filters.position;
    container.querySelector("#rankings-pos-filter").addEventListener("change", (e) => {
      filters.position = e.target.value;
      render(container, data, filters, watched, targeted);
    });
    container.querySelector("#rankings-team-filter").value = filters.team;
    container.querySelector("#rankings-team-filter").addEventListener("change", (e) => {
      filters.team = e.target.value;
      render(container, data, filters, watched, targeted);
    });
    const kickoffEl = container.querySelector("#rankings-kickoff-filter");
    if (kickoffEl) {
      kickoffEl.value = filters.kickoff;
      kickoffEl.addEventListener("change", (e) => {
        filters.kickoff = e.target.value;
        render(container, data, filters, watched, targeted);
      });
    }
    container.querySelectorAll("[data-tri]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const key = btn.dataset.tri;
        filters[key] = filters[key] === 0 ? 1 : filters[key] === 1 ? -1 : 0; // off -> only -> exclude -> off
        triFilterRepaint(btn, filters[key]);
        render(container, data, filters, watched, targeted);
      });
    });
    const ownershipEl = container.querySelector("#rankings-ownership-filter");
    ownershipEl.value = filters.ownership;
    ownershipEl.addEventListener("change", (e) => {
      filters.ownership = e.target.value;
      render(container, data, filters, watched, targeted);
    });
    const statsWeekEl = container.querySelector("#rankings-stats-week");
    if (statsWeekEl) {
      statsWeekEl.value = isLast ? "last" : filters.statsWeek;
      statsWeekEl.addEventListener("change", (e) => {
        const v = e.target.value;
        filters.statsWeek = v === "season" ? "season" : v === "last" ? `last:${filters.lastN}` : Number(v);
        // The N input appears/disappears with this choice, so rebuild the
        // filter row rather than just re-rendering the table.
        draw();
      });
    }
    container.querySelectorAll("[data-last-step]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const max = Math.max(1, data.meta.current_week - 1);
        filters.lastN = Math.min(max, Math.max(1, filters.lastN + Number(btn.dataset.lastStep)));
        filters.statsWeek = `last:${filters.lastN}`;
        container.querySelector("#rankings-last-n").textContent = filters.lastN;
        render(container, data, filters, watched, targeted);
      });
    });
  }

  draw();

  // A star/target toggled from the player modal (or anywhere other than this
  // table's own star) lands in watchlist.js as a WATCHLIST_CHANGED event; fold
  // it into this view's own Sets and redraw so the star and the Watch List /
  // Target filters reflect it immediately. One live listener at a time - each
  // visit to this tab builds a fresh closure, so the previous one is dropped.
  if (activeWatchlistListener) window.removeEventListener(WATCHLIST_CHANGED, activeWatchlistListener);
  activeWatchlistListener = (e) => {
    const d = e.detail;
    if (d.leagueSlug !== slug || d.teamId !== yourTeamId) return;
    const set = d.listName === "target" ? targeted : watched;
    if (set.has(d.playerId) === d.watched) return; // already reflected (this view's own toggle)
    if (d.watched) set.add(d.playerId);
    else set.delete(d.playerId);
    render(container, data, filters, watched, targeted);
  };
  window.addEventListener(WATCHLIST_CHANGED, activeWatchlistListener);

  if (yourTeamId !== null) {
    loadWatchlist(slug, yourTeamId).then((set) => {
      watched = set;
      render(container, data, filters, watched, targeted);
    });
    loadWatchlist(slug, yourTeamId, "target").then((set) => {
      targeted = set;
      render(container, data, filters, watched, targeted);
    });
  }
}
