# main.py
from fastapi import FastAPI, HTTPException, Request, Form, Query, File, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse, Response, FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from fastapi.exception_handlers import http_exception_handler
from starlette.exceptions import HTTPException as StarletteHTTPException
from datetime import datetime, date, timedelta
import asyncio
import math
import statistics
import os
import hashlib
import secrets
import sqlite3
import time
import csv
import io
import json
import re
import unicodedata
import platform
import shutil
import ipaddress
import socket
import subprocess
import sys
import tempfile
import aiosqlite
import requests
from contextlib import asynccontextmanager
from markupsafe import Markup, escape
from pathlib import Path, PurePosixPath
from typing import List, Optional
from urllib.parse import quote, unquote
from utils import get_sensor_data, get_meteo, get_position, get_mouillage, get_awa, _get_signalk_http_url, mdns_name, resolve_host
import import_filemaker
import import_gpx
import import_diarly
import backup
import passwords
import pdf_journal
import invitation
from config import migrer_config, get_signalk_url, get_signalk_host, save_config, is_configured, get_recent_hosts, remember_host, forget_host, get_wifi, detect_wifi, wifi_du_bord, get_keel_offset

# NAUTIBOOK_DB : une autre base que logbook.db, pour regarder une copie dans
# l'app sans toucher la vraie (essai d'un import, par exemple) :
#   NAUTIBOOK_DB=/tmp/copie.db uvicorn main:app --port 8001
DATABASE_URL = os.environ.get("NAUTIBOOK_DB", "logbook.db")
templates = Jinja2Templates(directory="templates")


def _datefr(value):
    """Convert YYYY-MM-DD (or ISO datetime) to DD/MM/YYYY for display."""
    if not value:
        return "—"
    s = str(value)
    # Only convert strings that start with YYYY-MM-DD
    if len(s) >= 10 and s[4] == "-" and s[7] == "-" and s[:4].isdigit() and s[5:7].isdigit() and s[8:10].isdigit():
        return f"{s[8:10]}/{s[5:7]}/{s[:4]}"
    return s


JOURS_FR = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]


def _jourfr(value):
    """ISO date (or datetime) → French weekday name: 2026-08-26 → mercredi.
    Hardcoded rather than locale-driven: strftime('%A') would depend on the
    Raspberry Pi's locale being installed and set, which it need not be."""
    if not value:
        return "—"
    try:
        return JOURS_FR[date.fromisoformat(str(value)[:10]).weekday()]
    except ValueError:
        return "—"


JOURS_COURTS = ["lun.", "mar.", "mer.", "jeu.", "ven.", "sam.", "dim."]


def _jourmois(value):
    """ISO date → « sam. 06/09 » : jour abrégé, jour et mois, sans l'année, pour
    les listes où celle-ci est déjà dite (les escales, sous leur croisière).
    En dur, pour la même raison que _jourfr."""
    if not value:
        return "—"
    try:
        d = date.fromisoformat(str(value)[:10])
    except ValueError:
        return "—"
    return f"{JOURS_COURTS[d.weekday()]} {d.day:02d}/{d.month:02d}"


MOIS_FR = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août",
           "septembre", "octobre", "novembre", "décembre"]


def _datelongue(value):
    """ISO date → « vendredi 30 avril 2027 » : jour, quantième, mois en toutes
    lettres, année. En dur, pour la même raison que _jourfr."""
    if not value:
        return "—"
    try:
        d = date.fromisoformat(str(value)[:10])
    except ValueError:
        return "—"
    return f"{JOURS_FR[d.weekday()]} {'1er' if d.day == 1 else d.day} {MOIS_FR[d.month - 1]} {d.year}"


MOIS_COURTS = ["janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août",
               "sept.", "oct.", "nov.", "déc."]


def _periode(debut, fin):
    """Deux dates ISO → « 5 → 12 sept. 2026 », « 28 août → 3 sept. 2026 » ou,
    d'une année à l'autre, « 28 déc. 2025 → 3 janv. 2026 » : ce qui est commun
    n'est écrit qu'une fois. Une seule date connue : elle seule. En dur, pour
    la même raison que _jourfr."""
    def lire(v):
        try:
            return date.fromisoformat(str(v)[:10]) if v else None
        except ValueError:
            return None
    a, b = lire(debut), lire(fin)
    def ecrire(d, mois=True, an=True):
        txt = "1er" if d.day == 1 else str(d.day)
        if mois:
            txt += f" {MOIS_COURTS[d.month - 1]}"
        if an:
            txt += f" {d.year}"
        return txt
    if a and b:
        if a.year != b.year:
            return f"{ecrire(a)} → {ecrire(b)}"
        if a.month != b.month:
            return f"{ecrire(a, an=False)} → {ecrire(b)}"
        if a.day != b.day:
            return f"{ecrire(a, mois=False, an=False)} → {ecrire(b)}"
        return ecrire(a)
    return ecrire(a or b) if (a or b) else "—"


def _nuits(debut, fin):
    """Nombre de nuits entre deux dates ISO, ou None (date manquante, ou à
    l'envers)."""
    try:
        n = (date.fromisoformat(str(fin)[:10]) - date.fromisoformat(str(debut)[:10])).days
    except (ValueError, TypeError):
        return None
    return n if n > 0 else None


def _age(value):
    """Birth date → age in whole years, as of today.

    `crew_members.age` exists in the schema (a FileMaker leftover) but nothing
    writes it, and nothing should: a stored age is wrong within the year. The
    month/day comparison is what makes this a real age rather than a subtraction
    of years — someone born in December is not yet a year older in January.
    """
    if not value:
        return "—"
    try:
        born = date.fromisoformat(str(value)[:10])
    except ValueError:
        return "—"
    today = date.today()
    years = today.year - born.year - ((today.month, today.day) < (born.month, born.day))
    return years if years >= 0 else "—"


def _deg(value):
    """Angles are whole degrees, but REAL columns hand them back as floats (47.0)."""
    if value is None or value == "":
        return "—"
    try:
        return f"{round(float(value))}°"
    except (TypeError, ValueError):
        return value


def _hpa(value):
    """Pressure is whole hPa, but REAL columns hand it back as a float (1030.0).
    Same reason `deg` exists; `unit('hPa')` would print the trailing .0."""
    if value is None or value == "":
        return "—"
    try:
        return f"{round(float(value))} hPa"
    except (TypeError, ValueError):
        return value


def _unit(value, suffix):
    """Append a unit to a measurement. Falsy values show an em-dash, so a
    recorded 0 reads as "no value" — same as before this filter existed."""
    if not value:
        return "—"
    return f"{value} {suffix}"


def _dmm(value, hemispheres, deg_width):
    """Decimal degrees → degrees and decimal minutes, the format used on
    charts and plotters: 43.2891 → 43° 17.346' N. Positions are stored as
    signed DD, so the hemisphere comes from the sign."""
    if value is None or value == "":
        return "—"
    try:
        dd = float(value)
    except (TypeError, ValueError):
        return value
    hemisphere = hemispheres[0] if dd >= 0 else hemispheres[1]
    degrees, minutes = divmod(abs(dd) * 60, 60)
    if round(minutes, 3) >= 60:  # 59.9996' rounds up into the next degree
        degrees, minutes = degrees + 1, 0.0
    return f"{int(degrees):0{deg_width}d}° {minutes:06.3f}' {hemisphere}"


def _lat(value):
    """Latitude in DMM, two degree digits: 43° 17.346' N"""
    return _dmm(value, "NS", 2)


def _lon(value):
    """Longitude in DMM, two degree digits like the latitude: 05° 24.000' E.
    The width is a minimum, so a longitude past 100° keeps its three digits."""
    return _dmm(value, "EW", 2)


def _dmm_parts(value, hemispheres):
    """Split stored decimal degrees into the three boxes of a position form:
    whole degrees, decimal minutes, hemisphere letter. Same split as _dmm,
    which renders it as one string for display. An absent position leaves the
    boxes empty rather than showing a spurious 0° 00.000'."""
    blank = {"deg": "", "min": "", "hem": hemispheres[0]}
    if value is None or value == "":
        return blank
    try:
        dd = float(value)
    except (TypeError, ValueError):
        return blank
    hemisphere = hemispheres[0] if dd >= 0 else hemispheres[1]
    degrees, minutes = divmod(abs(dd) * 60, 60)
    if round(minutes, 3) >= 60:  # 59.9996' rounds up into the next degree
        degrees, minutes = degrees + 1, 0.0
    return {"deg": int(degrees), "min": f"{minutes:.3f}", "hem": hemisphere}


def _lat_parts(value):
    return _dmm_parts(value, "NS")


def _lon_parts(value):
    return _dmm_parts(value, "EW")


def _dmm_to_dd(degrees, minutes, hemisphere):
    """The way back: the three form boxes → the signed decimal degrees the
    database stores. Empty boxes mean "no position", not zero, so both blank
    yields None. The sign comes from the hemisphere, so a negative typed into
    the degrees box is ignored rather than flipping it twice."""
    if degrees is None and minutes is None:
        return None
    dd = abs(degrees or 0) + abs(minutes or 0) / 60
    if (hemisphere or "").upper() in ("S", "W"):
        dd = -dd
    return round(dd, 6)


def _euros(value):
    """Montant en euros : 1100000 → « 1.100.000,00 € » ; vide → ''.

    Point entre les milliers, virgule décimale. Espace insécable avant
    l'euro, pour qu'un montant ne se coupe jamais en fin de ligne. Tout
    montant en euros de l'app passe par ce filtre, qui est seul à décider
    de ce format."""
    if value is None or value == "":
        return ""
    # Python sait mettre la virgule des milliers et le point décimal : on
    # échange les deux, en passant par un caractère intermédiaire.
    text = f"{float(value):,.2f}".replace(",", "\x00").replace(".", ",").replace("\x00", ".")
    return f"{text}\u00a0€"


def _add_months(d, k):
    """d + k mois du calendrier ; un jour qui n'existe pas dans le mois
    d'arrivée (31 janvier + 1 mois) devient le dernier de ce mois."""
    y, m = divmod(d.month - 1 + k, 12)
    y, m = d.year + y, m + 1
    last = (date(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1)).day
    return date(y, m, min(d.day, last))


def _duree_parts(a, d):
    """(années, mois, semaines, nuits) de a à d : mois du calendrier
    (21/07 → 21/08 = 1 mois), puis les jours qui restent en semaines et
    nuits. La même découpe que dureeSejour() dans stopover_form.html."""
    months = (d.year - a.year) * 12 + d.month - a.month
    while months > 0 and _add_months(a, months) > d:
        months -= 1
    rest = (d - _add_months(a, months)).days
    return months // 12, months % 12, rest // 7, rest % 7


def _sejour(arrival, departure):
    """Durée d'une escale découpée en années, mois, semaines et nuits :
    « 3 nuits », « 1 mois, 2 semaines et 1 nuit ». '' sans les deux dates
    ou sans nuit."""
    try:
        a = date.fromisoformat(str(arrival)[:10])
        d = date.fromisoformat(str(departure)[:10])
    except (TypeError, ValueError):
        return ""
    if d <= a:
        return ""
    ans, mois, semaines, nuits = _duree_parts(a, d)
    parts = [f"{n} {un if n == 1 else plusieurs}" for n, un, plusieurs in (
        (ans, "an", "ans"), (mois, "mois", "mois"),
        (semaines, "semaine", "semaines"), (nuits, "nuit", "nuits")) if n]
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " et " + parts[-1]


templates.env.filters["datefr"] = _datefr
templates.env.globals["sejour"] = _sejour
templates.env.filters["euros"] = _euros


def _dec(value, decimals=1, maximum=None):
    """Nombre à virgule décimale, sans séparateur de milliers (horamètres,
    litres, L/h) : 205 → « 205,0 » ; vide → ''. Les montants passent par euros.
    Avec maximum, jusqu'à autant de décimales si la valeur en a, pour qu'une
    case modifiable n'arrondisse pas ce qu'elle réenregistrerait :
    dec(108.07, 1, 2) → « 108,07 », dec(205, 1, 2) → « 205,0 »."""
    if value is None or value == "":
        return ""
    text = f"{float(value):.{maximum or decimals}f}"
    if maximum:
        text = text.rstrip("0")
        whole, _, frac = text.partition(".")
        text = f"{whole}.{frac.ljust(decimals, '0')}" if decimals else text.rstrip(".")
    return text.replace(".", ",")


templates.env.filters["dec"] = _dec


# Mise en forme légère du carnet : le texte reste stocké tel que tapé, et
# seules quelques marques sont interprétées à l'affichage — **gras**,
# *italique*, une ligne commençant par « - » ou « • » pour une liste — plus
# les adresses web, courriels et téléphones rendus cliquables comme dans les
# notes (base.html, data-liens). Le texte est échappé d'abord : rien de ce
# qui est saisi ne devient du HTML. Une adresse web exclut « * », pour qu'un
# lien en gras garde ses marques hors du lien.
_LIEN_RE = re.compile(
    r"(https?://(?:[^\s<>&*]|&amp;)+|www\.(?:[^\s<>&*]|&amp;)+)"      # 1 web
    r"|([\w.+-]+@[\w-]+(?:\.[\w-]+)+)"                                # 2 courriel
    r"|(\+\d[\d\u00a0 .-]{6,}\d|\b0\d(?:[ .\u00a0]?\d\d){4}\b)")    # 3 téléphone
_PONCTUATION_FIN = re.compile(r"[.,;:!?)\]»]+$")


def _liens(match):
    texte = match.group(0)
    if match.group(1):
        queue = _PONCTUATION_FIN.search(texte)
        queue = queue.group(0) if queue else ""
        url = texte[:len(texte) - len(queue)]
        href = url if url.startswith("http") else "https://" + url
        return f'<a href="{href}" target="_blank" rel="noopener">{url}</a>{queue}'
    if match.group(2):
        return f'<a href="mailto:{texte}">{texte}</a>'
    return f'<a href="tel:{re.sub(r"[^0-9+]", "", texte)}">{texte}</a>'


def _en_ligne(ligne: str) -> str:
    html = _LIEN_RE.sub(_liens, str(escape(ligne)))
    html = re.sub(r"\*\*(?=\S)(.+?)(?<=\S)\*\*", r"<strong>\1</strong>", html)
    return re.sub(r"(?<!\*)\*(?=\S)(.+?)(?<=\S)\*(?!\*)", r"<em>\1</em>", html)


# Deux marques de plus, chacune seule sur sa ligne (comme dans Diarly) :
# « [photo N] » place à cet endroit du texte la photo de la publication dont
# la position (carnet_photos.position) vaut N − 1 — les positions ne sont
# jamais renumérotées, un retrait laisse un trou, donc la marque reste juste ;
# « --- 14:32 » est le séparateur temporel, un trait avec l'heure qui découpe
# une publication au fil de la journée (« --- » seul : un trait sans heure).
_PHOTO_MARQUE_RE = re.compile(r"[ \t]*\[photo (\d+)\][ \t]*")
_SEPARATEUR_RE = re.compile(r"\s*[-—–]{3,}\s*(\d{1,2}[:h]\d{2})?\s*")


def _morceaux(texte, photos=()) -> list:
    """Texte d'une publication du carnet → morceaux à afficher dans l'ordre :
    {"html": Markup} (paragraphes, retours à la ligne, listes, gras, italique,
    liens, séparateurs) et {"photo": la photo placée par « [photo N] »}. Une
    marque dont la photo a été retirée ne montre rien."""
    if not texte:
        return []
    par_numero = {p["position"] + 1: p for p in photos if p.get("position") is not None}
    morceaux, html, paragraphe = [], [], []
    liste = False

    def fermer():
        nonlocal liste
        if paragraphe:
            html.append("<p>" + "<br>".join(_en_ligne(l) for l in paragraphe) + "</p>")
            paragraphe.clear()
        if liste:
            html.append("</ul>")
            liste = False

    for ligne in str(texte).splitlines():
        marque = _PHOTO_MARQUE_RE.fullmatch(ligne)
        if marque:
            fermer()
            if html:
                morceaux.append({"html": Markup("".join(html))})
                html.clear()
            photo = par_numero.get(int(marque.group(1)))
            if photo:
                morceaux.append({"photo": photo})
            continue
        separateur = _SEPARATEUR_RE.fullmatch(ligne)
        if separateur:
            fermer()
            heure = (separateur.group(1) or "").replace("h", ":")
            html.append(f'<div class="separateur-heure"><span>{heure}</span></div>')
            continue
        puce = re.match(r"\s*[-•]\s+(.*)", ligne)
        if puce:
            if paragraphe:
                html.append("<p>" + "<br>".join(_en_ligne(l) for l in paragraphe) + "</p>")
                paragraphe.clear()
            if not liste:
                html.append("<ul>")
                liste = True
            html.append("<li>" + _en_ligne(puce.group(1)) + "</li>")
            continue
        if liste:
            html.append("</ul>")
            liste = False
        if ligne.strip():
            paragraphe.append(ligne)
        else:
            fermer()
    fermer()
    if html:
        morceaux.append({"html": Markup("".join(html))})
    return morceaux


def _mise_en_forme(texte) -> Markup:
    """Le texte mis en forme, sans les photos placées (voir _morceaux)."""
    return Markup("".join(m["html"] for m in _morceaux(texte) if "html" in m))


def _sans_marques_photo(texte) -> str:
    """Le texte sans ses lignes « [photo N] » : ce que l'import Diarly
    écrivait avant de placer les photos, pour reconnaître une entrée déjà importée."""
    texte = re.sub(r"^[ \t]*\[photo \d+\][ \t]*(\n|$)", "", texte or "", flags=re.M)
    return re.sub(r"\n{3,}", "\n\n", texte).strip()


templates.env.filters["mise_en_forme"] = _mise_en_forme
templates.env.filters["jourfr"] = _jourfr
templates.env.filters["jourmois"] = _jourmois
templates.env.filters["datelongue"] = _datelongue
templates.env.globals["periode"] = _periode
templates.env.globals["nuits"] = _nuits
templates.env.filters["age"] = _age
templates.env.filters["deg"] = _deg
templates.env.filters["hpa"] = _hpa
templates.env.filters["unit"] = _unit
templates.env.filters["lat"] = _lat
templates.env.filters["lon"] = _lon
templates.env.filters["latdmm"] = _lat_parts
templates.env.filters["londmm"] = _lon_parts


@asynccontextmanager
async def connect():
    """Open the database with foreign keys enforced.

    SQLite defaults the pragma to OFF *per connection*, so a plain
    aiosqlite.connect() makes every ON DELETE CASCADE in the schema a no-op:
    deleting a cruise used to leave its routes, lines and track points behind
    as invisible orphans. Always go through this helper.
    """
    async with aiosqlite.connect(DATABASE_URL) as db:
        await db.execute("PRAGMA foreign_keys = ON;")
        yield db


async def init_db():
    async with connect() as db:

        # ── Core tables ──────────────────────────────────────────────────

        await db.execute("""
            CREATE TABLE IF NOT EXISTS cruises (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ship_id INTEGER,
                name TEXT,
                departure TEXT,
                destination TEXT,
                start_time DATETIME,
                end_time DATETIME,
                loch_start REAL,
                loch_end REAL,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (ship_id) REFERENCES ship_info(id) ON DELETE CASCADE
            )
        """)

        await db.execute("""
            CREATE TABLE IF NOT EXISTS routes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT,
                start_time DATETIME,
                end_time DATETIME,
                departure_location TEXT,
                destination_location TEXT,
                notes TEXT,
                finished BOOLEAN,
                cruise_id INTEGER,
                motor_hours_start REAL,
                motor_hours_end REAL,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(cruise_id) REFERENCES cruises(id) ON DELETE CASCADE
            )
        """)

        await db.execute("""
            CREATE TABLE IF NOT EXISTS logbook_lines (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp DATETIME NOT NULL,
                aws REAL,
                awa REAL,
                water_temp REAL,
                heading REAL,
                cog REAL,
                log REAL,
                trip REAL,
                depth REAL,
                position_lat REAL,
                position_lon REAL,
                stw REAL,
                sog REAL,
                tws REAL,
                twa REAL,
                pressure REAL,
                sea_state TEXT,
                visibility TEXT,
                sails TEXT,
                points_of_sail TEXT,
                visual_pos TEXT,
                notes TEXT,
                route_id INTEGER,
                created_by INTEGER REFERENCES crew_members(id) ON DELETE SET NULL,
                created_at DATETIME,
                updated_by INTEGER REFERENCES crew_members(id) ON DELETE SET NULL,
                updated_at DATETIME,
                FOREIGN KEY (route_id) REFERENCES routes(id) ON DELETE CASCADE
            )
        """)

        await db.execute("""
            CREATE TABLE IF NOT EXISTS trip_photos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                trip_id INTEGER,
                route_id INTEGER,
                photo_path TEXT NOT NULL,
                comment TEXT,
                added_by TEXT,
                lat REAL,
                lon REAL,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                cruise_id INTEGER,
                FOREIGN KEY (cruise_id) REFERENCES cruises(id),
                FOREIGN KEY (route_id) REFERENCES routes(id) ON DELETE CASCADE
            )
        """)

        # ── Ship tables ───────────────────────────────────────────────────

        await db.execute("""
            CREATE TABLE IF NOT EXISTS ship_info (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT,
                home_port TEXT,
                flag TEXT,
                mmsi TEXT,
                call_sign TEXT,
                registration TEXT,
                registry TEXT,
                issued_date TEXT,
                valid_until TEXT,
                loa REAL,
                hull_length REAL,
                waterline_length REAL,
                beam REAL,
                draft REAL,
                air_draft REAL,
                mast_height REAL,
                clearance_no_mast REAL,
                freeboard REAL,
                displacement REAL,
                ballast REAL,
                sail_main REAL,
                sail_genoa REAL,
                sail_spinnaker REAL,
                sail_trinquette REAL,
                sail_portant REAL,
                tank_fuel REAL,
                tank_water REAL,
                engine_brand TEXT,
                engine_model TEXT,
                engine_serial TEXT,
                engine_power REAL,
                engine_consumption REAL,
                engine_hours_initial REAL,
                engine_hours_date TEXT,
                insurance_company TEXT,
                insurance_policy TEXT,
                insurance_start TEXT,
                insurance_end TEXT,
                misc_notes TEXT,
                photo_path TEXT,
                photo_crop TEXT,
                cruising_speed REAL,
                ce_category TEXT,
                max_persons INTEGER,
                gps_bow_distance REAL,
                keel_offset REAL,
                transducer_depth REAL,
                bow_roller_height REAL
            )
        """)

        await db.execute("""
            CREATE TABLE IF NOT EXISTS todo_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ship_id INTEGER NOT NULL DEFAULT 1,
                title TEXT,
                task TEXT,
                urgent BOOLEAN DEFAULT 0,
                status TEXT DEFAULT 'A faire',
                due_date TEXT,
                completed_at TEXT,
                photo_path TEXT,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                contact_id INTEGER REFERENCES contacts(id) ON DELETE SET NULL
            )
        """)

        await db.execute("""
            CREATE TABLE IF NOT EXISTS expenses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ship_id INTEGER NOT NULL DEFAULT 1,
                date TEXT,
                designation TEXT,
                description TEXT,
                document_path TEXT,
                unit_type TEXT,
                unit_price REAL,
                paid REAL,
                balance REAL,
                expense_type TEXT,
                category TEXT,
                payment TEXT,
                supplier TEXT,
                stopover_id INTEGER REFERENCES stopovers(id) ON DELETE CASCADE,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # Carnet de voyage : des publications (un texte, des photos, ou les
        # deux), rangées par croisière. L'auteur est une fiche équipier et non
        # un compte : repasser quelqu'un Mousse supprime son compte, pas ce
        # qu'il a écrit (ON DELETE SET NULL, et l'auteur devient anonyme
        # seulement si sa fiche disparaît).
        await db.execute("""
            CREATE TABLE IF NOT EXISTS carnet_entries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ship_id INTEGER NOT NULL REFERENCES ship_info(id) ON DELETE CASCADE,
                cruise_id INTEGER REFERENCES cruises(id) ON DELETE CASCADE,
                crew_member_id INTEGER REFERENCES crew_members(id) ON DELETE SET NULL,
                text TEXT,
                created_at DATETIME,
                updated_at DATETIME
            )
        """)
        # Une photo d'une publication. lat / lon : la position de la prise de
        # vue lue dans la photo (geo_source « photo »), sinon celle du bateau
        # au moment de publier (« bateau »), sinon rien. taken_at : l'heure de
        # prise de vue, quand la photo la donne. place : le nom du lieu, cherché
        # après coup (_fill_carnet_places) — NULL pas encore cherché, '' rien trouvé.
        await db.execute("""
            CREATE TABLE IF NOT EXISTS carnet_photos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                entry_id INTEGER NOT NULL REFERENCES carnet_entries(id) ON DELETE CASCADE,
                photo_path TEXT NOT NULL,
                lat REAL,
                lon REAL,
                geo_source TEXT,
                taken_at DATETIME,
                position INTEGER,
                place TEXT
            )
        """)
        # Commentaire d'un équipier sous une publication du carnet. Son auteur
        # est une fiche équipier, comme celui de la publication : repasser
        # quelqu'un Mousse garde ce qu'il a écrit.
        await db.execute("""
            CREATE TABLE IF NOT EXISTS carnet_comments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                entry_id INTEGER NOT NULL REFERENCES carnet_entries(id) ON DELETE CASCADE,
                crew_member_id INTEGER REFERENCES crew_members(id) ON DELETE SET NULL,
                text TEXT NOT NULL,
                created_at DATETIME,
                updated_at DATETIME
            )
        """)
        # Dernière visite du carnet d'un navire par un équipier : ce qui a été
        # commenté depuis est « nouveau » (pastille de l'onglet Carnets).
        await db.execute("""
            CREATE TABLE IF NOT EXISTS carnet_seen (
                crew_member_id INTEGER NOT NULL REFERENCES crew_members(id) ON DELETE CASCADE,
                ship_id INTEGER NOT NULL REFERENCES ship_info(id) ON DELETE CASCADE,
                seen_at DATETIME,
                PRIMARY KEY (crew_member_id, ship_id)
            )
        """)
        # Journal des modifications (06/12/2026) : ce que Capitaines et
        # Matelots écrivent, pour que l'Amiral et les Capitaines en soient
        # prévenus (section « Journal des modifications »). Une ligne par
        # fiche touchée, les retouches d'une même personne dans l'heure
        # regroupées. Le nom de la fiche est copié : il reste lisible
        # après sa suppression.
        await db.execute("""
            CREATE TABLE IF NOT EXISTS modifications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                crew_member_id INTEGER REFERENCES crew_members(id) ON DELETE SET NULL,
                auteur TEXT,
                auteur_rang TEXT,
                ship_id INTEGER REFERENCES ship_info(id) ON DELETE CASCADE,
                section TEXT,
                action TEXT,
                fiche TEXT,
                quoi TEXT,
                nom TEXT,
                url TEXT,
                details TEXT,
                champs TEXT,
                created_at DATETIME,
                updated_at DATETIME
            )
        """)
        await db.execute("CREATE INDEX IF NOT EXISTS modifications_date ON modifications(updated_at)")
        # Les champs modifiés, que la page ouverte depuis le journal surligne.
        cursor = await db.execute("PRAGMA table_info(modifications)")
        if "champs" not in {row[1] for row in await cursor.fetchall()}:
            await db.execute("ALTER TABLE modifications ADD COLUMN champs TEXT")
        # Dernière visite du journal, par compte : ce qui a bougé depuis est nouveau.
        await db.execute("""
            CREATE TABLE IF NOT EXISTS modifications_vues (
                user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
                seen_at DATETIME
            )
        """)
        # Entrées effacées du journal par un lecteur : pour lui seul, les
        # autres les gardent.
        await db.execute("""
            CREATE TABLE IF NOT EXISTS modifications_masquees (
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                modification_id INTEGER NOT NULL REFERENCES modifications(id) ON DELETE CASCADE,
                PRIMARY KEY (user_id, modification_id)
            )
        """)
        # Un an d'historique suffit.
        await db.execute("DELETE FROM modifications WHERE updated_at < datetime('now', 'localtime', '-365 days')")

        # Comptes de connexion. Un compte appartient à une fiche équipier, une
        # fiche a au plus un compte ; un équipier sans compte est « Mousse »
        # (lecture seule), ce n'est pas un rang stocké. Le rang est en
        # français, comme le domaine — jamais affiché tel quel (RANK_LABELS).
        await db.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                crew_member_id INTEGER NOT NULL UNIQUE
                    REFERENCES crew_members(id) ON DELETE CASCADE,
                username TEXT NOT NULL UNIQUE COLLATE NOCASE,
                password_hash TEXT NOT NULL,
                rank TEXT NOT NULL CHECK (rank IN ('amiral', 'capitaine', 'matelot')),
                created_at DATETIME
            )
        """)
        # Un seul Amiral, garanti par la base et pas seulement par l'app : un
        # index unique *partiel*, qui ne porte que sur les lignes 'amiral'.
        await db.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS users_one_admiral ON users(rank) WHERE rank = 'amiral'"
        )
        # Sessions : le cookie porte un jeton aléatoire, la base n'en garde que
        # l'empreinte SHA-256 — une base copiée ne permet pas de se connecter.
        await db.execute("""
            CREATE TABLE IF NOT EXISTS sessions (
                token_hash TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                created_at DATETIME,
                expires_at DATETIME
            )
        """)
        # Secrets de l'app, hachés : pour l'instant le seul code de secours de
        # l'Amiral (« admiral_recovery »).
        await db.execute("""
            CREATE TABLE IF NOT EXISTS app_secrets (
                name TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
        """)

        # Pleins de gasoil (page Gasoil). Le montant est celui du ticket ; ni
        # prix au litre, ni heures, ni conso : tous trois se calculent
        # (_fuel_fills), les heures d'après l'horamètre du plein précédent,
        # pour suivre toute correction après coup.
        await db.execute("""
            CREATE TABLE IF NOT EXISTS fuel_fills (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ship_id INTEGER NOT NULL REFERENCES ship_info(id) ON DELETE CASCADE,
                date TEXT,
                engine_hours REAL,
                liters REAL,
                amount REAL,
                full INTEGER NOT NULL DEFAULT 1,
                created_at DATETIME
            )
        """)

        # Documents d'une dépense (factures, reçus, devis…), listés sur sa
        # fiche comme ceux du navire, sans dates de validité. Fichiers dans
        # IMG/Invoices-Receipts/. Remplace expenses.document_path (un seul
        # document par dépense), repris par _move_expense_documents.
        await db.execute("""
            CREATE TABLE IF NOT EXISTS expense_documents (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                expense_id INTEGER NOT NULL REFERENCES expenses(id) ON DELETE CASCADE,
                title TEXT,
                path TEXT NOT NULL,
                created_at DATETIME
            )
        """)

        # Documents d'une tâche (devis, notice, schéma…), PDF ou images, dans
        # IMG/To-Do/ avec ses photos : même modèle qu'expense_documents.
        await db.execute("""
            CREATE TABLE IF NOT EXISTS todo_documents (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                todo_id INTEGER NOT NULL REFERENCES todo_items(id) ON DELETE CASCADE,
                title TEXT,
                path TEXT NOT NULL,
                created_at DATETIME
            )
        """)

        # Remarques des nuits supplémentaires d'une étape (les lignes grises de
        # l'itinéraire, calculées et non stockées) : une par étape et par nuit
        # (night = 1 pour la 2e nuit sur place, 2 pour la 3e…).
        await db.execute("""
            CREATE TABLE IF NOT EXISTS itinerary_rest_remarks (
                stage_id INTEGER NOT NULL REFERENCES itinerary_stages(id) ON DELETE CASCADE,
                night INTEGER NOT NULL,
                remarks TEXT,
                PRIMARY KEY (stage_id, night)
            )
        """)

        # Position des lieux nommés dans les itinéraires, pour leur carte :
        # trouvée dans le journal de bord, chez OpenStreetMap, ou placée à la
        # main ; retenue ici pour ne pas la chercher à chaque affichage. Clé :
        # le nom plié (_fold). Tous navires : un port est où il est.
        await db.execute("""
            CREATE TABLE IF NOT EXISTS place_positions (
                name_key TEXT PRIMARY KEY,
                name TEXT,
                lat REAL,
                lon REAL,
                source TEXT,
                updated_at DATETIME
            )
        """)

        # Reçus et documents d'une escale (reçu du port en PDF, photo prise sur
        # place), comme ceux d'une dépense. Fichiers dans IMG/Escales/.
        await db.execute("""
            CREATE TABLE IF NOT EXISTS stopover_documents (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                stopover_id INTEGER NOT NULL REFERENCES stopovers(id) ON DELETE CASCADE,
                title TEXT,
                path TEXT NOT NULL,
                created_at DATETIME
            )
        """)

        # Documents du navire (papiers, manuels…), listés sur sa fiche. Le
        # fichier est dans IMG/Documents/ ; path est son URL, comme photo_path.
        await db.execute("""
            CREATE TABLE IF NOT EXISTS ship_documents (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ship_id INTEGER NOT NULL REFERENCES ship_info(id) ON DELETE CASCADE,
                title TEXT,
                path TEXT NOT NULL,
                valid_from TEXT,
                valid_until TEXT,
                created_at DATETIME
            )
        """)

        # Baromètre enregistreur : pression et température de l'eau relevées
        # sur SignalK toutes les METEO_INTERVAL secondes, jour et nuit, au port
        # comme en mer (meteo_recorder_loop). Sans navire : c'est l'air et
        # l'eau là où tourne l'app, donc autour du bateau qui porte le Pi.
        await db.execute("""
            CREATE TABLE IF NOT EXISTS meteo_mesures (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                pressure REAL,
                water_temp REAL
            )
        """)
        await db.execute("CREATE INDEX IF NOT EXISTS meteo_mesures_temps ON meteo_mesures(timestamp)")

        # Documents d'une croisière (vignette croate, TEPAI grec…), avec des
        # dates de validité comme ceux du navire. Fichiers dans IMG/Croisieres/.
        await db.execute("""
            CREATE TABLE IF NOT EXISTS cruise_documents (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                cruise_id INTEGER NOT NULL REFERENCES cruises(id) ON DELETE CASCADE,
                title TEXT,
                path TEXT NOT NULL,
                valid_from TEXT,
                valid_until TEXT,
                created_at DATETIME
            )
        """)

        await db.execute("""
            CREATE TABLE IF NOT EXISTS contacts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ship_id INTEGER NOT NULL DEFAULT 1,
                company TEXT,
                contact_name TEXT,
                category TEXT,
                phone TEXT,
                email TEXT,
                website TEXT,
                street TEXT,
                postal_code TEXT,
                city TEXT,
                country TEXT,
                notes TEXT,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        """)

        await db.execute("""
            CREATE TABLE IF NOT EXISTS itineraries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ship_id INTEGER NOT NULL REFERENCES ship_info(id) ON DELETE CASCADE,
                name TEXT,
                start_date TEXT,
                -- Croisière rattachée : une au plus, et un itinéraire par croisière
                -- (index unique) ; supprimer la croisière détache l'itinéraire.
                cruise_id INTEGER UNIQUE REFERENCES cruises(id) ON DELETE SET NULL,
                created_at DATETIME,
                -- Qui l'a créé, qui l'a modifié en dernier et quand (fiches
                -- équipier) : la ligne « Créé par … · Dernière modification par … ».
                created_by INTEGER REFERENCES crew_members(id) ON DELETE SET NULL,
                updated_at DATETIME,
                updated_by INTEGER REFERENCES crew_members(id) ON DELETE SET NULL
            )
        """)

        await db.execute("""
            CREATE TABLE IF NOT EXISTS itinerary_stages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                itinerary_id INTEGER NOT NULL REFERENCES itineraries(id) ON DELETE CASCADE,
                position INTEGER NOT NULL DEFAULT 0,
                departure TEXT,
                distance REAL,
                arrival TEXT,
                nights INTEGER NOT NULL DEFAULT 1,
                type TEXT,
                remarks TEXT,
                status TEXT,
                created_at DATETIME
            )
        """)

        await db.execute("""
            CREATE TABLE IF NOT EXISTS stopovers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                route_id INTEGER,
                locality TEXT,
                name TEXT,
                type TEXT,
                cost REAL DEFAULT 0,
                cost_per_night REAL,
                notes TEXT,
                arrival_date TEXT,
                departure_date TEXT,
                position_lat REAL,
                position_lon REAL,
                parking INTEGER NOT NULL DEFAULT 0,
                chain_length REAL,
                mouillage_efface_at TEXT,
                ancre_ici_at TEXT,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (route_id) REFERENCES routes(id) ON DELETE CASCADE
            )
        """)

        await db.execute("""
            CREATE TABLE IF NOT EXISTS crew_members (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                first_name TEXT,
                last_name TEXT,
                gender TEXT,
                age INTEGER,
                birth_place TEXT,
                birth_date TEXT,
                nationality TEXT,
                street TEXT,
                postal_code TEXT,
                city TEXT,
                country TEXT,
                id_type TEXT,
                id_number TEXT,
                id_expiry TEXT,
                phone TEXT,
                email TEXT,
                photo_path TEXT,
                photo_crop TEXT,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        """)

        await db.execute("""
            CREATE TABLE IF NOT EXISTS cruise_crew (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                cruise_id INTEGER,
                crew_member_id INTEGER,
                role TEXT DEFAULT 'crew',
                embark_date TEXT,
                disembark_date TEXT,
                FOREIGN KEY (cruise_id) REFERENCES cruises(id) ON DELETE CASCADE,
                FOREIGN KEY (crew_member_id) REFERENCES crew_members(id) ON DELETE CASCADE
            )
        """)

        # Propriétaires d'un navire : un lien personne ↔ navire, comme
        # cruise_crew, et non une case sur la fiche — un équipier n'appartient à
        # aucun navire, il peut posséder l'un et naviguer sur l'autre. `share`,
        # la part en %, facultative, n'est montrée qu'à l'Amiral.
        await db.execute("""
            CREATE TABLE IF NOT EXISTS ship_owners (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ship_id INTEGER NOT NULL,
                crew_member_id INTEGER NOT NULL,
                share REAL,
                UNIQUE (ship_id, crew_member_id),
                FOREIGN KEY (ship_id) REFERENCES ship_info(id) ON DELETE CASCADE,
                FOREIGN KEY (crew_member_id) REFERENCES crew_members(id) ON DELETE CASCADE
            )
        """)

        await db.execute("""
            CREATE TABLE IF NOT EXISTS track_points (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                route_id INTEGER,
                timestamp DATETIME NOT NULL,
                lat REAL NOT NULL,
                lon REAL NOT NULL,
                photo_path TEXT,
                FOREIGN KEY (route_id) REFERENCES routes(id) ON DELETE CASCADE
            )
        """)

        # Trace au mouillage (_route_au_mouillage) : jetable, rattachée à la
        # route arrivée — son escale peut ne pas exister encore.
        await db.execute("""
            CREATE TABLE IF NOT EXISTS mouillage_points (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                route_id INTEGER NOT NULL,
                timestamp TEXT NOT NULL,
                lat REAL NOT NULL,
                lon REAL NOT NULL,
                heading REAL,
                depth REAL,
                FOREIGN KEY (route_id) REFERENCES routes(id) ON DELETE CASCADE
            )
        """)
        await db.execute(
            "CREATE INDEX IF NOT EXISTS mouillage_points_route ON mouillage_points (route_id)")

        # Catégories de contacts ajoutées depuis le carnet d'adresses
        # (« + Catégorie »), en plus de CONTACT_CATEGORIES.
        await db.execute("""
            CREATE TABLE IF NOT EXISTS contact_categories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE COLLATE NOCASE,
                created_at DATETIME
            )
        """)

        await _migrate(db)
        await db.commit()
        cursor = await db.execute("SELECT name FROM contact_categories ORDER BY name COLLATE NOCASE")
        for (name,) in await cursor.fetchall():
            _add_contact_category(name)


# « Terminée » se lit sur la date d'arrivée : sans date et heure d'arrivée, une
# route est ouverte. `finished` n'en est que le reflet, recalculé à chaque
# écriture de end_time (route_arrivee, route_set_field) — le traceur GPS le lit.
ROUTE_FINISHED_SQL = "(COALESCE(end_time, '') != '')"


async def _migrate(db):
    """Bring an existing logbook.db up to the schema above.

    CREATE TABLE IF NOT EXISTS silently skips tables that already exist, so a
    new column never reaches a database created before it was added. Each step
    must be idempotent — this runs on every startup.
    """
    cursor = await db.execute("PRAGMA table_info(cruises)")
    if "ship_id" not in {row[1] for row in await cursor.fetchall()}:
        await db.execute(
            "ALTER TABLE cruises ADD COLUMN ship_id INTEGER "
            "REFERENCES ship_info(id) ON DELETE CASCADE"
        )
        # Cruises recorded before ships were linked belong to the first ship.
        await db.execute(
            "UPDATE cruises SET ship_id = (SELECT MIN(id) FROM ship_info) WHERE ship_id IS NULL"
        )
        print("Migration: cruises.ship_id added")

    cursor = await db.execute("PRAGMA table_info(crew_members)")
    if "gender" not in {row[1] for row in await cursor.fetchall()}:
        await db.execute("ALTER TABLE crew_members ADD COLUMN gender TEXT")
        print("Migration: crew_members.gender added")

    cursor = await db.execute("PRAGMA table_info(expenses)")
    if "description" not in {row[1] for row in await cursor.fetchall()}:
        await db.execute("ALTER TABLE expenses ADD COLUMN description TEXT")
        print("Migration: expenses.description added")

    # Prestataire d'une tâche : une fiche du carnet d'adresses. Un id et non
    # un nom (comme expenses.supplier) : renommer le contact suit ; le
    # supprimer laisse la tâche sans prestataire.
    cursor = await db.execute("PRAGMA table_info(todo_items)")
    if "contact_id" not in {row[1] for row in await cursor.fetchall()}:
        await db.execute(
            "ALTER TABLE todo_items ADD COLUMN contact_id INTEGER "
            "REFERENCES contacts(id) ON DELETE SET NULL"
        )
        print("Migration: todo_items.contact_id added")

    cursor = await db.execute("PRAGMA table_info(expenses)")
    if "document_path" not in {row[1] for row in await cursor.fetchall()}:
        await db.execute("ALTER TABLE expenses ADD COLUMN document_path TEXT")
        print("Migration: expenses.document_path added")

    # Pleins : complet ou appoint. Les pleins saisis avant la case étaient
    # tous complets, d'où le défaut à 1.
    cursor = await db.execute("PRAGMA table_info(fuel_fills)")
    if "full" not in {row[1] for row in await cursor.fetchall()}:
        await db.execute("ALTER TABLE fuel_fills ADD COLUMN full INTEGER NOT NULL DEFAULT 1")
        print("Migration: fuel_fills.full added")

    cursor = await db.execute("PRAGMA table_info(ship_documents)")
    if "valid_until" not in {row[1] for row in await cursor.fetchall()}:
        await db.execute("ALTER TABLE ship_documents ADD COLUMN valid_until TEXT")
        print("Migration: ship_documents.valid_until added")
    # Début de validité (« Valable du »), à la place de la date d'ajout dans la liste.
    cursor = await db.execute("PRAGMA table_info(ship_documents)")
    if "valid_from" not in {row[1] for row in await cursor.fetchall()}:
        await db.execute("ALTER TABLE ship_documents ADD COLUMN valid_from TEXT")
        print("Migration: ship_documents.valid_from added")

    # Photo du navire (fiche navire, choix du navire), dans IMG/Navire/.
    cursor = await db.execute("PRAGMA table_info(ship_info)")
    if "photo_path" not in {row[1] for row in await cursor.fetchall()}:
        await db.execute("ALTER TABLE ship_info ADD COLUMN photo_path TEXT")
        print("Migration: ship_info.photo_path added")
    # Vitesse de croisière (kn) : la valeur de départ des calculs de vitesse
    # des pages Gasoil et Itinéraire (_cruising_speed).
    cursor = await db.execute("PRAGMA table_info(ship_info)")
    if "cruising_speed" not in {row[1] for row in await cursor.fetchall()}:
        await db.execute("ALTER TABLE ship_info ADD COLUMN cruising_speed REAL")
        print("Migration: ship_info.cruising_speed added")
    # Qui a écrit une ligne du journal, et qui l'a modifiée en dernier, quand
    # (06/12/2026, affiché sur son formulaire de modification). Les lignes
    # d'avant ont toutes été écrites par l'Amiral (l'utilisateur) : elles lui
    # sont attribuées, une fois, à l'ajout de la colonne ; leur date de
    # création reste inconnue.
    cursor = await db.execute("PRAGMA table_info(logbook_lines)")
    colonnes = {row[1] for row in await cursor.fetchall()}
    if "created_by" not in colonnes:
        await db.execute("ALTER TABLE logbook_lines ADD COLUMN created_by INTEGER"
                         " REFERENCES crew_members(id) ON DELETE SET NULL")
        await db.execute("UPDATE logbook_lines SET created_by ="
                         " (SELECT crew_member_id FROM users WHERE rank = 'amiral')")
        print("Migration: logbook_lines.created_by added, existing lines given to the Amiral")
    for col, sql in (("created_at", "DATETIME"),
                     ("updated_by", "INTEGER REFERENCES crew_members(id) ON DELETE SET NULL"),
                     ("updated_at", "DATETIME")):
        if col not in colonnes:
            await db.execute(f"ALTER TABLE logbook_lines ADD COLUMN {col} {sql}")
            print(f"Migration: logbook_lines.{col} added")
    # Même chose pour les escales, les dépenses et les tâches (06/12/2026) :
    # qui les a créées, qui les a modifiées en dernier et quand (signées par
    # le middleware, _modif_signer). Les fiches d'avant sont à l'Amiral ; leur
    # created_at, posé par SQLite en UTC (CURRENT_TIMESTAMP), passe une fois
    # à l'heure locale comme tout le reste de l'app.
    for table in MODIFS_SIGNES.values():
        cursor = await db.execute(f"PRAGMA table_info({table})")
        colonnes = {row[1] for row in await cursor.fetchall()}
        if "created_by" not in colonnes:
            await db.execute(f"ALTER TABLE {table} ADD COLUMN created_by INTEGER"
                             " REFERENCES crew_members(id) ON DELETE SET NULL")
            await db.execute(f"UPDATE {table} SET created_by ="
                             " (SELECT crew_member_id FROM users WHERE rank = 'amiral'),"
                             " created_at = datetime(created_at, 'localtime')")
            print(f"Migration: {table}.created_by added, existing rows given to the Amiral")
        for col, sql in (("updated_by", "INTEGER REFERENCES crew_members(id) ON DELETE SET NULL"),
                         ("updated_at", "DATETIME")):
            if col not in colonnes:
                await db.execute(f"ALTER TABLE {table} ADD COLUMN {col} {sql}")
                print(f"Migration: {table}.{col} added")
    # Plaque CE du constructeur : catégorie de conception (A, B, C, D) et
    # nombre maximal de personnes à bord (carte Caractéristiques de la fiche).
    cursor = await db.execute("PRAGMA table_info(ship_info)")
    colonnes = {row[1] for row in await cursor.fetchall()}
    if "ce_category" not in colonnes:
        await db.execute("ALTER TABLE ship_info ADD COLUMN ce_category TEXT")
        print("Migration: ship_info.ce_category added")
    if "max_persons" not in colonnes:
        await db.execute("ALTER TABLE ship_info ADD COLUMN max_persons INTEGER")
        print("Migration: ship_info.max_persons added")
    # Cadrage de cette photo : « x y zoom » (filtre cadrage).
    cursor = await db.execute("PRAGMA table_info(ship_info)")
    if "photo_crop" not in {row[1] for row in await cursor.fetchall()}:
        await db.execute("ALTER TABLE ship_info ADD COLUMN photo_crop TEXT")
        print("Migration: ship_info.photo_crop added")
    cursor = await db.execute("PRAGMA table_info(itineraries)")
    columns = {row[1] for row in await cursor.fetchall()}
    for column, kind in (("created_by", "INTEGER REFERENCES crew_members(id) ON DELETE SET NULL"),
                         ("updated_at", "DATETIME"),
                         ("updated_by", "INTEGER REFERENCES crew_members(id) ON DELETE SET NULL")):
        if column not in columns:
            await db.execute(f"ALTER TABLE itineraries ADD COLUMN {column} {kind}")
            print(f"Migration: itineraries.{column} added")
    # Pays de l'adresse d'un équipier (section Adresse de sa fiche).
    cursor = await db.execute("PRAGMA table_info(crew_members)")
    if "country" not in {row[1] for row in await cursor.fetchall()}:
        await db.execute("ALTER TABLE crew_members ADD COLUMN country TEXT")
        print("Migration: crew_members.country added")
    cursor = await db.execute("PRAGMA table_info(crew_members)")
    if "photo_crop" not in {row[1] for row in await cursor.fetchall()}:
        await db.execute("ALTER TABLE crew_members ADD COLUMN photo_crop TEXT")
        print("Migration: crew_members.photo_crop added")
    # Date d'expiration de la pièce d'identité, pour la liste d'équipage
    # remise aux autorités (03/12/2026).
    cursor = await db.execute("PRAGMA table_info(crew_members)")
    if "id_expiry" not in {row[1] for row in await cursor.fetchall()}:
        await db.execute("ALTER TABLE crew_members ADD COLUMN id_expiry TEXT")
        print("Migration: crew_members.id_expiry added")

    # « Surface » (longueur × bau) retirée de la fiche : une valeur qui se
    # recalcule, et que personne ne consultait. La colonne part avec ses
    # données, comme les tags de la To Do.
    cursor = await db.execute("PRAGMA table_info(ship_info)")
    if "surface" in {row[1] for row in await cursor.fetchall()}:
        await db.execute("ALTER TABLE ship_info DROP COLUMN surface")
        print("Migration: ship_info.surface dropped")

    # Le franc-bord (en mètres) et la puissance (en cv) deviennent des
    # nombres, l'unité étant affichée à côté comme pour les autres champs.
    # Dans une base ancienne leurs colonnes restent de type texte (SQLite ne
    # change pas le type d'une colonne) : on y range « 88 » plutôt que
    # « 88 cv », et l'affichage le relit comme un nombre. Une saisie qui n'en
    # est pas un est laissée telle quelle, et affichée telle quelle.
    for column, units in (("freeboard", r"m"), ("engine_power", r"cv|ch|hp")):
        cursor = await db.execute(f"SELECT id, {column} FROM ship_info WHERE {column} IS NOT NULL")
        for ship_id, value in await cursor.fetchall():
            if not isinstance(value, str):
                continue
            try:
                number = _import_amount(re.sub(rf"\s*({units})\.?\s*$", "", value.strip(), flags=re.I))
            except ValueError:
                continue
            if number is not None and str(number) != value:
                await db.execute(f"UPDATE ship_info SET {column} = ? WHERE id = ?", (number, ship_id))
                print(f"Migration: {column} « {value} » → {number}")

    await _move_photos(db, "crew_members", CREW_SUBDIR, "photo d'équipier")
    await _move_photos(db, "todo_items", TODO_SUBDIR, "photo de tâche")
    await _migrate_gallery_to_carnet(db)
    await _rename_doc_folder(db)
    await _move_expense_documents(db)

    # L'adresse d'un contact, un seul texte libre, devient quatre champs comme
    # celle d'un équipier. Un texte libre ne se redécoupe pas sûrement : il
    # passe tel quel dans street, à reprendre à la main. La colonne address
    # reste en base (plus rien ne la lit), ce qui garde l'original.
    cursor = await db.execute("PRAGMA table_info(contacts)")
    columns = {row[1] for row in await cursor.fetchall()}
    if "street" not in columns:
        for col in ("street", "postal_code", "city", "country"):
            await db.execute(f"ALTER TABLE contacts ADD COLUMN {col} TEXT")
        if "address" in columns:
            await db.execute("UPDATE contacts SET street = address WHERE address IS NOT NULL")
        print("Migration: contacts street / postal_code / city / country added")

    # Les tags de la To Do ont été retirés de l'interface : la colonne suit.
    cursor = await db.execute("PRAGMA table_info(todo_items)")
    if "tags" in {row[1] for row in await cursor.fetchall()}:
        await db.execute("ALTER TABLE todo_items DROP COLUMN tags")
        print("Migration: todo_items.tags dropped")

    cursor = await db.execute("PRAGMA table_info(carnet_photos)")
    if "place" not in {row[1] for row in await cursor.fetchall()}:
        await db.execute("ALTER TABLE carnet_photos ADD COLUMN place TEXT")
        print("Migration: carnet_photos.place added")

    cursor = await db.execute("PRAGMA table_info(carnet_comments)")
    if "updated_at" not in {row[1] for row in await cursor.fetchall()}:
        await db.execute("ALTER TABLE carnet_comments ADD COLUMN updated_at DATETIME")
        print("Migration: carnet_comments.updated_at added")

    # Position posée à la main (ancre glissée sur la carte, ou saisie sur la
    # fiche) ; vide, l'ancre se place en fin de route (_stopover_markers).
    cursor = await db.execute("PRAGMA table_info(stopovers)")
    stopover_cols = {row[1] for row in await cursor.fetchall()}
    for col in ("position_lat", "position_lon"):
        if col not in stopover_cols:
            await db.execute(f"ALTER TABLE stopovers ADD COLUMN {col} REAL")
            print(f"Migration: stopovers.{col} added")
    if "parking" not in stopover_cols:
        await db.execute("ALTER TABLE stopovers ADD COLUMN parking INTEGER NOT NULL DEFAULT 0")
        print("Migration: stopovers.parking added")
    # Trace au mouillage : la chaîne mouillée (escale), le cap et la
    # profondeur de chaque point, la distance antenne GPS – davier (navire),
    # de quoi placer l'ancre (_ancre_par_chaine).
    if "chain_length" not in stopover_cols:
        await db.execute("ALTER TABLE stopovers ADD COLUMN chain_length REAL")
        print("Migration: stopovers.chain_length added")
    # Heure du dernier « Effacer la trace » de la carte Mouillage.
    if "mouillage_efface_at" not in stopover_cols:
        await db.execute("ALTER TABLE stopovers ADD COLUMN mouillage_efface_at TEXT")
        print("Migration: stopovers.mouillage_efface_at added")
    if "ancre_ici_at" not in stopover_cols:
        await db.execute("ALTER TABLE stopovers ADD COLUMN ancre_ici_at TEXT")
        print("Migration: stopovers.ancre_ici_at added")
    cursor = await db.execute("PRAGMA table_info(mouillage_points)")
    mouillage_cols = {row[1] for row in await cursor.fetchall()}
    for col in ("heading", "depth"):
        if col not in mouillage_cols:
            await db.execute(f"ALTER TABLE mouillage_points ADD COLUMN {col} REAL")
            print(f"Migration: mouillage_points.{col} added")
    cursor = await db.execute("PRAGMA table_info(ship_info)")
    if "gps_bow_distance" not in {row[1] for row in await cursor.fetchall()}:
        await db.execute("ALTER TABLE ship_info ADD COLUMN gps_bow_distance REAL")
        print("Migration: ship_info.gps_bow_distance added")
    # Carte Dimensions (10/12/2026) : sondeur > bas de la quille (l'ancien
    # keel_offset de config.yaml, propre à la machine, passe sur la fiche du
    # navire), surface > sondeur, et hauteur du davier au-dessus de l'eau.
    cursor = await db.execute("PRAGMA table_info(ship_info)")
    ship_cols = {row[1] for row in await cursor.fetchall()}
    for col in ("keel_offset", "transducer_depth", "bow_roller_height"):
        if col not in ship_cols:
            await db.execute(f"ALTER TABLE ship_info ADD COLUMN {col} REAL")
            print(f"Migration: ship_info.{col} added")
            if col == "keel_offset" and get_keel_offset() > 0:
                await db.execute("UPDATE ship_info SET keel_offset = ?", (get_keel_offset(),))
                print("Migration: keel_offset de config.yaml copié sur les navires")

    # La dépense qu'une escale crée dans les Comptes (_sync_stopover_expense) :
    # une au plus par escale, supprimée avec elle.
    cursor = await db.execute("PRAGMA table_info(expenses)")
    if "stopover_id" not in {row[1] for row in await cursor.fetchall()}:
        await db.execute(
            "ALTER TABLE expenses ADD COLUMN stopover_id INTEGER REFERENCES stopovers(id) ON DELETE CASCADE"
        )
        print("Migration: expenses.stopover_id added")
    await db.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS expenses_one_stopover ON expenses(stopover_id)"
        " WHERE stopover_id IS NOT NULL"
    )
    await _stopover_expenses(db)
    await _simplify_tracks(db)

    # Une route est terminée si et seulement si elle a une arrivée : le
    # drapeau suit end_time (voir ROUTE_OPEN_SQL), y compris pour les routes
    # enregistrées avant cette règle.
    cursor = await db.execute(
        f"UPDATE routes SET finished = {ROUTE_FINISHED_SQL} WHERE finished IS NOT {ROUTE_FINISHED_SQL}"
    )
    if cursor.rowcount:
        print(f"Migration: routes.finished realigned on end_time ({cursor.rowcount})")


# ── Escale → dépense ──
# Une escale qui a un coût (son Total) crée sa dépense dans les Comptes, et en
# reste la référence : chaque enregistrement de l'escale la réécrit, la vider
# de son Total ou la supprimer l'efface (ON DELETE CASCADE). Dans les Comptes,
# cette dépense ne se modifie ni ne se supprime (update_expense, delete_expense) ;
# sa fiche renvoie à l'escale et montre les reçus de celle-ci. Type « Escale »,
# ou « Stationnement » pour une escale marquée comme telle (parking).

async def _sync_stopover_expense(db, stopover_id: int, old_date: Optional[str] = None):
    """old_date : la date que l'escale donnait à sa dépense avant cette
    modification (départ, à défaut arrivée). La date se saisit aussi dans les
    Comptes (le jour du paiement) : elle ne suit l'escale que tant qu'elle
    valait cette date-là, ou était vide. Sans old_date (démarrage), la date
    actuelle de l'escale sert de référence, ce qui ne change rien."""
    cursor = await db.execute(
        """SELECT s.id, s.locality, s.name, s.arrival_date, s.departure_date, s.cost, s.parking,
                  c.ship_id
           FROM stopovers s JOIN routes r ON s.route_id = r.id JOIN cruises c ON r.cruise_id = c.id
           WHERE s.id = ?""",
        (stopover_id,),
    )
    s = await cursor.fetchone()
    if s is None:
        return
    s_id, locality, name, arrival, departure, cost, parking, ship_id = s
    if not cost:
        await db.execute("DELETE FROM expenses WHERE stopover_id = ?", (s_id,))
        return
    place = locality or name or "?"
    duree = _sejour(arrival, departure)
    designation = f"{'Stationnement' if parking else 'Escale'} {place}" + (f" — {duree}" if duree else "")
    supplier = " - ".join(dict.fromkeys(x for x in (locality, name) if x)) or None
    date_ = (departure or arrival or "")[:10] or None
    kind = "Stationnement" if parking else "Escale"
    # Payé se saisit dans les Comptes (un acompte, un reste à payer) : il ne
    # suit le Total que tant qu'il lui était égal (ou vide) ; le solde suit.
    cursor = await db.execute(
        """UPDATE expenses SET date = CASE WHEN date IS NULL OR date = ? THEN ? ELSE date END,
                               designation = ?, supplier = ?, expense_type = ?, ship_id = ?,
                               paid = CASE WHEN paid IS NULL OR ABS(paid - COALESCE(unit_price, 0)) < 0.005
                                           THEN ? ELSE paid END,
                               unit_price = ?
           WHERE stopover_id = ?""",
        (old_date or date_, date_, designation, supplier, kind, ship_id, cost, cost, s_id),
    )
    if cursor.rowcount == 0:
        await db.execute(
            """INSERT INTO expenses (date, designation, supplier, unit_price, paid, balance,
                                     expense_type, ship_id, stopover_id)
               VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?)""",
            (date_, designation, supplier, cost, cost, kind, ship_id, s_id),
        )
    else:
        await db.execute("UPDATE expenses SET balance = unit_price - COALESCE(paid, 0) WHERE stopover_id = ?",
                         (s_id,))


async def _stopover_expenses(db):
    """Au démarrage : toute escale qui a un coût et pas encore de dépense en
    reçoit une — les escales saisies avant cette règle, et celles qu'apporte
    un import. Une dépense déjà saisie à la main pour la même escale (même
    navire, même montant, à 3 jours près) lui est reliée au lieu d'être
    doublée. Puis toutes les dépenses d'escale sont réécrites d'après leur
    escale : la règle de _sync_stopover_expense peut changer, l'escale reste
    la référence."""
    cursor = await db.execute(
        """SELECT s.id, s.cost, s.arrival_date, s.departure_date, c.ship_id
           FROM stopovers s JOIN routes r ON s.route_id = r.id JOIN cruises c ON r.cruise_id = c.id
           WHERE s.cost > 0 AND NOT EXISTS (SELECT 1 FROM expenses e WHERE e.stopover_id = s.id)""")
    linked = created = 0
    for s_id, cost, arrival, departure, ship_id in await cursor.fetchall():
        first, last = (arrival or departure or "")[:10], (departure or arrival or "")[:10]
        match = None
        if first:
            cur = await db.execute(
                """SELECT id FROM expenses
                   WHERE stopover_id IS NULL AND ship_id = ? AND ABS(COALESCE(paid, unit_price) - ?) < 0.01
                     AND date(date) BETWEEN date(?, '-3 days') AND date(?, '+3 days')
                   ORDER BY id LIMIT 1""",
                (ship_id, cost, first, last))
            match = await cur.fetchone()
        if match:
            await db.execute("UPDATE expenses SET stopover_id = ? WHERE id = ?", (s_id, match[0]))
            linked += 1
        else:
            created += 1
    cursor = await db.execute("SELECT stopover_id FROM expenses WHERE stopover_id IS NOT NULL")
    for (s_id,) in await cursor.fetchall():
        await _sync_stopover_expense(db, s_id)
    cursor = await db.execute(
        "SELECT s.id FROM stopovers s WHERE s.cost > 0"
        " AND NOT EXISTS (SELECT 1 FROM expenses e WHERE e.stopover_id = s.id)")
    for (s_id,) in await cursor.fetchall():
        await _sync_stopover_expense(db, s_id)
    if linked or created:
        print(f"Migration: stopover expenses — {created} created, {linked} linked to an existing expense")


TRACK_INTERVAL = 30   # secondes entre deux lectures de la position
TRACK_MIN_METERS = 25  # un point n'est ajouté que si le bateau a bougé d'autant
# Au-delà, un point est un saut du GPS (ou de la source SignalK), pas une
# navigation : le 10/12/2026, la position est passée d'Ancône à Rimini en une
# minute (≈ 3 000 nœuds) et la carte a tiré un trait de 95 km. Voir
# _saut_gps. Large exprès : le simulateur SignalK du Mac avance à ~50 nœuds.
TRACK_MAX_NOEUDS = 100

# Enregistrement automatique de la trace (remis en marche le 30/11/2026).
# Coupé un temps parce qu'il remplissait track_points (un point toutes les
# 30 s, même au port) sur la dernière route ouverte de n'importe quel navire,
# et que les routes supprimées laissaient leurs points (cascades alors
# inactives). Désormais : la route en cours de la croisière en cours, un point
# seulement si le bateau a bougé de TRACK_MIN_METERS, et la trace simplifiée à
# l'arrivée (_simplifier_trace).
TRACK_RECORDING = True


def _metres(lat1, lon1, lat2, lon2) -> float:
    """Distance en mètres, à plat — assez juste pour quelques dizaines de mètres."""
    k = 111320.0
    return math.hypot((lon2 - lon1) * k * math.cos(math.radians((lat1 + lat2) / 2)), (lat2 - lat1) * k)


# Le point refusé comme saut, par (table, route) : si la lecture suivante est
# plausible depuis lui, la nouvelle position est confirmée (vraie source
# changée, GPS revenu juste) et l'enregistrement reprend de là.
_sauts_en_attente: dict = {}


async def _saut_gps(db, table: str, route_id: int, lat: float, lon: float, now: datetime) -> bool:
    """Vrai si la position lue est à écarter : depuis le dernier point de la
    route dans `table` (track_points ou mouillage_points), elle supposerait
    plus de TRACK_MAX_NOEUDS. Un saut confirmé par la lecture suivante est
    accepté — sinon un vrai changement de position bloquerait la trace."""
    cle = (table, route_id)
    cursor = await db.execute(
        f"SELECT lat, lon, timestamp FROM {table} WHERE route_id = ? ORDER BY id DESC LIMIT 1", (route_id,))
    dernier = await cursor.fetchone()

    def vitesse(lat0, lon0, quand):
        secondes = max((now - quand).total_seconds(), TRACK_INTERVAL)
        return _metres(lat0, lon0, lat, lon) / secondes * 3600 / 1852

    try:
        quand = datetime.fromisoformat(str(dernier[2]).replace(" ", "T")) if dernier else None
    except ValueError:
        quand = None
    if quand is None or vitesse(dernier[0], dernier[1], quand) <= TRACK_MAX_NOEUDS:
        _sauts_en_attente.pop(cle, None)
        return False
    attente = _sauts_en_attente.get(cle)
    if attente and vitesse(*attente) <= TRACK_MAX_NOEUDS:
        _sauts_en_attente.pop(cle, None)
        print(f"Trace : nouvelle position confirmée après un saut (route {route_id})")
        return False
    _sauts_en_attente[cle] = (lat, lon, now)
    return True


async def _route_a_tracer(db, avec_heure: bool = False):
    """La route dont on enregistre la trace : sur chaque navire, la dernière
    route non arrivée (sans heure d'arrivée) de sa croisière en cours, déjà
    partie ; parmi les navires, la plus récemment partie. None s'il n'y en a
    pas — au port, entre deux routes, ou sans croisière en cours. Une tâche de
    fond n'a pas de cookie de navire : un Pi sert un bateau, mais la base peut
    en contenir d'autres (anciens, essais)."""
    maintenant = datetime.now().strftime("%Y-%m-%dT%H:%M")
    meilleure = None
    cursor = await db.execute("SELECT id FROM ship_info")
    for (ship_id,) in await cursor.fetchall():
        cruise_id = await _current_cruise_id(db, ship_id)
        if cruise_id is None:
            continue
        cursor = await db.execute(
            "SELECT id, COALESCE(start_time, created_at) AS debut FROM routes "
            "WHERE cruise_id = ? AND COALESCE(end_time, '') = '' "
            "AND replace(substr(COALESCE(start_time, created_at, ''), 1, 16), ' ', 'T') <= ? "
            "ORDER BY debut DESC, id DESC LIMIT 1",
            (cruise_id, maintenant),
        )
        row = await cursor.fetchone()
        if row:
            debut = (row[1] or '')[:16].replace(' ', 'T')
            if meilleure is None or debut > meilleure[1]:
                meilleure = (row[0], debut)
    if avec_heure:
        return meilleure
    return meilleure[0] if meilleure else None


# Trace au mouillage (09/12/2026, décidé avec l'utilisateur) : pour voir si
# l'on chasse, sans alarme (une app sur le téléphone s'en charge, le Pi n'a pas
# de son). Enregistrée dès l'arrivée d'une route, toutes les TRACK_INTERVAL
# secondes et sans seuil de distance (l'évitage tient en quelques dizaines de
# mètres) ; gardée seulement si l'escale de la route est d'un de ces types —
# tant qu'elle n'en a pas, ou pas de type, les points attendent. Jetable : un
# mouillage confirmé efface les précédents (_purger_mouillages).
MOUILLAGE_TYPES = ("Mouillage", "Bouée")
_MOUILLAGE_SQL = ", ".join(f"'{t}'" for t in MOUILLAGE_TYPES)


async def _route_au_mouillage(db, avec_heure: bool = False):
    """La route arrivée au bout de laquelle le bateau attend : sur chaque
    navire, la dernière route déjà partie de sa croisière en cours, si elle
    est arrivée et que son escale n'est pas d'un autre type (port, marina) ;
    parmi les navires, la plus récemment arrivée. None en route, au port,
    sans croisière en cours — et dès que la route suivante est partie."""
    maintenant = datetime.now().strftime("%Y-%m-%dT%H:%M")
    meilleure = None
    cursor = await db.execute("SELECT id FROM ship_info")
    for (ship_id,) in await cursor.fetchall():
        cruise_id = await _current_cruise_id(db, ship_id)
        if cruise_id is None:
            continue
        cursor = await db.execute(
            "SELECT id, replace(substr(COALESCE(end_time, ''), 1, 16), ' ', 'T') AS fin FROM routes "
            "WHERE cruise_id = ? "
            "AND replace(substr(COALESCE(start_time, created_at, ''), 1, 16), ' ', 'T') <= ? "
            "ORDER BY COALESCE(start_time, created_at) DESC, id DESC LIMIT 1",
            (cruise_id, maintenant),
        )
        row = await cursor.fetchone()
        if not row or not row[1] or row[1] > maintenant:
            continue
        cursor = await db.execute(
            f"SELECT 1 FROM stopovers WHERE route_id = ? AND COALESCE(type, '') <> '' "
            f"AND type NOT IN ({_MOUILLAGE_SQL}) LIMIT 1", (row[0],))
        if await cursor.fetchone():
            continue
        if meilleure is None or row[1] > meilleure[1]:
            meilleure = (row[0], row[1])
    if avec_heure:
        return meilleure
    return meilleure[0] if meilleure else None


async def _a_enregistrer(db) -> tuple:
    """(route en navigation, route au mouillage) : l'une des deux au plus,
    ou aucune. Il n'y a qu'un GPS, celui du bateau qui porte le Pi, mais la
    base peut contenir d'autres navires, chacun avec sa croisière en cours :
    l'événement le plus récent l'emporte — un départ (_route_a_tracer) ou
    une arrivée (_route_au_mouillage). Le 10/12/2026, une route d'essai
    restée ouverte sur un autre navire empêchait d'enregistrer un mouillage."""
    route = await _route_a_tracer(db, avec_heure=True)
    mouillage = await _route_au_mouillage(db, avec_heure=True)
    if route and mouillage:
        if mouillage[1] >= route[1]:
            route = None
        else:
            mouillage = None
    return (route[0] if route else None), (mouillage[0] if mouillage else None)


async def _purger_mouillages(db, route_id: Optional[int]) -> None:
    """Efface les points qui ne servent plus : ceux d'une route dont l'escale
    a pris un autre type que MOUILLAGE_TYPES, et, quand la route en cours
    (route_id) est confirmée au mouillage, ceux de toutes les autres — le
    mouillage précédent reste visible jusqu'au suivant. Ne valide pas."""
    await db.execute(
        f"DELETE FROM mouillage_points WHERE route_id IN (SELECT route_id FROM stopovers "
        f"WHERE COALESCE(type, '') <> '' AND type NOT IN ({_MOUILLAGE_SQL}))")
    if route_id is not None:
        cursor = await db.execute(
            f"SELECT 1 FROM stopovers WHERE route_id = ? AND type IN ({_MOUILLAGE_SQL}) LIMIT 1", (route_id,))
        if await cursor.fetchone():
            await db.execute("DELETE FROM mouillage_points WHERE route_id <> ?", (route_id,))


async def _simplifier_trace(db, route_id: int) -> None:
    """Douglas-Peucker (import_gpx.simplifier) sur la trace d'une route, dans
    l'ordre d'enregistrement : à l'arrivée, et une fois pour les traces
    importées avant la simplification (_simplify_tracks). Ne valide pas."""
    cursor = await db.execute(
        "SELECT id, lat, lon FROM track_points WHERE route_id = ? ORDER BY id", (route_id,)
    )
    points = [tuple(p) for p in await cursor.fetchall()]
    gardes = {p[0] for p in import_gpx.simplifier(points)}
    await db.executemany(
        "DELETE FROM track_points WHERE id = ?",
        [(p[0],) for p in points if p[0] not in gardes],
    )


async def track_recorder_loop():
    """Toutes les TRACK_INTERVAL secondes, la position lue sur SignalK devient
    un point de la route en cours (_route_a_tracer), si le bateau a bougé
    d'au moins TRACK_MIN_METERS depuis le dernier point de cette route — ou,
    arrivé, un point de la trace au mouillage (_route_au_mouillage).
    Toute erreur est avalée : l'enregistreur ne doit jamais arrêter l'app."""
    while True:
        await asyncio.sleep(TRACK_INTERVAL)
        try:
            async with connect() as db:
                route_id, mouillage_id = await _a_enregistrer(db)
                await _purger_mouillages(db, mouillage_id)
                await db.commit()
            if route_id is None and mouillage_id is None:
                continue
            if mouillage_id is not None:
                async with connect() as db:
                    quille = await _ecart_quille(db, route_id=mouillage_id)
                point = await asyncio.to_thread(get_mouillage, quille)
                if point is None:
                    continue
                async with connect() as db:
                    if await _saut_gps(db, "mouillage_points", mouillage_id,
                                       point["lat"], point["lon"], datetime.now()):
                        continue
                    await db.execute(
                        "INSERT INTO mouillage_points (route_id, timestamp, lat, lon, heading, depth) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (mouillage_id, datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
                         point["lat"], point["lon"], point["heading"], point["depth"]),
                    )
                    await db.commit()
                continue
            position = await asyncio.to_thread(get_position)
            if position is None:
                continue
            lat, lon = position
            async with connect() as db:
                cursor = await db.execute(
                    "SELECT lat, lon FROM track_points WHERE route_id = ? ORDER BY id DESC LIMIT 1",
                    (route_id,),
                )
                dernier = await cursor.fetchone()
                if dernier and _metres(dernier[0], dernier[1], lat, lon) < TRACK_MIN_METERS:
                    continue
                if await _saut_gps(db, "track_points", route_id, lat, lon, datetime.now()):
                    continue
                now = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
                await db.execute(
                    "INSERT INTO track_points (route_id, timestamp, lat, lon) VALUES (?, ?, ?, ?)",
                    (route_id, now, lat, lon),
                )
                await db.commit()
        except Exception as e:
            print(f"Track recorder error: {e}")


# Baromètre enregistreur : un relevé toutes les 10 minutes, assez pour la
# tendance sur 3 heures (6 par heure, ~52 000 lignes par an).
METEO_INTERVAL = 600


async def meteo_recorder_loop():
    """Toutes les METEO_INTERVAL secondes, pression et température de l'eau
    lues sur SignalK vont dans meteo_mesures — sans condition de route ni de
    croisière. Rien n'est écrit quand le serveur ne répond pas ou ne publie
    ni l'une ni l'autre. Comme pour la trace, toute erreur est avalée."""
    while True:
        try:
            mesure = await asyncio.to_thread(get_meteo)
            if mesure and (mesure["pressure"] is not None or mesure["water_temp"] is not None):
                async with connect() as db:
                    await db.execute(
                        "INSERT INTO meteo_mesures (timestamp, pressure, water_temp) VALUES (?, ?, ?)",
                        (datetime.now().strftime("%Y-%m-%dT%H:%M:%S"), mesure["pressure"], mesure["water_temp"]),
                    )
                    await db.commit()
        except Exception as e:
            print(f"Meteo recorder error: {e}")
        try:
            await _maj_alerte_baro()
        except Exception as e:
            print(f"Baro alert error: {e}")
        await asyncio.sleep(METEO_INTERVAL)


@asynccontextmanager
async def lifespan(app: FastAPI):
    migrer_config()
    await init_db()
    print("Database initialized")
    _start_place_lookup()
    taches = [asyncio.create_task(meteo_recorder_loop())]
    if TRACK_RECORDING:
        taches.append(asyncio.create_task(track_recorder_loop()))
    else:
        print("Automatic GPS recording disabled")
    yield
    for t in taches:
        t.cancel()
    for t in taches:
        try:
            await t
        except asyncio.CancelledError:
            pass


app = FastAPI(lifespan=lifespan)


# ── Photo storage ─────────────────────────────────────────────────────────────

# Uploaded images live in IMG/ and are served under the same name, so the
# photo_path stored in the database ("/IMG/20260825-143002_coucher.jpg") is
# directly usable as an <img src>. Photos entered as an external URL still
# work: nothing rewrites photo_path, the upload just fills it in.
IMG_DIR = Path(__file__).parent / "IMG"
IMG_URL = "/IMG"
IMG_SUFFIXES = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".heif"}

IMG_DIR.mkdir(exist_ok=True)
# Pas de montage StaticFiles pour IMG/ : ses fichiers (factures, documents,
# photos des équipiers) passent par la route serve_img, plus bas, qui exige une
# connexion et le droit de la rubrique (IMG_FOLDER_SECTIONS).

# Icônes du site (onglet, écran d'accueil de l'iPad, Android). Contrairement à
# IMG/, le dossier est suivi par git : c'est du code, pas des données, et il
# doit arriver sur le Pi avec le reste. Les pages les déclarent dans base.html.
ICONS_DIR = Path(__file__).parent / "icons"
app.mount("/icons", StaticFiles(directory=ICONS_DIR), name="icons")

# Bibliothèques tierces servies par l'app elle-même plutôt que par un CDN, pour
# marcher sans Internet en mer : PDF.js (vendor/pdfjs, version dans VERSION),
# la visionneuse des PDF de base.html — sur iPad, un PDF posé dans la page
# n'affiche que sa première page ; Leaflet (vendor/leaflet, idem), les cartes.
VENDOR_DIR = Path(__file__).parent / "vendor"
app.mount("/vendor", StaticFiles(directory=VENDOR_DIR), name="vendor")


# Deux fichiers que les navigateurs vont chercher d'eux-mêmes à la racine,
# sans lire les <link> de la page : /favicon.ico (onglet, historique, favoris)
# et /apple-touch-icon.png (iPad, « Sur l'écran d'accueil »). Sans ces routes,
# ils tombent sur un 404 à chaque visite.
@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    return FileResponse(ICONS_DIR / "favicon.ico")


@app.get("/apple-touch-icon.png", include_in_schema=False)
@app.get("/apple-touch-icon-precomposed.png", include_in_schema=False)
async def apple_touch_icon():
    return FileResponse(ICONS_DIR / "apple-touch-icon.png")


# Factures et reçus des comptes : un sous-dossier d'IMG/, et non un dossier à
# part, pour que backup.py (miroir de tout IMG/) et copy_db.sh (scp -r IMG/)
# les emportent sans changement, et que le montage /IMG les serve déjà.
# Comme les photos, rien ne les supprime : remplacer le document d'une dépense
# ou supprimer la dépense laisse le fichier, qu'une base restaurée peut encore
# désigner.
# « Invoices-Receipts » et non « Invoices&Receipts » : un & non protégé coupe
# une commande tapée dans un terminal (ls IMG/Invoices&Receipts lance « ls
# IMG/Invoices » en arrière-plan), et ce dossier se manipule à la main sur le
# Pi. L'ancien nom, factures, est repris au démarrage par _rename_doc_folder.
DOC_SUBDIR = "Invoices-Receipts"
OLD_DOC_SUBDIR = "factures"
DOC_SUFFIXES = IMG_SUFFIXES | {".pdf"}
# Plafond par fichier : un ticket photographié fait 3 à 5 Mo, un PDF scanné
# rarement plus de 10. Au-delà c'est une erreur, qui remplirait la carte SD.
DOC_MAX_BYTES = 20 * 1024 * 1024
(IMG_DIR / DOC_SUBDIR).mkdir(exist_ok=True)

# Photos des équipiers : leur propre sous-dossier d'IMG/, pour la même raison
# que les factures (sauvegarde et montage /IMG sans rien changer). Celles
# enregistrées avant sont déplacées au démarrage par _move_photos.
CREW_SUBDIR = "SailingCrew"
(IMG_DIR / CREW_SUBDIR).mkdir(exist_ok=True)
# Photos des tâches, protégées par la rubrique « todo ». Jusqu'au 29/10/2026
# elles allaient à la racine d'IMG/ ; _move_photos les y reprend.
TODO_SUBDIR = "To-Do"
(IMG_DIR / TODO_SUBDIR).mkdir(exist_ok=True)
SHIP_PHOTO_SUBDIR = "Navire"
(IMG_DIR / SHIP_PHOTO_SUBDIR).mkdir(exist_ok=True)

# Photos du carnet de voyage, protégées par la rubrique « carnet ».
CARNET_SUBDIR = "Carnet"
(IMG_DIR / CARNET_SUBDIR).mkdir(exist_ok=True)

# Documents du navire, ajoutés depuis sa fiche (section « Documents »). PDF et
# images, comme les factures, mais un plafond plus haut : un manuel moteur en
# PDF dépasse volontiers les 20 Mo d'une facture.
SHIP_DOC_SUBDIR = "Documents"
SHIP_DOC_MAX_BYTES = 50 * 1024 * 1024
(IMG_DIR / SHIP_DOC_SUBDIR).mkdir(exist_ok=True)

# Reçus des escales (reçu du port, photo prise sur place), depuis la fiche de
# l'escale. Protégés par la rubrique croisieres, comme les escales.
STOPOVER_DOC_SUBDIR = "Escales"
(IMG_DIR / STOPOVER_DOC_SUBDIR).mkdir(exist_ok=True)

# Documents d'une croisière (vignette, permis de navigation d'un pays…), depuis
# sa page. Protégés par la rubrique croisieres, comme les escales.
CRUISE_DOC_SUBDIR = "Croisieres"
(IMG_DIR / CRUISE_DOC_SUBDIR).mkdir(exist_ok=True)


async def _save_upload(upload: Optional[UploadFile], suffixes: set, subdir: str = "",
                       max_bytes: Optional[int] = None) -> Optional[str]:
    """Store an uploaded file under IMG/ (or one of its subfolders) and return
    its URL. Returns None when the form was submitted without choosing a file,
    so the caller can fall back to what it already had."""
    if upload is None or not upload.filename:
        return None
    suffix = Path(upload.filename).suffix.lower()
    if suffix not in suffixes:
        raise HTTPException(status_code=400, detail=f"Format de fichier non supporté : {suffix or 'inconnu'}")
    folder = IMG_DIR / subdir if subdir else IMG_DIR
    # Keep a readable name but drop anything that could escape IMG/ or need
    # URL-encoding, and stamp it so two "coucher.jpg" can coexist.
    stem = re.sub(r"[^A-Za-z0-9_-]+", "-", Path(upload.filename).stem).strip("-")[:40] or "fichier"
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    name = f"{stamp}_{stem}{suffix}"
    counter = 1
    while (folder / name).exists():
        name = f"{stamp}_{stem}-{counter}{suffix}"
        counter += 1
    # Un octet de plus que le plafond suffit à savoir qu'il est dépassé, sans
    # charger tout un fichier démesuré en mémoire.
    data = await upload.read(max_bytes + 1 if max_bytes else -1)
    if max_bytes and len(data) > max_bytes:
        raise HTTPException(status_code=413, detail=f"Fichier trop volumineux (plus de {max_bytes // (1024 * 1024)} Mo)")
    await asyncio.to_thread((folder / name).write_bytes, data)
    return f"{IMG_URL}/{subdir + '/' if subdir else ''}{name}"


async def _save_todo_photo(upload: Optional[UploadFile]) -> Optional[str]:
    """Photo d'une tâche, dans IMG/To-Do/."""
    return await _save_upload(upload, IMG_SUFFIXES, TODO_SUBDIR)


async def _save_todo_document(upload: Optional[UploadFile]) -> Optional[str]:
    """Document d'une tâche (image ou PDF), dans IMG/To-Do/ avec ses photos."""
    return await _save_upload(upload, DOC_SUFFIXES, TODO_SUBDIR, DOC_MAX_BYTES)


async def _save_ship_photo(upload: Optional[UploadFile]) -> Optional[str]:
    """Photo du navire, dans IMG/Navire/ (réduite dans le navigateur)."""
    return await _save_upload(upload, IMG_SUFFIXES, SHIP_PHOTO_SUBDIR)


async def _save_crew_photo(upload: Optional[UploadFile]) -> Optional[str]:
    """Photo d'un équipier, dans IMG/SailingCrew/."""
    return await _save_upload(upload, IMG_SUFFIXES, CREW_SUBDIR)


async def _rename_doc_folder(db):
    """IMG/factures/ devient IMG/Invoices-Receipts/, et le chemin des
    documents des dépenses suit.

    Étape de _migrate, rejouée à chaque démarrage. Fichier par fichier plutôt
    qu'un renommage du dossier : le nouveau existe déjà, créé vide au
    chargement du module. Tous les fichiers suivent — c'est le dossier qui
    change de nom —, même ceux qu'aucune dépense ne désigne. Les chemins sont
    réécrits ensuite ; un arrêt entre les deux se rattrape au tour suivant,
    puisque les fichiers déjà déplacés sont sautés et les chemins réécrits
    quoi qu'il arrive. L'ancien dossier, vidé, est retiré."""
    old = IMG_DIR / OLD_DOC_SUBDIR
    if old.is_dir():
        for f in old.iterdir():
            if f.name == ".DS_Store":
                f.unlink()   # métadonnées du Finder, recréées au besoin
            elif not (IMG_DIR / DOC_SUBDIR / f.name).exists():
                f.rename(IMG_DIR / DOC_SUBDIR / f.name)
                print(f"Migration: {OLD_DOC_SUBDIR}/{f.name} → {DOC_SUBDIR}/")
        try:
            old.rmdir()
        except OSError:
            pass   # un fichier homonyme n'a pas pu être déplacé : on le laisse
    old_prefix, new_prefix = f"{IMG_URL}/{OLD_DOC_SUBDIR}/", f"{IMG_URL}/{DOC_SUBDIR}/"
    await db.execute(
        "UPDATE expenses SET document_path = ? || substr(document_path, ?) WHERE document_path LIKE ?",
        (new_prefix, len(old_prefix) + 1, old_prefix + "%"),
    )
    await db.execute(
        "UPDATE expense_documents SET path = ? || substr(path, ?) WHERE path LIKE ?",
        (new_prefix, len(old_prefix) + 1, old_prefix + "%"),
    )


async def _move_expense_documents(db):
    """Le document unique d'une dépense (expenses.document_path) devient une
    ligne d'expense_documents, titrée du nom de son fichier. Étape de
    _migrate, rejouée à chaque démarrage : un chemin déjà repris pour cette
    dépense est sauté. La colonne reste en base, plus rien ne l'écrit."""
    cursor = await db.execute(
        """SELECT id, document_path, COALESCE(date, created_at) FROM expenses e
           WHERE document_path IS NOT NULL AND NOT EXISTS (
               SELECT 1 FROM expense_documents d WHERE d.expense_id = e.id AND d.path = e.document_path)"""
    )
    for expense_id, path, when in await cursor.fetchall():
        await db.execute(
            "INSERT INTO expense_documents (expense_id, title, path, created_at) VALUES (?, ?, ?, ?)",
            (expense_id, _doc_title(path.rsplit("/", 1)[-1]), path, when),
        )
        print(f"Migration: document de la dépense {expense_id} → expense_documents")


def _doc_title(filename: str) -> str:
    """Titre par défaut d'un document : le nom du fichier sans extension ni
    l'horodatage que _save_upload lui a ajouté (20261026-164900_)."""
    return re.sub(r"^\d{8}-\d{6}[-_]", "", Path(filename).stem)


async def _simplify_tracks(db):
    """Une fois pour toutes : les traces déjà importées réduites comme le
    sont désormais les nouvelles (import_gpx.simplifier) — un point par
    seconde rendait les cartes lentes. Copie de la base d'abord, à côté
    d'elle (logbook.db.backup-avant-simplification) ; la marque dans
    app_secrets empêche de recommencer."""
    cursor = await db.execute("SELECT 1 FROM app_secrets WHERE name = 'tracks_simplified'")
    if await cursor.fetchone():
        return
    cursor = await db.execute("SELECT COUNT(*) FROM track_points")
    avant = (await cursor.fetchone())[0]
    if avant:
        await db.commit()
        copie = f"{DATABASE_URL}.backup-avant-simplification"

        def sauver():
            src, dst = sqlite3.connect(DATABASE_URL), sqlite3.connect(copie)
            with dst:
                src.backup(dst)
            dst.close()
            src.close()

        await asyncio.to_thread(sauver)
        cursor = await db.execute("SELECT DISTINCT route_id FROM track_points")
        for (route_id,) in await cursor.fetchall():
            await _simplifier_trace(db, route_id)
        cursor = await db.execute("SELECT COUNT(*) FROM track_points")
        print(f"Migration: track_points simplified, {avant} → {(await cursor.fetchone())[0]} (copy: {copie})")
    await db.execute("INSERT INTO app_secrets (name, value) VALUES ('tracks_simplified', ?)",
                     (datetime.now().strftime("%Y-%m-%d %H:%M:%S"),))
    await db.commit()


async def _migrate_gallery_to_carnet(db):
    """Les photos de l'ancienne galerie (trip_photos) deviennent des
    publications du carnet de voyage, une par photo, son commentaire pour
    texte. Rejouée à chaque démarrage : une photo déjà reprise (même chemin)
    est sautée. Les fichiers ne bougent pas, leur chemin non plus."""
    cursor = await db.execute(
        """SELECT p.photo_path, p.comment, p.lat, p.lon, p.created_at,
                  COALESCE(p.cruise_id, r.cruise_id), c.ship_id
           FROM trip_photos p
           LEFT JOIN routes r ON p.route_id = r.id
           LEFT JOIN cruises c ON c.id = COALESCE(p.cruise_id, r.cruise_id)
           WHERE p.photo_path NOT IN (SELECT photo_path FROM carnet_photos)"""
    )
    rows = await cursor.fetchall()
    if not rows:
        return
    cursor = await db.execute("SELECT MIN(id) FROM ship_info")
    first_ship = (await cursor.fetchone())[0]
    for path, comment, lat, lon, created, cruise_id, ship_id in rows:
        ship_id = ship_id or first_ship
        if ship_id is None:
            continue
        cursor = await db.execute(
            "INSERT INTO carnet_entries (ship_id, cruise_id, text, created_at) VALUES (?, ?, ?, ?)",
            (ship_id, cruise_id, comment, created),
        )
        await db.execute(
            "INSERT INTO carnet_photos (entry_id, photo_path, lat, lon, geo_source, position) "
            "VALUES (?, ?, ?, ?, ?, 0)",
            (cursor.lastrowid, path, lat, lon, "photo" if lat is not None else None),
        )
    print(f"Migration: {len(rows)} photo(s) de la galerie reprise(s) dans le carnet de voyage")


async def _move_photos(db, table: str, subdir: str, label: str):
    """Range dans IMG/<subdir>/ les photos de la table (crew_members ou
    todo_items) restées à la racine d'IMG/, et met leur chemin à jour.

    Étape de _migrate, donc rejouée à chaque démarrage : une photo déjà rangée
    n'est plus concernée. Le fichier est déplacé avant que la base soit
    modifiée ; si l'app s'arrêtait entre les deux, le tour suivant trouve le
    fichier déjà à destination et ne fait que corriger le chemin. Une photo
    introuvable, ou une URL externe, est laissée telle quelle.

    Seules les photos qu'une ligne désigne sont déplacées : un ancien fichier
    qu'aucune ne désigne plus reste où il est, au cas où une sauvegarde
    ancienne de la base y renverrait encore."""
    cursor = await db.execute(
        f"SELECT id, photo_path FROM {table} WHERE photo_path LIKE ?", (IMG_URL + "/%",)
    )
    for row_id, path in await cursor.fetchall():
        name = path[len(IMG_URL) + 1:]
        if "/" in name:
            continue   # déjà dans un sous-dossier
        src, dst = IMG_DIR / name, IMG_DIR / subdir / name
        if src.exists() and not dst.exists():
            src.rename(dst)
        if dst.exists():
            await db.execute(
                f"UPDATE {table} SET photo_path = ? WHERE id = ?",
                (f"{IMG_URL}/{subdir}/{name}", row_id),
            )
            print(f"Migration: {label} rangée dans {subdir}/ : {name}")


async def _save_ship_document(upload: Optional[UploadFile]) -> Optional[str]:
    """Document du navire (image ou PDF), dans IMG/Documents/."""
    return await _save_upload(upload, DOC_SUFFIXES, SHIP_DOC_SUBDIR, SHIP_DOC_MAX_BYTES)


async def _save_stopover_document(upload: Optional[UploadFile]) -> Optional[str]:
    """Reçu ou document d'une escale (image ou PDF), dans IMG/Escales/."""
    return await _save_upload(upload, DOC_SUFFIXES, STOPOVER_DOC_SUBDIR, DOC_MAX_BYTES)


async def _save_cruise_document(upload: Optional[UploadFile]) -> Optional[str]:
    """Document d'une croisière (image ou PDF), dans IMG/Croisieres/."""
    return await _save_upload(upload, DOC_SUFFIXES, CRUISE_DOC_SUBDIR, DOC_MAX_BYTES)


async def _save_document(upload: Optional[UploadFile]) -> Optional[str]:
    """Facture ou reçu d'une dépense (image ou PDF), dans IMG/Invoices-Receipts/."""
    return await _save_upload(upload, DOC_SUFFIXES, DOC_SUBDIR, DOC_MAX_BYTES)


# ── Ship helpers ──────────────────────────────────────────────────────────────

def get_current_ship_id(request: Request) -> int:
    try:
        return int(request.cookies.get('ship_id', 1))
    except (ValueError, TypeError):
        return 1


async def _ecart_quille(db, ship_id=None, route_id=None):
    """L'écart sondeur > bas de la quille de la fiche du navire (carte
    Dimensions), à passer à get_sensor_data / get_mouillage — le navire donné,
    ou celui de la route. None quand la fiche n'en a pas : utils prend alors
    celui de config.yaml."""
    if route_id is not None:
        cursor = await db.execute(
            """SELECT sh.keel_offset FROM routes r JOIN cruises c ON c.id = r.cruise_id
               JOIN ship_info sh ON sh.id = c.ship_id WHERE r.id = ?""", (route_id,))
    else:
        cursor = await db.execute("SELECT keel_offset FROM ship_info WHERE id = ?", (ship_id,))
    row = await cursor.fetchone()
    return row[0] if row else None


async def _fetch_ship(db, ship_id: int):
    """Return the requested ship, falling back to the first ship if not found."""
    cursor = await db.execute("SELECT * FROM ship_info WHERE id = ?", (ship_id,))
    ship = await cursor.fetchone()
    if ship is None:
        cursor = await db.execute("SELECT * FROM ship_info ORDER BY id LIMIT 1")
        ship = await cursor.fetchone()
    return ship


@app.middleware("http")
async def attach_ship_name(request: Request, call_next):
    """Expose the current ship's name to every template as request.state.ship_name.

    base.html shows it in the footer on every page, and only the /ship/*
    handlers pass `current_ship` in their context — threading it through the
    other thirty would be worse than one small query here.
    """
    request.state.ship_name = None
    if not request.url.path.startswith("/api/"):
        async with connect() as db:
            db.row_factory = aiosqlite.Row
            ship = await _fetch_ship(db, get_current_ship_id(request))
            if ship is not None:
                request.state.ship_name = ship["name"]
    return await call_next(request)


# ── Mise à jour en direct ─────────────────────────────────────────────────────

# Plusieurs appareils (iPad au cockpit, MacBook à la table à cartes) affichent le
# même serveur. Les pages sont rendues côté serveur, donc une saisie faite
# ailleurs n'apparaît pas tant qu'on ne recharge pas. Chaque page ouverte tient
# donc un flux /api/changes, sur lequel le serveur pousse un numéro de révision ;
# quand il change, le navigateur recharge.
#
# Un seul compteur global, sans granularité par écran : un bateau, une poignée de
# pages, et un rechargement est exactement ce dont une page rendue côté serveur a
# besoin. Ça suppose *un seul* processus uvicorn — c'est le cas ici (run.sh et
# nautibook.service lancent un worker unique) ; avec plusieurs workers il faudrait
# sortir le compteur du processus.
_revision = 0
_revision_changed = asyncio.Event()

# Sans trafic, une ligne de commentaire toutes les 20 s garde la connexion
# ouverte (et permet au navigateur de repérer un serveur tombé).
LIVE_PING = 20


def _bump_revision() -> None:
    """Signale aux autres appareils que la base a changé."""
    global _revision
    _revision += 1
    # set() puis clear() : un « pulse ». set() réveille tous les attendeurs
    # présents de façon synchrone, donc le clear() qui suit ne les rendort pas,
    # et l'événement repart à zéro pour le tour suivant.
    _revision_changed.set()
    _revision_changed.clear()


# Le journal des modifications a sa propre révision : une écriture notée met à
# jour la pastille des pages ouvertes sans les recharger (événement « modifs »
# de /api/changes). Recharger ne convenait pas : les fiches qui s'enregistrent
# seules (tâche, dépense, escale) répondent en JSON, sans redirection, donc
# sans _bump_revision — et l'appareil qui écrit se verrait proposer de
# recharger sa propre saisie.
_modifs_revision = 0


def _bump_modifs() -> None:
    global _modifs_revision
    _modifs_revision += 1
    _revision_changed.set()
    _revision_changed.clear()


@app.middleware("http")
async def announce_changes(request: Request, call_next):
    """Incrémente la révision dès qu'une écriture a eu lieu.

    Toutes les mutations de l'app sont de simples posts de formulaire terminés
    par une redirection 303 (aucune écriture ne passe par fetch()), donc un POST
    redirigé est le signal « quelque chose a changé » — et il évite d'aller
    poser un crochet dans la trentaine de handlers.

    Le enregistreur GPS de fond n'appelle pas _bump_revision : un point toutes
    les 30 s rechargerait toutes les pages ouvertes en permanence.
    """
    response = await call_next(request)
    if request.method == "POST" and response.status_code == 303:
        _bump_revision()
    return response


# ── Comptes, rangs et droits ──────────────────────────────────────────────────
#
# Cinq rangs : Amiral (un seul), Capitaine, Matelot — qui ont un compte —, et
# Mousse, qui désigne simplement l'absence de compte : lecture seule, sans
# connexion. « Skipper » n'a rien à voir : c'est une fonction tenue sur une
# croisière (cruise_crew.role), pas un grade.
#
# Les accès suivent la grille arrêtée par l'utilisateur (grille-permissions.csv,
# 01/10/2026) : pour chaque rubrique de l'app et chaque rang, un niveau.
#   caché     : absent du menu, page refusée
#   voir      : lecture seule
#   modifier  : ajouter et corriger (comprend voir)
#   tout      : voir, modifier et supprimer
# Les rubriques « imports » et « rangs » sont tout ou rien.
#
# Une seule règle relie une adresse à un droit (required_permission) : la
# rubrique vient de SECTION_RULES, le niveau de la requête — ouvrir une page,
# c'est voir ; ouvrir un formulaire (…/new, …/edit) ou enregistrer, modifier ;
# …/delete, supprimer. Cette même règle décide du menu (voit), des pages
# refusées (le middleware), de la recherche, et des boutons que base.html
# masque à l'écran : changer un niveau ici change tout cela ensemble.

RANKS = ["amiral", "capitaine", "matelot"]
RANK_LABELS = {"amiral": "Amiral", "capitaine": "Capitaine", "matelot": "Matelot", None: "Mousse"}

LEVELS = {"caché": [], "voir": ["voir"], "modifier": ["voir", "modifier"],
          "tout": ["voir", "modifier", "supprimer"]}

# Rubrique → niveau, pour Mousse (None), Matelot, Capitaine, Amiral.
ACCESS_GRID = {
    #               Mousse    Matelot   Capitaine   Amiral
    "navire":     ("voir",   "voir",   "modifier", "tout"),   # Infos navire, documents
    "todo":       ("voir",   "voir",   "modifier", "tout"),
    "gasoil":     ("voir",   "voir",   "modifier", "tout"),
    "comptes":    ("caché",  "caché",  "voir",     "tout"),
    "contacts":   ("caché",  "caché",  "modifier", "tout"),   # Carnet d'adresses
    "equipiers":  ("voir",   "voir",   "modifier", "tout"),   # nom, contact
    "identite":   ("caché",  "voir",   "modifier", "tout"),   # identité, adresse des équipiers
    "croisieres": ("voir",   "voir",   "modifier", "tout"),   # croisières, routes, escales
    "journal":    ("voir",   "voir",   "modifier", "tout"),   # lignes du journal de bord
    "carnet":     ("voir",   "modifier", "modifier", "tout"),   # Carnet de voyage (ex-Galerie)
    "outils":     ("voir",   "voir",   "modifier", "tout"),   # météo, carte
    "parametres": ("caché",  "caché",  "voir",     "tout"),   # SignalK, sauvegarde
}
YES_NO_GRID = {
    #               Mousse  Matelot  Capitaine  Amiral
    "imports":    (False,  False,   False,     True),
    "rangs":      (False,  False,   False,     True),
    "proprietaires": (False, False,  False,     True),   # ajouter, retirer, voir les parts
    "modifications": (False, False,  True,      True),   # journal des modifications des autres
}
_RANK_COLUMN = {None: 0, "matelot": 1, "capitaine": 2, "amiral": 3}

PERMISSIONS = {
    rank: {f"{section}.{level}" for section, cells in ACCESS_GRID.items()
           for level in LEVELS[cells[col]]}
          | {section for section, cells in YES_NO_GRID.items() if cells[col]}
    for rank, col in _RANK_COLUMN.items()
}

# Champs d'une fiche équipier rangés sous « identité, adresse » : ils suivent la
# rubrique identite, les autres la rubrique equipiers.
IDENTITY_FIELDS = ("birth_date", "birth_place", "nationality", "id_type", "id_number", "id_expiry",
                   "street", "postal_code", "city", "country")

# Adresse → rubrique. Première règle qui convient ; une adresse qu'aucune ne
# couvre est libre (accueil, recherche, connexion…). Des expressions simples,
# valables telles quelles en Python et en JavaScript (base.html les reprend).
SECTION_RULES = [
    (r"^/crew/\d+/become-admiral$", None),             # premier Amiral : libre
    (r"^/ship/(expenses|contacts)/import", "imports"),
    (r"^/cruises/import$", "imports"),
    # La liste d'équipage donne l'identité de chacun : rubrique identite.
    (r"^/cruises/\d+/liste-equipage\.pdf$", "identite"),
    (r"^/carnet/import(/|$)", "imports"),
    (r"^/ship/info/owners(/|$)", "proprietaires"),
    (r"^/ship/(info|documents|new)(/|$)", "navire"),
    (r"^/ship/todo(/|$)", "todo"),
    (r"^/ship/fuel(/|$)", "gasoil"),
    (r"^/ship/expenses(/|$)", "comptes"),
    (r"^/ship/contacts(/|$)", "contacts"),
    (r"^/crew/\d+/(rank|reset-password|username)$", "rangs"),
    (r"^/crew/\d+/field/(" + "|".join(IDENTITY_FIELDS) + r")$", "identite"),
    # Le formulaire complet contient l'identité : il en suit la rubrique.
    (r"^/crew/(new|\d+/edit)$", "identite"),
    (r"^/crew(/|$)", "equipiers"),
    (r"^/routes/\d+/(new-line|quick-line)$", "journal"),
    (r"^/logbook(/|$)", "journal"),
    (r"^/(cruises|routes|stopovers)(/|$)", "croisieres"),
    (r"^/api/(routes|cruises|all-cruises|itinerary)/", "croisieres"),
    (r"^/(carnet|gallery)(/|$)", "carnet"),
    (r"^/tools(/|$)", "outils"),
    # La page Réglages elle-même est ouverte à tous (04/12/2026) : sa taille
    # de l'affichage vaut pour chacun ; ses autres blocs demandent
    # parametres.voir (gabarit), et chacune de ses écritures a sa propre
    # adresse sous /settings/.
    (r"^/modifications(/|$)", "modifications"),
    (r"^/settings$", None),
    (r"^/settings(/|$)", "parametres"),
]
_SECTION_RULES = [(re.compile(rx), section) for rx, section in SECTION_RULES]
# Ouvrir ces pages, c'est déjà modifier : ce sont des formulaires de saisie.
FORM_PAGE_RE = re.compile(r"/(new|edit|new-line)$")
# POST qui n'écrivent rien : tester la connexion SignalK ne fait que lire.
READ_ONLY_POSTS = ("/settings/test-signalk",)


def required_permission(method: str, path: str) -> Optional[str]:
    """Le droit qu'exige cette requête, ou None si elle est libre."""
    for rx, section in _SECTION_RULES:
        if rx.match(path):
            break
    else:
        return None
    if section is None or section in YES_NO_GRID:
        return section
    if method == "POST" and path not in READ_ONLY_POSTS:
        return f"{section}.supprimer" if path.endswith("/delete") else f"{section}.modifier"
    return f"{section}.modifier" if FORM_PAGE_RE.search(path) else f"{section}.voir"


SESSION_COOKIE = "nb_session"
SESSION_DAYS = 30
# Écritures permises sans être connecté : se connecter, récupérer l'Amiral,
# le tout premier réglage du serveur SignalK, devenir le premier Amiral
# (become_admiral vérifie lui-même qu'aucun compte n'existe encore), et
# changer de navire.
OPEN_POST_PATHS = ("/login", "/recover", "/setup")
# Changer de navire ne pose qu'un cookie : un Mousse peut le faire.
OPEN_POST_PATTERN = re.compile(r"^/(crew/\d+/become-admiral|ship/select/\d+)$")
# Ni session ni contrôle pour les icônes et le flux en direct : publics, et le
# flux reste ouvert en permanence. Les fichiers d'IMG/, eux, sont contrôlés.
NO_SESSION_PREFIXES = ("/icons", "/favicon", "/apple-touch-icon", "/api/changes")


def can(user: Optional[dict], permission: str) -> bool:
    """L'utilisateur (None = Mousse) a-t-il ce droit ?"""
    return permission in PERMISSIONS.get(user["rank"] if user else None, set())


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def _session_user(token: str) -> Optional[dict]:
    """L'utilisateur d'un jeton de session encore valide, ou None."""
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            """SELECT u.id, u.username, u.rank, u.crew_member_id, m.first_name, m.last_name, m.photo_path, m.photo_crop
               FROM sessions s JOIN users u ON s.user_id = u.id
               JOIN crew_members m ON u.crew_member_id = m.id
               WHERE s.token_hash = ? AND s.expires_at > ?""",
            (_token_hash(token), datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        )
        row = await cursor.fetchone()
    return dict(row) if row else None


async def _start_session(db, user_id: int) -> str:
    """Nouvelle session pour cet utilisateur ; renvoie le jeton du cookie."""
    token = secrets.token_urlsafe(32)
    now = datetime.now()
    await db.execute(
        "INSERT INTO sessions (token_hash, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
        (_token_hash(token), user_id, now.strftime("%Y-%m-%d %H:%M:%S"),
         (now + timedelta(days=SESSION_DAYS)).strftime("%Y-%m-%d %H:%M:%S")),
    )
    # Ménage au passage : les sessions expirées ne servent plus à rien.
    await db.execute("DELETE FROM sessions WHERE expires_at <= ?", (now.strftime("%Y-%m-%d %H:%M:%S"),))
    return token


def _set_session_cookie(response, token: str):
    # HttpOnly : invisible au JavaScript de la page. SameSite=Lax : le
    # navigateur ne l'envoie pas avec un formulaire posté depuis un autre site,
    # ce qui ferme la porte aux écritures déclenchées à distance. Pas de Secure :
    # l'app est servie en HTTP sur le wifi du bord (risque accepté).
    response.set_cookie(SESSION_COOKIE, token, max_age=SESSION_DAYS * 24 * 3600,
                        httponly=True, samesite="lax")


def _safe_next(path: Optional[str], default: str = "/") -> str:
    """Une page de l'app où revenir — jamais une adresse extérieure, que ce
    paramètre suffirait sinon à imposer (« //ailleurs.com »)."""
    if path and path.startswith("/") and not path.startswith("//"):
        return path
    return default


def _referer_path(request: Request) -> str:
    """La page d'où vient la requête, chemin et paramètres seulement."""
    ref = request.headers.get("referer") or ""
    m = re.match(r"^https?://[^/]+(/[^#]*)?", ref)
    return _safe_next(m.group(1) if m and m.group(1) else None)


@app.middleware("http")
async def require_login_to_write(request: Request, call_next):
    """Charge l'utilisateur connecté (request.state.user, None pour un Mousse)
    et fait respecter les droits : toute écriture exige d'être connecté, et une
    page réservée exige son droit.

    Toutes les écritures de l'app sont des POST de formulaire : vérifier la
    méthode ici couvre les quelque cent routes d'un coup, y compris celles
    qu'on ajoutera. Déclaré après announce_changes, donc exécuté avant lui :
    une écriture refusée n'est pas annoncée aux autres pages."""
    path = request.url.path
    request.state.user = None
    if path.startswith(NO_SESSION_PREFIXES):
        return await call_next(request)
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        request.state.user = await _session_user(token)
    user = request.state.user

    if request.method == "POST" and user is None and not (
        path in OPEN_POST_PATHS or OPEN_POST_PATTERN.match(path)
    ):
        # Retour, après connexion, sur la page où l'on voulait enregistrer.
        # La saisie elle-même est perdue : elle n'est pas gardée en route.
        return RedirectResponse(
            url=f"/login?ecrire=1&next={quote(_referer_path(request))}", status_code=303
        )

    permission = required_permission(request.method, path)
    if permission and not can(user, permission):
        if user is None:
            return RedirectResponse(url=f"/login?next={quote(path)}", status_code=303)
        return templates.TemplateResponse(
            "auth/forbidden.html",
            {"request": request, "active_section": None, "rang": RANK_LABELS[user["rank"]]},
            status_code=403,
        )
    # La pastille de l'onglet Carnets, pour les pages (pas les fichiers ni l'API).
    if user and request.method == "GET" and not path.startswith((IMG_URL, "/api", "/vendor")):
        request.state.carnet_nouveaux = await _carnet_nouveaux_compte(
            user["crew_member_id"], get_current_ship_id(request))
        if can(user, "modifications"):
            request.state.modifs_nouvelles = await _modifs_nouvelles_compte(user)
    # Écriture d'un Capitaine ou d'un Matelot : notée au journal des
    # modifications. Ce qui va disparaître est nommé avant l'écriture.
    trace = None
    # (Toute écriture est suivie, quel que soit le rang : elle signe aussi les
    # fiches qui gardent leur auteur, _modif_signer.)
    if user and request.method == "POST":
        try:
            trace = await _modif_avant(request, path)
        except Exception as exc:   # le journal ne doit jamais bloquer une écriture
            print(f"Journal des modifications (avant) : {exc!r}")
    response = await call_next(request)
    if trace and (response.status_code == 303 or (
            response.status_code == 200
            and response.headers.get("content-type", "").startswith("application/json"))):
        try:
            await _modif_noter(request, user, trace, response.headers.get("location") or "")
        except Exception as exc:
            print(f"Journal des modifications : {exc!r}")
    return response


# ── Journal des modifications ─────────────────────────────────────────────────
#
# L'Amiral et les Capitaines sont prévenus de ce que les autres écrivent
# (06/12/2026) : une pastille sur l'icône du compte, et la page /modifications.
# Seuls les Capitaines et les Matelots sont notés — l'Amiral voit tout,
# personne n'a à le surveiller. Un Capitaine ne voit pas sa propre écriture,
# ni ce qui relève d'une rubrique qui lui est cachée (les Comptes d'un
# Matelot… s'ils lui étaient ouverts).
#
# Tout passe par le middleware require_login_to_write : une écriture est un
# POST terminé par une redirection 303 (ou le JSON des fiches qui
# s'enregistrent seules). MODIFS_REGLES reconnaît l'adresse et dit quelle fiche
# elle touche ; une adresse qu'aucune règle ne reconnaît est notée quand même,
# sous le nom de sa rubrique, avec un lien vers la page d'où l'on écrivait :
# une nouvelle route est couverte sans rien ajouter ici. MODIFS_EXCLUS écarte
# ce qui ferait du bruit ou n'est pas une donnée : les lignes de journal
# écrites en navigation (corriger une ligne existante, elle, est notée — choix
# de l'utilisateur), les commentaires du Carnet (ils ont leur pastille), la
# connexion, les Réglages, les aperçus d'import.
#
# Suppressions : la fiche n'existe plus après coup, son nom est donc lu avant
# l'écriture (_modif_avant), et les lignes plus anciennes qui la concernaient
# perdent leur lien.

MODIFS_AUTEURS = ("capitaine", "matelot")
MODIFS_GROUPE_MINUTES = 60

MODIFS_EXCLUS = re.compile(
    r"^/(login|logout|recover|setup|account/|settings(/|$)|ship/select/"
    r"|crew/\d+/(become-admiral|rank|reset-password|username)$"
    r"|routes/\d+/(new-line|quick-line)$"
    r"|carnet/(\d+/comments|comments/)"
    r"|(carnet|cruises|ship/contacts|ship/expenses)/import$"
    r"|cruises/\d+/gpx/new$"
    r"|modifications/)"
)

# Les fiches : comment les nommer. La requête reçoit l'id et rend
# (nom, navire, adresse).
MODIFS_FICHES = {
    "depense": ("la dépense", """SELECT COALESCE(NULLIF(designation, ''), supplier, 'sans désignation'),
                                        ship_id, '/ship/expenses/' || id FROM expenses WHERE id = ?"""),
    "escale": ("l'escale", """SELECT COALESCE(s.locality || ' — ' || s.name, s.locality, s.name, 'sans nom'),
                                     c.ship_id, '/stopovers/' || s.id || '/edit'
                              FROM stopovers s JOIN routes r ON s.route_id = r.id
                              JOIN cruises c ON r.cruise_id = c.id WHERE s.id = ?"""),
    "tache": ("la tâche", "SELECT COALESCE(title, 'sans titre'), ship_id, '/ship/todo/' || id || '/edit' FROM todo_items WHERE id = ?"),
    "contact": ("le contact", "SELECT COALESCE(company, contact_name, 'sans nom'), ship_id, '/ship/contacts/' || id FROM contacts WHERE id = ?"),
    "equipier": ("la fiche équipier de", """SELECT TRIM(COALESCE(first_name, '') || ' ' || COALESCE(last_name, '')),
                                                   NULL, '/crew/' || id FROM crew_members WHERE id = ?"""),
    "croisiere": ("la croisière", "SELECT COALESCE(name, 'sans nom'), ship_id, '/cruises/' || id FROM cruises WHERE id = ?"),
    "route": ("la route", """SELECT COALESCE(r.departure_location, '?') || ' → ' || COALESCE(r.destination_location, '?')
                                    || COALESCE(' (' || c.name || ')', ''),
                                    c.ship_id, '/routes/' || r.id
                             FROM routes r JOIN cruises c ON r.cruise_id = c.id WHERE r.id = ?"""),
    "ligne": ("la ligne du journal", """SELECT strftime('%d/%m/%Y %H:%M', l.timestamp) || ' · '
                                               || COALESCE(r.departure_location, '?') || ' → ' || COALESCE(r.destination_location, '?'),
                                               c.ship_id, '/routes/' || r.id || '#ligne-' || l.id
                                        FROM logbook_lines l JOIN routes r ON l.route_id = r.id
                                        JOIN cruises c ON r.cruise_id = c.id WHERE l.id = ?"""),
    "plein": ("le plein", """SELECT strftime('%d/%m/%Y', date) || COALESCE(' · ' || REPLACE(printf('%g', liters), '.', ',') || ' L', ''),
                                    ship_id, '/ship/fuel' FROM fuel_fills WHERE id = ?"""),
    "navire": ("la fiche du navire", "SELECT COALESCE(name, 'sans nom'), id, '/ship/info' FROM ship_info WHERE id = ?"),
    "carnet": ("le post du Carnet", """SELECT COALESCE(NULLIF(substr(REPLACE(COALESCE(text, ''), char(10), ' '), 1, 50), ''), 'photos'),
                                              ship_id, '/carnet?croisiere=' || COALESCE(cruise_id, 'tout') || '#publication-' || id
                                       FROM carnet_entries WHERE id = ?"""),
    "itineraire": ("l'itinéraire", "SELECT COALESCE(name, 'sans nom'), ship_id, '/cruises/itinerary/' || id FROM itineraries WHERE id = ?"),
}
# Les éléments d'une fiche (documents joints, photos, étapes…) : la requête
# rend (id de la fiche, nom de l'élément).
MODIFS_ELEMENTS = {
    "doc_depense": ("depense", "SELECT expense_id, title FROM expense_documents WHERE id = ?"),
    "doc_escale": ("escale", "SELECT stopover_id, title FROM stopover_documents WHERE id = ?"),
    "doc_tache": ("tache", "SELECT todo_id, title FROM todo_documents WHERE id = ?"),
    "doc_croisiere": ("croisiere", "SELECT cruise_id, title FROM cruise_documents WHERE id = ?"),
    "doc_navire": ("navire", "SELECT ship_id, title FROM ship_documents WHERE id = ?"),
    "proprietaire": ("navire", """SELECT o.ship_id, TRIM(COALESCE(m.first_name, '') || ' ' || COALESCE(m.last_name, ''))
                                  FROM ship_owners o JOIN crew_members m ON o.crew_member_id = m.id WHERE o.id = ?"""),
    "photo_carnet": ("carnet", "SELECT entry_id, NULL FROM carnet_photos WHERE id = ?"),
    "etape": ("itineraire", """SELECT itinerary_id, COALESCE(departure, '?') || ' → ' || COALESCE(arrival, '?')
                               FROM itinerary_stages WHERE id = ?"""),
}
# Les tables où une création prend son id (le plus grand après l'écriture).
MODIFS_TABLES = {"depense": "expenses", "escale": "stopovers", "tache": "todo_items", "contact": "contacts",
                 "equipier": "crew_members", "croisiere": "cruises", "route": "routes", "plein": "fuel_fills",
                 "navire": "ship_info", "carnet": "carnet_entries", "itineraire": "itineraries",
                 "ligne": "logbook_lines"}
# Fiches qui gardent qui les a créées et modifiées (created_by, updated_by,
# updated_at), affiché sur leur formulaire. Les lignes du journal le font
# dans leurs propres handlers (_insert_line, _line_stamp).
MODIFS_SIGNES = {"escale": "stopovers", "depense": "expenses", "tache": "todo_items"}


async def _modif_signer(db, fiche: dict, user: dict):
    """Signe une fiche de MODIFS_SIGNES après une écriture qui l'a changée :
    son auteur à la création, sinon son dernier modificateur."""
    table = MODIFS_SIGNES.get(fiche.get("kind"))
    if not table or fiche.get("ident") is None or fiche["action"] == "supprime":
        return
    quand = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if fiche["action"] == "cree":
        await db.execute(f"UPDATE {table} SET created_by = ?, created_at = ? WHERE id = ?",
                         (user["crew_member_id"], quand, fiche["ident"]))
    else:
        await db.execute(f"UPDATE {table} SET updated_by = ?, updated_at = ? WHERE id = ?",
                         (user["crew_member_id"], quand, fiche["ident"]))


async def _signature(db, table: str, ident: int) -> Optional[str]:
    """« Créée par … le … · modifiée par … le … », sous le titre d'un
    formulaire ; None si on ne sait rien."""
    cursor = await db.execute(
        f"""SELECT TRIM(COALESCE(c.first_name, '') || ' ' || COALESCE(c.last_name, '')), t.created_at,
                   TRIM(COALESCE(u.first_name, '') || ' ' || COALESCE(u.last_name, '')), t.updated_at
            FROM {table} t
            LEFT JOIN crew_members c ON t.created_by = c.id
            LEFT JOIN crew_members u ON t.updated_by = u.id
            WHERE t.id = ?""", (ident,))
    row = await cursor.fetchone()
    if row is None:
        return None
    def quand(d):
        return f" le {d[8:10]}/{d[5:7]}/{d[:4]} à {d[11:16]}" if d and len(d) >= 16 else ""
    morceaux = []
    if row[0]:
        morceaux.append(f"Créée par {row[0]}{quand(row[1])}")
    if row[2] and row[3]:
        morceaux.append(f"{'modifiée' if morceaux else 'Modifiée'} par {row[2]}{quand(row[3])}")
    return " · ".join(morceaux) or None


# Colonnes qui bougent sans que personne les ait saisies : pas des champs modifiés.
MODIFS_COLONNES_IGNOREES = {"id", "created_at", "updated_at", "created_by", "updated_by", "finished", "balance", "photo_crop"}


def _modif_champs_detail(detail: Optional[str]) -> list:
    """Le bloc de la page à surligner pour un élément : ses documents, son
    équipage, ses propriétaires (ids des sections dans les gabarits)."""
    if not detail:
        return []
    if detail.startswith("document"):
        return ["documents"]
    if detail.startswith("équipage"):
        return ["equipage"]
    if detail.startswith(("propriétaire", "part de")):
        return ["proprietaires"]
    return []


async def _modif_cliche(db, kind: str, ident: int) -> Optional[dict]:
    """La ligne de la fiche telle qu'en base, pour comparer avant et après."""
    table = MODIFS_TABLES.get(kind)
    if not table or ident is None:
        return None
    db.row_factory = aiosqlite.Row
    cursor = await db.execute(f"SELECT * FROM {table} WHERE id = ?", (ident,))
    row = await cursor.fetchone()
    db.row_factory = None
    return dict(row) if row else None

# (adresse, fiche ou élément, action, détail). L'id est le premier groupe de
# l'expression ; sans groupe, la fiche est le navire courant (navire), ou celle
# que crée l'écriture (action « cree »). Le détail peut nommer l'élément :
# {nom}. La première règle qui convient s'applique.
_R = lambda rx, kind, action="modifie", detail=None: (re.compile(rx), kind, action, detail)
MODIFS_REGLES = [
    # Carnet
    _R(r"^/carnet/new$", "carnet", "cree"),
    _R(r"^/carnet/photos/(\d+)/remove$", "photo_carnet", "modifie", "photo retirée"),
    _R(r"^/carnet/(\d+)/remove$", "carnet", "supprime"),
    _R(r"^/carnet/(\d+)/", "carnet"),
    # Équipiers
    _R(r"^/crew/new$", "equipier", "cree"),
    _R(r"^/crew/(\d+)/delete$", "equipier", "supprime"),
    _R(r"^/crew/(\d+)/photo", "equipier", "modifie", "photo"),
    _R(r"^/crew/(\d+)/", "equipier"),
    # Itinéraires
    _R(r"^/cruises/itinerary/new$", "itineraire", "cree"),
    _R(r"^/cruises/itinerary/stage/(\d+)/remove$", "etape", "modifie", "étape « {nom} » retirée"),
    _R(r"^/cruises/itinerary/stage/(\d+)/", "etape", "modifie", "étapes"),
    _R(r"^/cruises/itinerary/\d+/duplicate$", "itineraire", "cree"),
    _R(r"^/cruises/itinerary/(\d+)/remove$", "itineraire", "supprime"),
    _R(r"^/cruises/itinerary/(\d+)/stage/new$", "itineraire", "modifie", "étape ajoutée"),
    _R(r"^/cruises/itinerary/(\d+)/", "itineraire"),
    # Croisières
    _R(r"^/cruises/new$", "croisiere", "cree"),
    _R(r"^/cruises/(\d+)/delete$", "croisiere", "supprime"),
    _R(r"^/cruises/\d+/documents/(\d+)/delete$", "doc_croisiere", "modifie", "document « {nom} » retiré"),
    _R(r"^/cruises/\d+/documents/(\d+)/", "doc_croisiere", "modifie", "document « {nom} »"),
    _R(r"^/cruises/(\d+)/documents/new$", "croisiere", "modifie", "document ajouté"),
    _R(r"^/cruises/(\d+)/crew", "croisiere", "modifie", "équipage"),
    _R(r"^/cruises/(\d+)/gpx/confirm$", "croisiere", "modifie", "traces GPX"),
    _R(r"^/cruises/(\d+)/arrival$", "croisiere", "modifie", "arrivée"),
    _R(r"^/cruises/(\d+)/", "croisiere"),
    # Lignes du journal (leur création en navigation est exclue)
    _R(r"^/logbook/note$", "ligne", "modifie", "note"),
    _R(r"^/logbook/(\d+)/delete$", "ligne", "supprime"),
    _R(r"^/logbook/(\d+)/", "ligne"),
    # Routes
    _R(r"^/routes/new$", "route", "cree"),
    _R(r"^/routes/(\d+)/(delete|cancel)$", "route", "supprime"),
    _R(r"^/routes/\d+/stopovers/new$", "escale", "cree"),
    _R(r"^/routes/(\d+)/arrivee$", "route", "modifie", "arrivée"),
    _R(r"^/routes/(\d+)/reopen$", "route", "modifie", "rouverte"),
    _R(r"^/routes/(\d+)/track/remove$", "route", "modifie", "trace effacée"),
    _R(r"^/routes/(\d+)/", "route"),
    # Escales
    _R(r"^/stopovers/documents/(\d+)/delete$", "doc_escale", "modifie", "document « {nom} » retiré"),
    _R(r"^/stopovers/documents/(\d+)/", "doc_escale", "modifie", "document « {nom} »"),
    _R(r"^/stopovers/(\d+)/delete$", "escale", "supprime"),
    _R(r"^/stopovers/(\d+)/documents/new$", "escale", "modifie", "document ajouté"),
    _R(r"^/stopovers/(\d+)/position$", "escale", "modifie", "position"),
    _R(r"^/stopovers/(\d+)/", "escale"),
    # Comptes
    _R(r"^/ship/expenses/new$", "depense", "cree"),
    _R(r"^/ship/expenses/documents/(\d+)/delete$", "doc_depense", "modifie", "document « {nom} » retiré"),
    _R(r"^/ship/expenses/documents/(\d+)/", "doc_depense", "modifie", "document « {nom} »"),
    _R(r"^/ship/expenses/(\d+)/delete$", "depense", "supprime"),
    _R(r"^/ship/expenses/(\d+)/documents/new$", "depense", "modifie", "document ajouté"),
    _R(r"^/ship/expenses/(\d+)/", "depense"),
    # Contacts
    _R(r"^/ship/contacts/new$", "contact", "cree"),
    _R(r"^/ship/contacts/\d+/duplicate$", "contact", "cree"),
    _R(r"^/ship/contacts/(\d+)/delete$", "contact", "supprime"),
    _R(r"^/ship/contacts/(\d+)/", "contact"),
    # To-do
    _R(r"^/ship/todo/new$", "tache", "cree"),
    _R(r"^/ship/todo/documents/(\d+)/remove$", "doc_tache", "modifie", "document « {nom} » retiré"),
    _R(r"^/ship/todo/documents/(\d+)/", "doc_tache", "modifie", "document « {nom} »"),
    _R(r"^/ship/todo/(\d+)/delete$", "tache", "supprime"),
    _R(r"^/ship/todo/(\d+)/documents/new$", "tache", "modifie", "document ajouté"),
    _R(r"^/ship/todo/(\d+)/done$", "tache", "modifie", "terminée"),
    _R(r"^/ship/todo/(\d+)/undo$", "tache", "modifie", "rouverte"),
    _R(r"^/ship/todo/(\d+)/", "tache"),
    # Gasoil
    _R(r"^/ship/fuel/new$", "plein", "cree"),
    _R(r"^/ship/fuel/(\d+)/delete$", "plein", "supprime"),
    _R(r"^/ship/fuel/(\d+)/", "plein"),
    # Navire
    _R(r"^/ship/new$", "navire", "cree"),
    _R(r"^/ship/documents/(\d+)/delete$", "doc_navire", "modifie", "document « {nom} » retiré"),
    _R(r"^/ship/documents/(\d+)/", "doc_navire", "modifie", "document « {nom} »"),
    _R(r"^/ship/documents/new$", "navire", "modifie", "document ajouté"),
    _R(r"^/ship/info/owners/(\d+)/remove$", "proprietaire", "modifie", "propriétaire {nom} retiré"),
    _R(r"^/ship/info/owners/(\d+)/", "proprietaire", "modifie", "part de {nom}"),
    _R(r"^/ship/info/owners/add$", "navire", "modifie", "propriétaire ajouté"),
    _R(r"^/ship/info/photo", "navire", "modifie", "photo"),
    _R(r"^/ship/info/", "navire"),
]

MODIFS_RUBRIQUES = {
    "navire": "Navire", "todo": "To-Do List", "gasoil": "Gasoil", "comptes": "Comptes",
    "contacts": "Contacts", "equipiers": "Équipages", "identite": "Équipages", "croisieres": "Croisières",
    "journal": "Journal de bord", "carnet": "Carnets", "outils": "Outils", "parametres": "Réglages",
    "imports": "Imports", "rangs": "Rangs", "proprietaires": "Propriétaires",
}


def _modif_section(path: str) -> Optional[str]:
    perm = required_permission("POST", path)
    return perm.split(".")[0] if perm else None


async def _modif_fiche(db, kind: str, ident: int):
    """(clé, quoi, nom, navire, adresse) d'une fiche, ou None si elle n'existe pas."""
    quoi, sql = MODIFS_FICHES[kind]
    cursor = await db.execute(sql, (ident,))
    row = await cursor.fetchone()
    if row is None:
        return None
    return {"fiche": f"{kind}:{ident}", "quoi": quoi, "nom": row[0], "ship_id": row[1], "url": row[2]}


async def _modif_resoudre(db, request: Request, path: str, location: str = ""):
    """La fiche que touche cette écriture, et le détail : un dict, ou None si
    elle reste introuvable (déjà supprimée, création sans trace)."""
    for rx, kind, action, detail in MODIFS_REGLES:
        m = rx.match(path)
        if not m:
            continue
        ident = int(m.group(1)) if m.groups() and m.group(1) and m.group(1).isdigit() else None
        nom_element = None
        if kind in MODIFS_ELEMENTS:
            kind, sql = MODIFS_ELEMENTS[kind]
            cursor = await db.execute(sql, (ident,))
            row = await cursor.fetchone()
            if row is None:
                return None
            ident, nom_element = row[0], row[1]
        elif ident is None and kind == "ligne":
            # « + Note sur une ligne » : la ligne vient du formulaire, la
            # redirection la nomme (#ligne-…).
            mm = re.search(r"#ligne-(\d+)", location)
            ident = int(mm.group(1)) if mm else None
        elif ident is None and kind == "navire" and action != "cree":
            ident = get_current_ship_id(request)
        elif ident is None and action == "cree":
            cursor = await db.execute(f"SELECT MAX(id) FROM {MODIFS_TABLES[kind]}")
            ident = (await cursor.fetchone())[0]
        if ident is None:
            return None
        fiche = await _modif_fiche(db, kind, ident)
        if fiche is None:
            return None
        fiche["action"] = action
        fiche["details"] = detail.format(nom=nom_element or "sans titre") if detail else None
        fiche["kind"], fiche["ident"] = kind, ident
        fiche["champs"] = _modif_champs_detail(detail)
        return fiche
    return None


async def _modif_avant(request: Request, path: str):
    """Avant l'écriture : ce qu'il faudra noter. None si l'adresse n'est pas
    notée. Une suppression est nommée maintenant ; une création retient le
    plus grand id de sa table, pour ne pas prendre une fiche existante pour
    la nouvelle si l'écriture n'a rien créé."""
    if MODIFS_EXCLUS.match(path):
        return None
    trace = {"path": path, "section": _modif_section(path), "avant": None, "max_id": None, "cliche": None}
    regle = next((r for r in MODIFS_REGLES if r[0].match(path)), None)
    if regle is None:
        return trace
    kind, action, detail = regle[1], regle[2], regle[3]
    async with connect() as db:
        if action == "supprime" or (detail and "retiré" in detail):
            trace["avant"] = await _modif_resoudre(db, request, path)
        elif action == "cree":
            cursor = await db.execute(f"SELECT MAX(id) FROM {MODIFS_TABLES[kind]}")
            trace["max_id"] = (await cursor.fetchone())[0]
        elif kind in MODIFS_TABLES:
            # La fiche elle-même (pas un document, une étape…) : son état
            # avant, pour savoir quels champs l'écriture change.
            fiche = await _modif_resoudre(db, request, path)
            if fiche:
                trace["cliche"] = (fiche["kind"], fiche["ident"], await _modif_cliche(db, fiche["kind"], fiche["ident"]))
    return trace


async def _modif_noter(request: Request, user: dict, trace: dict, location: str):
    path = trace["path"]
    now = datetime.now()
    maintenant = now.strftime("%Y-%m-%d %H:%M:%S")
    auteur = " ".join(x for x in (user.get("first_name"), user.get("last_name")) if x) or user.get("username")
    async with connect() as db:
        fiche = trace["avant"]
        if fiche is None:
            fiche = await _modif_resoudre(db, request, path, location)
            if fiche and fiche["action"] == "cree":
                # Rien de créé (refus, saisie invalide) : rien à noter.
                cursor = await db.execute(f"SELECT MAX(id) FROM {MODIFS_TABLES[fiche['fiche'].split(':')[0]]}")
                if (await cursor.fetchone())[0] == trace["max_id"]:
                    return
        if fiche is None:
            if any(r[0].match(path) for r in MODIFS_REGLES):
                return   # fiche reconnue mais introuvable : déjà supprimée
            # Adresse qu'aucune règle ne connaît : la rubrique, et la page d'où
            # l'on écrivait.
            fiche = {"fiche": f"page:{path}", "quoi": "la rubrique",
                     "nom": MODIFS_RUBRIQUES.get(trace["section"], trace["section"] or "l'application"),
                     "ship_id": get_current_ship_id(request), "url": _referer_path(request),
                     "action": "modifie", "details": None}
        champs = list(fiche.get("champs") or [])
        if trace["cliche"] and trace["cliche"][:2] == (fiche.get("kind"), fiche.get("ident")):
            avant = trace["cliche"][2] or {}
            apres = await _modif_cliche(db, fiche["kind"], fiche["ident"]) or {}
            changes = [k for k in apres if k not in MODIFS_COLONNES_IGNOREES and apres.get(k) != avant.get(k)]
            if not changes and not fiche["details"]:
                return   # rien n'a changé (enregistrement sans retouche, saisie refusée)
            champs += [c for c in changes if c not in champs]
        await _modif_signer(db, fiche, user)
        if user["rank"] not in MODIFS_AUTEURS:
            # L'Amiral : signé, mais pas au journal — personne ne le surveille.
            await db.commit()
            return
        if fiche["action"] == "modifie":
            # Retouches de la même fiche par la même personne dans l'heure :
            # une seule ligne, qui se met à jour.
            limite = (now - timedelta(minutes=MODIFS_GROUPE_MINUTES)).strftime("%Y-%m-%d %H:%M:%S")
            cursor = await db.execute(
                """SELECT id, details, champs FROM modifications
                   WHERE crew_member_id = ? AND fiche = ? AND action IN ('cree', 'modifie') AND updated_at >= ?
                   ORDER BY id DESC LIMIT 1""",
                (user["crew_member_id"], fiche["fiche"], limite))
            row = await cursor.fetchone()
            if row:
                details = [d for d in (row[1] or "").split(" · ") if d]
                if fiche["details"] and fiche["details"] not in details:
                    details.append(fiche["details"])
                anciens = [c for c in (row[2] or "").split(",") if c]
                anciens += [c for c in champs if c not in anciens]
                await db.execute(
                    "UPDATE modifications SET updated_at = ?, nom = ?, url = ?, details = ?, champs = ? WHERE id = ?",
                    (maintenant, fiche["nom"], fiche["url"], " · ".join(details) or None,
                     ",".join(anciens) or None, row[0]))
                # Effacée par un lecteur, elle reparaît : il y a du nouveau.
                await db.execute("DELETE FROM modifications_masquees WHERE modification_id = ?", (row[0],))
                await db.commit()
                _bump_modifs()
                return
        if fiche["action"] == "supprime":
            # Les lignes plus anciennes ne mènent plus nulle part.
            await db.execute("UPDATE modifications SET url = NULL WHERE fiche = ?", (fiche["fiche"],))
            fiche["url"] = None
        await db.execute(
            """INSERT INTO modifications (crew_member_id, auteur, auteur_rang, ship_id, section, action,
                                          fiche, quoi, nom, url, details, champs, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (user["crew_member_id"], auteur, user["rank"], fiche["ship_id"], trace["section"], fiche["action"],
             fiche["fiche"], fiche["quoi"], fiche["nom"], fiche["url"], fiche["details"],
             ",".join(champs) or None if fiche["action"] == "modifie" else None, maintenant, maintenant))
        await db.commit()
    _bump_modifs()


def _modifs_filtre(user: dict) -> tuple:
    """Le WHERE des modifications qu'un utilisateur doit voir : celles des
    autres, dans les rubriques qu'il peut voir."""
    rubriques = [s for s in {*ACCESS_GRID, *YES_NO_GRID}
                 if can(user, s if s in YES_NO_GRID else f"{s}.voir")]
    marques = ", ".join("?" * len(rubriques)) or "NULL"
    return (f"""m.crew_member_id IS NOT ? AND (m.section IS NULL OR m.section IN ({marques}))
                AND m.id NOT IN (SELECT modification_id FROM modifications_masquees WHERE user_id = ?)""",
            [user["crew_member_id"], *rubriques, user["id"]])


async def _modifs_vu(db, user_id: int) -> str:
    cursor = await db.execute("SELECT seen_at FROM modifications_vues WHERE user_id = ?", (user_id,))
    row = await cursor.fetchone()
    return row[0] if row and row[0] else ""


async def _modifs_nouvelles_compte(user: dict) -> int:
    where, params = _modifs_filtre(user)
    async with connect() as db:
        vu = await _modifs_vu(db, user["id"])
        cursor = await db.execute(
            f"SELECT COUNT(*) FROM modifications m WHERE {where} AND m.updated_at > ?", (*params, vu))
        return (await cursor.fetchone())[0]


templates.env.globals["modifs_nouvelles"] = lambda request: getattr(request.state, "modifs_nouvelles", 0)

MODIFS_PAGE = 300


@app.get("/api/modifs-nouvelles")
async def modifs_nouvelles_api(request: Request):
    """La pastille du compte, relue par les pages ouvertes à l'événement
    « modifs » du flux en direct (base.html)."""
    user = request.state.user
    n = await _modifs_nouvelles_compte(user) if user and can(user, "modifications") else 0
    return JSONResponse({"n": n})


@app.post("/modifications/{modif_id}/remove")
async def modification_remove(request: Request, modif_id: int):
    """✕ d'une entrée du journal : effacée pour ce lecteur seulement.
    « remove » et non « delete » : rien n'est supprimé de la base."""
    async with connect() as db:
        await db.execute("INSERT OR IGNORE INTO modifications_masquees (user_id, modification_id) VALUES (?, ?)",
                         (request.state.user["id"], modif_id))
        await db.commit()
    return RedirectResponse(url="/modifications", status_code=303)


def _modif_lien(url: Optional[str], champs: Optional[str], ship_id: Optional[int] = None,
                courant: Optional[int] = None) -> Optional[str]:
    """L'adresse de la fiche, avec ?surligner=… avant l'ancre : la page
    surligne ces champs (script « Surligner les champs modifiés », base.html).
    La fiche d'un autre navire que le navire courant passe d'abord par
    /ship/switch, sans quoi /ship/info (et le menu) montreraient le mauvais."""
    if not url:
        return url
    if champs:
        base, diese, ancre = url.partition("#")
        url = f"{base}{'&' if '?' in base else '?'}surligner={quote(champs)}{diese}{ancre}"
    if ship_id and courant and ship_id != courant:
        url = f"/ship/switch/{ship_id}?next={quote(url, safe='')}"
    return url


@app.get("/modifications", response_class=HTMLResponse)
async def modifications_page(request: Request):
    """Le journal des modifications : les plus récentes d'abord, groupées par
    jour, celles d'après la dernière visite mises en avant ; la visite remet
    la pastille à zéro."""
    user = request.state.user
    where, params = _modifs_filtre(user)
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        vu = await _modifs_vu(db, user["id"])
        cursor = await db.execute(
            f"""SELECT m.*, s.name AS ship_name FROM modifications m
                LEFT JOIN ship_info s ON m.ship_id = s.id
                WHERE {where} ORDER BY m.updated_at DESC, m.id DESC LIMIT {MODIFS_PAGE}""", params)
        lignes = [dict(r) for r in await cursor.fetchall()]
        cursor = await db.execute("SELECT COUNT(*) FROM ship_info")
        plusieurs_navires = (await cursor.fetchone())[0] > 1
        # Le navire que montre l'appareil (celui du cookie, ou le premier s'il
        # n'existe plus) : les fiches d'un autre passent par /ship/switch.
        navire = await _fetch_ship(db, get_current_ship_id(request))
        courant = navire["id"] if navire else None
        # L'auteur par son prénom ; « Tom M. » quand un autre équipier porte
        # le même (choix de l'utilisateur, 06/12/2026).
        cursor = await db.execute("SELECT id, first_name, last_name FROM crew_members")
        equipiers = {r[0]: (r[1] or "", r[2] or "") for r in await cursor.fetchall()}
        await db.execute(
            "INSERT INTO modifications_vues (user_id, seen_at) VALUES (?, ?)"
            " ON CONFLICT(user_id) DO UPDATE SET seen_at = excluded.seen_at",
            (user["id"], datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
        await db.commit()
    request.state.modifs_nouvelles = 0
    prenoms = {}
    for prenom, _ in equipiers.values():
        cle = prenom.strip().casefold()
        prenoms[cle] = prenoms.get(cle, 0) + 1

    def court(crew_id, stocke):
        if crew_id not in equipiers or not equipiers[crew_id][0].strip():
            return stocke   # fiche supprimée ou sans prénom : le nom noté à l'écriture
        prenom, nom = (x.strip() for x in equipiers[crew_id])
        if prenoms.get(prenom.casefold(), 0) > 1 and nom:
            return f"{prenom} {nom[0].upper()}."
        return prenom
    jours = []
    for l in lignes:
        l["auteur"] = court(l["crew_member_id"], l["auteur"])
        l["nouvelle"] = l["updated_at"] > vu
        l["ship_name"] = l["ship_name"] if plusieurs_navires else None
        l["lien"] = _modif_lien(l["url"], l["champs"], l["ship_id"], courant)
        jour = l["updated_at"][:10]
        if not jours or jours[-1]["jour"] != jour:
            jours.append({"jour": jour, "lignes": []})
        jours[-1]["lignes"].append(l)
    return templates.TemplateResponse(
        "modifications.html",
        {"request": request, "active_section": None, "jours": jours, "limite": MODIFS_PAGE,
         "nb": len(lignes), "rubriques": MODIFS_RUBRIQUES},
    )


# ── Page introuvable ──────────────────────────────────────────────────────────
# Une fiche supprimée sur un appareil alors qu'un autre l'affiche : le
# rechargement en direct (/api/changes) redemande la page, et FastAPI répondait
# par du JSON en anglais ({"detail": "Crew member not found"}). Pour une page
# demandée par un navigateur, une page en français qui renvoie à la liste de la
# rubrique ; l'API et les fichiers gardent la réponse de FastAPI.
PAGES_LISTES = [
    ("/crew", "/crew", "Liste des équipier·ères", "crew"),
    ("/cruises/stopovers", "/cruises/stopovers", "Escales", "cruises"),
    ("/cruises/itinerary", "/cruises/itinerary/list", "Itinéraires", "cruises"),
    ("/stopovers", "/cruises/stopovers", "Escales", "cruises"),
    ("/cruises", "/cruises/list", "Liste des croisières", "cruises"),
    ("/routes", "/cruises/list", "Liste des croisières", "routes"),
    ("/logbook", "/routes/current", "Route", "routes"),
    ("/ship/contacts", "/ship/contacts", "Contacts", "ship"),
    ("/ship/expenses", "/ship/expenses", "Comptes", "ship"),
    ("/ship/todo", "/ship/todo", "To-Do List", "ship"),
    ("/ship", "/ship/info", "Fiche du navire", "ship"),
    ("/carnet", "/carnet", "Carnet de voyage", "gallery"),
]


@app.exception_handler(StarletteHTTPException)
async def page_introuvable(request: Request, exc: StarletteHTTPException):
    path = request.url.path
    if (exc.status_code == 404 and request.method == "GET"
            and "text/html" in request.headers.get("accept", "")
            and not path.startswith(("/api/", IMG_URL, "/vendor", "/icons"))):
        liste = next((l for l in PAGES_LISTES if path == l[0] or path.startswith(l[0] + "/")), None)
        return templates.TemplateResponse(
            "introuvable.html",
            {"request": request, "active_section": liste[3] if liste else None,
             "liste_url": liste[1] if liste else None, "liste_nom": liste[2] if liste else None},
            status_code=404,
        )
    return await http_exception_handler(request, exc)


# Fichiers d'IMG/ : il faut être connecté, et avoir le droit « voir » de la
# rubrique dont relève le dossier. Un fichier à la racine d'IMG/ (les photos
# des tâches avant To-Do/) demande seulement d'être connecté. Le Mousse, sans compte, ne voit
# que les dossiers d'IMG_OPEN_FOLDERS (photos du carnet et des équipiers) — ailleurs, les
# pages qu'il consulte montrent les initiales ou un cadenas (fichier_visible).
IMG_FOLDER_SECTIONS = {"Invoices-Receipts": "comptes", "Documents": "navire", "SailingCrew": "equipiers",
                       "Carnet": "carnet", "Navire": "navire", "Escales": "croisieres",
                       "Croisieres": "croisieres",
                       "To-Do": "todo"}
# Dossiers visibles sans connexion : les photos du carnet de voyage et celles
# des équipiers, que le Mousse peut regarder (choix de l'utilisateur,
# 02/10/2026). Factures et documents du navire restent réservés aux comptes.
IMG_OPEN_FOLDERS = {"Carnet", "SailingCrew", "Navire"}   # Navire : photo du bateau (22/10/2026)


def can_see_file(user: Optional[dict], url: Optional[str]) -> bool:
    """Ce fichier peut-il être montré à cet utilisateur ? Une adresse hors
    d'IMG/ (photo donnée par une URL externe) n'est pas concernée."""
    if not url or not url.startswith(IMG_URL + "/"):
        return True
    rel = url[len(IMG_URL) + 1:]
    folder = rel.split("/", 1)[0] if "/" in rel else None
    section = IMG_FOLDER_SECTIONS.get(folder)
    if user is None:
        # Le Mousse ne voit que les dossiers ouverts sans connexion, et
        # seulement si la grille lui donne « voir » sur leur rubrique.
        return folder in IMG_OPEN_FOLDERS and can(None, f"{section}.voir")
    return section is None or can(user, f"{section}.voir")


@app.get(IMG_URL + "/{file_path:path}", include_in_schema=False)
async def serve_img(request: Request, file_path: str):
    if not can_see_file(request.state.user, f"{IMG_URL}/{file_path}"):
        # Une page ouverte directement (un PDF dans un onglet) mène à la
        # connexion ; une image dans une page reçoit un simple refus.
        if request.state.user is None and "text/html" in request.headers.get("accept", ""):
            return RedirectResponse(url=f"/login?next={quote(request.url.path)}", status_code=303)
        return Response(status_code=403)
    # resolve() puis vérification du parent : « ../logbook.db » ne sort pas d'IMG/.
    full = (IMG_DIR / file_path).resolve()
    if IMG_DIR.resolve() not in full.parents or not full.is_file():
        raise HTTPException(status_code=404)
    # private : le navigateur peut garder l'image une heure, aucun cache
    # intermédiaire ne la partage.
    return FileResponse(full, headers={"Cache-Control": "private, max-age=3600"})


def _template_user(request) -> Optional[dict]:
    return getattr(request.state, "user", None)


# Pour les templates : qui est connecté, ses droits, et le menu qu'il voit.
templates.env.globals["utilisateur"] = _template_user
templates.env.globals["carnet_nouveaux"] = lambda request: getattr(request.state, "carnet_nouveaux", 0)
templates.env.globals["peut"] = lambda request, permission: can(_template_user(request), permission)
def _voit(request, href: str, method: str = "GET") -> bool:
    """Cette adresse est-elle permise à l'utilisateur ? Sert au menu."""
    permission = required_permission(method, href.split("?", 1)[0])
    return permission is None or can(_template_user(request), permission)


templates.env.globals["voit"] = _voit
templates.env.globals["fichier_visible"] = lambda request, url: can_see_file(_template_user(request), url)
# Rubrique → « l'Amiral » (ou « les Capitaines et l'Amiral ») : les rangs qui
# ont le droit de supprimer, pour la croix grisée montrée aux autres.
_RANGS_PLURIEL = {None: "les Mousses", "matelot": "les Matelots",
                  "capitaine": "les Capitaines", "amiral": "l’Amiral"}
_SUPPRIMEURS = {
    section: " et ".join(_RANGS_PLURIEL[rank] for rank, col in _RANK_COLUMN.items()
                         if "supprimer" in LEVELS[cells[col]])
    for section, cells in ACCESS_GRID.items()
}
# Pour base.html, qui masque à l'écran ce que l'utilisateur ne peut pas faire :
# les règles, et la liste de ses droits.
templates.env.globals["regles_acces"] = lambda request: json.dumps({
    "rules": SECTION_RULES,
    "yesNo": list(YES_NO_GRID),
    "readOnlyPosts": list(READ_ONLY_POSTS),
    "perms": sorted(PERMISSIONS.get((_template_user(request) or {}).get("rank"), set())),
    # Qui peut supprimer, par rubrique : le message de la croix grisée.
    "supprimeurs": _SUPPRIMEURS,
})
templates.env.globals["rank_labels"] = RANK_LABELS


@app.get("/api/changes")
async def changes_stream(request: Request):
    """Flux Server-Sent Events poussant le numéro de révision courant."""
    async def events():
        # Le premier message donne au navigateur sa référence, pour qu'une page
        # chargée juste après une saisie ne se recharge pas aussitôt.
        sent = _revision
        modifs = _modifs_revision
        yield f"data: {sent}\n\n"
        yield f"event: modifs\ndata: {modifs}\n\n"
        while True:
            try:
                await asyncio.wait_for(_revision_changed.wait(), timeout=LIVE_PING)
            except asyncio.TimeoutError:
                pass
            if await request.is_disconnected():
                break
            # On compare au dernier numéro envoyé plutôt que de se fier au seul
            # réveil : un bump tombé entre deux attentes serait sinon perdu.
            if _revision != sent:
                sent = _revision
                yield f"data: {sent}\n\n"
            elif _modifs_revision != modifs:
                modifs = _modifs_revision
                yield f"event: modifs\ndata: {modifs}\n\n"
            else:
                yield ": ping\n\n"

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


# ── Home ──────────────────────────────────────────────────────────────────────

@app.get("/", response_class=HTMLResponse)
async def home(request: Request):
    if not is_configured():
        return RedirectResponse(url="/setup", status_code=302)
    return templates.TemplateResponse("home.html", {"request": request})


# ── Ship (Navire) ─────────────────────────────────────────────────────────────

@app.get("/ship", response_class=HTMLResponse)
async def ship_index(request: Request):
    return RedirectResponse(url="/ship/info", status_code=302)


# Où revenir après « Changer de navire » : la page équivalente pour le nouveau
# navire. Une page qui montre *un* enregistrement (/ship/contacts/5,
# /routes/12…) ne se rouvre pas telle quelle — il appartient à l'ancien
# navire — mais retombe sur la liste de sa rubrique. None garde la page telle
# quelle : elle ne dépend pas du navire (équipiers, outils…) ou se recalcule
# pour lui (/search?q=… relance la recherche). Premier préfixe qui convient,
# donc les plus précis d'abord.
SHIP_SWITCH_TARGETS = [
    ("/ship/todo", "/ship/todo"),
    ("/ship/fuel", "/ship/fuel"),
    ("/ship/expenses", "/ship/expenses"),
    ("/ship/contacts", "/ship/contacts"),
    ("/cruises/list", "/cruises/list"),
    ("/cruises/stopovers", "/cruises/stopovers"),
    ("/cruises/new", "/cruises/new"),
    ("/cruises", "/cruises/current"),
    ("/stopovers", "/cruises/stopovers"),
    ("/routes", "/routes/current"),
    ("/logbook", "/routes/current"),
    ("/gallery", "/gallery"),
    ("/search", None),
    ("/crew", None),
    ("/tools", None),
    ("/settings", None),
]


def _page_for_ship(from_page: Optional[str]) -> str:
    """Page où atterrir après un changement de navire, depuis `from_page`."""
    # Un chemin de l'app seulement : « //ailleurs.com » ou une URL complète
    # feraient de ce paramètre une redirection vers n'importe quel site.
    if not from_page or not from_page.startswith("/") or from_page.startswith("//"):
        return "/ship/info"
    path = from_page.split("?", 1)[0]
    if path == "/":   # l'accueil ne dépend d'aucun navire
        return "/"
    for prefix, target in SHIP_SWITCH_TARGETS:
        if path == prefix or path.startswith(prefix + "/"):
            return target or from_page
    return "/ship/info"


@app.get("/ship/select", response_class=HTMLResponse)
async def ship_select(request: Request, from_page: Optional[str] = Query(None, alias="from")):
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("SELECT * FROM ship_info ORDER BY id")
        ships = await cursor.fetchall()
    return templates.TemplateResponse(
        "ship/select.html",
        {
            "request": request,
            "active_section": "ship",
            "ships": [dict(s) for s in ships],
            "current_ship_id": get_current_ship_id(request),
            "from_page": from_page,
        },
    )


@app.post("/ship/select/{ship_id}")
async def set_current_ship(ship_id: int, from_page: Optional[str] = Form(None)):
    response = RedirectResponse(url=_page_for_ship(from_page), status_code=303)
    response.set_cookie(key="ship_id", value=str(ship_id), max_age=365 * 24 * 3600, httponly=True)
    return response


@app.get("/ship/switch/{ship_id}")
async def switch_ship(ship_id: int, next: Optional[str] = None):
    """Passer sur un navire puis ouvrir une de ses pages : les liens du
    Journal des modifications vers la fiche d'un autre navire que le navire
    courant (/ship/info montre toujours ce dernier). Comme « Changer de
    navire », ne pose qu'un cookie : libre pour tous."""
    async with connect() as db:
        cursor = await db.execute("SELECT 1 FROM ship_info WHERE id = ?", (ship_id,))
        existe = await cursor.fetchone()
    response = RedirectResponse(url=_safe_next(next, "/ship/info"), status_code=303)
    if existe:
        response.set_cookie(key="ship_id", value=str(ship_id), max_age=365 * 24 * 3600, httponly=True)
    return response


@app.get("/ship/new", response_class=HTMLResponse)
async def new_ship_form(request: Request):
    return templates.TemplateResponse(
        "ship/new.html",
        {"request": request, "active_section": "ship"},
    )


@app.post("/ship/new")
async def create_ship(name: str = Form(...)):
    async with connect() as db:
        cursor = await db.execute("INSERT INTO ship_info (name) VALUES (?)", (name,))
        ship_id = cursor.lastrowid
        await db.commit()
    response = RedirectResponse(url="/ship/info/edit", status_code=303)
    response.set_cookie(key="ship_id", value=str(ship_id), max_age=365 * 24 * 3600, httponly=True)
    return response


@app.get("/ship/info", response_class=HTMLResponse)
async def ship_info(request: Request):
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        ship = await _fetch_ship(db, get_current_ship_id(request))
        ship = dict(ship) if ship else None
        documents = []
        if ship:
            cursor = await db.execute(
                "SELECT * FROM ship_documents WHERE ship_id = ? ORDER BY created_at DESC, id DESC",
                (ship["id"],),
            )
            documents = [dict(d) for d in await cursor.fetchall()]
        owners, candidates = await _ship_owners(db, ship["id"]) if ship else ([], [])
        consumption = await _consumption(db, ship["id"]) if ship else None
    return templates.TemplateResponse(
        "ship/info.html",
        {"request": request, "active_section": "ship", "ship": ship, "current_ship": ship,
         "documents": documents, "doc_max_bytes": SHIP_DOC_MAX_BYTES, "ship_fields": SHIP_FIELDS,
         "ship_choices": SHIP_CHOICES,
         "consumption": consumption, "owners": owners, "owner_candidates": candidates,
         # Repères de la couleur de validité : expiré avant aujourd'hui,
         # « bientôt » dans les DOC_EXPIRY_WARNING_DAYS qui suivent. Des
         # dates ISO, que la template compare comme des chaînes.
         "today": date.today().isoformat(),
         "soon": (date.today() + timedelta(days=DOC_EXPIRY_WARNING_DAYS)).isoformat()},
    )


# Un document dont la validité expire dans ce délai s'affiche en orange.
DOC_EXPIRY_WARNING_DAYS = 30


# ── Propriétaires ─────────────────────────────────────────────────────────────
# Carte « Propriétaire(s) » de la fiche du navire. Tout ce qui écrit passe par
# /ship/info/owners…, rubrique `proprietaires` : l'Amiral seul.

async def _ship_owners(db, ship_id: int):
    """Les propriétaires du navire, et les équipiers qui ne le sont pas encore
    (le menu « + Ajouter »)."""
    db.row_factory = aiosqlite.Row
    cursor = await db.execute(
        """SELECT o.id, o.share, m.id AS crew_id, m.first_name, m.last_name
           FROM ship_owners o JOIN crew_members m ON o.crew_member_id = m.id
           WHERE o.ship_id = ?
           ORDER BY m.last_name COLLATE NOCASE, m.first_name COLLATE NOCASE""",
        (ship_id,),
    )
    owners = [dict(r) for r in await cursor.fetchall()]
    cursor = await db.execute(
        """SELECT id, first_name, last_name FROM crew_members
           WHERE id NOT IN (SELECT crew_member_id FROM ship_owners WHERE ship_id = ?)
           ORDER BY last_name COLLATE NOCASE, first_name COLLATE NOCASE""",
        (ship_id,),
    )
    return owners, [dict(r) for r in await cursor.fetchall()]


@app.post("/ship/info/owners/add")
async def add_ship_owner(request: Request, crew_member_id: Optional[int] = Form(None)):
    """Ajoute un propriétaire au navire courant ; déjà propriétaire, rien ne
    change (OR IGNORE, sur l'index unique)."""
    if crew_member_id:
        async with connect() as db:
            ship = await _fetch_ship(db, get_current_ship_id(request))
            if ship is None:
                raise HTTPException(status_code=404, detail="Aucun navire")
            await db.execute(
                "INSERT OR IGNORE INTO ship_owners (ship_id, crew_member_id) VALUES (?, ?)",
                (ship[0], crew_member_id),
            )
            await db.commit()
    return RedirectResponse(url="/ship/info#proprietaires", status_code=303)


@app.post("/ship/info/owners/{owner_id}/share")
async def set_ship_owner_share(owner_id: int, value: Optional[str] = Form(None)):
    """La part en %, virgule décimale ; vide, aucune. Une saisie qui n'est pas
    un nombre est ignorée plutôt que d'effacer la part."""
    try:
        share = _import_amount(value)
    except ValueError:
        return RedirectResponse(url="/ship/info#proprietaires", status_code=303)
    async with connect() as db:
        await db.execute("UPDATE ship_owners SET share = ? WHERE id = ?", (share, owner_id))
        await db.commit()
    return RedirectResponse(url="/ship/info#proprietaires", status_code=303)


@app.post("/ship/info/owners/{owner_id}/remove")
async def remove_ship_owner(owner_id: int):
    """Retire un propriétaire : le lien seul, jamais la fiche de l'équipier."""
    async with connect() as db:
        await db.execute("DELETE FROM ship_owners WHERE id = ?", (owner_id,))
        await db.commit()
    return RedirectResponse(url="/ship/info#proprietaires", status_code=303)


@app.post("/ship/documents/new")
async def add_ship_document(
    request: Request,
    title: Optional[str] = Form(None),
    valid_from: Optional[str] = Form(None),
    valid_until: Optional[str] = Form(None),
    document_file: Optional[UploadFile] = File(None),
):
    """Ajoute un document à la fiche du navire courant. Sans titre, celui du
    fichier (sans son extension) en tient lieu."""
    path = await _save_ship_document(document_file)
    if path:
        title = (title or "").strip() or Path(document_file.filename).stem
        async with connect() as db:
            ship = await _fetch_ship(db, get_current_ship_id(request))
            if ship is None:
                raise HTTPException(status_code=404, detail="Aucun navire")
            await db.execute(
                "INSERT INTO ship_documents (ship_id, title, path, valid_from, valid_until, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (ship[0], title, path, valid_from or None, valid_until or None,
                 datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
            )
            await db.commit()
    return RedirectResponse(url="/ship/info", status_code=303)


@app.post("/ship/documents/{doc_id}/valid-until")
async def set_ship_document_validity(doc_id: int, value: Optional[str] = Form(None)):
    """Modification sur place de la date de validité, depuis la liste : un
    document renouvelé change de date sans être retiré ni rajouté. Vide, le
    document n'a plus d'échéance."""
    async with connect() as db:
        await db.execute("UPDATE ship_documents SET valid_until = ? WHERE id = ?", (value or None, doc_id))
        await db.commit()
    return RedirectResponse(url="/ship/info", status_code=303)


@app.post("/ship/documents/{doc_id}/valid-from")
async def set_ship_document_valid_from(doc_id: int, value: Optional[str] = Form(None)):
    """Début de validité, modifiable sur place comme la fin ; vide, aucun."""
    async with connect() as db:
        await db.execute("UPDATE ship_documents SET valid_from = ? WHERE id = ?", (value or None, doc_id))
        await db.commit()
    return RedirectResponse(url="/ship/info", status_code=303)


@app.post("/ship/documents/{doc_id}/delete")
async def delete_ship_document(doc_id: int):
    """Retire le document de la fiche, mais laisse le fichier dans
    IMG/Documents/ : rien n'efface un fichier d'IMG/, pour qu'une base
    restaurée retrouve les siens (voir backup.py)."""
    async with connect() as db:
        await db.execute("DELETE FROM ship_documents WHERE id = ?", (doc_id,))
        await db.commit()
    return RedirectResponse(url="/ship/info", status_code=303)


# ── Documents d'une croisière ─────────────────────────────────────────────────
# Comme ceux du navire (même section, _documents_valables.html), mais rattachés
# à une croisière : la vignette croate, le TEPAI grec, valables pour un temps.

async def _cruise_documents(db, cruise_id: int) -> list:
    cursor = await db.execute(
        "SELECT * FROM cruise_documents WHERE cruise_id = ? ORDER BY created_at DESC, id DESC",
        (cruise_id,),
    )
    return [dict(d) for d in await cursor.fetchall()]


def _vers_documents_croisiere(cruise_id: int) -> RedirectResponse:
    return RedirectResponse(url=f"/cruises/{cruise_id}#documents", status_code=303)


@app.post("/cruises/{cruise_id}/documents/new")
async def add_cruise_document(
    cruise_id: int,
    title: Optional[str] = Form(None),
    valid_from: Optional[str] = Form(None),
    valid_until: Optional[str] = Form(None),
    document_file: Optional[UploadFile] = File(None),
):
    """Ajoute un document à la croisière. Sans titre, celui du fichier (sans
    son extension) en tient lieu."""
    async with connect() as db:
        cursor = await db.execute("SELECT 1 FROM cruises WHERE id = ?", (cruise_id,))
        if await cursor.fetchone() is None:
            raise HTTPException(status_code=404, detail="Croisière introuvable")
        path = await _save_cruise_document(document_file)
        if path:
            title = (title or "").strip() or Path(document_file.filename).stem
            await db.execute(
                "INSERT INTO cruise_documents (cruise_id, title, path, valid_from, valid_until, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (cruise_id, title, path, valid_from or None, valid_until or None,
                 datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
            )
            await db.commit()
    return _vers_documents_croisiere(cruise_id)


@app.post("/cruises/{cruise_id}/documents/{doc_id}/valid-from")
async def set_cruise_document_valid_from(cruise_id: int, doc_id: int, value: Optional[str] = Form(None)):
    async with connect() as db:
        await db.execute("UPDATE cruise_documents SET valid_from = ? WHERE id = ? AND cruise_id = ?",
                         (value or None, doc_id, cruise_id))
        await db.commit()
    return _vers_documents_croisiere(cruise_id)


@app.post("/cruises/{cruise_id}/documents/{doc_id}/valid-until")
async def set_cruise_document_valid_until(cruise_id: int, doc_id: int, value: Optional[str] = Form(None)):
    async with connect() as db:
        await db.execute("UPDATE cruise_documents SET valid_until = ? WHERE id = ? AND cruise_id = ?",
                         (value or None, doc_id, cruise_id))
        await db.commit()
    return _vers_documents_croisiere(cruise_id)


@app.post("/cruises/{cruise_id}/documents/{doc_id}/delete")
async def delete_cruise_document(cruise_id: int, doc_id: int):
    """Retire le document de la croisière ; le fichier reste dans IMG/, comme
    partout (voir backup.py)."""
    async with connect() as db:
        await db.execute("DELETE FROM cruise_documents WHERE id = ? AND cruise_id = ?", (doc_id, cruise_id))
        await db.commit()
    return _vers_documents_croisiere(cruise_id)


@app.get("/ship/info/edit", response_class=HTMLResponse)
async def edit_ship_info_form(request: Request):
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        ship = await _fetch_ship(db, get_current_ship_id(request))
        ship = dict(ship) if ship else None
    return templates.TemplateResponse(
        "ship/info_edit.html",
        {"request": request, "active_section": "ship", "ship": ship, "current_ship": ship},
    )


# Champs de la fiche navire modifiables sur place, et leur type. Le nom est
# interpolé dans l'UPDATE : il doit venir de ce dictionnaire, jamais de l'URL
# telle quelle (même parti que EDITABLE_CONTACT_FIELDS). Les colonnes REAL
# sont des « number », de même que freeboard (en mètres) et engine_power (en
# cv), textes à l'origine et convertis au démarrage par _migrate.
SHIP_FIELDS = {
    **{f: "text" for f in (
        "name", "home_port", "flag", "mmsi", "call_sign", "registration", "registry",
        "engine_brand", "engine_model", "engine_serial",
        "insurance_company", "insurance_policy",
    )},
    **{f: "number" for f in (
        "loa", "hull_length", "waterline_length", "beam", "draft", "air_draft", "freeboard",
        "mast_height", "clearance_no_mast", "displacement", "ballast",
        "sail_main", "sail_genoa", "sail_spinnaker", "sail_trinquette", "sail_portant",
        "tank_fuel", "tank_water", "engine_power", "engine_consumption", "engine_hours_initial",
        "cruising_speed", "max_persons", "gps_bow_distance",
        "keel_offset", "transducer_depth", "bow_roller_height",
    )},
    **{f: "date" for f in (
        "issued_date", "valid_until", "engine_hours_date", "insurance_start", "insurance_end",
    )},
    "misc_notes": "textarea",
    "ce_category": "choix",
}

# Valeurs des champs « choix » de la fiche (menu déroulant) : la catégorie de
# conception CE, A haute mer, B au large, C côtier, D eaux protégées.
SHIP_CHOICES = {
    "ce_category": [("A", "A — Haute mer"), ("B", "B — Au large"),
                    ("C", "C — À proximité des côtes"), ("D", "D — Eaux protégées")],
}
# Nombres entiers : un nombre de personnes n'a pas de décimales.
SHIP_INTEGER_FIELDS = {"max_persons"}


@app.post("/ship/info/photo")
async def update_ship_photo(request: Request, photo_file: Optional[UploadFile] = File(None)):
    """Photo du navire courant, choisie d'un clic sur celle de la fiche.
    L'ancienne reste dans IMG/Navire/, comme toute photo remplacée."""
    photo = await _save_ship_photo(photo_file)
    if photo:
        async with connect() as db:
            ship = await _fetch_ship(db, get_current_ship_id(request))
            if ship is None:
                raise HTTPException(status_code=404, detail="Aucun navire")
            # Une nouvelle photo repart du cadrage par défaut (centre, sans zoom).
            await db.execute("UPDATE ship_info SET photo_path = ?, photo_crop = NULL WHERE id = ?", (photo, ship[0]))
            await db.commit()
    return RedirectResponse(url="/ship/info", status_code=303)


def _crop_values(crop: Optional[str], default: str = "50 50 1") -> tuple:
    """« x y zoom » → (x %, y %, zoom), bornés ; vide ou illisible : `default`
    (le centre, sans zoom). x et y disent quel point de la photo reste au
    centre du cadre (0 = bord gauche / haut, 100 = droit / bas)."""
    try:
        x, y, z = (float(v) for v in (crop or default).split())
    except ValueError:
        x, y, z = (float(v) for v in default.split())
    return min(max(x, 0), 100), min(max(y, 0), 100), min(max(z, 1), 4)


# Photo d'équipier jamais recadrée : un peu au-dessus du centre, là où est le
# visage sur un portrait en hauteur.
CREW_CROP_DEFAULT = "50 35 1"


def _cadrage(crop: Optional[str], default: str = "50 50 1") -> str:
    """Le style d'une <img> recadrée : object-fit: cover centré sur (x, y),
    agrandie de zoom autour du même point. Sert à la photo du navire (bandeau,
    vignettes) et à celles des équipiers (filtre cadrage_equipier)."""
    x, y, z = _crop_values(crop, default)
    return (f"object-fit:cover;object-position:{x:.1f}% {y:.1f}%;"
            f"transform:scale({z:.3f});transform-origin:{x:.1f}% {y:.1f}%")


templates.env.filters["cadrage"] = _cadrage
templates.env.filters["cadrage_equipier"] = lambda crop: _cadrage(crop, CREW_CROP_DEFAULT)
templates.env.globals["crew_crop_default"] = CREW_CROP_DEFAULT


@app.post("/ship/info/photo/crop")
async def crop_ship_photo(request: Request, x: float = Form(50), y: float = Form(50), zoom: float = Form(1)):
    """Recadrage de la photo du navire : seul le cadrage est enregistré, la
    photo reste entière, et se recadre autant de fois qu'on veut."""
    x, y, zoom = _crop_values(f"{x} {y} {zoom}")
    async with connect() as db:
        ship = await _fetch_ship(db, get_current_ship_id(request))
        if ship is None:
            raise HTTPException(status_code=404, detail="Aucun navire")
        await db.execute("UPDATE ship_info SET photo_crop = ? WHERE id = ?", (f"{x:.1f} {y:.1f} {zoom:.3f}", ship[0]))
        await db.commit()
    return RedirectResponse(url="/ship/info", status_code=303)


@app.post("/ship/info/photo/remove")
async def remove_ship_photo(request: Request):
    """Retire la photo de la fiche ; le fichier reste dans IMG/Navire/.
    « remove » et non « delete » : un …/delete exigerait navire.supprimer."""
    async with connect() as db:
        ship = await _fetch_ship(db, get_current_ship_id(request))
        if ship is None:
            raise HTTPException(status_code=404, detail="Aucun navire")
        await db.execute("UPDATE ship_info SET photo_path = NULL WHERE id = ?", (ship[0],))
        await db.commit()
    return RedirectResponse(url="/ship/info", status_code=303)


@app.post("/ship/info/field/{field}")
async def update_ship_field(request: Request, field: str, value: Optional[str] = Form(None)):
    """Modification sur place d'un champ de la fiche du navire courant."""
    kind = SHIP_FIELDS.get(field)
    if kind is None:
        raise HTTPException(status_code=404, detail="Field not editable")
    value = (value or "").strip() or None
    if kind == "number" and value is not None:
        # « 12,5 » comme « 12.5 » ; une saisie qui n'est pas un nombre ne
        # remplace pas la valeur enregistrée.
        try:
            value = _import_amount(value)
        except ValueError:
            return RedirectResponse(url="/ship/info", status_code=303)
        if field in SHIP_INTEGER_FIELDS:
            value = int(round(value))
    if kind == "choix" and value is not None and value not in {v for v, _ in SHIP_CHOICES[field]}:
        return RedirectResponse(url="/ship/info", status_code=303)
    async with connect() as db:
        ship = await _fetch_ship(db, get_current_ship_id(request))
        if ship is None:
            raise HTTPException(status_code=404, detail="Aucun navire")
        await db.execute(f"UPDATE ship_info SET {field} = ? WHERE id = ?", (value, ship[0]))
        await db.commit()
    return RedirectResponse(url="/ship/info", status_code=303)


@app.post("/ship/info/edit")
async def save_ship_info(
    request: Request,
    name: Optional[str] = Form(None),
    home_port: Optional[str] = Form(None),
    flag: Optional[str] = Form(None),
    mmsi: Optional[str] = Form(None),
    call_sign: Optional[str] = Form(None),
    registration: Optional[str] = Form(None),
    registry: Optional[str] = Form(None),
    issued_date: Optional[str] = Form(None),
    valid_until: Optional[str] = Form(None),
    loa: Optional[float] = Form(None),
    hull_length: Optional[float] = Form(None),
    waterline_length: Optional[float] = Form(None),
    beam: Optional[float] = Form(None),
    draft: Optional[float] = Form(None),
    air_draft: Optional[float] = Form(None),
    mast_height: Optional[float] = Form(None),
    clearance_no_mast: Optional[float] = Form(None),
    freeboard: Optional[float] = Form(None),
    displacement: Optional[float] = Form(None),
    ballast: Optional[float] = Form(None),
    sail_main: Optional[float] = Form(None),
    sail_genoa: Optional[float] = Form(None),
    sail_spinnaker: Optional[float] = Form(None),
    sail_trinquette: Optional[float] = Form(None),
    sail_portant: Optional[float] = Form(None),
    tank_fuel: Optional[float] = Form(None),
    tank_water: Optional[float] = Form(None),
    engine_brand: Optional[str] = Form(None),
    engine_model: Optional[str] = Form(None),
    engine_serial: Optional[str] = Form(None),
    engine_power: Optional[float] = Form(None),
    engine_consumption: Optional[float] = Form(None),
    engine_hours_initial: Optional[float] = Form(None),
    engine_hours_date: Optional[str] = Form(None),
    insurance_company: Optional[str] = Form(None),
    insurance_policy: Optional[str] = Form(None),
    insurance_start: Optional[str] = Form(None),
    insurance_end: Optional[str] = Form(None),
    misc_notes: Optional[str] = Form(None),
):
    ship_id = get_current_ship_id(request)
    vals = (
        name or None, home_port or None, flag or None, mmsi or None, call_sign or None,
        registration or None, registry or None, issued_date or None, valid_until or None,
        loa, hull_length, waterline_length, beam, draft, air_draft,
        mast_height, clearance_no_mast, freeboard, displacement, ballast,
        sail_main, sail_genoa, sail_spinnaker, sail_trinquette, sail_portant,
        tank_fuel, tank_water,
        engine_brand or None, engine_model or None, engine_serial or None,
        engine_power, engine_consumption, engine_hours_initial,
        engine_hours_date or None,
        insurance_company or None, insurance_policy or None,
        insurance_start or None, insurance_end or None,
        misc_notes or None,
    )
    async with connect() as db:
        cursor = await db.execute("SELECT id FROM ship_info WHERE id = ?", (ship_id,))
        existing = await cursor.fetchone()
        if existing:
            await db.execute(
                """UPDATE ship_info SET
                   name=?, home_port=?, flag=?, mmsi=?, call_sign=?, registration=?, registry=?,
                   issued_date=?, valid_until=?, loa=?, hull_length=?, waterline_length=?,
                   beam=?, draft=?, air_draft=?, mast_height=?, clearance_no_mast=?,
                   freeboard=?, displacement=?, ballast=?, sail_main=?, sail_genoa=?,
                   sail_spinnaker=?, sail_trinquette=?, sail_portant=?, tank_fuel=?, tank_water=?,
                   engine_brand=?, engine_model=?, engine_serial=?, engine_power=?,
                   engine_consumption=?, engine_hours_initial=?, engine_hours_date=?,
                   insurance_company=?, insurance_policy=?, insurance_start=?, insurance_end=?,
                   misc_notes=?
                   WHERE id=?""",
                (*vals, ship_id),
            )
        else:
            cursor = await db.execute(
                """INSERT INTO ship_info (
                   name, home_port, flag, mmsi, call_sign, registration, registry,
                   issued_date, valid_until, loa, hull_length, waterline_length,
                   beam, draft, air_draft, mast_height, clearance_no_mast,
                   freeboard, displacement, ballast, sail_main, sail_genoa,
                   sail_spinnaker, sail_trinquette, sail_portant, tank_fuel, tank_water,
                   engine_brand, engine_model, engine_serial, engine_power,
                   engine_consumption, engine_hours_initial, engine_hours_date,
                   insurance_company, insurance_policy, insurance_start, insurance_end,
                   misc_notes)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                vals,
            )
            new_id = cursor.lastrowid
            await db.commit()
            response = RedirectResponse(url="/ship/info", status_code=303)
            response.set_cookie(key="ship_id", value=str(new_id), max_age=365 * 24 * 3600, httponly=True)
            return response
        await db.commit()
    return RedirectResponse(url="/ship/info", status_code=303)


@app.get("/ship/expenses", response_class=HTMLResponse)
async def ship_expenses(request: Request, tri: Optional[str] = None, ordre: Optional[str] = None):
    ship_id = get_current_ship_id(request)
    # Tri choisi par les flèches des titres de colonne. La colonne vient de
    # EXPENSE_SORTS et jamais de l'URL telle quelle : elle est interpolée dans
    # l'ORDER BY. Par défaut, les plus récentes d'abord.
    if tri not in EXPENSE_SORTS:
        tri, ordre = "date", "desc"
    ordre = "asc" if ordre == "asc" else "desc"
    column, is_text = EXPENSE_SORTS[tri]
    # Le texte se trie sans tenir compte des majuscules ni des accents (fold,
    # comme la recherche) ; les cases vides vont toujours en dernier, quel que
    # soit le sens ; à égalité, la date la plus récente d'abord.
    key = f"fold({column})" if is_text else column
    order_by = f"({column} IS NULL OR {column} = ''), {key} {ordre.upper()}, date DESC, id DESC"
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        await db.create_function("fold", 1, _fold_sql, deterministic=True)
        ship = await _fetch_ship(db, ship_id)
        cursor = await db.execute(
            # Le trombone de la liste ouvre le premier document de la dépense.
            f"""SELECT *,
                   (SELECT name FROM stopovers s WHERE s.id = expenses.stopover_id) AS port_name,
                   COALESCE((SELECT path FROM expense_documents d WHERE d.expense_id = expenses.id
                             ORDER BY d.id LIMIT 1),
                            (SELECT path FROM stopover_documents d WHERE d.stopover_id = expenses.stopover_id
                             ORDER BY d.id LIMIT 1)) AS first_doc,
                   (SELECT COUNT(*) FROM expense_documents d WHERE d.expense_id = expenses.id)
                   + (SELECT COUNT(*) FROM stopover_documents d WHERE d.stopover_id = expenses.stopover_id)
                   AS doc_count
                FROM expenses WHERE ship_id = ? ORDER BY {order_by}""", (ship_id,)
        )
        entries = await cursor.fetchall()
        # Nom du fournisseur → id de sa fiche. expenses.supplier retient un nom,
        # le même que celui que propose le formulaire (société, à défaut nom du
        # contact) ; un nom sans fiche dans le carnet reste sans lien.
        cursor = await db.execute(
            "SELECT id, COALESCE(company, contact_name) FROM contacts WHERE ship_id = ?", (ship_id,)
        )
        supplier_ids = {name: cid for cid, name in await cursor.fetchall() if name}
    return templates.TemplateResponse(
        "ship/expenses.html",
        {
            "request": request, "active_section": "ship",
            "current_ship": dict(ship) if ship else None,
            "entries": [dict(e) for e in entries],
            "supplier_ids": supplier_ids,
            "tri": tri, "ordre": ordre,
        },
    )


# Colonnes de la liste des comptes que l'on peut trier : nom dans l'URL →
# (colonne SQL, texte ?). Seules ces colonnes peuvent finir dans l'ORDER BY.
EXPENSE_SORTS = {
    "date": ("date", False),
    "montant": ("unit_price", False),
    "objet": ("designation", True),
    "type": ("expense_type", True),
    "fournisseur": ("supplier", True),
}


# Types de frais proposés dans le formulaire des comptes. Valeurs *stockées* :
# en renommer un laisse les lignes existantes sur l'ancien libellé, que le
# formulaire d'édition continue d'afficher (voir expenses_form.html). None
# marque le séparateur entre les types et « Autre ».
EXPENSE_TYPES = ["Equipement", "Entretien", "Escale", "Stationnement", "Administratif", None, "Autre"]

# Valeur de l'option « Saisir manuellement » du fournisseur. Ce n'est pas un
# nom : la dépense est enregistrée sans fournisseur, puis le formulaire de
# contact s'ouvre et lui impute le contact créé (voir create_contact).
NEW_CONTACT = "__nouveau__"


def _after_expense_save(entry_id: int, supplier: Optional[str]) -> RedirectResponse:
    """Liste des comptes, ou création du contact si c'est ce qu'on a demandé."""
    if supplier == NEW_CONTACT:
        return RedirectResponse(url=f"/ship/contacts/new?expense_id={entry_id}", status_code=303)
    return RedirectResponse(url="/ship/expenses", status_code=303)


def _expense_balance(unit_price, paid):
    """Solde et montant payé, recalculés à chaque enregistrement.

    Sans montant il n'y a pas de solde ; avec un montant, un payé vide vaut 0.
    """
    if unit_price is None:
        return None, paid
    paid = paid or 0
    return unit_price - paid, paid


async def _stopover_of_expense(db, expense_id: int) -> Optional[int]:
    """L'escale qui a créé cette dépense, ou None pour une dépense ordinaire."""
    cursor = await db.execute("SELECT stopover_id FROM expenses WHERE id = ?", (expense_id,))
    row = await cursor.fetchone()
    return row[0] if row else None


async def _expense_form(request: Request, entry: Optional[dict], supplier: Optional[str] = None):
    """Formulaire des comptes, en création (entry=None) comme en modification."""
    ship_id = get_current_ship_id(request)
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        ship = await _fetch_ship(db, ship_id)
        cursor = await db.execute(
            "SELECT id, company, contact_name FROM contacts WHERE ship_id = ? ORDER BY company, contact_name",
            (ship_id,),
        )
        contacts = await cursor.fetchall()
        documents = []
        if entry:
            cursor = await db.execute(
                "SELECT * FROM expense_documents WHERE expense_id = ? ORDER BY id", (entry["id"],)
            )
            documents = [dict(d) for d in await cursor.fetchall()]
        # Dépense d'une escale : l'escale (pour y renvoyer) et ses reçus.
        stopover, stopover_docs = None, []
        if entry and entry.get("stopover_id"):
            cursor = await db.execute(
                "SELECT id, name, locality, arrival_date, departure_date FROM stopovers WHERE id = ?",
                (entry["stopover_id"],))
            row = await cursor.fetchone()
            stopover = dict(row) if row else None
            cursor = await db.execute(
                "SELECT * FROM stopover_documents WHERE stopover_id = ? ORDER BY id", (entry["stopover_id"],))
            stopover_docs = [dict(d) for d in await cursor.fetchall()]
    return templates.TemplateResponse(
        "ship/expenses_form.html",
        {
            "request": request, "active_section": "ship",
            "current_ship": dict(ship) if ship else None,
            "contacts": [dict(c) for c in contacts],
            "entry": entry,
            "expense_types": EXPENSE_TYPES,
            "new_contact": NEW_CONTACT,
            # Date du jour préremplie, en heure locale comme le reste du journal.
            "today": datetime.now().strftime("%Y-%m-%d"),
            "documents": documents,
            # Fournisseur préchoisi d'une nouvelle dépense : ouverte depuis la
            # fiche d'un contact (« + Nouvelle dépense »).
            "supplier": supplier,
            "doc_accept": ",".join(sorted(DOC_SUFFIXES)),
            "doc_max_bytes": DOC_MAX_BYTES,
            "stopover": stopover,
            "stopover_docs": stopover_docs,
        },
    )


@app.get("/ship/expenses/new", response_class=HTMLResponse)
async def new_expense_form(request: Request, fournisseur: Optional[str] = None):
    return await _expense_form(request, None, fournisseur)


@app.post("/ship/expenses/new")
async def create_expense(
    request: Request,
    date: Optional[str] = Form(None),
    designation: Optional[str] = Form(None),
    description: Optional[str] = Form(None),
    unit_price: Optional[float] = Form(None),
    paid: Optional[float] = Form(None),
    expense_type: Optional[str] = Form(None),
    payment: Optional[str] = Form(None),
    supplier: Optional[str] = Form(None),
    doc_title: Optional[str] = Form(None),
    document_file: List[UploadFile] = File([]),
):
    ship_id = get_current_ship_id(request)
    balance, paid = _expense_balance(unit_price, paid)
    async with connect() as db:
        cursor = await db.execute(
            """INSERT INTO expenses (ship_id, date, designation, description, unit_price, paid,
                                     balance, expense_type, payment, supplier)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (ship_id, date or None, designation or None, description or None, unit_price, paid, balance,
             expense_type or None, payment or None,
             None if supplier == NEW_CONTACT else supplier or None),
        )
        entry_id = cursor.lastrowid
        # Un premier document peut partir avec la dépense, avant qu'elle existe.
        files = [f for f in document_file if f.filename]
        for upload in files:
            await _add_expense_document(db, entry_id, doc_title if len(files) == 1 else None, upload)
        await db.commit()
    return _after_expense_save(entry_id, supplier)


# ── Import des comptes ────────────────────────────────────────────────────────
# Un tableur (CSV ou Excel .xlsx) devient une série de dépenses, en deux temps :
# lecture et aperçu d'abord, sans rien écrire, puis enregistrement sur
# confirmation. Déclaré avant /ship/expenses/{entry_id}, qui prendrait
# « import » pour un id.

PAYMENT_MODES = ["Carte", "Espèces", "Virement", "Chèque"]
templates.env.globals["payment_modes"] = PAYMENT_MODES

# Colonnes du fichier modèle, dans l'ordre de la fiche, et la colonne qu'elles
# remplissent. L'import reconnaît aussi les variantes de IMPORT_ALIASES : un
# tableur existant n'a pas à reprendre les titres exacts.
IMPORT_COLUMNS = [
    ("Date", "date"), ("Montant", "unit_price"), ("Objet", "designation"),
    ("Type de frais", "expense_type"), ("Fournisseur", "supplier"), ("Payé", "paid"),
    ("Paiement", "payment"), ("Description", "description"),
]
IMPORT_ALIASES = {
    "date": "date",
    "montant": "unit_price", "montant (€)": "unit_price", "montant €": "unit_price",
    "prix": "unit_price", "pu tvac": "unit_price", "total": "unit_price",
    "objet": "designation", "designation": "designation", "libelle": "designation",
    "type de frais": "expense_type", "type frais": "expense_type", "type": "expense_type",
    "fournisseur": "supplier",
    "paye": "paid", "paye (€)": "paid", "paye €": "paid",
    "paiement": "payment", "mode de paiement": "payment",
    "description": "description", "notes": "description", "remarques": "description",
}
IMPORT_MAX_BYTES = 5 * 1024 * 1024   # un tableur de comptes pèse quelques Ko


def _import_amount(value):
    """« 1 234,56 € », « 1.234,56 », 1234.56 → 1234.56 ; vide → None.
    Lève ValueError si ce n'est pas un nombre."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return round(float(value), 2)
    text = re.sub(r"[\s  €]", "", str(value))
    if not text:
        return None
    # Des deux séparateurs, le dernier est la décimale : « 1.234,56 » comme
    # « 1,234.56 ». Un seul, quel qu'il soit, est la décimale.
    if "," in text and "." in text:
        thousands = "." if text.rfind(",") > text.rfind(".") else ","
        text = text.replace(thousands, "")
    text = text.replace(",", ".")
    return round(float(text), 2)


def _import_date(value):
    """Cellule date d'Excel, « 24/09/2026 », « 24/09/26 », « 2026-09-24 »… →
    « 2026-09-24 » ; vide → None. Lève ValueError sinon."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (int, float)):
        # Numéro de série Excel, quand la cellule n'est pas typée date.
        return (date(1899, 12, 30) + timedelta(days=int(value))).isoformat()
    text = str(value).strip().split(" ")[0]
    for fmt in ("%d/%m/%Y", "%d/%m/%y", "%Y-%m-%d", "%d-%m-%Y", "%d.%m.%Y", "%d.%m.%y"):
        try:
            return datetime.strptime(text, fmt).strftime("%Y-%m-%d")
        except ValueError:
            pass
    raise ValueError(text)


def _read_sheet(filename: str, data: bytes) -> list:
    """Le fichier en liste de lignes (listes de cellules), titres compris."""
    # Le champ fichier n'impose aucun type (voir expenses_import.html) : c'est
    # ici qu'une photo ou un PDF choisi par erreur est refusé, clairement.
    suffix = Path(filename).suffix.lower()
    if suffix not in (".csv", ".txt", ".xlsx", ".xls"):
        raise ValueError(f"Format non reconnu ({suffix or 'sans extension'}) : "
                         "choisissez un fichier Excel (.xlsx) ou CSV.")
    if filename.lower().endswith(".xlsx"):
        try:
            # Importé ici et non en tête : si la bibliothèque manquait (pip
            # hors réseau sur le Pi), l'app démarre quand même, seul l'import
            # Excel est refusé.
            from openpyxl import load_workbook
        except ImportError:
            raise ValueError("L'import Excel n'est pas disponible ici : enregistrez le fichier en CSV.")
        sheet = load_workbook(io.BytesIO(data), read_only=True, data_only=True).worksheets[0]
        return [list(row) for row in sheet.iter_rows(values_only=True)]
    if filename.lower().endswith(".xls"):
        raise ValueError("L'ancien format .xls n'est pas lu : enregistrez le fichier en .xlsx ou en CSV.")
    # CSV : UTF-8 (avec ou sans BOM) d'abord, puis l'encodage Windows d'Excel.
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    # Excel en français sépare par « ; », d'autres par « , » ou tabulation.
    first = text.splitlines()[0] if text else ""
    delimiter = max(";,\t", key=first.count)
    return [row for row in csv.reader(io.StringIO(text), delimiter=delimiter)]


def _cell(value):
    """Cellule nettoyée : texte sans espaces autour, vide → None."""
    if isinstance(value, str):
        value = value.strip()
    return None if value == "" else value


def _find_header(rows: list, aliases: dict, required: set, message: str):
    """La ligne de titres et, pour chaque colonne du fichier reconnue, la
    colonne de la base qu'elle remplit : (index de la ligne, {n° : colonne}).

    C'est la première des dix premières lignes qui porte l'un des titres
    `required` : un tableur a parfois un intitulé ou une ligne vide au-dessus.
    Sinon ValueError(message)."""
    for i, row in enumerate(rows[:10]):
        found = {}
        for j, cell in enumerate(row):
            key = _fold(str(cell or "")).strip()
            if key in aliases and aliases[key] not in found.values():
                found[j] = aliases[key]
        if required & set(found.values()):
            return i, found
    raise ValueError(message)


def _import_template(fmt: str, headers: list, widths: tuple, name: str, customize=None) -> Response:
    """Fichier modèle vide, en CSV ou en Excel : les titres de colonnes, rien
    d'autre — une ligne d'exemple risquerait d'être importée avec le reste.
    `customize(feuille)` ajoute au modèle Excel ses listes et formats."""
    if fmt == "csv":
        out = io.StringIO()
        csv.writer(out, delimiter=";").writerow(headers)
        # BOM : sans lui, Excel ouvre l'UTF-8 comme du Windows et « Payé »
        # devient « PayÃ© ».
        return Response(
            ("\ufeff" + out.getvalue()).encode("utf-8"), media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="modele-{name}.csv"'},
        )
    if fmt == "xlsx":
        from openpyxl import Workbook
        from openpyxl.styles import Font
        wb = Workbook()
        ws = wb.active
        ws.title = name.capitalize()
        ws.append(headers)
        for cell in ws[1]:
            cell.font = Font(bold=True)
        for index, width in enumerate(widths):
            ws.column_dimensions[chr(ord("A") + index)].width = width
        ws.freeze_panes = "A2"
        if customize:
            customize(ws)
        out = io.BytesIO()
        wb.save(out)
        return Response(
            out.getvalue(),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="modele-{name}.xlsx"'},
        )
    raise HTTPException(status_code=404, detail="Format inconnu")


def _dropdown(ws, column: str, values: list):
    """Liste déroulante sur une colonne du modèle Excel, pour taper les
    valeurs que l'app connaît ; une autre reste possible (erreur non bloquante)."""
    from openpyxl.worksheet.datavalidation import DataValidation
    dv = DataValidation(type="list", formula1='"' + ",".join(values) + '"', showErrorMessage=False)
    dv.add(f"{column}2:{column}1000")
    ws.add_data_validation(dv)


async def _parse_expense_import(db, ship_id: int, filename: str, data: bytes) -> dict:
    """Lit le fichier et prépare l'aperçu : lignes valides, doublons ignorés,
    erreurs, et avertissements (valeur hors liste, contact à créer)."""
    rows = _read_sheet(filename, data)
    header_index, mapping = _find_header(
        rows, IMPORT_ALIASES, {"designation"},
        "Colonne « Objet » introuvable : la première ligne doit porter les titres "
        "du fichier modèle (Date, Montant, Objet…).",
    )

    cursor = await db.execute(
        "SELECT id, COALESCE(company, contact_name) FROM contacts WHERE ship_id = ?", (ship_id,)
    )
    contacts = {_fold(name): name for _, name in await cursor.fetchall() if name}
    cursor = await db.execute(
        "SELECT date, designation, unit_price FROM expenses WHERE ship_id = ?", (ship_id,)
    )
    existing = {
        (d, _fold(o or ""), round(m, 2) if m is not None else None)
        for d, o, m in await cursor.fetchall()
    }
    types = {_fold(t): t for t in EXPENSE_TYPES if t}
    payments = {_fold(m): m for m in PAYMENT_MODES}

    lines, new_suppliers = [], {}
    for number, row in enumerate(rows[header_index + 1:], start=header_index + 2):
        raw = {col: _cell(row[j]) if j < len(row) else None for j, col in mapping.items()}
        if all(v is None for v in raw.values()):
            continue   # ligne vide
        line = {"line": number, "errors": [], "notes": [], "status": "ok"}
        try:
            line["date"] = _import_date(raw.get("date"))
        except ValueError as exc:
            line["date"] = None
            line["errors"].append(f"date illisible « {exc} »")
        for col, label in (("unit_price", "montant"), ("paid", "payé")):
            try:
                line[col] = _import_amount(raw.get(col))
            except ValueError:
                line[col] = None
                line["errors"].append(f"{label} illisible « {raw.get(col)} »")
        line["designation"] = str(raw["designation"]) if raw.get("designation") is not None else None
        line["description"] = str(raw["description"]) if raw.get("description") is not None else None
        if not line["designation"]:
            line["errors"].append("objet manquant")
        if not line["date"] and not any("date" in e for e in line["errors"]):
            line["errors"].append("date manquante")

        # Type de frais et mode de paiement : une valeur de la liste est
        # ramenée à son orthographe exacte (« entretien » → « Entretien ») ;
        # une autre (« Refit », « Ricci ») est gardée telle quelle, et la fiche
        # sait l'afficher.
        for col, known, label in (("expense_type", types, "type"), ("payment", payments, "paiement")):
            value = raw.get(col)
            if value is None:
                line[col] = None
            elif _fold(str(value)) in known:
                line[col] = known[_fold(str(value))]
            else:
                line[col] = str(value)
                line["notes"].append(f"{label} « {value} » hors liste, gardé tel quel")

        supplier = raw.get("supplier")
        if supplier is None:
            line["supplier"] = None
        elif _fold(str(supplier)) in contacts:
            line["supplier"] = contacts[_fold(str(supplier))]
        else:
            # Le même fournisseur nouveau sur plusieurs lignes n'est créé
            # qu'une fois, sous l'orthographe de sa première apparition.
            line["supplier"] = new_suppliers.setdefault(_fold(str(supplier)), str(supplier))
            line["notes"].append(f"contact « {line['supplier']} » créé")

        if line["errors"]:
            line["status"] = "error"
        elif (line["date"], _fold(line["designation"]), line["unit_price"]) in existing:
            line["status"] = "duplicate"
        lines.append(line)

    return {
        "lines": lines,
        "valid": [l for l in lines if l["status"] == "ok"],
        "new_suppliers": sorted({
            l["supplier"] for l in lines
            if l["status"] == "ok" and l["supplier"] and _fold(l["supplier"]) not in contacts
        }),
    }


@app.get("/ship/expenses/import", response_class=HTMLResponse)
async def expense_import_form(request: Request):
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        ship = await _fetch_ship(db, get_current_ship_id(request))
    return templates.TemplateResponse(
        "ship/expenses_import.html",
        {"request": request, "active_section": "ship",
         "current_ship": dict(ship) if ship else None,
         "columns": [c for c, _ in IMPORT_COLUMNS], "preview": None, "error": None},
    )


@app.get("/ship/expenses/import/modele.{fmt}")
async def expense_import_template(fmt: str):
    def customize(ws):
        _dropdown(ws, "D", [t for t in EXPENSE_TYPES if t])
        _dropdown(ws, "G", PAYMENT_MODES)
        for row in range(2, 1001):
            ws[f"A{row}"].number_format = "DD/MM/YYYY"
            for column in ("B", "F"):
                ws[f"{column}{row}"].number_format = "#,##0.00"
    return _import_template(fmt, [c for c, _ in IMPORT_COLUMNS],
                            (12, 12, 32, 16, 24, 12, 14, 40), "comptes", customize)


@app.post("/ship/expenses/import", response_class=HTMLResponse)
async def expense_import_preview(request: Request, file: Optional[UploadFile] = File(None)):
    """Premier temps : lire et montrer, sans rien enregistrer."""
    ship_id = get_current_ship_id(request)
    preview, error = None, None
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        ship = await _fetch_ship(db, ship_id)
        db.row_factory = None
        if file is None or not file.filename:
            error = "Choisissez d'abord un fichier."
        else:
            data = await file.read(IMPORT_MAX_BYTES + 1)
            if len(data) > IMPORT_MAX_BYTES:
                error = "Fichier trop volumineux pour un tableau de comptes (plus de 5 Mo)."
            else:
                try:
                    preview = await _parse_expense_import(db, ship_id, file.filename, data)
                except ValueError as exc:
                    error = str(exc)
                except Exception:
                    error = "Ce fichier n'a pas pu être lu comme un tableur CSV ou Excel."
    return templates.TemplateResponse(
        "ship/expenses_import.html",
        {"request": request, "active_section": "ship",
         "current_ship": dict(ship) if ship else None,
         "columns": [c for c, _ in IMPORT_COLUMNS], "preview": preview, "error": error,
         "filename": file.filename if file else None,
         # Les lignes valides repartent avec la confirmation, déjà lues et
         # nettoyées : le fichier n'est ni gardé sur le Pi ni renvoyé.
         "payload": json.dumps(preview["valid"], ensure_ascii=False) if preview else None},
    )


@app.post("/ship/expenses/import/confirm")
async def expense_import_confirm(request: Request, payload: str = Form(...)):
    """Second temps : enregistrer les lignes confirmées."""
    ship_id = get_current_ship_id(request)
    lines = json.loads(payload)
    async with connect() as db:
        # Revérifiés ici : entre l'aperçu et la confirmation, une autre
        # saisie a pu créer le contact ou la dépense.
        cursor = await db.execute(
            "SELECT COALESCE(company, contact_name) FROM contacts WHERE ship_id = ?", (ship_id,)
        )
        known = {_fold(n) for (n,) in await cursor.fetchall() if n}
        cursor = await db.execute(
            "SELECT date, designation, unit_price FROM expenses WHERE ship_id = ?", (ship_id,)
        )
        existing = {(d, _fold(o or ""), round(m, 2) if m is not None else None)
                    for d, o, m in await cursor.fetchall()}
        for line in lines:
            key = (line.get("date"), _fold(line.get("designation") or ""), line.get("unit_price"))
            if key in existing or not line.get("designation"):
                continue
            existing.add(key)
            supplier = line.get("supplier")
            if supplier and _fold(supplier) not in known:
                await db.execute(
                    "INSERT INTO contacts (ship_id, company) VALUES (?, ?)", (ship_id, supplier)
                )
                known.add(_fold(supplier))
            balance, paid = _expense_balance(line.get("unit_price"), line.get("paid"))
            await db.execute(
                """INSERT INTO expenses (ship_id, date, designation, description, unit_price, paid, balance,
                                         expense_type, payment, supplier)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (ship_id, line.get("date"), line.get("designation"), line.get("description"),
                 line.get("unit_price"), paid, balance, line.get("expense_type"),
                 line.get("payment"), supplier),
            )
        await db.commit()
    return RedirectResponse(url="/ship/expenses", status_code=303)


@app.get("/ship/expenses/{entry_id}", response_class=HTMLResponse)
async def expense_detail(request: Request, entry_id: int):
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("SELECT * FROM expenses WHERE id = ?", (entry_id,))
        entry = await cursor.fetchone()
        signature = await _signature(db, "expenses", entry_id) if entry else None
    if entry is None:
        raise HTTPException(status_code=404, detail="Expense not found")
    return await _expense_form(request, {**dict(entry), "signature": signature})


# unit_type et category restent en base mais ne sont plus saisis : l'UPDATE ne
# les touche pas, si bien qu'une ligne ancienne garde ce qu'elle avait.
@app.post("/ship/expenses/{entry_id}/edit")
async def update_expense(
    entry_id: int,
    date: Optional[str] = Form(None),
    designation: Optional[str] = Form(None),
    description: Optional[str] = Form(None),
    unit_price: Optional[float] = Form(None),
    paid: Optional[float] = Form(None),
    expense_type: Optional[str] = Form(None),
    payment: Optional[str] = Form(None),
    supplier: Optional[str] = Form(None),
    auto: Optional[str] = Form(None),
):
    balance, paid = _expense_balance(unit_price, paid)
    async with connect() as db:
        # La dépense d'une escale : montant, objet, fournisseur et catégorie
        # viennent de l'escale (_sync_stopover_expense) et se modifient
        # là-bas ; ici, la date, le payé, le mode de paiement et la
        # description, que la synchronisation ne réécrit plus une fois saisis.
        if await _stopover_of_expense(db, entry_id):
            await db.execute(
                """UPDATE expenses SET date = COALESCE(?, date), paid = ?, balance = unit_price - ?,
                                       payment = ?, description = ?
                   WHERE id = ?""",
                (date or None, paid or 0, paid or 0, payment or None, description or None, entry_id),
            )
            await db.commit()
            if auto:
                return JSONResponse({"ok": True})
            return RedirectResponse(url=f"/ship/expenses/{entry_id}", status_code=303)
        # Les documents ont leurs propres formulaires (expense_documents).
        await db.execute(
            """UPDATE expenses SET date = ?, designation = ?, description = ?,
                   unit_price = ?, paid = ?,
                   balance = ?, expense_type = ?, payment = ?, supplier = ?
               WHERE id = ?""",
            (date or None, designation or None, description or None, unit_price, paid, balance,
             expense_type or None, payment or None,
             None if supplier == NEW_CONTACT else supplier or None, entry_id),
        )
        await db.commit()
    # Enregistrement automatique (un champ quitté, expenses_form.html) : la
    # page reste.
    if auto and supplier != NEW_CONTACT:
        return JSONResponse({"ok": True})
    return _after_expense_save(entry_id, supplier)


async def _add_expense_document(db, expense_id: int, title: Optional[str],
                                upload: Optional[UploadFile]) -> bool:
    """Enregistre le fichier dans IMG/Invoices-Receipts/ et l'ajoute aux
    documents de la dépense ; sans titre, celui du fichier. Sans fichier,
    rien."""
    path = await _save_document(upload)
    if not path:
        return False
    await db.execute(
        "INSERT INTO expense_documents (expense_id, title, path, created_at) VALUES (?, ?, ?, ?)",
        (expense_id, (title or "").strip() or _doc_title(upload.filename), path,
         datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
    )
    return True


@app.post("/ship/expenses/{entry_id}/documents/new")
async def add_expense_document(
    entry_id: int,
    title: Optional[str] = Form(None),
    document_file: List[UploadFile] = File([]),
):
    """Un ou plusieurs fichiers (déposés ensemble sur la section Documents) ;
    le titre saisi ne vaut que pour un fichier seul, sinon chacun prend le
    nom du sien."""
    files = [f for f in document_file if f.filename]
    async with connect() as db:
        for upload in files:
            await _add_expense_document(db, entry_id, title if len(files) == 1 else None, upload)
        await db.commit()
    return RedirectResponse(url=f"/ship/expenses/{entry_id}#documents", status_code=303)


@app.post("/ship/expenses/documents/{doc_id}/title")
async def rename_expense_document(doc_id: int, value: Optional[str] = Form(None)):
    """Titre d'un document, modifié sur place dans la liste de la dépense ;
    vidé, il garde l'ancien plutôt que de rester sans nom."""
    async with connect() as db:
        cursor = await db.execute("SELECT expense_id FROM expense_documents WHERE id = ?", (doc_id,))
        row = await cursor.fetchone()
        if (value or "").strip():
            await db.execute("UPDATE expense_documents SET title = ? WHERE id = ?", (value.strip(), doc_id))
            await db.commit()
    return RedirectResponse(url=f"/ship/expenses/{row[0]}#documents" if row else "/ship/expenses",
                            status_code=303)


@app.post("/ship/expenses/documents/{doc_id}/delete")
async def delete_expense_document(doc_id: int):
    """Retire le document de la dépense ; le fichier reste dans IMG/, comme
    pour les documents du navire."""
    async with connect() as db:
        cursor = await db.execute("SELECT expense_id FROM expense_documents WHERE id = ?", (doc_id,))
        row = await cursor.fetchone()
        await db.execute("DELETE FROM expense_documents WHERE id = ?", (doc_id,))
        await db.commit()
    return RedirectResponse(url=f"/ship/expenses/{row[0]}#documents" if row else "/ship/expenses",
                            status_code=303)


@app.post("/ship/expenses/{entry_id}/delete")
async def delete_expense(entry_id: int, retour: Optional[str] = Form(None)):
    async with connect() as db:
        # La dépense d'une escale disparaît avec elle, ou quand on vide son Total.
        if await _stopover_of_expense(db, entry_id):
            return RedirectResponse(url=f"/ship/expenses/{entry_id}", status_code=303)
        await db.execute("DELETE FROM expenses WHERE id = ?", (entry_id,))
        await db.commit()
    # Supprimée depuis la fiche d'un fournisseur : retour à cette fiche. Seul ce
    # chemin-là est suivi, jamais une adresse quelconque.
    if retour and re.fullmatch(r"/ship/contacts/\d+", retour):
        return RedirectResponse(url=f"{retour}#achats", status_code=303)
    return RedirectResponse(url="/ship/expenses", status_code=303)


@app.get("/ship/todo", response_class=HTMLResponse)
async def ship_todo(request: Request):
    ship_id = get_current_ship_id(request)
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        ship = await _fetch_ship(db, ship_id)
        # Du plus récent au plus ancien : les tâches à faire par date de
        # création (les urgentes d'abord), les terminées par date de
        # réalisation. id départage : les tâches importées partagent une même
        # date de création, et l'id suit l'ordre de l'ancienne liste.
        cursor = await db.execute(
            """SELECT t.*, COALESCE(c.company, c.contact_name) AS contact_label
               FROM todo_items t LEFT JOIN contacts c ON c.id = t.contact_id
               WHERE t.ship_id = ?
               ORDER BY
                 CASE WHEN t.status = 'Terminé' THEN 1 ELSE 0 END,
                 CASE WHEN t.status = 'Terminé' THEN 0 ELSE t.urgent END DESC,
                 CASE WHEN t.status = 'Terminé' THEN t.completed_at ELSE t.created_at END DESC,
                 t.id DESC""",
            (ship_id,),
        )
        items = await cursor.fetchall()
    return templates.TemplateResponse(
        "ship/todo.html",
        {
            "request": request, "active_section": "ship",
            "current_ship": dict(ship) if ship else None,
            "items": [dict(i) for i in items],
        },
    )


async def _todo_contacts(db, ship_id: int) -> list[dict]:
    """Les contacts du navire, pour le menu « Prestataire » d'une tâche : la
    société, à défaut le nom, dans l'ordre alphabétique (accents ignorés)."""
    cursor = await db.execute(
        "SELECT id, COALESCE(company, contact_name) AS label FROM contacts WHERE ship_id = ?",
        (ship_id,),
    )
    rows = [{"id": r[0], "label": r[1]} for r in await cursor.fetchall() if r[1]]
    return sorted(rows, key=lambda r: _fold(r["label"]))


@app.get("/ship/todo/new", response_class=HTMLResponse)
async def new_todo_form(request: Request, next: Optional[str] = None):
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        ship = await _fetch_ship(db, get_current_ship_id(request))
        contacts = await _todo_contacts(db, get_current_ship_id(request))
    return templates.TemplateResponse(
        "ship/todo_new.html",
        {
            "request": request,
            "active_section": "ship",
            "current_ship": dict(ship) if ship else None,
            # Où renvoie « Annuler » : la page d'où l'on vient (une route),
            # /ship/todo par défaut.
            "next": next,
            "contacts": contacts,
            "documents": [], "doc_max_bytes": DOC_MAX_BYTES, "doc_accept": ",".join(sorted(DOC_SUFFIXES)),
        },
    )


@app.post("/ship/todo/new")
async def create_todo_item(
    request: Request,
    title: str = Form(...),
    task: Optional[str] = Form(None),
    urgent: Optional[str] = Form(None),
    due_date: Optional[str] = Form(None),
    photo_path: Optional[str] = Form(None),
    photo_file: Optional[UploadFile] = File(None),
    contact_id: Optional[str] = Form(None),
    next: Optional[str] = Form(None),
    doc_title: Optional[str] = Form(None),
    document_file: List[UploadFile] = File([]),
):
    ship_id = get_current_ship_id(request)
    photo = await _save_todo_photo(photo_file) or photo_path or None
    async with connect() as db:
        cursor = await db.execute(
            "INSERT INTO todo_items (ship_id, title, task, urgent, due_date, photo_path, contact_id)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (ship_id, title, task or None, 1 if urgent else 0, due_date or None, photo,
             int(contact_id) if contact_id else None),
        )
        # Les documents choisis à la création partent avec la tâche (champs
        # doc_title / document_file de la section Documents).
        files = [f for f in document_file if f.filename]
        for upload in files:
            await _add_todo_document(db, cursor.lastrowid, doc_title if len(files) == 1 else None, upload)
        await db.commit()
    # Retour à la page appelante (une route) quand le formulaire en portait une.
    return RedirectResponse(url=next or "/ship/todo", status_code=303)


@app.get("/ship/todo/{item_id}/edit", response_class=HTMLResponse)
async def edit_todo_form(request: Request, item_id: int, next: Optional[str] = None):
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        ship = await _fetch_ship(db, get_current_ship_id(request))
        cursor = await db.execute("SELECT * FROM todo_items WHERE id = ?", (item_id,))
        item = await cursor.fetchone()
        contacts = await _todo_contacts(db, get_current_ship_id(request))
        cursor = await db.execute("SELECT * FROM todo_documents WHERE todo_id = ? ORDER BY id", (item_id,))
        documents = [dict(d) for d in await cursor.fetchall()]
        signature = await _signature(db, "todo_items", item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Item not found")
    return templates.TemplateResponse(
        "ship/todo_edit.html",
        {
            "request": request, "active_section": "ship",
            "current_ship": dict(ship) if ship else None,
            "item": {**dict(item), "signature": signature},
            # Idem : « Retour » revient à la page appelante.
            "next": next,
            "contacts": contacts,
            "documents": documents, "doc_max_bytes": DOC_MAX_BYTES, "doc_accept": ",".join(sorted(DOC_SUFFIXES)),
        },
    )


@app.post("/ship/todo/{item_id}/edit")
async def update_todo_item(
    item_id: int,
    title: Optional[str] = Form(None),
    task: Optional[str] = Form(None),
    urgent: Optional[str] = Form(None),
    status: Optional[str] = Form(None),
    due_date: Optional[str] = Form(None),
    completed_at: Optional[str] = Form(None),
    photo_path: Optional[str] = Form(None),
    photo_file: Optional[UploadFile] = File(None),
    contact_id: Optional[str] = Form(None),
    next: Optional[str] = Form(None),
    auto: Optional[str] = Form(None),
):
    # A newly chosen file wins over the text field, which still holds the old path.
    photo = await _save_todo_photo(photo_file) or photo_path or None
    status = status or 'A faire'
    # Une date de réalisation passée ou du jour termine une tâche restée « À
    # faire » (le formulaire le fait déjà à l'écran, voir _todo_form.html).
    if status == 'A faire' and completed_at and completed_at <= datetime.now().strftime("%Y-%m-%d"):
        status = 'Terminé'
    # Le statut commande la date de réalisation, et l'emporte sur la case du
    # formulaire : « À faire » l'efface — une tâche rouverte n'a pas de date de
    # réalisation — et « En cours » la met toujours à aujourd'hui. Seul
    # « Terminé » laisse la date saisie à la main.
    if status == 'A faire':
        completed_at = None
    elif status == 'En cours':
        completed_at = datetime.now().strftime("%Y-%m-%d")
    async with connect() as db:
        await db.execute(
            """UPDATE todo_items SET title=?, task=?, urgent=?, status=?, due_date=?, completed_at=?, photo_path=?,
                      contact_id=?
               WHERE id=?""",
            (title or None, task or None, 1 if urgent else 0, status, due_date or None,
             completed_at or None, photo, int(contact_id) if contact_id else None, item_id),
        )
        await db.commit()
    # Enregistrement automatique (un champ quitté, _todo_form.html) : la page
    # reste ; elle reprend ce que le serveur a décidé — statut et date de
    # réalisation se commandent l'un l'autre, et la photo envoyée a un chemin.
    if auto:
        return JSONResponse({"ok": True, "status": status, "completed_at": completed_at or "",
                             "photo_path": photo or ""})
    # Idem : la route d'où l'on vient, /ship/todo sinon.
    return RedirectResponse(url=next or "/ship/todo", status_code=303)


async def _add_todo_document(db, todo_id: int, title: Optional[str],
                             upload: Optional[UploadFile]) -> bool:
    """Enregistre le fichier dans IMG/To-Do/ et l'ajoute aux documents de la
    tâche ; sans titre, celui du fichier. Sans fichier, rien."""
    path = await _save_todo_document(upload)
    if not path:
        return False
    await db.execute(
        "INSERT INTO todo_documents (todo_id, title, path, created_at) VALUES (?, ?, ?, ?)",
        (todo_id, (title or "").strip() or _doc_title(upload.filename), path,
         datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
    )
    return True


@app.post("/ship/todo/{item_id}/documents/new")
async def add_todo_document(
    item_id: int,
    title: Optional[str] = Form(None),
    document_file: List[UploadFile] = File([]),
):
    """Un ou plusieurs fichiers ; le titre saisi ne vaut que pour un fichier
    seul, sinon chacun prend le nom du sien."""
    files = [f for f in document_file if f.filename]
    async with connect() as db:
        for upload in files:
            await _add_todo_document(db, item_id, title if len(files) == 1 else None, upload)
        await db.commit()
    return RedirectResponse(url=f"/ship/todo/{item_id}/edit#documents", status_code=303)


@app.post("/ship/todo/documents/{doc_id}/title")
async def rename_todo_document(doc_id: int, value: Optional[str] = Form(None)):
    """Titre modifié sur place ; vidé, il garde l'ancien."""
    async with connect() as db:
        cursor = await db.execute("SELECT todo_id FROM todo_documents WHERE id = ?", (doc_id,))
        row = await cursor.fetchone()
        if (value or "").strip():
            await db.execute("UPDATE todo_documents SET title = ? WHERE id = ?", (value.strip(), doc_id))
            await db.commit()
    return RedirectResponse(url=f"/ship/todo/{row[0]}/edit#documents" if row else "/ship/todo",
                            status_code=303)


# `remove` et non `delete` : retirer un document joint par erreur ne demande
# que le droit « modifier » (Capitaine), pas « supprimer » (Amiral).
@app.post("/ship/todo/documents/{doc_id}/remove")
async def remove_todo_document(doc_id: int):
    """Retire le document de la tâche ; le fichier reste dans IMG/."""
    async with connect() as db:
        cursor = await db.execute("SELECT todo_id FROM todo_documents WHERE id = ?", (doc_id,))
        row = await cursor.fetchone()
        await db.execute("DELETE FROM todo_documents WHERE id = ?", (doc_id,))
        await db.commit()
    return RedirectResponse(url=f"/ship/todo/{row[0]}/edit#documents" if row else "/ship/todo",
                            status_code=303)


@app.post("/ship/todo/{item_id}/done")
async def mark_todo_done(item_id: int, next: Optional[str] = Form(None)):
    today = datetime.now().strftime("%Y-%m-%d")
    async with connect() as db:
        await db.execute(
            "UPDATE todo_items SET status='Terminé', completed_at=? WHERE id=? AND status != 'Terminé'",
            (today, item_id),
        )
        await db.commit()
    return RedirectResponse(url=next or "/ship/todo", status_code=303)


@app.post("/ship/todo/{item_id}/undo")
async def undo_todo_item(item_id: int, next: Optional[str] = Form(None)):
    async with connect() as db:
        await db.execute(
            "UPDATE todo_items SET status='A faire', completed_at=NULL WHERE id=?",
            (item_id,),
        )
        await db.commit()
    return RedirectResponse(url=next or "/ship/todo", status_code=303)


@app.post("/ship/todo/{item_id}/delete")
async def delete_todo_item(item_id: int):
    async with connect() as db:
        await db.execute("DELETE FROM todo_items WHERE id = ?", (item_id,))
        await db.commit()
    return RedirectResponse(url="/ship/todo", status_code=303)


# ── À propos ──
# La version : le dernier commit du dépôt, lu une fois au démarrage (le Pi
# tourne sur un clone git, deploy.sh redémarre l'app à chaque mise à jour).

def _app_version() -> Optional[str]:
    try:
        out = subprocess.run(["git", "log", "-1", "--format=%h %cd",
                              "--date=format:%Y-%m-%d %H:%M"], cwd=Path(__file__).parent,
                             capture_output=True, text=True, timeout=5)
        return out.stdout.strip() or None
    except Exception:
        return None


APP_VERSION = _app_version()


# La machine qui fait tourner l'app, lue une fois au démarrage : « À propos »
# la nomme, et hors du Pi le pied de page aussi (« MacBook Pro de Benoit »),
# pour ne pas saisir dans la base d'un Mac en se croyant à bord. Le Pi est
# reconnu par son matériel, pas par son nom réseau ; un Mac donne le nom choisi
# dans Réglages Système (scutil), toute autre machine son nom d'hôte. Un serveur
# de développement (--reload) est signalé partout, même sur le Pi.

def _machine() -> dict:
    try:
        modele = Path("/proc/device-tree/model").read_text(errors="ignore").strip("\x00 \n")
    except OSError:
        modele = ""
    nom = None
    if sys.platform == "darwin":
        try:
            nom = subprocess.run(["scutil", "--get", "ComputerName"], capture_output=True,
                                 text=True, timeout=5).stdout.strip() or None
        except Exception:
            pass
    nom = nom or socket.gethostname().removesuffix(".local")
    genre = ("Raspberry Pi" if "Raspberry Pi" in modele
             else "Mac" if sys.platform == "darwin" else platform.system())
    # Serveur de développement : lancé avec --reload (run.sh), ce que le service
    # du Pi ne fait jamais. Le processus qui sert les pages est un enfant créé
    # par multiprocessing, qui hérite de la ligne de commande du parent.
    dev = "--reload" in sys.argv
    return {"pi": "Raspberry Pi" in modele, "nom": nom, "genre": genre, "dev": dev}


MACHINE = _machine()
templates.env.globals["machine"] = MACHINE


@app.get("/a-propos", response_class=HTMLResponse)
async def about(request: Request):
    """Ce qu'est NautiBook, qui l'a fait, sa version. Ouverte à tous."""
    commit, day, hour = ((APP_VERSION or "").split(" ") + ["", ""])[:3]
    return templates.TemplateResponse(
        "about.html",
        {"request": request, "active_section": None, "commit": commit or None, "commit_date": day or None, "commit_hour": hour or None,
         "base": Path(DATABASE_URL).resolve(), "base_normale": Path(DATABASE_URL).resolve() == (Path(__file__).parent / "logbook.db").resolve()},
    )


# ── Mode d'emploi ──
# Un petit wiki : /help, le sommaire, et une page par sujet, /help/<slug>,
# gabarit templates/help/<slug>.html (qui étend help/_page.html). Ajouter une
# page : son gabarit, et une entrée ici, avec son chapitre. Aucune règle
# d'accès (SECTION_RULES) : l'aide est ouverte à tous, Mousse compris. On y
# arrive par le menu de l'ancre (accueil), avec « À propos ».
#
# Le sommaire suit le plan du document Word « Mode d'emploi NautiBook.docx »
# (21/12/2026) : un chapitre par onglet du menu, dans l'ordre de la barre,
# puis Mon compte et Réglages. Un chapitre sans page n'est pas affiché ; dans
# un chapitre, les pages gardent l'ordre de cette liste.

HELP_CHAPITRES = ["Généralités", "Navire", "Équipages", "Croisières", "Route",
                  "Outils", "Carnets", "Mon compte", "Réglages"]

HELP_PAGES = [
    {"slug": "principes", "title": "Principes de NautiBook", "chapitre": "Généralités",
     "summary": "navire, équipage, croisière, route : comment NautiBook range le journal de bord"},
    {"slug": "conventions", "title": "Conventions", "chapitre": "Généralités",
     "summary": "ce que désigne NautiBook : le Raspberry Pi, l'app, le serveur SignalK, le disque de sauvegarde"},
    {"slug": "droits", "title": "Rangs et droits", "chapitre": "Généralités",
     "summary": "ce que les mousse, matelot, capitaine et amiral peuvent voir et faire dans NautiBook"},
    {"slug": "gasoil", "title": "Gasoil", "chapitre": "Navire",
     "summary": "pleins, consommation, réservoir et autonomie"},
    {"slug": "trace", "title": "Enregistrement de la trace", "chapitre": "Route",
     "summary": "quand la trace démarre et s'arrête, au mouillage, effacer une trace"},
    {"slug": "barometre", "title": "Alerte baromètre", "chapitre": "Outils",
     "summary": "hausse et chute rapides de la pression, bandeaux d'alerte"},
    {"slug": "mot-de-passe", "title": "Mot de passe oublié", "chapitre": "Mon compte",
     "summary": "équipier, amiral avec ou sans code de secours"},
    {"slug": "modifications", "title": "Journal des modifications", "chapitre": "Mon compte",
     "summary": "ce que les autres écrivent, la pastille du compte, les champs surlignés"},
    {"slug": "signalk", "title": "Connexion SignalK", "chapitre": "Réglages",
     "summary": "adresse du serveur, paramétrage"},
]

HELP_SOMMAIRE = [
    {"titre": c, "pages": [p for p in HELP_PAGES if p["chapitre"] == c]}
    for c in HELP_CHAPITRES if any(p["chapitre"] == c for p in HELP_PAGES)
]

# « Rangs et droits » (/help/droits, 08/12/2026) : la grille telle que l'app
# l'applique (ACCESS_GRID, YES_NO_GRID), lue ici pour ne jamais la contredire.
# Chaque rubrique : son nom et ce qu'elle couvre. Une rubrique ajoutée à la
# grille sans libellé ici s'affiche sous son nom de code.
DROITS_LIBELLES = {
    "navire": ("Navire", "la fiche du navire et ses documents"),
    "todo": ("To-Do List", "les tâches du bord"),
    "gasoil": ("Gasoil", "les pleins, la consommation, le réservoir"),
    "comptes": ("Comptes", "les dépenses et leurs factures"),
    "contacts": ("Contacts", "le carnet d'adresses des fournisseurs"),
    "equipiers": ("Équipages", "les fiches des équipier·ères : nom, photo, coordonnées"),
    "identite": ("Identité", "date et lieu de naissance, nationalité, pièce d'identité, adresse ; la liste d'équipage PDF"),
    "croisieres": ("Croisières", "croisières, routes, escales, itinéraire, cartes"),
    "journal": ("Journal de bord", "les lignes du journal d'une route"),
    "carnet": ("Carnets", "le carnet de voyage : textes, photos, commentaires"),
    "outils": ("Outils", "baromètre, carte, autres outils"),
    "parametres": ("Réglages", "connexion SignalK, wifi du bord, sauvegardes"),
    "imports": ("Imports", "importer croisières, dépenses, contacts, journal Diarly"),
    "rangs": ("Rangs", "donner un rang à un équipier, réinitialiser un mot de passe"),
    "proprietaires": ("Propriétaires", "ajouter ou retirer un propriétaire, voir les parts"),
    "modifications": ("Journal des modifications", "être prévenu de ce que les autres écrivent"),
}


def _grille_droits() -> dict:
    """Les deux grilles, prêtes pour le gabarit help/droits.html."""
    def libelle(section):
        return DROITS_LIBELLES.get(section, (section, ""))
    return {
        "rangs": ["Mousse", "Matelot", "Capitaine", "Amiral"],
        "niveaux": [{"section": s, "nom": libelle(s)[0], "detail": libelle(s)[1], "cases": list(c)}
                    for s, c in ACCESS_GRID.items()],
        "oui_non": [{"section": s, "nom": libelle(s)[0], "detail": libelle(s)[1], "cases": list(c)}
                    for s, c in YES_NO_GRID.items()],
    }


@app.get("/help", response_class=HTMLResponse)
async def help_index(request: Request):
    return templates.TemplateResponse(
        "help/index.html",
        {"request": request, "active_section": None, "help_sommaire": HELP_SOMMAIRE, "help_page": None},
    )


@app.get("/help/{slug}", response_class=HTMLResponse)
async def help_page(request: Request, slug: str):
    page = next((p for p in HELP_PAGES if p["slug"] == slug), None)
    if page is None:
        raise HTTPException(status_code=404, detail="Page d'aide inconnue")
    return templates.TemplateResponse(
        f"help/{slug}.html",
        {"request": request, "active_section": None, "help_sommaire": HELP_SOMMAIRE, "help_page": page,
         "grille": _grille_droits() if slug == "droits" else None},
    )


@app.get("/aide")
@app.get("/aide/{slug}")
async def old_help_address(slug: Optional[str] = None):
    """Les anciennes adresses du mode d'emploi (/aide…), devenu /help."""
    return RedirectResponse(url=f"/help/{slug}" if slug else "/help", status_code=301)


# Vitesse de croisière : celle de la fiche navire (carte Caractéristiques),
# 6 nœuds si elle n'est pas renseignée. Elle préremplit la case de vitesse des
# pages Gasoil (autonomie en milles) et Itinéraire (durées), qui reste
# modifiable pour un calcul du moment et n'enregistre rien.
DEFAULT_CRUISING_SPEED = 6.0


async def _cruising_speed(db, ship_id: int) -> float:
    cursor = await db.execute("SELECT cruising_speed FROM ship_info WHERE id = ?", (ship_id,))
    row = await cursor.fetchone()
    speed = row[0] if row else None
    return speed if speed and speed > 0 else DEFAULT_CRUISING_SPEED


# ── Gasoil ──
# Un plein par ligne : date, horamètre, litres, montant payé — saisis, le
# montant tel qu'il figure sur le ticket (comme sous FileMaker) — et s'il est
# complet (réservoir rempli) ou un simple appoint. Le prix au litre, les heures
# et la conso se calculent à chaque affichage : corriger un horamètre recalcule
# tout ce qui en dépend.
#
# Méthode du plein complet : la conso se mesure d'un plein complet au suivant —
# litres remis (appoints intermédiaires compris) ÷ heures entre les deux. Un
# appoint n'a pas de conso à lui : on ignore ce qui restait dans le réservoir.
# La moyenne porte sur les trois derniers pleins (RECENT_FILLS) et elle est
# pondérée — leurs litres ÷ leurs heures — et non la moyenne de leurs conso,
# qui donnerait autant de poids à un plein de 5 h qu'à un plein de 100 h. Elle remplace la consommation réputée (fiche navire) partout
# où une consommation sert : fiche navire, Récapitulatif des routes, réservoir.

RECENT_FILLS = 3   # pleins sur lesquels se mesure la consommation
# « moy. 3 derniers pleins » / « dernier plein », partout où la consommation
# mesurée dit d'où elle vient.
templates.env.globals["derniers_pleins"] = (
    lambda n: "dernier plein" if n == 1 else f"moy. {n} derniers pleins")

FUEL_FIELDS = {"date": "date", "engine_hours": "number", "liters": "number", "amount": "number",
               "full": "bool"}


async def _fuel_fills(db, ship_id: int):
    """Les pleins du navire dans l'ordre (date, puis horamètre), chacun complété
    de price (au litre), hours (depuis le dernier plein complet) et conso (sur
    les pleins complets), et le bilan : totaux et moyenne pondérée. Un horamètre
    qui ne dépasse pas celui du plein complet de référence (faute de frappe)
    marque la ligne `incoherent` au lieu d'une conso négative, et n'en devient
    pas la référence."""
    db.row_factory = aiosqlite.Row
    cursor = await db.execute(
        "SELECT * FROM fuel_fills WHERE ship_id = ?"
        " ORDER BY date IS NULL, date, engine_hours IS NULL, engine_hours, id",
        (ship_id,),
    )
    fills = [dict(r) for r in await cursor.fetchall()]
    last_full_hours = None   # horamètre du dernier plein complet
    pending = 0.0            # litres des appoints faits depuis
    for f in fills:
        f["price"] = f["amount"] / f["liters"] if f["amount"] is not None and f["liters"] else None
        f["hours"] = f["conso"] = None
        f["incoherent"] = False
        if f["engine_hours"] is None:
            continue
        if last_full_hours is not None:
            hours = f["engine_hours"] - last_full_hours
            if hours <= 0:
                f["incoherent"] = True
                continue
            f["hours"] = hours
        if not f["full"]:
            pending += f["liters"] or 0
            continue
        if f["hours"] is not None and f["liters"] is not None:
            f["measured_liters"] = pending + f["liters"]
            f["conso"] = f["measured_liters"] / f["hours"]
        last_full_hours, pending = f["engine_hours"], 0.0
    # La consommation qui sert partout (bilan, fiche navire, Récapitulatif,
    # réservoir) : litres ÷ heures sur les trois derniers pleins mesurés —
    # récente, mais pas à la merci d'un seul plein.
    recent = [f for f in fills if f["conso"] is not None][-RECENT_FILLS:]
    recent_hours = sum(f["hours"] for f in recent)
    stats = {
        "total_liters": sum(f["liters"] or 0 for f in fills),
        "total_amount": sum(f["amount"] or 0 for f in fills),
        "average": sum(f["measured_liters"] for f in recent) / recent_hours if recent_hours else None,
        "count": len(recent),
    }
    return fills, stats


async def _consumption(db, ship_id: int, stats=None) -> dict:
    """La consommation qui sert (L/h) : mesurée sur les pleins s'il y en a,
    sinon la réputée de la fiche navire. `source` dit laquelle, `count` sur
    combien de pleins, `reputed` garde la réputée pour l'afficher à côté."""
    if stats is None:
        _, stats = await _fuel_fills(db, ship_id)
    cursor = await db.execute("SELECT engine_consumption FROM ship_info WHERE id = ?", (ship_id,))
    row = await cursor.fetchone()
    reputed = row[0] if row else None
    if stats["average"] is not None:
        return {"value": stats["average"], "source": "mesuree", "count": stats["count"], "reputed": reputed}
    return {"value": reputed, "source": "reputee" if reputed else None, "count": 0, "reputed": reputed}


async def _tank_estimate(db, ship, fills, consumption) -> Optional[dict]:
    """Gasoil restant estimé : le réservoir plein (capacité, fiche navire) au
    dernier plein complet, plus les appoints faits depuis, moins les heures de
    moteur écoulées depuis × la consommation (_consumption : les derniers
    pleins, à défaut la réputée). Le dernier horamètre noté est le
    plus élevé des horamètres de départ et d'arrivée des routes du navire, ou
    celui d'un plein s'il est plus élevé. None s'il manque la capacité, la
    consommation ou un plein complet."""
    capacity = ship["tank_fuel"]
    conso = consumption["value"] if consumption else None
    full = next((f for f in reversed(fills) if f["full"] and f["engine_hours"] is not None
                 and not f["incoherent"]), None)
    if not capacity or not conso or full is None:
        return None
    later = fills[fills.index(full) + 1:]
    topped_up = sum(f["liters"] or 0 for f in later if not f["incoherent"])
    reading = {"hours": max(f["engine_hours"] for f in fills if f["engine_hours"] is not None and not f["incoherent"]),
               "route": None}
    cursor = await db.execute(
        "SELECT r.id, r.departure_location, r.destination_location, r.motor_hours_start, r.motor_hours_end"
        " FROM routes r JOIN cruises c ON r.cruise_id = c.id WHERE c.ship_id = ?"
        " ORDER BY MAX(COALESCE(r.motor_hours_start, 0), COALESCE(r.motor_hours_end, 0)) DESC LIMIT 1",
        (ship["id"],),
    )
    route = await cursor.fetchone()
    if route:
        route_hours = max(h for h in (route["motor_hours_start"], route["motor_hours_end"], 0) if h is not None)
        if route_hours > reading["hours"]:
            reading = {"hours": route_hours, "route": dict(route),
                       "moment": "arrivée" if route["motor_hours_end"] == route_hours else "départ"}
    since = max(reading["hours"] - full["engine_hours"], 0)
    used = since * conso
    remaining = max(min(capacity + topped_up - used, capacity), 0)
    # Plus de gasoil brûlé qu'il n'y en avait (le réservoir plein et les
    # appoints) : un horamètre est faux — celui du plein, saisi à 0 h, ou
    # celui d'une route. La page le signale au lieu d'afficher un réservoir
    # vide comme un fait (Fleur d'azur, 26/11/2026 : 5788 h « depuis » un
    # plein noté à 0 h, 17 364 L pour un réservoir de 200 L).
    incoherent = used > capacity + topped_up
    return {
        "incoherent": incoherent,
        "capacity": capacity, "remaining": remaining, "percent": remaining / capacity * 100,
        "autonomy_hours": remaining / conso, "conso": conso, "consumption": consumption,
        "used": used, "since": since,
        "full": full, "topped_up": topped_up, "reading": reading,
    }


async def _tank_at(db, ship_id: Optional[int], hours: Optional[float]) -> Optional[dict]:
    """Le gasoil restant estimé quand l'horamètre marquait `hours` — à
    l'arrivée d'une route, à la fin d'une croisière (carte « Gasoil restant »
    des Récapitulatifs). Même méthode que le réservoir de la page Gasoil
    (_tank_estimate), arrêtée à cet horamètre : le dernier plein complet fait
    à cet horamètre ou avant, plus les appoints qui suivent jusque-là, moins
    les heures écoulées × la consommation. None s'il manque l'horamètre, la
    capacité, la consommation ou un plein complet d'avant."""
    if not ship_id or hours is None:
        return None
    fills, stats = await _fuel_fills(db, ship_id)
    consumption = await _consumption(db, ship_id, stats)
    cursor = await db.execute("SELECT tank_fuel FROM ship_info WHERE id = ?", (ship_id,))
    row = await cursor.fetchone()
    capacity, conso = (row[0] if row else None), consumption["value"]
    usable = [f for f in fills if f["engine_hours"] is not None and not f["incoherent"]
              and f["engine_hours"] <= hours]
    full = next((f for f in reversed(usable) if f["full"]), None)
    if not capacity or not conso or full is None:
        return None
    topped_up = sum(f["liters"] or 0 for f in usable[usable.index(full) + 1:])
    used = (hours - full["engine_hours"]) * conso
    remaining = max(min(capacity + topped_up - used, capacity), 0)
    return {"capacity": capacity, "remaining": remaining, "percent": remaining / capacity * 100,
            "full": full, "incoherent": used > capacity + topped_up}


@app.get("/ship/fuel", response_class=HTMLResponse)
async def ship_fuel(request: Request):
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        ship = await _fetch_ship(db, get_current_ship_id(request))
        fills, stats, consumption, tank = [], None, None, None
        speed = DEFAULT_CRUISING_SPEED
        if ship:
            speed = await _cruising_speed(db, ship["id"])
            fills, stats = await _fuel_fills(db, ship["id"])
            consumption = await _consumption(db, ship["id"], stats)
            tank = await _tank_estimate(db, ship, fills, consumption)
    return templates.TemplateResponse(
        "ship/fuel.html",
        {"request": request, "active_section": "ship", "current_ship": dict(ship) if ship else None,
         # Du plus récent au plus ancien ; le calcul, lui, se fait dans l'ordre
         # chronologique (_fuel_fills), chaque plein dépendant du précédent.
         "fills": fills[::-1], "stats": stats, "consumption": consumption, "tank": tank,
         "cruising_speed": speed,
         "today": date.today().isoformat()},
    )


@app.get("/ship/fuel/aide")
async def ship_fuel_help():
    """L'ancienne adresse du mode d'emploi Gasoil, devenu une page de /help."""
    return RedirectResponse(url="/help/gasoil", status_code=301)


def _fuel_value(kind: str, value: Optional[str]):
    """Une saisie de la page Gasoil, normalisée ; ValueError si ce n'est pas
    un nombre (« 368,80 » comme « 368.80 »). Plein ou appoint arrive des
    boutons ronds des colonnes Plein (1) et Appoint (0)."""
    if kind == "bool":
        return 1 if value == "1" else 0
    value = (value or "").strip() or None
    if kind == "number" and value is not None:
        return _import_amount(value)
    return value


@app.post("/ship/fuel/new")
async def create_fuel_fill(
    request: Request,
    date: Optional[str] = Form(None),
    engine_hours: Optional[str] = Form(None),
    liters: Optional[str] = Form(None),
    amount: Optional[str] = Form(None),
    full: List[str] = Form([]),
):
    try:
        values = [_fuel_value(FUEL_FIELDS[k], v) for k, v in
                  (("date", date), ("engine_hours", engine_hours), ("liters", liters), ("amount", amount),
                   ("full", full[-1] if full else None))]
    except ValueError:
        return RedirectResponse(url="/ship/fuel", status_code=303)
    async with connect() as db:
        ship = await _fetch_ship(db, get_current_ship_id(request))
        if ship is None:
            raise HTTPException(status_code=404, detail="Aucun navire")
        await db.execute(
            "INSERT INTO fuel_fills (ship_id, date, engine_hours, liters, amount, full, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (ship[0], *values, datetime.now()),
        )
        await db.commit()
    return RedirectResponse(url="/ship/fuel", status_code=303)


@app.post("/ship/fuel/{fill_id}/field/{field}")
async def update_fuel_field(request: Request, fill_id: int, field: str, value: List[str] = Form([])):
    """Modification sur place d'une case d'un plein ; FUEL_FIELDS tient le nom
    de colonne hors de l'URL. Une saisie qui n'est pas un nombre ne remplace
    pas la valeur enregistrée."""
    kind = FUEL_FIELDS.get(field)
    if kind is None:
        raise HTTPException(status_code=404, detail="Field not editable")
    try:
        value = _fuel_value(kind, value[-1] if value else None)
    except ValueError:
        return RedirectResponse(url="/ship/fuel", status_code=303)
    async with connect() as db:
        await db.execute(
            f"UPDATE fuel_fills SET {field} = ? WHERE id = ? AND ship_id = ?",
            (value, fill_id, get_current_ship_id(request)),
        )
        await db.commit()
    return RedirectResponse(url="/ship/fuel", status_code=303)


@app.post("/ship/fuel/{fill_id}/delete")
async def delete_fuel_fill(request: Request, fill_id: int):
    async with connect() as db:
        await db.execute("DELETE FROM fuel_fills WHERE id = ? AND ship_id = ?",
                         (fill_id, get_current_ship_id(request)))
        await db.commit()
    return RedirectResponse(url="/ship/fuel", status_code=303)


@app.get("/ship/contacts", response_class=HTMLResponse)
async def ship_contacts(request: Request):
    ship_id = get_current_ship_id(request)
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        ship = await _fetch_ship(db, ship_id)
        cursor = await db.execute(
            "SELECT * FROM contacts WHERE ship_id = ? ORDER BY company, contact_name", (ship_id,)
        )
        contacts = await cursor.fetchall()
        places = await _contact_places(db, ship_id)
    return templates.TemplateResponse(
        "ship/contacts.html",
        {
            "request": request, "active_section": "ship",
            "current_ship": dict(ship) if ship else None,
            "contacts": [dict(c) for c in contacts],
            **places,
        },
    )


async def _contact_places(db, ship_id: int) -> dict:
    """Localités et pays déjà saisis dans le carnet du navire, pour les listes
    déroulantes des fiches contact. Une valeur nouvelle, tapée via « Autre… »,
    y figure dès qu'elle est enregistrée."""
    places = {}
    for col, key in (("city", "cities"), ("country", "countries")):
        cursor = await db.execute(
            f"SELECT DISTINCT {col} FROM contacts WHERE ship_id = ? AND {col} IS NOT NULL "
            f"ORDER BY {col} COLLATE NOCASE",
            (ship_id,),
        )
        places[key] = [row[0] for row in await cursor.fetchall()]
    # Les localités groupées par pays, pour le menu des localités : chaque
    # localité sous le pays le plus fréquent parmi ses contacts ; les pays
    # par ordre alphabétique, les localités sans pays connu en dernier.
    cursor = await db.execute(
        "SELECT city, country, COUNT(*) FROM contacts WHERE ship_id = ? AND city IS NOT NULL "
        "GROUP BY city, country ORDER BY COUNT(*) DESC",
        (ship_id,),
    )
    country_of = {}
    for city, country, _ in await cursor.fetchall():
        if country and not country_of.get(city):
            country_of[city] = country
        country_of.setdefault(city, None)
    groups = {}
    for city in places["cities"]:
        groups.setdefault(country_of.get(city), []).append(city)
    places["city_groups"] = sorted(
        groups.items(), key=lambda g: (g[0] is None, _fold(g[0] or "")))
    return places


@app.get("/ship/contacts/new", response_class=HTMLResponse)
async def new_contact_form(request: Request, expense_id: Optional[int] = None):
    """expense_id : on vient d'une dépense, qui recevra ce contact pour fournisseur."""
    ship_id = get_current_ship_id(request)
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        ship = await _fetch_ship(db, ship_id)
        places = await _contact_places(db, ship_id)
    return templates.TemplateResponse(
        "ship/contacts_new.html",
        {"request": request, "active_section": "ship", "current_ship": dict(ship) if ship else None,
         "expense_id": expense_id, **places},
    )


@app.post("/ship/contacts/new")
async def create_contact(
    request: Request,
    company: Optional[str] = Form(None),
    contact_name: Optional[str] = Form(None),
    category: Optional[str] = Form(None),
    phone: Optional[str] = Form(None),
    email: Optional[str] = Form(None),
    website: Optional[str] = Form(None),
    street: Optional[str] = Form(None),
    postal_code: Optional[str] = Form(None),
    city: Optional[str] = Form(None),
    country: Optional[str] = Form(None),
    notes: Optional[str] = Form(None),
    expense_id: Optional[int] = Form(None),
):
    ship_id = get_current_ship_id(request)
    async with connect() as db:
        await db.execute(
            """INSERT INTO contacts (ship_id, company, contact_name, category, phone, email, website,
                                     street, postal_code, city, country, notes)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (ship_id, company or None, contact_name or None, category or None, phone or None,
             email or None, website or None, street or None, postal_code or None, city or None,
             country or None, notes or None),
        )
        if expense_id is not None:
            # expenses.supplier est un nom, pas un id : le même que celui que
            # le formulaire des comptes propose pour ce contact, et que
            # contact_detail recherche pour son historique des achats.
            await db.execute(
                "UPDATE expenses SET supplier = ? WHERE id = ? AND ship_id = ?",
                (company or contact_name or None, expense_id, ship_id),
            )
        await db.commit()
    if expense_id is not None:
        return RedirectResponse(url=f"/ship/expenses/{expense_id}", status_code=303)
    return RedirectResponse(url="/ship/contacts", status_code=303)


# ── Import du carnet d'adresses ──────────────────────────────────────────────
# Même principe que l'import des comptes (aperçu, puis confirmation), avec une
# règle de plus : un contact déjà au carnet n'est pas dupliqué, il est
# complété — seuls ses champs vides reçoivent la valeur du fichier, un champ
# rempli n'est jamais écrasé. Déclaré avant /ship/contacts/{contact_id}.

CONTACT_IMPORT_COLUMNS = [
    ("Société", "company"), ("Contact", "contact_name"), ("Catégorie", "category"),
    ("Téléphone", "phone"), ("Email", "email"), ("Site web", "website"),
    ("Rue et numéro", "street"), ("Code postal", "postal_code"), ("Localité", "city"),
    ("Pays", "country"), ("Notes", "notes"),
]
CONTACT_FIELD_LABELS = {col: label.lower() for label, col in CONTACT_IMPORT_COLUMNS}
CONTACT_IMPORT_ALIASES = {
    "societe": "company", "entreprise": "company", "raison sociale": "company", "company": "company",
    "contact": "contact_name", "nom du contact": "contact_name", "nom": "contact_name",
    "personne de contact": "contact_name",
    "categorie": "category",
    "telephone": "phone", "tel": "phone", "tel.": "phone", "gsm": "phone", "mobile": "phone",
    "portable": "phone", "phone": "phone",
    "email": "email", "e-mail": "email", "mail": "email", "courriel": "email",
    "site web": "website", "site": "website", "web": "website", "site internet": "website",
    "rue et numero": "street", "rue": "street", "adresse": "street",
    "code postal": "postal_code", "cp": "postal_code",
    "localite": "city", "ville": "city", "commune": "city",
    "pays": "country",
    "notes": "notes", "remarques": "notes", "commentaire": "notes", "commentaires": "notes",
}
CONTACT_DATA_FIELDS = [col for _, col in CONTACT_IMPORT_COLUMNS if col not in ("company", "contact_name")]


def _contact_key(company, contact_name):
    """Ce qui identifie un contact : sa société, à défaut le nom du contact,
    replié — la même règle que expenses.supplier, qui retient ce nom-là."""
    return _fold(company or contact_name or "").strip()


def _import_text(value):
    """Cellule en texte : un code postal ou un téléphone lu comme nombre par
    Excel (1000.0) redevient « 1000 »."""
    if value is None:
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = str(value).strip()
    return text or None


async def _parse_contact_import(db, ship_id: int, filename: str, data: bytes) -> dict:
    rows = _read_sheet(filename, data)
    header_index, mapping = _find_header(
        rows, CONTACT_IMPORT_ALIASES, {"company", "contact_name"},
        "Colonne « Société » ou « Contact » introuvable : la première ligne doit porter les "
        "titres du fichier modèle (Société, Contact, Catégorie…).",
    )
    db.row_factory = aiosqlite.Row
    cursor = await db.execute("SELECT * FROM contacts WHERE ship_id = ?", (ship_id,))
    existing = {}
    for r in await cursor.fetchall():
        existing.setdefault(_contact_key(r["company"], r["contact_name"]), dict(r))
    db.row_factory = None
    categories = {_fold(c): c for c in CONTACT_CATEGORIES}

    # Une entrée par contact : deux lignes de la même société dans le fichier
    # se fondent en une, la première valeur de chaque champ l'emportant.
    entries, order, errors = {}, [], []
    for number, row in enumerate(rows[header_index + 1:], start=header_index + 2):
        raw = {col: _import_text(_cell(row[j])) if j < len(row) else None for j, col in mapping.items()}
        if all(v is None for v in raw.values()):
            continue
        key = _contact_key(raw.get("company"), raw.get("contact_name"))
        if not key:
            errors.append({"line": number, "status": "error", "errors": ["ni société ni contact"],
                           "values": raw, "notes": [], "fills": [], "conflicts": []})
            continue
        cat = raw.get("category")
        if cat and _fold(cat) in categories:
            raw["category"] = categories[_fold(cat)]
        if key not in entries:
            entries[key] = {"lines": [number], "values": raw}
            order.append(key)
        else:
            entries[key]["lines"].append(number)
            for col, value in raw.items():
                if value is not None and entries[key]["values"].get(col) is None:
                    entries[key]["values"][col] = value

    lines = []
    for key in order:
        entry = entries[key]
        values = entry["values"]
        line = {"line": ", ".join(map(str, entry["lines"])), "values": values,
                "errors": [], "notes": [], "fills": [], "conflicts": []}
        if len(entry["lines"]) > 1:
            line["notes"].append(f"{len(entry['lines'])} lignes du fichier réunies")
        current = existing.get(key)
        if current is None:
            line["status"] = "new"
        else:
            line["id"] = current["id"]
            # Seuls les champs vides au carnet reçoivent la valeur du fichier ;
            # une valeur différente sur un champ rempli est signalée, pas écrite.
            for col in CONTACT_DATA_FIELDS + ["company", "contact_name"]:
                value = values.get(col)
                if value is None:
                    continue
                stored = current.get(col)
                if stored in (None, ""):
                    line["fills"].append(col)
                elif _fold(str(stored)).strip() != _fold(value).strip():
                    line["conflicts"].append(f"{CONTACT_FIELD_LABELS[col]} : « {stored} » conservé")
            line["status"] = "update" if line["fills"] else "same"
            line["stored"] = {k: current.get(k) for k in ("company", "contact_name")}
        lines.append(line)
    lines += errors
    lines.sort(key=lambda l: int(str(l["line"]).split(",")[0]))
    return {"lines": lines,
            "actions": [l for l in lines if l["status"] in ("new", "update")]}


@app.get("/ship/contacts/import", response_class=HTMLResponse)
async def contact_import_form(request: Request):
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        ship = await _fetch_ship(db, get_current_ship_id(request))
    return templates.TemplateResponse(
        "ship/contacts_import.html",
        {"request": request, "active_section": "ship", "current_ship": dict(ship) if ship else None,
         "columns": [c for c, _ in CONTACT_IMPORT_COLUMNS], "labels": CONTACT_FIELD_LABELS,
         "preview": None, "error": None},
    )


@app.get("/ship/contacts/import/modele.{fmt}")
async def contact_import_template(fmt: str):
    def customize(ws):
        _dropdown(ws, "C", CONTACT_CATEGORIES)
        # Texte et non nombre : sans quoi Excel mange le zéro de tête d'un
        # code postal (01000) et le + d'un téléphone.
        for row in range(2, 1001):
            for column in ("D", "H"):
                ws[f"{column}{row}"].number_format = "@"
    return _import_template(fmt, [c for c, _ in CONTACT_IMPORT_COLUMNS],
                            (28, 22, 20, 18, 28, 26, 28, 12, 18, 14, 40), "contacts", customize)


@app.post("/ship/contacts/import", response_class=HTMLResponse)
async def contact_import_preview(request: Request, file: Optional[UploadFile] = File(None)):
    """Premier temps : lire et montrer, sans rien enregistrer."""
    ship_id = get_current_ship_id(request)
    preview, error = None, None
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        ship = await _fetch_ship(db, ship_id)
        if file is None or not file.filename:
            error = "Choisissez d'abord un fichier."
        else:
            data = await file.read(IMPORT_MAX_BYTES + 1)
            if len(data) > IMPORT_MAX_BYTES:
                error = "Fichier trop volumineux pour un carnet d'adresses (plus de 5 Mo)."
            else:
                try:
                    preview = await _parse_contact_import(db, ship_id, file.filename, data)
                except ValueError as exc:
                    error = str(exc)
                except Exception:
                    error = "Ce fichier n'a pas pu être lu comme un tableur CSV ou Excel."
    return templates.TemplateResponse(
        "ship/contacts_import.html",
        {"request": request, "active_section": "ship", "current_ship": dict(ship) if ship else None,
         "columns": [c for c, _ in CONTACT_IMPORT_COLUMNS], "labels": CONTACT_FIELD_LABELS,
         "preview": preview, "error": error, "filename": file.filename if file else None,
         "payload": json.dumps(
             [{"id": l.get("id"), "values": l["values"]} for l in preview["actions"]],
             ensure_ascii=False) if preview else None},
    )


@app.post("/ship/contacts/import/confirm")
async def contact_import_confirm(request: Request, payload: str = Form(...)):
    """Second temps : créer les nouveaux contacts, compléter les autres."""
    ship_id = get_current_ship_id(request)
    fields = ["company", "contact_name"] + CONTACT_DATA_FIELDS
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("SELECT id, company, contact_name FROM contacts WHERE ship_id = ?", (ship_id,))
        known = {}
        for r in await cursor.fetchall():
            known.setdefault(_contact_key(r["company"], r["contact_name"]), r["id"])
        for action in json.loads(payload):
            values = {f: action["values"].get(f) for f in fields}
            key = _contact_key(values["company"], values["contact_name"])
            if not key:
                continue
            # Revérifié ici : le contact a pu être créé entre l'aperçu et la
            # confirmation, auquel cas on le complète au lieu de le doubler.
            contact_id = known.get(key)
            if contact_id is None:
                cols = [f for f in fields if values[f] is not None]
                cursor = await db.execute(
                    f"INSERT INTO contacts (ship_id, {', '.join(cols)}) VALUES (?{', ?' * len(cols)})",
                    (ship_id, *[values[c] for c in cols]),
                )
                known[key] = cursor.lastrowid
            else:
                # Champ par champ, et seulement s'il est vide *au moment de
                # l'écriture* : rien de ce qui est au carnet n'est écrasé.
                for f in fields:
                    if values[f] is not None:
                        await db.execute(
                            f"UPDATE contacts SET {f} = ? WHERE id = ? AND ship_id = ? "
                            f"AND ({f} IS NULL OR {f} = '')",
                            (values[f], contact_id, ship_id),
                        )
        await db.commit()
    return RedirectResponse(url="/ship/contacts", status_code=303)


@app.get("/ship/contacts/{contact_id}", response_class=HTMLResponse)
async def contact_detail(request: Request, contact_id: int):
    ship_id = get_current_ship_id(request)
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        ship = await _fetch_ship(db, ship_id)
        cursor = await db.execute("SELECT * FROM contacts WHERE id = ?", (contact_id,))
        contact = await cursor.fetchone()
        if contact is None:
            raise HTTPException(status_code=404, detail="Contact not found")
        contact = dict(contact)
        name_filter = contact.get("company") or contact.get("contact_name") or ""
        cursor = await db.execute(
            # Le trombone ouvre le premier document de l'achat, comme dans les comptes.
            # Une dépense d'escale a pour fournisseur « Localité - Nom du port » :
            # elle revient au contact qui porte le nom du port.
            """SELECT *,
                   COALESCE((SELECT path FROM expense_documents d WHERE d.expense_id = expenses.id
                             ORDER BY d.id LIMIT 1),
                            (SELECT path FROM stopover_documents d WHERE d.stopover_id = expenses.stopover_id
                             ORDER BY d.id LIMIT 1)) AS first_doc,
                   (SELECT COUNT(*) FROM expense_documents d WHERE d.expense_id = expenses.id)
                   + (SELECT COUNT(*) FROM stopover_documents d WHERE d.stopover_id = expenses.stopover_id)
                   AS doc_count
               FROM expenses WHERE ship_id = ?
                 AND (supplier = ? OR stopover_id IN (SELECT id FROM stopovers WHERE name = ?))
               ORDER BY date IS NULL, date ASC, id ASC""",
            (ship_id, name_filter, name_filter),
        )
        purchases = await cursor.fetchall()
        places = await _contact_places(db, ship_id)
        # Précédent / suivant : dans l'ordre de la liste du carnet.
        cursor = await db.execute(
            "SELECT id FROM contacts WHERE ship_id = ? ORDER BY company, contact_name, id", (contact["ship_id"],))
        ids = [r[0] for r in await cursor.fetchall()]
        k = ids.index(contact_id) if contact_id in ids else -1
        prev_id = ids[k - 1] if k > 0 else None
        next_id = ids[k + 1] if 0 <= k < len(ids) - 1 else None
    return templates.TemplateResponse(
        "ship/contacts_detail.html",
        {
            "request": request, "active_section": "ship",
            "current_ship": dict(ship) if ship else None,
            "contact": contact,
            "prev_id": prev_id, "next_id": next_id,
            "purchases": [dict(p) for p in purchases],
            **places,
        },
    )


# Catégories proposées pour un contact, à la création comme sur la fiche.
# Valeurs *stockées*, comme EXPENSE_TYPES.
CONTACT_CATEGORIES = [
    "Gréement / Voiles", "Moteur", "Électronique", "Accastillage", "Chantier naval",
    "Port / Capitainerie", "Assurance", "Carburant", "Fixeur", "Autre",
]
templates.env.globals["contact_categories"] = CONTACT_CATEGORIES


def _sort_contact_categories() -> None:
    """Ordre alphabétique, accents ignorés (« Électronique » parmi les E),
    « Autre » toujours en dernier. Trie la liste en place : les menus la lisent
    telle quelle (global Jinja contact_categories)."""
    def cle(nom):
        plie = unicodedata.normalize("NFKD", nom).encode("ascii", "ignore").decode().lower()
        return (nom == "Autre", plie)
    CONTACT_CATEGORIES.sort(key=cle)


_sort_contact_categories()


def _add_contact_category(name: str) -> None:
    """Ajoute une catégorie à la liste des menus (en mémoire, un seul processus),
    à sa place alphabétique. Sans effet si elle y est déjà."""
    if any(c.lower() == name.lower() for c in CONTACT_CATEGORIES):
        return
    CONTACT_CATEGORIES.append(name)
    _sort_contact_categories()


@app.post("/ship/contacts/categories/new")
async def add_contact_category(request: Request, name: Optional[str] = Form(None),
                               contact_id: Optional[int] = Form(None), retour: Optional[str] = Form(None)):
    """« + Catégorie », sous un séparateur, dans le filtre du carnet d'adresses
    et dans le menu Catégorie d'une fiche : une catégorie de plus, gardée en
    base (contact_categories) et proposée dans tous les menus de catégorie.
    Depuis une fiche (contact_id), elle lui est aussitôt donnée et la fiche se
    rouvre ; depuis le carnet, il se rouvre filtré sur elle."""
    name = " ".join((name or "").split())[:40]
    if name:
        async with connect() as db:
            await db.execute("INSERT OR IGNORE INTO contact_categories (name, created_at) VALUES (?, ?)",
                             (name, datetime.now()))
            if contact_id is not None:
                await db.execute("UPDATE contacts SET category = ? WHERE id = ? AND ship_id = ?",
                                 (name, contact_id, get_current_ship_id(request)))
            await db.commit()
        _add_contact_category(name)
    if contact_id is not None:
        return RedirectResponse(url="/ship/contacts" if retour == "liste" else f"/ship/contacts/{contact_id}",
                                status_code=303)
    return RedirectResponse(url=f"/ship/contacts?categorie={quote(name)}" if name else "/ship/contacts",
                            status_code=303)

# Champs de la fiche contact modifiables sur place. Le nom est interpolé dans
# l'UPDATE : il doit venir de cet ensemble, jamais directement de l'URL — même
# parti que EDITABLE_LINE_FIELDS.
EDITABLE_CONTACT_FIELDS = {
    "company", "contact_name", "category", "phone", "email", "website",
    "street", "postal_code", "city", "country", "notes",
}


@app.post("/ship/contacts/{contact_id}/duplicate")
async def duplicate_contact(request: Request, contact_id: int):
    """« Dupliquer » sur la fiche : une copie de toutes ses rubriques, nommée
    « … - copie » (la société, à défaut le contact), qui s'ouvre aussitôt — pour
    un deuxième interlocuteur de la même société, par exemple."""
    colonnes = ("company", "contact_name", "category", "phone", "email", "website", "address",
                "notes", "street", "postal_code", "city", "country")
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("SELECT * FROM contacts WHERE id = ? AND ship_id = ?",
                                  (contact_id, get_current_ship_id(request)))
        c = await cursor.fetchone()
        if c is None:
            raise HTTPException(status_code=404, detail="Contact not found")
        valeurs = dict(c)
        if valeurs["company"]:
            valeurs["company"] += " - copie"
        else:
            valeurs["contact_name"] = (valeurs["contact_name"] or "Contact") + " - copie"
        cursor = await db.execute(
            f"INSERT INTO contacts (ship_id, {', '.join(colonnes)}) VALUES (?, {', '.join('?' * len(colonnes))})",
            (c["ship_id"], *(valeurs[k] for k in colonnes)))
        copie = cursor.lastrowid
        await db.commit()
    return RedirectResponse(url=f"/ship/contacts/{copie}", status_code=303)


@app.post("/ship/contacts/{contact_id}/delete")
async def delete_contact(request: Request, contact_id: int):
    """La croix de la liste du carnet. Droit contacts.supprimer (…/delete). Les
    dépenses gardent le nom du fournisseur (expenses.supplier est un texte) :
    l'historique des achats ne perd rien, il n'a simplement plus de fiche."""
    async with connect() as db:
        await db.execute("DELETE FROM contacts WHERE id = ? AND ship_id = ?",
                         (contact_id, get_current_ship_id(request)))
        await db.commit()
    return RedirectResponse(url="/ship/contacts", status_code=303)


@app.post("/ship/contacts/{contact_id}/field/{field}")
async def update_contact_field(contact_id: int, field: str, value: Optional[str] = Form(None),
                               retour: Optional[str] = Form(None)):
    """Modification sur place d'un champ de la fiche contact — ou de la liste du
    carnet (retour=liste), qui se rouvre alors au lieu de la fiche."""
    if field not in EDITABLE_CONTACT_FIELDS:
        raise HTTPException(status_code=404, detail="Field not editable")
    value = (value or "").strip() or None
    async with connect() as db:
        cursor = await db.execute(
            "SELECT ship_id, company, contact_name FROM contacts WHERE id = ?", (contact_id,)
        )
        row = await cursor.fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Contact not found")
        ship_id, company, contact_name = row
        old_name = company or contact_name
        await db.execute(f"UPDATE contacts SET {field} = ? WHERE id = ?", (value, contact_id))
        # expenses.supplier retient le *nom* du contact (société, à défaut
        # nom du contact), pas son id. Renommer sans reporter le nom sur ses
        # dépenses viderait son historique des achats.
        if field in ("company", "contact_name"):
            if field == "company":
                company = value
            else:
                contact_name = value
            new_name = company or contact_name
            if old_name and new_name and new_name != old_name:
                await db.execute(
                    "UPDATE expenses SET supplier = ? WHERE ship_id = ? AND supplier = ?",
                    (new_name, ship_id, old_name),
                )
        await db.commit()
    if retour == "liste":
        return RedirectResponse(url="/ship/contacts", status_code=303)
    return RedirectResponse(url=f"/ship/contacts/{contact_id}", status_code=303)


# ── Crew (équipiers) ──────────────────────────────────────────────────────────

# Deliberately *not* ship-scoped: crew_members carries no ship_id, because the
# same person may sail on more than one boat. This is the one list in the app
# that ignores the ship cookie. Which cruise someone embarked on lives in
# cruise_crew — no screen for that yet.
#
# `age` is never written: _age computes it from birth_date at display time.

# Dial codes offered next to the phone number. Belgium first — the boat's own
# flag, so the usual case — then the cruising grounds by country name. The stored
# column stays a single string ("+32 470 12 34 56"): _phone_parts splits it back
# into the two boxes, _join_phone puts it together. Add a country here and old
# rows keep working; remove one and numbers using it stop being recognised, so
# they fall back to the plain-number box.
DIAL_CODES = [
    ("+32", "Belgique"),
    ("+49", "Allemagne"),
    ("+34", "Espagne"),
    ("+33", "France"),
    ("+30", "Grèce"),
    ("+385", "Croatie"),
    ("+353", "Irlande"),
    ("+39", "Italie"),
    ("+352", "Luxembourg"),
    ("+356", "Malte"),
    ("+212", "Maroc"),
    ("+377", "Monaco"),
    ("+31", "Pays-Bas"),
    ("+351", "Portugal"),
    ("+44", "Royaume-Uni"),
    ("+41", "Suisse"),
    ("+216", "Tunisie"),
    ("+90", "Turquie"),
    ("+1", "USA / Canada"),
]


def _phone_parts(value):
    """Stored phone → the two form boxes, as a dict.

    Longest code first: `+33` is a prefix of `+351`, so a shortest-first match
    would read a Portuguese number as French and leave a stray `1` in the number.
    An unrecognised prefix is left whole in the number box rather than guessed at.
    """
    if not value:
        return {"code": "", "number": ""}
    s = str(value).strip()
    for code, _ in sorted(DIAL_CODES, key=lambda c: -len(c[0])):
        if s.startswith(code):
            return {"code": code, "number": s[len(code):].strip()}
    return {"code": "", "number": s}


def _join_phone(code, number):
    """The two boxes → the stored string. A lone country code is not a phone
    number, so it stores nothing; a number without its code still does.

    A Belgian number is regrouped `xxx xx xx xx`, so the column holds one shape
    rather than whatever spacing was typed. Only for exactly nine digits — the
    standard national number once the leading 0 is dropped. Eight digits is a
    Brussels landline (`2 512 34 56`), ten means the 0 was typed anyway; both
    are left as entered rather than mangled into the wrong grouping.
    """
    code, number = (code or "").strip(), (number or "").strip()
    if not number:
        return None
    if code == "+32":
        digits = "".join(c for c in number if c.isdigit())
        if len(digits) == 9:
            number = f"{digits[:3]} {digits[3:5]} {digits[5:7]} {digits[7:]}"
    return f"{code} {number}" if code else number


GENDERS = ["Femme", "Homme", "Non-binaire"]
# Valeurs *stockées*, comme GENDERS : les changer demande de reprendre les fiches.
ID_TYPES = ["Carte d'identité", "Passeport"]


def _equipier(gender, det=None):
    """« équipier » accordé au genre, avec son déterminant : `gender | equipier('cet')`.

    Le déterminant est demandé explicitement plutôt que collé devant le mot par
    la template, parce que c'est lui qui s'accorde aussi (cet/cette, un/une).
    Sans argument, le nom seul. `'le'` s'élide en « l' » aux trois genres, la
    voyelle initiale ne laissant pas le choix.

    « Non-binaire » prend l'écriture inclusive avec point médian (« cette·te »
    n'existant pas, c'est la forme la plus lisible sans forme neutre établie en
    français). Genre non renseigné : l'écriture inclusive aussi, comme le reste
    de l'app depuis le 26/11/2026 (« Liste des équipier·ères », « Nouvel·le
    équipier·ère »).

    Le point médian « · » (U+00B7) et non un point ordinaire : c'est celui que
    les lecteurs d'écran savent ignorer.
    """
    # Index dans les triplets ci-dessous : masculin, féminin, inclusif.
    i = {"Homme": 0, "Femme": 1}.get(gender, 2)
    noun = ("équipier", "équipière", "équipier·ère")[i]
    if det is None:
        return noun
    if det == "le":
        return f"l'{noun}"
    determiners = {
        "un": ("un", "une", "un·e"),
        "cet": ("cet", "cette", "cet·te"),
    }
    return f"{determiners[det][i]} {noun}"


templates.env.filters["phoneparts"] = _phone_parts
templates.env.filters["equipier"] = _equipier
# Même raison que dial_codes : liste de référence fixe, exposée en global plutôt
# que passée dans le contexte de chaque handler qui affiche le formulaire.
templates.env.globals["genders"] = GENDERS
templates.env.globals["id_types"] = ID_TYPES
# Exposed as a global rather than threaded through every handler's context: it is
# a fixed reference list, and the next form that needs it gets it for free.
templates.env.globals["dial_codes"] = DIAL_CODES


@app.get("/crew", response_class=HTMLResponse)
async def crew_list(request: Request):
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        # Les croisières de chacun sur le navire courant (un voilier par
        # croisière, à côté du nom) ; la liste elle-même reste tous navires.
        # Tri : les plus embarqués d'abord (sur ce navire, comme les voiliers),
        # puis par nom — fold() pour qu'« Émile » ne passe pas après « Z ».
        await db.create_function("fold", 1, _fold_sql, deterministic=True)
        ship = await _fetch_ship(db, get_current_ship_id(request))
        cursor = await db.execute(
            """SELECT m.*, (SELECT COUNT(DISTINCT cc.cruise_id) FROM cruise_crew cc
                            JOIN cruises c ON c.id = cc.cruise_id
                            WHERE cc.crew_member_id = m.id AND c.ship_id = ?) AS nb_cruises
               FROM crew_members m
               ORDER BY nb_cruises DESC, fold(last_name), fold(first_name)""",
            (ship["id"] if ship else 0,),
        )
        crew = await cursor.fetchall()
    return templates.TemplateResponse(
        "crew/list.html",
        {"request": request, "active_section": "crew", "crew": [dict(m) for m in crew],
         "current_ship": dict(ship) if ship else None},
    )


async def _crew_places(db) -> dict:
    """Pays et nationalités déjà saisis, pour les listes déroulantes de la fiche
    et du formulaire d'un équipier (modèle _place_select.html, avec « Autre… »
    pour en taper un nouveau) — 26/11/2026. Les pays : ceux des équipier·ères
    et du carnet d'adresses, tous navires confondus (ce sont les mêmes pays) ;
    les nationalités : celles des équipier·ères. Une même orthographe pour
    tous, plutôt que « Belgique » ici et « Belgium » là."""
    cursor = await db.execute(
        "SELECT country FROM crew_members WHERE country IS NOT NULL AND country != '' "
        "UNION SELECT country FROM contacts WHERE country IS NOT NULL AND country != '' "
        "ORDER BY 1 COLLATE NOCASE")
    countries = [r[0] for r in await cursor.fetchall()]
    cursor = await db.execute(
        "SELECT DISTINCT nationality FROM crew_members WHERE nationality IS NOT NULL AND nationality != '' "
        "ORDER BY nationality COLLATE NOCASE")
    return {"crew_countries": countries, "crew_nationalities": [r[0] for r in await cursor.fetchall()]}


@app.get("/crew/new", response_class=HTMLResponse)
async def new_crew_form(request: Request, adresse: Optional[int] = None):
    """Nouvelle fiche. `?adresse=<id>` (« + Nouvelle fiche à cette adresse »,
    sur la fiche d'un équipier) la préremplit avec l'adresse de celui-ci —
    rue, code postal, localité, pays, rien d'autre : une famille qui s'inscrit."""
    async with connect() as db:
        places = await _crew_places(db)
        prerempli = {}
        if adresse:
            db.row_factory = aiosqlite.Row
            cursor = await db.execute(
                "SELECT street, postal_code, city, country FROM crew_members WHERE id = ?", (adresse,))
            row = await cursor.fetchone()
            prerempli = dict(row) if row else {}
    return templates.TemplateResponse(
        "crew/form.html",
        {"request": request, "active_section": "crew", "member": None, "prerempli": prerempli, **places},
    )


@app.post("/crew/new")
async def create_crew(
    request: Request,
    first_name: Optional[str] = Form(None),
    last_name: Optional[str] = Form(None),
    gender: Optional[str] = Form(None),
    birth_date: Optional[str] = Form(None),
    birth_place: Optional[str] = Form(None),
    nationality: Optional[str] = Form(None),
    street: Optional[str] = Form(None),
    postal_code: Optional[str] = Form(None),
    city: Optional[str] = Form(None),
    country: Optional[str] = Form(None),
    id_type: Optional[str] = Form(None),
    id_number: Optional[str] = Form(None),
    id_expiry: Optional[str] = Form(None),
    phone_code: Optional[str] = Form(None),
    phone: Optional[str] = Form(None),
    email: Optional[str] = Form(None),
    photo_file: Optional[UploadFile] = File(None),
    photo_path: Optional[str] = Form(None),
):
    phone = _join_phone(phone_code, phone)
    photo = await _save_crew_photo(photo_file) or photo_path or None
    async with connect() as db:
        await db.execute(
            """INSERT INTO crew_members
               (first_name, last_name, gender, birth_date, birth_place, nationality,
                street, postal_code, city, country, id_type, id_number, id_expiry, phone, email, photo_path)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (first_name or None, last_name or None, gender or None, birth_date or None,
             birth_place or None, nationality or None, street or None, postal_code or None,
             city or None, country or None, id_type or None, id_number or None, id_expiry or None,
             phone or None, email or None, photo),
        )
        await db.commit()
    return RedirectResponse(url="/crew", status_code=303)


# ── Inviter un équipier ──
# Deux QR codes plutôt qu'une adresse dictée (03/12/2026) : le wifi du bord
# (celui du Pi, lu par nmcli, sinon config.yaml, Réglages : wifi_du_bord) puis l'adresse de NautiBook. Déclarée avant
# /crew/{crew_id}. Le wifi ne s'affiche qu'à qui est connecté : le Mousse
# anonyme peut venir d'ailleurs que du bord (Tailscale).

def _ip_locale() -> Optional[str]:
    """L'IPv4 de cette machine sur le réseau local (pas Tailscale, pas la
    boucle locale), ou None. Bloquant : appelé dans un thread."""
    candidats = []
    try:   # Linux (le Pi) : toutes ses adresses
        sortie = subprocess.run(["hostname", "-I"], capture_output=True, text=True, timeout=3).stdout
        candidats += sortie.split()
    except Exception:
        pass
    try:   # ailleurs (le Mac) : celle de la route par défaut, sans rien envoyer
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            candidats.append(s.getsockname()[0])
    except Exception:
        pass
    for c in candidats:
        try:
            ip = ipaddress.ip_address(c)
        except ValueError:
            continue
        # is_private exclut déjà l'espace partagé 100.64/10 de Tailscale.
        if ip.version == 4 and ip.is_private and not ip.is_loopback and not ip.is_link_local:
            return c
    return None


_adresses_cache: dict = {}


def _adresses_invitation(hote: str, port: Optional[int]) -> tuple[str, Optional[str]]:
    """L'adresse du QR code, et l'autre forme (nom .local ou IP) à montrer en
    petit. L'adresse par laquelle on consulte la page, si elle est du réseau
    local : elle marche, sur ce réseau, à cet instant. Sinon (localhost,
    Tailscale), celle de la machine sur le réseau local, son nom .local
    d'abord. Le nom est celui qu'Avahi annonce vraiment (il a pu glisser vers
    nautibook-2) ; gardé cinq minutes, mDNS pouvant attendre 1,5 s."""
    suffixe = f":{port}" if port and port != 80 else ""
    if time.monotonic() - _adresses_cache.get("quand", -1e9) > 300:
        ip = _ip_locale()
        nom = mdns_name(ip) if ip else None
        _adresses_cache.update(quand=time.monotonic(), ip=ip, nom=nom)
    ip, nom = _adresses_cache["ip"], _adresses_cache["nom"]
    try:
        hote_ip = ipaddress.ip_address(hote)
        locale = hote_ip.is_private and not hote_ip.is_loopback
    except ValueError:
        hote_ip, locale = None, hote.endswith(".local")
    if locale:
        principale = hote
        autre = ip if hote_ip is None else nom
    else:
        principale, autre = (nom, ip) if nom else (ip or hote, None)
    url = lambda h: f"http://{h}{suffixe}" if h else None
    return url(principale), (url(autre) if autre and autre != principale else None)


async def _invitation(request: Request) -> dict:
    url, url_autre = await asyncio.to_thread(_adresses_invitation, request.url.hostname or "localhost",
                                             request.url.port)
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        ship = await _fetch_ship(db, get_current_ship_id(request))
    wifi = await asyncio.to_thread(wifi_du_bord) if _template_user(request) else None
    return {"ship": dict(ship) if ship else None, "url": url, "url_autre": url_autre, "wifi": wifi}


@app.get("/crew/invite", response_class=HTMLResponse)
async def crew_invite(request: Request):
    inv = await _invitation(request)
    return templates.TemplateResponse("crew/invite.html", {
        "request": request, "active_section": "crew", "current_ship": inv["ship"],
        "url": inv["url"], "url_autre": inv["url_autre"], "wifi": inv["wifi"],
        "connecte": bool(_template_user(request)),
        "qr_url": invitation.qr_svg(inv["url"]),
        "qr_wifi": invitation.qr_svg(invitation.wifi_payload(inv["wifi"]["ssid"], inv["wifi"]["password"]))
                   if inv["wifi"] else None,
    })


@app.get("/crew/invite/feuille.pdf")
async def crew_invite_pdf(request: Request):
    inv = await _invitation(request)
    contenu = await asyncio.to_thread(invitation.feuille, (inv["ship"] or {}).get("name"),
                                      inv["url"], inv["url_autre"], inv["wifi"])
    return Response(contenu, media_type="application/pdf", headers={
        "Content-Disposition": "inline; filename=\"NautiBook - Bienvenue a bord.pdf\"",
        "Cache-Control": "private, no-store"})


@app.get("/crew/{crew_id}", response_class=HTMLResponse)
async def crew_detail(request: Request, crew_id: int):
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("SELECT * FROM crew_members WHERE id = ?", (crew_id,))
        member = await cursor.fetchone()
        # The other side of cruise_crew: not this cruise's crew, but this
        # person's cruises. Across every ship, since crew are not ship-scoped.
        cursor = await db.execute(
            # LEFT JOIN sur le navire : c'est justement parce que la personne
            # peut embarquer sur plusieurs bateaux que la colonne est utile, et
            # cruises.ship_id peut être nul sur une croisière d'avant le
            # rattachement aux navires.
            f"""SELECT cc.role, cc.embark_date, cc.disembark_date,
                       c.id AS cruise_id, c.name AS cruise_name,
                       c.start_time, c.end_time, {CRUISE_NUMBER} AS number,
                       s.name AS ship_name
                FROM cruise_crew cc
                JOIN cruises c ON cc.cruise_id = c.id
                LEFT JOIN ship_info s ON c.ship_id = s.id
                WHERE cc.crew_member_id = ?
                ORDER BY COALESCE(c.start_time, c.created_at) DESC""",
            (crew_id,),
        )
        cruises = await cursor.fetchall()
        # Précédent / Suivant dans l'ordre de la liste /crew — même ORDER BY,
        # sinon les boutons sauteraient d'une fiche à l'autre dans un ordre que
        # l'écran ne montre nulle part. Ids triés en Python plutôt qu'en SQL :
        # un nom nul ou deux homonymes rendent un « WHERE nom > ? » faux.
        cursor = await db.execute(
            "SELECT id FROM crew_members ORDER BY last_name COLLATE NOCASE, first_name COLLATE NOCASE"
        )
        ids = [r[0] for r in await cursor.fetchall()]
        # Son compte éventuel (sans compte : Mousse), et s'il existe déjà un
        # compte quelque part — sinon la fiche propose « Devenir Amiral ».
        cursor = await db.execute(
            "SELECT id, username, rank FROM users WHERE crew_member_id = ?", (crew_id,))
        account = await cursor.fetchone()
        # Les navires dont il est propriétaire — l'autre versant de ship_owners,
        # en lecture seule ici : on les modifie depuis la fiche du navire.
        cursor = await db.execute(
            """SELECT s.id AS ship_id, s.name AS ship_name, o.share
               FROM ship_owners o JOIN ship_info s ON o.ship_id = s.id
               WHERE o.crew_member_id = ? ORDER BY s.name COLLATE NOCASE""",
            (crew_id,),
        )
        owned = [dict(r) for r in await cursor.fetchall()]
        cursor = await db.execute("SELECT COUNT(*) FROM users")
        has_users = (await cursor.fetchone())[0] > 0
        places = await _crew_places(db)
    if member is None:
        raise HTTPException(status_code=404, detail="Crew member not found")
    i = ids.index(crew_id)
    return templates.TemplateResponse(
        "crew/detail.html",
        {
            "request": request,
            "active_section": "crew",
            "member": dict(member),
            "account": dict(account) if account else None,
            "has_users": has_users,
            "ranks": RANKS,
            "erreur": request.query_params.get("erreur"),
            "info": request.query_params.get("info"),
            "cruises": [dict(c) for c in cruises],
            "owned": owned,
            "crew_fields": CREW_FIELDS, "crew_choices": CREW_CHOICES, **places,
            "prev_id": ids[i - 1] if i > 0 else None,
            "next_id": ids[i + 1] if i + 1 < len(ids) else None,
        },
    )


@app.get("/crew/{crew_id}/edit", response_class=HTMLResponse)
async def edit_crew_form(request: Request, crew_id: int):
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("SELECT * FROM crew_members WHERE id = ?", (crew_id,))
        member = await cursor.fetchone()
        places = await _crew_places(db)
    if member is None:
        raise HTTPException(status_code=404, detail="Crew member not found")
    return templates.TemplateResponse(
        "crew/form.html",
        {"request": request, "active_section": "crew", "member": dict(member), **places},
    )


@app.post("/crew/{crew_id}/edit")
async def update_crew(
    request: Request,
    crew_id: int,
    first_name: Optional[str] = Form(None),
    last_name: Optional[str] = Form(None),
    gender: Optional[str] = Form(None),
    birth_date: Optional[str] = Form(None),
    birth_place: Optional[str] = Form(None),
    nationality: Optional[str] = Form(None),
    street: Optional[str] = Form(None),
    postal_code: Optional[str] = Form(None),
    city: Optional[str] = Form(None),
    country: Optional[str] = Form(None),
    id_type: Optional[str] = Form(None),
    id_number: Optional[str] = Form(None),
    id_expiry: Optional[str] = Form(None),
    phone_code: Optional[str] = Form(None),
    phone: Optional[str] = Form(None),
    email: Optional[str] = Form(None),
    photo_file: Optional[UploadFile] = File(None),
    photo_path: Optional[str] = Form(None),
):
    # Same field list as create_crew — a new column has to be added to both.
    phone = _join_phone(phone_code, phone)
    photo = await _save_crew_photo(photo_file) or photo_path or None
    async with connect() as db:
        await db.execute(
            """UPDATE crew_members SET
                   first_name = ?, last_name = ?, gender = ?, birth_date = ?, birth_place = ?,
                   nationality = ?, street = ?, postal_code = ?, city = ?, country = ?,
                   id_type = ?, id_number = ?, id_expiry = ?, phone = ?, email = ?,
                   -- COALESCE : soumettre le formulaire sans toucher à la photo
                   -- ne doit pas effacer celle déjà enregistrée.
                   photo_path = COALESCE(?, photo_path),
                   photo_crop = CASE WHEN ? IS NULL OR ? = photo_path THEN photo_crop END
               WHERE id = ?""",
            (first_name or None, last_name or None, gender or None, birth_date or None,
             birth_place or None, nationality or None, street or None, postal_code or None,
             city or None, country or None, id_type or None, id_number or None, id_expiry or None,
             phone or None, email or None, photo, photo, photo, crew_id),
        )
        await db.commit()
    return RedirectResponse(url=f"/crew/{crew_id}", status_code=303)


# Champs de la fiche équipier modifiables sur place, et leur type. Le nom est
# interpolé dans l'UPDATE : il doit venir de ce dictionnaire, jamais de l'URL
# telle quelle. Le téléphone et la photo ont leurs propres routes, plus bas :
# l'un se recompose de deux cases, l'autre est un fichier.
CREW_FIELDS = {
    **{f: "text" for f in (
        "first_name", "last_name", "birth_place", "nationality",
        "street", "postal_code", "city", "country", "id_number", "email",
    )},
    "birth_date": "date",
    "id_expiry": "date",
    "gender": "select",
    "id_type": "select",
}
CREW_CHOICES = {"gender": GENDERS, "id_type": ID_TYPES}


@app.post("/crew/{crew_id}/field/{field}")
async def update_crew_field(crew_id: int, field: str, value: Optional[str] = Form(None)):
    """Modification sur place d'un champ de la fiche équipier."""
    if field not in CREW_FIELDS:
        raise HTTPException(status_code=404, detail="Field not editable")
    value = (value or "").strip() or None
    async with connect() as db:
        await db.execute(f"UPDATE crew_members SET {field} = ? WHERE id = ?", (value, crew_id))
        await db.commit()
    return RedirectResponse(url=f"/crew/{crew_id}", status_code=303)


@app.post("/crew/{crew_id}/phone")
async def update_crew_phone(crew_id: int, phone_code: Optional[str] = Form(None),
                            phone: Optional[str] = Form(None)):
    """Le téléphone, en deux cases (indicatif, numéro) comme dans le formulaire,
    recomposées par _join_phone."""
    async with connect() as db:
        await db.execute("UPDATE crew_members SET phone = ? WHERE id = ?",
                         (_join_phone(phone_code, phone), crew_id))
        await db.commit()
    return RedirectResponse(url=f"/crew/{crew_id}", status_code=303)


@app.post("/crew/{crew_id}/photo")
async def update_crew_photo(crew_id: int, photo_file: Optional[UploadFile] = File(None)):
    """Nouvelle photo, choisie d'un clic sur celle de la fiche. L'ancienne reste
    dans IMG/SailingCrew/, comme toute photo remplacée."""
    photo = await _save_crew_photo(photo_file)
    if photo:
        async with connect() as db:
            # Une nouvelle photo repart du cadrage par défaut.
            await db.execute("UPDATE crew_members SET photo_path = ?, photo_crop = NULL WHERE id = ?", (photo, crew_id))
            await db.commit()
    return RedirectResponse(url=f"/crew/{crew_id}", status_code=303)


@app.post("/crew/{crew_id}/photo/crop")
async def crop_crew_photo(crew_id: int, x: float = Form(50), y: float = Form(35), zoom: float = Form(1)):
    """Recadrage de la photo d'un équipier, comme celle du navire : seul le
    cadrage est enregistré (filtre cadrage_equipier)."""
    x, y, zoom = _crop_values(f"{x} {y} {zoom}")
    async with connect() as db:
        await db.execute("UPDATE crew_members SET photo_crop = ? WHERE id = ?",
                         (f"{x:.1f} {y:.1f} {zoom:.3f}", crew_id))
        await db.commit()
    return RedirectResponse(url=f"/crew/{crew_id}", status_code=303)


@app.post("/crew/{crew_id}/photo/remove")
async def remove_crew_photo(crew_id: int):
    """Retire la photo de la fiche, et efface son fichier s'il est dans IMG/
    et qu'aucune autre fiche ne l'utilise. Sans risque pour les sauvegardes :
    le miroir des photos de backup.py garde les fichiers effacés ici.
    « remove » et non « delete » : un …/delete exigerait equipiers.supprimer
    (l'Amiral seul), alors que les Capitaines aussi retirent une photo."""
    async with connect() as db:
        cursor = await db.execute("SELECT photo_path FROM crew_members WHERE id = ?", (crew_id,))
        row = await cursor.fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Équipier introuvable")
        path = row[0]
        await db.execute("UPDATE crew_members SET photo_path = NULL, photo_crop = NULL WHERE id = ?", (crew_id,))
        await db.commit()
        if path and path.startswith(IMG_URL + "/"):
            cursor = await db.execute("SELECT 1 FROM crew_members WHERE photo_path = ?", (path,))
            if not await cursor.fetchone():
                fichier = (IMG_DIR / path[len(IMG_URL) + 1:]).resolve()
                if fichier.is_relative_to(IMG_DIR.resolve()) and fichier.is_file():
                    fichier.unlink()
    return RedirectResponse(url=f"/crew/{crew_id}", status_code=303)


@app.post("/crew/{crew_id}/delete")
async def delete_crew(crew_id: int):
    async with connect() as db:
        # Supprimer la fiche de l'Amiral emporterait son compte (cascade) et
        # laisserait l'app sans Amiral : on nomme d'abord quelqu'un d'autre.
        cursor = await db.execute(
            "SELECT 1 FROM users WHERE crew_member_id = ? AND rank = 'amiral'", (crew_id,))
        if await cursor.fetchone():
            error = "C'est la fiche de l'Amiral : nommez d'abord un autre Amiral pour pouvoir la supprimer."
            return RedirectResponse(url=f"/crew/{crew_id}?erreur={quote(error)}#acces", status_code=303)
        await db.execute("DELETE FROM crew_members WHERE id = ?", (crew_id,))
        await db.commit()
    return RedirectResponse(url="/crew", status_code=303)


# ── Crew aboard a cruise (équipage) ───────────────────────────────────────────

# cruise_crew.role holds 'skipper' or 'crew' — English, matching the column's
# own DEFAULT, and translated only for display. There is at most one skipper per
# cruise, enforced by demoting the others in set_skipper rather than by the
# schema.


async def _fuel_price(db, ship_id: int, until) -> tuple:
    """(date, prix au litre) du dernier plein fait au plus tard le jour `until`
    (une date ISO ; vide : aujourd'hui) — le prix payé à l'époque, pour chiffrer
    le gasoil d'une route ou d'une croisière. À défaut, le plus ancien plein qui
    suit ; (None, None) sans plein chiffré."""
    until = str(until or date.today().isoformat())[:10]
    cursor = await db.execute(
        """SELECT date, amount / liters FROM fuel_fills
           WHERE ship_id = ? AND liters > 0 AND amount IS NOT NULL AND date IS NOT NULL
           ORDER BY date > ?, CASE WHEN date > ? THEN date END, date DESC LIMIT 1""",
        (ship_id, until, until),
    )
    fill = await cursor.fetchone()
    return (fill[0], fill[1]) if fill else (None, None)


async def _cruise_recap(db, cruise) -> dict:
    """Le Récapitulatif d'une croisière, comme celui d'une route (départ,
    arrivée, différence), en jours plutôt qu'en heures, sans vitesse moyenne,
    mais avec le coût estimé du gasoil.
    - Durée : dates de départ et d'arrivée de la croisière, en jours — la même
      soustraction que la liste des croisières.
    - Loch : premier et dernier relevé des lignes de ses routes (MIN / MAX,
      comme LOCH_FIRST / LOCH_LAST).
    - Moteur : plus petit horamètre de départ et plus grand horamètre (arrivée,
      à défaut départ) de ses routes.
    - Gasoil : heures moteur × consommation (_consumption) ; son coût, au prix
      au litre du dernier plein fait avant la fin de la croisière (à défaut, du
      plus ancien qui suit)."""
    days = None
    try:
        if cruise["start_time"] and cruise["end_time"]:
            days = (date.fromisoformat(str(cruise["end_time"])[:10])
                    - date.fromisoformat(str(cruise["start_time"])[:10])).days
    except ValueError:
        pass
    cursor = await db.execute(
        """SELECT MIN(l.log), MAX(l.log), COUNT(l.log) FROM logbook_lines l
           JOIN routes r ON l.route_id = r.id WHERE r.cruise_id = ?""",
        (cruise["id"],),
    )
    loch_first, loch_last, loch_count = await cursor.fetchone()
    cursor = await db.execute(
        """SELECT MIN(motor_hours_start),
                  MAX(MAX(COALESCE(motor_hours_end, 0), COALESCE(motor_hours_start, 0)))
           FROM routes WHERE cruise_id = ?""",
        (cruise["id"],),
    )
    hours_start, hours_end = await cursor.fetchone()
    if not hours_end:
        hours_end = None
    hours = hours_end - hours_start if hours_start is not None and hours_end is not None else None
    consumption = await _consumption(db, cruise["ship_id"])
    fuel = hours * consumption["value"] if hours is not None and consumption["value"] else None
    price_date, price = await _fuel_price(db, cruise["ship_id"], cruise["end_time"])
    # Gasoil restant estimé au dernier horamètre de la croisière.
    tank = await _tank_at(db, cruise["ship_id"], hours_end)
    return {
        "tank": tank,
        "days": days,
        "loch_first": loch_first, "loch_last": loch_last if loch_count > 1 else None,
        "distance": loch_last - loch_first if loch_count > 1 else None,
        "hours_start": hours_start, "hours_end": hours_end, "hours": hours,
        "fuel": fuel, "consumption": consumption,
        "price": price, "price_date": price_date,
        "cost": fuel * price if fuel is not None and price else None,
    }


async def _cruise_crew(db, cruise_id: int):
    """Who is aboard this cruise, and who could still be added.

    Both cruise-page handlers need this, so it lives here rather than in each.
    The skipper sorts first, then by rank (Amiral, Capitaine, Matelot,
    Mousse), then by name. `available` excludes people already aboard, which
    is what keeps duplicates out — cruise_crew has no UNIQUE(cruise_id,
    crew_member_id), so nothing else would.
    """
    cursor = await db.execute(
        """SELECT cc.id, cc.role, cc.embark_date, cc.disembark_date,
                  CAST(julianday(substr(cc.disembark_date, 1, 10))
                       - julianday(substr(cc.embark_date, 1, 10)) AS INTEGER) AS nights,
                  m.id AS member_id, m.first_name, m.last_name, m.gender, m.photo_path, m.photo_crop
           FROM cruise_crew cc
           JOIN crew_members m ON cc.crew_member_id = m.id
           LEFT JOIN users u ON u.crew_member_id = m.id
           WHERE cc.cruise_id = ?
           -- Le skipper d'abord, puis par rang dans l'app : Amiral, Capitaine,
           -- Matelot, Mousse (sans compte) ; à rang égal, par nom.
           ORDER BY CASE WHEN cc.role = 'skipper' THEN 0 ELSE 1 END,
                    CASE u.rank WHEN 'amiral' THEN 0 WHEN 'capitaine' THEN 1 WHEN 'matelot' THEN 2 ELSE 3 END,
                    m.last_name COLLATE NOCASE, m.first_name COLLATE NOCASE""",
        (cruise_id,),
    )
    aboard = await cursor.fetchall()
    cursor = await db.execute(
        """SELECT id, first_name, last_name FROM crew_members
           WHERE id NOT IN (SELECT crew_member_id FROM cruise_crew WHERE cruise_id = ?)
           ORDER BY first_name COLLATE NOCASE, last_name COLLATE NOCASE""",   # affichés « prénom nom »
        (cruise_id,),
    )
    available = await cursor.fetchall()
    return [dict(r) for r in aboard], [dict(r) for r in available]


@app.post("/cruises/{cruise_id}/crew")
async def add_cruise_crew(
    cruise_id: int,
    crew_member_id: Optional[int] = Form(None),
    embark_date: Optional[str] = Form(None),
    disembark_date: Optional[str] = Form(None),
):
    if crew_member_id is None:
        return RedirectResponse(url=f"/cruises/{cruise_id}", status_code=303)
    async with connect() as db:
        # Someone is either aboard or not. The form only offers people who are
        # not, but the check belongs here too: without a UNIQUE(cruise_id,
        # crew_member_id) nothing else stops a second row, and a duplicate shows
        # up as the same person listed twice, once per role.
        cursor = await db.execute(
            "SELECT 1 FROM cruise_crew WHERE cruise_id = ? AND crew_member_id = ?",
            (cruise_id, crew_member_id),
        )
        if await cursor.fetchone():
            return RedirectResponse(url=f"/cruises/{cruise_id}", status_code=303)
        # First aboard is the skipper by default — a boat does not sail without
        # one, and it saves designating them by hand in the common case.
        cursor = await db.execute(
            "SELECT COUNT(*) FROM cruise_crew WHERE cruise_id = ?", (cruise_id,)
        )
        role = "crew" if (await cursor.fetchone())[0] else "skipper"
        await db.execute(
            """INSERT INTO cruise_crew (cruise_id, crew_member_id, role, embark_date, disembark_date)
               VALUES (?, ?, ?, ?, ?)""",
            # Sans date saisie, l'équipier embarque aujourd'hui (le formulaire de
            # la page croisière n'en demande plus) ; modifiable sur sa ligne.
            (cruise_id, crew_member_id, role, embark_date or date.today().isoformat(), disembark_date or None),
        )
        await db.commit()
    return RedirectResponse(url=f"/cruises/{cruise_id}", status_code=303)


@app.post("/cruises/{cruise_id}/crew/{assignment_id}/skipper")
async def set_skipper(cruise_id: int, assignment_id: int):
    async with connect() as db:
        # One skipper per cruise: demote first, promote second, same transaction.
        await db.execute(
            "UPDATE cruise_crew SET role = 'crew' WHERE cruise_id = ?", (cruise_id,)
        )
        await db.execute(
            "UPDATE cruise_crew SET role = 'skipper' WHERE id = ? AND cruise_id = ?",
            (assignment_id, cruise_id),
        )
        await db.commit()
    return RedirectResponse(url=f"/cruises/{cruise_id}", status_code=303)


# Dates an embarkation may edit in place. Like EDITABLE_LINE_FIELDS, the name is
# interpolated into the UPDATE, so this set is what keeps the URL out of SQL.
EDITABLE_CREW_DATES = {"embark_date", "disembark_date"}


@app.post("/cruises/{cruise_id}/crew/{assignment_id}/date/{field}")
async def set_cruise_crew_date(
    cruise_id: int,
    assignment_id: int,
    field: str,
    value: Optional[str] = Form(None),
):
    """Inline edit of one embarkation date from the cruise page's crew panel.
    Refuse un débarquement antérieur à l'embarquement (dans un sens comme dans
    l'autre : on peut aussi avancer l'embarquement au-delà du débarquement) ;
    la page le dit au-dessus de l'équipage (?erreur=dates)."""
    if field not in EDITABLE_CREW_DATES:
        raise HTTPException(status_code=404, detail="Field not editable")
    value = (value or "")[:10] or None
    async with connect() as db:
        cursor = await db.execute(
            "SELECT embark_date, disembark_date FROM cruise_crew WHERE id = ? AND cruise_id = ?",
            (assignment_id, cruise_id),
        )
        row = await cursor.fetchone()
        if row:
            dates = {"embark_date": row[0], "disembark_date": row[1], field: value}
            debut, fin = (dates["embark_date"] or "")[:10], (dates["disembark_date"] or "")[:10]
            if debut and fin and fin < debut:
                return RedirectResponse(url=f"/cruises/{cruise_id}?erreur=dates#equipage", status_code=303)
        await db.execute(
            f"UPDATE cruise_crew SET {field} = ? WHERE id = ? AND cruise_id = ?",
            (value or None, assignment_id, cruise_id),
        )
        await db.commit()
    return RedirectResponse(url=f"/cruises/{cruise_id}", status_code=303)


@app.post("/cruises/{cruise_id}/crew/{assignment_id}/delete")
async def remove_cruise_crew(cruise_id: int, assignment_id: int):
    """Takes someone off this cruise. Their crew_members fiche is untouched."""
    async with connect() as db:
        await db.execute(
            "DELETE FROM cruise_crew WHERE id = ? AND cruise_id = ?",
            (assignment_id, cruise_id),
        )
        await db.commit()
    return RedirectResponse(url=f"/cruises/{cruise_id}", status_code=303)


# ── Cruises ───────────────────────────────────────────────────────────────────

# What the interface shows as "001" is a position, not the primary key. Ids come
# from AUTOINCREMENT and are never reused, so after deleting every cruise the
# next one would display 004. Counting predecessors instead keeps the sequence
# at 1..N with no gaps: delete one and those after it shift down. Ids stay
# untouched underneath, so links and foreign keys still resolve.
# Each expects its table aliased as c (cruises) or r (routes).
#
# Cruises are counted in order of their start date (CRUISE_ORDER: start date,
# else creation date, then id to break ties), not of creation: a cruise
# imported after the fact (FileMaker) takes its place in time, and the ones
# after it shift up. The list, and the prev/next arrows of the cruise page
# (_cruise_neighbours), follow the same order.
CRUISE_KEY = "COALESCE({a}.start_time, {a}.created_at)"
CRUISE_ORDER = "COALESCE(c.start_time, c.created_at), c.id"
CRUISE_NUMBER = ("(SELECT COUNT(*) FROM cruises c2 WHERE c2.ship_id IS c.ship_id"
                 f" AND ({CRUISE_KEY.format(a='c2')}, c2.id) <= ({CRUISE_KEY.format(a='c')}, c.id))")
ROUTE_NUMBER = ("(SELECT COUNT(*) FROM routes r2"
                " WHERE r2.cruise_id IS r.cruise_id AND r2.id <= r.id)")

# Where a cruise starts and where it ends. At both ends the place typed on the
# cruise (departure / destination, editable in place on the cruise page) wins;
# without one, the first route's departure and the last route's arrival stand
# in. The arrival used to prefer the last route — the destination being a
# goal, not a fact — but once editable, a typed arrival that a route silently
# overrode would look like an edit that did not save.
CRUISE_FROM = ("COALESCE(c.departure, (SELECT r4.departure_location FROM routes r4"
               " WHERE r4.cruise_id = c.id ORDER BY r4.id ASC LIMIT 1))")
CRUISE_TO = ("COALESCE(c.destination, (SELECT COALESCE(r5.destination_location, r5.departure_location)"
             " FROM routes r5 WHERE r5.cruise_id = c.id ORDER BY r5.id DESC LIMIT 1))")

# Loch read on the cruise's logbook lines, for the cruise list. Also expect the
# cruises table aliased as c.
LOCH_FIRST = ("(SELECT MIN(l.log) FROM logbook_lines l"
              " JOIN routes r3 ON l.route_id = r3.id WHERE r3.cruise_id = c.id)")
LOCH_LAST = ("(SELECT MAX(l.log) FROM logbook_lines l"
             " JOIN routes r3 ON l.route_id = r3.id WHERE r3.cruise_id = c.id)")


async def _cruise_neighbours(db, ship_id: int, cruise_id: int):
    """Ids de la croisière précédente et de la suivante du navire, dans
    l'ordre des dates de départ (le même que CRUISE_NUMBER) ; None aux bouts."""
    key = f"({CRUISE_KEY.format(a='c')}, c.id)"
    here = f"(SELECT {CRUISE_KEY.format(a='x')}, x.id FROM cruises x WHERE x.id = ?)"
    found = []
    for comparison, direction in (("<", "DESC"), (">", "ASC")):
        cursor = await db.execute(
            f"SELECT c.id FROM cruises c WHERE c.ship_id = ? AND {key} {comparison} {here} "
            f"ORDER BY {CRUISE_KEY.format(a='c')} {direction}, c.id {direction} LIMIT 1",
            (ship_id, cruise_id))
        row = await cursor.fetchone()
        found.append(row[0] if row else None)
    return found[0], found[1]


async def _current_cruise_id(db, ship_id: int) -> Optional[int]:
    """La croisière en cours du navire, ou None. En cours = pas encore de date
    de fin, et au moins un équipier pas encore débarqué. Une date (fin ou
    débarquement) d'aujourd'hui ou d'avant compte comme passée, une date à
    venir non, une date vide non plus. Si plusieurs croisières remplissent ces
    conditions, la dernière commencée. Résolue à la volée — aucun drapeau dans
    le schéma — donc tout écran qui en a besoin la demande ici.
    Là où il faut une croisière quoi qu'il arrive (le carnet), voir
    _default_cruise_id."""
    today = date.today().isoformat()
    cursor = await db.execute(
        "SELECT c.id FROM cruises c WHERE c.ship_id = ? "
        "AND (COALESCE(c.end_time, '') = '' OR substr(c.end_time, 1, 10) > ?) "
        "AND EXISTS (SELECT 1 FROM cruise_crew cc WHERE cc.cruise_id = c.id "
        "    AND (COALESCE(cc.disembark_date, '') = '' OR substr(cc.disembark_date, 1, 10) > ?)) "
        "ORDER BY COALESCE(c.start_time, c.created_at) DESC LIMIT 1",
        (ship_id, today, today),
    )
    row = await cursor.fetchone()
    return row[0] if row else None


async def _default_cruise_id(db, ship_id: int) -> Optional[int]:
    """La croisière à proposer par défaut : celle en cours, sinon la dernière
    commencée. Pour le carnet : une croisière finie la veille reste celle où
    l'on écrit le lendemain, à la marina."""
    current = await _current_cruise_id(db, ship_id)
    if current is not None:
        return current
    cursor = await db.execute(
        "SELECT id FROM cruises WHERE ship_id = ? "
        "ORDER BY COALESCE(start_time, created_at) DESC LIMIT 1",
        (ship_id,),
    )
    row = await cursor.fetchone()
    return row[0] if row else None

# ── Itinéraire ──
# Le plan d'une croisière, étape par étape. Un itinéraire (itineraries) existe
# avec ou sans croisière : on le prépare avant de créer la croisière — qui, une
# fois créée, passerait pour « en cours » dès qu'on y est embarqué —, puis on
# l'y rattache (une croisière, un itinéraire), ou on crée la croisière depuis
# lui. Ses étapes (itinerary_stages) : départ, distance, arrivée, nuits sur
# place, type, remarques, statut de réservation. Une ligne = une étape. Les
# jours et les dates se calculent, jamais stockés : le jour 1 est la date de
# départ de la croisière rattachée, à défaut la date prévue de l'itinéraire
# (la croisière l'emporte : c'est le réel), et chaque étape commence autant de
# jours après la précédente que celle-ci compte de nuits. Les nuits au-delà de
# la première s'affichent en lignes grises (« à Venise ») : changer un nombre
# de nuits décale la suite sans ajouter ni supprimer de ligne. Le temps de
# navigation (distance ÷ vitesse) se calcule dans la page, à une vitesse
# saisie là et jamais enregistrée.

ITINERARY_FIELDS = {"name": "text", "start_date": "date"}
STAGE_FIELDS = {"departure": "text", "distance": "number", "arrival": "text",
                "nights": "int", "type": "text", "remarks": "text", "status": "text"}
ITINERARY_TYPES = ["Port", "Marina", "Bouée", "Mouillage"]      # ceux des escales
ITINERARY_STATUSES = ["A réserver", "Réservé", "N/A"]           # stockés tels quels
templates.env.globals["itinerary_types"] = ITINERARY_TYPES
templates.env.globals["itinerary_statuses"] = ITINERARY_STATUSES

# Date de départ effective d'un itinéraire i (croisière c jointe en LEFT JOIN).
ITINERARY_START = "COALESCE(NULLIF(substr(c.start_time, 1, 10), ''), i.start_date)"


def _itinerary_rows(stages: list, start, rest_remarks: Optional[dict] = None) -> list:
    """Les lignes du tableau : chaque étape avec son jour et sa date, suivie
    d'une ligne grise par nuit supplémentaire passée à son arrivée."""
    try:
        day0 = date.fromisoformat(str(start)[:10]) if start else None
    except ValueError:
        day0 = None
    rows, day = [], 0
    for stage in stages:
        nights = max(stage["nights"] or 0, 0)
        when = (day0 + timedelta(days=day)).isoformat() if day0 else None
        # Jours numérotés à partir de 1 : le jour 1 est la date de départ.
        rows.append({"kind": "stage", "day": day + 1, "date": when, **stage})
        for extra in range(1, nights):
            when = (day0 + timedelta(days=day + extra)).isoformat() if day0 else None
            rows.append({"kind": "rest", "day": day + extra + 1, "date": when,
                         "place": stage["arrival"] or stage["departure"],
                         "stage_id": stage["id"], "night": extra,
                         "remarks": (rest_remarks or {}).get((stage["id"], extra))})
        day += nights   # 0 nuit : escale de jour, l'étape suivante part le même jour
    return rows


async def _itinerary(db, itinerary_id: int):
    db.row_factory = aiosqlite.Row
    cursor = await db.execute(
        f"""SELECT i.*, {ITINERARY_START} AS start, c.name AS cruise_name, c.start_time AS cruise_start,
                   cb.first_name AS created_name, cb.photo_path AS created_photo, cb.photo_crop AS created_crop,
                   ub.first_name AS updated_name, ub.photo_path AS updated_photo, ub.photo_crop AS updated_crop
            FROM itineraries i LEFT JOIN cruises c ON c.id = i.cruise_id
            LEFT JOIN crew_members cb ON cb.id = i.created_by
            LEFT JOIN crew_members ub ON ub.id = i.updated_by
            WHERE i.id = ?""",
        (itinerary_id,),
    )
    return await cursor.fetchone()


def _who(request: Request) -> Optional[int]:
    """La fiche équipier de la personne connectée, pour signer une création ou
    une modification d'itinéraire."""
    user = _template_user(request)
    return user.get("crew_member_id") if user else None


async def _touch_itinerary(db, itinerary_id: int, request: Request):
    """Signe la dernière modification d'un itinéraire : tout ce qui change le
    plan (nom, date, croisière, étapes) passe par ici."""
    await db.execute("UPDATE itineraries SET updated_at = ?, updated_by = ? WHERE id = ?",
                     (datetime.now(), _who(request), itinerary_id))


async def _itinerary_neighbours(db, ship_id: int, itinerary_id: int):
    """Itinéraires précédent et suivant du navire, dans l'ordre des dates de
    départ (les itinéraires sans date en dernier)."""
    cursor = await db.execute(
        f"""SELECT i.id FROM itineraries i LEFT JOIN cruises c ON c.id = i.cruise_id
            WHERE i.ship_id = ? ORDER BY {ITINERARY_START} IS NULL, {ITINERARY_START}, i.id""",
        (ship_id,),
    )
    ids = [r[0] for r in await cursor.fetchall()]
    if itinerary_id not in ids:
        return None, None
    k = ids.index(itinerary_id)
    return (ids[k - 1] if k > 0 else None), (ids[k + 1] if k + 1 < len(ids) else None)


async def _attach_itinerary(db, itinerary_id: int, cruise_id: Optional[int]):
    """Rattache l'itinéraire à la croisière (None : le détache). Une croisière
    sans date de départ prend la date prévue de l'itinéraire."""
    await db.execute("UPDATE itineraries SET cruise_id = ? WHERE id = ?", (cruise_id, itinerary_id))
    if cruise_id is not None:
        await db.execute(
            "UPDATE cruises SET start_time = (SELECT start_date FROM itineraries WHERE id = ?)"
            " WHERE id = ? AND COALESCE(start_time, '') = ''",
            (itinerary_id, cruise_id),
        )


@app.get("/cruises/itinerary", response_class=HTMLResponse)
async def itinerary_current(request: Request):
    """L'itinéraire de la croisière en cours, sinon le plus récent par date de
    départ, rattaché ou non : un projet s'ouvre d'office pendant qu'on le prépare."""
    ship_id = get_current_ship_id(request)
    async with connect() as db:
        current = await _current_cruise_id(db, ship_id)
        cursor = await db.execute(
            f"""SELECT i.id FROM itineraries i LEFT JOIN cruises c ON c.id = i.cruise_id
                WHERE i.ship_id = ?
                ORDER BY i.cruise_id IS ? DESC, {ITINERARY_START} IS NULL, {ITINERARY_START} DESC, i.id DESC
                LIMIT 1""",
            (ship_id, current),
        )
        row = await cursor.fetchone()
    if row is None:
        return templates.TemplateResponse(
            "cruises/itinerary.html",
            {"request": request, "active_section": "cruises", "itinerary": None})
    return RedirectResponse(url=f"/cruises/itinerary/{row[0]}", status_code=302)


@app.get("/cruises/itinerary/list", response_class=HTMLResponse)
async def itinerary_list(request: Request):
    """Les itinéraires du navire, du plus récent au plus ancien : date de
    départ, croisière rattachée, étapes, distance et nuits ; une croix supprime."""
    ship_id = get_current_ship_id(request)
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            f"""SELECT i.id, i.name, {ITINERARY_START} AS start, i.cruise_id, c.name AS cruise_name,
                       COUNT(s.id) AS stages, COALESCE(SUM(s.distance), 0) AS distance,
                       COALESCE(SUM(s.nights), 0) AS nights
                FROM itineraries i
                LEFT JOIN cruises c ON c.id = i.cruise_id
                LEFT JOIN itinerary_stages s ON s.itinerary_id = i.id
                WHERE i.ship_id = ?
                GROUP BY i.id
                ORDER BY start IS NULL, start DESC, i.id DESC""",
            (ship_id,),
        )
        itineraries = [dict(r) for r in await cursor.fetchall()]
    return templates.TemplateResponse(
        "cruises/itinerary_list.html",
        {"request": request, "active_section": "cruises", "itineraries": itineraries},
    )


@app.post("/cruises/itinerary/new")
async def create_itinerary(request: Request, name: Optional[str] = Form(None),
                           start_date: Optional[str] = Form(None)):
    """Un itinéraire sans croisière, à préparer."""
    async with connect() as db:
        cursor = await db.execute(
            "INSERT INTO itineraries (ship_id, name, start_date, created_at, created_by) VALUES (?, ?, ?, ?, ?)",
            (get_current_ship_id(request), (name or "").strip() or None, start_date or None, datetime.now(),
             _who(request)),
        )
        itinerary_id = cursor.lastrowid
        await db.commit()
    return RedirectResponse(url=f"/cruises/itinerary/{itinerary_id}", status_code=303)


@app.get("/cruises/itinerary/{itinerary_id}", response_class=HTMLResponse)
async def itinerary_page(request: Request, itinerary_id: int):
    async with connect() as db:
        itinerary = await _itinerary(db, itinerary_id)
        if itinerary is None:
            raise HTTPException(status_code=404, detail="Itinéraire introuvable")
        cursor = await db.execute(
            "SELECT * FROM itinerary_stages WHERE itinerary_id = ? ORDER BY position, id", (itinerary_id,))
        stages = [dict(r) for r in await cursor.fetchall()]
        cursor = await db.execute(
            """SELECT r.stage_id, r.night, r.remarks FROM itinerary_rest_remarks r
               JOIN itinerary_stages s ON s.id = r.stage_id WHERE s.itinerary_id = ?""", (itinerary_id,))
        rest_remarks = {(sid, n): txt for sid, n, txt in await cursor.fetchall()}
        prev_id, next_id = await _itinerary_neighbours(db, itinerary["ship_id"], itinerary_id)
        is_current = (itinerary["cruise_id"] is not None and
                      await _current_cruise_id(db, itinerary["ship_id"]) == itinerary["cruise_id"])
        # Croisières qu'on peut lui rattacher : celles du navire sans itinéraire.
        cursor = await db.execute(
            f"""SELECT c.id, c.name, c.start_time FROM cruises c
                WHERE c.ship_id = ? AND (c.id = ? OR NOT EXISTS
                    (SELECT 1 FROM itineraries x WHERE x.cruise_id = c.id))
                ORDER BY {CRUISE_KEY.format(a='c')} DESC, c.id DESC""",
            (itinerary["ship_id"], itinerary["cruise_id"]),
        )
        cruises = [dict(r) for r in await cursor.fetchall()]
        speed = await _cruising_speed(db, itinerary["ship_id"])
    return templates.TemplateResponse(
        "cruises/itinerary.html",
        {"request": request, "active_section": "cruises", "itinerary": dict(itinerary),
         "rows": _itinerary_rows(stages, itinerary["start"], rest_remarks), "stages": stages, "cruises": cruises,
         "total_distance": sum(s["distance"] or 0 for s in stages),
         "total_nights": sum(max(s["nights"] or 0, 0) for s in stages),
         "prev_id": prev_id, "next_id": next_id, "is_current": is_current, "cruising_speed": speed},
    )


# ── Carte d'un itinéraire ──
# Les étapes ne portent que des noms de lieux. Leur position vient, dans
# l'ordre : d'une position placée à la main (place_positions, source
# « manuel ») ; du journal de bord (la dernière ligne d'une route arrivée là,
# ou la première d'une route partie de là) ; d'une recherche OpenStreetMap
# (Nominatim), retenue une fois trouvée. Un lieu introuvable est listé sous la
# carte, à placer d'un clic.

NOMINATIM_SEARCH_URL = "https://nominatim.openstreetmap.org/search"
NOMINATIM_SEARCH_HEADERS = {"User-Agent": "NautiBook/1.0 (carnet de bord, carte des itineraires)"}
PLACE_TYPES = {"city", "town", "village", "hamlet", "suburb", "neighbourhood", "isolated_dwelling",
               "marina", "harbour", "bay", "island", "islet", "locality", "port"}


def _itinerary_places(stages: list) -> list:
    """Les lieux successifs d'un itinéraire : le départ de la première étape,
    puis chaque arrivée (un départ qui ne reprend pas l'arrivée précédente
    compte aussi)."""
    names = []
    for s in stages:
        for name in (s.get("departure"), s.get("arrival")):
            name = (name or "").strip()
            if name and (not names or _fold(names[-1]) != _fold(name)):
                names.append(name)
    return names


async def _journal_positions(db) -> dict:
    """Nom de lieu plié → (lat, lon), d'après le journal de bord : où le
    bateau était en arrivant (dernière ligne de la route) ou en partant
    (première ligne)."""
    cursor = await db.execute(
        """SELECT r.departure_location, r.destination_location,
                  (SELECT position_lat || ',' || position_lon FROM logbook_lines l
                   WHERE l.route_id = r.id AND l.position_lat IS NOT NULL ORDER BY l.timestamp LIMIT 1),
                  (SELECT position_lat || ',' || position_lon FROM logbook_lines l
                   WHERE l.route_id = r.id AND l.position_lat IS NOT NULL ORDER BY l.timestamp DESC LIMIT 1)
           FROM routes r ORDER BY r.id"""
    )
    found = {}
    for dep, dest, first, last in await cursor.fetchall():
        for name, pos in ((dep, first), (dest, last)):
            if name and pos:
                lat, lon = (float(x) for x in pos.split(","))
                found[_fold(name.strip())] = (lat, lon)
    return found


def _nominatim(name: str):
    """Recherche OpenStreetMap ; (lat, lon), None si introuvable. Lève une
    exception sans réseau. « Komiza/Vis », « Cala Tonda (Tremiti) » : le
    nom entier d'abord, puis sa première partie."""
    tries = [name]
    short = re.split(r"[/(,]", name)[0].strip()
    if short and short != name:
        tries.append(short)
    for i, q in enumerate(tries):
        if i:
            time.sleep(1)   # règle d'usage de Nominatim : une requête par seconde
        r = requests.get(NOMINATIM_SEARCH_URL, params={"q": q, "format": "jsonv2", "limit": 5},
                         headers=NOMINATIM_SEARCH_HEADERS, timeout=6)
        r.raise_for_status()
        hits = r.json()
        if hits:
            # Une ville, un port ou une marina plutôt qu'une province : pour
            # « Ravenna », la province tombait à 20 km dans les terres.
            near = [h for h in hits if h.get("addresstype") in PLACE_TYPES or h.get("type") in PLACE_TYPES]
            best = (near or hits)[0]
            return float(best["lat"]), float(best["lon"])
    return None


@app.get("/api/itinerary/{itinerary_id}/map-data")
async def itinerary_map_data(itinerary_id: int):
    async with connect() as db:
        cursor = await db.execute(
            "SELECT departure, arrival FROM itinerary_stages WHERE itinerary_id = ? ORDER BY position, id",
            (itinerary_id,))
        stages = [{"departure": d, "arrival": a} for d, a in await cursor.fetchall()]
        names = _itinerary_places(stages)
        cursor = await db.execute("SELECT name_key, lat, lon, source FROM place_positions")
        cache = {k: (lat, lon, src) for k, lat, lon, src in await cursor.fetchall()}
        journal = await _journal_positions(db)
        points, missing, searched = [], [], False
        for name in names:
            key = _fold(name)
            hit = cache.get(key)
            if hit and hit[2] == "manuel":
                pos, source = hit[:2], "manuel"
            elif key in journal:
                pos, source = journal[key], "journal"
            elif hit and hit[2] == "osm":
                pos, source = hit[:2], "osm"
            elif hit and hit[2] == "introuvable":
                pos, source = None, None
            else:
                try:
                    if searched:
                        await asyncio.sleep(1)
                    searched = True
                    pos = await asyncio.to_thread(_nominatim, name)
                except Exception as exc:   # pas de réseau : on réessaiera plus tard
                    print(f"Carte d'itinéraire : recherche de « {name} » impossible ({exc})")
                    pos, source = None, None
                else:
                    source = "osm" if pos else "introuvable"
                    await db.execute(
                        "INSERT OR REPLACE INTO place_positions (name_key, name, lat, lon, source, updated_at)"
                        " VALUES (?, ?, ?, ?, ?, ?)",
                        (key, name, pos[0] if pos else None, pos[1] if pos else None, source, datetime.now()))
                    await db.commit()
                    if not pos:
                        source = None
            if pos and pos[0] is not None:
                points.append({"name": name, "lat": pos[0], "lon": pos[1], "source": source})
            else:
                missing.append(name)
    return {"points": points, "missing": missing}


@app.post("/cruises/itinerary/{itinerary_id}/place")
async def place_itinerary_point(itinerary_id: int, name: str = Form(...),
                                lat: float = Form(...), lon: float = Form(...)):
    """Position d'un lieu placée (ou déplacée) à la main sur la carte de
    l'itinéraire ; elle l'emporte ensuite sur toute autre source."""
    async with connect() as db:
        await db.execute(
            "INSERT OR REPLACE INTO place_positions (name_key, name, lat, lon, source, updated_at)"
            " VALUES (?, ?, ?, ?, 'manuel', ?)",
            (_fold(name.strip()), name.strip(), lat, lon, datetime.now()))
        await db.commit()
    return RedirectResponse(url=f"/cruises/itinerary/{itinerary_id}#carte", status_code=303)


@app.post("/cruises/itinerary/{itinerary_id}/field/{field}")
async def update_itinerary_field(request: Request, itinerary_id: int, field: str,
                                 value: Optional[str] = Form(None)):
    if field not in ITINERARY_FIELDS:
        raise HTTPException(status_code=404, detail="Field not editable")
    async with connect() as db:
        await db.execute(f"UPDATE itineraries SET {field} = ? WHERE id = ?",
                         ((value or "").strip() or None, itinerary_id))
        await _touch_itinerary(db, itinerary_id, request)
        await db.commit()
    return RedirectResponse(url=f"/cruises/itinerary/{itinerary_id}", status_code=303)


@app.post("/cruises/itinerary/{itinerary_id}/attach")
async def attach_itinerary(request: Request, itinerary_id: int, cruise_id: Optional[str] = Form(None)):
    """Rattache à une croisière, ou détache (choix vide). Une croisière n'a
    qu'un itinéraire : l'index unique sur cruise_id le garantit."""
    target = int(cruise_id) if cruise_id else None
    async with connect() as db:
        if target is not None:
            cursor = await db.execute("SELECT 1 FROM itineraries WHERE cruise_id = ? AND id != ?",
                                      (target, itinerary_id))
            if await cursor.fetchone():
                return RedirectResponse(url=f"/cruises/itinerary/{itinerary_id}", status_code=303)
        await _attach_itinerary(db, itinerary_id, target)
        await _touch_itinerary(db, itinerary_id, request)
        await db.commit()
    return RedirectResponse(url=f"/cruises/itinerary/{itinerary_id}", status_code=303)


@app.post("/cruises/itinerary/{itinerary_id}/duplicate")
async def duplicate_itinerary(request: Request, itinerary_id: int):
    """Copie de l'itinéraire et de ses étapes, nommée « … - copie » : un
    projet (sans croisière), qui part à la même date (celle de la croisière
    si l'original y est rattaché)."""
    async with connect() as db:
        itinerary = await _itinerary(db, itinerary_id)
        if itinerary is None:
            raise HTTPException(status_code=404, detail="Itinéraire introuvable")
        cursor = await db.execute(
            "INSERT INTO itineraries (ship_id, name, start_date, created_at, created_by) VALUES (?, ?, ?, ?, ?)",
            (itinerary["ship_id"], f"{itinerary['name'] or 'Itinéraire sans nom'} - copie",
             itinerary["start"], datetime.now(), _who(request)),
        )
        copy_id = cursor.lastrowid
        # Étape par étape, pour reporter aussi les remarques des nuits
        # supplémentaires sur la copie de chacune.
        cursor = await db.execute(
            "SELECT * FROM itinerary_stages WHERE itinerary_id = ? ORDER BY position, id", (itinerary_id,))
        for st in await cursor.fetchall():
            new = await db.execute(
                """INSERT INTO itinerary_stages (itinerary_id, position, departure, distance, arrival, nights,
                                                 type, remarks, status, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (copy_id, st["position"], st["departure"], st["distance"], st["arrival"], st["nights"],
                 st["type"], st["remarks"], st["status"], datetime.now()))
            await db.execute(
                """INSERT INTO itinerary_rest_remarks (stage_id, night, remarks)
                   SELECT ?, night, remarks FROM itinerary_rest_remarks WHERE stage_id = ?""",
                (new.lastrowid, st["id"]))
        await db.commit()
    return RedirectResponse(url=f"/cruises/itinerary/{copy_id}", status_code=303)


@app.post("/cruises/itinerary/{itinerary_id}/remove")
async def remove_itinerary(itinerary_id: int):
    """Supprime l'itinéraire et ses étapes (la croisière rattachée reste) —
    la croix de la liste des itinéraires.
    « remove » et non « delete » : planifier est l'affaire des Capitaines."""
    async with connect() as db:
        await db.execute("DELETE FROM itineraries WHERE id = ?", (itinerary_id,))
        await db.commit()
    return RedirectResponse(url="/cruises/itinerary/list", status_code=303)


@app.post("/cruises/itinerary/{itinerary_id}/stage/new")
async def create_itinerary_stage(request: Request, itinerary_id: int):
    """Une étape de plus, au bout : elle part de l'arrivée de la précédente
    (à défaut, du port de départ de la croisière rattachée), pour une nuit."""
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            f"""SELECT i.id, {CRUISE_FROM} AS from_location FROM itineraries i
                LEFT JOIN cruises c ON c.id = i.cruise_id WHERE i.id = ?""", (itinerary_id,))
        itinerary = await cursor.fetchone()
        if itinerary is None:
            raise HTTPException(status_code=404, detail="Itinéraire introuvable")
        cursor = await db.execute(
            "SELECT arrival, position FROM itinerary_stages WHERE itinerary_id = ?"
            " ORDER BY position DESC, id DESC LIMIT 1", (itinerary_id,))
        last = await cursor.fetchone()
        departure = last["arrival"] if last else itinerary["from_location"]
        cursor = await db.execute(
            "INSERT INTO itinerary_stages (itinerary_id, position, departure, nights, created_at)"
            " VALUES (?, ?, ?, 1, ?)",
            (itinerary_id, (last["position"] + 1) if last else 0, departure, datetime.now()),
        )
        stage_id = cursor.lastrowid
        await _touch_itinerary(db, itinerary_id, request)
        await db.commit()
    # ?saisir= : la page s'ouvre sur l'arrivée de la nouvelle étape, prête à
    # être tapée (script en bas de itinerary.html), et non sur une ancre.
    return RedirectResponse(url=f"/cruises/itinerary/{itinerary_id}?saisir={stage_id}", status_code=303)


@app.post("/cruises/itinerary/stage/{stage_id}/rest/{night}/remarks")
async def update_rest_remarks(request: Request, stage_id: int, night: int, value: Optional[str] = Form(None)):
    """Remarques d'une nuit supplémentaire (ligne grise) ; vidées, la ligne
    n'en a plus."""
    value = (value or "").strip() or None
    async with connect() as db:
        cursor = await db.execute("SELECT itinerary_id FROM itinerary_stages WHERE id = ?", (stage_id,))
        row = await cursor.fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Étape introuvable")
        if value:
            await db.execute(
                "INSERT OR REPLACE INTO itinerary_rest_remarks (stage_id, night, remarks) VALUES (?, ?, ?)",
                (stage_id, night, value))
        else:
            await db.execute("DELETE FROM itinerary_rest_remarks WHERE stage_id = ? AND night = ?",
                             (stage_id, night))
        await _touch_itinerary(db, row[0], request)
        await db.commit()
    return RedirectResponse(url=f"/cruises/itinerary/{row[0]}", status_code=303)


@app.post("/cruises/itinerary/stage/{stage_id}/field/{field}")
async def update_itinerary_stage(request: Request, stage_id: int, field: str, value: Optional[str] = Form(None)):
    """Modification sur place d'une case ; STAGE_FIELDS tient le nom de
    colonne hors de l'URL. Changer une arrivée la reporte au départ de l'étape
    suivante tant que celui-ci reprenait l'ancienne arrivée (ou était vide)."""
    kind = STAGE_FIELDS.get(field)
    if kind is None:
        raise HTTPException(status_code=404, detail="Field not editable")
    value = (value or "").strip() or None
    try:
        if kind == "number" and value is not None:
            value = _import_amount(value)
        elif kind == "int":
            value = max(int(value or 0), 0)
    except ValueError:
        value = 1 if kind == "int" else None
    if field == "status" and value not in ITINERARY_STATUSES:
        value = None
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("SELECT * FROM itinerary_stages WHERE id = ?", (stage_id,))
        stage = await cursor.fetchone()
        if stage is None:
            raise HTTPException(status_code=404, detail="Étape introuvable")
        await db.execute(f"UPDATE itinerary_stages SET {field} = ? WHERE id = ?", (value, stage_id))
        if field == "arrival":
            await db.execute(
                "UPDATE itinerary_stages SET departure = ? WHERE id = ("
                "  SELECT id FROM itinerary_stages WHERE itinerary_id = ? AND (position, id) > (?, ?)"
                "  ORDER BY position, id LIMIT 1)"
                " AND (departure IS NULL OR departure = ?)",
                (value, stage["itinerary_id"], stage["position"], stage_id, stage["arrival"]),
            )
        await _touch_itinerary(db, stage["itinerary_id"], request)
        await db.commit()
    return RedirectResponse(url=f"/cruises/itinerary/{stage['itinerary_id']}", status_code=303)


@app.post("/cruises/itinerary/stage/{stage_id}/remove")
async def remove_itinerary_stage(request: Request, stage_id: int):
    """Retire une étape ; les suivantes remontent d'autant de jours."""
    async with connect() as db:
        cursor = await db.execute("SELECT itinerary_id FROM itinerary_stages WHERE id = ?", (stage_id,))
        row = await cursor.fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Étape introuvable")
        await db.execute("DELETE FROM itinerary_stages WHERE id = ?", (stage_id,))
        await _touch_itinerary(db, row[0], request)
        await db.commit()
    return RedirectResponse(url=f"/cruises/itinerary/{row[0]}", status_code=303)


@app.get("/cruises", response_class=HTMLResponse)
async def cruises_index(request: Request):
    return RedirectResponse(url="/cruises/current", status_code=302)


# La dernière croisière consultée, quand ce n'est pas la croisière en cours :
# le menu Croisières y ramène d'un clic (« Croisière en cours », puis elle).
# Gardée par appareil dans un cookie — navire, id et nom, le nom pour afficher
# le menu sans requête — et oubliée dès qu'on ouvre la croisière en cours.
LAST_CRUISE_COOKIE = "last_cruise"


def _remember_cruise(response, cruise, is_current: bool):
    if is_current:
        response.delete_cookie(LAST_CRUISE_COOKIE)
    else:
        valeur = json.dumps({"ship": cruise["ship_id"], "id": cruise["id"], "name": cruise["name"] or ""})
        response.set_cookie(LAST_CRUISE_COOKIE, quote(valeur), max_age=365 * 24 * 3600, httponly=True)
    return response


def _last_cruise(request: Request) -> Optional[dict]:
    """La dernière croisière consultée, si elle est du navire courant."""
    try:
        valeur = json.loads(unquote(request.cookies.get(LAST_CRUISE_COOKIE, "")))
    except ValueError:
        return None
    if not isinstance(valeur, dict) or valeur.get("ship") != get_current_ship_id(request):
        return None
    return valeur


templates.env.globals["derniere_croisiere"] = _last_cruise


def _escales_url(cruise_id=None) -> str:
    """Le lien « Escales » du menu : filtré sur la croisière de la page
    (croisière, route, escale — base.html la trouve), sinon sans filtre, la
    page prenant alors la croisière en cours (all_stopovers)."""
    return f"/cruises/stopovers?croisiere={cruise_id}" if cruise_id else "/cruises/stopovers"


templates.env.globals["escales_url"] = _escales_url


@app.get("/cruises/current", response_class=HTMLResponse)
async def current_cruise(request: Request):
    ship_id = get_current_ship_id(request)
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            f"SELECT c.*, {CRUISE_NUMBER} AS number,"
            f" {CRUISE_FROM} AS from_location, {CRUISE_TO} AS to_location"
            " FROM cruises c WHERE c.id = ?",
            (await _current_cruise_id(db, ship_id),),
        )
        cruise = await cursor.fetchone()
        if cruise is None:
            return templates.TemplateResponse(
                "cruises/detail.html",
                {"request": request, "active_section": "cruises",
                 "cruise": None, "routes": [],
                 "prev_cruise_id": None, "next_cruise_id": None},
            )
        cruise_id = cruise["id"]
        cursor = await db.execute(
            f"""SELECT r.*, {ROUTE_NUMBER} AS number,
                      (SELECT COUNT(*) FROM logbook_lines l WHERE l.route_id = r.id) AS line_count
               FROM routes r WHERE r.cruise_id = ?
               ORDER BY r.id ASC""",
            (cruise_id,),
        )
        routes = await cursor.fetchall()
        prev_cruise_id, next_cruise_id = await _cruise_neighbours(db, ship_id, cruise_id)
        cursor = await db.execute(
            """SELECT s.* FROM stopovers s
               JOIN routes r ON s.route_id = r.id
               WHERE r.cruise_id = ?
               ORDER BY COALESCE(s.arrival_date, '') ASC""",
            (cruise_id,),
        )
        stopovers = await cursor.fetchall()
        aboard, available_crew = await _cruise_crew(db, cruise_id)
        recap = await _cruise_recap(db, cruise)
        cruise_documents = await _cruise_documents(db, cruise_id)
        cursor = await db.execute("SELECT id FROM itineraries WHERE cruise_id = ?", (cruise_id,))
        itinerary_row = await cursor.fetchone()
        # Le nom du PDF bilingue, pour data-pdf-nom (le même que la route).
        cursor = await db.execute("SELECT name FROM ship_info WHERE id = ?", (cruise["ship_id"],))
        nom_navire = ((await cursor.fetchone()) or [None])[0]
        nom_logbook = _nom_logbook(nom_navire)
        lieu_signature = await _lieu_signature(db, cruise_id)
        next_start = await _next_start(db, cruise)
    response = templates.TemplateResponse(
        "cruises/detail.html",
        {
            "request": request,
            "active_section": "cruises",
            "is_current": True,
            "next_start": next_start,
            "cruise": dict(cruise),
            "routes": [dict(r) for r in routes],
            "stopovers": [dict(s) for s in stopovers],
            "aboard": aboard,
            "available_crew": available_crew,
            "cruise_documents": cruise_documents,
            "doc_max_bytes": DOC_MAX_BYTES,
            "today": date.today().isoformat(),
            "soon": (date.today() + timedelta(days=DOC_EXPIRY_WARNING_DAYS)).isoformat(),
            "prev_cruise_id": prev_cruise_id,
            "next_cruise_id": next_cruise_id,
            "recap": recap,
            "itinerary_id": itinerary_row[0] if itinerary_row else None,
            "nom_logbook": nom_logbook,
            "nom_crew_list": _nom_crew_list(nom_navire),
            "lieu_signature": lieu_signature,
        },
    )
    return _remember_cruise(response, cruise, True)


# ── Import d'une croisière FileMaker ──
# La page « Importer croisière (csv) », au pied de la liste des croisières :
# les trois exports FileMaker d'une croisière, un nom, et import_filemaker
# fait le reste, sur le navire courant. Déclarée avant /cruises/{cruise_id}.

async def _cruise_import_page(request, **context):
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        ship = await _fetch_ship(db, get_current_ship_id(request))
    return templates.TemplateResponse("cruises/import.html", {
        "request": request, "active_section": "cruises", "current_ship": dict(ship) if ship else None,
        "colonnes": import_filemaker.COLONNES, **context})


@app.get("/cruises/import", response_class=HTMLResponse)
async def cruise_import_form(request: Request):
    return await _cruise_import_page(request)


@app.post("/cruises/import", response_class=HTMLResponse)
async def cruise_import(request: Request, nom: Optional[str] = Form(None),
                        fichiers: List[UploadFile] = File(default=[])):
    """Importe d'un coup : rien à confirmer après coup, l'import étant une
    seule transaction qui refuse une croisière déjà présente. Le compte rendu
    dit ce qui est entré et ce qui a été corrigé en route."""
    lus = {}
    try:
        for f in fichiers:
            if not (f and f.filename):
                continue
            data = await f.read(IMPORT_MAX_BYTES + 1)
            if len(data) > IMPORT_MAX_BYTES:
                raise import_filemaker.ImportErreur(f"« {f.filename} » est trop volumineux.")
            try:
                contenu = data.decode("utf-8")
            except UnicodeDecodeError:
                raise import_filemaker.ImportErreur(
                    f"« {f.filename} » n'est pas en Unicode (UTF-8) : refaites l'export en choisissant ce jeu de caractères.")
            lus[f.filename] = import_filemaker.lire_texte(contenu)
        if not lus:
            raise import_filemaker.ImportErreur("Choisissez les trois fichiers exportés de FileMaker.")
        exports = import_filemaker.reconnaitre(lus)
        # Toutes les croisières d'un coup : chacune importée à part, nommée
        # d'après ses lieux et son année, celles déjà présentes sautées.
        if len(import_filemaker.decouper(exports)) > 1:
            serie = await asyncio.to_thread(import_filemaker.importer_serie, DATABASE_URL,
                                            get_current_ship_id(request), exports)
            return await _cruise_import_page(request, serie=serie)
        nom = (nom or "").strip() or import_filemaker.nom_auto(exports["croisière"][0])
        resultat = await asyncio.to_thread(import_filemaker.importer, DATABASE_URL, nom,
                                           get_current_ship_id(request), exports)
    except import_filemaker.ImportErreur as e:
        return await _cruise_import_page(request, erreur=str(e), nom=nom)
    return await _cruise_import_page(request, resultat=resultat)


# ── Import des traces GPX d'une croisière (temporaire) ──
# Voir import_gpx : en attendant l'enregistrement automatique de la trace. Les
# fichiers envoyés (un ou plusieurs) attendent dans GPX_TMP/<jeton>/ entre
# l'écran de vérification et la confirmation — trop gros pour faire
# l'aller-retour dans un champ caché.
GPX_TMP = Path(tempfile.gettempdir()) / "nautibook-gpx"
GPX_MAX_BYTES = 50 * 1024 * 1024   # par fichier ; 2022.gpx, une saison : 3,5 Mo
GPX_TOKEN_RE = re.compile(r"^[0-9a-f]{32}$")


async def _gpx_routes(db, cruise_id: int) -> list:
    """Les routes de la croisière, avec le nombre de points de trace qu'elles
    ont déjà (l'import les remplace)."""
    cursor = await db.execute(
        f"""SELECT r.id, r.start_time, r.departure_location, r.destination_location,
                   {ROUTE_NUMBER} AS number,
                   (SELECT COUNT(*) FROM track_points t WHERE t.route_id = r.id) AS track_count
            FROM routes r WHERE r.cruise_id = ? ORDER BY r.id""",
        (cruise_id,),
    )
    return [dict(r) for r in await cursor.fetchall()]


async def _gpx_page(request, cruise_id: int, **context):
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("SELECT * FROM cruises WHERE id = ?", (cruise_id,))
        cruise = await cursor.fetchone()
        if cruise is None:
            raise HTTPException(status_code=404, detail="Cruise not found")
        routes = await _gpx_routes(db, cruise_id)
        ship = await _fetch_ship(db, cruise["ship_id"])
    return templates.TemplateResponse("cruises/gpx.html", {
        "request": request, "active_section": "cruises", "current_ship": dict(ship) if ship else None,
        "cruise": dict(cruise), "routes": routes, **context})


@app.get("/cruises/{cruise_id}/gpx/new", response_class=HTMLResponse)
async def cruise_gpx_form(request: Request, cruise_id: int):
    return await _gpx_page(request, cruise_id)


@app.post("/cruises/{cruise_id}/gpx/new", response_class=HTMLResponse)
async def cruise_gpx_check(request: Request, cruise_id: int,
                           fichiers: List[UploadFile] = File(default=[])):
    """Lit les fichiers et montre l'écran de vérification : rien n'est écrit."""
    lus = []
    for f in fichiers:
        if not (f and f.filename):
            continue
        data = await f.read(GPX_MAX_BYTES + 1)
        if len(data) > GPX_MAX_BYTES:
            return await _gpx_page(request, cruise_id, erreur=f"« {f.filename} » est trop volumineux.")
        lus.append((f.filename, data))
    if not lus:
        return await _gpx_page(request, cruise_id, erreur="Choisissez un ou plusieurs fichiers GPX.")
    try:
        traces = await asyncio.to_thread(import_gpx.lire, lus)
    except import_gpx.GpxErreur as e:
        return await _gpx_page(request, cruise_id, erreur=str(e))
    GPX_TMP.mkdir(exist_ok=True)
    # Les fichiers d'un aperçu jamais confirmé, au-delà d'un jour.
    for vieux in GPX_TMP.iterdir():
        if vieux.is_dir() and time.time() - vieux.stat().st_mtime > 86400:
            _gpx_effacer(vieux)
    jeton = secrets.token_hex(16)
    dossier = GPX_TMP / jeton
    dossier.mkdir()
    # Numérotés pour garder l'ordre (les indices des traces en dépendent), le
    # nom d'origine ensuite pour les messages.
    for i, (nom, data) in enumerate(lus):
        await asyncio.to_thread((dossier / f"{i:03d}_{Path(nom).name}").write_bytes, data)
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        routes = await _gpx_routes(db, cruise_id)
    for t in traces:
        t["route_id"] = None if t["doublon_de"] is not None else import_gpx.proposer(t, routes)
        t["nb"] = len(t.pop("points"))
    return await _gpx_page(request, cruise_id, traces=traces, jeton=jeton, nb_fichiers=len(lus))


def _gpx_effacer(dossier: Path):
    for f in dossier.iterdir():
        f.unlink(missing_ok=True)
    dossier.rmdir()


@app.post("/cruises/{cruise_id}/gpx/confirm", response_class=HTMLResponse)
async def cruise_gpx_confirm(request: Request, cruise_id: int):
    """Écrit les traces choisies : pour chaque route concernée, sa trace est
    remplacée — un second import des mêmes fichiers ne double rien."""
    form = await request.form()
    jeton = form.get("jeton") or ""
    dossier = GPX_TMP / jeton
    if not GPX_TOKEN_RE.match(jeton) or not dossier.is_dir():
        return await _gpx_page(request, cruise_id, erreur="Les fichiers ne sont plus disponibles : envoyez-les de nouveau.")
    lus = [(f.name.split("_", 1)[1], f.read_bytes()) for f in sorted(dossier.iterdir())]
    traces = await asyncio.to_thread(import_gpx.lire, lus)
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        routes = {r["id"]: r for r in await _gpx_routes(db, cruise_id)}
        par_route = {}
        for i, t in enumerate(traces):
            try:
                route_id = int(form.get(f"route_{i}") or 0)
            except ValueError:
                continue
            if route_id in routes:
                par_route.setdefault(route_id, []).append(t)
        points = 0
        for route_id, liste in par_route.items():
            await db.execute("DELETE FROM track_points WHERE route_id = ?", (route_id,))
            # Deux traces pour une même route : la plus ancienne d'abord. Une
            # trace dont les heures tiennent dans celles d'une autre (un
            # enregistrement arrêté en route, puis celui de toute la
            # navigation) est écartée : tracée à la suite, elle revenait au
            # port de départ par une ligne droite (Split-Sibenik, 2026).
            liste.sort(key=lambda t: (t["debut"] or "", -len(t["points"])))
            gardees = []
            for t in liste:
                if t["debut"] and t["fin"] and any(
                        g["debut"] and g["fin"] and g["debut"] <= t["debut"] and t["fin"] <= g["fin"]
                        for g in gardees):
                    continue
                gardees.append(t)
            liste = gardees
            defaut = routes[route_id]["start_time"] or datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
            for t in liste:
                lignes = import_gpx.simplifier(import_gpx.remplir_heures(t["points"], defaut))
                await db.executemany(
                    "INSERT INTO track_points (route_id, timestamp, lat, lon) VALUES (?, ?, ?, ?)",
                    [(route_id, *p) for p in lignes],
                )
                points += len(lignes)
        await db.commit()
    _gpx_effacer(dossier)
    return await _gpx_page(request, cruise_id, resultat={"routes": len(par_route), "points": points})


@app.get("/cruises/list", response_class=HTMLResponse)
async def cruise_list(request: Request, ordre: Optional[str] = None):
    """?ordre=desc (la plus récente en tête, par défaut) ou asc : choisi par les
    flèches de la barre, et gardé pour l'appareil dans le cookie cruise_order."""
    ship_id = get_current_ship_id(request)
    if ordre not in ("asc", "desc"):
        ordre = request.cookies.get("cruise_order")
    ordre = "asc" if ordre == "asc" else "desc"
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            f"""SELECT c.*, {CRUISE_NUMBER} AS number,
                       {CRUISE_FROM} AS from_location,
                       {CRUISE_TO} AS to_location,
                       CAST(julianday(c.end_time) - julianday(c.start_time)
                            AS INTEGER) AS duration_days,
                       -- Loch au départ et à l'arrivée. Les colonnes
                       -- cruises.loch_start / loch_end existent mais aucun
                       -- écran ne les remplit : à défaut, on lit le loch des
                       -- lignes de journal de la croisière. Un loch ne recule
                       -- pas, donc MIN et MAX sont bien le premier et le
                       -- dernier relevé, et une ligne saisie hors ordre
                       -- chronologique ne fausse rien.
                       COALESCE(c.loch_start, {LOCH_FIRST}) AS loch_from,
                       COALESCE(c.loch_end, {LOCH_LAST}) AS loch_to,
                       -- Distance = ce que le loch a compté. Arrondi parce que
                       -- la soustraction de deux flottants sort
                       -- 12.299999999999955 pour 512.3 - 500.0.
                       ROUND(COALESCE(c.loch_end, {LOCH_LAST})
                             - COALESCE(c.loch_start, {LOCH_FIRST}), 1) AS distance
                FROM cruises c WHERE c.ship_id = ?
                -- La plus récente en tête, ou la plus ancienne (ordre) ; les
                -- numéros (001 = la plus ancienne) restent ceux de CRUISE_NUMBER.
                ORDER BY COALESCE(c.start_time, c.created_at) {"ASC" if ordre == "asc" else "DESC"},
                         c.id {"ASC" if ordre == "asc" else "DESC"}""",
            (ship_id,),
        )
        cruises = await cursor.fetchall()
        current_id = await _current_cruise_id(db, ship_id)
    response = templates.TemplateResponse(
        "cruises/list.html",
        {
            "request": request,
            "active_section": "cruises",
            "cruises": [dict(c) for c in cruises],
            "current_cruise_id": current_id,
            "ordre": ordre,
        },
    )
    response.set_cookie("cruise_order", ordre, max_age=365 * 24 * 3600, httponly=True)
    return response


@app.get("/cruises/stopovers", response_class=HTMLResponse)
async def all_stopovers(request: Request, ordre: Optional[str] = None, croisiere: Optional[str] = None):
    """?ordre=desc : les plus récentes d'abord (croisières, puis escales dans
    chacune) ; ?ordre=asc l'inverse. Le choix est gardé dans un cookie, pour
    que le retour depuis une escale (lien « Escales ») retrouve le même ordre.

    ?croisiere=<id> : les escales de cette croisière seulement — le lien
    « Escales » du menu la porte depuis une croisière, une de ses routes ou
    une de ses escales (escales_url) ; ?croisiere=tout : toutes. Sans rien :
    la croisière en cours, toutes s'il n'y en a pas. Le menu déroulant de la
    page passe de l'une à l'autre ; rien n'est mémorisé (05/12/2026)."""
    if ordre not in ("asc", "desc"):
        ordre = request.cookies.get("escales_ordre")
    descendant = ordre == "desc"
    ship_id = get_current_ship_id(request)
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            # Le menu : la plus récente en tête, comme la liste des croisières.
            "SELECT id, name FROM cruises c WHERE ship_id = ?"
            " ORDER BY COALESCE(c.start_time, c.created_at) DESC, c.id DESC",
            (ship_id,))
        cruises = [dict(c) for c in await cursor.fetchall()]
        current_id = await _current_cruise_id(db, ship_id)
        if croisiere == "tout":
            filtre = None
        elif croisiere and croisiere.isdigit() and int(croisiere) in {c["id"] for c in cruises}:
            filtre = int(croisiere)
        else:
            filtre = current_id
        cursor = await db.execute(
            f"""SELECT s.*,
                      CAST(
                          CASE WHEN s.arrival_date IS NOT NULL AND s.departure_date IS NOT NULL
                          THEN julianday(s.departure_date) - julianday(s.arrival_date)
                          ELSE NULL END AS INTEGER
                      ) AS nights,
                      r.departure_location, r.destination_location,
                      {ROUTE_NUMBER} AS route_number,
                      c.name AS cruise_name, c.id AS cruise_id,
                      c.start_time AS cruise_start, c.end_time AS cruise_end,
                      {CRUISE_NUMBER} AS cruise_number,
                      (SELECT path FROM stopover_documents d WHERE d.stopover_id = s.id
                       ORDER BY d.id LIMIT 1) AS first_doc,
                      (SELECT COUNT(*) FROM stopover_documents d WHERE d.stopover_id = s.id) AS doc_count
               FROM stopovers s
               JOIN routes r ON s.route_id = r.id
               JOIN cruises c ON r.cruise_id = c.id
               WHERE c.ship_id = ? AND (? IS NULL OR c.id = ?)
               -- Par croisière, dans l'ordre de leurs départs (comme la liste
               -- des croisières), puis chronologique dans chacune. COALESCE
               -- plutôt que arrival_date seul : une date NULL trie avant tout
               -- en SQLite ; les escales sans date ferment leur croisière.
               ORDER BY {CRUISE_ORDER}, COALESCE(s.arrival_date, '9999') ASC, s.id ASC""",
            (ship_id, filtre, filtre),
        )
        stopovers = [dict(s) for s in await cursor.fetchall()]
    # Regroupées par croisière, pour ne la nommer qu'une fois, avec le total
    # de ses escales.
    groups = []
    for s in stopovers:
        if not groups or groups[-1]["cruise_id"] != s["cruise_id"]:
            groups.append({"cruise_id": s["cruise_id"], "name": s["cruise_name"],
                           "start": s["cruise_start"], "end": s["cruise_end"], "stopovers": [], "total": 0})
        groups[-1]["stopovers"].append(s)
        groups[-1]["total"] += s["cost"] or 0
    if descendant:
        groups.reverse()
        for g in groups:
            g["stopovers"].reverse()
    response = templates.TemplateResponse(
        "cruises/stopovers.html",
        {
            "request": request,
            "active_section": "cruises",
            "groups": groups,
            "total": sum(g["total"] for g in groups),
            "descendant": descendant,
            "cruises": cruises,
            "current_cruise_id": current_id,
            "filtre": filtre,
        },
    )
    response.set_cookie("escales_ordre", "desc" if descendant else "asc",
                        max_age=10 * 365 * 24 * 3600, samesite="lax")
    return response


@app.get("/cruises/new", response_class=HTMLResponse)
async def new_cruise_form(request: Request, itinerary: Optional[int] = None):
    """?itinerary=<id> : « Créer la croisière » depuis un itinéraire — le
    formulaire reprend son nom, sa date prévue, le départ de sa première étape
    et l'arrivée de sa dernière ; la croisière créée s'y rattache."""
    plan = None
    if itinerary is not None:
        async with connect() as db:
            db.row_factory = aiosqlite.Row
            cursor = await db.execute(
                "SELECT id, name, start_date FROM itineraries WHERE id = ? AND cruise_id IS NULL", (itinerary,))
            row = await cursor.fetchone()
            if row:
                plan = dict(row)
                cursor = await db.execute(
                    "SELECT departure, arrival FROM itinerary_stages WHERE itinerary_id = ?"
                    " ORDER BY position, id", (itinerary,))
                stages = await cursor.fetchall()
                plan["departure"] = stages[0]["departure"] if stages else None
                plan["destination"] = stages[-1]["arrival"] if stages else None
    return templates.TemplateResponse(
        "cruises/new.html",
        {"request": request, "active_section": "cruises", "plan": plan},
    )


@app.get("/cruises/{cruise_id}", response_class=HTMLResponse)
async def cruise_detail(request: Request, cruise_id: int, nouvelle: int = 0):
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            f"SELECT c.*, {CRUISE_NUMBER} AS number,"
            f" {CRUISE_FROM} AS from_location, {CRUISE_TO} AS to_location"
            " FROM cruises c WHERE c.id = ?",
            (cruise_id,),
        )
        cruise = await cursor.fetchone()
        if cruise is None:
            raise HTTPException(status_code=404, detail="Cruise not found")
        # Navigate within this cruise's own ship, so a direct link stays coherent
        # even when another ship is selected.
        ship_id = cruise["ship_id"]
        cursor = await db.execute(
            f"""SELECT r.*, {ROUTE_NUMBER} AS number,
                      (SELECT COUNT(*) FROM logbook_lines l WHERE l.route_id = r.id) AS line_count
               FROM routes r
               WHERE r.cruise_id = ?
               ORDER BY r.id ASC""",
            (cruise_id,),
        )
        routes = await cursor.fetchall()
        prev_cruise_id, next_cruise_id = await _cruise_neighbours(db, ship_id, cruise_id)
        cursor = await db.execute(
            """SELECT s.* FROM stopovers s
               JOIN routes r ON s.route_id = r.id
               WHERE r.cruise_id = ?
               ORDER BY COALESCE(s.arrival_date, '') ASC""",
            (cruise_id,),
        )
        stopovers = await cursor.fetchall()
        # Arriver ici par un lien direct ou par les flèches n'enlève rien au
        # fait que ce soit la croisière en cours : la mention doit s'afficher
        # comme sur /cruises/current.
        is_current = await _current_cruise_id(db, ship_id) == cruise_id
        next_start = await _next_start(db, cruise) if is_current else None
        aboard, available_crew = await _cruise_crew(db, cruise_id)
        recap = await _cruise_recap(db, cruise)
        cruise_documents = await _cruise_documents(db, cruise_id)
        cursor = await db.execute("SELECT id FROM itineraries WHERE cruise_id = ?", (cruise_id,))
        itinerary_row = await cursor.fetchone()
        # Le nom du PDF bilingue, pour data-pdf-nom (le même que la route).
        cursor = await db.execute("SELECT name FROM ship_info WHERE id = ?", (cruise["ship_id"],))
        nom_navire = ((await cursor.fetchone()) or [None])[0]
        nom_logbook = _nom_logbook(nom_navire)
        lieu_signature = await _lieu_signature(db, cruise_id)
    response = templates.TemplateResponse(
        "cruises/detail.html",
        {
            "request": request,
            "active_section": "cruises",
            "is_current": is_current,
            "next_start": next_start,
            "nouvelle": bool(nouvelle),
            "erreur": request.query_params.get("erreur"),
            "cruise": dict(cruise),
            "routes": [dict(r) for r in routes],
            "stopovers": [dict(s) for s in stopovers],
            "aboard": aboard,
            "available_crew": available_crew,
            "cruise_documents": cruise_documents,
            "doc_max_bytes": DOC_MAX_BYTES,
            "today": date.today().isoformat(),
            "soon": (date.today() + timedelta(days=DOC_EXPIRY_WARNING_DAYS)).isoformat(),
            "prev_cruise_id": prev_cruise_id,
            "next_cruise_id": next_cruise_id,
            "recap": recap,
            "itinerary_id": itinerary_row[0] if itinerary_row else None,
            "nom_logbook": nom_logbook,
            "nom_crew_list": _nom_crew_list(nom_navire),
            "lieu_signature": lieu_signature,
        },
    )
    return _remember_cruise(response, cruise, is_current)


def _nom_logbook(ship_name) -> str:
    """Nom du PDF du journal : « 2026-12-02 SV Bebe Samba Logbook.pdf » — la
    date du jour où le fichier est créé (choix de l'utilisateur, 02/12/2026).
    « SV » et non « S/V » : un nom de fichier ne peut pas contenir de barre
    oblique. Partagé par la route et le bouton (data-pdf-nom), pour qu'ils
    disent le même nom."""
    return f"{date.today().isoformat()} SV {ship_name or 'Navire'} Logbook.pdf".replace("/", "-")


@app.get("/cruises/{cruise_id}/journal-de-bord.pdf")
async def cruise_journal_pdf(request: Request, cruise_id: int, lieu: str = "", date_signature: str = ""):
    """Le journal de bord de la croisière en PDF, bilingue français-anglais,
    pour l'assureur ou les autorités : navire, équipage, récapitulatif,
    escales, puis chaque route et ses lignes avec leurs notes. Il n'y a plus
    de version française seule (retirée le 02/12/2026). Mise en page dans pdf_journal.py ; ici les
    données seules, et les filtres d'affichage de l'écran pour qu'il écrive
    pareil. L'adresse finit par .pdf : la visionneuse de base.html s'en charge
    (nouvel onglet, ou PDF.js et « Partager » depuis l'écran d'accueil). Droit :
    croisieres.voir, par SECTION_RULES."""
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            f"SELECT c.*, {CRUISE_FROM} AS from_location, {CRUISE_TO} AS to_location"
            " FROM cruises c WHERE c.id = ?",
            (cruise_id,),
        )
        cruise = await cursor.fetchone()
        if cruise is None:
            raise HTTPException(status_code=404, detail="Cruise not found")
        ship = await _fetch_ship(db, cruise["ship_id"])
        # Propriétaires et leurs coordonnées. Téléphone et e-mail sont de la
        # rubrique equipiers (visible de tous) ; l'adresse est de l'identité,
        # cachée au Mousse : le PDF ne la donne qu'à qui peut la voir, sans
        # quoi l'export la ferait sortir.
        voit_adresse = can(_template_user(request), "identite.voir")
        cursor = await db.execute(
            """SELECT m.first_name, m.last_name, m.street, m.postal_code, m.city, m.country,
                      m.email, m.phone
               FROM ship_owners o JOIN crew_members m ON o.crew_member_id = m.id
               WHERE o.ship_id = ?
               -- Sur le PDF, du plus âgé au plus jeune (sans date de naissance : à la fin).
               ORDER BY m.birth_date IS NULL OR m.birth_date = '', m.birth_date,
                        m.last_name COLLATE NOCASE, m.first_name COLLATE NOCASE""",
            (cruise["ship_id"],),
        )
        owners = []
        for o in await cursor.fetchall():
            ville = " ".join(x for x in (o["postal_code"], o["city"]) if x)
            owners.append({
                "name": " ".join(x for x in (o["first_name"], o["last_name"]) if x),
                "address": ", ".join(x for x in (o["street"], ville, o["country"]) if x)
                           if voit_adresse else None,
                "email": o["email"], "phone": o["phone"],
            })
        aboard, _ = await _cruise_crew(db, cruise_id)
        recap = await _cruise_recap(db, cruise)
        cursor = await db.execute(
            f"""SELECT s.*, {ROUTE_NUMBER} AS route_number FROM stopovers s
                JOIN routes r ON s.route_id = r.id
                WHERE r.cruise_id = ?
                ORDER BY COALESCE(s.arrival_date, ''), s.id""",
            (cruise_id,),
        )
        stopovers = [dict(s) for s in await cursor.fetchall()]
        cursor = await db.execute(
            f"SELECT r.*, {ROUTE_NUMBER} AS number FROM routes r WHERE r.cruise_id = ? ORDER BY r.id",
            (cruise_id,),
        )
        routes = [dict(r) for r in await cursor.fetchall()]
        for rt in routes:
            cursor = await db.execute(
                "SELECT * FROM logbook_lines WHERE route_id = ? ORDER BY timestamp ASC, id ASC",
                (rt["id"],),
            )
            rt["lines"] = [dict(ln) for ln in await cursor.fetchall()]
            rt["duration_min"] = _minutes_between(rt["start_time"], rt["end_time"])
    donnees = {
        "ship": dict(ship) if ship else {},
        # Jamais les parts : elles sont réservées à l'Amiral (proprietaires).
        "owners": owners,
        "cruise": dict(cruise), "recap": recap, "crew": aboard,
        "stopovers": stopovers, "routes": routes, "edite": datetime.now(),
        **_fait_a_le(lieu, date_signature),
        # « Publié par … » au pied des pages : la personne connectée.
        "publie_par": " ".join(x for x in ((_template_user(request) or {}).get("first_name"),
                                           (_template_user(request) or {}).get("last_name")) if x) or None,
    }
    formats = {"datefr": _datefr, "lat": _lat, "lon": _lon,
               "deg": _deg, "hpa": _hpa, "equipier": _equipier}
    # reportlab calcule en bloquant : hors de la boucle, comme SignalK.
    contenu = await asyncio.to_thread(pdf_journal.construire, donnees, formats)
    nom = _nom_logbook(donnees["ship"].get("name"))
    ascii_nom = unicodedata.normalize("NFKD", nom).encode("ascii", "ignore").decode().replace('"', "")
    return Response(
        content=contenu, media_type="application/pdf",
        headers={
            # inline : le navigateur l'affiche ; le nom sert à l'enregistrement.
            "Content-Disposition": f"inline; filename=\"{ascii_nom}\"; filename*=UTF-8''{quote(nom)}",
            "Cache-Control": "private, no-store",
        },
    )


def _fait_a_le(lieu: str, date_signature: str) -> dict:
    """« Fait à … le … » sous la signature des deux PDF : ce que la fenêtre de
    la page croisière a proposé et que l'utilisateur a pu corriger (03/12/2026).
    Vide : les pointillés, à remplir à la main. Une date mal formée est ignorée."""
    try:
        le = date.fromisoformat(date_signature.strip()[:10]).isoformat() if date_signature.strip() else None
    except ValueError:
        le = None
    return {"fait_a": lieu.strip()[:80] or None, "fait_le": le}


async def _lieu_signature(db, cruise_id: int) -> str:
    """Le lieu proposé pour « Fait à » : là où le bateau est arrivé en dernier
    (la destination de la dernière route terminée), sinon le départ de la
    croisière. Pas de nom de lieu depuis une position : rien en ligne en mer."""
    cursor = await db.execute(
        """SELECT destination_location FROM routes
           WHERE cruise_id = ? AND COALESCE(end_time, '') <> '' AND COALESCE(destination_location, '') <> ''
           ORDER BY COALESCE(start_time, created_at) DESC, id DESC LIMIT 1""",
        (cruise_id,),
    )
    row = await cursor.fetchone()
    if row:
        return row[0].strip()
    cursor = await db.execute(f"SELECT {CRUISE_FROM} FROM cruises c WHERE c.id = ?", (cruise_id,))
    row = await cursor.fetchone()
    return ((row[0] if row else None) or "").strip()


def _nom_crew_list(ship_name) -> str:
    """« 2026-12-03 SV Bebe Samba Crew list.pdf », sur le modèle du journal."""
    return f"{date.today().isoformat()} SV {ship_name or 'Navire'} Crew list.pdf".replace("/", "-")


@app.get("/cruises/{cruise_id}/liste-equipage.pdf")
async def cruise_crew_list_pdf(request: Request, cruise_id: int, lieu: str = "", date_signature: str = ""):
    """La liste d'équipage de la croisière en PDF, bilingue, pour les
    capitaineries et les douanes (03/12/2026) : le navire, puis chacun avec
    son identité (naissance, nationalité, pièce d'identité et sa validité) et
    ses dates à bord, et la signature du skipper. Droit : identite.voir, par
    SECTION_RULES — le journal de bord, lui, ne donne pas l'identité.
    Mise en page : pdf_journal.liste_equipage."""
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            f"SELECT c.*, {CRUISE_FROM} AS from_location, {CRUISE_TO} AS to_location"
            " FROM cruises c WHERE c.id = ?",
            (cruise_id,),
        )
        cruise = await cursor.fetchone()
        if cruise is None:
            raise HTTPException(status_code=404, detail="Cruise not found")
        ship = await _fetch_ship(db, cruise["ship_id"])
        cursor = await db.execute(
            """SELECT cc.role, cc.embark_date, cc.disembark_date,
                      m.first_name, m.last_name, m.gender, m.birth_date, m.birth_place,
                      m.nationality, m.id_type, m.id_number, m.id_expiry
               FROM cruise_crew cc JOIN crew_members m ON cc.crew_member_id = m.id
               WHERE cc.cruise_id = ?
               -- Le skipper d'abord, puis par nom.
               ORDER BY cc.role <> 'skipper', m.last_name COLLATE NOCASE, m.first_name COLLATE NOCASE""",
            (cruise_id,),
        )
        crew = [dict(m) for m in await cursor.fetchall()]
    moi = _template_user(request) or {}
    donnees = {
        "ship": dict(ship) if ship else {}, "cruise": dict(cruise), "crew": crew,
        "edite": datetime.now(), **_fait_a_le(lieu, date_signature),
        "publie_par": " ".join(x for x in (moi.get("first_name"), moi.get("last_name")) if x) or None,
    }
    contenu = await asyncio.to_thread(pdf_journal.liste_equipage, donnees,
                                      {"datefr": _datefr, "equipier": _equipier})
    nom = _nom_crew_list(donnees["ship"].get("name"))
    ascii_nom = unicodedata.normalize("NFKD", nom).encode("ascii", "ignore").decode().replace('"', "")
    return Response(
        content=contenu, media_type="application/pdf",
        headers={
            "Content-Disposition": f"inline; filename=\"{ascii_nom}\"; filename*=UTF-8''{quote(nom)}",
            "Cache-Control": "private, no-store",
        },
    )


@app.post("/cruises/{cruise_id}/arrival")
async def cruise_arrival(cruise_id: int):
    now = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    async with connect() as db:
        await db.execute(
            "UPDATE cruises SET end_time = ? WHERE id = ?",
            (now, cruise_id),
        )
        # L'arrivée débarque aussi, à sa date, ceux qui n'ont pas encore de
        # date de débarquement : une croisière terminée n'a plus personne à bord.
        # Jamais avant l'embarquement : qui embarquerait plus tard (date mal
        # saisie) débarque le jour même de son embarquement.
        await db.execute(
            "UPDATE cruise_crew SET disembark_date = MAX(?, COALESCE(substr(embark_date, 1, 10), '')) "
            "WHERE cruise_id = ? AND COALESCE(disembark_date, '') = ''",
            (now[:10], cruise_id),
        )
        await db.commit()
    return RedirectResponse(url=f"/cruises/{cruise_id}", status_code=303)


def _dates_a_l_envers(debut, fin) -> bool:
    """Vrai quand une fin (arrivée, débarquement) précède son début. Dates ISO,
    avec ou sans heure, « T » ou espace : comparées sur ce qu'elles ont en
    commun (le jour seul si l'une n'a pas d'heure)."""
    if not debut or not fin:
        return False
    a, b = str(debut).replace(" ", "T")[:16], str(fin).replace(" ", "T")[:16]
    n = min(len(a), len(b))
    return b[:n] < a[:n]


# Champs de l'en-tête d'une croisière modifiables sur place, avec leur type.
# Le nom du champ est interpolé dans l'UPDATE : cette liste est ce qui tient
# l'adresse hors du SQL, comme EDITABLE_LINE_FIELDS.
CRUISE_FIELDS = {"start_time": "date", "end_time": "date", "departure": "text", "destination": "text"}


@app.post("/cruises/{cruise_id}/field/{field}")
async def cruise_set_field(cruise_id: int, field: str, value: Optional[str] = Form(None)):
    """Départ, arrivée (dates et lieux) modifiés sur place depuis la page de la
    croisière. Une case vidée efface la valeur."""
    if field not in CRUISE_FIELDS:
        raise HTTPException(status_code=404, detail="Champ non modifiable")
    value = (value or "").strip() or None
    if value and CRUISE_FIELDS[field] == "date" and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise HTTPException(status_code=400, detail="Date invalide")
    async with connect() as db:
        # L'arrivée ne précède jamais le départ (?erreur=dates : la page le dit).
        if CRUISE_FIELDS[field] == "date" and value:
            cursor = await db.execute("SELECT start_time, end_time FROM cruises WHERE id = ?", (cruise_id,))
            row = await cursor.fetchone()
            if row and _dates_a_l_envers(*((value, row[1]) if field == "start_time" else (row[0], value))):
                return RedirectResponse(url=f"/cruises/{cruise_id}?erreur=dates", status_code=303)
        await db.execute(f"UPDATE cruises SET {field} = ? WHERE id = ?", (value, cruise_id))
        await db.commit()
    return RedirectResponse(url=f"/cruises/{cruise_id}", status_code=303)


@app.post("/cruises/{cruise_id}/set-name")
async def cruise_set_name(cruise_id: int, name: Optional[str] = Form(None)):
    """Rename a cruise from its own page, edited in place like a logbook line."""
    async with connect() as db:
        await db.execute(
            "UPDATE cruises SET name = ? WHERE id = ?",
            (name or None, cruise_id),
        )
        await db.commit()
    return RedirectResponse(url=f"/cruises/{cruise_id}", status_code=303)


@app.post("/cruises/{cruise_id}/delete")
async def delete_cruise(request: Request, cruise_id: int):
    async with connect() as db:
        await db.execute("DELETE FROM cruises WHERE id = ?", (cruise_id,))
        await db.commit()
    response = RedirectResponse(url="/cruises/list", status_code=303)
    # Supprimée, elle ne peut plus rester « la dernière consultée » du menu.
    derniere = _last_cruise(request)
    if derniere and derniere.get("id") == cruise_id:
        response.delete_cookie(LAST_CRUISE_COOKIE)
    return response


@app.post("/cruises/new")
async def create_cruise(
    request: Request,
    name: str = Form(...),
    departure: Optional[str] = Form(None),
    destination: Optional[str] = Form(None),
    start_time: Optional[str] = Form(None),
    end_time: Optional[str] = Form(None),
    itinerary_id: Optional[int] = Form(None),
):
    """Crée la croisière et y embarque la personne qui la crée, comme skipper,
    à la date de départ : une croisière n'est « en cours » qu'avec quelqu'un à
    bord, et celui qui la crée l'est presque toujours (un ✕ le débarque sinon).
    Puis ouvre la croisière sur son équipage, pour y ajouter les autres."""
    user = _template_user(request)
    async with connect() as db:
        cursor = await db.execute(
            "INSERT INTO cruises (ship_id, name, departure, destination, start_time, end_time)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (get_current_ship_id(request), name, departure or None, destination or None,
             start_time or None, end_time or None),
        )
        cruise_id = cursor.lastrowid
        if user and user.get("crew_member_id"):
            await db.execute(
                "INSERT INTO cruise_crew (cruise_id, crew_member_id, role, embark_date) VALUES (?, ?, 'skipper', ?)",
                # Sans date de départ, la date du jour, comme add_cruise_crew :
                # sans elle, le skipper restait seul sans date d'embarquement.
                (cruise_id, user["crew_member_id"],
                 (start_time or "")[:10] or date.today().isoformat()),
            )
        # Créée depuis un itinéraire : elle s'y rattache, s'il est encore libre.
        if itinerary_id is not None:
            cursor = await db.execute("SELECT 1 FROM itineraries WHERE id = ? AND cruise_id IS NULL",
                                      (itinerary_id,))
            if await cursor.fetchone():
                await _attach_itinerary(db, itinerary_id, cruise_id)
                await _touch_itinerary(db, itinerary_id, request)
        await db.commit()
    return RedirectResponse(url=f"/cruises/{cruise_id}?nouvelle=1#equipage", status_code=303)


# ── Stopovers ────────────────────────────────────────────────────────────────

async def _stopover_neighbours(db, stopover_id: int):
    """Ids de l'escale précédente et de la suivante du même navire, dans
    l'ordre de la page Escales (croisière par croisière, puis arrivée) ;
    None aux bouts."""
    cursor = await db.execute(
        f"""SELECT s.id FROM stopovers s
               JOIN routes r ON s.route_id = r.id JOIN cruises c ON r.cruise_id = c.id
            WHERE c.ship_id = (SELECT c2.ship_id FROM stopovers s2
                                 JOIN routes r2 ON s2.route_id = r2.id
                                 JOIN cruises c2 ON r2.cruise_id = c2.id WHERE s2.id = ?)
            ORDER BY {CRUISE_ORDER}, COALESCE(s.arrival_date, '9999') ASC, s.id ASC""",
        (stopover_id,),
    )
    ids = [row[0] for row in await cursor.fetchall()]
    if stopover_id not in ids:
        return None, None
    i = ids.index(stopover_id)
    return (ids[i - 1] if i > 0 else None), (ids[i + 1] if i + 1 < len(ids) else None)


async def _supplier_names(db, route_id) -> list:
    """Noms des contacts du navire de la route, proposés pour le nom du port
    d'une escale : écrit à l'identique, il rattache la dépense de l'escale à
    la fiche du fournisseur (le même nom que retient expenses.supplier)."""
    cursor = await db.execute(
        """SELECT DISTINCT COALESCE(company, contact_name) AS n FROM contacts
           WHERE ship_id = (SELECT c.ship_id FROM routes r JOIN cruises c ON r.cruise_id = c.id
                            WHERE r.id = ?)
             AND COALESCE(company, contact_name) IS NOT NULL ORDER BY n COLLATE NOCASE""",
        (route_id,),
    )
    return [row[0] for row in await cursor.fetchall()]


@app.get("/routes/{route_id}/stopovers/new", response_class=HTMLResponse)
async def new_stopover_form(request: Request, route_id: int):
    """Même formulaire que la modification (stopover_form.html), prérempli
    d'après la route : une escale est là où elle arrive."""
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            f"""SELECT r.*, {ROUTE_NUMBER} AS number, c.name AS cruise_name, c.id AS cruise_id_c,
                      {CRUISE_NUMBER} AS cruise_number
               FROM routes r LEFT JOIN cruises c ON r.cruise_id = c.id
               WHERE r.id = ?""",
            (route_id,),
        )
        route = await cursor.fetchone()
        suppliers = await _supplier_names(db, route_id)
    if route is None:
        raise HTTPException(status_code=404, detail="Route not found")
    # Toutes les clés du formulaire, vides : le gabarit les teste avec
    # « is not none », qu'une clé absente (Undefined) passerait.
    stopover = {
        "id": None, "name": None, "type": None, "departure_date": None,
        "cost_per_night": None, "cost": None, "notes": None,
        "position_lat": None, "position_lon": None, "parking": 0, "expense": None,
        "route_id": route["id"], "cruise_id": route["cruise_id_c"], "cruise_name": route["cruise_name"],
        "route_number": route["number"], "cruise_number": route["cruise_number"],
        "departure_location": route["departure_location"], "destination_location": route["destination_location"],
        "locality": route["destination_location"],
        "arrival_date": (route["end_time"] or route["start_time"] or "")[:10] or None,
    }
    return templates.TemplateResponse(
        "routes/stopover_form.html",
        {"request": request, "active_section": "routes", "stopover": stopover, "nouveau": True,
         "suppliers": suppliers, "documents": [], "doc_max_bytes": DOC_MAX_BYTES, "doc_accept": ",".join(sorted(DOC_SUFFIXES))},
    )


@app.post("/routes/{route_id}/stopovers/new")
async def create_stopover(
    route_id: int,
    locality: Optional[str] = Form(None),
    name: Optional[str] = Form(None, alias="port_search"),  # nom du champ : voir stopover_form.html
    type: Optional[str] = Form(None),
    arrival_date: Optional[str] = Form(None),
    departure_date: Optional[str] = Form(None),
    cost_per_night: Optional[float] = Form(None),
    cost: Optional[float] = Form(None),
    notes: Optional[str] = Form(None),
    lat_deg: Optional[float] = Form(None),
    lat_min: Optional[float] = Form(None),
    lat_hem: Optional[str] = Form(None),
    lon_deg: Optional[float] = Form(None),
    lon_min: Optional[float] = Form(None),
    lon_hem: Optional[str] = Form(None),
    parking: Optional[str] = Form(None),
    doc_title: Optional[str] = Form(None),
    document_file: List[UploadFile] = File([]),
):
    # Auto-calculate total if only nightly cost and dates are given
    if cost is None and cost_per_night is not None and arrival_date and departure_date:
        from datetime import date
        try:
            nights = (date.fromisoformat(departure_date) - date.fromisoformat(arrival_date)).days
            if nights > 0:
                cost = cost_per_night * nights
        except ValueError:
            pass
    async with connect() as db:
        cursor = await db.execute(
            """INSERT INTO stopovers (route_id, locality, name, type, arrival_date, departure_date, cost_per_night, cost, notes,
                                     position_lat, position_lon, parking)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (route_id, locality or None, name or None, type or None,
             arrival_date or None, departure_date or None,
             cost_per_night, cost if cost is not None else 0, notes or None,
             *_stopover_position(lat_deg, lat_min, lat_hem, lon_deg, lon_min, lon_hem),
             _stopover_parking(parking, arrival_date, departure_date)),
        )
        await _sync_stopover_expense(db, cursor.lastrowid)
        # Un reçu peut partir avec l'escale, avant qu'elle existe.
        files = [f for f in document_file if f.filename]
        for upload in files:
            await _add_stopover_document(db, cursor.lastrowid, doc_title if len(files) == 1 else None, upload)
        await db.commit()
    return RedirectResponse(url=f"/routes/{route_id}", status_code=303)


@app.get("/stopovers/{stopover_id}/edit", response_class=HTMLResponse)
async def edit_stopover_form(request: Request, stopover_id: int, escales: Optional[str] = None,
                             ancre: Optional[str] = None):
    """?escales=tout : ouverte depuis la page Escales non filtrée ; son bouton
    « Escales » et ses flèches gardent ce choix."""
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            f"""SELECT s.*, r.departure_location, r.destination_location, c.name AS cruise_name,
                      c.id AS cruise_id, {ROUTE_NUMBER} AS route_number, {CRUISE_NUMBER} AS cruise_number
               FROM stopovers s
               LEFT JOIN routes r ON s.route_id = r.id
               LEFT JOIN cruises c ON r.cruise_id = c.id
               WHERE s.id = ?""",
            (stopover_id,),
        )
        stopover = await cursor.fetchone()
        cursor = await db.execute(
            "SELECT * FROM stopover_documents WHERE stopover_id = ? ORDER BY id", (stopover_id,))
        documents = [dict(d) for d in await cursor.fetchall()]
        # Sa dépense dans les Comptes, s'il en a une (_sync_stopover_expense).
        cursor = await db.execute(
            "SELECT id, designation, paid FROM expenses WHERE stopover_id = ?", (stopover_id,))
        expense = await cursor.fetchone()
        suppliers = await _supplier_names(db, stopover["route_id"]) if stopover else []
        prev_id, next_id = await _stopover_neighbours(db, stopover_id)
        signature = await _signature(db, "stopovers", stopover_id)
        mouillage = await _mouillage(db, stopover_id) if stopover else None
    if stopover is None:
        raise HTTPException(status_code=404, detail="Stopover not found")
    stopover = {**dict(stopover), "signature": signature}
    stopover["expense"] = dict(expense) if expense else None
    return templates.TemplateResponse(
        "routes/stopover_form.html",
        {"request": request, "active_section": "cruises", "stopover": stopover, "nouveau": False,
         "escales_tout": escales == "tout", "mouillage": mouillage, "ancre_sans_gps": ancre == "sans-gps",
         "aujourdhui": date.today().isoformat(),
         "suppliers": suppliers, "prev_id": prev_id, "next_id": next_id, "documents": documents, "doc_max_bytes": DOC_MAX_BYTES, "doc_accept": ",".join(sorted(DOC_SUFFIXES))},
    )


@app.post("/stopovers/{stopover_id}/edit")
async def update_stopover(
    stopover_id: int,
    locality: Optional[str] = Form(None),
    name: Optional[str] = Form(None, alias="port_search"),  # nom du champ : voir stopover_form.html
    type: Optional[str] = Form(None),
    arrival_date: Optional[str] = Form(None),
    departure_date: Optional[str] = Form(None),
    cost_per_night: Optional[float] = Form(None),
    cost: Optional[float] = Form(None),
    notes: Optional[str] = Form(None),
    lat_deg: Optional[float] = Form(None),
    lat_min: Optional[float] = Form(None),
    lat_hem: Optional[str] = Form(None),
    lon_deg: Optional[float] = Form(None),
    lon_min: Optional[float] = Form(None),
    lon_hem: Optional[str] = Form(None),
    parking: Optional[str] = Form(None),
    auto: Optional[str] = Form(None),
):
    if cost is None and cost_per_night is not None and arrival_date and departure_date:
        from datetime import date
        try:
            nights = (date.fromisoformat(departure_date) - date.fromisoformat(arrival_date)).days
            if nights > 0:
                cost = cost_per_night * nights
        except ValueError:
            pass
    async with connect() as db:
        cursor = await db.execute(
            "SELECT route_id, substr(COALESCE(departure_date, arrival_date, ''), 1, 10),"
            " position_lat, position_lon, ancre_ici_at FROM stopovers WHERE id = ?",
            (stopover_id,))
        row = await cursor.fetchone()
        route_id = row[0] if row else None
        old_date = (row[1] or None) if row else None
        # Les cases de position (degrés, minutes à 3 décimales) arrondissent
        # la position enregistrée : à moins de 3 m de l'ancienne, c'est la
        # même — on la garde, et avec elle la coche « Ancre mouillée à … »
        # de « Ancre ici ». Une autre position efface la coche.
        position = _stopover_position(lat_deg, lat_min, lat_hem, lon_deg, lon_min, lon_hem)
        ancre_ici_at = None
        if row and None not in (row[2], row[3]) and None not in position and \
                _metres(row[2], row[3], position[0], position[1]) < 3:
            position, ancre_ici_at = (row[2], row[3]), row[4]
        await db.execute(
            """UPDATE stopovers SET locality=?, name=?, type=?, arrival_date=?, departure_date=?,
               cost_per_night=?, cost=?, notes=?, position_lat=?, position_lon=?, ancre_ici_at=?,
               parking=? WHERE id=?""",
            (locality or None, name or None, type or None,
             arrival_date or None, departure_date or None,
             cost_per_night, cost if cost is not None else 0, notes or None,
             *position, ancre_ici_at,
             _stopover_parking(parking, arrival_date, departure_date), stopover_id),
        )
        await _sync_stopover_expense(db, stopover_id, old_date)
        await db.commit()
        # Enregistrement automatique (un champ quitté, stopover_form.html) :
        # la page reste, elle reçoit seulement de quoi tenir à jour le lien
        # vers la dépense.
        if auto:
            cursor = await db.execute("SELECT id, paid FROM expenses WHERE stopover_id = ?", (stopover_id,))
            expense = await cursor.fetchone()
            return JSONResponse({"expense_id": expense[0] if expense else None,
                                 "paid": _euros(expense[1]) if expense else None})
    # Retour à la liste des escales, d'où que l'on vienne.
    return RedirectResponse(url="/cruises/stopovers", status_code=303)


PARKING_MIN_NIGHTS = 7


def _stopover_parking(parking, arrival, departure) -> int:
    """« Stationnement » ne vaut que pour une escale de plus d'une semaine :
    la case n'est proposée qu'au-delà (stopover_form.html), et une escale
    raccourcie depuis la perd."""
    try:
        nights = (date.fromisoformat(departure[:10]) - date.fromisoformat(arrival[:10])).days
    except (TypeError, ValueError):
        return 0
    return 1 if parking and nights > PARKING_MIN_NIGHTS else 0


def _stopover_position(lat_deg, lat_min, lat_hem, lon_deg, lon_min, lon_hem):
    """Les cases de la fiche → (lat, lon). Une moitié seule ne place rien :
    l'ancre retourne en fin de route plutôt que sur l'équateur."""
    lat = _dmm_to_dd(lat_deg, lat_min, lat_hem)
    lon = _dmm_to_dd(lon_deg, lon_min, lon_hem)
    return (lat, lon) if lat is not None and lon is not None else (None, None)


# L'ancre glissée sur une carte. lat / lon vides : retour à la position
# automatique. `retour` ramène sur la carte d'où l'on vient.
@app.post("/stopovers/{stopover_id}/position")
async def set_stopover_position(
    stopover_id: int,
    lat: Optional[float] = Form(None),
    lon: Optional[float] = Form(None),
    retour: Optional[str] = Form(None),
):
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        lat = lon = None
    async with connect() as db:
        await db.execute(
            "UPDATE stopovers SET position_lat = ?, position_lon = ?, ancre_ici_at = NULL WHERE id = ?",
            (round(lat, 6) if lat is not None else None, round(lon, 6) if lon is not None else None, stopover_id),
        )
        await db.commit()
    if not retour or not retour.startswith("/") or retour.startswith("//"):
        retour = "/cruises/stopovers"
    return RedirectResponse(url=retour, status_code=303)


# ── Trace au mouillage (fiche de l'escale) ──
MOUILLAGE_ANCRE_POINTS = 120   # l'ancre se calcule sur la première heure de points
DAVIER_HAUTEUR_DEFAUT = 1.0    # m, quand la fiche du navire n'a ni hauteur du davier ni franc-bord


def _ancre_par_chaine(points, chaine: float, gps_davier: float, davier: float) -> Optional[tuple]:
    """L'ancre d'après la chaîne mouillée, le bateau supposé dans l'axe de
    sa chaîne : chaque point la place devant l'étrave, sur son cap, à la
    distance antenne – davier plus √(chaîne² − hauteur²) — hauteur = fond +
    davier au-dessus de l'eau. Chaîne tendue : par calme elle fait une courbe
    et l'ancre est un peu plus près. La médiane écarte les points où le
    bateau n'était pas dans l'axe (vent contre courant, embardée). Les points
    sans cap ne comptent pas ; None s'il n'en reste aucun. La profondeur lue
    est sous la quille (utils._read_depth) : sur √(chaîne² − hauteur²), les
    deux mètres de tirant d'eau pèsent moins d'un mètre."""
    estimations = []
    for p in points[:MOUILLAGE_ANCRE_POINTS]:
        lat, lon, cap, fond = p[1], p[2], p[3], p[4]
        if cap is None:
            continue
        h = (fond or 0) + davier
        d = gps_davier + (math.sqrt(chaine ** 2 - h ** 2) if chaine > h else 0)
        k = 111320.0
        estimations.append((lat + d * math.cos(math.radians(cap)) / k,
                            lon + d * math.sin(math.radians(cap)) / (k * math.cos(math.radians(lat)))))
    if not estimations:
        return None
    return statistics.median(e[0] for e in estimations), statistics.median(e[1] for e in estimations)


async def _mouillage(db, stopover_id: int) -> Optional[dict]:
    """La trace au mouillage d'une escale de type MOUILLAGE_TYPES : ses points
    ([heure, lat, lon, cap, fond], dans l'ordre), l'ancre et d'où elle vient
    (`source`) — la position de l'escale (« ⚓ Ancre ici », ou tapée), sinon
    la chaîne mouillée (_ancre_par_chaine), sinon le centre des
    MOUILLAGE_ANCRE_POINTS premiers points, l'évitage tournant autour — et
    si l'enregistrement continue. None pour une escale d'un autre type."""
    cursor = await db.execute(
        """SELECT s.route_id, s.type, s.position_lat, s.position_lon, s.chain_length,
                  sh.gps_bow_distance, sh.freeboard, sh.bow_roller_height, s.mouillage_efface_at,
                  s.ancre_ici_at
           FROM stopovers s LEFT JOIN routes r ON r.id = s.route_id
           LEFT JOIN cruises c ON c.id = r.cruise_id LEFT JOIN ship_info sh ON sh.id = c.ship_id
           WHERE s.id = ?""", (stopover_id,))
    escale = await cursor.fetchone()
    if escale is None or escale[1] not in MOUILLAGE_TYPES:
        return None
    route_id, chaine = escale[0], escale[4]
    cursor = await db.execute(
        "SELECT timestamp, lat, lon, heading, depth FROM mouillage_points WHERE route_id = ? ORDER BY id",
        (route_id,))
    points = [list(p) for p in await cursor.fetchall()]
    ancre = None
    if escale[2] is not None and escale[3] is not None:
        ancre = {"lat": escale[2], "lon": escale[3], "source": "escale",
                 "ancre_ici": escale[9]}
    elif points and chaine:
        # Hauteur du davier au-dessus de l'eau (carte Dimensions) ; à
        # défaut le franc-bord, qui en tenait lieu avant le 10/12/2026.
        davier = DAVIER_HAUTEUR_DEFAUT
        for hauteur in (escale[7], escale[6]):
            try:
                if hauteur not in (None, ""):
                    davier = float(hauteur)
                    break
            except (TypeError, ValueError):   # franc-bord d'avant la migration, en texte
                continue
        calcul = _ancre_par_chaine(points, chaine, escale[5] or 0, davier)
        if calcul:
            ancre = {"lat": calcul[0], "lon": calcul[1], "source": "chaine",
                     "sans_gps_davier": escale[5] is None}
    if ancre is None and points:
        debut = points[:MOUILLAGE_ANCRE_POINTS]
        ancre = {"lat": sum(p[1] for p in debut) / len(debut),
                 "lon": sum(p[2] for p in debut) / len(debut), "source": "centre"}
    return {"points": points, "ancre": ancre, "chaine": chaine, "intervalle": TRACK_INTERVAL,
            "efface": escale[8],
            "en_cours": route_id is not None and (await _a_enregistrer(db))[1] == route_id}


@app.get("/stopovers/{stopover_id}/mouillage")
async def stopover_mouillage(stopover_id: int):
    """Les données de la carte Mouillage (stopover_form.html), relues toutes
    les 30 s par la page tant que l'enregistrement continue."""
    async with connect() as db:
        donnees = await _mouillage(db, stopover_id)
    if donnees is None:
        raise HTTPException(status_code=404, detail="Not an anchorage")
    return JSONResponse(donnees)


@app.post("/stopovers/{stopover_id}/mouillage/remove")
async def stopover_mouillage_effacer(stopover_id: int):
    """« Effacer la trace » de la carte Mouillage : au mouillage depuis
    longtemps, la trace devient illisible. Efface les points enregistrés
    jusque-là, l'enregistrement repartant au suivant ; l'ancre (position de
    l'escale ou chaîne mouillée) ne bouge pas. L'heure est notée pour que la
    carte dise « Depuis l'effacement ». `remove`, pas `delete` : le droit
    croisieres.modifier suffit, comme « Effacer la trace » d'une route."""
    async with connect() as db:
        cursor = await db.execute("SELECT route_id FROM stopovers WHERE id = ?", (stopover_id,))
        row = await cursor.fetchone()
        if row:
            await db.execute("DELETE FROM mouillage_points WHERE route_id = ?", (row[0],))
            await db.execute("UPDATE stopovers SET mouillage_efface_at = ? WHERE id = ?",
                             (datetime.now().strftime("%Y-%m-%dT%H:%M:%S"), stopover_id))
            await db.commit()
    return RedirectResponse(url=f"/stopovers/{stopover_id}/edit#mouillage", status_code=303)


@app.post("/stopovers/{stopover_id}/chaine")
async def stopover_chaine(stopover_id: int, value: Optional[str] = Form(None)):
    """La longueur de chaîne mouillée (m), tapée sur la carte Mouillage quand
    on veut, la manœuvre finie ; vide l'efface."""
    try:
        chaine = _import_amount((value or "").strip())
    except ValueError:
        return RedirectResponse(url=f"/stopovers/{stopover_id}/edit#mouillage", status_code=303)
    if chaine is not None and not 0 < chaine < 1000:
        chaine = None
    async with connect() as db:
        await db.execute("UPDATE stopovers SET chain_length = ? WHERE id = ?", (chaine, stopover_id))
        await db.commit()
    return RedirectResponse(url=f"/stopovers/{stopover_id}/edit#mouillage", status_code=303)


@app.post("/stopovers/{stopover_id}/ancre")
async def stopover_ancre_ici(stopover_id: int):
    """« ⚓ Ancre ici » : la position du bateau (SignalK) devient celle de
    l'escale, donc le centre de la carte Mouillage — à presser quand l'ancre
    tombe. Sans GPS, rien ne change et la page le dit (?ancre=sans-gps)."""
    position = await _boat_position()
    if position is None:
        return RedirectResponse(url=f"/stopovers/{stopover_id}/edit?ancre=sans-gps#mouillage", status_code=303)
    async with connect() as db:
        await db.execute(
            "UPDATE stopovers SET position_lat = ?, position_lon = ?, ancre_ici_at = ? WHERE id = ?",
            (round(position[0], 6), round(position[1], 6),
             datetime.now().strftime("%Y-%m-%d %H:%M:%S"), stopover_id))
        await db.commit()
    return RedirectResponse(url=f"/stopovers/{stopover_id}/edit#mouillage", status_code=303)


async def _add_stopover_document(db, stopover_id: int, title: Optional[str],
                                 upload: Optional[UploadFile]) -> bool:
    """Comme _add_expense_document, pour une escale (IMG/Escales/)."""
    path = await _save_stopover_document(upload)
    if not path:
        return False
    await db.execute(
        "INSERT INTO stopover_documents (stopover_id, title, path, created_at) VALUES (?, ?, ?, ?)",
        (stopover_id, (title or "").strip() or _doc_title(upload.filename), path,
         datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
    )
    return True


@app.post("/stopovers/{stopover_id}/documents/new")
async def add_stopover_document(
    stopover_id: int,
    title: Optional[str] = Form(None),
    document_file: List[UploadFile] = File([]),
):
    files = [f for f in document_file if f.filename]
    async with connect() as db:
        for upload in files:
            await _add_stopover_document(db, stopover_id, title if len(files) == 1 else None, upload)
        await db.commit()
    return RedirectResponse(url=f"/stopovers/{stopover_id}/edit#documents", status_code=303)


@app.post("/stopovers/documents/{doc_id}/title")
async def rename_stopover_document(doc_id: int, value: Optional[str] = Form(None)):
    async with connect() as db:
        cursor = await db.execute("SELECT stopover_id FROM stopover_documents WHERE id = ?", (doc_id,))
        row = await cursor.fetchone()
        if (value or "").strip():
            await db.execute("UPDATE stopover_documents SET title = ? WHERE id = ?", (value.strip(), doc_id))
            await db.commit()
    return RedirectResponse(url=f"/stopovers/{row[0]}/edit#documents" if row else "/cruises/stopovers",
                            status_code=303)


@app.post("/stopovers/documents/{doc_id}/delete")
async def delete_stopover_document(doc_id: int):
    """Retire le document de l'escale ; le fichier reste dans IMG/."""
    async with connect() as db:
        cursor = await db.execute("SELECT stopover_id FROM stopover_documents WHERE id = ?", (doc_id,))
        row = await cursor.fetchone()
        await db.execute("DELETE FROM stopover_documents WHERE id = ?", (doc_id,))
        await db.commit()
    return RedirectResponse(url=f"/stopovers/{row[0]}/edit#documents" if row else "/cruises/stopovers",
                            status_code=303)


@app.post("/stopovers/{stopover_id}/delete")
async def delete_stopover(stopover_id: int, retour: Optional[str] = Form(None)):
    """retour : la page Escales d'où vient le ✕, avec son filtre ; sans lui,
    la page de la route."""
    async with connect() as db:
        cursor = await db.execute(
            "SELECT route_id, substr(COALESCE(departure_date, arrival_date, ''), 1, 10) FROM stopovers WHERE id = ?",
            (stopover_id,))
        row = await cursor.fetchone()
        route_id = row[0] if row else None
        old_date = (row[1] or None) if row else None
        await db.execute("DELETE FROM stopovers WHERE id = ?", (stopover_id,))
        await db.commit()
    if retour and retour.startswith("/cruises/stopovers"):
        return RedirectResponse(url=retour, status_code=303)
    if route_id:
        return RedirectResponse(url=f"/routes/{route_id}", status_code=303)
    return RedirectResponse(url="/cruises/stopovers", status_code=303)


# ── Routes (logbook legs) ─────────────────────────────────────────────────────

@app.get("/routes/current", response_class=HTMLResponse)
async def current_route(request: Request):
    ship_id = get_current_ship_id(request)
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        # Le menu Route :
        # - croisière en cours avec des routes → sa dernière route ;
        # - croisière en cours sans route → création de sa première route,
        #   pour qui a le droit d'en créer (sinon la règle suivante) ;
        # - sinon → la dernière route du navire en date (départ, sinon
        #   création) : sans croisière en cours, il ne menait plus nulle part.
        current = await _current_cruise_id(db, ship_id)
        if current is not None:
            cursor = await db.execute(
                "SELECT id FROM routes WHERE cruise_id = ? ORDER BY id DESC LIMIT 1", (current,))
            row = await cursor.fetchone()
            if row:
                return RedirectResponse(url=f"/routes/{row['id']}", status_code=302)
            if can(_template_user(request), "croisieres.modifier"):
                return RedirectResponse(url=f"/routes/new?cruise_id={current}", status_code=302)
        cursor = await db.execute(
            "SELECT r.id FROM routes r JOIN cruises c ON r.cruise_id = c.id WHERE c.ship_id = ? "
            "ORDER BY COALESCE(r.start_time, r.created_at) DESC, r.id DESC LIMIT 1",
            (ship_id,),
        )
        latest = await cursor.fetchone()
    if latest:
        return RedirectResponse(url=f"/routes/{latest['id']}", status_code=302)
    return RedirectResponse(url="/cruises/list", status_code=302)


@app.post("/routes/{route_id}/arrivee")
async def route_arrivee(
    route_id: int,
    destination_location: Optional[str] = Form(None),
    motor_hours_end: Optional[float] = Form(None),
    creer_escale: Optional[str] = Form(None),
):
    now = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            "SELECT cruise_id, destination_location, motor_hours_start FROM routes WHERE id = ?", (route_id,)
        )
        route = await cursor.fetchone()
        # L'horamètre est obligatoire à chaque arrivée (le formulaire l'exige
        # aussi) : après une réouverture, l'ancienne lecture n'est plus juste.
        if motor_hours_end is None:
            return RedirectResponse(url=f"/routes/{route_id}", status_code=303)
        # Un horamètre ne recule pas : une arrivée sous le départ est refusée
        # (le formulaire l'empêche déjà, ceci couvre un envoi direct).
        if (route and motor_hours_end is not None and route["motor_hours_start"] is not None
                and motor_hours_end < route["motor_hours_start"]):
            return RedirectResponse(url=f"/routes/{route_id}", status_code=303)
        # Arriver maintenant d'une route au départ encore à venir : refusé.
        cursor = await db.execute("SELECT start_time FROM routes WHERE id = ?", (route_id,))
        depart = (await cursor.fetchone())["start_time"]
        if _dates_a_l_envers(depart, now):
            return RedirectResponse(url=f"/routes/{route_id}?erreur=dates", status_code=303)
        dest = destination_location or None
        if route and route["destination_location"]:
            dest = route["destination_location"]
        await db.execute(
            "UPDATE routes SET end_time=?, finished=1, destination_location=COALESCE(?, destination_location), "
            "motor_hours_end=? WHERE id=?",
            (now, dest, motor_hours_end, route_id),
        )
        # La trace enregistrée en route, allégée comme les traces importées.
        await _simplifier_trace(db, route_id)
        await db.commit()
        # « Créer ensuite l'escale » (cochée dans la fenêtre d'arrivée) : on
        # enchaîne sur son formulaire, prérempli d'après la route — sauf si
        # la route en a déjà une (une seule escale par route).
        cursor = await db.execute("SELECT 1 FROM stopovers WHERE route_id = ? LIMIT 1", (route_id,))
        has_stopover = await cursor.fetchone() is not None
    if creer_escale and not has_stopover:
        return RedirectResponse(url=f"/routes/{route_id}/stopovers/new", status_code=303)
    return RedirectResponse(url=f"/routes/{route_id}", status_code=303)


async def _reopenable(db, route) -> bool:
    """« Rouvrir la route » : seulement la dernière route de la croisière en
    cours — rouvrir une route passée, puis y écrire maintenant, n'a pas de
    sens (pour elles : « Ajouter une ligne oubliée »)."""
    cursor = await db.execute(
        "SELECT MAX(id) FROM routes WHERE cruise_id = ?", (route["cruise_id"],))
    last = (await cursor.fetchone())[0]
    cursor = await db.execute("SELECT ship_id FROM cruises WHERE id = ?", (route["cruise_id"],))
    ship = await cursor.fetchone()
    return (last == route["id"] and ship is not None
            and await _current_cruise_id(db, ship[0]) == route["cruise_id"])


@app.post("/routes/{route_id}/reopen")
async def route_reopen(route_id: int):
    """Efface l'arrivée et l'horamètre d'arrivée (à ressaisir à la prochaine
    arrivée), et supprime l'escale de la route s'il y en a une — avec sa
    dépense et ses reçus (cascade) ; la confirmation l'a annoncé. Puis la
    fenêtre « Nouvelle ligne » s'ouvre (?ligne=1)."""
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("SELECT id, cruise_id FROM routes WHERE id = ?", (route_id,))
        route = await cursor.fetchone()
        if route is None or not await _reopenable(db, route):
            return RedirectResponse(url=f"/routes/{route_id}", status_code=303)
        await db.execute("DELETE FROM stopovers WHERE route_id = ?", (route_id,))
        await db.execute("DELETE FROM mouillage_points WHERE route_id = ?", (route_id,))
        await db.execute(
            "UPDATE routes SET end_time = NULL, motor_hours_end = NULL, finished = 0 WHERE id = ?",
            (route_id,))
        await db.commit()
    return RedirectResponse(url=f"/routes/{route_id}?ligne=1", status_code=303)


# Départ / arrivée d'une route, modifiables sur place depuis sa page, avec leur
# type ; même rôle que CRUISE_FIELDS (le nom du champ va dans l'UPDATE).
ROUTE_FIELDS = {"start_time": "datetime", "end_time": "datetime",
                "departure_location": "text", "destination_location": "text",
                "notes": "text"}   # le journal de la route (FileMaker), panneau Journal


@app.post("/routes/{route_id}/field/{field}")
async def route_set_field(route_id: int, field: str, value: Optional[str] = Form(None)):
    """Une case vidée efface la valeur. L'heure arrive d'un datetime-local
    (« 2026-09-18T07:53 »), la forme que les routes stockent déjà."""
    if field not in ROUTE_FIELDS:
        raise HTTPException(status_code=404, detail="Champ non modifiable")
    value = (value or "").strip() or None
    if value and ROUTE_FIELDS[field] == "datetime" and not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?", value):
        raise HTTPException(status_code=400, detail="Date invalide")
    async with connect() as db:
        # L'arrivée ne précède jamais le départ (?erreur=dates : la page le dit).
        if ROUTE_FIELDS[field] == "datetime" and value:
            cursor = await db.execute("SELECT start_time, end_time FROM routes WHERE id = ?", (route_id,))
            row = await cursor.fetchone()
            if row and _dates_a_l_envers(*((value, row[1]) if field == "start_time" else (row[0], value))):
                return RedirectResponse(url=f"/routes/{route_id}?erreur=dates", status_code=303)
        await db.execute(f"UPDATE routes SET {field} = ? WHERE id = ?", (value, route_id))
        if field == "end_time":
            # Effacer l'arrivée rouvre la route, la saisir la termine.
            await db.execute(f"UPDATE routes SET finished = {ROUTE_FINISHED_SQL} WHERE id = ?", (route_id,))
            # Une arrivée tapée dans l'en-tête arrête l'enregistrement comme
            # le bouton « Arrivée » : la trace est allégée de même (09/12/2026).
            if value:
                await _simplifier_trace(db, route_id)
        await db.commit()
    # Sans ancre : la page revient où l'on était (script « Garder sa place »
    # de base.html) — #journal la remontait en haut des Notes (03/12/2026).
    return RedirectResponse(url=f"/routes/{route_id}", status_code=303)


@app.post("/routes/{route_id}/jour")
async def route_set_jour(route_id: int, value: Optional[str] = Form(None)):
    """Route d'un seul jour : la date affichée une fois (page route) déplace
    départ et arrivée ensemble, chacun gardant son heure (03/12/2026)."""
    value = (value or "").strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return RedirectResponse(url=f"/routes/{route_id}", status_code=303)
    async with connect() as db:
        await db.execute(
            "UPDATE routes SET start_time = CASE WHEN start_time IS NULL THEN NULL ELSE ? || substr(start_time, 11) END, "
            "end_time = CASE WHEN end_time IS NULL THEN NULL ELSE ? || substr(end_time, 11) END WHERE id = ?",
            (value, value, route_id))
        await db.commit()
    return RedirectResponse(url=f"/routes/{route_id}", status_code=303)


@app.post("/routes/{route_id}/delete")
async def delete_route(route_id: int):
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("SELECT cruise_id FROM routes WHERE id = ?", (route_id,))
        row = await cursor.fetchone()
        cruise_id = row["cruise_id"] if row else None
        await db.execute("DELETE FROM routes WHERE id = ?", (route_id,))
        await db.commit()
    if cruise_id:
        return RedirectResponse(url=f"/cruises/{cruise_id}", status_code=303)
    return RedirectResponse(url="/cruises/current", status_code=303)


# « Annuler » de la fenêtre « Route créée » : défaire une création, donc
# croisieres.modifier comme créer (…/cancel, pas …/delete, qui demanderait
# croisieres.supprimer). Seulement une route encore vide — sans ligne de
# journal, escale ni trace — sinon on la laisse et on revient sur elle.
@app.post("/routes/{route_id}/cancel")
async def cancel_route(route_id: int):
    async with connect() as db:
        cursor = await db.execute("SELECT cruise_id FROM routes WHERE id = ?", (route_id,))
        row = await cursor.fetchone()
        if row is None:
            return RedirectResponse(url="/cruises/current", status_code=303)
        cursor = await db.execute(
            """SELECT EXISTS(SELECT 1 FROM logbook_lines WHERE route_id = ?)
                   OR EXISTS(SELECT 1 FROM stopovers WHERE route_id = ?)
                   OR EXISTS(SELECT 1 FROM track_points WHERE route_id = ?)""",
            (route_id, route_id, route_id),
        )
        if (await cursor.fetchone())[0]:
            return RedirectResponse(url=f"/routes/{route_id}", status_code=303)
        await db.execute("DELETE FROM routes WHERE id = ?", (route_id,))
        await db.commit()
    return RedirectResponse(url=f"/cruises/{row[0]}" if row[0] else "/cruises/current", status_code=303)


# …/remove et non …/delete : effacer une trace relève de croisieres.modifier,
# comme l'import GPX qui la remplace (required_permission).
@app.post("/routes/{route_id}/track/remove")
async def remove_route_track(route_id: int):
    async with connect() as db:
        await db.execute("DELETE FROM track_points WHERE route_id = ?", (route_id,))
        await db.commit()
    return RedirectResponse(url=f"/routes/{route_id}#carte", status_code=303)


@app.get("/routes", response_class=HTMLResponse)
async def routes_index(request: Request):
    ship_id = get_current_ship_id(request)
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            """SELECT r.id FROM routes r
               JOIN cruises c ON r.cruise_id = c.id
               WHERE c.ship_id = ?
               ORDER BY COALESCE(r.start_time, r.created_at) DESC LIMIT 1""",
            (ship_id,),
        )
        latest = await cursor.fetchone()
    if latest:
        return RedirectResponse(url=f"/routes/{latest['id']}", status_code=302)
    return templates.TemplateResponse(
        "routes/list.html",
        {"request": request, "active_section": "routes"},
    )


async def _route_prefill(db, cruise):
    """D'où part la prochaine route de cette croisière : (route précédente,
    horamètre du navire). Lu par le formulaire de nouvelle route et rappelé
    sur le bouton « Nouvelle route » de la croisière.

    A leg starts where the previous one ended, with the same engine hours on
    the clock. Highest id = the cruise's latest route, as everywhere else.
    Either column may be NULL when that route has no arrival yet; the form
    then simply opens blank."""
    cursor = await db.execute(
        """SELECT destination_location, motor_hours_end
           FROM routes WHERE cruise_id = ? ORDER BY id DESC LIMIT 1""",
        (cruise["id"],),
    )
    previous = await cursor.fetchone()
    # Première route de la croisière : l'horamètre reprend là où l'a laissé
    # la dernière arrivée enregistrée sur ce navire, toutes croisières
    # confondues — le compteur du moteur, lui, ne repart pas de zéro.
    last_hours = None
    if previous is None:
        cursor = await db.execute(
            "SELECT r.motor_hours_end FROM routes r JOIN cruises c ON r.cruise_id = c.id "
            "WHERE c.ship_id = ? AND r.motor_hours_end IS NOT NULL "
            "ORDER BY COALESCE(r.end_time, r.start_time, r.created_at) DESC, r.id DESC LIMIT 1",
            (cruise["ship_id"],))
        row = await cursor.fetchone()
        last_hours = row[0] if row else None
    return (dict(previous) if previous else None), last_hours


async def _next_start(db, cruise) -> dict:
    """Rappelé sur le bouton « Nouvelle route » de la croisière en cours :
    d'où partira la route et avec quel horamètre, comme son formulaire."""
    previous, last_hours = await _route_prefill(db, cruise)
    return {
        "place": previous["destination_location"] if previous else cruise["departure"],
        "hours": previous["motor_hours_end"] if previous else last_hours,
    }


@app.get("/routes/new", response_class=HTMLResponse)
async def new_route_form(request: Request, cruise_id: int = Query(...)):
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("SELECT * FROM cruises WHERE id = ?", (cruise_id,))
        cruise = await cursor.fetchone()
        previous, last_hours = await _route_prefill(db, cruise) if cruise else (None, None)
    if cruise is None:
        raise HTTPException(status_code=404, detail="Cruise not found")
    return templates.TemplateResponse(
        "new_route.html",
        {
            "request": request,
            "cruise": dict(cruise),
            "previous": previous,
            "last_hours": last_hours,
            "now_hm": datetime.now().strftime("%H:%M"),
            "active_section": "routes",
        },
    )


@app.post("/routes/new")
async def create_route(
    cruise_id: int = Form(...),
    departure_location: Optional[str] = Form(None),
    destination_location: Optional[str] = Form(None),
    name: Optional[str] = Form(None),
    start_time: Optional[str] = Form(None),
    notes: Optional[str] = Form(None),
    motor_hours_start: Optional[float] = Form(None),
):
    async with connect() as db:
        cursor = await db.execute(
            """INSERT INTO routes (cruise_id, name, departure_location, destination_location, start_time, notes, motor_hours_start)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (cruise_id, name or None, departure_location or None, destination_location or None,
             start_time or None, notes or None, motor_hours_start),
        )
        route_id = cursor.lastrowid
        await db.commit()
    # Land on the fresh route rather than on the cruise: it is empty, and the
    # flag makes it offer a first logbook line straight away.
    return RedirectResponse(url=f"/routes/{route_id}?nouvelle=1", status_code=303)


def _minutes_between(start, end) -> Optional[int]:
    """Minutes from one stored timestamp to another (either shape, « T » or
    space), or None when one is missing or unreadable — or the order is wrong."""
    try:
        a = datetime.fromisoformat(str(start)[:19])
        b = datetime.fromisoformat(str(end)[:19])
    except (TypeError, ValueError):
        return None
    if start is None or end is None or b < a:
        return None
    return int((b - a).total_seconds() // 60)


@app.get("/routes/{route_id}", response_class=HTMLResponse)
async def route_detail(request: Request, route_id: int, nouvelle: int = 0, ligne: int = 0):
    """The `nouvelle` flag is set by create_route and only opens the modal that
    offers a first logbook line; it changes nothing else on the page."""
    async with connect() as db:
        db.row_factory = aiosqlite.Row

        cursor = await db.execute(
            f"""SELECT r.*, {ROUTE_NUMBER} AS number, c.name AS cruise_name,
                      {CRUISE_NUMBER} AS cruise_number, c.ship_id AS cruise_ship_id
               FROM routes r LEFT JOIN cruises c ON r.cruise_id = c.id
               WHERE r.id = ?""",
            (route_id,),
        )
        route = await cursor.fetchone()
        if route is None:
            raise HTTPException(status_code=404, detail="Route not found")

        cursor = await db.execute(
            "SELECT * FROM logbook_lines WHERE route_id = ? ORDER BY timestamp ASC",
            (route_id,),
        )
        lines = await cursor.fetchall()
        # Ce dont hérite la fenêtre « Nouvelle ligne ».
        previous = await _previous_conditions(db, route_id)
        # Consommation du moteur (L/h) : le Récapitulatif en estime le gasoil,
        # faute de jauge relevée — mesurée sur les pleins, sinon la réputée.
        consumption = await _consumption(db, route["cruise_ship_id"]) if route["cruise_ship_id"] else None
        # Le prix au litre du dernier plein avant la fin de la route, pour le coût.
        price_date, price = (await _fuel_price(db, route["cruise_ship_id"], route["end_time"])
                             if route["cruise_ship_id"] else (None, None))
        # Gasoil restant estimé à l'arrivée (au départ tant que la route
        # n'est pas arrivée) : la troisième carte du Récapitulatif.
        tank_moment = "à l'arrivée" if route["motor_hours_end"] is not None else "au départ"
        tank = await _tank_at(db, route["cruise_ship_id"],
                              route["motor_hours_end"] if route["motor_hours_end"] is not None
                              else route["motor_hours_start"])
        db.row_factory = aiosqlite.Row

        cursor = await db.execute(
            "SELECT * FROM stopovers WHERE route_id = ? ORDER BY arrival_date ASC",
            (route_id,),
        )
        stopovers = await cursor.fetchall()

        prev_route = None
        next_route = None
        if route["cruise_id"]:
            cursor = await db.execute(
                "SELECT id FROM routes WHERE cruise_id = ? AND id < ? ORDER BY id DESC LIMIT 1",
                (route["cruise_id"], route_id),
            )
            prev_route = await cursor.fetchone()
            cursor = await db.execute(
                "SELECT id FROM routes WHERE cruise_id = ? AND id > ? ORDER BY id ASC LIMIT 1",
                (route["cruise_id"], route_id),
            )
            next_route = await cursor.fetchone()

        # « Croisière en cours » comme sur /cruises/current, le navire pris sur
        # la croisière et non le cookie, comme cruise_detail.
        is_current = bool(route["cruise_id"]) and (
            await _current_cruise_id(db, route["cruise_ship_id"]) == route["cruise_id"]
        )

        cursor = await db.execute("SELECT COUNT(*) FROM track_points WHERE route_id = ?", (route_id,))
        track_count = (await cursor.fetchone())[0]
        reopenable = bool(route["finished"]) and await _reopenable(db, route)
        # Ce que « Rouvrir la route » supprimerait avec l'escale, pour le dire.
        cursor = await db.execute(
            "SELECT COUNT(*) FROM stopover_documents d JOIN stopovers s ON d.stopover_id = s.id"
            " WHERE s.route_id = ?", (route_id,))
        stopover_docs = (await cursor.fetchone())[0]

        ship_id = get_current_ship_id(request)
        cursor = await db.execute(
            "SELECT * FROM todo_items WHERE ship_id = ? AND status != 'Terminé' ORDER BY urgent DESC, id ASC",
            (ship_id,),
        )
        todos = await cursor.fetchall()

    return templates.TemplateResponse(
        "routes/detail.html",
        {
            "request": request,
            "active_section": "routes",
            "route": dict(route),
            "lines": [dict(ln) for ln in lines],
            "stopovers": [dict(s) for s in stopovers],
            "is_current": is_current,
            "prev_route": dict(prev_route) if prev_route else None,
            "next_route": dict(next_route) if next_route else None,
            "todos": [dict(t) for t in todos],
            "ask_new_line": bool(nouvelle),
            "previous": previous,
            "consumption": consumption,
            "fuel_price": price, "fuel_price_date": price_date,
            "tank": tank, "tank_moment": tank_moment,
            "duration_min": _minutes_between(route["start_time"], route["end_time"]),
            "track_count": track_count,
            "reopenable": reopenable,
            "stopover_docs": stopover_docs,
            "open_line": bool(ligne),
            # Rappelé sur le bouton « Nouvelle ligne » : depuis quand rien n'a
            # été écrit au journal de cette route.
            "last_line_min": _minutes_between(
                max((str(ln["timestamp"]).replace("T", " ") for ln in lines if ln["timestamp"]), default=None),
                datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        },
    )


# Listes des menus d'une ligne de journal, partagées par le formulaire complet
# (new_line.html) et la fenêtre « Nouvelle ligne » de la page route. Valeurs
# stockées telles quelles, en français.
LINE_CHOICES = {
    "sea_state": ['Calme', 'Belle', 'Peu Agitée', 'Agitée', 'Forte', 'Très forte',
                  'Grosse', 'Très grosse', 'Énorme'],
    "visibility": ['Bonne', 'Moyenne', 'Mauvaise', 'Très Mauvaise'],
    "sails": ['Moteur', 'GV + Génois', 'GV 1 Ris + Génois', 'GV 2 Ris + Génois',
              'GV + Moteur', '+ Appui Moteur', 'Génois seul', 'GV seule', 'GV + Trinq.',
              'GV 1 Ris + Trinq.', 'GV 2 Ris + Trinq.', 'Trinq. seule', 'À sec'],
    "points_of_sail": ['Près', 'Bon plein', 'Travers', 'Largue', 'Grand largue',
                       'Vent arrière', 'Cape', 'N/A', 'Vent debout'],
}
templates.env.globals["line_choices"] = LINE_CHOICES


async def _previous_conditions(db, route_id: int):
    """Sea state, visibility and sail plan of the route's latest line: eyeballed,
    not measured, so a new line inherits them — see new_line_form."""
    cursor = await db.execute(
        """SELECT sea_state, visibility, sails FROM logbook_lines
           WHERE route_id = ? ORDER BY timestamp DESC, id DESC LIMIT 1""",
        (route_id,),
    )
    row = await cursor.fetchone()
    return dict(row) if row else None


@app.get("/routes/{route_id}/new-line", response_class=HTMLResponse)
async def new_line_form(request: Request, route_id: int, oubliee: int = 0, hors: int = 0):
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            f"""SELECT r.*, {ROUTE_NUMBER} AS number, c.name AS cruise_name
               FROM routes r LEFT JOIN cruises c ON r.cruise_id = c.id
               WHERE r.id = ?""",
            (route_id,),
        )
        route = await cursor.fetchone()
        # Sea state, visibility and sail plan are eyeballed, not measured:
        # SignalK has nothing to say about them, so the form inherits them from
        # the route's latest line. They change slowly, hence the confirmation
        # on save.
        previous = await _previous_conditions(db, route_id)
    if route is None:
        raise HTTPException(status_code=404, detail="Route not found")
    # requests est bloquant : hors de la boucle, sinon l'app entière attend
    # SignalK (jusqu'à 5 s par mesure quand il ne répond pas).
    # Ligne oubliée, datée avant l'arrivée : les capteurs donneraient les
    # valeurs de maintenant, fausses pour cette heure-là. Formulaire vide.
    if oubliee:
        data = None
    else:
        async with connect() as db:
            quille = await _ecart_quille(db, route_id=route_id)
        data = await asyncio.to_thread(get_sensor_data, quille)
    # Ce que les instruments n'ont pas envoyé, pour le dire en haut du
    # formulaire : rien du tout (bandeau) ou quelques mesures (ligne discrète)
    # — 10/12/2026. Pas pour une ligne oubliée, vide exprès.
    manquantes = []
    if data:
        manquantes = [lib for k, lib in SIGNALK_LABELS.items() if k not in data]
        if "lat" not in data:
            manquantes.append("position")
        async with connect() as db:
            trip = await _route_trip(db, route_id, data.get("log"), data.get("trip"))
        # get_sensor_data n'a pas de clé vide ; le gabarit lit data.trip.
        if trip is not None:
            data["trip"] = trip
    return templates.TemplateResponse(
        "routes/new_line.html",
        {
            "request": request,
            "active_section": "routes",
            "data": data,
            "route": dict(route),
            "previous": previous,
            "oubliee": bool(oubliee),
            "hors": bool(hors),
            "sans_donnees": not oubliee and not data,
            "manquantes": manquantes,
        },
    )


@app.post("/routes/{route_id}/new-line")
async def create_line(
    request: Request,
    route_id: int,
    # The form asks for degrees, decimal minutes and a hemisphere; the column
    # keeps signed decimal degrees. _dmm_to_dd is the only place that converts.
    lat_deg: Optional[float] = Form(None),
    lat_min: Optional[float] = Form(None),
    lat_hem: Optional[str] = Form(None),
    lon_deg: Optional[float] = Form(None),
    lon_min: Optional[float] = Form(None),
    lon_hem: Optional[str] = Form(None),
    aws: Optional[float] = Form(None),
    stw: Optional[float] = Form(None),
    sog: Optional[float] = Form(None),
    awa: Optional[float] = Form(None),
    tws: Optional[float] = Form(None),
    twa: Optional[float] = Form(None),
    sea_state: Optional[str] = Form(None),
    visibility: Optional[str] = Form(None),
    water_temp: Optional[float] = Form(None),
    heading: Optional[float] = Form(None),
    cog: Optional[float] = Form(None),
    sails: Optional[str] = Form(None),
    log: Optional[float] = Form(None),
    trip: Optional[float] = Form(None),
    depth: Optional[float] = Form(None),
    points_of_sail: Optional[str] = Form(None),
    pressure: Optional[float] = Form(None),
    visual_pos: Optional[str] = Form(None),
    notes: Optional[str] = Form(None),
    timestamp: Optional[str] = Form(None),
):
    # Ligne oubliée : son heure, choisie dans le formulaire, doit tomber entre
    # le départ et l'arrivée de la route — sinon l'arrivée ne serait plus la
    # fin de la route. Hors de là, retour au formulaire avec l'erreur.
    if timestamp:
        timestamp = timestamp.replace("T", " ")[:16]
        async with connect() as db:
            cursor = await db.execute("SELECT start_time, end_time FROM routes WHERE id = ?", (route_id,))
            bounds = await cursor.fetchone()
        start = (bounds[0] or "").replace("T", " ")[:16] if bounds else ""
        end = (bounds[1] or "").replace("T", " ")[:16] if bounds else ""
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}", timestamp) \
                or (start and timestamp < start) or (end and timestamp > end):
            return RedirectResponse(url=f"/routes/{route_id}/new-line?oubliee=1&hors=1", status_code=303)
        timestamp += ":00"
    await _insert_line(
        route_id,
        timestamp=timestamp or None,
        aws=aws, awa=awa, water_temp=water_temp, heading=heading, cog=cog, log=log,
        trip=trip, depth=depth,
        position_lat=_dmm_to_dd(lat_deg, lat_min, lat_hem),
        position_lon=_dmm_to_dd(lon_deg, lon_min, lon_hem),
        stw=stw, sog=sog, tws=tws, twa=twa, pressure=pressure,
        sea_state=sea_state or None, visibility=visibility or None, sails=sails or None,
        points_of_sail=points_of_sail or None, visual_pos=visual_pos or None,
        notes=notes or None, auteur=_auteur(request),
    )
    return RedirectResponse(url=f"/routes/{route_id}", status_code=303)


def _auteur(request: Request) -> Optional[int]:
    """La fiche équipier de qui écrit : l'auteur d'une ligne du journal."""
    user = getattr(request.state, "user", None)
    return user["crew_member_id"] if user else None


async def _route_trip(db, route_id: int, log, trip):
    """Le Trip d'une nouvelle ligne : la distance depuis le début de la route,
    soit son loch moins celui de la première ligne qui en a un — 0 pour la
    première. Le trip de l'instrument n'est pas remis à zéro à chaque route,
    on ne le garde que faute de loch."""
    cursor = await db.execute(
        "SELECT log FROM logbook_lines WHERE route_id = ? AND log IS NOT NULL"
        " ORDER BY timestamp, id LIMIT 1",
        (route_id,),
    )
    first = await cursor.fetchone()
    if log is None:
        return trip
    if first is None:
        return 0.0
    return round(max(log - first[0], 0), 1)


async def _insert_line(route_id: int, timestamp: Optional[str] = None, auteur: Optional[int] = None, **v):
    """One logbook line, stamped now — or at `timestamp`, a line forgotten
    before the arrival (« Ajouter une ligne oubliée »). Shared by the full form
    (create_line) and the new-line window (create_quick_line); the rounding
    lives here, so both store the same shapes. update_line keeps its own copy
    of it.

    A line stamped now on a route already arrived reopens it (the arrival
    would no longer be its end) — the safety net behind the grey button, for a
    page left open before the arrival. Its stopover stays: only « Rouvrir la
    route » removes it, after confirmation."""
    if v.get("depth") is not None:
        v["depth"] = round(v["depth"], 1)
    # Angles are logged as whole degrees (position lat/lon keep full precision).
    # Pressure too: whole hPa, like a barometer. The field is step="any", so a
    # value pasted with decimals is normalised here rather than refused.
    for key in ("awa", "twa", "heading", "cog", "pressure"):
        if v.get(key) is not None:
            v[key] = round(v[key])
    columns = ("aws", "awa", "water_temp", "heading", "cog", "log", "trip", "depth",
               "position_lat", "position_lon", "stw", "sog", "tws", "twa", "pressure",
               "sea_state", "visibility", "sails", "points_of_sail", "visual_pos", "notes")
    async with connect() as db:
        await db.execute(
            f"INSERT INTO logbook_lines (timestamp, route_id, created_by, created_at, {', '.join(columns)})"
            f" VALUES (?, ?, ?, ?, {', '.join('?' * len(columns))})",
            (timestamp or datetime.now(), route_id, auteur, datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
             *(v.get(c) for c in columns)),
        )
        if timestamp is None:
            await db.execute(
                f"UPDATE routes SET end_time = NULL, finished = 0 WHERE id = ? AND {ROUTE_FINISHED_SQL}",
                (route_id,))
        await db.commit()


@app.get("/api/routes/{route_id}/wind")
async def route_wind(route_id: int):
    """Vent apparent pour la fenêtre « Nouvelle ligne », lu à son ouverture :
    l'allure proposée en découle. signalk = False quand le serveur ne répond
    pas — la fenêtre renvoie alors au formulaire complet."""
    from fastapi.responses import JSONResponse
    reached, awa = await asyncio.to_thread(get_awa)
    return JSONResponse({"signalk": reached, "awa": awa})


@app.post("/routes/{route_id}/quick-line")
async def create_quick_line(
    request: Request,
    route_id: int,
    sea_state: Optional[str] = Form(None),
    visibility: Optional[str] = Form(None),
    sails: Optional[str] = Form(None),
    points_of_sail: Optional[str] = Form(None),
    visual_pos: Optional[str] = Form(None),
    notes: Optional[str] = Form(None),
):
    """La fenêtre « Nouvelle ligne » : on n'y saisit que ce qu'aucun capteur ne
    mesure, le reste est lu sur SignalK *à l'enregistrement*, pour que l'heure,
    la position et le vent soient ceux du même instant. Si rien ne revient
    (SignalK coupé entre l'ouverture et l'envoi), aucune ligne vide n'est
    créée : on renvoie au formulaire complet."""
    async with connect() as db:
        quille = await _ecart_quille(db, route_id=route_id)
    data = await asyncio.to_thread(get_sensor_data, quille)
    if not data:
        return RedirectResponse(url=f"/routes/{route_id}/new-line", status_code=303)
    async with connect() as db:
        data["trip"] = await _route_trip(db, route_id, data.get("log"), data.get("trip"))
    await _insert_line(
        route_id,
        **{k: data.get(k) for k in SIGNALK_LABELS},
        position_lat=data.get("lat"), position_lon=data.get("long"),
        sea_state=sea_state or None, visibility=visibility or None, sails=sails or None,
        points_of_sail=points_of_sail or None, visual_pos=visual_pos or None,
        notes=notes or None, auteur=_auteur(request),
    )
    return RedirectResponse(url=f"/routes/{route_id}", status_code=303)


# ── Map API ───────────────────────────────────────────────────────────────────

# Les points de trace se tracent dans l'ordre où ils ont été enregistrés (id),
# pas par heure : une trace GPX importée peut avoir ses heures à l'envers ou
# des points sans heure (import_gpx), et l'enregistreur écrit dans l'ordre.
ROUTE_COLORS  = ["#2b79c6", "#e74c3c", "#27ae60", "#8e44ad", "#e67e22", "#16a085", "#c0392b", "#2980b9"]
CRUISE_COLORS = ["#e74c3c", "#27ae60", "#8e44ad", "#e67e22", "#16a085", "#2b79c6", "#c0392b", "#f39c12"]


# Une escale est là où on l'a posée à la main (position_lat / position_lon),
# sinon là où finit sa route — le dernier point de la trace, sinon la dernière
# position notée au journal. Sans rien de tout cela, pas de marque.
async def _stopover_markers(db, where: str, params: tuple) -> list:
    cursor = await db.execute(
        f"""SELECT s.id, s.name, s.locality, s.arrival_date, s.departure_date,
                  s.position_lat IS NOT NULL AND s.position_lon IS NOT NULL AS manual,
                  CASE WHEN s.position_lat IS NOT NULL AND s.position_lon IS NOT NULL THEN s.position_lat ELSE COALESCE(
                      (SELECT t.lat FROM track_points t WHERE t.route_id = s.route_id ORDER BY t.id DESC LIMIT 1),
                      (SELECT l.position_lat FROM logbook_lines l WHERE l.route_id = s.route_id
                         AND l.position_lat IS NOT NULL AND l.position_lon IS NOT NULL
                       ORDER BY l.timestamp DESC, l.id DESC LIMIT 1)) END AS lat,
                  CASE WHEN s.position_lat IS NOT NULL AND s.position_lon IS NOT NULL THEN s.position_lon ELSE COALESCE(
                      (SELECT t.lon FROM track_points t WHERE t.route_id = s.route_id ORDER BY t.id DESC LIMIT 1),
                      (SELECT l.position_lon FROM logbook_lines l WHERE l.route_id = s.route_id
                         AND l.position_lat IS NOT NULL AND l.position_lon IS NOT NULL
                       ORDER BY l.timestamp DESC, l.id DESC LIMIT 1)) END AS lon
           FROM stopovers s
           JOIN routes r ON s.route_id = r.id
           JOIN cruises c ON r.cruise_id = c.id
           WHERE {where}
           ORDER BY s.arrival_date, s.id""",
        params,
    )
    marks = []
    for s in await cursor.fetchall():
        if s["lat"] is None or s["lon"] is None:
            continue
        marks.append({
            "id": s["id"], "lat": s["lat"], "lon": s["lon"],
            "name": s["name"] or s["locality"] or "Escale",
            "locality": s["locality"] if s["name"] and s["locality"] != s["name"] else None,
            "position": f"{_lat(s['lat'])}, {_lon(s['lon'])}",
            "manual": bool(s["manual"]),
            "arrival": _datefr(s["arrival_date"]) if s["arrival_date"] else None,
            "departure": _datefr(s["departure_date"]) if s["departure_date"] else None,
        })
    return marks


@app.get("/api/all-cruises/map-data")
async def all_cruises_map_data(request: Request):
    from fastapi.responses import JSONResponse
    ship_id = get_current_ship_id(request)
    async with connect() as db:
        db.row_factory = aiosqlite.Row

        cursor = await db.execute(
            "SELECT id, name FROM cruises WHERE ship_id = ? "
            "ORDER BY COALESCE(start_time, created_at) ASC",
            (ship_id,),
        )
        cruises_meta = await cursor.fetchall()

        cruises = []
        for i, c in enumerate(cruises_meta):
            # Un tronçon par route : relier la fin d'une trace au début de la
            # suivante tirerait un trait droit à travers la terre dès qu'une
            # route manque de trace, ou que sa trace est enregistrée à l'envers.
            cursor = await db.execute(
                """SELECT tp.route_id, tp.lat, tp.lon
                   FROM track_points tp
                   JOIN routes r ON tp.route_id = r.id
                   WHERE r.cruise_id = ?
                   ORDER BY COALESCE(r.start_time, r.created_at), r.id, tp.id""",
                (c["id"],),
            )
            tracks, last_route = [], None
            for p in await cursor.fetchall():
                if p["route_id"] != last_route:
                    tracks.append([])
                    last_route = p["route_id"]
                tracks[-1].append({"lat": p["lat"], "lon": p["lon"]})

            cursor = await db.execute(
                """SELECT l.position_lat AS lat, l.position_lon AS lon
                   FROM logbook_lines l
                   JOIN routes r ON l.route_id = r.id
                   WHERE r.cruise_id = ? AND l.position_lat IS NOT NULL AND l.position_lon IS NOT NULL
                   ORDER BY l.timestamp ASC""",
                (c["id"],),
            )
            log_pts = [{"lat": p["lat"], "lon": p["lon"]} for p in await cursor.fetchall()]

            cruises.append({
                "id": c["id"],
                "name": c["name"] or f"Croisière #{c['id']}",
                "color": CRUISE_COLORS[i % len(CRUISE_COLORS)],
                "tracks": tracks,
                "logbook_points": log_pts,
            })

        stopovers = await _stopover_markers(db, "c.ship_id = ?", (ship_id,))

    return JSONResponse({"cruises": cruises, "stopovers": stopovers})


@app.get("/api/cruises/{cruise_id}/map-data")
async def cruise_map_data(cruise_id: int):
    from fastapi.responses import JSONResponse
    async with connect() as db:
        db.row_factory = aiosqlite.Row

        cursor = await db.execute(
            "SELECT id FROM cruises WHERE id = ?", (cruise_id,)
        )
        if await cursor.fetchone() is None:
            raise HTTPException(status_code=404, detail="Cruise not found")

        cursor = await db.execute(
            "SELECT id, departure_location, destination_location FROM routes WHERE cruise_id = ? ORDER BY id ASC",
            (cruise_id,),
        )
        routes_meta = await cursor.fetchall()

        routes = []
        for i, r in enumerate(routes_meta):
            cursor = await db.execute(
                "SELECT lat, lon, timestamp FROM track_points WHERE route_id = ? ORDER BY id ASC",
                (r["id"],),
            )
            track_pts = [{"lat": p["lat"], "lon": p["lon"]} for p in await cursor.fetchall()]

            cursor = await db.execute(
                """SELECT position_lat AS lat, position_lon AS lon, timestamp
                   FROM logbook_lines
                   WHERE route_id = ? AND position_lat IS NOT NULL AND position_lon IS NOT NULL
                   ORDER BY timestamp ASC""",
                (r["id"],),
            )
            log_pts = [{"lat": p["lat"], "lon": p["lon"]} for p in await cursor.fetchall()]

            name = f"{r['departure_location'] or '?'} → {r['destination_location'] or '?'}"
            routes.append({
                "id": r["id"],
                "name": name,
                "color": ROUTE_COLORS[i % len(ROUTE_COLORS)],
                "track_points": track_pts,
                "logbook_points": log_pts,
            })

        stopovers = await _stopover_markers(db, "c.id = ?", (cruise_id,))

    return JSONResponse({"routes": routes, "stopovers": stopovers})


@app.get("/api/routes/{route_id}/map-data")
async def route_map_data(route_id: int):
    from fastapi.responses import JSONResponse
    async with connect() as db:
        db.row_factory = aiosqlite.Row

        cursor = await db.execute(
            "SELECT lat, lon, timestamp FROM track_points WHERE route_id = ? ORDER BY id ASC",
            (route_id,),
        )
        track_points = [{"lat": r["lat"], "lon": r["lon"], "timestamp": r["timestamp"]} for r in await cursor.fetchall()]

        cursor = await db.execute(
            """SELECT position_lat AS lat, position_lon AS lon, timestamp
               FROM logbook_lines
               WHERE route_id = ? AND position_lat IS NOT NULL AND position_lon IS NOT NULL
               ORDER BY timestamp ASC""",
            (route_id,),
        )
        logbook_points = [{"lat": r["lat"], "lon": r["lon"], "timestamp": r["timestamp"]} for r in await cursor.fetchall()]

    return JSONResponse({"track_points": track_points, "logbook_points": logbook_points})


# ── Tools ─────────────────────────────────────────────────────────────────────

@app.get("/tools", response_class=HTMLResponse)
async def tools_index(request: Request):
    return RedirectResponse(url="/tools/weather", status_code=302)


@app.get("/tools/weather", response_class=HTMLResponse)
async def tools_weather(request: Request):
    ship_id = get_current_ship_id(request)
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        # Dernière position du navire en cours : ligne → route → croisière → navire.
        cursor = await db.execute(
            """SELECT l.position_lat, l.position_lon FROM logbook_lines l
               JOIN routes r ON r.id = l.route_id
               JOIN cruises c ON c.id = r.cruise_id
               WHERE c.ship_id = ?
                 AND l.position_lat IS NOT NULL AND l.position_lon IS NOT NULL
               ORDER BY l.timestamp DESC LIMIT 1""",
            (ship_id,),
        )
        last_pos = await cursor.fetchone()
    lat = last_pos["position_lat"] if last_pos else 43.3
    lon = last_pos["position_lon"] if last_pos else 5.4
    return templates.TemplateResponse(
        "tools/weather.html",
        {"request": request, "active_section": "tools", "lat": lat, "lon": lon},
    )


# ── Baromètre ─────────────────────────────────────────────────────────────────
# Deux parties : en haut, le baromètre enregistreur (meteo_mesures, un relevé
# toutes les 10 minutes) sur 24 h, 48 h ou 7 jours, avec la pression actuelle
# et sa tendance sur 3 heures ; en dessous, l'historique d'une croisière, tiré
# des lignes du journal (quelques relevés par jour de navigation). Les courbes
# sont dessinées en SVG par la page même : rien à charger, il n'y a pas
# d'internet en mer.

BARO_PERIODES = (24, 48, 168)
# Tendance sur 3 heures, en hPa : en deçà de 1, stable ; au-delà de 3, rapide
# (une chute rapide annonce du mauvais temps : alerte).
BARO_STABLE = 1.0
BARO_RAPIDE = 3.0
# Au-delà de 6 hPa en 3 heures, « très rapide » (le terme des bulletins marins) :
# la chute passe au second niveau d'alerte.
BARO_TRES_RAPIDE = 6.0

# Les trois alertes, du bandeau en haut de chaque page (_alerte_baro.html) et
# de la page Baromètre : titre, puis ce qu'elle annonce. La hausse rapide aussi,
# le mistral et la tramontane arrivant souvent avec une pression qui remonte vite.
BARO_ALERTES = {
    "hausse": ("Hausse rapide de la pression", "Risque de vent fort (mistral, tramontane)."),
    "chute1": ("Chute rapide de la pression", "Du mauvais temps est probable dans les heures qui viennent."),
    "chute2": ("Chute très rapide de la pression", "Coup de vent probable."),
}


def _baro_tendance(mesures: list) -> Optional[dict]:
    """Écart de pression entre le dernier relevé et celui d'il y a 3 heures
    (le plus proche, à 20 minutes près). None sans relevé récent (moins de
    30 minutes) ou sans relevé 3 heures avant."""
    avec = [(datetime.fromisoformat(m["timestamp"]), m["pressure"]) for m in mesures if m["pressure"] is not None]
    if not avec:
        return None
    t_fin, p_fin = avec[-1]
    if datetime.now() - t_fin > timedelta(minutes=30):
        return None
    cible = t_fin - timedelta(hours=3)
    t_debut, p_debut = min(avec, key=lambda m: abs(m[0] - cible))
    if abs(t_debut - cible) > timedelta(minutes=20):
        return None
    ecart = round(p_fin - p_debut, 1)
    if abs(ecart) < BARO_STABLE:
        sens, vitesse = "stable", None
    else:
        sens = "hausse" if ecart > 0 else "baisse"
        vitesse = ("très rapide" if abs(ecart) >= BARO_TRES_RAPIDE
                   else "rapide" if abs(ecart) >= BARO_RAPIDE else "lente")
    if abs(ecart) < BARO_RAPIDE:
        alerte = None
    elif ecart > 0:
        alerte = "hausse"
    else:
        alerte = "chute2" if abs(ecart) >= BARO_TRES_RAPIDE else "chute1"
    return {"ecart": ecart, "sens": sens, "vitesse": vitesse, "alerte": alerte,
            "pression": p_fin, "heure": t_fin.strftime("%H:%M")}


# L'alerte en cours, montrée en bandeau sur toutes les pages. Tenue en mémoire
# et recalculée par l'enregistreur après chaque relevé (_maj_alerte_baro),
# plutôt qu'à chaque page : la tendance ne bouge qu'avec un nouveau relevé.
# Quand le niveau change (apparition, aggravation, fin), la révision est
# incrémentée, et les pages ouvertes se rechargent pour l'afficher ou l'ôter.
_alerte_baro: Optional[dict] = None


async def _maj_alerte_baro() -> None:
    global _alerte_baro
    depuis = (datetime.now() - timedelta(hours=4)).strftime("%Y-%m-%dT%H:%M:%S")
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            "SELECT timestamp, pressure FROM meteo_mesures WHERE timestamp >= ? ORDER BY timestamp", (depuis,))
        mesures = [dict(r) for r in await cursor.fetchall()]
    tendance = _baro_tendance(mesures)
    alerte = None
    if tendance and tendance["alerte"]:
        titre, conseil = BARO_ALERTES[tendance["alerte"]]
        alerte = {"niveau": tendance["alerte"], "titre": titre, "conseil": conseil,
                  "ecart": tendance["ecart"], "pression": tendance["pression"], "heure": tendance["heure"]}
    avant = _alerte_baro["niveau"] if _alerte_baro else None
    _alerte_baro = alerte
    if (alerte["niveau"] if alerte else None) != avant:
        _bump_revision()


templates.env.globals["alerte_baro"] = lambda: _alerte_baro
templates.env.globals["baro_alertes"] = BARO_ALERTES


@app.get("/tools/barometer", response_class=HTMLResponse)
async def tools_barometer(request: Request, h: int = 48, croisiere: Optional[int] = None):
    h = h if h in BARO_PERIODES else 48
    ship_id = get_current_ship_id(request)
    depuis = (datetime.now() - timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:%S")
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            "SELECT timestamp, pressure, water_temp FROM meteo_mesures WHERE timestamp >= ? ORDER BY timestamp",
            (depuis,),
        )
        mesures = [dict(m) for m in await cursor.fetchall()]
        cursor = await db.execute(
            "SELECT timestamp, pressure, water_temp FROM meteo_mesures ORDER BY timestamp DESC LIMIT 1")
        derniere = await cursor.fetchone()
        derniere = dict(derniere) if derniere else None

        # Croisières du navire, la plus récente d'abord, avec le nombre de
        # relevés du journal de chacune.
        cursor = await db.execute(
            """SELECT c.id, c.name, c.start_time,
                       (SELECT COUNT(*) FROM logbook_lines l JOIN routes r ON r.id = l.route_id
                        WHERE r.cruise_id = c.id AND (l.pressure IS NOT NULL OR l.water_temp IS NOT NULL)) AS releves
                FROM cruises c WHERE c.ship_id = ? ORDER BY COALESCE(c.start_time, c.created_at) DESC, c.id DESC""",
            (ship_id,),
        )
        croisieres = [dict(c) for c in await cursor.fetchall()]
        ids = {c["id"] for c in croisieres}
        if croisiere not in ids:
            # Par défaut : la croisière en cours (ou la dernière), sinon, si
            # elle n'a aucun relevé, la plus récente qui en a.
            croisiere = await _default_cruise_id(db, ship_id)
            if not next((c["releves"] for c in croisieres if c["id"] == croisiere), 0):
                croisiere = next((c["id"] for c in croisieres if c["releves"]), croisiere)
        journal = []
        if croisiere:
            cursor = await db.execute(
                """SELECT l.timestamp, l.pressure, l.water_temp FROM logbook_lines l
                   JOIN routes r ON r.id = l.route_id
                   WHERE r.cruise_id = ? AND (l.pressure IS NOT NULL OR l.water_temp IS NOT NULL)
                   ORDER BY l.timestamp""",
                (croisiere,),
            )
            journal = [dict(l) for l in await cursor.fetchall()]
    recente = derniere and datetime.now() - datetime.fromisoformat(derniere["timestamp"]) <= timedelta(minutes=30)
    return templates.TemplateResponse(
        "tools/barometer.html",
        {"request": request, "active_section": "tools", "h": h, "periodes": BARO_PERIODES,
         "mesures": mesures, "releve": derniere, "recente": recente,
         "tendance": _baro_tendance(mesures), "intervalle": METEO_INTERVAL,
         "croisieres": croisieres, "croisiere": croisiere, "journal": journal},
    )


@app.get("/tools/chart", response_class=HTMLResponse)
async def tools_chart(request: Request):
    return templates.TemplateResponse(
        "tools/chart.html",
        {"request": request, "active_section": "tools"},
    )


# Outils › Ressources (08/12/2026) : des documents de référence, consultés à
# bord sans internet. Une page par document, templates/tools/ressources/<slug>.html
# (étendant _page.html) ; en ajouter un = son gabarit + une entrée ici. La page
# Ressources les montre en tuiles, par rubrique (19/12/2026) : `rubrique` doit
# figurer dans RUBRIQUES_RESSOURCES (leur ordre à l'écran ; dans une rubrique,
# l'ordre de cette liste-ci, choisi par l'utilisateur), `icone` nommer un
# dessin de la macro icone_ressource (templates/tools/ressources/_icones.html),
# `urgence` teinte la tuile en rouge (l'Appel VHF, à trouver d'un coup d'œil).
# L'APPEL VHF RESTE TOUJOURS EN PREMIÈRE POSITION (règle de l'utilisateur,
# 19/12/2026) : c'est le document d'urgence. Une rubrique ou une ressource
# ajoutée se place après lui — Radio reste la première rubrique, la VHF la
# première ressource de RESSOURCES.
RUBRIQUES_RESSOURCES = ["Radio", "Météo"]
RESSOURCES = [
    {"slug": "vhf", "title": "Appel VHF", "rubrique": "Radio", "icone": "vhf", "urgence": True,
     "summary": "canaux, MAYDAY, PAN PAN, SÉCURITÉ, appel ASN — avec le nom, l'indicatif et la position du navire"},
    {"slug": "alphabet", "title": "Alphabet radio", "rubrique": "Radio", "icone": "alphabet",
     "summary": "épeler à la radio : lettres et chiffres, avec leur prononciation"},
    {"slug": "beaufort", "title": "Échelle de Beaufort", "rubrique": "Météo", "icone": "vent",
     "summary": "force du vent, vitesse en nœuds, état de la mer, effets à terre"},
]


async def _ressource_vhf(request: Request) -> dict:
    """La fiche « Appel VHF » : le navire courant (nom, indicatif, MMSI,
    immatriculation) et la dernière position du journal de bord, avec son
    heure. Celle du GPS (SignalK) arrive ensuite, lue par la page elle-même
    (/tools/resources/vhf/position) : SignalK muet faisait attendre la page
    trois secondes."""
    ship_id = get_current_ship_id(request)
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        ship = await _fetch_ship(db, ship_id)
        cursor = await db.execute(
            """SELECT l.position_lat, l.position_lon, l.timestamp FROM logbook_lines l
               JOIN routes r ON r.id = l.route_id JOIN cruises c ON c.id = r.cruise_id
               WHERE c.ship_id = ? AND l.position_lat IS NOT NULL AND l.position_lon IS NOT NULL
               ORDER BY l.timestamp DESC LIMIT 1""",
            (ship["id"] if ship else ship_id,),
        )
        derniere = await cursor.fetchone()
        # Personnes à bord : l'équipage de la croisière en cours encore embarqué.
        a_bord = None
        cruise_id = await _current_cruise_id(db, ship["id"]) if ship else None
        if cruise_id:
            today = datetime.now().strftime("%Y-%m-%d")
            cursor = await db.execute(
                """SELECT COUNT(*) FROM cruise_crew WHERE cruise_id = ?
                   AND (embark_date IS NULL OR embark_date <= ?)
                   AND (disembark_date IS NULL OR disembark_date > ?)""",
                (cruise_id, today, today),
            )
            a_bord = (await cursor.fetchone())[0] or None
    position = None
    if derniere:
        position = {"lat": derniere["position_lat"], "lon": derniere["position_lon"],
                    "source": "journal", "heure": derniere["timestamp"]}
    return {"navire": dict(ship) if ship else None, "position": position, "a_bord": a_bord}


def _ressources_ordre() -> list:
    """Les ressources dans l'ordre des tuiles : par rubrique
    (RUBRIQUES_RESSOURCES ; une rubrique absente de la liste à la fin), puis
    dans l'ordre de RESSOURCES (l'Appel VHF d'abord, choix de l'utilisateur,
    19/12/2026)."""
    def cle(r):
        rub = r.get("rubrique") or ""
        rang = RUBRIQUES_RESSOURCES.index(rub) if rub in RUBRIQUES_RESSOURCES else len(RUBRIQUES_RESSOURCES)
        return (rang, _fold(rub))
    return sorted(RESSOURCES, key=cle)   # sorted est stable : l'ordre de la liste reste


def _ressources_rubriques() -> list:
    """Les tuiles de la page Ressources : [(rubrique, [ressources…]), …]."""
    groupes = []
    for r in _ressources_ordre():
        rub = r.get("rubrique") or "Divers"
        if not groupes or groupes[-1][0] != rub:
            groupes.append((rub, []))
        groupes[-1][1].append(r)
    return groupes


@app.get("/tools/resources/vhf/position")
async def tools_resource_vhf_position():
    """La position du GPS du bord pour la fiche « Appel VHF », déjà écrite
    comme à l'écran ; {} quand SignalK ne répond pas."""
    vivante = await _boat_position()
    if not vivante:
        return JSONResponse({})
    return JSONResponse({"lat": _lat(vivante[0]), "lon": _lon(vivante[1])})


@app.get("/tools/resources", response_class=HTMLResponse)
async def tools_resources(request: Request):
    return templates.TemplateResponse(
        "tools/ressources/index.html",
        {"request": request, "active_section": "tools", "rubriques": _ressources_rubriques()},
    )


@app.get("/tools/resources/{slug}", response_class=HTMLResponse)
async def tools_resource(request: Request, slug: str):
    ressource = next((r for r in RESSOURCES if r["slug"] == slug), None)
    if ressource is None:
        raise HTTPException(status_code=404, detail="Ressource inconnue")
    extra = await _ressource_vhf(request) if slug == "vhf" else {}
    return templates.TemplateResponse(
        f"tools/ressources/{slug}.html",
        {"request": request, "active_section": "tools", "ressource": ressource,
         "rubriques": _ressources_rubriques(), **extra},
    )


# ── Gallery ───────────────────────────────────────────────────────────────────

# ── Carnet de voyage ──────────────────────────────────────────────────────────
#
# L'ancienne galerie. Des publications — un texte, des photos, ou les deux —
# rangées par croisière, l'auteur étant l'équipier connecté. La page s'ouvre
# sur la croisière en cours ; un menu en choisit une autre ou « Voir tout ».
# Chacun corrige ses propres publications ; supprimer reste à l'Amiral (grille
# des droits, rubrique « carnet »).
#
# Les photos arrivent déjà réduites par le navigateur, qui a lu avant cela leur
# position et leur heure de prise de vue (EXIF) — la réduction les efface — et
# les envoie dans des champs à part. Sans position dans la photo, celle du
# bateau (SignalK) au moment de publier.

CARNET_MAX_PHOTOS = 20


@app.get("/gallery", include_in_schema=False)
async def gallery_redirect():
    return RedirectResponse(url="/carnet", status_code=301)


async def _boat_position() -> Optional[tuple]:
    """Position du bateau (SignalK), ou None. Trois secondes au plus : hors
    couverture ou serveur éteint, la publication ne doit pas attendre."""
    try:
        return await asyncio.wait_for(asyncio.to_thread(get_position), timeout=3)
    except Exception:
        return None


# ── Lieu des photos ──
# Le nom du lieu d'une photo vient de Nominatim (OpenStreetMap), à partir de sa
# position. Jamais pendant la publication : à bord, Internet manque souvent, et
# publier ne doit pas attendre. Une tâche de fond cherche les photos dont place
# est NULL, après chaque publication et au démarrage ; hors ligne, elles restent
# NULL et seront reprises à la fois suivante. Rien trouvé (en mer) : '', pour ne
# pas redemander. Nominatim demande une requête par seconde au plus, et un
# User-Agent qui identifie l'app.
NOMINATIM_URL = "https://nominatim.openstreetmap.org/reverse"
NOMINATIM_AGENT = "NautiBook/1.0 (carnet de bord)"
PLACE_KEYS = ("village", "town", "city", "hamlet", "island", "municipality", "county", "state")
_place_cache: dict = {}
_place_task: Optional[asyncio.Task] = None


def _place_name(lat: float, lon: float) -> Optional[str]:
    """Nom du lieu le plus proche ; '' si Nominatim n'en connaît pas, None
    s'il n'a pas répondu (hors ligne)."""
    key = (round(lat, 3), round(lon, 3))      # ~100 m : les photos d'un même endroit
    if key in _place_cache:
        return _place_cache[key]
    try:
        resp = requests.get(NOMINATIM_URL, timeout=5, headers={"User-Agent": NOMINATIM_AGENT},
                            params={"format": "jsonv2", "lat": lat, "lon": lon, "zoom": 14,
                                    "accept-language": "fr"})
        resp.raise_for_status()
        data = resp.json()
    except Exception:
        return None
    # « Unable to geocode » : rien à cet endroit (la pleine mer). Toute autre
    # réponse sans adresse — un refus passager, une limite atteinte — se retente.
    if data.get("error") == "Unable to geocode":
        name = ""
    elif not data.get("address"):
        return None
    else:
        address = data["address"]
        name = next((address[k] for k in PLACE_KEYS if address.get(k)), "")
    _place_cache[key] = name
    return name


async def _fill_carnet_places():
    try:
        while True:
            async with connect() as db:
                cursor = await db.execute(
                    "SELECT id, lat, lon FROM carnet_photos WHERE place IS NULL AND lat IS NOT NULL ORDER BY id")
                rows = await cursor.fetchall()
            if not rows:
                return
            for photo_id, lat, lon in rows:
                cached = (round(lat, 3), round(lon, 3)) in _place_cache
                name = await asyncio.to_thread(_place_name, lat, lon)
                if name is None:
                    return                            # hors ligne : à la prochaine fois
                async with connect() as db:
                    await db.execute("UPDATE carnet_photos SET place = ? WHERE id = ?", (name, photo_id))
                    await db.commit()
                if not cached:
                    await asyncio.sleep(1.5)
    except Exception as e:
        print(f"Lieu des photos : {e}")


def _start_place_lookup():
    """Lance la recherche des lieux, sauf si elle tourne déjà."""
    global _place_task
    if _place_task is None or _place_task.done():
        _place_task = asyncio.create_task(_fill_carnet_places())


def _float_or_none(value):
    try:
        return float(value) if value not in (None, "") else None
    except ValueError:
        return None


async def _store_carnet_photos(db, entry_id: int, files: List[UploadFile], lats, lons, takens,
                               start: int = 0, position_bateau: bool = True) -> int:
    """Enregistre les photos d'une publication. Renvoie le nombre gardé.
    position_bateau=False : une photo sans position n'en reçoit pas (une
    publication d'un jour passé — le bateau n'est plus où elle a été prise)."""
    files = [f for f in files if f and f.filename][:CARNET_MAX_PHOTOS]
    if not files:
        return 0
    boat = None
    kept = 0
    for i, upload in enumerate(files):
        path = await _save_upload(upload, IMG_SUFFIXES, CARNET_SUBDIR, DOC_MAX_BYTES)
        if not path:
            continue
        lat = _float_or_none(lats[i] if i < len(lats) else None)
        lon = _float_or_none(lons[i] if i < len(lons) else None)
        source = "photo" if lat is not None and lon is not None else None
        if source is None and position_bateau:
            if boat is None:
                boat = await _boat_position() or ()
            if boat:
                lat, lon, source = boat[0], boat[1], "bateau"
        taken = (takens[i] if i < len(takens) else None) or None
        await db.execute(
            "INSERT INTO carnet_photos (entry_id, photo_path, lat, lon, geo_source, taken_at, position) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (entry_id, path, lat if source else None, lon if source else None, source, taken, start + i),
        )
        kept += 1
    return kept


@app.get("/carnet", response_class=HTMLResponse)
async def carnet(request: Request, croisiere: Optional[str] = None, edit: Optional[int] = None,
                 jour: Optional[str] = None):
    ship_id = get_current_ship_id(request)
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        ship = await _fetch_ship(db, ship_id)
        current = await _current_cruise_id(db, ship_id)
        default = await _default_cruise_id(db, ship_id)
        cursor = await db.execute(
            "SELECT id, name, start_time FROM cruises WHERE ship_id = ? "
            "ORDER BY COALESCE(start_time, created_at) DESC", (ship_id,))
        cruises = [dict(c) for c in await cursor.fetchall()]
        # « tout », un id de croisière du navire, ou par défaut celle en cours
        # (à défaut, la dernière).
        voir_tout = croisiere == "tout"
        selected = None if voir_tout else (
            int(croisiere) if croisiere and croisiere.isdigit()
            and any(c["id"] == int(croisiere) for c in cruises) else default)
        where, args = "e.ship_id = ?", [ship_id]
        if not voir_tout:
            where += " AND e.cruise_id IS ?"
            args.append(selected)
        cursor = await db.execute(
            f"""SELECT e.*, c.name AS cruise_name, m.first_name, m.last_name, m.photo_path AS author_photo, m.photo_crop AS author_crop
                FROM carnet_entries e
                LEFT JOIN cruises c ON e.cruise_id = c.id
                LEFT JOIN crew_members m ON e.crew_member_id = m.id
                WHERE {where} ORDER BY e.created_at DESC, e.id DESC""", args)
        entries = [dict(e) for e in await cursor.fetchall()]
        # Les nouveaux commentaires depuis la dernière visite, puis la visite
        # notée : la pastille de cette page est déjà à zéro.
        user = _template_user(request)
        nouveaux = await _carnet_nouveaux(db, user["crew_member_id"] if user else None, ship_id)
        request.state.carnet_nouveaux = 0
        if entries:
            ids = [e["id"] for e in entries]
            cursor = await db.execute(
                f"SELECT * FROM carnet_photos WHERE entry_id IN ({','.join('?' * len(ids))}) "
                "ORDER BY entry_id, position, id", ids)
            photos = {}
            for p in await cursor.fetchall():
                photos.setdefault(p["entry_id"], []).append(dict(p))
            for e in entries:
                e["photos"] = photos.get(e["id"], [])
            cursor = await db.execute(
                f"""SELECT k.*, m.first_name, m.last_name, m.photo_path AS author_photo, m.photo_crop AS author_crop
                    FROM carnet_comments k LEFT JOIN crew_members m ON k.crew_member_id = m.id
                    WHERE k.entry_id IN ({','.join('?' * len(ids))}) ORDER BY k.created_at, k.id""", ids)
            comments = {}
            for k in await cursor.fetchall():
                comments.setdefault(k["entry_id"], []).append(dict(k))
            for e in entries:
                e["comments"] = comments.get(e["id"], [])
    # Le texte en morceaux, photos placées par « [photo N] » comprises ; les
    # autres restent en grille sous le texte.
    for e in entries:
        e["morceaux"] = _morceaux(e["text"], e.get("photos", []))
        placees = {m["photo"]["id"] for m in e["morceaux"] if "photo" in m}
        e["photos_libres"] = [p for p in e.get("photos", []) if p["id"] not in placees]
    # Regroupées par jour, dans l'ordre de la liste.
    days = []
    for e in entries:
        day = (e["created_at"] or "")[:10]
        if not days or days[-1]["day"] != day:
            days.append({"day": day, "entries": []})
        days[-1]["entries"].append(e)
    # ?jour=AAAA-MM-JJ (le bouton « Carnets » d'une route, 03/12/2026) : la
    # page s'ouvre sur ce jour (#jour-…). Sans entrée ce jour-là, un repère
    # « Rien ce jour-là » prend sa place entre la précédente et la suivante
    # (liste du plus récent au plus ancien).
    if jour and re.fullmatch(r"\d{4}-\d{2}-\d{2}", jour) and all(d["day"] != jour for d in days):
        rang = next((i for i, d in enumerate(days) if d["day"] < jour), len(days))
        days.insert(rang, {"day": jour, "entries": [], "absent": True})
    user = _template_user(request)
    return templates.TemplateResponse(
        "carnet/index.html",
        {"request": request, "active_section": "gallery",
         "current_ship": dict(ship) if ship else None,
         "cruises": cruises, "current_cruise": current, "default_cruise": default, "selected": selected, "voir_tout": voir_tout,
         "days": days, "editing": edit, "jour": jour, "aujourdhui": date.today().isoformat(),
         "nouveaux": nouveaux, "nouveaux_ids": {k["id"] for k in nouveaux},
         "my_crew_id": user["crew_member_id"] if user else None,
         "max_photos": CARNET_MAX_PHOTOS, "max_bytes": DOC_MAX_BYTES},
    )


# ── Import d'un journal Diarly dans le carnet ──
# Voir import_diarly. Le zip envoyé attend dans DIARLY_TMP/<jeton>.zip entre
# l'aperçu (croisière proposée pour chaque entrée, à corriger ou ignorer) et
# la confirmation, comme les fichiers GPX. Sur le navire courant ; l'auteur
# est la fiche de celui qui importe. Une entrée déjà dans le carnet (même
# navire, même jour, même texte) est proposée « ignorée » et sautée à
# l'écriture : réimporter le même export ne double rien.
DIARLY_TMP = Path(tempfile.gettempdir()) / "nautibook-diarly"
DIARLY_MAX_BYTES = 2 * 1024 * 1024 * 1024
DIARLY_EXTRAIT = 160


async def _diarly_cruises(db, ship_id: int) -> list:
    db.row_factory = aiosqlite.Row
    cursor = await db.execute(
        "SELECT id, name, start_time AS start, end_time AS end FROM cruises c WHERE ship_id = ? "
        f"ORDER BY {CRUISE_ORDER}", (ship_id,))
    return [dict(c) for c in await cursor.fetchall()]


async def _diarly_deja(db, ship_id: int, entree: dict) -> bool:
    """Même navire, même jour, même texte — marques « [photo N] » mises à
    part, l'import d'avant ne les écrivant pas."""
    cursor = await db.execute(
        "SELECT text FROM carnet_entries WHERE ship_id = ? AND substr(created_at, 1, 10) = ?",
        (ship_id, entree["jour"]))
    cible = _sans_marques_photo(entree["texte"])
    return any(_sans_marques_photo(r[0]) == cible for r in await cursor.fetchall())


async def _diarly_page(request, **context):
    ship_id = get_current_ship_id(request)
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        ship = await _fetch_ship(db, ship_id)
        cruises = await _diarly_cruises(db, ship_id)
    return templates.TemplateResponse("carnet/import.html", {
        "request": request, "active_section": "gallery", "current_ship": dict(ship) if ship else None,
        "cruises": cruises, **context})


def _diarly_menage():
    """Les exports d'un aperçu jamais confirmé, au-delà d'un jour."""
    DIARLY_TMP.mkdir(exist_ok=True)
    for vieux in DIARLY_TMP.iterdir():
        if time.time() - vieux.stat().st_mtime > 86400:
            vieux.unlink(missing_ok=True)


@app.get("/carnet/import", response_class=HTMLResponse)
async def carnet_import_form(request: Request):
    return await _diarly_page(request)


@app.post("/carnet/import", response_class=HTMLResponse)
async def carnet_import_check(request: Request, fichier: Optional[UploadFile] = File(None)):
    """Lit l'export et montre l'aperçu : rien n'est écrit."""
    if not (fichier and fichier.filename):
        return await _diarly_page(request, erreur="Choisissez le zip exporté de Diarly.")
    await asyncio.to_thread(_diarly_menage)
    jeton = secrets.token_hex(16)
    chemin = DIARLY_TMP / f"{jeton}.zip"

    def copier():
        with open(chemin, "wb") as sortie:
            shutil.copyfileobj(fichier.file, sortie, 1024 * 1024)
    await asyncio.to_thread(copier)
    if chemin.stat().st_size > DIARLY_MAX_BYTES:
        chemin.unlink(missing_ok=True)
        return await _diarly_page(request, erreur="Ce fichier est trop volumineux.")
    try:
        entrees = await asyncio.to_thread(import_diarly.lire, chemin)
    except import_diarly.DiarlyErreur as e:
        chemin.unlink(missing_ok=True)
        return await _diarly_page(request, erreur=str(e))
    ship_id = get_current_ship_id(request)
    async with connect() as db:
        cruises = await _diarly_cruises(db, ship_id)
        for e in entrees:
            e["deja"] = await _diarly_deja(db, ship_id, e)
            e["cruise_id"] = None if e["deja"] else import_diarly.proposer(e["jour"], cruises)
            sans_lieu = "\n".join(l for l in (e["texte"] or "").splitlines() if not l.startswith("📍"))
            e["extrait"] = re.sub(r"\s+", " ", sans_lieu.replace("**", "")).strip()
            e["lieu"] = next((l[2:].strip() for l in (e["texte"] or "").splitlines() if l.startswith("📍")), None)
    journaux = sorted({e["journal"] for e in entrees})
    return await _diarly_page(request, entrees=entrees, jeton=jeton, journaux=journaux,
                              nom_fichier=fichier.filename, extrait_max=DIARLY_EXTRAIT)


@app.post("/carnet/import/confirm", response_class=HTMLResponse)
async def carnet_import_confirm(request: Request):
    """Écrit les entrées retenues, chacune dans la croisière choisie, avec ses
    photos copiées dans IMG/Carnet/."""
    form = await request.form()
    jeton = form.get("jeton") or ""
    chemin = DIARLY_TMP / f"{jeton}.zip"
    if not GPX_TOKEN_RE.match(jeton) or not chemin.is_file():
        return await _diarly_page(request, erreur="L'export n'est plus disponible : envoyez-le de nouveau.")
    entrees = await asyncio.to_thread(import_diarly.lire, chemin)
    ship_id = get_current_ship_id(request)
    user = _template_user(request)
    auteur = user["crew_member_id"] if user else None
    dossier = IMG_DIR / CARNET_SUBDIR
    dossier.mkdir(parents=True, exist_ok=True)
    resultat = {"entrees": 0, "photos": 0, "deja": 0}
    async with connect() as db:
        cruises = {c["id"] for c in await _diarly_cruises(db, ship_id)}
        for i, e in enumerate(entrees):
            try:
                cid = int(form.get(f"cruise_{i}") or 0)
            except ValueError:
                continue
            if cid not in cruises:
                continue
            if await _diarly_deja(db, ship_id, e):
                resultat["deja"] += 1
                continue
            cursor = await db.execute(
                "INSERT INTO carnet_entries (ship_id, cruise_id, crew_member_id, text, created_at) VALUES (?, ?, ?, ?, ?)",
                (ship_id, cid, auteur, e["texte"], e["horodatage"]))
            entry_id = cursor.lastrowid
            for position, p in enumerate(e["photos"]):
                source = PurePosixPath(p["chemin"])
                stem = re.sub(r"[^A-Za-z0-9_-]+", "-", source.stem).strip("-")[:40] or "photo"
                nom = f"{e['jour'].replace('-', '')}-diarly_{stem}{source.suffix.lower()}"
                n = 1
                while (dossier / nom).exists():
                    nom = f"{e['jour'].replace('-', '')}-diarly_{stem}-{n}{source.suffix.lower()}"
                    n += 1
                data = await asyncio.to_thread(import_diarly.photo, chemin, p["chemin"])
                await asyncio.to_thread((dossier / nom).write_bytes, data)
                await db.execute(
                    "INSERT INTO carnet_photos (entry_id, photo_path, lat, lon, geo_source, taken_at, position, place) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (entry_id, f"{IMG_URL}/{CARNET_SUBDIR}/{nom}", p["lat"], p["lon"],
                     "photo" if p["lat"] is not None else None, e["jour"], position, p["lieu"]))
                resultat["photos"] += 1
            resultat["entrees"] += 1
        await db.commit()
    chemin.unlink(missing_ok=True)
    _start_place_lookup()
    return await _diarly_page(request, resultat=resultat)


@app.post("/carnet/new")
async def carnet_new(request: Request, text: Optional[str] = Form(None), cruise_id: Optional[str] = Form(None),
                     photo_files: List[UploadFile] = File(default=[]),
                     photo_lat: List[str] = Form(default=[]), photo_lon: List[str] = Form(default=[]),
                     photo_taken: List[str] = Form(default=[]), back: Optional[str] = Form(None),
                     jour: Optional[str] = Form(None)):
    """jour (AAAA-MM-JJ, passé ou aujourd'hui) : une publication pour un jour
    resté vide, depuis « Créer une entrée pour le … ? » du carnet (03/12/2026) ;
    datée de 20:00, l'heure des entrées sans heure de l'import Diarly."""
    ship_id = get_current_ship_id(request)
    try:
        jour = date.fromisoformat(jour.strip()) if jour else None
    except ValueError:
        jour = None
    if jour and jour > date.today():
        jour = None
    user = _template_user(request)
    text = (text or "").strip() or None
    has_photo = any(f and f.filename for f in photo_files)
    if not text and not has_photo:
        return RedirectResponse(url=_safe_next(back, "/carnet"), status_code=303)
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        # La croisière doit être une du navire ; à défaut, celle en cours, ou la dernière.
        cid = int(cruise_id) if cruise_id and cruise_id.isdigit() else None
        if cid is not None:
            cursor = await db.execute("SELECT 1 FROM cruises WHERE id = ? AND ship_id = ?", (cid, ship_id))
            if not await cursor.fetchone():
                cid = None
        if cid is None:
            cid = await _default_cruise_id(db, ship_id)
        now = f"{jour.isoformat()} 20:00:00" if jour else datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        cursor = await db.execute(
            "INSERT INTO carnet_entries (ship_id, cruise_id, crew_member_id, text, created_at) VALUES (?, ?, ?, ?, ?)",
            (ship_id, cid, user["crew_member_id"] if user else None, text, now),
        )
        entry_id = cursor.lastrowid
        kept = await _store_carnet_photos(db, entry_id, photo_files, photo_lat, photo_lon, photo_taken,
                                          position_bateau=jour is None)
        if not text and not kept:
            await db.execute("DELETE FROM carnet_entries WHERE id = ?", (entry_id,))
        await db.commit()
    _start_place_lookup()
    return RedirectResponse(url=_safe_next(back, "/carnet") + f"#publication-{entry_id}", status_code=303)


async def _own_entry(db, request, entry_id: int):
    """La publication, si l'utilisateur peut la corriger : la sienne, ou
    n'importe laquelle pour l'Amiral."""
    cursor = await db.execute("SELECT id, crew_member_id FROM carnet_entries WHERE id = ?", (entry_id,))
    entry = await cursor.fetchone()
    if entry is None:
        raise HTTPException(status_code=404, detail="Publication introuvable")
    user = _template_user(request)
    if not (user and (user["rank"] == "amiral" or user["crew_member_id"] == entry[1])):
        raise HTTPException(status_code=403, detail="Seul son auteur peut corriger une publication")
    return entry


@app.post("/carnet/{entry_id}/edit")
async def carnet_edit(request: Request, entry_id: int, text: Optional[str] = Form(None),
                      photo_files: List[UploadFile] = File(default=[]),
                      photo_lat: List[str] = Form(default=[]), photo_lon: List[str] = Form(default=[]),
                      photo_taken: List[str] = Form(default=[]), cruise_id: Optional[str] = Form(None),
                      created_at: Optional[str] = Form(None), back: Optional[str] = Form(None)):
    """Correction par son auteur : le texte, la croisière, et des photos en
    plus. Retirer une photo passe par carnet_photo_remove. L'Amiral seul
    corrige aussi l'horodatage (created_at, case datetime-local : son « T »
    redevient l'espace des valeurs stockées) ; une case vide ou illisible
    le laisse tel quel."""
    async with connect() as db:
        await _own_entry(db, request, entry_id)
        user = _template_user(request)
        if created_at and user and user["rank"] == "amiral":
            try:
                stamp = datetime.fromisoformat(created_at.strip()).strftime("%Y-%m-%d %H:%M:%S")
            except ValueError:
                stamp = None
            if stamp:
                await db.execute("UPDATE carnet_entries SET created_at = ? WHERE id = ?", (stamp, entry_id))
        # La croisière doit être une du navire de la publication ; sinon elle
        # ne change pas.
        cursor = await db.execute(
            "SELECT c.id FROM cruises c JOIN carnet_entries e ON e.ship_id = c.ship_id "
            "WHERE e.id = ? AND c.id = ?",
            (entry_id, int(cruise_id) if cruise_id and cruise_id.isdigit() else None))
        row = await cursor.fetchone()
        cid = row[0] if row else None
        await db.execute("UPDATE carnet_entries SET text = ?, cruise_id = COALESCE(?, cruise_id), updated_at = ? "
                         "WHERE id = ?",
                         ((text or "").strip() or None, cid, datetime.now().strftime("%Y-%m-%d %H:%M:%S"), entry_id))
        cursor = await db.execute("SELECT COALESCE(MAX(position), -1) + 1 FROM carnet_photos WHERE entry_id = ?", (entry_id,))
        start = (await cursor.fetchone())[0]
        await _store_carnet_photos(db, entry_id, photo_files, photo_lat, photo_lon, photo_taken, start)
        await db.commit()
    _start_place_lookup()
    # Le retour est l'adresse de la page en correction : sans edit=, sinon la
    # publication se rouvrirait en correction une fois enregistrée.
    back = re.sub(r"[?&]$", "", re.sub(r"([?&])edit=\d+&?", r"\1", _safe_next(back, "/carnet")))
    # Changée de croisière, la publication n'est plus dans le carnet affiché :
    # on suit celle-ci, sauf depuis « Voir tout », qui la montre de toute façon.
    if cid is not None and "croisiere=tout" not in back:
        back = f"/carnet?croisiere={cid}"
    return RedirectResponse(url=back + f"#publication-{entry_id}", status_code=303)


@app.post("/carnet/{entry_id}/remove")
async def carnet_delete(request: Request, entry_id: int, back: Optional[str] = Form(None)):
    """Suppression d'une publication : par son auteur, ou par l'Amiral
    (09/12/2026 ; l'Amiral seul auparavant). « remove » et non « delete »,
    comme pour les photos : delete exigerait carnet.supprimer avant que le
    gestionnaire puisse vérifier l'auteur. Ses photos partent de la base avec
    elle ; les fichiers restent dans IMG/Carnet/, comme partout."""
    async with connect() as db:
        await _own_entry(db, request, entry_id)
        await db.execute("DELETE FROM carnet_entries WHERE id = ?", (entry_id,))
        await db.commit()
    return RedirectResponse(url=_safe_next(back, "/carnet"), status_code=303)


# ── Nouveaux commentaires ──
# Ceux qui concernent quelqu'un (choix de l'utilisateur, 25/11/2026) : sous
# ses propres publications, ou sous celles qu'il a déjà commentées ; postés ou
# modifiés par un autre depuis sa dernière visite du carnet de ce navire. Leur
# nombre est la pastille de l'onglet Carnets (calculée par
# require_login_to_write pour chaque page), la liste s'affiche en tête du
# carnet, qui remet le compte à zéro.
CARNET_NOUVEAUX_SQL = """
    FROM carnet_comments k
    JOIN carnet_entries e ON e.id = k.entry_id
    WHERE e.ship_id = :ship AND k.crew_member_id IS NOT :moi
      AND (e.crew_member_id = :moi OR EXISTS (
            SELECT 1 FROM carnet_comments k2 WHERE k2.entry_id = e.id AND k2.crew_member_id = :moi))
      AND COALESCE(k.updated_at, k.created_at) > COALESCE(
            (SELECT seen_at FROM carnet_seen WHERE crew_member_id = :moi AND ship_id = :ship), '')"""


async def _carnet_nouveaux_compte(crew_id, ship_id) -> int:
    if not crew_id:
        return 0
    async with connect() as db:
        cursor = await db.execute("SELECT COUNT(*) " + CARNET_NOUVEAUX_SQL, {"moi": crew_id, "ship": ship_id})
        return (await cursor.fetchone())[0]


async def _carnet_nouveaux(db, crew_id, ship_id) -> list:
    """La liste, puis la visite notée : le compte repart de zéro."""
    if not crew_id:
        return []
    cursor = await db.execute(
        """SELECT k.id, k.entry_id, k.text, k.created_at, k.updated_at, e.cruise_id,
                  e.created_at AS entry_at, e.crew_member_id AS entry_author,
                  m.first_name, m.last_name
           """ + CARNET_NOUVEAUX_SQL.replace("WHERE", "LEFT JOIN crew_members m ON m.id = k.crew_member_id\n    WHERE", 1)
        + " ORDER BY COALESCE(k.updated_at, k.created_at) DESC", {"moi": crew_id, "ship": ship_id})
    nouveaux = [dict(r) for r in await cursor.fetchall()]
    await db.execute(
        "INSERT INTO carnet_seen (crew_member_id, ship_id, seen_at) VALUES (?, ?, ?) "
        "ON CONFLICT (crew_member_id, ship_id) DO UPDATE SET seen_at = excluded.seen_at",
        (crew_id, ship_id, datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
    await db.commit()
    return nouveaux


@app.post("/carnet/{entry_id}/comments")
async def carnet_comment_new(request: Request, entry_id: int, text: Optional[str] = Form(None),
                             back: Optional[str] = Form(None)):
    """Commentaire sous une publication, par tout équipier qui écrit dans le
    carnet (carnet.modifier) ; son auteur est la fiche de qui est connecté."""
    text = (text or "").strip()[:5000]
    user = _template_user(request)
    if text and user:
        async with connect() as db:
            cursor = await db.execute("SELECT 1 FROM carnet_entries WHERE id = ?", (entry_id,))
            if not await cursor.fetchone():
                raise HTTPException(status_code=404, detail="Publication introuvable")
            await db.execute(
                "INSERT INTO carnet_comments (entry_id, crew_member_id, text, created_at) VALUES (?, ?, ?, ?)",
                (entry_id, user["crew_member_id"], text, datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
            await db.commit()
    return RedirectResponse(url=_safe_next(back, "/carnet") + f"#commentaires-{entry_id}", status_code=303)


@app.post("/carnet/comments/{comment_id}/edit")
async def carnet_comment_edit(request: Request, comment_id: int, text: Optional[str] = Form(None),
                              back: Optional[str] = Form(None)):
    """Correction d'un commentaire par son auteur (l'Amiral : tous, comme les
    publications). Un texte vidé ne l'efface pas : retirer passe par le ✕."""
    text = (text or "").strip()[:5000]
    async with connect() as db:
        cursor = await db.execute("SELECT entry_id, crew_member_id, text FROM carnet_comments WHERE id = ?", (comment_id,))
        row = await cursor.fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Commentaire introuvable")
        user = _template_user(request)
        if not (user and (user["rank"] == "amiral" or user["crew_member_id"] == row[1])):
            raise HTTPException(status_code=403, detail="Seul son auteur peut corriger ce commentaire")
        if text and text != row[2]:
            await db.execute("UPDATE carnet_comments SET text = ?, updated_at = ? WHERE id = ?",
                             (text, datetime.now().strftime("%Y-%m-%d %H:%M:%S"), comment_id))
            await db.commit()
    return RedirectResponse(url=_safe_next(back, "/carnet") + f"#commentaires-{row[0]}", status_code=303)


@app.post("/carnet/comments/{comment_id}/remove")
async def carnet_comment_remove(request: Request, comment_id: int, back: Optional[str] = Form(None)):
    """Retire un commentaire : son auteur, ou l'Amiral (carnet.supprimer).
    « remove » et non « delete », pour la même raison que les photos."""
    async with connect() as db:
        cursor = await db.execute("SELECT entry_id, crew_member_id FROM carnet_comments WHERE id = ?", (comment_id,))
        row = await cursor.fetchone()
        if row:
            user = _template_user(request)
            if not (can(user, "carnet.supprimer") or (user and user["crew_member_id"] == row[1])):
                raise HTTPException(status_code=403, detail="Seul son auteur peut retirer ce commentaire")
            await db.execute("DELETE FROM carnet_comments WHERE id = ?", (comment_id,))
            await db.commit()
    anchor = f"#commentaires-{row[0]}" if row else ""
    return RedirectResponse(url=_safe_next(back, "/carnet") + anchor, status_code=303)


@app.post("/carnet/photos/{photo_id}/remove")
async def carnet_photo_remove(request: Request, photo_id: int, back: Optional[str] = Form(None)):
    """Retire une photo d'une publication ; le fichier reste. Son auteur le
    peut pour les siennes, qui a carnet.supprimer (l'Amiral) pour toutes.
    D'où « remove » et non « delete » : un …/delete exigerait carnet.supprimer
    de tous (required_permission), et c'est ici que l'auteur est vérifié."""
    async with connect() as db:
        cursor = await db.execute(
            "SELECT p.entry_id, e.crew_member_id, p.position, e.text FROM carnet_photos p "
            "JOIN carnet_entries e ON e.id = p.entry_id WHERE p.id = ?", (photo_id,))
        row = await cursor.fetchone()
        if row:
            user = _template_user(request)
            if not (can(user, "carnet.supprimer") or (user and user["crew_member_id"] == row[1])):
                raise HTTPException(status_code=403, detail="Seul son auteur peut retirer cette photo")
            await db.execute("DELETE FROM carnet_photos WHERE id = ?", (photo_id,))
            # Sa marque « [photo N] » part avec elle : elle ne montrerait plus rien.
            if row[2] is not None and row[3]:
                texte = re.sub(rf"^[ \t]*\[photo {row[2] + 1}\][ \t]*(\n|$)", "", row[3], flags=re.M)
                texte = re.sub(r"\n{3,}", "\n\n", texte).strip() or None
                if texte != row[3]:
                    await db.execute("UPDATE carnet_entries SET text = ? WHERE id = ?", (texte, row[0]))
            await db.commit()
    anchor = f"#publication-{row[0]}" if row else ""
    return RedirectResponse(url=_safe_next(back, "/carnet") + anchor, status_code=303)


@app.get("/logbook/{line_id}/edit", response_class=HTMLResponse)
async def edit_line_form(request: Request, line_id: int):
    """Full edit form for one logbook line, reached from the pencil on the route page."""
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            """SELECT l.*,
                      TRIM(COALESCE(c.first_name, '') || ' ' || COALESCE(c.last_name, '')) AS cree_par,
                      TRIM(COALESCE(u.first_name, '') || ' ' || COALESCE(u.last_name, '')) AS modifie_par
               FROM logbook_lines l
               LEFT JOIN crew_members c ON l.created_by = c.id
               LEFT JOIN crew_members u ON l.updated_by = u.id
               WHERE l.id = ?""", (line_id,))
        line = await cursor.fetchone()
    if line is None:
        raise HTTPException(status_code=404, detail="Entry not found")
    return templates.TemplateResponse(
        "routes/edit_line.html",
        {"request": request, "active_section": "routes", "line": dict(line)},
    )


@app.post("/logbook/{line_id}/edit")
async def update_line(
    request: Request,
    line_id: int,
    timestamp: Optional[str] = Form(None),
    # Same DMM boxes as the creation form; see _dmm_to_dd.
    lat_deg: Optional[float] = Form(None),
    lat_min: Optional[float] = Form(None),
    lat_hem: Optional[str] = Form(None),
    lon_deg: Optional[float] = Form(None),
    lon_min: Optional[float] = Form(None),
    lon_hem: Optional[str] = Form(None),
    aws: Optional[float] = Form(None),
    stw: Optional[float] = Form(None),
    sog: Optional[float] = Form(None),
    awa: Optional[float] = Form(None),
    tws: Optional[float] = Form(None),
    twa: Optional[float] = Form(None),
    sea_state: Optional[str] = Form(None),
    visibility: Optional[str] = Form(None),
    water_temp: Optional[float] = Form(None),
    heading: Optional[float] = Form(None),
    cog: Optional[float] = Form(None),
    sails: Optional[str] = Form(None),
    log: Optional[float] = Form(None),
    trip: Optional[float] = Form(None),
    depth: Optional[float] = Form(None),
    points_of_sail: Optional[str] = Form(None),
    pressure: Optional[float] = Form(None),
    visual_pos: Optional[str] = Form(None),
    notes: Optional[str] = Form(None),
):
    if depth is not None:
        depth = round(depth, 1)
    # Same rounding as create_line: whole degrees, whole hPa, lat/lon keep full
    # precision.
    awa = round(awa) if awa is not None else None
    twa = round(twa) if twa is not None else None
    heading = round(heading) if heading is not None else None
    cog = round(cog) if cog is not None else None
    pressure = round(pressure) if pressure is not None else None
    # <input type="datetime-local"> submits "YYYY-MM-DDTHH:MM"; rows written by
    # create_line hold str(datetime.now()), so normalise to that shape rather
    # than leaving two formats in the column.
    if timestamp:
        timestamp = timestamp.replace("T", " ")
        if len(timestamp) == 16:
            timestamp += ":00"
    position_lat = _dmm_to_dd(lat_deg, lat_min, lat_hem)
    position_lon = _dmm_to_dd(lon_deg, lon_min, lon_hem)
    async with connect() as db:
        cursor = await db.execute("SELECT route_id FROM logbook_lines WHERE id = ?", (line_id,))
        row = await cursor.fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Entry not found")
        route_id = row[0]
        avant = await _line_values(db, line_id)
        await db.execute(
            """UPDATE logbook_lines SET
                   timestamp = COALESCE(?, timestamp),
                   aws = ?, awa = ?, water_temp = ?, heading = ?, cog = ?, log = ?,
                   trip = ?, depth = ?, position_lat = ?, position_lon = ?, stw = ?,
                   sog = ?, tws = ?, twa = ?, pressure = ?, sea_state = ?,
                   visibility = ?, sails = ?, points_of_sail = ?, visual_pos = ?,
                   notes = ?
               WHERE id = ?""",
            (
                timestamp or None,
                aws, awa, water_temp, heading, cog, log, trip, depth,
                position_lat, position_lon, stw, sog, tws, twa, pressure,
                sea_state or None, visibility or None, sails or None,
                points_of_sail or None, visual_pos or None, notes or None,
                line_id,
            ),
        )
        await _line_stamp(db, line_id, avant, _auteur(request))
        await db.commit()
    dest = f"/routes/{route_id}" if route_id else f"/logbook/{line_id}"
    return RedirectResponse(url=dest, status_code=303)


@app.post("/logbook/{line_id}/delete")
async def delete_line(line_id: int):
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("SELECT route_id FROM logbook_lines WHERE id = ?", (line_id,))
        row = await cursor.fetchone()
        route_id = row["route_id"] if row else None
        # trip_photos.trip_id has no foreign key to logbook_lines, so no cascade
        # fires here — the attached photo rows have to go by hand, or they join
        # the orphans. The files in IMG/ stay, as everywhere else in the app.
        await db.execute("DELETE FROM trip_photos WHERE trip_id = ?", (line_id,))
        await db.execute("DELETE FROM logbook_lines WHERE id = ?", (line_id,))
        await db.commit()
    dest = f"/routes/{route_id}" if route_id else "/cruises/current"
    return RedirectResponse(url=dest, status_code=303)


# Columns the route page may edit in place. The field name is interpolated
# into SQL, so it must come from this set and never straight from the URL.
EDITABLE_LINE_FIELDS = {"visual_pos", "notes"}


async def _line_values(db, line_id: int) -> Optional[tuple]:
    """Ce que montre une ligne, sans qui l'a écrite ni quand : de quoi savoir
    si une écriture l'a vraiment changée."""
    cursor = await db.execute("SELECT * FROM logbook_lines WHERE id = ?", (line_id,))
    row = await cursor.fetchone()
    if row is None:
        return None
    noms = [d[0] for d in cursor.description]
    return tuple(v for n, v in zip(noms, row) if n not in ("created_by", "created_at", "updated_by", "updated_at"))


async def _line_stamp(db, line_id: int, avant: Optional[tuple], auteur: Optional[int]):
    """Note qui a modifié la ligne, et quand — seulement si elle a changé :
    « Enregistrer » sans retouche ne la marque pas."""
    if await _line_values(db, line_id) != avant:
        await db.execute("UPDATE logbook_lines SET updated_by = ?, updated_at = ? WHERE id = ?",
                         (auteur, datetime.now().strftime("%Y-%m-%d %H:%M:%S"), line_id))


async def _set_line_field(line_id: int, field: str, value: Optional[str], auteur: Optional[int] = None):
    """Update one whitelisted column; returns where to redirect afterwards."""
    if field not in EDITABLE_LINE_FIELDS:
        raise HTTPException(status_code=404, detail="Field not editable")
    async with connect() as db:
        cursor = await db.execute("SELECT route_id FROM logbook_lines WHERE id = ?", (line_id,))
        row = await cursor.fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Entry not found")
        route_id = row[0]
        avant = await _line_values(db, line_id)
        # Blancs autour retirés : une note faite d'un retour à la ligne
        # n'est pas une note, et s'afficherait vide dans le Journal.
        await db.execute(
            f"UPDATE logbook_lines SET {field} = ? WHERE id = ?",
            ((value or "").strip() or None, line_id),
        )
        await _line_stamp(db, line_id, avant, auteur)
        await db.commit()
    return f"/routes/{route_id}" if route_id else f"/logbook/{line_id}"


@app.post("/logbook/{line_id}/field/{field}")
async def update_line_field(request: Request, line_id: int, field: str, value: Optional[str] = Form(None)):
    """Inline edit of one logbook-line column from the route page. A note
    comes back to its line in the log table (#ligne-…), where it is shown
    since 03/12/2026, rather than the top of the page."""
    url = await _set_line_field(line_id, field, value, _auteur(request))
    return RedirectResponse(url=url + (f"#ligne-{line_id}" if field == "notes" else ""), status_code=303)


@app.post("/logbook/note")
async def add_line_note(request: Request, line_id: int = Form(...), value: Optional[str] = Form(None)):
    """« + Note sur une ligne »: annotate a line picked from the dropdown of
    unannotated ones; back to that line in the log table."""
    return RedirectResponse(url=await _set_line_field(line_id, "notes", value, _auteur(request)) + f"#ligne-{line_id}",
                            status_code=303)


# ── Recherche ─────────────────────────────────────────────────────────────────

def _fold(text: str) -> str:
    """Minuscules sans accents : « Équipement » → « equipement »."""
    return "".join(
        c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c)
    ).lower()


def _fold_sql(value):
    """_fold exposé à SQLite, qui ne sait ignorer ni la casse des lettres
    accentuées (LIKE ne le fait que pour l'ASCII) ni les accents."""
    return _fold(value) if isinstance(value, str) else value


def _excerpt(text: str, needle: str, width: int = 60):
    """Extrait autour de la première occurrence, en trois morceaux (avant,
    trouvé, après) que la template affiche échappés, le trouvé surligné.

    La recherche se fait sur le texte replié, mais le découpage sur l'original :
    replier un caractère peut en changer la longueur, d'où la table des
    positions."""
    folded, origin = "", []
    for i, c in enumerate(text):
        f = _fold(c)
        folded += f
        origin.extend([i] * len(f))
    k = folded.find(needle)
    if k < 0:
        return None
    start = origin[k]
    end = origin[k + len(needle) - 1] + 1
    lo, hi = max(0, start - width), min(len(text), end + width)
    return {
        "before": ("…" if lo > 0 else "") + text[lo:start],
        "match": text[start:end],
        "after": text[end:hi] + ("…" if hi < len(text) else ""),
    }


# Une section par type de fiche : la requête (dont les colonnes cherchées),
# le lien vers la fiche, et de quoi l'intituler. `fields` liste les colonnes
# fouillées, dans l'ordre où l'extrait les considère ; `alias` est la table qui
# les porte quand la requête en joint plusieurs, et qui ont des colonnes
# homonymes (name, notes). Tout est limité au navire
# courant, sauf les équipiers, qui n'appartiennent à aucun (voir /crew).
SEARCH_SECTIONS = [
    {
        "title": "Croisières",
        "section": "croisieres",
        "alias": "c",
        "fields": ["name", "departure", "destination"],
        "sql": "SELECT c.id, c.name, c.departure, c.destination, c.start_time AS date "
               "FROM cruises c WHERE c.ship_id = :ship AND ({where}) "
               "ORDER BY COALESCE(c.start_time, c.created_at) DESC",
        "url": lambda r: f"/cruises/{r['id']}",
        "label": lambda r: r["name"] or "Croisière",
    },
    {
        "title": "Routes",
        "section": "croisieres",
        "alias": "r",
        "fields": ["name", "departure_location", "destination_location", "notes"],
        "sql": "SELECT r.id, r.name, r.departure_location, r.destination_location, r.notes, "
               "r.start_time AS date, c.name AS cruise_name "
               "FROM routes r JOIN cruises c ON r.cruise_id = c.id "
               "WHERE c.ship_id = :ship AND ({where}) ORDER BY r.id DESC",
        "url": lambda r: f"/routes/{r['id']}",
        "label": lambda r: " → ".join(x for x in (r["departure_location"], r["destination_location"]) if x)
                           or r["name"] or "Route",
        "context": lambda r: r["cruise_name"],
    },
    {
        "title": "Journal de bord",
        "section": "journal",
        "alias": "l",
        "fields": ["notes", "visual_pos", "sails"],
        "sql": "SELECT l.id, l.notes, l.visual_pos, l.sails, l.timestamp AS date, "
               "r.departure_location, r.destination_location "
               "FROM logbook_lines l JOIN routes r ON l.route_id = r.id JOIN cruises c ON r.cruise_id = c.id "
               "WHERE c.ship_id = :ship AND ({where}) ORDER BY l.timestamp DESC",
        "url": lambda r: f"/logbook/{r['id']}/edit",
        "label": lambda r: " → ".join(x for x in (r["departure_location"], r["destination_location"]) if x)
                           or "Ligne de journal",
    },
    {
        "title": "Escales",
        "section": "croisieres",
        "alias": "s",
        "fields": ["name", "locality", "notes"],
        "sql": "SELECT s.id, s.route_id, s.name, s.locality, s.notes, s.arrival_date AS date "
               "FROM stopovers s JOIN routes r ON s.route_id = r.id JOIN cruises c ON r.cruise_id = c.id "
               "WHERE c.ship_id = :ship AND ({where}) ORDER BY s.arrival_date DESC",
        "url": lambda r: f"/routes/{r['route_id']}",
        "label": lambda r: r["name"] or r["locality"] or "Escale",
        "context": lambda r: r["locality"] if r["name"] else None,
    },
    {
        "title": "Comptes",
        "section": "comptes",
        "fields": ["designation", "supplier", "expense_type", "description"],
        # Le montant se cherche aussi, sous la forme où il s'affiche (250,00).
        "amount": "unit_price",
        "sql": "SELECT id, designation, supplier, expense_type, description, date, unit_price "
               "FROM expenses WHERE ship_id = :ship AND ({where}) ORDER BY date DESC",
        "url": lambda r: f"/ship/expenses/{r['id']}",
        "label": lambda r: r["designation"] or "Dépense",
        "context": lambda r: _euros(r["unit_price"]) or None,
    },
    {
        "title": "Contacts",
        "section": "contacts",
        "fields": ["company", "contact_name", "category", "city", "country", "street",
                   "email", "phone", "notes"],
        "sql": "SELECT id, company, contact_name, category, city, country, street, email, phone, notes "
               "FROM contacts WHERE ship_id = :ship AND ({where}) "
               "ORDER BY company COLLATE NOCASE, contact_name COLLATE NOCASE",
        "url": lambda r: f"/ship/contacts/{r['id']}",
        "label": lambda r: r["company"] or r["contact_name"] or "Contact",
        "context": lambda r: r["contact_name"] if r["company"] else None,
    },
    {
        "title": "Équipiers",
        "section": "equipiers",
        "fields": ["first_name", "last_name", "city", "country", "nationality", "email", "phone"],
        "sql": "SELECT id, first_name, last_name, city, country, nationality, email, phone "
               "FROM crew_members WHERE ({where}) "
               "ORDER BY last_name COLLATE NOCASE, first_name COLLATE NOCASE",
        "url": lambda r: f"/crew/{r['id']}",
        "label": lambda r: " ".join(x for x in (r["first_name"], (r["last_name"] or "").upper()) if x)
                           or "Équipier",
    },
    {
        "title": "Documents du navire",
        "section": "navire",
        "fields": ["title"],
        "sql": "SELECT id, title, path, created_at AS date "
               "FROM ship_documents WHERE ship_id = :ship AND ({where}) ORDER BY created_at DESC",
        # Le résultat ouvre le document lui-même : c'est ce qu'on cherchait.
        "url": lambda r: r["path"],
        "label": lambda r: r["title"] or "Document",
    },
    {
        "title": "Carnets de voyage",
        "section": "carnet",
        "alias": "e",
        "fields": ["text"],
        "sql": "SELECT e.id, e.text, e.cruise_id, e.created_at AS date, c.name AS cruise_name "
               "FROM carnet_entries e LEFT JOIN cruises c ON e.cruise_id = c.id "
               "WHERE e.ship_id = :ship AND ({where}) ORDER BY e.created_at DESC",
        # Ouvre le carnet de la croisière de la publication, sur elle.
        "url": lambda r: f"/carnet?croisiere={r['cruise_id'] or 'tout'}#publication-{r['id']}",
        "label": lambda r: (r["text"] or "")[:60] + ("…" if len(r["text"] or "") > 60 else ""),
        "context": lambda r: r["cruise_name"],
    },
    {
        "title": "To-Do List",
        "section": "todo",
        "fields": ["title", "task"],
        "sql": "SELECT id, title, task, status, due_date AS date "
               "FROM todo_items WHERE ship_id = :ship AND ({where}) ORDER BY id DESC",
        "url": lambda r: f"/ship/todo/{r['id']}/edit",
        "label": lambda r: r["title"] or "Tâche",
        "context": lambda r: r["status"],
    },
]

SEARCH_LIMIT = 50  # résultats par section au plus


@app.get("/search", response_class=HTMLResponse)
async def search(request: Request, q: Optional[str] = None):
    query = (q or "").strip()
    needle = _fold(query)
    ship_id = get_current_ship_id(request)
    sections, total = [], 0
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        ship = await _fetch_ship(db, ship_id)
        # Deux lettres au moins : une seule ramènerait presque toute la base.
        if len(needle) >= 2:
            await db.create_function("fold", 1, _fold_sql, deterministic=True)
            # % et _ sont des jokers pour LIKE : on les neutralise pour qu'ils
            # soient cherchés tels quels.
            escaped = needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            pattern = f"%{escaped}%"
            # Pour les montants : « 250 € », « 250.00 », « 250,00 » ou
            # « 1.234,56 » (tel qu'affiché) doivent tous trouver leur montant.
            # On retire l'euro et les espaces ; si point et virgule sont là
            # tous deux, le point sépare les milliers et s'en va ; seul, il est
            # la décimale. Et seulement s'il reste des chiffres.
            amount = re.sub(r"[\s€]", "", escaped)
            if "," in amount and "." in amount:
                amount = amount.replace(".", "")
            amount = amount.replace(".", ",")
            amount = f"%{amount}%" if re.search(r"\d", amount) else None
            user = _template_user(request)
            for sec in SEARCH_SECTIONS:
                # Une rubrique que le rang ne voit pas n'est pas fouillée.
                if not can(user, f"{sec['section']}.voir"):
                    continue
                fields = sec["fields"]
                if sec["section"] == "equipiers" and not can(user, "identite.voir"):
                    # Ni nationalité ni localité : elles relèvent de l'identité.
                    fields = [f for f in fields if f not in IDENTITY_FIELDS]
                sec = {**sec, "fields": fields}
                alias = sec.get("alias")
                where = " OR ".join(
                    f"fold({alias + '.' if alias else ''}{f}) LIKE :pattern ESCAPE '\\'"
                    for f in sec["fields"]
                )
                if sec.get("amount") and amount:
                    where += (f" OR replace(printf('%.2f', {sec['amount']}), '.', ',') "
                              f"LIKE :amount ESCAPE '\\'")
                cursor = await db.execute(
                    sec["sql"].format(where=where) + f" LIMIT {SEARCH_LIMIT + 1}",
                    {"ship": ship_id, "pattern": pattern, "amount": amount},
                )
                rows = [dict(r) for r in await cursor.fetchall()]
                if not rows:
                    continue
                results = []
                for r in rows[:SEARCH_LIMIT]:
                    label = sec["label"](r)
                    context = sec.get("context", lambda _: None)(r)
                    # L'extrait vient du premier champ trouvé qui ne figure pas
                    # déjà dans l'intitulé ou le contexte : inutile de répéter
                    # « Venise » sous « Novigrad → Venise ».
                    shown = f"{label} {context or ''}"
                    excerpt = None
                    for f in sec["fields"]:
                        if isinstance(r.get(f), str) and r[f] not in shown:
                            excerpt = _excerpt(r[f], needle)
                            if excerpt:
                                break
                    results.append({
                        "url": sec["url"](r),
                        "label": label,
                        "context": context,
                        "date": r.get("date"),
                        "excerpt": excerpt,
                    })
                total += len(results)
                sections.append({"title": sec["title"], "results": results,
                                 "more": len(rows) > SEARCH_LIMIT})
    return templates.TemplateResponse(
        "search.html",
        {
            "request": request, "active_section": None,
            "current_ship": dict(ship) if ship else None,
            "q": query, "sections": sections, "total": total,
            "too_short": 0 < len(needle) < 2,
        },
    )


# ── Connexion ─────────────────────────────────────────────────────────────────

USERNAME_RE = re.compile(r"^[A-Za-z0-9._-]{3,30}$")
# Anti-force brute : au-delà de LOGIN_MAX_FAILURES échecs en LOGIN_WINDOW
# secondes pour un même identifiant, on attend. En mémoire : un redémarrage
# remet les compteurs à zéro, ce qui suffit sur un bateau.
LOGIN_MAX_FAILURES, LOGIN_WINDOW = 5, 15 * 60
_login_failures: dict = {}


def _too_many_failures(key: str) -> Optional[int]:
    """Minutes d'attente restantes si cet identifiant est bloqué, sinon None."""
    now = time.time()
    recent = [t for t in _login_failures.get(key, []) if now - t < LOGIN_WINDOW]
    _login_failures[key] = recent
    if len(recent) >= LOGIN_MAX_FAILURES:
        return max(1, round((LOGIN_WINDOW - (now - recent[0])) / 60))
    return None


def _password_problem(password: str, confirm: Optional[str]) -> Optional[str]:
    if len(password or "") < passwords.MIN_PASSWORD_LENGTH:
        return f"Le mot de passe doit compter au moins {passwords.MIN_PASSWORD_LENGTH} caractères."
    if confirm is not None and password != confirm:
        return "Les deux mots de passe ne correspondent pas."
    return None


async def _hash(password: str) -> str:
    # scrypt prend quelques dizaines de millisecondes : hors de la boucle
    # asynchrone, pour ne pas figer les autres requêtes pendant ce temps.
    return await asyncio.to_thread(passwords.hash_password, password)


async def _check(password: str, stored: str) -> bool:
    return await asyncio.to_thread(passwords.check_password, password, stored)


async def _new_recovery_code(db) -> str:
    """Nouveau code de secours de l'Amiral ; l'ancien cesse de valoir."""
    code = passwords.new_recovery_code()
    stored = await _hash(passwords.normalize_recovery_code(code))
    await db.execute(
        "INSERT INTO app_secrets (name, value) VALUES ('admiral_recovery', ?) "
        "ON CONFLICT(name) DO UPDATE SET value = excluded.value",
        (stored,),
    )
    return code


def _auth_page(request, template: str, **context):
    return templates.TemplateResponse(template, {"request": request, "active_section": None, **context})


@app.get("/login", response_class=HTMLResponse)
async def login_form(request: Request, next: Optional[str] = None, ecrire: Optional[str] = None):
    if _template_user(request):
        return RedirectResponse(url=_safe_next(next), status_code=303)
    return _auth_page(request, "auth/login.html", next=_safe_next(next), ecrire=bool(ecrire), error=None)


@app.post("/login", response_class=HTMLResponse)
async def login(request: Request, username: str = Form(""), password: str = Form(""),
                next: Optional[str] = Form(None)):
    key = username.strip().lower()
    wait = _too_many_failures(key)
    if wait:
        return _auth_page(request, "auth/login.html", next=_safe_next(next), ecrire=False, username=username,
                          error=f"Trop d'essais pour cet identifiant : réessayez dans {wait} min.")
    async with connect() as db:
        cursor = await db.execute("SELECT id, password_hash FROM users WHERE username = ?", (username.strip(),))
        row = await cursor.fetchone()
        # Même vérification, même durée, que l'identifiant existe ou non.
        ok = await _check(password, row[1] if row else passwords.DUMMY_HASH)
        if not (row and ok):
            _login_failures.setdefault(key, []).append(time.time())
            return _auth_page(request, "auth/login.html", next=_safe_next(next), ecrire=False, username=username,
                              error="Identifiant ou mot de passe incorrect.")
        _login_failures.pop(key, None)
        token = await _start_session(db, row[0])
        await db.commit()
    response = RedirectResponse(url=_safe_next(next), status_code=303)
    _set_session_cookie(response, token)
    return response


@app.post("/logout")
async def logout(request: Request):
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        async with connect() as db:
            await db.execute("DELETE FROM sessions WHERE token_hash = ?", (_token_hash(token),))
            await db.commit()
    response = RedirectResponse(url="/", status_code=303)
    response.delete_cookie(SESSION_COOKIE)
    return response


@app.get("/account", response_class=HTMLResponse)
async def account(request: Request, ok: Optional[str] = None):
    if not _template_user(request):
        return RedirectResponse(url="/login?next=/account", status_code=303)
    return _auth_page(request, "auth/account.html", error=None, ok=bool(ok))


@app.post("/account/password", response_class=HTMLResponse)
async def change_own_password(request: Request, current: str = Form(""), new: str = Form(""),
                              confirm: str = Form("")):
    user = _template_user(request)
    async with connect() as db:
        cursor = await db.execute("SELECT password_hash FROM users WHERE id = ?", (user["id"],))
        stored = (await cursor.fetchone())[0]
        if not await _check(current, stored):
            return _auth_page(request, "auth/account.html", ok=False, error="Le mot de passe actuel est incorrect.")
        problem = _password_problem(new, confirm)
        if problem:
            return _auth_page(request, "auth/account.html", ok=False, error=problem)
        await db.execute("UPDATE users SET password_hash = ? WHERE id = ?", (await _hash(new), user["id"]))
        # Les autres appareils connectés avec l'ancien mot de passe sont
        # déconnectés ; celui-ci garde sa session.
        token = request.cookies.get(SESSION_COOKIE) or ""
        await db.execute("DELETE FROM sessions WHERE user_id = ? AND token_hash != ?",
                         (user["id"], _token_hash(token)))
        await db.commit()
    return RedirectResponse(url="/account?ok=1", status_code=303)


@app.get("/recover", response_class=HTMLResponse)
async def recover_form(request: Request):
    return _auth_page(request, "auth/recover.html", error=None)


@app.post("/recover", response_class=HTMLResponse)
async def recover(request: Request, code: str = Form(""), new: str = Form(""), confirm: str = Form("")):
    """Mot de passe de l'Amiral oublié : le code de secours en donne un nouveau.
    Le code utilisé ne vaut plus ; un nouveau est montré, à noter à sa place."""
    wait = _too_many_failures("__recover__")
    if wait:
        return _auth_page(request, "auth/recover.html", error=f"Trop d'essais : réessayez dans {wait} min.")
    async with connect() as db:
        cursor = await db.execute("SELECT value FROM app_secrets WHERE name = 'admiral_recovery'")
        row = await cursor.fetchone()
        cursor = await db.execute(
            "SELECT u.id, u.crew_member_id FROM users u WHERE u.rank = 'amiral'")
        admiral = await cursor.fetchone()
        if not (row and admiral and await _check(passwords.normalize_recovery_code(code), row[0])):
            _login_failures.setdefault("__recover__", []).append(time.time())
            return _auth_page(request, "auth/recover.html", error="Code de secours incorrect.")
        problem = _password_problem(new, confirm)
        if problem:
            return _auth_page(request, "auth/recover.html", error=problem)
        await db.execute("UPDATE users SET password_hash = ? WHERE id = ?", (await _hash(new), admiral[0]))
        await db.execute("DELETE FROM sessions WHERE user_id = ?", (admiral[0],))
        new_code = await _new_recovery_code(db)
        token = await _start_session(db, admiral[0])
        await db.commit()
    _login_failures.pop("__recover__", None)
    response = _auth_page(request, "auth/recovery_code.html", code=new_code,
                          back=f"/crew/{admiral[1]}", premier=False)
    _set_session_cookie(response, token)
    return response


@app.post("/crew/{crew_id}/become-admiral", response_class=HTMLResponse)
async def become_admiral(request: Request, crew_id: int, username: str = Form(""),
                         password: str = Form(""), confirm: str = Form("")):
    """Premier compte de l'app : il devient l'Amiral. Possible seulement tant
    qu'aucun compte n'existe — après, plus personne ne peut s'en servir."""
    username = username.strip()
    async with connect() as db:
        cursor = await db.execute("SELECT COUNT(*) FROM users")
        if (await cursor.fetchone())[0]:
            raise HTTPException(status_code=403, detail="Un Amiral existe déjà")
        error = _username_problem(username) or _password_problem(password, confirm)
        if error:
            return RedirectResponse(url=f"/crew/{crew_id}?erreur={quote(error)}#acces", status_code=303)
        cursor = await db.execute(
            "INSERT INTO users (crew_member_id, username, password_hash, rank, created_at) "
            "VALUES (?, ?, ?, 'amiral', ?)",
            (crew_id, username, await _hash(password), datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        )
        user_id = cursor.lastrowid
        code = await _new_recovery_code(db)
        token = await _start_session(db, user_id)
        await db.commit()
    response = _auth_page(request, "auth/recovery_code.html", code=code, back=f"/crew/{crew_id}", premier=True)
    _set_session_cookie(response, token)
    return response


def _username_problem(username: str) -> Optional[str]:
    if not USERNAME_RE.match(username or ""):
        return "L'identifiant doit faire de 3 à 30 caractères : lettres, chiffres, point, tiret ou souligné."
    return None


def _require(request, permission: str):
    if not can(_template_user(request), permission):
        raise HTTPException(status_code=403, detail="Droit insuffisant")


@app.post("/crew/{crew_id}/rank")
async def set_crew_rank(request: Request, crew_id: int, rank: str = Form(...),
                        username: Optional[str] = Form(None), password: Optional[str] = Form(None)):
    """Changement de rang par l'Amiral, depuis la fiche.

    Mousse → autre rang : crée le compte (identifiant et mot de passe initial).
    → Mousse : supprime le compte, et ses sessions avec lui.
    → Amiral : transmission ; l'Amiral en place redevient Capitaine, dans la
    même transaction, si bien qu'il y a toujours exactement un Amiral. L'Amiral
    ne peut donc pas être rétrogradé directement : on en nomme un autre."""
    _require(request, "rangs")
    back = f"/crew/{crew_id}"
    if rank not in RANKS + ["mousse"]:
        raise HTTPException(status_code=400, detail="Rang inconnu")
    async with connect() as db:
        cursor = await db.execute("SELECT id, rank FROM users WHERE crew_member_id = ?", (crew_id,))
        account = await cursor.fetchone()
        if account and account[1] == "amiral" and rank != "amiral":
            error = "Pour changer le rang de l'Amiral, nommez d'abord un autre Amiral."
            return RedirectResponse(url=f"{back}?erreur={quote(error)}#acces", status_code=303)
        if rank == "mousse":
            if account:
                await db.execute("DELETE FROM users WHERE id = ?", (account[0],))
        else:
            if account is None:
                username = (username or "").strip()
                error = _username_problem(username) or _password_problem(password or "", None)
                if not error:
                    cursor = await db.execute("SELECT 1 FROM users WHERE username = ?", (username,))
                    if await cursor.fetchone():
                        error = f"L'identifiant « {username} » est déjà pris."
                if error:
                    return RedirectResponse(url=f"{back}?erreur={quote(error)}#acces", status_code=303)
                # Créé d'abord comme Matelot, pour qu'un Amiral nommé ainsi
                # passe par la transmission ci-dessous comme les autres.
                cursor = await db.execute(
                    "INSERT INTO users (crew_member_id, username, password_hash, rank, created_at) "
                    "VALUES (?, ?, ?, 'matelot', ?)",
                    (crew_id, username, await _hash(password), datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
                )
                account = (cursor.lastrowid, "matelot")
            if rank == "amiral" and account[1] != "amiral":
                # L'ordre compte : l'index unique refuserait un second Amiral,
                # même un instant.
                await db.execute("UPDATE users SET rank = 'capitaine' WHERE rank = 'amiral'")
                await db.execute("UPDATE users SET rank = 'amiral' WHERE id = ?", (account[0],))
            elif rank != "amiral":
                await db.execute("UPDATE users SET rank = ? WHERE id = ?", (rank, account[0]))
        await db.commit()
    return RedirectResponse(url=f"{back}#acces", status_code=303)


@app.post("/crew/{crew_id}/reset-password")
async def reset_crew_password(request: Request, crew_id: int, password: str = Form("")):
    """L'Amiral redonne un mot de passe à un équipier qui a oublié le sien ;
    ses sessions ouvertes sont fermées."""
    _require(request, "rangs")
    back = f"/crew/{crew_id}"
    error = _password_problem(password, None)
    if error:
        return RedirectResponse(url=f"{back}?erreur={quote(error)}#acces", status_code=303)
    async with connect() as db:
        cursor = await db.execute("SELECT id FROM users WHERE crew_member_id = ?", (crew_id,))
        account = await cursor.fetchone()
        if account:
            await db.execute("UPDATE users SET password_hash = ? WHERE id = ?", (await _hash(password), account[0]))
            await db.execute("DELETE FROM sessions WHERE user_id = ?", (account[0],))
            await db.commit()
    return RedirectResponse(url=f"{back}?info={quote('Mot de passe réinitialisé.')}#acces", status_code=303)


@app.post("/crew/{crew_id}/username")
async def change_crew_username(request: Request, crew_id: int, username: str = Form("")):
    """L'Amiral, et lui seul, change l'identifiant d'un compte — le sien
    compris. Le mot de passe et les sessions ouvertes restent. Le rang est
    vérifié en plus du droit « rangs » : ce droit-ci ne suit pas la grille."""
    _require(request, "rangs")
    user = _template_user(request)
    if not user or user["rank"] != "amiral":
        raise HTTPException(status_code=403, detail="Réservé à l'Amiral")
    back = f"/crew/{crew_id}"
    username = username.strip()
    async with connect() as db:
        cursor = await db.execute("SELECT id, username FROM users WHERE crew_member_id = ?", (crew_id,))
        account = await cursor.fetchone()
        if account is None:
            return RedirectResponse(url=f"{back}#acces", status_code=303)
        error = _username_problem(username)
        if not error:
            # COLLATE NOCASE : « Paul » est pris par « paul », sauf par soi-même,
            # ce qui permet de ne changer que la casse.
            cursor = await db.execute("SELECT 1 FROM users WHERE username = ? AND id != ?", (username, account[0]))
            if await cursor.fetchone():
                error = f"L'identifiant « {username} » est déjà pris."
        if error:
            return RedirectResponse(url=f"{back}?erreur={quote(error)}#acces", status_code=303)
        await db.execute("UPDATE users SET username = ? WHERE id = ?", (username, account[0]))
        await db.commit()
    return RedirectResponse(url=f"{back}?info={quote(f'Identifiant changé : « {username} ».')}#acces", status_code=303)


# ── Setup (first run) ─────────────────────────────────────────────────────────

@app.get("/setup", response_class=HTMLResponse)
async def setup_form(request: Request):
    return templates.TemplateResponse("setup.html", {"request": request})


@app.post("/setup")
async def setup_save(signalk_url: str = Form(...)):
    save_config({"signalk_url": signalk_url.strip()})
    return RedirectResponse(url="/", status_code=303)


# ── Settings ──────────────────────────────────────────────────────────────────

@app.get("/settings", response_class=HTMLResponse)
async def settings_form(
    request: Request,
    sauvegarde: str = "",
    message_sauvegarde: str = "",
    signalk: str = "",
    message_signalk: str = "",
):
    """Les quatre paramètres viennent de settings_backup et settings_test_signalk.

    Les comptes rendus voyagent dans l'URL plutôt que dans un état côté serveur :
    ils s'affichent une fois et disparaissent au rechargement, ce qu'on attend
    d'un message ponctuel. Deux paires distinctes parce que les deux messages
    n'apparaissent pas au même endroit de la page.
    """
    async with connect() as db:
        db.row_factory = aiosqlite.Row
        ship = await _fetch_ship(db, get_current_ship_id(request))
    # Les copies du disque, pour « Restaurer une sauvegarde » : seulement
    # pour qui peut restaurer, et sans disque, le motif à la place.
    copies, copies_erreur = None, ""
    # Sans parametres.voir, la page ne montre que la taille de l'affichage :
    # rien de la configuration (adresse SignalK, wifi et son mot de passe)
    # ne part vers le gabarit.
    voit_config = can(_template_user(request), "parametres.voir")
    if can(_template_user(request), "parametres.modifier"):
        try:
            copies = await asyncio.to_thread(backup.liste)
        except backup.Echec as exc:
            copies_erreur = str(exc)
        except OSError as exc:
            copies_erreur = str(exc)
    return templates.TemplateResponse(
        "settings.html",
        {
            "request": request,
            "active_section": "settings",
            "current_ship": dict(ship) if ship else None,
            "signalk_host": (get_signalk_host() or "") if voit_config else "",
            "signalk_recent": get_recent_hosts() if voit_config else [],
            # Toute autre valeur que 'ok' ou 'erreur' n'affiche rien.
            "sauvegarde": sauvegarde if sauvegarde in ("ok", "erreur") else "",
            "sauvegarde_message": message_sauvegarde,
            "copies": copies,
            "copies_erreur": copies_erreur,
            "wifi": (get_wifi() or {}) if voit_config else {},
            "wifi_detecte": await asyncio.to_thread(detect_wifi) if voit_config else None,
            "signalk": signalk if signalk in ("ok", "erreur") else "",
            "signalk_message": message_signalk,
        },
    )


@app.post("/settings/signalk")
async def settings_save(
    request: Request,
    signalk_url: Optional[str] = Form(None),
):
    save_config({"signalk_url": (signalk_url or "").strip()})
    await _remember_signalk()
    return RedirectResponse(url="/settings", status_code=303)


def _signalk_entry(host: str) -> dict:
    """L'entrée des adresses récentes pour host (« 192.168.0.109:3000 ») :
    le nom .local que la machine annonce, s'il se résout ici, devient ce que
    le bouton met dans la case — un nom survit à un changement d'IP de la
    box. Le nom peut se résoudre vers une autre IP de la même machine (câble
    et wifi), ce qui va aussi bien. Bloquant (mDNS) : appelé dans un thread."""
    machine, _, port = host.rpartition(":")
    if not (machine and port.isdigit()):
        machine, port = host, ""
    suffixe = f":{port}" if port else ""
    if re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", machine):
        nom = mdns_name(machine)
        if nom and resolve_host(nom):
            return {"address": nom + suffixe, "name": nom.removesuffix(".local"), "ip": host}
        return {"address": host, "name": None, "ip": host}
    ip = resolve_host(machine)
    return {"address": host, "name": machine.removesuffix(".local") if machine.endswith(".local") else None,
            "ip": (ip + suffixe) if ip else None}


async def _remember_signalk():
    """Retient l'adresse enregistrée parmi les récentes (Réglages)."""
    host = get_signalk_host()
    if host:
        remember_host(await asyncio.to_thread(_signalk_entry, host))


@app.post("/settings/wifi")
async def settings_wifi(
    request: Request,
    wifi_ssid: Optional[str] = Form(None),
    wifi_password: Optional[str] = Form(None),
):
    """Le wifi du bord, pour le QR code de la page Inviter un équipier. Le
    mot de passe est gardé tel quel : des espaces peuvent en faire partie."""
    save_config({"wifi_ssid": (wifi_ssid or "").strip(), "wifi_password": wifi_password or ""})
    return RedirectResponse(url="/settings#wifi", status_code=303)


@app.post("/settings/signalk-forget")
async def settings_signalk_forget(oublier: Optional[str] = Form(None)):
    """Le ✕ d'une adresse récente. Le bouton partage le formulaire de la case
    (formaction) : seul `oublier` compte, l'adresse en cours ne change pas."""
    if oublier:
        forget_host(oublier)
    return RedirectResponse(url="/settings", status_code=303)


def _retour_settings(cle: str, etat: str, message: str) -> RedirectResponse:
    """Renvoie sur /settings avec l'état et le message en clair dans l'URL.

    `cle` vaut 'sauvegarde' ou 'signalk' : chaque compte rendu a son
    emplacement dans la page, d'où deux paires de paramètres.
    """
    return RedirectResponse(
        # Tronqué : le message finit dans une URL, et seul le résumé compte.
        url=f"/settings?{cle}={etat}&message_{cle}={quote(message[:300])}",
        status_code=303,
    )


@app.post("/settings/backup")
async def settings_backup():
    """« Sauvegarder maintenant » : backup.py fait tout (destination,
    vérification, élagage) ; ce handler le lance hors de la boucle
    d'événements (copie de la base, puis des photos) et rapporte. Il ne
    renvoie jamais une page d'erreur : tout échec se raconte sous le bouton."""
    try:
        lignes = await asyncio.to_thread(backup.sauvegarder)
    except backup.Echec as exc:
        return _retour_settings("sauvegarde", "erreur", f"ERREUR : {exc}")
    except Exception as exc:
        return _retour_settings("sauvegarde", "erreur", f"Sauvegarde impossible : {exc}")
    # Les lignes « base : » et « photos : » sont le résumé utile.
    return _retour_settings("sauvegarde", "ok",
                            " · ".join(l for l in lignes if l.startswith(("base", "photos"))))


@app.post("/settings/restore")
async def settings_restore(nom: str = Form(...)):
    """Remet une copie du disque à la place de la base (backup.restaurer :
    la base actuelle est d'abord sauvegardée), puis init_db() met à jour le
    schéma d'une copie plus ancienne que le code. Réservé à qui a
    parametres.modifier — l'Amiral seul (SECTION_RULES). Les sessions sont
    celles de la copie : on peut se retrouver déconnecté."""
    try:
        lignes = await asyncio.to_thread(backup.restaurer, nom)
        await init_db()
    except backup.Echec as exc:
        return _retour_settings("sauvegarde", "erreur", f"ERREUR : {exc}")
    except Exception as exc:
        return _retour_settings("sauvegarde", "erreur", f"Restauration impossible : {exc}")
    return _retour_settings("sauvegarde", "ok", " · ".join(lignes))


@app.post("/settings/restore/delete")
async def settings_backup_delete(nom: str = Form(...)):
    """Efface une copie de la base du disque (backup.supprimer). Un POST en
    …/delete : il faut parametres.supprimer, l'Amiral seul."""
    try:
        ligne = await asyncio.to_thread(backup.supprimer, nom)
    except backup.Echec as exc:
        return _retour_settings("sauvegarde", "erreur", f"ERREUR : {exc}")
    except Exception as exc:
        return _retour_settings("sauvegarde", "erreur", f"Suppression impossible : {exc}")
    return _retour_settings("sauvegarde", "ok", ligne)


# Étiquettes françaises des mesures, pour nommer celles que le serveur ne
# publie pas. Les clés sont celles de get_sensor_data ; lat et long en sont
# absentes, la position étant rapportée à part.
SIGNALK_LABELS = {
    "aws": "vent apparent",
    "awa": "angle du vent apparent",
    "tws": "vent réel",
    "twa": "angle du vent réel",
    "pressure": "pression atmosphérique",
    "water_temp": "température de l'eau",
    "heading": "cap",
    "cog": "route fond",
    "log": "loch",
    "trip": "loch journalier",
    "depth": "sonde",
    "stw": "vitesse surface",
    "sog": "vitesse fond",
}


@app.post("/settings/test-signalk")
async def settings_test_signalk(request: Request, signalk_url: Optional[str] = Form(None)):
    """Interroge SignalK et rapporte le résultat dans la page.

    Le bouton partage le formulaire du champ d'adresse via `formaction`, donc
    la valeur tapée arrive ici et est enregistrée avant d'être testée :
    personne ne veut tester une adresse et découvrir ensuite qu'il fallait
    aussi l'enregistrer.

    Ce test existe parce que le badge « configuré » ne vérifie que la présence
    d'une chaîne, jamais la connexion — une adresse fausse s'affichait donc
    comme correcte, et les échecs ne partaient que dans le terminal du serveur.
    """
    # Enregistré tel quel, comme settings_save : une case vidée et un champ
    # absent arrivent tous deux à None avec Form(None), donc impossible de les
    # distinguer — et « Tester » sur une case effacée doit bien effacer.
    save_config({"signalk_url": (signalk_url or "").strip()})

    host = get_signalk_host()
    if not host:
        return _retour_settings("signalk", "erreur", "Aucune adresse enregistrée.")
    await _remember_signalk()

    # requests bloquant, comme get_position() dans le traqueur. Un hôte muet
    # coûte les 5 s du timeout de découverte, pas la somme des endpoints :
    # get_sensor_data() renonce d'emblée si la découverte échoue.
    async with connect() as db:
        quille = await _ecart_quille(db, ship_id=get_current_ship_id(request))
    data = await asyncio.to_thread(get_sensor_data, quille)

    if not data:
        # Rien lu : soit personne ne répond à l'adresse, soit un serveur
        # SignalK répond mais ne publie aucune mesure (instruments éteints,
        # ou rien ne l'alimente) — deux pannes différentes, deux messages.
        if await asyncio.to_thread(_get_signalk_http_url):
            return _retour_settings(
                "signalk",
                "erreur",
                f"{host} répond, mais ne publie aucune mesure. Vérifiez que les "
                "instruments sont allumés et reliés au serveur SignalK "
                "(son interface d'administration, « Data Connections »).",
            )
        return _retour_settings(
            "signalk",
            "erreur",
            f"Aucune réponse de {host}. Vérifiez l'adresse et le port — "
            "SignalK écoute sur 3000 par défaut, et l'app interroge le 80 "
            "si aucun port n'est indiqué.",
        )

    mesures = [k for k in data if k not in ("lat", "long")]
    detail = f"{len(mesures)} mesure(s)"
    if data.get("lat") is not None and data.get("long") is not None:
        detail += f", position {data['lat']:.4f} / {data['long']:.4f}"
    absents = [nom for cle, nom in SIGNALK_LABELS.items() if cle not in data]
    if absents:
        detail += f". Non publié par le serveur : {', '.join(absents)}"
    return _retour_settings("signalk", "ok", f"Connecté à {host} — {detail}.")


# Run with: uvicorn main:app --reload --host 0.0.0.0 --port 8000
