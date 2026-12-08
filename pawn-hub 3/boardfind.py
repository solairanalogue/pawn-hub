"""Finds a chess board on a screenshot of the whole screen, with no help.

1. Shrink the screenshot and look for a checkerboard pattern: pixels whose
   colour differs from the pixel one square to the right and one square
   down, but matches the one diagonally. That gives the square size.
2. Find where the square edges fall, then pick the 8x8 block of squares
   whose edges are clean and whose colours alternate.
3. Fine-tune the edges on the full-size screenshot.
"""
import numpy as np

TARGET_W = 800


def _box_max(m, wh, ww):
    integ = np.zeros((m.shape[0] + 1, m.shape[1] + 1), np.int64)
    integ[1:, 1:] = m.cumsum(0).cumsum(1)
    box = integ[wh:, ww:] - integ[:-wh, ww:] - integ[wh:, :-ww] + integ[:-wh, :-ww]
    y, x = np.unravel_index(int(box.argmax()), box.shape)
    return box[y, x] / (wh * ww), int(y), int(x)


def _coarse(img):
    h, w, _ = img.shape
    best = None
    for s in range(6, min(h, w) // 8 + 1):
        a, r, d, dr = img[:h - s, :w - s], img[:h - s, s:], img[s:, :w - s], img[s:, s:]
        m = ((np.abs(a - dr).max(2) < 14) & (np.abs(a - r).max(2) > 24)
             & (np.abs(a - d).max(2) > 24))
        if m.shape[0] <= 2 * s or m.shape[1] <= 3 * s:
            break
        fr, y, x = _box_max(m, 2 * s, 3 * s)
        if best is None or fr > best[0]:
            best = (fr, s, x, y)
    return best


def _grad(img, axis):
    """Colour change between neighbouring columns (axis=1) or rows (axis=0)."""
    g = np.abs(np.diff(img, axis=axis)).sum(2)
    out = g.sum(0) if axis == 1 else g.sum(1)
    return np.concatenate([[0], out])     # out[i] = change between i-1 and i


def _phase(profile, start, s, n):
    """Exact (fractional) square size and the first grid line at or after start."""
    best, arg = -1, (start, float(s))
    for sf in np.arange(s - 1.5, s + 1.5, 0.02):
        for d in range(int(np.ceil(sf))):
            idx = [int(round(start + d + i * sf)) for i in range(n)]
            if idx[-1] + 1 >= len(profile):
                continue
            v = sum(profile[i] + 0.5 * profile[i + 1] for i in idx)
            if v > best:
                best, arg = v, (start + d, float(sf))
    return arg


def _ring(img, x, y, s):
    x, y, s = int(round(x)), int(round(y)), int(s)
    h, w, _ = img.shape
    if x < 0 or y < 0 or x + s > w or y + s > h or s < 5:
        return None
    q = img[y:y + s, x:x + s]
    ring = np.concatenate([q[1, 1:-1], q[-2, 1:-1], q[1:-1, 1], q[1:-1, -2]])
    med = np.median(ring, axis=0)
    return med, float((np.abs(ring - med).max(1) < 16).mean())


def _extent(img, gx, gy, s):
    stats = {(r, c): _ring(img, gx + c * s, gy + r * s, s)
             for r in range(-8, 9) for c in range(-8, 9)}
    best = None
    for r0 in range(-8, 2):
        for c0 in range(-8, 2):
            cells = [(r, c, stats[(r0 + r, c0 + c)]) for r in range(8) for c in range(8)]
            if any(v is None for _, _, v in cells):
                continue
            even = [v[0] for r, c, v in cells if (r + c) % 2 == 0 and v[1] > 0.8]
            odd = [v[0] for r, c, v in cells if (r + c) % 2 == 1 and v[1] > 0.8]
            if len(even) < 16 or len(odd) < 16:
                continue
            a, b = np.median(even, axis=0), np.median(odd, axis=0)
            if np.abs(a - b).max() < 20:
                continue
            good = 0
            for r, c, (med, frac) in cells:
                mine, other = (a, b) if (r + c) % 2 == 0 else (b, a)
                if frac > 0.8 and np.abs(med - mine).sum() < np.abs(med - other).sum():
                    good += 1
            if best is None or good > best[0]:
                best = (good, gx + c0 * s, gy + r0 * s)
    return best


def _refine(profile, start, side, k):
    """Best start and side so the 7 inner grid lines sit on colour edges."""
    best, arg = -1, (start, side)
    for st in range(start - 2 * k, start + 2 * k + 1):
        for sd in range(side - 8 * k, side + 8 * k + 1):
            idx = [int(round(st + i * sd / 8)) for i in range(1, 8)]
            if idx[0] < 1 or idx[-1] + 1 >= len(profile):
                continue
            v = sum(profile[i] + 0.5 * profile[i + 1] for i in idx)
            if v > best:
                best, arg = v, (st, sd)
    return arg


def find_board(rgb):
    """rgb: HxWx3 screenshot. Returns (x, y, side) in its pixels, or None."""
    full = np.asarray(rgb, dtype=np.int16)
    k = max(1, int(round(full.shape[1] / TARGET_W)))
    small = full[::k, ::k]
    c = _coarse(small)
    if c is None or c[0] < 0.85:
        return None
    _, s, bx, by = c
    gx, sf = _phase(_grad(small[by:by + 2 * s], 1), bx, s, 6)
    gy, _ = _phase(_grad(small[:, bx:bx + 3 * s], 0), by, s, 3)
    ext = _extent(small.astype(np.float32), gx, gy, sf)
    if ext is None or ext[0] < 58:
        return None
    _, x0, y0 = ext
    X, Y, side = int(round(x0 * k)), int(round(y0 * k)), int(round(8 * sf * k))
    band_y = full[max(0, Y):Y + side]
    band_x = full[:, max(0, X):X + side]
    X, sx = _refine(_grad(band_y, 1), X, side, k)
    Y, sy = _refine(_grad(band_x, 0), Y, side, k)
    return int(X), int(Y), int(round((sx + sy) / 2))
