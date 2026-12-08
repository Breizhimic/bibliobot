"""Traitement d'une video d'etagere filmee au telephone.

Le telephone filme, le PC traite. Trois etapes :

1. **Extraction** : ffmpeg sort des images a cadence reduite. Il gere le HEVC
   de l'iPhone et applique tout seul la rotation enregistree par le capteur.
2. **Selection** : on ne garde qu'une image par tranche de deplacement, et dans
   chaque tranche la plus nette. Filmer doucement produit donc automatiquement
   de bonnes images, sans avoir a viser juste.
3. **Recalage** : la correlation de phase donne le decalage horizontal entre
   deux images consecutives. En cumulant, chaque image connait sa position le
   long de l'etagere -- et donc chaque tranche detectee recoit une coordonnee
   absolue. C'est ce qui permet, plus loin, de numeroter les livres de gauche a
   droite et de regrouper les lectures d'un meme livre vu sur plusieurs images.
"""
from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from bibliobot.config import Config

VIDEO_EXT = {".mp4", ".mov", ".m4v", ".avi", ".mkv", ".webm", ".3gp"}

#: largeur a laquelle on ramene les images pour estimer le deplacement
_ALIGN_WIDTH = 640


@dataclass
class Frame:
    path: Path
    index: int
    sharpness: float
    offset: float = 0.0        # position de l'image le long de l'etagere, en px
    drift: float = 0.0         # derive verticale cumulee, en px


def ffmpeg_path() -> str:
    found = shutil.which("ffmpeg")
    if not found:
        raise RuntimeError(
            "ffmpeg est introuvable. Installe-le :\n"
            "    winget install Gyan.FFmpeg\n"
            "puis rouvre le terminal."
        )
    return found


def probe_duration(video: Path) -> float:
    """Duree en secondes, 0 si indeterminable."""
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return 0.0
    try:
        out = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(video)],
            capture_output=True, text=True, timeout=30, check=True,
        )
        return float(out.stdout.strip())
    except Exception:
        return 0.0


def probe_resolution(video: Path) -> tuple[int, int]:
    """Largeur et hauteur du flux video, (0, 0) si indeterminable."""
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return 0, 0
    try:
        out = subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=width,height", "-of", "csv=p=0:s=x", str(video)],
            capture_output=True, text=True, timeout=30, check=True,
        )
        largeur, hauteur = out.stdout.strip().split("x")[:2]
        return int(largeur), int(hauteur)
    except Exception:
        return 0, 0


def extract_frames(video: Path, out_dir: Path, cfg: Config) -> list[Path]:
    """Sort des images de la video a la cadence configuree."""
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("img_*.jpg"):
        old.unlink()

    fps = max(0.2, float(cfg.video_fps))
    duration = probe_duration(video)
    if duration > 0:
        # on ne depasse jamais le plafond d'images, meme sur une longue video
        fps = min(fps, cfg.video_max_frames / duration) if duration > 0 else fps
        fps = max(0.2, fps)

    cmd = [
        ffmpeg_path(), "-v", "error", "-y",
        "-i", str(video),
        "-vf", f"fps={fps:.4f}",
        "-q:v", "2",
        str(out_dir / "img_%04d.jpg"),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    frames = sorted(out_dir.glob("img_*.jpg"))
    if not frames:
        detail = (result.stderr or "").strip()[:400]
        raise RuntimeError(
            f"Aucune image extraite de {video.name}."
            + (f"\nffmpeg : {detail}" if detail else "")
        )
    return frames


# --------------------------------------------------------------------------
# Recalage horizontal
# --------------------------------------------------------------------------
def _align_pair(prev: np.ndarray, cur: np.ndarray) -> tuple[float, float, float]:
    """Deplacement du contenu entre deux images reduites. Retourne (dx, dy, fiabilite)."""
    window = cv2.createHanningWindow(prev.shape[::-1], cv2.CV_32F)
    (dx, dy), response = cv2.phaseCorrelate(prev, cur, window)
    if response >= 0.12:
        return float(dx), float(dy), float(response)

    # Repli sur un appariement de points : plus lent, mais robuste quand la
    # scene change beaucoup d'une image a l'autre (mouvement rapide, coupure).
    orb = cv2.ORB_create(600)
    a8 = np.clip(prev, 0, 255).astype(np.uint8)
    b8 = np.clip(cur, 0, 255).astype(np.uint8)
    ka, da = orb.detectAndCompute(a8, None)
    kb, db = orb.detectAndCompute(b8, None)
    if da is None or db is None or len(ka) < 8 or len(kb) < 8:
        return float(dx), float(dy), 0.0

    matcher = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True)
    matches = sorted(matcher.match(da, db), key=lambda m: m.distance)[:120]
    if len(matches) < 8:
        return float(dx), float(dy), 0.0

    src = np.float32([ka[m.queryIdx].pt for m in matches]).reshape(-1, 1, 2)
    dst = np.float32([kb[m.trainIdx].pt for m in matches]).reshape(-1, 1, 2)
    model, inliers = cv2.estimateAffinePartial2D(src, dst, method=cv2.RANSAC,
                                                 ransacReprojThreshold=3.0)
    if model is None:
        return float(dx), float(dy), 0.0
    ratio = float(inliers.mean()) if inliers is not None else 0.0
    return float(model[0, 2]), float(model[1, 2]), ratio


def measure_motion(paths: list[Path]) -> tuple[list[float], list[float], list[float], int]:
    """Position cumulee de chaque image, sa derive verticale et sa nettete."""
    offsets: list[float] = [0.0]
    drifts: list[float] = [0.0]
    sharp: list[float] = []
    width = 0

    previous: np.ndarray | None = None
    scale = 1.0
    for i, path in enumerate(paths):
        image = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
        if image is None:
            sharp.append(0.0)
            if i > 0:
                offsets.append(offsets[-1])
                drifts.append(drifts[-1])
            continue
        if width == 0:
            width = image.shape[1]
            scale = _ALIGN_WIDTH / max(1, width)

        sharp.append(float(cv2.Laplacian(image, cv2.CV_64F).var()))
        small = cv2.resize(image, None, fx=scale, fy=scale,
                           interpolation=cv2.INTER_AREA).astype(np.float32)

        if previous is not None:
            dx, dy, _ = _align_pair(previous, small)
            # le contenu part a gauche quand la camera va a droite : on inverse
            offsets.append(offsets[-1] - dx / max(scale, 1e-6))
            drifts.append(drifts[-1] - dy / max(scale, 1e-6))
        previous = small

    # une liste peut etre plus courte si une image etait illisible
    while len(offsets) < len(paths):
        offsets.append(offsets[-1] if offsets else 0.0)
    while len(drifts) < len(paths):
        drifts.append(drifts[-1] if drifts else 0.0)
    return offsets, drifts, sharp, width


def select_frames(paths: list[Path], cfg: Config, ratio: float | None = None) -> list[Frame]:
    """Garde une image par pas de deplacement, la plus nette de son groupe."""
    if not paths:
        return []
    offsets, drifts, sharp, width = measure_motion(paths)
    ratio = cfg.frame_min_shift_ratio if ratio is None else ratio
    step = max(60.0, ratio * max(width, 1))

    groups: list[list[int]] = []
    current: list[int] = []
    anchor = offsets[0]
    for i in range(len(paths)):
        if current and abs(offsets[i] - anchor) >= step:
            groups.append(current)
            current = []
            anchor = offsets[i]
        current.append(i)
    if current:
        groups.append(current)

    # Aux deux extremites il faut une image prise tout au bord du panoramique,
    # sinon les premiers et les derniers livres ne sont sur aucune image gardee.
    # On y choisit donc la plus nette parmi les seules images du bord.
    marge = 0.3 * step

    kept: list[Frame] = []
    for numero, group in enumerate(groups):
        candidats = group
        if numero == 0:
            debut = offsets[group[0]]
            candidats = [i for i in group if abs(offsets[i] - debut) <= marge] or group
        elif numero == len(groups) - 1:
            fin = offsets[group[-1]]
            candidats = [i for i in group if abs(offsets[i] - fin) <= marge] or group

        best = max(candidats, key=lambda i: sharp[i])
        bord = numero in (0, len(groups) - 1)
        if sharp[best] < cfg.frame_blur_threshold and kept and not bord:
            continue          # groupe entierement flou au milieu : on le saute
        kept.append(Frame(path=paths[best], index=best, sharpness=sharp[best],
                          offset=offsets[best], drift=drifts[best]))

    if not kept:              # video entierement floue : on garde le moins pire
        best = int(np.argmax(sharp)) if sharp else 0
        kept.append(Frame(path=paths[best], index=best,
                          sharpness=sharp[best] if sharp else 0.0,
                          offset=offsets[best], drift=drifts[best]))
    return kept


def frames_from_video(video: Path, work_dir: Path, cfg: Config) -> list[Frame]:
    """Chaine complete : video -> images nettes, reperees le long de l'etagere."""
    raw = extract_frames(video, work_dir, cfg)
    kept = select_frames(raw, cfg)
    gardees = {f.path for f in kept}
    for path in raw:
        if path not in gardees:
            path.unlink(missing_ok=True)
    print(f"  {len(raw)} image(s) extraite(s), {len(kept)} gardee(s)"
          f" (nettete mediane {np.median([f.sharpness for f in kept]):.0f})")
    return kept
