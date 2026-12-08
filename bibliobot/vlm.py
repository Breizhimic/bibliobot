"""Lecture des tranches par un modele de vision local (Ollama).

Pourquoi un modele de vision plutot que l'OCR + des regles : sur une vraie
bibliotheque, l'OCR bute sur trois choses que des regles ne rattrapent pas.

- **Le tome est souvent imprime a l'horizontale** en haut de la tranche, alors
  que le titre est vertical. L'OCR tourne la tranche pour lire le titre et rend
  le numero illisible.
- **Titre et auteur se ressemblent** : sur un Pocket, « H. P. Lovecraft » est
  aussi gros que le titre. Aucune regle de taille ou de longueur ne tranche.
- **BD, mangas et romans n'ont pas la meme mise en page.**

Mesure sur de vraies images (360x480, video recompressee par iOS) : l'OCR sortait
« LOVECRAFT » comme titre de trois livres differents et aucun tome ; qwen2.5vl a lu
10 titres sur 10 d'une etagere de romans et les tomes 5 a 9 d'une serie de BD.

Tout reste local : Ollama tourne sur ce PC, rien ne part sur Internet.
"""
from __future__ import annotations

import base64
import hashlib
import re
import json
import math
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
import requests
from rapidfuzz import fuzz

from bibliobot.config import Config
from bibliobot.detect import Spine
from bibliobot.parse import ROMAN, Book, clean_text, extract_volume, key_form

_SCHEMA = {
    "type": "object",
    "properties": {
        "livres": {
            "type": "array",
            "maxItems": 14,
            "items": {
                "type": "object",
                "properties": {
                    "bbox_2d": {"type": "array", "items": {"type": "integer"},
                                "minItems": 4, "maxItems": 4},
                    "serie": {"type": "string"},
                    "titre": {"type": "string"},
                    "auteur": {"type": "string"},
                    "tome": {"type": ["integer", "null"]},
                    "sens": {"type": "string", "enum": ["haut_vers_bas", "bas_vers_haut", "horizontal"]},
                    "lisible": {"type": "boolean"},
                },
                "required": ["bbox_2d", "serie", "titre", "auteur", "tome", "sens", "lisible"],
            },
        }
    },
    "required": ["livres"],
}

_CONSIGNE = (
    "Image de {w}x{h} pixels : une portion d'etagere, livres vus par la tranche "
    "(BD, mangas ou romans). Liste CHAQUE tranche physique de gauche a droite, une seule "
    "fois chacune, meme si elle est coupee au bord de l'image.\n"
    "Pour chaque tranche :\n"
    "- bbox_2d : [x1, y1, x2, y2] en pixels de cette image ;\n"
    "- serie : nom de la serie pour une BD ou un manga, sinon chaine vide ;\n"
    "- titre : titre du volume tel qu'imprime (pour un roman, son titre). N'y mets JAMAIS "
    "le nom de l'auteur, meme s'il est ecrit sur la meme ligne (ex. « h.p. lovecraft / "
    "je suis d'ailleurs » -> titre « Je suis d'ailleurs ») ;\n"
    "- auteur : nom(s) imprime(s) sur CETTE tranche. Ne recopie jamais l'auteur d'une "
    "tranche voisine ; si un nom est trop petit pour etre lu avec certitude, laisse vide ;\n"
    "- tome : numero du volume. Il est souvent petit, horizontal, en haut ou en bas de la "
    "tranche, parfois ecrit en asterisques (* = 1, ** = 2, *** = 3). Un numero de "
    "collection a 4 chiffres (ex. 5313) n'est pas un tome. null si absent ;\n"
    "- sens : sens de lecture du titre ;\n"
    "- lisible : false si tu ne peux rien lire de fiable (laisse alors les textes vides).\n"
    "Ne recopie JAMAIS le titre d'une tranche voisine sur une tranche que tu n'arrives "
    "pas a lire : marque-la lisible=false.\n"
    "N'invente rien. Reponds uniquement en JSON."
)

_SCHEMA_TRANCHE = {
    "type": "object",
    "properties": {
        "texte_vu": {"type": "string"},
        "serie": {"type": "string"},
        "titre": {"type": "string"},
        "marque_tome": {"type": "string"},
    },
    "required": ["texte_vu", "serie", "titre", "marque_tome"],
}

_CONSIGNE_TRANCHE = (
    "Image de {w}x{h} pixels : la tranche d'UN livre, au centre (les bords peuvent montrer "
    "un bout des livres voisins, ignore-les).\n"
    "- texte_vu : tout le texte imprime sur cette tranche, dans l'ordre ;\n"
    "- serie : serie ou anthologie numerotee (BD, manga, « Heroic Fantasy 2 » -> Heroic "
    "Fantasy), sinon vide. Un editeur ou une collection (SF, J'ai lu, Pocket, Bouquins, "
    "Denoel) n'est pas une serie ;\n"
    "- titre : titre du livre, sans le nom de l'auteur ;\n"
    "- marque_tome : la marque de numero de volume telle qu'imprimee (« 3 », « III », "
    "« *** », « T.2 »), vide si aucune. Un numero de collection a 4 chiffres (5313) ou le "
    "petit chiffre dans le logo de l'editeur n'est pas un tome.\n"
    "Reponds uniquement en JSON."
)

_SCHEMA_RANGEES = {
    "type": "object",
    "properties": {
        "rangees": {
            "type": "array",
            "maxItems": 4,
            "items": {
                "type": "object",
                "properties": {
                    "bbox_2d": {"type": "array", "items": {"type": "integer"},
                                "minItems": 4, "maxItems": 4},
                },
                "required": ["bbox_2d"],
            },
        }
    },
    "required": ["rangees"],
}

_CONSIGNE_RANGEES = (
    "Image de {w}x{h} pixels prise devant une etagere. Donne la boite englobante "
    "[x1, y1, x2, y2] de chaque rangee de livres ranges debout cote a cote sur une meme "
    "planche, en englobant les tranches entieres (du haut du plus grand livre jusqu'a la "
    "planche). Ignore les objets, cables, planches vides, et les livres dont on ne voit "
    "qu'un petit bout. Reponds uniquement en JSON."
)


#: editeurs et collections generales, sous forme key_form : jamais un titre,
#: une serie ou un auteur
COLLECTIONS = {
    "sf", "sfantasy", "fantasy", "sciencefiction", "jailu", "pocket", "pressespocket",
    "folio", "foliosf", "bouquins", "denoel", "presencedufutur", "livredepoche",
    "lelivredepoche", "1018", "points", "gallimard", "flammarion", "robertlaffont",
    "albinmichel", "actessud", "bragelonne", "milady", "glenat", "kana", "pika", "kurokawa",
    "kioon", "dargaud", "dupuis", "casterman", "delcourt", "soleil", "lelombard",
    "lombard", "futuropolis", "panini", "urban", "urbancomics", "tonkam",
    "akata", "ankama", "hachette", "nathan", "pressesdelacite", "fleuvenoir", "marabout",
}


@dataclass
class VlmBook:
    serie: str
    titre: str
    auteur: str
    tome: int | None
    bbox: tuple[int, int, int, int]      # dans le repere de l'image complete
    sens: str
    lisible: bool
    portion: tuple[int, int] = (0, 0)    # portion d'image lue (x0, x1)

    @property
    def rotation(self) -> int:
        """Rotation qui met le titre a l'endroit (convention de viz.save_thumbnail)."""
        if self.sens == "bas_vers_haut":
            return 90
        if self.sens == "horizontal":
            return 0
        return -90

    def to_book(self) -> Book:
        serie = clean_text(self.serie)
        auteur = clean_text(self.auteur)
        titre = sans_auteur(clean_text(self.titre), auteur)
        # Logo d'editeur lu comme un livre (« J'AI LU » en haut d'une tranche) ou
        # collection prise pour une serie (« SF ») : sans ce filtre, le logo
        # devient une fiche et la serie « SF » empeche de regrouper les lectures.
        if key_form(serie) in COLLECTIONS:
            serie = ""
        if key_form(titre) in COLLECTIONS:
            titre = ""
        if key_form(auteur) in COLLECTIONS:
            auteur = ""
        tome = self.tome if (self.tome is not None and 0 < self.tome < 400) else None

        # Le modele laisse parfois le numero dans le texte (« MONSTER 5 », tome
        # null) : sans cette reprise, le tome est perdu et la serie se dedouble
        # en « MONSTER » et « MONSTER5 ».
        if tome is None:
            for champ in ("serie", "titre"):
                valeur = serie if champ == "serie" else titre
                if not valeur:
                    continue
                lu, reste = extract_volume(valeur)
                if lu is not None and len(key_form(reste)) >= 3:
                    tome = lu
                    if champ == "serie":
                        serie = reste
                        if titre == valeur:
                            titre = reste
                    else:
                        titre = reste
                    break

        livre = Book(
            titre=titre or serie,
            serie=serie or titre,
            tome=tome,
            auteur=auteur,
            texte_ocr=" | ".join(x for x in (serie, titre, auteur) if x)
            + (f" | T.{tome}" if tome is not None else ""),
            origine="vision",
        )
        livre.confiance = _confiance(livre, self.lisible)
        return livre


def marque_vers_tome(marque: str) -> int | None:
    """« *** » -> 3, « III » -> 3, « T.2 » -> 2, « 12 » -> 12."""
    m = (marque or "").strip().lower().replace(" ", "")
    if re.fullmatch(r"\*{1,6}", m):
        return len(m)
    if m in ROMAN:
        return ROMAN[m]
    chiffres = re.fullmatch(r"(?:t\.?|tome|vol\.?|n°|no\.?|#)?(\d{1,3})", m)
    if chiffres and 0 < int(chiffres.group(1)) < 400:
        return int(chiffres.group(1))
    return None


_MOT = r"[A-Za-zÀ-ÿ][A-Za-zÀ-ÿ'’\-]+"
_SERIE_NUMERO = re.compile(rf"({_MOT}(?:\s+{_MOT}){{0,2}})\s+(\d{{1,2}})(?!\d)")


def tome_dans_texte(texte: str, livre: Book) -> tuple[str | None, int | None]:
    """Serie et numero trouves dans le texte relu d'une tranche.

    - asterisques isoles (« ** ») : numero des volumes Bouquins, Pleiade... ;
    - « Heroic Fantasy 2 » : nom de serie suivi d'un numero. Ecarte quand les
      mots sont le nom de l'auteur (« A. Derleth 5 » : le 5 est celui du logo
      Presses Pocket) ou une collection.
    """
    etoiles = re.findall(r"(?<!\*)\*{1,6}(?!\*)", texte.replace(" ", ""))
    if etoiles:
        return None, len(max(set(etoiles), key=etoiles.count))

    titre = key_form(livre.titre)
    auteur = key_form(livre.auteur)
    for mots, numero in _SERIE_NUMERO.findall(texte):
        cle = key_form(mots)
        # (l'« auteur » peut etre la serie elle-meme, mal rangee : « Heroic Fantasy 2 »)
        faux_auteur = auteur == cle + numero
        if len(cle) < 3 or cle in COLLECTIONS or (
                auteur and not faux_auteur and (cle in auteur or auteur in cle)):
            continue
        if cle == titre or cle == key_form(livre.serie):
            return None, int(numero)         # « MONSTER 5 » : le numero suit le titre de serie
        if cle not in titre:
            return clean_text(mots), int(numero)
    return None, None


def sans_auteur(titre: str, auteur: str) -> str:
    """Retire le nom d'auteur colle en tete du titre.

    Les tranches Denoel impriment « h.p. lovecraft / je suis d'ailleurs » sur une
    seule ligne ; le modele recopie parfois le tout. Sans ce nettoyage, le meme
    livre produit deux cles differentes et donc un doublon.
    """
    mots = titre.split()
    cible = key_form(auteur)

    # Filet quand l'auteur a ete mal lu (ex. l'editeur « Denoel » pris pour
    # l'auteur) : un titre qui commence par des initiales suivies d'un nom
    # (« H.P. Lovecraft dans l'abime du temps ») porte l'auteur en tete.
    initiales = re.match(r"^(?:[A-Za-z]\.\s?){1,3}\s?[A-Za-zÀ-ÿ'\-]{3,}\s+(.+)$", titre)
    if initiales and len(key_form(initiales.group(1))) >= 6:
        return initiales.group(1).strip(" -/|:")

    if not cible or len(mots) < 2:
        return titre
    for k in range(1, len(mots)):
        tete = key_form(" ".join(mots[:k]))
        # egal, a une faute d'OCR pres (« lovecroft »), ou nom de famille seul
        if (tete == cible or (len(tete) >= 5 and fuzz.ratio(tete, cible) >= 80)
                or (len(tete) >= 5 and cible.endswith(tete))):
            reste = " ".join(mots[k:]).strip(" -/|:")
            return reste if len(key_form(reste)) >= 3 else titre
        if len(tete) > len(cible):
            break
    return titre


def _confiance(livre: Book, lisible: bool) -> float:
    """Le modele ne donne pas de score : on en derive un de la forme du resultat.

    Le vrai garde-fou reste le vote entre images (assemble.vote), qui monte la
    confiance quand plusieurs vues concordent.
    """
    if not lisible or not livre.titre:
        return 0.0
    lettres = sum(1 for c in livre.titre if c.isalpha())
    ratio = lettres / max(1, len(livre.titre.replace(" ", "")))
    score = 0.78
    if ratio < 0.6:
        score -= 0.25                   # titre truffe de chiffres/symboles : suspect
    if len(livre.titre) < 3:
        score -= 0.30
    if livre.tome is not None:
        score += 0.05
    if livre.auteur:
        score += 0.03
    return round(max(0.0, min(0.95, score)), 3)


class VlmReader:
    name = "vision"

    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.url = cfg.ollama_url.rstrip("/")
        self.model = cfg.vlm_model

    # ------------------------------------------------------------------ etat
    def available(self) -> tuple[bool, str]:
        try:
            r = requests.get(f"{self.url}/api/tags", timeout=4)
            r.raise_for_status()
            noms = {m.get("name", "") for m in r.json().get("models", [])}
        except Exception:
            return False, "Ollama ne repond pas (lance l'application Ollama)"
        if self.model not in noms:
            return False, f"modele {self.model} absent (ollama pull {self.model})"
        return True, f"{self.model} pret"

    # --------------------------------------------------------------- envoi
    def _demander(self, bout: np.ndarray, consigne: str, schema: dict,
                  num_predict: int) -> tuple[dict, float, float]:
        """Envoie une image au modele. Retourne (reponse JSON, echelle x, echelle y).

        Les echelles convertissent les coordonnees du modele en pixels de `bout`.
        """
        bh, bw = bout.shape[:2]
        ew, eh = taille_modele(bw, bh, self.cfg.vlm_pixels)
        envoi = cv2.resize(bout, (ew, eh),
                           interpolation=cv2.INTER_CUBIC if ew > bw else cv2.INTER_AREA)
        ok, jpg = cv2.imencode(".jpg", envoi, [cv2.IMWRITE_JPEG_QUALITY, 92])
        if not ok:
            raise ValueError("encodage JPEG impossible")
        contenu = consigne.format(w=ew, h=eh)

        cache = None
        if self.cfg.vlm_cache:
            empreinte = hashlib.sha1(jpg.tobytes() + contenu.encode() + self.model.encode())
            cache = Path(self.cfg.vlm_cache) / f"{empreinte.hexdigest()}.json"
            if cache.exists():
                return json.loads(cache.read_text(encoding="utf-8")), bw / ew, bh / eh

        corps = {
            "model": self.model,
            "messages": [{
                "role": "user",
                "content": contenu,
                "images": [base64.b64encode(jpg.tobytes()).decode("ascii")],
            }],
            "format": schema,
            "stream": False,
            "keep_alive": "10m",
            "options": {
                "temperature": 0,
                "num_ctx": 8192,
                # Plafond : sur une etagere dense, le modele peut boucler et
                # produire un JSON sans fin. On coupe, puis on redecoupe l'image.
                "num_predict": num_predict,
                "repeat_penalty": 1.12,
            },
        }
        r = requests.post(f"{self.url}/api/chat", json=corps, timeout=self.cfg.vlm_timeout)
        r.raise_for_status()
        reponse = json.loads(r.json()["message"]["content"])
        if cache is not None:
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps(reponse, ensure_ascii=False), encoding="utf-8")
        return reponse, bw / ew, bh / eh

    # ------------------------------------------------------------ rangees
    def rangees(self, image: np.ndarray) -> list[tuple[int, int, int, int]]:
        """Repere les rangees de livres d'une image : [(x0, y0, x1, y1)].

        Une image tenue en portrait montre la rangee visee mais aussi le fond du
        meuble, la planche et ce qui est pose en dessous. Lire toute la hauteur
        fait inventer des livres dans ces zones vides (constate : « Harry
        Potter » lu sous la planche) et reduit le texte des vraies tranches.
        """
        h, w = image.shape[:2]
        try:
            reponse, sx, sy = self._demander(image, _CONSIGNE_RANGEES, _SCHEMA_RANGEES, 200)
        except (ValueError, KeyError, requests.RequestException) as exc:
            print(f"    [vision] rangees non reperees ({exc.__class__.__name__}) : image entiere")
            return [(0, 0, w, h)]

        boites = []
        for item in reponse.get("rangees", []):
            b = item.get("bbox_2d") if isinstance(item, dict) else None
            if not (isinstance(b, list) and len(b) == 4):
                continue
            x1, x2 = sorted((float(b[0]) * sx, float(b[2]) * sx))
            y1, y2 = sorted((float(b[1]) * sy, float(b[3]) * sy))
            if y2 - y1 >= 0.08 * h and x2 - x1 >= 0.1 * w:
                boites.append([x1, y1, x2, y2])
        return fusionner_rangees(boites, w, h)

    # ------------------------------------------------------------ relecture
    def relire_tranche(self, tranche: np.ndarray) -> dict | None:
        """Relit une seule tranche en pleine resolution (texte, serie, marque de tome).

        Sur une portion de huit livres, le modele ignore les petites marques de
        volume (« * », « ** », « *** » des Bouquins) ; seul, il les voit.
        """
        try:
            reponse, _, _ = self._demander(tranche, _CONSIGNE_TRANCHE, _SCHEMA_TRANCHE, 300)
        except (ValueError, KeyError, requests.RequestException):
            return None
        return reponse if isinstance(reponse, dict) else None

    def combler_trous(self, image: np.ndarray, livres: list[VlmBook],
                      rangees: list[tuple[int, int, int, int]]) -> list[VlmBook]:
        """Relit les trous de la largeur d'un livre entre deux tranches lues.

        Le modele saute parfois un livre sur toutes les images (constate : le
        3e volume Bouquins « LOVECRAFT *** », jamais liste, alors qu'un trou de
        300 px separait ses deux voisins). La tranche seule, relue en pleine
        resolution, est lue sans peine.

        Garde-fous contre un livre invente : le trou doit etre entre deux
        tranches lues (pas au bord de la rangee, souvent vide) ; et un titre
        identique a celui d'un voisin n'est accepte qu'avec une marque de volume
        (« *** ») -- sinon c'est le voisin, deborde dans le trou, qui a ete relu.
        Les lectures ajoutees portent la portion (-1, -1).
        """
        ajouts: list[VlmBook] = []
        for rx0, ry0, rx1, ry1 in rangees:
            dans = sorted((l for l in livres if l.titre and ry0 <= (l.bbox[1] + l.bbox[3]) / 2 <= ry1),
                          key=lambda l: l.bbox[0])
            if len(dans) < 2:
                continue
            largeur = float(np.median([l.bbox[2] - l.bbox[0] for l in dans]))

            # couverture de la rangee par les cadres lus (intervalles fusionnes)
            blocs: list[list] = []
            for l in dans:
                if blocs and l.bbox[0] <= blocs[-1][1]:
                    if l.bbox[2] > blocs[-1][1]:
                        blocs[-1][1], blocs[-1][3] = l.bbox[2], l
                else:
                    blocs.append([l.bbox[0], l.bbox[2], l, l])

            for (_, fin, _, gauche), (debut, _, droite, _) in zip(blocs, blocs[1:]):
                trou = debut - fin
                if trou < max(40.0, 0.6 * largeur):
                    continue
                marge = int(0.15 * trou)
                y0 = min(gauche.bbox[1], droite.bbox[1])
                y1 = max(gauche.bbox[3], droite.bbox[3])
                lu = self.relire_tranche(image[y0:y1, max(0, fin - marge):debut + marge])
                if not lu:
                    continue
                livre = _lecture_de_trou(lu, gauche, droite)
                if livre is not None:
                    livre.bbox = (fin, y0, debut, y1)
                    ajouts.append(livre)
        return ajouts

    # -------------------------------------------------------------- lecture
    def read_frame(self, image: np.ndarray, spines: list[Spine] | None = None,
                   rangees: list[tuple[int, int, int, int]] | None = None) -> list[VlmBook]:
        """Lit une image d'etagere, rangee par rangee, en portions digestes."""
        h, w = image.shape[:2]
        livres: list[VlmBook] = []
        for rx0, ry0, rx1, ry1 in rangees or [(0, 0, w, h)]:
            dans_rangee = [s for s in spines or []
                           if ry0 <= (s.y0 + s.y1) / 2 <= ry1 and rx0 - 4 <= s.x0 and s.x1 <= rx1 + 4]
            for x0, x1 in plan_chunks(rx1 - rx0, ry1 - ry0,
                                      [_decale(s, -rx0) for s in dans_rangee],
                                      self.cfg.vlm_spines_per_chunk):
                x0, x1 = x0 + rx0, x1 + rx0
                lus = self._read_chunk(image, x0, x1, ry0, ry1, profondeur=0)
                if dans_rangee and self.cfg.vlm_aligner:
                    dedans = [s for s in dans_rangee if s.x0 >= x0 - 4 and s.x1 <= x1 + 4]
                    aligner(lus, dedans)
                livres.extend(lus)
        return livres

    def _read_chunk(self, image: np.ndarray, x0: int, x1: int, y0: int, y1: int,
                    profondeur: int) -> list[VlmBook]:
        bout = image[y0:y1, x0:x1]
        bh, bw = bout.shape[:2]
        if bw < 12 or bh < 12:
            return []
        try:
            reponse, sx, sy = self._demander(bout, _CONSIGNE, _SCHEMA, 1400)
            brut = reponse.get("livres", [])
        except (ValueError, KeyError, requests.RequestException) as exc:
            if profondeur == 0 and (x1 - x0) > 120:
                milieu = (x0 + x1) // 2
                recouvrement = (x1 - x0) // 10
                print(f"    [vision] reponse inexploitable ({exc.__class__.__name__}), "
                      "portion redecoupee en deux")
                return (self._read_chunk(image, x0, milieu + recouvrement, y0, y1, 1)
                        + self._read_chunk(image, milieu - recouvrement, x1, y0, y1, 1))
            print(f"    [vision] portion ignoree : {exc}")
            return []

        livres = _decoder(brut, x0, y0, sx, sy, bw, bh)
        for livre in livres:
            livre.portion = (x0, x1)
        return livres


def _lecture_de_trou(lu: dict, gauche: VlmBook, droite: VlmBook) -> VlmBook | None:
    """Transforme la relecture d'un trou en livre, ou None si douteuse."""
    titre = clean_text(str(lu.get("titre") or ""))
    serie = clean_text(str(lu.get("serie") or ""))
    if key_form(serie) in COLLECTIONS:
        serie = ""
    if len(key_form(titre)) < 3 or key_form(titre) in COLLECTIONS:
        return None

    provisoire = Book(titre=titre, serie=serie or titre)
    tome = marque_vers_tome(str(lu.get("marque_tome") or ""))
    serie_texte, tome_texte = tome_dans_texte(str(lu.get("texte_vu") or ""), provisoire)
    if tome is None or (serie_texte and tome_texte is not None):
        tome = tome_texte if tome_texte is not None else tome
    serie = serie or serie_texte or ""
    etoiles = "*" in str(lu.get("marque_tome") or "") + str(lu.get("texte_vu") or "")

    voisin = any(fuzz.ratio(key_form(titre), key_form(v.titre)) >= 85 for v in (gauche, droite))
    if voisin and not (tome is not None and (etoiles or serie)):
        return None
    if tome is not None and not (etoiles or serie):
        tome = None                           # chiffre isole : logo d'editeur possible
    return VlmBook(serie=serie, titre=titre, auteur="", tome=tome, bbox=(0, 0, 0, 0),
                   sens=gauche.sens, lisible=True, portion=(-1, -1))


#: Ollama agrandit toute image de moins de 28x28x1024 pixels (dimensions
#: multiples de 28) et le modele donne ses coordonnees dans l'image agrandie.
#: Mesure : une portion de 385x1000 px revenait avec des cadres 1.44 fois trop
#: grands -- chaque livre tombait sur la tranche voisine.
_PATCH = 28
_PIXELS_MIN_OLLAMA = 28 * 28 * 1024


def taille_modele(largeur: int, hauteur: int, pixels: int) -> tuple[int, int]:
    """Dimensions d'envoi : multiples de 28, surface proche de `pixels`.

    A ces dimensions, Ollama ne redimensionne pas l'image : les coordonnees
    rendues par le modele sont directement celles de l'image envoyee.
    """
    cible = max(pixels, _PIXELS_MIN_OLLAMA)
    echelle = math.sqrt(cible / max(1, largeur * hauteur))
    ew = max(_PATCH, round(largeur * echelle / _PATCH) * _PATCH)
    eh = max(_PATCH, round(hauteur * echelle / _PATCH) * _PATCH)
    while ew * eh < _PIXELS_MIN_OLLAMA:
        if ew / max(1, largeur) <= eh / max(1, hauteur):
            ew += _PATCH
        else:
            eh += _PATCH
    return int(ew), int(eh)


def fusionner_rangees(boites: list[list[float]], w: int, h: int) -> list[tuple[int, int, int, int]]:
    """Agrandit un peu les rangees reperees et fusionne celles qui se chevauchent.

    Le modele coupe parfois le haut des tranches ou decoupe une rangee en
    plusieurs blocs (livres de hauteurs differentes) : on ajoute une marge et on
    regroupe les blocs qui partagent l'essentiel de leur hauteur.
    """
    if not boites:
        return [(0, 0, w, h)]
    groupes: list[list[float]] = []
    for b in sorted(boites, key=lambda b: b[1]):
        for g in groupes:
            commun = min(g[3], b[3]) - max(g[1], b[1])
            if commun > 0.5 * min(g[3] - g[1], b[3] - b[1]):
                g[:] = [min(g[0], b[0]), min(g[1], b[1]), max(g[2], b[2]), max(g[3], b[3])]
                break
        else:
            groupes.append(list(b))

    rangees = []
    for x1, y1, x2, y2 in groupes:
        my = 0.08 * (y2 - y1)
        mx = 0.06 * w
        rangees.append((int(max(0, x1 - mx)), int(max(0, y1 - my)),
                        int(min(w, x2 + mx)), int(min(h, y2 + my))))
    return sorted(rangees, key=lambda r: r[1])


def _decale(spine: Spine, dx: int) -> Spine:
    return Spine(spine.index, spine.row, spine.x0 + dx, spine.y0, spine.x1 + dx, spine.y1,
                 image=spine.image)


def _decoder(brut: list, x0: int, y0: int, sx: float, sy: float,
             bw: int, bh: int) -> list[VlmBook]:
    """Remet les boites dans le repere de l'image complete, ecarte l'inutilisable."""
    livres: list[VlmBook] = []
    n = max(1, len(brut))
    for rang, item in enumerate(brut):
        if not isinstance(item, dict):
            continue
        b = item.get("bbox_2d")
        if isinstance(b, list) and len(b) == 4:
            bx1, by1, bx2, by2 = (float(v) for v in b)
            bx1, bx2 = sorted((bx1 * sx, bx2 * sx))
            by1, by2 = sorted((by1 * sy, by2 * sy))
        else:  # pas de boite : on repartit la portion regulierement
            bx1, bx2 = bw * rang / n, bw * (rang + 1) / n
            by1, by2 = 0.0, float(bh)

        gx1 = max(x0, int(round(x0 + bx1)))
        gx2 = min(x0 + bw, int(round(x0 + bx2)))
        gy1 = max(y0, int(round(y0 + by1)))
        gy2 = min(y0 + bh, int(round(y0 + by2)))
        if gx2 - gx1 < 3 or gy2 - gy1 < 10:
            continue

        tome = item.get("tome")
        try:
            tome = int(tome) if tome is not None else None
        except (TypeError, ValueError):
            tome = None

        livres.append(VlmBook(
            serie=str(item.get("serie") or ""),
            titre=str(item.get("titre") or ""),
            auteur=str(item.get("auteur") or ""),
            tome=tome,
            bbox=(gx1, gy1, gx2, gy2),
            sens=str(item.get("sens") or "haut_vers_bas"),
            lisible=bool(item.get("lisible", True)),
        ))
    return livres


def plan_chunks(width: int, height: int, spines: list[Spine],
                per_chunk: int = 8) -> list[tuple[int, int]]:
    """Decoupe l'image en portions de quelques tranches, qui se recouvrent.

    Au-dela d'une dizaine de tranches par requete, le modele saute des livres ou
    boucle. Le recouvrement garantit qu'aucune tranche n'est coupee sans etre vue
    entiere ailleurs ; les doublons ainsi crees fusionnent au regroupement.
    """
    # nombre de portions : selon les tranches detectees, et a defaut selon la
    # forme de l'image (une portion ne doit pas etre plus large que ~0.35 x haut)
    par_forme = math.ceil((width / max(1, height)) / 0.35)
    par_tranches = math.ceil(len(spines) / max(1, per_chunk)) if len(spines) >= 4 else 0
    n = max(1, min(8, max(par_forme, par_tranches)))
    if n == 1:
        return [(0, width)]

    largeur = width / n
    marge = int(largeur * 0.18)
    bords = sorted({s.x0 for s in spines} | {s.x1 for s in spines})

    portions = []
    for i in range(n):
        a = int(i * largeur) - marge
        b = int((i + 1) * largeur) + marge
        # recale les coupes sur une gouttiere detectee proche, pour ne pas
        # trancher un livre en plein titre
        a = _plus_proche(a, bords, largeur * 0.2) if i > 0 else 0
        b = _plus_proche(b, bords, largeur * 0.2) if i < n - 1 else width
        portions.append((max(0, a), min(width, b)))
    return portions


def _plus_proche(x: int, bords: list[int], tolerance: float) -> int:
    if not bords:
        return x
    meilleur = min(bords, key=lambda v: abs(v - x))
    return meilleur if abs(meilleur - x) <= tolerance else x


def aligner(livres: list[VlmBook], spines: list[Spine]) -> None:
    """Rattache chaque livre lu a sa tranche detectee, en respectant l'ordre.

    Le modele liste les livres dans le bon ordre, mais ses cadres derivent : il
    decoupe la portion en parts presque egales, et l'erreur atteint une largeur
    de livre en bout de portion. Rattacher par simple recouvrement associe alors
    la lecture a la tranche voisine -- d'ou des tomes attribues au mauvais livre.

    Ici, alignement monotone (programmation dynamique) entre la suite des livres
    lus et la suite des tranches detectees : l'ordre ne peut pas s'inverser, et
    sauter un element coute plus cher qu'un decalage d'une largeur. Les livres
    sans tranche correspondante gardent le cadre du modele.
    """
    if not livres or not spines:
        return
    lus = sorted(livres, key=lambda l: (l.bbox[0] + l.bbox[2]) / 2)
    tranches = sorted(spines, key=lambda s: s.x0)
    largeur = float(np.median([s.width for s in tranches])) or 1.0
    saut = 1.6                     # cout d'un livre ou d'une tranche sans partenaire

    n, m = len(lus), len(tranches)
    cout = np.full((n + 1, m + 1), np.inf)
    choix = np.zeros((n + 1, m + 1), dtype=np.int8)   # 0 diag, 1 saute lu, 2 saute tranche
    cout[0, :] = np.arange(m + 1) * saut
    cout[:, 0] = np.arange(n + 1) * saut
    for i in range(1, n + 1):
        cx = (lus[i - 1].bbox[0] + lus[i - 1].bbox[2]) / 2
        for j in range(1, m + 1):
            s = tranches[j - 1]
            ecart = min(3.0, abs(cx - (s.x0 + s.x1) / 2) / largeur)
            options = (cout[i - 1, j - 1] + ecart, cout[i - 1, j] + saut, cout[i, j - 1] + saut)
            k = int(np.argmin(options))
            cout[i, j], choix[i, j] = options[k], k

    i, j = n, m
    while i > 0 and j > 0:
        k = choix[i, j]
        if k == 0:
            lus[i - 1].bbox = tranches[j - 1].bbox
            i, j = i - 1, j - 1
        elif k == 1:
            i -= 1
        else:
            j -= 1
