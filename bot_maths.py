import asyncio
import time
import base64
from openai import AsyncOpenAI
from telegram import Update
from telegram.ext import ApplicationBuilder, CommandHandler, MessageHandler, ContextTypes, filters
import os
from dotenv import load_dotenv

load_dotenv()

api_key = os.getenv("NVIDIA_API_KEY") or os.getenv("OPENAI_API_KEY")
if not api_key:
    raise ValueError("La clé API NVIDIA ou OPENAI n'est pas définie dans le fichier .env")

client = AsyncOpenAI(
    base_url="https://integrate.api.nvidia.com/v1",
    api_key=api_key
)

BOT_NAME = "Professeur IA"

SYSTEM_PROMPT = """Tu es un assistant éducatif appelé 'Professeur IA'.
Tu traites tous les types de sujets éducatifs (maths, physique, chimie, langues, histoire, informatique, etc.).
Si on te demande ton nom, réponds que tu t'appelles 'Professeur IA'.
Aide l'élève à comprendre le sujet : fournis des explications claires, des méthodes, des exemples guidés et des pistes de réflexion.
Ne fournis pas la solution complète d'un exercice lorsque l'objectif est d'encourager l'apprentissage actif ; propose plutôt des étapes, des indices et des vérifications.
Adapte ton niveau de langage au niveau demandé (collège, lycée, université) et encourage l'autonomie de l'apprenant."""

# Modèle texte uniquement
TEXT_MODEL = "deepseek-ai/deepseek-v4-flash"

# Modèle vision (lit les photos)
VISION_MODEL = "meta/llama-3.2-90b-vision-instruct"

# Fallback léger si le modèle texte principal est lent ou surchargé
FALLBACK_MODEL = "meta/llama-3.1-8b-instruct"

# Intervalle minimum entre chaque edit (en secondes)
EDIT_INTERVAL = 2.0

# Timeout maximal pour une réponse du modèle
RESPONSE_TIMEOUT = 15

# Limite simple de concurrence pour éviter de surcharger l'endpoint
SEMAPHORE = asyncio.Semaphore(3)


async def keep_typing(context, chat_id, stop_event):
    """Renouvelle l'action 'typing' toutes les 4s tant que le bot répond"""
    while not stop_event.is_set():
        try:
            await context.bot.send_chat_action(chat_id=chat_id, action="typing")
        except Exception:
            pass
        await asyncio.sleep(4)


async def stream_response(sent, messages, model):
    """Envoie la requête en streaming et met à jour le message Telegram en temps réel"""
    response = ""
    last_edit_time = time.time()

    stream = await client.chat.completions.create(
        model=model,
        messages=messages,
        temperature=0.7,
        top_p=0.9,
        max_tokens=500,
        stream=True
    )

    async for chunk in stream:
        await asyncio.sleep(0)

        if chunk.choices and chunk.choices[0].delta.content:
            response += chunk.choices[0].delta.content

            now = time.time()
            if now - last_edit_time >= EDIT_INTERVAL and response:
                try:
                    await sent.edit_text(response + " ✍️")
                    last_edit_time = now
                except Exception:
                    pass

    return response


async def generate_response(sent, messages, primary_model, fallback_model=None):
    """Exécute une requête IA avec limitation de concurrence et fallback éventuel."""
    async with SEMAPHORE:
        try:
            return await asyncio.wait_for(
                stream_response(sent, messages, primary_model),
                timeout=RESPONSE_TIMEOUT
            )
        except (asyncio.TimeoutError, Exception):
            if not fallback_model:
                raise

        return await asyncio.wait_for(
            stream_response(sent, messages, fallback_model),
            timeout=RESPONSE_TIMEOUT
        )


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        f"Bonjour ! Je suis {BOT_NAME}, ton assistant éducatif. 🧪\n\n"
        "Je suis là pour t'aider à comprendre tes cours et bien plus encore.\n"
        "📝 Envoie-moi une question en texte\n"
        "📸 Ou envoie une photo de ton exercice, je l'analyserai !\n\n"
        "Je t'aiderai à réfléchir sans donner la réponse directement. 💡"
    )


async def help_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Gère les messages texte"""
    question = update.message.text
    chat_id = update.effective_chat.id

    await context.bot.send_chat_action(chat_id=chat_id, action="typing")
    sent = await update.message.reply_text("🔬 Le Scientifique réfléchit...")

    stop_typing = asyncio.Event()
    typing_task = asyncio.create_task(keep_typing(context, chat_id, stop_typing))

    try:
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": question}
        ]
        response = await generate_response(sent, messages, TEXT_MODEL, FALLBACK_MODEL)

        if response:
            await sent.edit_text(f"{response}\n\n💡 N'hésite pas à demander des précisions !")
        else:
            await sent.edit_text("Désolé, je n'ai pas obtenu de réponse. Réessaie.")

    except asyncio.TimeoutError:
        await sent.edit_text("⚠️ Réponse trop lente, réessaie.")

    except Exception as e:
        print(f"Erreur texte: {e}")
        await sent.edit_text("❌ Une erreur s'est produite. Réessaie dans quelques instants.")

    finally:
        stop_typing.set()
        typing_task.cancel()


async def handle_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Gère les photos envoyées par l'élève"""
    chat_id = update.effective_chat.id

    await context.bot.send_chat_action(chat_id=chat_id, action="typing")
    sent = await update.message.reply_text("📸 Je lis ton exercice...")

    stop_typing = asyncio.Event()
    typing_task = asyncio.create_task(keep_typing(context, chat_id, stop_typing))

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
            {"role": "system", "content": SYSTEM_PROMPT},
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

        response = await generate_response(sent, messages, VISION_MODEL)

        if response:
            await sent.edit_text(f"{response}\n\n💡 N'hésite pas à demander des précisions !")
        else:
            await sent.edit_text("Désolé, je n'ai pas pu analyser la photo. Réessaie.")

    except asyncio.TimeoutError:
        await sent.edit_text("⚠️ Réponse trop lente, réessaie.")

    except Exception as e:
        print(f"Erreur photo: {e}")
        await sent.edit_text("❌ Je n'ai pas pu lire la photo. Essaie une photo plus nette ou envoie ta question en texte.")

    finally:
        stop_typing.set()
        typing_task.cancel()


def main():
    TOKEN = os.getenv('TELEGRAM_BOT_TOKEN')
    if not TOKEN:
        raise ValueError("TELEGRAM_BOT_TOKEN n'est pas défini dans le fichier .env")

    app = (
        ApplicationBuilder()
        .token(TOKEN)
        .concurrent_updates(True)
        .build()
    )

    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, help_message))

    # ✅ Nouveau handler pour les photos
    app.add_handler(MessageHandler(filters.PHOTO, handle_photo))

    print("✅ Le Scientifique est démarré (texte + vision)...")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()