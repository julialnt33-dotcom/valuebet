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
}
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
    if na == nb or _core(na) == _core(nb):
        return True
    ca, cb = _core(na), _core(nb)
    if ca in cb or cb in ca:
        return min(len(ca), len(cb)) >= 4
    ta, tb = set(ca.split()), set(cb.split())
    if ta & tb and any(len(t) >= 5 for t in ta & tb):
        return True
    return difflib.SequenceMatcher(None, ca, cb).ratio() >= 0.72
