"""Configuration centrale, lue depuis les variables d'environnement (fichier .env)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _load_dotenv(path: Path) -> None:
    """Chargement minimal d'un fichier .env (sans dépendance externe)."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


ROOT = Path(__file__).resolve().parent.parent
_load_dotenv(ROOT / ".env")


def _env(name: str, default: str) -> str:
    v = os.environ.get(name)
    return default if v is None or v.strip() == "" else v   # variable vide (ex. secret non défini) = valeur par défaut


def _f(name: str, default: float) -> float:
    return float(_env(name, str(default)))


def _i(name: str, default: int) -> int:
    return int(_env(name, str(default)))


def _b(name: str, default: bool) -> bool:
    return _env(name, "1" if default else "0").lower() in {"1", "true", "yes", "oui"}


# Clés The Odds API -> code de fichier football-data.co.uk (historique)
LEAGUES: dict[str, dict] = {
    "soccer_france_ligue_one": {"name": "Ligue 1", "fd": "F1", "tier": 1},
    "soccer_epl": {"name": "Premier League", "fd": "E0", "tier": 1},
    "soccer_spain_la_liga": {"name": "Liga", "fd": "SP1", "tier": 1},
    "soccer_italy_serie_a": {"name": "Serie A", "fd": "I1", "tier": 1},
    "soccer_uefa_champs_league": {"name": "Ligue des Champions", "fd": None, "tier": 1},
    "soccer_uefa_europa_league": {"name": "Ligue Europa", "fd": None, "tier": 1},
    "soccer_spain_copa_del_rey": {"name": "Coupe du Roi", "fd": None, "tier": 1},
    "soccer_france_ligue_two": {"name": "Ligue 2", "fd": "F2", "tier": 2},
    # Extension automatique (activée par EXTENDED_LEAGUES)
    "soccer_germany_bundesliga": {"name": "Bundesliga", "fd": "D1", "tier": 1},
    "soccer_netherlands_eredivisie": {"name": "Eredivisie", "fd": "N1", "tier": 2},
    "soccer_portugal_primeira_liga": {"name": "Primeira Liga", "fd": "P1", "tier": 2},
    "soccer_efl_champ": {"name": "Championship", "fd": "E1", "tier": 2},
    "soccer_belgium_first_div": {"name": "Pro League (BE)", "fd": "B1", "tier": 2},
    "soccer_turkey_super_league": {"name": "Süper Lig", "fd": "T1", "tier": 2},
    # lues sur les pages publiques d'Unibet (tous les types de paris) ; historique football-data.co.uk pour le modèle
    "soccer_spl": {"name": "Premiership (Écosse)", "fd": "SC0", "tier": 2},
    "soccer_greece_super_league": {"name": "Super League (Grèce)", "fd": "G1", "tier": 2},
    "soccer_spain_segunda_division": {"name": "LaLiga 2", "fd": "SP2", "tier": 2},
    "soccer_italy_serie_b": {"name": "Serie B", "fd": "I2", "tier": 2},
    "soccer_germany_bundesliga2": {"name": "2. Bundesliga", "fd": "D2", "tier": 2},
    # coupes : pas d'historique de coupe, modèle Elo (ClubElo) ; score à 90 minutes vérifié sans prolongation possible
    "soccer_italy_coppa_italia": {"name": "Coupe d'Italie", "fd": None, "tier": 2},
    "soccer_england_efl_cup": {"name": "EFL Cup", "fd": None, "tier": 2},
    "soccer_fa_cup": {"name": "FA Cup", "fd": None, "tier": 2},
    "soccer_france_coupe_de_france": {"name": "Coupe de France", "fd": None, "tier": 2},
    "soccer_germany_dfb_pokal": {"name": "Coupe d'Allemagne", "fd": None, "tier": 2},
    "soccer_uefa_europa_conference_league": {"name": "Ligue Conférence", "fd": None, "tier": 2},
}
# Coupes à élimination directe (un seul match) : prolongation possible, pas de score à la mi-temps dans nos sources
CUPS = {"soccer_spain_copa_del_rey", "soccer_italy_coppa_italia", "soccer_england_efl_cup", "soccer_fa_cup",
        "soccer_france_coupe_de_france", "soccer_germany_dfb_pokal"}
# Compétitions principales analysées chaque jour
CORE_LEAGUES = [
    "soccer_france_ligue_one", "soccer_epl", "soccer_spain_la_liga", "soccer_italy_serie_a",
    "soccer_uefa_champs_league", "soccer_uefa_europa_league", "soccer_france_ligue_two",
]
ALL_PRIORITY_LEAGUES = CORE_LEAGUES
# Codes football-data.co.uk des petites compétitions (pour entraîner un modèle quand l'historique existe)
FD_EXTRA = {"soccer_spl": "SC0", "soccer_greece_super_league": "G1", "soccer_germany_bundesliga2": "D2",
            "soccer_italy_serie_b": "I2", "soccer_spain_segunda_division": "SP2", "soccer_efl_league_one": "E2"}
# Petites compétitions explorées en priorité quand le calendrier principal est léger
PREFERRED_EXTENDED = [
    "soccer_germany_bundesliga", "soccer_netherlands_eredivisie", "soccer_portugal_primeira_liga",
    "soccer_efl_champ", "soccer_belgium_first_div", "soccer_turkey_super_league", "soccer_spl",
    "soccer_uefa_europa_league", "soccer_uefa_europa_conference_league", "soccer_france_coupe_de_france",
    "soccer_switzerland_superleague", "soccer_austria_bundesliga", "soccer_denmark_superliga",
    "soccer_sweden_allsvenskan", "soccer_norway_eliteserien", "soccer_greece_super_league",
    "soccer_poland_ekstraklasa", "soccer_brazil_campeonato", "soccer_argentina_primera_division",
]


@dataclass
class Settings:
    odds_api_key: str = field(default_factory=lambda: _env("ODDS_API_KEY", ""))
    apifootball_key: str = field(default_factory=lambda: _env("APIFOOTBALL_KEY", ""))
    pulsescore_key: str = field(default_factory=lambda: _env("PULSESCORE_KEY", ""))
    odds_api_base: str = field(default_factory=lambda: _env("ODDS_API_BASE", "https://api.the-odds-api.com/v4"))
    target_book: str = field(default_factory=lambda: _env("TARGET_BOOK", "betclic_fr"))
    # Bookmakers où l'on peut parier : leurs cotes sont comparées entre elles et à la référence Pinnacle
    target_books: list[str] = field(default_factory=lambda: [
        s.strip() for s in _env("TARGET_BOOKS", "betclic_fr,winamax_fr,unibet_fr").split(",") if s.strip()])
    sharp_book: str = field(default_factory=lambda: _env("SHARP_BOOK", "pinnacle"))
    # Autres bookmakers récupérés dans le même appel (gratuit jusqu'à 10 bookmakers au total) :
    # consensus de secours si Pinnacle manque, et comparaison multi-bookmakers.
    consensus_books: list[str] = field(default_factory=lambda: [
        s.strip() for s in _env("CONSENSUS_BOOKS", "pmu_fr,netbet_fr").split(",") if s.strip()])
    # Via The Odds API, Betclic ne publie que le 1N2 : 1 crédit par compétition au lieu de 3
    markets: str = field(default_factory=lambda: _env("ODDS_MARKETS", "h2h"))
    leagues: list[str] = field(default_factory=lambda: [
        s.strip() for s in _env("LEAGUES", ",".join(CORE_LEAGUES)).split(",") if s.strip()])
    extended_leagues: bool = field(default_factory=lambda: _b("EXTENDED_LEAGUES", False))
    min_quota_reserve: int = field(default_factory=lambda: _i("MIN_QUOTA_RESERVE", 40))
    # Exploration des petites compétitions : déclenchée si moins de N matchs principaux dans les 48 h
    extended_auto: bool = field(default_factory=lambda: _b("EXTENDED_AUTO", True))
    extended_min_core_events: int = field(default_factory=lambda: _i("EXTENDED_MIN_CORE_EVENTS", 12))
    extended_max_leagues: int = field(default_factory=lambda: _i("EXTENDED_MAX_LEAGUES", 5))
    # Automatisation
    auto_scheduler: bool = field(default_factory=lambda: _b("AUTO_SCHEDULER", False))
    daily_hour: int = field(default_factory=lambda: _i("DAILY_HOUR", 8))

    db_path: str = field(default_factory=lambda: _env("DB_PATH", str(ROOT / "data" / "valuebet.db")))
    history_dir: str = field(default_factory=lambda: _env("HISTORY_DIR", str(ROOT / "data" / "history")))
    history_seasons: list[str] = field(default_factory=lambda: [
        s.strip() for s in _env("HISTORY_SEASONS", "2324,2425,2526,2627").split(",") if s.strip()])

    # Modèle
    model_version: str = field(default_factory=lambda: _env("MODEL_VERSION", "dc-blend-1.0"))
    dc_half_life_days: float = field(default_factory=lambda: _f("DC_HALF_LIFE_DAYS", 180.0))
    weight_sharp: float = field(default_factory=lambda: _f("WEIGHT_SHARP", 0.75))
    min_team_matches: int = field(default_factory=lambda: _i("MIN_TEAM_MATCHES", 8))
    # Au-delà, une cote n'est plus présentée comme jouable (quotas gratuits : rafraîchissement toutes les 2 à 4 h)
    max_odds_age_min: int = field(default_factory=lambda: _i("MAX_ODDS_AGE_MIN", 300))
    # Une notification « pari à jouer » n'est envoyée que si la cote a été relevée il y a moins de N minutes
    notify_max_age_min: int = field(default_factory=lambda: _i("NOTIFY_MAX_AGE_MIN", 45))

    # Bankroll
    bankroll: float = field(default_factory=lambda: _f("BANKROLL", 1000.0))
    kelly_fraction: float = field(default_factory=lambda: _f("KELLY_FRACTION", 0.25))
    max_stake_pct: float = field(default_factory=lambda: _f("MAX_STAKE_PCT", 0.02))
    max_daily_exposure_pct: float = field(default_factory=lambda: _f("MAX_DAILY_EXPOSURE_PCT", 0.10))
    staking: str = field(default_factory=lambda: _env("STAKING", "kelly"))  # kelly | flat | confidence

    # Filtres de sélection
    min_value: float = field(default_factory=lambda: _f("MIN_VALUE", 0.03))
    min_prob: float = field(default_factory=lambda: _f("MIN_PROB", 0.20))
    max_odds: float = field(default_factory=lambda: _f("MAX_ODDS", 8.0))
    max_selections: int = field(default_factory=lambda: _i("MAX_SELECTIONS", 15))
    max_per_league: int = field(default_factory=lambda: _i("MAX_PER_LEAGUE", 5))

    # Mouvements de cotes et alertes
    move_pct: float = field(default_factory=lambda: _f("MOVE_PCT", 0.08))          # variation de cote signalée
    move_unjustified_pts: float = field(default_factory=lambda: _f("MOVE_UNJUSTIFIED_PTS", 0.03))
    market_divergence_pts: float = field(default_factory=lambda: _f("MARKET_DIVERGENCE_PTS", 0.04))
    telegram_token: str = field(default_factory=lambda: _env("TELEGRAM_BOT_TOKEN", ""))
    telegram_chat_id: str = field(default_factory=lambda: _env("TELEGRAM_CHAT_ID", ""))
    ntfy_url: str = field(default_factory=lambda: _env("NTFY_URL", ""))
    public_url: str = field(default_factory=lambda: _env("PUBLIC_URL", ""))
    webhook_url: str = field(default_factory=lambda: _env("ALERT_WEBHOOK_URL", ""))
    # Types d'alertes envoyées sur le téléphone (les autres restent visibles sur le site seulement)
    notify_kinds: list[str] = field(default_factory=lambda: [
        s.strip() for s in _env("NOTIFY_KINDS", "nouvelle opportunité").split(",") if s.strip()])

    demo: bool = field(default_factory=lambda: _b("DEMO", False))

    def comparison_books(self) -> list[str]:
        """Tous les bookmakers français récupérés (cibles + comparaison), sans doublon."""
        out = []
        for b in self.target_books + self.consensus_books:
            if b not in out and b != self.sharp_book:
                out.append(b)
        return out

    def active_leagues(self) -> list[str]:
        leagues = list(self.leagues)
        if self.extended_leagues:
            leagues += [k for k in LEAGUES if k not in leagues]
        return leagues


BOOK_NAMES = {"betclic_fr": "Betclic", "winamax_fr": "Winamax", "unibet_fr": "Unibet", "pmu_fr": "PMU",
              "netbet_fr": "NetBet", "parionssport_fr": "Parions Sport", "pinnacle": "Pinnacle"}


def book_name(key: str) -> str:
    return BOOK_NAMES.get(key, key)


settings = Settings()
