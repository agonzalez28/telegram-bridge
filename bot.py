"""
Bot puente: recibe mensajes de Telegram y los reenvía al flow de Langflow,
luego devuelve la respuesta del agente al estudiante en Telegram.

INSTALACIÓN (una sola vez):
    pip install python-telegram-bot requests

CONFIGURACIÓN: se lee de variables de entorno (no pongas claves en el código).
    TELEGRAM_BOT_TOKEN   -> te lo dio @BotFather
    LANGFLOW_BASE_URL    -> https://langflow-production-ag.up.railway.app
    LANGFLOW_FLOW_ID     -> el ID del flow (Share -> API access)
    LANGFLOW_API_KEY     -> Settings -> Langflow API Keys

Para probar local, en la terminal (Windows PowerShell):
    $env:TELEGRAM_BOT_TOKEN="TU_TOKEN"
    $env:LANGFLOW_BASE_URL="https://langflow-production-ag.up.railway.app"
    $env:LANGFLOW_FLOW_ID="TU_FLOW_ID"
    $env:LANGFLOW_API_KEY="TU_API_KEY"
    python bot.py
"""

import asyncio
import logging
import os
import uuid

import requests
from telegram import Update
from telegram.ext import Application, CommandHandler, MessageHandler, filters, ContextTypes

# Configuración de variables de entorno
TELEGRAM_BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
LANGFLOW_BASE_URL = os.environ["LANGFLOW_BASE_URL"].rstrip("/")
LANGFLOW_FLOW_ID = os.environ["LANGFLOW_FLOW_ID"]
LANGFLOW_API_KEY = os.environ["LANGFLOW_API_KEY"]


logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
# Evita que httpx escriba el token de Telegram en los logs
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)

# Guarda el session_id de Langflow por cada chat_id de Telegram,
# para que cada estudiante mantenga su propia conversación (sesión) separada.
sessions: dict[int, str] = {}


def call_langflow(message: str, session_id: str) -> str:
    """Envía el mensaje al flow de Langflow y devuelve la respuesta de texto del agente."""
    url = f"{LANGFLOW_BASE_URL}/api/v1/run/{LANGFLOW_FLOW_ID}"
    headers = {
        "Content-Type": "application/json",
        "x-api-key": LANGFLOW_API_KEY,
    }
    payload = {
        "input_value": message,
        "output_type": "chat",
        "input_type": "chat",
        "session_id": session_id,
    }

    response = requests.post(url, json=payload, headers=headers, timeout=240)
    response.raise_for_status()
    data = response.json()

    # Navega la estructura de respuesta estándar de Langflow para sacar el texto final
    try:
        return data["outputs"][0]["outputs"][0]["results"]["message"]["text"]
    except (KeyError, IndexError, TypeError):
        logger.error("Estructura de respuesta inesperada: %s", data)
        return "Problema para generar la respuesta, podrias volver a intentarlo?"


async def keep_typing(bot, chat_id: int) -> None:
    """Telegram apaga el 'escribiendo...' a los ~5 s; lo renovamos mientras Langflow responde."""
    try:
        while True:
            await bot.send_chat_action(chat_id=chat_id, action="typing")
            await asyncio.sleep(4)
    except asyncio.CancelledError:
        pass


async def reply_long(update: Update, text: str) -> None:
    """Telegram limita cada mensaje a 4096 caracteres; si se pasa, lo partimos."""
    text = text or "(respuesta vacía)"
    for i in range(0, len(text), 4000):
        await update.message.reply_text(text[i:i + 4000])


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = update.effective_chat.id
    # session_id único por cada inicio → memoria vacía en Langflow, conversación 100% nueva
    sessions[chat_id] = f"telegram-{chat_id}-{uuid.uuid4().hex[:8]}"
    await update.message.reply_text(
        "¡Hola! Soy tu asistente de orientación vocacional. Escribime cualquier "
        "cosa para empezar con el test."
    )


async def reiniciar(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = update.effective_chat.id
    sessions[chat_id] = f"telegram-{chat_id}-{uuid.uuid4().hex[:8]}"
    await update.message.reply_text(
        "Listo, arrancamos de nuevo desde cero. Escribime algo para empezar el test."
    )


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = update.effective_chat.id
    user_message = update.message.text

    # Si el estudiante no mandó /start, igual le creamos una sesión nueva
    if chat_id not in sessions:
        sessions[chat_id] = f"telegram-{chat_id}-{uuid.uuid4().hex[:8]}"

    typing_task = asyncio.create_task(keep_typing(context.bot, chat_id))
    try:
        # to_thread: la llamada tarda ~100 s; así no bloquea a los demás estudiantes
        reply = await asyncio.to_thread(call_langflow, user_message, sessions[chat_id])
    except requests.exceptions.Timeout:
        logger.error("Timeout esperando a Langflow")
        reply = "Se demoró demasiado en responder."
    except requests.exceptions.RequestException as e:
        logger.error("Error llamando a Langflow: %s", e)
        reply = "Perdón, no pude conectarme con el servidor en este momento."
    finally:
        typing_task.cancel()

    await reply_long(update, reply)
    
async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Loguea cualquier error y avisa al estudiante en vez de quedar en silencio."""
    logger.error("Error procesando update", exc_info=context.error)
    if isinstance(update, Update) and update.effective_chat:
        try:
            await context.bot.send_message(
                update.effective_chat.id,
                "Hubo un problema de conexión con Telegram. ¿Podés repetir tu último mensaje?",
            )
        except Exception:
            pass

def main() -> None:
    # concurrent_updates: atiende a varios estudiantes a la vez
    app = (Application.builder().token(TELEGRAM_BOT_TOKEN).concurrent_updates(True).connect_timeout(30).read_timeout(30).write_timeout(30).pool_timeout(30).build())
    # app = Application.builder().token(TELEGRAM_BOT_TOKEN).concurrent_updates(True).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("reiniciar", reiniciar))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    app.add_error_handler(on_error)

    logger.info("Bot corriendo. Ctrl+C para detener.")
    app.run_polling()


if __name__ == "__main__":
    main()
