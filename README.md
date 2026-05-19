# BotIA — Assistant éducatif Telegram

BotIA est un bot Telegram conçu pour aider les élèves à comprendre des exercices (mathématiques et autres) en offrant des explications, des pistes de réflexion et des conseils pas-à-pas — sans fournir la solution complète.

Principales fonctionnalités

- Réponses en texte guidant la réflexion
- Analyse d'images d'exercices (OCR / vision) et retour explicatif
- Conçu pour le tutorat et l'accompagnement pédagogique

Prérequis

- Python 3.10+ (un environnement virtuel est recommandé)
- Un token Telegram
- Une clé API NVIDIA ou OpenAI

Installation rapide

```bash
python -m venv .venv
.venv\Scripts\Activate.ps1   # PowerShell
pip install -r requirements.txt
```

Configuration

Créez un fichier `.env` (ne pas le committer) contenant au minimum :

- `TELEGRAM_BOT_TOKEN` — token du bot Telegram
- `NVIDIA_API_KEY` ou `OPENAI_API_KEY` — clé pour l'API de génération

Exécution locale

```bash
python bot_maths.py
```

Déploiement

Le projet contient un `Procfile` adapté à Railway :

- Démarrage : `python bot_maths.py`

Sécurité et bonnes pratiques

- Ne jamais mettre `.env` dans le dépôt public. Le fichier est listé dans `.gitignore`.
- Si vous avez accidentellement poussé des clés, révoquez-les et purgez l'historique Git (ex: `git filter-repo` ou `git rm --cached` + réécriture d'historique).
- Évitez d'inscrire des clés en dur dans le code ; utilisez des variables d'environnement.

Fichiers importants

- `bot_maths.py` : code principal du bot
- `requirements.txt` : dépendances Python
- `Procfile` : commande de démarrage pour Railway
- `.gitignore` : règles d'ignore (inclut `.env`)

Contribuer

Les contributions sont bienvenues : ouvrez une issue ou une pull request pour proposer des améliorations.

Licence

Indiquez ici la licence si nécessaire.
