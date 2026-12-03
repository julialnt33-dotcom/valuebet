# =====================================================================
#  ValueBet : lancement depuis RStudio
#  1. Décompresse valuebet.zip, puis ouvre ce fichier dans RStudio.
#  2. Exécute les étapes une par une : place le curseur dans un bloc
#     et fais Ctrl+Entrée (Cmd+Entrée sur Mac), ligne par ligne.
#  L'outil est écrit en Python : R s'occupe seulement de l'installer
#  et de le lancer (via le package reticulate).
# =====================================================================

# ---- Étape 0 : se placer dans le dossier du projet ------------------
if (!requireNamespace("rstudioapi", quietly = TRUE)) install.packages("rstudioapi")
dossier <- dirname(rstudioapi::getSourceEditorContext()$path)
setwd(dossier)
Sys.setenv(PYTHONUTF8 = "1")   # accents corrects dans la console
print(dossier)

# ---- Étape 1 : installer Python et les bibliothèques (quelques minutes la 1re fois)
if (!requireNamespace("reticulate", quietly = TRUE)) install.packages("reticulate")
if (!requireNamespace("processx", quietly = TRUE)) install.packages("processx")
library(reticulate)
py_require(c("numpy", "scipy", "pandas", "requests", "fastapi", "uvicorn", "pytest", "httpx"),
           python_version = "3.12")
py <- py_config()$python      # Python est téléchargé automatiquement, rien à compiler
print(py)
vb <- function(...) system2(py, c("-m", "valuebet.cli", ...))

# ---- Étape 2 : enregistrer ta clé The Odds API (une seule fois) -----
if (!file.exists(".env")) file.copy(".env.example", ".env")
cle <- readline("Colle ta clé The Odds API puis Entrée (ou juste Entrée pour passer) : ")
if (nzchar(trimws(cle))) {
  env <- readLines(".env")
  env[grepl("^ODDS_API_KEY=", env)] <- paste0("ODDS_API_KEY=", trimws(cle))
  writeLines(env, ".env")
  cat("Clé enregistrée dans .env\n")
}

# ---- Étape 3 : vérifier que tout marche ------------------------------
system2(py, c("-m", "pytest", "-q"))     # doit afficher « 17 passed »

# ---- Étape 4 : vraies données Ligue 1 (pas besoin de clé) -----------
vb("prepare")          # télécharge 4 saisons de Ligue 1 et entraîne le modèle
vb("backtest", "F1")   # simulation sur les saisons passées : regarde « avg_clv » et « log_loss »

# ---- Étape 5 : vraies cotes Betclic + Pinnacle (clé nécessaire) -----
vb("odds")             # consomme quelques crédits sur les 500 gratuits du mois
vb("select")           # calcule les 3 classements

# ---- Étape 6 : ouvrir l'interface -----------------------------------
serveur <- processx::process$new(py, c("-m", "uvicorn", "valuebet.api:app", "--port", "8000"),
                                 wd = dossier, stdout = "|", stderr = "2>&1")
Sys.sleep(3)
browseURL("http://localhost:8000")

# Pour arrêter l'interface :
# serveur$kill()

# ---- Ensuite, chaque jour --------------------------------------------
# vb("odds"); vb("select")   # le matin ou avant les matchs
# vb("post")                 # le lendemain : résultats et bilan
# Option démo (données fictives, efface la base) : vb("demo")
