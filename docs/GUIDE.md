# BiblioBot

Indexe une bibliothèque (mangas, romans, BD) en filmant les étagères depuis
l'iPhone : le téléphone sert de caméra, le PC fait tout le travail. Découpe des
tranches, lecture par modèle de vision local, localisation de chaque livre, export Excel. Rien ne sort
de la machine, aucune API payante.

**Deux façons de s'en servir :**

| | Web app (`serve`) | Ligne de commande |
|---|---|---|
| Usage | Scanner depuis l'iPhone, chercher un livre, voir où il est | Traiter un dossier de photos, exporter, régler |
| Entrée | Scanner intégré, photos ou vidéo | Photos déjà sur le PC |
| Localisation | Oui : meuble / étagère / position | Non (pas de panoramique) |

---

## 0. Démarrage rapide

**BiblioBot démarre tout seul avec Windows**, sans fenêtre : il suffit que le PC
soit allumé et sorti de veille.

1. Sur l'iPhone (app Tailscale connectée) : Safari →
   `https://mon-pc.tailnet-xxxx.ts.net:8443`
2. Première fois seulement : **Partager → Sur l'écran d'accueil**.

### Démarrage automatique

- Un raccourci **BiblioBot** dans le dossier Démarrage de Windows lance
  `BiblioBot en arriere-plan.vbs` 30 s après l'ouverture de session (le temps
  que Tailscale, le réseau et Ollama démarrent).
- Le serveur tourne **sans fenêtre** et n'écoute que sur ce PC : Tailscale y
  accède, le Wi-Fi local non. Au repos : environ 65 Mo de mémoire, aucun calcul ;
  le modèle de vision n'occupe le GPU que pendant un scan (libéré 10 min après).
- Journal du serveur : `logs\serveur.log` (réécrit à chaque démarrage).

| Pour… | Fais… |
|---|---|
| Arrêter le serveur | double-clic sur **`Arreter BiblioBot.bat`** |
| Le relancer sans fenêtre | double-clic sur **`BiblioBot en arriere-plan.vbs`** |
| Le lancer avec fenêtre, comme avant | **`Lancer BiblioBot.bat`** (refuse si le serveur tourne déjà) |
| Couper le démarrage automatique | Gestionnaire des tâches → **Applications de démarrage** → BiblioBot → Désactiver ; ou supprimer le raccourci : Win+R → `shell:startup` |

N'arrête pas le serveur pendant qu'un scan tourne : ce scan serait perdu, il
faudrait rescanner l'étagère. Les scans précédents, eux, restent au catalogue.

Ensuite : nomme le meuble et l'étagère, appuie sur **Scanner l'étagère**,
balaie lentement de gauche à droite, appuie sur **Terminer**. Le PC répond avec
la liste des livres trouvés, que tu peux corriger sur place.

---

## 1. Capture : le scanner intégré, pas la vidéo

### Ce qui n'allait pas

Le premier essai réel a montré que **iOS réduit les vidéos envoyées depuis une
page web** : les tiennes sont arrivées en **480×360 à 0,7 Mbps**, là où un
iPhone 13 filme en 3840×2160. Sur une tranche, un titre faisait alors quelques
pixels : aucune lecture fiable n'était possible, quel que soit le logiciel.

### Ce qui le remplace

Le bouton **Scanner l'étagère** lit la caméra directement dans la page. Pendant
que tu balaies, l'app mesure la netteté en continu et garde, toutes les 0,65 s,
l'image la plus nette de l'instant — **en pleine résolution de la caméra,
sans aucune compression vidéo**. La résolution réelle s'affiche en haut de
l'écran, et la jauge verte/orange/rouge indique si tu vas trop vite.

Il faut une adresse **https** pour que Safari autorise la caméra : c'est ce que
fournit l'adresse Tailscale.

**Comment scanner :**

- téléphone **vertical**, à 25-35 cm des livres, une seule rangée dans le cadre ;
- balayage **lent** et régulier de gauche à droite ;
- lumière rasante sur le côté si les couvertures brillent ;
- si la jauge passe au rouge ou que l'app affiche « Trop flou », ralentis.

**Importer une vidéo déjà filmée** reste possible (petit lien sous les
boutons), mais choisis-la via **Fichiers** et non via Photos : c'est la
photothèque qui déclenche la réduction.

### Garde-fous

Le serveur **refuse** désormais, avec un message explicite affiché dans l'app :

- tout envoi dont le petit côté fait moins de 700 px (vidéo réduite par iOS,
  photo trop lointaine) — plutôt que de remplir le catalogue de titres faux ;
- tout envoi d'une **ancienne version de l'app** restée en cache sur le
  téléphone.

Chaque envoi est tracé dans `logs/envois.log` (version de l'app, mode,
résolution reçue) : c'est là qu'on vérifie ce que le téléphone a vraiment
transmis.

### Si l'app ne montre pas « Scanner l'étagère »

C'est l'ancienne interface, gardée en cache :

1. supprime BiblioBot de l'écran d'accueil ;
2. dans Safari, ouvre l'adresse et recharge la page une ou deux fois, jusqu'à
   voir le bouton **Scanner l'étagère** ;
3. Partager → **Sur l'écran d'accueil**.

En dernier recours : Réglages → Safari → Avancé → Données de sites web →
supprime `ts.net`.

---

## 1 bis. Lecture des tranches : un modèle de vision local

### Pourquoi l'OCR ne suffisait pas

Sur tes vraies étagères, trois choses échappaient à l'OCR et à ses règles :

- **le tome est imprimé à l'horizontale en haut de la tranche** (Magasin
  Général, Chinaman, Murena…), alors que le titre est vertical. L'OCR tourne la
  tranche pour lire le titre et rend le numéro illisible ;
- **titre et auteur se ressemblent** : sur les Pocket, « H.P. Lovecraft » est
  aussi gros que le titre → trois fiches « LOVECRAFT » ;
- BD, mangas et romans n'ont pas la même mise en page.

### Ce qui le remplace

`qwen2.5vl:7b`, un modèle de vision **déjà installé sur ton PC** via Ollama,
lit chaque portion d'étagère et rend série, titre, auteur et tome en
comprenant la mise en page. Rien ne sort du PC.

Mesuré sur **tes images réelles**, même dégradées en 360×480 :

| | OCR | Modèle de vision |
|---|---|---|
| Étagère Pocket, 10 livres | « LOVECRAFT » ×3, « Lemonde des chimdres » | 10 titres sur 10 |
| Série Chinaman | aucun tome | tomes 5, 6, 7, 8, 9 |

`Lancer BiblioBot.bat` démarre Ollama s'il ne tourne pas. Sinon la lecture
bascule sur l'OCR et l'app affiche un avertissement.

> **Partage du GPU avec ton bot** : Ollama ne garde pas deux gros modèles en
> même temps sur 12 Go. Pendant un scan, `qwen2.5vl` prend la place du modèle
> de ton bot ; la réponse suivante du bot sera plus lente, le temps de le
> recharger.

Le modèle a ses limites, visibles à la vérification : il invente parfois un
co-auteur trop petit pour être lu, et saute un livre de temps en temps (les
images voisines rattrapent la plupart des oublis).

---

## 1 ter. Comment la localisation fonctionne

C'est la pièce qui permet de répondre à « où est ce livre ? ».

Entre deux images de la vidéo, la **corrélation de phase** mesure de combien la
caméra s'est déplacée. En cumulant ces décalages, chaque image connaît sa
position le long de l'étagère — et donc chaque tranche détectée reçoit une
coordonnée absolue, indépendante de l'image où elle a été vue.

Deux conséquences directes :

1. les tranches proches en coordonnée absolue sont **le même livre vu plusieurs
   fois** : on les regroupe et on fait voter les lectures ;
2. en triant ces groupes de gauche à droite, chaque livre reçoit son **rang sur
   l'étagère**.

Mesuré sur le panoramique de test : déplacement estimé à **3 % près**, et
**54 transitions d'ordre sur 54** correctes.

---

## 2. Installation

Python 3.11 recommandé (toutes les roues sont disponibles).

```bash
cd bibliobot
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Ça installe OpenCV, RapidOCR (moteur PaddleOCR en ONNX, ~40 Mo, aucun
exécutable système à installer), openpyxl, rapidfuzz et Pillow.

Options, à installer seulement si besoin :

```bash
.\.venv\Scripts\python.exe -m pip install -r requirements-extra.txt
```

- `pyzbar` : lecture des codes-barres EAN/ISBN ;
- `pillow-heif` : photos `.HEIC` d'iPhone ;
- `pytesseract` : moteur OCR de repli. Nécessite aussi
  [Tesseract-OCR pour Windows](https://github.com/UB-Mannheim/tesseract/wiki)
  installé séparément, avec le pack de langue française. Si `tesseract.exe`
  n'est pas dans le `PATH`, renseigne `tesseract_cmd` dans `config.json`.

**Pourquoi RapidOCR par défaut ?** Tesseract est plus léger mais il décroche sur
la typographie stylisée des couvertures de mangas. EasyOCR fait mieux mais
traîne PyTorch (~2,5 Go). RapidOCR offre la qualité de PaddleOCR pour 40 Mo et
un simple `pip install`.

---

## 3. Prise en main

`bibliobot.bat` lance le module dans le bon environnement — inutile de retaper
le chemin du venv. Depuis le dossier du projet :

```bash
bibliobot import C:\photos\etageres --debug
```

Puis :

```bash
bibliobot review
```

1. `import --debug` indexe les photos et écrit des images annotées dans
   `data/debug/` — regarde-les pour juger la découpe.
2. `review` ouvre une page locale listant les fiches douteuses, corrige-les et
   clique sur **Télécharger corrections.json**.
3. `bibliobot apply-review corrections.json` réinjecte tes corrections
   (le fichier est dans ton dossier Téléchargements).

Le résultat est dans `bibliotheque.xlsx`, à la racine du projet.

> **Essayer sans photos.** `data/test_photos/` contient deux images d'étagère
> synthétiques (45 volumes, 6 séries, deux rangées) avec leur vérité terrain.
> `bibliobot import data\test_photos --debug` fait tourner toute la chaîne et
> permet de voir à quoi ressemblent les images de debug et l'Excel produit.

Pour scanner à la webcam plutôt qu'importer des photos :

```bash
bibliobot scan --debug
```

**ESPACE** capture · **A** auto-capture · **R** annule la dernière · **Q** termine.

---

## 4. Commandes

| Commande | Rôle |
|---|---|
| `serve` | **Web app** : scan depuis l'iPhone, recherche, localisation |
| `scan` | Capture assistée à la webcam du PC, puis indexation |
| `import <dossiers/fichiers>` | Indexe des photos déjà prises |
| `barcode [images]` | Lecture de codes-barres EAN/ISBN (voir §7) |
| `review` | Page HTML de vérification des fiches douteuses |
| `apply-review <fichier.json>` | Applique les corrections de la page |
| `sync-excel` | Reprend les corrections faites directement dans l'Excel |
| `export` | Régénère l'Excel depuis le catalogue |
| `stats` | Résumé par série + tomes manquants |
| `verifier [--simulation]` | Vérifie titres et auteurs du catalogue à la BnF / Open Library (voir §5 bis) |
| `config` | Écrit un `config.json` éditable |

Options communes (acceptées avant **ou** après la sous-commande) :
`--debug`, `--no-cache`, `--no-thumbs`, `--fast`, `--camera N`,
`--backend rapidocr|tesseract`.

---

## 4 bis. La web app en détail

### Accès depuis l'iPhone : Tailscale sur le port 8443

```
https://mon-pc.tailnet-xxxx.ts.net:8443
```

`Lancer BiblioBot.bat` crée cette publication au premier lancement si elle
n'existe pas, puis n'y touche plus. Elle survit au redémarrage du PC ; serveur
éteint, l'adresse répond simplement « 502 ».

**Pourquoi le port 8443 et pas `/` :** la racine
`https://mon-pc.tailnet-xxxx.ts.net` sert déjà un autre bot (port local 8393).
Ne lance **jamais** `tailscale serve --bg 8000` sans `--https=8443` : ça
remplacerait ce bot. Et un sous-chemin (`/biblio`) casserait les adresses
absolues de la PWA. Ports HTTPS autorisés par Tailscale : 443, 8443, 10000.

```bash
tailscale serve status
```

**Pourquoi pas le Wi-Fi local (`http://192.168.1.x:8000`) :** en HTTP simple,
iOS refuse le service worker — pas de notifications de fin de scan. Il faut en
plus ouvrir le port 8000 dans le pare-feu Windows (droits admin). Tailscale
évite les deux problèmes.

### Utiliser l'app depuis un autre téléphone

Le téléphone doit être dans ton réseau Tailscale. Deux cas :

- **C'est un de tes appareils** — installe Tailscale dessus et connecte-toi
  avec **ton** compte. Il voit alors tout ton réseau (ton bot compris).
- **C'est le téléphone de quelqu'un d'autre** — ne lui donne pas ton compte.
  Partage **seulement ce PC** : console Tailscale → Machines → `mon-pc` →
  *Share*. La personne installe Tailscale avec son propre compte (gratuit),
  accepte l'invitation, et ne voit que ce PC, rien d'autre. Elle utilise la
  même adresse complète en `.ts.net:8443` (les noms courts ne marchent pas
  pour un appareil partagé).

  Avec la politique d'accès par défaut, le partage ouvre **tous** les ports du
  PC, ton bot compris. Pour limiter à BiblioBot, dans *Access controls*,
  remplace la règle par défaut `"src": ["*"]` par ces deux règles :

  ```json
  "acls": [
    {"action": "accept", "src": ["autogroup:member"], "dst": ["*:*"]},
    {"action": "accept", "src": ["autogroup:shared"], "dst": ["100.x.y.z:8443"]}
  ]
  ```

  Tes propres appareils gardent tout leur accès ; les invités ne voient que
  le port 8443 du PC.

**À éviter : Tailscale Funnel** (publication sur Internet, sans rien installer
sur le téléphone). L'app n'a **aucun mot de passe** : n'importe qui ayant
l'adresse verrait ton catalogue, pourrait envoyer des vidéos et occuper ton PC
à faire de l'OCR.

### Installation sur l'écran d'accueil

Dans Safari : **Partager → Sur l'écran d'accueil**. L'app s'ouvre alors en
plein écran avec son icône, sans barre d'adresse. Le service worker garde
l'interface en cache — elle s'ouvre même PC éteint (elle affiche alors
« PC injoignable »).

Une notification est envoyée quand un scan se termine, si tu as quitté l'app
entre-temps. Accepte la demande d'autorisation au premier envoi.

> Sur iOS, les notifications ne fonctionnent **que** depuis l'app installée sur
> l'écran d'accueil, pas depuis un onglet Safari.

### Ce que fait chaque onglet

- **Scanner** — nomme le meuble et l'étagère, filme, suis l'avancement, corrige
  les titres douteux directement dans la liste (la miniature de la tranche est
  affichée en pleine largeur pour comparer d'un coup d'œil).
- **Chercher** — tape un titre, vois l'emplacement, touche une fiche pour
  afficher **la photo de l'étagère avec la tranche entourée en vert**, le reste
  assombri. C'est la réponse la plus directe à « où est-il ? ».
- **Catalogue** — compteurs, étagères scannées, séries les plus fournies,
  téléchargement de l'Excel.

### Un scan ne détruit jamais rien

Le catalogue est commun à la web app et à la ligne de commande. Rescanner une
étagère met à jour les fiches existantes au lieu d'en créer de nouvelles, et une
fiche que tu as corrigée est verrouillée : son titre ne sera plus réécrit. Seule
sa **localisation** continue d'être rafraîchie — si tu déplaces un livre, sa
place suit.

---

## 5. Comment le scan est fiabilisé

Chaîne avec le modèle de vision (lecture par défaut) :

1. **Redressement** : l'image est pivotée pour rendre les tranches verticales.
2. **Rangée de livres repérée par le modèle** : une image tenue en portrait
   montre aussi le fond du meuble, la planche et ce qui est posé dessous. La
   recherche des planches par lignes horizontales y trouvait 80 à 140 fausses
   « tranches », et le modèle inventait des livres dans ces zones vides
   (« Harry Potter » sous la planche). On ne lit plus que la bande des livres.
3. **Lecture** par portions de quelques tranches (au-delà, le modèle saute des
   livres ou boucle), envoyées **à une taille multiple de 28 et d'au moins
   802 816 pixels**. En dessous, Ollama agrandit l'image et le modèle donne ses
   coordonnées dans l'image agrandie : les cadres revenaient 1,2 à 1,4 fois trop
   loin et tombaient sur le livre voisin. C'était la vraie cause des « cadres
   qui dérivent ».
4. **Filtre des éditeurs et collections** : « J'AI LU », « SF », « BOUQUINS »
   ne sont ni un titre ni une série.
5. **Raccord des portions d'une même image** par alignement de séquences : un
   livre lu par deux portions voisines ne compte qu'une fois, en gardant la
   lecture où il est le plus loin d'une coupe.
6. **Suivi d'une image à l'autre** par alignement de séquences : les livres
   d'une image, de gauche à droite, sont appariés aux livres déjà suivis en
   combinant position et ressemblance du titre, sans jamais inverser l'ordre.
   Un décalage des cadres d'une demi-tranche ne crée plus de doublon, et un
   livre apparaît au plus une fois par image.
7. **Vote** entre les images : les variantes proches votent ensemble
   (« Kadath l'inconnu/l'inconnue »), une tranche à moitié hors champ pèse moins.
8. **Retrait des fantômes** : une fiche vue sur une seule image alors que
   d'autres couvraient cet endroit, et qui recopie le titre de sa voisine ou
   n'a pas la place physique d'exister entre deux tranches.
9. **Trous relus** : un espace de la largeur d'un livre entre deux tranches
   lues est relu seul (le modèle a sauté sur toutes les images le 3e Bouquins,
   pourtant bien visible). Un titre identique à un voisin n'y est accepté
   qu'avec une marque de volume.
10. **Relecture ciblée des tomes**, tranche seule en pleine résolution : volumes
   identiques côte à côte (« LOVECRAFT » * / ** / ***) et séries numérotées
   (« Heroic Fantasy 2 »). Acceptée seulement si le texte relu contient le
   titre attendu ; un chiffre isolé n'est jamais pris pour le tome d'un roman
   (le logo Presses Pocket en porte un).
11. **Tome déduit** quand ses deux voisins l'encadrent exactement
    (Monster 6 · ? · Monster 8 → 7 ; LOVECRAFT 1 · 3 · 3 → 1 · 2 · 3) —
    marqué comme déduit, confiance basse.
12. **Confiance** : chaque fiche reçoit un score qui pilote la vérification.

La lecture OCR de secours garde l'ancienne chaîne : rangées par lignes de
planches, puis découpe des tranches par colonnes (lignes verticales, gouttières
sombres, ruptures de couleur).

### Résultats mesurés

**Ton scan du 14/09 au scanner intégré** (14 images 1440×2560, 21 livres :
Denoël, Presses Pocket, J'ai Lu, 3 Bouquins Lovecraft, Maurice Lévy) :

| | Avant | Après |
|---|---|---|
| Fiches | 33 | 21 |
| Livres trouvés, titre juste | 21 / 21 | 21 / 21 |
| Doublons | 8 | 0 |
| Livres inventés | 4 (Harry Potter, « La Chasse aux Ombres », « LOVE AND ART », « SF ») | 0 |
| Tomes justes (Lovecraft 1-2-3, Heroic Fantasy 2, New Fantasy 3) | 1 / 5 | 5 / 5 |

Même résultat en retenant 6, 7 ou 8 des 14 images, sur deux jeux de réponses
du modèle (elles varient légèrement d'une exécution à l'autre), et sur un
retraitement complet à froid. Limites restantes : l'auteur d'un voisin est
parfois recopié (« Le monde des chimères », anthologie sans auteur, reçoit
« H. P. Lovecraft et A. Derleth »). « MAURICE LEVY LOVECRAFT », lu avec auteur
et titre mêlés, est remis en ordre par la BnF (§5 bis). Temps : 4 à 5 minutes
pour cette étagère de 21 livres.

Mesures plus anciennes, faites **avant** la correction des coordonnées du
modèle (étape 3) : à refaire, les chiffres IA ci-dessous sont pessimistes.

**Ta vraie vidéo « Livre colonne droite 1 bas »**, relue avec le modèle de
vision (vidéo toujours en 480×360) : ~21 livres réels. Avant : 18 fiches presque
toutes illisibles (« i.p.lovetro », « L.B.Lovecrah »). Après : 23 fiches, dont
tous les titres attendus correctement lus, et 3 doublons restants. Ces doublons
viennent de la basse résolution — l'estimation du mouvement de la caméra y
dérive de deux livres — et ne sont pas attendus avec le scanner intégré.

**Panoramique synthétique** `data/test_photos/etagere_pano.mp4`, envoyé comme
une séquence 1080p (58 volumes, 4 séries) :

| Mesure | Lecture OCR | Lecture IA |
|---|---|---|
| Livres comptés | 57 | 60 |
| Paires (série, tome) exactes | 55 | 35 |
| Ordre des positions | 54 / 54 | 34 / 37 |

Lecture honnête de ce tableau : sur un texte **synthétique, net et imprimé
en gros**, l'OCR lit mieux les chiffres. Sur de **vraies** tranches (polices
stylisées, tome horizontal, auteur et titre mêlés), c'est l'inverse, et de
loin. Le réglage `"lecteur": "ocr"` reste disponible dans `config.json`.

**Scan de photos** — les deux étagères de `data/test_photos/*.jpg`
(45 volumes, 6 séries, deux rangées par photo) :

| Mesure | Résultat |
|---|---|
| Tranches détectées | 40 et 43 pour 39 réelles |
| Séries retrouvées | 6 / 6 |
| Numéros de tome corrects | 43 / 45 |

Ce sont des images de synthèse, donc **nettes, bien éclairées et sans reflets** :
à considérer comme une borne haute, pas comme une prévision sur tes étagères.
La qualité réelle dépend d'abord de tes prises de vue — d'où le mode `--debug`.

### Comptage des exemplaires sans numéro de tome

Quand le tome n'est pas lisible, deux exemplaires sont indiscernables. BiblioBot
retient alors le **nombre maximum vu sur une seule photo** — une photo montre
chaque livre une fois, donc le compte n'est jamais gonflé par le recouvrement
entre deux prises de vue, ni par un nouveau scan de la même étagère.

---

## 5 bis. Vérification dans les catalogues en ligne (BnF, Open Library)

À l'enregistrement de chaque scan, chaque livre est cherché **à la BnF**, puis
**sur Open Library** s'il n'y est pas. Un livre reconnu reçoit :

- son **auteur complet** (« Howard Phillips Lovecraft, August Derleth ») — la
  recherche par auteur marche donc même si la tranche ne portait que « H.P. » ;
- son **titre corrigé** quand la lecture était fausse ou en capitales
  (« LA QUÊTE … L'INCONNU » → « La quête onirique de Kadath l'inconnue »,
  « MAURICE LEVY LOVECRAFT » → « Lovecraft ou du Fantastique », Maurice Lévy) ;
  un titre juste garde sa forme, sans sous-titre ni mention d'édition ;
- un lien vers la notice (colonne « Reference catalogue » de l'Excel, badge
  «  BnF » dans l'app).

**Règles contre les homonymes** (« La citadelle écarlate » est aussi une BD) :

| Cas | Décision |
|---|---|
| Titre et auteur lus concordent avec la notice | retenue, confiance 0,9 |
| Aucun auteur lu, titre d'au moins deux mots, toutes les notices du même auteur | auteur complété, marqué « à vérifier » |
| Titre et auteur mêlés, chaque mot lu présent dans la notice | retenue |
| Auteur lu différent de la notice | **rien ne change** |
| Titre d'un seul mot sans auteur (« LOVECRAFT ») | **rien ne change** (sinon : une biographie de Lin Carter) |
| Notice qui ne cite qu'une partie des auteurs lus | titre vérifié, auteur lu gardé |
| Fiche validée ou corrigée à la main | jamais touchée |

Sur ta première étagère : **17 livres reconnus sur 21** (15 BnF, 2 Open
Library), 21 s. Non trouvés : les 3 Bouquins « LOVECRAFT » et l'anthologie
« Le monde des chimères », dont l'auteur recopié du voisin reste donc à corriger
à la main. Les réponses sont gardées dans `data/cache/catalogues.json` : un
nouveau scan de la même étagère ne réinterroge rien, et une absence est
revérifiée après 14 jours.

Vérifier le catalogue déjà existant (fiches non validées) :

```
python -m bibliobot verifier --simulation
python -m bibliobot verifier
```

Ce qui part sur Internet : les mots du titre et le nom de l'auteur lus, rien
d'autre. Hors connexion, le scan s'enregistre normalement, sans vérification.
Pour couper la fonction : `"catalogues_en_ligne": false` dans `config.json`.

Les services testés le 14/09/2026 :

| Service | Clé | Vitesse | Ce qu'il apporte |
|---|---|---|---|
| **BnF** (API SRU, `catalogue.bnf.fr/api/SRU`) | aucune | ≈ 1 s | Le plus complet sur les éditions françaises (Presses Pocket, J'ai Lu, mangas : « Monster. Vol. 7 / Naoki Urasawa »). Recherche exacte : il faut un titre presque juste. |
| **Open Library** (`openlibrary.org/search.json`) | aucune | 2 à 17 s | Recherche tolérante : « MAURICE LEVY LOVECRAFT » → « Lovecraft ou du fantastique », Maurice Lévy. |
| Google Books | clé Google Cloud gratuite | ≈ 1 s | Refusé sans clé (HTTP 429) : non utilisé. |

Aucun ne rattrape une lecture trop fausse (« L'embargo pour Arkham »). Pour les
BD, Bédéthèque n'a pas d'API publique.

---

## 5 ter. Modèle 3D : pas encore construit

Il n'existe **pas encore** dans l'app. Au moment de choisir, on avait décidé
« web app + localisation d'abord, 3D ensuite », et la base n'était pas fiable :
le premier essai réel l'a confirmé.

La 3D dépend directement de la capture. Une reconstruction (COLMAP puis
Gaussian Splatting sur ton RTX 4080) a besoin de nombreuses images nettes, en
pleine résolution, qui se recouvrent. Les vidéos reçues en 480×360 étaient
inutilisables pour cela aussi. Le scanner intégré produit maintenant ce type
d'images.

Ordre prévu, une fois la lecture validée sur une vraie étagère :

1. une option « capture 3D » dans le scanner : plus d'images gardées, balayage
   en arc devant le meuble, idéalement au **15 Pro** (LiDAR, échelle réelle) ;
2. reconstruction sur le PC et calcul de la position de chaque image ;
3. placement de chaque livre déjà reconnu dans la scène 3D ;
4. un onglet 3D dans l'app, où la recherche fait clignoter le livre.

---

## 6. Scans successifs et corrections

La référence est `data/catalogue.json` ; l'Excel en est une projection
régénérée à chaque scan. Rien n'est écrasé :

- un livre déjà connu (même série, même tome) voit sa fiche **mise à jour** ;
- une fiche dont le `Statut` vaut `ok`, `corrige` ou `ignore` est **verrouillée** :
  un nouveau scan ne réécrit plus son titre ;
- l'Excel précédent est sauvegardé en `bibliotheque.bak.xlsx` avant chaque export.

Deux façons de corriger :

- **Page de vérification** (`review`) : miniature de la tranche, texte OCR brut,
  champs éditables, triée par confiance croissante. Le bouton télécharge un
  `corrections.json` que `apply-review` réinjecte.
- **Directement dans l'Excel** : modifie les colonnes Titre / Série / Tome /
  Auteur / Éditeur / Statut, puis `sync-excel`. Ne supprime pas la colonne
  `Cle`, elle sert à faire correspondre les lignes.

---

## 7. Mode code-barres (complémentaire)

Le code-barres EAN-13 au dos d'un livre donne une identification **exacte**, là
où l'OCR de tranche reste une approximation. Il faut sortir le livre de
l'étagère : à réserver aux cas que l'OCR n'a pas su lire.

```bash
bibliobot barcode              # à la caméra
bibliobot barcode photos_dos\  # depuis des photos
```

L'ISBN est résolu via OpenLibrary puis Google Books — deux API publiques
gratuites, sans clé. Les réponses sont mises en cache dans `data/isbn_cache.json`,
donc les scans suivants fonctionnent hors ligne. `--offline` désactive tout
appel réseau (le livre est alors enregistré sous son seul ISBN).

---

## 8. Réglages

`python -m bibliobot config` écrit un `config.json` avec les valeurs courantes.

| Symptôme | Réglage |
|---|---|
| Trop peu d'images retenues dans une vidéo | baisser `frame_min_shift_ratio` (0.35 → 0.25) : plus de vues par livre, scan plus long |
| Vidéo entièrement jugée floue | baisser `frame_blur_threshold` (45 → 25) |
| Vidéo longue, traitement interminable | baisser `video_fps` (3.0 → 2.0) |
| Deux livres fusionnés en une seule tranche | baisser `min_spine_ratio` (0.04 → 0.03) |
| Une tranche découpée en plusieurs morceaux | monter `min_spine_ratio`, ou passer `split_wide_segments` à `false` |
| Les rangées d'étagère ne sont pas séparées | baisser `shelf_row_min_height` |
| Une seule étagère par photo | `detect_shelf_rows: false` |
| Titres illisibles alors que la découpe est bonne | monter `ocr_target_height` (96 → 140) |
| Titres très petits ou tranches fines | monter `det_limit_side_len` (192 → 320) — plus lent |
| Trop de fiches vides retenues | monter `min_confidence_keep` |
| Photos prises bien droites | `deskew: false` (un peu plus rapide) |

### Vitesse

Compter environ 2 s par tranche. Pour 1000 volumes, prévoir 30 à 45 min au
premier passage. Ensuite :

- le **cache** (`data/cache/`) rend instantané tout retraitement d'une photo
  déjà vue — `export`, `review` et les scans partiels n'ont rien à recalculer ;
  il s'invalide tout seul si un paramètre de détection change ;
- `--fast` ne teste qu'un seul sens de rotation et laisse le classifieur
  d'orientation du moteur corriger les textes retournés. Le texte reste bon,
  mais les miniatures sortent parfois à l'envers : pratique pour un premier
  balayage, moins pour l'étape de vérification visuelle.

---

## 9. Mode debug

`--debug` écrit dans `data/debug/` une copie annotée de chaque photo : rangées
détectées en bleu, cadre par tranche coloré selon la confiance
(vert ≥ 0.70, orange ≥ 0.45, rouge en dessous), numéro de tranche et texte lu.
C'est le moyen le plus rapide de voir si le problème vient de la **découpe** ou
de l'**OCR** avant de toucher aux réglages.

Le mode debug désactive le cache pour cette exécution.

---

## 10. Arborescence

```
BiblioBot/
├── bibliobot/
│   ├── video.py      extraction, sélection par netteté, recalage caméra
│   ├── assemble.py   regroupement multi-images, vote, numérotation
│   ├── scan.py       chaîne vidéo/photos → livres localisés
│   ├── capture.py    capture webcam, import, EXIF/HEIC, netteté
│   ├── detect.py     redressement, rangées, découpe des tranches
│   ├── ocr.py        moteurs RapidOCR / Tesseract, rotations
│   ├── parse.py      nettoyage, tome/auteur/éditeur, regroupement de séries
│   ├── barcode.py    EAN-13, résolution ISBN
│   ├── store.py      catalogue JSON, fusion, export Excel
│   ├── review.py     page HTML de vérification (mode ligne de commande)
│   ├── pipeline.py   traitement de photos isolées + cache
│   ├── viz.py        images de debug, miniatures
│   ├── cli.py        ligne de commande
│   └── web/
│       ├── app.py    serveur FastAPI et API
│       ├── jobs.py   file de traitement des scans
│       └── static/   interface PWA (HTML, CSS, JS, icônes)
├── data/
│   ├── catalogue.json   référence
│   ├── cache/           résultats OCR par image
│   ├── thumbs/          miniatures des tranches
│   ├── vues/            photos d'étagère (pour entourer un livre)
│   ├── uploads/         vidéos reçues du téléphone
│   ├── debug/           images annotées
│   └── test_photos/     étagères synthétiques + vérité terrain
├── tests_parse.py       tests du nettoyage de texte
└── bibliotheque.xlsx    export
```

`data/uploads/` grossit vite (une vidéo 4K de 20 s pèse ~100 Mo). Le scan
terminé, ces vidéos ne servent plus à l'inventaire — mais **garde-les si une
reconstruction 3D t'intéresse un jour** : une reconstruction doit repartir des
images d'origine, non redressées, et à une cadence bien plus élevée que celle
retenue ici. Les images conservées dans `data/vues/` ne conviendraient pas,
elles ont été redressées pour la détection.

`python tests_parse.py` vérifie la couche d'interprétation du texte (extraction
du tome, détachement de l'éditeur, regroupement des séries, déduplication) sans
avoir besoin de lancer l'OCR. À relancer après toute modification de
`parse.py`.
