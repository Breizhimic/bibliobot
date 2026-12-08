"""Acquisition des images : import d'un dossier de photos ou capture assistee.

La capture assistee affiche le flux de la webcam, mais n'enregistre que des
images fixes et nettes : on se deplace le long de l'etagere, on s'arrete, on
appuie sur ESPACE. Le filtre de nettete refuse les images floues avant meme
qu'elles n'entrent dans le pipeline.
"""
from __future__ import annotations

import datetime as _dt
from pathlib import Path
from typing import Iterable, Iterator

import cv2
import numpy as np
from PIL import Image, ImageOps

from bibliobot.config import CAPTURES, Config

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".bmp", ".webp", ".tif", ".tiff", ".heic", ".heif"}

try:  # support optionnel des photos iPhone
    import pillow_heif  # type: ignore

    pillow_heif.register_heif_opener()
    HEIC_OK = True
except Exception:  # pragma: no cover
    HEIC_OK = False


def load_image(path: Path) -> np.ndarray:
    """Charge une image en BGR en respectant l'orientation EXIF.

    `cv2.imread` ignore le tag EXIF Orientation : une photo prise au telephone
    arriverait couchee et toutes les tranches seraient horizontales.
    """
    if path.suffix.lower() in {".heic", ".heif"} and not HEIC_OK:
        raise RuntimeError(
            f"{path.name} est un HEIC. Installe le support : pip install pillow-heif"
        )
    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im)
        im = im.convert("RGB")
        rgb = np.asarray(im)
    return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)


def iter_images(targets: Iterable[Path]) -> Iterator[Path]:
    """Developpe une liste de fichiers et/ou de dossiers en fichiers image."""
    for target in targets:
        if target.is_dir():
            for p in sorted(target.rglob("*")):
                if p.is_file() and p.suffix.lower() in IMAGE_EXT:
                    yield p
        elif target.is_file() and target.suffix.lower() in IMAGE_EXT:
            yield target


def sharpness(img: np.ndarray) -> float:
    """Variance du Laplacien : plus c'est haut, plus l'image est nette."""
    small = img
    h = img.shape[0]
    if h > 720:
        scale = 720.0 / h
        small = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    return float(cv2.Laplacian(gray, cv2.CV_64F).var())


def _frame_signature(img: np.ndarray) -> np.ndarray:
    """Petite empreinte d'image, pour mesurer si la scene a change."""
    small = cv2.resize(img, (32, 32), interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY).astype(np.float32) / 255.0
    return gray


def _scene_delta(a: np.ndarray | None, b: np.ndarray) -> float:
    if a is None:
        return 1.0
    return float(np.abs(a - b).mean())


def open_camera(cfg: Config) -> cv2.VideoCapture:
    # CAP_DSHOW evite les 3-5 s de latence d'ouverture de MSMF sous Windows
    cap = cv2.VideoCapture(cfg.camera_index, cv2.CAP_DSHOW)
    if not cap.isOpened():
        cap = cv2.VideoCapture(cfg.camera_index)
    if not cap.isOpened():
        raise RuntimeError(
            f"Impossible d'ouvrir la camera #{cfg.camera_index}. "
            "Essaie un autre index avec --camera 1"
        )
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, cfg.frame_width)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, cfg.frame_height)
    return cap


def assisted_capture(cfg: Config, session: str | None = None) -> Path:
    """Capture assistee. Retourne le dossier contenant les images gardees.

    Touches : ESPACE = capturer, A = auto-capture on/off, R = effacer la
    derniere, Q ou ECHAP = terminer.
    """
    session = session or _dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir = CAPTURES / session
    out_dir.mkdir(parents=True, exist_ok=True)

    cap = open_camera(cfg)
    auto = False
    last_sig: np.ndarray | None = None
    saved: list[Path] = []
    win = "BiblioBot - capture (ESPACE: photo | A: auto | R: annuler | Q: fin)"
    cv2.namedWindow(win, cv2.WINDOW_NORMAL)
    cv2.resizeWindow(win, 1280, 720)

    print("\n  ESPACE = capturer   A = auto-capture   R = annuler la derniere   Q = terminer")
    print("  Cadre environ 5 tranches par photo, arrete-toi avant de declencher.\n")

    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                print("[capture] flux interrompu")
                break

            sharp = sharpness(frame)
            crisp = sharp >= cfg.blur_threshold
            sig = _frame_signature(frame)
            delta = _scene_delta(last_sig, sig)

            preview = frame.copy()
            colour = (60, 200, 60) if crisp else (60, 60, 230)
            label = f"nettete {sharp:6.0f} / {cfg.blur_threshold:.0f}"
            state = "NET" if crisp else "FLOU - immobilise la camera"
            cv2.rectangle(preview, (0, 0), (preview.shape[1], 74), (25, 25, 25), -1)
            cv2.putText(preview, label, (14, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.8, colour, 2)
            cv2.putText(preview, state, (14, 62), cv2.FONT_HERSHEY_SIMPLEX, 0.7, colour, 2)
            cv2.putText(
                preview,
                f"{len(saved)} photo(s)   auto:{'ON' if auto else 'OFF'}",
                (preview.shape[1] - 340, 40),
                cv2.FONT_HERSHEY_SIMPLEX, 0.7, (230, 230, 230), 2,
            )
            cv2.imshow(win, preview)

            key = cv2.waitKey(1) & 0xFF
            shoot = key == 32
            if auto and crisp and delta >= cfg.auto_capture_delta:
                shoot = True

            if shoot:
                if not crisp:
                    print(f"  refusee (floue : {sharp:.0f} < {cfg.blur_threshold:.0f})")
                else:
                    path = out_dir / f"{len(saved) + 1:03d}.jpg"
                    cv2.imwrite(str(path), frame, [cv2.IMWRITE_JPEG_QUALITY, 95])
                    saved.append(path)
                    last_sig = sig
                    print(f"  + {path.name}  (nettete {sharp:.0f})")
                    # flash blanc bref pour confirmer visuellement
                    cv2.imshow(win, np.full_like(preview, 255))
                    cv2.waitKey(60)
            elif key in (ord("a"), ord("A")):
                auto = not auto
                print(f"  auto-capture {'activee' if auto else 'desactivee'}")
            elif key in (ord("r"), ord("R")) and saved:
                removed = saved.pop()
                removed.unlink(missing_ok=True)
                last_sig = None
                print(f"  - {removed.name} supprimee")
            elif key in (ord("q"), ord("Q"), 27):
                break
            if cv2.getWindowProperty(win, cv2.WND_PROP_VISIBLE) < 1:
                break
    finally:
        cap.release()
        cv2.destroyAllWindows()

    print(f"\n{len(saved)} image(s) enregistree(s) dans {out_dir}")
    return out_dir
