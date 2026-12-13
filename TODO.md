# ICORESearch — Roadmap & TODO

## 1. Quick wins & corrections frontend
- [x] Exposer les champs cachés de la base (`Abstract Deadline`, `Timezone`, `Short Description`, `Other Tracks`, `extended_deadline`, `last_checked`, `needs_manual_review`)
- [x] Ajouter une barre de recherche globale (acronyme, nom, topics, description, lieu, raccourci `/`)
- [x] Corriger le filtre de dates (exclure les `N/A` lors du filtrage actif)
- [x] Corriger le filtre des rangs (ajouter `National/Regional` et `Other` en plus de `A*`, `A`, `B`, `C`)
- [x] Affiner le filtre de statut (`Confirmed Dates`, `Pending / Awaiting CFP`, `Biennial / Triennial`, `Not Found`, `Discontinued`)
- [x] Ajouter un compteur de résultats, nombre de deadlines à venir et date de fraîcheur de la base
- [x] Générer les liens directs **CORE Portal** (via l'`ID` de `CORE_all26.csv`) et **DBLP**
- [x] Sécuriser le rendu HTML (échappement XSS + validation URL `http`/`https`)
- [x] Supprimer l'entrée parasite `"Acronym"` issue de l'en-tête CSV dans `conferences_db.json`

## 2. Données supplémentaires enrichies
- [x] Ajouter `location` et `conference_dates`
- [x] Ajouter `cfp_url`, `review_mode`, `page_limit`, `portal`
- [x] Ajouter `has_multiple_cycles` et `cycles` (cycles multiples / rolling deadlines)
- [x] Ajouter `dblp_id` et `data_source` (`ccfddl`, `official_site`, `aggregator`, `manual`)
- [x] Exporter les nouvelles colonnes dans `conferences_filtrees.csv`

## 3. Fonctionnalités UX chercheur
- [x] Mode « Deadlines à venir » (`Upcoming Deadlines Only`) + pastilles compte à rebours (`J-X` / `Today` / `In Xd`) et tri automatique
- [x] Fiche détaillée au clic (modal / tiroir latéral avec description, FoR, timeline, cycles, soumission, liens)
- [x] Export calendrier RFC 5545 `.ics` (par conférence et en lot sur la sélection filtrée)
- [x] Watchlist / Favoris persistants (`localStorage`) avec bouton `★`
- [x] Partage de filtres via paramètres d'URL (`history.replaceState` + bouton `Share Filters`)
- [x] Remplacer l'édition brute du JSON par une GitHub Issue pré-remplie (`conference_update.yml`)

## 4. Fiabilité pipeline & source hybride
- [x] Implémenter la Phase 0 déterministe via `ccfddl/ccf-deadlines` (`allconf.yml`) avec table d'alias et garde anti-collision
- [x] Enrichir les prompts LLM (`update_db.py`) sans appel API supplémentaire
- [x] Écrire `.pipeline_run_summary.json` pour la télémétrie d'exécution
- [x] Ajouter la détection de panne et création/fermeture automatique d'Issue GitHub dans `.github/workflows/daily_update.yml`
- [x] Créer le template d'issue `.github/ISSUE_TEMPLATE/conference_update.yml`

## 5. Tests, enrichissement & documentation
- [x] Tests unitaires backend (`tests/test_pipeline.py`)
- [x] Tests automatisés frontend (`tests/test_frontend.py`)
- [x] Synchronisation initiale live avec `ccfddl` + audit qualité de `conferences_db.json` et `conferences_filtrees.csv`
- [x] Vérification en navigateur sur serveur local (console sans erreur, filtres, modal, `.ics`, watchlist)
- [x] Mettre à jour `README.md`

## 6. Hub Multi-Sources Open-Source & Fallbacks Robustes
- [x] Créer `sources_sync.py` avec parseur YAML tolérant (`\t` -> espaces, UTF-8 + nettoyage contrôle) et isolation des pannes réseau
- [x] Corriger les collisions d'acronymes (`ATC`, `SEC`, `FSE`, `C&C`, `SAC`) via garde universelle par chevauchement de stems/mots et `core_id`
- [x] Intégrer `sec-deadlines/sec-deadlines.github.io` (sécurité/crypto, multi-cycles, `dblp_id`)
- [x] Intégrer `se-deadlines/se-deadlines.github.io` + `core_rankings.yml` (mapping sans collision par `core_id`, tracks multiples `conf.researchr.org`, extraction `Abstract submission` depuis `note`)
- [x] Intégrer `huggingface/ai-deadlines` via tarball mémoire (jalons complets IA/ML/CV/NLP/Robotique + `rebuttal_deadline` + enrichissement croisé)
- [x] Intégrer `EPeillard/xr-hci-deadlines` (métadonnées URL/topics/description/cadence biennale uniquement, sans dates estimées)
- [x] Intégrer les taux d'acceptation historiques `ccfddl/ccf-deadlines` (`allacc.yml`) et la détection déterministe des biennales
- [x] Ajouter `rebuttal_deadline`, `acceptance_rate`, `acceptance_rate_pct`, `sources_matched` et `other_tracks` structuré dans le JSON et le CSV 22 colonnes
- [x] Afficher taux d'acceptation, `rebuttal_deadline` (modal + `.ics`), tracks structurées et badges de provenance dans le frontend + corriger les labels de formulaire DevTools
- [x] Benchmark live multi-sources, tests unitaires (`tests/test_multisource.py`), audit strict et vérification navigateur

