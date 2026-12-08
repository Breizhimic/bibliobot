"""Detection des tranches de livres dans une photo d'etagere.

Strategie hybride, pensee pour un rayonnage mixte (series aux maquettes
identiques + livres varies) :

1. redressement global (les tranches doivent etre verticales) ;
2. decoupe en rangees d'etagere (lignes horizontales longues = les planches) ;
3. dans chaque rangee, score par colonne combinant trois indices :
   - lignes verticales longues (bord physique de la tranche),
   - gouttieres sombres (l'ombre entre deux livres),
   - rupture de couleur (efficace quand les tranches sont variees) ;
4. re-decoupe des blocs anormalement larges : c'est ce qui rattrape les series
   dont les tranches voisines sont identiques et sans gouttiere visible.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Sequence

import cv2
import numpy as np

from bibliobot.config import Config


# --------------------------------------------------------------------------
# Petits utilitaires de signal 1D (evite une dependance a scipy)
# --------------------------------------------------------------------------
def smooth(sig: np.ndarray, k: int) -> np.ndarray:
    k = max(1, int(k) | 1)
    if k <= 1 or sig.size < k:
        return sig.astype(np.float32)
    pad = k // 2
    padded = np.pad(sig.astype(np.float32), pad, mode="edge")
    kernel = np.ones(k, dtype=np.float32) / k
    return np.convolve(padded, kernel, mode="valid")


def norm01(sig: np.ndarray) -> np.ndarray:
    sig = sig.astype(np.float32)
    lo, hi = float(sig.min()), float(sig.max())
    if hi - lo < 1e-6:
        return np.zeros_like(sig)
    return (sig - lo) / (hi - lo)


def find_peaks(sig: np.ndarray, min_distance: int, min_value: float) -> list[int]:
    """Maxima locaux tries par amplitude, avec suppression des voisins."""
    min_distance = max(1, int(min_distance))
    order = np.argsort(sig)[::-1]
    taken = np.zeros(sig.size, dtype=bool)
    peaks: list[int] = []
    for i in order:
        if sig[i] < min_value:
            break
        if taken[i]:
            continue
        peaks.append(int(i))
        lo = max(0, i - min_distance)
        hi = min(sig.size, i + min_distance + 1)
        taken[lo:hi] = True
    return sorted(peaks)


# --------------------------------------------------------------------------
# Structures
# --------------------------------------------------------------------------
@dataclass
class Spine:
    index: int
    row: int
    x0: int
    y0: int
    x1: int
    y1: int
    image: np.ndarray = field(repr=False)

    @property
    def width(self) -> int:
        return self.x1 - self.x0

    @property
    def height(self) -> int:
        return self.y1 - self.y0

    @property
    def bbox(self) -> tuple[int, int, int, int]:
        return self.x0, self.y0, self.x1, self.y1


# --------------------------------------------------------------------------
# 1. Redressement
# --------------------------------------------------------------------------
def estimate_tilt(gray: np.ndarray, cfg: Config) -> float:
    """Angle median des longues lignes quasi verticales, en degres."""
    h, w = gray.shape
    edges = cv2.Canny(cv2.GaussianBlur(gray, (5, 5), 0), 50, 150)
    lines = cv2.HoughLinesP(
        edges, 1, np.pi / 360, threshold=90,
        minLineLength=max(60, int(h * 0.35)), maxLineGap=12,
    )
    if lines is None or len(lines) == 0:
        return 0.0
    # OpenCV 4 renvoie (N, 1, 4), OpenCV 5 renvoie (N, 4)
    segments = np.asarray(lines).reshape(-1, 4)
    angles: list[float] = []
    for x1, y1, x2, y2 in segments:
        dx, dy = float(x2 - x1), float(y2 - y1)
        if abs(dy) < 1e-3:
            continue
        ang = np.degrees(np.arctan2(dx, dy))  # 0 = parfaitement vertical
        if abs(ang) <= cfg.max_deskew_deg:
            angles.append(ang)
    if len(angles) < 5:
        return 0.0
    return float(np.median(angles))


def deskew(img: np.ndarray, cfg: Config) -> tuple[np.ndarray, float]:
    if not cfg.deskew:
        return img, 0.0
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    angle = estimate_tilt(gray, cfg)
    if abs(angle) < 0.35:
        return img, 0.0
    h, w = img.shape[:2]
    m = cv2.getRotationMatrix2D((w / 2, h / 2), -angle, 1.0)
    rotated = cv2.warpAffine(
        img, m, (w, h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE
    )
    return rotated, angle


# --------------------------------------------------------------------------
# 2. Rangees d'etagere
# --------------------------------------------------------------------------
def find_shelf_rows(img: np.ndarray, cfg: Config) -> list[tuple[int, int]]:
    h, w = img.shape[:2]
    if not cfg.detect_shelf_rows or h < cfg.shelf_row_min_height * 2:
        return [(0, h)]

    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    sob = np.abs(cv2.Sobel(cv2.GaussianBlur(gray, (5, 5), 0), cv2.CV_32F, 0, 1, ksize=3))

    # (a) intensite moyenne du gradient horizontal : pique sur une planche
    p_mean = norm01(smooth(sob.mean(axis=1), 7))
    # (b) couverture : fraction de la largeur occupee par un segment horizontal.
    #     Le noyau d'ouverture reste court (w/20) : une planche est souvent
    #     masquee par endroits (livres qui depassent, ombres, objets poses).
    thr = float(np.percentile(sob, 85))
    binary = (sob > thr).astype(np.uint8) * 255
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (max(21, w // 20), 1))
    horiz = cv2.morphologyEx(binary, cv2.MORPH_OPEN, kernel)
    p_cover = norm01(smooth(horiz.sum(axis=1).astype(np.float32) / 255.0 / w, 7))

    prof = norm01(0.5 * p_mean + 0.5 * p_cover)
    # seuil relatif : une photo contrastee et une photo terne n'ont pas la meme echelle
    level = max(0.30, float(prof.mean() + 1.2 * prof.std()))
    peaks = find_peaks(prof, min_distance=max(20, cfg.shelf_row_min_height // 2),
                       min_value=level)
    if len(peaks) > cfg.max_shelf_rows:
        peaks = sorted(sorted(peaks, key=lambda i: -prof[i])[: cfg.max_shelf_rows])

    bounds = [0] + peaks + [h]
    rows: list[tuple[int, int]] = []
    for a, b in zip(bounds[:-1], bounds[1:]):
        if b - a >= cfg.shelf_row_min_height:
            rows.append((a, b))
    if not rows:
        return [(0, h)]

    # une rangee vide (fond de meuble) n'a presque pas de structure verticale
    energies = []
    for a, b in rows:
        band = gray[a:b]
        energies.append(float(np.abs(cv2.Sobel(band, cv2.CV_32F, 1, 0, ksize=3)).mean()))
    peak_energy = max(energies) if energies else 0.0
    kept = [r for r, e in zip(rows, energies) if peak_energy <= 0 or e >= 0.25 * peak_energy]
    return kept or [(0, h)]


# --------------------------------------------------------------------------
# 3. Score par colonne et decoupe
# --------------------------------------------------------------------------
def column_score(band: np.ndarray) -> np.ndarray:
    h, w = band.shape[:2]
    gray = cv2.cvtColor(band, cv2.COLOR_BGR2GRAY)
    gray = cv2.GaussianBlur(gray, (3, 3), 0)

    # (a) lignes verticales longues
    edges = cv2.Canny(gray, 40, 130)
    kv = cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(15, int(h * 0.35))))
    vert = cv2.morphologyEx(edges, cv2.MORPH_OPEN, kv)
    p_line = norm01(smooth(vert.sum(axis=0).astype(np.float32) / 255.0 / h, 3))

    # (b) gouttieres sombres
    blurred = cv2.GaussianBlur(gray, (0, 0), 1.5).astype(np.float32)
    p_dark = norm01(smooth(255.0 - blurred.mean(axis=0), 5))

    # (c) rupture de couleur entre colonnes voisines
    lab = cv2.cvtColor(cv2.GaussianBlur(band, (0, 0), 2), cv2.COLOR_BGR2LAB).astype(np.float32)
    col_mean = lab.mean(axis=0)                       # (w, 3)
    grad = np.abs(np.gradient(col_mean, axis=0)).sum(axis=1)
    p_col = norm01(smooth(grad, 5))

    score = 0.45 * p_line + 0.20 * p_dark + 0.35 * p_col
    return smooth(score, max(3, int(w * 0.004)))


def _bounds_from_peaks(peaks: Sequence[int], w: int, min_w: int) -> list[int]:
    return [0] + [int(p) for p in peaks if min_w // 2 < p < w - min_w // 2] + [w]


def _to_segments(bounds: Sequence[int]) -> list[tuple[int, int]]:
    return [(int(a), int(b)) for a, b in zip(bounds[:-1], bounds[1:]) if b > a]


def _segments_from_peaks(peaks: Sequence[int], w: int, min_w: int) -> list[tuple[int, int]]:
    return _to_segments(_bounds_from_peaks(peaks, w, min_w))


def _prune_narrow(
    bounds: list[int], score: np.ndarray, min_w: int, factor: float = 0.55
) -> list[int]:
    """Supprime les coupures qui creent des tranches anormalement etroites.

    Les livres d'une meme etagere ont des epaisseurs comparables : un segment
    nettement plus fin que la mediane vient presque toujours d'une fausse
    coupure (un trait imprime, une bande de couleur sur la jaquette). On retire
    alors celle de ses deux frontieres dont l'evidence est la plus faible.
    """
    bounds = list(bounds)
    while len(bounds) > 3:
        widths = [b - a for a, b in zip(bounds[:-1], bounds[1:])]
        floor = max(min_w, factor * float(np.median(widths)))
        idx = int(np.argmin(widths))
        if widths[idx] >= floor:
            break
        candidates: list[tuple[float, int]] = []
        if idx > 0:                       # frontiere gauche du segment
            candidates.append((float(score[bounds[idx]]), idx))
        if idx + 1 < len(bounds) - 1:     # frontiere droite
            candidates.append((float(score[bounds[idx + 1]]), idx + 1))
        if not candidates:
            break
        bounds.pop(min(candidates)[1])
    return bounds


def _split_wide(
    seg: tuple[int, int], score: np.ndarray, min_w: int, max_w: int, typical: float
) -> list[tuple[int, int]]:
    """Redecoupe un bloc trop large (serie aux tranches identiques)."""
    a, b = seg
    width = b - a
    if width <= max_w:
        return [seg]

    # 1er essai : rebaisser le seuil a l'interieur du bloc
    inner = score[a:b]
    thr = float(inner.mean())
    local = find_peaks(inner, min_distance=min_w, min_value=thr)
    segs = [(a + s, a + e) for s, e in _segments_from_peaks(local, width, min_w)]
    if len(segs) > 1 and max(e - s for s, e in segs) <= max_w:
        return segs

    # 2e essai : decoupe reguliere sur la largeur typique du reste de la rangee
    unit = typical if typical >= min_w else min_w
    n = int(round(width / unit))
    if n < 2:
        return [seg]
    step = width / n
    return [(int(a + i * step), int(a + (i + 1) * step)) for i in range(n)]


def trim_vertical(strip: np.ndarray) -> tuple[int, int]:
    """Limite haute/basse du contenu dans une bande verticale."""
    h = strip.shape[0]
    gray = cv2.cvtColor(strip, cv2.COLOR_BGR2GRAY)
    energy = (
        np.abs(cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)).mean(axis=1)
        + np.abs(cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)).mean(axis=1)
    )
    energy = smooth(energy, 9)
    if energy.max() <= 1e-6:
        return 0, h
    rows = np.where(energy > energy.max() * 0.18)[0]
    if rows.size < h * 0.25:
        return 0, h
    margin = int(h * 0.02)
    return max(0, int(rows[0]) - margin), min(h, int(rows[-1]) + margin)


def detect_spines(
    img: np.ndarray,
    cfg: Config,
    rows: list[tuple[int, int]] | None = None,
    redressee: bool = False,
) -> tuple[list[Spine], np.ndarray, dict]:
    """Retourne (tranches, image redressee, infos de debug).

    `rows` impose les rangees a decouper (bandes reperees par le modele de
    vision) au lieu de les chercher : sur une image en portrait, la recherche
    par planches prend le fond du meuble et le dessous de la planche pour des
    rangees, et y trouve une centaine de fausses tranches.
    """
    straight, angle = (img, 0.0) if redressee else deskew(img, cfg)
    rows = rows if rows else find_shelf_rows(straight, cfg)
    spines: list[Spine] = []
    debug: dict = {"angle": angle, "rows": rows, "cuts": []}

    for row_idx, (ya, yb) in enumerate(rows):
        band = straight[ya:yb]
        bh, bw = band.shape[:2]
        min_w = max(8, int(cfg.min_spine_ratio * bh))
        max_w = max(min_w * 2, int(cfg.max_spine_ratio * bh))
        if bw < min_w * 2:
            continue

        score = column_score(band)
        thr = max(0.20, float(score.mean() + 0.6 * score.std()))
        peaks = find_peaks(score, min_distance=min_w, min_value=thr)
        bounds = _prune_narrow(_bounds_from_peaks(peaks, bw, min_w), score, min_w)
        segs = _to_segments(bounds)
        if not segs:
            segs = [(0, bw)]

        widths = [e - s for s, e in segs if (e - s) <= max_w]
        typical = float(np.median(widths)) if widths else float(min_w * 2)

        if cfg.split_wide_segments:
            expanded: list[tuple[int, int]] = []
            for seg in segs:
                expanded.extend(_split_wide(seg, score, min_w, max_w, typical))
            segs = expanded

        debug["cuts"].append({"row": row_idx, "y": (ya, yb), "x": segs})

        for x0, x1 in segs:
            if x1 - x0 < min_w:
                continue
            strip = band[:, x0:x1]
            ty0, ty1 = trim_vertical(strip)
            if ty1 - ty0 < bh * 0.25:
                ty0, ty1 = 0, bh
            crop = strip[ty0:ty1].copy()
            if crop.size == 0:
                continue
            spines.append(
                Spine(
                    index=len(spines),
                    row=row_idx,
                    x0=int(x0), y0=int(ya + ty0),
                    x1=int(x1), y1=int(ya + ty1),
                    image=crop,
                )
            )
    return spines, straight, debug
