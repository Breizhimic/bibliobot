"""Mode complementaire : lecture des codes-barres EAN-13 / ISBN.

Quand tu sors un livre de l'etagere, le code-barres donne une identification
exacte la ou l'OCR de tranche reste une approximation. La resolution ISBN ->
metadonnees passe par OpenLibrary puis Google Books : deux API publiques
gratuites, sans cle ni quota payant. Les reponses sont mises en cache localement
pour que les scans suivants fonctionnent hors ligne.
"""
from __future__ import annotations

import json
from pathlib import Path

import cv2
import numpy as np

from bibliobot.config import ISBN_CACHE
from bibliobot.parse import Book, clean_text, extract_volume

_OPENLIBRARY = "https://openlibrary.org/api/books"
_GOOGLE = "https://www.googleapis.com/books/v1/volumes"


# --------------------------------------------------------------------------
# Decodage
# --------------------------------------------------------------------------
def decode(img: np.ndarray) -> list[str]:
    """Retourne les codes EAN-13 lisibles dans l'image."""
    codes: list[str] = []
    try:
        from pyzbar import pyzbar  # type: ignore

        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        for found in pyzbar.decode(gray):
            value = found.data.decode("utf-8", "ignore")
            if value.isdigit() and len(value) in (10, 13):
                codes.append(value)
        if codes:
            return codes
    except ImportError:
        pass
    except Exception as exc:  # pragma: no cover
        print(f"    [code-barres] pyzbar : {exc}")

    # repli : detecteur integre a OpenCV (moins fiable sur les EAN abimes)
    try:
        detector = cv2.barcode.BarcodeDetector()
        ok, decoded, _types, _points = detector.detectAndDecodeWithType(img)
        if ok:
            for value in decoded:
                if value and value.isdigit() and len(value) in (10, 13):
                    codes.append(value)
    except Exception:
        pass
    return codes


def is_isbn(code: str) -> bool:
    return (len(code) == 13 and code.startswith(("978", "979"))) or len(code) == 10


# --------------------------------------------------------------------------
# Resolution ISBN -> metadonnees
# --------------------------------------------------------------------------
def _load_cache() -> dict:
    if ISBN_CACHE.exists():
        try:
            return json.loads(ISBN_CACHE.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def _save_cache(cache: dict) -> None:
    ISBN_CACHE.parent.mkdir(parents=True, exist_ok=True)
    ISBN_CACHE.write_text(json.dumps(cache, indent=2, ensure_ascii=False), encoding="utf-8")


def _from_openlibrary(isbn: str) -> dict | None:
    import requests

    params = {"bibkeys": f"ISBN:{isbn}", "format": "json", "jscmd": "data"}
    resp = requests.get(_OPENLIBRARY, params=params, timeout=8)
    resp.raise_for_status()
    payload = resp.json().get(f"ISBN:{isbn}")
    if not payload:
        return None
    return {
        "titre": payload.get("title", ""),
        "auteur": ", ".join(a.get("name", "") for a in payload.get("authors", []))[:120],
        "editeur": ", ".join(p.get("name", "") for p in payload.get("publishers", []))[:60],
        "annee": str(payload.get("publish_date", ""))[-4:],
        "source": "openlibrary",
    }


def _from_google(isbn: str) -> dict | None:
    import requests

    resp = requests.get(_GOOGLE, params={"q": f"isbn:{isbn}"}, timeout=8)
    resp.raise_for_status()
    items = resp.json().get("items") or []
    if not items:
        return None
    info = items[0].get("volumeInfo", {})
    return {
        "titre": info.get("title", ""),
        "auteur": ", ".join(info.get("authors", []))[:120],
        "editeur": (info.get("publisher") or "")[:60],
        "annee": str(info.get("publishedDate", ""))[:4],
        "source": "googlebooks",
    }


def lookup(isbn: str, online: bool = True) -> dict | None:
    """Metadonnees d'un ISBN, cache local d'abord."""
    cache = _load_cache()
    if isbn in cache:
        return cache[isbn] or None
    if not online:
        return None

    data = None
    for provider in (_from_openlibrary, _from_google):
        try:
            data = provider(isbn)
        except Exception as exc:
            print(f"    [isbn] {provider.__name__} indisponible : {exc}")
            data = None
        if data and data.get("titre"):
            break
    cache[isbn] = data or {}
    _save_cache(cache)
    return data


def book_from_isbn(isbn: str, online: bool = True, source: str = "") -> Book:
    """Fiche livre construite depuis un code-barres."""
    book = Book(isbn=isbn, origine="code-barres", source=source, texte_ocr=isbn)
    data = lookup(isbn, online=online)
    if not data:
        book.titre = f"ISBN {isbn}"
        book.serie = book.titre
        book.confiance = 0.30
        book.notes = "ISBN non resolu (hors ligne ou introuvable)"
        return book

    titre = clean_text(data.get("titre", ""))
    tome, sans_tome = extract_volume(titre)
    book.titre = sans_tome or titre
    book.serie = book.titre
    book.tome = tome
    book.auteur = clean_text(data.get("auteur", ""))
    book.editeur = clean_text(data.get("editeur", ""))
    book.confiance = 0.99            # identification exacte
    book.statut = "ok"
    if data.get("annee"):
        book.notes = f"paru {data['annee']}"
    return book


# --------------------------------------------------------------------------
# Session de scan de codes-barres a la camera
# --------------------------------------------------------------------------
def scan_camera(cfg, online: bool = True) -> list[Book]:
    """Scanne des codes-barres en continu. Q pour terminer."""
    from bibliobot.capture import open_camera

    cap = open_camera(cfg)
    win = "BiblioBot - codes-barres (Q pour terminer)"
    cv2.namedWindow(win, cv2.WINDOW_NORMAL)
    cv2.resizeWindow(win, 1100, 620)
    found: dict[str, Book] = {}
    print("\n  Presente le code-barres au dos du livre. Q pour terminer.\n")

    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            for code in decode(frame):
                if code in found:
                    continue
                book = book_from_isbn(code, online=online, source="camera")
                found[code] = book
                print(f"  + {code}  ->  {book.titre}"
                      + (f" (T.{book.tome})" if book.tome else ""))

            preview = frame.copy()
            cv2.rectangle(preview, (0, 0), (preview.shape[1], 46), (25, 25, 25), -1)
            last = list(found.values())[-1].titre if found else "en attente d'un code..."
            cv2.putText(preview, f"{len(found)} livre(s)  |  {last[:52]}", (14, 31),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.72, (240, 240, 240), 2)
            cv2.imshow(win, preview)

            if (cv2.waitKey(1) & 0xFF) in (ord("q"), ord("Q"), 27):
                break
            if cv2.getWindowProperty(win, cv2.WND_PROP_VISIBLE) < 1:
                break
    finally:
        cap.release()
        cv2.destroyAllWindows()
    return list(found.values())


def scan_images(paths: list[Path], online: bool = True) -> list[Book]:
    from bibliobot.capture import load_image

    found: dict[str, Book] = {}
    for path in paths:
        try:
            img = load_image(path)
        except Exception as exc:
            print(f"  {path.name} : illisible ({exc})")
            continue
        codes = decode(img)
        for code in codes:
            if code not in found:
                found[code] = book_from_isbn(code, online=online, source=path.name)
                print(f"  + {code}  ->  {found[code].titre}")
        if not codes:
            print(f"  {path.name} : aucun code-barres detecte")
    return list(found.values())
