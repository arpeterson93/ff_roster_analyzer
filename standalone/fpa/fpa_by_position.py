#!/usr/bin/env python3
"""Fantasy points allowed by position - which NFL defenses are the best and
worst matchups for QB / RB / WR / TE / K / D/ST, from real nflverse stats.

    pip install nflreadpy polars
    python fpa_by_position.py                         # current season, ESPN default half PPR
    python fpa_by_position.py --ppr 0                 # standard scoring
    python fpa_by_position.py --league-id 123456      # YOUR ESPN league's exact scoring (public leagues)
    python fpa_by_position.py --set PY=0.05 --set REC=1   # override any scoring item
    python fpa_by_position.py --chart DET:WR          # weekly chart: points a defense ALLOWED to a position
    python fpa_by_position.py --chart-offense DET:WR  # weekly chart: points the position group SCORED vs. what each opponent allows
    python fpa_by_position.py --last 4 --out results  # last-4 average, plus CSVs in ./results
    python fpa_by_position.py --html report.html      # also builds the schedule-strength tables
    python fpa_by_position.py --html r.html --playoff-weeks 15-17   # your fantasy playoff weeks
    python fpa_by_position.py --my-players "Josh Allen; Eagles D/ST" --views-html views.html   # interactive page for YOUR start/sit
    python fpa_by_position.py --views-html views.html --zoom DET,SF:WR   # zoomed chart, logo on every game (needs plotly)

No accounts, logins or API keys. Data: nflverse (https://github.com/nflverse),
downloaded automatically on first run and cached by nflreadpy.

How the numbers work
- Only weeks where every NFL game is final are used (--partial-weeks to include a week in
  progress), so every team is compared over the same games.
- Every player's weekly line (and each team's D/ST line) is scored with the
  rules in effect, then summed per (team being rated, week, position): "points
  that team allowed to that position that week". Regular season only.
  For D/ST the team being rated is the OFFENSE: how many D/ST points the
  defenses facing it have scored against it.
- FPA/G is the plain average per game played (bye weeks don't count).
- "Opp Avg" is what the average opponent faced scores at that position in its
  OTHER games (the week it played this team is excluded, so a team never
  grades itself). "+/-" corrects for who was faced, in plain points: points
  allowed minus Opp Avg, averaged (+3.2 = gives up 3.2 more per game than
  those offenses normally score). "+/- Rk" ranks it; 1 = the best matchup.
- Schedule strength (in the HTML report and fpa_schedule.csv): for each team and
  position group, the average "+/-" (or raw FPA/G) of the opponents on its
  schedule - already faced, rest of the regular fantasy season, and the fantasy
  playoffs. For D/ST the row is the team's DEFENSE, facing offenses. Higher =
  softer schedule. Fantasy playoff weeks come from --playoff-weeks, else your
  --league-id's settings, else weeks 15-17.
- Scoring comes from, in priority order: your --set overrides, your ESPN
  league (--league-id), else ESPN's typical default template for the chosen
  --ppr (the most common settings across ~900 public ESPN leagues).
"""
from __future__ import annotations

import argparse
import io
import json
import re
import statistics
import sys
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path

import nflreadpy as nfl
import polars as pl

OFFENSE_POSITIONS = ["QB", "RB", "WR", "TE", "K"]
# "ALL" is not a real position: it is the TOTAL fantasy points a team allows across
# QB + RB + WR + TE + K (D/ST is excluded - it is rated from the other side).
POSITIONS = OFFENSE_POSITIONS + ["DST", "ALL"]

# Where to find the numbers ESPN asks for (shown in error messages; the notebook repeats it next to the inputs).
ESPN_ID_HELP = ("Your league ID is in the address bar when you open your league on fantasy.espn.com: "
                "...football/league?leagueId=123456 (the number after leagueId=). Your team ID is in the address when you click "
                "your team: ...football/team?leagueId=123456&teamId=4 (the number after teamId=). The league must be viewable to the "
                "public (commissioner: League Settings, 'viewable to public').")

# ESPN statId -> (abbr, label); adapted from the espn_api package's table.
ESPN_STAT_MAP = {
    0: ('PA', 'Each Pass Attempted'),
    1: ('PC', 'Each Pass Completed'),
    2: ('INC', 'Each Incomplete Pass'),
    3: ('PY', 'Passing Yards'),
    4: ('PTD', 'TD Pass'),
    5: ('PY5', 'Every 5 passing yards'),
    6: ('PY10', 'Every 10 passing yards'),
    7: ('PY20', 'Every 20 passing yards'),
    8: ('PY25', 'Every 25 passing yards'),
    9: ('PY50', 'Every 50 passing yards'),
    10: ('PY100', 'Every 100 passing yards'),
    11: ('PC5', 'Every 5 pass completions'),
    12: ('PC10', 'Every 10 pass completions'),
    13: ('IP5', 'Every 5 pass incompletions'),
    14: ('IP10', 'Every 10 pass incompletions'),
    15: ('PTD40', '40+ yard TD pass bonus'),
    16: ('PTD50', '50+ yard TD pass bonus'),
    17: ('P300', '300-399 yard passing game'),
    18: ('P400', '400+ yard passing game'),
    19: ('2PC', '2pt Passing Conversion'),
    20: ('INTT', 'Interceptions Thrown'),
    21: ('CPCT', 'Passing Completion Pct'),
    22: ('PYPG', 'Passing Yards Per Game'),
    23: ('RA', 'Rushing Attempts'),
    24: ('RY', 'Rushing Yards'),
    25: ('RTD', 'TD Rush'),
    26: ('2PR', '2pt Rushing Conversion'),
    27: ('RY5', 'Every 5 rushing yards'),
    28: ('RY10', 'Every 10 rushing yards'),
    29: ('RY20', 'Every 20 rushing yards'),
    30: ('RY25', 'Every 25 rushing yards'),
    31: ('RY50', 'Every 50 rushing yards'),
    32: ('R100', 'Every 100 rushing yards'),
    33: ('RA5', 'Every 5 rush attempts'),
    34: ('RA10', 'Every 10 rush attempts'),
    35: ('RTD40', '40+ yard TD rush bonus'),
    36: ('RTD50', '50+ yard TD rush bonus'),
    37: ('RY100', '100-199 yard rushing game'),
    38: ('RY200', '200+ yard rushing game'),
    39: ('RYPA', 'Rushing Yards Per Attempt'),
    40: ('RYPG', 'Rushing Yards Per Game'),
    41: ('RECS', 'Receptions'),
    42: ('REY', 'Receiving Yards'),
    43: ('RETD', 'TD Reception'),
    44: ('2PRE', '2pt Receiving Conversion'),
    45: ('RETD40', '40+ yard TD rec bonus'),
    46: ('RETD50', '50+ yard TD rec bonus'),
    47: ('REY5', 'Every 5 receiving yards'),
    48: ('REY10', 'Every 10 receiving yards'),
    49: ('REY20', 'Every 20 receiving yards'),
    50: ('REY25', 'Every 25 receiving yards'),
    51: ('REY50', 'Every 50 receiving yards'),
    52: ('RE100', 'Every 100 receiving yards'),
    53: ('REC', 'Each reception'),
    54: ('REC5', 'Every 5 receptions'),
    55: ('REC10', 'Every 10 receptions'),
    56: ('REY100', '100-199 yard receiving game'),
    57: ('REY200', '200+ yard receiving game'),
    58: ('RET', 'Receiving Target'),
    59: ('YAC', 'Receiving Yards After Catch'),
    60: ('YPC', 'Receiving Yards Per Catch'),
    61: ('REYPG', 'Receiving Yards Per Game'),
    62: ('PTL', 'Total 2pt Conversions'),
    63: ('FTD', 'Fumble Recovered for TD'),
    64: ('SKD', 'Sacked'),
    65: ('PFUM', 'Passing Fumbles'),
    66: ('RFUM', 'Rushing Fumbles'),
    67: ('REFUM', 'Receiving Fumbles'),
    68: ('FUM', 'Total Fumbles'),
    69: ('PFUML', 'Passing Fumbles Lost'),
    70: ('RFUML', 'Rushing Fumbles Lost'),
    71: ('REFUML', 'Receiving Fumbles Lost'),
    72: ('FUML', 'Total Fumbles Lost'),
    73: ('TT', 'Total Turnovers'),
    74: ('FG50P', 'FG Made (50+ yards)'),
    75: ('FGA50P', 'FG Attempted (50+ yards)'),
    76: ('FGM50P', 'FG Missed (50+ yards)'),
    77: ('FG40', 'FG Made (40-49 yards)'),
    78: ('FGA40', 'FG Attempted (40-49 yards)'),
    79: ('FGM40', 'FG Missed (40-49 yards)'),
    80: ('FG0', 'FG Made (0-39 yards)'),
    81: ('FGA0', 'FG Attempted (0-39 yards)'),
    82: ('FGM0', 'FG Missed (0-39 yards)'),
    83: ('FG', 'Total FG Made'),
    84: ('FGA', 'Total FG Attempted'),
    85: ('FGM', 'Total FG Missed'),
    86: ('PAT', 'Each PAT Made'),
    87: ('PATA', 'Each PAT Attempted'),
    88: ('PATM', 'Each PAT Missed'),
    89: ('PA0', '0 points allowed'),
    90: ('PA1', '1-6 points allowed'),
    91: ('PA7', '7-13 points allowed'),
    92: ('PA14', '14-17 points allowed'),
    93: ('BLKKRTD', 'Blocked Punt or FG return for TD'),
    94: ('DEFRETTD', 'Fumble or INT Return for TD'),
    95: ('INT', 'Each Interception'),
    96: ('FR', 'Each Fumble Recovered'),
    97: ('BLKK', 'Blocked Punt, PAT or FG'),
    98: ('SF', 'Each Safety'),
    99: ('SK', 'Each Sack'),
    100: ('HALFSK', '1/2 Sack'),
    101: ('KRTD', 'Kickoff Return TD'),
    102: ('PRTD', 'Punt Return TD'),
    103: ('INTTD', 'Interception Return TD'),
    104: ('FRTD', 'Fumble Return TD'),
    105: ('TRTD', 'Total Return TD'),
    106: ('FF', 'Each Fumble Forced'),
    107: ('TKA', 'Assisted Tackles'),
    108: ('TKS', 'Solo Tackles'),
    109: ('TK', 'Total Tackles'),
    110: ('TK3', 'Every 3 Total Tackles'),
    111: ('TK5', 'Every 5 Total Tackles'),
    112: ('STF', 'Stuffs'),
    113: ('PD', 'Passes Defensed'),
    114: ('KR', 'Kickoff Return Yards'),
    115: ('PR', 'Punt Return Yards'),
    116: ('KR10', 'Every 10 kickoff return yards'),
    117: ('KR25', 'Every 25 kickoff return yards'),
    118: ('PR10', 'Every 10 punt return yards'),
    119: ('PR25', 'Every 25 punt return yards'),
    120: ('PTSA', 'Points Allowed'),
    121: ('PA18', '18-21 points allowed'),
    122: ('PA22', '22-27 points allowed'),
    123: ('PA28', '28-34 points allowed'),
    124: ('PA35', '35-45 points allowed'),
    125: ('PA46', '46+ points allowed'),
    126: ('PAPG', 'Points Allowed Per Game'),
    127: ('YA', 'Yards Allowed'),
    128: ('YA100', 'Less than 100 total yards allowed'),
    129: ('YA199', '100-199 total yards allowed'),
    130: ('YA299', '200-299 total yards allowed'),
    131: ('YA349', '300-349 total yards allowed'),
    132: ('YA399', '350-399 total yards allowed'),
    133: ('YA449', '400-449 total yards allowed'),
    134: ('YA499', '450-499 total yards allowed'),
    135: ('YA549', '500-549 total yards allowed'),
    136: ('YA550', '550+ total yards allowed'),
    137: ('YAPG', 'Yards Allowed Per Game'),
    138: ('PT', 'Net Punts'),
    139: ('PTY', 'Punt Yards'),
    140: ('PT10', 'Punts Inside the 10'),
    141: ('PT20', 'Punts Inside the 20'),
    142: ('PTB', 'Blocked Punts'),
    143: ('PTR', 'Punts Returned'),
    144: ('PTRY', 'Punt Return Yards'),
    145: ('PTTB', 'Touchbacks'),
    146: ('PTFC', 'Fair Catches'),
    147: ('PTAVG', 'Punt Average'),
    148: ('PTA44', 'Punt Average 44.0+'),
    149: ('PTA42', 'Punt Average 42.0-43.9'),
    150: ('PTA40', 'Punt Average 40.0-41.9'),
    151: ('PTA38', 'Punt Average 38.0-39.9'),
    152: ('PTA36', 'Punt Average 36.0-37.9'),
    153: ('PTA34', 'Punt Average 34.0-35.9'),
    154: ('PTA33', 'Punt Average 33.9 or less'),
    155: ('TW', 'Team Win'),
    156: ('TL', 'Team Loss'),
    157: ('TIE', 'Team Tie'),
    158: ('PTS', 'Points Scored'),
    159: ('PPG', 'Points Scored Per Game'),
    160: ('MGN', 'Margin of Victory'),
    161: ('WM25', '25+ point Win Margin'),
    162: ('WM20', '20-24 point Win Margin'),
    163: ('WM15', '15-19 point Win Margin'),
    164: ('WM10', '10-14 point Win Margin'),
    165: ('WM5', '5-9 point Win Margin'),
    166: ('WM1', '1-4 point Win Margin'),
    167: ('LM1', '1-4 point Loss Margin'),
    168: ('LM5', '5-9 point Loss Margin'),
    169: ('LM10', '10-14 point Loss Margin'),
    170: ('LM15', '15-19 point Loss Margin'),
    171: ('LM20', '20-24 point Loss Margin'),
    172: ('LM25', '25+ point Loss Margin'),
    173: ('MGNPG', 'Margin of Victory Per Game'),
    174: ('WINPCT', 'Winning Pct'),
    175: ('PTD0', '0-9 yd TD pass bonus'),
    176: ('PTD10', '10-19 yd TD pass bonus'),
    177: ('PTD20', '20-29 yd TD pass bonus'),
    178: ('PTD30', '30-39 yd TD pass bonus'),
    179: ('RTD0', '0-9 yd TD rush bonus'),
    180: ('RTD10', '10-19 yd TD rush bonus'),
    181: ('RTD20', '20-29 yd TD rush bonus'),
    182: ('RTD30', '30-39 yd TD rush bonus'),
    183: ('RETD0', '0-9 yd TD rec bonus'),
    184: ('RETD10', '10-19 yd TD rec bonus'),
    185: ('RETD20', '20-29 yd TD rec bonus'),
    186: ('RETD30', '30-39 yd TD rec bonus'),
    187: ('DPTSA', 'D/ST Points Allowed'),
    188: ('DPA0', 'D/ST 0 points allowed'),
    189: ('DPA1', 'D/ST 1-6 points allowed'),
    190: ('DPA7', 'D/ST 7-13 points allowed'),
    191: ('DPA14', 'D/ST 14-17 points allowed'),
    192: ('DPA18', 'D/ST 18-21 points allowed'),
    193: ('DPA22', 'D/ST 22-27 points allowed'),
    194: ('DPA28', 'D/ST 28-34 points allowed'),
    195: ('DPA35', 'D/ST 35-45 points allowed'),
    196: ('DPA46', 'D/ST 46+ points allowed'),
    197: ('DPAPG', 'D/ST Points Allowed Per Game'),
    198: ('FG50', 'FG Made (50-59 yards)'),
    199: ('FGA50', 'FG Attempted (50-59 yards)'),
    200: ('FGM50', 'FG Missed (50-59 yards)'),
    201: ('FG60', 'FG Made (60+ yards)'),
    202: ('FGA60', 'FG Attempted (60+ yards)'),
    203: ('FGM60', 'FG Missed (60+ yards)'),
    204: ('O2PRET', 'Offensive 2pt Return'),
    205: ('D2PRET', 'Defensive 2pt Return'),
    206: ('2PRET', '2pt Return'),
    207: ('O1PSF', 'Offensive 1pt Safety'),
    208: ('D1PSF', 'Defensive 1pt Safety'),
    209: ('1PSF', '1pt Safety'),
    210: ('GP', 'Games Played'),
    211: ('PFD', 'Passing First Down'),
    212: ('RFD', 'Rushing First Down'),
    213: ('REFD', 'Receiving First Down'),
    214: ('FGY', 'FG Made Yards'),
    215: ('FGMY', 'FG Missed Yards'),
    216: ('FGAY', 'FG Attempt Yards'),
    217: ('FGY5', 'Every 5 FG Made yards'),
    218: ('FGY10', 'Every 10 FG Made yards'),
    219: ('FGY20', 'Every 20 FG Made yards'),
    220: ('FGY25', 'Every 25 FG Made yards'),
    221: ('FGY50', 'Every 50 FG Made yards'),
    222: ('FGY100', 'Every 100 FG Made yards'),
    223: ('FGMY5', 'Every 5 FG Missed yards'),
    224: ('FGMY10', 'Every 10 FG Missed yards'),
    225: ('FGMY20', 'Every 20 FG Missed yards'),
    226: ('FGMY25', 'Every 25 FG Missed yards'),
    227: ('FGMY50', 'Every 50 FG Missed yards'),
    228: ('FGMY100', 'Every 100 FG Missed yards'),
    229: ('FGAY5', 'Every 5 FG Attempt yards'),
    230: ('FGAY10', 'Every 10 FG Attempt yards'),
    231: ('FGAY20', 'Every 20 FG Attempt yards'),
    232: ('FGAY25', 'Every 25 FG Attempt yards'),
    233: ('FGAY50', 'Every 50 FG Attempt yards'),
    234: ('FGAY100', 'Every 100 FG Attempt yards'),
}

# ---------------------------------------------------------------------------
# Stat -> nflverse column expressions. Player expressions read one nflverse weekly player row;
# D/ST expressions read a context with that defense's team_stats row plus
# the points / yards it allowed in the game.
# ---------------------------------------------------------------------------
def _get(row: dict, col: str) -> float:
    return row.get(col) or 0.0

PLAYER_STAT_EXPR: dict[str, callable] = {
    "PA": lambda r: _get(r, "attempts"),
    "PC": lambda r: _get(r, "completions"),
    "INC": lambda r: _get(r, "attempts") - _get(r, "completions"),
    "PY": lambda r: _get(r, "passing_yards"),
    "PTD": lambda r: _get(r, "passing_tds"),
    "2PC": lambda r: _get(r, "passing_2pt_conversions"),
    "INTT": lambda r: _get(r, "passing_interceptions"),
    "RA": lambda r: _get(r, "carries"),
    "RY": lambda r: _get(r, "rushing_yards"),
    "RTD": lambda r: _get(r, "rushing_tds"),
    "2PR": lambda r: _get(r, "rushing_2pt_conversions"),
    "RECS": lambda r: _get(r, "receptions"),
    "REC": lambda r: _get(r, "receptions"),
    "REY": lambda r: _get(r, "receiving_yards"),
    "RETD": lambda r: _get(r, "receiving_tds"),
    "2PRE": lambda r: _get(r, "receiving_2pt_conversions"),
    "FTD": lambda r: _get(r, "fumble_recovery_tds"),
    "PFUM": lambda r: _get(r, "sack_fumbles"),
    "RFUM": lambda r: _get(r, "rushing_fumbles"),
    "REFUM": lambda r: _get(r, "receiving_fumbles"),
    "FUM": lambda r: _get(r, "fumbles_total"),
    "PFUML": lambda r: _get(r, "sack_fumbles_lost"),
    "RFUML": lambda r: _get(r, "rushing_fumbles_lost"),
    "REFUML": lambda r: _get(r, "receiving_fumbles_lost"),
    "FUML": lambda r: _get(r, "fumbles_lost_total"),
    "TT": lambda r: _get(r, "passing_interceptions") + _get(r, "fumbles_lost_total"),
    "KRTD": lambda r: _get(r, "special_teams_tds"),
    "PRTD": lambda r: _get(r, "special_teams_tds"),
    "PAT": lambda r: _get(r, "pat_made"),
    "PATA": lambda r: _get(r, "pat_att"),
    "PATM": lambda r: _get(r, "pat_missed"),
    "FG": lambda r: _get(r, "fg_made"),
    "FGA": lambda r: _get(r, "fg_att"),
    "FGM": lambda r: _get(r, "fg_missed"),
    "FG0": lambda r: _get(r, "fg_made_0_19") + _get(r, "fg_made_20_29") + _get(r, "fg_made_30_39"),
    "FGM0": lambda r: _get(r, "fg_missed_0_19") + _get(r, "fg_missed_20_29") + _get(r, "fg_missed_30_39"),
    "FG40": lambda r: _get(r, "fg_made_40_49"),
    "FGM40": lambda r: _get(r, "fg_missed_40_49"),
    "FG50": lambda r: _get(r, "fg_made_50_59"),
    "FGM50": lambda r: _get(r, "fg_missed_50_59"),
    "FG60": lambda r: _get(r, "fg_made_60_"),
    "FGM60": lambda r: _get(r, "fg_missed_60_"),
    "FG50P": lambda r: _get(r, "fg_made_50_59") + _get(r, "fg_made_60_"),
    "FGM50P": lambda r: _get(r, "fg_missed_50_59") + _get(r, "fg_missed_60_"),
    "PY5": lambda r: _get(r, "passing_yards") // 5,
    "PY10": lambda r: _get(r, "passing_yards") // 10,
    "PY20": lambda r: _get(r, "passing_yards") // 20,
    "PY25": lambda r: _get(r, "passing_yards") // 25,
    "PY50": lambda r: _get(r, "passing_yards") // 50,
    "PY100": lambda r: _get(r, "passing_yards") // 100,
    "RY5": lambda r: _get(r, "rushing_yards") // 5,
    "RY10": lambda r: _get(r, "rushing_yards") // 10,
    "RY20": lambda r: _get(r, "rushing_yards") // 20,
    "RY25": lambda r: _get(r, "rushing_yards") // 25,
    "RY50": lambda r: _get(r, "rushing_yards") // 50,
    "R100": lambda r: _get(r, "rushing_yards") // 100,  # ESPN's own abbr for "every 100 rushing yards" - not RY100
    "REY5": lambda r: _get(r, "receiving_yards") // 5,
    "REY10": lambda r: _get(r, "receiving_yards") // 10,
    "REY20": lambda r: _get(r, "receiving_yards") // 20,
    "REY25": lambda r: _get(r, "receiving_yards") // 25,
    "REY50": lambda r: _get(r, "receiving_yards") // 50,
    "RE100": lambda r: _get(r, "receiving_yards") // 100,  # ESPN's own abbr for "every 100 receiving yards" - not REY100
    "REC5": lambda r: _get(r, "receptions") // 5,
    "REC10": lambda r: _get(r, "receptions") // 10,
    "IP10": lambda r: (_get(r, "attempts") - _get(r, "completions")) // 10,
    "PC10": lambda r: _get(r, "completions") // 10,
    "RA5": lambda r: _get(r, "carries") // 5,
    "RA10": lambda r: _get(r, "carries") // 10,
    "KR": lambda r: _get(r, "kickoff_return_yards"),
    "KR10": lambda r: _get(r, "kickoff_return_yards") // 10,
    "KR25": lambda r: _get(r, "kickoff_return_yards") // 25,
    "PR": lambda r: _get(r, "punt_return_yards"),
    "PR10": lambda r: _get(r, "punt_return_yards") // 10,
    "PR25": lambda r: _get(r, "punt_return_yards") // 25,
    "FGA50": lambda r: _get(r, "fg_made_50_59") + _get(r, "fg_missed_50_59"),
    "FGA60": lambda r: _get(r, "fg_made_60_") + _get(r, "fg_missed_60_"),
    "P300": lambda r: 1.0 if 300 <= _get(r, "passing_yards") < 400 else 0.0,
    "P400": lambda r: 1.0 if _get(r, "passing_yards") >= 400 else 0.0,
    "RY100": lambda r: 1.0 if 100 <= _get(r, "rushing_yards") < 200 else 0.0,
    "RY200": lambda r: 1.0 if _get(r, "rushing_yards") >= 200 else 0.0,
    "REY100": lambda r: 1.0 if 100 <= _get(r, "receiving_yards") < 200 else 0.0,
    "REY200": lambda r: 1.0 if _get(r, "receiving_yards") >= 200 else 0.0,
    "SKD": lambda r: _get(r, "sacks_suffered"),  # QB being sacked, not a defender's sack (that's "SK" in DST_STAT_EXPR)
    "RET": lambda r: _get(r, "targets"),
    "RFD": lambda r: _get(r, "rushing_first_downs"),
    "REFD": lambda r: _get(r, "receiving_first_downs"),
    "FGY": lambda r: (
        _get(r, "fg_made_0_19") * 18 + _get(r, "fg_made_20_29") * 25 + _get(r, "fg_made_30_39") * 35
        + _get(r, "fg_made_40_49") * 45 + _get(r, "fg_made_50_59") * 55 + _get(r, "fg_made_60_") * 62
    ),
}

_RETURN_TD_ABBRS = {"KRTD", "PRTD"}

_PA_BRACKETS = [
    (0, 0, "PA0"), (1, 6, "PA1"), (7, 13, "PA7"), (14, 17, "PA14"),
    (18, 21, "PA18"), (22, 27, "PA22"), (28, 34, "PA28"), (35, 45, "PA35"),
    (46, None, "PA46"),
]
_YA_BRACKETS = [
    (0, 99, "YA100"), (100, 199, "YA199"), (200, 299, "YA299"), (300, 349, "YA349"),
    (350, 399, "YA399"), (400, 449, "YA449"), (450, 499, "YA499"), (500, 549, "YA549"),
    (550, None, "YA550"),
]

def _in_bracket(value: float, low: int, high: int | None) -> bool:
    return value >= low and (high is None or value <= high)

def _pa_bracket_expr(abbr: str):
    label = abbr[1:] if abbr.startswith("D") and abbr != "DPTSA" else abbr  # DPA7 -> PA7 boundaries
    bounds = next((b for b in _PA_BRACKETS if b[2] == label), None)
    if bounds is None:
        raise KeyError(abbr)
    low, high, _ = bounds
    return lambda ctx: 1.0 if _in_bracket(ctx["points_allowed"], low, high) else 0.0

def _ya_bracket_expr(abbr: str):
    bounds = next((b for b in _YA_BRACKETS if b[2] == abbr), None)
    if bounds is None:
        raise KeyError(abbr)
    low, high, _ = bounds
    return lambda ctx: 1.0 if _in_bracket(ctx["yards_allowed"], low, high) else 0.0

DST_STAT_EXPR: dict[str, callable] = {
    "SK": lambda ctx: _get(ctx["team_row"], "def_sacks"),
    "HALFSK": lambda ctx: _get(ctx["team_row"], "def_sacks"),
    "INT": lambda ctx: _get(ctx["team_row"], "def_interceptions"),
    "FR": lambda ctx: _get(ctx["team_row"], "fumble_recovery_opp"),
    "FF": lambda ctx: _get(ctx["team_row"], "def_fumbles_forced"),
    "SF": lambda ctx: _get(ctx["team_row"], "def_safeties"),
    "BLKK": lambda ctx: (
        _get(ctx["team_row"], "def_punt_blocks")
        + _get(ctx["team_row"], "def_pat_blocks")
        + _get(ctx["team_row"], "def_fg_blocks")
    ),
    "DEFRETTD": lambda ctx: _get(ctx["team_row"], "def_tds"),
    "INTTD": lambda ctx: _get(ctx["team_row"], "def_tds"),
    "BLKKRTD": lambda ctx: _get(ctx["team_row"], "def_tds"),
    "FRTD": lambda ctx: _get(ctx["team_row"], "fumble_recovery_tds"),
    "TRTD": lambda ctx: _get(ctx["team_row"], "special_teams_tds"),
    "2PRET": lambda ctx: 0.0,
    "1PSF": lambda ctx: 0.0,
    "PTSA": lambda ctx: ctx["points_allowed"],
    "DPTSA": lambda ctx: ctx["points_allowed"],
    "YA": lambda ctx: ctx["yards_allowed"],
}

_ALWAYS_ZERO_DST_ABBRS = {"2PRET", "1PSF"}
for _abbr in [b[2] for b in _PA_BRACKETS]:
    DST_STAT_EXPR[_abbr] = _pa_bracket_expr(_abbr)
    DST_STAT_EXPR[f"D{_abbr}"] = _pa_bracket_expr(f"D{_abbr}")
for _abbr in [b[2] for b in _YA_BRACKETS]:
    DST_STAT_EXPR[_abbr] = _ya_bracket_expr(_abbr)

_DEF_TD_ABBRS = {"DEFRETTD", "INTTD", "BLKKRTD"}  # all read nflverse's single def_tds column

# Items nflverse has no data for: scored as 0 and flagged to the user.
UNSUPPORTED_ALWAYS_ZERO = {"2PRET", "1PSF"}


class ScoringRules:
    """Active scoring items for one domain (players, or D/ST)."""

    def __init__(self, items: list[dict], is_dst: bool = False):
        self.is_dst = is_dst
        table = DST_STAT_EXPR if is_dst else PLAYER_STAT_EXPR
        key = "dst_points" if is_dst else "points"
        keep = [{"abbr": i["abbr"], "points": i.get(key, i["points"])} for i in items if i["abbr"] in table]
        keep = [i for i in keep if i["points"]]
        if not is_dst:
            # nflverse has one combined return-TD column, so a league scoring both
            # kickoff and punt return TDs must only count it once.
            returns = [i for i in keep if i["abbr"] in _RETURN_TD_ABBRS]
            if len(returns) > 1:
                keep = [i for i in keep if i["abbr"] not in _RETURN_TD_ABBRS] + [returns[0]]
        if is_dst:
            # nflverse's def_tds is ONE count for every defensive TD (interception, blocked kick,
            # generic return), so a league scoring several of these must only count it once.
            same = [i for i in keep if i["abbr"] in _DEF_TD_ABBRS]
            if len(same) > 1:
                keep = [i for i in keep if i["abbr"] not in _DEF_TD_ABBRS] + [same[0]]
        self.items = keep

    def points(self, row: dict, **ctx) -> float:
        if self.is_dst:
            c = {"team_row": row, **ctx}
            return sum(i["points"] * DST_STAT_EXPR[i["abbr"]](c) for i in self.items)
        return sum(i["points"] * PLAYER_STAT_EXPR[i["abbr"]](row) for i in self.items)


# ---------------------------------------------------------------------------
# Scoring sources
# ---------------------------------------------------------------------------
def espn_default_items(ppr: float) -> list[dict]:
    """ESPN's typical default template (the modal value of each item across
    ~900 public ESPN leagues, 2026): offense, kickers and D/ST."""
    pts = {
        # passing / rushing / receiving / misc
        "PY": 0.04, "PTD": 4, "INTT": -2, "2PC": 2,
        "RY": 0.1, "RTD": 6, "2PR": 2,
        "REY": 0.1, "RETD": 6, "2PRE": 2, "REC": ppr,
        "FUML": -2, "FTD": 6, "KRTD": 6, "PRTD": 6,
        # kickers
        "FG0": 3, "FG40": 4, "FG50": 5, "FG60": 5, "PAT": 1, "FGM": -1,
        # D/ST
        "SK": 1, "INT": 2, "FR": 2, "SF": 2, "BLKK": 2,
        "INTTD": 6, "FRTD": 6, "BLKKRTD": 6, "TRTD": 6,
        "PA0": 5, "PA1": 4, "PA7": 3, "PA14": 1, "PA18": 0, "PA22": 0, "PA28": -1, "PA35": -3, "PA46": -5,
        "YA100": 5, "YA199": 3, "YA299": 2, "YA349": 0, "YA399": -1, "YA449": -3, "YA499": -5, "YA549": -6, "YA550": -7,
    }
    labels = {a: l for a, l in ESPN_STAT_MAP.values()}
    return [{"abbr": a, "label": labels.get(a, a), "points": p, "dst_points": p} for a, p in pts.items()]


def fetch_league_items(league_id: int, season: int) -> list[dict]:
    """Scoring items of a PUBLIC ESPN league. Private leagues need login
    cookies, which this script deliberately never asks for."""
    url = (f"https://lm-api-reads.fantasy.espn.com/apis/v3/games/ffl/seasons/{season}"
           f"/segments/0/leagues/{league_id}?view=mSettings")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.load(resp)
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            raise SystemExit(f"League {league_id} is private - ESPN only shares its settings with logged-in members. "
                             "Use --ppr / --set instead, or make the league viewable.")
        if exc.code == 404:
            raise SystemExit(f"League {league_id} was not found for {season}. " + ESPN_ID_HELP)
        raise SystemExit(f"ESPN returned HTTP {exc.code} for league {league_id}.")
    items = []
    for it in data["settings"]["scoringSettings"]["scoringItems"]:
        abbr, label = ESPN_STAT_MAP.get(it["statId"], (None, None))
        if abbr is None:
            continue
        # pointsOverrides["16"] is the D/ST slot's own value for this item (e.g. a league
        # that scores return TDs 6 for players but 0 for the defense).
        dst = it.get("pointsOverrides", {}).get("16", it["points"])
        items.append({"abbr": abbr, "label": label, "points": it["points"], "dst_points": dst})
    return items


def drop_unscored_positions(items: list[dict], positions: list[str]) -> list[str]:
    """Positions this scoring actually scores. A league with no D/ST scoring
    (or no kicker scoring) would otherwise show a table of all zeros."""
    keep = []
    for pos in positions:
        if pos == "DST" and not ScoringRules(items, is_dst=True).items:
            print("Note: this scoring has no D/ST items, so D/ST is skipped.", file=sys.stderr)
            continue
        if pos == "K" and not {"FG0", "FG40", "FG50", "FG60", "FG", "PAT"} & {i["abbr"] for i in items if i["points"]}:
            print("Note: this scoring has no kicker items, so K is skipped.", file=sys.stderr)
            continue
        keep.append(pos)
    return keep


def apply_overrides(items: list[dict], overrides: dict[str, float]) -> list[dict]:
    valid = {a for a, _ in ESPN_STAT_MAP.values()}
    bad = [a for a in overrides if a not in valid]
    if bad:
        raise SystemExit(f"Unknown scoring item(s) {bad}. Valid names include: {', '.join(sorted(valid))}")
    by = {i["abbr"]: dict(i) for i in items}
    labels = {a: l for a, l in ESPN_STAT_MAP.values()}
    for abbr, pts in overrides.items():
        by[abbr] = {"abbr": abbr, "label": labels.get(abbr, abbr), "points": pts, "dst_points": pts}
    return list(by.values())


def describe_scoring(items: list[dict]) -> list[str]:
    """Human-readable list of what's being scored, plus anything we can't."""
    usable = set(PLAYER_STAT_EXPR) | set(DST_STAT_EXPR)
    lines, skipped = [], []
    for i in sorted(items, key=lambda x: x["abbr"]):
        if not (i["points"] or i["dst_points"]):
            continue
        if i["abbr"] not in usable or i["abbr"] in UNSUPPORTED_ALWAYS_ZERO:
            skipped.append(f"{i['abbr']} ({i['label']})")
            continue
        extra = f"  [D/ST: {i['dst_points']:g}]" if i["dst_points"] != i["points"] else ""
        lines.append(f"  {i['abbr']:<8}{i['points']:>7g}  {i['label']}{extra}")
    if skipped:
        lines.append("  Not scored (no nflverse data for these): " + ", ".join(skipped))
    return lines


# ---------------------------------------------------------------------------
# Data + tables
# ---------------------------------------------------------------------------
_SCHEDULES_CSV_URL = "https://github.com/nflverse/nflverse-data/releases/download/schedules/games.csv"


def load_schedules(season: int) -> pl.DataFrame:
    """nfl.load_schedules, with a CSV fallback: nflverse dropped schedules/games.parquet from its release
    (only games.csv remains), so nflreadpy 0.1.5 fails with a 404. The CSV has the same columns."""
    try:
        return nfl.load_schedules([season])
    except Exception:
        req = urllib.request.Request(_SCHEDULES_CSV_URL, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            df = pl.read_csv(io.BytesIO(resp.read()), null_values=["NA"], infer_schema_length=10000)
        return df.filter(pl.col("season") == season)


def load_frames(season: int, completed_only: bool = True):
    """(player stats, team stats, schedule) for the regular season. With
    completed_only (the default), stats from a week that isn't fully over yet - some
    games final, others not - are dropped, so every team is compared over the same
    weeks (otherwise a team that has already played that week would show one more
    game than one that hasn't). The schedule is always kept whole: the
    schedule-strength tables need the future weeks."""
    players = nfl.load_player_stats([season]).filter(pl.col("season_type") == "REG")
    teams = nfl.load_team_stats([season]).filter(pl.col("season_type") == "REG")
    sched = load_schedules(season).filter(pl.col("game_type") == "REG")
    if completed_only:
        done = completed_week(sched)
        in_progress = sorted({w for w in players["week"].unique().to_list() if w > done})
        if in_progress:
            print(f"Note: week {', '.join(map(str, in_progress))} is still in progress and is left out "
                  "(use --partial-weeks to include it).", file=sys.stderr)
        players = players.filter(pl.col("week") <= done)
        teams = teams.filter(pl.col("week") <= done)
    return players, teams, sched


def collect_points(items, positions, players, teams, sched) -> pl.DataFrame:
    """One row per (team being rated, week, position): points the opposing
    unit scored against it. Columns: team, week, position, opponent, points."""
    rows = []
    # "ALL" needs every offensive position summed, whichever of them are displayed.
    offense_positions = list(OFFENSE_POSITIONS) if "ALL" in positions else [p for p in positions if p in OFFENSE_POSITIONS]
    if offense_positions:
        rules = ScoringRules(items)
        acc: dict[tuple, float] = {}
        sub = players.filter(pl.col("position").is_in(offense_positions) & pl.col("opponent_team").is_not_null())
        for r in sub.iter_rows(named=True):
            key = (r["opponent_team"], r["week"], r["position"], r["team"])
            acc[key] = acc.get(key, 0.0) + rules.points(r)
        rows += [{"team": k[0], "week": k[1], "position": k[2], "opponent": k[3], "points": v} for k, v in acc.items()]
        if "ALL" in positions:
            total: dict[tuple, float] = {}
            for k, v in acc.items():
                total[(k[0], k[1], k[3])] = total.get((k[0], k[1], k[3]), 0.0) + v
            rows += [{"team": k[0], "week": k[1], "position": "ALL", "opponent": k[2], "points": v} for k, v in total.items()]
        # drop the positions only computed to feed ALL
        rows = [r for r in rows if r["position"] in positions]
    if "DST" in positions and teams.height:
        rules = ScoringRules(items, is_dst=True)
        scores = {}
        for g in sched.iter_rows(named=True):
            if g["home_score"] is not None and g["away_score"] is not None:
                scores[g["game_id"]] = {g["home_team"]: g["home_score"], g["away_team"]: g["away_score"]}
        by_game = {(r["game_id"], r["team"]): r for r in teams.iter_rows(named=True)}
        for r in teams.iter_rows(named=True):
            game = scores.get(r["game_id"])
            opp = by_game.get((r["game_id"], r["opponent_team"]))
            if game is None or opp is None or r["opponent_team"] not in game:
                continue
            yards = (opp.get("passing_yards") or 0) + (opp.get("rushing_yards") or 0)
            pts = rules.points(r, points_allowed=game[r["opponent_team"]], yards_allowed=yards)
            # r["team"] is the defense; the team being RATED for D/ST is the offense it faced
            rows.append({"team": r["opponent_team"], "week": r["week"], "position": "DST", "opponent": r["team"], "points": pts})
    return pl.DataFrame(rows, schema={"team": pl.Utf8, "week": pl.Int64, "position": pl.Utf8, "opponent": pl.Utf8, "points": pl.Float64})


def build_tables(points: pl.DataFrame, last: int | None):
    """-> (weekly, summary). weekly adds `opp_avg`: that week's opponent's
    average at this position in its OTHER games (leave-one-out)."""
    totals = points.group_by(["opponent", "position"]).agg(
        pl.col("points").sum().alias("opp_total"), pl.col("week").n_unique().alias("opp_games")
    )
    weekly = points.join(totals, on=["opponent", "position"]).with_columns(
        pl.when(pl.col("opp_games") > 1)
        .then((pl.col("opp_total") - pl.col("points")) / (pl.col("opp_games") - 1))
        .otherwise(None)
        .alias("opp_avg")
    ).drop(["opp_total", "opp_games"])
    # the rated team's own average at this position in its OTHER games (feeds the offense-side chart:
    # "how many points does the defense that week allow on average")
    own = points.group_by(["team", "position"]).agg(
        pl.col("points").sum().alias("own_total"), pl.col("week").n_unique().alias("own_games")
    )
    weekly = weekly.join(own, on=["team", "position"]).with_columns(
        pl.when(pl.col("own_games") > 1)
        .then((pl.col("own_total") - pl.col("points")) / (pl.col("own_games") - 1))
        .otherwise(None)
        .alias("team_avg")
    ).drop(["own_total", "own_games"]).sort(["position", "team", "week"])
    rows = []
    for (pos, team), g in weekly.group_by(["position", "team"]):
        exp = g.filter(pl.col("opp_avg").is_not_null())
        rec = {
            "position": pos, "team": team, "games": g.height, "total": g["points"].sum(), "per_game": g["points"].mean(),
            # additive version: avg of (points allowed - that opponent's average elsewhere)
            "diff": (exp["points"] - exp["opp_avg"]).mean() if exp.height else None,
            # the average opponent this team faced (each opponent's own average elsewhere)
            "opp_avg": exp["opp_avg"].mean() if exp.height else None,
        }
        if last:
            tail = g.sort("week").tail(last)
            tail_exp = tail.filter(pl.col("opp_avg").is_not_null())
            rec["last_n"] = tail["points"].mean()
            rec["last_opp_avg"] = tail_exp["opp_avg"].mean() if tail_exp.height else None
            rec["last_diff"] = (tail_exp["points"] - tail_exp["opp_avg"]).mean() if tail_exp.height else None
        rows.append(rec)
    summary = pl.DataFrame(rows).with_columns(
        pl.col("per_game").rank("ordinal", descending=True).over("position").cast(pl.Int64).alias("rank"),
        pl.col("diff").rank("ordinal", descending=True).over("position").cast(pl.Int64).alias("diff_rank"),
    )
    if last:
        summary = summary.with_columns(
            pl.col("last_diff").rank("ordinal", descending=True).over("position").cast(pl.Int64).alias("last_diff_rank")
        )
    return weekly, summary


def print_table(summary: pl.DataFrame, pos: str, last: int | None) -> None:
    sub = summary.filter(pl.col("position") == pos).sort("diff_rank", nulls_last=True)
    who = "Offense" if pos == "DST" else "Defense"
    head = f"{who:<8}{'G':>3}{'FPA':>8}{'FPA/G':>8}{'RawRk':>6}{'OppAvg':>8}{'+/-':>8}{'+/-Rk':>6}"
    if last:
        head += f"  |{f'L{last}/G':>8}{f'L{last}Opp':>8}{f'L{last}+/-':>8}{f'L{last}Rk':>6}"
    note = ("points opposing D/STs scored against each offense" if pos == "DST"
            else "total fantasy points allowed to QB+RB+WR+TE+K" if pos == "ALL" else "fantasy points allowed")
    print(f"\n=== {pos}: {note} (sorted by season +/- Rk; 1 = best matchup) ===")
    print(head)

    def f(v, spec):
        return "-" if v is None else format(v, spec)

    for r in sub.iter_rows(named=True):
        line = (f"{r['team']:<8}{r['games']:>3}{r['total']:>8.1f}{r['per_game']:>8.2f}{r['rank']:>6}"
                f"{f(r['opp_avg'], '.2f'):>8}{f(r['diff'], '+.1f'):>8}{f(r['diff_rank'], 'd'):>6}")
        if last:
            line += (f"  |{r['last_n']:>8.2f}{f(r['last_opp_avg'], '.2f'):>8}"
                     f"{f(r['last_diff'], '+.1f'):>8}{f(r['last_diff_rank'], 'd'):>6}")
        print(line)


_HTML_CSS = """
<style>
.fpa-wrap{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;color:#1f2328;margin:8px 0 18px}
.fpa-wrap h3{margin:14px 0 2px;font-size:16px;color:inherit}
.fpa-wrap p{margin:0 0 6px;font-size:12px;color:#57606a}
.fpa-table{border-collapse:collapse;font-size:13px;background:#fff}
.fpa-table th,.fpa-table td{padding:4px 9px;border-bottom:1px solid #e5e7eb;text-align:center;white-space:nowrap;color:#1f2328}
.fpa-table th{background:#f3f4f6;font-size:11px;text-transform:uppercase;letter-spacing:.03em;cursor:pointer;user-select:none}
.fpa-table th:hover{background:#e5e7eb}
.fpa-table td.team{text-align:left;font-weight:600}
</style>
<script>
function fpaSort(th){
  var table=th.closest("table"), idx=th.cellIndex, body=table.tBodies[0];
  var dir=th.dataset.dir==="asc"?"desc":"asc";
  Array.prototype.forEach.call(table.tHead.rows[0].cells,function(c){
    c.dataset.dir=""; c.textContent=c.textContent.replace(/ [\\u25B2\\u25BC]$/,"");
  });
  th.dataset.dir=dir; th.textContent+=dir==="asc"?" \\u25B2":" \\u25BC";
  var rows=Array.prototype.slice.call(body.rows);
  rows.sort(function(a,b){
    var x=a.cells[idx].dataset.v, y=b.cells[idx].dataset.v;
    var nx=parseFloat(x), ny=parseFloat(y);
    if(isNaN(nx)&&!isNaN(ny))return 1;
    if(!isNaN(nx)&&isNaN(ny))return -1;
    var cmp=(isNaN(nx)||isNaN(ny))?String(x).localeCompare(String(y)):nx-ny;
    return dir==="asc"?cmp:-cmp;
  });
  rows.forEach(function(r){body.appendChild(r);});
}
</script>
"""


def _heat(v, lo, hi, center=None):
    """Background color: green = good matchup (more allowed), red = tough. With
    `center`, values above it shade green and below it red (diverging)."""
    if v is None or lo is None or hi is None or hi == lo:
        return ""
    if center is None:
        t = (v - lo) / (hi - lo)  # 0 = fewest allowed .. 1 = most
        strength, good = abs(t - 0.5) * 2, t >= 0.5
    else:
        span = max(abs(hi - center), abs(lo - center)) or 1
        t = (v - center) / span
        strength, good = min(abs(t), 1.0), t >= 0
    rgb = "46,160,67" if good else "207,34,46"
    return f' style="background:rgba({rgb},{0.08 + 0.42 * strength:.2f})"'


def html_report(summary: pl.DataFrame, positions: list[str], last: int | None) -> str:
    """Sortable, color-coded HTML tables (one per position), best matchup
    (+/- Rk 1) first. Click a header to re-sort. Green = better matchup."""
    parts = [_HTML_CSS, '<div class="fpa-wrap">']
    for pos in positions:
        sub = summary.filter(pl.col("position") == pos).sort("diff_rank", nulls_last=True)  # default: best matchup (+/- Rk 1) first
        if sub.is_empty():
            continue
        who = "Offense" if pos == "DST" else "Defense"
        cols = [
            (who, "team", "text", "{}"), ("G", "games", None, "{:d}"),
            ("FPA", "total", "heat", "{:.1f}"), ("FPA/G", "per_game", "heat", "{:.2f}"), ("Raw Rk", "rank", None, "{:d}"),
        ]
        cols += [
            ("Opp Avg", "opp_avg", None, "{:.2f}"),
            ("+/-", "diff", "diff", "{:+.1f}"), ("+/- Rk", "diff_rank", None, "{:d}"),
        ]
        if last:
            cols += [
                (f"L{last}/G", "last_n", "heat", "{:.2f}"), (f"L{last} Opp Avg", "last_opp_avg", None, "{:.2f}"),
                (f"L{last} +/-", "last_diff", "diff", "{:+.1f}"), (f"L{last} +/- Rk", "last_diff_rank", None, "{:d}"),
            ]
        rng = {}
        for _, key, kind, _ in cols:
            if kind in ("heat", "diff"):
                vals = [v for v in sub[key].to_list() if v is not None]
                rng[key] = (min(vals), max(vals)) if vals else (None, None)
        note = ("points opposing D/STs scored against each offense" if pos == "DST"
                else "total fantasy points allowed to all offensive positions (QB+RB+WR+TE+K; D/ST excluded)" if pos == "ALL"
                else "fantasy points allowed to the position")
        parts.append(
            f"<h3>{pos}</h3><p>{note}. Raw Rk = rank by FPA/G alone (1 = most allowed). Opp Avg = what the average opponent faced scores at the "
            "position in its other games; +/- = FPA/G &minus; Opp Avg (+3.2 = gives up 3.2 more per game than those offenses normally score). "
            "Sorted by season +/- Rk; the L-columns repeat it for just the most recent games. Click a header to re-sort.</p>"
        )
        parts.append('<table class="fpa-table"><thead><tr>' + "".join(
            f'<th onclick="fpaSort(this)"' + (' data-dir="asc"' if key == "diff_rank" else "") + f">{label}" + (" \u25B2" if key == "diff_rank" else "") + "</th>"
            for label, key, *_ in cols
        ) + "</tr></thead><tbody>")
        for r in sub.iter_rows(named=True):
            cells = []
            for label, key, kind, fmt in cols:
                v = r[key]
                shown = "-" if v is None else fmt.format(v)
                dv = "" if v is None else v
                style = ""
                if kind == "heat":
                    style = _heat(v, *rng[key])
                elif kind == "diff":
                    style = _heat(v, *rng[key], center=0.0)
                cls = ' class="team"' if kind == "text" else ""
                cells.append(f'<td{cls} data-v="{dv}"{style}>{shown}</td>')
            parts.append("<tr>" + "".join(cells) + "</tr>")
        parts.append("</tbody></table>")
    parts.append("</div>")
    return "".join(parts)


def parse_week_range(spec: str) -> tuple[int, int]:
    """"15-17" -> (15, 17); "15" -> (15, 15)."""
    a, _, b = str(spec).strip().partition("-")
    lo, hi = int(a), int(b or a)
    if hi < lo:
        raise SystemExit(f"Playoff weeks {spec!r}: the end is before the start.")
    return lo, hi


def fetch_league_weeks(league_id: int, season: int) -> tuple[int, int]:
    """(last regular-season fantasy week, last fantasy playoff week) from a
    public ESPN league's settings."""
    url = (f"https://lm-api-reads.fantasy.espn.com/apis/v3/games/ffl/seasons/{season}"
           f"/segments/0/leagues/{league_id}?view=mSettings")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        ss = json.load(resp)["settings"]["scheduleSettings"]
    last = max(max(weeks) for weeks in ss["matchupPeriods"].values())
    return int(ss["matchupPeriodCount"]), int(last)


def resolve_playoff_weeks(spec: str | None, league_id: int | None, season: int) -> tuple[int, int]:
    """-> (last regular-season fantasy week, last playoff week)."""
    if spec:
        start, end = parse_week_range(spec)
        return start - 1, end
    if league_id:
        try:
            return fetch_league_weeks(league_id, season)
        except Exception as exc:
            print(f"Could not read playoff weeks from league {league_id} ({exc}); assuming weeks 15-17.", file=sys.stderr)
    return 14, 17


def completed_week(sched: pl.DataFrame) -> int:
    """Largest week W such that every NFL game in weeks 1..W has a final score."""
    done = 0
    for wk in sorted(sched["week"].unique().to_list()):
        games = sched.filter(pl.col("week") == wk)
        if games.filter(pl.col("home_score").is_null() | pl.col("away_score").is_null()).is_empty():
            done = wk
        else:
            break
    return done


def schedule_strength(summary: pl.DataFrame, sched: pl.DataFrame, reg_end: int, playoff_end: int) -> pl.DataFrame:
    """Per (period, team, position): the average +/- and raw FPA/G of the
    opponents on that team's schedule, ranked within position (1 = softest).
    Periods: faced (completed NFL weeks), reg (rest of the regular fantasy
    season), playoffs (fantasy playoff weeks). Columns: period, team,
    position, games, avg_diff, avg_raw, rank_diff, rank_raw."""
    opp = {}
    for g in sched.iter_rows(named=True):
        opp[(g["home_team"], g["week"])] = g["away_team"]
        opp[(g["away_team"], g["week"])] = g["home_team"]
    teams = sorted({t for t, _ in opp})
    done = completed_week(sched)
    windows = {
        "faced": [w for w in range(1, done + 1)],
        "reg": [w for w in range(done + 1, reg_end + 1)],
        "playoffs": [w for w in range(reg_end + 1, playoff_end + 1) if w > done],
    }
    lookup = {(r["position"], r["team"]): (r["per_game"], r["diff"]) for r in summary.iter_rows(named=True)}
    rows = []
    for period, weeks in windows.items():
        for pos in summary["position"].unique().to_list():
            for team in teams:
                diffs, raws = [], []
                for w in weeks:
                    o = opp.get((team, w))
                    if o is None or (pos, o) not in lookup:
                        continue
                    raw, diff = lookup[(pos, o)]
                    raws.append(raw)
                    if diff is not None:
                        diffs.append(diff)
                if raws:
                    rows.append({
                        "period": period, "team": team, "position": pos, "games": len(raws),
                        "avg_diff": sum(diffs) / len(diffs) if diffs else None, "avg_raw": sum(raws) / len(raws),
                    })
    out = pl.DataFrame(rows, schema={"period": pl.Utf8, "team": pl.Utf8, "position": pl.Utf8, "games": pl.Int64,
                                     "avg_diff": pl.Float64, "avg_raw": pl.Float64})
    return out.with_columns(
        pl.col("avg_diff").rank("ordinal", descending=True).over(["period", "position"]).cast(pl.Int64).alias("rank_diff"),
        pl.col("avg_raw").rank("ordinal", descending=True).over(["period", "position"]).cast(pl.Int64).alias("rank_raw"),
    )


def schedule_html(sched_df: pl.DataFrame, metric: str, reg_end: int, playoff_end: int, positions: list[str] | None = None) -> str:
    """One table per period (rows = teams, columns = positions, with the ALL
    column - total points allowed across QB+RB+WR+TE+K - last). Each cell is
    the average opponent value with the team's rank under it (1 = softest
    schedule). Click a header to sort; rows start sorted by the ALL rank."""
    val_key, rk_key = ("avg_diff", "rank_diff") if metric == "diff" else ("avg_raw", "rank_raw")
    fmt = "{:+.1f}" if metric == "diff" else "{:.1f}"
    positions = positions or [p for p in POSITIONS if p in set(sched_df["position"].to_list())]
    titles = {
        "faced": ("Schedule faced to date", "completed NFL weeks"),
        "reg": ("Rest of the regular fantasy season", f"through week {reg_end}"),
        "playoffs": (f"Fantasy playoffs", f"weeks {reg_end + 1}-{playoff_end}"),
    }
    what = ("average +/- of the opponents faced (points they allow above what their own opponents normally score)"
            if metric == "diff" else "average points per game the opponents faced allow")
    parts = [_HTML_CSS, '<div class="fpa-wrap"><h2 style="font-size:18px;margin:18px 0 0">Schedule strength</h2>',
             f"<p>For each team's position group: the {what}. Higher / rank 1 = softer schedule. "
             "ALL = the same measure for total points allowed across QB+RB+WR+TE+K (D/ST excluded). "
             "For D/ST the row is the team's defense, facing offenses.</p>"]
    for period in ("faced", "reg", "playoffs"):
        sub = sched_df.filter(pl.col("period") == period)
        title, span = titles[period]
        parts.append(f"<h3>{title} <span style='font-weight:400;font-size:12px'>({span})</span></h3>")
        if sub.is_empty():
            parts.append("<p>No games in this window.</p>")
            continue
        by = {(r["team"], r["position"]): r for r in sub.iter_rows(named=True)}
        teams = sorted({r["team"] for r in sub.iter_rows(named=True)})
        ranges = {}
        for pos in positions:
            vals = [by[(t, pos)][val_key] for t in teams if (t, pos) in by and by[(t, pos)][val_key] is not None]
            ranges[pos] = (min(vals), max(vals)) if vals else (None, None)

        # Default order: the ALL rank (softest total schedule first); without ALL, the average rank.
        def order_key(t):
            if "ALL" in positions and (t, "ALL") in by:
                return by[(t, "ALL")][rk_key]
            rs = [by[(t, p)][rk_key] for p in positions if (t, p) in by]
            return sum(rs) / len(rs) if rs else 99

        center = 0.0 if metric == "diff" else None
        sort_col = "ALL" if "ALL" in positions else None
        header = ["Team", "G"] + positions
        parts.append('<table class="fpa-table"><thead><tr>' + "".join(
            f'<th onclick="fpaSort(this)"' + (' data-dir="asc"' if h == sort_col else "") + f">{h}" + (" \u25B2" if h == sort_col else "") + "</th>"
            for h in header) + "</tr></thead><tbody>")
        for t in sorted(teams, key=order_key):
            games = max((by[(t, p)]["games"] for p in positions if (t, p) in by), default=0)
            cells = [f'<td class="team" data-v="{t}">{t}</td>', f'<td data-v="{games}">{games}</td>']
            for pos in positions:
                r = by.get((t, pos))
                if r is None or r[val_key] is None:
                    cells.append('<td data-v="">-</td>')
                    continue
                v = r[val_key]
                cells.append(f'<td data-v="{v}"{_heat(v, *ranges[pos], center=center)}>{fmt.format(v)}'
                             f' <span style="color:#57606a;font-size:11px">#{r[rk_key]}</span></td>')
            parts.append("<tr>" + "".join(cells) + "</tr>")
        parts.append("</tbody></table>")
    parts.append("</div>")
    return "".join(parts)


_TEAM_COLORS: dict[str, tuple[str, str]] | None = None


def team_line_color(team: str) -> str:
    """The team's primary color (nflverse teams table); if that is hard to see on the
    white chart background, its secondary color; if neither is, the primary darkened
    until it is. Blue if the colors are unavailable."""
    global _TEAM_COLORS
    if _TEAM_COLORS is None:
        try:
            _TEAM_COLORS = {r["team_abbr"]: (r["team_color"], r["team_color2"]) for r in nfl.load_teams().iter_rows(named=True)}
        except Exception:
            _TEAM_COLORS = {}
    primary, secondary = _TEAM_COLORS.get(team, ("#2563EB", "#2563EB"))

    def lum(h):
        c = [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        c = [v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4 for v in c]
        return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]

    def contrast(h):  # against white
        return 1.05 / (lum(h) + 0.05)

    if contrast(primary) >= 3:
        return primary
    sec = [int(secondary[i:i + 2], 16) for i in (1, 3, 5)]
    silver = (max(sec) == 0 or (max(sec) - min(sec)) / max(sec) < 0.2) and lum(secondary) > 0.3  # blends into the gray avg line
    if contrast(secondary) >= 3 and not silver:
        return secondary
    for step in range(1, 11):  # pale primary: darken until it reads on white
        t = step / 10
        mixed = "#" + "".join(f"{round(int(primary[i:i + 2], 16) * (1 - t)):02x}" for i in (1, 3, 5))
        if contrast(mixed) >= 3:
            return mixed
    return primary


AVG_LINE_COLOR = "#6b7280"  # neutral gray for the "opponent's average" line


def plot_team_position(weekly: pl.DataFrame, team: str, pos: str, path: str | None = None, show: bool = False):
    """Line chart: points the team allowed each week vs. the average of the
    opponent it faced (that opponent's other games). Needs matplotlib."""
    import matplotlib.pyplot as plt

    g = weekly.filter((pl.col("team") == team) & (pl.col("position") == pos)).sort("week")
    if g.is_empty():
        raise SystemExit(f"No {pos} data for {team}.")
    fig, ax = plt.subplots(figsize=(9, 4.5))
    ax.plot(g["week"], g["points"], marker="o", linewidth=2, color=team_line_color(team), label=f"{team} {pos} points allowed")
    ax.plot(g["week"], g["opp_avg"], marker="s", linewidth=2, linestyle="--", color=AVG_LINE_COLOR, label="Opponent's season avg (other games)")
    for w, o in zip(g["week"], g["opponent"]):
        ax.annotate(o, (w, g.filter(pl.col("week") == w)["points"][0]), textcoords="offset points", xytext=(0, 7), ha="center", fontsize=8)
    ax.set_xlabel("Week")
    ax.set_ylabel("Fantasy points")
    ax.set_xticks(list(g["week"]))
    ax.set_title(f"{team} vs {pos}: points allowed each week vs. what that opponent usually scores")
    ax.grid(alpha=0.3)
    ax.legend()
    fig.tight_layout()
    if path:
        fig.savefig(path, dpi=150)
    if show:
        plt.show()
        plt.close(fig)  # already drawn; don't let a notebook draw the returned figure a second time
    return fig


def plot_offense_position(weekly: pl.DataFrame, team: str, pos: str, path: str | None = None, show: bool = False):
    """Line chart from the OFFENSE's side: what the team's position group
    scored each week vs. the average points the opposing defense allows at
    that position in its other games. For D/ST, `team` is the defense (its
    opponents are offenses). Needs matplotlib."""
    import matplotlib.pyplot as plt

    g = weekly.filter((pl.col("opponent") == team) & (pl.col("position") == pos)).sort("week")
    if g.is_empty():
        raise SystemExit(f"No {pos} data for {team}.")
    fig, ax = plt.subplots(figsize=(9, 4.5))
    ax.plot(g["week"], g["points"], marker="o", linewidth=2, color=team_line_color(team), label=f"{team} {pos} points scored")
    ax.plot(g["week"], g["team_avg"], marker="s", linewidth=2, linestyle="--", color=AVG_LINE_COLOR,
            label="Opponent's avg points allowed (their other games)")
    for w, o, pts in zip(g["week"], g["team"], g["points"]):
        ax.annotate(o, (w, pts), textcoords="offset points", xytext=(0, 7), ha="center", fontsize=8)
    ax.set_xlabel("Week")
    ax.set_ylabel("Fantasy points")
    ax.set_xticks(list(g["week"]))
    ax.set_title(f"{team} {pos}: points scored each week vs. what that opponent usually allows")
    ax.grid(alpha=0.3)
    ax.legend()
    fig.tight_layout()
    if path:
        fig.savefig(path, dpi=150)
    if show:
        plt.show()
        plt.close(fig)  # already drawn; don't let a notebook draw the returned figure a second time
    return fig


# ---------------------------------------------------------------------------
# Your players -> the teams that matter this week; logos; interactive views
# ---------------------------------------------------------------------------
_TEAM_INFO: dict[str, dict] | None = None


def team_info() -> dict[str, dict]:
    """nflverse teams table keyed by abbreviation: name, nickname, colors, ESPN logo URL."""
    global _TEAM_INFO
    if _TEAM_INFO is None:
        try:
            _TEAM_INFO = {r["team_abbr"]: r for r in nfl.load_teams().iter_rows(named=True)}
        except Exception:
            _TEAM_INFO = {}
    return _TEAM_INFO


def logo_url(team: str) -> str:
    row = team_info().get(team)
    if row and row.get("team_logo_espn"):
        return row["team_logo_espn"]
    return f"https://a.espncdn.com/i/teamlogos/nfl/500/{'lar' if team == 'LA' else team.lower()}.png"


def upcoming_week(sched: pl.DataFrame) -> int | None:
    """First week that still has a game to play (None once the regular season is over)."""
    for wk in sorted(sched["week"].unique().to_list()):
        games = sched.filter(pl.col("week") == wk)
        if not games.filter(pl.col("home_score").is_null() | pl.col("away_score").is_null()).is_empty():
            return wk
    return None


def matchups_for_week(sched: pl.DataFrame, week: int | None) -> dict[str, tuple[str, bool]]:
    """team -> (opponent, plays at home) for one week. A team on a bye is absent."""
    out: dict[str, tuple[str, bool]] = {}
    if week is None:
        return out
    for g in sched.filter(pl.col("week") == week).iter_rows(named=True):
        out[g["home_team"]] = (g["away_team"], True)
        out[g["away_team"]] = (g["home_team"], False)
    return out


# ---- Reading your player list ---------------------------------------------
_NAME_SUFFIX = re.compile(r"\b(jr|sr|ii|iii|iv|v)\b")


def _norm_name(s: str) -> str:
    s = s.lower().replace(".", "").replace("'", "").replace("’", "").replace("-", " ")
    s = _NAME_SUFFIX.sub(" ", s)
    return " ".join(s.split())


def parse_player_list(text: str) -> list[str]:
    """Names from a pasted block: one per line (or separated by ; or commas). Bullets, numbers, and
    trailing notes like "(KC - WR)" or "- WR" are dropped."""
    text = text or ""
    parts = re.split(r"[\n;]+", text)
    if len([p for p in parts if p.strip()]) <= 1 and "," in text:
        parts = text.split(",")
    names = []
    for p in parts:
        p = re.sub(r"\(.*?\)|\[.*?\]", " ", p)
        p = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s*", "", p)
        p = re.sub(r"\s+[-–|]\s+(QB|RB|WR|TE|K|DST|D/ST|FLEX).*$", "", p.strip(), flags=re.I)
        p = p.strip()
        if p:
            names.append(p)
    return names


def _dst_team(name: str) -> str | None:
    """"49ers D/ST", "SF DST", "San Francisco defense" -> "SF"; None when `name` isn't a defense."""
    m = re.match(r"^(.*?)\s*[\s(-]*(?:d\s*/?\s*st|defense|def)\)?$", name.strip(), flags=re.I)
    if not m or not m.group(1).strip():
        return None
    key = _norm_name(m.group(1))
    for abbr, row in team_info().items():
        if key in {_norm_name(abbr), _norm_name(row["team_nick"]), _norm_name(row["team_name"])}:
            return abbr
        if key == _norm_name(row["team_name"].rsplit(" ", 1)[0]):  # city / state only
            return abbr
    if key == "washington":
        return "WAS"
    return None


def match_players(names: list[str], season: int) -> tuple[list[dict], list[str]]:
    """-> (matched, problems). matched: {"name", "position", "team"} per recognised player (a defense is
    {"name": "SF D/ST", "position": "DST", "team": "SF"}); problems: plain-English notes on names that
    could not be matched, with suggestions. Players on the active rosters at QB/RB/WR/TE/K only."""
    import difflib

    ros = nfl.load_rosters([season]).filter(pl.col("position").is_in(OFFENSE_POSITIONS) & pl.col("team").is_not_null())
    by_norm: dict[str, list[dict]] = {}
    for r in ros.iter_rows(named=True):
        by_norm.setdefault(_norm_name(r["full_name"]), []).append(r)
    matched, problems = [], []
    for raw in names:
        abbr = _dst_team(raw)
        if abbr:
            matched.append({"name": f"{abbr} D/ST", "position": "DST", "team": abbr})
            continue
        key = _norm_name(raw)
        cands = by_norm.get(key)
        note = ""
        if not cands:
            close = difflib.get_close_matches(key, list(by_norm), n=3, cutoff=0.8)
            if len(close) == 1 or (close and difflib.SequenceMatcher(None, key, close[0]).ratio() >= 0.93):
                cands, note = by_norm[close[0]], f" (read as {by_norm[close[0]][0]['full_name']})"
            else:
                hint = ", ".join(by_norm[c][0]["full_name"] for c in close)
                problems.append(f"'{raw}' not found" + (f" - did you mean {hint}?" if hint else " on any roster (check the spelling)."))
                continue
        active = [c for c in cands if c["status"] == "ACT"] or cands
        if len({(c["team"], c["position"]) for c in active}) > 1:
            who = "; ".join(f"{c['full_name']} ({c['position']}, {c['team']})" for c in active)
            problems.append(f"'{raw}' matches more than one player: {who}. Add the position or team, e.g. '{raw} - {active[0]['position']}'.")
            continue
        c = active[0]
        if any(m["name"] == c["full_name"] and m["position"] == c["position"] for m in matched):
            continue  # listed twice
        matched.append({"name": c["full_name"], "position": c["position"], "team": c["team"]})
        if note:
            problems.append(f"'{raw}'{note}")
    return matched, problems


def fetch_espn_roster(league_id: int, season: int, team_id: int | None = None) -> tuple[list[str], str]:
    """Player names on one team of a PUBLIC ESPN league -> (names, team name). With no team_id it stops
    and lists the league's team ids. Private leagues need login cookies, which this never asks for."""
    url = (f"https://lm-api-reads.fantasy.espn.com/apis/v3/games/ffl/seasons/{season}"
           f"/segments/0/leagues/{league_id}?view=mRoster&view=mTeam")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.load(resp)
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            raise SystemExit(f"League {league_id} is private - ESPN only shows rosters to logged-in members, and this never asks for "
                             "your login. Paste your players instead (MY_PLAYERS / --my-players).\n" + ESPN_ID_HELP)
        raise SystemExit(f"ESPN returned HTTP {exc.code} for league {league_id}. Check the league ID. " + ESPN_ID_HELP)
    teams = data.get("teams", [])

    def tname(t):
        return t.get("name") or f"{t.get('location', '')} {t.get('nickname', '')}".strip() or f"Team {t['id']}"

    if team_id is None:
        listing = "\n".join(f"  {t['id']}: {tname(t)}" for t in teams)
        raise SystemExit(f"Which team is yours? Set the team id to one of:\n{listing}\n(It is also the number after teamId= in the address when you open your team on fantasy.espn.com.)")
    mine = next((t for t in teams if t["id"] == int(team_id)), None)
    if mine is None:
        raise SystemExit(f"League {league_id} has no team id {team_id}.")
    names = [e["playerPoolEntry"]["player"]["fullName"] for e in mine.get("roster", {}).get("entries", [])]
    return names, tname(mine)


# ---- What each of your players faces this week -----------------------------
def my_matchups(mine: list[dict], sched: pl.DataFrame, week: int | None, mode: str = "defense") -> list[dict]:
    """One row per player: who they play in `week`, and the team to look at in the PA views - the
    defense they face (mode "defense") or their own offense (mode "offense"). `rated` is None on a bye."""
    games = matchups_for_week(sched, week)
    out = []
    for p in mine:
        opp, home = games.get(p["team"], (None, None))
        out.append({**p, "opponent": opp, "home": home, "rated": None if opp is None else (opp if mode == "defense" else p["team"])})
    return out


def focus_teams(rows: list[dict], extra: list[str] | None = None, positions: list[str] | None = None) -> dict[str, list[str]]:
    """position -> the teams worth looking at for your players (in roster order), plus `extra` teams added
    to every position. With no players at all, `extra` alone is used for every position in `positions`."""
    out: dict[str, list[str]] = {}
    for r in rows:
        if r["rated"] and r["rated"] not in out.setdefault(r["position"], []):
            out[r["position"]].append(r["rated"])
    if not rows and extra:
        out = {p: [] for p in (positions or POSITIONS)}
    for pos in out:
        for t in extra or []:
            if t not in out[pos]:
                out[pos].append(t)
    return out


def resolve_extras(sched: pl.DataFrame, week: int | None, mode: str, defenses: list[str] | None = None,
                   offenses: list[str] | None = None) -> tuple[list[str], list[str]]:
    """Teams to add to the views, from two ways of naming them -> (teams, notes). In the defense view (points allowed)
    a listed DEFENSE is charted as is, and a listed OFFENSE (a team your players are on) becomes the defense it faces
    this week. The offense view is the mirror image. `notes` says who a team resolved to, or that it has a bye."""
    games = matchups_for_week(sched, week)
    direct, via = (defenses, offenses) if mode == "defense" else (offenses, defenses)
    teams: list[str] = []
    notes: list[str] = []
    for t in direct or []:
        if t not in teams:
            teams.append(t)
    for t in via or []:
        opp, _ = games.get(t, (None, None))
        if opp is None:
            notes.append(f"{t} has no game in week {week}" + (" (bye)" if week else "") + ", so it was skipped.")
        else:
            notes.append(f"{t} {'offense' if mode == 'defense' else 'defense'} faces {opp} in week {week}, so {opp} was added.")
            if opp not in teams:
                teams.append(opp)
    return teams, notes


def build_sections(mine: list[dict], sched: pl.DataFrame, week: int | None, view: str = "defense",
                   extra_defenses: list[str] | None = None, extra_offenses: list[str] | None = None,
                   positions: list[str] | None = None) -> list[dict]:
    """The view to show, as a one-item list of {"mode", "rows", "focus", "notes"}. Teams come from your players, plus
    the extras you name as defenses and/or offenses (see resolve_extras). With nothing picked, focus is empty and
    the view charts every team."""
    extra, notes = resolve_extras(sched, week, view, extra_defenses, extra_offenses)
    rows = my_matchups(mine, sched, week, view) if mine else []
    return [{"mode": view, "rows": rows, "focus": focus_teams(rows, extra, positions), "notes": notes}]


def all_teams(weekly: pl.DataFrame, pos: str, mode: str = "defense") -> list[str]:
    """Every team that has games at the position in this view."""
    return sorted(weekly.filter(pl.col("position") == pos)["team" if mode == "defense" else "opponent"].unique().to_list())


# ---- Per-team game lists ----------------------------------------------------
def team_games(weekly: pl.DataFrame, team: str, pos: str, mode: str = "defense") -> list[dict]:
    """The team's games at a position, oldest first: week, opponent, points, and `exp` - what that opponent
    usually produces (defense view: the offense's average elsewhere; offense view: the defense's average
    allowed elsewhere)."""
    if mode == "defense":
        g = weekly.filter((pl.col("team") == team) & (pl.col("position") == pos)).sort("week")
        return [{"week": r["week"], "opp": r["opponent"], "points": r["points"], "exp": r["opp_avg"]} for r in g.iter_rows(named=True)]
    g = weekly.filter((pl.col("opponent") == team) & (pl.col("position") == pos)).sort("week")
    return [{"week": r["week"], "opp": r["team"], "points": r["points"], "exp": r["team_avg"]} for r in g.iter_rows(named=True)]


def expected_vs(weekly: pl.DataFrame, opp: str, pos: str, mode: str = "defense") -> float | None:
    """What the upcoming opponent normally produces: defense view - the offense's average points at the
    position; offense view - the defense's average points allowed."""
    col = "opponent" if mode == "defense" else "team"
    g = weekly.filter((pl.col(col) == opp) & (pl.col("position") == pos))
    return g["points"].mean() if g.height else None


def _quant(sorted_vals: list[float], q: float) -> float:
    pos = (len(sorted_vals) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(sorted_vals) - 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo)


def _rgba(hex_color: str, alpha: float) -> str:
    h = hex_color.lstrip("#")
    return f"rgba({int(h[0:2], 16)},{int(h[2:4], 16)},{int(h[4:6], 16)},{alpha})"


def mode_label(mode: str, pos: str, window: int = 0) -> str:
    if mode == "defense":
        base = f"{pos}: fantasy points allowed by defense" if pos != "DST" else "D/ST: D/ST points scored against each offense"
    else:
        base = f"{pos}: fantasy points scored by offense" if pos != "DST" else "D/ST: D/ST points scored by each defense"
    return base + (f" (last {window} games)" if window else "")


def limit_weekly(weekly: pl.DataFrame, n: int | None, mode: str = "defense") -> pl.DataFrame:
    """Keep only each team's last `n` GAMES (not weeks, so a bye doesn't shorten anyone's window); n of 0/None keeps the
    whole season. A team's games are the distinct weeks it appears in: as the defense in the defense view, as the
    offense in the offense view. What each opponent "usually produces" (opp_avg / team_avg) stays season-long."""
    if not n or n <= 0:
        return weekly
    col = "team" if mode == "defense" else "opponent"
    games = weekly.select([col, "week"]).unique()
    keep = games.with_columns(pl.col("week").rank("ordinal", descending=True).over(col).alias("_recent")).filter(pl.col("_recent") <= n).select([col, "week"])
    return weekly.join(keep, on=[col, "week"], how="semi")


# ---- Interactive chart 1: the distribution (one row per team) ---------------
def distribution_figure(weekly: pl.DataFrame, sched: pl.DataFrame, pos: str, teams: list[str], mode: str = "defense",
                        week: int | None = None, title: str | None = None, width: int = 1000, logo_dots: bool = True, window: int = 0):
    """One row per team on a shared points axis: every game is the opposing team's logo (logo_dots=False: plain dots,
    with logos only on the best and worst game), the box = middle half of games, thick tick = median, diamond = mean,
    thin line = min to max, dotted line = league average. A small star marks each team's most recent game. At the
    right: the opponent of the starred game ("Last") and of this week's game ("Next"). Rows grow taller so logos with
    nearby scores stack instead of covering each other. Hover any mark. Needs plotly."""
    import plotly.graph_objects as go

    rows = []
    for t in teams:
        gs = team_games(weekly, t, pos, mode)
        if gs:
            rows.append({"team": t, "color": team_line_color(t), "games": gs})
    if not rows:
        raise SystemExit(f"No {pos} data for {', '.join(teams)}.")
    rows.sort(key=lambda r: statistics.median(g["points"] for g in r["games"]), reverse=True)
    n = len(rows)
    nxt_games = matchups_for_week(sched, week if week is not None else upcoming_week(sched))
    league_avg = weekly.filter(pl.col("position") == pos)["points"].mean()

    pooled = sorted([g["points"] for r in rows for g in r["games"]] + ([league_avg] if league_avg is not None else []))
    fence = _quant(pooled, 0.75) + 1.5 * (_quant(pooled, 0.75) - _quant(pooled, 0.25)) if len(pooled) >= 8 else float("inf")
    ordinary = [v for v in pooled if v <= fence]
    mx = ordinary[-1]
    has_break = pooled[-1] > mx
    step = 20 if mx > 120 else 10 if mx > 60 else 5 if mx > 30 else 2
    hi = -(-(mx + 1) // step) * step
    lo = min(0, (int(pooled[0] // step)) * step)
    brk_w = (hi - lo) * 0.07 if has_break else 0
    gap = (hi - lo) * 0.015 if has_break else 0
    x_max = hi + gap + brk_w
    x_out = hi + gap + brk_w / 2
    xs = lambda v: v if v <= hi else x_out  # noqa: E731

    l_m, r_m, t_m, b_m = 60, 150, 70, 60
    plot_w = width - l_m - r_m
    px_x = (x_max - lo) / plot_w
    logo_px = 30 if logo_dots else 26   # ring size
    img_px = logo_px * (0.78 if logo_dots else 0.72)
    lane_px = logo_px + 2
    # Logo mode: stack logos whose scores are close into lanes (centre lane first, then alternating above/below).
    lane_order = [0, 1, -1, 2, -2, 3, -3]
    lanes: dict[tuple, int] = {}
    row_lanes: dict[int, int] = {}
    if logo_dots:
        for i, r in enumerate(rows):
            last_x: dict[int, float] = {}
            for g in sorted(r["games"], key=lambda g: g["points"]):
                x = xs(g["points"])
                free = [ln for ln in lane_order[:5] if ln not in last_x or x - last_x[ln] >= lane_px * px_x * 0.97]
                ln = free[0] if free else min(lane_order[:5], key=lambda ln: last_x.get(ln, -1e9))
                last_x[ln] = x
                lanes[(i, g["week"])] = ln
            row_lanes[i] = max(abs(v) for k, v in lanes.items() if k[0] == i) * 2 + 1
    # The y axis is in pixels (1 unit = 1px): each row is only as tall as its stacks of logos need.
    row_h = [max(64, lane_px * row_lanes.get(i, 1) + 30) if logo_dots else 54 for i in range(n)]
    ycen = [sum(row_h[:i]) + row_h[i] / 2 for i in range(n)]
    total = sum(row_h)
    head_px = 52
    height = t_m + b_m + total + head_px
    px_y = 1.0
    boxh = 17 if logo_dots else 14

    fig = go.Figure()
    shapes, annos = [], []
    d_x, d_y, d_c, d_t = [], [], [], []      # ordinary dots
    s_x, s_y, s_c, s_t = [], [], [], []      # stars (most recent game)
    r_x, r_y, r_c, r_t = [], [], [], []      # rings under the logos (best / worst game)
    images = []
    diamonds = []                            # mean markers, drawn last so they sit on top of the logos
    for i, r in enumerate(rows):
        c, gs = r["color"], r["games"]
        yc = ycen[i]
        mh = row_h[i] / 2 - 2 if logo_dots else boxh  # median line half-height
        vals = sorted(g["points"] for g in gs)
        q1, med, q3 = _quant(vals, 0.25), _quant(vals, 0.5), _quant(vals, 0.75)
        mean = sum(vals) / len(vals)
        shapes += [
            dict(type="line", x0=xs(vals[0]), x1=xs(vals[-1]), y0=yc, y1=yc, line=dict(color=_rgba(c, 0.7), width=1.5), layer="below"),
            dict(type="rect", x0=xs(q1), x1=max(xs(q3), xs(q1) + 0.05), y0=yc - boxh, y1=yc + boxh, line=dict(color=c, width=1.5),
                 fillcolor=_rgba(c, 0.16), layer="below"),
            dict(type="line", x0=xs(med), x1=xs(med), y0=yc - mh, y1=yc + mh, line=dict(color=c, width=3), layer="below"),
        ]
        if logo_dots:  # logos fill the middle of the row: median runs the full row behind them, mean guide dotted
            shapes.append(dict(type="line", x0=xs(mean), x1=xs(mean), y0=yc - mh, y1=yc + mh, line=dict(color=_rgba(c, 0.6), width=1, dash="dot"), layer="below"))
        latest = max(g["week"] for g in gs)
        hi_g = max(gs, key=lambda g: g["points"])
        lo_g = min(gs, key=lambda g: g["points"])
        order = sorted(gs, key=lambda g: g["points"])
        out_n = sum(1 for g in gs if g["points"] > hi)
        out_seen = 0
        for k, g in enumerate(order):
            dy = ((k % 3) - 1) * 7
            if g["points"] > hi and not logo_dots:
                dy = (out_seen - (out_n - 1) / 2) * (14 if out_n > 3 else 22)
                out_seen += 1
            if logo_dots:
                dy = lanes[(i, g["week"])] * lane_px
            x, y = xs(g["points"]), yc + dy
            tip = f"<b>{r['team']}</b> Wk {g['week']} vs {g['opp']}: {g['points']:.1f}" + (
                f"<br>that opponent usually: {g['exp']:.1f}" if g["exp"] is not None else "")
            extreme = logo_dots or g is hi_g or g is lo_g
            if extreme:
                r_x.append(x); r_y.append(y); r_c.append(c); r_t.append(tip)
                images.append(dict(source=logo_url(g["opp"]), xref="x", yref="y", x=x, y=y, sizex=img_px * px_x,
                                   sizey=img_px * px_y, xanchor="center", yanchor="middle", layer="above"))
                if g["week"] == latest:
                    s_x.append(x + logo_px * 0.42 * px_x); s_y.append(y - logo_px * 0.42 * px_y); s_c.append(c); s_t.append(tip + " (most recent)")
            elif g["week"] == latest:
                s_x.append(x); s_y.append(y); s_c.append(c); s_t.append(tip + " (most recent)")
            else:
                d_x.append(x); d_y.append(y); d_c.append(c); d_t.append(tip)
            if g["points"] > hi:
                if logo_dots:  # the true value, to the left of the logo (the break zone squeezes everything above the axis)
                    annos.append(dict(x=x - (logo_px / 2 + 3) * px_x, y=y, text=f"{g['points']:.1f}", showarrow=False, xanchor="right", font=dict(size=10, color="#555")))
                else:
                    annos.append(dict(x=x, y=y - (21 if extreme else 16), text=f"{g['points']:.1f}", showarrow=False, font=dict(size=10, color="#555")))
        mean_tip = f"<b>{r['team']}</b> mean {mean:.1f} · median {med:.1f} · middle half {q1:.1f}-{q3:.1f}"
        diamonds.append((xs(mean), yc + mh - 8 if logo_dots else yc, c, mean_tip))  # bottom edge when logos fill the row
        # Last / Next opponent logos at the right edge
        newest = max(g["week"] for rr in rows for g in rr["games"])
        last_g = max(gs, key=lambda g: g["week"])
        stale = last_g["week"] < newest
        cx_last, cx_next = (plot_w + 38) / plot_w, (plot_w + 98) / plot_w
        images.append(dict(source=logo_url(last_g["opp"]), xref="paper", yref="y", x=cx_last, y=yc - (4 if stale else 0), sizex=logo_px / plot_w,
                           sizey=logo_px * px_y, xanchor="center", yanchor="middle"))
        if stale:
            annos.append(dict(xref="paper", xanchor="center", x=cx_last, y=yc + 20, text=f"Wk {last_g['week']}", showarrow=False, font=dict(size=9, color="#555")))
        nx = nxt_games.get(r["team"])
        if nx:
            images.append(dict(source=logo_url(nx[0]), xref="paper", yref="y", x=cx_next, y=yc, sizex=logo_px / plot_w, sizey=logo_px * px_y,
                               xanchor="center", yanchor="middle"))
        else:
            annos.append(dict(xref="paper", xanchor="center", x=cx_next, y=yc, text="BYE", showarrow=False, font=dict(size=10, color="#555")))

    def add(x, y, color, tip, **marker):
        if x:
            fig.add_trace(go.Scatter(x=x, y=y, mode="markers", marker=dict(color=color, **marker), text=tip,
                                     hovertemplate="%{text}<extra></extra>", showlegend=False))

    add(d_x, d_y, d_c, d_t, size=7, line=dict(color="white", width=1))
    add(r_x, r_y, "white", r_t, size=logo_px, line=dict(color="#888", width=1))
    add(s_x, s_y, s_c, s_t, symbol="star", size=15, line=dict(color="white", width=1))
    # team-colored rings over the neutral ones
    fig.add_trace(go.Scatter(x=r_x, y=r_y, mode="markers", marker=dict(symbol="circle-open", size=logo_px, color=r_c, line=dict(width=2.5, color=r_c)),
                             hoverinfo="skip", showlegend=False))
    for dx_, dy_, dc_, dtip in diamonds:
        fig.add_trace(go.Scatter(x=[dx_], y=[dy_], mode="markers", marker=dict(symbol="diamond", size=12, color="white", line=dict(color=dc_, width=2.2)),
                                 hovertemplate="%{text}<extra></extra>", text=[dtip], showlegend=False))
    if league_avg is not None:
        shapes.append(dict(type="line", x0=league_avg, x1=league_avg, y0=0, y1=total, line=dict(color="#222", width=1.2, dash="dot")))
        annos.append(dict(x=league_avg, y=-40, text=f"League avg {league_avg:.1f}", showarrow=False, font=dict(size=11, color="#222")))
    if has_break:
        shapes.append(dict(type="rect", x0=hi + gap, x1=x_max, y0=0, y1=total, fillcolor="rgba(120,120,120,0.18)", line_width=0, layer="below"))
    annos += [dict(xref="paper", xanchor="center", x=(plot_w + 38) / plot_w, y=-40, text="<b>Last</b>", showarrow=False, font=dict(size=11)),
              dict(xref="paper", xanchor="center", x=(plot_w + 98) / plot_w, y=-40, text="<b>Next</b>", showarrow=False, font=dict(size=11))]
    fig.update_layout(
        title=dict(text=title or mode_label(mode, pos, window), x=0.01, font=dict(size=18)),
        width=width, height=height, margin=dict(l=l_m, r=r_m, t=t_m, b=b_m), plot_bgcolor="white", showlegend=False,
        shapes=shapes, annotations=annos, images=images, hovermode="closest",
        xaxis=dict(range=[lo, x_max], tickmode="array", tickvals=list(range(int(lo), int(hi) + 1, step)), showgrid=True, gridcolor="#e5e5e5",
                   zeroline=False, title="Fantasy points per game"),
        yaxis=dict(range=[total, -head_px], tickmode="array", tickvals=ycen,
                   ticktext=[f'<b><span style="color:{r["color"]}">{r["team"]}</span></b>' for r in rows], showgrid=False, zeroline=False),
    )
    return fig


# ---- Interactive chart 2: zoom in on a few teams (a logo on every game) ------
def zoom_figure(weekly: pl.DataFrame, sched: pl.DataFrame, pos: str, teams: list[str], mode: str = "defense",
                week: int | None = None, width: int = 1000, row_height: int = 330, window: int = 0):
    """One panel per team: points each week (team color) against what that week's opponent usually produces (gray
    dashed), with the opponent's logo on every game. The hollow logo past the last game is the upcoming opponent,
    drawn at what that opponent normally produces. Hover for the numbers. Needs plotly."""
    import plotly.graph_objects as go
    from plotly.subplots import make_subplots

    panels = [(t, team_games(weekly, t, pos, mode)) for t in teams]
    panels = [(t, g) for t, g in panels if g]
    if not panels:
        raise SystemExit(f"No {pos} data for {', '.join(teams)}.")
    n = len(panels)
    nxt_games = matchups_for_week(sched, week if week is not None else upcoming_week(sched))
    all_weeks = [g["week"] for _, gs in panels for g in gs]
    wk_lo, wk_hi = min(all_weeks), max(max(all_weeks), (week or upcoming_week(sched) or 0))
    vals = [g["points"] for _, gs in panels for g in gs] + [g["exp"] for _, gs in panels for g in gs if g["exp"] is not None]
    nxt_exp = {t: expected_vs(weekly, nxt_games[t][0], pos, mode) for t, _ in panels if t in nxt_games}
    vals += [v for v in nxt_exp.values() if v is not None]
    y_lo, y_hi = min(0, min(vals)), max(vals) * 1.12 + 2
    l_m, r_m = 60, 30
    plot_w = width - l_m - r_m
    plot_h = row_height - 90
    px_x = (wk_hi + 1.2 - (wk_lo - 0.8)) / plot_w
    px_y = (y_hi - y_lo) / plot_h
    logo = 34

    fig = make_subplots(rows=n, cols=1, shared_xaxes=False, vertical_spacing=min(0.12, 60 / (row_height * n)),
                        subplot_titles=[f"<b>{t}</b>" for t, _ in panels])
    for i, (t, gs) in enumerate(panels, start=1):
        c = team_line_color(t)
        fig.add_trace(go.Scatter(x=[g["week"] for g in gs], y=[g["points"] for g in gs], mode="lines", line=dict(color=c, width=2.5),
                                 hoverinfo="skip", showlegend=False), row=i, col=1)
        ex = [g for g in gs if g["exp"] is not None]
        fig.add_trace(go.Scatter(x=[g["week"] for g in ex], y=[g["exp"] for g in ex], mode="lines+markers",
                                 line=dict(color=AVG_LINE_COLOR, width=2, dash="dash"), marker=dict(symbol="square", size=6),
                                 name="What the opponent usually does (other games)", showlegend=(i == 1),
                                 hovertemplate="Wk %{x}: opponent usually %{y:.1f}<extra></extra>"), row=i, col=1)
        tips = [f"<b>{t}</b> Wk {g['week']} vs {g['opp']}: <b>{g['points']:.1f}</b>" + (
            f"<br>opponent usually {g['exp']:.1f} ({g['points'] - g['exp']:+.1f})" if g["exp"] is not None else "") for g in gs]
        fig.add_trace(go.Scatter(x=[g["week"] for g in gs], y=[g["points"] for g in gs], mode="markers", text=tips, hovertemplate="%{text}<extra></extra>",
                                 marker=dict(symbol="circle", size=logo, color="white", line=dict(color=c, width=2.5)), showlegend=False), row=i, col=1)
        for g in gs:
            fig.add_layout_image(dict(source=logo_url(g["opp"]), xref="x", yref="y", x=g["week"], y=g["points"], sizex=logo * 0.72 * px_x,
                                      sizey=logo * 0.72 * px_y, xanchor="center", yanchor="middle", layer="above"), row=i, col=1)
        nx = nxt_games.get(t)
        if nx and nxt_exp.get(t) is not None:
            nw = week if week is not None else upcoming_week(sched)
            fig.add_trace(go.Scatter(x=[nw], y=[nxt_exp[t]], mode="markers", text=[f"<b>{t}</b> Wk {nw} vs {nx[0]} (upcoming)<br>{nx[0]} normally: {nxt_exp[t]:.1f}"],
                                     hovertemplate="%{text}<extra></extra>", showlegend=False,
                                     marker=dict(symbol="circle", size=logo, color="rgba(255,255,255,0.6)", line=dict(color=c, width=1.5))), row=i, col=1)
            fig.add_layout_image(dict(source=logo_url(nx[0]), xref="x", yref="y", x=nw, y=nxt_exp[t], sizex=logo * 0.72 * px_x, sizey=logo * 0.72 * px_y,
                                      xanchor="center", yanchor="middle", layer="above", opacity=0.55), row=i, col=1)
        fig.update_xaxes(range=[wk_lo - 0.8, wk_hi + 1.2], tickmode="linear", dtick=1, showgrid=True, gridcolor="#eee", row=i, col=1,
                         title="Week" if i == n else None)
        fig.update_yaxes(range=[y_lo, y_hi], showgrid=True, gridcolor="#eee", zeroline=False, title="Fantasy points", row=i, col=1)
    fig.update_layout(title=dict(text=f"{mode_label(mode, pos, window)} - zoomed in (hollow logo = upcoming opponent, at what it usually produces)", x=0.01, font=dict(size=16)),
                      width=width, height=row_height * n + 60, margin=dict(l=l_m, r=r_m, t=80, b=50), plot_bgcolor="white",
                      legend=dict(orientation="h", y=1.0 + 30 / (row_height * n), x=0.01))
    return fig


# ---- HTML tables: your players, and the compare table -----------------------
def _logo_img(team: str | None, h: int = 20) -> str:
    return f'<img src="{logo_url(team)}" height="{h}" style="vertical-align:middle" alt="{team}"> ' if team else ""


def _mode_stats(weekly: pl.DataFrame, pos: str, mode: str) -> dict[str, dict]:
    """team -> avg, rank (1 = most points), diff (avg of points - what that opponent usually does), diff_rank
    for every team at the position in this view."""
    col = "team" if mode == "defense" else "opponent"
    out = {}
    for t in weekly.filter(pl.col("position") == pos)[col].unique().to_list():
        gs = team_games(weekly, t, pos, mode)
        diffs = [g["points"] - g["exp"] for g in gs if g["exp"] is not None]
        out[t] = {"avg": sum(g["points"] for g in gs) / len(gs), "diff": sum(diffs) / len(diffs) if diffs else None}
    for key, rk in (("avg", "rank"), ("diff", "diff_rank")):
        ranked = sorted((t for t in out if out[t][key] is not None), key=lambda t: out[t][key], reverse=True)
        for k, t in enumerate(ranked, start=1):
            out[t][rk] = k
    return out


def my_players_html(rows: list[dict], weekly: pl.DataFrame, week: int | None) -> str:
    """Your players and who they face: the opponent's defense rating at that position (+/- Rk 1 = softest)."""
    cache: dict[str, dict] = {}
    body = []
    for r in rows:
        pos = r["position"]
        st = cache.setdefault(pos, _mode_stats(weekly, pos, "defense"))
        if r["opponent"] is None:
            body.append(f"<tr><td class='team'>{r['name']}</td><td>{pos}</td><td>{_logo_img(r['team'])}{r['team']}</td><td colspan=5>BYE</td></tr>")
            continue
        s = st.get(r["opponent"], {})
        avg, diff = s.get("avg"), s.get("diff")
        fmt = lambda v, f: "-" if v is None else f.format(v)  # noqa: E731
        vals_avg = [v["avg"] for v in st.values()]
        vals_diff = [v["diff"] for v in st.values() if v["diff"] is not None]
        body.append(
            f"<tr><td class='team'>{r['name']}</td><td>{pos}</td><td>{_logo_img(r['team'])}{r['team']}</td>"
            f"<td>{'vs' if r['home'] else '@'} {_logo_img(r['opponent'])}{r['opponent']}</td>"
            f"<td{_heat(avg, min(vals_avg), max(vals_avg)) if vals_avg else ''}>{fmt(avg, '{:.1f}')}</td>"
            f"<td{_heat(diff, min(vals_diff), max(vals_diff), center=0.0) if vals_diff else ''}>{fmt(diff, '{:+.1f}')}</td>"
            f"<td>{fmt(s.get('rank'), '{:d}')}</td><td>{fmt(s.get('diff_rank'), '{:d}')}</td></tr>"
        )
    head = ("<tr><th>Player</th><th>Pos</th><th>Team</th><th>Wk " + (str(week) if week else "") + " game</th><th title='Fantasy points the opposing defense allows per game at the position'>Allows/G</th>"
            "<th title='Points allowed minus what those offenses usually score elsewhere'>+/-</th><th title='1 = most points allowed'>Rank</th>"
            "<th title='1 = softest matchup after adjusting for opponents'>+/- Rk</th></tr>")
    return _HTML_CSS + f'<div class="fpa-wrap"><h3>Your players this week</h3><table class="fpa-table"><thead>{head}</thead><tbody>{"".join(body)}</tbody></table></div>'


def compare_table_html(weekly: pl.DataFrame, sched: pl.DataFrame, pos: str, teams: list[str], mode: str = "defense",
                       week: int | None = None, mine: list[dict] | None = None, last: int = 3, window: int = 0) -> str:
    """Side-by-side numbers for a few teams at one position (the site's PA Compare table): this week's matchup
    (with your players in it), rank, average, median, last-N average, high, low, and +/-."""
    week = week if week is not None else upcoming_week(sched)
    games = matchups_for_week(sched, week)
    allst = _mode_stats(weekly, pos, mode)
    avgs = [v["avg"] for v in allst.values()]
    diffs = [v["diff"] for v in allst.values() if v["diff"] is not None]
    rows = []
    for t in teams:
        gs = team_games(weekly, t, pos, mode)
        if gs:
            rows.append((t, gs))
    rows.sort(key=lambda x: statistics.median(g["points"] for g in x[1]), reverse=True)
    body = []
    for t, gs in rows:
        pts = [g["points"] for g in gs]
        st = allst[t]
        opp, home = games.get(t, (None, None))
        who = ""
        if mine and opp:
            names = [p["name"] for p in mine if p["position"] == pos and ((mode == "defense" and p["opponent"] == t) or (mode == "offense" and p["team"] == t))]
            who = f" <span style='color:#555'>({', '.join(names)})</span>" if names else ""
        match = f"{'vs' if home else '@'} {_logo_img(opp)}{opp}{who}" if opp else "BYE"
        l_n = pts[-last:]
        d = st["diff"]
        exps = [g["exp"] for g in gs if g["exp"] is not None]
        opp_avg = f"{sum(exps) / len(exps):.1f}" if exps else "-"
        body.append(
            f"<tr><td class='team'>{_logo_img(t)}<b style='color:{team_line_color(t)}'>{t}</b></td><td>{match}</td><td>{st.get('rank', '-')}</td>"
            f"<td{_heat(st['avg'], min(avgs), max(avgs))}>{st['avg']:.1f}</td><td>{statistics.median(pts):.1f}</td><td>{sum(l_n) / len(l_n):.1f}</td>"
            f"<td>{max(pts):.1f}</td><td>{min(pts):.1f}</td><td>{opp_avg}</td>"
            f"<td{_heat(d, min(diffs), max(diffs), center=0.0) if (d is not None and diffs) else ''}>{'-' if d is None else f'{d:+.1f}'}</td><td>{st.get('diff_rank', '-')}</td></tr>"
        )
    who_col = "Defense" if mode == "defense" and pos != "DST" else "Offense" if mode == "defense" else "Team"
    head = (f"<tr><th>{who_col}</th><th>Wk {week} game</th><th title='1 = most points'>Rank</th><th>Avg</th><th>Med</th><th>L{last}</th>"
            "<th>High</th><th>Low</th><th title='What the opponents this team faced normally produce at the position, in their other games'>Opp avg</th><th title='Average of (points - what that opponent usually does)'>+/-</th><th title='1 = highest +/-'>+/- Rk</th></tr>")
    return _HTML_CSS + (f'<div class="fpa-wrap"><h3>{mode_label(mode, pos, window)}</h3><table class="fpa-table"><thead>{head}</thead>'
                        f'<tbody>{"".join(body)}</tbody></table></div>')


def weekly_grid_html(weekly: pl.DataFrame, pos: str, mode: str = "defense", teams: list[str] | None = None, window: int = 0) -> str:
    """Every team by every week (the site's PA by Week): points with the opponent's logo, shaded green (more) to
    red (fewer). Restrict to a few teams with `teams`."""
    col = "team" if mode == "defense" else "opponent"
    g = weekly.filter(pl.col("position") == pos)
    all_weeks = sorted(g["week"].unique().to_list())
    allv = g["points"].to_list()
    lo, hi = min(allv), max(allv)
    st = _mode_stats(weekly, pos, mode)
    order = sorted(st, key=lambda t: st[t]["avg"], reverse=True)
    if teams:
        order = [t for t in order if t in teams]
    body = []
    for t in order:
        by_wk = {x["week"]: x for x in team_games(weekly, t, pos, mode)}
        cells = []
        for w in all_weeks:
            x = by_wk.get(w)
            cells.append("<td></td>" if x is None else f"<td{_heat(x['points'], lo, hi)} title='Wk {w} vs {x['opp']}'>{x['points']:.1f}<br>{_logo_img(x['opp'], 14)}</td>")
        body.append(f"<tr><td class='team'><b style='color:{team_line_color(t)}'>{t}</b></td><td>{st[t]['avg']:.1f}</td>{''.join(cells)}</tr>")
    head = "<tr><th>Team</th><th>Avg</th>" + "".join(f"<th>{w}</th>" for w in all_weeks) + "</tr>"
    return _HTML_CSS + (f'<div class="fpa-wrap"><h3>{mode_label(mode, pos, window)}, by week</h3><table class="fpa-table"><thead>{head}</thead>'
                        f'<tbody>{"".join(body)}</tbody></table></div>')


def views_document(weekly, sched, positions, mine_rows, sections, week, zoom_spec=None, logo_dots: bool = True, window: int = 0) -> str:
    """One self-contained HTML page: your players, then for each view in `sections` (see build_sections) and position
    the distribution chart with the compare table beneath it, and a zoomed-in view for up to five teams. A section with
    no focus charts every team. `zoom_spec` = (teams, position) adds a zoom. `window` = N limits the distribution chart and
    the compare table under it to each team's last N games (0 = the whole season); the zoom stays on the season."""
    parts = ["<!doctype html><meta charset='utf-8'><title>Fantasy points allowed - this week</title><body style='background:#fff;font-family:system-ui,sans-serif'>"]
    first = [True]

    def fig_html(fig):
        html = fig.to_html(full_html=False, include_plotlyjs="cdn" if first[0] else False)
        first[0] = False
        return html

    if mine_rows:
        parts.append(my_players_html(mine_rows, weekly, week))
    have = set(weekly["position"].unique().to_list())
    for sec in sections:
        mode, focus = sec["mode"], sec["focus"]
        wk = limit_weekly(weekly, window, mode)
        for pos in positions:
            if pos not in have:
                continue
            teams = focus.get(pos) if focus else all_teams(wk, pos, mode)
            if not teams:
                continue
            parts.append(fig_html(distribution_figure(wk, sched, pos, teams, mode, week, logo_dots=logo_dots, window=window)))
            if focus:  # like the site: the numbers (and your players) sit right under the chart; skipped for all 32 teams
                parts.append(compare_table_html(wk, sched, pos, teams, mode, week, mine_rows or None, window=window))
            if focus and len(teams) <= 5:
                parts.append(fig_html(zoom_figure(weekly, sched, pos, teams, mode, week)))
    if zoom_spec:
        zt, zp = zoom_spec
        parts.append(fig_html(zoom_figure(weekly, sched, zp, zt, sections[0]["mode"], week)))
    return "".join(parts)


def default_season() -> int:
    today = date.today()
    return today.year if today.month >= 9 else today.year - 1  # Jan-Aug: the season that just finished


def resolve_scoring(ppr: float, league_id: int | None, season: int, overrides: dict[str, float]) -> list[dict]:
    items = fetch_league_items(league_id, season) if league_id else espn_default_items(ppr)
    return apply_overrides(items, overrides)


def main() -> int:
    ap = argparse.ArgumentParser(description="Fantasy points allowed by position, from nflverse data.")
    ap.add_argument("--season", type=int, default=default_season())
    ap.add_argument("--ppr", type=float, default=0.5, choices=[0.0, 0.5, 1.0],
                    help="ESPN default template: 0 (standard), 0.5 (half PPR, default) or 1 (full PPR)")
    ap.add_argument("--league-id", type=int, help="use this PUBLIC ESPN league's exact scoring (overrides --ppr); the number after leagueId= in your league's fantasy.espn.com address")
    ap.add_argument("--set", action="append", default=[], metavar="ITEM=POINTS",
                    help="override a scoring item by ESPN abbreviation, e.g. --set PY=0.05 --set REC=1 (repeatable)")
    ap.add_argument("--positions", default=",".join(POSITIONS), help=f"comma list from {','.join(POSITIONS)}")
    ap.add_argument("--last", type=int, metavar="N", help="also show each team's average over its last N games")
    ap.add_argument("--chart", metavar="TEAM:POS", help="save a weekly chart of points ALLOWED by a defense, e.g. DET:WR (needs matplotlib)")
    ap.add_argument("--chart-offense", metavar="TEAM:POS",
                    help="save a weekly chart of what a team's position group SCORED vs. what each opponent usually allows, e.g. DET:WR")
    ap.add_argument("--out", metavar="DIR", help="write fpa_summary.csv / fpa_weekly.csv (and the chart) here")
    ap.add_argument("--playoff-weeks", metavar="A-B", help="your fantasy playoff weeks, e.g. 15-17 (default: from --league-id, else 15-17)")
    ap.add_argument("--schedule-metric", choices=["diff", "raw"], default="diff",
                    help="schedule-strength tables: average opponent +/- (default) or raw FPA/G")
    ap.add_argument("--html", metavar="FILE", help="write a sortable, color-coded HTML report of the tables (open it in a browser)")
    ap.add_argument("--my-players", metavar="NAMES", help="your players, separated by commas or semicolons (a defense is e.g. 'Eagles D/ST'); "
                    "narrows the views to the teams they face this week")
    ap.add_argument("--players-file", metavar="FILE", help="text file with your players, one per line")
    ap.add_argument("--roster-team", type=int, metavar="ID", help="read your players from this team id of the PUBLIC --league-id: the number after teamId= in your team's fantasy.espn.com address (use 0 to list the teams)")
    ap.add_argument("--view", choices=["defense", "offense"], default="defense",
                    help="views from the defense side (points allowed to the opposing players, default) or the offense side (points your players' team scores)")
    ap.add_argument("--focus", metavar="TEAMS", help="extra teams to add to every position's views, e.g. SF,DET (read as defenses in the defense view, offenses in the offense view)")
    ap.add_argument("--focus-defense", metavar="TEAMS", help="extra DEFENSES by name, e.g. PHI,DAL (in the offense view each becomes the offense it faces this week)")
    ap.add_argument("--focus-offense", metavar="TEAMS", help="extra OFFENSES by name (teams your players are on), e.g. SF,DET: in the defense view each becomes the defense it faces this week")
    ap.add_argument("--only-last-games", type=int, default=0, metavar="N",
                    help="distribution chart + compare table: use only each team's last N games (games, not weeks, so a bye doesn't shorten anyone's window); default the whole season")
    ap.add_argument("--zoom", metavar="TEAMS:POS", help="add a zoomed-in chart with every opponent's logo, e.g. DET,SF:WR")
    ap.add_argument("--logos", choices=["all", "extremes"], default="all",
                    help="distribution chart: a logo on every game (default) or only on each team's best and worst game")
    ap.add_argument("--views-html", metavar="FILE", help="write the interactive page (your players, compare tables, distribution + zoom charts); needs plotly")
    ap.add_argument("--partial-weeks", action="store_true",
                    help="also include a week that is still in progress (default: only weeks where every game is final)")
    ap.add_argument("--show-scoring", action="store_true", help="print the scoring in use and exit")
    a = ap.parse_args()

    positions = [p.strip().upper() for p in a.positions.split(",") if p.strip()]
    bad = [p for p in positions if p not in POSITIONS]
    if bad:
        ap.error(f"unsupported position(s): {', '.join(bad)} (choose from {', '.join(POSITIONS)})")
    overrides = {}
    for s in a.set:
        name, _, val = s.partition("=")
        try:
            overrides[name.strip().upper()] = float(val)
        except ValueError:
            ap.error(f"--set expects ITEM=NUMBER, got {s!r}")

    items = resolve_scoring(a.ppr, a.league_id, a.season, overrides)
    positions = drop_unscored_positions(items, positions)
    if not positions:
        print("Nothing to show: none of the requested positions are scored.", file=sys.stderr)
        return 1
    source = f"ESPN league {a.league_id}" if a.league_id else {0.0: "ESPN default, standard", 0.5: "ESPN default, half PPR", 1.0: "ESPN default, full PPR"}[a.ppr]
    print(f"Scoring: {source}" + (f" + overrides {overrides}" if overrides else ""))
    if a.show_scoring:
        print("\n".join(describe_scoring(items)))
        return 0

    print(f"Loading {a.season} stats from nflverse...", file=sys.stderr)
    try:
        players, teams, sched = load_frames(a.season, not a.partial_weeks)
    except Exception as exc:  # network trouble, or that season isn't published yet
        print(f"Could not load {a.season} data: {exc}", file=sys.stderr)
        return 1
    chart_specs = []
    for flag, spec, fn in (("--chart", a.chart, plot_team_position), ("--chart-offense", a.chart_offense, plot_offense_position)):
        if spec:
            team, _, pos = spec.partition(":")
            if pos.upper() not in POSITIONS:
                ap.error(f"{flag} expects TEAM:POS with POS one of {', '.join(POSITIONS)}")
            chart_specs.append((team.upper(), pos.upper(), fn, "scored" if fn is plot_offense_position else "allowed"))
    extra = {pos for _, pos, *_ in chart_specs if pos not in positions}
    points = collect_points(items, sorted(set(positions) | extra), players, teams, sched)
    if points.is_empty():
        print(f"No regular-season data for {a.season} yet.", file=sys.stderr)
        return 1
    weekly, summary = build_tables(points, a.last)
    weeks = sorted(weekly["week"].unique().to_list())
    print(f"{a.season} regular season, weeks {weeks[0]}-{weeks[-1]}.")
    for pos in positions:
        print_table(summary, pos, a.last)

    reg_end, playoff_end = resolve_playoff_weeks(a.playoff_weeks, a.league_id, a.season)
    sched_df = schedule_strength(summary, sched, reg_end, playoff_end)
    if a.html:
        Path(a.html).write_text(
            "<!doctype html><meta charset='utf-8'><title>Fantasy points allowed</title><body style='background:#fff'>"
            + html_report(summary, positions, a.last)
            + schedule_html(sched_df, a.schedule_metric, reg_end, playoff_end, positions),
            encoding="utf-8",
        )
        print(f"\nWrote {a.html} - open it in a browser")
    if a.views_html:
        names: list[str] = []
        if a.my_players:
            names += parse_player_list(a.my_players)
        if a.players_file:
            names += parse_player_list(Path(a.players_file).read_text(encoding="utf-8"))
        if a.roster_team is not None:
            if not a.league_id:
                ap.error("--roster-team needs --league-id")
            got, tname = fetch_espn_roster(a.league_id, a.season, a.roster_team or None)
            print(f"Read {len(got)} players from '{tname}'.")
            names += got
        mine, problems = match_players(names, a.season) if names else ([], [])
        for p in problems:
            print("  note:", p)
        week = upcoming_week(sched)
        split = lambda txt: [t.strip().upper() for t in (txt or "").split(",") if t.strip()]  # noqa: E731
        rows = my_matchups(mine, sched, week) if mine else []
        sections = build_sections(mine, sched, week, a.view,
                                  split(a.focus_defense) + (split(a.focus) if a.view == "defense" else []),
                                  split(a.focus_offense) + (split(a.focus) if a.view == "offense" else []), positions)
        for note in sections[0]["notes"]:
            print("  note:", note)
        zoom = None
        if a.zoom:
            zt, _, zp = a.zoom.partition(":")
            zoom = ([t.strip().upper() for t in zt.split(",") if t.strip()], zp.strip().upper())
            if zp.strip().upper() not in POSITIONS:
                ap.error(f"--zoom expects TEAMS:POS with POS one of {', '.join(POSITIONS)}")
        try:
            Path(a.views_html).write_text(views_document(weekly, sched, positions, rows, sections, week, zoom, a.logos == "all", a.only_last_games), encoding="utf-8")
        except ImportError:
            print("The interactive page needs plotly: pip install plotly", file=sys.stderr)
            return 1
        print(f"\nWrote {a.views_html} - open it in a browser (it loads team logos, so it needs internet)")
    out = Path(a.out) if a.out else None
    if out:
        out.mkdir(parents=True, exist_ok=True)
        summary.sort(["position", "rank"]).write_csv(out / "fpa_summary.csv")
        weekly.write_csv(out / "fpa_weekly.csv")
        sched_df.sort(["period", "position", "rank_diff"]).write_csv(out / "fpa_schedule.csv")
        print(f"\nWrote {out / 'fpa_summary.csv'}, {out / 'fpa_weekly.csv'} and {out / 'fpa_schedule.csv'}")
    for team, pos, fn, kind in chart_specs:
        path = str((out or Path(".")) / f"fpa_{team}_{pos}_{kind}.png")
        try:
            fn(weekly, team, pos, path)
            print(f"Wrote {path}")
        except ImportError:
            print("Charts need matplotlib: pip install matplotlib", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
