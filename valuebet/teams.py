"""Rapprochement des noms d'équipes entre sources (The Odds API vs football-data.co.uk).

Si aucune correspondance fiable n'est trouvée, le modèle n'est PAS utilisé pour ce match
(plutôt que de risquer d'appliquer les statistiques d'une autre équipe).
"""
from __future__ import annotations

import difflib
import re
import unicodedata

# Alias connus : nom normalisé côté cotes -> nom normalisé côté historique
ALIASES = {
    "paris saint germain": "paris sg", "olympique marseille": "marseille", "olympique lyonnais": "lyon",
    "as monaco": "monaco", "stade rennais": "rennes", "rc lens": "lens", "losc lille": "lille",
    "ogc nice": "nice", "stade brestois 29": "brest", "brest": "brest", "as saint etienne": "st etienne",
    "saint etienne": "st etienne", "manchester united": "man united", "manchester city": "man city",
    "tottenham hotspur": "tottenham", "wolverhampton wanderers": "wolves", "newcastle united": "newcastle",
    "nottingham forest": "nott m forest", "brighton and hove albion": "brighton", "west ham united": "west ham",
    "leicester city": "leicester", "sheffield united": "sheffield united", "atletico madrid": "ath madrid",
    "athletic bilbao": "ath bilbao", "real sociedad": "sociedad", "celta vigo": "celta", "real betis": "betis",
    "rayo vallecano": "vallecano", "deportivo alaves": "alaves", "espanyol": "espanol", "inter milan": "inter",
    "ac milan": "milan", "as roma": "roma", "hellas verona": "verona", "bayern munich": "bayern munich",
    "borussia dortmund": "dortmund", "bayer leverkusen": "leverkusen", "borussia monchengladbach": "m gladbach",
    "eintracht frankfurt": "ein frankfurt", "rb leipzig": "rb leipzig", "fc koln": "fc koln",
    # noms français (Unibet, Betclic) -> noms internationaux
    "la corogne": "la coruna", "deportivo la coruna": "la coruna", "deportivo": "la coruna", "grenade": "granada",
    "granada cf": "granada", "cordoue": "cordoba", "seville": "sevilla", "sevilla fc": "sevilla", "majorque": "mallorca",
    "rcd mallorca": "mallorca", "cadix": "cadiz", "gerone": "girona", "saragosse": "zaragoza",
    "real zaragoza": "zaragoza", "santander": "santander", "real racing club de santander": "santander",
    "racing santander": "santander", "racing de santander": "santander", "gijon": "sp gijon", "sporting gijon": "sp gijon",
    "real valladolid": "valladolid", "valence": "valencia", "barcelone": "barcelona", "fc barcelone": "barcelona",
    "atletico de madrid": "ath madrid", "atl madrid": "ath madrid", "ath bilbao": "ath bilbao", "athletic club": "ath bilbao",
    "real oviedo": "oviedo", "elche cf": "elche", "ca osasuna": "osasuna", "levante ud": "levante",
    "venise": "venezia", "naples": "napoli", "ssc naples": "napoli", "rome": "roma", "lazio rome": "lazio", "turin": "torino",
    "torino fc": "torino", "genes": "genoa", "florence": "fiorentina", "atalanta bergame": "atalanta",
    "juventus turin": "juventus", "milan ac": "milan", "inter milan": "inter", "internazionale": "inter",
    "manchester utd": "man united", "man utd": "man united", "nottingham": "nott m forest", "nottingham f": "nott m forest",
    "nottm forest": "nott m forest", "asse": "st etienne", "brighton hove": "brighton",
    "paris sg": "paris sg", "psg": "paris sg", "psv eindhoven": "psv", "psv": "psv", "olympique de marseille": "marseille", "ol": "lyon",
    # autres championnats lus sur Unibet (noms français) -> noms des fichiers football-data.co.uk
    "cologne": "fc koln", "fc cologne": "fc koln", "1 fc koln": "fc koln", "mayence": "mainz", "fsv mayence": "mainz",
    "mainz 05": "mainz", "b dortmund": "dortmund", "bor dortmund": "dortmund", "b monchengladbach": "m gladbach",
    "monchengladbach": "m gladbach", "bayern": "bayern munich", "fc bayern": "bayern munich", "werder breme": "werder bremen",
    "breme": "werder bremen", "hertha": "hertha", "fortuna dusseldorf": "dusseldorf", "dusseldorf": "dusseldorf",
    "nuremberg": "nurnberg", "sporting portugal": "sp lisbon", "sporting cp": "sp lisbon", "sporting lisbonne": "sp lisbon",
    "sp braga": "sp braga", "braga": "sp braga", "sc braga": "sp braga", "vitoria guimaraes": "guimaraes",
    "ajax amsterdam": "ajax", "az alkmaar": "az alkmaar", "twente": "twente", "fc twente": "twente",
    "club bruges": "club brugge", "fc bruges": "club brugge", "la gantoise": "gent", "kaa gand": "gent", "gand": "gent",
    "standard liege": "standard", "union saint gilloise": "st gilloise", "royale union saint gilloise": "st gilloise",
    "celtic glasgow": "celtic", "glasgow rangers": "rangers", "paok salonique": "paok", "aek athenes": "aek",
    # vérifiés le 20 décembre 2026 sur les pages d'Unibet, la bourse Smarkets et les fichiers football-data.co.uk
    "queens park r": "qpr", "queens park rangers": "qpr", "wolverhampton": "wolves", "sheff utd": "sheffield united",
    "fortunasittard": "for sittard", "fortuna sittard": "for sittard", "spar rotterdam": "sparta rotterdam", "exce rotterdam": "excelsior",
    "excelsior rotterdam": "excelsior", "nec": "nijmegen", "nec nimegue": "nijmegen", "nec nijmegen": "nijmegen", "ado den haag": "den haag",
    "sporting": "sp lisbon", "sporting lisbon": "sp lisbon", "louvain": "oud heverlee leuven", "oh louvain": "oud heverlee leuven", "oh leuven": "oud heverlee leuven",
    "st trond": "st truiden", "saint trond": "st truiden", "sint truidense": "st truiden", "sint truiden": "st truiden", "rc genk": "genk", "krc genk": "genk",
    "hellas verone": "verona", "verone": "verona", "padoue": "padova", "modene": "modena", "modena fc 2018": "modena", "palerme": "palermo",
    "aris salonique": "aris", "aris thessaloniki": "aris", "celta fortuna": "celta b", "rc celta fortuna": "celta b",
    "aek athens": "aek", "paok thessaloniki": "paok", "paok salonika": "paok", "olympiacos": "olympiakos", "olympiacos piraeus": "olympiakos",
    "olympiakos le piree": "olympiakos", "olympiakos piree": "olympiakos", "panathinaikos athenes": "panathinaikos",
}
# Marqueurs d'équipes réserve, jeunes ou féminines : jamais confondues avec l'équipe première
_RESERVE = {"b", "ii", "u19", "u20", "u21", "u23", "fortuna", "women", "w", "feminin", "femenino", "feminine", "res", "reserves"}
_STOP = {"fc", "afc", "cf", "sc", "ac", "as", "ssc", "us", "sv", "rc", "cd", "ud", "fk", "sk", "ca", "club", "de"}


def normalize(name: str) -> str:
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"[^a-z0-9 ]", " ", s.replace("&", " and "))
    return re.sub(r"\s+", " ", s).strip()


def _core(s: str) -> str:
    return " ".join(w for w in s.split() if w not in _STOP) or s


def match_team(name: str, candidates: list[str], cutoff: float = 0.78) -> str | None:
    """Renvoie le nom de `candidates` correspondant à `name`, ou None si incertain."""
    if name in candidates:
        return name
    norm = {normalize(c): c for c in candidates}
    n = normalize(name)
    n = ALIASES.get(n, n)
    if n in norm:
        return norm[n]
    core = {_core(k): v for k, v in norm.items()}
    if _core(n) in core:
        return core[_core(n)]
    best = difflib.get_close_matches(_core(n), list(core), n=1, cutoff=cutoff)
    return core[best[0]] if best else None


def same_team(a: str, b: str) -> bool:
    """Deux noms désignent-ils la même équipe ? (sources différentes, langues différentes)"""
    na, nb = normalize(a), normalize(b)
    na, nb = ALIASES.get(na, na), ALIASES.get(nb, nb)
    if (set(na.split()) & _RESERVE) != (set(nb.split()) & _RESERVE):
        return False            # « Real Sociedad B » ou « Celta Fortuna » ne sont pas l'équipe première
    if na == nb or _core(na) == _core(nb):
        return True
    ca, cb = _core(na), _core(nb)
    if ca in cb or cb in ca:
        return min(len(ca), len(cb)) >= 4
    ta, tb = set(ca.split()), set(cb.split())
    if ta & tb and any(len(t) >= 5 for t in ta & tb):
        return True
    return difflib.SequenceMatcher(None, ca, cb).ratio() >= 0.72
