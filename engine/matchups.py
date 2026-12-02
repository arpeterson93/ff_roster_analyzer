"""Per-position, per-NFL-team points-allowed, expressed as an opponent-strength
-adjusted index around 1.0 (1.15 = allows 15% more than an average offense
would be expected to score against an average defense)."""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import polars as pl

from engine.expected_points import weekly_xfp_points
from engine.scoring import ScoringRules, espn_points_allowed
from ingest.nfl_data import game_scores as _load_game_scores

OFFENSE_POSITIONS = ["QB", "RB", "WR", "TE", "K"]


@dataclass
class MatchupIndex:
    index: dict[str, dict[str, float]] = field(default_factory=dict)
    rank: dict[str, dict[str, int]] = field(default_factory=dict)
    allowed_ppg: dict[str, dict[str, float]] = field(default_factory=dict)
    l5_allowed_ppg: dict[str, dict[str, float]] = field(default_factory=dict)
    adjusted_allowed_ppg: dict[str, dict[str, float]] = field(default_factory=dict)
    pa_factor: dict[str, dict[str, float]] = field(default_factory=dict)
    season_used: int | None = None


def points_by_team_week_pos(
    df: pl.DataFrame, season: int, positions: list[str], scoring: ScoringRules
) -> dict[tuple[str, int, str], float]:
    rows = df.filter(
        (pl.col("season") == season) & (pl.col("season_type") == "REG") & (pl.col("position").is_in(positions))
    )
    table: dict[tuple[str, int, str], float] = {}
    for row in rows.iter_rows(named=True):
        key = (row["team"], row["week"], row["position"])
        table[key] = table.get(key, 0.0) + scoring.points_for_row(row)
    return table


def expected_points_by_team_week_pos(
    df: pl.DataFrame, season: int, positions: list[str], scoring: ScoringRules
) -> dict[tuple[str, int, str], float]:
    """Expected-points (xFP) twin of points_by_team_week_pos above, fed
    ffopportunity's weekly expected-stat rows (see engine/expected_points.py)
    instead of real player_stats rows. Same (team, week, position) keying -
    each team's OWN expected output, not pre-keyed by opponent; "allowed"
    is derived downstream the exact same way (allowed_by_team_week_pos/
    compute_matchup_index), fed this table instead of the actual one.

    No season_type filter, unlike points_by_team_week_pos - ffopportunity's
    weekly data has no such column at all (confirmed live), and its `week`
    numbering runs through the playoffs (1-22) with no flag distinguishing
    them. Harmless: every caller's own team_weeks/opponent lookup is built
    from the real NFL schedule and already only ever consults real
    regular-season weeks, so a playoff-week row in this table simply never
    gets looked up. `positions` should exclude "K" (and never include "DST")
    unless the caller specifically wants ffopportunity's own, essentially-
    never-populated K rows (see engine/expected_points.py's module
    docstring - no kicker model exists).

    `season` is matched as a STRING - ffopportunity's own `season` column is
    built from `substr(game_id, 1, 4)` (confirmed from its R source), so
    it's a string dtype ("2026"), unlike player_stats' own numeric season
    column points_by_team_week_pos compares against directly."""
    rows = df.filter((pl.col("season") == str(season)) & (pl.col("position").is_in(positions)))
    table: dict[tuple[str, int, str], float] = {}
    for row in rows.iter_rows(named=True):
        key = (row["posteam"], row["week"], row["position"])
        table[key] = table.get(key, 0.0) + weekly_xfp_points(row, scoring)
    return table


def dst_points_by_team_week_pos(
    team_stats_df: pl.DataFrame, schedules_df: pl.DataFrame, season: int, dst_scoring: ScoringRules
) -> dict[tuple[str, int, str], float]:
    """Keyed by (team, week, 'DST'): how many fantasy points that team's own
    DST unit scored that week - the exact same natural "team's own output"
    convention as points_by_team_week_pos for offense positions. Feeding this
    into the ordinary _index_for_basis machinery (no special-casing needed)
    naturally yields index['DST'][offense] = that offense's vulnerability to
    opposing defenses: _index_for_basis's own opponent lookup computes, for
    team X, "what X's week-w opponent's DST scored" as the value allowed BY
    X - i.e. exactly X's own vulnerability - normalized by that opposing
    defense's average scoring quality. That is precisely what project_player
    needs when it looks up index['DST'][opponent_this_week]."""
    rows = team_stats_df.filter((pl.col("season") == season) & (pl.col("season_type") == "REG"))
    if rows.height == 0:
        return {}
    scores = _load_game_scores(schedules_df, season)
    offense_by_game: dict[tuple[str, str], dict] = {
        (row["game_id"], row["team"]): row for row in rows.iter_rows(named=True)
    }
    table: dict[tuple[str, int, str], float] = {}
    for row in rows.iter_rows(named=True):
        game = scores.get(row["game_id"])
        opp_offense = offense_by_game.get((row["game_id"], row["opponent_team"]))
        if game is None or opp_offense is None or row["opponent_team"] not in game:
            continue
        points_allowed = espn_points_allowed(game[row["opponent_team"]], opp_offense, row["game_id"], row["opponent_team"])
        yards_allowed = (opp_offense.get("passing_yards") or 0) + (opp_offense.get("rushing_yards") or 0)
        pts = dst_scoring.dst_points_for_row(row, points_allowed=points_allowed, yards_allowed=yards_allowed)
        key = (row["team"], row["week"], "DST")
        table[key] = table.get(key, 0.0) + pts
    return table


def team_weeks_from_opponent(opponent: dict[tuple[str, int], str | None], teams: list[str], all_weeks: list[int]) -> dict[str, list[int]]:
    return {t: [w for w in all_weeks if opponent.get((t, w)) is not None] for t in teams}


def allowed_by_team_week_pos(
    points_by_team_week_pos: dict[tuple[str, int, str], float],
    opponent: dict[tuple[str, int], str | None],
    team_weeks: dict[str, list[int]],
    positions: list[str],
) -> dict[tuple[str, int, str], float]:
    """The raw (not index-normalized) points-allowed grid behind the
    forward-looking index: actual points each team allowed at each position,
    per week they played. Used for a "recent results" actual-history view,
    as opposed to MatchupIndex's forward-looking projection input."""
    result: dict[tuple[str, int, str], float] = {}
    for team, weeks in team_weeks.items():
        for w in weeks:
            opp = opponent.get((team, w))
            if opp is None:
                continue
            for pos in positions:
                result[(team, w, pos)] = points_by_team_week_pos.get((opp, w, pos), 0.0)
    return result


def opponent_avg_excl_by_team(
    points_by_team_week_pos: dict[tuple[str, int, str], float],
    opponent: dict[tuple[str, int], str | None],
    team_weeks: dict[str, list[int]],
    positions: list[str],
) -> dict[str, dict[str, float]]:
    """{position: {defense: average}} - for each defense's own played weeks,
    the mean of what THAT WEEK'S OPPONENT scored at this position across
    their own other games, excluding the very week they played this defense
    (leave-one-out, same protection _index_for_basis's own offense_avg_excl
    needs - a defense's own result against an opponent can't count toward
    how tough/weak that opponent "normally" is). Answers "were the offenses
    this defense actually faced good or bad on average" independent of how
    well this defense specifically played against them - the Matchups tab's
    "Opp Avg" column, a standalone twin of _index_for_basis's own internal
    offense_avg_excl (recomputed here rather than threaded out of that
    season/l5-scoped function, since this always wants the SAME full-season
    offense_avg_excl regardless of which basis a caller's index/allowed_ppg
    happens to be scoped to)."""
    offense_avg_excl: dict[tuple[str, str, int], float] = {}
    for team, weeks in team_weeks.items():
        for pos in positions:
            vals = {w: points_by_team_week_pos.get((team, w, pos), 0.0) for w in weeks}
            total = sum(vals.values())
            n = len(vals)
            for w in weeks:
                offense_avg_excl[(team, pos, w)] = (total - vals[w]) / (n - 1) if n > 1 else 0.0

    result: dict[str, dict[str, float]] = {pos: {} for pos in positions}
    for defense, weeks in team_weeks.items():
        for pos in positions:
            vals = []
            for w in weeks:
                opp = opponent.get((defense, w))
                if opp is None:
                    continue
                vals.append(offense_avg_excl.get((opp, pos, w), 0.0))
            result[pos][defense] = float(np.mean(vals)) if vals else 0.0
    return result


def _index_for_basis(
    team_week_pos_points: dict[tuple[str, int, str], float],
    opponent: dict[tuple[str, int], str | None],
    team_weeks: dict[str, list[int]],
    positions: list[str],
    weeks_subset_fn,
) -> tuple[dict[str, dict[str, float]], dict[str, dict[str, float]]]:
    """Returns (index, allowed_ppg) for each position/team, using only the weeks
    weeks_subset_fn(team) selects out of that team's played weeks (season = all,
    l5 = the trailing 5).

    Each week's ratio is normalized by the opponent's own average output
    EXCLUDING that very week (leave-one-out) - a defense's adjustment factor
    must never benefit from its own result against that opponent, which a
    plain per-team average would otherwise partly be built from.

    `index` (a MEAN OF EACH WEEK'S OWN ratio, averaged across weeks) is no
    longer used by compute_matchup_index's own result.index - see that
    function's own docstring for why it switched to a ratio-of-averages
    calc instead. Kept completely unchanged here, `index` and all, purely so
    this function's own direct unit tests (which exercise its real,
    still-correct mean-of-ratios math) keep passing - compute_matchup_index
    itself now only ever reads this function's `allowed_ppg` return."""
    offense_avg_excl: dict[tuple[str, str, int], float] = {}
    for team, weeks in team_weeks.items():
        for pos in positions:
            vals = {w: team_week_pos_points.get((team, w, pos), 0.0) for w in weeks}
            total = sum(vals.values())
            n = len(vals)
            for w in weeks:
                offense_avg_excl[(team, pos, w)] = (total - vals[w]) / (n - 1) if n > 1 else 0.0

    index: dict[str, dict[str, float]] = {pos: {} for pos in positions}
    allowed_ppg: dict[str, dict[str, float]] = {pos: {} for pos in positions}
    for defense, weeks in team_weeks.items():
        subset = weeks_subset_fn(weeks)
        for pos in positions:
            ratios = []
            allowed_vals = []
            for w in subset:
                opp = opponent.get((defense, w))
                if opp is None:
                    continue
                allowed = team_week_pos_points.get((opp, w, pos), 0.0)
                allowed_vals.append(allowed)
                denom = offense_avg_excl.get((opp, pos, w), 0.0)
                if denom > 0:
                    ratios.append(allowed / denom)
            index[pos][defense] = float(np.mean(ratios)) if ratios else 1.0
            allowed_ppg[pos][defense] = float(np.mean(allowed_vals)) if allowed_vals else 0.0
    return index, allowed_ppg


def _league_avg_by_pos(
    points: dict[tuple[str, int, str], float], team_weeks: dict[str, list[int]], positions: list[str]
) -> dict[str, float]:
    """Plain (non-excluding) league-wide average points scored per team-week
    at each position - the population baseline used to express the
    opponent-adjusted index back in point units for adjusted_allowed_ppg."""
    result: dict[str, float] = {}
    for pos in positions:
        vals = [points.get((t, w, pos), 0.0) for t, weeks in team_weeks.items() for w in weeks]
        result[pos] = float(np.mean(vals)) if vals else 0.0
    return result


def _clamp(value: float, bounds: tuple[float, float]) -> float:
    return max(bounds[0], min(bounds[1], value))


def _rank_positions(index: dict[str, dict[str, float]]) -> dict[str, dict[str, int]]:
    """1 = best/easiest matchup for the offense (highest index, allows the
    most points), N = toughest. This is the "he's got a #1 matchup this
    week" convention - matches how the site colors and sorts by rank."""
    rank: dict[str, dict[str, int]] = {}
    for pos, team_index in index.items():
        ordered = sorted(team_index.items(), key=lambda kv: kv[1], reverse=True)
        rank[pos] = {team: i + 1 for i, (team, _) in enumerate(ordered)}
    return rank


@dataclass
class ScheduleStrength:
    """1-32 rank (and the raw averaged index behind it) per (timeframe,
    position, team) - see compute_schedule_strength."""

    rank: dict[str, dict[str, dict[str, int]]] = field(default_factory=dict)
    avg_index: dict[str, dict[str, dict[str, float]]] = field(default_factory=dict)


def compute_schedule_strength(
    matchup_index: MatchupIndex,
    opponent: dict[tuple[str, int], str | None],
    teams: list[str],
    positions: list[str],
    weeks_by_timeframe: dict[str, list[int]],
    index_clamp: tuple[float, float],
    week_weights: dict[str, dict[int, float]] | None = None,
) -> ScheduleStrength:
    """How favorable a TEAM's own remaining schedule is, per position, over
    a given window of weeks (e.g. "reg" = remaining regular-season weeks,
    "playoffs" = the fantasy-playoff weeks) - the "best remaining schedule"
    view, as opposed to MatchupIndex's own single-week matchup rank.

    Reuses the exact per-week opponent-index lookup project_player already
    uses for a single week (matchup_index.index[pos].get(opponent), clamped
    the same way), just averaged across a whole window of weeks instead of
    one, then ranked across all 32 teams in the same direction
    _rank_positions already uses for a single week: 1 = highest average
    index = that team's offense facing the weakest defenses on average over
    this window = the best fantasy schedule. A team with no weeks in a
    given window (already past reg_season_count when "reg" is asked for,
    say) is simply absent from that window's rank/avg_index, rather than
    given an arbitrary rank - there's no real schedule left to rank.

    `week_weights` optionally gives a timeframe its own per-week weights (a week not listed counts 1.0), turning
    that window's average into a weighted one - e.g. a "wtd" window over every remaining week with the fantasy
    playoff weeks counting double."""
    result = ScheduleStrength()
    for timeframe, weeks in weeks_by_timeframe.items():
        wts = (week_weights or {}).get(timeframe, {})
        result.rank[timeframe] = {}
        result.avg_index[timeframe] = {}
        for pos in positions:
            avg_by_team: dict[str, float] = {}
            for team in teams:
                vals = []
                ws = []
                for w in weeks:
                    opp = opponent.get((team, w))
                    if opp is None:  # bye
                        continue
                    vals.append(_clamp(matchup_index.index.get(pos, {}).get(opp, 1.0), index_clamp))
                    ws.append(wts.get(w, 1.0))
                if vals:
                    avg_by_team[team] = float(np.average(vals, weights=ws))
            result.avg_index[timeframe][pos] = avg_by_team
            ordered = sorted(avg_by_team.items(), key=lambda kv: kv[1], reverse=True)
            result.rank[timeframe][pos] = {team: i + 1 for i, (team, _) in enumerate(ordered)}
    return result


def compute_matchup_index(
    current_points: dict[tuple[str, int, str], float],
    prior_points: dict[tuple[str, int, str], float],
    current_season: int,
    prior_season: int,
    weeks_played: int,
    opponent: dict[tuple[str, int], str | None],
    prior_opponent: dict[tuple[str, int], str | None],
    positions: list[str],
    *,
    pa_basis: str,
    pa_l5_weight: float,
    pa_prior_season_weeks: int,
    index_clamp: tuple[float, float],
    game_final: dict[tuple[str, int], bool] | None = None,
) -> MatchupIndex:
    """Opponent-strength-adjusted points-allowed index, generic over any
    "position" whose points-by-team-week table is supplied - offense
    positions (from points_by_team_week_pos) and the DST pseudo-position
    (from dst_points_by_team_week_pos) share this exact code path; a caller
    with both should merge their tables and pass one combined `positions`
    list so DST gets ranked/blended identically to everything else.

    `opponent` and `prior_opponent` MUST be each season's own schedule - who
    a team played in a given week differs year to year, so the prior-season
    ratios have to be built from the prior season's own opponent map, not
    reused from the current season's.

    `weeks_played` is the blend-weight input (callers should pass
    ingest.nfl_data.weeks_complete, not weeks_played, so the prior-season
    fallback doesn't get pulled toward the current season on the strength of
    a single Thursday game). `game_final` (from
    ingest.nfl_data.game_final_by_team_week), when given, replaces the
    `w <= weeks_played` cutoff for which of a team's own weeks count as
    "played" with a real per-game completion check - a team whose game
    hasn't kicked off yet no longer gets a same-week 0.0 just because another
    game that week is final. Omitting it keeps the old global-cutoff
    behavior for existing callers/tests.

    `index` (and so `rank`, and everything downstream of either - Rankings'
    Opp column, Schedule/Start-Sit's ROS grid, engine/valuation.py's weekly
    opponent adjustment) is now THE SAME ratio-of-averages calculation as
    pa_factor/adjusted_allowed_ppg below (the Matchups tab's own "Opp-
    Adjusted" number) - ratio of two plain point averages
    (allowed_ppg / opp_avg_excl), not the OLD mean-of-each-week's-own-ratio
    approach _index_for_basis itself still computes (its own `index` return
    value is deliberately discarded below - that function is kept exactly as
    it was, including its own direct unit tests, purely for its allowed_ppg
    output now). See the conversation this was built from: a user comparing
    Rankings' displayed Opp rank against the Matchups tab's own rank for the
    same (team, position) found them disagreeing (Indianapolis vs QB: 7th
    here, 8th there) - two genuinely different formulas computing what reads
    as "the same number" on screen. Unifying on the Matchups tab's simpler,
    more legible ratio-of-averages calc (recommended and chosen over keeping
    them separate) means projections/valuation lose the week-to-week
    smoothing mean-of-ratios provided - accepted as the right tradeoff for
    one consistent, easy-to-hand-verify number everywhere instead of two
    quietly-different ones."""
    teams = sorted({t for (t, _), o in opponent.items() if o is not None} | {o for o in opponent.values() if o})
    all_weeks = sorted({w for (_, w) in opponent.keys()})
    team_weeks = team_weeks_from_opponent(opponent, teams, all_weeks)

    prior_all_weeks = sorted({w for (_, w) in prior_opponent.keys()})
    prior_team_weeks = team_weeks_from_opponent(prior_opponent, teams, prior_all_weeks)
    _, prior_allowed = _index_for_basis(prior_points, prior_opponent, prior_team_weeks, positions, lambda ws: ws)
    prior_league_avg = _league_avg_by_pos(prior_points, prior_team_weeks, positions)
    prior_opp_avg_excl = opponent_avg_excl_by_team(prior_points, prior_opponent, prior_team_weeks, positions)
    # The SAME ratio-of-averages formula pa_factor/adjusted_allowed_ppg use
    # below, applied to prior-season data - what the no-current-data branch
    # uses as `index` outright, and what the main branch's own prior/current
    # blend (the `w` weighting further down) blends against. Dropping the
    # constant `league_avg` numerator pa_factor itself carries doesn't change
    # any TEAM's RANK relative to others at the same position (every team's
    # ratio is scaled by the exact same positive constant), so this stays a
    # legitimate ~1.0-centered index while still producing identical ranks to
    # sorting by adjusted_allowed_ppg directly, the way the Matchups tab does.
    prior_ratio_index = {
        pos: {
            t: (prior_allowed[pos][t] / prior_opp_avg_excl[pos][t]) if prior_opp_avg_excl[pos].get(t, 0.0) > 0 else 1.0
            for t in prior_allowed[pos]
        }
        for pos in positions
    }

    result = MatchupIndex()

    no_current_data = not any(game_final.values()) if game_final is not None else weeks_played <= 0
    if no_current_data:
        for pos in positions:
            result.index[pos] = {t: _clamp(v, index_clamp) for t, v in prior_ratio_index[pos].items()}
            result.allowed_ppg[pos] = dict(prior_allowed[pos])
            result.l5_allowed_ppg[pos] = dict(prior_allowed[pos])
            result.pa_factor[pos] = {
                t: (prior_league_avg[pos] / prior_opp_avg_excl[pos][t]) if prior_opp_avg_excl[pos].get(t, 0.0) > 0 else 1.0
                for t in prior_allowed[pos]
            }
            result.adjusted_allowed_ppg[pos] = {
                t: result.allowed_ppg[pos][t] * result.pa_factor[pos][t] for t in prior_allowed[pos]
            }
        result.rank = _rank_positions(result.index)
        result.season_used = prior_season
        return result

    cur_points = current_points
    if game_final is not None:
        played_weeks = {t: [w for w in ws if game_final.get((t, w), False)] for t, ws in team_weeks.items()}
    else:
        played_weeks = {t: [w for w in ws if w <= weeks_played] for t, ws in team_weeks.items()}

    _, cur_season_allowed = _index_for_basis(cur_points, opponent, played_weeks, positions, lambda ws: ws)
    _, cur_l5_allowed = _index_for_basis(cur_points, opponent, played_weeks, positions, lambda ws: ws[-5:])

    if pa_basis == "season":
        cur_allowed_for_index = cur_season_allowed
    elif pa_basis == "l5":
        cur_allowed_for_index = cur_l5_allowed
    else:  # blend - the two RAW allowed-points averages blended first (both
        # already plain point-per-game numbers, a natural thing to blend),
        # then divided by the one season-long opp_avg_excl below ONCE -
        # simpler than blending two already-divided ratios, and matches the
        # same "one season-long factor, whichever average it's scaling"
        # convention pa_factor/adjusted_allowed_ppg already use for L5.
        cur_allowed_for_index = {
            pos: {
                t: pa_l5_weight * cur_l5_allowed[pos].get(t, 0.0) + (1 - pa_l5_weight) * cur_season_allowed[pos].get(t, 0.0)
                for t in cur_season_allowed[pos]
            }
            for pos in positions
        }

    league_avg = _league_avg_by_pos(cur_points, played_weeks, positions)
    # The SAME opponent-strength baseline `index` above (prior_ratio_index)
    # and below (cur_ratio_index) both use - a ratio of two plain point
    # averages (allowed/opp_avg_excl), not a mean of each week's own ratio.
    # See this function's own docstring for why these two used to be
    # deliberately different numbers and no longer are.
    opp_avg_excl = opponent_avg_excl_by_team(cur_points, opponent, played_weeks, positions)
    cur_ratio_index = {
        pos: {
            t: (cur_allowed_for_index[pos][t] / opp_avg_excl[pos][t]) if opp_avg_excl[pos].get(t, 0.0) > 0 else 1.0
            for t in cur_allowed_for_index[pos]
        }
        for pos in positions
    }

    w = min(weeks_played / pa_prior_season_weeks, 1.0) if pa_prior_season_weeks > 0 else 1.0
    for pos in positions:
        blended = {}
        for t in teams:
            cur_v = cur_ratio_index[pos].get(t, 1.0)
            prior_v = prior_ratio_index[pos].get(t, 1.0)
            blended[t] = _clamp(w * cur_v + (1 - w) * prior_v, index_clamp)
        result.index[pos] = blended
        result.allowed_ppg[pos] = dict(cur_season_allowed[pos])
        result.l5_allowed_ppg[pos] = dict(cur_l5_allowed[pos])
        # Raw/Adjusted stay pure current-season (matching allowed_ppg above),
        # not blended with prior-season data.
        result.pa_factor[pos] = {
            t: (league_avg[pos] / opp_avg_excl[pos][t]) if opp_avg_excl[pos].get(t, 0.0) > 0 else 1.0
            for t in teams
        }
        result.adjusted_allowed_ppg[pos] = {
            t: result.allowed_ppg[pos][t] * result.pa_factor[pos][t] for t in teams
        }

    result.rank = _rank_positions(result.index)
    result.season_used = current_season if w >= 1.0 else prior_season
    return result
