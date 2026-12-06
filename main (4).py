# -*- coding: utf-8 -*-
"""
MotorHand MAX bot
Поиск автозапчастей через дверь на сайте (mh-bot-api.php).
Вебхук регистрируется через MAX Bot API (platform-api2.max.ru, заголовок Authorization).
"""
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

API_URL = "https://platform-api2.max.ru"
API_HEADERS = {
    "Authorization": "Bearer " + MAX_TOKEN,
    "Content-Type": "application/json",
}

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("mhbot")

app = Flask(__name__)


def normalize_article(s):
    return re.sub(r"[^A-Za-z0-9]", "", s or "").upper()


def fetch_offers(article):
    """Спрашивает у двери на сайте предложения по артикулу."""
    try:
        r = requests.get(
            MHBOT_URL,
            params={"article": article, "token": MHBOT_TOKEN},
            timeout=25,
        )
        r.raise_for_status()
        data = r.json()
    except Exception as e:
        log.info("MHBOT error: %s", e)
        return None

    if not data.get("ok") or data.get("error"):
        return None

    rows = data.get("rows") or []
    offers = []
    for row in rows:
        try:
            offers.append({
                "brand": str(row.get("brand") or ""),
                "number": str(row.get("number") or ""),
                "price": float(str(row.get("price") or "0").replace(",", ".")) or 0.0,
                "qty": int(row.get("qty") or 0),
                "days": int(row.get("days") or 0),
                "warehouse": str(row.get("warehouse") or ""),
            })
        except Exception:
            continue
    offers.sort(key=lambda o: o["price"])
    return offers


def format_reply(article, offers):
    if offers is None:
        return "Не получилось получить цены. Попробуйте ещё раз позже."
    if not offers:
        return "По артикулу " + article + " предложений не нашлось."
    lines = ["Найдено предложений: " + str(len(offers)) + ". Топ-10 самых дешёвых:"]
    for i, o in enumerate(offers[:10], 1):
        days = o["days"]
        days_text = str(days) + " дн." if days else "срок не указан"
        line = str(i) + ". " + o["brand"] + " — " + str(round(o["price"], 2)) + " руб."
        if o["qty"]:
            line += ", в наличии: " + str(o["qty"]) + " шт."
        line += ", " + days_text
        if o["warehouse"]:
            line += " (" + o["warehouse"] + ")"
        lines.append(line)
    return "\n".join(lines)


def register_webhook():
    url = RENDER_EXTERNAL_URL + "/webhooks"
    body = {"url": url, "update_types": ["message_created", "bot_started"]}
    try:
        r = requests.post(
            API_URL + "/subscriptions",
            headers=API_HEADERS,
            data=json.dumps(body),
            timeout=15,
        )
        log.info("Webhook register: %s %s", r.status_code, r.text[:500])
    except Exception as e:
        log.info("Webhook register error: %s", e)


def send_message(chat_id, text):
    try:
        r = requests.post(
            API_URL + "/messages",
            params={"chat_id": chat_id},
            headers=API_HEADERS,
            data=json.dumps({"text": text}),
            timeout=15,
        )
        log.info("Send to %s: %s %s", chat_id, r.status_code, r.text[:300])
    except Exception as e:
        log.info("Send error: %s", e)


@app.route("/")
def index():
    return "MotorHand MAX bot is running"


@app.route("/webhooks", methods=["POST", "GET"])
def webhooks():
    if request.method == "GET":
        return jsonify({"ok": True})
    try:
        data = request.get_json(force=True, silent=True) or {}
    except Exception:
        data = {}
    log.info("Update: %s", json.dumps(data, ensure_ascii=False)[:800])

    message = data.get("message") or {}
    sender = message.get("sender") or {}
    if sender.get("is_bot"):
        return jsonify({"ok": True})

    chat_id = (message.get("recipient") or {}).get("chat_id")
    text = (message.get("body") or {}).get("text") or ""
    text = (text or "").strip()

    if chat_id and text:
        reply = "Напишите артикул запчасти, и я найду цены на motorhand.ru"
        if text.lower() in ("привет", "hello", "start", "/start", "начать"):
            reply = ("Привет! Я помогу подобрать автозапчасти.\n"
                     "Отправьте артикул детали — покажу цены и наличие на motorhand.ru.")
        else:
            article = normalize_article(text)
            if article:
                offers = fetch_offers(article)
                reply = format_reply(article, offers)
        send_message(chat_id, reply)
    return jsonify({"ok": True})


if __name__ == "__main__":
    if RENDER_EXTERNAL_URL and MAX_TOKEN:
        register_webhook()
    else:
        log.info("RENDER_EXTERNAL_URL or MAX_TOKEN is not set, skip webhook register")
    app.run(host="0.0.0.0", port=8080)
