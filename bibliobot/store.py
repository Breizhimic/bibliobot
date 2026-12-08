"""Catalogue et export Excel.

Le catalogue de reference est `data/catalogue.json` ; le fichier Excel en est
une projection, regeneree a chaque scan. Ce choix evite les pertes de donnees
du va-et-vient Excel (formats, lignes deplacees, miniatures) tout en gardant
Excel comme surface de lecture et de correction : la commande `sync-excel`
reinjecte dans le catalogue les colonnes que tu as modifiees a la main.

Fusion entre deux scans :
  - tome identifie   -> cle (serie, tome), la fiche existante est mise a jour ;
  - tome inconnu     -> reconciliation par comptage : on garde le maximum
                        d'exemplaires vus, jamais la somme, sinon chaque scan
                        dupliquerait la meme etagere.
"""
from __future__ import annotations

import datetime as _dt
import json
import shutil
from collections import defaultdict
from dataclasses import asdict
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.drawing.image import Image as XLImage
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from bibliobot.config import CATALOGUE, EXCEL, THUMBS
from bibliobot.parse import UNKNOWN_VOLUME, Book, key_form, make_key, normalize

#: marqueur present dans la cle des fiches dont le tome n'a pas ete lu
UNKNOWN_MARK = f"#{UNKNOWN_VOLUME}"

COLUMNS = [
    ("titre", "Titre", 34),
    ("serie", "Serie", 26),
    ("tome", "Tome", 7),
    ("meuble", "Meuble", 18),
    ("etagere", "Etagere", 14),
    ("position", "Position", 9),
    ("auteur", "Auteur", 20),
    ("editeur", "Editeur", 14),
    ("isbn", "ISBN", 16),
    ("confiance", "Confiance", 10),
    ("statut", "Statut", 13),
    ("premier_scan", "Premier scan", 12),
    ("dernier_scan", "Dernier scan", 12),
    ("origine", "Origine", 12),
    ("vues", "Vues", 7),
    ("source", "Image source", 22),
    ("texte_ocr", "Texte OCR brut", 30),
    ("notes", "Notes", 20),
    ("reference", "Reference catalogue", 30),
    ("cle", "Cle", 24),
    ("miniature", "Miniature", 18),
]

#: position (1-indexee) de chaque champ dans la feuille, calculee une fois
COL_INDEX = {key: i for i, (key, _h, _w) in enumerate(COLUMNS, start=1)}

STATUTS = ["a verifier", "ok", "corrige", "ignore"]

FILL_OK = PatternFill("solid", fgColor="D7EFD9")
FILL_WARN = PatternFill("solid", fgColor="FDEBCD")
FILL_BAD = PatternFill("solid", fgColor="F8D4D2")
FILL_HEAD = PatternFill("solid", fgColor="30414F")


def today() -> str:
    return _dt.date.today().isoformat()


# --------------------------------------------------------------------------
# Catalogue JSON
# --------------------------------------------------------------------------
def load_catalogue() -> list[dict]:
    if not CATALOGUE.exists():
        return []
    try:
        data = json.loads(CATALOGUE.read_text(encoding="utf-8"))
    except Exception as exc:
        print(f"[catalogue] illisible ({exc}) - un nouveau catalogue sera cree")
        return []
    return data.get("livres", []) if isinstance(data, dict) else list(data)


def save_catalogue(rows: list[dict]) -> None:
    CATALOGUE.parent.mkdir(parents=True, exist_ok=True)
    if CATALOGUE.exists():
        shutil.copy2(CATALOGUE, CATALOGUE.with_suffix(".json.bak"))
    payload = {"mis_a_jour": _dt.datetime.now().isoformat(timespec="seconds"), "livres": rows}
    CATALOGUE.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")


def book_to_row(book: Book) -> dict:
    row = asdict(book)
    # le cadre sert a entourer la tranche sur la photo d'etagere : on le garde,
    # en liste pour rester serialisable en JSON
    row["bbox"] = list(book.bbox) if book.bbox else None
    row["cle"] = book.cle
    row["premier_scan"] = today()
    row["dernier_scan"] = today()
    return row


# --------------------------------------------------------------------------
# Fusion
# --------------------------------------------------------------------------
def merge(existing: list[dict], books: list[Book]) -> tuple[list[dict], int, int]:
    """Retourne (catalogue fusionne, nb ajouts, nb mises a jour)."""
    by_key: dict[str, dict] = {}
    for row in existing:
        key = row.get("cle") or make_key(row.get("serie") or row.get("titre", ""),
                                         row.get("tome"))
        row["cle"] = key
        by_key.setdefault(key, row)

    added = updated = 0
    unknown_new: dict[str, list[Book]] = defaultdict(list)

    for book in books:
        if not (book.serie or book.titre):
            continue
        if book.tome is None:
            unknown_new[key_form(book.serie or book.titre)].append(book)
            continue

        key = book.cle
        row = by_key.get(key)
        if row is None:
            by_key[key] = book_to_row(book)
            added += 1
        else:
            _refresh(row, book)
            updated += 1

    # --- tomes inconnus : on aligne le nombre d'exemplaires, sans cumuler ---
    #
    # Le rattachement se fait sur la CLE, pas sur le tome courant. Une fiche
    # "tome inconnu" que tu as corrigee a la main garde sa cle en "#?@n" : elle
    # continue donc d'occuper sa place dans le comptage, et le scan suivant ne
    # recree pas un doublon pour l'exemplaire qu'elle represente.
    unknown_existing: dict[str, list[tuple[int, dict]]] = defaultdict(list)
    for key, row in by_key.items():
        if UNKNOWN_MARK in key:
            prefix, _, rank = key.partition(f"{UNKNOWN_MARK}@")
            unknown_existing[prefix].append((int(rank) if rank.isdigit() else 0, row))

    for series, new_books in unknown_new.items():
        current = [row for _rank, row in sorted(unknown_existing.get(series, []),
                                                key=lambda item: item[0])]
        for row, book in zip(current, new_books):
            _refresh(row, book)
            updated += 1
        next_rank = max((r for r, _ in unknown_existing.get(series, [])), default=-1) + 1
        for offset, extra in enumerate(new_books[len(current):]):
            row = book_to_row(extra)
            row["cle"] = f"{make_key(extra.serie or extra.titre, None)}@{next_rank + offset}"
            by_key[row["cle"]] = row
            added += 1

    rows = list(by_key.values())
    rows.sort(key=lambda r: (normalize(r.get("serie") or r.get("titre", "")),
                             r.get("tome") if r.get("tome") is not None else 999))
    return rows, added, updated


def _refresh(row: dict, book: Book) -> None:
    """Met a jour une fiche existante sans ecraser une correction manuelle."""
    row["dernier_scan"] = today()

    # La localisation se rafraichit toujours, meme sur une fiche verrouillee :
    # un titre corrige a la main reste, mais si tu as deplace le livre, sa place
    # doit suivre.
    if book.meuble or book.etagere:
        row["meuble"] = book.meuble
        row["etagere"] = book.etagere
        row["position"] = book.position
        if book.vue:
            row["vue"] = book.vue
            row["bbox"] = list(book.bbox) if book.bbox else None

    locked = str(row.get("statut", "")).lower() in {"ok", "corrige", "ignore"}
    if locked:
        return
    row["vues"] = book.vues
    row["accord"] = book.accord
    if book.confiance >= float(row.get("confiance") or 0.0):
        row["titre"] = book.titre or row.get("titre", "")
        row["serie"] = book.serie or row.get("serie", "")
        row["confiance"] = book.confiance
        row["texte_ocr"] = book.texte_ocr
        row["source"] = book.source
        if book.miniature:
            row["miniature"] = book.miniature
    for field_name in ("auteur", "editeur", "isbn"):
        if not row.get(field_name) and getattr(book, field_name):
            row[field_name] = getattr(book, field_name)
    # Une notice de catalogue (BnF, Open Library) fait foi sur l'auteur lu : elle
    # remplace un auteur mal lu ou recopie d'un voisin lors d'un scan precedent.
    if book.reference and book.confiance >= float(row.get("confiance") or 0.0):
        row["auteur"] = book.auteur
        row["reference"] = book.reference
        row["notes"] = book.notes


# --------------------------------------------------------------------------
# Export Excel
# --------------------------------------------------------------------------
def export_excel(rows: list[dict], path: Path | None = None, with_thumbs: bool = True) -> Path:
    path = path or EXCEL
    if path.exists():
        backup = path.with_name(f"{path.stem}.bak{path.suffix}")
        shutil.copy2(path, backup)

    wb = Workbook()
    ws = wb.active
    ws.title = "Bibliotheque"

    for col, (_key, header, width) in enumerate(COLUMNS, start=1):
        cell = ws.cell(row=1, column=col, value=header)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = FILL_HEAD
        cell.alignment = Alignment(vertical="center")
        ws.column_dimensions[get_column_letter(col)].width = width
    ws.row_dimensions[1].height = 22
    ws.freeze_panes = "A2"

    thumb_col = len(COLUMNS)
    for r, row in enumerate(rows, start=2):
        for c, (key, _header, _width) in enumerate(COLUMNS, start=1):
            if key == "miniature":
                continue
            value = row.get(key, "")
            if key == "confiance":
                value = float(value or 0.0)
            cell = ws.cell(row=r, column=c, value=value)
            cell.alignment = Alignment(vertical="center", wrap_text=(key == "texte_ocr"))

        conf = float(row.get("confiance") or 0.0)
        fill = FILL_OK if conf >= 0.70 else (FILL_WARN if conf >= 0.45 else FILL_BAD)
        ws.cell(row=r, column=COL_INDEX["confiance"]).fill = fill

        if with_thumbs and row.get("miniature"):
            thumb = THUMBS / row["miniature"]
            if thumb.exists():
                try:
                    image = XLImage(str(thumb))
                    # la miniature est horizontale : on la borne en largeur
                    ratio = min(56.0 / max(1, image.height), 200.0 / max(1, image.width))
                    image.height = max(10, int(image.height * ratio))
                    image.width = max(12, int(image.width * ratio))
                    ws.add_image(image, f"{get_column_letter(thumb_col)}{r}")
                    ws.row_dimensions[r].height = image.height * 0.78 + 6
                except Exception as exc:
                    print(f"[excel] miniature ignoree ({exc})")

    if len(rows) > 0:
        ws.auto_filter.ref = f"A1:{get_column_letter(len(COLUMNS))}{len(rows) + 1}"
        dv = DataValidation(type="list", formula1='"' + ",".join(STATUTS) + '"', allow_blank=True)
        ws.add_data_validation(dv)
        statut = get_column_letter(COL_INDEX["statut"])
        dv.add(f"{statut}2:{statut}{len(rows) + 1}")

    # feuille de synthese par serie
    summary = wb.create_sheet("Series")
    summary.append(["Serie", "Volumes", "Tomes connus", "Manquants probables"])
    for cell in summary[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = FILL_HEAD
    for name, volumes in _series_summary(rows):
        summary.append(volumes)
    for col, width in enumerate([34, 10, 34, 26], start=1):
        summary.column_dimensions[get_column_letter(col)].width = width
    summary.freeze_panes = "A2"

    try:
        wb.save(path)
    except PermissionError:
        # Excel verrouille le fichier tant qu'il est ouvert : on ne perd rien,
        # le catalogue JSON fait foi. On ecrit a cote et on previent.
        secours = path.with_name(
            f"{path.stem}_{_dt.datetime.now():%Y%m%d_%H%M%S}{path.suffix}"
        )
        wb.save(secours)
        print(f"[excel] {path.name} est ouvert dans Excel : export ecrit dans "
              f"{secours.name}.\n        Ferme le fichier puis relance "
              f"`bibliobot export` pour revenir au nom habituel.")
        return secours
    return path


def _series_summary(rows: list[dict]) -> list[tuple[str, list]]:
    groups: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        if str(row.get("statut", "")).lower() == "ignore":
            continue
        groups[row.get("serie") or row.get("titre", "?")].append(row)

    out: list[tuple[str, list]] = []
    for name, items in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        tomes = sorted({int(i["tome"]) for i in items if i.get("tome") is not None})
        missing: list[int] = []
        if len(tomes) >= 2:
            missing = [n for n in range(min(tomes), max(tomes)) if n not in tomes]
        out.append((name, [
            name,
            len(items),
            ", ".join(str(t) for t in tomes) if tomes else "-",
            ", ".join(str(m) for m in missing) if missing else "-",
        ]))
    return out


# --------------------------------------------------------------------------
# Reimport des corrections faites dans Excel
# --------------------------------------------------------------------------
def sync_from_excel(path: Path | None = None) -> tuple[list[dict], int]:
    """Reinjecte les colonnes editables de l'Excel dans le catalogue."""
    path = path or EXCEL
    if not path.exists():
        raise FileNotFoundError(f"{path} introuvable")

    wb = load_workbook(path, data_only=True)
    ws = wb["Bibliotheque"] if "Bibliotheque" in wb.sheetnames else wb.active
    headers = [str(c.value or "").strip() for c in ws[1]]
    index = {name: i for i, name in enumerate(headers)}
    needed = ("Cle", "Titre", "Serie", "Tome", "Auteur", "Editeur", "Statut", "ISBN")
    missing = [n for n in needed if n not in index]
    if missing:
        raise ValueError(f"Colonnes absentes de l'Excel : {', '.join(missing)}")

    rows = load_catalogue()
    by_key = {r.get("cle"): r for r in rows}
    changed = 0

    for excel_row in ws.iter_rows(min_row=2, values_only=True):
        key = excel_row[index["Cle"]]
        if not key or key not in by_key:
            continue
        row = by_key[key]
        before = dict(row)
        for field_name, column in (("titre", "Titre"), ("serie", "Serie"),
                                   ("auteur", "Auteur"), ("editeur", "Editeur"),
                                   ("isbn", "ISBN"), ("statut", "Statut")):
            value = excel_row[index[column]]
            row[field_name] = "" if value is None else str(value).strip()
        tome = excel_row[index["Tome"]]
        try:
            row["tome"] = int(tome) if tome not in (None, "", "-") else None
        except (TypeError, ValueError):
            row["tome"] = None
        if row != before:
            if row.get("statut") == before.get("statut") and str(row.get("statut")) == "a verifier":
                row["statut"] = "corrige"
            row["confiance"] = 1.0 if row.get("statut") in ("ok", "corrige") else row.get("confiance")
            changed += 1

    return rows, changed
