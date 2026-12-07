"""engine/scenarios.py (exact end-of-season outcomes) and docs/js/scenarios.js on the same tiny league (JS part skipped without node)."""
import base64
import json
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

from engine.scenarios import build_scenarios
from engine.standings import RemainingMatchup, SeedConfig, TeamState

NODE = shutil.which("node")
JS = Path(__file__).resolve().parent.parent / "docs" / "js" / "scenarios.js"

# Two playoff spots, plain wins -> points for. Wins A=6 C=5 B=4 D=4; week 14: A v C, B v D.
A, B, C, D = 1, 2, 3, 4


def _payload(week_sd=1.0, d_pf=700.0):
    teams = [
        TeamState(A, 0, 6, 0, 0, 1000.0), TeamState(B, 0, 4, 0, 0, 700.0),
        TeamState(C, 1, 5, 0, 0, 900.0), TeamState(D, 1, 4, 0, 0, d_pf),
    ]
    remaining = [RemainingMatchup(14, A, C), RemainingMatchup(14, B, D)]
    mean = {(t, 14): 100.0 for t in (A, B, C, D)}
    sd = {(t, 14): week_sd for t in (A, B, C, D)}
    cfg = {n: SeedConfig(division_priority=False, tiebreak_order=["wins", "points_for"]) for n in (1, 2)}
    return build_scenarios(
        teams, remaining, mean, sd, {(14, A, C): 0.5, (14, B, D): 0.5},
        playoff_team_count=2, bye_seeds=1, seed_configs=cfg, division_tiebreak_order=["wins", "points_for"],
    )


def _table(payload, key):
    n = len(payload["team_ids"])
    return np.frombuffer(base64.b64decode(payload[key]), dtype=np.uint8).reshape(payload["n_outcomes"], n)


def test_exact_outcomes_clinch_and_elimination():
    p = _payload()
    assert p["n_outcomes"] == 4 and [g["week"] for g in p["games"]] == [14, 14]
    made = _table(p, "in")
    assert (made[:, 0] == 100).all()          # A: 6 wins already clear of everyone but C, tied at worst, ahead on points for
    assert (made[:, 1] == 0).all() and (made[:, 3] == 0).all()   # B and D top out at 5 wins and trail on points for / wins
    assert (made[:, 2] == 100).all()          # C always makes it: ahead of B and D on points for when tied


def test_points_for_dependent_spot_gets_a_probability():
    # C and D finish level on wins in one outcome with equal points for and a real spread -> a coin-flip, not 0/100
    p = _payload(week_sd=10.0, d_pf=900.0)
    made = _table(p, "in")
    mid = made[(made > 0) & (made < 100)]
    assert mid.size and mid.min() >= 1 and mid.max() <= 99


def test_none_when_too_many_weeks_or_nothing_left():
    teams = [TeamState(i, 0, 0, 0, 0, 0.0) for i in range(2)]
    cfg = {1: SeedConfig(division_priority=False, tiebreak_order=["wins"])}
    three_weeks = [RemainingMatchup(w, 0, 1) for w in (1, 2, 3)]
    assert build_scenarios(teams, three_weeks, {}, {}, {}, playoff_team_count=1, bye_seeds=0, seed_configs=cfg, division_tiebreak_order=["wins"]) is None
    assert build_scenarios(teams, [], {}, {}, {}, playoff_team_count=1, bye_seeds=0, seed_configs=cfg, division_tiebreak_order=["wins"]) is None


@pytest.mark.skipif(NODE is None, reason="node not on PATH")
def test_js_status_and_game_impact(tmp_path):
    (tmp_path / "package.json").write_text('{"type":"module"}')
    (tmp_path / "scenarios.js").write_text(
        JS.read_text(encoding="utf-8").replace('from "./state.js"', 'from "./state_stub.js"').replace('from "./colors.js"', 'from "./colors_stub.js"'))
    (tmp_path / "state_stub.js").write_text("export const fmt=(n,d)=>Number(n).toFixed(d), escapeHtml=(s)=>String(s), getYourTeam=()=>null;")
    (tmp_path / "colors_stub.js").write_text("export const teamLabel=(t)=>t.name;")
    (tmp_path / "raw.json").write_text(json.dumps(_payload(week_sd=10.0, d_pf=900.0)))
    (tmp_path / "run.mjs").write_text("""
import fs from "fs";
const m = await import("./scenarios.js");
const sc = m.decodeScenarios(JSON.parse(fs.readFileSync("raw.json")), []);
const status = Object.fromEntries([1,2,3,4].map((t) => [t, m.teamStatus(sc, t, 0.9).key]));
const impact = m.gameImpact(sc, 0);   // A v C
console.log(JSON.stringify({ status, branches: m.ownBranches(sc, 3).length, homeChips: impact.home.length }));
""")
    out = json.loads(subprocess.run([NODE, "run.mjs"], cwd=tmp_path, capture_output=True, text=True, check=True).stdout)
    assert out["status"]["1"] == "clinched"
    assert out["branches"] == 2
