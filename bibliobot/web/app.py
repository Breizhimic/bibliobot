"""Serveur BiblioBot : le telephone filme et envoie, le PC detecte et indexe.

Rien ne sort de la machine : l'OCR, le catalogue et les images restent en local.
Le telephone ne sert que de camera et d'ecran.
"""
from __future__ import annotations

import io
import shutil
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from bibliobot.config import EXCEL, THUMBS, UPLOADS, VUES, Config, ensure_dirs
from bibliobot.parse import key_form, normalize
from bibliobot.store import load_catalogue, save_catalogue, export_excel
from bibliobot.web.jobs import JobQueue

STATIC = Path(__file__).parent / "static"
VIDEO_SUFFIXES = {".mp4", ".mov", ".m4v", ".avi", ".mkv", ".webm", ".3gp", ".qt"}

#: version de l'interface ; a changer avec app.js (constante BUILD) a chaque evolution
BUILD = "2026-09-14.2"
JOURNAL = Path(__file__).resolve().parents[2] / "logs" / "envois.log"

MESSAGE_ANCIENNE_APP = (
    "Ton app est une ancienne version, restée en cache sur le téléphone. Elle filme "
    "en vidéo, qu'iOS réduit à 480×360 : les titres deviennent illisibles. "
    "Supprime BiblioBot de l'écran d'accueil, rouvre l'adresse dans Safari, "
    "réinstalle-la, puis utilise le bouton « Scanner l'étagère »."
)
MESSAGE_RESOLUTION = (
    "Reçu en {l}×{h} : trop petit pour lire les tranches, scan annulé pour ne pas "
    "remplir le catalogue d'erreurs. {conseil}"
)

app = FastAPI(title="BiblioBot", docs_url=None, redoc_url=None)
cfg = Config.load()
ensure_dirs()
queue = JobQueue(cfg)


# --------------------------------------------------------------------------
# Coquille PWA
# --------------------------------------------------------------------------
@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/sw.js")
def service_worker() -> FileResponse:
    # le service worker doit etre servi depuis la racine pour controler tout le site
    return FileResponse(STATIC / "sw.js", media_type="application/javascript",
                        headers={"Cache-Control": "no-cache"})


@app.get("/manifest.webmanifest")
def manifest() -> FileResponse:
    return FileResponse(STATIC / "manifest.webmanifest",
                        media_type="application/manifest+json")


# --------------------------------------------------------------------------
# Scans
# --------------------------------------------------------------------------
@app.get("/api/version")
def version() -> dict:
    return {"build": BUILD}


@app.post("/api/scan")
async def upload(
    meuble: str = Form(""),
    etagere: str = Form(""),
    mode: str = Form(""),
    client: str = Form(""),
    files: list[UploadFile] = File(...),
) -> JSONResponse:
    if not files:
        raise HTTPException(status_code=400, detail="aucun fichier recu")

    dossier = UPLOADS / _slug(f"{meuble}_{etagere}") if (meuble or etagere) else UPLOADS / "scan"
    dossier = _unique_dir(dossier)
    dossier.mkdir(parents=True, exist_ok=True)

    chemins: list[Path] = []
    for item in files:
        nom = Path(item.filename or "media").name
        cible = dossier / nom
        # ecriture par blocs : une video 4K peut peser plusieurs centaines de Mo
        with cible.open("wb") as sortie:
            shutil.copyfileobj(item.file, sortie, length=1 << 20)
        await item.close()
        chemins.append(cible)

    est_video = any(p.suffix.lower() in VIDEO_SUFFIXES for p in chemins)
    if mode == "sequence" and not est_video:
        kind = "sequence"            # images du scanner integre, dans l'ordre du balayage
    elif est_video:
        kind = "video"
        chemins = [p for p in chemins if p.suffix.lower() in VIDEO_SUFFIXES][:1]
    else:
        kind = "photos"

    largeur, hauteur = _resolution(chemins[0], est_video)
    _journal(client, mode, kind, chemins, largeur, hauteur)
    meuble, etagere = meuble.strip(), etagere.strip()

    # Garde-fou 1 : ancienne version de l'app (cache du telephone). Elle ne
    # connait que la video, qu'iOS reduit a 480x360 : on explique plutot que de
    # remplir le catalogue de titres faux et de doublons.
    if not client:
        shutil.rmtree(dossier, ignore_errors=True)
        job = queue.refuse(kind, meuble, etagere, MESSAGE_ANCIENNE_APP)
        return JSONResponse({"job": job.as_dict()}, status_code=202)

    # Garde-fou 2 : image ou video trop petite pour lire une tranche.
    if largeur and hauteur and min(largeur, hauteur) < 700:
        shutil.rmtree(dossier, ignore_errors=True)
        job = queue.refuse(kind, meuble, etagere, MESSAGE_RESOLUTION.format(
            l=largeur, h=hauteur,
            conseil=("iOS réduit les vidéos choisies dans Photos. Utilise « Scanner "
                     "l'étagère », ou choisis la vidéo via Fichiers."
                     if est_video else
                     "Rapproche-toi de l'étagère, ou utilise « Scanner l'étagère »."),
        ))
        return JSONResponse({"job": job.as_dict()}, status_code=202)

    job = queue.submit(kind, meuble, etagere, chemins)
    return JSONResponse({"job": job.as_dict()}, status_code=202)


@app.get("/api/etat")
def etat_lecteur() -> dict:
    """Indique au telephone si la lecture IA est disponible avant de scanner."""
    if cfg.lecteur != "vision":
        return {"lecteur": "ocr", "pret": True, "message": "lecture OCR"}
    from bibliobot.vlm import VlmReader

    pret, message = VlmReader(cfg).available()
    return {"lecteur": "vision" if pret else "ocr", "pret": pret, "message": message}


@app.get("/api/jobs/{job_id}")
def etat_job(job_id: str) -> dict:
    job = queue.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="tache inconnue")
    return job.as_dict()


@app.get("/api/jobs")
def liste_jobs() -> dict:
    return {"jobs": [j.as_dict() for j in queue.recent()], "en_cours": queue.en_cours}


# --------------------------------------------------------------------------
# Catalogue et recherche
# --------------------------------------------------------------------------
@app.get("/api/books")
def chercher(q: str = "", meuble: str = "", etagere: str = "", limit: int = 60) -> dict:
    rows = load_catalogue()
    requete = key_form(q)

    if requete:
        trouves = []
        for row in rows:
            cible = key_form(f"{row.get('serie', '')} {row.get('titre', '')} "
                             f"{row.get('auteur', '')}")
            if requete in cible:
                # un livre dont le titre commence par la requete passe devant
                rang = 0 if cible.startswith(requete) else 1
                trouves.append((rang, row))
        rows = [r for _rang, r in sorted(trouves, key=lambda t: (
            t[0], normalize(t[1].get("serie", "")), t[1].get("tome") or 0))]

    if meuble:
        rows = [r for r in rows if r.get("meuble") == meuble]
    if etagere:
        rows = [r for r in rows if r.get("etagere") == etagere]

    return {"total": len(rows), "livres": [_public(r) for r in rows[:limit]]}


@app.get("/api/shelves")
def etageres() -> dict:
    rows = load_catalogue()
    meubles: dict[str, dict[str, int]] = {}
    for row in rows:
        meuble = row.get("meuble") or ""
        etagere = row.get("etagere") or ""
        if not meuble and not etagere:
            continue
        meubles.setdefault(meuble, {}).setdefault(etagere, 0)
        meubles[meuble][etagere] += 1
    return {"meubles": [
        {"nom": nom, "etageres": [{"nom": e, "livres": n} for e, n in sorted(rayons.items())]}
        for nom, rayons in sorted(meubles.items())
    ]}


@app.get("/api/stats")
def stats() -> dict:
    rows = load_catalogue()
    series: dict[str, int] = {}
    for row in rows:
        series[row.get("serie") or row.get("titre", "?")] = \
            series.get(row.get("serie") or row.get("titre", "?"), 0) + 1
    a_verifier = sum(1 for r in rows
                     if str(r.get("statut", "")).lower() == "a verifier"
                     and float(r.get("confiance") or 0.0) < cfg.min_confidence_auto)
    return {
        "volumes": len(rows),
        "series": len(series),
        "a_verifier": a_verifier,
        "localises": sum(1 for r in rows if r.get("meuble") or r.get("etagere")),
        "top": sorted(({"serie": s, "volumes": n} for s, n in series.items()),
                      key=lambda d: -d["volumes"])[:12],
    }


@app.post("/api/books")
async def corriger(cle: str = Form(...), titre: str = Form(None), tome: str = Form(None),
                   auteur: str = Form(None), statut: str = Form(None)) -> dict:
    # La cle contient '#' et '?' : elle transite en corps de formulaire et non
    # dans le chemin, ou ces caracteres seraient interpretes par le navigateur.
    rows = load_catalogue()
    cible = next((r for r in rows if r.get("cle") == cle), None)
    if cible is None:
        raise HTTPException(status_code=404, detail="livre inconnu")

    if titre is not None and titre.strip():
        # la serie ne suit le titre que si elle en etait une copie (roman) ;
        # une BD garde sa serie quand on corrige le titre du volume
        if not cible.get("serie") or cible.get("serie") == cible.get("titre"):
            cible["serie"] = titre.strip()
        cible["titre"] = titre.strip()
    if tome is not None:
        valeur = tome.strip()
        cible["tome"] = int(valeur) if valeur.isdigit() else None
    if auteur is not None:
        cible["auteur"] = auteur.strip()
    if statut:
        cible["statut"] = statut
        cible["confiance"] = 1.0 if statut in ("ok", "corrige") else 0.0
    elif titre is not None or tome is not None:
        cible["statut"] = "corrige"
        cible["confiance"] = 1.0

    save_catalogue(rows)
    try:
        export_excel(rows)
    except Exception as exc:                              # noqa: BLE001
        print(f"[excel] export differe : {exc}")
    return _public(cible)


# --------------------------------------------------------------------------
# Images
# --------------------------------------------------------------------------
@app.get("/api/thumb/{nom}")
def miniature(nom: str) -> FileResponse:
    chemin = THUMBS / Path(nom).name
    if not chemin.exists():
        raise HTTPException(status_code=404, detail="miniature absente")
    return FileResponse(chemin, media_type="image/jpeg",
                        headers={"Cache-Control": "max-age=86400"})


@app.get("/api/locate")
def localiser(cle: str, largeur: int = 1400) -> Response:
    """Photo de l'etagere avec la tranche du livre entouree.

    C'est la reponse la plus directe a "ou est ce livre ?" : on voit la tranche
    dans son voisinage reel, ce qu'aucune coordonnee ne remplace.
    """
    rows = load_catalogue()
    livre = next((r for r in rows if r.get("cle") == cle), None)
    if livre is None:
        raise HTTPException(status_code=404, detail="livre inconnu")

    vue = livre.get("vue") or livre.get("source")
    chemin = _trouver_vue(vue)
    if chemin is None:
        raise HTTPException(status_code=404, detail="aucune photo d'etagere pour ce livre")

    import cv2
    import numpy as np

    image = cv2.imread(str(chemin))
    if image is None:
        raise HTTPException(status_code=404, detail="photo d'etagere illisible")

    bbox = livre.get("bbox")
    if bbox and len(bbox) == 4:
        x0, y0, x1, y1 = (int(v) for v in bbox)
        voile = image.copy()
        cv2.rectangle(voile, (0, 0), (image.shape[1], image.shape[0]), (0, 0, 0), -1)
        cv2.rectangle(voile, (x0, y0), (x1, y1), (255, 255, 255), -1)
        # tout s'assombrit sauf la tranche cherchee
        image = np.where(voile == 255, image, (image * 0.42).astype(image.dtype))
        epaisseur = max(3, image.shape[1] // 320)
        cv2.rectangle(image, (x0, y0), (x1, y1), (60, 225, 90), epaisseur)

    if image.shape[1] > largeur:
        facteur = largeur / image.shape[1]
        image = cv2.resize(image, None, fx=facteur, fy=facteur, interpolation=cv2.INTER_AREA)

    ok, encode = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 82])
    if not ok:
        raise HTTPException(status_code=500, detail="encodage impossible")
    return Response(io.BytesIO(encode.tobytes()).getvalue(), media_type="image/jpeg")


@app.get("/api/export")
def telecharger_excel() -> FileResponse:
    if not EXCEL.exists():
        rows = load_catalogue()
        if not rows:
            raise HTTPException(status_code=404, detail="catalogue vide")
        export_excel(rows)
    return FileResponse(EXCEL, filename="bibliotheque.xlsx",
                        media_type="application/vnd.openxmlformats-officedocument."
                                   "spreadsheetml.sheet")


# --------------------------------------------------------------------------
# Utilitaires
# --------------------------------------------------------------------------
def _public(row: dict) -> dict:
    champs = ("cle", "titre", "serie", "tome", "auteur", "editeur", "confiance",
              "statut", "meuble", "etagere", "position", "miniature", "vue",
              "texte_ocr", "vues", "dernier_scan", "reference")
    sortie = {c: row.get(c) for c in champs}
    sortie["localise"] = bool(row.get("vue") and row.get("bbox"))
    return sortie


def _trouver_vue(nom: str | None) -> Path | None:
    if not nom:
        return None
    nom = Path(nom).name
    for dossier in sorted(VUES.iterdir(), reverse=True) if VUES.exists() else []:
        if dossier.is_dir():
            candidat = dossier / nom
            if candidat.exists():
                return candidat
    return None


def _resolution(chemin: Path, est_video: bool) -> tuple[int, int]:
    try:
        if est_video:
            from bibliobot.video import probe_resolution

            return probe_resolution(chemin)
        from PIL import Image

        with Image.open(chemin) as im:
            return im.size
    except Exception:
        return 0, 0


def _journal(client: str, mode: str, kind: str, chemins: list[Path],
             largeur: int, hauteur: int) -> None:
    """Trace chaque envoi : c'est ce qui permet de savoir ce que le telephone a
    vraiment transmis (version de l'app, mode, resolution), sans le deviner."""
    import datetime as _dt

    try:
        JOURNAL.parent.mkdir(parents=True, exist_ok=True)
        taille = sum(p.stat().st_size for p in chemins) / 1e6
        with JOURNAL.open("a", encoding="utf-8") as f:
            f.write(f"{_dt.datetime.now():%Y-%m-%d %H:%M:%S}  client={client or 'ANCIEN'}  "
                    f"mode={mode or '-'}  type={kind}  fichiers={len(chemins)}  "
                    f"{taille:.1f} Mo  resolution={largeur}x{hauteur}\n")
    except OSError:
        pass


def _slug(texte: str) -> str:
    propre = "".join(c if c.isalnum() or c in "-_" else "_" for c in texte.strip())
    return propre.strip("_") or "scan"


def _unique_dir(base: Path) -> Path:
    if not base.exists():
        return base
    for n in range(2, 999):
        candidat = base.with_name(f"{base.name}_{n}")
        if not candidat.exists():
            return candidat
    return base


@app.middleware("http")
async def revalider_statiques(request, call_next):
    """Force la revalidation des fichiers de l'interface.

    Sans cela, une modification du CSS ou du JS reste invisible tant que le
    telephone n'a pas vide son cache -- et sur iOS c'est particulierement
    penible. Les fichiers pesent quelques kilo-octets : la revalidation sur le
    reseau local ne coute rien.
    """
    reponse = await call_next(request)
    if request.url.path.startswith("/static/") and not request.url.path.endswith(".png"):
        reponse.headers["Cache-Control"] = "no-cache, must-revalidate"
    return reponse


app.mount("/static", StaticFiles(directory=STATIC), name="static")
