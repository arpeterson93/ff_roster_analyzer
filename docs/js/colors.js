import { fmt, escapeHtml } from "./state.js";

// 3-stop color scale (red -> amber -> green) reused for the matchup heat
// table and position-strength bars. Pattern borrowed from irrigation_planner.

function lerp(a, b, k) {
  return a + (b - a) * k;
}

function lerpColor(c1, c2, k) {
  return [Math.round(lerp(c1[0], c2[0], k)), Math.round(lerp(c1[1], c2[1], k)), Math.round(lerp(c1[2], c2[2], k))];
}

const RED = [192, 57, 43];
const AMBER = [214, 155, 31];
const GREEN = [47, 158, 92];

// NFL team code as shown on screen. The data keeps nflverse's "LA" for the Rams (ids, joins, color lookups all
// use it); only what the user reads says "LAR". Wrap every place that prints a team code in this.
export const teamCode = (code) => (code === "LA" ? "LAR" : code || "");

// Canonical display order for positions app-wide (lineup slots, rankings
// filter, depth tables): QB, RB, WR, TE, FLEX, DST, K.
export const POSITION_ORDER = ["QB", "RB", "WR", "TE", "FLEX", "DST", "K"];

// Lineup-slot comparator: base position in POSITION_ORDER, then the slot number, so a lineup always reads
// QB, RB1, RB2, WR1, WR2, TE, FLEX, DST, K (or QB, RB, WR, TE, FLEX, DST, K with one of each / unnumbered).
export function sortSlots(a, b) {
  const base = (s) => String(s).replace(/\d+$/, "");
  const num = (s) => Number(String(s).match(/\d+$/)?.[0] || 0);
  return sortByPositionOrder(base(a), base(b)) || num(a) - num(b);
}

export function sortByPositionOrder(a, b, keyFn = (x) => x) {
  const ai = POSITION_ORDER.indexOf(keyFn(a));
  const bi = POSITION_ORDER.indexOf(keyFn(b));
  return (ai === -1 ? 99 : ai) - (bi === -1 ? 99 : bi);
}

// ESPN injuryStatus -> short badge letters (verified live values, 2026-09-09:
// ACTIVE, QUESTIONABLE, DOUBTFUL, OUT, INJURY_RESERVE, SUSPENSION, DAY_TO_DAY).
export const INJURY_BADGE = {
  QUESTIONABLE: "Q",
  DOUBTFUL: "D",
  OUT: "O",
  INJURY_RESERVE: "IR",
  SUSPENSION: "SUSP",
  DAY_TO_DAY: "DTD",
};

// Per-position colors, matching the original Google Sheet's palette.
export const POSITION_COLOR = {
  QB: "#c05e85",
  RB: "#73c3a6",
  WR: "#46a2ca",
  TE: "#cc8b4a",
  FLEX: "#8a8a84",
  K: "#9297cf",
  DST: "#995f51",
};

// value in [0,1]: 0 = worst (red), 0.5 = neutral (amber), 1 = best (green).
export function colorForRatio(ratio) {
  const k = Math.max(0, Math.min(1, ratio));
  const [r, g, b] = k < 0.5 ? lerpColor(RED, AMBER, k * 2) : lerpColor(AMBER, GREEN, (k - 0.5) * 2);
  return `rgb(${r},${g},${b})`;
}

// Win-probability coloring: pure red at/below 25%, pure green at/above 75%,
// a continuous red->amber->green blend in between (50% lands exactly on
// amber) - unlike colorForRatio's own 0-1 span, which only ever reaches
// pure red/green at the extreme ends. Clamped to the 25-75% band and
// remapped onto colorForRatio's own 0-1 scale rather than a separate color
// table, so both stay a single continuous formula instead of two competing
// ones drifting apart later.
export function winProbColor(pct) {
  const clamped = Math.max(0.25, Math.min(0.75, pct));
  return colorForRatio((clamped - 0.25) / 0.5);
}

// Trailing generational suffix, not a surname - "Marvin Harrison Jr." must
// keep "Harrison" as the surname with "Jr." tacked on after, not replaced
// by it (caught live 2026-09-14: was showing "M. Jr." / "A. Sr.").
const _NAME_SUFFIXES = new Set(["jr", "jr.", "sr", "sr.", "ii", "iii", "iv", "v"]);

// "Christian McCaffrey" -> "C. McCaffrey" - the compact mobile form (see
// styles.css's ".full-name"/".short-name" toggle). Deliberately naive beyond
// the suffix handling above: takes the first token's initial and the last
// non-suffix token as the surname, so a multi-word last name ("Amon-Ra St.
// Brown") still loses some fidelity - fine for a space-constrained mobile
// label, not meant as a full name parser.
export function shortName(name) {
  // A defense is "Seahawks D/ST" - initialing it gives "S. D/ST", which says
  // nothing. The team nickname alone is already short enough.
  const dst = /^(.+?)\s+D\/ST$/i.exec((name || "").trim());
  if (dst) return dst[1];
  const parts = (name || "").trim().split(/\s+/);
  if (parts.length < 2) return name || "";
  let end = parts.length - 1;
  let suffix = "";
  if (parts.length > 2 && _NAME_SUFFIXES.has(parts[end].toLowerCase())) {
    suffix = ` ${parts[end]}`;
    end -= 1;
  }
  return `${parts[0][0]}. ${parts[end]}${suffix}`;
}

// Rank (1 = best, N = worst, within ONE position's own 32 teams) -> ratio.
// This is the color basis used everywhere a matchup rank is shown: it's
// always a full, guaranteed 0-1 spread for every position, unlike a fixed
// index scale.
export function ratioForRank(rank, total = 32) {
  if (rank === null || rank === undefined) return 0.5;
  return (total - rank) / Math.max(1, total - 1);
}

// Manager first name is more stable than a team name (which owners rename
// year to year), so it's the preferred display label everywhere a fantasy
// team shows up - falls back to the team name if a manager isn't set.
export function teamLabel(team) {
  if (!team) return "";
  return team.manager || team.name || "";
}

// The single site-wide rule for which "Proj" number to show. p.weekly[].projected
// is already ESPN's own projection taken outright for every week ESPN has
// published one (see engine/valuation.py's module docstring) - the current
// week just prefers the fresher live fetch (espn_projected_week, from
// get_teams()) over the batched future-weeks one. Every view that shows a
// "Proj" column should read from here rather than reimplementing this rule
// locally - that's exactly how the player modal's Proj column drifted out
// of sync with Start/Sit and Schedule once, before this existed.
export function weeklyProjection(p, week, currentWeek) {
  if (week === currentWeek) return p.espn_projected_week;
  const w = (p.weekly || []).find((e) => e.week === week);
  return w ? w.projected : null;
}

// Fantasy points from `weeksAgo` weeks before the real current week - null
// (not 0) for a bye or a missed game, same "no stat row" signal
// engine/pipeline.py's _actual_weekly_stats already encodes server-side, so
// a missed week never masquerades as a scoreless one. Always anchored to the
// real currentWeek, not whatever future week a caller might be looking
// ahead to - "3 weeks ago" is a fixed real-world reference point, same as
// Start/Sit's old single-week "Last" column was.
export function pointsWeeksAgo(p, weeksAgo, currentWeek) {
  const entry = (p.weekly || []).find((w) => w.week === currentWeek - weeksAgo);
  const pts = entry?.actual?.points;
  return pts === undefined ? null : pts;
}

// Expected-points (xFPTS, see engine/expected_points.py) twin of
// pointsWeeksAgo above - null whenever ffopportunity has no model (K/DST)
// or simply no row for that player-week, same convention as the actual
// field it mirrors.
export function xfpWeeksAgo(p, weeksAgo, currentWeek) {
  const entry = (p.weekly || []).find((w) => w.week === currentWeek - weeksAgo);
  const xfp = entry?.actual?.xfp_points;
  return xfp === undefined ? null : xfp;
}

// Fantasy points per game ACTUALLY PLAYED so far this season - byes and
// missed games (no stat row, same signal as pointsWeeksAgo above) are
// excluded from both the sum and the denominator, mirroring engine/
// pipeline.py's own recent_form/season_avg_points definition (weeks before
// current_week with a real stat row) rather than a second, drifting
// definition of "season average".
export function seasonAvgPoints(p, currentWeek) {
  const played = (p.weekly || []).filter((w) => w.week < currentWeek && w.actual?.points !== undefined && w.actual?.points !== null);
  if (!played.length) return null;
  return played.reduce((sum, w) => sum + w.actual.points, 0) / played.length;
}

// Expected-points (xFPTS) twin of seasonAvgPoints above - Start/Sit's "Szn"
// column needs the per-game average (not the season total seasonTotalXfp
// gives Rankings' Stats tab), same played-weeks definition either way.
export function seasonAvgXfp(p, currentWeek) {
  const played = (p.weekly || []).filter((w) => w.week < currentWeek && w.actual?.xfp_points !== undefined && w.actual?.xfp_points !== null);
  if (!played.length) return null;
  return played.reduce((sum, w) => sum + w.actual.xfp_points, 0) / played.length;
}

// Rankings Stats tab week selector value -> the first week of the range it
// covers, or null when it is a single specific week (a number). "season" is
// every week played so far; "last:N" is the N weeks before currentWeek (see
// statsWindowWeeks for the per-player version that skips byes).
export function statsWindowStart(statsWeek, currentWeek) {
  if (typeof statsWeek === "number") return null;
  if (typeof statsWeek === "string" && statsWeek.startsWith("last:")) {
    const n = Math.max(1, Number(statsWeek.slice(5)) || 1);
    return Math.max(1, currentWeek - n);
  }
  return 1;
}

// The weeks a Stats-tab range covers FOR ONE PLAYER, as a Set of week numbers (null for a single specific week).
// "season" is every week before currentWeek. "last:N" is that player's last N scheduled games: his team's bye
// weeks are skipped rather than counted, so a player who just had a bye still gets N games (a missed game - hurt,
// inactive - still counts as one of the N, with no stats, so it lowers his G rather than reaching further back).
export function statsWindowWeeks(p, statsWeek, currentWeek) {
  const from = statsWindowStart(statsWeek, currentWeek);
  if (from === null) return null;
  const before = (p.weekly || []).filter((w) => w.week < currentWeek);
  if (!(typeof statsWeek === "string" && statsWeek.startsWith("last:"))) {
    return new Set(before.filter((w) => w.week >= from).map((w) => w.week));
  }
  const n = Math.max(1, Number(statsWeek.slice(5)) || 1);
  const games = before
    .filter((w) => (w.opponent !== null && w.opponent !== undefined) || w.actual?.stats)
    .sort((a, b) => b.week - a.week)
    .slice(0, n);
  return new Set(games.map((w) => w.week));
}

// A weekly entry is inside a window given either as a first-week number or as a Set of weeks (statsWindowWeeks).
function inWindow(w, win) {
  return win instanceof Set ? win.has(w.week) : w.week >= win;
}

// Total (not averaged) actual fantasy points scored so far this season -
// Rankings' Stats tab uses this for its FPTS column in "season" mode, same
// played-weeks definition as seasonAvgPoints above just summed instead of
// divided. Distinct from ros_total (a rest-of-season PROJECTION) - this is
// real points already scored.
export function seasonTotalPoints(p, currentWeek, fromWeek = 1) {
  const played = (p.weekly || []).filter((w) => inWindow(w, fromWeek) && w.week < currentWeek && w.actual?.points !== undefined && w.actual?.points !== null);
  if (!played.length) return null;
  return played.reduce((sum, w) => sum + w.actual.points, 0);
}

// Expected-points (xFPTS) twin of seasonTotalPoints above - summed only
// over weeks that actually have an xfp_points value (a DST week, or any
// week ffopportunity has no row for, is excluded from both the sum and
// the "any data at all" check, same as seasonTotalPoints excludes a
// missing actual.points).
export function seasonTotalXfp(p, currentWeek, fromWeek = 1) {
  const played = (p.weekly || []).filter((w) => inWindow(w, fromWeek) && w.week < currentWeek && w.actual?.xfp_points !== undefined && w.actual?.xfp_points !== null);
  if (!played.length) return null;
  return played.reduce((sum, w) => sum + w.actual.xfp_points, 0);
}

// Snap %/Att %/Tgt % share: a true sum(numerator)/sum(denominator) across
// the weeks actually played when `statsWeek` is "season", not an average of
// each week's own already-divided percentage (see engine/faab_estimate.py's
// build_snap_counts_index for why that distinction matters) - or a single
// week's own share when `statsWeek` is a week number. getNum/getDenom each
// read one weekly entry; positionGate restricts Att % (RB carry share) to
// RB - meaningless for any other position, same convention engine/
// faab_estimate.py's recent_carry_share already established. Shared by
// Rankings' Stats tab (season or one selected week) and the player modal's
// Game Log (always one specific week).
export function usageShare(p, statsWeek, currentWeek, getNum, getDenom, positionGate) {
  if (positionGate && p.position !== positionGate) return null;
  const from = statsWindowStart(statsWeek, currentWeek);
  const win = statsWindowWeeks(p, statsWeek, currentWeek);
  const weeks = from !== null ? (p.weekly || []).filter((w) => win.has(w.week)) : [(p.weekly || []).find((w) => w.week === statsWeek) || {}];
  let num = 0, denom = 0, any = false;
  for (const w of weeks) {
    const n = getNum(w);
    const d = getDenom(w);
    if (n === null || n === undefined || d === null || d === undefined) continue;
    num += n;
    denom += d;
    any = true;
  }
  if (!any || !denom) return null;
  return num / denom;
}

export function snapPct(p, statsWeek, currentWeek) {
  return usageShare(p, statsWeek, currentWeek, (w) => w.offense_snaps, (w) => w.team_offense_snaps, null);
}
export function attPct(p, statsWeek, currentWeek) {
  return usageShare(p, statsWeek, currentWeek, (w) => w.actual?.stats?.carries, (w) => w.team_rb_carries, "RB");
}
export function tgtPct(p, statsWeek, currentWeek) {
  return usageShare(p, statsWeek, currentWeek, (w) => w.actual?.stats?.targets, (w) => w.team_targets, null);
}
// Air yard share: this player's own intended-target depth (every target,
// completed or not) as a share of his team's total that week/season - same
// raw-counts-in/usageShare-derives-the-ratio convention as snapPct/attPct/
// tgtPct above, fed by engine/pipeline.py's player_air_yards/team_air_yards
// (sourced from nflverse's player_stats, not a separate pbp aggregation -
// see the implementation plan's D5).
export function airYardPct(p, statsWeek, currentWeek) {
  return usageShare(p, statsWeek, currentWeek, (w) => w.player_air_yards, (w) => w.team_air_yards, null);
}

// ESPN's own CDN, keyed off the espn_id every player already carries - a
// D/ST "player" has no individual headshot, so it gets its team's logo
// instead (keyed off nfl_team; ESPN's logo path accepts both "was" and
// "wsh" for Washington, so no per-team alias table is needed).
export function playerPhotoUrl(p) {
  if (p.position === "DST") return p.nfl_team ? `https://a.espncdn.com/i/teamlogos/nfl/500/${teamCode(p.nfl_team).toLowerCase()}.png` : null;
  return p.espn_id ? `https://a.espncdn.com/i/headshots/nfl/players/full/${p.espn_id}.png` : null;
}

// sizeClass picks the CSS class (see styles.css) - "player-photo" for
// Start/Sit's compact rows, "player-photo-lg" for the modal's header. A
// handful of deep-roster/practice-squad ids 404 rather than falling back to
// a generic silhouette - onerror just removes the broken <img> instead of
// showing a broken-image icon.
export function playerPhotoHtml(p, sizeClass = "player-photo") {
  const url = playerPhotoUrl(p);
  return url ? `<img class="${sizeClass}" src="${url}" alt="" loading="lazy" onerror="this.remove()" />` : "";
}

// NFL team colors [primary, secondary] (from nflverse's teams table, the same abbreviations the
// rest of the site uses - LA for the Rams) - used to color a team's own line on the PA charts.
export const TEAM_COLORS = {
  ARI: ["#97233F", "#000000"],
  ATL: ["#A71930", "#000000"],
  BAL: ["#241773", "#9E7C0C"],
  BUF: ["#00338D", "#C60C30"],
  CAR: ["#0085CA", "#000000"],
  CHI: ["#0B162A", "#E64100"],
  CIN: ["#FB4F14", "#000000"],
  CLE: ["#FF3C00", "#311D00"],
  DAL: ["#002244", "#B0B7BC"],
  DEN: ["#002244", "#FB4F14"],
  DET: ["#0076B6", "#B0B7BC"],
  GB: ["#203731", "#FFB612"],
  HOU: ["#03202F", "#A71930"],
  IND: ["#002C5F", "#A5ACAF"],
  JAX: ["#006778", "#000000"],
  KC: ["#E31837", "#FFB612"],
  LA: ["#003594", "#FFD100"],
  LAC: ["#007BC7", "#FFC20E"],
  LV: ["#000000", "#A5ACAF"],
  MIA: ["#008E97", "#F58220"],
  MIN: ["#4F2683", "#FFC62F"],
  NE: ["#002244", "#C60C30"],
  NO: ["#D3BC8D", "#000000"],
  NYG: ["#0B2265", "#A71930"],
  NYJ: ["#003F2D", "#000000"],
  PHI: ["#004C54", "#A5ACAF"],
  PIT: ["#000000", "#FFB612"],
  SEA: ["#002244", "#69BE28"],
  SF: ["#AA0000", "#B3995D"],
  TB: ["#A71930", "#322F2B"],
  TEN: ["#4495D2", "#D50A0A"],
  WAS: ["#5A1414", "#FFB612"],
};

const _luma = (hex) => {
  const c = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255).map((v) => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4));
  return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2];
};
const _contrast = (a, b) => {
  const [hi, lo] = [_luma(a), _luma(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
};
// A pale gray ("silver") secondary would be mistaken for the neutral gray average line.
const _isSilver = (hex) => {
  const c = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
  const sat = Math.max(...c) === 0 ? 0 : (Math.max(...c) - Math.min(...c)) / Math.max(...c);
  return sat < 0.2 && _luma(hex) > 0.3;
};
const _mix = (hex, toward, t) =>
  "#" + [1, 3, 5].map((i) => Math.round(parseInt(hex.slice(i, i + 2), 16) * (1 - t) + parseInt(toward.slice(i, i + 2), 16) * t).toString(16).padStart(2, "0")).join("");

// A team's primary color for a line drawn on `bg` (a #rrggbb card color): the primary itself when
// it reads clearly (contrast >= 3), else the secondary if THAT does (and isn't a silver that would
// blend into the gray average line), else the primary nudged toward
// white (dark theme) or black (light theme) until it does - so a near-black PIT/LV line doesn't
// vanish on the dark theme, or a pale NO gold on the light one.
export function chartTeamColor(abbr, bg = "#ffffff") {
  const [primary, secondary] = TEAM_COLORS[abbr] || ["#2563EB", "#2563EB"];
  const base = /^#[0-9a-f]{6}$/i.test(String(bg).trim()) ? String(bg).trim() : "#ffffff";
  if (_contrast(primary, base) >= 3) return primary;
  if (_contrast(secondary, base) >= 3 && !_isSilver(secondary)) return secondary;
  const toward = _luma(base) < 0.5 ? "#ffffff" : "#000000";
  let color = primary;
  for (let t = 0.1; t <= 1 && _contrast(color, base) < 3; t += 0.1) color = _mix(primary, toward, t);
  return color;
}

// The team's secondary color, nudged toward white (dark theme) / black (light theme) until it reads on
// `bg` like chartTeamColor does - or null when it has none or it's a silver (mistaken for a gray line).
// Used to pull two look-alike teams apart on a multi-team chart.
export function chartTeamAltColor(abbr, bg = "#ffffff") {
  const secondary = (TEAM_COLORS[abbr] || [])[1];
  if (!secondary || _isSilver(secondary)) return null;
  const base = /^#[0-9a-f]{6}$/i.test(String(bg).trim()) ? String(bg).trim() : "#ffffff";
  const toward = _luma(base) < 0.5 ? "#ffffff" : "#000000";
  let color = secondary;
  for (let t = 0.1; t <= 0.6 && _contrast(color, base) < 3; t += 0.1) color = _mix(secondary, toward, t);
  return _contrast(color, base) >= 3 ? color : null;
}

// Perceptual-ish distance between two #rrggbb colors ("redmean" weighted RGB; 0 = identical, ~765 max).
export function colorDistance(a, b) {
  const c = (h) => [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16));
  const [x, y] = [c(a), c(b)];
  const rm = (x[0] + y[0]) / 2;
  const dr = x[0] - y[0], dg = x[1] - y[1], db = x[2] - y[2];
  return Math.sqrt((2 + rm / 256) * dr * dr + 4 * dg * dg + (2 + (255 - rm) / 256) * db * db);
}

// Colors for several teams on one chart. Each team offers its primary (as chartTeamColor) and, when it
// reads on `bg`, its secondary; every primary/secondary combination is tried and the one whose closest
// pair of lines is farthest apart wins (BUF + NYG, both blue, end up as one blue + one red). Once every
// pair is comfortably apart (>= GOOD), fewer secondaries wins, then earlier teams keeping their primary.
// Returns Map(team -> color).
const GOOD = 150;
export function assignTeamColors(teams, bg = "#ffffff") {
  const opts = teams.map((t) => {
    const p = chartTeamColor(t, bg);
    const alt = chartTeamAltColor(t, bg);
    return alt && colorDistance(p, alt) > 60 ? [p, alt] : [p];
  });
  const n = teams.length;
  const minDist = (cols) => {
    let m = Infinity;
    for (let i = 0; i < cols.length; i++) for (let j = i + 1; j < cols.length; j++) m = Math.min(m, colorDistance(cols[i], cols[j]));
    return m;
  };
  let pick = opts.map(() => 0);
  if (n > 1) {
    const flexible = opts.map((o, i) => (o.length > 1 ? i : -1)).filter((i) => i >= 0);
    if (flexible.length <= 14) {
      let best = null;
      for (let mask = 0; mask < 1 << flexible.length; mask++) {
        const cand = opts.map(() => 0);
        flexible.forEach((ti, bit) => { if (mask & (1 << bit)) cand[ti] = 1; });
        const md = minDist(cand.map((k, i) => opts[i][k]));
        const secondaries = cand.reduce((a, b) => a + b, 0);
        // Lexicographic: capped closeness, then fewest secondaries, then raw closeness; earlier teams keep primary on ties.
        const score = [Math.min(md, GOOD), -secondaries, md];
        if (!best || score[0] > best.score[0] + 1e-9 || (Math.abs(score[0] - best.score[0]) < 1e-9 && (score[1] > best.score[1] || (score[1] === best.score[1] && score[2] > best.score[2] + 1e-9)))) best = { score, cand };
      }
      pick = best.cand;
    } else {
      const used = [];
      pick = opts.map((o) => {
        let bi = 0, bd = -1;
        o.forEach((c, k) => { const d = used.length ? Math.min(...used.map((u) => colorDistance(u, c))) : 1e9; if (d > bd + 1e-9 && (k === 0 || bd < GOOD)) { bd = d; bi = k; } });
        used.push(o[bi]);
        return bi;
      });
    }
  }
  return new Map(teams.map((t, i) => [t, opts[i][pick[i]]]));
}

// Every opponent pill gets the width of the WIDEST one it could ever show - the
// longest "@TEAM (rank)" over all 32 teams and ranks 1-32, measured with the
// real pill styling in the user's real font - so a column of pills lines up
// regardless of which team/rank each row happens to have. Published as the
// --opp-pill-w CSS variable (styles.css's .opp-pill min-width reads it), so
// already-rendered pills pick it up with no re-render. Re-measured once web
// fonts finish loading, since text width can change when they do.
const NFL_ABBREVS = [
  "ARI", "ATL", "BAL", "BUF", "CAR", "CHI", "CIN", "CLE", "DAL", "DEN", "DET", "GB", "HOU", "IND", "JAX", "KC",
  "LAR", "LAC", "LV", "MIA", "MIN", "NE", "NO", "NYG", "NYJ", "PHI", "PIT", "SEA", "SF", "TB", "TEN", "WAS",
];

export function fitOppPillWidth() {
  if (typeof document === "undefined" || !document.body) return;
  const probe = document.createElement("span");
  probe.className = "pill opp-pill";
  probe.style.cssText = "position:absolute;visibility:hidden;left:-9999px;top:0;min-width:0;white-space:nowrap";
  document.body.appendChild(probe);
  let widest = 0;
  for (const team of NFL_ABBREVS) {
    for (let rank = 1; rank <= 32; rank++) {
      probe.textContent = `@${team} (${rank})`;
      widest = Math.max(widest, probe.getBoundingClientRect().width);
    }
  }
  probe.remove();
  if (widest > 0) document.documentElement.style.setProperty("--opp-pill-w", `${Math.ceil(widest)}px`);
}

if (typeof document !== "undefined") {
  const run = () => {
    fitOppPillWidth();
    if (document.fonts && document.fonts.ready) document.fonts.ready.then(fitOppPillWidth);
  };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", run);
  else run();
}

// Combined "Opp" + "Matchup" cell: @ prefix on the road, colored by the
// matchup RANK (always a full 0-1 spread within that position's own 32
// teams - see ratioForRank).
export function opponentCellHtml(weekEntry) {
  if (!weekEntry || !weekEntry.opponent) return `<span class="muted">BYE</span>`;
  const label = (weekEntry.home === false ? "@" : "") + teamCode(weekEntry.opponent);
  const hasRank = weekEntry.rank !== null && weekEntry.rank !== undefined;
  const color = colorForRatio(ratioForRank(weekEntry.rank));
  const rankTitle = hasRank ? `title="Matchup rank ${weekEntry.rank} of 32 (1 = best)"` : "";
  return `<span class="pill opp-pill" style="background:${color}" ${rankTitle}>${label}${hasRank ? ` (${weekEntry.rank})` : ""}</span>`;
}

// Full-cell color fill (not a pill) with the opponent centered above its
// matchup rank, no parentheses - for a dense weekly grid (one column per
// week) where every pixel of cell width matters more than in a single "Opp"
// column elsewhere. Shared by Start/Sit's Rest-of-season grid and Rankings'
// Schedule tab. Returns a full <td> (with its own background/data
// attributes), not just inner content - callers building a table row string
// directly can splice it in as-is.
export function rosCellHtml(weekEntry, position) {
  if (!weekEntry || !weekEntry.opponent) return `<td class="heat-cell ros-cell muted">BYE</td>`;
  const label = (weekEntry.home === false ? "@" : "") + teamCode(weekEntry.opponent);
  const hasRank = weekEntry.rank !== null && weekEntry.rank !== undefined;
  const color = colorForRatio(ratioForRank(weekEntry.rank));
  const rankTitle = hasRank ? `title="Matchup rank ${weekEntry.rank} of 32 (1 = best)"` : "";
  return `<td class="heat-cell ros-cell" style="background:${color}" ${rankTitle} data-opp-cell data-team="${escapeHtml(weekEntry.opponent)}" data-pos="${position}">
    <div class="ros-opp">${label}</div>
    ${hasRank ? `<div class="ros-rank">${weekEntry.rank}</div>` : ""}
  </td>`;
}

// Same cell shape/color as rosCellHtml (opponent on top, colored by that
// same matchup-rank scale - a good matchup and a good projection usually
// agree, and reusing it means Projections reads as a visual sibling of
// Schedule rather than an unrelated color scheme) - just with the actual
// projected point value as the headline number instead of the bare rank.
export function projectedCellHtml(weekEntry, position) {
  if (!weekEntry || !weekEntry.opponent) return `<td class="heat-cell ros-cell muted">BYE</td>`;
  const label = (weekEntry.home === false ? "@" : "") + teamCode(weekEntry.opponent);
  const hasRank = weekEntry.rank !== null && weekEntry.rank !== undefined;
  const color = colorForRatio(ratioForRank(weekEntry.rank));
  const rankTitle = hasRank ? `title="Matchup rank ${weekEntry.rank} of 32 (1 = best)"` : "";
  return `<td class="heat-cell ros-cell" style="background:${color}" ${rankTitle} data-opp-cell data-team="${escapeHtml(weekEntry.opponent)}" data-pos="${position}">
    <div class="ros-opp">${label}</div>
    <div class="ros-rank">${fmt(weekEntry.projected, 1)}</div>
  </td>`;
}

// Vegas-implied team total for the CURRENT week only (see engine/pipeline.py -
// a future week's line usually isn't posted yet, so weekEntry.implied_total
// is only ever non-null there). For a DST, the number that actually matters
// is the OPPOSING offense's implied total (how many points the team they're
// facing is expected to score), not their own - the caller is expected to
// pass the player's own current-week weekEntry regardless of position, this
// picks the right field internally. Weather (temp/wind/precip, outdoor/
// retractable-roof games only) rides along as a hover tooltip rather than
// its own column - there wasn't room to justify a whole column for it.
export function impliedTotalCellHtml(p, weekEntry) {
  if (!weekEntry) return `<span class="muted">&ndash;</span>`;
  const total = p.position === "DST" ? weekEntry.opponent_implied_total : weekEntry.implied_total;
  if (total === null || total === undefined) return `<span class="muted">&ndash;</span>`;
  const w = weekEntry.weather;
  const title = w ? ` title="${weatherTitle(w)}"` : "";
  return `<span${title}>${fmt(total, 1)}</span>`;
}

// Full detail for a hover tooltip - temp/wind plus precip% and, when NWS's
// forecast icon indicates one (see ingest/weather.py's _precip_type), which
// KIND of precip (Rain/Snow/Wintry Mix/Thunderstorm) rather than just a
// bare percentage that could mean either in December.
function weatherTitle(w) {
  const precip = `${w.precip_pct ?? 0}% precip${w.precip_type ? ` (${w.precip_type})` : ""}`;
  return `${w.temperature_f}&deg;F, wind ${w.wind}, ${precip} - ${w.short_forecast}`;
}

// precip_type (see ingest/weather.py's _precip_type) -> the one glyph that
// actually changes a start/sit read: is it wet or is it snow. Thunderstorm
// gets the rain glyph (still a passing-volume/fumble-risk rain game, just
// with lightning delay risk on top) rather than its own icon - not worth a
// third glyph for a fantasy-relevant distinction that isn't really there.
const _PRECIP_ICON = { Rain: "🌧️", Thunderstorm: "🌧️", Snow: "❄️", "Wintry Mix": "❄️" };

// Same weekEntry.weather data as impliedTotalCellHtml's hover tooltip above,
// rendered as its own visible cell for Start/Sit and Rankings' Overview tab,
// which can spare a whole column for it. Only ever populated for the
// CURRENT week (see engine/pipeline.py) - a dome game or one beyond NWS's
// ~7-day forecast horizon carries weather: null same as any other week, so
// this reads as a plain "-" rather than a special case.
export function weatherCellHtml(weekEntry) {
  const w = weekEntry && weekEntry.weather;
  if (!w) return `<span class="muted">&ndash;</span>`;
  const icon = _PRECIP_ICON[w.precip_type] || "";
  const text = `${w.temperature_f}&deg;F ${w.wind} ${w.wind_direction} ${w.precip_pct ?? 0}%${icon ? ` ${icon}` : ""}`;
  return `<span title="${weatherTitle(w)}">${text}</span>`;
}

// "Sun 3:25 PM" in the VIEWER's own local time zone - the pipeline only ever
// emits an absolute UTC instant (see ingest/nfl_data.py's
// kickoff_utc_from_schedule), so a plain Date + no explicit timeZone option
// is all that's needed; the browser supplies the rest.
export function formatKickoff(iso) {
  if (!iso) return null;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return null;
  const weekday = d.toLocaleDateString(undefined, { weekday: "short" });
  const time = d.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
  return `${weekday} ${time}`;
}
