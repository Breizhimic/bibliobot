"""Chaine complete : image -> tranches -> OCR -> fiches livres.

Un cache par image evite de refaire l'OCR (l'etape lente) quand on relance un
export ou qu'on ajoute seulement quelques photos. La cle du cache integre les
parametres de detection : changer un reglage invalide automatiquement le cache.
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

import cv2

from bibliobot.capture import load_image
from bibliobot.config import CACHE, DEBUG_DIR, THUMBS, Config
from bibliobot.detect import detect_spines
from bibliobot.ocr import OcrEngine, build_engine, read_spine
from bibliobot.parse import Book, parse_spine
from bibliobot.viz import annotate, save_thumbnail


def _digest(path: Path, cfg: Config) -> str:
    h = hashlib.sha1()
    h.update(cfg.signature().encode("utf-8"))
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _cache_path(digest: str) -> Path:
    return CACHE / f"{digest}.json"


def process_image(
    path: Path,
    cfg: Config,
    engine: OcrEngine | None = None,
    debug: bool = False,
    use_cache: bool = True,
) -> list[Book]:
    digest = _digest(path, cfg)
    cache_file = _cache_path(digest)

    if use_cache and cfg.use_cache and cache_file.exists() and not debug:
        try:
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            books = []
            for item in cached["tranches"]:
                book = parse_spine(item["lines"], item["scores"], item.get("heights"))
                book.source = path.name
                book.miniature = item.get("miniature", "")
                book.bbox = tuple(item["bbox"])
                books.append(book)
            print(f"  {path.name}: {len(books)} tranche(s) (cache)")
            return books
        except Exception:
            pass  # cache corrompu : on refait le travail

    image = load_image(path)
    spines, straight, dbg = detect_spines(image, cfg)
    engine = engine or build_engine(cfg)

    books: list[Book] = []
    entries: list[dict] = []
    started = time.time()

    prefer: int | None = None
    for spine in spines:
        text = read_spine(spine.image, engine, cfg, prefer=prefer)
        if text.lines:
            prefer = text.rotation
        book = parse_spine(text.lines, text.scores, text.heights)
        book.source = path.name
        book.bbox = spine.bbox

        thumb_name = f"{digest[:10]}_{spine.index:03d}.jpg"
        save_thumbnail(spine.image, THUMBS / thumb_name, cfg.thumb_height,
                       rotation=text.rotation)
        book.miniature = thumb_name

        books.append(book)
        entries.append({
            "bbox": list(spine.bbox), "lines": text.lines, "scores": text.scores,
            "heights": text.heights, "rotation": text.rotation,
            "miniature": thumb_name,
        })

    CACHE.mkdir(parents=True, exist_ok=True)
    cache_file.write_text(
        json.dumps({"image": path.name, "tranches": entries}, ensure_ascii=False),
        encoding="utf-8",
    )

    if debug:
        DEBUG_DIR.mkdir(parents=True, exist_ok=True)
        annotated = annotate(
            straight, spines,
            [b.titre or b.texte_ocr for b in books],
            [b.confiance for b in books],
            dbg,
        )
        out = DEBUG_DIR / f"{path.stem}_debug.jpg"
        cv2.imwrite(str(out), annotated, [cv2.IMWRITE_JPEG_QUALITY, 88])
        print(f"    debug -> {out}")

    lisibles = sum(1 for b in books if b.titre)
    print(f"  {path.name}: {len(spines)} tranche(s), {lisibles} titre(s) lu(s)"
          f"  ({time.time() - started:.1f}s)")
    return books


def process_images(
    paths: list[Path], cfg: Config, debug: bool = False, use_cache: bool = True
) -> list[Book]:
    if not paths:
        return []
    engine = build_engine(cfg)
    print(f"\nMoteur OCR : {engine.name}")
    books: list[Book] = []
    for i, path in enumerate(paths, start=1):
        print(f"[{i}/{len(paths)}]", end=" ")
        try:
            books.extend(process_image(path, cfg, engine, debug=debug, use_cache=use_cache))
        except Exception as exc:
            print(f"  {path.name}: echec ({exc})")
    return books
