# Fantasy points allowed by position

Which NFL defenses are the best and worst matchups for QB / RB / WR / TE / K / D/ST this season? This scores every player's real weekly stat line (and each team's D/ST line) from [nflverse](https://github.com/nflverse) and adds it up by the team they faced.

No accounts, logins, or API keys. One file, two small dependencies. There is also a ready-to-run Google Colab version (`fpa_by_position.ipynb`).

## Run it

You need [Python 3.10+](https://www.python.org/downloads/).

```
pip install nflreadpy polars plotly
python fpa_by_position.py
```

(`plotly` is only needed for the interactive views, `matplotlib` only for `--chart`.)

| Flag | What it does |
| --- | --- |
| `--ppr 0` / `0.5` / `1` | ESPN default template: standard, half PPR (default), or full PPR |
| `--league-id 123456` | Use **your** public ESPN league's exact scoring (offense, K, D/ST) |
| `--set PY=0.05 --set REC=1` | Override any scoring item (ESPN abbreviations, repeatable) |
| `--show-scoring` | Print the scoring in use and exit |
| `--partial-weeks` | Also include a week that is still in progress (default: only weeks where every game is final, so teams are compared over the same games) |
| `--season 2025` | Season to analyze (default: current/most recent) |
| `--positions QB,WR,ALL` | Only these positions (`QB,RB,WR,TE,K,DST,ALL`); `ALL` = total points allowed across QB+RB+WR+TE+K (D/ST excluded), shown as its own table after D/ST |
| `--last 4` | Also show each team's average over its last 4 games |
| `--chart DET:WR` | Weekly chart of points a defense *allowed* to a position vs. each opponent's usual output (needs `pip install matplotlib`) |
| `--chart-offense DET:WR` | Weekly chart of what a team's position group *scored* vs. what each opponent defense usually allows |
| `--playoff-weeks 15-17` | Your fantasy playoff weeks for the schedule tables (default: read from `--league-id`, else 15-17) |
| `--schedule-metric raw` | Schedule tables use raw FPA/G instead of the default +/- |
| `--out results` | Write `fpa_summary.csv` / `fpa_weekly.csv` (and the chart) to `./results` |
| `--my-players "Josh Allen; Saquon Barkley; Eagles D/ST"` | Your players (or `--players-file players.txt`, one per line): narrows the interactive views to the teams they face this week |
| `--league-id 123456 --roster-team 4` | Read your players from team 4 of a **public** ESPN league (`--roster-team 0` lists the team ids) |
| `--view offense` | Interactive views from the offense side (points your players' teams score) instead of the defense they face |
| `--focus SF,DET` | Add teams by hand to every position's views (read as defenses in the default view) |
| `--focus-defense PHI,DAL` / `--focus-offense SF,DET` | Name the extra teams as **defenses** (charted directly) or as **offenses** (teams your players are on: each becomes the defense it faces this week) |
| `--only-last-games 6` | The distribution chart and the compare table under it use only each team's last 6 **games** (not weeks, so a bye doesn't shorten anyone's window); default the whole season |
| `--zoom DET,SF:WR` | Add a zoomed-in chart with every opponent's logo |
| `--logos all` / `extremes` | Distribution chart: a logo on every game (default), or only on each team's best and worst game (more compact) |
| `--views-html views.html` | Write the interactive page (needs `pip install plotly`) |

**Finding your ESPN IDs:** open your league on fantasy.espn.com. The league ID is the number after `leagueId=` in the address (`.../football/league?leagueId=123456`). The team ID is the number after `teamId=` once you click your team (`.../football/team?leagueId=123456&teamId=4`); `--roster-team 0` lists every team with its number. The league has to be viewable to the public.

## Interactive views (new)

`--views-html` (and steps 5-8 of the Colab notebook) build a page from the same data:

- **Your players this week**: each player, who they play, and how soft that defense is at the position (average allowed, +/-, ranks).
- **Distribution chart**: one row per team; every game is the opponent's logo at the points scored (nearby scores stack, so busy rows are taller), with a box (middle half), median, mean and min-max. A small star marks each team's latest game; the **Last** and **Next** columns show the opponent in the starred game and this week's opponent. Hover for week, opponent and score. (`logo_dots=False` gives plain dots with logos only on the best and worst game.)
- **Compare table** (right under each distribution chart when you listed players or teams, like the site): the relevant teams side by side: this week's matchup (with your players in it), rank, average, median, last 3, high, low, what their opponents usually produce, +/-.
- **Zoom**: one panel per team (up to five) with the opponent's logo on every game, against what that opponent normally produces. A faded logo marks the upcoming opponent.
- With no players listed, the page shows every team.

Team logos load from ESPN's public image server when the page is opened, so the page needs an internet connection.

**Your players:** names don't have to be spelled exactly (it corrects small typos and tells you what it changed); a defense is written like `Eagles D/ST`. Reading a roster from ESPN only works for *public* leagues; nothing here ever asks for a login.

## Colab notebook

`fpa_by_position.ipynb` is generated from `fpa_by_position.py` by `python build_notebook.py`, so the two stay identical. Edit the wording or steps in `build_notebook.py`, then regenerate. The notebook is saved with no outputs and no personal settings; if you run it and your player list or league ID ends up in the saved copy, clear the outputs (Edit, Clear all outputs) and empty those cells before sharing it.

## Reading the output

```
=== WR: fantasy points allowed (sorted by season +/- Rk; 1 = best matchup) ===
Defense  G     FPA   FPA/G RawRk  OppAvg     +/- +/-Rk  |   L3/G  L3Opp  L3+/-  L3Rk
BUF      6   212.9   35.48     1   25.14   +10.3     1  |   38.87   24.32  +14.5     1
```

- **FPA / FPA/G**: total and per-game fantasy points that team allowed to the position (regular season only; bye weeks don't count). **Raw Rk** ranks teams by FPA/G alone (1 = most allowed), before adjusting for opponents.
- **Opp Avg**: what the average opponent that team faced scores at the position in its *other* games.
- **+/-**: points allowed minus Opp Avg, averaged: how much more (+) or less (-) the team gives up than those offenses normally score. `+3.2` = 3.2 more per game than expected. **+/-Rk** ranks it (1 = best matchup); the HTML report sorts by it by default.
- **L3 columns** (with `--last 3`): the same FPA/G, Opp Avg, +/- and rank for just each team's last 3 games, so you get one rank for the whole season and one for recent form.
- **D/ST** is rated from the other side: the team listed is the *offense*, and the number is how many D/ST points opposing defenses scored against it.
- **Chart**: the team's color = points the team allowed each week; gray dashed = the average that week's opponent scores at the position in its other games.

## Schedule strength

The HTML report (and `fpa_schedule.csv`) also includes schedule-strength tables: for each team's position group, the average +/- (or raw FPA/G) of the opponents on its schedule, with an **ALL** column (total points allowed across QB+RB+WR+TE+K), split into **already faced**, **rest of the regular fantasy season**, and the **fantasy playoffs**. Higher / rank 1 = softer schedule. For D/ST the row is the team's *defense*, facing offenses. Fantasy playoff weeks come from `--playoff-weeks`, else your `--league-id` settings, else weeks 15-17.

## Scoring

Priority: your `--set` overrides, then your `--league-id` (read live from ESPN; private leagues can't be read and the script never asks for login cookies), else ESPN's typical default template for `--ppr`: the most common value of each item across ~900 public ESPN leagues. Run `--show-scoring` to see every item and its ESPN abbreviation. nflverse has no data for a couple of rare items (2-point returns, 1-point safeties); those are skipped and listed.

## Notes

- Data refreshes as nflverse publishes it (usually within a day of each game); the first run downloads the season, later runs are cached.
- Team abbreviations are nflverse's (e.g. `LA` for the Rams).
- Stats are from [nflverse](https://github.com/nflverse); please credit them if you share results.
