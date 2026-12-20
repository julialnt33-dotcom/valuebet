"""Le juste prix de chaque pari : Pinnacle et la bourse Smarkets, réunis selon leur précision et leur fraîcheur.

Pour un pari d'un bookmaker, relevé à telle heure, jusqu'à quatre avis :
  - la bourse, directement (imprécision : un quart de l'écart acheteur / vendeur) ;
  - la bourse, par la loi des scores qui reproduit ses marchés les plus serrés (`implied`) ;
  - Pinnacle sans sa marge, directement ;
  - Pinnacle, par la même loi des scores.
Chaque avis perd en précision quand son relevé est éloigné de celui du bookmaker. La chance retenue est leur moyenne (en log-cotes)
pondérée par leur précision, et l'imprécision finale compte aussi leur désaccord : `low = p - err` est la chance prudente.
"""
from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime

from . import implied
from .board_engine import SHARP, no_vig

ERR_PIN, ERR_EX, ERR_FIT = 0.004, 0.003, 0.008       # imprécision de base, en points de chance
SPREAD_PART = 0.25                                   # part de l'écart acheteur / vendeur comptée comme imprécision
PER_H, AGE_MAX = 0.002, 0.015                        # perte de précision par heure d'écart entre les deux relevés
GAP_H = 8                                            # au-delà, l'avis ne compte plus
TIGHT = 0.03                                         # marchés de la bourse assez serrés pour ajuster la loi des scores
NEAR_H, MOVED = 2, 0.02                              # deux relevés à plus de 2 h d'écart : le 1N2 ne doit pas avoir bougé de 2 points


@dataclass
class Ref:
    p: float                 # chance retenue
    err: float               # imprécision (points de chance)
    src: str                 # « bourse et Pinnacle », « bourse », « Pinnacle »
    direct: bool             # au moins un avis vient d'un prix coté, pas seulement de la loi des scores
    pinnacle: float | None = None
    bourse: float | None = None

    @property
    def low(self) -> float:
        return max(1e-4, self.p - self.err)


def canon(market: str, period: str, line: str, outcome: str) -> tuple[str, str, str, str]:
    """Même pari, même clé : « résultat à la mi-temps » et « 1N2, 1re mi-temps » ne font qu'un, quel que soit le bookmaker."""
    period = period or "FULL_TIME"
    if market == "HALF_TIME_RESULT":
        market, period = "MATCH_RESULT", "FIRST_HALF"
    elif market == "HALF_TIME_OVER_UNDER":
        market, period = "OVER_UNDER", "FIRST_HALF"
    o = outcome or ""
    if o.startswith("rb:"):
        r, _, b = o[3:].partition("|")
        o = f"rb:{r}|{'YES' if b in ('True', 'true', 'YES', 'yes') else 'NO'}"
    if o[:3] in ("rt:", "rb:", "hf:") or o[:2] == "s:":
        line = ""
    elif line not in ("", None):
        try:
            line = f"{float(line):g}"
        except ValueError:
            pass
    return market, period, line or "", o


def _logit(p: float) -> float:
    p = min(max(p, 1e-5), 1 - 1e-5)
    return math.log(p / (1 - p))


def _hours(a: str, b: str) -> float:
    return abs((datetime.fromisoformat(a) - datetime.fromisoformat(b)).total_seconds()) / 3600


class Reference:
    """`quotes` : cotes des bookmakers (Pinnacle compris) ; `exchange` : {match: {"at": date, "p": {pari: (chance, écart)}}}."""

    def __init__(self, quotes: list, exchange: dict | None = None, fits: dict | None = None):
        self.pin, self.pin_at, self.pin_old = defaultdict(dict), {}, {}
        ps = [q for q in quotes if q.book == SHARP]
        at = {q.sel: q.fetched_at for q in ps}
        for sel, b in no_vig(ps).items():
            if SHARP in b:
                k = canon(*sel[1:])
                self.pin[sel[0]][k] = b[SHARP]
                self.pin_at[(sel[0], k)] = at[sel]
        for q in ps:
            self.pin_old[q.event] = min(self.pin_old.get(q.event, "9"), q.fetched_at)
        self.ex = exchange or {}
        self._fit = dict(fits or {})          # {("bourse" | "pin", match): Implied} déjà ajustés
        self.no_fit = fits is not None

    # ------------------------------------------------------------- loi des scores
    def targets(self, src: str, eid: str) -> dict:
        if src == "pin":
            return dict(self.pin.get(eid) or {})
        return {k: p for k, (p, w) in ((self.ex.get(eid) or {}).get("p") or {}).items() if w <= TIGHT}

    def fit(self, src: str, eid: str):
        k = (src, eid)
        if k not in self._fit:
            self._fit[k] = None if self.no_fit else implied.fit(self.targets(src, eid))
        return self._fit[k]

    def best_fit(self, eid: str):
        """La loi des scores la plus fraîche du match : celle de la bourse, sinon celle de Pinnacle."""
        return (self.fit("bourse", eid) if eid in self.ex else None) or (self.fit("pin", eid) if eid in self.pin else None)

    def result(self, eid: str) -> dict | None:
        """1N2 de référence du match (bourse, sinon Pinnacle), pour savoir si le marché a bougé."""
        for d in ({k: v[0] for k, v in ((self.ex.get(eid) or {}).get("p") or {}).items()}, self.pin.get(eid) or {}):
            r = {o: d.get(("MATCH_RESULT", "FULL_TIME", "", o)) for o in ("HOME", "DRAW", "AWAY")}
            if None not in r.values():
                return r
        return None

    # ------------------------------------------------------------- un pari
    def look(self, sel: tuple, at: str) -> Ref | None:
        """Juste prix du pari `sel` (match, marché, période, ligne, issue) au moment `at` du relevé du bookmaker."""
        eid, k = sel[0], canon(*sel[1:])
        seen = []                                       # (chance, imprécision, source, direct)
        x = self.ex.get(eid)
        if x and (gap := _hours(at, x["at"])) <= GAP_H:
            age = min(AGE_MAX, PER_H * gap)
            hit = x["p"].get(k)
            if hit:
                seen.append((hit[0], ERR_EX + SPREAD_PART * hit[1] + age, "bourse", True))
            d = implied.derived(self.fit("bourse", eid), {a: v[0] for a, v in x["p"].items() if a[0] == "MATCH_RESULT"}, *k)
            if d is not None:
                exact = k[0] in ("DOUBLE_CHANCE", "DRAW_NO_BET") and ("MATCH_RESULT", k[1], "", "HOME") in x["p"]
                seen.append((d, (ERR_EX if exact else ERR_FIT) + age, "bourse", exact))
        pin = self.pin.get(eid)
        if pin:
            hit = pin.get(k)
            gap = _hours(at, self.pin_at[(eid, k)] if hit else self.pin_old[eid])
            if gap <= GAP_H:
                age = min(AGE_MAX, PER_H * gap)
                if hit:
                    seen.append((hit, ERR_PIN + age, "Pinnacle", True))
                d = implied.derived(self.fit("pin", eid), pin, *k) if not hit else None
                if d is not None:
                    seen.append((d, ERR_FIT + ERR_PIN / 2 + age, "Pinnacle", False))
        seen = [s for s in seen if 0.001 < s[0] < 0.999]
        if not seen:
            return None
        w = [1 / s[1] ** 2 for s in seen]
        z = sum(a * _logit(s[0]) for a, s in zip(w, seen)) / sum(w)
        p = 1 / (1 + math.exp(-z))
        apart = math.sqrt(sum(a * (s[0] - p) ** 2 for a, s in zip(w, seen)) / sum(w))
        err = max(0.003, math.sqrt(1 / sum(w) + apart ** 2))
        src = {s[2] for s in seen}
        one = lambda n: next((round(s[0], 4) for s in sorted(seen, key=lambda s: s[1]) if s[2] == n), None)
        return Ref(p, err, "bourse et Pinnacle" if len(src) == 2 else src.pop(), any(s[3] for s in seen), one("Pinnacle"), one("bourse"))
