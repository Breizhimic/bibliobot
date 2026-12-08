"""Verifie la couche de nettoyage/interpretation du texte OCR."""
from bibliobot.parse import (
    Book, clean_text, cluster_series, dedupe, extract_publisher, extract_volume,
    looks_like_author, make_key, normalize, parse_spine,
)

echecs = []


def check(nom, obtenu, attendu):
    if obtenu != attendu:
        echecs.append(f"{nom}\n    obtenu  : {obtenu!r}\n    attendu : {attendu!r}")
    else:
        print(f"  ok  {nom}")


# --- extraction du tome -----------------------------------------------------
for texte, attendu in [
    ("BERSERK T.12", (12, "BERSERK")),
    ("Vinland Saga tome 5", (5, "Vinland Saga")),
    ("One Piece vol. 87", (87, "One Piece")),
    ("MONSTER 3", (3, "MONSTER")),
    ("Akira #4", (4, "Akira")),
    ("Pluto N°2", (2, "Pluto")),
    ("Vagabond III", (3, "Vagabond")),
    ("Sans numero", (None, "Sans numero")),
    ("VINLANDSAGA1", (1, "VINLANDSAGA")),      # OCR qui colle les mots
    ("ONEPIECE87", (87, "ONEPIECE")),
    ("1984", (None, "1984")),                  # annee, pas un tome
    ("MALCOLM X", (None, "MALCOLM X")),        # initiale, pas un tome X
]:
    check(f"extract_volume({texte!r})", extract_volume(texte), attendu)

# --- editeur ----------------------------------------------------------------
check("editeur accentue", extract_publisher("Glénat BERSERK"), ("Glenat", "BERSERK"))
check("editeur avec tiret", extract_publisher("NARUTO Ki-oon"), ("Ki Oon", "NARUTO"))
check("editeur colle", extract_publisher("MONSTER kioon"), ("Ki Oon", "MONSTER"))
check("pas d'editeur", extract_publisher("BERSERK"), ("", "BERSERK"))

# --- nettoyage --------------------------------------------------------------
check("clean_text bruit", clean_text("  ***BERSERK***  "), "BERSERK")
check("clean_text barres", clean_text("BERSERK |2"), "BERSERK I2")
check("accents preserves", clean_text("L'Attaque des Titans"), "L'Attaque des Titans")

# --- auteur -----------------------------------------------------------------
check("auteur plausible", looks_like_author("Kentaro Miura"), True)
check("titre en un mot n'est pas un auteur", looks_like_author("VAGABOND"), False)
check("auteur trop long", looks_like_author("Une phrase bien trop longue ici"), False)
check("auteur avec chiffre", looks_like_author("Tome 12"), False)

# --- fiche complete ---------------------------------------------------------
livre = parse_spine(["BERSERK T.12", "Kentaro Miura", "Glénat"], [0.95, 0.8, 0.7])
check("titre", livre.titre, "BERSERK")
check("tome", livre.tome, 12)
check("auteur", livre.auteur, "Kentaro Miura")
check("editeur", livre.editeur, "Glenat")
print(f"  ..  confiance = {livre.confiance}")

# tome imprime seul sous le titre, et titre en un seul mot
solo = parse_spine(["22", "VAGABOND"], [0.9, 0.95], [20.0, 40.0])
check("titre en un mot", solo.titre, "VAGABOND")
check("tome sur sa propre ligne", solo.tome, 22)

vide = parse_spine([], [])
check("tranche illisible", (vide.titre, vide.confiance), ("", 0.0))

# --- cles -------------------------------------------------------------------
check("cle avec tome", make_key("Berserk", 12), "berserk#12")
check("cle sans tome", make_key("Berserk", None), "berserk#?")
check("cle accents", make_key("Ki-oon Éditions", 1), "kiooneditions#1")
check("cle insensible aux espaces",
      make_key("VINLANDSAGA", 1), make_key("Vinland Saga", 1))

# --- regroupement de series -------------------------------------------------
livres = [
    Book(titre="BERSERK", serie="BERSERK", tome=1, confiance=0.9),
    Book(titre="BFRSERK", serie="BFRSERK", tome=2, confiance=0.5),
    Book(titre="BERSEKK", serie="BERSEKK", tome=3, confiance=0.4),
    Book(titre="BERSERK", serie="BERSERK", tome=4, confiance=0.88),
    Book(titre="ONE PIECE", serie="ONE PIECE", tome=1, confiance=0.9),
]
corriges = cluster_series(livres, threshold=80)
check("series regroupees", sorted({b.serie for b in livres}), ["BERSERK", "ONE PIECE"])
check("nb corrections", corriges, 2)
check("trace de l'ocr d'origine", livres[1].notes, "ocr:BFRSERK")

# --- doublons ---------------------------------------------------------------
doubles = [
    Book(titre="A", serie="A", tome=1, confiance=0.6, source="p1.jpg"),
    Book(titre="A", serie="A", tome=1, confiance=0.9, source="p2.jpg"),
    Book(titre="A", serie="A", tome=2, confiance=0.7, source="p1.jpg"),
]
uniques = dedupe(doubles)
check("doublon fusionne", len(uniques), 2)
check("meilleure fiche gardee", max(b.confiance for b in uniques if b.tome == 1), 0.9)

# tome inconnu : on retient le maximum vu sur UNE photo, pas la somme
inconnus = [
    Book(titre="B", serie="B", confiance=0.6, source="p1.jpg"),
    Book(titre="B", serie="B", confiance=0.6, source="p1.jpg"),
    Book(titre="B", serie="B", confiance=0.6, source="p2.jpg"),
]
check("tomes inconnus : max par photo", len(dedupe(inconnus)), 2)

# --- fusion de groupes voisins (assemble.meme_livre) ------------------------
from bibliobot.assemble import meme_livre
from bibliobot.vlm import sans_auteur


def B(titre, serie="", tome=None):
    return Book(titre=titre, serie=serie or titre, tome=tome)


check("roman : auteur colle au titre",
      meme_livre(B("Lovecraft je suis d'ailleurs"), B("je suis d'ailleurs")), True)
check("roman : titres differents", meme_livre(B("L'appel de Cthulhu"), B("La trace de Cthulhu")), False)
check("serie : tomes differents",
      meme_livre(B("Chinaman", "Chinaman", 5), B("Chinaman", "Chinaman", 6)), False)
check("serie : meme tome", meme_livre(B("Freres de sang", "Chinaman", 6),
                                      B("Frères de sang", "Chinaman", 6)), True)
check("serie : tome lu d'un seul cote, pas de titre propre",
      meme_livre(B("Murena", "Murena", 2), B("Murena", "Murena")), False)
check("ocr : tome lu d'un seul cote", meme_livre(B("BERSERK", tome=8), B("BERSERK")), False)

check("sans_auteur exact", sans_auteur("H.P. Lovecraft je suis d'ailleurs", "H.P. Lovecraft"),
      "je suis d'ailleurs")
check("sans_auteur faute OCR", sans_auteur("Lovecraft je suis ailleurs", "lovecroft"), "je suis ailleurs")
check("sans_auteur titre = auteur garde", sans_auteur("LOVECRAFT", "Lovecraft"), "LOVECRAFT")
check("sans_auteur sans rapport", sans_auteur("Retour a Arkham", "Robert Bloch"), "Retour a Arkham")
check("sans_auteur initiales, auteur mal lu",
      sans_auteur("H.P. Lovecraft dans l'abime du temps", "Denouil"), "dans l'abime du temps")
from bibliobot.assemble import deduire_tomes
suite = [B("Monster", "Monster", 6), B("Monster", "Monster"), B("Monster", "Monster", 8)]
check("tome deduit entre 6 et 8", (deduire_tomes(suite), suite[1].tome), (1, 7))
trou = [B("Monster", "Monster", 6), B("Monster", "Monster"), B("Monster", "Monster", 9)]
check("pas de deduction si l'ecart n'est pas 2", (deduire_tomes(trou), trou[1].tome), (0, None))
melange = [B("Monster", "Monster", 6), B("Pluto", "Pluto"), B("Monster", "Monster", 8)]
check("pas de deduction si autre serie", deduire_tomes(melange), 0)
check("sans_auteur sigle court garde", sans_auteur("S.O.S. Meteores", ""), "S.O.S. Meteores")

# --- taille d'envoi au modele (vlm.taille_modele) ---------------------------
from bibliobot.vlm import VlmBook, taille_modele

for l, h in ((385, 1000), (1440, 2560), (480, 360), (620, 1540)):
    ew, eh = taille_modele(l, h, 900_000)
    check(f"taille {l}x{h} multiple de 28 et >= 802816 px",
          (ew % 28, eh % 28, ew * eh >= 802_816, abs(ew / eh - l / h) < 0.05), (0, 0, True, True))


def lu(titre, serie="", auteur="", tome=None):
    return VlmBook(serie=serie, titre=titre, auteur=auteur, tome=tome, bbox=(0, 0, 10, 100),
                   sens="bas_vers_haut", lisible=True)


check("logo editeur lu comme un livre", lu("J'AI LU").to_book().titre, "")
check("collection prise pour une serie", lu("Retour a Arkham", serie="SF").to_book().serie, "Retour a Arkham")

# --- relecture des tomes (scan.marque_vers_tome, scan.tome_dans_texte) ------
from bibliobot.scan import marque_vers_tome, suite_de_volumes, tome_dans_texte

bouquins3 = [B("LOVECRAFT", tome=1), B("LOVECRAFT", tome=3), B("LOVECRAFT", tome=3)]
check("suite de volumes 1,3,3 -> 1,2,3", (suite_de_volumes(bouquins3), [b.tome for b in bouquins3]), (1, [1, 2, 3]))
paire = [B("LOVECRAFT", tome=3), B("LOVECRAFT", tome=3)]
check("paire ambigue laissee telle quelle", (suite_de_volumes(paire), [b.tome for b in paire]), (0, [3, 3]))

check("marque ***", marque_vers_tome("* * *"), 3)
check("marque III", marque_vers_tome("III"), 3)
check("marque T.12", marque_vers_tome("T.12"), 12)
check("marque vide", marque_vers_tome(""), None)
check("etoiles dans le texte", tome_dans_texte("LOVECRAFT\n**\nBOUQUINS", B("LOVECRAFT")), (None, 2))
check("serie numerotee dans le texte",
      tome_dans_texte("5055 Heroic Fantasy 2 La citadelle ecarlate", B("La citadelle ecarlate")),
      ("Heroic Fantasy", 2))
roman = Book(titre="La chose des tenebres", serie="La chose des tenebres", auteur="H.P. Lovecraft et A. Derleth")
check("chiffre du logo Pocket apres l'auteur ignore",
      tome_dans_texte("5 H.P. Lovecraft et A. Derleth 5 La chose des tenebres", roman), (None, None))
check("numero apres le nom de serie", tome_dans_texte("MONSTER 5", B("Monster")), (None, 5))

# --- suivi entre images et doublons (assemble) ------------------------------
from bibliobot.assemble import Sighting, assemble, fusion_intra_image


def vu(titre, image, decalage, x0, x1, portion=(0, 0), tome=None):
    livre = Book(titre=titre, serie=titre, tome=tome, confiance=0.8)
    return Sighting(book=livre, scene_x=decalage + (x0 + x1) / 2, width=x1 - x0, frame=image,
                    bbox=(x0, 100, x1, 1500), scene_y=800, height=1400, portion=portion)


# trois volumes identiques lus par deux portions qui se recouvrent : 3 livres, pas 2
bouquins = [vu("LOVECRAFT", "f1", 0, 0, 290, (0, 672)), vu("LOVECRAFT", "f1", 0, 296, 671, (0, 672)),
            vu("LOVECRAFT", "f1", 0, 497, 674, (497, 1211)), vu("LOVECRAFT", "f1", 0, 672, 1088, (497, 1211))]
check("volumes identiques entre deux portions", len(fusion_intra_image(bouquins)), 3)

# meme livre lu par deux portions, cadres decales de 90 px (ne se chevauchent pas)
decales = [vu("La chose des tenebres", "f1", 0, 843, 941, (394, 1056)),
           vu("La chose des tenebres", "f1", 0, 950, 1059, (916, 1440))]
check("meme livre, cadres decales entre portions", len(fusion_intra_image(decales)), 1)

# suivi : cadres qui varient de 70 px d'une image a l'autre, pas de doublon
titres = ["Retour a Arkham", "L'Horreur dans le musee", "La trace de Cthulhu", "L'appel de Cthulhu"]
suivi = []
for k, (image, decalage, derive) in enumerate((("f1", 0, 0), ("f2", 130, 70), ("f3", 260, -60))):
    for i, t in enumerate(titres):
        x0 = 100 + i * 130 - decalage + derive
        suivi.append(vu(t, image, decalage, x0, x0 + 125))
livres, _ = assemble(suivi)
check("suivi avec derive des cadres : 4 livres", [b.titre for b in livres], titres)

# titre recopie sur une tranche sans place physique : fantome retire
fantome = [s for s in suivi] + [vu("Robert Bloch", "f1", 0, 190, 260)]   # entre deux tranches de f1
livres, stats = assemble(fantome)
check("fantome coince entre deux tranches (cadres qui derivent)", [b.titre for b in livres], titres)

stable = []
for image, decalage in (("f1", 0), ("f2", 130), ("f3", 260)):
    for i, t in enumerate(titres):
        x0 = 100 + i * 130 - decalage
        stable.append(vu(t, image, decalage, x0, x0 + 125))
stable.append(vu("Robert Bloch", "f1", 0, 190, 260))
livres, stats = assemble(stable)
check("fantome coince entre deux tranches (cadres stables)",
      ([b.titre for b in livres], stats["fantomes"]), (titres, 1))

# --- catalogues en ligne (hors ligne : notices recopiees de la BnF) ---------
import xml.etree.ElementTree as ET
from bibliobot.catalogues import Notice, appliquer, choisir, notice_bnf, titre_retenu


def dc(titre, *createurs):
    ns = 'xmlns:oai_dc="http://www.openarchives.org/OAI/2.0/oai_dc/" xmlns:dc="http://purl.org/dc/elements/1.1/"'
    corps = f"<dc:title>{titre}</dc:title>" + "".join(f"<dc:creator>{c}</dc:creator>" for c in createurs)
    corps += "<dc:identifier>http://catalogue.bnf.fr/ark:/12148/cbTEST</dc:identifier>"
    return notice_bnf(ET.fromstring(f"<oai_dc:dc {ns}>{corps}</oai_dc:dc>"))


monster = dc("Monster. Vol. 7 / Naoki Urasawa ; traduit par Thibaud Desbief",
             "Urasawa, Naoki (1960-....). Auteur du texte")
check("notice BnF : volume et auteur",
      (monster.titre, monster.tome, monster.auteurs, monster.noms, monster.reference[:8]),
      ("Monster", 7, ["Naoki Urasawa"], ["urasawa"], "https://"))
levy = dc("Lovecraft ou du Fantastique (Nouv. éd.) Maurice Lévy", "Lévy, Maurice (1929-2012). Auteur du texte")
check("notice BnF sans barre oblique", levy.titre, "Lovecraft ou du Fantastique")
traduit = dc("Le Rôdeur devant le seuil / H.P. Lovecraft", "Lovecraft, Howard Phillips (1890-1937). Auteur du texte",
             "Truchaud, François. Traducteur")
check("traducteur ignore", traduit.auteurs, ["Howard Phillips Lovecraft"])

citadelle_bd = [dc("La citadelle écarlate / scénario, Luc Brunschwig", "Brunschwig, Luc (1967-....). Auteur du texte"),
                dc("La citadelle écarlate / Timothy Truman, Ron Marz", "Truman, Timothy. Auteur du texte")]
check("homonymes sans auteur lu : rien", choisir(Book(titre="La citadelle écarlate",
                                                     serie="La citadelle écarlate"), citadelle_bd), None)
check("auteur lu contredit : rien", choisir(Book(titre="La citadelle écarlate", serie="La citadelle écarlate",
                                                 auteur="H. P. Lovecraft"), citadelle_bd), None)
carter = [Notice(titre="Lovecraft", auteurs=["Lin Carter"], noms=["carter"], source="Open Library")]
check("titre d'un seul mot sans auteur : rien", choisir(Book(titre="LOVECRAFT", serie="LOVECRAFT", tome=2), carter), None)
check("un titre ne passe pas pour un debut d'autre titre",
      choisir(Book(titre="LOVECRAFT", serie="LOVECRAFT", auteur="H.P. Lovecraft"), [levy]), None)

kadath = Book(titre="LA QUÊTE ONIRIQUE DE KADATH L'INCONNU", serie="LA QUÊTE ONIRIQUE DE KADATH L'INCONNU",
              auteur="H. P. Lovecraft", confiance=0.8)
notice_kadath = dc("La quête onirique de Kadath l'inconnue / H.P. Lovecraft",
                   "Lovecraft, Howard Phillips (1890-1937). Auteur du texte")
verdict = choisir(kadath, [notice_kadath])
appliquer(kadath, verdict)
check("titre corrige et auteur complete", (verdict.niveau, kadath.titre, kadath.serie, kadath.auteur, kadath.confiance),
      ("auteur", "La quête onirique de Kadath l'inconnue", "La quête onirique de Kadath l'inconnue",
       "Howard Phillips Lovecraft", 0.9))

chose = Book(titre="La chose des ténèbres", serie="La chose des ténèbres", auteur="H. P. Lovecraft et A. Derleth")
appliquer(chose, choisir(chose, [dc("La Chose des ténèbres H.P. Lovecraft et A. Derleth ; trad. de l'américain",
                                    "Lovecraft, Howard Phillips (1890-1937). Auteur du texte",
                                    "Derleth, August (1909-1971). Auteur du texte")]))
check("mention d'auteur retiree du titre, casse lue gardee", (chose.titre, chose.auteur),
      ("La chose des ténèbres", "Howard Phillips Lovecraft, August Derleth"))

musee = Book(titre="L'Horreur dans le musée", serie="L'Horreur dans le musée", auteur="H. P. Lovecraft et A. Derleth")
appliquer(musee, choisir(musee, [dc("L'Horreur dans le musée : révisions de H.P. Lovecraft : [nouvelles]",
                                    "Derleth, August (1909-1971). Auteur du texte")]))
check("notice qui ne cite qu'un des deux auteurs : auteur lu garde", (musee.titre, musee.auteur),
      ("L'Horreur dans le musée", "H. P. Lovecraft et A. Derleth"))

melange = Book(titre="MAURICE LEVY LOVECRAFT", serie="MAURICE LEVY LOVECRAFT")
verdict = choisir(melange, [levy])
appliquer(melange, verdict)
check("titre et auteur melanges", (verdict.niveau, melange.titre, melange.auteur),
      ("texte", "Lovecraft ou du Fantastique", "Maurice Lévy"))
check("volume : tome different refuse", choisir(Book(titre="Monster", serie="Monster", tome=8,
                                                     auteur="Urasawa"), [monster]), None)
check("titre sans accents ne remplace pas", titre_retenu("La citadelle écarlate", "La citadelle ecarlate"),
      "La citadelle écarlate")

print()
if echecs:
    print(f"{len(echecs)} ECHEC(S) :")
    for e in echecs:
        print("  " + e)
    raise SystemExit(1)
print("Tous les tests passent.")
