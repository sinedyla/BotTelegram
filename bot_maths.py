import asyncio
import time
import base64
import html as html_module
import re
from openai import AsyncOpenAI
from telegram import Update
from telegram.ext import ApplicationBuilder, CommandHandler, MessageHandler, ContextTypes, filters
import os
from dotenv import load_dotenv

load_dotenv()

# ─── Configuration API ────────────────────────────────────────────────────────

cle_api = os.getenv("NVIDIA_API_KEY") or os.getenv("OPENAI_API_KEY")
if not cle_api:
    raise ValueError("La clé API NVIDIA ou OPENAI n'est pas définie dans le fichier .env")

client_ia = AsyncOpenAI(
    base_url="https://integrate.api.nvidia.com/v1",
    api_key=cle_api
)

# ─── Constantes ───────────────────────────────────────────────────────────────

NOM_BOT = "Professeur IA"

# FIX BUG 1 : deepseek-v4-flash n'existe pas sur NVIDIA NIM
MODELE_TEXTE  = "deepseek-ai/deepseek-r1"
MODELE_VISION = "meta/llama-3.2-90b-vision-instruct"
MODELE_SECOURS = "meta/llama-3.1-8b-instruct"

# FIX AMÉLIO 3 : timeouts séparés texte / vision
TEMPS_REPONSE_TEXTE  = 20
TEMPS_REPONSE_VISION = 35

# Intervalle minimum entre chaque édition pendant le stream (secondes)
INTERVALLE_EDITION = 2.0

# Limite de concurrence pour ne pas surcharger l'endpoint
SEMAPHORE = asyncio.Semaphore(3)

# Nombre maximum de tours conservés dans l'historique (user + assistant)
MAX_HISTORIQUE = 10

# ─── Prompt système ───────────────────────────────────────────────────────────

PROMPT_SYSTEME = f"""Tu es {NOM_BOT}, un assistant éducatif intelligent et bienveillant.

Tu traites tous les types de sujets éducatifs : mathématiques, physique, chimie, \
informatique, langues, histoire, SVT, etc.

Tes règles :
- Aide l'élève à COMPRENDRE, ne donne pas la solution directe ; guide avec des étapes, \
des indices et des vérifications.
- Adapte ton niveau de langage au niveau détecté (collège, lycée, université).
- Encourage l'autonomie et la réflexion active.
- Si on te demande ton nom, réponds que tu t'appelles "{NOM_BOT}".
- Pour le code, entoure-le avec des triple backticks (``` ```) pour un meilleur affichage."""

# ─── Formatage HTML pour Telegram ─────────────────────────────────────────────

def formater_reponse(text: str) -> str:
    """
    Convertit le Markdown courant en HTML compatible Telegram.
    Ordre important : traiter les blocs de code EN PREMIER pour ne pas
    altérer leur contenu lors des remplacements suivants.
    """
    parties = []
    dernier_index = 0

    # FIX BUG 4 / AMÉLIO 2 : extraire les blocs de code avant tout autre traitement
    for match in re.finditer(r'```(?:\w+\n)?(.*?)```', text, flags=re.DOTALL):
        # Partie texte avant ce bloc
        texte_avant = text[dernier_index:match.start()]
        parties.append(("texte", texte_avant))
        # Bloc de code
        parties.append(("code", match.group(1)))
        dernier_index = match.end()

    # Texte restant après le dernier bloc
    parties.append(("texte", text[dernier_index:]))

    # Reconstruction
    resultat = []
    for type_partie, contenu in parties:
        if type_partie == "code":
            # FIX BUG 2 : échapper le HTML à l'intérieur des blocs code
            resultat.append(f"<pre><code>{html_module.escape(contenu)}</code></pre>")
        else:
            # FIX BUG 2 : échapper d'abord tout le HTML brut
            contenu = html_module.escape(contenu)

            # FIX AMÉLIO 2 : convertir le Markdown résiduel en HTML Telegram
            # Gras : **texte** ou __texte__
            contenu = re.sub(r'\*\*(.*?)\*\*', r'<b>\1</b>', contenu)
            contenu = re.sub(r'__(.*?)__', r'<b>\1</b>', contenu)
            # Italique : *texte* ou _texte_
            contenu = re.sub(r'\*([^*\n]+?)\*', r'<i>\1</i>', contenu)
            contenu = re.sub(r'_([^_\n]+?)_', r'<i>\1</i>', contenu)
            # Code inline : `texte`
            contenu = re.sub(r'`([^`]+)`', lambda m: f"<code>{html_module.escape(m.group(1))}</code>", contenu)

            resultat.append(contenu)

    return "".join(resultat)

# ─── Indicateur de frappe persistant ──────────────────────────────────────────

async def maintenir_indication_saisie(context, chat_id, stop_event):
    """Renouvelle l'action 'typing' toutes les 4s tant que le bot répond."""
    while not stop_event.is_set():
        try:
            await context.bot.send_chat_action(chat_id=chat_id, action="typing")
        except Exception:
            pass
        await asyncio.sleep(4)

# ─── Streaming ────────────────────────────────────────────────────────────────

async def repondre_en_stream(message_envoye, messages, modele):
    """
    Envoie la requête en streaming et met à jour le message Telegram en temps réel.
    Les éditions intermédiaires restent en texte brut (sans parse_mode) pour éviter
    des erreurs HTML sur des balises incomplètes.
    """
    reponse = ""
    dernier_temps_modif = time.time()

    stream = await client_ia.chat.completions.create(
        model=modele,
        messages=messages,
        temperature=0.7,
        top_p=0.9,
        # FIX LOGIQUE 4 : 500 tokens était trop court pour des corrections détaillées
        max_tokens=1200,
        stream=True
    )

    async for chunk in stream:
        await asyncio.sleep(0)
        if chunk.choices and chunk.choices[0].delta.content:
            reponse += chunk.choices[0].delta.content

            maintenant = time.time()
            if maintenant - dernier_temps_modif >= INTERVALLE_EDITION and reponse:
                try:
                    # FIX BUG 3 : pas de parse_mode HTML ici — le texte est encore brut
                    # (les balises de code peuvent être incomplètes en plein stream)
                    await message_envoye.edit_text(reponse + " ✍️")
                    dernier_temps_modif = maintenant
                except Exception:
                    pass

    return reponse

# ─── Génération avec fallback ─────────────────────────────────────────────────

async def generer_reponse(message_envoye, messages, modele_principal,
                          modele_secours=None, timeout=TEMPS_REPONSE_TEXTE):
    """
    Exécute une requête IA avec limitation de concurrence et fallback éventuel.
    FIX LOGIQUE 5 : exceptions séparées pour un meilleur debug.
    """
    async with SEMAPHORE:
        try:
            return await asyncio.wait_for(
                repondre_en_stream(message_envoye, messages, modele_principal),
                timeout=timeout
            )
        except asyncio.TimeoutError:
            print(f"[Timeout] Modèle principal {modele_principal!r} trop lent.")
            if not modele_secours:
                raise
        except Exception as e:
            print(f"[Erreur modèle principal {modele_principal!r}] {e}")
            if not modele_secours:
                raise

        # Tentative avec le modèle de secours
        print(f"[Fallback] Tentative avec {modele_secours!r}...")
        return await asyncio.wait_for(
            repondre_en_stream(message_envoye, messages, modele_secours),
            timeout=timeout
        )

# ─── Gestion de l'historique ──────────────────────────────────────────────────

def construire_messages(historique: list, nouveau_contenu) -> list:
    """
    Construit la liste de messages à envoyer à l'API :
    system prompt + historique limité + nouveau message.
    FIX LOGIQUE 1 : mémoire conversationnelle par utilisateur.
    """
    return (
        [{"role": "system", "content": PROMPT_SYSTEME}]
        + historique[-MAX_HISTORIQUE:]
        + [{"role": "user", "content": nouveau_contenu}]
    )

def enregistrer_echange(context, question, reponse):
    """Ajoute un tour (user + assistant) à l'historique de l'utilisateur."""
    historique = context.user_data.setdefault("historique", [])
    historique.append({"role": "user", "content": question})
    historique.append({"role": "assistant", "content": reponse})

# ─── Commandes ────────────────────────────────────────────────────────────────

async def demarrer(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        f"Bonjour ! Je suis {NOM_BOT}, ton assistant éducatif. 🧪\n\n"
        "Je suis là pour t'aider à comprendre tes cours.\n\n"
        "📝 Envoie-moi une question en texte\n"
        "📸 Ou une photo de ton exercice, je l'analyserai !\n\n"
        "Je te guide sans donner la réponse directement. 💡\n\n"
        "Commandes disponibles :\n"
        "/aide — Afficher l'aide\n"
        "/reinitialiser — Effacer l'historique de conversation"
    )

# FIX AMÉLIO 1 : commande /aide
async def aide(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        f"🎓 <b>{NOM_BOT}</b> — Aide\n\n"
        "<b>Ce que je peux faire :</b>\n"
        "• Expliquer un concept (maths, physique, chimie, info…)\n"
        "• Analyser une photo d'exercice\n"
        "• Te guider pas à pas sans donner la réponse\n"
        "• Me souvenir du contexte de notre conversation\n\n"
        "<b>Commandes :</b>\n"
        "/start — Message de bienvenue\n"
        "/aide — Cette aide\n"
        "/reinitialiser — Repartir d'une conversation vierge\n\n"
        "💡 <i>Astuce : envoie une photo avec une légende pour préciser ta question.</i>",
        parse_mode="HTML"
    )

# FIX AMÉLIO 1 : commande /reinitialiser
async def reinitialiser(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    await update.message.reply_text(
        "✅ Historique effacé. On repart de zéro !"
    )

# ─── Handlers de messages ─────────────────────────────────────────────────────

async def gestion_message_texte(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Gère les messages texte."""
    question = update.message.text
    chat_id  = update.effective_chat.id

    await context.bot.send_chat_action(chat_id=chat_id, action="typing")
    message_envoye = await update.message.reply_text("Professeur en train de réfléchir...")

    stop_typing  = asyncio.Event()
    tache_typing = asyncio.create_task(
        maintenir_indication_saisie(context, chat_id, stop_typing)
    )

    try:
        # FIX LOGIQUE 1 : utilisation de l'historique
        historique = context.user_data.get("historique", [])
        messages   = construire_messages(historique, question)

        reponse = await generer_reponse(
            message_envoye, messages, MODELE_TEXTE, MODELE_SECOURS,
            timeout=TEMPS_REPONSE_TEXTE
        )

        if reponse:
            # FIX LOGIQUE 1 : enregistrement du tour dans l'historique
            enregistrer_echange(context, question, reponse)

            # FIX BUG 2/3 : formatage HTML uniquement sur le message final
            reponse_formatee = formater_reponse(reponse)
            await message_envoye.edit_text(
                f"{reponse_formatee}\n\n💡 N'hésite pas à demander des précisions !",
                parse_mode="HTML"
            )
        else:
            await message_envoye.edit_text(
                "Désolé, je n'ai pas obtenu de réponse. Réessaie."
            )

    except asyncio.TimeoutError:
        await message_envoye.edit_text(
            "⚠️ Les modèles sont surchargés, réessaie dans quelques instants."
        )
    except Exception as e:
        print(f"[Erreur texte] {e}")
        await message_envoye.edit_text(
            "❌ Une erreur s'est produite. Réessaie dans quelques instants."
        )
    finally:
        stop_typing.set()
        tache_typing.cancel()


async def gestion_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Gère les photos envoyées par l'élève."""
    chat_id = update.effective_chat.id

    await context.bot.send_chat_action(chat_id=chat_id, action="typing")
    message_envoye = await update.message.reply_text(
        "Professeur en train de lire ton exercice..."
    )

    stop_typing  = asyncio.Event()
    tache_typing = asyncio.create_task(
        maintenir_indication_saisie(context, chat_id, stop_typing)
    )

    try:
        # Récupère la photo en meilleure résolution disponible
        photo      = update.message.photo[-1]
        photo_file = await context.bot.get_file(photo.file_id)
        photo_bytes = await photo_file.download_as_bytearray()
        image_b64   = base64.b64encode(photo_bytes).decode("utf-8")

        caption = update.message.caption or "Analyse cet exercice et aide-moi à le comprendre."

        contenu_utilisateur = [
            {
                "type": "image_url",
                "image_url": {"url": f"data:image/jpeg;base64,{image_b64}"}
            },
            {"type": "text", "text": caption}
        ]

        # FIX LOGIQUE 1 : historique inclus même pour les photos
        historique = context.user_data.get("historique", [])
        messages   = construire_messages(historique, contenu_utilisateur)

        # FIX AMÉLIO 3 : timeout plus long pour le modèle vision
        reponse = await generer_reponse(
            message_envoye, messages, MODELE_VISION,
            timeout=TEMPS_REPONSE_VISION
        )

        if reponse:
            enregistrer_echange(context, caption, reponse)

            reponse_formatee = formater_reponse(reponse)
            await message_envoye.edit_text(
                f"{reponse_formatee}\n\n💡 N'hésite pas à demander des précisions !",
                parse_mode="HTML"
            )
        else:
            await message_envoye.edit_text(
                "Désolé, je n'ai pas pu analyser la photo. Réessaie."
            )

    except asyncio.TimeoutError:
        await message_envoye.edit_text(
            "⚠️ L'analyse d'image prend trop de temps. Réessaie ou envoie ta question en texte."
        )
    except Exception as e:
        print(f"[Erreur photo] {e}")
        await message_envoye.edit_text(
            "❌ Je n'ai pas pu lire la photo. Essaie une photo plus nette ou envoie ta question en texte."
        )
    finally:
        stop_typing.set()
        tache_typing.cancel()

# ─── Point d'entrée ───────────────────────────────────────────────────────────

def principal():
    TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
    if not TOKEN:
        raise ValueError("TELEGRAM_BOT_TOKEN n'est pas défini dans le fichier .env")

    app = (
        ApplicationBuilder()
        .token(TOKEN)
        .concurrent_updates(True)
        .build()
    )

    app.add_handler(CommandHandler("start", demarrer))
    app.add_handler(CommandHandler("aide", aide))
    app.add_handler(CommandHandler("reinitialiser", reinitialiser))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, gestion_message_texte))
    app.add_handler(MessageHandler(filters.PHOTO, gestion_photo))

    print(f"✅ {NOM_BOT} démarré (texte + vision + mémoire conversationnelle)...")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    principal()