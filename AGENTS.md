# ValueBet

Site privé qui compare les cotes football de Betclic, Winamax et Unibet au juste prix du marché
(bourse Smarkets et Pinnacle), propose des paris et mesure ses propres résultats.
Python 3.12, SQLite, une page HTML sans étape de build. Tout tourne sur GitHub Actions et GitHub Pages.

L'utilisateur n'est pas développeur : réponds en français, simplement, résultat d'abord.

## Objectif
La rentabilité réelle passe avant tout. Si une règle de ce fichier lui nuit, dis-le avec des chiffres
et propose mieux. Ne change pas la règle sans accord.

## À lire en premier
- En cas de désaccord, l'ordre de confiance est : ce fichier pour les règles voulues, puis le code et
  l'en-tête de chaque module, puis `README.md`. Le README garde des règles périmées (Top 30, « 22 tests »,
  onglet Erreurs, Betclic illisible).
- Le dépôt est PUBLIC : code, journaux des tâches et ce fichier. Seules les données publiées sont chiffrées.
- Tout ce qui arrive sur `main` part en production : la surveillance le voit, finit son passage et
  redémarre seule sur la nouvelle version, en 15 minutes environ.

## Commandes
```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt -r requirements-cloud.txt
python -m pytest -q                       # tous les tests, environ 1 min
python -m pytest -q tests/test_prix.py    # un seul fichier
DB_PATH=/tmp/demo.db python -m valuebet.cli demo      # base fictive
python -m valuebet.cli prepare                        # télécharge l'historique des matchs
python -m valuebet.cli backtest F1 E0                 # test sur le passé, ancien moteur
python -m valuebet.oddsmaker.tune F1 E0 SP1 --debut 2025-08-01 --fin 2026-06-30   # test d'OddsMaker
```
- `cli demo` EFFACE la base visée : toujours donner `DB_PATH=/tmp/...`.
- `tests/data/` est ignoré par git (ligne `data/` du `.gitignore`). Sur une copie neuve, `test_betclic`,
  `test_couverture` et `test_unibet_full` échouent donc au chargement, faute de fichiers. Les lancer sur
  le Mac, ou les exclure avec `--ignore` et le signaler. Ne pas les supprimer.
- Ne pas lancer `valuebet.loop` ni `valuebet.cloud` avec les vraies clés pour un essai : ils consomment
  les quotas et peuvent notifier.

## Où se trouve quoi
| Sujet | Fichiers dans `valuebet/` |
|---|---|
| Boucle, publication | `loop.py` (tâche de 5 h 40), `cloud.py` (un passage, toutes les 15 min) |
| Juste prix | `bourse.py`, `implied.py`, `models/margin.py` |
| À jouer, À tenter | `board_engine.py`, `cloud.py` (`tries`) |
| Stats | `prix.py` (règle actuelle, liste figée), `stats_track.py` (suivi), `stats_picks.py` (en partie ancien) |
| Combinés, My Match | `combines.py` |
| Cotes boostées | `boosts.py`, `veille.py`, `boost_tool.py` |
| Joueurs | `joueurs.py`, `feuilles.py` |
| Nos cotes | `oddsmaker/`, `elo.py` |
| Bilan, apprentissage | `cloture.py`, `learning.py`, `cloud.py` (`settle`, `past_bets`) |
| Compétitions | `config.py`, `couverture.py`, `membres.py`, `teams.py` |
| Lecture des sites et API | `sources/` |
| Accès, notifications | `coffre.py`, `comptes.py`, `push.py`, `resume.py` |

- Site en ligne : `web_cloud/index.html`. `web/`, `api.py`, `pipeline.py`, `ranking.py`, `scheduler.py` et
  `watcher.py` sont l'ancienne version locale : ne pas y corriger un problème du site en ligne.
- `loop.py` ne publie que les fichiers à plat de `web_cloud/`, pas les sous-dossiers.
- Image ou police modifiée : changer `CACHE` dans `web_cloud/sw.js`.

## Règles de sélection
- Un pari vaut par son prix : cote × chance du marché. Quand nos statistiques contredisent le marché,
  c'est le marché qui a eu raison dans les tests du 20 décembre 2026. Nos statistiques gardent un petit poids.
- Raisonner comme si l'utilisateur jouait TOUS les paris proposés, à mise égale.
- Maximum 3 paris par match, jamais deux qui s'opposent ou dépendent du même scénario
  (`SAME`, `OPPOSITE` et `corr` dans `prix.py` ; familles dans `board_engine.py`).
- La liste Stats est figée à 9 h, cote comprise. Ensuite, un ajout seulement s'il paie plus que le juste
  prix ou si le match n'avait pas encore de cotes. Rien n'est retiré.
- Sous la liste, « Les plus intéressants du jour » : 15 à 25 paris, du meilleur au moins bon retour attendu (demande de
  l'utilisateur, 26 décembre 2026). Jusqu'à 25 à 0,94 ou plus, complétés jusqu'à 15 sans jamais passer sous 0,90. 2 par match
  au plus, liste comprise. Figés, comptés dans Progrès avec leur propre bilan. Le seuil de la liste (0,97) ne bouge pas.
- Ailleurs, ne jamais remplir une liste avec des paris moins bons pour atteindre un nombre. Une liste vide est acceptable.
- Buteurs : seulement s'ils sont vraiment intéressants.
- Aucune compétition importante oubliée, Coupe de France comprise. Ne pas écarter un match parce que son
  résultat est difficile à trouver : chercher une autre source de résultats.
- À jouer : quart de Kelly, 2,5 % de bankroll au plus par pari, 10 % par jour, à partir de 1 %.
  Notification avec pari, bookmaker, cote minimale et % à miser. À tenter : mise fixe de 0,5 %.
- Ne pas assouplir un seuil pour afficher plus de paris.

## Règles d'affichage
- Onglets : À jouer, Stats, Combinés, Cotes boostées, Progrès.
- Progrès reste simple, sans graphique : par jour, gagnés en vert, perdus en rouge, total à mise égale
  modifiable (5 € par défaut), combinés compris, aucun pari « en attente ».
- Les cotes boostées restent dans leur onglet et son verdict. Elles ne comptent jamais dans Progrès,
  les gains, les bilans ou l'apprentissage.
- Textes courts, en français courant, lisibles sur téléphone.

## Changer le modèle ou un seuil
1. Écrire l'hypothèse et la mesure avant de coder.
2. Comparer l'ancienne et la nouvelle règle sur les mêmes matchs, avec les seules données connues avant
   chaque match. Régler sur une période, juger sur une autre, plus récente.
3. Donner pour chacune : nombre de paris, rendement à mise égale, écart au prix de clôture (CLV), log loss
   si des probabilités changent, et la marge d'incertitude.
4. Garder l'ancienne règle si le gain n'est pas net. Quelques bons jours ne prouvent rien : la CLV
   renseigne plus vite que les résultats, qui demandent des centaines de paris.
5. Noter la date, la raison et les chiffres dans l'en-tête du module.

`cli backtest` teste l'ancien moteur, pas la règle de `prix.py`. Ne pas présenter son résultat comme une
preuve pour l'onglet Stats.

## Interdits
- Placer un pari, se connecter à un compte joueur, ou contourner un refus (401, 403, 429, captcha) :
  la source se met en pause et une autre prend le relais.
- Écrire une clé, un mot de passe, un identifiant ou le contenu des données dans le code ou les journaux.
- Modifier après coup un pari, une cote figée ou un résultat pour améliorer le bilan.
- Deviner : un pari ou un libellé mal compris est ignoré, jamais interprété.
- Ajouter un service payant ou dépasser les quotas gratuits (PulseScore 500 requêtes par mois,
  The Odds API 500 crédits par mois).
- Changer `PULSESCORE_KEY` et `ODDS_API_KEY` en même temps, ou revenir à une version sans `coffre.py` :
  la base deviendrait illisible.
- Toucher aux branches `live` et `sauvegarde` à la main. Supprimer une colonne ou une table de la base :
  seulement des ajouts, qui acceptent la base existante.

## Avant de livrer
1. Ajouter un test qui échoue sans la correction, puis lancer tous les tests.
2. Page modifiée : l'ouvrir en largeur téléphone et ordinateur, sans erreur dans la console.
3. Relire le diff : ni secret, ni donnée, ni fichier inutile.
4. Tests réussis : fusionner sur `main` sans redemander. En cas d'échec ou de doute sur la base, ne pas fusionner.
5. Vérifier ensuite qu'un nouveau passage a bien publié le site. Sinon, annuler le changement.
6. Résumer en quelques lignes : ce qui change pour l'utilisateur, ce qui a été vérifié, ce qui reste incertain.

Quand une règle change ou qu'une erreur se répète, mettre ce fichier à jour dans le même changement.
Remplacer la règle périmée au lieu d'en empiler une deuxième. Nouveaux fichiers : minuscules et tirets bas.
