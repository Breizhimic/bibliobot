"""Interface en ligne de commande de BiblioBot."""
from __future__ import annotations

import argparse
import sys
import webbrowser
from pathlib import Path

from bibliobot import __version__
from bibliobot.config import EXCEL, Config, ensure_dirs
from bibliobot.parse import Book, cluster_series, dedupe, normalize
from bibliobot.store import export_excel, load_catalogue, merge, save_catalogue, sync_from_excel


# --------------------------------------------------------------------------
# Etapes communes
# --------------------------------------------------------------------------
def finalise(books: list[Book], cfg: Config, with_thumbs: bool = True) -> None:
    """Nettoyage global, fusion au catalogue, export Excel, resume."""
    if not books:
        print("\nAucun livre detecte. Voir les pistes dans le README (section Reglages).")
        return

    catalogue = load_catalogue()
    known = sorted({
        str(r.get("serie") or r.get("titre") or "")
        for r in catalogue
        if str(r.get("statut", "")).lower() in {"ok", "corrige"}
    } - {""})

    fixed = cluster_series(books, cfg.series_fuzzy_threshold, known=known)
    detectees = len(books)
    books = [b for b in books if b.titre and b.confiance >= cfg.min_confidence_keep]
    ecartees = detectees - len(books)
    if cfg.catalogues_en_ligne:
        from bibliobot.catalogues import enrichir

        print("\nVerification BnF / Open Library...")
        bilan = enrichir(books, cfg)
        print(f"  {bilan['bnf']} reconnu(s) par la BnF, {bilan['openlibrary']} par Open Library, "
              f"{bilan['non_trouves']} non trouve(s)")
    books = dedupe(books)

    rows, added, updated = merge(catalogue, books)
    save_catalogue(rows)
    path = export_excel(rows, with_thumbs=with_thumbs)

    a_verifier = sum(
        1 for r in rows
        if str(r.get("statut", "")).lower() == "a verifier"
        and float(r.get("confiance") or 0.0) < cfg.min_confidence_auto
    )
    series = len({normalize(str(r.get("serie") or r.get("titre", ""))) for r in rows})

    print("\n" + "=" * 62)
    print(f"  {added} nouveau(x) livre(s)   |   {updated} fiche(s) mise(s) a jour")
    if fixed:
        print(f"  {fixed} titre(s) corrige(s) par regroupement de serie")
    if ecartees:
        # Ces zones ont bien ete decoupees mais rien d'exploitable n'en est sorti :
        # souvent un bord d'etagere, parfois un vrai livre mal eclaire.
        print(f"  {ecartees} zone(s) ecartee(s), texte illisible "
              f"(relance avec --debug pour les voir)")
    print(f"  Catalogue : {len(rows)} volume(s), {series} serie(s)")
    print(f"  Excel     : {path}")
    if a_verifier:
        print(f"\n  {a_verifier} fiche(s) a faible confiance a verifier :")
        print("      python -m bibliobot review")
    print("=" * 62)


def collect_paths(values: list[str]) -> list[Path]:
    from bibliobot.capture import iter_images

    targets = [Path(v) for v in values]
    missing = [t for t in targets if not t.exists()]
    for t in missing:
        print(f"[!] introuvable : {t}")
    paths = sorted(iter_images([t for t in targets if t.exists()]))
    if not paths:
        print("Aucune image exploitable (.jpg .jpeg .png .heic ...)")
    return paths


# --------------------------------------------------------------------------
# Commandes
# --------------------------------------------------------------------------
def cmd_scan(args, cfg: Config) -> int:
    from bibliobot.capture import assisted_capture
    from bibliobot.pipeline import process_images

    out_dir = assisted_capture(cfg)
    paths = sorted(p for p in out_dir.glob("*.jpg"))
    if not paths:
        print("Aucune photo capturee.")
        return 1
    books = process_images(paths, cfg, debug=args.debug, use_cache=not args.no_cache)
    finalise(books, cfg, with_thumbs=not args.no_thumbs)
    return 0


def cmd_import(args, cfg: Config) -> int:
    from bibliobot.pipeline import process_images

    paths = collect_paths(args.chemins)
    if not paths:
        return 1
    print(f"{len(paths)} image(s) a traiter")
    books = process_images(paths, cfg, debug=args.debug, use_cache=not args.no_cache)
    finalise(books, cfg, with_thumbs=not args.no_thumbs)
    return 0


def cmd_barcode(args, cfg: Config) -> int:
    from bibliobot import barcode

    online = cfg.isbn_lookup and not args.offline
    if args.chemins:
        paths = collect_paths(args.chemins)
        if not paths:
            return 1
        books = barcode.scan_images(paths, online=online)
    else:
        books = barcode.scan_camera(cfg, online=online)

    if not books:
        print("Aucun code-barres lu.")
        return 1
    print(f"\n{len(books)} livre(s) identifie(s) par code-barres")
    finalise(books, cfg, with_thumbs=not args.no_thumbs)
    return 0


def cmd_export(args, cfg: Config) -> int:
    rows = load_catalogue()
    if not rows:
        print("Catalogue vide : lance d'abord un scan.")
        return 1
    path = export_excel(rows, with_thumbs=not args.no_thumbs)
    print(f"{len(rows)} ligne(s) exportee(s) vers {path}")
    return 0


def cmd_review(args, cfg: Config) -> int:
    from bibliobot.review import build_page

    rows = load_catalogue()
    if not rows:
        print("Catalogue vide : lance d'abord un scan.")
        return 1
    page = build_page(rows, max_items=args.max, threshold=cfg.min_confidence_auto,
                      all_items=args.all)
    print(f"Page de verification : {page}")
    if not args.no_open:
        webbrowser.open(page.as_uri())
    print("Corrige, clique sur 'Telecharger corrections.json', puis :")
    print("    python -m bibliobot apply-review corrections.json")
    return 0


def cmd_apply_review(args, cfg: Config) -> int:
    from bibliobot.review import apply_corrections

    path = Path(args.fichier)
    if not path.exists():
        print(f"{path} introuvable (regarde dans ton dossier Telechargements)")
        return 1
    rows, applied = apply_corrections(path)
    export_excel(rows, with_thumbs=not args.no_thumbs)
    print(f"{applied} correction(s) appliquee(s). Excel regenere : {EXCEL}")
    return 0


def cmd_sync_excel(args, cfg: Config) -> int:
    try:
        rows, changed = sync_from_excel()
    except (FileNotFoundError, ValueError) as exc:
        print(f"[!] {exc}")
        return 1
    save_catalogue(rows)
    export_excel(rows, with_thumbs=not args.no_thumbs)
    print(f"{changed} ligne(s) reprise(s) depuis l'Excel vers le catalogue.")
    return 0


def cmd_stats(args, cfg: Config) -> int:
    rows = load_catalogue()
    if not rows:
        print("Catalogue vide.")
        return 0
    groups: dict[str, list[dict]] = {}
    for row in rows:
        groups.setdefault(str(row.get("serie") or row.get("titre", "?")), []).append(row)

    a_verifier = sum(1 for r in rows if str(r.get("statut", "")).lower() == "a verifier")
    print(f"\n{len(rows)} volume(s)   |   {len(groups)} serie(s)   |   "
          f"{a_verifier} a verifier\n")
    for name, items in sorted(groups.items(), key=lambda kv: -len(kv[1]))[:25]:
        tomes = sorted({int(i["tome"]) for i in items if i.get("tome") is not None})
        trous = [n for n in range(min(tomes), max(tomes))
                 if n not in tomes] if len(tomes) >= 2 else []
        ligne = f"  {len(items):>3}x  {name[:44]:<44}"
        if trous:
            ligne += f"  manque : {', '.join(str(t) for t in trous[:12])}"
        print(ligne)
    if len(groups) > 25:
        print(f"  ... et {len(groups) - 25} autre(s) serie(s). Detail complet dans l'Excel.")
    return 0


def _tailscale_urls(port: int) -> list[str]:
    """URLs HTTPS publiees par `tailscale serve` vers ce port local."""
    import json
    import shutil
    import subprocess

    exe = shutil.which("tailscale") or r"C:\Program Files\Tailscale\tailscale.exe"
    try:
        sortie = subprocess.run([exe, "serve", "status", "--json"], capture_output=True,
                                text=True, timeout=10, check=True).stdout
        web = (json.loads(sortie or "{}").get("Web") or {})
    except Exception:
        return []

    urls = []
    for hote, conf in web.items():
        for chemin, handler in (conf.get("Handlers") or {}).items():
            cible = str(handler.get("Proxy", "")).rstrip("/")
            if cible.endswith(f":{port}"):
                hote_affiche = hote[:-4] if hote.endswith(":443") else hote
                urls.append(f"https://{hote_affiche}{chemin if chemin != '/' else '/'}")
    return urls


def _lan_ips() -> list[str]:
    """Adresses IPv4 du reseau local, sans Tailscale ni cartes virtuelles.

    `getaddrinfo(gethostname())` rate des interfaces (le Wi-Fi notamment) et
    remonte les cartes VirtualBox : on interroge plutot la table de routage, en
    ouvrant une socket UDP vers une adresse locale sans rien envoyer.
    """
    import socket

    ips: list[str] = []
    for cible in ("192.168.1.1", "10.0.0.1", "172.16.0.1"):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect((cible, 9))
                ip = s.getsockname()[0]
        except OSError:
            continue
        if not ip.startswith(("127.", "100.", "169.254.", "192.168.56.")) and ip not in ips:
            ips.append(ip)
    return ips


def cmd_serve(args, cfg: Config) -> int:
    import uvicorn

    port = args.port
    tailscale = _tailscale_urls(port)

    print("\n" + "=" * 62)
    print("  BiblioBot - serveur de scan")
    print("=" * 62)
    if tailscale:
        for url in tailscale:
            print(f"  iPhone (recommande) : {url}")
        print("      HTTPS via Tailscale : app installable + notifications")
    else:
        print("  Tailscale non configure pour ce port. Pour l'activer :")
        print(f"      tailscale serve --bg --https=8443 {port}")
    local_seul = args.host in ("127.0.0.1", "localhost")
    if not local_seul:
        for ip in _lan_ips():
            print(f"  iPhone (Wi-Fi)      : http://{ip}:{port}")
            print("      HTTP simple : pas de notifications, pare-feu a ouvrir")
    print(f"  Ce PC               : http://localhost:{port}")
    print("\n  Sur l'iPhone : Safari > Partager > Sur l'ecran d'accueil.")
    if local_seul:
        print("  Ecoute limitee a ce PC (Tailscale y accede, pas le Wi-Fi local).")
        print("  Arret : \"Arreter BiblioBot.bat\".")
    else:
        print("  Laisse cette fenetre ouverte pendant les scans. Ctrl+C pour arreter.")
    print("=" * 62 + "\n", flush=True)

    uvicorn.run("bibliobot.web.app:app", host=args.host, port=port,
                log_level="warning", access_log=False)
    return 0


def cmd_verifier(args, cfg: Config) -> int:
    from bibliobot.catalogues import enrichir_catalogue

    rows = load_catalogue()
    if not rows:
        print("Catalogue vide.")
        return 1
    print("Verification des fiches dans les catalogues BnF / Open Library...")
    bilan, changements = enrichir_catalogue(rows, cfg, simulation=args.simulation)
    for avant, apres in changements:
        titre = avant["titre"] if avant["titre"] == apres["titre"] else f"{avant['titre']} -> {apres['titre']}"
        auteur = avant["auteur"] if avant["auteur"] == apres["auteur"] \
            else f"{avant['auteur'] or '(vide)'} -> {apres['auteur'] or '(vide)'}"
        print(f"  {titre}\n      auteur : {auteur}\n      {apres['reference']}")
    print(f"\n{bilan['bnf']} reconnue(s) par la BnF, {bilan['openlibrary']} par Open Library, "
          f"{bilan['non_trouves']} non trouvee(s)"
          + (f", {bilan['erreurs']} erreur(s) reseau" if bilan.get("erreurs") else ""))
    if args.simulation:
        print("Simulation : catalogue inchange.")
        return 0
    if changements:
        save_catalogue(rows)
        path = export_excel(rows, with_thumbs=not args.no_thumbs)
        print(f"Catalogue et Excel mis a jour : {path}")
    return 0


def cmd_config(args, cfg: Config) -> int:
    cfg.dump()
    print("config.json ecrit avec les valeurs actuelles. Edite-le puis relance un scan.")
    return 0


# --------------------------------------------------------------------------
# Parseur
# --------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m bibliobot",
        description="Indexe une bibliotheque en lisant les tranches des livres.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Exemples :\n"
            "  python -m bibliobot import photos/ --debug\n"
            "  python -m bibliobot scan --debug\n"
            "  python -m bibliobot review\n"
            "  python -m bibliobot barcode\n"
        ),
    )
    parser.add_argument("--version", action="version", version=f"BiblioBot {__version__}")
    _add_common(parser, suppress=False)

    # Les memes options sont acceptees apres la sous-commande (ordre naturel :
    # `import photos/ --debug`). SUPPRESS evite que le defaut de la sous-commande
    # n'ecrase une valeur donnee avant elle.
    common = argparse.ArgumentParser(add_help=False)
    _add_common(common, suppress=True)

    sub = parser.add_subparsers(dest="commande", required=True)

    s = sub.add_parser("scan", parents=[common],
                       help="capture assistee a la camera puis indexation")
    s.set_defaults(func=cmd_scan)

    s = sub.add_parser("import", parents=[common], help="indexe des photos deja prises")
    s.add_argument("chemins", nargs="+", help="fichiers et/ou dossiers d'images")
    s.set_defaults(func=cmd_import)

    s = sub.add_parser("barcode", parents=[common],
                       help="lecture de codes-barres EAN/ISBN (mode complementaire)")
    s.add_argument("chemins", nargs="*", help="images ; sans argument, utilise la camera")
    s.add_argument("--offline", action="store_true", help="pas de resolution ISBN en ligne")
    s.set_defaults(func=cmd_barcode)

    s = sub.add_parser("review", parents=[common],
                       help="page HTML de verification des fiches douteuses")
    s.add_argument("--max", type=int, default=300, help="nombre de fiches affichees")
    s.add_argument("--all", action="store_true", help="affiche tout le catalogue")
    s.add_argument("--no-open", action="store_true", help="ne pas ouvrir le navigateur")
    s.set_defaults(func=cmd_review)

    s = sub.add_parser("apply-review", parents=[common], help="applique un corrections.json")
    s.add_argument("fichier")
    s.set_defaults(func=cmd_apply_review)

    s = sub.add_parser("sync-excel", parents=[common],
                       help="reprend les corrections faites dans l'Excel")
    s.set_defaults(func=cmd_sync_excel)

    s = sub.add_parser("export", parents=[common],
                       help="regenere l'Excel depuis le catalogue")
    s.set_defaults(func=cmd_export)

    s = sub.add_parser("stats", parents=[common],
                       help="resume du catalogue et tomes manquants")
    s.set_defaults(func=cmd_stats)

    s = sub.add_parser("serve", parents=[common],
                       help="demarre la web app (scan depuis l'iPhone)")
    s.add_argument("--port", type=int, default=8000)
    s.add_argument("--host", default="0.0.0.0",
                   help="0.0.0.0 pour etre joignable depuis le telephone")
    s.set_defaults(func=cmd_serve)

    s = sub.add_parser("verifier", parents=[common],
                       help="verifie titres et auteurs du catalogue a la BnF / Open Library")
    s.add_argument("--simulation", action="store_true",
                   help="affiche les changements sans modifier le catalogue")
    s.set_defaults(func=cmd_verifier)

    s = sub.add_parser("config", parents=[common], help="ecrit un config.json editable")
    s.set_defaults(func=cmd_config)
    return parser


def _add_common(parser: argparse.ArgumentParser, suppress: bool) -> None:
    flag = argparse.SUPPRESS if suppress else None
    parser.add_argument("--camera", type=int, default=flag,
                        help="index de la camera (0, 1, ...)")
    parser.add_argument("--backend", choices=["rapidocr", "tesseract"], default=flag,
                        help="moteur OCR")
    parser.add_argument("--debug", action="store_true", default=flag if suppress else False,
                        help="enregistre les images annotees dans data/debug/")
    parser.add_argument("--no-cache", action="store_true", default=flag if suppress else False,
                        help="ignore le cache OCR")
    parser.add_argument("--no-thumbs", action="store_true", default=flag if suppress else False,
                        help="Excel sans miniatures (fichier plus leger)")
    parser.add_argument("--fast", action="store_true", default=flag if suppress else False,
                        help="un seul sens de rotation a l'OCR : ~2x plus rapide")


def main(argv: list[str] | None = None) -> int:
    ensure_dirs()
    args = build_parser().parse_args(argv)
    cfg = Config.load()
    if args.camera is not None:
        cfg.camera_index = args.camera
    if args.backend:
        cfg.ocr_backend = args.backend
    if args.fast:
        cfg.try_both_rotations = False
    try:
        return args.func(args, cfg)
    except KeyboardInterrupt:
        print("\nInterrompu.")
        return 130
    except RuntimeError as exc:
        print(f"\n[!] {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
