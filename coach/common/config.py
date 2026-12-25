"""Where the user's own data lives, and the settings that differ between people.

Personal data is kept outside the sources, in ~/Library/Application Support/ChessCoach, so every copy of the
repository (each git worktree) sees the same games, chats and Lichess login:
  config.toml   settings (a copy of config.example.toml)
  app/          the app's own state: Lichess login, chats, diagrams, puzzle progress, window settings; the
                repertoire with its chapters, the Lichess opening explorer's answers (explorer.json) and the
                checks of lines to learn (linechecks.json)
  lichess/      games.ndjson and profile.json (scripts/fetch_games.py); games.ndjson holds the chess.com games
                too, turned into the same shape (coach/games/chesscom.py)
  chesscom/     stats.json — the chess.com ratings, when chesscom_user is set
  analysis/     moves.jsonl (scripts/analyze.py)
  puzzles.json  puzzles from the user's mistakes (scripts/make_puzzles.py)
  maia/         the Maia net that rates how hard each puzzle is (scripts/fetch_maia.sh, coach/puzzles/maia.py)
  tls/          the https certificate for the iPad (coach/entry/lan.py), if set up
COACH_HOME moves all of it; COACH_DATA moves only app/ (a test server with its own state and the real games).

Every key of config.toml is optional and empty by default:
  lichess_user — whose games to download and analyse; empty = the account signed in to Lichess in the app
  chesscom_user — the player's chess.com nick: their games there are downloaded and analysed too; empty = none
  stockfish    — path to Stockfish; empty = found on PATH or in Homebrew's usual places
  lc0          — path to lc0, which runs Maia; empty = found on PATH or in Homebrew's usual places
  about        — a note about the player for Claude in the chat

Kept free of heavy imports: scripts/*.py import it too.
"""

import json
import os
import shutil
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
HOME = Path(os.environ.get("COACH_HOME") or "~/Library/Application Support/ChessCoach").expanduser()
DATA = Path(os.environ.get("COACH_DATA") or HOME / "app")
FILE = HOME / "config.toml"
GAMES = HOME / "lichess" / "games.ndjson"
PROFILE = HOME / "lichess" / "profile.json"
CHESSCOM_STATS = HOME / "chesscom" / "stats.json"
CHESSCOM = "chesscom"  # the `site` of a stored chess.com game; Lichess games have none
MOVES = HOME / "analysis" / "moves.jsonl"
PUZZLES = HOME / "puzzles.json"
MAIA = HOME / "maia"
NO_USER = (
    "Не знаю, чьи партии брать: войди в Lichess в приложении (вкладка «Игра») "
    "или впиши свой ник в lichess_user (или chesscom_user для chess.com) в config.toml."
)


def load() -> dict:
    try:
        return tomllib.loads(FILE.read_text())
    except FileNotFoundError:
        return {}


def _get(key: str) -> str:
    return str(load().get(key) or "").strip()


def lichess_user() -> str:
    """Lichess id (lowercase) of the player: config.toml, else the app's Lichess login, else ""."""
    user = _get("lichess_user")
    if not user:
        try:  # the login coach/games/lichess.py keeps; read directly, so scripts need no app imports
            user = json.loads((DATA / "lichess.json").read_text()).get("user") or ""
        except OSError, ValueError:
            user = ""
    return user.strip().lower()


def has_user() -> bool:
    """Whose games to take is known: a Lichess account or a chess.com nick."""
    return bool(lichess_user() or chesscom_user())


def chesscom_user() -> str:
    """The player's chess.com nick (lowercase), "" when not set."""
    return _get("chesscom_user").lower()


def is_chesscom(gid: str) -> bool:
    """A chess.com game's id: cc_<number> (live) or ccd_<number> (daily). Lichess ids never have "_"."""
    return gid.startswith(("cc_", "ccd_"))


def game_url(gid: str, color: str = "white", ply: int | None = None) -> str:
    """The game on its site; `ply` (Lichess only) = the position after that many plies."""
    if is_chesscom(gid):
        kind, num = gid.split("_", 1)
        return f"https://www.chess.com/game/{'daily' if kind == 'ccd' else 'live'}/{num}"
    return f"https://lichess.org/{gid}/{color}" + (f"#{ply}" if ply is not None else "")


def user_color(game: dict) -> str | None:
    """The user's side in a stored game: "white", "black", or None when neither side is the user's account
    (on chess.com — chesscom_user, on Lichess — lichess_user or the app's Lichess login)."""
    me = chesscom_user() if game.get("site") == CHESSCOM else lichess_user()
    if not me:
        return None
    for color in ("white", "black"):
        if (((game.get("players") or {}).get(color) or {}).get("user") or {}).get("id", "").lower() == me:
            return color
    return None


def _binary(name: str) -> str:
    """config.toml, else PATH, else Homebrew's places (the app started from Finder has a short PATH); "" = none."""
    if path := _get(name):
        return os.path.expanduser(path)
    for path in (shutil.which(name), f"/opt/homebrew/bin/{name}", f"/usr/local/bin/{name}"):
        if path and os.path.exists(path):
            return path
    return ""


def stockfish() -> str:
    """Path to the Stockfish binary."""
    return _binary("stockfish") or "stockfish"


def lc0() -> str:
    """Path to lc0 (runs Maia, coach/puzzles/maia.py); "" when it is not installed."""
    return _binary("lc0")


def about() -> str:
    return _get("about")
