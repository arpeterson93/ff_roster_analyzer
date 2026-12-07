"""Exact end-of-season playoff scenarios (the Standings page's "Scenarios" view).

With one or two regular-season weeks left, every combination of remaining game results can be listed
outright (2 weeks x 6 games = 4,096 outcomes) instead of simulated. For each outcome this module seeds the
league with its real rules and records, per team, how sure the playoff spot / first-round bye / division
title is: 100 = certain, 0 = impossible, 1-99 = depends on a points-for tiebreak (the number is the chance
the team wins that tiebreak, from each team's projected remaining points). The browser (docs/js/scenarios.js)
turns that table into clinch / elimination / "what each team needs" text, weighting outcomes by each game's
win probability.

Points for can decide a seed outright (The O League's 6th seed is simply the highest-scoring team left), so it is
bounded rather than ignored: a team's best case puts its final points at +5 SD and every other team's at -5 SD, its
worst case the reverse. In even in the worst case -> 100; out even in the best case -> 0; anything between is
resolved by sampling every team's final points (projected mean/SD), the same draws reused across outcomes."""
from __future__ import annotations

import base64

import numpy as np

from engine.standings import SeedConfig, TeamState, RemainingMatchup

MAX_WEEKS = 2     # beyond this the simulation (Paths view) does the job better
MAX_GAMES = 12    # 2 weeks x 6 matchups
PF_DRAWS = 100    # samples per PF-dependent outcome
_BOUND_SD = 5.0   # "certain" means safe even if points land 5 SD against the team and 5 SD for everyone else


def _seed_season(w, p, a, division_ids, members_of, seed_configs, div_order, playoff_team_count):
    """(seeds in order as team indices, division-winner indices) - the same rules as
    engine.standings.simulate_playoffs' configured-seed path (head_to_head is not evaluable here)."""
    n = len(w)

    def key_for(order):
        def key(i):
            parts = []
            for c in order:
                if c == "wins":
                    parts.append(-w[i])
                elif c == "points_for":
                    parts.append(-p[i])
                elif c == "points_against":
                    parts.append(-a[i])
            parts.append(i)
            return tuple(parts)
        return key

    div_key = key_for(div_order)
    div_winners = [min(members_of[d], key=div_key) for d in division_ids if members_of[d]]
    dw_queue = sorted(div_winners, key=div_key)
    assigned: set[int] = set()
    seeds: list[int] = []
    for seed_n in range(1, playoff_team_count + 1):
        cfg = seed_configs.get(seed_n)
        while dw_queue and dw_queue[0] in assigned:
            dw_queue.pop(0)
        if cfg and cfg.division_priority and dw_queue:
            chosen = dw_queue.pop(0)
        else:
            pool = [i for i in range(n) if i not in assigned]
            if not pool:
                break
            order = [c for c in (cfg.tiebreak_order if cfg and cfg.tiebreak_order else div_order) if c != "head_to_head"] or div_order
            chosen = min(pool, key=key_for(order))
        seeds.append(chosen)
        assigned.add(chosen)
    return seeds, div_winners


def _b64(arr: np.ndarray) -> str:
    return base64.b64encode(np.ascontiguousarray(arr, dtype=np.uint8).tobytes()).decode("ascii")


def build_scenarios(
    teams: list[TeamState],
    remaining: list[RemainingMatchup],
    team_week_mean: dict[tuple[int, int], float],
    team_week_sd: dict[tuple[int, int], float],
    home_win_pcts: dict[tuple[int, int, int], float | None],
    *,
    playoff_team_count: int,
    bye_seeds: int,
    seed_configs: dict[int, SeedConfig],
    division_tiebreak_order: list[str],
    seed: int = 2026,
) -> dict | None:
    """The scenarios.json payload, or None when too many games remain (more than MAX_WEEKS weeks / MAX_GAMES games)
    or there is nothing left to play. home_win_pcts: {(week, home_id, away_id): P(home wins)}."""
    games = sorted(remaining, key=lambda m: (m.week, m.home_team_id, m.away_team_id))
    weeks = sorted({m.week for m in games})
    if not games or len(weeks) > MAX_WEEKS or len(games) > MAX_GAMES:
        return None

    team_ids = [t.team_id for t in teams]
    n = len(team_ids)
    idx = {tid: i for i, tid in enumerate(team_ids)}
    division_of = [t.division_id for t in teams]
    division_ids = sorted(set(division_of))
    members_of = {d: [i for i in range(n) if division_of[i] == d] for d in division_ids}
    div_order = [c for c in division_tiebreak_order if c != "head_to_head"] or ["wins", "points_for"]

    base_wins = np.array([t.wins + 0.5 * t.ties for t in teams], dtype=float)
    base_pf = np.array([t.points_for for t in teams], dtype=float)
    base_pa = np.array([t.points_against for t in teams], dtype=float)
    pf_mean, pf_var = base_pf.copy(), np.zeros(n)
    for m in games:
        for tid in (m.home_team_id, m.away_team_id):
            pf_mean[idx[tid]] += team_week_mean.get((tid, m.week), 0.0)
            pf_var[idx[tid]] += team_week_sd.get((tid, m.week), 0.0) ** 2
    pf_sd = np.sqrt(pf_var)
    z = np.random.default_rng(seed).standard_normal((PF_DRAWS, n))
    pf_draws = pf_mean + z * pf_sd  # (PF_DRAWS, n)
    pf_low, pf_high = pf_mean - _BOUND_SD * pf_sd, pf_mean + _BOUND_SD * pf_sd

    g_home = [idx[m.home_team_id] for m in games]
    g_away = [idx[m.away_team_id] for m in games]
    n_games = len(games)
    n_out = 1 << n_games

    def classify(seeds, div_winners):
        in_ = np.zeros(n, dtype=bool)
        bye = np.zeros(n, dtype=bool)
        div = np.zeros(n, dtype=bool)
        for s_, t in enumerate(seeds, start=1):
            in_[t] = True
            if s_ <= bye_seeds:
                bye[t] = True
        for t in div_winners:
            div[t] = True
        return in_, bye, div

    out_in = np.zeros((n_out, n), dtype=np.uint8)
    out_bye = np.zeros((n_out, n), dtype=np.uint8)
    out_div = np.zeros((n_out, n), dtype=np.uint8)

    for o in range(n_out):
        w = base_wins.copy()
        for g in range(n_games):
            if (o >> g) & 1:
                w[g_home[g]] += 1.0
            else:
                w[g_away[g]] += 1.0
        lo = np.zeros((3, n), dtype=bool)   # certain even if points go 5 SD against the team and 5 SD for the rest
        hi = np.zeros((3, n), dtype=bool)   # possible if points go 5 SD for the team and 5 SD against the rest
        for t in range(n):
            p = pf_high.copy()
            p[t] = pf_low[t]
            lo[:, t] = [x[t] for x in classify(*_seed_season(w, p, base_pa, division_ids, members_of, seed_configs, div_order, playoff_team_count))]
            p = pf_low.copy()
            p[t] = pf_high[t]
            hi[:, t] = [x[t] for x in classify(*_seed_season(w, p, base_pa, division_ids, members_of, seed_configs, div_order, playoff_team_count))]
        cert = np.where(lo, 100, np.where(hi, -1, 0)).astype(np.int16)  # -1 = depends on PF
        if (cert == -1).any():
            hits = np.zeros((3, n))
            for k in range(PF_DRAWS):
                in_, bye, div = classify(*_seed_season(w, pf_draws[k], base_pa, division_ids, members_of, seed_configs, div_order, playoff_team_count))
                hits[0] += in_
                hits[1] += bye
                hits[2] += div
            pct = np.clip(np.rint(100 * hits / PF_DRAWS), 1, 99).astype(np.int16)
            cert = np.where(cert == -1, pct, cert)
        out_in[o], out_bye[o], out_div[o] = cert[0], cert[1], cert[2]

    return {
        "weeks": weeks,
        "team_ids": team_ids,
        "games": [
            {"week": m.week, "home": m.home_team_id, "away": m.away_team_id, "p_home": home_win_pcts.get((m.week, m.home_team_id, m.away_team_id))}
            for m in games
        ],
        "n_outcomes": n_out,
        "playoff_team_count": playoff_team_count,
        "bye_seeds": bye_seeds,
        "pf_draws": PF_DRAWS,
        # Row o = one combination of results (bit g of o set = game g's home team won); column = team, in
        # team_ids order. Bytes 0-100: 100 certain, 0 impossible, else the chance it comes down in the team's favor on points for.
        "in": _b64(out_in),
        "bye": _b64(out_bye),
        "div": _b64(out_div),
    }
