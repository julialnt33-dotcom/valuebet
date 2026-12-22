# ValueBet : comparateur continu Betclic · Winamax · Unibet et détection des erreurs de cotes

Plateforme qui compare les cotes Betclic à une probabilité « juste » estimée, classe les écarts en trois volets
(top 30 des erreurs, top 30 des meilleures cotes, top 15 des sélections avec mises), enregistre toutes ses
prédictions et mesure sa propre qualité dans le temps.

> **Avertissement.** Outil d'aide à la décision statistique, pas une garantie de gains. La marge des
> opérateurs français est élevée (taux de retour aux joueurs plafonné à 85 %). Toutes les performances
> affichées sont des **simulations** tant que tu n'as pas déclaré de paris réels. Ne mise que ce que tu
> peux perdre. Aide : Joueurs Info Service, 09 74 75 13 13.
>
> Correction par rapport à une première version : en France, l'ANJ considère qu'un opérateur de paris à cote
> ne peut pas limiter les mises d'un parieur au seul motif qu'il gagne (délibération n° 2021-C-01 modifiée).
> Les exceptions doivent être justifiées (jeu excessif, fraude prouvée, plafond général prévu aux conditions).

---

## Version en ligne (GitHub) : le site tourne seul, sans ordinateur

**Fonctionnement**
- Le « cron » de GitHub s'est révélé peu fiable (passages espacés de 1 à 2 h). Une tâche GitHub Actions tourne donc en continu environ 5 h 40 (`python -m valuebet.loop`), fait un passage toutes les 15 minutes, publie le site après chacun, puis relance elle-même la tâche suivante (`gh workflow run`). Le cron, toutes les 2 h, ne sert plus que de secours. À chaque passage, le programme :
  - relève les cotes complètes de Betclic, Winamax, Unibet et Pinnacle (tous les types de paris : 1N2, buts, buteurs, passes, score exact…), dans la limite des crédits gratuits, en priorité avant les matchs ;
  - calcule les trois pages ;
  - envoie une notification ntfy pour chaque nouveau pari à jouer ;
  - publie `data.json` et la page sur GitHub Pages.
- L'état (base SQLite) est conservé d'un passage à l'autre sur la branche `live`, en un seul commit à chaque fois.

**Les trois pages**
1. **Meilleures cotes** : meilleur prix des trois bookmakers comparé à la probabilité statistique (Pinnacle sans marge, plus le modèle de buts quand le pari se déduit du score).
2. **Erreurs & boosts** : cote d'un bookmaker comparée aux autres bookmakers sans leur marge. Au-delà de +30 % au-dessus de la meilleure autre cote, elle est signalée « cote boostée probable ». Un écart que ce bookmaker a sur tous les matchs pour ce type de pari est ignoré : c'est un pari défini autrement, pas une erreur.
3. **À jouer** : paris dont l'avantage reste positif une fois l'incertitude retirée. La mise est un Kelly fractionné (¼), plafonnée à 2,5 % par pari et 10 % par jour, et monte avec l'avantage. Seuls les paris qui méritent **au moins 1 % de la bankroll** sont retenus et notifiés (variable `PLAY_MIN_STAKE`, 0.01 par défaut).
4. **Progrès** : ce que le modèle a appris de ses pronostics passés.

**Apprentissage continu (`valuebet/learning.py`)**
- Chaque pronostic avec un avantage est suivi (table `c_track`), qu'il soit notifié ou non :
  - au coup d'envoi : cote et probabilité de clôture, puis **CLV** (cote prise × probabilité de clôture − 1). Elle n'est calculée qu'avec des cotes relevées au moins 20 min après le pronostic, sinon le pronostic serait jugé sur ses propres données ;
  - après le match : résultat réel (football-data.co.uk, score final et mi-temps).
- À chaque passage, par type de pari (source Pinnacle / modèle / marché / boost × famille résultat / buts / joueurs / scores / autres), le modèle recalcule :
  - une **correction de probabilité** (calibration logit bayésienne, a priori 0,2 global et 0,25 par type) : un type qui gagne moins souvent que prévu voit ses chances baissées ;
  - une **confiance** ×0,5 à ×1,5 appliquée à la mise, tirée de la CLV moyenne ramenée vers 0 (30 pronostics fictifs à CLV nulle) ;
  - la **mise de côté** d'un type qui perd nettement de la valeur (≥ 40 pronostics avec CLV < −4 %, ou ≥ 60 résultats et une correction < −0,35) ;
  - à partir de 200 pronostics vérifiés, les **poids** Pinnacle / modèle / marché qui minimisent la log loss.
- Niveaux affichés : débutant (< 50), en apprentissage, fiable (≥ 300 vérifiés et CLV > 0), à surveiller (CLV < 0).
- Correctif : le règlement des paris utilisait des noms de colonnes que le chargeur football-data renomme, donc aucun pari n'était réglé. C'est corrigé, et les paris de mi-temps sont maintenant réglés aussi.

**Application (téléphone et ordinateur)**
- Le site est une application installable (PWA) : `manifest.webmanifest`, icônes, `sw.js` (fonctionne hors ligne avec la dernière copie des données, affiche les notifications).
- Installation : iPhone, Safari → Partager → Sur l'écran d'accueil (iOS 16.4 ou plus récent pour les notifications) ; Mac, Safari → Fichier → Ajouter au Dock, ou Chrome → icône d'installation ; Android, Chrome → Installer l'application.
- Notifications de l'application (Web Push, `valuebet/push.py`) :
  - clés VAPID dérivées d'un secret existant (`VAPID_SEED`, sinon `NTFY_URL`), jamais écrites ;
  - l'application dépose son abonnement sur un canal ntfy relais, relevé à chaque passage (15 min) ; une notification de bienvenue confirme l'activation ;
  - seuls les services officiels (Apple, Google, Mozilla, Microsoft) sont acceptés, 30 appareils au maximum ;
  - ntfy n'est plus utilisé dès qu'au moins un appareil est abonné (secours sinon).
- Changer le secret `NTFY_URL` change les clés : il faut alors réactiver les notifications sur chaque appareil.

**Améliorations du modèle (4 décembre 2026)**
- Pinnacle sert de liste officielle des équipes de chaque compétition : les matchs de 2e division ou d'autres pays rangés sous le même nom par un bookmaker (ex. Segunda sous « LaLiga », Serie A équatorienne sous « Serie A ») sont écartés. C'est de là que venaient la plupart des fausses erreurs Winamax.
- Noms d'équipes en français reconnus (La Corogne, Grenade, Cordoue…), équipes réserve jamais confondues avec l'équipe première.
- Retrait de marge par la méthode « power » (les grosses cotes perdent plus de marge).
- Dispersion habituelle des cotes par type de pari, bookmaker et niveau de cote : elle augmente l'incertitude des paris jugés sur les autres bookmakers seuls, et un boost doit être inhabituel pour ce bookmaker (écart d'au moins 3 fois sa dispersion habituelle).
- Erreurs classées par avantage pondéré par la chance de gagner ; cotes au-delà de 20 ignorées pour les erreurs.
- Au plus 3 paris par match (2 avant le 22 décembre 2026), jamais deux de la même famille (résultat, buts, même joueur, score).
- Plafond de 10 % par jour calculé sur la journée entière ; un pari déjà conseillé n'est jamais renotifié chez un autre bookmaker ; l'heure du relevé figure dans la notification.
- Apprentissage : sans Pinnacle, la cote d'avant-match peut faire baisser la confiance d'un type de pari, mais seuls de vrais résultats peuvent l'augmenter.
- Un relevé en échec ne vide plus les cotes du bookmaker.

**Version « professionnelle » du modèle (4 décembre 2026, nuit)**
- `valuebet/implied.py` : pour chaque match, distribution des scores **reconstituée à partir de Pinnacle** (1N2, toutes les lignes de plus/moins y compris quarts et entières, handicaps asiatiques, totaux par équipe, 1re mi-temps). Intensités de buts par mi-temps + correction des petits scores, ajustées par moindres carrés ; ajustement rejeté au-delà de 2,5 points d'écart moyen. Sur 93 matchs réels : 93 ajustés, écart médian 0,9 point. Mise en cache tant que les cotes Pinnacle du match ne changent pas.
- Prix « Pinnacle reconstitué » pour tous les paris que Pinnacle ne cote pas : double chance et remboursé si nul (calcul exact depuis le 1N2), score exact, les 2 marquent, gagne sans encaisser, marque dans les 2 mi-temps, gagne au moins une mi-temps, mi-temps la plus prolifique, mi-temps/fin de match, pair/impair, 1re/dernière équipe à marquer, handicap européen, nombre exact de buts, résultat & total, résultat & les 2 marquent. Exemple : Betclic double chance N2 sur Barcelone–Celta à 5,90 n'est plus vue à +34 % (comparée à Unibet et Winamax, avares sur ce pari) mais à +1,5 % (prix juste Pinnacle 5,81).
- Correctif important : en handicap asiatique, la marge était retirée en associant « domicile −0,5 » à « extérieur −0,5 » ; les issues opposées sont « domicile −0,5 » et « extérieur +0,5 ». Toutes les probabilités de handicap asiatique étaient fausses. Libellés du handicap européen corrigés (la ligne est celle de l'équipe à domicile).
- Mélange des sources en log-cotes (moyenne pondérée des logits) au lieu d'une moyenne simple.
- Avantage minimum croissant avec la cote : 3 % + 0,8 point par point de cote au-delà de 2 (plafond 10 %). Fiabilité jamais « élevée » au-dessus de la cote 8.
- Paris joueurs : incertitude supplémentaire de 8 % de la probabilité tant que les compositions ne sont pas connues (plus de 3 h avant le match).
- Une « erreur » que Pinnacle contredit (cote sous son prix juste, direct ou reconstitué) n'est plus affichée, et ne peut pas être un boost.
- Meilleures cotes : seulement les paris avec au moins 1 % d'avantage et une cote d'au moins 1,15.
- Apprentissage : la clôture des paris non cotés par Pinnacle est jugée avec le prix Pinnacle reconstitué ; les pronostics récents comptent plus (demi-vie 90 jours) ; nouveau type « Pinnacle dérivé ».
- Écartés après test : API-Football (l'offre gratuite ne donne pas la saison en cours) ; retrait de marge des buteurs par les buts attendus (faux, car un pari buteur est remboursé si le joueur ne joue pas : la somme des 40 joueurs listés ne vaut pas les buts du match).

**Onglet « Stats » : les cotes du jour selon les statistiques seules (`valuebet/stats_picks.py`)**
- Chaque cote Betclic, Winamax ou Unibet est comparée à la probabilité d'OddsMaker (buts, tirs des équipes), sans tenir compte des écarts entre bookmakers. Pinnacle est affiché à côté pour information seulement.
- Grosses cotes : la probabilité du modèle est d'abord rendue prudente (marge d'erreur retirée au logit : 0,15 sur les buts, 0,18 sur le résultat, jusqu'à 0,25 sur les scores ; +0,03 en mi-temps), ce qui pèse bien plus sur les petites probabilités. Avantage prudent exigé : 4 % jusqu'à la cote 4, puis +1 point par point de cote ; jamais au-delà de 15 ni sous 6 % de chance.
- **Top 30** (8 décembre 2026) : les 30 paris les plus intéressants, numérotés de 1 à 30, en classement général ou par
  championnat (le numéro reste celui du classement général). Jusqu'à 5 paris par match, un seul par idée (handicap +1,5 et
  +2 sur la même équipe), jamais deux fois le même pari sous deux noms. Liste jamais complétée par des paris sans avantage.
- Classement par croissance attendue de la bankroll (Kelly/4 sur la probabilité prudente) ; types de paris coupés par l'auto-contrôle d'OddsMaker exclus.
- Suivi (`valuebet/stats_track.py`, table `c_statpicks`) : chaque pari affiché est réglé après le match ; bilan à mise égale, séparé entre paris normaux et écarts > 35 % (affichés à part, « à vérifier », jusqu'à +200 %), et selon que Pinnacle voit ou non de la valeur. Ce bilan décidera s'il faut jouer les écarts > 35 % et si l'accord de Pinnacle compte.
- Correction du biais « outsider » (`oddsmaker/stretch.py`) : un modèle de forces régularisé rapproche les équipes de la moyenne et surestime les outsiders. L'écart de buts attendus entre les deux équipes est étiré d'un facteur (1 + s), total de buts inchangé. s est appris chaque semaine sur les seuls résultats réels (modèle réentraîné chaque mois sur le passé seul, 14 derniers mois), choisi sur les 65 % premiers matchs et gardé seulement s'il améliore la log loss 1N2 des 35 % suivants. Appliqué à l'onglet Stats.
- Garde-fous ajoutés après le premier passage réel : avantage au-delà de +35 % écarté (ex. Nantes–Annecy « 2 » à 5,60 vu à +96 % : angle mort des stats, pas erreur du bookmaker) ; paris sur les tirs écartés de l'onglet (lignes des bookmakers non vérifiées).

**Ligue des champions, 8 principes, fiches équipes et cotes boostées (8 décembre 2026)**
- **Ligue des champions (`valuebet/elo.py`)** : les clubs viennent de championnats différents, donc OddsMaker ne
  peut pas les comparer. Modèle Elo : notes du jour lues sur le site ClubElo (l'API est bloquée depuis GitHub),
  buts attendus λ = exp(c + h/2 + k·Δ/2) et μ = exp(c − h/2 − k·Δ/2) avec Δ = écart Elo / 100, mi-temps à 45 %
  des buts, correction des petits scores. Ajusté chaque semaine sur 11 championnats (notes datées tous les 14 jours,
  15 derniers mois) ; l'ajustement n'est remplacé que si les données sont complètes. Contrôle sur 800 matchs gardés
  de côté : log loss 1N2 1,015 (fréquences seules 1,072 ; marché 0,988). Utilisé par les onglets Stats et Nos cotes
  avec une marge d'erreur plus large (+0,05 au logit) ; matchs réglés avec les scores de The Odds API.
  Garde-fous ajoutés après le premier passage réel : l'onglet Cotes n'utilise pas Elo (il gonflait les petits scores,
  0-0 à 8 % contre 5 % pour Pinnacle) ; dans l'onglet Stats, Elo ne sert qu'au résultat et aux handicaps du match
  entier, et seulement quand les deux clubs viennent des 11 championnats où le modèle est ajusté (un club norvégien
  ou azerbaïdjan a une note qui repose sur peu de matchs européens). Les fichiers d'historique manquants sont
  retéléchargés à chaque passage (le cache GitHub n'est sauvé qu'en fin de tâche réussie).
- **Onglets du site depuis le 8 décembre 2026** : À jouer, Stats, Cotes boostées, Progrès. « Progrès » réunit l'ancien onglet
  « Nos cotes » et le bilan : résultats onglet par onglet en haut, détails techniques dans des menus repliables.
- **Onglet Cotes retiré du site (8 décembre 2026)** : il montrait surtout des paris dont l'avantage disparaît avec la marge
  d'erreur ; ceux qui en gardent assez sont déjà dans « À jouer ». Le calcul est conservé (« À jouer » et l'apprentissage
  s'en servent).
- **Onglet Cotes classé sur 8 principes** (`board_engine.interest_raw`), indice 0-100 (100 = meilleur du jour) :
  1. probabilité réelle : Pinnacle direct ou reconstitué, modèle, marché, mélangés en log-cotes ;
  2. valeur attendue p × cote − 1, et sa version prudente ;
  3. marge du bookmaker sur le pari (somme des 1/cote des issues − 1) ;
  4. écart avec les autres bookmakers ;
  5. statistiques des équipes (`valuebet/team_stats.py`) : forme sur 5 et 10 matchs, buts marqués et encaissés,
     « occasions » tirées des tirs (0,29 but par tir cadré, 0,03 par tir non cadré) à la place des xG, bilan à
     domicile ou à l'extérieur, jours de repos, confrontations directes, note Elo. Affichées ; elles entrent dans
     le calcul par les modèles (buts, tirs, forme récente). Repos et confrontations directes ne sont pas pondérés
     tant qu'aucun test ne montre qu'ils améliorent les pronostics. Blessures, suspensions, motivation : pas de
     source gratuite, le prix de Pinnacle en tient compte ;
  6. mouvement des cotes : première cote vue de chaque bookmaker et première probabilité Pinnacle (table
     `c_open`) ; Pinnacle qui monte de 1 point ou plus vers le pari ajoute de la confiance, l'inverse en retire ;
  7. liquidité : grand championnat ou non, marché principal, secondaire ou joueur ;
  8. fiabilité du modèle : confiance apprise par type de pari, et par championnat (valeur avant-match moyenne,
     ±20 % au plus).
  Indice = croissance de bankroll à Kelly/4 calculée sur la chance prudente × confiance × mouvement × liquidité ×
  championnat. Une grosse cote n'y gagne rien par elle-même : si l'avantage disparaît avec la marge d'erreur,
  l'indice est nul. Le détail de chaque pari affiche les 8 critères et la fiche des deux équipes.
- **Fiabilité (`learning.reliability`)** : Brier (et celui de la cote prise), log loss, rendement à mise égale, CLV,
  par championnat et par type de pari, plus une table de calibration. Onglet Progrès.
- **Onglet Cotes boostées (8 décembre 2026 ; `valuebet/boosts.py`, `valuebet/sources/boost_pages.py`)** : remplace les onglets
  Erreurs et Boosts (le calcul des erreurs est conservé, « À jouer » et l'apprentissage s'en servent).
  - Sources : Unibet (section « Cotes boostées » de sa page football) et Winamax (sa page publique), suivis
    en direct (voir « Veille des cotes boostées »), Coteur.com en secours. Betclic refuse les robots : ses boosts se testent avec l'outil manuel, en bas de l'onglet.
    Interrupteurs : variables GitHub `BOOST_UNIBET` et `BOOST_COTEUR` à `0`.
  - Le texte du boost est traduit en conditions exactes (résultat, écart, scores, mi-temps, buts, premier but, buteurs, plusieurs
    matchs, au moins k buteurs parmi n, d'un ou plusieurs matchs). S'il n'est pas compris en entier, le boost est affiché « pas analysé », jamais deviné.
  - Vraie chance : scores reconstitués à partir de Pinnacle, conditions liées calculées ensemble. Nos statistiques donnent un
    deuxième avis (poids 0,25 pour OddsMaker ; 0,10 pour Elo, sur le résultat seulement, sinon pour information).
  - Garde-fou : la chance ne dépasse jamais 1 / cote d'avant boost. Un avantage de plus de 35 % est « à vérifier », sans mise.
  - Verdict « À jouer » si l'avantage prudent atteint 2 %. Mise : Kelly/4 sur la chance prudente, 2,5 % au plus, limitée à la mise
    maximale du boost. Tout boost jugé « à jouer » va aussi dans l'onglet À jouer et est notifié, même sous 1 % de bankroll,
    dans le plafond de 10 % par jour.
  - Chaque boost jugé est suivi jusqu'au résultat (bilan par verdict) quand le score suffit à le régler.
  - Contrôle du 8 décembre : cote juste calculée 3,77 / 3,15 / 1,78 pour des prix Pinnacle (marge comprise) de 3,64 / 2,98 / 1,72.
- **Outil manuel, en bas de l'onglet Cotes boostées (`valuebet/boost_tool.py` et l'application)** : aucune source gratuite ne liste les cotes
  boostées, donc on les tape. Pour chaque match des 4 prochains jours, `data.json` publie la grille des scores
  (match, 1re et 2e mi-temps, 0 à 7 buts ; Pinnacle reconstitué en priorité, sinon OddsMaker ou Elo) et la chance
  de marquer des buteurs cotés (cote médiane des bookmakers français × 0,82, marge retirée). L'application compose
  le pari (résultat, double chance, les deux marquent, buts du match, d'une équipe ou de la 1re mi-temps, écart,
  score exact, gagne sans encaisser, mi-temps, mi-temps/fin de match, gagne les deux mi-temps, buteur, doublé,
  plusieurs buteurs) et calcule la vraie chance d'un seul tenant : un buteur et la victoire de son équipe ne sont
  pas multipliés comme s'ils étaient indépendants (part du joueur dans les buts de son équipe). Verdict :
  intéressante si l'avantage reste d'au moins 2 % avec la chance prudente, avec une mise Kelly/4 plafonnée à 2,5 %.
- Statistiques des joueurs : aucune source gratuite pour la saison en cours. Les chances des buteurs viennent des
  cotes ; une source payante (API-Football Pro, environ 20 € par mois) permettrait d'ajouter minutes jouées,
  compositions et blessures.

**Relevés directs du 1N2 : Unibet et Winamax (8 décembre 2026, `valuebet/sources/direct.py`)**
- But : voir les cotes bouger entre deux relevés complets, sans consommer les quotas PulseScore et The Odds API.
- **Unibet** : pages publiques des 6 compétitions, lues depuis GitHub (autorisées par son `robots.txt`). Toutes les 15 min
  à moins de 6 h d'un match, 30 min à moins de 24 h, 2 h au-delà. Essai réel du 8 décembre : 105 matchs lus.
- **Winamax** : Actor Apify `oddsfrance/winamax-odds-scraper`, actif dès que le secret GitHub `APIFY_TOKEN` existe.
  24 lancements par jour au plus (`WINAMAX_RUNS_DAY`). Sans ce secret, Winamax reste relevé comme avant.
- **Betclic** : refuse les robots (erreur 403 depuis GitHub). Aucun contournement : il reste relevé par PulseScore et
  The Odds API, et profite des relevés déclenchés par Unibet et Winamax.
- **Mouvement** : si la probabilité affichée d'une issue bouge de 1,5 point depuis le dernier relevé commun, sur un match
  des prochaines 24 h, un crédit The Odds API relit aussitôt le 1N2 des 4 bookmakers (dans le budget du jour, après la
  réserve d'avant-match).
- **Garde-fou** : une cote directe n'est comparée qu'à un prix Pinnacle de moins d'1 h. Si elle a bougé sans que Pinnacle
  ait été relu, elle ne sert qu'à détecter le mouvement : pas de faux avantage ni de fausse notification.
- **Refus du site** (401, 402, 403, 429, captcha) : pause de 6 h, les relevés habituels continuent.
- Pour couper une source : variable GitHub `DIRECT_UNIBET` ou `DIRECT_WINAMAX` à `0`.
- Conditions d'Unibet : elles interdisent les robots qui parient ou sélectionnent des paris automatiquement (article 7.1)
  et l'exploitation des éléments du site (article 18). L'outil ne joue jamais à ta place, mais le risque pour le compte
  n'est pas nul.

**Réglages GitHub**
- Secrets : `PULSESCORE_KEY`, `ODDS_API_KEY`, `NTFY_URL`, et `APIFY_TOKEN` (facultatif, Winamax). (`APIFOOTBALL_KEY` est aussi enregistré, pour plus tard : stats joueurs et règlement).
- Mise en service le 4 décembre 2026 : premier passage réussi (≈ 20 000 cotes sur 4 bookmakers, 6 paris à jouer). Le service local du Mac est passé en `AUTO_SCHEDULER=0` (plus de relevés ni de notifications en double) ; son site reste consultable sur http://localhost:8000.
- Site : https://julialnt33-dotcom.github.io/valuebet/
- Variable facultative : `BANKROLL`, pour afficher la mise en € dans les notifications.
- Pages : branche `live`, dossier racine.

**Limites**
- Les quotas gratuits (PulseScore 500 requêtes/mois, The Odds API 500 crédits/mois) permettent environ 4 relevés complets par jour et quelques relevés 1N2 supplémentaires. C'est assez pour les avant-matchs, pas pour du temps réel.
- GitHub peut retarder un passage programmé de quelques minutes.
- Les paris joueurs et de mi-temps ne sont pas réglés automatiquement dans le bilan, faute de données gratuites.

**Corrections et optimisations (4 décembre 2026, après-midi)**
- Crédits PulseScore : ils partaient tous vers 8 h, et les cotes complètes (buts, mi-temps, joueurs…) dataient
  d'environ 12 h au coup d'envoi. Désormais, chaque compétition qui joue dans la journée garde son relevé complet
  d'avant-match (dans les 75 min avant le premier coup d'envoi), dans l'ordre des matchs. Les autres relevés ne
  passent que s'il reste des crédits après cette réserve. Même règle pour le 1N2 de The Odds API.
- Passage environ 25 % plus rapide : retrait de marge par la méthode de Newton (mêmes résultats) et calculé une
  seule fois par passage ; mi-temps/fin de match d'OddsMaker calculé en une fois.
- Test `test_odds_api_parsing_and_pipeline` réparé : l'heure des cotes relevées suivait l'horloge réelle et non
  celle du passage.

## Grand chantier (8 décembre 2026)

**Cotes boostées** (`valuebet/boosts.py`, `cloud.py`)
- Un boost que ValueBet ne sait pas calculer (NBA, hockey, championnat non suivi) est jugé sur la cote normale affichée par le bookmaker : chance = `part / ancienne cote`. La part (environ 0,75) est apprise sur les boosts calculables du même bookmaker (`old_keep`). Méthode moins précise : marge d'erreur plus grande et mise divisée par deux. Sans ancienne cote, le boost reste « pas analysé ».
- Un boost notifié puis baissé sous sa limite, ou retiré, donne une seule notification « Trop tard », qui remplace la première (`notify_drops`). Un retrait doit durer 45 s.
- Boosts sur des buteurs : les chances tirées des cotes sont corrigées par les statistiques de la saison du joueur.
- Progrès et Cotes boostées : bilan par bookmaker et par type de boost (`breakdown`).

**Mes paris** (`web_cloud/index.html`)
- Bouton « J'ai joué ce pari » partout. Paris et mises restent dans le navigateur (`localStorage` : `paris`, `bankroll`), jamais envoyés. Copie d'un appareil à l'autre par un code à coller.
- Les résultats viennent de `resultats` dans les données du site (21 jours) ; sinon, deux boutons Gagné / Perdu. La bankroll suit les résultats.
- Limite de perte par semaine et pause : ajoutées puis retirées le 9 décembre 2026 à la demande de l'utilisateur.

**Notifications** (`valuebet/push.py`, `valuebet/resume.py`)
- Réglages par appareil (cloche) : bookmakers, mise minimale, heures, baisses de boosts, résumé du matin. Envoyés avec l'abonnement, relevés à chaque passage, gardés dans `c_subs.prefs`.
- Un résumé par jour au plus, entre 9 h et midi, s'il y a des matchs ou des résultats de la veille.

**Fiabilité**
- `garde.yml` (chaque heure) : sans publication depuis 50 min, prévient et relance la surveillance ; tâche muette depuis 90 min, l'arrête d'abord. Le site affiche « Cotes pas à jour » au-delà de 45 min.
- `sauvegarde.yml` (lundi) : copie chiffrée de la base, rouverte et contrôlée, sur la branche `sauvegarde` (4 dernières). Pour en remettre une en service : arrêter la surveillance, puis lancer l'action « Restaurer une sauvegarde » avec le nom du fichier.

**Stats**
- Recherche (équipe, joueur, pari), filtre par bookmaker et par jour.
- `valuebet/feuilles.py` : joueurs annoncés, déduits du compteur de matchs joués de football-data.org dans l'heure qui précède le match. Un joueur absent de la feuille sort du classement.
- Ligue Europa suivie les jours de match seulement (`DAY_ONLY`), pour ne pas prendre de crédits aux autres.

## « Les plus proches » dans l'onglet À jouer (8 décembre 2026)

`valuebet/proches.py` : les 5 cotes les mieux payées face au prix juste de Pinnacle (meilleure des trois, relevées à moins de 30 min
d'écart, un pari par match, cotes 1,15 à 15). Pour information : ni mise, ni notification, ni suivi. Les règles d'« À jouer » n'ont pas
été assouplies, après contrôle le 8 décembre : sur 2 571 paris comparables, un seul payait plus que le prix juste (+0,3 %) ; et sur les
282 paris terminés où l'outil voyait au moins 2 % d'avantage (hors joueurs), 36 gagnés pour 45 prévus, rendement −29 %.

## Joueurs : buteurs et décisifs (8 décembre 2026)

Onglet Stats, bouton « Joueurs » (`valuebet/joueurs.py`). L'outil lisait les cotes des joueurs sans avoir leurs statistiques.

- **Sources** : Fantasy Premier League (public, sans clé : minutes, buts et passes attendus, penaltys, blessures, qui a marqué) et
  football-data.org pour les autres championnats et la Ligue des champions (secret `FOOTBALL_DATA_KEY`, offre gratuite). Ligue 2 non couverte.
- **Calcul** : buts attendus de l'équipe dans le match × part du joueur × temps de jeu, mélangé aux cotes sans marge (40 % / 60 % en
  Premier League, 25 % / 75 % ailleurs). Contrôle réel du 8 décembre, titulaires cotés buteurs : corrélation avec les cotes de
  0,92 pour les clubs anglais (42 joueurs) et 0,87 ailleurs (183) ; total des chances d'après les stats = 73 à 76 % de la somme des 1/cote :
  la marge est très forte sur ces paris. Sur « 2 buts ou plus », 41 à 44 % seulement.
- **Verdicts** : rentable (positif même en retirant l'incertitude), limite, trop cher. Cote isolée de plus de 22 % : les stats seules doivent la justifier.
- **Suivi** (`c_joueurs`) : résultats exacts en Premier League ; ailleurs, par différence des totaux de la saison avant et après le match.
  Le nombre de matchs joués de football-data.org compte déjà le match du soir dès l'annonce des équipes : il n'est retenu que lu 3 h avant.
  Joueur resté sur le banc : remboursé. Les passes du jeu Fantasy sont comptées un peu plus largement que celles des bookmakers.
- Ces paris ne vont pas dans « À jouer » : il faut d'abord un bilan d'au moins une centaine de paris terminés.

## Veille des cotes boostées en direct (8 décembre 2026)

Un boost trop généreux est souvent corrigé en quelques minutes. Entre deux passages de 15 min, `valuebet/veille.py` suit donc
les boosts en continu et `cloud.quick_boosts` les juge aussitôt, avec les chances gardées en mémoire du dernier passage.

- **Winamax** : sa page publique « Cotes boostées » reste ouverte dans un navigateur sans écran. Elle se met à jour toute seule,
  relue toutes les 5 s sans nouvelle requête. **Unibet** : page relue toutes les 2 min (10 min la nuit).
- **Notification immédiate** pour un bon boost. Le site n'est republié que si « À jouer » change, 5 fois par heure au plus en plus
  des passages normaux (GitHub Pages demande moins de 10 publications par heure).
- **Boost baissé ou retiré** : il quitte la page dès la lecture suivante (colonne `gone_at`), au lieu de 2 h auparavant.
- **Gros boost** : au-delà de 35 % d'avantage, il reste « À vérifier », sauf si l'ancienne cote du bookmaker confirme notre chance.
- **Règles** : robot identifié, aucun compte, pages permises par les robots.txt. Un refus (401, 403, 429, captcha) met la source en
  pause 6 h, sans contournement ; Coteur.com prend le relais toutes les 30 min. Winamax suivi en direct : Coteur ne donne plus que la mise maximale.
- **Pendant un passage** (environ une minute tous les quarts d'heure) et au changement de tâche (toutes les 5 h 40), la veille s'interrompt un instant.
- **Couper** : variables GitHub `BOOST_WINAMAX` ou `BOOST_UNIBET` à `0`.

## Site privé : le verrou (8 décembre 2026)

Le dépôt et la page doivent rester publics pour que tout soit gratuit (GitHub Pages, et une tâche qui tourne jour et nuit).
Ce sont donc les **données** qui sont protégées : elles sont chiffrées avant d'être publiées (`valuebet/coffre.py`).

- **Activer** : créer le secret GitHub `SITE_PASSWORD` (12 caractères au moins, par exemple quatre mots), puis relancer la surveillance.
  Les données chiffrées étant publiques, un mot de passe court pourrait être deviné par essais successifs.
- **Changer** : modifier le secret et relancer. Chaque appareil redemande alors le mot de passe une fois.
- **Publié** : la page, `data.enc` (données de la page, ouvertes par le mot de passe) et `state.enc` (base, ouverte par
  `PULSESCORE_KEY` ou `ODDS_API_KEY`). `data.json` et `state.db` ne sont plus publiés. Les journaux GitHub ne montrent plus que la durée des passages.
- **Ne jamais remplacer `PULSESCORE_KEY` et `ODDS_API_KEY` en même temps** : changer l'une, attendre un passage, puis l'autre.
  Sinon la base ne s'ouvre plus ; la tâche s'arrête alors sans rien écraser, et remettre une des deux anciennes clés suffit.
- **Ne pas revenir à une version du code d'avant le verrou** : elle ne sait pas lire `state.enc` et repartirait d'une base vide.
- Reste visible par tous : le code, ce README et l'écran du mot de passe.

### Plusieurs comptes (15 décembre 2026)

L'écran demande un **identifiant** et un mot de passe. Tous les comptes ouvrent les mêmes données (`valuebet/comptes.py`).
- Compte principal : celui de `SITE_PASSWORD`, marqué `direct`. Les autres : la clé des données y est rangée sous leur
  mot de passe, dans `web_cloud/comptes.json` (public, sans identifiant en clair ni mot de passe).
- **Ajouter ou changer** un compte : `SITE_PASSWORD=… python -m valuebet.comptes ajouter IDENTIFIANT --data data.enc`
  (copie de `data.enc` prise sur la branche `live`), puis publier `comptes.json`. **Retirer** : `… retirer IDENTIFIANT`.
- Retirer un compte ne vide pas les appareils où il est déjà ouvert : pour couper l'accès tout de suite, changer aussi
  `SITE_PASSWORD`, puis refaire les autres comptes.
- Changer `SITE_PASSWORD` ou `PULSESCORE_KEY` change la clé des données : les comptes en plus sont alors à refaire (le
  journal de la tâche le signale). Le compte principal, lui, marche toujours.

## Apparence du site (8 décembre 2026)

Chaque onglet est un endroit du stade, un soir de match, avec son affiche en fond et sa couleur :
À jouer (point de penalty, vert), Stats (terrain vu du ciel, bleu), Cotes boostées (tribune et fumigènes, framboise),
Progrès (couloir des joueurs, orange). Le jaune des projecteurs `#FFD24A` est commun aux quatre.

- **Affiches** : dessinées par `python outils/affiches.py [onglet]` (aucune image achetée ni générée en ligne).
  Le script écrit `web_cloud/fond-*.webp` (ordinateur), `fond-*-m.webp` (téléphone) et les icônes.
  Le bas de chaque affiche finit exactement dans la couleur de page `--base` de l'onglet : changer l'une oblige à changer l'autre.
- **Polices** : Shrikhand (titres) et Bricolage Grotesque (textes et cotes), hébergées dans `web_cloud/`,
  licence libre SIL OFL (`outils/LICENCE-polices.txt`).
- **Fichiers à plat** : `loop.py` ne publie que les fichiers placés directement dans `web_cloud/`, pas les sous-dossiers.
- Après un changement d'affiche ou de police, augmenter `CACHE` dans `web_cloud/sw.js`.

## OddsMaker : nos propres cotes (4 décembre 2026)

ValueBet ne dépend plus seulement de Pinnacle : **OddsMaker** (`valuebet/oddsmaker/`) fixe une cote juste pour
chaque pari à partir des seules statistiques des équipes, sans regarder aucun bookmaker.

**Ce qu'il calcule**
- Forces des équipes ajustées sur « buts + occasions » : la moitié du poids vient des buts réels, l'autre des buts
  attendus d'après les tirs cadrés et non cadrés (football-data.co.uk). Les équipes promues partent d'un niveau de
  promu. Les tirs améliorent nettement la précision (voir le test ci-dessous).
- Deux mi-temps modélisées séparément, le score final étant leur somme. D'où **tous les paris qui se déduisent du
  score** : résultat, double chance, remboursé si nul, buts (match, équipes, mi-temps), les deux marquent, scores
  exacts, résultat & buts, handicaps européens et asiatiques (lignes entières et demi-lignes), écart de buts,
  mi-temps/fin de match, 1re et dernière équipe à marquer, mi-temps la plus prolifique, gagne une/les deux
  mi-temps, marque dans les deux mi-temps, pair/impair, et le **nombre de tirs et de tirs cadrés** (loi binomiale
  négative). L'ancien modèle ne couvrait que les paris du temps réglementaire, hors mi-temps et handicaps.
- Compétitions : celles qui ont un historique football-data (Ligue 1, Ligue 2, Premier League, Liga, Serie A…).
  Ligue des champions : pas de modèle OddsMaker (aucun historique gratuit qui relie les championnats) ; le modèle
  Elo prend le relais depuis le 8 décembre 2026 (voir plus haut).

**Auto-contrôle (`oddsmaker/tracker.py`)**
1. À chaque passage, pour chaque match à venir, la probabilité d'OddsMaker et celle du marché (Pinnacle sans marge,
   sinon les autres bookmakers) sont **figées** jusqu'au coup d'envoi (table `om_pred`), pour tous les paris suivis,
   pas seulement ceux où le modèle voit un avantage.
2. Après le match, chaque cote figée est réglée (score, mi-temps, tirs).
3. Par type de pari (famille × période), OddsMaker calcule son **poids** face au marché (celui qui minimise la log
   loss du mélange, rapproché de l'a priori tant qu'il y a peu de matchs), une **correction de calibration**, et une
   **coupure** si, sur au moins 150 paris, il fait nettement moins bien que le marché et n'apporte rien au mélange.
   ValueBet applique ces poids, corrections et coupures à chaque passage.
4. Chaque semaine, un réglage voisin est essayé sur les matchs de l'année (champion / challenger) ; il ne remplace
   l'actuel que s'il fait mieux. Si, en conditions réelles, la nouvelle version fait nettement moins bien que
   l'ancienne (400 paris vérifiés chacune), retour automatique au réglage précédent.

**Test sur le passé (saison 2018-2019, 2 735 matchs jamais vus pendant le réglage, 7 championnats)**

| Log loss (plus bas = mieux) | OddsMaker | Ancien modèle | Marché |
|---|---|---|---|
| Résultat 1N2 | 1,000 | 1,008 | 0,987 (Pinnacle ouverture et grand public), 0,985 (clôture) |
| Plus/moins 2,5 buts | 0,683 | 0,698 | 0,6775 ; **0,6770 avec 20 % d'OddsMaker** (amélioration) |
| Mi-temps 1N2 | 1,045 | – | fréquences seules 1,075 |
| Sans les tirs | 1N2 1,002, buts 0,692 | | |

Lecture honnête : OddsMaker est bien meilleur que l'ancien modèle, mais moins précis que le marché sur le résultat
du match ; l'ajouter au marché n'y apporte rien, il y garde donc un poids minime (3 %). Sur le nombre de buts, il
apporte une information que le marché n'a pas entièrement : poids 20 %. Sur les paris sans cotes historiques
(mi-temps, déroulé, tirs), le poids part prudent et c'est l'auto-contrôle qui le fera monter ou couper.

**Site** : nouvel onglet « Nos cotes » (cotes justes des prochains matchs avec Pinnacle à côté, bilan par type de
pari, réglage en vigueur). `data.json` contient un bloc `oddsmaker`.

**Commande** : `python -m valuebet.oddsmaker.tune F1 E0 SP1 --debut 2025-08-01 --fin 2026-06-30` relance le test sur le passé
(historique de `data/history`, téléchargé par `python -m valuebet.cli prepare`).

## 0. Version 2 (2 décembre 2026) : comparateur continu Betclic · Winamax · Unibet

**Ce qui change**
- **Trois bookmakers comparés** (`TARGET_BOOKS=betclic_fr,winamax_fr,unibet_fr`). Pinnacle reste la référence de prix ; PMU et NetBet servent de consensus de secours.
- **Deux sorties principales** :
  - **Meilleures cotes du jour** : une ligne par pari, au meilleur prix des trois, avec les autres cotes à côté.
  - **Erreurs des bookmakers** : une ligne par bookmaker, pour voir qui se trompe et de combien.
- **Fonctionnement continu** au lieu d'un rapport du jour :
  - actualisation toutes les 120 min, toutes les 45 min à moins de 3 h d'un match, de 8 h à 23 h ;
  - les crédits gratuits du jour sont répartis sur les actualisations restantes ;
  - l'entretien quotidien (modèles, résultats, apprentissage) a lieu à 8 h.
- **Notification « pari à jouer »** dès qu'un pari est retenu. Elle indique :
  - le bookmaker et le pari ;
  - la cote, et la cote minimale en dessous de laquelle ne pas jouer ;
  - la **mise en % de la bankroll** et en € ;
  - la chance de gagner et l'avantage ;
  - les cotes chez les autres bookmakers.
  - Elle n'est envoyée que si la cote a été relevée il y a moins de 45 min (`NOTIFY_MAX_AGE_MIN`).
- **Interface simplifiée** :
  - 11 menus en français courant, avec un encadré « À quoi sert cette page ? » sur chaque page ;
  - une page **Lexique** ;
  - le backtesting devient « **Test sur le passé** » : formulaire simple, réglages avancés repliés, phrase de conclusion.
  - La page joueurs, qui restait vide, est supprimée.
- **Base de données** : nouvelles colonnes `bookmaker` et `stake_pct` dans les prédictions, `bookmaker` dans les paris réels ; la migration est automatique. Il y a 22 tests.

**Surveillance continue (`valuebet/watcher.py`)**
- Toutes les 30 s, chaque compétition reçoit une priorité selon l'heure de son prochain match. L'intervalle visé est :
  - de 10 min en gratuit, 2 à 5 min avec un forfait payant, dans les 90 min avant un match ;
  - de 30 min dans les 6 h ;
  - de 3 h au-delà.
- Le calendrier vient de l'endpoint gratuit `/events`.
- Les crédits passent par un « seau » qui se remplit au rythme du budget du jour. Une moitié est réservée aux fenêtres d'avant-match, là où les bookmakers français sont en retard sur Pinnacle.
- Le rythme s'adapte seul au forfait : `PULSESCORE_MONTHLY=30000` pour PulseScore STARTER, `0` pour PRO (illimité).
- Une ligne de prédiction identique à la précédente (même cote, même probabilité) n'est pas réécrite, pour que la base ne grossisse pas.

**Flux temps réel et fonctionnement 24 h/24 (évolution du 2 décembre, après-midi)**
- `valuebet/feeds/` : connecteur conçu pour pouvoir changer de fournisseur (`ODDS_FEED`).
  - `board.py` : application du protocole PulseScore Stream v2 (instantané puis changements, patch dans l'ordre set → unset → mDel → mAdd → mSet → selDel → sel).
  - `recorder.py` : rattachement aux matchs, écriture des seules cotes modifiées, suspension enregistrée comme cote vide.
  - `pulsescore_stream.py` : connexion WebSocket et reconnexion automatique.
- **Disponibilité vérifiée** sur `/api/stream/capabilities` : Betclic, Winamax, Unibet FR et PS3838 proposent le football en avant-match et en live.
- **Offre requise** : PRO (1 connexion, 1 sport, tous les bookmakers). Avec l'offre gratuite, le serveur refuse le flux. Le site bascule alors sur les relevés réguliers et retente le flux toutes les heures.
- **Robustesse du flux** :
  - reconnexion avec attente croissante ;
  - reprise par `since` (dernier `seq` de chaque flux) et `replaces=<conn>` ;
  - adresse de secours ;
  - arrêt propre sur les codes définitifs ;
  - tableau marqué « périmé » sur le code 1013.
- **Fraîcheur** : un bookmaker est « à jour » si son flux a envoyé un message il y a moins de 60 s. Ses cotes connues sont alors considérées comme actuelles. Dès que le flux couvre les 4 bookmakers, les relevés payants s'arrêtent.
- **Analyse immédiate** : `pipeline.on_odds_changes` analyse les matchs touchés toutes les 2 s. Un nouveau pari valable déclenche aussitôt le cycle complet (classements, historique, notification ntfy). Les classements sont aussi rafraîchis au moins toutes les 5 min.
- **24 h/24** : la pause de nuit est supprimée. `valuebet/system.py` lance `caffeinate -i -s -w <pid>` pour bloquer la veille automatique tant que le service tourne (`KEEP_AWAKE=0` pour désactiver).
- **Base de données** : passage en mode SQLite WAL (lectures et écritures simultanées).
- **Tests** : 25 tests, dont un faux serveur WebSocket qui vérifie :
  - le traitement de l'instantané ;
  - un changement de cote ;
  - un message en double qui n'écrit rien ;
  - une suspension ;
  - un redémarrage serveur suivi d'une reprise ;
  - le refus 4003 ;
  - l'absence de la clé dans l'état publié.

**Limites liées aux quotas gratuits**
- The Odds API : ≈ 15 crédits par jour, soit 1 crédit par compétition et par actualisation (Betclic, Winamax, Unibet et Pinnacle sont relevés dans le même appel). Seules les 1 ou 2 compétitions dont le match est le plus proche sont actualisées à chaque passage.
- PulseScore (≈ 16 requêtes par jour) apporte les autres marchés (buts, handicaps…). Les noms de compétitions Winamax et Unibet chez PulseScore sont repérés par des motifs souples, à vérifier à la première récupération.
- Pour un suivi quasi temps réel, il faut un forfait payant : The Odds API 20K (≈ 30 $/mois) ou PulseScore Starter (≈ 20 €/mois).

---

## 1. Démarrage en 5 minutes (mode démo, sans clé)

```bash
python -m venv .venv && source .venv/bin/activate     # Windows : .venv\Scripts\activate
pip install -r requirements.txt
python -m valuebet.cli demo                           # base fictive : 100 matchs rejoués + 20 à venir
uvicorn valuebet.api:app --port 8000                  # puis ouvrir http://localhost:8000
python -m pytest -q                                   # 22 tests
```

Le mode démo utilise une **ligue entièrement fictive** (équipes « FC Alpha », « AS Bravo », etc.). Un bandeau
rouge le signale sur toutes les pages. Il sert à vérifier que tout fonctionne, pas à parier.

## 2. Passage aux données réelles

1. Crée une clé gratuite sur <https://the-odds-api.com> (Betclic FR = `betclic_fr`, Pinnacle = `pinnacle`).
2. `cp .env.example .env`, colle la clé dans `ODDS_API_KEY`, mets `DEMO=0`. Par défaut, une seule
   compétition (Ligue 1), comme le demande la section 17. Élargis avec `LEAGUES=` une fois la première
   version validée.
3. Supprime la base de démo : `rm data/valuebet.db`.
4. Lance les cycles :

```bash
python -m valuebet.cli prepare     # télécharge l'historique football-data.co.uk et entraîne un modèle par compétition
python -m valuebet.cli odds        # cotes Betclic + Pinnacle (consomme des crédits)
python -m valuebet.cli select      # calcule les 3 volets
python -m valuebet.cli post        # après les matchs : résultats, règlement, CLV, apprentissage
python -m valuebet.cli backtest F1 E0 SP1 I1 F2   # backtest historique par compétition
```

5. Automatisation : `python -m valuebet.scheduler` (boucle autonome), ou cron :

```cron
15 5 * * *    cd /chemin/valuebet && .venv/bin/python -m valuebet.cli prepare
0 9,15,19 * * * cd /chemin/valuebet && .venv/bin/python -m valuebet.cli odds && .venv/bin/python -m valuebet.cli select
30 */3 * * *  cd /chemin/valuebet && .venv/bin/python -m valuebet.cli post
```

Ou avec Docker : `docker compose up -d` (interface sur le port 8000 + planificateur).

### Budget de crédits The Odds API

Un appel de cotes coûte *nombre de marchés × 1* (Betclic + Pinnacle comptent pour une seule « région »).
Avec 6 compétitions et 3 marchés, un rafraîchissement complet coûte jusqu'à 18 crédits. Le système :
- ignore les compétitions sans match dans les 72 h (la liste des matchs ne coûte rien) ;
- calcule un **budget quotidien** = crédits restants ÷ jours avant le renouvellement, et s'arrête quand il est atteint ;
- règle les paris via football-data.co.uk (gratuit) quand les scores API ne sont pas pris.

Avec le palier gratuit, compte environ un rafraîchissement par jour. Pour suivre les cotes plusieurs fois
par jour (et surtout juste avant les coups d'envoi), un forfait payant d'entrée de gamme est nécessaire.

---

### Validation de la première version (à faire chez toi)
L'environnement où le code a été écrit n'avait pas accès à ces sites : la récupération réelle est codée et
testée sur des réponses au format documenté, mais **pas encore exécutée sur les vrais serveurs**.
1. `python -m valuebet.cli prepare` doit télécharger 4 fichiers `F1_*.csv` dans `data/history/` et afficher
   « modèle entraîné sur N matchs ».
2. `python -m valuebet.cli backtest F1` : vérifie que le mélange Pinnacle + modèle a une log loss ≤ Pinnacle seul
   et regarde la CLV moyenne.
3. `python -m valuebet.cli odds` puis `select` : la page « Calendrier » doit lister les matchs de Ligue 1 avec
   des cotes Betclic horodatées. Compare 2 ou 3 cotes à la main avec le site Betclic.
4. Laisse tourner en simulation au moins 200 à 300 paris réglés avant toute mise réelle.

## 3. Méthode

### Probabilité estimée
`p = w × p_Pinnacle + (1 − w) × p_modèle`, avec `w = 0,75` au départ.

- **Pinnacle sans marge** (méthode *power*) : bookmaker à faible marge qui accepte les parieurs gagnants,
  ses prix sont la meilleure estimation publique de la probabilité réelle. C'est la référence la plus
  fiable pour détecter une erreur chez un bookmaker « grand public » comme Betclic.
- **Modèle Dixon-Coles** : attaque/défense par équipe, avantage du terrain, correction des petits scores,
  pondération temporelle (demi-vie 180 jours), entraîné sur 3 à 4 saisons. Il donne une matrice de scores
  d'où sont dérivés tous les marchés (1N2, double chance, DNB, plus/moins 0,5 à 4,5, les deux marquent,
  totaux par équipe, handicaps asiatiques y compris quarts de ligne).
- `w` est **recalibré automatiquement** (à partir de 300 prédictions réglées) en minimisant la *log loss*.
  On n'apprend jamais « gagné = bon, perdu = mauvais ».

### Formules
| Grandeur | Formule |
|---|---|
| Cote juste | 1 / p |
| Probabilité implicite brute | 1 / cote |
| Probabilité Betclic corrigée | normalisation *power* des issues du même marché |
| Value | p × cote − 1 (exemple du cahier des charges : 0,60 × 2,10 − 1 = +26 %) |
| Value prudente | (p − σ) × cote − 1, σ = incertitude (désaccord modèle/marché, peu de données) |
| Kelly | f* = (p × cote − 1) / (cote − 1), puis × fraction (¼ par défaut), plafonné |
| CLV | cote prise × probabilité juste à la clôture − 1 |

### Les trois volets
1. **Top 30 des erreurs** : value décroissante, sélections exploitables uniquement (match non commencé,
   cote vérifiée depuis moins de 90 min).
2. **Top 30 des meilleures cotes** : classement par croissance logarithmique espérée de la bankroll,
   calculée avec la probabilité prudente et pondérée par la confiance. Une value modérée sur une issue
   probable et fiable passe devant une grosse value incertaine.
3. **Top 15 des sélections** : confiance moyenne ou élevée, value ≥ 3 % et value prudente > 0, un seul pari
   par match (corrélation), plafonds par compétition et par marché, Kelly fractionné plafonné à 2 % par pari
   et 10 % par jour. Peut être vide : « Aucune sélection suffisamment intéressante aujourd'hui ».

### Confiance (élevée / moyenne / faible)
Points pour : référence Pinnacle disponible, modèle disponible, accord entre les deux, volume d'historique,
championnat majeur. Malus : cote > 6, cote vieillissante, incohérence interne du marché Betclic.
Une value vue **par le modèle seul** n'est jamais en confiance élevée (et passe en faible au-delà de +15 %) :
c'est le plus souvent une erreur du modèle, pas du bookmaker.

### Ce que montrent les tests
Sur la ligue fictive, le backtest compare les deux approches :
- avec Pinnacle comme ancre : CLV moyenne ≈ +6 %, peu de paris, drawdown faible ;
- modèle seul : ≈ 500 paris, CLV négative (≈ −3 %), drawdown ≈ 33 %.

Lance `python -m valuebet.cli backtest F1` sur données réelles pour mesurer la même chose en Ligue 1.

---

### Fonctions de la section 15
| Fonction | Où | Ce qui est fait |
|---|---|---|
| A. Closing Line Value | `pipeline.settle_event` | cote prise × probabilité juste de clôture Pinnacle − 1, par pari et en moyenne |
| B. Mouvements de cotes | `movements.py` | hausse anormale, baisse rapide, variation sans justification (Betclic bouge, Pinnacle non), divergence entre marchés Betclic (1N2 vs handicap −0,5, 1N2 vs Draw No Bet) |
| C. Corrélations | `ranking.build_selections` | un seul pari par match dans le volet 3 ; les autres sont rejetés avec la raison « paris corrélés » |
| D. Multi-bookmakers | `CONSENSUS_BOOKS` | Unibet, Winamax, PMU, NetBet récupérés dans le même appel (sans coût en plus) ; consensus de secours si Pinnacle manque |
| E. Alertes | `alerts.py` | nouvelle opportunité, mouvement de cote, sélection abandonnée ; envoi Telegram, ntfy ou webhook si configuré |
| F. Simulation | tableau de bord, historique | bankroll fictive pour tout ce que propose l'outil ; les paris réels sont déclarés à part (« J'ai joué ce pari ») et suivis séparément |
| G. Journal des décisions | `predictions.details.decision` | chaque prédiction porte « retenu » ou la raison exacte du rejet, visible dans l'historique |

## 4. Architecture

```
valuebet/
  config.py            paramètres (.env), compétitions couvertes
  sources/odds_api.py  cotes Betclic + Pinnacle, scores (API légale, quota surveillé)
  sources/football_data.py  historique gratuit (résultats + cotes Pinnacle ouverture/clôture)
  models/margin.py     retrait de marge : multiplicative, power, Shin
  models/dixon_coles.py modèle de buts avec gradient analytique (ajustement < 0,1 s)
  markets.py           règlement de chaque marché à partir d'une matrice de scores
  engine.py            probabilité, value, confiance, arguments chiffrés
  ranking.py           les 3 volets + sélection cohérente + journal des décisions
  movements.py         mouvements de cotes et divergences entre marchés
  alerts.py            alertes (base + Telegram/ntfy/webhook)
  stats.py             statistiques d'équipe réelles (forme 5/10/15, dom/ext, tirs, corners, cartons, H2H)
  staking.py           Kelly fractionné, mise fixe, confiance ; plafonds ; aucune martingale
  pipeline.py          cycles préparation / cotation / sélection / après-match / apprentissage
  backtest.py          walk-forward hebdomadaire sans fuite de données
  metrics.py           Brier, log loss, calibration, ROI, yield, drawdown, CLV
  api.py               API FastAPI + service de l'interface
  scheduler.py, cli.py automatisation
web/index.html         interface (12 menus, thème sombre, responsive)
data/                  base SQLite + historique téléchargé
```

Base SQLite sans serveur, avec un schéma prêt pour PostgreSQL/TimescaleDB (`odds_snapshots` est une série
temporelle en ajout seul). Chaque prédiction, recommandée ou non, est conservée avec cote, cote initiale,
cote de clôture, probabilité, value, version du modèle, résultat et gain théorique. Les versions de modèle
sont historisées : `python -m valuebet.cli rollback <compétition>` revient à la précédente.

## 5. Écarts par rapport au cahier des charges, et pourquoi

| Demande | Choix du MVP | Raison |
|---|---|---|
| Flashscore comme source principale | football-data.co.uk + The Odds API | Flashscore n'a pas d'API et ses conditions interdisent l'extraction de sa base : incompatible avec la règle « respecter les CGU ». |
| Scraping des cotes Betclic | The Odds API (`betclic_fr`) | Accès autorisé et stable. Contrepartie : surtout les marchés principaux. |
| xG, compositions, blessures, stats joueurs | Non intégrés (page « joueurs » volontairement vide) | Absents des sources gratuites. Rien n'est inventé. Partiellement captés via Pinnacle, dont les prix intègrent ces informations. |
| Next.js / React | Page HTML unique servie par FastAPI | Zéro étape de build pour le MVP. L'API JSON est prête pour un front Next.js. |
| PostgreSQL, Redis, Celery | SQLite + planificateur intégré | Suffisant à ce volume ; migration simple ensuite. |
| Random Forest, XGBoost, réseaux de neurones | Dixon-Coles + marché | Sans xG ni données joueurs, ces modèles n'apportent rien de mesurable. À ajouter quand les données existent, et à garder seulement s'ils améliorent la log loss en backtest. |
| Ligue des Champions | Marché + modèle Elo (ClubElo) | Pas d'historique gratuit inter-championnats pour le modèle de buts ; les notes Elo relient les championnats. |

## 6. Feuille de route
1. Brancher API-Football ou Sportmonks (payant) : xG/xGA, compositions officielles, blessures, stats joueurs.
2. Modèle joueur (tirs, buteur) : taux par 90 min × minutes attendues, loi de Poisson ; marchés joueurs Betclic.
3. Couche de gradient boosting (LightGBM) sur les écarts modèle/marché, validée en walk-forward.
4. Détection des incohérences entre marchés d'un même match chez Betclic (1N2 vs DNB vs handicap).
5. Alertes (Telegram ou e-mail) quand une sélection apparaît.
6. Migration PostgreSQL/TimescaleDB, front Next.js.
