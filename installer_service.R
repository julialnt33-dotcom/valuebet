# =====================================================================
#  ValueBet : installation du service automatique sur macOS
#  À lancer une fois dans RStudio :  source("installer_service.R")
#  Le site démarre ensuite tout seul à chaque ouverture de session et fait
#  son cycle quotidien sans intervention : http://localhost:8000
#  Désinstaller : system("launchctl unload -w ~/Library/LaunchAgents/com.valuebet.app.plist")
# =====================================================================

src  <- normalizePath(getwd())
dest <- file.path(Sys.getenv("HOME"), "ValueBet")   # hors de Documents : pas de blocage macOS
plist <- file.path(Sys.getenv("HOME"), "Library", "LaunchAgents", "com.valuebet.app.plist")
stopifnot(file.exists(file.path(src, "valuebet", "api.py")))

# 1. Arrêter une interface lancée à la main depuis RStudio
if (exists("serveur")) try(serveur$kill(), silent = TRUE)
system(paste("launchctl unload", shQuote(plist)), ignore.stderr = TRUE)

# 2. Copier le projet (la base et la clé sont gardées si le service existe déjà)
dir.create(dest, showWarnings = FALSE)
items <- list.files(src, all.files = TRUE, no.. = TRUE)
items <- setdiff(items, c(".venv", ".pytest_cache", if (dir.exists(file.path(dest, "data"))) "data"))
for (it in items) file.copy(file.path(src, it), dest, recursive = TRUE, overwrite = TRUE)
if (!file.exists(file.path(dest, ".env"))) file.copy(file.path(dest, ".env.example"), file.path(dest, ".env"))

# 3. Réglages : compétitions principales, 1N2, automatisation à 8 h
env_file <- file.path(dest, ".env")
set_env <- function(key, value) {
  env <- readLines(env_file, warn = FALSE)
  i <- grep(paste0("^", key, "="), env)
  if (length(i)) env[i] <- paste0(key, "=", value) else env <- c(env, paste0(key, "=", value))
  writeLines(env, env_file)
}
set_env("LEAGUES", paste(c("soccer_france_ligue_one", "soccer_epl", "soccer_spain_la_liga", "soccer_italy_serie_a",
                           "soccer_uefa_champs_league", "soccer_france_ligue_two"), collapse = ","))
set_env("ODDS_MARKETS", "h2h")
set_env("AUTO_SCHEDULER", "1")
set_env("DAILY_HOUR", "8")
set_env("DEMO", "0")

# 4. Environnement Python dédié et stable
if (!exists("py")) {
  library(reticulate)
  py_require(c("numpy", "scipy", "pandas", "requests", "fastapi", "uvicorn", "pytest", "httpx"), python_version = "3.12")
  py <- py_config()$python
}
venv_py <- file.path(dest, ".venv", "bin", "python")
if (!file.exists(venv_py)) system2(py, c("-m", "venv", shQuote(file.path(dest, ".venv"))))
system2(venv_py, c("-m", "pip", "install", "-q", "--upgrade", "pip"))
system2(venv_py, c("-m", "pip", "install", "-q", "-r", shQuote(file.path(dest, "requirements.txt"))))

# 5. Service macOS : démarre à l'ouverture de session et redémarre en cas d'arrêt
dir.create(dirname(plist), showWarnings = FALSE, recursive = TRUE)
dir.create(file.path(dest, "data"), showWarnings = FALSE)
writeLines(c(
  '<?xml version="1.0" encoding="UTF-8"?>',
  '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">',
  '<plist version="1.0"><dict>',
  '  <key>Label</key><string>com.valuebet.app</string>',
  '  <key>ProgramArguments</key><array>',
  paste0('    <string>', venv_py, '</string>'),
  '    <string>-m</string><string>uvicorn</string><string>valuebet.api:app</string>',
  '    <string>--host</string><string>127.0.0.1</string><string>--port</string><string>8000</string>',
  '  </array>',
  paste0('  <key>WorkingDirectory</key><string>', dest, '</string>'),
  '  <key>EnvironmentVariables</key><dict><key>PYTHONUTF8</key><string>1</string></dict>',
  '  <key>RunAtLoad</key><true/>',
  '  <key>KeepAlive</key><true/>',
  paste0('  <key>StandardOutPath</key><string>', file.path(dest, "data", "service.log"), '</string>'),
  paste0('  <key>StandardErrorPath</key><string>', file.path(dest, "data", "service.log"), '</string>'),
  '</dict></plist>'), plist)
system(paste("launchctl load -w", shQuote(plist)))

# 6. Vérification
Sys.sleep(6)
ok <- tryCatch({ readLines("http://127.0.0.1:8000/api/status", warn = FALSE); TRUE }, error = function(e) FALSE)
cat(if (ok) "\nVALUEBET OK : service installé, site sur http://localhost:8000\n"
    else paste0("\nVALUEBET ERREUR : voir ", file.path(dest, "data", "service.log"), "\n"))
