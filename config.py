import re
import shutil
import subprocess
import time

import yaml
from pathlib import Path

CONFIG_PATH = Path("config.yaml")


def load_config() -> dict:
    if not CONFIG_PATH.exists():
        return {}
    with open(CONFIG_PATH) as f:
        return yaml.safe_load(f) or {}


def save_config(data: dict):
    existing = load_config()
    existing.update(data)
    if "signalk_url" in data:
        existing.pop(ANCIENNE_CLE_SIGNALK, None)
    with open(CONFIG_PATH, "w") as f:
        yaml.dump(existing, f, default_flow_style=False, allow_unicode=True)


def _normalize_host(raw: str) -> str:
    raw = raw.strip()
    for prefix in ("https://", "http://"):
        if raw.startswith(prefix):
            raw = raw[len(prefix):]
            break
    if raw.endswith("/signalk"):
        raw = raw[: -len("/signalk")]
    return raw.rstrip("/")


# L'adresse SignalK s'appelait `ikommunicate_url`, du nom de la passerelle pour
# laquelle l'application a d'abord été écrite. Un config.yaml qui ne porte que
# l'ancienne clé est encore lu, et migrer_config() la renomme au démarrage.
ANCIENNE_CLE_SIGNALK = "ikommunicate_url"


def migrer_config():
    config = load_config()
    if ANCIENNE_CLE_SIGNALK in config:
        ancienne = config[ANCIENNE_CLE_SIGNALK]
        save_config({"signalk_url": config.get("signalk_url") or ancienne})


def get_signalk_host() -> str | None:
    config = load_config()
    raw = config.get("signalk_url") or config.get(ANCIENNE_CLE_SIGNALK) or None
    if not raw:
        return None
    return _normalize_host(raw) or None


def get_signalk_url() -> str | None:
    host = get_signalk_host()
    if not host:
        return None
    return f"http://{host}/signalk"


def get_keel_offset() -> float:
    """Distance en mètres entre le capteur de sonde et le bas de la quille.

    Sert uniquement quand SignalK ne publie pas `depth/belowKeel` et qu'il faut
    se rabattre sur `depth/belowTransducer`, mesuré depuis le capteur : le
    dégagement réel sous la quille est plus petit de cet écart. Non réglé, la
    valeur vaut 0 et la profondeur reportée **surestime** le fond disponible.
    """
    try:
        offset = float(load_config().get("keel_offset") or 0)
    except (TypeError, ValueError):
        return 0.0
    # Un écart négatif *augmenterait* la profondeur reportée, c'est-à-dire
    # dans le sens qui rassure à tort. Le capteur est au-dessus du bas de la
    # quille ou au même niveau, jamais en dessous : la valeur est donc positive.
    return max(offset, 0.0)


def is_configured() -> bool:
    return bool(get_signalk_host())


# ── Adresses SignalK récentes ──
# Les serveurs essayés depuis cette machine (le Pi, le Mac, l'iKommunicate…),
# rappelés d'un toucher dans les Réglages. Chaque entrée : `address`, ce qui
# va dans la case (le nom .local quand la machine en annonce un, sinon l'IP),
# `name`, le nom affiché, et `ip`, l'adresse IP et le port d'origine. La
# plus récente d'abord, RECENT_HOSTS au plus.
RECENT_HOSTS = 5


def get_recent_hosts() -> list[dict]:
    recent = load_config().get("signalk_recent") or []
    return [e for e in recent if isinstance(e, dict) and e.get("address")]


def remember_host(entry: dict):
    """Met l'entrée en tête ; une entrée de même adresse ou de même IP part."""
    cles = {entry.get("address"), entry.get("ip")} - {None}
    autres = [e for e in get_recent_hosts() if not ({e.get("address"), e.get("ip")} & cles)]
    save_config({"signalk_recent": [entry] + autres[: RECENT_HOSTS - 1]})


def forget_host(address: str):
    save_config({"signalk_recent": [e for e in get_recent_hosts() if e.get("address") != address]})


# ── Wifi du bord ──
# Pour le QR code « Rejoindre le wifi du bord » de la page Inviter un
# équipier. Dans config.yaml, propre à la machine comme SignalK : c'est le
# réseau autour du Pi, pas une donnée d'un navire de la base.
def get_wifi() -> dict | None:
    """{ssid, password} ou None quand le nom du réseau n'est pas renseigné.
    Un mot de passe vide : réseau ouvert."""
    cfg = load_config()
    ssid = (cfg.get("wifi_ssid") or "").strip()
    if not ssid:
        return None
    return {"ssid": ssid, "password": cfg.get("wifi_password") or ""}


# Le wifi auquel la machine est connectée, lu par NetworkManager (le Pi,
# Debian trixie) : le QR code suit le réseau réel sans passer par les
# Réglages (03/12/2026, après un test sur un autre réseau resté affiché).
# Le mot de passe n'est lisible que par root : `sudo -n`, le compte pi
# pouvant sudo sans mot de passe. Rien sur le Mac (pas de nmcli) : le
# réglage manuel sert alors, et aussi quand le réseau n'est pas un simple
# WPA (entreprise) ou que sudo refuse. Gardé une minute.
_wifi_cache: dict = {}


def _nmcli(*args: str, sudo: bool = False) -> str:
    cmd = (["sudo", "-n"] if sudo else []) + ["nmcli", *args]
    sortie = subprocess.run(cmd, capture_output=True, text=True, timeout=5, check=True).stdout
    # Retour à la ligne final ôté, pas les espaces (un mot de passe peut en
    # finir) ; le mode terse de nmcli échappe « : » et « \\ » d'une barre.
    return re.sub(r"\\(.)", r"\1", sortie.removesuffix("\n"))


def detect_wifi() -> dict | None:
    """{ssid, password} du wifi actif de cette machine, ou None. Bloquant :
    à appeler dans un thread."""
    if time.monotonic() - _wifi_cache.get("quand", -1e9) < 60:
        return _wifi_cache["wifi"]
    wifi = None
    if shutil.which("nmcli"):
        try:
            for ligne in _nmcli("-t", "-f", "TYPE,NAME", "connection", "show", "--active").splitlines():
                genre, _, nom = ligne.partition(":")
                if genre != "802-11-wireless":
                    continue
                ssid = _nmcli("-g", "802-11-wireless.ssid", "connection", "show", nom)
                securite = _nmcli("-g", "802-11-wireless-security.key-mgmt", "connection", "show", nom)
                if not securite or securite == "none":
                    wifi = {"ssid": ssid, "password": ""}
                elif securite in ("wpa-psk", "sae"):
                    mdp = _nmcli("-s", "-g", "802-11-wireless-security.psk", "connection", "show", nom, sudo=True)
                    if mdp:
                        wifi = {"ssid": ssid, "password": mdp}
                break
            wifi = wifi if wifi and wifi["ssid"] else None
        except (subprocess.SubprocessError, OSError, ValueError):
            wifi = None
    _wifi_cache.update(quand=time.monotonic(), wifi=wifi)
    return wifi


def wifi_du_bord() -> dict | None:
    """Le wifi du QR code : celui détecté sur la machine, sinon celui des
    Réglages. Bloquant (nmcli) : à appeler dans un thread."""
    detecte = detect_wifi()
    return dict(detecte, auto=True) if detecte else get_wifi()
