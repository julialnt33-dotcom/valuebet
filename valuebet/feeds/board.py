"""Tableau de cotes tenu à jour à partir d'un instantané puis de changements (« deltas »).

Implémente les règles du protocole PulseScore Stream v2 (https://api.pulsescore.net/api/stream/doc) :
- un tableau par flux (bookmaker/type/sport) : matchs indexés par eventId ;
- marchés indexés par marketKey = marketId, sinon canonicalMarket|period|line|rawName ;
- sélections indexées par selKey = selectionId, sinon canonicalOutcome|rawName|line ;
- ordre d'application d'un patch : set → unset → mDel → mAdd → mSet → selDel → sel ;
- toutes les valeurs sont absolues : réappliquer un message ne change rien (pas de doublon).
"""
from __future__ import annotations


def _num(v) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        return str(int(v)) if v.is_integer() else repr(v)
    return str(v)


def market_key(m: dict) -> str:
    if m.get("marketId") not in (None, ""):
        return _num(m["marketId"])
    return "|".join(_num(m.get(k)) for k in ("canonicalMarket", "period", "line", "rawName"))


def sel_key(s: dict) -> str:
    if s.get("selectionId") not in (None, ""):
        return _num(s["selectionId"])
    return "|".join(_num(s.get(k)) for k in ("canonicalOutcome", "rawName", "line"))


class Board:
    """Matchs d'un flux, sous forme indexée (marchés et sélections par clé)."""

    def __init__(self):
        self.events: dict[str, dict] = {}

    @staticmethod
    def _index(event: dict) -> dict:
        ev = {k: v for k, v in event.items() if k != "markets"}
        ev["markets"] = {}
        for m in event.get("markets") or []:
            mm = {k: v for k, v in m.items() if k != "selections"}
            mm["selections"] = {sel_key(s): dict(s) for s in m.get("selections") or []}
            ev["markets"][market_key(m)] = mm
        return ev

    def reset(self) -> None:
        self.events.clear()

    def upsert(self, event: dict) -> dict:
        eid = _num(event.get("eventId"))
        self.events[eid] = self._index(event)
        return self.events[eid]

    def remove(self, event_id) -> dict | None:
        return self.events.pop(_num(event_id), None)

    def patch(self, event_id, ch: dict) -> dict | None:
        ev = self.events.get(_num(event_id))
        if ev is None:
            return None              # patch d'un match inconnu : l'instantané suivant le rattrapera
        for k, v in (ch.get("set") or {}).items():
            ev[k] = v
        for k in ch.get("unset") or []:
            ev.pop(k, None)
        mk = ev["markets"]
        for k in ch.get("mDel") or []:
            mk.pop(_num(k), None)
        for m in ch.get("mAdd") or []:
            mm = {k: v for k, v in m.items() if k != "selections"}
            mm["selections"] = {sel_key(s): dict(s) for s in m.get("selections") or []}
            mk[market_key(m)] = mm
        for m in ch.get("mSet") or []:
            cur = mk.get(_num(m.get("k")))
            if cur is None:
                continue
            for k, v in m.items():
                if k == "k":
                    continue
                if v is None:
                    cur.pop(k, None)
                else:
                    cur[k] = v
        for s in ch.get("selDel") or []:
            cur = mk.get(_num(s.get("m")))
            if cur is not None:
                cur["selections"].pop(_num(s.get("k")), None)
        for s in ch.get("sel") or []:
            cur = mk.get(_num(s.get("m")))
            if cur is not None:
                cur["selections"][_num(s.get("k"))] = {k: v for k, v in s.items() if k not in ("m", "k")}
        return ev

    @staticmethod
    def as_document(ev: dict) -> dict:
        """Remet un match au format « document REST » (listes) pour l'analyseur de marchés existant."""
        out = {k: v for k, v in ev.items() if k != "markets"}
        out["markets"] = [{**{k: v for k, v in m.items() if k != "selections"},
                           "selections": list(m["selections"].values())} for m in ev["markets"].values()]
        return out
