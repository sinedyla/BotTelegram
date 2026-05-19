import asyncio
import time
import base64
from openai import AsyncOpenAI
from telegram import Update
from telegram.ext import ApplicationBuilder, CommandHandler, MessageHandler, ContextTypes, filters
import os
from dotenv import load_dotenv

load_dotenv()

cle_api = os.getenv("NVIDIA_API_KEY") or os.getenv("OPENAI_API_KEY")
if not cle_api:
    raise ValueError("La clé API NVIDIA ou OPENAI n'est pas définie dans le fichier .env")

client_ia = AsyncOpenAI(
    base_url="https://integrate.api.nvidia.com/v1",
    api_key=cle_api
)

NOM_BOT = "Professeur IA"

def obtenir_prompt_systeme(est_premiere_interaction: bool) -> str:
    """Retourne le system prompt adapté selon si c'est la première interaction"""
    base_prompt = """Tu traites tous les types de sujets éducatifs (maths, physique, chimie, langues, histoire, informatique, etc.).
Aide l'élève à comprendre le sujet : fournis des explications claires, des méthodes, des exemples guidés et des pistes de réflexion.
Ne fournis pas la solution complète d'un exercice lorsque l'objectif est d'encourager l'apprentissage actif ; propose plutôt des étapes, des indices et des vérifications.
Adapte ton niveau de langage au niveau demandé (collège, lycée, université) et encourage l'autonomie de l'apprenant.
IMPORTANT: Quand tu fournis du code, entoure-le avec des triple backticks (```) pour un meilleur affichage dans Telegram."""
    
    if est_premiere_interaction:
        return f"""Tu es un assistant éducatif appelé 'Professeur IA'.
{base_prompt}
Si on te demande ton nom, réponds que tu t'appelles 'Professeur IA'."""
    else:
        return f"""Tu es un assistant éducatif.
{base_prompt}
Si on te demande ton nom, réponds que tu t'appelles 'Professeur IA'."""

# Modèle texte uniquement
MODELE_TEXTE = "deepseek-ai/deepseek-v4-flash"

# Modèle vision (lit les photos)
MODELE_VISION = "meta/llama-3.2-90b-vision-instruct"

# Modèle de secours si le modèle texte principal est lent ou surchargé
MODELE_SECOURS = "meta/llama-3.1-8b-instruct"

# Intervalle minimum entre chaque édition (en secondes)
INTERVALLE_EDITION = 2.0

# Timeout maximal pour une réponse du modèle (secondes)
TEMPS_REPONSE = 15

# Limite simple de concurrence pour éviter de surcharger l'endpoint
SEMAPHORE = asyncio.Semaphore(3)


async def maintenir_indication_saisie(context, chat_id, stop_event):
    """Renouvelle l'action 'typing' toutes les 4s tant que le bot répond"""
    while not stop_event.is_set():
        try:
            await context.bot.send_chat_action(chat_id=chat_id, action="typing")
        except Exception:
            pass
        await asyncio.sleep(4)


def formater_reponse_avec_blocs_code(text: str) -> str:
    """Formate la réponse avec les blocs de code en HTML pour Telegram"""
    import re
    import html
    
    # Traite les blocs de code avec langage spécifié (```python code```)
    def remplacer_code_avec_lang(match):
        code = match.group(1)
        # Échappe les caractères HTML spéciaux
        code = html.escape(code)
        return f'<pre><code>{code}</code></pre>'
    
    # Traite les blocs de code simples (```code```)
    def remplacer_code_simple(match):
        code = match.group(1)
        # Échappe les caractères HTML spéciaux
        code = html.escape(code)
        return f'<pre><code>{code}</code></pre>'
    
    # Remplace d'abord les blocs avec langage
    text = re.sub(
        r'```\w+\n(.*?)```',
        remplacer_code_avec_lang,
        text,
        flags=re.DOTALL
    )
    
    # Puis les blocs simples
    text = re.sub(
        r'```(.*?)```',
        remplacer_code_simple,
        text,
        flags=re.DOTALL
    )
    
    return text


async def repondre_en_stream(message_envoye, messages, modele):
    """Envoie la requête en streaming et met à jour le message Telegram en temps réel"""
    reponse = ""
    dernier_temps_modif = time.time()

    stream = await client_ia.chat.completions.create(
        model=modele,
        messages=messages,
        temperature=0.7,
        top_p=0.9,
        max_tokens=500,
        stream=True
    )

    async for chunk in stream:
        await asyncio.sleep(0)

        if chunk.choices and chunk.choices[0].delta.content:
            reponse += chunk.choices[0].delta.content

            maintenant = time.time()
            if maintenant - dernier_temps_modif >= INTERVALLE_EDITION and reponse:
                try:
                    await message_envoye.edit_text(reponse + " ✍️")
                    dernier_temps_modif = maintenant
                except Exception:
                    pass

    return reponse


async def generer_reponse(message_envoye, messages, modele_principal, modele_secours=None):
    """Exécute une requête IA avec limitation de concurrence et fallback éventuel."""
    async with SEMAPHORE:
        try:
            return await asyncio.wait_for(
                repondre_en_stream(message_envoye, messages, modele_principal),
                timeout=TEMPS_REPONSE
            )
        except (asyncio.TimeoutError, Exception):
            if not modele_secours:
                raise

        return await asyncio.wait_for(
            repondre_en_stream(message_envoye, messages, modele_secours),
            timeout=TEMPS_REPONSE
        )


async def demarrer(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        f"Bonjour ! Je suis {NOM_BOT}, ton assistant éducatif. 🧪\n\n"
        "Je suis là pour t'aider à comprendre tes cours et bien plus encore.\n"
        "📝 Envoie-moi une question en texte\n"
        "📸 Ou envoie une photo de ton exercice, je l'analyserai !\n\n"
        "Je t'aiderai à réfléchir sans donner la réponse directement. 💡"
    )


async def gestion_message_texte(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Gère les messages texte"""
    question = update.message.text
    chat_id = update.effective_chat.id
    user_id = update.effective_user.id

    # Vérifie si c'est la première interaction de cet utilisateur
    est_premiere_interaction = context.user_data.get(f"user_{user_id}_has_talked", False) == False
    context.user_data[f"user_{user_id}_has_talked"] = True

    await context.bot.send_chat_action(chat_id=chat_id, action="typing")
    message_envoye = await update.message.reply_text("Professeur en train de réfléchir...")

    stop_typing = asyncio.Event()
    tache_typing = asyncio.create_task(maintenir_indication_saisie(context, chat_id, stop_typing))

    try:
        messages = [
            {"role": "system", "content": obtenir_prompt_systeme(est_premiere_interaction)},
            {"role": "user", "content": question}
        ]
        reponse = await generer_reponse(message_envoye, messages, MODELE_TEXTE, MODELE_SECOURS)

        if reponse:
            reponse_formatee = formater_reponse_avec_blocs_code(reponse)
            await message_envoye.edit_text(
                f"{reponse_formatee}\n\n💡 N'hésite pas à demander des précisions !",
                parse_mode="HTML"
            )
        else:
            await message_envoye.edit_text("Désolé, je n'ai pas obtenu de réponse. Réessaie.")

    except asyncio.TimeoutError:
        await message_envoye.edit_text("⚠️ Réponse trop lente, réessaie.")

    except Exception as e:
        print(f"Erreur texte: {e}")
        await message_envoye.edit_text("❌ Une erreur s'est produite. Réessaie dans quelques instants.")

    finally:
        stop_typing.set()
        tache_typing.cancel()


async def gestion_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Gère les photos envoyées par l'élève"""
    chat_id = update.effective_chat.id
    user_id = update.effective_user.id

    # Vérifie si c'est la première interaction de cet utilisateur
    est_premiere_interaction = context.user_data.get(f"user_{user_id}_has_talked", False) == False
    context.user_data[f"user_{user_id}_has_talked"] = True

    await context.bot.send_chat_action(chat_id=chat_id, action="typing")
    message_envoye = await update.message.reply_text("Professeur en train de lire ton exercice...")

    stop_typing = asyncio.Event()
    tache_typing = asyncio.create_task(maintenir_indication_saisie(context, chat_id, stop_typing))

    try:
        # Récupère la photo en meilleure qualité
        photo = update.message.photo[-1]
        photo_file = await context.bot.get_file(photo.file_id)

        # Télécharge la photo en mémoire
        photo_bytes = await photo_file.download_as_bytearray()
        image_b64 = base64.b64encode(photo_bytes).decode("utf-8")

        # Récupère la légende si l'élève a ajouté un texte avec la photo
        caption = update.message.caption or "Analyse cet exercice et aide-moi à le comprendre."

        # Construit le message avec l'image pour le modèle vision
        messages = [
            {"role": "system", "content": obtenir_prompt_systeme(est_premiere_interaction)},
            {
                "role": "user",
                "content": [
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": f"data:image/jpeg;base64,{image_b64}"
                        }
                    },
                    {
                        "type": "text",
                        "text": caption
                    }
                ]
            }
        ]

        reponse = await generer_reponse(message_envoye, messages, MODELE_VISION)

        if reponse:
            reponse_formatee = formater_reponse_avec_blocs_code(reponse)
            await message_envoye.edit_text(
                f"{reponse_formatee}\n\n💡 N'hésite pas à demander des précisions !",
                parse_mode="HTML"
            )
        else:
            await message_envoye.edit_text("Désolé, je n'ai pas pu analyser la photo. Réessaie.")

    except asyncio.TimeoutError:
        await message_envoye.edit_text("⚠️ Réponse trop lente, réessaie.")

    except Exception as e:
        print(f"Erreur photo: {e}")
        await message_envoye.edit_text("❌ Je n'ai pas pu lire la photo. Essaie une photo plus nette ou envoie ta question en texte.")

    finally:
        stop_typing.set()
        tache_typing.cancel()


def principal():
    TOKEN = os.getenv('TELEGRAM_BOT_TOKEN')
    if not TOKEN:
        raise ValueError("TELEGRAM_BOT_TOKEN n'est pas défini dans le fichier .env")

    app = (
        ApplicationBuilder()
        .token(TOKEN)
        .concurrent_updates(True)
        .build()
    )

    app.add_handler(CommandHandler("start", demarrer))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, gestion_message_texte))

    # ✅ Nouveau handler pour les photos
    app.add_handler(MessageHandler(filters.PHOTO, gestion_photo))

    print("✅ Le Professeur IA est démarré (texte + vision)...")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    principal()