"""Sonde 13b (branche de travail) : prochain match connu des compétitions pas encore lues. Totaux seulement."""
from pathlib import Path
from valuebet import cloud, coffre, db
coffre.restore(Path("live"))
con = db.connect("live/state.db")
mins = cloud.schedule(con, "")          # calendrier en cache uniquement : aucun crédit
print("calendrier relu il y a", round((cloud.utcnow() - cloud._utc((db.kv_get(con, "c_schedule") or {}).get("at"))).total_seconds() / 3600, 1), "h")
for lg in ["soccer_efl_champ", "soccer_fa_cup", "soccer_netherlands_eredivisie", "soccer_belgium_first_div", "soccer_spl",
           "soccer_italy_serie_b", "soccer_germany_bundesliga2", "soccer_uefa_champs_league", "soccer_uefa_europa_league"]:
    print(f"{lg[7:]:28} prochain match dans {round(mins[lg] / 60, 1) if lg in mins else None} h ; relu par Unibet à moins de 72 h")
