"""The player's chess.com games, stored with the Lichess games and in the same shape, so the analysis,
puzzles, reviews and the repertoire take them as they are.

chess.com's Published-Data API (https://api.chess.com/pub, read-only, no login) gives a player's games month by
month: /player/<nick>/games/archives lists the months, each month is one JSON with every game and its PGN.
Requests go one after another — the API refuses parallel ones (HTTP 429).

A stored chess.com game, as a Lichess export would have it:
  id         cc_<number> (live) / ccd_<number> (daily); Lichess ids never contain "_"
  site       "chesscom" (Lichess games have no `site`)
  url        the game on chess.com
  createdAt  start, ms (the PGN's UTCDate + StartTime; the end for games without them); lastMoveAt = the end
  rated, variant (standard / chess960 / fromPosition + initialFen), speed and perf (bullet / blitz / rapid /
  correspondence), clock {initial, increment, totalTime} in seconds, status and winner as on Lichess,
  players {white, black: {user: {id, name}, rating}}, moves (SAN), clocks (centiseconds left after each ply),
  opening {eco, name, ply} from the Lichess opening table (coach/openings/openings.py), pgn, accuracies (when chess.com
  reviewed it)
Kept free of the app's heavy imports: scripts/fetch_games.py imports it.
"""

import datetime
import io
import json
import urllib.error
import urllib.request

import chess
import chess.pgn

from ..common import config
from ..openings import openings

API = "https://api.chess.com/pub"
HEADERS = {"User-Agent": "chess-coach-local/0.1", "Accept": "application/json"}
SPEED = {"daily": "correspondence"}  # chess.com time classes that Lichess names differently
VARIANT = {"chess": "standard"}
# the loser's chess.com result -> Lichess status
STATUS = {"checkmated": "mate", "resigned": "resign", "timeout": "outoftime", "abandoned": "timeout",
          "stalemate": "stalemate", "agreed": "draw", "repetition": "draw", "insufficient": "draw",
          "50move": "draw", "timevsinsufficient": "draw"}


def get(url: str) -> dict:
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read())


def game_id(url: str) -> str | None:
    """https://www.chess.com/game/live/123 -> cc_123, …/game/daily/123 -> ccd_123."""
    parts = url.rstrip("/").split("/")
    if len(parts) < 2 or not parts[-1].isdigit() or parts[-2] not in ("live", "daily"):
        return None
    return f"{'ccd' if parts[-2] == 'daily' else 'cc'}_{parts[-1]}"


def _start_ms(h: chess.pgn.Headers, end_ms: int) -> int:
    try:
        t = datetime.datetime.strptime(f"{h['UTCDate']} {h['StartTime']}", "%Y.%m.%d %H:%M:%S")
        return int(t.replace(tzinfo=datetime.UTC).timestamp() * 1000)
    except KeyError, ValueError:
        return end_ms


def _clock(tc: str) -> dict | None:
    """"600+5" -> {initial: 600, increment: 5, totalTime: 800}; daily "1/86400" -> None."""
    if "/" in tc or not tc:
        return None
    try:
        base, _, inc = tc.partition("+")
        initial, increment = int(base), int(inc or 0)
    except ValueError:
        return None
    return {"initial": initial, "increment": increment, "totalTime": initial + 40 * increment}


def _opening(start: chess.Board, moves: list[chess.Move]) -> dict | None:
    """The deepest named line of the Lichess table along the game: {eco, name, ply}."""
    if start.fen() != chess.STARTING_FEN:
        return None
    b, best = start.copy(), None
    for ply, mv in enumerate(moves[:40], 1):
        b.push(mv)
        if (hit := openings.name_at(b)) is not None:
            best = {"eco": hit[0], "name": hit[1], "ply": ply}
    return best


def convert(g: dict) -> dict | None:
    """One game of a chess.com monthly archive -> a stored game (see the module doc); None when unreadable."""
    gid = game_id(g.get("url") or "")
    pgn = chess.pgn.read_game(io.StringIO(g.get("pgn") or ""))
    if gid is None or pgn is None or pgn.errors:
        return None
    rules = g.get("rules") or "chess"
    variant = VARIANT.get(rules, rules)
    start = pgn.board()
    setup = start.fen() != chess.STARTING_FEN
    if variant == "standard" and setup:
        variant = "fromPosition"
    sans, clocks, moves = [], [], []
    b = start.copy()
    for node in pgn.mainline():
        sans.append(b.san(node.move))
        moves.append(node.move)
        b.push(node.move)
        if (left := node.clock()) is not None:
            clocks.append(round(left * 100))
    end_ms = int(g.get("end_time") or 0) * 1000
    players, winner, status = {}, None, "unknownFinish"
    for color in ("white", "black"):
        p = g.get(color) or {}
        name = p.get("username") or "?"
        players[color] = {"user": {"name": name, "id": name.lower()}, "rating": p.get("rating")}
        if p.get("result") == "win":
            winner = color
    for color in ("white", "black"):  # the loser's result, or either side's in a draw
        if (res := (g.get(color) or {}).get("result")) in STATUS:
            status = STATUS[res]
            break
    tclass = g.get("time_class") or ""
    speed = SPEED.get(tclass, tclass)
    out = {
        "id": gid, "site": config.CHESSCOM, "url": g["url"], "rated": bool(g.get("rated")), "variant": variant,
        "speed": speed, "perf": speed, "createdAt": _start_ms(pgn.headers, end_ms), "lastMoveAt": end_ms,
        "status": status, "players": players, "moves": " ".join(sans), "pgn": g.get("pgn") or "",
    }
    if winner:
        out["winner"] = winner
    if clock := _clock(g.get("time_control") or ""):
        out["clock"] = clock
    if clocks and len(clocks) == len(sans):
        out["clocks"] = clocks
    if setup:
        out["initialFen"] = start.fen()
    if opening := _opening(start, moves):
        out["opening"] = opening
    if g.get("accuracies"):
        out["accuracies"] = g["accuracies"]
    return out


def _month(url: str) -> str:
    """…/games/2024/01 -> "2024/01"."""
    return "/".join(url.rstrip("/").split("/")[-2:])


def fetch(user: str, known: dict[str, int], log=print) -> list[dict]:
    """The user's chess.com games not yet in `known` (id -> lastMoveAt of the stored chess.com games).
    Only the months from the newest stored game on are downloaded (all of them the first time)."""
    newest = max(known.values(), default=0)
    since = datetime.datetime.fromtimestamp(newest / 1000, datetime.UTC).strftime("%Y/%m") if newest else ""
    months = [u for u in get(f"{API}/player/{user}/games/archives").get("archives", []) if _month(u) >= since]
    log(f"chess.com: {len(months)} months to look through")
    new, bad = [], 0
    for url in months:
        for g in get(url).get("games", []):
            gid = game_id(g.get("url") or "")
            if gid is None or gid in known:
                continue
            if (stored := convert(g)) is None:
                bad += 1
                continue
            known[gid] = stored["lastMoveAt"]
            new.append(stored)
    if bad:
        log(f"chess.com: {bad} games could not be read and were skipped")
    return new


def save_stats(user: str) -> dict:
    """The player's chess.com ratings (/player/<nick>/stats) into chesscom/stats.json; {} when unavailable."""
    try:
        stats = get(f"{API}/player/{user}/stats")
    except urllib.error.URLError, ValueError:
        return {}
    stats["username"] = user
    config.CHESSCOM_STATS.parent.mkdir(parents=True, exist_ok=True)
    config.CHESSCOM_STATS.write_text(json.dumps(stats, ensure_ascii=False))
    return stats


def ratings(stats: dict) -> dict[str, int]:
    """{"bullet": …, "blitz": …, "rapid": 1200, "daily": …} — the current ratings that exist."""
    out = {}
    for key, name in (("chess_bullet", "bullet"), ("chess_blitz", "blitz"), ("chess_rapid", "rapid"), ("chess_daily", "daily")):
        if r := ((stats.get(key) or {}).get("last") or {}).get("rating"):
            out[name] = r
    return out
