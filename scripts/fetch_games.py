"""Download the user's new games into lichess/games.ndjson of the data folder: from Lichess (public API, no token)
the games played since the newest stored Lichess game, from chess.com (when chesscom_user is set in config.toml)
those of the months since the newest stored chess.com game, in the same shape (coach/games/chesscom.py).
Refreshes the profiles too.

Output: appends to lichess/games.ndjson, rewrites lichess/profile.json and chesscom/stats.json
(data folder: coach/common/config.py).
"""

import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from coach.common.config import CHESSCOM, GAMES, NO_USER, PROFILE, chesscom_user, lichess_user
from coach.games import chesscom

USER = lichess_user()
CC_USER = chesscom_user()
if not USER and not CC_USER:
    sys.exit(NO_USER)
API = "https://lichess.org/api"
HEADERS = {"User-Agent": "chess-coach-local/0.1"}


def get(url: str, accept: str) -> bytes:
    req = urllib.request.Request(url, headers={**HEADERS, "Accept": accept})
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.read()


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def fetch_lichess(known: dict[str, int]) -> list[dict]:
    """Lichess games newer than the newest stored one (`known`: id -> createdAt of the stored Lichess games)."""
    since = max(known.values()) + 1 if known else 0
    log(f"Lichess: {len(known)} games known; fetching since {since}")
    url = (f"{API}/games/user/{USER}?since={since}&moves=true&opening=true&evals=true"
           "&clocks=true&accuracy=true&pgnInJson=true")
    new = [json.loads(l) for l in get(url, "application/x-ndjson").decode().splitlines() if l.strip()]
    PROFILE.write_bytes(get(f"{API}/user/{USER}", "application/json"))
    return [g for g in new if g["id"] not in known]


def main():
    lichess, cc = {}, {}
    if GAMES.exists():
        for line in GAMES.open():
            g = json.loads(line)
            if g.get("site") == CHESSCOM:
                cc[g["id"]] = g.get("lastMoveAt") or g["createdAt"]
            else:
                lichess[g["id"]] = g["createdAt"]
    new, notes, error = [], [], ""
    if USER:
        got = fetch_lichess(lichess)
        new += got
        rapid = json.loads(PROFILE.read_text()).get("perfs", {}).get("rapid", {})
        rated = sum(1 for g in got if g.get("rated") and g.get("variant") == "standard")
        notes.append(f"Lichess {len(got)} new ({rated} rated standard), rapid rating {rapid.get('rating')}")
    if CC_USER:
        log(f"chess.com: {len(cc)} games known")
        try:  # a chess.com failure must not lose the Lichess games fetched above
            got = chesscom.fetch(CC_USER, cc, log=log)
        except urllib.error.HTTPError as e:
            got = []
            error = (f"На chess.com нет игрока «{CC_USER}» — проверь chesscom_user в config.toml." if e.code == 404
                     else f"chess.com не ответил: HTTP {e.code}.")
        except (urllib.error.URLError, TimeoutError) as e:
            got = []
            error = f"Нет связи с chess.com: {e}."
        if not error:
            ratings = chesscom.ratings(chesscom.save_stats(CC_USER))
            rated = sum(1 for g in got if g.get("rated") and g.get("variant") == "standard")
            notes.append(f"chess.com {len(got)} new ({rated} rated standard)"
                         + (", ratings " + ", ".join(f"{k} {v}" for k, v in ratings.items()) if ratings else ""))
        new += got
    GAMES.parent.mkdir(parents=True, exist_ok=True)
    with GAMES.open("a") as f:
        for g in sorted(new, key=lambda g: g["createdAt"]):
            f.write(json.dumps(g, ensure_ascii=False) + "\n")
    if error and not USER:
        sys.exit(error)
    if error:  # the Lichess games are in: the update pipeline goes on to analyse them
        print(f"⚠ {error}")
    print("done: " + "; ".join(notes))


if __name__ == "__main__":
    main()
