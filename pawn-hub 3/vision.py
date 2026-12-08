"""Reads chess positions from screenshots of a 2D chess board.

Each of the 64 squares is compared against piece pictures learned once
from the starting position ("calibration"). The square's own background
colour is measured from its edges and blanked out, so highlighted squares
(last move, selection) still read correctly.
"""
import numpy as np
import chess
from PIL import Image

S = 40            # each square is resized to S x S pixels
M = 3             # margin trimmed from each square edge (coordinates, borders)
GRAY = 128.0      # value that replaces background pixels
DIFF = 32         # how far a pixel must be from the background to count as piece
EMPTY = "."
START_FEN = chess.STARTING_BOARD_FEN


class CalibrationError(Exception):
    pass


def to_array(img: Image.Image) -> np.ndarray:
    return np.asarray(img.convert("RGB").resize((8 * S, 8 * S), Image.BILINEAR), dtype=np.float32)


def _square(arr, r, c):
    return arr[r * S:(r + 1) * S, c * S:(c + 1) * S]


def feature(sq):
    """Return (picture with background blanked, piece mask) for one square."""
    edge = np.concatenate([sq[:2].reshape(-1, 3), sq[-2:].reshape(-1, 3),
                           sq[:, :2].reshape(-1, 3), sq[:, -2:].reshape(-1, 3)])
    bg = np.median(edge, axis=0)
    mask = np.abs(sq - bg).max(axis=2) > DIFF
    inner = (slice(M, S - M), slice(M, S - M))
    feat = np.where(mask[..., None], sq, GRAY)[inner]
    return feat, mask[inner].astype(np.float32)


def screen_to_square(r, c, white_bottom):
    """Screen row/col (0,0 = top-left) to a python-chess square."""
    return chess.square(c, 7 - r) if white_bottom else chess.square(7 - c, r)


class Recognizer:
    def __init__(self, feats, masks, labels, white_bottom):
        self.feats = feats      # (N, s, s, 3)
        self.masks = masks      # (N, s, s)
        self.labels = labels    # list of piece symbols, "." for empty
        self.white_bottom = white_bottom
        self.last_fit = 0.0

    # ---- calibration -------------------------------------------------
    @classmethod
    def calibrate(cls, img: Image.Image):
        arr = to_array(img)
        info = [[feature(_square(arr, r, c)) for c in range(8)] for r in range(8)]
        fill = np.array([[m.mean() for _, m in row] for row in info])
        occupied = fill > 0.04
        expected = np.zeros((8, 8), bool)
        expected[[0, 1, 6, 7]] = True
        if (occupied != expected).sum() > 2:
            raise CalibrationError(
                "That doesn't look like the starting position. Start a new game, "
                "and before anyone moves, click Calibrate again.")

        def brightness(rows):
            vals = [info[r][c][0][info[r][c][1] > 0].mean() for r in rows for c in range(8)
                    if info[r][c][1].sum() > 0]
            return float(np.mean(vals)) if vals else 0.0

        white_bottom = brightness([6, 7]) > brightness([0, 1])
        start = chess.Board()
        feats, masks, labels = [], [], []
        for r in range(8):
            for c in range(8):
                f, m = info[r][c]
                p = start.piece_at(screen_to_square(r, c, white_bottom))
                if p is None:
                    continue
                feats.append(f)
                masks.append(m)
                labels.append(p.symbol())
        f0 = np.full_like(feats[0], GRAY)
        feats.append(f0)
        masks.append(np.zeros_like(masks[0]))
        labels.append(EMPTY)
        return cls(np.stack(feats), np.stack(masks), labels, white_bottom)

    # ---- reading a position ------------------------------------------
    def read_grid(self, img: Image.Image):
        """8x8 list of piece symbols in screen order (row 0 = top)."""
        arr = to_array(img)
        grid = []
        dists = []
        for r in range(8):
            row = []
            for c in range(8):
                f, m = feature(_square(arr, r, c))
                d = (np.abs(self.feats - f).mean(axis=(1, 2, 3))
                     + 60.0 * np.abs(self.masks - m).mean(axis=(1, 2)))
                row.append(self.labels[int(d.argmin())])
                dists.append(float(d.min()))
            grid.append(row)
        # How well the squares matched the learned pictures (lower is better)
        self.last_fit = float(np.percentile(dists, 90))
        return grid

    @staticmethod
    def grid_to_fen(grid, white_bottom):
        b = chess.BaseBoard(None)
        for r in range(8):
            for c in range(8):
                if grid[r][c] != EMPTY:
                    b.set_piece_at(screen_to_square(r, c, white_bottom),
                                   chess.Piece.from_symbol(grid[r][c]))
        return b.board_fen()

    # ---- saving ------------------------------------------------------
    def save(self, path, region):
        np.savez_compressed(path, feats=self.feats, masks=self.masks,
                            labels=np.array(self.labels), white_bottom=self.white_bottom,
                            region=np.array(region))

    @classmethod
    def load(cls, path):
        d = np.load(path)
        rec = cls(d["feats"], d["masks"], [str(x) for x in d["labels"]], bool(d["white_bottom"]))
        return rec, tuple(int(v) for v in d["region"])
