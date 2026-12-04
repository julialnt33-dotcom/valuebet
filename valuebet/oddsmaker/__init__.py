"""OddsMaker : les propres cotes de ValueBet, indépendantes des bookmakers, qui se vérifient et se corrigent seules.

model.py    forces des équipes (buts + tirs), deux mi-temps, tirs
markets.py  probabilité de chaque pari à partir du modèle
tracker.py  cotes figées avant match, réglées après, poids / corrections / coupures par type de pari
tune.py     test sur le passé sans information future, réglage champion / challenger
service.py  branchement sur ValueBet (entraînement quotidien, réglage hebdomadaire, cotes publiées)
"""
