"""OCR des tranches.

Le texte d'une tranche est ecrit dans le sens de la hauteur. On teste donc les
deux rotations possibles (le sens de lecture varie : francais/allemand ecrivent
souvent de haut en bas, l'anglais de bas en haut) et on garde la meilleure
selon la confiance renvoyee par le moteur.

Deux moteurs sont supportes :
  - RapidOCR (defaut) : modeles PaddleOCR en ONNX, ~40 Mo, `pip install`, rien
    a installer au niveau systeme, et nettement plus robuste que Tesseract sur
    la typographie stylisee des couvertures de mangas ;
  - Tesseract (repli) : plus leger mais necessite l'executable systeme.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import cv2
import numpy as np

from bibliobot.config import Config


@dataclass
class OcrLine:
    text: str
    score: float
    cx: float
    cy: float
    height: float = 0.0    # hauteur de la boite : approxime le corps de la police


@dataclass
class SpineText:
    lines: list[str]
    scores: list[float]
    rotation: int          # 90 = sens horaire, -90 = antihoraire, 0 = horizontal
    raw: str
    heights: list[float] = field(default_factory=list)

    @property
    def mean_score(self) -> float:
        if not self.scores:
            return 0.0
        weights = [max(1, len(t)) for t in self.lines]
        return float(np.average(self.scores, weights=weights))


# --------------------------------------------------------------------------
# Moteurs
# --------------------------------------------------------------------------
class OcrEngine:
    """Interface commune aux moteurs."""

    name = "abstrait"

    def read(self, img: np.ndarray) -> list[OcrLine]:  # pragma: no cover
        raise NotImplementedError


class RapidOcrEngine(OcrEngine):
    name = "rapidocr"

    def __init__(self, cfg: Config) -> None:
        engine_cls = None
        try:  # variante historique, la plus repandue
            from rapidocr_onnxruntime import RapidOCR as engine_cls  # type: ignore
        except ImportError:
            try:  # paquet unifie plus recent
                from rapidocr import RapidOCR as engine_cls  # type: ignore
            except ImportError as exc:
                raise RuntimeError(
                    "RapidOCR absent. Installe-le :\n"
                    "    pip install rapidocr-onnxruntime\n"
                    "ou bascule sur Tesseract avec --backend tesseract"
                ) from exc

        # Deux reglages importants pour des tranches de livres :
        #
        # det_limit_side_len : par defaut le detecteur agrandit l'image jusqu'a
        #   736 px de petit cote. Une bande de tranche serait grossie six fois,
        #   pour un resultat plus lent ET moins bon (l'ordre des mots se melange).
        #
        # use_cls : le classifieur d'orientation corrige silencieusement les
        #   textes retournes a 180 deg. Utile en general, mais ici il rend les
        #   deux rotations equivalentes (0.97 contre 0.97) : on ne sait plus dans
        #   quel sens la tranche se lit, et la miniature sort a l'envers. Sans
        #   lui, la mauvaise rotation tombe a 0.00 et le choix devient net.
        #   On ne le garde que si l'on ne teste qu'une seule rotation (--fast).
        options = {
            "det_limit_side_len": cfg.det_limit_side_len,
            "use_cls": not cfg.try_both_rotations,
        }
        try:
            self._engine = engine_cls(**options)
        except TypeError:      # variante d'API qui n'accepte pas ces kwargs
            self._engine = engine_cls()

    def read(self, img: np.ndarray) -> list[OcrLine]:
        out = self._engine(img)
        # v1 renvoie (resultats, temps) ; v2 renvoie un objet a attributs
        result = out[0] if isinstance(out, tuple) else out
        if result is None:
            return []

        lines: list[OcrLine] = []
        if hasattr(result, "txts"):  # RapidOCR v2
            boxes = getattr(result, "boxes", None)
            txts = getattr(result, "txts", None) or []
            scores = getattr(result, "scores", None) or []
            for i, text in enumerate(txts):
                box = boxes[i] if boxes is not None and i < len(boxes) else None
                cx, cy, bh = _box_geometry(box, img)
                score = float(scores[i]) if i < len(scores) else 0.0
                lines.append(OcrLine(str(text), score, cx, cy, bh))
            return lines

        for item in result:  # RapidOCR v1 : [box, texte, score]
            try:
                box, text, score = item[0], item[1], item[2]
            except Exception:
                continue
            cx, cy, bh = _box_geometry(box, img)
            lines.append(OcrLine(str(text), float(score), cx, cy, bh))
        return lines


class TesseractEngine(OcrEngine):
    name = "tesseract"

    def __init__(self, cfg: Config) -> None:
        try:
            import pytesseract  # type: ignore
        except ImportError as exc:
            raise RuntimeError(
                "pytesseract absent. Installe-le :  pip install pytesseract\n"
                "et installe Tesseract lui-meme (voir le README)."
            ) from exc
        if cfg.tesseract_cmd:
            pytesseract.pytesseract.tesseract_cmd = cfg.tesseract_cmd
        self._pt = pytesseract
        self._lang = cfg.tesseract_lang

    def read(self, img: np.ndarray) -> list[OcrLine]:
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        data = self._pt.image_to_data(
            gray, lang=self._lang, config="--oem 3 --psm 7",
            output_type=self._pt.Output.DICT,
        )
        groups: dict[tuple, list[tuple[str, float, float, float, float]]] = {}
        for i, word in enumerate(data["text"]):
            word = (word or "").strip()
            if not word:
                continue
            try:
                conf = float(data["conf"][i])
            except (TypeError, ValueError):
                conf = -1.0
            if conf < 0:
                continue
            key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
            cx = data["left"][i] + data["width"][i] / 2.0
            cy = data["top"][i] + data["height"][i] / 2.0
            groups.setdefault(key, []).append(
                (word, conf / 100.0, cx, cy, float(data["height"][i]))
            )

        lines: list[OcrLine] = []
        for words in groups.values():
            words.sort(key=lambda w: w[2])
            text = " ".join(w[0] for w in words)
            lines.append(OcrLine(
                text,
                float(np.mean([w[1] for w in words])),
                float(np.mean([w[2] for w in words])),
                float(np.mean([w[3] for w in words])),
                float(np.max([w[4] for w in words])),
            ))
        return lines


def _box_geometry(box, img: np.ndarray) -> tuple[float, float, float]:
    """Centre (x, y) et hauteur d'une boite de texte."""
    if box is None:
        return img.shape[1] / 2.0, img.shape[0] / 2.0, float(img.shape[0])
    pts = np.asarray(box, dtype=np.float32).reshape(-1, 2)
    return (
        float(pts[:, 0].mean()),
        float(pts[:, 1].mean()),
        float(pts[:, 1].max() - pts[:, 1].min()),
    )


def build_engine(cfg: Config) -> OcrEngine:
    backend = (cfg.ocr_backend or "rapidocr").lower()
    if backend == "tesseract":
        return TesseractEngine(cfg)
    return RapidOcrEngine(cfg)


# --------------------------------------------------------------------------
# Pretraitement et lecture d'une tranche
# --------------------------------------------------------------------------
def enhance(img: np.ndarray) -> np.ndarray:
    """Egalise la luminance : rattrape les reflets sur les pelliculages brillants."""
    lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB)
    l, a, b = cv2.split(lab)
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    return cv2.cvtColor(cv2.merge((clahe.apply(l), a, b)), cv2.COLOR_LAB2BGR)


def _prepare(img: np.ndarray, rotation: int, target_h: int) -> np.ndarray:
    if rotation == 90:
        img = cv2.rotate(img, cv2.ROTATE_90_CLOCKWISE)
    elif rotation == -90:
        img = cv2.rotate(img, cv2.ROTATE_90_COUNTERCLOCKWISE)

    h = img.shape[0]
    if h < target_h:
        scale = min(4.0, target_h / max(1, h))
        img = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    # marge blanche : les modeles de detection de texte ratent le texte colle au bord
    return cv2.copyMakeBorder(img, 8, 8, 8, 8, cv2.BORDER_REPLICATE)


def _order_lines(lines: list[OcrLine], height: int) -> list[OcrLine]:
    """Ordre de lecture apres rotation : par bande horizontale, puis de gauche a droite."""
    band = max(1.0, height * 0.45)
    return sorted(lines, key=lambda l: (round(l.cy / band), l.cx))


def _quality(lines: list[OcrLine]) -> float:
    """Note une tentative : confiance ponderee par la quantite de texte utile."""
    if not lines:
        return 0.0
    total = 0.0
    chars = 0
    for line in lines:
        text = line.text.strip()
        useful = sum(1 for c in text if c.isalnum())
        if useful == 0:
            continue
        total += line.score * useful
        chars += useful
    if chars == 0:
        return 0.0
    base = total / chars
    # un resultat de 2 caracteres n'est pas fiable, meme a 0.99 de confiance
    return base * min(1.0, chars / 8.0)


def read_spine(
    img: np.ndarray, engine: OcrEngine, cfg: Config, prefer: int | None = None
) -> SpineText:
    candidates: list[int] = [90]
    if cfg.try_both_rotations:
        candidates.append(-90)
    h, w = img.shape[:2]
    if cfg.try_horizontal and w >= h * 0.55:
        candidates.append(0)   # livre large ou pris de face : texte deja horizontal

    # Les livres d'une meme etagere sont imprimes dans le même sens : en
    # commencant par la rotation qui a marche sur la tranche precedente, la
    # sortie anticipee se declenche des le premier essai.
    if prefer in candidates:
        candidates.remove(prefer)
        candidates.insert(0, prefer)

    enhanced = enhance(img)
    best: SpineText | None = None
    best_q = -1.0

    for rotation in candidates:
        prepared = _prepare(enhanced, rotation, cfg.ocr_target_height)
        try:
            lines = engine.read(prepared)
        except Exception as exc:  # un crop degenere ne doit pas tuer le scan
            print(f"    [ocr] echec rotation {rotation}: {exc}")
            continue
        lines = [l for l in lines if l.text.strip() and l.score >= cfg.ocr_min_score]
        quality = _quality(lines)
        if quality > best_q:
            ordered = _order_lines(lines, prepared.shape[0])
            best_q = quality
            best = SpineText(
                lines=[l.text.strip() for l in ordered],
                scores=[l.score for l in ordered],
                rotation=rotation,
                raw=" ".join(l.text.strip() for l in ordered),
                heights=[l.height for l in ordered],
            )
        if quality >= 0.85:   # inutile de tester les autres rotations
            break

    return best or SpineText(lines=[], scores=[], rotation=90, raw="")
