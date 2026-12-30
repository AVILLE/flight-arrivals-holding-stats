# Flight arrivals & holding statistics (Prépa vol)

Carte animée des arrivées ou des départs d'un terrain, toutes compagnies ou une seule. Par défaut, les 3 dernières heures ; sinon, n'importe quelle période des 30 derniers jours sur 142 terrains, en heure UTC ou locale.

Sur la carte : trajectoires, circuits d'attente et leur durée, déroutements probables, pluie. En dessous : pistes, répartition heure par heure, attentes avec METAR et TAF disponible au départ, remises de gaz, liste des arrivées.

- **Approches rallongées** : temps entre 40 NM et le toucher, tours d'attente déduits, comparé au 20e centile observé pour la même piste et le même secteur d'arrivée.
- **Départs** : pistes, roulage du départ du poste à l'envol, temps à l'arrêt pendant ce roulage, comparaison au 20e centile de la piste. Un roulage n'est donné que si l'avion a été vu quitter son poste, ce qui dépend des récepteurs proches du terrain.

Aide à la préparation sans valeur réglementaire : ne remplace ni dossier de vol, ni NOTAM, ni ATIS.

## Utilisation

Python 3.12 ou plus. `pip install numpy pillow h5py` ajoute le calque radar, `tzdata` les fuseaux horaires des statistiques si le système ne les a pas ; le reste n'a aucune dépendance.

```
python -m prepavol                        # construit l'historique (30 jours) dans site/
python -m prepavol.serve                  # ouvre la page sur http://localhost:8000, direct actualisable
python -m prepavol.serve --hote 0.0.0.0   # idem, joignable depuis un téléphone du même réseau
python -m prepavol.live EGLL --heures 3   # relevé direct en texte + carte autonome site/direct.html
python -m unittest discover tests
```

Le bouton Actualiser du direct exige le serveur : adsb.lol n'accepte pas les appels venant d'une page web. Sans serveur, la page affiche le dernier relevé enregistré.

Première construction : 31 archives de 3,5 Go lues en flux, environ 4 min chacune sur 4 cœurs. Ensuite, une seule par jour. Le cache `data/` pèse environ 40 Mo par jour, le site environ 500 Mo (GitHub Pages en accepte 1 Go).

Les terrains suivis sont dans `prepavol/terrains.txt`. En modifier la liste relance le traitement des archives.

## Automatisation GitHub

- **Mise à jour** : chaque jour, reconstruit la page et la publie sur GitHub Pages (à activer une fois : Settings > Pages > Source : GitHub Actions). Inutile d'augmenter la fréquence, adsb.lol publie une archive par jour, le lendemain vers 03:30 UTC.
- **Direct** : Actions > Direct > Run workflow, connecté à GitHub. Ajoute le relevé à la page publiée en 2 à 4 min ; le lien est dans le résumé. Seules les personnes ayant les droits d'écriture peuvent le lancer.

- **Statistiques** : à lancer une fois (Actions > Statistiques > Run workflow) pour remplir l'année passée. Lit une archive par jour, n'en garde qu'un résumé d'environ 0,5 Mo dans la release « stats », et reprend là où il s'est arrêté si on le relance. La mise à jour quotidienne ajoute ensuite chaque nouveau jour.

- **Plans** : Actions > Plans > Run workflow, avec des codes OACI. Télécharge les plans d'aéroport d'OpenStreetMap (© contributeurs OpenStreetMap, ODbL) dans la release « plans » ; la mise à jour suivante les ajoute à la carte.

## Quota du direct

Jusqu'à 52 requêtes adsb.lol par relevé. Une [clé gratuite](https://www.adsb.lol/request), à mettre dans la variable (ou le secret GitHub) `ADSBLOL_KEY`, autorise 20 requêtes par 30 s, 120 par minute, 300 par heure et 1 000 par jour, soit 5 relevés par heure et 18 par jour. Des refus répétés peuvent la faire révoquer : les requêtes sont espacées pour rester sous ces limites, d'où 1 à 2 min par relevé. Le serveur ne relève un même terrain qu'une fois toutes les 2 minutes.

## Sources

| Besoin | Source | Coût, licence |
|---|---|---|
| Historique | [archives quotidiennes adsb.lol](https://github.com/adsblol/globe_history_2026) | gratuit, ODbL 1.0 |
| Direct | [API adsb.lol](https://api.adsb.lol/docs) | gratuit avec quota, ODbL 1.0 |
| METAR, TAF | [Aviation Weather Center](https://aviationweather.gov/data/api/) (NOAA) | gratuit, sans clé, un mois environ |
| Pistes | [OurAirports](https://ourairports.com/data/) | gratuit, domaine public |
| Radar, archives Europe | [EUMETNET OPERA](https://eumetnet.github.io/openradardata-documentation/) | gratuit, CC BY 4.0 |
| Radar, archives États-Unis | [NEXRAD, Iowa State University](https://mesonet.agron.iastate.edu/docs/nexrad_mosaic/) | gratuit |
| Éclairs, Amériques | [GOES-19 GLM](https://registry.opendata.aws/noaa-goes/) (NOAA), toutes les 20 s | gratuit |
| Pluie, archives ailleurs | [NASA IMERG](https://gpm.nasa.gov/data/imerg) via GIBS, satellite, 10 km, 30 min | gratuit |
| Radar, direct | [RainViewer](https://www.rainviewer.com/api.html), radars au sol, 2 h | gratuit, usage personnel, mention obligatoire |
| Fuseaux horaires | [OpenFlights](https://openflights.org/data) | gratuit, ODbL |
| Fond de carte | [Natural Earth](https://www.naturalearthdata.com) 1:10M, intégré | gratuit, domaine public |
| Compagnies, lignes habituelles | [Virtual Radar Server](https://github.com/vradarserver/standing-data) | gratuit |

## Données manquantes

| Manque | Ce qui se passe |
|---|---|
| Archive de vols absente ou bien plus petite que sa copie | l'autre copie d'adsb.lol est utilisée |
| Aucune copie publiée | journée signalée sur la page, nouvel essai au passage suivant |
| Terrain sous 60 % de ses arrivées habituelles | signalé sur la page, sans correction possible |
| Trou de l'archive radar | satellite à la place, radar redemandé à chaque passage (au plus toutes les 12 h) pendant 5 jours |
| METAR ou TAF en panne | « Non disponible », nouvel essai au passage suivant ; pas d'autre source |
| Direct sans relevé, en panne ou quota atteint | dernier jour d'archive affiché |

## Méthode et limites

- **Piste** : alignement de la finale et du roulage sur l'axe réel. « Probable » si la trajectoire s'arrête au-dessus de 600 ft.
- **Attente** : au moins 340° de virage cumulé dans le même sens en moins de 13 min, avec retour près du point de départ, au-dessus de 2 500 ft sol. Durée à une ou deux minutes près. Une orbite isolée demandée par le contrôle compte comme un tour.
- **Déroutement** : l'ADS-B ne transmet pas le plan de vol. La destination prévue est celle du même indicatif, au même départ, sur au moins 3 autres vols dont 75 % vers le même terrain. « Confirmé » si l'avion rejoint ce terrain dans les 12 h. Sinon, il faut un retour au départ, ou un détour passé à moins de 150 NM du but. Les vols peu fréquents, les indicatifs variables et le direct échappent à cette détection.
- **Cumul sur 30 min** : minutes d'attente de tous les avions réunis. Résorbé : retombé sous 10 % du pic.
- **Radar** : ce n'est pas un radar de bord, ne pas s'en servir pour l'évitement. Réflectivité maximale, cases de 3,6 NM, une image toutes les 20 min. Le satellite prend le relais quand l'archive radar a un trou. IMERG arrive avec environ 5 h de retard ; seuils radar convertis approximativement en mm/h.
- **Couverture** : les récepteurs bénévoles voient mal le Maghreb, l'Afrique, une partie du Moyen-Orient et de l'Asie. Les vols Air France disparus avant l'arrivée sont signalés, d'après la ligne habituelle de l'indicatif, parfois périmée : leur nombre est indicatif.
- **Direct** : les atterrissages sont un échantillon, les avions garés transpondeur coupé manquent. La destination d'un avion en attente n'est pas connue.
- **TAF** : relevés toutes les 2 h ; un amendement remplacé entre deux relevés peut manquer.
- **Compagnie** : d'après le préfixe de l'indicatif. British Airways apparaît ainsi sous BAW et SHT.
- **Fond de carte** schématique, impropre à la navigation.

## Direct actualisé à l'ouverture

Avec le petit serveur du dossier `relais/`, la page actualise elle-même le direct si le dernier relevé a plus de 5 minutes. Installation : [relais/README.md](relais/README.md).
