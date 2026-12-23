# Prépa vol

Pour un terrain d'arrivée, d'après les vols réels de la compagnie sur 7 ou 14 jours :

- pistes utilisées à l'atterrissage, jour par jour et heure par heure ;
- circuits d'attente : durée, niveaux, position, nombre de tours ;
- remises de gaz ;
- METAR du moment et TAF disponible au départ pour chacun de ces événements ;
- temps passé dans les 40 NM, qui révèle les guidages radar rallongés sans attente formelle.

Aide à la préparation sans valeur réglementaire : ne remplace ni dossier de vol, ni NOTAM, ni ATIS.

## Utilisation

Python 3.12 ou plus, aucune dépendance.

```
python -m prepavol                                  # Air France, 14 jours
python -m prepavol --compagnie TVF --nom Transavia
python -m prepavol --sans-telechargement            # réanalyse du cache seul
python -m unittest discover tests
```

Résultat dans `site/` : `prepa-vol.html` est autonome et s'ouvre hors ligne ; `index.html` + `vols.json` servent à l'hébergement.

Chaque jour représente environ 3,5 Go lus en flux (1 à 4 min), dont seuls quelques dizaines de Mo restent dans `data/`.

## Mise à jour automatique

`.github/workflows/mise-a-jour.yml` tourne une fois par jour une fois fusionné sur `main`, et dépose la page sur la branche `site`. Inutile d'augmenter la fréquence : adsb.lol publie une archive par jour, le lendemain vers 03:30 UTC.

## En ce moment, à la demande

```
python -m prepavol.live EGLL              # 3 dernières heures
python -m prepavol.live EGLL --heures 6
```

Toutes compagnies : avions en finale à l'instant et leur piste, attentes en cours, pistes utilisées heure par heure, METAR et TAF. La destination d'un avion en attente n'est pas connue : près d'autres grands aéroports, il peut aller ailleurs.

La commande écrit aussi `site/direct.html`, carte animée autonome : arrivées rejouées en boucle, pause, frise temporelle, vitesse, durée affichée sur chaque circuit d'attente.

Ou sur GitHub : Actions > Direct > Run workflow. L'aperçu s'affiche dans le résumé de l'exécution, la carte est jointe en bas de page.

Les atterrissages sont un échantillon : les avions garés transpondeur coupé manquent. Une consultation coûte jusqu'à 51 requêtes adsb.lol, sur 500 par jour sans clé (partagées entre utilisateurs d'une même adresse IP, donc aléatoire sur GitHub) ou 1 000 avec une [clé gratuite](https://www.adsb.lol/request), à enregistrer comme secret `ADSBLOL_KEY`.

## Sources

| Besoin | Source | Coût, licence |
|---|---|---|
| Trajectoires | [archives quotidiennes adsb.lol](https://github.com/adsblol/globe_history_2026) | gratuit, ODbL 1.0 |
| METAR, TAF passés | [Aviation Weather Center](https://aviationweather.gov/data/api/) (NOAA) | gratuit, sans clé, un mois environ |
| Pistes | [OurAirports](https://ourairports.com/data/) | gratuit, domaine public |
| Ligne habituelle d'un indicatif | [Virtual Radar Server](https://github.com/vradarserver/standing-data) | gratuit |
| Dernières heures | [API adsb.lol](https://api.adsb.lol/docs) | gratuit avec quota, ODbL 1.0 |
| Fond de carte | [Natural Earth](https://www.naturalearthdata.com) 1:10M, intégré à la page | gratuit, domaine public |

## Méthode et limites

- **Piste** : alignement de la finale et du roulage sur l'axe réel. « Probable » si la trajectoire s'arrête au-dessus de 600 ft.
- **Attente** : au moins 340° de virage cumulé dans le même sens en moins de 13 min, avec retour près du point de départ, au-dessus de 2 500 ft sol et dans les 250 NM. Durée à une ou deux minutes près. Une orbite isolée demandée par le contrôle compte comme un tour.
- **Couverture** : les récepteurs bénévoles voient mal le Maghreb, l'Afrique, une partie du Moyen-Orient et de l'Asie. Ces vols sont signalés comme « disparus des récepteurs », grâce à la ligne habituelle de l'indicatif, parfois périmée. Leur nombre est donc indicatif.
- **Indicatif et numéro de vol** diffèrent souvent (AFR79JQ) : on cherche par terrain.
- La raison d'une attente n'est pas dans l'ADS-B : la météo affichée est un contexte, pas une cause.
