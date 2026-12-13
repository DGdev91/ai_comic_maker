"""Find the empty speech balloons the image model drew, so the app can letter them.

A balloon is a bright, nearly flat region, roughly elliptical, closed by a dark outline.
Works on a downscaled copy (pure Python flood fill stays fast); boxes are returned as
fractions of the image (x, y, w, h) so they do not depend on resolution.
"""
from collections import deque
from dataclasses import dataclass
from functools import lru_cache

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage

WORK_W = 320          # analysis width in px
BRIGHT = 225          # min gray level inside a balloon


@dataclass
class Bubble:
    box: tuple[float, float, float, float]   # bounding box of the whole balloon (with tail)
    text: tuple[float, float, float, float]  # largest centered rectangle inside it: where text goes
    mask: np.ndarray                          # filled shape at work resolution (bool, full image size)
    score: float


def gray(img: QImage) -> np.ndarray:
    small = img.convertToFormat(QImage.Format_Grayscale8).scaledToWidth(WORK_W, Qt.SmoothTransformation)
    a = np.frombuffer(small.constBits(), np.uint8).reshape(small.height(), small.bytesPerLine())
    return a[:, :small.width()].astype(np.int16)


def components(mask: np.ndarray):
    """4-connected components of a bool mask, as arrays of (row, col)."""
    seen = np.zeros_like(mask)
    h, w = mask.shape
    for r0, c0 in zip(*np.nonzero(mask)):
        if seen[r0, c0]:
            continue
        seen[r0, c0] = True
        q, pts = deque([(r0, c0)]), []
        while q:
            r, c = q.popleft()
            pts.append((r, c))
            for rr, cc in ((r + 1, c), (r - 1, c), (r, c + 1), (r, c - 1)):
                if 0 <= rr < h and 0 <= cc < w and mask[rr, cc] and not seen[rr, cc]:
                    seen[rr, cc] = True
                    q.append((rr, cc))
        yield np.array(pts)


def fill_holes(m: np.ndarray) -> np.ndarray:
    """Fill holes (e.g. garbage letters the model wrote inside) by flooding the outside."""
    pad = np.pad(~m, 1, constant_values=True)
    outside = np.zeros_like(pad)
    for pts in components(pad):
        if (pts == 0).any():  # touches the padding border
            outside[pts[:, 0], pts[:, 1]] = True
            break
    return ~outside[1:-1, 1:-1]


def dilate(m: np.ndarray, k: int) -> np.ndarray:
    out = m.copy()
    for _ in range(k):
        n = out.copy()
        n[1:] |= out[:-1]; n[:-1] |= out[1:]; n[:, 1:] |= out[:, :-1]; n[:, :-1] |= out[:, 1:]
        out = n
    return out


def text_rect(m: np.ndarray, r0, c0, h, w):
    """Largest rectangle (balloon aspect) centered on the shape's center that stays inside the shape."""
    rows, cols = np.nonzero(m)
    cy, cx = np.median(rows), np.median(cols)  # median: the tail barely moves it
    lo, hi = 0.0, 1.0
    for _ in range(12):
        s = (lo + hi) / 2
        y0, y1 = int(cy - s * h / 2), int(cy + s * h / 2)
        x0, x1 = int(cx - s * w / 2), int(cx + s * w / 2)
        inside = 0 <= y0 and y1 < m.shape[0] and 0 <= x0 and x1 < m.shape[1] and m[y0:y1 + 1, x0:x1 + 1].all()
        lo, hi = (s, hi) if inside else (lo, s)
    s = lo * 0.92  # a little margin from the outline
    return cx - s * w / 2, cy - s * h / 2, s * w, s * h


def detect(img: QImage) -> list[Bubble]:
    g = gray(img)
    H, W = g.shape
    found = []
    for pts in components(g >= BRIGHT):
        area = len(pts)
        if not (0.004 * H * W <= area <= 0.35 * H * W):
            continue
        r0, c0 = pts.min(0)
        r1, c1 = pts.max(0)
        h, w = r1 - r0 + 1, c1 - c0 + 1
        m = np.zeros((H, W), bool)
        m[pts[:, 0], pts[:, 1]] = True
        filled = fill_holes(m[r0:r1 + 1, c0:c1 + 1])
        full = np.zeros((H, W), bool)
        full[r0:r1 + 1, c0:c1 + 1] = filled
        fill_ratio = filled.sum() / (h * w)       # ellipse ~0.79, ellipse+tail ~0.65-0.8, rectangle 1
        near = dilate(full, 2)
        ring, outer = near & ~full, dilate(near, 3) & ~near
        if not ring.any() or not outer.any():
            continue
        outline = g[outer].mean() - g[ring].mean()  # the band right outside is darker than further out: an outline
        flat = g[m].std()                           # a balloon is flat white; clouds, skin, paper are not
        if not 0.55 <= fill_ratio <= 0.9 or (outline < 4 and g[ring].mean() > 110) or flat > 3.5 or min(h, w) < 8:
            continue
        dark = min(1.0, max(outline, 0) / 60)
        tx, ty, tw, th = text_rect(full, r0, c0, h, w)
        found.append(Bubble((c0 / W, r0 / H, w / W, h / H), (tx / W, ty / H, tw / W, th / H), full,
                            score=dark * fill_ratio))
    return found


@lru_cache(maxsize=256)
def detect_file(path: str, mtime: float) -> list[Bubble]:
    return detect(QImage(path))


def match(points: list[tuple[float, float]], bubbles: list[Bubble]) -> dict[int, Bubble]:
    """Pair each requested position (fractions of the image) with the nearest detected balloon, closest pairs first."""
    pairs = sorted(((px - (b.box[0] + b.box[2] / 2)) ** 2 + (py - (b.box[1] + b.box[3] / 2)) ** 2, i, j)
                   for i, (px, py) in enumerate(points) for j, b in enumerate(bubbles))
    out, used = {}, set()
    for _, i, j in pairs:
        if i not in out and j not in used:
            out[i] = bubbles[j]
            used.add(j)
    return out


def erase_mask(b: Bubble) -> QImage:
    """White, opaque inside the balloon (a bit away from the outline), transparent elsewhere."""
    inner = ~dilate(~b.mask, 2)
    h, w = inner.shape
    rgba = np.zeros((h, w, 4), np.uint8)
    rgba[inner] = 255
    return QImage(rgba.data, w, h, 4 * w, QImage.Format_ARGB32).copy()
