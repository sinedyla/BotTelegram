# BotIA

BotIA est un bot Telegram qui aide les eleves a comprendre leurs exercices de mathematiques et d'autres matieres.

Il peut repondre en texte et analyser une photo d'exercice pour guider la reflexion sans donner directement la solution.

## Fonctionnement

Le bot utilise :

- un token Telegram
- une cle API NVIDIA ou OpenAI
- un modele texte pour les questions
- un modele vision pour les photos

## Variables a configurer

Creer un fichier `.env` avec au moins :

- `TELEGRAM_BOT_TOKEN`
- `NVIDIA_API_KEY` ou `OPENAI_API_KEY`

## Lancer en local

```bash
python bot_maths.py
```

## Deploiement Railway

Le projet contient un `Procfile` avec la commande de demarrage du bot. Railway peut lancer le service avec `python bot_maths.py`.

## Important

Ne publie pas ton fichier `.env` sur GitHub. Il doit rester local et ignore par Git.
