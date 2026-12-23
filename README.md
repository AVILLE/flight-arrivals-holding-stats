# Prépa vol

Une page, deux modes, la même carte animée :

- **Historique** : arrivées des 14 derniers jours sur 142 terrains, toutes compagnies ou une seule, sur la période de votre choix (dates et heures UTC) ;
- **Direct** : avions en finale, attentes et atterrissages des dernières heures, toutes compagnies.

Sous la carte : pistes utilisées, répartition heure par heure, circuits d'attente (durée, niveaux, position, METAR du moment, TAF disponible au départ), remises de gaz, liste des arrivées.

Aide à la préparation sans valeur réglementaire : ne remplace ni dossier de vol, ni NOTAM, ni ATIS.

## Utilisation

Python 3.12 ou plus, aucune dépendance.

```
python -m prepavol                        # construit l'historique (14 jours) dans site/
python -m prepavol.serve                  # ouvre la page sur http://localhost:8000, direct actualisable
python -m prepavol.serve --hote 0.0.0.0   # idem, joignable depuis un téléphone du même réseau
python -m prepavol.live EGLL --heures 3   # relevé direct en texte + carte autonome site/direct.html
python -m unittest discover tests
```

Le bouton Actualiser du direct exige le serveur : adsb.lol n'accepte pas les appels venant d'une page web. Sans serveur, la page affiche le dernier relevé enregistré.

Première construction : 15 archives de 3,5 Go lues en flux, environ 4 min chacune sur 4 cœurs. Ensuite, une seule par jour. Le cache `data/` pèse environ 25 Mo par jour, le site environ 110 Mo.

Les terrains suivis sont dans `prepavol/terrains.txt`. En modifier la liste relance le traitement des archives.

## Automatisation GitHub (une fois sur `main`)

- **Mise à jour** : chaque jour, dépose la page sur la branche `site`. Inutile d'augmenter la fréquence, adsb.lol publie une archive par jour, le lendemain vers 03:30 UTC.
- **Direct** : Actions > Direct > Run workflow. Aperçu dans le résumé, carte jointe en bas de page.

## Quota du direct

Jusqu'à 51 requêtes adsb.lol par relevé, sur 500 par jour et par adresse IP sans clé, ou 1 000 avec une [clé gratuite](https://www.adsb.lol/request) dans la variable (ou le secret GitHub) `ADSBLOL_KEY`. Le serveur ne relève un même terrain qu'une fois toutes les 2 minutes.

## Sources

| Besoin | Source | Coût, licence |
|---|---|---|
| Historique | [archives quotidiennes adsb.lol](https://github.com/adsblol/globe_history_2026) | gratuit, ODbL 1.0 |
| Direct | [API adsb.lol](https://api.adsb.lol/docs) | gratuit avec quota, ODbL 1.0 |
| METAR, TAF | [Aviation Weather Center](https://aviationweather.gov/data/api/) (NOAA) | gratuit, sans clé, un mois environ |
| Pistes | [OurAirports](https://ourairports.com/data/) | gratuit, domaine public |
| Fond de carte | [Natural Earth](https://www.naturalearthdata.com) 1:10M, intégré | gratuit, domaine public |
| Compagnies, lignes habituelles | [Virtual Radar Server](https://github.com/vradarserver/standing-data) | gratuit |

## Méthode et limites

- **Piste** : alignement de la finale et du roulage sur l'axe réel. « Probable » si la trajectoire s'arrête au-dessus de 600 ft.
- **Attente** : au moins 340° de virage cumulé dans le même sens en moins de 13 min, avec retour près du point de départ, au-dessus de 2 500 ft sol. Durée à une ou deux minutes près. Une orbite isolée demandée par le contrôle compte comme un tour.
- **Couverture** : les récepteurs bénévoles voient mal le Maghreb, l'Afrique, une partie du Moyen-Orient et de l'Asie. Les vols Air France disparus avant l'arrivée sont signalés, d'après la ligne habituelle de l'indicatif, parfois périmée : leur nombre est indicatif.
- **Direct** : les atterrissages sont un échantillon, les avions garés transpondeur coupé manquent. La destination d'un avion en attente n'est pas connue.
- **TAF** : relevés toutes les 2 h ; un amendement remplacé entre deux relevés peut manquer.
- **Compagnie** : d'après le préfixe de l'indicatif. British Airways apparaît ainsi sous BAW et SHT.
- **Fond de carte** schématique, impropre à la navigation.
