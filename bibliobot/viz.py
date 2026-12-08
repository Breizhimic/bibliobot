"""Images de debug : zones detectees + texte lu, pour juger la qualite d'un scan."""
from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from bibliobot.detect import Spine

_FONT_CANDIDATES = [
    "C:/Windows/Fonts/segoeui.ttf",
    "C:/Windows/Fonts/arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
]


def _font(size: int) -> ImageFont.ImageFont:
    for path in _FONT_CANDIDATES:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                continue
    return ImageFont.load_default()


def confidence_colour(conf: float) -> tuple[int, int, int]:
    """Vert / orange / rouge en RGB."""
    if conf >= 0.70:
        return (46, 170, 74)
    if conf >= 0.45:
        return (232, 150, 24)
    return (214, 60, 55)


def annotate(
    image: np.ndarray,
    spines: list[Spine],
    labels: list[str],
    confidences: list[float],
    debug: dict | None = None,
) -> np.ndarray:
    """Dessine les rangees, les tranches detectees et le texte lu."""
    rgb = cv2.cvtColor(image, cv2.COLOR_BGR2RGB)
    canvas = Image.fromarray(rgb)
    draw = ImageDraw.Draw(canvas, "RGBA")
    h, w = image.shape[:2]

    scale = max(1.0, h / 1400.0)
    font = _font(int(17 * scale))
    small = _font(int(14 * scale))
    thickness = max(2, int(2 * scale))

    if debug:
        for ya, yb in debug.get("rows", []):
            draw.line([(0, ya), (w, ya)], fill=(80, 140, 255, 180), width=thickness)
            draw.line([(0, yb), (w, yb)], fill=(80, 140, 255, 180), width=thickness)

    for spine, label, conf in zip(spines, labels, confidences):
        colour = confidence_colour(conf)
        draw.rectangle([spine.x0, spine.y0, spine.x1, spine.y1],
                       outline=colour + (255,), width=thickness)

        tag = f"{spine.index + 1}"
        draw.rectangle([spine.x0, spine.y0, spine.x0 + int(30 * scale), spine.y0 + int(24 * scale)],
                       fill=colour + (230,))
        draw.text((spine.x0 + int(6 * scale), spine.y0 + int(3 * scale)), tag,
                  fill=(255, 255, 255), font=small)

        # Texte lu, ecrit verticalement le long de la tranche mais limite au bas
        # de celle-ci : l'illustration reste visible pour la comparaison.
        text = (label or "?")[:34]
        length = max(60, int(spine.height * 0.55))
        strip = Image.new("RGBA", (length, int(24 * scale)), colour + (205,))
        ImageDraw.Draw(strip).text((6, int(2 * scale)), f"{text} [{conf:.2f}]",
                                   fill=(255, 255, 255), font=font)
        strip = strip.rotate(90, expand=True)
        px = min(max(0, spine.x0 + 2), max(0, w - strip.width))
        py = min(max(0, spine.y1 - strip.height - 4), max(0, h - strip.height))
        canvas.paste(strip, (px, py), strip)

    header = f"{len(spines)} tranche(s) detectee(s)"
    if debug and abs(debug.get("angle", 0.0)) > 0.01:
        header += f"   |   redressement {debug['angle']:+.1f} deg"
    draw.rectangle([0, 0, w, int(34 * scale)], fill=(20, 20, 20, 220))
    draw.text((10, int(7 * scale)), header, fill=(255, 255, 255), font=font)

    return cv2.cvtColor(np.asarray(canvas.convert("RGB")), cv2.COLOR_RGB2BGR)


def save_thumbnail(
    crop: np.ndarray, dest: Path, target_h: int = 120, rotation: int = 0, max_w: int = 560
) -> Path:
    """Miniature d'une tranche, redressee dans le sens de lecture.

    On applique la rotation retenue par l'OCR : le texte devient horizontal et
    la miniature est lisible d'un coup d'oeil. Une bande verticale de 120 px de
    haut, elle, ne permet de verifier aucun titre.
    """
    if rotation == 90:
        crop = cv2.rotate(crop, cv2.ROTATE_90_CLOCKWISE)
    elif rotation == -90:
        crop = cv2.rotate(crop, cv2.ROTATE_90_COUNTERCLOCKWISE)

    h, w = crop.shape[:2]
    scale = min(target_h / max(1, h), max_w / max(1, w))
    if scale < 1.0:
        crop = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    dest.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(dest), crop, [cv2.IMWRITE_JPEG_QUALITY, 82])
    return dest
