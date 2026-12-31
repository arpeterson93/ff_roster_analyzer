#!/usr/bin/env python3
"""Regenerate fpa_by_position.ipynb from fpa_by_position.py, so the Colab notebook always embeds the current
code (cell "3. The code") and the two can't drift apart.

    python build_notebook.py

Edit the notebook's wording and steps here, not in the .ipynb. The notebook has no outputs and no personal
settings in it; it is safe to share as-is.
"""
from __future__ import annotations

import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE / "fpa_by_position.py"
OUT = HERE / "fpa_by_position.ipynb"


def embedded_code() -> str:
    """The script from its imports through the helper functions, without the command-line part."""
    text = SRC.read_text(encoding="utf-8")
    start = text.index("import io\n")
    end = text.index("\ndef main()")
    code = text[start:end].rstrip() + "\n"
    # a notebook never needs the repo-only pieces; the script is already standalone, so this is a plain slice.
    return code


def md(text: str) -> dict:
    return {"cell_type": "markdown", "metadata": {}, "source": text.strip("\n").splitlines(keepends=True)}


def code(text: str, form: bool = False) -> dict:
    meta = {"cellView": "form"} if form else {}
    return {"cell_type": "code", "metadata": meta, "execution_count": None, "outputs": [],
            "source": text.strip("\n").splitlines(keepends=True)}


TEAMS = ["ARI", "ATL", "BAL", "BUF", "CAR", "CHI", "CIN", "CLE", "DAL", "DEN", "DET", "GB", "HOU", "IND", "JAX", "KC", "LA", "LAC", "LV", "MIA",
         "MIN", "NE", "NO", "NYG", "NYJ", "PHI", "PIT", "SEA", "SF", "TB", "TEN", "WAS"]

CELLS = [
    md("""
# Fantasy points allowed by position

Which NFL defenses are the best and worst matchups for **QB / RB / WR / TE / K / D/ST**, and **ALL** positions combined (total points allowed to QB+RB+WR+TE+K)? This notebook scores every player's real weekly stat line (from [nflverse](https://github.com/nflverse)) and adds it up by the team they faced.

**How to use it:** first choose **File → Save a copy in Drive** so you have your own copy that you can edit (this shared one is view-only). Then set your options in step 2, then choose **Runtime → Run all**. The first run takes about a minute (it downloads the season). You can then re-run any later step as often as you like.

**New: narrow it to your own start/sit decisions.** Paste your players (or point it at a *public* ESPN league) in step 5 and every view below shrinks to the handful of defenses your players actually face this week, with interactive charts that show the opponent's logo on each game.

**Reading the tables:** *FPA/G* = fantasy points that team allows per game to the position (rank 1 = most allowed = best matchup for your player). *Opp Avg* is what the average opponent they faced scores at that position in its other games; *+/-* = FPA/G minus Opp Avg, so it corrects for who they played. The tables are sortable and color-coded: green = better matchup, red = tougher.
"""),
    md("## 1. Install"),
    code("#@title 1. Install\n!pip install -q nflreadpy polars plotly matplotlib", form=True),
    md("""
## 2. Settings

**Scoring** comes from one of two places:
- **ESPN default** (pick standard / half PPR / full PPR), or
- **Your own ESPN league**: set `SCORING_SOURCE` to `my ESPN league` and paste its numeric ID (the number in your league's URL). It must be a *public/viewable* league; private leagues can't be read without logging in, and this notebook never asks for your login.

Then use `SCORING_OVERRIDES` (next cell) to change anything.

**Where do I find my ESPN IDs?** Open your league on fantasy.espn.com and look at the address bar:
- **League ID**: `fantasy.espn.com/football/league?leagueId=`**`123456`** (the number after `leagueId=`).
- **Team ID** (your team's number): click your team, and the address reads `.../football/team?leagueId=123456&teamId=`**`4`**. Not sure? Leave it as 0 and run the cell: it lists every team in the league with its number.
- The league has to be **viewable to the public** (commissioner: League Settings). If ESPN says it's private, paste your players instead.
"""),
    code('''
#@title 2. Settings
SEASON = 2026 #@param {type:"integer"}
SCORING_SOURCE = "ESPN default - half PPR" #@param ["ESPN default - standard", "ESPN default - half PPR", "ESPN default - full PPR", "my ESPN league"]
LEAGUE_ID = 0 #@param {type:"integer"}  # the number after leagueId= in your ESPN league address
POSITIONS_TO_SHOW = "QB,RB,WR,TE,K,DST,ALL" #@param {type:"string"}
LAST_N_GAMES = 3 #@param {type:"integer"}
COMPLETED_WEEKS_ONLY = True #@param {type:"boolean"}
PLAYOFF_WEEKS = "15-17" #@param {type:"string"}
SCHEDULE_METRIC = "+/- vs expected" #@param ["+/- vs expected", "raw points allowed per game"]
''', form=True),
    md("""
### Scoring overrides (optional)
Edit this dictionary to change any scoring item. Keys are ESPN's abbreviations (step 4 prints every item in use so you can see the names). Examples:
`"PY": 0.05` (points per passing yard), `"PTD": 6` (passing TD), `"REC": 1` (per reception), `"FG50": 6` (50-59 yd field goal), `"SK": 2` (D/ST sack), `"PA0": 8` (shutout).
"""),
    code('''
SCORING_OVERRIDES = {
    # "PY": 0.05,
    # "PTD": 6,
    # "REC": 1,
}
'''),
    md("## 3. The code\n(You don't need to read or change this.)"),
    code("#@title 3. The code\n" + embedded_code(), form=True),
    md("## 4. Scoring in use and results"),
    code('''
#@title 4. Scoring in use and results
positions = [p.strip().upper() for p in POSITIONS_TO_SHOW.split(",") if p.strip()]
bad = [p for p in positions if p not in POSITIONS]
if bad:
    raise ValueError(f"Unsupported position(s): {bad}. Choose from {POSITIONS}")

if SCORING_SOURCE == "my ESPN league":
    if not LEAGUE_ID:
        raise ValueError("Set LEAGUE_ID to your ESPN league's number, or pick an ESPN default scoring source.")
    league_id, ppr = int(LEAGUE_ID), 0.5
else:
    league_id = None
    ppr = {"ESPN default - standard": 0.0, "ESPN default - half PPR": 0.5, "ESPN default - full PPR": 1.0}[SCORING_SOURCE]

items = resolve_scoring(ppr, league_id, SEASON, {k.upper(): float(v) for k, v in SCORING_OVERRIDES.items()})
print(f"Scoring: {SCORING_SOURCE}" + (f" (league {league_id})" if league_id else "") + (f" + overrides {SCORING_OVERRIDES}" if SCORING_OVERRIDES else ""))
print("\\n".join(describe_scoring(items)))

players, teams_df, sched = load_frames(SEASON, COMPLETED_WEEKS_ONLY)
last = LAST_N_GAMES if LAST_N_GAMES and LAST_N_GAMES > 0 else None
scored = drop_unscored_positions(items, POSITIONS)          # skips D/ST or K if your scoring has none
positions = [p for p in positions if p in scored]
points = collect_points(items, scored, players, teams_df, sched)   # all scored positions, so every later step can use any
if points.is_empty():
    raise SystemExit(f"No regular-season data for {SEASON} yet.")
weekly, summary = build_tables(points, last)
weeks = sorted(weekly["week"].unique().to_list())
print(f"\\n{SEASON} regular season, weeks {weeks[0]}-{weeks[-1]}.")
from IPython.display import HTML, display
display(HTML(html_report(summary, positions, last)))
''', form=True),
    md("""
## 5. Your players this week

Tell the notebook who is on your roster and it works out, for every player, **who they play next** and which teams are worth looking at. Everything after this step (compare table, distribution chart, zoomed charts) then shows only those teams.

Two ways to give it your players (or use both):
1. **Paste them** in the next cell, one per line. A defense is written like `Eagles D/ST`. Spelling doesn't have to be perfect; anything it can't read is listed for you.
2. **Read a public ESPN league**: set `ROSTER_SOURCE` below, plus the league ID and your team's number. Private leagues can't be read (the notebook never asks for a login), so paste your players instead.

**View**: *defense: points allowed* looks at the defense each of your players faces (the usual start/sit question). *offense: points scored* looks at your players' own teams instead.

### Only the last few games (`LAST_GAMES`)
Slide `LAST_GAMES` to look at just each team's **last N games** instead of the whole season (0 = the whole season). It counts **games, not weeks**, so a team coming off a bye still gets exactly N games, the same as everyone else. It applies to the **distribution chart and the compare table under it** in step 6 (the league average is rebuilt from those same games); everything else (the zoom, weekly grid and season summary) stays on the whole season. Careful with very small numbers: three or four games is a thin sample.

### Adding teams by hand (the two `EXTRA_` boxes)
You can add teams yourself, with or without any players listed. The charts always show **fantasy points allowed by the defense**; the two boxes are just two ways of naming the defenses you want to see:
- **`EXTRA_DEFENSES`**: type the **defenses** themselves. `PHI, DAL` charts the Eagles' and Cowboys' defenses.
- **`EXTRA_OFFENSES`**: type the **offenses** instead, meaning the NFL teams your players are on. `SF, DET` means "I have a 49er and a Lion; show me the defenses they play this week", and the notebook adds each team's opponent (for week 16 that was KC and NYG). Handy when you know your players but not who they face.

Use either box or both, and use the standard team abbreviations (`KC`, `LA` for the Rams, `SF`...). A short note under the cell lists who each offense turned into, or says the team is on a bye. (If you pick the *offense* view above, the boxes swap roles.)

**Where do I find my ESPN IDs?** Open your league on fantasy.espn.com and look at the address bar:
- **League ID**: `fantasy.espn.com/football/league?leagueId=`**`123456`** (the number after `leagueId=`).
- **Team ID** (your team's number): click your team, and the address reads `.../football/team?leagueId=123456&teamId=`**`4`**. Not sure? Leave it as 0 and run the cell: it lists every team in the league with its number.
- The league has to be **viewable to the public** (commissioner: League Settings). If ESPN says it's private, paste your players instead.
"""),
    code('''
MY_PLAYERS = """
# Josh Allen
# Saquon Barkley
# Ja'Marr Chase
# Eagles D/ST
"""
# Delete the leading "#" on the lines above and replace the names with your own.
# Leave everything empty to look at all 32 teams in the next steps.
'''),
    code('''
#@title 5. Your players this week
VIEW = "defense: points allowed" #@param ["defense: points allowed", "offense: points scored"]
ROSTER_SOURCE = "paste my players above" #@param ["paste my players above", "also read my public ESPN league"]
ROSTER_LEAGUE_ID = 0 #@param {type:"integer"}  # the number after leagueId= in your ESPN league address
ROSTER_TEAM_ID = 0 #@param {type:"integer"}  # the number after teamId= when you open your team; 0 = list the teams
LAST_GAMES = 0 #@param {type:"slider", min:0, max:17, step:1}  # 0 = the whole season; otherwise only each team's last N games (games, not weeks, so byes don't matter)
EXTRA_DEFENSES = "" #@param {type:"string"}  # defenses to chart, e.g. PHI, DAL
EXTRA_OFFENSES = "" #@param {type:"string"}  # offenses (your players' teams): adds the defense each faces this week, e.g. SF, DET

view = "offense" if VIEW.startswith("offense") else "defense"
names = parse_player_list("\\n".join(l for l in MY_PLAYERS.splitlines() if not l.strip().startswith("#")))
if ROSTER_SOURCE.startswith("also"):
    if not ROSTER_LEAGUE_ID:
        raise ValueError("Set ROSTER_LEAGUE_ID to the public league's number.")
    got, team_name = fetch_espn_roster(int(ROSTER_LEAGUE_ID), SEASON, int(ROSTER_TEAM_ID) or None)  # lists team ids if 0
    print(f"Read {len(got)} players from '{team_name}'.")
    names += got
mine, problems = match_players(names, SEASON) if names else ([], [])
for p in problems:
    print("  note:", p)
week = upcoming_week(sched)
if week is None:
    print("The regular season is over, so there is no upcoming week; views show the finished season.")
split = lambda txt: [t.strip().upper() for t in txt.split(",") if t.strip()]
mine_rows = my_matchups(mine, sched, week) if mine else []
sections = build_sections(mine, sched, week, view, split(EXTRA_DEFENSES), split(EXTRA_OFFENSES), positions)
for note in sections[0]["notes"]:
    print("  note:", note)
window = int(LAST_GAMES)
if window:
    print(f"The distribution chart and compare table (step 6) use only each team's last {window} games.")
if mine_rows:
    display(HTML(my_players_html(mine_rows, weekly, week)))
elif not any(sec["focus"] for sec in sections):
    print("No players or teams given: the next steps will show all teams.")
''', form=True),
    md("""
## 6. Distribution chart (interactive), with the numbers beneath
One row per team on a shared points axis: a dot per game, the box is the middle half of games, the thick tick the median, the diamond the mean, the thin line min to max, and the dotted line the league average. Every game is the **opposing team's logo**, placed at the points scored; logos with nearby scores stack above and below so none are hidden, so busy rows are taller. The small **star** marks each team's most recent game. On the right, **Last** is the opponent in the starred game and **Next** this week's opponent. Hover any logo for the week and score.

**Under each chart** (when you listed players or teams in step 5) is the compare table: this week's game for each team **with your players in it**, then rank, average, median, last-3 average, best and worst game, what those opponents usually produce (*Opp avg*), and *+/-*, which corrects for who they played. Green = softer matchup. It's skipped when the chart shows all 32 teams.

**How many logos?** Pick it with `LOGOS`: *every game* (the default, taller rows) or *best and worst game only* (the compact look: plain dots, with a logo only on each team's highest and lowest game).

Turn on `ALL_TEAMS` to chart all 32 teams instead of just your teams (it's a tall chart).
"""),
    code('''
#@title 6. Distribution chart and compare table
LOGOS = "every game" #@param ["every game", "best and worst game only"]
ALL_TEAMS = False #@param {type:"boolean"}
SHOW_TABLE = True #@param {type:"boolean"}
for sec in sections:
    mode, focus = sec["mode"], sec["focus"]
    wk = limit_weekly(weekly, window, mode)
    for pos in positions:
        tl = all_teams(wk, pos, mode) if (ALL_TEAMS or not focus) else focus.get(pos)
        if not tl:
            continue
        distribution_figure(wk, sched, pos, tl, mode, week, logo_dots=LOGOS.startswith("every"), window=window).show()
        if SHOW_TABLE and focus and not ALL_TEAMS:
            display(HTML(compare_table_html(wk, sched, pos, tl, mode, week, mine_rows or None, last or 3, window=window)))
''', form=True),
    md("""
## 7. Every week, team by team
The weekly grid: each team's points in every week of the season with the opponent's logo, shaded green (more points) to red (fewer). It shows the teams from step 5, or all 32 if you didn't list any.
"""),
    code('''
#@title 7. Weekly grid
SHOW_WEEKLY_GRID = True #@param {type:"boolean"}
if SHOW_WEEKLY_GRID:
    for sec in sections:
        for pos in positions:
            tl = sec["focus"].get(pos) if sec["focus"] else None
            if sec["focus"] and not tl:
                continue
            display(HTML(weekly_grid_html(weekly, pos, sec["mode"], tl)))
''', form=True),
    md("""
## 8. Zoom in on a few teams (interactive)
One panel per team with **every game's opponent logo** on the line. The line is what that team allowed (or scored) each week; the gray dashed line is what that opponent normally produces in its other games, so a logo above the dashed line means a better-than-usual day. The faded logo past the last game is the **upcoming opponent**, drawn at what it normally produces.

Type up to five teams (like `DET, SF`), or leave it blank to use the first teams from step 5 for the chosen position.
"""),
    code('''
#@title 8. Zoom in on a few teams
ZOOM_POSITION = "RB" #@param ["QB", "RB", "WR", "TE", "K", "DST", "ALL"]
ZOOM_TEAMS = "" #@param {type:"string"}
zmode = sections[0]["mode"]
zt = [t.strip().upper() for t in ZOOM_TEAMS.split(",") if t.strip()] or (sections[0]["focus"].get(ZOOM_POSITION) or [])[:5]
if not zt:
    print("Type some teams in ZOOM_TEAMS (for example DET, SF), or list players in step 5.")
else:
    zoom_figure(weekly, sched, ZOOM_POSITION, zt[:5], zmode, week).show()
''', form=True),
    md("""
## 9. Weekly chart (static)
Pick a team, a position and a view:

- **defense: points allowed**: points the team allowed each week (in the team's color) vs. the average its opponent scores at that position in its *other* games (gray, dashed). Above the dashed line = the defense gave up more than that opponent usually scores.
- **offense: points scored**: what the team's position group actually scored each week (in the team's color) vs. the average that week's opponent defense allows at the position in its *other* games (gray, dashed). Above the dashed line = the offense beat what that defense usually gives up.

For **D/ST**, the *defense* view takes an offense, and the *offense* view takes a defense.
"""),
    code(f'''
#@title 9. Weekly chart (static)
CHART_TEAM = "DET" #@param {TEAMS!r}
CHART_POSITION = "WR" #@param ["QB", "RB", "WR", "TE", "K", "DST", "ALL"]
CHART_VIEW = "defense: points allowed" #@param ["defense: points allowed", "offense: points scored"]
import matplotlib.pyplot as plt
_chart = plot_offense_position if CHART_VIEW.startswith("offense") else plot_team_position
_ = _chart(weekly, CHART_TEAM, CHART_POSITION, show=True)
''', form=True),
    md("""
## 10. Schedule strength
For each team's position group: how soft or tough the opponents are on its schedule, **already faced**, **the rest of the regular fantasy season**, and the **fantasy playoffs**. Higher / rank 1 = softer schedule. For **D/ST** the row is the team's *defense*, facing offenses.

Set `PLAYOFF_WEEKS` in step 2 (for example `15-17`). If you used `my ESPN league`, leave it blank and the weeks are read from your league's settings.
"""),
    code('''
#@title 10. Schedule strength
playoff_spec = PLAYOFF_WEEKS.strip() or None
reg_end, playoff_end = resolve_playoff_weeks(playoff_spec, league_id, SEASON)
sched_df = schedule_strength(summary, sched, reg_end, playoff_end)
metric = "diff" if SCHEDULE_METRIC.startswith("+/-") else "raw"
display(HTML(schedule_html(sched_df, metric, reg_end, playoff_end, positions)))
''', form=True),
    md("## 11. Download the data (optional)\nThree CSVs for Excel or Google Sheets: one row per team and position (the tables above), one row per game (including the opponent's average used by the charts), and the schedule-strength table."),
    code('''
#@title 11. Download the data (optional)
summary.sort(["position", "rank"]).write_csv("fpa_summary.csv")
weekly.write_csv("fpa_weekly.csv")
sched_df.sort(["period", "position", "rank_diff"]).write_csv("fpa_schedule.csv")
try:
    from google.colab import files
    files.download("fpa_summary.csv")
    files.download("fpa_weekly.csv")
    files.download("fpa_schedule.csv")
except ImportError:
    print("Wrote fpa_summary.csv, fpa_weekly.csv and fpa_schedule.csv")
''', form=True),
    md("Data: [nflverse](https://github.com/nflverse). ESPN-default scoring is the most common setting across ~900 public ESPN leagues; nflverse has no data for a few rare items (2-point returns, 1-point safeties), which are skipped and listed in step 4. Team logos are loaded from ESPN's public image server and belong to their teams."),
]


def main() -> None:
    nb = {
        "cells": CELLS,
        "metadata": {"colab": {"name": "fpa_by_position.ipynb", "provenance": []},
                     "kernelspec": {"name": "python3", "display_name": "Python 3"}, "language_info": {"name": "python"}},
        "nbformat": 4,
        "nbformat_minor": 5,
    }
    for i, c in enumerate(nb["cells"]):
        c["id"] = f"cell{i:02d}"
    OUT.write_text(json.dumps(nb, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Wrote {OUT} ({len(CELLS)} cells)")


if __name__ == "__main__":
    main()
