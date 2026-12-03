"""Inviter un équipier : les QR codes du wifi du bord et de l'adresse de
NautiBook, à l'écran (SVG) et sur une feuille A4 à imprimer (PDF).

Les codes sont dessinés par reportlab, déjà là pour le journal de bord : rien
à installer, et rien ne passe par internet, qu'il n'y a pas en mer. main.py
choisit l'adresse et lit le wifi (config.yaml) ; ici, la mise en forme seule.
"""

import io
import re

from reportlab.graphics import renderPDF, renderSVG
from reportlab.graphics.barcode.qr import QrCodeWidget
from reportlab.graphics.shapes import Drawing
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

BLEU = colors.HexColor("#0f3a4a")
ENCRE = colors.HexColor("#1a2b3c")
GRIS = colors.HexColor("#6b7b8c")
FILET = colors.HexColor("#c9d3dd")


def wifi_payload(ssid: str, password: str | None) -> str:
    """Le texte d'un QR code wifi, que l'appareil photo de l'iPhone et
    d'Android sait lire (« Rejoindre le réseau … ») : WIFI:T:WPA;S:…;P:…;;.
    Sans mot de passe, un réseau ouvert (T:nopass). \\ ; , : " s'échappent."""
    def echappe(texte):
        return re.sub(r'([\\;,:"])', r"\\\1", texte)
    if password:
        return f"WIFI:T:WPA;S:{echappe(ssid)};P:{echappe(password)};;"
    return f"WIFI:T:nopass;S:{echappe(ssid)};;"


def _dessin(texte: str, taille: float) -> Drawing:
    qr = QrCodeWidget(texte, barLevel="M")
    x0, y0, x1, y1 = qr.getBounds()
    d = Drawing(taille, taille, transform=[taille / (x1 - x0), 0, 0, taille / (y1 - y0), 0, 0])
    d.add(qr)
    return d


def qr_svg(texte: str, taille: int = 220) -> str:
    """Le QR code en SVG, à mettre tel quel dans la page (sans l'en-tête XML)."""
    svg = renderSVG.drawToString(_dessin(texte, taille))
    # crispEdges : sans lui, le lissage laisse un fil blanc entre deux carrés
    # voisins (le code se lit, mais se voit rayé).
    return svg[svg.index("<svg"):].replace("<svg", '<svg shape-rendering="crispEdges"', 1)


def feuille(ship_name: str | None, url: str, url_autre: str | None,
            wifi: dict | None) -> bytes:
    """La feuille à imprimer, A4 portrait : deux étapes, chacune son QR code
    et son texte en clair (pour qui ne peut pas flasher). wifi : ssid,
    password, ou None quand il n'est pas renseigné — l'étape 1 disparaît."""
    buf = io.BytesIO()
    largeur, hauteur = A4
    c = canvas.Canvas(buf, pagesize=A4)
    titre = f"Bienvenue à bord{(' de ' + ship_name) if ship_name else ''}"
    c.setTitle(f"{titre} — NautiBook")
    c.setAuthor(ship_name or "NautiBook")
    c.setCreator("NautiBook")

    y = hauteur - 30 * mm
    c.setFillColor(BLEU)
    c.setFont("Helvetica-Bold", 26)
    c.drawCentredString(largeur / 2, y, titre)
    y -= 10 * mm
    c.setFillColor(GRIS)
    c.setFont("Helvetica", 12)
    c.drawCentredString(largeur / 2, y, "Le journal de bord se consulte sur votre téléphone.")
    y -= 6 * mm
    c.drawCentredString(largeur / 2, y, "Visez chaque code avec l'appareil photo, puis touchez la bannière qui apparaît.")

    etapes = []
    if wifi:
        lignes = [f"Réseau : {wifi['ssid']}"]
        lignes.append(f"Mot de passe : {wifi['password']}" if wifi.get("password") else "Réseau ouvert, sans mot de passe")
        etapes.append(("Rejoindre le wifi du bord", wifi_payload(wifi["ssid"], wifi.get("password")), lignes))
    lignes = [url]
    if url_autre:
        lignes.append(f"ou {url_autre}")
    etapes.append(("Ouvrir NautiBook", url, lignes))

    cote = 62 * mm if len(etapes) == 2 else 90 * mm
    y -= 14 * mm
    for n, (intitule, contenu, lignes) in enumerate(etapes, start=1):
        c.setStrokeColor(FILET)
        c.setLineWidth(0.6)
        c.line(25 * mm, y + 4 * mm, largeur - 25 * mm, y + 4 * mm)
        y -= 6 * mm
        c.setFillColor(BLEU)
        c.setFont("Helvetica-Bold", 17)
        c.drawCentredString(largeur / 2, y, f"{n}. {intitule}" if len(etapes) > 1 else intitule)
        y -= 4 * mm + cote
        renderPDF.draw(_dessin(contenu, cote), c, (largeur - cote) / 2, y)
        y -= 7 * mm
        for k, ligne in enumerate(lignes):
            # Le mot de passe en noir lui aussi : c'est lui qu'on recopie.
            c.setFillColor(ENCRE if k == 0 or ligne.startswith("Mot de passe") else GRIS)
            c.setFont("Helvetica-Bold" if k == 0 else "Helvetica", 13 if k == 0 else 12)
            c.drawCentredString(largeur / 2, y, ligne)
            y -= 6 * mm
        y -= 6 * mm

    c.setFillColor(GRIS)
    c.setFont("Helvetica-Oblique", 9)
    c.drawCentredString(largeur / 2, 15 * mm,
                        "Astuce : dans Safari, « Partager › Sur l'écran d'accueil » garde NautiBook à portée de doigt.")
    c.showPage()
    c.save()
    return buf.getvalue()
