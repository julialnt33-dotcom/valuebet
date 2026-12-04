"""Test sur le passé et réglage automatique d'OddsMaker (sans aucune information future).

Chaque semaine du passé, le modèle est réentraîné avec les seuls matchs déjà joués, puis il cote les matchs de la
semaine. On compare ses probabilités :
  - aux résultats réels (log loss : plus elle est basse, mieux c'est) ;
  - aux cotes du marché disponibles avant le match (Pinnacle d'ouverture, moyenne du marché), et à la clôture
    de Pinnacle, la référence la plus dure ;
  - au mélange « marché + modèle » : si ajouter le modèle au marché fait baisser la log loss, le modèle apporte
    une information que le marché n'a pas (encore) intégrée. C'est ce qui compte pour ValueBet.

Réglage (« champion / challenger ») : une recherche coordonnée sur les réglages (demi-vie, part des tirs,
niveau des promus, régularisation), jugée sur les saisons de réglage ; la saison la plus récente est gardée de
côté pour mesurer honnêtement le résultat. Un nouveau réglage ne remplace l'ancien que s'il fait mieux d'au
moins `MIN_GAIN` sur la log loss.
"""
from __future__ import annotations

import math
from dataclasses import replace

import numpy as np
import pandas as pd

from .model import Config, MatchModel

MIN_GAIN = 0.0015       # amélioration minimale de log loss pour changer de réglage (évite de suivre le bruit)
GRID = {"half_life": [120, 180, 240, 360, 500], "alpha": [1.0, 0.7, 0.5, 0.35, 0.2],
        "promo": [0.0, -0.1, -0.2, -0.3], "l2": [0.005, 0.02, 0.06]}


def _nv(*odds) -> list | None:
    """Probabilités sans marge (méthode power)."""
    try:
        o = [float(x) for x in odds]
    except (TypeError, ValueError):
        return None
    if any(not (x > 1) or math.isnan(x) for x in o):
        return None
    lo, hi = 1.0, 3.0
    for _ in range(40):
        k = (lo + hi) / 2
        if sum((1 / x) ** k for x in o) > 1:
            lo = k
        else:
            hi = k
    return [(1 / x) ** hi for x in o]


def _col(df, *names):
    for n in names:
        if n in df.columns:
            return df[n]
    return pd.Series(np.nan, index=df.index)


def walk_forward(df: pd.DataFrame, cfg: Config, start, end, step_days: int = 7) -> pd.DataFrame:
    """Probabilités du modèle pour chaque match entre start et end, chaque modèle n'ayant vu que le passé."""
    df = df.dropna(subset=["home", "away", "hg", "ag"]).sort_values("date")
    start, end = pd.Timestamp(start), pd.Timestamp(end)
    rows, t = [], start
    while t < end:
        nxt = t + pd.Timedelta(days=step_days)
        week = df[(df["date"] >= t) & (df["date"] < nxt)]
        if len(week):
            try:
                m = MatchModel(cfg).fit(df, ref_date=t)
            except ValueError:
                m = None
            for _, r in week.iterrows():
                if m is None or not (m.knows(r["home"]) and m.knows(r["away"])):
                    continue
                mp = m.match(r["home"], r["away"])
                ft, m1 = mp.ft, mp.m1
                i, j = np.indices(ft.shape)
                i1, j1 = np.indices(m1.shape)
                rows.append({
                    "date": r["date"], "home": r["home"], "away": r["away"], "hg": r["hg"], "ag": r["ag"],
                    "hthg": r.get("HTHG"), "htag": r.get("HTAG"),
                    "pH": ft[i > j].sum(), "pD": ft[i == j].sum(), "pA": ft[i < j].sum(),
                    "pO25": ft[i + j > 2.5].sum(), "pBTTS": ft[(i > 0) & (j > 0)].sum(),
                    "p1H": m1[i1 > j1].sum(), "p1D": m1[i1 == j1].sum(), "p1A": m1[i1 < j1].sum(),
                    "p1O05": 1 - m1[0, 0],
                    "PSH": r.get("PSH"), "PSD": r.get("PSD"), "PSA": r.get("PSA"),
                    "PSCH": r.get("PSCH"), "PSCD": r.get("PSCD"), "PSCA": r.get("PSCA"),
                    "O25": _first(r, "PC>2.5", "P>2.5", "Avg>2.5", "BbAv>2.5"),
                    "U25": _first(r, "PC<2.5", "P<2.5", "Avg<2.5", "BbAv<2.5"),
                })
        t = nxt
    return pd.DataFrame(rows)


def _first(r, *keys):
    for k in keys:
        v = r.get(k)
        if v is not None and v == v:
            return v
    return None


def _ll(p, y) -> float:
    p = np.clip(np.asarray(p, float), 1e-6, 1 - 1e-6)
    return float(-np.mean(np.log(np.where(np.asarray(y) == 1, p, 1 - p)))) if len(p) else float("nan")


def _ll3(P, y) -> float:
    P = np.clip(np.asarray(P, float), 1e-6, 1)
    return float(-np.mean(np.log(P[np.arange(len(y)), y]))) if len(y) else float("nan")


def score(pred: pd.DataFrame) -> dict:
    """Log loss du modèle, du marché et des mélanges, par type de pari."""
    if pred.empty:
        return {}
    y = np.where(pred.hg > pred.ag, 0, np.where(pred.hg == pred.ag, 1, 2))
    model = pred[["pH", "pD", "pA"]].to_numpy(float)
    out = {"n": len(pred), "1N2": {"modèle": _ll3(model, y)}}
    for name, cols in (("Pinnacle ouverture", ("PSH", "PSD", "PSA")), ("Pinnacle clôture", ("PSCH", "PSCD", "PSCA"))):
        mk = [_nv(*r) for r in pred[list(cols)].itertuples(index=False)]
        ok = np.array([m is not None for m in mk])
        if ok.sum() < 50:
            continue
        M = np.array([m for m in mk if m is not None])
        sub = model[ok]
        out["1N2"][name] = _ll3(M, y[ok])
        out["1N2"][f"modèle (mêmes matchs que {name})"] = _ll3(sub, y[ok])
        best = min(((w, _ll3((1 - w) * M + w * sub, y[ok])) for w in np.arange(0, 0.51, 0.05)), key=lambda x: x[1])
        out["1N2"][f"{name} + modèle"] = {"poids_modèle": round(float(best[0]), 2), "log_loss": best[1]}
        if name == "Pinnacle ouverture":
            close = [_nv(*r) for r in pred[["PSCH", "PSCD", "PSCA"]].itertuples(index=False)]
            okc = np.array([c is not None for c in close]) & ok
            if okc.sum() > 50:
                C = np.array([c for c, k in zip(close, okc) if k])
                Mo = np.array([m for m, k in zip(mk, okc) if k])
                Sm = model[okc]
                # vers où bouge le marché entre l'ouverture et la clôture ? Si le modèle annonce ce mouvement,
                # il contient de l'information : distance à la clôture du mélange vs de l'ouverture seule
                d_open = float(np.mean(np.abs(Mo - C)))
                d_mix = {w: float(np.mean(np.abs((1 - w) * Mo + w * Sm - C))) for w in (0.1, 0.2, 0.3)}
                out["1N2"]["écart à la clôture"] = {"ouverture seule": d_open, **{f"ouverture + {int(w*100)} % modèle": v
                                                                                   for w, v in d_mix.items()}}
    yo = (pred.hg + pred.ag > 2.5).astype(int).to_numpy()
    out["Plus/moins 2,5"] = {"modèle": _ll(pred.pO25, yo)}
    mk = [_nv(o, u) for o, u in zip(pred.O25, pred.U25)]
    ok = np.array([m is not None for m in mk])
    if ok.sum() > 50:
        M = np.array([m[0] for m in mk if m is not None])
        out["Plus/moins 2,5"]["marché"] = _ll(M, yo[ok])
        out["Plus/moins 2,5"]["modèle (mêmes matchs)"] = _ll(pred.pO25.to_numpy()[ok], yo[ok])
        best = min(((w, _ll((1 - w) * M + w * pred.pO25.to_numpy()[ok], yo[ok])) for w in np.arange(0, 0.51, 0.05)),
                   key=lambda x: x[1])
        out["Plus/moins 2,5"]["marché + modèle"] = {"poids_modèle": round(float(best[0]), 2), "log_loss": best[1]}
    out["Les 2 équipes marquent"] = {"modèle": _ll(pred.pBTTS, ((pred.hg > 0) & (pred.ag > 0)).astype(int))}
    ht = pred.dropna(subset=["hthg", "htag"])
    if len(ht):
        y1 = np.where(ht.hthg > ht.htag, 0, np.where(ht.hthg == ht.htag, 1, 2))
        out["Mi-temps 1N2"] = {"modèle": _ll3(ht[["p1H", "p1D", "p1A"]].to_numpy(float), y1),
                               "fréquences seules": _ll3(np.tile(np.bincount(y1, minlength=3) / len(y1), (len(y1), 1)), y1)}
    # référence naïve : fréquences 1N2 de la compétition
    freq = np.bincount(y, minlength=3) / len(y)
    out["1N2"]["fréquences seules"] = _ll3(np.tile(freq, (len(y), 1)), y)
    return out


def objective(preds: list[pd.DataFrame]) -> float:
    """Critère de réglage : log loss 1N2 + plus/moins 2,5 + mi-temps, tous championnats confondus."""
    p = pd.concat(preds, ignore_index=True)
    if p.empty:
        return float("inf")
    y = np.where(p.hg > p.ag, 0, np.where(p.hg == p.ag, 1, 2))
    ll = _ll3(p[["pH", "pD", "pA"]].to_numpy(float), y) + _ll(p.pO25, (p.hg + p.ag > 2.5).astype(int))
    ht = p.dropna(subset=["hthg", "htag"])
    if len(ht):
        y1 = np.where(ht.hthg > ht.htag, 0, np.where(ht.hthg == ht.htag, 1, 2))
        ll += 0.5 * _ll3(ht[["p1H", "p1D", "p1A"]].to_numpy(float), y1)
    return ll


def tune(frames: dict[str, pd.DataFrame], start, end, base: Config | None = None, rounds: int = 2,
         log=print) -> tuple[Config, float, float]:
    """Recherche coordonnée du meilleur réglage. Renvoie (réglage, critère du réglage de départ, critère final)."""
    cur = base or Config()

    def evaluate(c):
        return objective([walk_forward(df, c, start, end, step_days=14) for df in frames.values()])
    cur_score = start_score = evaluate(cur)
    log(f"réglage de départ {cur.to_dict()} → {cur_score:.4f}")
    for _ in range(rounds):
        changed = False
        for k, vals in GRID.items():
            for v in vals:
                if getattr(cur, k) == v:
                    continue
                c = replace(cur, **{k: float(v)})
                s = evaluate(c)
                if s < cur_score - MIN_GAIN / 4:
                    log(f"  {k}={v} → {s:.4f} (mieux)")
                    cur, cur_score, changed = c, s, True
        if not changed:
            break
    return cur, start_score, cur_score


def main() -> None:
    import argparse
    import json
    from ..sources import football_data
    ap = argparse.ArgumentParser(description="Test sur le passé d'OddsMaker")
    ap.add_argument("codes", nargs="+", help="codes football-data (F1, E0, SP1…)")
    ap.add_argument("--debut", required=True)
    ap.add_argument("--fin", required=True)
    ap.add_argument("--regler", action="store_true", help="chercher d'abord le meilleur réglage")
    a = ap.parse_args()
    frames = {c: football_data.load(c) for c in a.codes}
    cfg = Config()
    if a.regler:
        cfg, _, _ = tune(frames, a.debut, a.fin)
    pred = pd.concat([walk_forward(df, cfg, a.debut, a.fin) for df in frames.values()], ignore_index=True)
    print(json.dumps({"réglage": cfg.to_dict(), "résultats": score(pred)}, ensure_ascii=False, indent=1, default=float))


if __name__ == "__main__":
    main()
