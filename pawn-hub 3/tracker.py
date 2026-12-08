"""Follows the game move by move from the board placements seen on screen."""
import chess

START = chess.STARTING_BOARD_FEN


def _kings_ok(placement):
    return placement.count("K") == 1 and placement.count("k") == 1


def board_from_placement(placement, turn):
    """Build a full position from a placement, guessing castling rights."""
    base = chess.BaseBoard(placement)

    def has(sq, sym):
        p = base.piece_at(sq)
        return p is not None and p.symbol() == sym

    rights = ""
    if has(chess.E1, "K"):
        rights += "K" if has(chess.H1, "R") else ""
        rights += "Q" if has(chess.A1, "R") else ""
    if has(chess.E8, "k"):
        rights += "k" if has(chess.H8, "r") else ""
        rights += "q" if has(chess.A8, "r") else ""
    for t in (turn, not turn):
        b = chess.Board(f"{placement} {'w' if t else 'b'} {rights or '-'} - 0 1")
        if b.is_valid():
            return b
    return None


class GameTracker:
    RESET_AFTER = 2.0  # seconds an unexplained position must stay before we trust it

    def __init__(self):
        self.board = None
        self.my_color = chess.WHITE
        self.pending = None
        self.pending_since = 0.0
        self.from_start = False
        self.last_pushed = []

    def update(self, placement, my_color, now):
        """Returns 'same', 'move', 'new_game', 'reset', 'wait' or 'invalid'."""
        self.my_color = my_color
        self.last_pushed = []
        if self.board is not None and self.board.board_fen() == placement:
            self.pending = None
            return "same"
        if placement == START:
            self.board = chess.Board()
            self.from_start = True
            self.pending = None
            return "new_game"
        if not _kings_ok(placement):
            return "invalid"
        if self.board is not None:
            path = self._find_moves(placement)
            if path is not None:
                for m in path:
                    self.last_pushed.append((self.board.turn, self.board.san(m), m))
                    self.board.push(m)
                self.pending = None
                return "move"
            if self.pending != placement:
                self.pending, self.pending_since = placement, now
                return "wait"
            if now - self.pending_since < self.RESET_AFTER:
                return "wait"
        b = board_from_placement(placement, my_color)
        if b is None:
            return "invalid"
        self.board = b
        self.from_start = False
        self.pending = None
        return "reset"

    def _find_moves(self, placement):
        b = self.board
        for m in b.legal_moves:
            b.push(m)
            hit = b.board_fen() == placement
            b.pop()
            if hit:
                return [m]
        for m in list(b.legal_moves):      # a move may have been missed
            b.push(m)
            for m2 in b.legal_moves:
                b.push(m2)
                hit = b.board_fen() == placement
                b.pop()
                if hit:
                    b.pop()
                    return [m, m2]
            b.pop()
        return None

    def san_history(self):
        if not self.from_start:
            return []
        replay = chess.Board()
        out = []
        for m in self.board.move_stack:
            out.append(replay.san(m))
            replay.push(m)
        return out
