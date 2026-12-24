# Terminal — pipeline de données de marché automatisé

Terminal de marché personnel (indices, change, matières premières, taux, news, portefeuille, Monte Carlo) alimenté toutes les 30 minutes par un pipeline gratuit.

## Architecture

```
GitHub Actions (toutes les 30 minutes : h00 et h30 UTC)
   └─ scripts/update_data.py
        ├─ Prix ............ Yahoo Finance (yfinance), différés
        ├─ Courbe des taux .. FRED (Réserve fédérale de St. Louis)
        ├─ News ............. flux RSS : myFT personnel, FT, CNBC, BBC, Le Monde
        └─ Synthèse IA ...... Google Gemini (niveau gratuit), optionnelle
   └─ scripts/build_universe.py
        ├─ Compositions ..... S&P 500, Nasdaq 100, FTSE 100, CAC 40, DAX,
        │                     Euro Stoxx 50, SMI, Nikkei 225 (Wikipédia, chaque semaine)
        └─ Catalogue ........ ~900 actions + indices, devises, matières premières,
                              taux US, crypto (Yahoo Finance)
   └─ scripts/build_fundamentals.py
        └─ Fondamentaux ..... tout le catalogue par roulement (120 titres par passage, ~4 h pour tout couvrir)
   └─ scripts/build_macro.py — onglet Macro, équivalents de fonctions Bloomberg
        ├─ ECO .............. derniers chiffres US/zone euro + calendrier (FRED, Fed)
        ├─ WIRP ............. probabilités des décisions de la Fed (futures fed funds)
        ├─ GC ............... courbes des taux US (FRED) et zone euro AAA (BCE)
        └─ BTMM ............. tableau de bord monétaire US (FRED)
   └─ scripts/build_economics.py — une fois par jour
        └─ ECONOMICS ........ ~55 indicateurs façon TradingView (USINTR, USIRYY, EUUR…)
                              US, zone euro, Allemagne, France, Italie, Royaume-Uni, Suisse,
                              Japon, Chine (FRED, BCE, Bank of England)
   └─ commit de data.json, universe.json, fundamentals.json, macro.json et economics.json
GitHub Pages
   └─ index.html lit data.json et universe.json à l'ouverture, puis toutes les 10 minutes
Google Apps Script (apps_script_ft.gs), toutes les 30 minutes
   └─ lit les newsletters FT du libellé Gmail « FT News » et écrit ft.json
      (titres, accroches et sujets du jour, lien vers le mail — jamais le texte des articles)
Cloudflare Worker (worker.js)
   └─ relais gratuit vers Yahoo Finance : recherche de n'importe quel ticker
      au monde, avec historique et graphique
```

## Principes

- **Aucune donnée sans source, horodatage et statut** (Clôture, Différé, Indicatif, Périmé).
- **Pas d'invention** : si une source échoue, la dernière valeur est conservée et marquée *Périmé*.
- **L'IA résume, elle ne décide pas** : la synthèse est étiquetée, ne cite que les données reçues et ne formule aucune recommandation.
- **Secrets côté serveur** : les clés API vivent dans les *Secrets* GitHub, jamais dans le code de la page.

## Limites connues

- `yfinance` est une bibliothèque non officielle ; en production on utiliserait un flux licencié (Bloomberg, Refinitiv).
- Les crons GitHub peuvent être décalés de quelques minutes.
- Les news RSS ne contiennent que titres, chapôs et liens, conformément aux droits des éditeurs.

## Onglet Millennium — EM Desk

Boîte à outils pour une équipe Business Management EM Macro (raccourci **B**) :

- **Today** : moniteur des devises EM (mouvement du jour en écarts-types, volatilité, niveau d'alerte), observations générées automatiquement, jours fériés qui décalent les fixings NDF et les dates de valeur.
- **PM meetings** : journal des échanges avec les PMs. Chaque phrase est classée (onboarding, liquidité, crédit, ops…), les problèmes qui reviennent sont signalés avec une solution proposée, et les actions sont suivies.
- **Counterparties** : scorecard banques × devises EM, qui alimente les suggestions.
- **Procedures** : procédures du desk pas à pas.

Le moteur est `scripts/build_em.py` (Python, par règles, sans IA externe). Les données du desk (`data/em_desk.json` : notes, banques A–H, scores, procédures) sont **fictives** ; les données de marché sont réelles mais différées. Projet personnel, sans lien avec Millennium.

### EM Daily et alertes (`scripts/build_daily.py` → `daily.json`)

- **Newsletter** chaque jour ouvré à partir de 06:30 (Londres), dans le style d'Aktionnaire : histoire du jour, marchés des dernières 24 h (14 devises EM + facteurs globaux), trade du jour, autres signaux, agenda de la semaine (banques centrales de `data/em_events.json` + jours fériés), positionnement CFTC et titres du jour (Google News). Lisible dans Millennium → « EM Daily & alerts » et envoyée par e-mail.
- **Signaux** : divergence devise / facteur habituel (cuivre pour le CLP, pétrole pour le COP, or pour le ZAR, semi-conducteurs pour le KRW et le TWD…) à plus de 2 écarts-types sur 20 séances, cassure du range 3 mois / 1 an, mouvement anormal, régime risk-off (VIX, DXY, UST 10 ans, S&P 500), positionnement extrême (COT MXN, BRL, ZAR).
- **Idées de trade** : entrée, stop (un mouvement normal sur l'horizon), objectif (1,5 × le risque), score. Un nouveau signal fort part une seule fois par e-mail (4 alertes par jour au maximum).
- **E-mail (facultatif)** : secrets `GMAIL_USER`, `GMAIL_APP_PASSWORD` (mot de passe d'application Google) et `NEWSLETTER_TO`. Sans ces secrets, tout reste visible sur le site.

### Track record, backtest et deuxième source

- **Suivi en direct** (`track.json`, écrit par `build_daily.py`) : chaque idée notée 45+ est enregistrée puis notée sur les plus hauts et plus bas quotidiens. Objectif touché d'abord = gagnée, stop d'abord = perdue, les deux le même jour = perdue, rien avant l'horizon = expirée à la clôture. Résultat en R (multiples du risque). Pour une idée perdue, le robot cherche les titres « forts » sur le pays pendant sa durée de vie.
- **Backtest et calibrage** (`backtest.json`, `scripts/build_backtest.py`, une fois par jour) : les règles sont rejouées sur ~2 ans avec les seules données connues à chaque date. 18 jeux de réglages sont comparés sur la première moitié ; un réglage n'est adopté que s'il bat aussi les réglages par défaut sur la seconde moitié (walk-forward, contre le surapprentissage). `build_daily.py` applique ensuite les réglages adoptés.
- **Deuxième source** (`checks.json`, `scripts/build_checks.py` et `scripts/second_source.py`) : devises EM comparées aux cours officiels (BCE, FRED H.10, TRM colombien), indices / changes / pétrole / bitcoin à FRED, indices hors US et or à Stooq, actions à Finnhub, news confirmées par au moins deux sources. Un écart au-delà de la tolérance affiche « To check » sur le site et retire la devise des idées et alertes.
- Onglet Millennium → **Track record** : bilan en direct et du backtest, courbe des R cumulés, répartition par signal et par score, calibrage, idées suivies, qualité des données.

## Licence

© 2026 Maurice Guillemot. Tous droits réservés. Voir [LICENSE](LICENSE) : consultation autorisée, toute copie, réutilisation ou redistribution interdite sans accord écrit.
