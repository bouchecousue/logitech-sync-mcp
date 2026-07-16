# Logitech Sync MCP

[English](README.md) | [Français](README.fr.md)

[![CI](https://github.com/bouchecousue/logitech-sync-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/bouchecousue/logitech-sync-mcp/actions/workflows/ci.yml)
[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776AB.svg)](https://www.python.org/)
[![Licence : MIT](https://img.shields.io/badge/Licence-MIT-yellow.svg)](LICENSE)

<p align="center">
  <img src="docs/assets/logitech-sync-mcp-bouchecousue-hero.webp" alt="Le personnage BoucheCousue tient un câble sécurisé qui relie un assistant IA aux équipements de salle Logitech Sync" width="1200">
</p>

Serveur [Model Context Protocol](https://modelcontextprotocol.io/) strictement en lecture seule pour l’API Logitech Sync Cloud. Il transforme l’endpoint d’inventaire des lieux en neuf outils ciblés qu’un client IA peut utiliser pour examiner les salles, bureaux, équipements, statuts, données d’occupation, couvertures, mesures environnementales et informations réseau.

Le serveur est écrit en Python, géré avec [UV](https://docs.astral.sh/uv/) et se connecte à Logitech Sync par authentification TLS mutuelle (mTLS). Les certificats restent sur la machine locale et ne sont jamais acceptés comme arguments d’outil ni renvoyés dans les réponses MCP.

Cette intégration indépendante n’est ni affiliée à Logitech, ni approuvée par Logitech. Consultez
les [mentions](NOTICE.md).

> [!IMPORTANT]
> Cette intégration est strictement en lecture seule. Logitech Sync Cloud API 0.1.4 expose
> l’opération d’inventaire `GET /org/{orgId}/place` ; ce projet ne propose aucune opération de
> création, modification ou suppression. Les administrateurs autorisés peuvent obtenir la
> documentation de l’API depuis Sync Portal.

## Outils

| Outil | Usage |
|---|---|
| `logitech_sync_check_connection` | Valider la configuration, la connexion mTLS, la licence et l’accès à l’organisation avec une requête minimale. |
| `logitech_sync_list_places` | Lire une page native de salles ou bureaux avec projection et curseur explicites. |
| `logitech_sync_search_inventory` | Rechercher des lieux et équipements par nom, identifiant, numéro de série, version, contrat, IP, MAC ou hostname. |
| `logitech_sync_get_inventory_summary` | Synthétiser lieux, couvertures, types, modèles, versions, statuts et santé. |
| `logitech_sync_list_device_issues` | Trouver les équipements hors ligne, en warning, en erreur, anciens ou incomplets. |
| `logitech_sync_get_occupancy_report` | Rapporter l’occupation, la capacité connue, l’utilisation et les dépassements de capacité. |
| `logitech_sync_get_environment_report` | Lire et filtrer les mesures Spot et Rally Board disponibles sans inventer de seuil sanitaire. |
| `logitech_sync_get_coverage_report` | Auditer contrats, licences et garanties à une date donnée. |
| `logitech_sync_list_network_inventory` | Inventorier les adresses IP et MAC, hostnames et interfaces filaires ou Wi-Fi. |

Tous les outils déclarent `readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true` et `openWorldHint=true`.

## Prérequis

- [UV](https://docs.astral.sh/uv/)
- L’identifiant d’organisation affiché dans **Sync Portal → Settings → Sync Cloud API**
- Un certificat client PEM et sa clé privée correspondante
- Une licence Logitech Select, Essential ou Sync Plus compatible

## Démarrage rapide

```bash
git clone https://github.com/bouchecousue/logitech-sync-mcp.git
cd logitech-sync-mcp
cp .env.example .env
```

Placez les certificats aux chemins par défaut :

```text
client-certificate/certificate.pem
client-certificate/privateKey.pem
```

Renseignez `LOGITECH_SYNC_ORG_ID` dans `.env`, restreignez la clé privée, puis installez et lancez le serveur :

```bash
chmod 600 client-certificate/privateKey.pem
uv sync --all-groups --no-editable
uv run --no-editable python run_server.py
```

La dernière commande démarre un serveur MCP stdio et attend les messages du protocole sur l’entrée standard. Le guide [Getting Started](docs/GETTING_STARTED.md) couvre la configuration des certificats et du client, la validation et le dépannage.

## Configuration d’un client MCP

Exemple générique en transport stdio :

```json
{
  "mcpServers": {
    "logitech-sync": {
      "command": "uv",
      "args": [
        "--directory",
        "/chemin/vers/logitech-sync-mcp",
        "run",
        "--no-editable",
        "python",
        "/chemin/vers/logitech-sync-mcp/run_server.py"
      ]
    }
  }
}
```

Le serveur charge le fichier `.env` depuis le dossier du projet. Dans la mesure du possible, gardez les identifiants hors de la configuration du client MCP afin de ne pas les dupliquer.

## Configuration

| Variable | Défaut | Rôle |
|---|---|---|
| `LOGITECH_SYNC_ORG_ID` | aucun | Identifiant requis depuis Logitech Sync Portal. |
| `LOGITECH_SYNC_API_BASE_URL` | `https://api.sync.logitech.com/v1` | Serveur API documenté ; surcharge réservée à l’administration ou aux tests. |
| `LOGITECH_SYNC_CERT_FILE` | `client-certificate/certificate.pem` | Chemin du certificat client ; un chemin absolu est recommandé. |
| `LOGITECH_SYNC_KEY_FILE` | `client-certificate/privateKey.pem` | Chemin de la clé privée ; un chemin absolu est recommandé. |
| `LOGITECH_SYNC_CA_FILE` | bundle CA public | Bundle CA personnalisé optionnel. |
| `LOGITECH_SYNC_TIMEOUT_SECONDS` | `30` | Timeout global d’une tentative. |
| `LOGITECH_SYNC_CACHE_TTL_SECONDS` | `60` | Cache mémoire court pour limiter l’usage du quota. |
| `LOGITECH_SYNC_MAX_RETRIES` | `3` | Relances bornées sur `429/502/503/504` et les erreurs de transport. |
| `LOGITECH_SYNC_MIN_REQUEST_INTERVAL_SECONDS` | `1` | Intervalle minimal entre les tentatives réseau. |
| `LOGITECH_SYNC_TRUST_ENV` | `false` | Autoriser explicitement les proxies et CA de l’environnement HTTPX. |
| `LOGITECH_SYNC_FIXTURE_FILE` | aucun | Mode fixture hors ligne pour les tests et évaluations. |

L’identifiant d’organisation est une valeur distincte : le serveur ne tente jamais de le déduire du sujet du certificat X.509.

## Pagination, quotas et sorties

Selon la documentation Logitech fournie, l’API autorise 14 400 requêtes par jour, supporte un débit soutenu d’une requête par seconde et recommande un backoff exponentiel. Le client :

- sérialise les tentatives réseau avec un intervalle minimal d’une seconde ;
- respecte `Retry-After` sans relancer trop tôt ;
- applique un backoff exponentiel borné avec jitter ;
- met brièvement les pages en cache, borné à 256 pages ;
- détecte les boucles de curseur ;
- borne les workflows avec `page_size`, `max_pages` et `max_results` ;
- expose `nextResultOffset` lorsqu’une page locale agrégée en cache une autre ;
- maintient le texte et `structuredContent` dans un budget MCP combiné et signale explicitement toute troncature.

Les outils proposent un rendu texte `markdown` ou `json` et renvoient un `structuredContent` validé par schéma. L’omission de `projection` conserve la projection Logitech par défaut, tandis que `[]` ne demande que les identifiants de lieux. Les projections enfants d’un équipement incluent automatiquement leur projection parente requise.

## Modèle de sécurité

- `.env`, `client-certificate/`, les formats de clé privée, caches et fichiers d’outillage locaux sont exclus de Git.
- Sous POSIX, le démarrage échoue si la clé privée est lisible par le groupe ou les autres utilisateurs.
- La validation du certificat serveur reste active ; l’implémentation ne propose aucun chemin `verify=False`.
- Les redirections HTTP sont désactivées afin de ne pas présenter le certificat client à un autre hôte.
- Les données PEM ne sont jamais exposées dans les arguments ou résultats MCP.
- Les logs applicatifs n’utilisent jamais stdout, réservé au protocole stdio.
- Les chaînes de l’API sont traitées comme des données non fiables et échappées dans le rendu Markdown.
- L’URL API et les chemins des secrets sont une configuration administrateur, pas des entrées contrôlées par le modèle.

Avant de publier un fork ou d’ouvrir une pull request :

```bash
git status --short
git check-ignore -v .env client-certificate/privateKey.pem
```

Ne versionnez jamais un identifiant d’organisation, certificat, clé privée, réponse API capturée ou fixture issue de l’inventaire réel.

## Développement

```bash
uv sync --all-groups --no-editable
uv run --no-editable ruff check .
uv run --no-editable ruff format --check .
PYTHONPATH=src uv run --no-sync pytest --cov=logitech_sync_mcp
uv run --no-editable python -m compileall -q src
```

Le test live consomme du quota API et reste désactivé par défaut :

```bash
LOGITECH_SYNC_RUN_LIVE=1 uv run --no-editable pytest -m live tests/test_live.py
```

Le [jeu d’évaluation](evals/evaluation.xml) déterministe utilise la fixture synthétique versionnée, jamais un inventaire réel.

## Documentation

- [Getting Started](docs/GETTING_STARTED.md)
- [Architecture](docs/ARCHITECTURE.md)
- [README anglais](README.md)
- [Contribuer](CONTRIBUTING.md)
- [Politique de sécurité](SECURITY.md)
- [Changelog](CHANGELOG.md)
- [Mentions](NOTICE.md)

## Licence

Distribué sous [licence MIT](LICENSE).
