"""Verification manuelle legere.

Genere une page HTML locale : miniature de la tranche a gauche, champs
editables a droite, triee par confiance croissante (donc les erreurs d'abord).
Un bouton telecharge un fichier `corrections.json` que `apply-review` reinjecte
dans le catalogue. Aucun serveur, aucun reseau : la page s'ouvre en file://.
"""
from __future__ import annotations

import base64
import html
import json
from pathlib import Path

from bibliobot.config import REVIEW_HTML, THUMBS
from bibliobot.store import load_catalogue, save_catalogue

_CSS = """
:root { color-scheme: light dark;
  --bg:#f6f6f4; --card:#fff; --ink:#1b1b1a; --muted:#6b6b68; --line:#e2e2dd;
  --bad:#d63c37; --warn:#e07b16; --ok:#2eaa4a; --accent:#30414f; }
@media (prefers-color-scheme: dark) { :root {
  --bg:#16181a; --card:#1f2225; --ink:#e9e9e6; --muted:#9a9a96; --line:#32363a; --accent:#8fb8dd; } }
* { box-sizing:border-box; }
body { margin:0; background:var(--bg); color:var(--ink);
  font:15px/1.45 ui-sans-serif,system-ui,"Segoe UI",sans-serif; }
header { position:sticky; top:0; z-index:5; background:var(--accent); color:#fff;
  padding:14px 20px; display:flex; gap:16px; align-items:center; flex-wrap:wrap; }
header h1 { font-size:17px; margin:0; font-weight:650; }
header .stat { font-size:13px; opacity:.85; }
button { font:inherit; border:0; border-radius:7px; padding:8px 14px; cursor:pointer;
  background:#fff; color:var(--accent); font-weight:600; }
button.ghost { background:rgba(255,255,255,.16); color:#fff; }
main { padding:18px; max-width:1080px; margin:0 auto; }
.row { display:flex; gap:16px; background:var(--card); border:1px solid var(--line);
  border-radius:10px; padding:12px; margin-bottom:10px; align-items:flex-start; }
.row.done { opacity:.45; }
.thumb { flex:0 0 auto; background:#00000012; border-radius:6px; padding:4px; }
.thumb img { display:block; max-height:64px; width:auto; max-width:260px; object-fit:contain;
  transform-origin:left center; transition:transform .15s; }
.thumb img:hover { transform:scale(2.2); position:relative; z-index:3; }
.fields { flex:1 1 auto; display:grid; grid-template-columns:2fr 70px 1.3fr; gap:8px; }
.fields label { font-size:11px; text-transform:uppercase; letter-spacing:.04em; color:var(--muted); }
input { width:100%; font:inherit; padding:7px 9px; border-radius:6px;
  border:1px solid var(--line); background:var(--bg); color:var(--ink); }
.meta { grid-column:1/-1; font-size:12px; color:var(--muted);
  display:flex; gap:14px; flex-wrap:wrap; align-items:center; }
.badge { font-weight:700; padding:2px 7px; border-radius:5px; color:#fff; font-size:11px; }
.raw { font-family:ui-monospace,Consolas,monospace; }
.actions { display:flex; gap:6px; }
.actions button { padding:6px 10px; font-size:13px; background:var(--bg);
  color:var(--ink); border:1px solid var(--line); }
.actions button.sel { background:var(--accent); color:#fff; border-color:var(--accent); }
footer { padding:24px; text-align:center; color:var(--muted); font-size:13px; }
"""

_JS = """
// Les cles de fiche contiennent des espaces : on adresse les lignes par index
// et on ne manipule la cle reelle que via le tableau KEYS.
const state = {};
function mark(i, statut, btn) {
  const key = KEYS[i];
  state[key] = Object.assign(state[key] || {}, {statut});
  const row = document.getElementById('r-' + i);
  row.querySelectorAll('.actions button').forEach(b => b.classList.remove('sel'));
  btn.classList.add('sel');
  row.classList.toggle('done', statut === 'ignore');
  refresh();
}
function edit(i, field, value) {
  const key = KEYS[i];
  state[key] = Object.assign(state[key] || {}, {[field]: value});
  refresh();
}
function refresh() {
  document.getElementById('count').textContent = Object.keys(state).length;
}
function download() {
  const payload = Object.entries(state).map(([cle, v]) => Object.assign({cle}, v));
  if (!payload.length) { alert("Aucune modification a enregistrer."); return; }
  const blob = new Blob([JSON.stringify(payload, null, 2)], {type: 'application/json'});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = 'corrections.json';
  a.click();
  URL.revokeObjectURL(a.href);
}
document.addEventListener('keydown', e => {
  if ((e.ctrlKey || e.metaKey) && e.key === 's') { e.preventDefault(); download(); }
});
"""


def _thumb_uri(name: str) -> str:
    if not name:
        return ""
    path = THUMBS / name
    if not path.exists():
        return ""
    data = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:image/jpeg;base64,{data}"


def _badge(conf: float) -> str:
    colour = "#2eaa4a" if conf >= 0.70 else ("#e07b16" if conf >= 0.45 else "#d63c37")
    return f'<span class="badge" style="background:{colour}">{conf:.2f}</span>'


def build_page(
    rows: list[dict], max_items: int = 300, threshold: float = 0.70, all_items: bool = False
) -> Path:
    candidates = [
        r for r in rows
        if all_items or (
            str(r.get("statut", "")).lower() == "a verifier"
            and float(r.get("confiance") or 0.0) < threshold
        )
    ]
    candidates.sort(key=lambda r: float(r.get("confiance") or 0.0))
    shown = candidates[:max_items]

    cards = []
    keys = [str(row.get("cle", "")) for row in shown]
    for i, row in enumerate(shown):
        conf = float(row.get("confiance") or 0.0)
        uri = _thumb_uri(str(row.get("miniature") or ""))
        thumb = (f'<div class="thumb"><img src="{uri}" alt=""></div>' if uri
                 else '<div class="thumb" style="width:180px;height:64px"></div>')
        tome = row.get("tome")
        cards.append(f"""
<div class="row" id="r-{i}">
  {thumb}
  <div class="fields">
    <div><label>Titre</label>
      <input value="{html.escape(str(row.get('titre', '')), quote=True)}"
             oninput="edit({i},'titre',this.value)"></div>
    <div><label>Tome</label>
      <input value="{'' if tome is None else html.escape(str(tome))}"
             oninput="edit({i},'tome',this.value)"></div>
    <div><label>Auteur</label>
      <input value="{html.escape(str(row.get('auteur', '')), quote=True)}"
             oninput="edit({i},'auteur',this.value)"></div>
    <div class="meta">
      {_badge(conf)}
      <span class="raw">OCR : {html.escape(str(row.get('texte_ocr', '')) or '(rien)')}</span>
      <span>{html.escape(str(row.get('source', '')))}</span>
      <span class="actions">
        <button onclick="mark({i},'ok',this)">Correct</button>
        <button onclick="mark({i},'corrige',this)">Corrige</button>
        <button onclick="mark({i},'ignore',this)">Pas un livre</button>
      </span>
    </div>
  </div>
</div>""")

    page = f"""<!doctype html>
<html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>BiblioBot - verification</title><style>{_CSS}</style></head>
<body>
<header>
  <h1>Verification du scan</h1>
  <span class="stat">{len(shown)} fiche(s) affichee(s) sur {len(candidates)} a verifier
    &middot; {len(rows)} au catalogue</span>
  <span class="stat"><b id="count">0</b> modification(s)</span>
  <button onclick="download()">Telecharger corrections.json</button>
  <span class="stat">puis : <code>python -m bibliobot apply-review corrections.json</code></span>
</header>
<main>
{''.join(cards) if cards else '<p>Rien a verifier : toutes les fiches sont validees.</p>'}
</main>
<footer>Survole une miniature pour l'agrandir &middot; Ctrl+S telecharge aussi le fichier</footer>
<script>const KEYS = {json.dumps(keys, ensure_ascii=False)};
{_JS}</script>
</body></html>"""

    REVIEW_HTML.write_text(page, encoding="utf-8")
    return REVIEW_HTML


def apply_corrections(path: Path) -> tuple[list[dict], int]:
    """Applique un corrections.json au catalogue."""
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    rows = load_catalogue()
    by_key = {r.get("cle"): r for r in rows}
    applied = 0

    for entry in payload:
        row = by_key.get(entry.get("cle"))
        if row is None:
            continue
        for field_name in ("titre", "auteur", "editeur", "isbn"):
            if field_name in entry:
                row[field_name] = str(entry[field_name]).strip()
        if "titre" in entry:
            row["serie"] = str(entry["titre"]).strip()
        if "tome" in entry:
            raw = str(entry["tome"]).strip()
            try:
                row["tome"] = int(raw) if raw else None
            except ValueError:
                row["tome"] = None
        statut = entry.get("statut")
        if statut:
            row["statut"] = statut
            row["confiance"] = 1.0 if statut in ("ok", "corrige") else 0.0
        applied += 1

    save_catalogue(rows)
    return rows, applied
