"""Stockfish-backed advice: top moves, threats and move ratings."""
import math
import os
import shutil
import chess
import chess.engine
import logging

logging.getLogger("chess.engine").setLevel(logging.ERROR)

MATE = 10000
PLACES = ["/opt/homebrew/bin/stockfish", "/usr/local/bin/stockfish", "/usr/games/stockfish"]


def find_stockfish():
    path = shutil.which("stockfish")
    if path:
        return path
    for p in PLACES:
        if os.path.exists(p):
            return p
    return None


def cp(score):
    """Centipawns from a PovScore; mates count as +/-10000."""
    return score.score(mate_score=MATE)


def fmt(score):
    if score.is_mate():
        m = score.mate()
        return "#" if m == 0 else (f"M{m}" if m > 0 else f"-M{-m}")
    return f"{score.score() / 100:+.1f}"


def win_chances(info, color):
    """(win, draw, loss) in whole percent for `color`, using Lichess's
    formula for human games (Stockfish's own odds assume perfect play)."""
    score = info["score"].pov(color)
    if score.is_mate():
        return (100, 0, 0) if score.mate() > 0 else (0, 0, 100)
    win = round(50 + 50 * (2 / (1 + math.exp(-0.00368208 * score.score())) - 1))
    return win, 0, 100 - win


def classify(loss, was_best):
    if was_best or loss <= 10:
        return "Best"
    if loss < 50:
        return "Good"
    if loss < 100:
        return "Inaccuracy"
    if loss < 250:
        return "Mistake"
    return "Blunder"


class Coach:
    """Two Stockfish processes: a strong one that keeps thinking about your
    move, and a light one for quick checks (threats, rating your moves)."""

    def __init__(self, path=None):
        path = path or find_stockfish()
        if not path:
            raise FileNotFoundError("Stockfish not found. Install it with:  brew install stockfish")
        cores = os.cpu_count() or 2
        self.engine = self._open(path, max(1, cores - 2), 512)
        self.helper = self._open(path, 1, 64)
        self.last_wdl = None

    @staticmethod
    def _open(path, threads, hash_mb):
        e = chess.engine.SimpleEngine.popen_uci(path)
        try:
            e.configure({"Threads": threads, "Hash": hash_mb})
        except chess.engine.EngineError:
            pass
        return e

    def close(self):
        for e in (self.engine, self.helper):
            try:
                e.quit()
            except Exception:  # noqa: BLE001
                pass

    # ---- deep search on your move ---------------------------------------
    def start(self, board):
        """Start an open-ended search; read it with moves_from()."""
        return self.engine.analysis(board, multipv=3)

    @staticmethod
    def moves_from(board, infos):
        out = []
        for info in infos:
            pv, score = info.get("pv"), info.get("score")
            if not pv or score is None:
                continue
            b = board.copy(stack=False)
            sans = []
            for m in pv[:6]:
                if m not in b.legal_moves:
                    break
                sans.append(b.san(m))
                b.push(m)
            if not sans:
                continue
            out.append({"move": pv[0], "san": sans[0], "line": " ".join(sans[1:]),
                        "score": score.pov(board.turn), "depth": info.get("depth", 0),
                        "wdl": win_chances(info, board.turn)})
        return out

    def top_moves(self, board, seconds):
        infos = self.engine.analyse(board, chess.engine.Limit(time=seconds), multipv=3)
        return self.moves_from(board, infos)

    # ---- quick checks ---------------------------------------------------
    def evaluate(self, board, seconds, color):
        if board.is_checkmate():
            self.last_wdl = (0, 0, 100) if board.turn == color else (100, 0, 0)
            return chess.engine.PovScore(chess.engine.Mate(0), board.turn).pov(color)
        info = self.helper.analyse(board, chess.engine.Limit(time=seconds))
        self.last_wdl = win_chances(info, color)
        return info["score"].pov(color)

    def threat(self, board, seconds, my_score):
        """What would the bot do if it could move again right now?
        Returns (text, move) or (None, None)."""
        if board.is_check():
            return "You're in check.", None
        me = board.turn
        b = board.copy(stack=False)
        b.push(chess.Move.null())
        info = self.helper.analyse(b, chess.engine.Limit(time=seconds))
        pv = info.get("pv")
        if not pv:
            return None, None
        san = b.san(pv[0])
        after = info["score"].pov(me)
        if after.is_mate() and after.mate() < 0 and not (my_score.is_mate() and my_score.mate() < 0):
            return f"Threat: {san}, mate in {-after.mate()}", pv[0]
        if my_score.is_mate() and my_score.mate() > 0:
            return None, None          # you're mating: nothing else matters
        target = b.piece_at(pv[0].to_square)
        gain = cp(my_score) - cp(after)
        if target is not None and gain >= 90:
            name = chess.piece_name(target.piece_type)
            worth = {1: 1, 2: 3, 3: 3, 4: 5, 5: 9, 6: 0}[target.piece_type]
            more = ", and more after that" if gain / 100 >= worth + 1.5 else ""
            return f"Threat: {san} takes your {name}{more}", pv[0]
        return None, None


def review_text(entries):
    """entries: dicts with move_no, san, best, loss, label."""
    if not entries:
        return "No moves of yours recorded yet."
    counts = {}
    for e in entries:
        counts[e["label"]] = counts.get(e["label"], 0) + 1
    order = ["Best", "Good", "Inaccuracy", "Mistake", "Blunder"]
    lines = ["Summary: " + ", ".join(f"{counts[k]} {k.lower()}" for k in order if k in counts), ""]
    bad = [e for e in entries if e["label"] in ("Inaccuracy", "Mistake", "Blunder")]
    if not bad:
        lines.append("No mistakes. Clean game!")
    for e in sorted(bad, key=lambda e: -e["loss"]):
        lines.append(f"Move {e['move_no']}: {e['san']} was a {e['label'].lower()} "
                     f"(-{min(e['loss'], 999) / 100:.1f}). Better: {e['best']}")
    return "\n".join(lines)
