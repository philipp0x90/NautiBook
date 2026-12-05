"""Journal de bord d'une croisière en PDF — la copie à remettre à l'assureur ou
aux autorités (accident, contrôle).

Mise en page seule : main.py (`cruise_journal_pdf`) rassemble les données et
passe ses propres filtres d'affichage (`formats`), pour que le PDF écrive
positions, angles et pressions exactement comme l'écran. `construire()` rend
les octets du PDF ; reportlab est du Python pur, il marche hors ligne sur le Pi.

Bilingue français-anglais, et seulement ainsi : la version française seule a
été retirée (02/12/2026). Titres, libellés et en-têtes portent l'anglais en
italique gris (`_Langue`) ; les valeurs des listes
fermées (mer, visibilité, voiles, allure, type d'escale) restent en français
dans le tableau — les doubler le rendrait illisible — et un « Lexique /
Glossary » traduit chacune de celles que le document emploie (`VOCABULAIRE`).
Les textes libres (notes, lieux) restent comme ils ont été écrits.

Police : Liberation Sans, embarquée (polices.py) — les métriques d'Helvetica,
qu'elle remplace depuis le 03/12/2026 parce qu'Helvetica, police de base du PDF
en WinAnsi, n'a pas ć, č, đ (« Lučica/Brač »). Les trajets s'écrivent en
lettres, « de Calvi à Ajaccio », plutôt qu'avec une flèche.

Ordre du document : en-tête de la croisière (avec la distance parcourue),
navire (identité, propriétaires, assurance), équipage, escales, conventions (et lexique) ; puis
chaque route — son récapitulatif, ses lignes avec leurs notes, ses Notes ;
enfin « Certifié conforme » et la signature du skipper. Pied de chaque page :
navire, croisière, date d'édition, « page n / N »."""

import io
import re
import unicodedata
from datetime import date
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas as rl_canvas
from reportlab.platypus import (CondPageBreak, KeepTogether, Paragraph,
                                SimpleDocTemplate, Spacer, Table, TableStyle)

from polices import GRAS, GRAS_ITALIQUE, ITALIQUE, SANS

PAGE = A4   # portrait (demande de l'utilisateur, 03/12/2026 ; paysage auparavant)
MARGE = 12 * mm
LARGEUR = PAGE[0] - 2 * MARGE
LIBELLE_FICHE = 205   # colonne des libellés de la fiche du navire

ENCRE = colors.HexColor("#1a2b3c")
GRIS = colors.HexColor("#6b7b8c")
FILET = colors.HexColor("#c9d3dd")
FOND_TITRE = colors.HexColor("#e8f0f6")
FOND_ALTERNE = colors.HexColor("#f6f9fb")
BLEU = colors.HexColor("#0f3a4a")

S = {
    # L'en-tête centré, en haut de la première page.
    "navire_centre": ParagraphStyle("navire_centre", fontName=GRAS, fontSize=26, leading=31,
                                    textColor=BLEU, alignment=TA_CENTER),
    "titre_centre": ParagraphStyle("titre_centre", fontName=GRAS, fontSize=18, leading=23,
                                   textColor=BLEU, alignment=TA_CENTER),
    "sous_titre_centre": ParagraphStyle("sous_titre_centre", fontName=SANS, fontSize=11.5, leading=16,
                                        textColor=ENCRE, alignment=TA_CENTER),
    "h2": ParagraphStyle("h2", fontName=GRAS, fontSize=11, leading=14, textColor=BLEU,
                         spaceBefore=10, spaceAfter=4, keepWithNext=1),   # jamais seul en bas de page
    "h_route": ParagraphStyle("h_route", fontName=GRAS, fontSize=13, leading=16, textColor=BLEU,
                              spaceAfter=2),
    "texte": ParagraphStyle("texte", fontName=SANS, fontSize=8.5, leading=11, textColor=ENCRE),
    "petit": ParagraphStyle("petit", fontName=SANS, fontSize=7.5, leading=9.5, textColor=ENCRE),
    "petit_gras": ParagraphStyle("petit_gras", fontName=GRAS, fontSize=7.5, leading=9.5,
                                 textColor=ENCRE),
    "entete_col": ParagraphStyle("entete_col", fontName=GRAS, fontSize=7, leading=8.5,
                                 textColor=ENCRE),
    "gris": ParagraphStyle("gris", fontName=SANS, fontSize=7.5, leading=9.5, textColor=GRIS),
    "libelle": ParagraphStyle("libelle", fontName=SANS, fontSize=8, leading=10, textColor=GRIS),
    "fiche": ParagraphStyle("fiche", fontName=SANS, fontSize=8.5, leading=11, textColor=ENCRE),
    "valeur": ParagraphStyle("valeur", fontName=SANS, fontSize=8.5, leading=10.5, textColor=ENCRE),
    "droite": ParagraphStyle("droite", fontName=SANS, fontSize=8.5, leading=10.5, textColor=ENCRE,
                             alignment=TA_RIGHT),
}
TIRET = "—"

# Les listes fermées du journal (LINE_CHOICES de main.py) et les types
# d'escale, traduits pour le lexique. Termes de la
# météo marine : l'échelle de Douglas pour la mer (« peu agitée » = slight).
VOCABULAIRE = {
    "sea_state": (("Mer", "Sea state"), {
        "Calme": "Calm", "Belle": "Smooth", "Peu Agitée": "Slight", "Agitée": "Moderate",
        "Forte": "Rough", "Très forte": "Very rough", "Grosse": "High", "Très grosse": "Very high",
        "Énorme": "Phenomenal"}),
    "visibility": (("Visibilité", "Visibility"), {
        "Bonne": "Good", "Moyenne": "Moderate", "Mauvaise": "Poor", "Très Mauvaise": "Very poor"}),
    "sails": (("Voiles", "Sails"), {
        "Moteur": "Engine", "GV + Génois": "Mainsail + genoa",
        "GV 1 Ris + Génois": "Mainsail 1 reef + genoa", "GV 2 Ris + Génois": "Mainsail 2 reefs + genoa",
        "GV + Moteur": "Mainsail + engine", "+ Appui Moteur": "Motor-sailing",
        "Génois seul": "Genoa only", "GV seule": "Mainsail only", "GV + Trinq.": "Mainsail + staysail",
        "GV 1 Ris + Trinq.": "Mainsail 1 reef + staysail", "GV 2 Ris + Trinq.": "Mainsail 2 reefs + staysail",
        "Trinq. seule": "Staysail only", "À sec": "Bare poles"}),
    "points_of_sail": (("Allure", "Point of sail"), {
        "Vent debout": "Head to wind", "Près": "Close-hauled", "Bon plein": "Close reach",
        "Travers": "Beam reach", "Largue": "Broad reach", "Grand largue": "Deep broad reach",
        "Vent arrière": "Running (dead downwind)", "Cape": "Hove-to",
        "N/A": "Not applicable (engine, bare poles)"}),
}

# Type d'escale : traduit dans la case même (demande de l'utilisateur,
# 02/12/2026) ; « Port » et « Marina » se lisent dans les deux langues.
TYPES_ESCALE = {"Mouillage": "At anchor", "Bouée": "Buoy"}

CONVENTIONS = (
    "Heures : heure locale du bord. Positions : degrés et minutes décimales (WGS 84). "
    "Vent apparent (AWS/AWA) et réel (TWS/TWA) : vitesse en nœuds, angle par rapport à l'étrave, "
    "négatif à bâbord. Cap : compas, magnétique. COG : route fond, vraie. SOG : vitesse fond ; "
    "STW : vitesse surface. Prof. : profondeur sous la surface. Mesures relevées sur les instruments "
    "du bord (SignalK) au moment de la ligne, sauf saisie manuelle."
)
# Espaces insécables avant les deux-points et dans les termes de deux mots :
# « COG : » restait en bout de ligne, « route fond » à la suivante.
for _terme in ("route fond", "vitesse fond", "vitesse surface", "heure locale", "par rapport"):
    CONVENTIONS = CONVENTIONS.replace(_terme, _terme.replace(" ", "\u00a0"))
CONVENTIONS = CONVENTIONS.replace(" : ", "\u00a0: ")
CONVENTIONS_EN = (
    "Dates: day/month/year. Times: ship's local time. Positions: degrees and decimal minutes (WGS 84). "
    "Apparent (AWS/AWA) and true (TWS/TWA) wind: speed in knots, angle off the bow, negative to port. "
    "Cap (heading): compass, magnetic. COG: course over ground, true. SOG: speed over ground; "
    "STW: speed through the water. Prof. (depth): depth below the surface. Readings taken from the "
    "ship's instruments (SignalK) at the time of the entry, unless entered by hand. "
    "Loch: log (distance run); Trip: distance run since the start of the leg. Decimal comma."
)


class _Langue:
    """Le français, avec l'anglais en italique gris. Garde aussi les termes des
    listes fermées rencontrés, pour le lexique."""

    def __init__(self):
        self.vus = {cle: set() for cle in VOCABULAIRE}

    def t(self, fr, en):
        """Sur une ligne : « Équipage / Crew »."""
        if fr == en:
            return fr
        return f"{fr} <font color='#6b7b8c'>/ <i>{en}</i></font>"

    def b(self, fr, en):
        """Sur deux lignes : le français, l'anglais dessous."""
        if fr == en:
            return fr
        return f"{fr}<br/><font color='#6b7b8c'><i>{en}</i></font>"

    def mot(self, cle, valeur):
        """Une valeur de liste fermée : écrite telle quelle, notée pour le lexique."""
        if valeur:
            self.vus[cle].add(valeur)
        return valeur


class _Html(str):
    """Du balisage déjà prêt (une valeur et sa traduction) : _t le laisse tel quel."""


def _t(texte):
    """Texte saisi → texte sûr pour un Paragraph (balisage reportlab échappé),
    les retours à la ligne gardés, jamais plus d'une ligne vide d'affilée."""
    if isinstance(texte, _Html):
        return texte
    if texte is None or texte == "":
        return ""
    texte = re.sub(r"\n\s*\n(\s*\n)+", "\n\n", str(texte).replace("\r\n", "\n").strip())
    return escape(texte).replace("\n", "<br/>")


def _p(texte, style="texte"):
    return Paragraph(texte if texte not in (None, "") else TIRET, S[style])


def _num(valeur, decimales=1, unite=""):
    """12.4 → « 12,4 kn » ; vide → None (la case affichera le tiret)."""
    if valeur is None or valeur == "":
        return None
    try:
        txt = f"{float(valeur):.{decimales}f}".replace(".", ",")
    except (TypeError, ValueError):
        return str(valeur)
    return f"{txt} {unite}".strip()


def _deux(haut, bas):
    """Deux valeurs l'une sous l'autre dans une case, comme le tableau de la
    page route (AWS sur AWA, SOG sur STW…)."""
    return f"{_t(haut) or TIRET}<br/>{_t(bas) or TIRET}"


def _heure(ts):
    return str(ts)[11:16] if ts and len(str(ts)) >= 16 else TIRET


def _date_heure(ts, f):
    if not ts:
        return TIRET
    s = str(ts).replace("T", " ")
    return f"{f['datefr'](s)} {s[11:16]}".strip()


JOURS_COURTS_FR = ["lun.", "mar.", "mer.", "jeu.", "ven.", "sam.", "dim."]
JOURS_COURTS_EN = ["Mon.", "Tue.", "Wed.", "Thu.", "Fri.", "Sat.", "Sun."]
MONTHS_EN = ["January", "February", "March", "April", "May", "June", "July", "August",
             "September", "October", "November", "December"]


def _date_en(iso):
    """2026-07-04 → « July 4, 2026 » : le mois en lettres, parce qu'un lecteur
    américain lirait 04/07/2026 comme le 7 avril."""
    try:
        a, m, j = (int(x) for x in str(iso)[:10].split("-"))
        return f"{MONTHS_EN[m - 1]} {j}, {a}"
    except (ValueError, IndexError):
        return str(iso)


def _trajet_explicite(depart, arrivee):
    """Le trajet dit en toutes lettres, : (« de Rodi
    Garganico à Muggia », « from Rodi Garganico to Muggia ») — un tiret ne dit
    pas le sens à un lecteur étranger. ('', '') sans lieu."""
    if depart and arrivee:
        return f"de {depart} à {arrivee}", f"from {depart} to {arrivee}"
    if depart:
        return f"départ de {depart}", f"from {depart}"
    if arrivee:
        return f"arrivée à {arrivee}", f"to {arrivee}"
    return "", ""


def _petites_capitales(texte, taille, rapport=0.76):
    """« Bebe Samba » → BEBE SAMBA en petites capitales : l'initiale de chaque
    mot à la taille du texte, le reste en majuscules réduites. La police n'a
    pas de petites capitales : on les imite par la taille (balisage Paragraph)."""
    petite = round(taille * rapport, 1)
    mots = []
    for mot in str(texte).split(" "):
        if not mot:
            continue
        mots.append(escape(mot[0].upper())
                    + (f"<font size='{petite}'>{escape(mot[1:].upper())}</font>" if mot[1:] else ""))
    return " ".join(mots)


class _Pages(rl_canvas.Canvas):
    """Canvas qui attend la fin du document pour écrire « page n / N » et le
    pied de page sur chacune."""

    def __init__(self, *args, pied=("", ""), **kwargs):
        super().__init__(*args, **kwargs)
        self._pied = pied
        self._pages = []

    def showPage(self):
        self._pages.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        total = len(self._pages)
        for etat in self._pages:
            self.__dict__.update(etat)
            self._dessiner_pied(total)
            super().showPage()
        super().save()

    def _dessiner_pied(self, total):
        # Deux lignes : en portrait, « Publié par … / Issued on … » centré
        # chevauchait le nom du navire à gauche.
        gauche, dessous = self._pied
        y = MARGE - 7 * mm
        self.setStrokeColor(FILET)
        self.setLineWidth(0.5)
        self.line(MARGE, y + 17, PAGE[0] - MARGE, y + 17)
        self.setFont(SANS, 7)
        self.setFillColor(GRIS)
        self.drawString(MARGE, y + 8, gauche)
        self.drawRightString(PAGE[0] - MARGE, y + 8, f"Page {self._pageNumber} / {total}")
        self.drawString(MARGE, y, dessous)


def _grille_libelles(paires, largeur_libelle, lg):
    """Fiche « libellé … valeur », sans les lignes vides, chacune sur une ligne
    (demande de l'utilisateur, 02/12/2026) : « Nom du navire » en noir,
    « / Vessel name: » en gris italique, la valeur en gras noir."""
    def libelle(fr, en):
        if fr == en:   # MMSI : le même mot dans les deux langues, écrit une fois
            return f"{fr}:"
        return f"{fr} <font color='#6b7b8c'><i>/ {en}:</i></font>"
    lignes = [[_p(libelle(*lib), "fiche"), _p(f"<b>{_t(val)}</b>", "fiche")]
              for lib, val in paires if val not in (None, "")]
    if not lignes:
        return _p(lg.t("Non renseigné.", "Not provided."), "gris")
    t = Table(lignes, colWidths=[largeur_libelle, None], hAlign="LEFT")
    t.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 1),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
    ]))
    return t


def _style_tableau(nb_lignes, serre=3):
    style = [
        ("BACKGROUND", (0, 0), (-1, 0), FOND_TITRE),
        ("LINEBELOW", (0, 0), (-1, 0), 0.6, BLEU),
        ("LINEBELOW", (0, 1), (-1, -1), 0.3, FILET),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), serre),
        ("RIGHTPADDING", (0, 0), (-1, -1), serre),
        ("TOPPADDING", (0, 0), (-1, -1), 2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
    ]
    for i in range(2, nb_lignes, 2):
        style.append(("BACKGROUND", (0, i), (-1, i), FOND_ALTERNE))
    return TableStyle(style)


def _tableau(entetes, lignes, largeurs, lg):
    """Tableau à en-tête répété sur chaque page, lignes alternées. Les
    en-têtes sont des paires (fr, en)."""
    donnees = [[Paragraph(lg.b(*e), S["entete_col"]) for e in entetes]] + lignes
    t = Table(donnees, colWidths=largeurs, repeatRows=1, hAlign="LEFT")
    t.setStyle(_style_tableau(len(donnees)))
    return t


def _recap(lignes, lg, largeurs=(88, 80, 80, 52)):
    """Récapitulatif : départ, arrivée, différence — comme sur l'écran. Le
    libellé de chaque ligne est une paire (fr, en). Colonnes serrées et
    dernière sans titre (demande de l'utilisateur, 03/12/2026)."""
    entetes = [("", ""), ("Départ", "Departure"), ("Arrivée", "Arrival"), ("", "")]
    corps = [[_p(lg.b(*lib), "petit_gras")] + [_p(_t(v), "petit") for v in vals] for lib, *vals in lignes]
    return _tableau(entetes, corps, list(largeurs), lg)


def _section_navire(d, f, lg):
    ship = d["ship"] or {}
    identite = [
        (("Nom du navire", "Vessel name"), ship.get("name")),
        (("Port d'attache", "Port of registry"), ship.get("home_port")),
        (("Pavillon", "Flag"), _en_anglais(ship.get("flag"), PAYS_EN)),
        (("Immatriculation", "Registration number"), ship.get("registration")),
        (("Registre", "Registry"), ship.get("registry")),
        (("MMSI", "MMSI"), ship.get("mmsi")),
        (("Indicatif", "Call sign"), ship.get("call_sign")),
        (("Longueur hors-tout", "Length overall"), _num(ship.get("loa"), 2, "m")),
        (("Tirant d'eau", "Draught"), _num(ship.get("draft"), 2, "m")),
    ]
    # Pièges de nommage : engine_brand / engine_model / engine_serial sont la
    # marque, le modèle et le n° de série du BATEAU (carte « Caractéristiques »
    # de la fiche), pas du moteur. Du moteur, seule la puissance.
    identite += [
        (("Marque", "Make"), ship.get("engine_brand")),
        (("Modèle", "Model"), ship.get("engine_model")),
        # Le n° de série est le HIN (confirmé par l'utilisateur, 02/12/2026).
        (("N° de série (HIN)", "Hull identification number"), ship.get("engine_serial")),
        (("Puissance moteur", "Engine power"),
         f"{_num(ship['engine_power'], 0, 'cv')} / hp" if ship.get("engine_power") else None),
    ]
    # Colonne de droite : chaque propriétaire avec ses coordonnées (l'adresse
    # seulement si l'exportateur peut la voir, décidé par main.py), puis
    # l'assurance. Un petit blanc entre deux blocs.
    droite = []
    for o in d["owners"]:
        droite += [_grille_libelles([
            (("Propriétaire", "Owner"), o["name"]),
            (("Adresse", "Address"), o.get("address")),
            (("E-mail", "Email"), o.get("email")),
            (("Téléphone", "Phone"), o.get("phone")),
        ], LIBELLE_FICHE, lg), Spacer(1, 6)]
    assurance = [
        (("Compagnie d'assurance", "Insurer"), ship.get("insurance_company")),
        (("N° de police", "Policy number"), ship.get("insurance_policy")),
        (("Date d'effet", "Effective date"),
         f["datefr"](ship["insurance_start"]) if ship.get("insurance_start") else None),
        (("Date de fin", "Expiry date"),
         f["datefr"](ship["insurance_end"]) if ship.get("insurance_end") else None),
    ]
    # En portrait, une seule colonne : l'identité, puis les propriétaires et
    # l'assurance (côte à côte en paysage, les libellés n'y tenaient plus).
    droite.append(_grille_libelles(assurance, LIBELLE_FICHE, lg))
    return [Paragraph(lg.t("Navire", "Vessel"), S["h2"]),
            _grille_libelles(identite, LIBELLE_FICHE, lg), Spacer(1, 6), *droite]


def _section_equipage(d, f, lg):
    out = [Paragraph(lg.t("Équipage", "Crew"), S["h2"])]
    if not d["crew"]:
        return out + [_p(lg.t("Aucun équipier enregistré sur cette croisière.",
                              "No crew recorded for this cruise."), "gris")]
    lignes = []
    for m in d["crew"]:
        nom = " ".join(x for x in (m.get("first_name"), m.get("last_name")) if x)
        if m.get("role") == "skipper":
            role = "Skipper"
        else:
            role = lg.t(_t(f["equipier"](m.get("gender")).capitalize()), "Crew")
        lignes.append([_p(_t(nom), "petit_gras"), _p(role, "petit"),
                       _p(f["datefr"](m["embark_date"]) if m.get("embark_date") else "", "petit"),
                       _p(f["datefr"](m["disembark_date"]) if m.get("disembark_date") else "", "petit")])
    return out + [_tableau([("Nom", "Name"), ("Fonction à bord", "Role on board"),
                            ("Embarquement", "Boarding"), ("Débarquement", "Disembarking")],
                           lignes, [LARGEUR - 337, 137, 100, 100], lg)]


def _section_escales(d, f, lg):
    """Escales, colonnes voulues par l'utilisateur (02/12/2026) : le lieu sous
    l'intitulé « Lieu / Place », le type (traduit s'il le faut), l'arrivée et
    le départ — ni numéro de route, ni durée, ni position."""
    out = [Paragraph(lg.t("Escales", "Ports of call"), S["h2"])]
    if not d["stopovers"]:
        return out + [_p(lg.t("Aucune escale enregistrée.", "No port of call recorded."), "gris")]
    lignes = []
    for s in d["stopovers"]:
        lieu = " – ".join(x for x in (s.get("locality"), s.get("name")) if x)
        genre = s.get("type")
        genre = lg.t(_t(genre), TYPES_ESCALE[genre]) if genre in TYPES_ESCALE else _t(genre)
        lignes.append([_p(_t(lieu), "petit_gras"), _p(genre, "petit"),
                       _p(f["datefr"](s["arrival_date"]) if s.get("arrival_date") else "", "petit"),
                       _p(f["datefr"](s["departure_date"]) if s.get("departure_date") else "", "petit")])
    return out + [_tableau([("Lieu", "Place"), ("Type", "Type"), ("Arrivée", "Arrival"),
                            ("Départ", "Departure")],
                           lignes, [LARGEUR - 300, 120, 90, 90], lg)]


def _section_conventions(lg):
    # Le français en noir, l'anglais en gris italique, comme partout ailleurs.
    return [Paragraph("Conventions", S["h2"]), _p(_t(CONVENTIONS), "petit"),
            Spacer(1, 3), Paragraph(f"<i>{_t(CONVENTIONS_EN)}</i>", S["gris"])]


def _section_lexique(lg):
    """Lexique / Glossary : toutes les valeurs des listes de l'app (mer,
    visibilité, voiles, allure — LINE_CHOICES de main.py), pas seulement celles
    de la croisière, avec leur traduction (demande de l'utilisateur,
    02/12/2026). Deux colonnes de deux rubriques, pour que le lexique tienne
    sur une page ; il ne se coupe pas. Une valeur employée dans
    le document mais absente des listes (reprise de FileMaker) s'ajoute à la
    fin de sa rubrique."""
    ecart = 14
    largeur = (LARGEUR - ecart) / 2
    rubriques = {}
    for cle, ((rub_fr, rub_en), traductions) in VOCABULAIRE.items():
        termes = list(traductions) + sorted(v for v in lg.vus[cle] if v not in traductions)
        lignes = [[Paragraph(lg.t(rub_fr, rub_en), S["petit_gras"]), ""]]
        lignes += [[_p(_t(t), "petit"),
                    _p(f"<font color='#6b7b8c'><i>{_t(traductions.get(t, TIRET))}</i></font>", "petit")]
                   for t in termes]
        mini = Table(lignes, colWidths=[largeur * 0.42, largeur * 0.58], hAlign="LEFT")
        style = [
            ("SPAN", (0, 0), (-1, 0)),
            ("BACKGROUND", (0, 0), (-1, 0), FOND_TITRE),
            ("LINEBELOW", (0, 0), (-1, 0), 0.6, BLEU),
            ("LINEBELOW", (0, 1), (-1, -1), 0.3, FILET),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 3),
            ("RIGHTPADDING", (0, 0), (-1, -1), 3),
            ("TOPPADDING", (0, 0), (-1, -1), 2),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
        ]
        style += [("BACKGROUND", (0, k), (-1, k), FOND_ALTERNE) for k in range(2, len(lignes), 2)]
        mini.setStyle(TableStyle(style))
        rubriques[cle] = mini
    # En portrait, deux colonnes de deux rubriques, appariées pour être de
    # même hauteur : mer et allure (9 + 9 termes), voiles et visibilité (13 + 4).
    colonnes = [[rubriques["sea_state"], Spacer(1, 8), rubriques["points_of_sail"]],
                [rubriques["sails"], Spacer(1, 8), rubriques["visibility"]]]
    cadre = Table([colonnes], colWidths=[largeur + ecart, largeur], hAlign="LEFT")
    cadre.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"),
                               ("LEFTPADDING", (0, 0), (-1, -1), 0),
                               ("RIGHTPADDING", (0, 0), (-1, -1), ecart),
                               ("RIGHTPADDING", (-1, 0), (-1, 0), 0)]))
    return [KeepTogether([Paragraph(lg.t("Lexique", "Glossary"), S["h2"]), cadre])]


def _tableau_jour(entetes, entrees, largeurs, lg):
    """Les lignes d'un jour : chacune sur une rangée, ses notes (s'il y en a)
    sur la rangée suivante, de la colonne AWS à la colonne GPS, encadrées. Le fond
    alterne par ligne du journal, notes comprises."""
    donnees = [[Paragraph(lg.b(*e), S["entete_col"]) for e in entetes]]
    style = [
        ("BACKGROUND", (0, 0), (-1, 0), FOND_TITRE),
        ("LINEBELOW", (0, 0), (-1, 0), 0.6, BLEU),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 2.5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 2.5),
        ("TOPPADDING", (0, 0), (-1, -1), 2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
    ]
    for k, (cases, notes) in enumerate(entrees):
        debut = len(donnees)
        donnees.append(cases)
        if notes:
            # Mise en évidence (les notes se perdaient dans le tableau,
            # 03/12/2026) : en italique, du corps des mesures, dans un cadre
            # noir de la colonne AWS à la colonne GPS (choix de l'utilisateur,
            # après un filet bleu, un intitulé « Note : » et toute la largeur).
            donnees.append([""] + [_p(f"<i>{notes}</i>", "petit")] + [""] * (len(entetes) - 2))
            style += [("SPAN", (1, debut + 1), (-2, debut + 1)),
                      ("BOX", (1, debut + 1), (-2, debut + 1), 0.6, colors.black),
                      ("LEFTPADDING", (1, debut + 1), (1, debut + 1), 5),
                      ("TOPPADDING", (1, debut + 1), (1, debut + 1), 3),
                      ("BOTTOMPADDING", (1, debut + 1), (1, debut + 1), 3)]
        fin = len(donnees) - 1
        style.append(("LINEBELOW", (0, fin), (-1, fin), 0.3, FILET))
        if k % 2:
            style.append(("BACKGROUND", (0, debut), (-1, fin), FOND_ALTERNE))
    t = Table(donnees, colWidths=largeurs, repeatRows=1, hAlign="LEFT")
    t.setStyle(TableStyle(style))
    return t


def _route(rt, f, lg):
    """Une route : titre, récapitulatif, tableau des lignes, Notes."""
    out = [CondPageBreak(60 * mm)]
    # « mer. 08/07/2026 — de Split à Sibenik », et dessous, en gris :
    # « Wed. July 8, 2026 — from Split to Sibenik » (demande de l'utilisateur,
    # 02/12/2026, à la place de « Route 04 »). Le jour du départ de la route, à
    # défaut de sa première ligne ; sans date du tout, « Route 04 / Leg 04 ».
    lines = rt["lines"]
    depart = str(rt.get("start_time") or (lines[0].get("timestamp") if lines else "") or "")[:10]
    numero = f" {rt['number']:02d}" if isinstance(rt.get("number"), int) else ""
    try:
        jour_semaine = date.fromisoformat(depart).weekday()
        quand_fr = f"{JOURS_COURTS_FR[jour_semaine]} {f['datefr'](depart)}"
        quand_en = f"{JOURS_COURTS_EN[jour_semaine]} {_date_en(depart)}"
    except ValueError:
        quand_fr, quand_en = f"Route{numero}", f"Leg{numero}"
    fr, en = _trajet_explicite(rt.get("departure_location"), rt.get("destination_location"))
    titre = quand_fr + (f" — {_t(fr)}" if fr else "")
    titre += (f"<br/><font size='10' color='#6b7b8c'><i>{quand_en}"
              + (f" — {_t(en)}" if en else "") + "</i></font>")
    entete = [Paragraph(titre, S["h_route"])]
    if rt.get("name"):
        entete.append(_p(_t(rt["name"]), "gris"))

    lochs = [ln["log"] for ln in lines if ln.get("log") is not None]
    distance = max(lochs) - min(lochs) if len(lochs) > 1 else None
    duree_min = rt.get("duration_min")
    heures = (rt["motor_hours_end"] - rt["motor_hours_start"]
              if rt.get("motor_hours_end") is not None and rt.get("motor_hours_start") is not None else None)
    recap = [
        (("Date et heure", "Date and time"), _date_heure(rt.get("start_time"), f),
         _date_heure(rt.get("end_time"), f),
         f"{duree_min // 60:02d}h{duree_min % 60:02d}" if duree_min is not None else None),   # 07h37
        (("Loch", "Log"), _num(min(lochs), 1, "NM") if lochs else None,
         _num(max(lochs), 1, "NM") if len(lochs) > 1 else None,
         _num(distance, 1, "NM")),
        (("Heures moteur", "Engine hours"), _num(rt.get("motor_hours_start"), 1, "h"),
         _num(rt.get("motor_hours_end"), 1, "h"), _num(heures, 1, "h")),
        (("Vitesse moyenne", "Average speed"), None, None,
         _num(distance * 60 / duree_min, 1, "kn") if distance is not None and duree_min else None),
    ]
    entete += [Spacer(1, 4), _recap(recap, lg), Spacer(1, 6)]

    if not lines:
        out.append(KeepTogether(entete + [_p(lg.t("Aucune ligne de bord enregistrée.", "No log entries."), "gris")]))
    else:
        # Un tableau par jour, chacun d'un seul tenant : un jour commencé sur
        # une page ne finit pas sur la suivante (demande de l'utilisateur,
        # 03/12/2026) — sauf s'il est plus long qu'une page, où il se coupe,
        # titres de colonnes répétés. Le premier jour reste avec le titre et le
        # récapitulatif de la route.
        # La date est dans le titre : la colonne ne donne que l'heure, sauf
        # sur la première ligne d'un autre jour que le départ (route de nuit),
        # où la date revient, sans quoi l'heure serait ambiguë.
        # En portrait, les notes d'une ligne passent dessous, sur toute la
        # largeur, au lieu d'une dernière colonne.
        entetes = [("Heure", "Time"), ("AWS<br/>AWA", "AWS<br/>AWA"),
                   ("TWS<br/>TWA", "TWS<br/>TWA"), ("Mer<br/>Visibilité", "Sea<br/>Visibility"),
                   ("T° mer<br/>Pression", "Sea temp.<br/>Pressure"), ("SOG<br/>STW", "SOG<br/>STW"),
                   ("Cap<br/>COG", "Heading<br/>COG"), ("Voiles<br/>Allure", "Sails<br/>Point of sail"),
                   ("Loch<br/>Trip", "Log<br/>Trip"), ("Prof.", "Depth"), ("GPS", "GPS"),
                   ("Position<br/>observée", "Observed<br/>position")]
        largeurs = [38, 35, 35, 50, 44, 34, 38, 62, 44, 28, 66, None]
        jours, jour = [], depart or None
        for ln in lines:
            ts = str(ln.get("timestamp") or "").replace("T", " ")
            quand = _heure(ts)
            if not jours or (ts[:10] and ts[:10] != jour):
                if ts[:10] and ts[:10] != jour:
                    jour = ts[:10]
                    quand = f"<b>{f['datefr'](ts[:10])}</b><br/>{quand}"
                jours.append([])
            pos = (f"{f['lat'](ln['position_lat'])}<br/>{f['lon'](ln['position_lon'])}"
                   if ln.get("position_lat") is not None and ln.get("position_lon") is not None else TIRET)
            prof = _num(ln.get("depth"), 1, "m")
            jours[-1].append(([
                _p(quand, "petit"),
                _p(_deux(_num(ln.get("aws"), 1, "kn"), f["deg"](ln.get("awa")) if ln.get("awa") is not None else None), "petit"),
                _p(_deux(_num(ln.get("tws"), 1, "kn"), f["deg"](ln.get("twa")) if ln.get("twa") is not None else None), "petit"),
                _p(_deux(lg.mot("sea_state", ln.get("sea_state")), lg.mot("visibility", ln.get("visibility"))), "petit"),
                _p(_deux(_num(ln.get("water_temp"), 1, "°C"),
                         f["hpa"](ln.get("pressure")) if ln.get("pressure") is not None else None), "petit"),
                _p(_deux(_num(ln.get("sog"), 1, "kn"), _num(ln.get("stw"), 1, "kn")), "petit"),
                _p(_deux(f["deg"](ln.get("heading")) if ln.get("heading") is not None else None,
                         f["deg"](ln.get("cog")) if ln.get("cog") is not None else None), "petit"),
                _p(_deux(lg.mot("sails", ln.get("sails")), lg.mot("points_of_sail", ln.get("points_of_sail"))), "petit"),
                _p(_deux(_num(ln.get("log"), 1, "NM"), _num(ln.get("trip"), 1, "NM")), "petit"),
                _p(_t(prof) or TIRET, "petit"),
                _p(pos, "petit"),
                _p(_t(ln.get("visual_pos")) or TIRET, "petit"),
            ], _t(ln.get("notes"))))
        for k, entrees in enumerate(jours):
            t = _tableau_jour(entetes, entrees, largeurs, lg)
            out.append(KeepTogether(entete + [t]) if k == 0 else KeepTogether([Spacer(1, 4), t]))

    if rt.get("notes"):
        out += [Spacer(1, 6), Paragraph("Notes", ParagraphStyle("notes_titre", parent=S["petit_gras"], keepWithNext=1)),
                _p(_t(rt["notes"]), "texte")]
    out.append(Spacer(1, 12))
    return out


def _signature(d, lg, objet=("du présent journal de bord", "this logbook")):
    """Fin du document : « Certifié conforme », lieu, date et case de signature
    du skipper de la croisière. Sans skipper désigné, le nom reste à écrire."""
    skipper = next((m for m in d["crew"] if m.get("role") == "skipper"), None)
    if skipper:
        nom = f"<b>{_t(' '.join(x for x in (skipper.get('first_name'), skipper.get('last_name')) if x))}</b>"
        accord = {"Homme": "soussigné", "Femme": "soussignée"}.get(skipper.get("gender"), "soussigné·e")
    else:
        nom, accord = "……………………………………………", "soussigné·e"
    phrases = [_p(f"Je {accord} {nom}, skipper de la croisière, certifie l'exactitude "
                  f"{objet[0]}.", "valeur"),
               Paragraph(f"<i>I, the undersigned {nom}, skipper of this cruise, certify that "
                         f"{objet[1]} is accurate.</i>", S["gris"])]
    pointilles = "……………………………………"
    # Lieu et date proposés par la page croisière, corrigés au besoin
    # (03/12/2026) ; vides, les pointillés à remplir à la main.
    lieu = f"<b>{_t(d['fait_a'])}</b>" if d.get("fait_a") else pointilles
    if d.get("fait_le"):
        jour = date.fromisoformat(d["fait_le"])
        le = (f"<b>{jour:%d/%m/%Y}</b> <font color='#6b7b8c'><i>({_date_en(d['fait_le'])})</i></font>")
    else:
        le = pointilles
    cases = Table(
        [[_p(f"{lg.t('Fait à', 'Place')} {lieu}", "valeur"),
          _p(f"{lg.t('le', 'Date')} {le}", "valeur"),
          _p(lg.t("Signature du skipper", "Skipper's signature"), "libelle")],
         ["", "", ""]],
        colWidths=[185, 185, LARGEUR - 370], rowHeights=[None, 22 * mm], hAlign="LEFT",
    )
    cases.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("BOX", (2, 1), (2, 1), 0.6, GRIS),
        ("TOPPADDING", (0, 0), (-1, 0), 0),
        ("BOTTOMPADDING", (0, 0), (-1, 0), 4),
    ]))
    return [KeepTogether([Paragraph(lg.t("Certifié conforme", "Certified true and accurate"), S["h2"]),
                          *phrases, Spacer(1, 10), cases])]


def construire(d, f) -> bytes:
    """d : ship, owners, cruise, recap, crew, stopovers, routes (chacune avec
    ses lines), edite (datetime), publie_par (nom de qui exporte, ou None). f : les filtres d'affichage de main.py
    (datefr, lat, lon, deg, hpa, equipier)."""
    lg = _Langue()
    c = d["cruise"]
    ship_name = (d["ship"] or {}).get("name") or "Navire"
    nom = c.get("name") or "Croisière"
    edite = d["edite"]
    pied = (f"{ship_name} — Journal de bord / Logbook — {nom}",
            # Pied voulu par l'utilisateur (02/12/2026) : qui a publié, et la
            # date anglaise en lettres (December 2, 2026) : 12/02 se lirait
            # 12 février, les conventions annonçant jour/mois/année.
            f"Publié {('par ' + d['publie_par'] + ' ') if d.get('publie_par') else ''}"
            f"le {edite:%d/%m/%Y à %H:%M} / Issued on {_date_en(edite.date().isoformat())} {edite:%H:%M}")
    titre = "Journal de bord / Logbook"

    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf, pagesize=PAGE, leftMargin=MARGE, rightMargin=MARGE,
        topMargin=MARGE, bottomMargin=MARGE + 4 * mm,
        title=f"{titre} — {ship_name} — {nom}", author=ship_name,
        subject=titre, creator="NautiBook",
    )
    # Bloc centré, à la demande de l'utilisateur (02/12/2026) :
    #   S/V Bebe Samba                       (plus grand)
    #   Journal de bord / Logbook
    #   Croisière Croatie 2026 – du … au … · de Rodi Garganico à Muggia
    #   Cruise Croatie 2026 – from July 4, 2026 to July 21, 2026, from … to …
    # Trajet et dates en toutes lettres : un tiret ne dit pas le sens à un
    # lecteur étranger, et 04/07 se lit 7 avril aux États-Unis.
    histoire = _entete(d, f, lg, ("Journal de bord", "Logbook"), avec_distance=True)
    histoire += _section_navire(d, f, lg)
    histoire += _section_equipage(d, f, lg)
    histoire += _section_escales(d, f, lg)
    # Les routes d'abord mises en page : elles notent les termes du lexique,
    # qui se place avant elles, sous les conventions.
    routes = []
    for rt in d["routes"]:
        routes += _route(rt, f, lg)
    histoire += _section_conventions(lg)
    histoire += _section_lexique(lg)

    histoire.append(Spacer(1, 10))
    if not d["routes"]:
        histoire.append(_p(lg.t("Aucune route enregistrée sur cette croisière.",
                                "No leg recorded for this cruise."), "gris"))
    histoire += routes
    histoire += _signature(d, lg)

    doc.build(histoire, canvasmaker=lambda *a, **k: _Pages(*a, pied=pied, **k))
    return buf.getvalue()


def _entete(d, f, lg, titre, avec_distance=False):
    """L'en-tête centré de la première page, commun au journal et à la liste
    d'équipage : « S/V » et le nom, le titre (fr, en), la croisière."""
    c = d["cruise"]
    ship_name = (d["ship"] or {}).get("name") or "Navire"
    nom = c.get("name") or "Croisière"
    debut, fin = c.get("start_time"), c.get("end_time")
    dates_fr = dates_en = ""
    if debut and fin:
        dates_fr = f"du {f['datefr'](debut)} au {f['datefr'](fin)}"
        dates_en = f"from {_date_en(debut)} to {_date_en(fin)}"
    elif debut:
        dates_fr, dates_en = f"depuis le {f['datefr'](debut)}", f"since {_date_en(debut)}"
    lieux_fr, lieux_en = _trajet_explicite(c.get("from_location"), c.get("to_location"))
    # La distance parcourue (loch des lignes) : tout ce qui reste du
    # récapitulatif de la croisière, retiré du PDF (02/12/2026).
    distance = _num(d["recap"].get("distance"), 1, "NM") if avec_distance else None
    fr = f"Croisière <b>{_t(nom)}</b>" + (f" – {_t(dates_fr)}" if dates_fr else "") \
        + (f" · {_t(lieux_fr)}" if lieux_fr else "") \
        + (f" ({distance})" if distance else "")
    en = f"Cruise <b>{_t(nom)}</b>" + (f" – {_t(dates_en)}" if dates_en else "") \
        + (f", {_t(lieux_en)}" if lieux_en else "") \
        + (f" ({distance})" if distance else "")
    return [
        # Le nom en petites capitales (demande de l'utilisateur), « S/V » tel quel.
        Paragraph(f"S/V {_petites_capitales(ship_name, S['navire_centre'].fontSize)}", S["navire_centre"]),
        Paragraph(lg.t(*titre), S["titre_centre"]),
        Spacer(1, 6),
        Paragraph(fr, S["sous_titre_centre"]),
        Paragraph(f"<font color='#6b7b8c'><i>{en}</i></font>", S["sous_titre_centre"]),
        Spacer(1, 10),
    ]


# ── Liste d'équipage ──
# Pour les capitaineries et les douanes (03/12/2026) : une page, bilingue
# comme le journal, avec l'identité de chacun — que le journal ne donne pas,
# lui qui circule plus largement. main.py ne la sert qu'avec identite.voir.

# Pavillon et nationalité traduits d'office en anglais (demande de
# l'utilisateur, 03/12/2026) : le pavillon par le nom anglais du pays
# (« Belge / Belgium »), la nationalité par l'adjectif (« Belge / Belgian »).
# Le port d'attache, jamais : il s'écrit comme sur l'acte d'enregistrement.
# Ce sont des textes libres : des tables écrites ici, rien en ligne (pas
# d'internet en mer). Une valeur absente des tables reste telle quelle ; la
# comparaison ignore casse et accents.
# (pays, nationalité au masculin, country, nationality)
PAYS_NATIONALITES = [
    ("Afrique du Sud", "Sud-Africain", "South Africa", "South African"),
    ("Albanie", "Albanais", "Albania", "Albanian"),
    ("Algérie", "Algérien", "Algeria", "Algerian"),
    ("Allemagne", "Allemand", "Germany", "German"),
    ("Argentine", "Argentin", "Argentina", "Argentine"),
    ("Australie", "Australien", "Australia", "Australian"),
    ("Autriche", "Autrichien", "Austria", "Austrian"),
    ("Belgique", "Belge", "Belgium", "Belgian"),
    ("Bosnie-Herzégovine", "Bosnien", "Bosnia and Herzegovina", "Bosnian"),
    ("Brésil", "Brésilien", "Brazil", "Brazilian"),
    ("Bulgarie", "Bulgare", "Bulgaria", "Bulgarian"),
    ("Canada", "Canadien", "Canada", "Canadian"),
    ("Chine", "Chinois", "China", "Chinese"),
    ("Chypre", "Chypriote", "Cyprus", "Cypriot"),
    ("Croatie", "Croate", "Croatia", "Croatian"),
    ("Danemark", "Danois", "Denmark", "Danish"),
    ("Égypte", "Égyptien", "Egypt", "Egyptian"),
    ("Espagne", "Espagnol", "Spain", "Spanish"),
    ("Estonie", "Estonien", "Estonia", "Estonian"),
    ("États-Unis", "Américain", "United States", "American"),
    ("Finlande", "Finlandais", "Finland", "Finnish"),
    ("France", "Français", "France", "French"),
    ("Grèce", "Grec", "Greece", "Greek"),
    ("Hongrie", "Hongrois", "Hungary", "Hungarian"),
    ("Inde", "Indien", "India", "Indian"),
    ("Irlande", "Irlandais", "Ireland", "Irish"),
    ("Islande", "Islandais", "Iceland", "Icelandic"),
    ("Israël", "Israélien", "Israel", "Israeli"),
    ("Italie", "Italien", "Italy", "Italian"),
    ("Japon", "Japonais", "Japan", "Japanese"),
    ("Lettonie", "Letton", "Latvia", "Latvian"),
    ("Liban", "Libanais", "Lebanon", "Lebanese"),
    ("Lituanie", "Lituanien", "Lithuania", "Lithuanian"),
    ("Luxembourg", "Luxembourgeois", "Luxembourg", "Luxembourgish"),
    ("Macédoine du Nord", "Macédonien", "North Macedonia", "Macedonian"),
    ("Malte", "Maltais", "Malta", "Maltese"),
    ("Maroc", "Marocain", "Morocco", "Moroccan"),
    ("Mexique", "Mexicain", "Mexico", "Mexican"),
    ("Monaco", "Monégasque", "Monaco", "Monegasque"),
    ("Monténégro", "Monténégrin", "Montenegro", "Montenegrin"),
    ("Norvège", "Norvégien", "Norway", "Norwegian"),
    ("Nouvelle-Zélande", "Néo-Zélandais", "New Zealand", "New Zealander"),
    ("Pays-Bas", "Néerlandais", "Netherlands", "Dutch"),
    ("Pologne", "Polonais", "Poland", "Polish"),
    ("Portugal", "Portugais", "Portugal", "Portuguese"),
    ("République tchèque", "Tchèque", "Czech Republic", "Czech"),
    ("Roumanie", "Roumain", "Romania", "Romanian"),
    ("Royaume-Uni", "Britannique", "United Kingdom", "British"),
    ("Russie", "Russe", "Russia", "Russian"),
    ("Serbie", "Serbe", "Serbia", "Serbian"),
    ("Slovaquie", "Slovaque", "Slovakia", "Slovak"),
    ("Slovénie", "Slovène", "Slovenia", "Slovenian"),
    ("Suède", "Suédois", "Sweden", "Swedish"),
    ("Suisse", "Suisse", "Switzerland", "Swiss"),
    ("Tunisie", "Tunisien", "Tunisia", "Tunisian"),
    ("Turquie", "Turc", "Turkey", "Turkish"),
    ("Ukraine", "Ukrainien", "Ukraine", "Ukrainian"),
]
# Nationalités sans pays à elles dans la liste (le pavillon est britannique).
AUTRES_NATIONALITES = [("Anglais", "United Kingdom", "English"), ("Écossais", "United Kingdom", "Scottish"),
                       ("Gallois", "United Kingdom", "Welsh")]


def _cle(texte):
    return unicodedata.normalize("NFKD", (texte or "").strip()).encode("ascii", "ignore").decode().casefold()


def _formes(masculin):
    """Masculin et féminins possibles : la fiche garde ce qui a été choisi
    (« Italienne », « Française »). Grec et Turc ont un féminin à part."""
    return {masculin, masculin + "e", masculin + "ne",
            {"Grec": "Grecque", "Turc": "Turque"}.get(masculin, masculin)}


# Le pays anglais, depuis un pays ou une nationalité (pour le pavillon) ;
# l'adjectif anglais, depuis une nationalité (pour l'équipage).
PAYS_EN, NATIONALITE_EN = {}, {}
for _pays, _nat, _country, _nationality in PAYS_NATIONALITES:
    PAYS_EN[_cle(_pays)] = _country
    for _f in _formes(_nat):
        PAYS_EN.setdefault(_cle(_f), _country)
        NATIONALITE_EN.setdefault(_cle(_f), _nationality)
for _nat, _country, _nationality in AUTRES_NATIONALITES:
    for _f in _formes(_nat):
        PAYS_EN.setdefault(_cle(_f), _country)
        NATIONALITE_EN.setdefault(_cle(_f), _nationality)


def _en_anglais(valeur, table):
    """« Belge / Belgium » (anglais en gris italique), ou la valeur seule quand
    la table ne la connaît pas ou que l'anglais s'écrit pareil."""
    if not valeur:
        return None
    en = table.get(_cle(valeur))
    if en and _cle(en) != _cle(valeur):
        return _Html(f"{_t(valeur.strip())} <font color='#6b7b8c'>/ <i>{_t(en)}</i></font>")
    return valeur.strip()


GENRES = {"Homme": "Male", "Femme": "Female", "Non-binaire": "Non-binary"}
PIECES = {"Passeport": "Passport", "Carte d'identité": "Identity card"}


# Catégories de conception CE (directive 2013/53/UE), comme dans SHIP_CHOICES
# de main.py, avec leur nom anglais.
CATEGORIES_CE = {
    "A": ("A — Haute mer", "Ocean"),
    "B": ("B — Au large", "Offshore"),
    "C": ("C — À proximité des côtes", "Inshore"),
    "D": ("D — Eaux protégées", "Sheltered waters"),
}


def _categorie_ce(valeur):
    """« B — Au large / Offshore », l'anglais en gris italique comme le pavillon."""
    if valeur not in CATEGORIES_CE:
        return valeur
    fr, en = CATEGORIES_CE[valeur]
    return _Html(f"{_t(fr)} <font color='#6b7b8c'>/ <i>{_t(en)}</i></font>")


def _section_navire_court(d, f, lg):
    """Le navire en deux colonnes : de quoi l'identifier, sans les
    propriétaires ni l'assurance."""
    ship = d["ship"] or {}
    gauche = [
        (("Nom du navire", "Vessel name"), ship.get("name")),
        (("Pavillon", "Flag"), _en_anglais(ship.get("flag"), PAYS_EN)),
        (("Immatriculation", "Registration"), ship.get("registration")),
        (("Port d'attache", "Port of registry"), ship.get("home_port")),
        (("Catégorie CE", "CE category"),
         _categorie_ce(ship.get("ce_category"))),
    ]
    droite = [
        (("MMSI", "MMSI"), ship.get("mmsi")),
        (("Indicatif", "Call sign"), ship.get("call_sign")),
        (("Longueur hors-tout", "Length overall"), _num(ship.get("loa"), 2, "m")),
        (("N° de série (HIN)", "HIN"), ship.get("engine_serial")),
        (("Personnes max.", "Max. persons"),
         str(ship["max_persons"]) if ship.get("max_persons") is not None else None),
    ]
    demi = LARGEUR / 2
    bloc = Table([[_grille_libelles(gauche, 150, lg), _grille_libelles(droite, 150, lg)]],
                 colWidths=[demi, demi], hAlign="LEFT")
    bloc.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"),
                              ("LEFTPADDING", (0, 0), (-1, -1), 0)]))
    return [Paragraph(lg.t("Navire", "Vessel"), S["h2"]), bloc]


def _section_liste(d, f, lg):
    out = [Paragraph(lg.t("Équipage", "Crew"), S["h2"])]
    crew = d["crew"]
    if not crew:
        return out + [_p(lg.t("Aucun équipier enregistré sur cette croisière.",
                              "No crew recorded for this cruise."), "gris")]

    def traduit(valeur, table):
        return lg.t(_t(valeur), table[valeur]) if valeur in table else _t(valeur)

    def date(v):
        return f["datefr"](v) if v else None

    def deux(haut, bas):   # comme _deux, mais les valeurs sont déjà échappées
        return f"{haut or TIRET}<br/>{bas or TIRET}"

    lignes = []
    for n, m in enumerate(crew, start=1):
        # « MANSION Benoit » : le nom de famille en capitales, comme sur les
        # pièces d'identité et les formulaires officiels.
        nom = " ".join(x for x in ((m.get("last_name") or "").upper(), m.get("first_name")) if x)
        fonction = ("Skipper" if m.get("role") == "skipper"
                    else lg.t(_t(f["equipier"](m.get("gender")).capitalize()), "Crew"))
        lignes.append([
            _p(str(n), "petit"),
            _p(f"<b>{_t(nom)}</b>", "petit"),
            _p(deux(fonction, traduit(m.get("gender"), GENRES) if m.get("gender") else None), "petit"),
            _p(deux(date(m.get("birth_date")), _t(m.get("birth_place"))), "petit"),
            _p(_t(_en_anglais(m.get("nationality"), NATIONALITE_EN)) or TIRET, "petit"),
            _p(deux(traduit(m.get("id_type"), PIECES) if m.get("id_type") else None,
                     f"<b>{_t(m['id_number'])}</b>" if m.get("id_number") else None), "petit"),
            _p(date(m.get("id_expiry")) or TIRET, "petit"),
            _p(deux(date(m.get("embark_date")), date(m.get("disembark_date"))), "petit"),
        ])
    entetes = [("N°", "No."), ("Nom", "Name"), ("Fonction<br/>Genre", "Role<br/>Gender"),
               ("Naissance<br/>Lieu", "Date of birth<br/>Place of birth"), ("Nationalité", "Nationality"),
               ("Pièce d'identité<br/>Numéro", "Identity document<br/>Number"),
               ("Valable jusqu'au", "Expiry date"), ("Embarquement<br/>Débarquement", "Boarding<br/>Disembarking")]
    out.append(_tableau(entetes, lignes, [18, 96, 66, 60, 52, 116, 50, None], lg))
    total = len(crew)
    out += [Spacer(1, 5), _p(lg.t(f"{total} personne{'s' if total > 1 else ''} à bord, skipper compris.",
                                  f"{total} person{'s' if total > 1 else ''} on board, skipper included."), "petit")]
    return out


def liste_equipage(d, f) -> bytes:
    """d : ship, cruise, crew (embarquements avec l'identité de chacun : role,
    embark_date, disembark_date, first_name, last_name, gender, birth_date,
    birth_place, nationality, id_type, id_number, id_expiry), edite,
    publie_par. f : les filtres d'affichage de main.py (datefr, equipier)."""
    lg = _Langue()
    ship_name = (d["ship"] or {}).get("name") or "Navire"
    nom = d["cruise"].get("name") or "Croisière"
    edite = d["edite"]
    pied = (f"{ship_name} — Liste d'équipage / Crew list — {nom}",
            f"Publié {('par ' + d['publie_par'] + ' ') if d.get('publie_par') else ''}"
            f"le {edite:%d/%m/%Y à %H:%M} / Issued on {_date_en(edite.date().isoformat())} {edite:%H:%M}")
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf, pagesize=PAGE, leftMargin=MARGE, rightMargin=MARGE,
        topMargin=MARGE, bottomMargin=MARGE + 4 * mm,
        title=f"Liste d'équipage / Crew list — {ship_name} — {nom}", author=ship_name,
        subject="Liste d'équipage / Crew list", creator="NautiBook",
    )
    histoire = _entete(d, f, lg, ("Liste d'équipage", "Crew list"))
    histoire += _section_navire_court(d, f, lg)
    histoire += _section_liste(d, f, lg)
    histoire += [Spacer(1, 6)]
    histoire += _signature(d, lg, ("de la présente liste d'équipage", "this crew list"))
    doc.build(histoire, canvasmaker=lambda *a, **k: _Pages(*a, pied=pied, **k))
    return buf.getvalue()
