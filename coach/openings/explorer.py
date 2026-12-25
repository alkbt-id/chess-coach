"""The Lichess opening explorer (explorer.lichess.ovh): which moves are played in a position and how they score —
in Lichess games of players around the user's rating («на твоём уровне») and in masters' games.

The explorer needs a Lichess login (the app's, coach/games/lichess.py); without one every call answers None.
Answers are cached in the data folder (explorer.json): an opening position's statistics change slowly.
"""

import asyncio
import time

import chess
import httpx

from ..board.board import DATA, load_json, save_json
from ..common import config
from ..games import lichess

URL = "https://explorer.lichess.ovh"
CACHE_FILE = DATA / "explorer.json"
TTL = 30 * 86400
BUCKETS = (0, 1000, 1200, 1400, 1600, 1800, 2000, 2200, 2500)
SPEEDS = "blitz,rapid"

_cache: dict | None = None
_lock = asyncio.Lock()
_pause_until = 0.0


class ExplorerError(Exception):
    pass


def rating() -> int:
    """The user's Lichess rapid rating (else blitz), 1500 when unknown."""
    perfs = (load_json(config.PROFILE, {}).get("perfs") or {})
    for k in ("rapid", "blitz"):
        p = perfs.get(k) or {}
        if p.get("games") and p.get("rating"):
            return int(p["rating"])
    return 1500


def level() -> tuple[str, str]:
    """The explorer's rating buckets around the user's rating ("1200,1400") and how it reads in Russian."""
    r = rating()
    lo = max(b for b in BUCKETS if b <= r)
    hi = next((b for b in BUCKETS if b > lo), lo)
    top = next((b for b in BUCKETS if b > hi), None)
    return f"{lo},{hi}", f"{lo}–{(top - 1) if top else '…'}"


def _load() -> dict:
    global _cache
    c = _cache if _cache is not None else load_json(CACHE_FILE, {})
    _cache = c
    return c


def _save() -> None:
    c = _load()
    if len(c) > 5000:  # the oldest go
        for k in sorted(c, key=lambda k: c[k].get("t", 0))[: len(c) - 4000]:
            c.pop(k)
    save_json(CACHE_FILE, c)


def _key(fen: str) -> str:
    return " ".join(fen.split()[:4])


async def position(fen: str, db: str = "lichess") -> dict | None:
    """{total, opening, moves: [{uci, san, games, share, score}]} for the side to move (share and score in %),
    most played first; None without a Lichess login. Raises ExplorerError when Lichess does not answer."""
    global _pause_until
    headers = lichess.auth_headers()
    if not headers:
        return None
    ratings, _ = level()
    key = f"{db}|{ratings if db == 'lichess' else ''}|{_key(fen)}"
    async with _lock:
        hit = _load().get(key)
        if hit and time.time() - hit.get("t", 0) < TTL:
            return hit["d"]
        if time.time() < _pause_until:
            raise ExplorerError("база Lichess просит подождать минуту (слишком много запросов)")
        params = {"fen": fen, "moves": 12, "topGames": 0, "recentGames": 0}
        if db == "lichess":
            params.update(variant="standard", speeds=SPEEDS, ratings=ratings)
        try:
            async with httpx.AsyncClient(timeout=20) as c:
                r = await c.get(f"{URL}/{db}", params=params, headers=headers)
        except httpx.HTTPError as e:
            raise ExplorerError(f"нет связи с базой Lichess ({type(e).__name__})") from e
        if r.status_code == 429:
            _pause_until = time.time() + 60
            raise ExplorerError("база Lichess просит подождать минуту (слишком много запросов)")
        if r.status_code == 401:
            raise ExplorerError("база Lichess не принимает вход в Lichess — войди заново в Настройках")
        if r.status_code != 200:
            raise ExplorerError(f"база Lichess ответила {r.status_code}")
        d = r.json()
        board = chess.Board(fen)
        white = board.turn == chess.WHITE
        total = d.get("white", 0) + d.get("draws", 0) + d.get("black", 0)
        moves = []
        for m in d.get("moves") or []:
            n = m.get("white", 0) + m.get("draws", 0) + m.get("black", 0)
            if not n:
                continue
            won = m.get("white", 0) if white else m.get("black", 0)
            moves.append({"uci": m["uci"], "san": m["san"], "games": n, "share": round(100 * n / total, 1) if total else 0,
                          "score": round(100 * (won + m.get("draws", 0) / 2) / n)})
        out = {"total": total, "opening": (d.get("opening") or {}).get("name"), "moves": moves}
        _load()[key] = {"t": time.time(), "d": out}
        _save()
        await asyncio.sleep(0.15)  # a gentle pace for a run of positions
        return out
