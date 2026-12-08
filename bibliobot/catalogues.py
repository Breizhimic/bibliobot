"""Verification des livres lus dans les catalogues en ligne gratuits.

Deux sources, sans cle ni compte :

- **BnF** (API SRU du catalogue general) : la plus complete pour les editions
  francaises -- Presses Pocket, J'ai Lu, mangas (« Monster. Vol. 7 »). Recherche
  par mots exacts, rapide (~1 s).
- **Open Library**, en secours : recherche tolerante, plus lente (2 a 17 s).

Ce qui part sur Internet : les mots du titre et le nom de l'auteur lus sur la
tranche, rien d'autre. Les reponses sont gardees dans `data/cache/catalogues.json`
pour ne pas reinterroger les catalogues a chaque scan de la meme etagere.

Le piege a eviter est l'homonyme : « La citadelle ecarlate » est aussi une BD
de Brunschwig. Une notice n'est donc retenue que si :

1. **titre et auteur concordent** avec la tranche (cas normal) ;
2. ou, pour un livre dont aucun auteur n'a ete lu, **toutes** les notices au
   titre concordant donnent le meme auteur ;
3. ou le titre lu melange titre et auteur (« MAURICE LEVY LOVECRAFT ») et
   chaque mot lu se retrouve dans la notice, nom de l'auteur compris.

Un auteur lu qui contredit la notice n'est jamais remplace : ce peut etre un
homonyme aussi bien qu'une erreur de lecture, la verification tranchera.
"""
from __future__ import annotations

import datetime as _dt
import json
import re
import threading
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

import requests
from rapidfuzz import fuzz

from bibliobot.config import CACHE, Config
from bibliobot.parse import Book, key_form, normalize

_BNF = "https://catalogue.bnf.fr/api/SRU"
_OPENLIBRARY = "https://openlibrary.org/search.json"
_ENTETES = {"User-Agent": "BiblioBot/1.0 (inventaire personnel de bibliotheque)"}
_DC = "{http://purl.org/dc/elements/1.1/}"
_OAI_DC = "{http://www.openarchives.org/OAI/2.0/oai_dc/}dc"
_SRW = "{http://www.loc.gov/zing/srw/}"

FICHIER_CACHE = CACHE / "catalogues.json"
#: une absence de resultat est reverifiee apres ce delai (le catalogue evolue)
_DUREE_ABSENCE = _dt.timedelta(days=14)

_MOTS_VIDES = {"le", "la", "les", "l", "un", "une", "des", "de", "du", "d", "et", "a", "au",
               "aux", "en", "dans", "pour", "sur", "par", "the", "of", "an", "and", "ou"}
#: « auteurs » qui n'en sont pas
_SANS_AUTEUR = {"anthologie", "collectif", "divers", "anonyme", "various", "anonymous", "collective"}
_ROLES_AUTEUR = ("auteur", "scenariste", "dessinateur")

#: seuil de ressemblance des titres (formes sans article, sans espaces). A 90,
#: « LOVECRAFT » (volume Bouquins) passait pour « H. P. Lovecraft ».
SEUIL_TITRE = 92


# --------------------------------------------------------------------------
# Structures
# --------------------------------------------------------------------------
@dataclass
class Notice:
    titre: str
    auteurs: list[str] = field(default_factory=list)   # « Prenom Nom »
    noms: list[str] = field(default_factory=list)      # noms de famille, forme normalisee
    tome: int | None = None
    source: str = ""
    reference: str = ""
    anthologie: bool = False


@dataclass
class Verdict:
    notice: Notice
    niveau: str        # "auteur", "titre" ou "texte" (voir le docstring du module)


# --------------------------------------------------------------------------
# Formes de comparaison
# --------------------------------------------------------------------------
def mots(texte: str) -> list[str]:
    """Mots significatifs, dans l'ordre (sans articles ni initiales)."""
    return [m for m in normalize(texte).split() if len(m) > 1 and m not in _MOTS_VIDES]


def forme_titre(titre: str, principal: bool = False) -> str:
    """Titre comparable : sans article initial ; `principal` retire le sous-titre."""
    if principal:
        titre = re.split(r"\s+[:;/]\s+|,\s+", titre or "", maxsplit=1)[0]
    decoupe = normalize(titre).split()
    while decoupe and decoupe[0] in {"le", "la", "les", "l", "un", "une", "the", "a", "an"}:
        decoupe = decoupe[1:]
    return "".join(decoupe)


def debuts_de_titre(notice: str, noms: list[str]) -> list[str]:
    """Debuts acceptables d'un titre de notice.

    Les notices ajoutent au titre un sous-titre (« Retour a Arkham : roman ») ou,
    faute de barre oblique, la mention d'auteur (« La Chose des tenebres H.P.
    Lovecraft et A. Derleth ; trad. ... »). Un debut n'est acceptable que s'il
    s'arrete sur une ponctuation de sous-titre ou juste avant un nom d'auteur de
    la notice : sinon « Lovecraft » (volume Bouquins) passerait pour « Lovecraft
    ou du fantastique ».
    """
    debuts = [notice.strip()]
    for m in re.finditer(r"\s*(?:\s[:;/]\s|,\s|\s\()", notice):
        debuts.append(notice[: m.start()].strip())
    decoupe = notice.split()
    for k in range(1, len(decoupe)):
        if any(nom in mots(decoupe[k]) for nom in noms):
            debut = decoupe[:k]
            # « ... tenebres H. P. Lovecraft » : les initiales font partie du nom
            while debut and re.fullmatch(r"(?:[A-Za-z]\.)+", debut[-1]):
                debut = debut[:-1]
            debuts.append(" ".join(debut))
            break
    return [d.strip(" .,;:") for d in debuts if d.strip(" .,;:")]


def meilleur_debut(lu: str, notice: Notice) -> tuple[float, str]:
    """(ressemblance 0-100, debut du titre de la notice le plus proche du titre lu)."""
    a = forme_titre(lu)
    if not a:
        return 0.0, notice.titre
    return max(((float(fuzz.ratio(a, forme_titre(d))), d)
                for d in debuts_de_titre(notice.titre, notice.noms)), key=lambda t: t[0])


def ressemblance_titre(lu: str, notice: Notice) -> float:
    return meilleur_debut(lu, notice)[0]


def _accents(texte: str) -> int:
    return sum(1 for c in texte if c in "àâäçéèêëîïôöùûüÿœæÀÂÄÇÉÈÊËÎÏÔÖÙÛÜŸŒÆ")


def titre_retenu(lu: str, propose: str) -> str:
    """Titre a garder : celui de la notice, sauf s'il n'apporte que de la casse.

    « LA QUETE ... L'INCONNU » -> notice (lettres differentes, capitales) ;
    « La trace de Cthulhu » garde sa forme face a « La Trace de Cthulhu » ;
    une notice sans accents (Open Library) ne remplace pas un titre accentue.
    """
    if forme_titre(lu) != forme_titre(propose):
        return propose if _accents(propose) >= _accents(lu) else lu
    if lu.isupper() or lu[:1].islower() or _accents(propose) > _accents(lu):
        return propose
    return lu


def auteur_concorde(auteur_lu: str, notice: Notice) -> bool:
    lus = set(mots(auteur_lu))
    return bool(lus) and any(nom in lus for nom in notice.noms)


# --------------------------------------------------------------------------
# BnF
# --------------------------------------------------------------------------
_CREATEUR = re.compile(r"^\s*([^,()]+?),\s*([^()]+?)\s*(?:\([^)]*\))?\s*\.\s*(.+?)\s*$")
_VOLUME = re.compile(r"^(.*?)\.\s*(?:vol(?:ume)?\.?|tome|t\.)?\s*(\d{1,3})\s*(?:[,.:].*)?$", re.I)


def notice_bnf(enregistrement: ET.Element) -> Notice | None:
    """Notice Dublin Core de la BnF -> Notice. None si inexploitable."""
    titres = [el.text or "" for el in enregistrement.findall(f"{_DC}title")]
    if not titres or not titres[0].strip():
        return None
    brut = titres[0]

    auteurs, noms = [], []
    for el in enregistrement.findall(f"{_DC}creator"):
        m = _CREATEUR.match(el.text or "")
        if not m:
            continue
        nom, prenom, role = m.group(1).strip(), m.group(2).strip(), normalize(m.group(3))
        if not role.startswith(_ROLES_AUTEUR) or re.search(r"\d", prenom):
            continue
        auteurs.append(f"{prenom} {nom}")
        noms.extend(mots(nom))

    # « Titre / mention de responsabilite » ; certaines notices n'ont pas de
    # barre : « Lovecraft ou du Fantastique (Nouv. ed.) Maurice Levy »
    titre = brut.split(" / ", 1)[0]
    titre = re.sub(r"\s*\([^)]*\)", "", titre).strip()
    for auteur in auteurs:
        if normalize(titre).endswith(normalize(auteur)) and len(titre) > len(auteur):
            titre = titre[: len(titre) - len(auteur)].strip(" .,;")

    tome = None
    volume = _VOLUME.match(titre)
    if volume and volume.group(1).strip():
        titre, tome = volume.group(1).strip(), int(volume.group(2))

    reference = next((el.text for el in enregistrement.findall(f"{_DC}identifier")
                      if (el.text or "").startswith("http") and "ark:" in (el.text or "")), "")
    return Notice(titre=titre.strip(" .,;:"), auteurs=auteurs, noms=noms, tome=tome,
                  source="BnF", reference=reference.replace("http://", "https://"))


def _cql(valeur: str) -> str:
    return valeur.replace('"', " ").replace("\\", " ").strip()


# --------------------------------------------------------------------------
# Open Library
# --------------------------------------------------------------------------
def notice_openlibrary(doc: dict) -> Notice | None:
    titre = str(doc.get("title") or "").strip()
    if not titre:
        return None
    auteurs = [str(a) for a in doc.get("author_name") or []]
    anthologie = any(normalize(a) in _SANS_AUTEUR for a in auteurs)
    auteurs = [a for a in auteurs if normalize(a) not in _SANS_AUTEUR]
    noms = [mots(a)[-1] for a in auteurs if mots(a)]
    cle = str(doc.get("key") or "")
    return Notice(titre=titre, auteurs=auteurs, noms=noms, source="Open Library",
                  reference=f"https://openlibrary.org{cle}" if cle else "", anthologie=anthologie)


# --------------------------------------------------------------------------
# Choix de la notice
# --------------------------------------------------------------------------
def choisir(livre: Book, notices: list[Notice]) -> Verdict | None:
    """Applique les regles du module a une liste de notices candidates."""
    roman = key_form(livre.serie or livre.titre) == key_form(livre.titre)
    cible = livre.titre if roman else livre.serie

    def tome_compatible(n: Notice) -> bool:
        return livre.tome is None or n.tome is None or n.tome == livre.tome

    forts = [n for n in notices if tome_compatible(n)
             and (ressemblance_titre(livre.titre, n) >= SEUIL_TITRE
                  or (not roman and ressemblance_titre(cible, n) >= SEUIL_TITRE
                      and n.tome is not None and n.tome == livre.tome))]
    # un volume lu sans numero : on prefere une notice sans numero
    if livre.tome is None and any(n.tome is None for n in forts):
        forts = [n for n in forts if n.tome is None]
    elif livre.tome is not None and any(n.tome == livre.tome for n in forts):
        forts = [n for n in forts if n.tome == livre.tome]

    if forts:
        if livre.auteur.strip():
            lus = set(mots(livre.auteur))
            concordants = [n for n in forts if auteur_concorde(livre.auteur, n)]
            if not concordants:
                return None
            # la notice qui retrouve le plus d'auteurs lus (Lovecraft ET Derleth)
            return Verdict(max(concordants, key=lambda n: len(lus & set(n.noms))), "auteur")
        # Sans auteur lu, le titre seul doit etre assez precis : un mot unique
        # (« LOVECRAFT ») designe aussi bien une biographie de Lin Carter.
        signatures = {tuple(sorted(n.noms)) for n in forts}
        if len(signatures) == 1 and len(mots(livre.titre)) >= 2:
            return Verdict(forts[0], "titre")
        return None

    # titre et auteur melanges sur la tranche
    lus = set(mots(f"{livre.titre} {livre.auteur}"))
    if len(lus) >= 2:
        for n in notices:
            if not tome_compatible(n):
                continue
            dans_notice = set(mots(n.titre)) | set(mots(" ".join(n.auteurs)))
            if n.noms and lus <= dans_notice and any(nom in lus for nom in n.noms) \
                    and set(mots(n.titre)) & lus:
                return Verdict(n, "texte")
    return None


def appliquer(livre: Book, verdict: Verdict) -> None:
    """Reporte une notice retenue sur le livre."""
    n = verdict.notice
    roman = key_form(livre.serie or livre.titre) == key_form(livre.titre)
    if verdict.niveau == "texte":
        # titre et auteur etaient melanges : le titre de la notice, sans sous-titre
        propose = re.split(r"\s[:;/]\s", n.titre, maxsplit=1)[0].strip(" .,;:")
    else:
        propose = titre_retenu(livre.titre, meilleur_debut(livre.titre, n)[1])
    if roman:
        livre.titre = propose
        livre.serie = propose
    elif n.tome is None and verdict.niveau != "texte":
        livre.titre = propose            # titre du volume, la serie reste

    # L'auteur de la notice remplace l'auteur lu seulement s'il les couvre tous :
    # une notice qui ne cite que « August Derleth » ne doit pas effacer Lovecraft.
    lus = {m for m in mots(livre.auteur) if len(m) > 2}
    if n.auteurs and lus <= set(mots(" ".join(n.auteurs))):
        livre.auteur = ", ".join(n.auteurs)
    elif n.anthologie and not lus:
        livre.auteur = ""
    livre.reference = f"{n.source} {n.reference}".strip()
    if verdict.niveau in ("auteur", "texte"):
        livre.confiance = max(livre.confiance, 0.9)
        note = f"verifie {n.source}"
    else:
        note = f"auteur d'apres le titre seul ({n.source}), a verifier"
    livre.notes = f"{livre.notes} {note}".strip()


# --------------------------------------------------------------------------
# Client
# --------------------------------------------------------------------------
class Catalogues:
    def __init__(self, cfg: Config, fichier_cache: Path | None = None) -> None:
        self.cfg = cfg
        self.fichier_cache = fichier_cache or FICHIER_CACHE
        self._verrou = threading.Lock()
        self.erreurs = 0
        self.requetes = 0
        self._injoignables: set[str] = set()
        try:
            self._cache: dict = json.loads(self.fichier_cache.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self._cache = {}

    def sauver_cache(self) -> None:
        with self._verrou:
            self.fichier_cache.parent.mkdir(parents=True, exist_ok=True)
            self.fichier_cache.write_text(json.dumps(self._cache, ensure_ascii=False, indent=1),
                                          encoding="utf-8")

    # ---- interrogation avec cache ----------------------------------------
    def _interroger(self, source: str, cle: str, appel: Callable[[], list[Notice]]) -> list[Notice]:
        cle = f"{source}|{cle}"
        with self._verrou:
            entree = self._cache.get(cle)
        if entree:
            date = _dt.datetime.fromisoformat(entree["date"])
            if entree["notices"] or _dt.datetime.now() - date < _DUREE_ABSENCE:
                return [Notice(**n) for n in entree["notices"]]
        if source in self._injoignables:
            return []
        try:
            with self._verrou:
                self.requetes += 1
            notices = appel()
        except (requests.RequestException, ET.ParseError, ValueError) as exc:
            with self._verrou:
                self.erreurs += 1
                if isinstance(exc, (requests.ConnectionError, requests.Timeout)):
                    self._injoignables.add(source)
            return []
        with self._verrou:
            self._cache[cle] = {"date": _dt.datetime.now().isoformat(timespec="seconds"),
                                "notices": [asdict(n) for n in notices]}
        return notices

    def bnf(self, cql: str) -> list[Notice]:
        def appel() -> list[Notice]:
            r = requests.get(_BNF, headers=_ENTETES, timeout=self.cfg.catalogue_timeout, params={
                "version": "1.2", "operation": "searchRetrieve", "query": cql,
                "recordSchema": "dublincore", "maximumRecords": 20})
            r.raise_for_status()
            racine = ET.fromstring(r.content)
            return [n for n in (notice_bnf(e) for e in racine.iter(_OAI_DC)) if n]
        return self._interroger("bnf", cql, appel)

    def openlibrary(self, **params: str) -> list[Notice]:
        def appel() -> list[Notice]:
            r = requests.get(_OPENLIBRARY, headers=_ENTETES, timeout=self.cfg.catalogue_timeout, params={
                **params, "limit": 10, "fields": "title,author_name,key"})
            r.raise_for_status()
            return [n for n in (notice_openlibrary(d) for d in r.json().get("docs", [])) if n]
        return self._interroger("openlibrary", json.dumps(params, sort_keys=True), appel)

    # ---- strategie ---------------------------------------------------------
    def verifier(self, livre: Book) -> Verdict | None:
        titre_mots = mots(livre.titre)
        if not titre_mots or len(key_form(livre.titre)) < 3:
            return None
        roman = key_form(livre.serie or livre.titre) == key_form(livre.titre)
        noms = [m for m in mots(livre.auteur) if len(m) > 2]
        nom = max(noms, key=len) if noms else ""

        essais: list[Callable[[], list[Notice]]] = []
        titres = [titre_mots] if roman else [titre_mots, mots(livre.serie)]
        for liste in titres:
            if not liste:
                continue
            groupe = _cql(" ".join(liste))
            if nom:
                essais.append(lambda g=groupe: self.bnf(f'bib.title all "{g}" and bib.author all "{_cql(nom)}"'))
            essais.append(lambda g=groupe: self.bnf(f'bib.title all "{g}"'))
            if len(liste) >= 3:           # dernier mot mal lu (« inconnu » / « inconnue »)
                court = _cql(" ".join(liste[:-1]))
                essais.append(lambda g=court: self.bnf(f'bib.title all "{g}"'))
        essais.append(lambda: self.bnf(
            f'bib.anywhere all "{_cql(" ".join(mots(livre.titre + " " + livre.auteur)))}"'))
        # Open Library est lent (jusqu'a 17 s) : une requete, plus une recherche
        # libre seulement quand titre et auteur peuvent etre melanges
        essais.append(lambda: self.openlibrary(title=livre.titre, **({"author": nom} if nom else {})))
        if not nom:
            essais.append(lambda: self.openlibrary(q=livre.titre))

        for essai in essais:
            notices = essai()
            verdict = choisir(livre, notices)
            if verdict is not None:
                return verdict
        return None


def enrichir(livres: list[Book], cfg: Config,
             progress: Callable[[str, float], None] | None = None) -> dict:
    """Verifie chaque livre en ligne et complete ceux qui sont reconnus.

    Retourne un bilan : {"bnf": n, "openlibrary": n, "non_trouves": n, "erreurs": n}.
    """
    bilan = {"bnf": 0, "openlibrary": 0, "non_trouves": 0, "erreurs": 0}
    if not cfg.catalogues_en_ligne or not livres:
        return bilan
    client = Catalogues(cfg)
    faits = 0
    with ThreadPoolExecutor(max_workers=4) as pool:
        taches = {pool.submit(client.verifier, livre): livre for livre in livres}
        for tache in as_completed(taches):
            livre = taches[tache]
            faits += 1
            if progress:
                progress(f"verification BnF / Open Library {faits}/{len(livres)}", 0.97)
            try:
                verdict = tache.result()
            except Exception:                          # noqa: BLE001 -- jamais bloquant
                verdict = None
            if verdict is None:
                bilan["non_trouves"] += 1
                continue
            appliquer(livre, verdict)
            bilan["bnf" if verdict.notice.source == "BnF" else "openlibrary"] += 1
    client.sauver_cache()
    bilan["erreurs"] = client.erreurs
    bilan["requetes"] = client.requetes
    return bilan


def enrichir_catalogue(rows: list[dict], cfg: Config, simulation: bool = False,
                       progress: Callable[[str, float], None] | None = None
                       ) -> tuple[dict, list[tuple[dict, dict]]]:
    """Verifie les fiches deja au catalogue. Retourne (bilan, [(avant, apres)]).

    Les fiches validees ou corrigees a la main (statut ok, corrige, ignore) et
    celles deja rattachees a une notice ne sont pas touchees.
    """
    from bibliobot.parse import make_key
    from bibliobot.store import UNKNOWN_MARK

    cibles = [r for r in rows
              if str(r.get("statut", "")).lower() not in {"ok", "corrige", "ignore"}
              and not r.get("reference") and r.get("titre")]
    livres = [Book(titre=str(r.get("titre") or ""), serie=str(r.get("serie") or ""),
                   tome=r.get("tome"), auteur=str(r.get("auteur") or ""),
                   confiance=float(r.get("confiance") or 0.0), notes=str(r.get("notes") or ""))
              for r in cibles]
    bilan = enrichir(livres, cfg, progress)

    cles = {r.get("cle") for r in rows}
    changements: list[tuple[dict, dict]] = []
    for row, livre in zip(cibles, livres):
        if not livre.reference:
            continue
        avant = {k: row.get(k) for k in ("titre", "serie", "auteur", "cle")}
        apres = {"auteur": livre.auteur, "reference": livre.reference, "notes": livre.notes,
                 "confiance": livre.confiance, "titre": row.get("titre"),
                 "serie": row.get("serie"), "cle": row.get("cle")}

        # la cle suit le titre ; en cas de collision avec une autre fiche, on
        # garde le titre lu plutot que d'ecraser cette fiche
        ancienne = str(row.get("cle") or "")
        nouvelle = make_key(livre.serie or livre.titre, livre.tome)
        if UNKNOWN_MARK in ancienne and "@" in ancienne:
            nouvelle = f"{make_key(livre.serie or livre.titre, None)}@{ancienne.rsplit('@', 1)[1]}"
        if nouvelle == ancienne or nouvelle not in cles:
            apres.update(titre=livre.titre, serie=livre.serie, cle=nouvelle)
            cles.discard(ancienne)
            cles.add(nouvelle)
        changements.append((avant, apres))
        if not simulation:
            row.update(apres)
    return bilan, changements
