"""Scan d'une etagere : images du telephone -> livres localises.

Trois entrees possibles, par ordre de qualite :

- **sequence** : images fixes captees par le scanner integre a l'app pendant que
  tu balaies l'etagere. Pleine resolution de la camera, aucune recompression.
- **video** : fichier video envoye. Attention, iOS la recompresse (souvent en
  480x360) quand elle vient de la phototheque : on le detecte et on previent.
- **photos** : photos separees, prises de gauche a droite.

Sequence et video partagent la suite : selection des images nettes, recalage
de la camera, lecture de chaque image, puis vote entre images (assemble).
"""
from __future__ import annotations

import datetime as _dt
import re
import shutil
from pathlib import Path
from typing import Callable, Iterable

import cv2
import numpy as np
from rapidfuzz import fuzz

from bibliobot.assemble import Sighting, assemble
from bibliobot.capture import load_image
from bibliobot.config import THUMBS, VUES, Config
from bibliobot.detect import Spine, deskew, detect_spines
from bibliobot.parse import Book, clean_text, key_form, parse_spine
from bibliobot.vlm import COLLECTIONS, marque_vers_tome, tome_dans_texte  # noqa: F401 (reexport)
from bibliobot.video import Frame, frames_from_video, probe_resolution, select_frames
from bibliobot.viz import annotate, save_thumbnail

Progress = Callable[[str, float], None]

#: en dessous, le texte d'une tranche fait quelques pixels : lecture impossible
RESOLUTION_MINIMALE = 1000


def _noop(_message: str, _ratio: float) -> None:
    return None


def new_scan_id() -> str:
    return _dt.datetime.now().strftime("%Y%m%d_%H%M%S")


# --------------------------------------------------------------------------
# Lecture des images
# --------------------------------------------------------------------------
class _Lecteur:
    """Choisit le lecteur au premier usage et bascule sur l'OCR si besoin."""

    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.alertes: list[str] = []
        self.nom = "ocr"
        self._vision = None
        self._ocr = None

        if cfg.lecteur == "vision":
            from bibliobot.vlm import VlmReader

            lecteur = VlmReader(cfg)
            ok, message = lecteur.available()
            if ok:
                self._vision = lecteur
                self.nom = "vision"
            else:
                self.alertes.append(
                    f"Lecture IA indisponible ({message}) : lecture OCR, bien moins fiable."
                )

    def lire(self, image: np.ndarray, vue: str, scan_id: str,
             frame: Frame) -> tuple[list[Sighting], list[Book], np.ndarray, dict]:
        """Lit une image. Retourne (lectures, livres, image redressee, debug)."""
        straight, angle = deskew(image, self.cfg)
        if self._vision is not None:
            rangees = self._vision.rangees(straight)
            spines, _, dbg = detect_spines(straight, self.cfg,
                                           rows=[(y0, y1) for _, y0, _, y1 in rangees],
                                           redressee=True)
            dbg.update(angle=angle, rangees=rangees)
            vus, livres = self._lire_vision(straight, spines, rangees, vue, scan_id, frame)
        else:
            spines, _, dbg = detect_spines(straight, self.cfg, redressee=True)
            dbg["angle"] = angle
            vus, livres = self._lire_ocr(spines, vue, scan_id, frame)
        return vus, livres, straight, dbg

    # ---- modele de vision ------------------------------------------------
    def _lire_vision(self, image, spines, rangees, vue, scan_id, frame):
        sightings: list[Sighting] = []
        livres: list[Book] = []
        lus = self._vision.read_frame(image, spines, rangees)
        lus += self._vision.combler_trous(image, lus, rangees)
        for rang, lu in enumerate(lus):
            livre = lu.to_book()
            if not livre.titre:
                continue
            livre.source = vue
            x1, y1, x2, y2 = lu.bbox
            thumb = f"{scan_id}_{frame.index:04d}_{rang:03d}.jpg"
            save_thumbnail(image[y1:y2, x1:x2], THUMBS / thumb, self.cfg.thumb_height,
                           rotation=lu.rotation)
            livres.append(livre)
            vu = _sighting(livre, frame, lu.bbox, vue, thumb)
            vu.portion = lu.portion
            sightings.append(vu)
        return sightings, livres

    # ---- OCR de secours ----------------------------------------------------
    def _lire_ocr(self, spines, vue, scan_id, frame):
        from bibliobot.ocr import build_engine, read_spine

        if self._ocr is None:
            self._ocr = build_engine(self.cfg)
        sightings: list[Sighting] = []
        livres: list[Book] = []
        prefer: int | None = None
        for spine in spines:
            text = read_spine(spine.image, self._ocr, self.cfg, prefer=prefer)
            if text.lines:
                prefer = text.rotation
            livre = parse_spine(text.lines, text.scores, text.heights)
            livre.source = vue
            thumb = f"{scan_id}_{frame.index:04d}_{spine.index:03d}.jpg"
            save_thumbnail(spine.image, THUMBS / thumb, self.cfg.thumb_height,
                           rotation=text.rotation)
            livres.append(livre)
            sightings.append(_sighting(livre, frame, spine.bbox, vue, thumb))
        return sightings, livres


def _sighting(livre: Book, frame: Frame, bbox, vue: str, thumb: str) -> Sighting:
    x1, y1, x2, y2 = bbox
    return Sighting(
        book=livre,
        scene_x=frame.offset + (x1 + x2) / 2.0,
        scene_y=frame.drift + (y1 + y2) / 2.0,
        width=float(x2 - x1),
        height=float(y2 - y1),
        frame=vue,
        bbox=tuple(int(v) for v in bbox),
        thumb=thumb,
        area=float((x2 - x1) * (y2 - y1)),
    )


def _sightings_from_frames(
    frames: list[Frame],
    cfg: Config,
    scan_id: str,
    progress: Progress,
    debug_dir: Path | None = None,
) -> tuple[list[Sighting], list[str], "_Lecteur"]:
    lecteur = _Lecteur(cfg)
    vues_dir = VUES / scan_id
    vues_dir.mkdir(parents=True, exist_ok=True)

    sightings: list[Sighting] = []
    for i, frame in enumerate(frames):
        progress(f"lecture de l'image {i + 1}/{len(frames)}"
                 + (" (IA)" if lecteur.nom == "vision" else ""),
                 0.12 + 0.8 * i / max(1, len(frames)))
        image = load_image(frame.path)
        vue = f"{frame.path.stem}.jpg"
        vus, livres, straight, dbg = lecteur.lire(image, vue, scan_id, frame)
        sightings.extend(vus)

        # l'image redressee est celle ou les cadres sont valides : c'est elle
        # qu'on garde pour pouvoir entourer une tranche plus tard
        cv2.imwrite(str(vues_dir / vue), straight, [cv2.IMWRITE_JPEG_QUALITY, 85])

        if debug_dir is not None:
            debug_dir.mkdir(parents=True, exist_ok=True)
            boites = [Spine(k, 0, *s.bbox, image=np.zeros((1, 1, 3), np.uint8))
                      for k, s in enumerate(vus)]
            annotated = annotate(straight, boites, [b.titre for b in livres],
                                 [b.confiance for b in livres], dbg)
            cv2.imwrite(str(debug_dir / f"{frame.path.stem}_debug.jpg"), annotated,
                        [cv2.IMWRITE_JPEG_QUALITY, 85])

    return sightings, lecteur.alertes, lecteur


def _alerte_resolution(largeur: int, hauteur: int, origine: str) -> str | None:
    if min(largeur, hauteur) >= RESOLUTION_MINIMALE * 0.72 and max(largeur, hauteur) >= RESOLUTION_MINIMALE:
        return None
    return (
        f"{origine} recue en {largeur}x{hauteur} : trop petit pour lire les tranches. "
        + ("iOS recompresse les videos choisies dans Photos. Utilise le bouton "
           "« Scanner l'étagère » de l'app, ou choisis la vidéo via Fichiers."
           if origine == "Video" else
           "Rapproche-toi de l'etagere.")
    )


def _finaliser(sightings, alertes, lecteur: _Lecteur, meuble, etagere, progress,
               extra) -> tuple[list[Book], dict]:
    progress("regroupement et vote entre images", 0.94)
    livres, stats = assemble(sightings, meuble=meuble, etagere=etagere)
    if lecteur._vision is not None and livres:
        stats["tomes_relus"] = _completer_tomes(livres, lecteur._vision,
                                                VUES / extra.get("scan_id", ""), progress)
        stats["tomes_suite"] = suite_de_volumes(livres)
    stats.update(extra)
    stats["lecteur"] = lecteur.nom
    stats["alertes"] = alertes
    return livres, stats


# --------------------------------------------------------------------------
# Relecture ciblee des tomes
# --------------------------------------------------------------------------
_INDICE_NUMERO = re.compile(r"[A-Za-zÀ-ÿ]{3,}\s+\d{1,2}(?!\d)")


def _candidats_tome(livres: list[Book]) -> dict[int, str]:
    """Livres sans tome dont le numero est probablement imprime. {rang: motif}."""
    candidats: dict[int, str] = {}
    for i, b in enumerate(livres):
        if b.tome is not None:
            continue
        forme = key_form(b.serie or b.titre)
        voisins = [livres[j] for j in (i - 1, i + 1) if 0 <= j < len(livres)]
        if any(key_form(v.serie or v.titre) == forme for v in voisins):
            candidats[i] = "identiques"      # « LOVECRAFT » x3 : seul le numero les distingue
        elif b.serie and key_form(b.serie) != key_form(b.titre):
            candidats[i] = "serie"           # volume de serie dont le numero n'a pas ete lu
        elif _INDICE_NUMERO.search(b.texte_ocr or ""):
            candidats[i] = "serie"           # « Heroic Fantasy 2 » lu quelque part
    return candidats


def suite_de_volumes(livres: list[Book]) -> int:
    """Rend coherente une suite de volumes identiques cote a cote.

    Trois « LOVECRAFT » lus 1, 3, 3 (un voisin deborde dans la relecture) : le
    premier et le dernier encadrent exactement la suite, le milieu est donc le 2.
    On ne corrige que ce cas strict, et la fiche est marquee.
    """
    corriges = 0
    i = 0
    while i < len(livres):
        forme = key_form(livres[i].serie or livres[i].titre)
        j = i
        while j + 1 < len(livres) and key_form(livres[j + 1].serie or livres[j + 1].titre) == forme:
            j += 1
        suite = livres[i:j + 1]
        premier, dernier = suite[0].tome, suite[-1].tome
        if (len(suite) >= 3 and premier is not None and dernier is not None
                and dernier - premier == len(suite) - 1):
            for k, b in enumerate(suite):
                if b.tome != premier + k:
                    b.tome = premier + k
                    b.notes = f"{b.notes} tome deduit de la suite".strip()
                    b.confiance = min(b.confiance, 0.6)
                    corriges += 1
        i = j + 1
    return corriges


def _completer_tomes(livres: list[Book], vision, vues_dir: Path, progress: Progress) -> int:
    """Relit, tranche par tranche, le numero des volumes ou il a manque.

    Garde-fous, parce qu'une relecture peut aussi se tromper :
    - le texte relu doit contenir le titre deja retenu (sinon le cadre est
      decale et c'est le voisin qui a ete relu) ;
    - on ne cherche un numero que la ou il a un sens : volumes identiques cote a
      cote, ou livre d'une serie. Un roman Presses Pocket porte un petit chiffre
      dans le logo de l'editeur, qui n'est pas un tome.
    """
    candidats = _candidats_tome(livres)
    relus = 0
    images: dict[str, np.ndarray | None] = {}
    for n, (i, motif) in enumerate(sorted(candidats.items())):
        b = livres[i]
        progress(f"relecture des tomes {n + 1}/{len(candidats)}", 0.95)
        if not b.vue or not b.bbox:
            continue
        if b.vue not in images:
            images[b.vue] = cv2.imread(str(vues_dir / b.vue))
        image = images[b.vue]
        if image is None:
            continue
        x1, y1, x2, y2 = b.bbox
        # marge faible : sur des volumes identiques, une marge de 25 % laissait
        # entrer les « *** » du voisin et donnait le meme tome a deux livres
        marge = int(0.08 * (x2 - x1))
        tranche = image[max(0, y1 - 20):y2 + 20, max(0, x1 - marge):x2 + marge]
        if tranche.size == 0:
            continue

        lu = vision.relire_tranche(tranche)
        if not lu:
            continue
        texte = key_form(f"{lu.get('texte_vu', '')} {lu.get('titre', '')} {lu.get('serie', '')}")
        attendu = key_form(b.titre)
        if not attendu or fuzz.partial_ratio(attendu, texte) < 85:
            continue
        serie = clean_text(str(lu.get("serie", "")))
        tome = marque_vers_tome(str(lu.get("marque_tome", "")))
        # Le modele recopie souvent la marque dans texte_vu sans remplir
        # marque_tome (« LOVECRAFT ** BOUQUINS ») : on la cherche nous-memes.
        serie_texte, tome_texte = tome_dans_texte(str(lu.get("texte_vu", "")), b)
        # « Heroic Fantasy 2 » lu dans le texte l'emporte sur une marque isolee,
        # qui peut etre le chiffre du logo Presses Pocket
        if tome is None or (serie_texte and tome_texte is not None):
            tome = tome_texte if tome_texte is not None else tome
        if not serie or key_form(serie) in COLLECTIONS or key_form(serie) == attendu:
            serie = serie_texte or ""
        if tome is None:
            continue

        if motif == "serie" and key_form(b.serie or b.titre) == attendu:
            if not serie:
                continue                     # aucun nom de serie : chiffre douteux
            b.serie = serie
            if key_form(serie) in key_form(b.auteur):
                b.auteur = ""                # « Heroic Fantasy 2 » avait ete pris pour l'auteur
        b.tome = tome
        b.notes = f"{b.notes} tome relu sur la tranche".strip()
        relus += 1
    return relus


# --------------------------------------------------------------------------
# Points d'entree
# --------------------------------------------------------------------------
def scan_sequence(
    paths: Iterable[Path],
    meuble: str,
    etagere: str,
    cfg: Config,
    progress: Progress | None = None,
    debug: bool = False,
    scan_id: str | None = None,
) -> tuple[list[Book], dict]:
    """Images captees par le scanner integre, dans l'ordre du balayage."""
    progress = progress or _noop
    scan_id = scan_id or new_scan_id()
    ordonnees = sorted(paths)
    if not ordonnees:
        return [], {"erreur": "aucune image recue", "alertes": []}

    progress("choix des images nettes", 0.04)
    frames = select_frames(ordonnees, cfg, ratio=cfg.sequence_min_shift_ratio)

    alertes: list[str] = []
    premiere = cv2.imread(str(frames[0].path))
    if premiere is not None:
        alerte = _alerte_resolution(premiere.shape[1], premiere.shape[0], "Image")
        if alerte:
            alertes.append(alerte)

    debug_dir = (VUES / scan_id / "debug") if debug else None
    sightings, alertes_lecture, lecteur = _sightings_from_frames(
        frames, cfg, scan_id, progress, debug_dir)
    return _finaliser(sightings, alertes + alertes_lecture, lecteur, meuble, etagere, progress,
                      {"images": len(frames), "recues": len(ordonnees), "scan_id": scan_id})


def scan_video(
    video: Path,
    meuble: str,
    etagere: str,
    cfg: Config,
    progress: Progress | None = None,
    debug: bool = False,
    scan_id: str | None = None,
) -> tuple[list[Book], dict]:
    """Chaine complete pour une video d'etagere."""
    progress = progress or _noop
    scan_id = scan_id or new_scan_id()
    work = VUES / f"_tmp_{scan_id}"

    alertes: list[str] = []
    largeur, hauteur = probe_resolution(video)
    if largeur and hauteur:
        alerte = _alerte_resolution(largeur, hauteur, "Video")
        if alerte:
            alertes.append(alerte)

    try:
        progress("extraction des images de la video", 0.04)
        frames = frames_from_video(video, work, cfg)
        if not frames:
            return [], {"erreur": "aucune image exploitable dans la video", "alertes": alertes}

        debug_dir = (VUES / scan_id / "debug") if debug else None
        sightings, alertes_lecture, lecteur = _sightings_from_frames(
            frames, cfg, scan_id, progress, debug_dir)
        return _finaliser(sightings, alertes + alertes_lecture, lecteur, meuble, etagere,
                          progress, {"images": len(frames), "scan_id": scan_id,
                                     "source": video.name,
                                     "resolution": f"{largeur}x{hauteur}"})
    finally:
        shutil.rmtree(work, ignore_errors=True)


def scan_photos(
    paths: Iterable[Path],
    meuble: str,
    etagere: str,
    cfg: Config,
    progress: Progress | None = None,
    debug: bool = False,
    scan_id: str | None = None,
) -> tuple[list[Book], dict]:
    """Photos separees, prises de gauche a droite.

    Sans balayage continu, le deplacement entre deux photos n'est pas mesurable de
    facon fiable : chaque photo est placee a la suite de la precedente. Un livre
    visible sur deux photos donne deux lectures, fusionnees ensuite par titre et
    tome au moment de l'enregistrement.
    """
    progress = progress or _noop
    scan_id = scan_id or new_scan_id()
    frames: list[Frame] = []
    offset = 0.0
    for i, path in enumerate(sorted(paths)):
        image = cv2.imread(str(path))
        largeur = image.shape[1] if image is not None else 2000
        frames.append(Frame(path=path, index=i, sharpness=0.0, offset=offset))
        offset += largeur * 1.05

    debug_dir = (VUES / scan_id / "debug") if debug else None
    sightings, alertes, lecteur = _sightings_from_frames(frames, cfg, scan_id, progress, debug_dir)
    return _finaliser(sightings, alertes, lecteur, meuble, etagere, progress,
                      {"images": len(frames), "scan_id": scan_id})
