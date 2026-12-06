import os
import re
import json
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
            API_URL + "/subscriptions",
            params={"access_token": MAX_TOKEN},
            json={"url": RENDER_EXTERNAL_URL + "/webhook",
                  "update_types": ["message_created"]},
            timeout=15,
        )
        log.info("Webhook register: %s %s", r.status_code, r.text[:300])
    except Exception as e:
        log.error("Webhook register error: %s", e)


def clean_article(text):
    return re.sub(r"[\s\-_.]", "", text).upper()


def get_offers(article):
    try:
        r = requests.get(
            MHBOT_URL,
            params={"article": article, "token": MHBOT_TOKEN},
            timeout=25,
        )
        data = r.json()
    except Exception as e:
        log.error("MHBOT request error: %s", e)
        return None
    if not data.get("ok"):
        return None
    offers = data.get("offers") or []
    return offers


def fmt_offers(offers):
    if not offers:
        return "По этому артикулу предложений сейчас нет."
    try:
        offers = sorted(offers, key=lambda o: (float(o.get("price") or 0)))
    except Exception:
        pass
    lines = ["Нашёл предложений: %d. Самые выгодные:" % len(offers)]
    for o in offers[:10]:
        brand = str(o.get("brand") or "").strip()
        num = str(o.get("number") or "").strip()
        name = str(o.get("name") or "").strip()
        price = o.get("price")
        stock = o.get("stock")
        days = o.get("days")
        wh = str(o.get("warehouse") or "").strip()
        row = "%s %s %s - %s руб." % (brand, num, name, price)
        extra = []
        if stock:
            extra.append("наличие: %s" % stock)
        if days:
            extra.append("срок: %s дн." % days)
        if wh:
            extra.append(wh)
        if extra:
            row += " (" + ", ".join(extra) + ")"
        lines.append(row)
    return "\n".join(lines)


def handle_text(text):
    t = (text or "").strip()
    low = t.lower()
    if low in ("привет", "hello", "hi", "start", "/start", "начать"):
        return ("Привет! Я бот MotorHand. Пришли артикул запчасти - "
                "покажу цены и наличие с motorhand.ru.")
    art = clean_article(t)
    if not art:
        return "Пришли артикул запчасти, например: OC597"
    offers = get_offers(art)
    if offers is None:
        return "Сервис цен сейчас недоступен, попробуй позже."
    return fmt_offers(offers)


def send_message(chat_id, text):
    try:
        r = requests.post(
            API_URL + "/messages",
            params={"access_token": MAX_TOKEN, "chat_id": chat_id},
            json={"text": text},
            timeout=15,
        )
        log.info("Send message: %s %s", r.status_code, r.text[:200])
    except Exception as e:
        log.error("Send message error: %s", e)


@app.route("/", methods=["GET"])
def index():
    return "MotorHand MAX bot is running"


@app.route("/webhook", methods=["POST"])
def webhook():
    data = request.get_json(silent=True) or {}
    log.info("Update: %s", json.dumps(data, ensure_ascii=False)[:500])
    try:
        msg = (data.get("message") or {})
        chat = (msg.get("recipient") or msg.get("chat") or {})
        chat_id = chat.get("chat_id") or chat.get("id")
        body = msg.get("body") or {}
        text = body.get("text")
        if chat_id and text:
            reply = handle_text(text)
            send_message(chat_id, reply)
    except Exception as e:
        log.error("Webhook handler error: %s", e)
    return jsonify({"ok": True})


if __name__ == "__main__":
    register_webhook()
    app.run(host="0.0.0.0", port=8080)
