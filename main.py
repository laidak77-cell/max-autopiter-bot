import os
import logging
import requests
from flask import Flask, request, jsonify

MAX_TOKEN = os.environ.get("MAX_TOKEN", "")
RENDER_EXTERNAL_URL = (os.environ.get("RENDER_EXTERNAL_URL") or "").rstrip("/")
MHBOT_URL = os.environ.get("MHBOT_URL", "https://motorhand.ru/wp-json/mhbot/v1/offers")
MHBOT_TOKEN = os.environ.get("MHBOT_TOKEN", "")

API_URL = "https://botapi.max.ru"

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("mhbot")

app = Flask(__name__)


def register_webhook():
    if not RENDER_EXTERNAL_URL:
        log.warning("RENDER_EXTERNAL_URL не задан - вебхук не зарегистрирован")
        return
    try:
        r = requests.post(
            API_URL + "/webhooks?access_token=" + MAX_TOKEN,
            json={"url": RENDER_EXTERNAL_URL + "/webhook"},
            timeout=15,
        )
        log.info("Webhook register: %s %s", r.status_code, r.text[:300])
    except Exception as e:
        log.error("Webhook register error: %s", e)


def get_offers(article):
    """Спрашивает цены у сайта motorhand.ru, сайт - у Автопитера."""
    headers = {"X-MH-Token": MHBOT_TOKEN} if MHBOT_TOKEN else {}
    try:
        r = requests.get(MHBOT_URL, params={"article": article}, headers=headers, timeout=25)
        if r.status_code != 200:
            log.error("MH API %s: %s", r.status_code, r.text[:300])
            return None
        data = r.json()
        if not data.get("ok"):
            log.error("MH API ответ без ok: %s", str(data)[:300])
            return None
        return data.get("offers") or []
    except Exception as e:
        log.error("MH API error: %s", e)
        return None


def format_offers(article, offers):
    if not offers:
        return "По артикулу " + article + " ничего не нашлось."
    lines = ["Нашёл предложения по " + article + ":"]
    for o in offers[:8]:
        brand = o.get("brand") or ""
        name = o.get("name") or "Запчасть"
        price = o.get("price")
        price_s = (str(price) + " руб.") if price is not None else "цена по запросу"
        days = o.get("days")
        stock = o.get("stock")
        extra = []
        if stock is not None:
            extra.append("наличие: " + str(stock))
        if days is not None:
            extra.append("срок: " + str(days))
        tail = (" (" + ", ".join(extra) + ")") if extra else ""
        lines.append("- [" + brand + "] " + name + " - " + price_s + tail)
    return "\n".join(lines)


def send_message(chat_id, text):
    try:
        r = requests.post(
            API_URL + "/messages?access_token=" + MAX_TOKEN,
            json={"chat_id": chat_id, "text": text},
            timeout=15,
        )
        log.info("Send: %s %s", r.status_code, r.text[:200])
    except Exception as e:
        log.error("Send error: %s", e)


@app.route("/webhook", methods=["POST"])
def webhook():
    try:
        data = request.get_json(force=True, silent=True) or {}
        msg = (data.get("message") or {})
        chat = (msg.get("chat") or {})
        chat_id = chat.get("id")
        text = (msg.get("text") or "").strip()
        if chat_id and text:
            log.info("Incoming: %s", text[:100])
            if text.lower() in ("привет", "/start", "start"):
                send_message(chat_id, "Привет! Я бот MotorHand. Отправь артикул запчасти - покажу цены и наличие.")
            else:
                offers = get_offers(text)
                if offers is None:
                    send_message(chat_id, "Ошибка при запросе к каталогу. Попробуйте позже.")
                else:
                    send_message(chat_id, format_offers(text, offers))
    except Exception as e:
        log.error("Webhook error: %s", e)
    return jsonify({"ok": True})


@app.route("/")
def index():
    return "MotorHand MAX bot is running", 200


if __name__ == "__main__":
    register_webhook()
    port = int(os.environ.get("PORT", 8080))
    app.run(host="0.0.0.0", port=port)
