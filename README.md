# dbs-map-generator

Générateur de checklist PDF imprimable pour l'extension **Dragon Ball Super Card Game Masters BT30 — Three Glorious Fighters**.

Le script récupère la liste officielle des cartes sur le site Bandai, télécharge les miniatures correspondantes (avec cache disque) et produit un PDF A4 portrait listant chaque carte avec : case à cocher, miniature, numéro, nom et rareté.

## Aperçu

- Format : A4 portrait, 3 cartes par ligne × 9 lignes par page
- Source des données : `https://www.dbs-cardgame.com/europe-fr/cartes/` (catégorie BT30)
- Fallback navigateur headless via Playwright si la page est rendue en JavaScript
- Cache JSON des métadonnées + cache image sur disque dans `cache_bt30/`

## Installation

Python 3.10+ recommandé.

```bash
pip install -r requirements.txt

# Optionnel mais recommandé : Bandai sert la liste en JS,
# Playwright est utilisé comme fallback.
playwright install chromium
```

## Utilisation

```bash
python generate_checklist.py
```

Le PDF est écrit dans `checklist_BT30_three_glorious_fighters.pdf` à la racine.

### Options

| Option | Effet |
| --- | --- |
| `--force-refresh` | Ignore le cache JSON et re-scrape la page Bandai. |
| `--no-playwright` | Désactive le fallback navigateur headless (HTTP simple uniquement). |
| `--output CHEMIN` | Change le chemin du PDF de sortie. |

Exemples :

```bash
# Forcer une mise à jour complète des données.
python generate_checklist.py --force-refresh

# Choisir un autre nom de fichier.
python generate_checklist.py --output bt30.pdf
```

## Structure du projet

```
.
├── generate_checklist.py   # script principal
├── requirements.txt        # dépendances Python
└── cache_bt30/             # créé au premier run
    ├── cards.json          # métadonnées scrappées
    └── images/             # miniatures téléchargées
```

## Dépannage

- **Aucune carte détectée** : Bandai a probablement changé la structure HTML. Le script écrit alors `cache_bt30/debug_page.html` pour faciliter l'analyse.
- **Erreurs de téléchargement d'images** : le script garde les emplacements vides avec un placeholder « no image ». Relancer avec `--force-refresh` ne re-télécharge que les images manquantes (le cache image est conservé par hash d'URL).
- **`playwright` introuvable** : exécuter `pip install playwright && playwright install chromium`, ou utiliser `--no-playwright` si la page est servie en HTML statique.
