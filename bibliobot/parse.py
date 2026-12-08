"""Nettoyage et interpretation du texte brut sorti de l'OCR.

L'OCR sur tranche est bruite : caracteres avales, confusions O/0, restes de
logos. Trois niveaux de correction :

1. nettoyage caractere par caractere et extraction des champs structures
   (numero de tome, editeur, auteur probable) ;
2. regroupement flou des titres : dans une collection de mangas, une meme serie
   revient sur 10 a 40 tranches quasi identiques. On rassemble les variantes et
   on impose la plus frequente / la mieux notee a tout le groupe. C'est la
   correction la plus payante sur une grosse collection ;
3. score de confiance, qui pilote l'etape de verification manuelle.
"""
from __future__ import annotations

import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass

from rapidfuzz import fuzz

# Editeurs frequents en VF : leur nom pollue le titre, on l'extrait a part.
PUBLISHERS = [
    "glenat", "kana", "pika", "kurokawa", "ki-oon", "delcourt", "tonkam",
    "panini", "soleil", "casterman", "dargaud", "le lombard", "kaze",
    "noeve", "vega", "doki-doki", "akata", "taifu", "asuka", "sakka", "nobi nobi",
    "kodansha", "shueisha", "viz media", "yen press", "crunchyroll",
    "gallimard", "flammarion", "folio", "pocket", "j'ai lu", "albin michel",
    "seuil", "bragelonne", "milady", "pygmalion", "actes sud", "hachette",
    "larousse", "robert laffont", "fleuve", "denoel", "livre de poche",
]

VOLUME_PATTERNS = [
    re.compile(r"\bt\s*[.o]?\s*(\d{1,3})\b", re.I),
    re.compile(r"\btome\s*(\d{1,3})\b", re.I),
    re.compile(r"\bvol(?:ume)?\.?\s*(\d{1,3})\b", re.I),
    re.compile(r"\bn[o°]\s*(\d{1,3})\b", re.I),
    re.compile(r"#\s*(\d{1,3})\b"),
]

ROMAN = {"i": 1, "ii": 2, "iii": 3, "iv": 4, "v": 5, "vi": 6, "vii": 7, "viii": 8,
         "ix": 9, "x": 10, "xi": 11, "xii": 12}

# Confusions typiques de l'OCR, appliquees uniquement pour la comparaison floue
FUZZY_MAP = str.maketrans({"0": "o", "1": "l", "5": "s", "8": "b", "2": "z", "6": "g"})

UNKNOWN_VOLUME = "?"


@dataclass
class Book:
    titre: str = ""
    serie: str = ""
    tome: int | None = None
    auteur: str = ""
    editeur: str = ""
    isbn: str = ""
    confiance: float = 0.0
    texte_ocr: str = ""
    source: str = ""
    miniature: str = ""
    statut: str = "a verifier"
    origine: str = "ocr"          # "ocr" ou "code-barres"
    notes: str = ""
    reference: str = ""           # notice de catalogue retenue (« BnF https://... »)

    # --- localisation : ou trouver le livre dans la piece ---
    meuble: str = ""
    etagere: str = ""
    position: int | None = None   # rang sur l'etagere, de gauche a droite
    vue: str = ""                 # image ou la tranche est la mieux visible
    bbox: tuple[int, int, int, int] | None = None   # cadre dans cette image

    # --- tracabilite du vote entre images (mode video) ---
    vues: int = 0                 # nombre d'images ou le livre a ete vu
    accord: int = 0               # nombre d'images d'accord sur le titre retenu

    @property
    def cle(self) -> str:
        return make_key(self.serie or self.titre, self.tome)


# --------------------------------------------------------------------------
# Nettoyage
# --------------------------------------------------------------------------
def strip_accents(text: str) -> str:
    return "".join(
        c for c in unicodedata.normalize("NFD", text) if unicodedata.category(c) != "Mn"
    )


def fold(text: str) -> str:
    """Minuscules sans accents, en conservant la longueur (indices alignes)."""
    out = []
    for ch in text:
        decomposed = unicodedata.normalize("NFD", ch)
        out.append(decomposed[0].lower() if decomposed else ch.lower())
    return "".join(out)


def clean_text(text: str) -> str:
    text = unicodedata.normalize("NFC", text or "")
    text = text.replace("|", "I").replace("¦", "I")
    # garde lettres, chiffres, espaces et la ponctuation utile aux titres
    text = re.sub(r"[^\w\s'’\-&.:!?°#]+", " ", text, flags=re.UNICODE)
    text = re.sub(r"\s+", " ", text)
    return text.strip(" .-:&_'")


def normalize(text: str) -> str:
    """Forme canonique servant aux comparaisons et aux cles de doublon."""
    text = strip_accents((text or "").lower())
    text = re.sub(r"[^a-z0-9 ]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def key_form(text: str) -> str:
    """Forme sans espaces, pour les cles et les regroupements.

    L'OCR avale regulierement les espaces d'une tranche ("VINLANDSAGA" pour
    "VINLAND SAGA"). Ignorer les espaces evite qu'un meme volume occupe deux
    lignes du catalogue selon le scan qui l'a vu.
    """
    return normalize(text).replace(" ", "")


def fuzzy_form(text: str) -> str:
    """Normalisation tolerante aux confusions chiffre/lettre de l'OCR."""
    return key_form(text).translate(FUZZY_MAP)


def make_key(title: str, volume: int | None) -> str:
    base = key_form(title)
    if not base:
        return ""
    return f"{base}#{volume if volume is not None else UNKNOWN_VOLUME}"


# --------------------------------------------------------------------------
# Extraction des champs
# --------------------------------------------------------------------------
def extract_volume(text: str) -> tuple[int | None, str]:
    for pattern in VOLUME_PATTERNS:
        m = pattern.search(text)
        if m:
            try:
                vol = int(m.group(1))
            except ValueError:
                continue
            if 0 < vol < 400:
                rest = (text[: m.start()] + " " + text[m.end():]).strip()
                return vol, clean_text(rest)

    # Nombre en fin de chaine : "Naruto 42", mais aussi "VINLANDSAGA1" quand
    # l'OCR a mange les espaces. (?<!\d) evite de decouper une annee ("1984").
    m = re.search(r"(?<!\d)(\d{1,3})\s*$", text)
    if m:
        vol = int(m.group(1))
        if 0 < vol < 400 and len(text[: m.start()].strip()) >= 3:
            return vol, clean_text(text[: m.start()])

    # Chiffres romains a partir de deux caracteres : un "X" ou un "I" isole est
    # bien plus souvent une initiale d'auteur qu'un numero de tome.
    m = re.search(r"\b([ivx]{2,4})\s*$", text, re.I)
    if m and m.group(1).lower() in ROMAN and len(text[: m.start()].strip()) >= 3:
        return ROMAN[m.group(1).lower()], clean_text(text[: m.start()])
    return None, text


def _publisher_pattern(pub: str) -> re.Pattern:
    parts = [re.escape(p) for p in re.split(r"[\s\-']+", pub) if p]
    return re.compile(r"\b" + r"[\s\-']*".join(parts) + r"\b")


_PUB_PATTERNS = [(pub, _publisher_pattern(pub)) for pub in PUBLISHERS]


def extract_publisher(text: str) -> tuple[str, str]:
    """Detache le nom d'editeur du titre, sans perdre casse ni accents."""
    folded = fold(text)
    for pub, pattern in _PUB_PATTERNS:
        m = pattern.search(folded)
        if m:
            pretty = " ".join(w.capitalize() for w in re.split(r"[\s\-]+", pub))
            rest = text[: m.start()] + " " + text[m.end():]
            return pretty, clean_text(rest)
    return "", text


def looks_like_author(text: str) -> bool:
    """Un auteur porte un prenom et un nom.

    On exige deux mots : un mot unique ("BERSERK", "VAGABOND", "AKIRA") est bien
    plus souvent un titre de manga qu'un patronyme, et le confondre avec un
    auteur ferait perdre le titre de la fiche.
    """
    words = text.split()
    if not 2 <= len(words) <= 3:
        return False
    if any(ch.isdigit() for ch in text):
        return False
    if not 4 <= len(text) <= 28:
        return False
    return all(w[:1].isalpha() for w in words)


def title_score(text: str, height: float, max_height: float) -> float:
    """Vraisemblance qu'une ligne soit le titre plutot que l'auteur ou l'editeur.

    Sur une tranche, le titre est imprime plus gros que le nom de l'auteur :
    la hauteur de la boite OCR est le signal le plus fiable. La longueur seule
    ne suffit pas ("Kentaro Miura" est plus long que "BERSERK T.12").
    """
    if not any(c.isalpha() for c in text):
        return -1.5                         # "22" seul n'est jamais un titre
    value = 0.6 * min(1.0, len(text) / 20.0)
    if max_height > 0:
        value += 1.2 * (height / max_height)
    if any(pattern.search(text) for pattern in VOLUME_PATTERNS):
        value += 0.35                       # "T.12" accompagne le titre
    if looks_like_author(text):
        value -= 0.70
    if extract_publisher(text)[0]:
        value -= 0.80
    return value


def parse_spine(
    lines: list[str], scores: list[float], heights: list[float] | None = None
) -> Book:
    """Transforme les lignes OCR d'une tranche en fiche livre."""
    scores = list(scores) + [0.0] * max(0, len(lines) - len(scores or []))
    heights = list(heights or []) + [0.0] * max(0, len(lines) - len(heights or []))
    cleaned: list[tuple[str, float, float]] = []
    for text, score, height in zip(lines, scores, heights):
        c = clean_text(text)
        if len(c) >= 2:
            cleaned.append((c, float(score), float(height)))

    book = Book(texte_ocr=" | ".join(t for t, _, _ in cleaned))
    if not cleaned:
        return book

    max_height = max((h for _, _, h in cleaned), default=0.0)
    cleaned.sort(key=lambda cs: -title_score(cs[0], cs[2], max_height))
    title_raw, title_ocr_score, _ = cleaned[0]
    title_ocr_score = float(title_ocr_score)
    others = [c for c, _, _ in cleaned[1:]]

    publisher, title_raw = extract_publisher(title_raw)
    volume, title_raw = extract_volume(title_raw)

    for extra in others:
        if not publisher:
            pub, _ = extract_publisher(extra)
            if pub:
                publisher = pub
                continue
        if volume is None:
            # Une ligne reduite a un nombre est le numero de tome, imprime seul
            # au bas de la tranche : extract_volume la refuse (rien devant),
            # c'est donc traite ici.
            vol = int(extra) if extra.isdigit() and 0 < int(extra) < 400 else None
            if vol is None:
                vol, _ = extract_volume(extra)
            if vol is not None:
                volume = vol
                continue
        if not book.auteur and looks_like_author(extra):
            book.auteur = extra

    book.titre = clean_text(title_raw)
    book.serie = book.titre
    book.tome = volume
    book.editeur = publisher
    book.confiance = confidence(book, title_ocr_score, len(cleaned))
    return book


# --------------------------------------------------------------------------
# Confiance
# --------------------------------------------------------------------------
def confidence(book: Book, ocr_score: float, n_lines: int) -> float:
    if not book.titre:
        return 0.0
    score = 0.60 * float(ocr_score)

    letters = sum(1 for c in book.titre if c.isalpha())
    ratio = letters / max(1, len(book.titre))
    score += 0.15 * min(1.0, ratio * 1.15)          # un titre est surtout alphabetique
    score += 0.10 * min(1.0, letters / 12.0)        # un titre trop court est douteux
    if book.tome is not None:
        score += 0.06
    if book.editeur:
        score += 0.05
    if n_lines >= 2:
        score += 0.04

    if len(book.titre) < 4:
        score *= 0.5
    if re.search(r"(.)\1{3,}", book.titre):          # "aaaa" : bruit typique
        score *= 0.6
    return round(max(0.0, min(1.0, score)), 3)


# --------------------------------------------------------------------------
# Regroupement des series
# --------------------------------------------------------------------------
def cluster_series(books: list[Book], threshold: int = 84, known: list[str] | None = None) -> int:
    """Uniformise les titres de serie par comparaison floue.

    `known` accroche les nouveaux scans aux series deja presentes dans le
    catalogue. Retourne le nombre de fiches corrigees.
    """
    entries = [b for b in books if b.titre]
    if not entries:
        return 0

    clusters: list[dict] = []
    for title in known or []:
        form = fuzzy_form(title)
        if form:
            clusters.append({"canon": title, "form": form, "members": [], "known": True})

    for book in sorted(entries, key=lambda b: -b.confiance):
        form = fuzzy_form(book.serie or book.titre)
        if not form:
            continue
        best, best_ratio = None, 0.0
        for cluster in clusters:
            ratio = max(
                fuzz.ratio(form, cluster["form"]),
                fuzz.token_sort_ratio(form, cluster["form"]),
            )
            if ratio > best_ratio:
                best, best_ratio = cluster, ratio
        if best is not None and best_ratio >= threshold:
            best["members"].append(book)
        else:
            clusters.append({
                "canon": book.serie or book.titre, "form": form,
                "members": [book], "known": False,
            })

    fixed = 0
    for cluster in clusters:
        members = cluster["members"]
        if not members:
            continue
        if cluster["known"]:
            canon = cluster["canon"]     # une serie deja validee fait autorite
        else:
            # sinon : le libelle le plus frequent, departage par la confiance
            stats: dict[str, tuple[int, float]] = {}
            for book in members:
                label = book.serie or book.titre
                n, best = stats.get(label, (0, 0.0))
                stats[label] = (n + 1, max(best, book.confiance))
            # A frequence egale, on prefere la variante qui a garde ses espaces :
            # l'OCR en supprime souvent, il n'en invente jamais.
            canon = max(
                stats.items(),
                key=lambda kv: (kv[1][0], kv[0].count(" "), kv[1][1], -len(kv[0])),
            )[0]

        for book in members:
            previous = book.serie or book.titre
            if previous != canon:
                book.notes = f"{book.notes} ocr:{previous}".strip()
                # Le titre ne suit la serie que s'il en etait une copie : une BD
                # comme « Chinaman 6 - Freres de sang » garde son propre titre.
                if not book.titre or book.titre == previous:
                    book.titre = canon
                book.serie = canon
                book.confiance = round(min(1.0, book.confiance + 0.08), 3)
                fixed += 1
            else:
                book.serie = canon
    return fixed


# --------------------------------------------------------------------------
# Doublons
# --------------------------------------------------------------------------
def dedupe(books: list[Book]) -> list[Book]:
    """Fusionne les doublons d'une session (photos qui se chevauchent).

    Deux regimes :
      - tome identifie : cle (serie, tome), on garde la meilleure fiche ;
      - tome inconnu : on ne peut pas distinguer deux exemplaires, alors on
        retient le nombre maximum d'exemplaires vus sur UNE seule photo. Une
        photo montre chaque livre une fois : c'est un compte sur, jamais gonfle
        par le recouvrement entre deux prises de vue.
    """
    best: dict[str, Book] = {}
    unknown: dict[str, dict[str, list[Book]]] = defaultdict(lambda: defaultdict(list))

    for book in books:
        key = book.cle
        if not key:
            continue
        if book.tome is None:
            unknown[key_form(book.serie or book.titre)][book.source].append(book)
        else:
            current = best.get(key)
            if current is None or book.confiance > current.confiance:
                best[key] = book

    result = list(best.values())
    for per_source in unknown.values():
        richest = max(per_source.values(), key=len)
        result.extend(sorted(richest, key=lambda b: -b.confiance))
    return result


def count_by_series(books: list[Book]) -> Counter:
    return Counter(normalize(b.serie or b.titre) for b in books if (b.serie or b.titre))
