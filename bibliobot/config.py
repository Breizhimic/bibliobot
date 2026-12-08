"""Parametres de BiblioBot.

Tous les reglages sont surchargeables via un fichier `config.json` place a la
racine du projet. Exemple :

    {"min_spine_ratio": 0.03, "ocr_backend": "tesseract", "isbn_lookup": false}
"""
from __future__ import annotations

import json
from dataclasses import dataclass, asdict, fields
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
CAPTURES = DATA / "captures"
DEBUG_DIR = DATA / "debug"
THUMBS = DATA / "thumbs"
CACHE = DATA / "cache"
VUES = DATA / "vues"          # images d'etagere conservees pour la localisation
UPLOADS = DATA / "uploads"    # videos et photos recues depuis le telephone
CATALOGUE = DATA / "catalogue.json"
ISBN_CACHE = DATA / "isbn_cache.json"
EXCEL = ROOT / "bibliotheque.xlsx"
REVIEW_HTML = ROOT / "review.html"
CONFIG_FILE = ROOT / "config.json"


def ensure_dirs() -> None:
    for d in (DATA, CAPTURES, DEBUG_DIR, THUMBS, CACHE, VUES, UPLOADS):
        d.mkdir(parents=True, exist_ok=True)


@dataclass
class Config:
    # ---------- Lecture des tranches ----------
    #: "vision" = modele de vision local via Ollama (recommande) ; "ocr" = RapidOCR.
    #: Si Ollama ne repond pas, la lecture bascule seule sur l'OCR.
    lecteur: str = "vision"
    ollama_url: str = "http://127.0.0.1:11434"
    vlm_model: str = "qwen2.5vl:7b"
    vlm_timeout: float = 180.0
    #: tranches par requete : au-dela d'une dizaine, le modele saute des livres
    vlm_spines_per_chunk: int = 8
    #: taille (en pixels) a laquelle chaque portion est envoyee au modele. En
    #: dessous de 802 816 px, Ollama agrandit l'image et le modele repond dans
    #: le repere agrandi : on envoie donc directement a la bonne taille.
    vlm_pixels: int = 900_000
    vlm_aligner: bool = False
    #: repertoire de cache des reponses du modele (developpement : rejouer un
    #: scan sans relancer le modele). Vide = pas de cache.
    vlm_cache: str = ""

    # ---------- Video (scan au telephone) ----------
    #: cadence d'extraction des images de la video
    video_fps: float = 3.0
    video_max_frames: int = 400
    #: nettete minimale d'une image video (plus bas que pour une photo :
    #: une image extraite d'une video est naturellement plus douce)
    frame_blur_threshold: float = 45.0
    #: deplacement minimal entre deux images gardees, en fraction de la largeur.
    #: 0.25 fait apparaitre chaque livre sur ~4 images : de quoi voter et combler
    #: les livres sautes par la lecture IA sur une image.
    frame_min_shift_ratio: float = 0.25
    #: meme reglage pour le scanner integre, qui n'envoie qu'une image toutes les
    #: 650 ms : sur un balayage rapide (40 % de l'image entre deux envois), 0.25
    #: ne gardait que 6 images sur 14 et un livre n'etait vu qu'une fois.
    sequence_min_shift_ratio: float = 0.15

    # ---------- Capture ----------
    camera_index: int = 0
    frame_width: int = 1920
    frame_height: int = 1080
    #: variance du Laplacien en dessous de laquelle une image est jugee floue
    blur_threshold: float = 60.0
    #: en auto-capture, difference minimale avec la derniere image gardee
    auto_capture_delta: float = 0.18

    # ---------- Detection des tranches ----------
    #: redresse l'image si les tranches ne sont pas parfaitement verticales
    deskew: bool = True
    max_deskew_deg: float = 8.0
    #: decoupe la photo en rangees d'etagere avant de chercher les tranches
    detect_shelf_rows: bool = True
    shelf_row_min_height: int = 140
    max_shelf_rows: int = 8
    #: largeur d'une tranche, en fraction de la hauteur de la rangee
    min_spine_ratio: float = 0.04
    max_spine_ratio: float = 0.55
    #: re-decoupe les blocs trop larges (series aux maquettes identiques)
    split_wide_segments: bool = True

    # ---------- OCR ----------
    ocr_backend: str = "rapidocr"          # "rapidocr" | "tesseract"
    tesseract_cmd: str = ""                 # chemin vers tesseract.exe si besoin
    tesseract_lang: str = "fra+eng"
    ocr_min_score: float = 0.35
    #: taille imposee au petit cote par le detecteur RapidOCR.
    #: 736 (defaut du moteur) agrandit six fois une bande de tranche :
    #: plus lent, et l'ordre des mots se melange. 192 est plus rapide et plus sur.
    det_limit_side_len: int = 192
    #: hauteur cible de la bande de texte apres rotation (px)
    ocr_target_height: int = 96
    try_both_rotations: bool = True
    try_horizontal: bool = True

    # ---------- Nettoyage / regroupement ----------
    series_fuzzy_threshold: int = 84
    min_confidence_auto: float = 0.70
    min_confidence_keep: float = 0.25

    # ---------- Codes-barres / ISBN ----------
    isbn_lookup: bool = True

    # ---------- Catalogues en ligne (BnF, Open Library) ----------
    #: verifie titre et auteur de chaque livre scanne ; seuls les mots du titre
    #: et le nom de l'auteur lus partent sur Internet
    catalogues_en_ligne: bool = True
    catalogue_timeout: float = 20.0

    # ---------- Divers ----------
    thumb_height: int = 120
    use_cache: bool = True

    @classmethod
    def load(cls, path: Path | None = None) -> "Config":
        cfg = cls()
        path = path or CONFIG_FILE
        if path.exists():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except Exception as exc:  # pragma: no cover
                print(f"[config] {path.name} illisible ({exc}), valeurs par defaut utilisees")
                return cfg
            known = {f.name for f in fields(cls)}
            for key, value in raw.items():
                if key in known:
                    setattr(cfg, key, value)
                else:
                    print(f"[config] cle inconnue ignoree : {key}")
        return cfg

    def dump(self, path: Path | None = None) -> None:
        path = path or CONFIG_FILE
        path.write_text(json.dumps(asdict(self), indent=2, ensure_ascii=False), encoding="utf-8")

    def signature(self) -> str:
        """Empreinte des parametres qui influencent la detection et l'OCR.

        Sert de cle de cache : si l'un d'eux change, les images sont retraitees.
        """
        keys = [
            "deskew", "max_deskew_deg", "detect_shelf_rows", "shelf_row_min_height",
            "min_spine_ratio", "max_spine_ratio", "split_wide_segments",
            "ocr_backend", "tesseract_lang", "ocr_min_score", "ocr_target_height",
            "det_limit_side_len",
            "try_both_rotations", "try_horizontal",
        ]
        return "|".join(f"{k}={getattr(self, k)}" for k in keys)
