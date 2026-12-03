"""La police des PDF (journal de bord, liste d'équipage, feuille d'invitation).

Liberation Sans, embarquée, à la place d'Helvetica (03/12/2026) : Helvetica,
une des 14 polices de base du PDF, s'écrit en WinAnsi, sans ć, č, đ — « Lučica/
Brač » sortait « Lu▪ica/Bra▪ ». Liberation Sans a les mêmes métriques
qu'Helvetica (la mise en page ne bouge pas) et couvre le latin étendu. Les
fichiers sont dans vendor/fonts/liberation (licence SIL OFL 1.1, COPYRIGHT.txt
à côté), servis par le dépôt et non par le système : le Mac n'a pas cette
police, et rien ne s'installe en mer. reportlab n'embarque que les glyphes
employés.

SANS, GRAS, ITALIQUE, GRAS_ITALIQUE : les noms à passer à fontName /
setFont ; <b> et <i> des Paragraph suivent la famille (registerFontFamily).
"""

from pathlib import Path

from reportlab.lib.fonts import addMapping
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

DOSSIER = Path(__file__).resolve().parent / "vendor" / "fonts" / "liberation"

SANS, GRAS, ITALIQUE, GRAS_ITALIQUE = "Sans", "Sans-Bold", "Sans-Italic", "Sans-BoldItalic"

for _nom, _fichier in ((SANS, "Regular"), (GRAS, "Bold"), (ITALIQUE, "Italic"), (GRAS_ITALIQUE, "BoldItalic")):
    pdfmetrics.registerFont(TTFont(_nom, str(DOSSIER / f"LiberationSans-{_fichier}.ttf")))
pdfmetrics.registerFontFamily(SANS, normal=SANS, bold=GRAS, italic=ITALIQUE, boldItalic=GRAS_ITALIQUE)
for _gras, _ital, _nom in ((0, 0, SANS), (1, 0, GRAS), (0, 1, ITALIQUE), (1, 1, GRAS_ITALIQUE)):
    addMapping(SANS, _gras, _ital, _nom)
