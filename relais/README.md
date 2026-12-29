# Relais du direct

Petit serveur Cloudflare Workers, gratuit, qui permet à la page d'actualiser le direct à son ouverture.
Il garde la clé adsb.lol hors de la page, espace les requêtes pour rester sous les limites de la clé et
mémorise le dernier relevé de chaque terrain. L'actualisation demande un code d'accès ; la lecture du dernier
relevé est publique.

## Installation, sans rien installer sur l'ordinateur

1. Dans Cloudflare : **Workers & Pages**, **Create**, **Import a repository**, puis choisir ce dépôt.
2. Nom du projet : `relais-prepa-vol`. Répertoire racine : `relais`. Commande de déploiement : `npx wrangler deploy`.
3. Une fois déployé : **Settings**, **Variables and Secrets**, ajouter deux éléments de type **Secret** :
   `ADSBLOL_KEY` (la clé adsb.lol) et `CODE` (un code d'accès long, au choix).
4. Copier l'adresse du relais, en `workers.dev`, dans `const RELAIS` de `prepavol/page.html`.

Si le projet Cloudflare existe déjà : **Settings**, **Build**, **Connect**, avec les mêmes réglages et sans « Preview
builds ». Le premier déploiement part au prochain envoi sur `main`.

Pour une autre adresse de page que celle de ce dépôt, modifier `ORIGINE` dans `wrangler.toml`.

## Second réseau

Les positions autour du terrain sont complétées par [adsb.fi](https://adsb.fi), gratuit pour un usage personnel non
commercial. Chaque avion est compté une fois, d'après son identifiant OACI. Les avions vus par adsb.fi seul
s'affichent, mais ne sont pas enregistrés dans le dernier relevé public. adsb.fi ne donne pas d'historique : les
atterrissages passés viennent toujours d'adsb.lol.

## Limites

Un relevé coûte jusqu'à 52 requêtes, soit 4 par heure et une quinzaine par jour. Le compteur ignore les relevés
lancés depuis GitHub avec la même clé : une marge de 15 % est laissée pour eux. Après un refus d'adsb.lol, rien
ne part avant la fin du délai demandé, doublé à chaque nouveau refus.
