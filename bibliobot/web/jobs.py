"""File de traitement des scans.

L'envoi depuis le telephone doit repondre tout de suite : le traitement dure
plusieurs dizaines de secondes. Le fichier est donc depose, un identifiant de
tache est rendu, et le telephone interroge l'avancement.

Un seul travailleur : l'OCR sature deja les coeurs du PC, en lancer deux en
parallele les ralentirait tous les deux.
"""
from __future__ import annotations

import datetime as _dt
import threading
import traceback
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from queue import Queue
from typing import Any

from bibliobot.config import Config
from bibliobot.parse import Book, cluster_series, dedupe
from bibliobot.store import export_excel, load_catalogue, merge, save_catalogue

EN_ATTENTE = "en attente"
EN_COURS = "en cours"
TERMINE = "termine"
ERREUR = "erreur"


@dataclass
class Job:
    id: str
    kind: str                       # "video" ou "photos"
    meuble: str
    etagere: str
    fichiers: list[Path]
    statut: str = EN_ATTENTE
    avancement: float = 0.0
    message: str = "en file d'attente"
    cree: str = field(default_factory=lambda: _dt.datetime.now().isoformat(timespec="seconds"))
    resultat: dict[str, Any] | None = None
    erreur: str | None = None

    def as_dict(self) -> dict:
        return {
            "id": self.id, "type": self.kind, "meuble": self.meuble,
            "etagere": self.etagere, "statut": self.statut,
            "avancement": round(self.avancement, 3), "message": self.message,
            "cree": self.cree, "resultat": self.resultat, "erreur": self.erreur,
        }


class JobQueue:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self._jobs: dict[str, Job] = {}
        self._queue: Queue[str] = Queue()
        self._lock = threading.Lock()
        self._worker = threading.Thread(target=self._run, daemon=True, name="bibliobot-scan")
        self._worker.start()

    # ---------------------------------------------------------------- API
    def submit(self, kind: str, meuble: str, etagere: str, fichiers: list[Path]) -> Job:
        job = Job(id=uuid.uuid4().hex[:12], kind=kind, meuble=meuble,
                  etagere=etagere, fichiers=fichiers)
        with self._lock:
            self._jobs[job.id] = job
        self._queue.put(job.id)
        return job

    def refuse(self, kind: str, meuble: str, etagere: str, message: str) -> Job:
        """Tache creee directement en echec, pour qu'un client affiche le motif.

        Une ancienne version de l'app ne sait pas lire les alertes, mais elle
        affiche deja l'erreur d'une tache : c'est le seul canal fiable pour lui
        expliquer quoi faire.
        """
        job = Job(id=uuid.uuid4().hex[:12], kind=kind, meuble=meuble, etagere=etagere,
                  fichiers=[], statut=ERREUR, message="refuse", erreur=message)
        with self._lock:
            self._jobs[job.id] = job
        return job

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def recent(self, limit: int = 20) -> list[Job]:
        with self._lock:
            jobs = sorted(self._jobs.values(), key=lambda j: j.cree, reverse=True)
        return jobs[:limit]

    @property
    def en_cours(self) -> int:
        with self._lock:
            return sum(1 for j in self._jobs.values() if j.statut in (EN_ATTENTE, EN_COURS))

    # ------------------------------------------------------------- interne
    def _run(self) -> None:
        while True:
            job_id = self._queue.get()
            job = self.get(job_id)
            if job is None:
                continue
            try:
                job.statut = EN_COURS
                job.resultat = self._process(job)
                job.statut = TERMINE
                job.avancement = 1.0
                job.message = "termine"
            except Exception as exc:                      # noqa: BLE001
                job.statut = ERREUR
                job.erreur = str(exc)
                job.message = "echec"
                traceback.print_exc()
            finally:
                self._queue.task_done()

    def _process(self, job: Job) -> dict:
        # importe ici pour que le demarrage du serveur reste instantane :
        # charger OpenCV et le moteur OCR prend plusieurs secondes
        from bibliobot.scan import new_scan_id, scan_photos, scan_sequence, scan_video

        def avance(message: str, ratio: float) -> None:
            job.message = message
            job.avancement = max(job.avancement, min(0.98, ratio))

        scan_id = new_scan_id()
        traitement = {"video": lambda: scan_video(job.fichiers[0], job.meuble, job.etagere,
                                                  self.cfg, progress=avance, scan_id=scan_id),
                      "sequence": lambda: scan_sequence(job.fichiers, job.meuble, job.etagere,
                                                        self.cfg, progress=avance,
                                                        scan_id=scan_id)}
        livres, stats = traitement.get(job.kind, lambda: scan_photos(
            job.fichiers, job.meuble, job.etagere, self.cfg, progress=avance,
            scan_id=scan_id))()

        avance("mise a jour du catalogue", 0.97)
        ajoutes, maj, retenus, catalogue = self._commit(livres, avance)
        stats.update({"ajoutes": ajoutes, "mis_a_jour": maj, "livres": len(retenus),
                      "catalogue": catalogue})
        return {
            "stats": stats,
            "livres": [_resume(livre) for livre in retenus],
        }

    def _commit(self, livres: list[Book], avance=None) -> tuple[int, int, list[Book], dict]:
        """Nettoyage global, verification en ligne, puis fusion dans le catalogue."""
        from bibliobot.catalogues import enrichir

        catalogue = load_catalogue()
        connues = sorted({
            str(r.get("serie") or r.get("titre") or "")
            for r in catalogue
            if str(r.get("statut", "")).lower() in {"ok", "corrige"}
        } - {""})

        cluster_series(livres, self.cfg.series_fuzzy_threshold, known=connues)
        gardes = [b for b in livres if b.titre and b.confiance >= self.cfg.min_confidence_keep]
        # apres le regroupement des series, qui peut encore renommer une serie ;
        # avant le dedoublonnage, qui compare les titres desormais normalises
        bilan = enrichir(gardes, self.cfg, avance)
        gardes = dedupe(gardes)
        gardes.sort(key=lambda b: (b.position if b.position is not None else 9999))

        rows, ajoutes, maj = merge(catalogue, gardes)
        save_catalogue(rows)
        try:
            export_excel(rows)
        except Exception as exc:                          # noqa: BLE001
            print(f"[excel] export differe : {exc}")
        return ajoutes, maj, gardes, bilan


def _resume(livre: Book) -> dict:
    return {
        "cle": livre.cle,
        "titre": livre.titre,
        "serie": livre.serie,
        "tome": livre.tome,
        "auteur": livre.auteur,
        "confiance": livre.confiance,
        "position": livre.position,
        "meuble": livre.meuble,
        "etagere": livre.etagere,
        "miniature": livre.miniature,
        "vue": livre.vue,
        "bbox": list(livre.bbox) if livre.bbox else None,
        "vues": livre.vues,
        "accord": livre.accord,
        "texte_ocr": livre.texte_ocr,
        "statut": livre.statut,
        "reference": livre.reference,
    }
