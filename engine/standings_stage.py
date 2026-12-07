"""Standings/schedule outputs, shared by the full/refresh pipeline
(engine/pipeline.py) and the gameday live tier (engine/live.py) - extracted
from run_league so the live tier can rebuild the exact same win%/playoff-odds
numbers from already-computed outputs (lineups.json's per-week team totals +
SD) plus a fresh ESPN live-status fetch, without re-running any projection
work."""
from __future__ import annotations

from ingest.base import Matchup
from engine.standings import (
    PlayedMatchup,
    RemainingMatchup,
    SeedConfig,
    SeedTeamState,
    TeamState,
    bracket_bye_count,
    bracket_rounds,
    compute_current_seeds,
    matchup_win_probability,
    simulate_playoffs,
    encode_paths,
)
from engine.scenarios import build_scenarios
from ingest.settings_sheet import parse_seeding_config


def build_fa_pool(players_by_id: dict[str, dict]) -> dict[str, list[str]]:
    """{position: [free-agent ids, best this-week projection first]} - the waiver-wire pool
    live_team_mean_sd draws a zero-projected starter's replacement from. Only players on no fantasy
    roster with a positive projection (a live-tier stub, which has no fantasy_team_id key, is a rostered
    starter, never a free agent)."""
    pool: dict[str, list[str]] = {}
    for pid, p in players_by_id.items():
        if "fantasy_team_id" in p and p["fantasy_team_id"] is None and (p.get("this_week") or 0.0) > 0:
            pool.setdefault(p["position"], []).append(pid)
    for ids in pool.values():
        ids.sort(key=lambda i: players_by_id[i]["this_week"], reverse=True)
    return pool


def live_team_mean_sd(
    players_by_id: dict[str, dict],
    started_by_team: dict[int, set[str]],
    current_week: int,
    live_status: dict[int, tuple[float, bool]],
    remaining_frac: dict[str, float],
    *,
    fallback_sd_by_pos: dict[str, float] | None = None,
    fa_pool: dict[str, list[str]] | None = None,
    replaced_out: dict[int, dict[str, str]] | None = None,
) -> tuple[dict[int, tuple[float, float]], dict[int, dict[str, float]], dict[int, dict[str, float]]]:
    """Per-team (mean, sd) for the CURRENT week only, blending each starter's
    live box-score points so far with their remaining-game-fraction share of
    the pregame projection (see the extended comment this was moved from, in
    engine/pipeline.py's git history, for the exact blend derivation and its
    live-verification against a real in-game ESPN projection).

    Returns (team_live_mean_sd, live_points_by_team, live_projected_by_team):
    - live_points_by_team is each starter's REAL points-so-far only (not the
      blended projection), used both for schedule.json's current-week live
      home_score/away_score (sum over a team's starters) and live.json's
      per-player "points" detail.
    - live_projected_by_team is that SAME starter's blended points-so-far +
      remaining-fraction share of their pregame projection - the exact
      per-player number this function sums into team_live_mean_sd's own
      mean, exposed per player (live.json's "projected_points") so a caller
      can show a meaningful in-progress number for a player who's mid-game
      or hasn't kicked off yet instead of a bare, still-0 points-so-far.

    `players_by_id[pid]` needs `position`, `nfl_team`, `espn_id`, `this_week`
    (pregame mean) and a `weekly` list with a `{"week": current_week, "sd":
    ...}` entry - exactly players.json's own per-player shape, so a caller
    can pass that straight through. A player missing from `players_by_id`
    (e.g. a live-tier starter never in the nightly baseline) is the caller's
    job to stub in first (see engine/live.py) - this function does not
    special-case a missing id.

    `fallback_sd_by_pos`: used only when a player has no `weekly` entry for
    `current_week` (or that entry's `sd` is None) - the live tier's own
    stubbed-in starters use this (meta.json's `position_week_sd`) rather than
    a hard 0.0, since a real player has real week-to-week variance even
    without his own projection on file."""
    fallback_sd_by_pos = fallback_sd_by_pos or {}
    team_live_mean_sd: dict[int, tuple[float, float]] = {}
    live_points_by_team: dict[int, dict[str, float]] = {}
    live_projected_by_team: dict[int, dict[str, float]] = {}

    def _pregame(pid):
        p = players_by_id[pid]
        wp = next((w for w in p.get("weekly", []) if w["week"] == current_week), None)
        sd = wp["sd"] if wp and wp.get("sd") is not None else fallback_sd_by_pos.get(p["position"], 0.0)
        return p.get("this_week") or 0.0, sd

    def _not_started(pid) -> bool:
        """True while this player's game has not kicked off (a bye team has no scoreboard entry, so it
        reads as 1.0 here too, but a bye player projects 0 anyway)."""
        p = players_by_id[pid]
        live = live_status.get(p["espn_id"])
        frac = remaining_frac.get(p["nfl_team"])
        if frac is None:
            frac = 0.0 if (live is not None and live[1]) else 1.0
        return frac >= 1.0 and (live[0] if live is not None else 0.0) == 0.0

    for team_id, starters in started_by_team.items():
        mean_total = 0.0
        var_total = 0.0
        player_points: dict[str, float] = {}
        player_projected: dict[str, float] = {}
        # A starter projected at 0 who has not played yet (Out/IR, or a bye) will not score: assume the
        # manager covers the slot with the best waiver-wire player at his position whose game has not
        # started either, as the lineup tier does for future weeks. A player who has actually scored (even
        # 0) is a real result, not a projection, and is left alone.
        replacements: dict[str, str] = {}
        if fa_pool:
            taken = set(starters)
            for pid in sorted(starters):
                if pid not in players_by_id or _pregame(pid)[0] > 0 or not _not_started(pid):
                    continue
                for fa_id in fa_pool.get(players_by_id[pid]["position"], []):
                    if fa_id in taken or fa_id not in players_by_id or _pregame(fa_id)[0] <= 0 or not _not_started(fa_id):
                        continue
                    replacements[pid] = fa_id
                    taken.add(fa_id)
                    break
        if replaced_out is not None:
            replaced_out[team_id] = dict(replacements)
        for pid in [s for s in starters if s not in replacements] + list(replacements.values()):
            p = players_by_id[pid]
            wp = next((w for w in p.get("weekly", []) if w["week"] == current_week), None)
            pregame_mean = p.get("this_week") or 0.0
            pregame_sd = wp["sd"] if wp and wp.get("sd") is not None else fallback_sd_by_pos.get(p["position"], 0.0)
            live = live_status.get(p["espn_id"])
            points_so_far = live[0] if live is not None else 0.0
            frac = remaining_frac.get(p["nfl_team"])
            if frac is None:
                frac = 0.0 if (live is not None and live[1]) else 1.0
            blended = points_so_far + frac * pregame_mean
            player_points[pid] = points_so_far
            player_projected[pid] = blended
            mean_total += blended
            var_total += (pregame_sd * (frac**0.5)) ** 2
        team_live_mean_sd[team_id] = (mean_total, var_total**0.5)
        live_points_by_team[team_id] = player_points
        live_projected_by_team[team_id] = player_projected
    return team_live_mean_sd, live_points_by_team, live_projected_by_team


def standings_outputs(
    espn_teams: list,
    espn_matchups: list[Matchup],
    settings,
    sim_cfg: dict,
    current_week: int,
    team_week_mean: dict[tuple[int, int], float],
    team_week_sd: dict[tuple[int, int], float],
    team_live_mean_sd: dict[int, tuple[float, float]],
    live_points_by_team: dict[int, dict[str, float]],
    *,
    week_started: bool,
    paths_out: dict | None = None,
    scenarios_out: dict | None = None,
) -> tuple[list[dict], list[dict]]:
    """(schedule_out, standings_out) - real records/seeds plus simulated
    playoff odds. `week_started` gates the current week's matchup rows'
    `live` flag (and live home_score/away_score) on whether the week has
    actually kicked off - true whenever engine/live.py calls this at all
    (its own gate already confirmed a live/recently-finished game), computed
    by the full/refresh caller from ingest.nfl_data.week_for_kickoff so a
    nightly run before kickoff doesn't show a spurious 0-0 "(live)" score.

    paths_out: optional dict, filled with the sim_paths.json payload (see
    engine.standings.encode_paths) when passed. scenarios_out: likewise for scenarios.json (engine.scenarios), left
    empty when more than two regular-season weeks remain."""
    remaining = [
        RemainingMatchup(week=m.week, home_team_id=m.home_team_id, away_team_id=m.away_team_id)
        for m in espn_matchups if not m.played and m.week <= settings.reg_season_count
    ]

    # D8: simulate_playoffs' own per-week input for the CURRENT week is
    # overridden with the live in-progress distribution (rather than the
    # plain pregame projection) so playoff odds reflect games actually
    # underway, not just today's date.
    sim_team_week_mean = dict(team_week_mean)
    sim_team_week_sd = dict(team_week_sd)
    if week_started:
        for team_id, (mean, sd) in team_live_mean_sd.items():
            sim_team_week_mean[(team_id, current_week)] = mean
            sim_team_week_sd[(team_id, current_week)] = sd

    def _win_pcts(m: Matchup) -> tuple[float | None, float | None]:
        if m.played:
            return None, None
        if (
            week_started and m.week == current_week
            and m.home_team_id in team_live_mean_sd and m.away_team_id in team_live_mean_sd
        ):
            home_mean_sd, away_mean_sd = team_live_mean_sd[m.home_team_id], team_live_mean_sd[m.away_team_id]
        elif (m.home_team_id, m.week) in team_week_mean and (m.away_team_id, m.week) in team_week_mean:
            home_mean_sd = (team_week_mean[(m.home_team_id, m.week)], team_week_sd[(m.home_team_id, m.week)])
            away_mean_sd = (team_week_mean[(m.away_team_id, m.week)], team_week_sd[(m.away_team_id, m.week)])
        else:
            return None, None
        home_win_pct = matchup_win_probability(*home_mean_sd, *away_mean_sd)
        return home_win_pct, 1.0 - home_win_pct

    schedule_out = []
    for m in espn_matchups:
        home_win_pct, away_win_pct = _win_pcts(m)
        is_live = (
            week_started and not m.played and m.week == current_week
            and m.home_team_id in live_points_by_team and m.away_team_id in live_points_by_team
        )
        row = {
            "week": m.week, "home_team_id": m.home_team_id, "away_team_id": m.away_team_id,
            "home_score": m.home_score, "away_score": m.away_score, "played": m.played,
            "home_win_pct": home_win_pct, "away_win_pct": away_win_pct, "live": is_live,
        }
        if is_live:
            row["home_score"] = sum(live_points_by_team[m.home_team_id].values())
            row["away_score"] = sum(live_points_by_team[m.away_team_id].values())
        schedule_out.append(row)

    team_states = [
        TeamState(team_id=t.team_id, division_id=t.division_id, wins=t.wins, losses=t.losses, ties=t.ties, points_for=t.points_for, points_against=t.points_against)
        for t in espn_teams
    ]
    # --- seeding rules (shared by the simulation and the real current seed) ---
    # Configurable per-seed tiebreakers (see docs/js/settings.js and README's
    # "Settings sheet" section): which seeds are division winners, and each
    # seed's own tiebreak chain (e.g. The O League's seed 6 = most points for
    # among the teams outside seeds 1-5). The simulation seeds every simulated
    # season with the SAME rules the real standings use. Falls back to
    # division_winners_first + wins->PF for every seed until seeding is
    # actually configured in the settings sheet, so unconfigured leagues don't
    # silently change.
    division_count = len(set(settings.divisions.keys()) & {t.division_id for t in espn_teams})
    division_tiebreak_order, seed_configs = parse_seeding_config(sim_cfg.get("seeding_raw", {}))
    if not division_tiebreak_order:
        division_tiebreak_order = ["wins", "points_for"]
    if not seed_configs:
        seed_configs = {
            n: SeedConfig(division_priority=sim_cfg["division_winners_first"] and n <= division_count, tiebreak_order=["wins", "points_for"])
            for n in range(1, settings.playoff_team_count + 1)
        }
    # Playoff rounds: one NFL week each, straight after the regular season. Games already played
    # (once the bracket is underway) pin their real winners.
    playoff_weeks = [settings.reg_season_count + r + 1 for r in range(bracket_rounds(settings.playoff_team_count))]
    playoff_results: dict[tuple[int, frozenset], int] = {}
    for m in espn_matchups:
        if m.played and m.week in playoff_weeks and m.home_score is not None and m.away_score is not None and m.home_score != m.away_score:
            playoff_results[(m.week, frozenset((m.home_team_id, m.away_team_id)))] = m.home_team_id if m.home_score > m.away_score else m.away_team_id
    raw_paths: dict | None = {} if paths_out is not None else None
    sim_results = simulate_playoffs(
        team_states, remaining, sim_team_week_mean, sim_team_week_sd,
        iterations=sim_cfg["iterations"], seed=sim_cfg["seed"],
        playoff_team_count=settings.playoff_team_count, division_winners_first=sim_cfg["division_winners_first"],
        paths=raw_paths, seed_configs=seed_configs, division_tiebreak_order=division_tiebreak_order,
        playoff_weeks=playoff_weeks, playoff_reseed=bool(sim_cfg.get("playoff_reseed", False)), playoff_results=playoff_results,
    )
    if paths_out is not None:
        paths_out.update(encode_paths(raw_paths))
    if scenarios_out is not None:
        scenarios = build_scenarios(
            team_states, remaining, sim_team_week_mean, sim_team_week_sd,
            {(r["week"], r["home_team_id"], r["away_team_id"]): r["home_win_pct"] for r in schedule_out if not r["played"]},
            playoff_team_count=settings.playoff_team_count, bye_seeds=bracket_bye_count(settings.playoff_team_count),
            seed_configs=seed_configs, division_tiebreak_order=division_tiebreak_order, seed=sim_cfg["seed"],
        )
        if scenarios:
            scenarios_out.update(scenarios)

    seed_team_states = [
        SeedTeamState(
            team_id=t.team_id, division_id=t.division_id, wins=t.wins, losses=t.losses, ties=t.ties,
            points_for=t.points_for, points_against=t.points_against,
        )
        for t in espn_teams
    ]
    played_matchups = [
        PlayedMatchup(home_team_id=m.home_team_id, away_team_id=m.away_team_id, home_score=m.home_score, away_score=m.away_score)
        for m in espn_matchups
        if m.played and m.home_score is not None and m.away_score is not None
    ]
    current_seeds = compute_current_seeds(
        seed_team_states, played_matchups, settings.playoff_team_count, division_tiebreak_order, seed_configs,
    )

    # --- "thru this week": the standings one week out ---
    # Current record/PF/PA plus this week's (current_week's) matchups played out
    # at their projected scores - the live blend (real points so far + the
    # remaining share of each starter's projection) once the week has kicked
    # off, the pregame projection before that - and seeded with the exact same
    # tiebreak rules as the current seed. None for every team when there is no
    # unplayed regular-season week left to step into.
    thru = _thru_week_standings(
        espn_teams, espn_matchups, settings, current_week, team_week_mean, team_live_mean_sd, week_started,
        played_matchups, seed_team_states, division_tiebreak_order, seed_configs,
    )

    standings_out = []
    for t in espn_teams:
        s = sim_results[t.team_id]
        standings_out.append(
            {
                "team_id": t.team_id, "wins": t.wins, "losses": t.losses, "ties": t.ties, "points_for": t.points_for,
                "points_against": t.points_against, "seed": current_seeds.get(t.team_id),
                "thru": thru.get(t.team_id),
                "division": settings.divisions.get(t.division_id, str(t.division_id)),
                "expected_wins": s["expected_wins"], "playoff_odds": s["playoff_odds"], "bye_odds": s["bye_odds"],
                "division_win_odds": s["division_win_odds"], "seed_probs": s["seed_probs"], "iterations": s["iterations"],
                "title_game_odds": s["title_game_odds"], "title_odds": s["title_odds"],
            }
        )

    return schedule_out, standings_out


def _thru_week_standings(
    espn_teams, espn_matchups, settings, current_week, team_week_mean, team_live_mean_sd, week_started,
    played_matchups, seed_team_states, division_tiebreak_order, seed_configs,
) -> dict[int, dict]:
    """{team_id: {week, wins, losses, ties, points_for, points_against, seed,
    result, opponent_id, projected_score, opponent_score}} - see the call site.
    A team with no projectable game that week (bye, or no projection yet)
    keeps its current record and just gets re-seeded."""
    if current_week > settings.reg_season_count:
        return {}
    week_matchups = [m for m in espn_matchups if not m.played and m.week == current_week]
    if not week_matchups:
        return {}

    def means(m: Matchup):
        if week_started and m.home_team_id in team_live_mean_sd and m.away_team_id in team_live_mean_sd:
            return team_live_mean_sd[m.home_team_id][0], team_live_mean_sd[m.away_team_id][0]
        if (m.home_team_id, current_week) in team_week_mean and (m.away_team_id, current_week) in team_week_mean:
            return team_week_mean[(m.home_team_id, current_week)], team_week_mean[(m.away_team_id, current_week)]
        return None

    info = {
        t.team_id: {"week": current_week, "wins": t.wins, "losses": t.losses, "ties": t.ties,
                    "points_for": t.points_for, "points_against": t.points_against,
                    "result": None, "opponent_id": None, "projected_score": None, "opponent_score": None}
        for t in espn_teams
    }
    projected_played = list(played_matchups)
    for m in week_matchups:
        scores = means(m)
        if scores is None or m.home_team_id not in info or m.away_team_id not in info:
            continue
        home, away = scores
        for team_id, opp_id, mine, theirs in ((m.home_team_id, m.away_team_id, home, away), (m.away_team_id, m.home_team_id, away, home)):
            row = info[team_id]
            row["points_for"] += mine
            row["points_against"] += theirs
            row["opponent_id"], row["projected_score"], row["opponent_score"] = opp_id, mine, theirs
            if mine > theirs:
                row["wins"] += 1
                row["result"] = "W"
            elif mine < theirs:
                row["losses"] += 1
                row["result"] = "L"
            else:
                row["ties"] += 1
                row["result"] = "T"
        projected_played.append(
            PlayedMatchup(home_team_id=m.home_team_id, away_team_id=m.away_team_id, home_score=home, away_score=away)
        )

    projected_states = [
        SeedTeamState(
            team_id=t.team_id, division_id=t.division_id, wins=info[t.team_id]["wins"], losses=info[t.team_id]["losses"],
            ties=info[t.team_id]["ties"], points_for=info[t.team_id]["points_for"], points_against=info[t.team_id]["points_against"],
        )
        for t in seed_team_states
    ]
    seeds = compute_current_seeds(
        projected_states, projected_played, settings.playoff_team_count, division_tiebreak_order, seed_configs,
    )
    for team_id, row in info.items():
        row["seed"] = seeds.get(team_id)
    return info
