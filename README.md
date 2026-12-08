# BiblioBot

Inventaire automatique d'une bibliothèque (mangas, romans, BD) à partir de
photos des étagères. Le téléphone sert de caméra, le PC fait tout le travail :
découpe des tranches, lecture par un modèle de vision local, localisation de
chaque livre et export Excel. Les photos ne quittent jamais la machine et
aucune API payante n'est utilisée ; seuls les titres lus sont vérifiés dans des
catalogues publics, ce qui se désactive (`catalogues_en_ligne`).

![Détection des tranches sur une étagère](docs/apercu.jpg)

## Fonctionnalités

- Scanner intégré à la web app : on balaie l'étagère avec le téléphone, les
  images sont envoyées au PC.
- Détection des tranches (OpenCV) puis lecture du titre, de l'auteur et du tome
  par un modèle de vision local (`qwen2.5vl:7b` via Ollama), avec repli OCR.
- Localisation de chaque livre : meuble, étagère, position.
- Vérification dans les catalogues en ligne (BnF, Open Library).
- Recherche d'un livre depuis le téléphone, export Excel.
- Un nouveau scan ne détruit jamais les corrections déjà faites.

## Pourquoi un modèle de vision plutôt que l'OCR

L'OCR seul échouait sur des cas fréquents : numéro de tome imprimé à
l'horizontale sur une tranche verticale, auteur aussi gros que le titre,
mises en page différentes entre BD, mangas et romans.

| Étagère test (21 livres) | Avant | Après |
|---|---|---|
| Fiches produites | 33 | 21 |
| Doublons | 8 | 0 |
| Livres inventés | 4 | 0 |
| Tomes corrects | 1 / 5 | 5 / 5 |

## Stack

Python, FastAPI, OpenCV, RapidOCR (ONNX), Ollama, openpyxl, rapidfuzz.
Accès depuis le téléphone via Tailscale, en HTTPS et uniquement sur le réseau privé.

## Installation

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
ollama pull qwen2.5vl:7b
```

Options (codes-barres, photos HEIC, Tesseract) : `requirements-extra.txt`.

## Utilisation

```powershell
.\bibliobot.bat serve
```

puis ouvrir l'adresse affichée depuis le téléphone. La ligne de commande
permet aussi de traiter un dossier de photos déjà sur le PC.

## Documentation

[docs/GUIDE.md](docs/GUIDE.md) : capture, fiabilisation du scan, résultats
mesurés, réglages, mode debug.
