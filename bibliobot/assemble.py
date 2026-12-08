"""Assemblage d'un scan video en une liste de livres localises.

Chaque image de la video a une position connue le long de l'etagere (voir
`video.measure_motion`). On peut donc donner a chaque tranche detectee une
coordonnee absolue dans la scene, et non plus seulement dans son image.

Deux benefices, qui sont la raison d'etre du mode video :

- **le vote** : un meme livre est vu sur 3 a 6 images. Trois lectures
  "BERSERK", une "BFRSERK" et une "BERSEKK" donnent un resultat bien plus sur
  qu'une lecture unique ;
- **la position** : en triant les groupes de gauche a droite, chaque livre
  recoit son rang sur l'etagere. C'est ce qui permet de repondre "3e etagere,
  14e livre en partant de la gauche".
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field

from rapidfuzz import fuzz

from bibliobot.parse import Book, key_form


@dataclass
class Sighting:
    """Une tranche vue sur une image donnee."""
    book: Book
    scene_x: float                  # centre de la tranche, en coordonnees scene
    width: float
    frame: str                      # nom du fichier image
    bbox: tuple[int, int, int, int]
    thumb: str = ""
    area: float = 0.0
    scene_y: float = 0.0            # centre vertical, derive de camera corrigee
    height: float = 0.0
    portion: tuple[int, int] = (0, 0)   # portion d'image lue par le modele (0,0 = OCR)


def split_rows(sightings: list[Sighting]) -> list[list[Sighting]]:
    """Separe les rangees empilees avant tout regroupement horizontal.

    Si une image capte deux rangees d'etagere, deux livres l'un au-dessus de
    l'autre ont presque la meme position horizontale : sans cette separation ils
    seraient fusionnes en un seul.
    """
    if len(sightings) < 2:
        return [sightings] if sightings else []

    # Deux vraies rangees sont separees d'une hauteur de livre entiere. Un seuil
    # plus bas coupe une seule rangee en deux des que les cadres varient en
    # hauteur (boites du modele de vision, derive verticale de la camera) : un
    # meme livre se retrouve alors dans deux rangees et n'est jamais fusionne.
    heights = sorted(s.height for s in sightings)
    tolerance = max(40.0, 0.75 * heights[len(heights) // 2])

    ordered = sorted(sightings, key=lambda s: s.scene_y)
    bands: list[list[Sighting]] = [[ordered[0]]]
    for sighting in ordered[1:]:
        if sighting.scene_y - bands[-1][-1].scene_y <= tolerance:
            bands[-1].append(sighting)
        else:
            bands.append([sighting])
    return bands


@dataclass
class Cluster:
    sightings: list[Sighting] = field(default_factory=list)

    @property
    def center(self) -> float:
        return sum(s.scene_x for s in self.sightings) / max(1, len(self.sightings))

    @property
    def width(self) -> float:
        return sum(s.width for s in self.sightings) / max(1, len(self.sightings))


def fusion_intra_image(lectures: list[Sighting]) -> list[Sighting]:
    """Fusionne les doubles lectures d'un meme livre sur une meme image.

    L'image est lue par portions qui se recouvrent : une tranche situee dans le
    recouvrement est lue deux fois.

    1. Dans une meme portion, deux cadres qui se chevauchent a plus de moitie
       designent le meme livre : on garde la lecture la plus complete.
    2. Entre deux portions voisines, les cadres du modele derivent (mesure :
       jusqu'a 90 px pour des tranches de 130) et ne se chevauchent plus
       toujours. Comparer les lectures deux a deux ne suffit pas : deux
       « LOVECRAFT » voisins (trois volumes Bouquins identiques) seraient
       fusionnes a tort. On aligne donc les deux sequences dans la zone de
       recouvrement, dans l'ordre, comme pour le suivi entre images. Pour chaque
       paire, on garde la lecture ou le livre est le plus loin d'une coupe : un
       livre coupe au bord d'une portion recoit souvent le titre du voisin.
    """
    if len(lectures) < 2:
        return list(lectures)
    bandes = split_rows(lectures)
    if len(bandes) > 1:           # deux rangees sur l'image : chacune a part
        return sorted((s for b in bandes for s in fusion_intra_image(b)), key=lambda s: s.scene_x)

    # Tranches relues dans un trou entre deux cadres (vlm.combler_trous, portion
    # (-1, -1)) : elles n'appartiennent a aucune portion, on les ajoute a la fin
    # si elles ne recouvrent pas une lecture gardee.
    trous = [s for s in lectures if s.portion == (-1, -1)]
    if trous:
        gardees = fusion_intra_image([s for s in lectures if s.portion != (-1, -1)])
        gardees += [s for s in trous if not any(_chevauchement(s, g) > 0.5 for g in gardees)]
        return sorted(gardees, key=lambda s: s.scene_x)

    def richesse(s: Sighting) -> tuple:
        b = s.book
        return (b.tome is not None, bool(b.auteur), len(b.titre), b.confiance)

    def centre(s: Sighting) -> float:
        return (s.bbox[0] + s.bbox[2]) / 2

    # les bords exterieurs de la zone lue ne sont pas des coupes
    avec_portion = [s.portion for s in lectures if s.portion != (0, 0)]
    gauche = min((p[0] for p in avec_portion), default=0)
    droite = max((p[1] for p in avec_portion), default=0)

    def centralite(s: Sighting) -> float:
        a, b = s.portion
        if b <= a:
            return 0.0
        cotes = [centre(s) - a if a > gauche else float("inf"),
                 b - centre(s) if b < droite else float("inf")]
        return min(cotes) / (b - a)

    # 1. doublons dans une meme portion
    groupes: dict[tuple[int, int], list[Sighting]] = {}
    for s in lectures:
        groupes.setdefault(s.portion, []).append(s)

    portions: list[tuple[tuple[int, int], list[Sighting]]] = []
    for portion, ls in groupes.items():
        gardees: list[Sighting] = []
        for s in sorted(ls, key=richesse, reverse=True):
            if not any(_chevauchement(s, g) > 0.5 for g in gardees):
                gardees.append(s)
        portions.append((portion, sorted(gardees, key=centre)))
    if len(portions) == 1 or not avec_portion:
        return sorted((s for _, ls in portions for s in ls), key=lambda s: s.scene_x)

    # 2. raccord des portions de gauche a droite
    typique = sorted(s.width for s in lectures)[len(lectures) // 2]
    vers_scene = lectures[0].scene_x - centre(lectures[0])
    portions.sort(key=lambda p: p[0])
    fusion = list(portions[0][1])
    fin_precedente = portions[0][0][1]
    for portion, ls in portions[1:]:
        zone_g = sorted((s for s in fusion if centre(s) >= portion[0] - typique), key=centre)
        zone_d = [s for s in ls if centre(s) <= fin_precedente + typique]
        fusion.extend(s for s in ls if centre(s) > fin_precedente + typique)
        champ = (portion[0] + vers_scene, portion[1] + vers_scene)
        for i, j in _aligner_pistes(zone_d, [Cluster([s]) for s in zone_g], typique, champ):
            s = zone_d[i]
            if j is None:
                fusion.append(s)
            elif centralite(s) > centralite(zone_g[j]) + 0.05:
                fusion[fusion.index(zone_g[j])] = s
        fin_precedente = max(fin_precedente, portion[1])
    return sorted(fusion, key=lambda s: s.scene_x)


def _chevauchement(a: Sighting, b: Sighting) -> float:
    """Part de la plus etroite des deux tranches couverte par l'autre."""
    inter = min(a.bbox[2], b.bbox[2]) - max(a.bbox[0], b.bbox[0])
    plus_petit = min(a.bbox[2] - a.bbox[0], b.bbox[2] - b.bbox[0])
    return inter / plus_petit if plus_petit > 0 else 0.0


def cluster_sightings(sightings: list[Sighting], tolerance: float) -> list[Cluster]:
    """Suit chaque livre d'une image a l'autre le long de l'etagere.

    Premiere version : tri par position et coupure des que l'ecart entre deux
    lectures voisines depassait la tolerance. Defaut constate sur de vraies
    images : quand les cadres d'une image a l'autre sont legerement decales, les
    ecarts restent tous petits et la chaine relie des livres differents. Une
    fiche avait ainsi absorbe 64 lectures de livres distincts.

    Deuxieme version : suivi image par image avec une contrainte physique (**un
    livre apparait au plus une fois par image**), chaque lecture rattachee a la
    piste libre la plus proche a moins d'une tolerance. Defaut constate sur des
    images en pleine resolution : les cadres du modele varient d'environ 70 px
    d'une image a l'autre, autant que la tolerance. Un meme livre ouvrait alors
    une deuxieme piste -- un doublon dans le catalogue.

    Ici, **alignement de sequences** : les lectures d'une image, de gauche a
    droite, sont alignees sur les pistes deja ouvertes, dans le meme ordre
    (programmation dynamique). Le cout d'une association combine l'ecart de
    position (en largeurs de livre) et la difference de titre. L'ordre des livres
    ne peut pas s'inverser : un decalage de tout un bloc est absorbe, et un titre
    identique a une largeur pres l'emporte sur un titre different juste a cote.
    """
    if not sightings:
        return []

    # images dans l'ordre du balayage, retrouve par leur position le long de
    # l'etagere : l'ordre de la liste recue n'est pas fiable (split_rows trie
    # les lectures par hauteur), et le suivi en depend
    images: dict[str, list[Sighting]] = {}
    for s in sightings:
        images.setdefault(s.frame, []).append(s)

    def decalage(lectures: list[Sighting]) -> float:
        return sorted(s.scene_x - (s.bbox[0] + s.bbox[2]) / 2 for s in lectures)[len(lectures) // 2]

    images = {nom: fusion_intra_image(lectures)
              for nom, lectures in sorted(images.items(), key=lambda kv: decalage(kv[1]))}
    typique = tolerance / 0.55

    pistes: list[Cluster] = []
    for lectures in images.values():
        lectures = sorted(lectures, key=lambda s: s.scene_x)
        debut = lectures[0].scene_x - 2 * typique
        fin = lectures[-1].scene_x + 2 * typique
        visibles = sorted((p for p in pistes if debut <= p.center <= fin), key=lambda p: p.center)
        champ = (min(s.scene_x - s.width / 2 for s in lectures),
                 max(s.scene_x + s.width / 2 for s in lectures))
        for i, j in _aligner_pistes(lectures, visibles, typique, champ):
            if j is None:
                pistes.append(Cluster([lectures[i]]))
            else:
                visibles[j].sightings.append(lectures[i])

    return sorted(pistes, key=lambda c: c.center)


#: couts de l'alignement lectures / pistes
_SAUT_LECTURE = 1.0       # lecture sans piste : nouveau livre
_SAUT_PISTE = 0.6         # piste visible sans lecture : livre saute par le modele
_ECART_MAX = 2.0          # au-dela (en largeurs de livre), association interdite


def _forme(book: Book) -> str:
    return key_form(book.serie or book.titre)


def ressemblance(a: Book, pistes: list[Book]) -> float:
    """Ressemblance moyenne (0-1) d'une lecture avec les lectures d'une piste."""
    if not pistes:
        return 0.0
    total = 0.0
    for b in pistes:
        if not _forme(a) or not _forme(b):
            score = 0.3
        else:
            score = fuzz.ratio(_forme(a), _forme(b)) / 100.0
            if a.tome is not None and b.tome is not None and a.tome != b.tome:
                score *= 0.3
        total += score
    return total / len(pistes)


def _aligner_pistes(lectures: list[Sighting], pistes: list[Cluster], typique: float,
                    champ: tuple[float, float] | None = None) -> list[tuple[int, int | None]]:
    """Alignement monotone lectures -> pistes. Retourne [(lecture, piste ou None)].

    `champ` : zone (coordonnees scene) reellement couverte par les lectures. Une
    piste hors de cette zone n'a pas pu etre vue : la laisser sans lecture ne
    coute rien. Sans cela, l'alignement prefere decaler toute la sequence d'un
    livre plutot que de « sauter » une piste invisible.
    """
    n, m = len(lectures), len(pistes)
    if m == 0:
        return [(i, None) for i in range(n)]
    lo, hi = champ if champ else (float("-inf"), float("inf"))
    saut_piste = [_SAUT_PISTE if lo <= p.center <= hi else 0.0 for p in pistes]

    def cout_association(s: Sighting, p: Cluster) -> float:
        largeur = max(typique, (s.width + p.width) / 2)
        ecart = abs(s.scene_x - p.center) / largeur
        if ecart > _ECART_MAX:
            return float("inf")
        return 0.7 * ecart + 1.3 * (1.0 - ressemblance(s.book, [x.book for x in p.sightings]))

    cout = [[0.0] * (m + 1) for _ in range(n + 1)]
    choix = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        cout[i][0], choix[i][0] = i * _SAUT_LECTURE, 1
    for j in range(1, m + 1):
        cout[0][j], choix[0][j] = cout[0][j - 1] + saut_piste[j - 1], 2
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            options = (
                cout[i - 1][j - 1] + cout_association(lectures[i - 1], pistes[j - 1]),
                cout[i - 1][j] + _SAUT_LECTURE,
                cout[i][j - 1] + saut_piste[j - 1],
            )
            k = min(range(3), key=options.__getitem__)
            cout[i][j], choix[i][j] = options[k], k

    paires: list[tuple[int, int | None]] = []
    i, j = n, m
    while i > 0:
        k = choix[i][j] if j > 0 else 1
        if k == 0:
            paires.append((i - 1, j - 1))
            i, j = i - 1, j - 1
        elif k == 1:
            paires.append((i - 1, None))
            i -= 1
        else:
            j -= 1
    return paires


def meme_livre(a: Book, b: Book) -> bool:
    """Deux groupes voisins decrivent-ils le meme livre physique ?

    Les regles different selon le type de livre, parce que l'erreur a eviter
    n'est pas la meme :

    - **volume d'une serie** (BD, manga) : deux volumes voisins partagent la
      serie. Les fusionner sur la seule serie ferait disparaitre un livre. On
      exige donc le meme numero, ou a defaut le meme titre de volume.
    - **roman** : les variantes de lecture sont frequentes (« Lovecraft je suis
      d'ailleurs » / « je suis d'ailleurs »). On fusionne quand un titre contient
      l'autre ou qu'ils sont presque identiques.
    """
    if not a.titre or not b.titre:
        return False
    if a.tome is not None and b.tome is not None and a.tome != b.tome:
        return False

    serie_a, serie_b = key_form(a.serie or a.titre), key_form(b.serie or b.titre)
    titre_a, titre_b = key_form(a.titre), key_form(b.titre)
    en_serie = serie_a != titre_a or serie_b != titre_b

    if en_serie:
        if serie_a != serie_b and fuzz.ratio(serie_a, serie_b) < 88:
            return False
        if a.tome is not None and a.tome == b.tome:
            return True
        # tome non lu d'un cote : seul un titre de volume propre permet de conclure
        propre = titre_a not in (serie_a, "") and titre_b not in (serie_b, "")
        return propre and fuzz.ratio(titre_a, titre_b) >= 88

    if (a.tome is None) != (b.tome is None):
        return False            # un numero lu d'un seul cote : deux volumes possibles
    if titre_a == titre_b:
        return True
    court, long_ = sorted((titre_a, titre_b), key=len)
    if len(court) >= 6 and court in long_:
        return True
    return fuzz.ratio(titre_a, titre_b) >= 90


def merge_identical_neighbours(clusters: list[Cluster], tolerance: float) -> list[Cluster]:
    """Recolle deux groupes voisins qui decrivent le meme livre.

    La position cumulee derive le long d'un panoramique tenu a la main : un livre
    peut alors etre coupe en deux groupes. Seuls des groupes adjacents sont
    compares, ce qui borne le risque de fusionner deux livres distincts.
    """
    if len(clusters) < 2:
        return clusters

    merged = [clusters[0]]
    for cluster in clusters[1:]:
        previous = merged[-1]
        proche = cluster.center - previous.center <= tolerance * 4.0
        # Deux groupes vus sur une meme image sont deux livres physiques, meme
        # s'ils portent le meme titre (deux « MONSTER » dont le tome n'est pas lu).
        # Une piste coupee par la derive, elle, n'a jamais d'image en commun.
        a, b = vote(previous), vote(cluster)
        ensemble = images_accord(previous, a) & images_accord(cluster, b)
        if proche and not ensemble and meme_livre(a, b):
            previous.sightings.extend(cluster.sightings)
        else:
            merged.append(cluster)
    return merged


def images_accord(cluster: Cluster, livre: Book) -> set[str]:
    """Images ou la piste a ete lue comme `livre`.

    Sert a la regle « deux pistes vues sur une meme image sont deux livres ».
    Une piste fantome (titre du voisin recopie) peut contenir, sur une image, une
    autre lecture que son titre vote : cette image-la ne prouve rien.
    """
    forme = key_form(livre.serie or livre.titre)
    return {s.frame for s in cluster.sightings
            if s.book.titre and (key_form(s.book.serie or s.book.titre) == forme
                                 or fuzz.ratio(key_form(s.book.serie or s.book.titre), forme) >= 90)}


def vote(cluster: Cluster) -> Book:
    """Fusionne les lectures d'un groupe en une fiche unique."""
    readings = [s.book for s in cluster.sightings if s.book.titre]
    if not readings:
        best = max(cluster.sightings, key=lambda s: s.area, default=None)
        empty = Book()
        if best is not None:
            empty.miniature = best.thumb
            empty.vue = best.frame
            empty.bbox = best.bbox
        return empty

    # --- titre : la forme la plus vue, ponderee par la confiance ---
    # et par la part du livre visible : une tranche coupee au bord de l'image
    # (quelques pixels de large) est souvent lue avec le titre du voisin, elle
    # ne doit pas departager deux lectures completes.
    largeur_ref = max((s.width for s in cluster.sightings if s.book.titre), default=1.0)
    visible = {id(s.book): min(1.0, s.width / max(1.0, 0.6 * largeur_ref))
               for s in cluster.sightings}
    poids: dict[str, float] = defaultdict(float)
    for book in readings:
        poids[key_form(book.serie or book.titre)] += (0.5 + book.confiance) * visible.get(id(book), 1.0)
    # Les variantes d'une meme lecture (« Kadath l'inconnue » / « Kadath
    # l'inconnu ») votent ensemble : separees, elles perdaient face a une seule
    # lecture fausse.
    def proches(a: str, b: str) -> bool:
        return a == b or (min(len(a), len(b)) >= 8 and fuzz.ratio(a, b) >= 90)

    soutien = {f: sum(p for g, p in poids.items() if proches(f, g)) for f in poids}
    forme = max(poids, key=lambda f: (soutien[f], poids[f]))
    accord = [b for b in readings if proches(key_form(b.serie or b.titre), forme)]

    # parmi les libelles de cette forme, le plus frequent ; a egalite celui qui
    # a garde ses espaces (l'OCR en supprime, il n'en invente pas)
    def majoritaire(valeurs: list[str]) -> str:
        compte = Counter(v for v in valeurs if v)
        if not compte:
            return ""
        return max(compte.items(), key=lambda kv: (kv[1], kv[0].count(" "), -len(kv[0])))[0]

    serie = majoritaire([b.serie or b.titre for b in accord])
    # Le titre du volume est vote a part : pour une BD il differe de la serie
    # (« Chinaman » / « Freres de sang ») et ne doit pas etre ecrase par elle.
    titre = majoritaire([b.titre for b in accord]) or serie

    # --- tome : le numero le plus souvent lu parmi les fiches d'accord ---
    tomes = Counter(b.tome for b in accord if b.tome is not None)
    tome = tomes.most_common(1)[0][0] if tomes else None

    # Une seule image a vu la serie et le numero (« New Fantasy » tome 3) alors
    # que les autres n'ont lu que le titre du volume : cette lecture ne vote pas
    # avec les autres (sa forme est la serie), mais son titre concorde. On lui
    # reprend la serie et le numero plutot que de les perdre.
    if tome is None:
        cle_titre = key_form(titre)
        completes = [b for b in readings if b.tome is not None and b.serie
                     and key_form(b.serie) != key_form(b.titre)
                     and proches(key_form(b.titre), cle_titre)]
        if completes:
            tome = Counter(b.tome for b in completes).most_common(1)[0][0]
            serie = majoritaire([b.serie for b in completes if b.tome == tome])

    meilleure = max(accord, key=lambda b: b.confiance)
    source = next((s for s in cluster.sightings if s.book is meilleure), cluster.sightings[0])

    # L'accord entre images est une preuve independante de la confiance OCR.
    base = meilleure.confiance
    bonus = min(0.18, 0.06 * (len(accord) - 1))
    penalite = 0.0 if len(accord) >= len(readings) * 0.6 else 0.10

    livre = Book(
        titre=titre,
        serie=serie,
        tome=tome,
        auteur=next((b.auteur for b in accord if b.auteur), ""),
        editeur=next((b.editeur for b in accord if b.editeur), ""),
        confiance=round(max(0.0, min(1.0, base + bonus - penalite)), 3),
        texte_ocr=" / ".join(dict.fromkeys(b.texte_ocr for b in readings if b.texte_ocr))[:300],
        miniature=source.thumb,
        vue=source.frame,
        source=source.frame,
        origine=meilleure.origine,
    )
    livre.bbox = source.bbox
    livre.vues = len(cluster.sightings)
    livre.accord = len(accord)
    return livre


def fusion_globale(clusters: list[Cluster], largeur: float) -> list[Cluster]:
    """Recolle les pistes d'un meme livre coupees par la derive, meme non voisines.

    La fusion entre voisins ne suffit pas quand l'estimation du mouvement de la
    camera derive de plusieurs livres (video basse resolution) : les pistes se
    croisent (« musee, trace, musee, trace »). Deux pistes sont fusionnees si :

    - elles decrivent le meme livre (meme_livre) ;
    - elles n'ont **aucune image en commun** : deux exemplaires vus ensemble sont
      deux livres physiques ;
    - elles sont a moins de 6 largeurs de livre : au-dela, ce n'est plus de la
      derive mais un autre exemplaire range ailleurs.
    """
    if len(clusters) < 2:
        return clusters
    votes = [vote(c) for c in clusters]
    images = [images_accord(c, v) for c, v in zip(clusters, votes)]
    parent = list(range(len(clusters)))

    def racine(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(clusters)):
        for j in range(i + 1, len(clusters)):
            if abs(clusters[i].center - clusters[j].center) > 6 * largeur:
                continue
            ri, rj = racine(i), racine(j)
            if ri == rj or images[ri] & images[rj]:
                continue
            if meme_livre(votes[i], votes[j]):
                parent[rj] = ri
                images[ri] = images[ri] | images[rj]

    groupes: dict[int, Cluster] = {}
    for i, cluster in enumerate(clusters):
        groupes.setdefault(racine(i), Cluster()).sightings.extend(cluster.sightings)
    return sorted(groupes.values(), key=lambda c: c.center)


def retirer_fantomes(clusters: list[Cluster]) -> tuple[list[Cluster], int]:
    """Retire les pistes nees d'un titre recopie sur une tranche voisine.

    Le modele donne parfois a une tranche le titre de sa voisine (tranche mal
    eclairee, couverture d'un livre penche). Cela cree une piste de plus, au
    meme titre que la voisine. Ce qui la trahit : les autres images, qui
    couvraient bien cet endroit, n'y ont rien lu de tel.

    Une piste est retiree quand elle est vue sur moins de la moitie des images
    qui couvraient sa position (ou sur une seule), et que :

    - soit une piste voisine plus vue porte le meme livre -- deux vrais
      exemplaires cote a cote sont lus sur chaque image : ils restent ;
    - soit il n'y a pas la place physique d'un livre entre ses deux voisines
      (constate : « Robert Bloch », l'auteur, lu comme un livre a part, coince
      entre deux tranches bien suivies).
    """
    if len(clusters) < 2:
        return clusters, 0

    etendues: dict[str, tuple[float, float]] = {}
    for c in clusters:
        for s in c.sightings:
            lo, hi = etendues.get(s.frame, (s.scene_x, s.scene_x))
            etendues[s.frame] = (min(lo, s.scene_x), max(hi, s.scene_x))

    ordonnes = sorted(clusters, key=lambda c: c.center)
    votes = [vote(c) for c in ordonnes]
    vues = [len({s.frame for s in c.sightings}) for c in ordonnes]
    retirees: set[int] = set()
    for i, c in enumerate(ordonnes):
        # images dont les lectures encadrent cette position : elles l'ont vue
        couvrantes = sum(1 for lo, hi in etendues.values() if lo < c.center < hi)
        couvrantes = max(couvrantes, vues[i])
        suspecte = (vues[i] == 1 and couvrantes >= 2) or vues[i] * 2 < couvrantes
        if not suspecte:
            continue
        voisines = [j for j in range(i - 1, -1, -1) if j not in retirees][:1] + \
                   ([i + 1] if i + 1 < len(ordonnes) else [])
        if len(voisines) == 2:
            g, d = ordonnes[voisines[0]], ordonnes[voisines[1]]
            libre = (d.center - g.center) - (g.width + d.width) / 2
            if vues[voisines[0]] > vues[i] and vues[voisines[1]] > vues[i] and libre < 0.5 * c.width:
                retirees.add(i)
                continue
        for j in (i - 1, i + 1):
            if (0 <= j < len(ordonnes) and j not in retirees and vues[j] > vues[i]
                    and meme_livre(votes[i], votes[j])):
                retirees.add(i)
                break
    return [c for k, c in enumerate(ordonnes) if k not in retirees], len(retirees)


def deduire_tomes(livres: list[Book]) -> int:
    """Comble un tome non lu quand ses deux voisins de serie l'encadrent exactement.

    « Monster 6 · Monster ? · Monster 8 » : sur une etagere rangee, le livre du
    milieu est le tome 7. On ne comble que ce cas strict (meme serie des deux
    cotes, ecart de exactement deux), et la fiche est marquee comme deduite avec
    une confiance basse, pour rester visible a la verification.
    """
    comble = 0
    for i in range(1, len(livres) - 1):
        a, b, c = livres[i - 1], livres[i], livres[i + 1]
        if b.tome is not None or a.tome is None or c.tome is None:
            continue
        serie = key_form(b.serie or b.titre)
        if serie and serie == key_form(a.serie or a.titre) == key_form(c.serie or c.titre) \
                and c.tome - a.tome == 2:
            b.tome = a.tome + 1
            b.notes = f"{b.notes} tome deduit de ses voisins".strip()
            b.confiance = min(b.confiance, 0.6)
            comble += 1
    return comble


def assemble(
    sightings: list[Sighting], meuble: str = "", etagere: str = ""
) -> tuple[list[Book], dict]:
    """Groupe, vote, numerote. Retourne (livres, statistiques)."""
    if not sightings:
        return [], {"vues": 0, "groupes": 0, "retenus": 0, "rangees": 0}

    widths = sorted(s.width for s in sightings)
    typique = widths[len(widths) // 2]
    tolerance = max(12.0, 0.55 * typique)

    livres: list[Book] = []
    groupes = 0
    deduits = 0
    bands = split_rows(sightings)

    # rangees numerotees de haut en bas, livres de gauche a droite dans chacune
    position = 0
    fantomes = 0
    for band in bands:
        clusters = fusion_globale(
            merge_identical_neighbours(cluster_sightings(band, tolerance), tolerance),
            typique,
        )
        clusters, retires = retirer_fantomes(clusters)
        fantomes += retires
        groupes += len(clusters)
        rangee: list[Book] = []
        for cluster in sorted(clusters, key=lambda c: c.center):
            livre = vote(cluster)
            if not livre.titre:
                continue
            position += 1
            livre.position = position
            livre.meuble = meuble
            livre.etagere = etagere
            rangee.append(livre)
        deduits += deduire_tomes(rangee)
        livres.extend(rangee)

    stats = {
        "vues": len(sightings),
        "groupes": groupes,
        "retenus": len(livres),
        "rangees": len(bands),
        "tomes_deduits": deduits,
        "fantomes": fantomes,
        "tolerance": round(tolerance, 1),
        "vues_par_livre": round(len(sightings) / max(1, len(livres)), 1),
    }
    return livres, stats
