# -*- coding: utf-8 -*-
"""
MotorHand MAX bot — цены автозапчастей с motorhand.ru.
API MAX: https://platform-api2.max.ru
Важно: токен передаётся в заголовке Authorization БЕЗ префикса Bearer,
а chat_id при отправке сообщения — в query-параметрах, в теле только текст.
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

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("bot")

app = Flask(__name__)

session = requests.Session()


def max_api(method: str, payload: dict = None, http_get: bool = False, params: dict = None):
    """Запрос к MAX Bot API.

    Заголовок "Authorization: <token>" БЕЗ слова Bearer (по документации MAX).
    При 401 — повтор с Bearer. При SSL-сбое — повтор без проверки сертификата.
    """
    url = f"{API_URL}/{method}"
    base_headers = {"Content-Type": "application/json"}

    def attempt(auth_value: str, verify: bool):
        headers = dict(base_headers)
        headers["Authorization"] = auth_value
        if http_get:
            return session.get(url, params=params, headers=headers, timeout=15, verify=verify)
        return session.post(url, params=params, json=payload or {}, headers=headers, timeout=15, verify=verify)

    token_clean = (MAX_TOKEN or "").strip()
    last_resp = None
    for label, auth_value in (("plain", token_clean), ("bearer", "Bearer " + token_clean)):
        try:
            r = attempt(auth_value, True)
        except requests.exceptions.SSLError:
            log.info(f"SSL verify failed ({label}), retrying without SSL verify")
            try:
                r = attempt(auth_value, False)
            except Exception as e:
                log.info(f"MAX API {method} ({label}) error: {e}")
                return None
        except Exception as e:
            log.info(f"MAX API {method} ({label}) error: {e}")
            return None
        log.info(f"MAX API {method} ({label}) -> {r.status_code} {r.text[:300]}")
        last_resp = r
        if r.status_code != 401:
            return r
    return last_resp


def check_token():
    """Проверка токена через GET /me."""
    r = max_api("me", http_get=True)
    if r is not None and r.status_code == 200:
        try:
            info = r.json()
            log.info(f"Token OK. Bot: {info.get('name') or info.get('first_name')} (id={info.get('user_id')})")
        except Exception:
            log.info("Token OK (200)")
    else:
        log.info("Token check failed - см. строку MAX API me выше")


def send_message(chat_id=None, user_id=None, text: str = ""):
    """Отправка сообщения.

    По документации MAX адресат передаётся в QUERY-параметрах:
    POST /messages?chat_id=... (или ?user_id=...),
    в теле JSON — только текст: {"text": "..."}.
    """
    params = {}
    if chat_id is not None:
        params["chat_id"] = chat_id
    if user_id is not None:
        params["user_id"] = user_id
    if not params:
        log.info("send_message: нет адресата, пропуск")
        return None
    r = max_api("messages", {"text": text}, params=params)
    if r is not None and r.status_code == 400 and chat_id is not None and user_id is None:
        # запасной вариант: пробуем по user_id отправителя
        log.info("chat_id не принят, пробую user_id")
        send_message(chat_id=None, user_id=user_id, text=text)
    return r


def normalize_article(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", s or "").upper()


def search_offers(article: str):
    """Поиск цен на motorhand.ru."""
    try:
        headers = {}
        if MHBOT_TOKEN:
            headers["Authorization"] = f"Bearer {MHBOT_TOKEN}"
        r = requests.get(MHBOT_URL, params={"article": article}, headers=headers, timeout=20)
        if r.status_code != 200:
            return None, f"сервис цен ответил кодом {r.status_code}"
        data = r.json()
        if isinstance(data, dict):
            data = data.get("offers") or data.get("data") or data.get("rows") or []
        if not data:
            return None, "предложений не нашлось"
        return data, None
    except Exception as e:
        return None, f"ошибка запроса к сайту: {e}"


def format_offers(article: str, data) -> str:
    offers = []
    for item in data:
        if not isinstance(item, dict):
            continue
        name = item.get("name") or item.get("title") or item.get("product") or "Товар"
        brand = item.get("brand") or item.get("manufacturer") or ""
        price = item.get("price") or item.get("cost") or ""
        stock = item.get("stock") or item.get("qty") or item.get("availability") or ""
        days = item.get("delivery_days") or item.get("days") or item.get("term") or ""
        warehouse = item.get("warehouse") or item.get("store") or ""
        try:
            price_val = float(re.sub(r"[^\d.,]", "", str(price)).replace(",", "."))
        except Exception:
            price_val = None
        offers.append({
            "name": str(name), "brand": str(brand),
            "price": price_val, "price_raw": str(price),
            "stock": str(stock), "days": str(days), "warehouse": str(warehouse),
        })
    if not offers:
        return f"По артикулу {article} предложений не нашлось."
    offers.sort(key=lambda x: x["price"] if x["price"] is not None else float("inf"))
    lines = [f"Цены по артикулу {article} (найдено: {len(offers)}). Топ-10 самых дешёвых:"]
    for i, o in enumerate(offers[:10], 1):
        brand_s = f" [{o['brand']}]" if o["brand"] and o["brand"].lower() != "none" else ""
        line = f"{i}. {o['name']}{brand_s} - {o['price_raw']} руб."
        extra = []
        if o["stock"] and o["stock"].lower() not in ("none", "", "0"):
            extra.append(f"наличие: {o['stock']}")
        if o["days"] and o["days"].lower() not in ("none", "0"):
            extra.append(f"срок: {o['days']} дн.")
        if o["warehouse"] and o["warehouse"].lower() not in ("none", ""):
            extra.append(o["warehouse"])
        if extra:
            line += " (" + ", ".join(extra) + ")"
        lines.append(line)
    if len(offers) > 10:
        lines.append(f"...и ещё {len(offers) - 10} предложений.")
    return "\n".join(lines)


ARTICLE_RE = re.compile(r"^[A-Za-zА-Яа-я0-9\-_. ]{3,40}$")


def handle_message(update: dict):
    msg = update.get("message") or update
    recipient = msg.get("recipient") or {}
    chat_id = (recipient.get("chat_id")
               or (msg.get("chat") or {}).get("chat_id")
               or msg.get("chat_id"))
    sender = msg.get("sender") or {}
    user_id = sender.get("user_id") or (msg.get("from") or {}).get("user_id")
    text = ((msg.get("body") or {}).get("text") or msg.get("text") or "").strip()
    if not text:
        return
    low = text.lower().strip()
    if low in ("привет", "здравствуйте", "hello", "hi", "start", "/start", "начать"):
        reply = ("Привет! Я бот подбора автозапчастей MotorHand.\n"
                 "Пришли артикул детали (например, OC597) - покажу цены, наличие и сроки поставки.")
    elif low in ("помощь", "help", "/help"):
        reply = ("Я умею искать цены по артикулу.\n"
                 "Просто пришли артикул, например: OC597\n"
                 "Покажу до 10 самых дешёвых предложений с наличием и сроками.")
    elif ARTICLE_RE.match(text):
        article = normalize_article(text)
        data, err = search_offers(article)
        if err:
            reply = f"По артикулу {article}: {err}"
        else:
            reply = format_offers(article, data)
    else:
        reply = ("Не понял запрос. Пришли артикул детали (например, OC597) - "
                 "и я покажу цены и наличие. Для справки напиши «помощь».")
    send_message(chat_id=chat_id, user_id=user_id, text=reply)


@app.route("/", methods=["GET"])
def index():
    return "MotorHand MAX bot is running"


@app.route("/health", methods=["GET"])
def health():
    return jsonify(ok=True)


@app.route("/webhook", methods=["POST", "GET"])
def webhook():
    if request.method == "GET":
        return jsonify(ok=True)
    try:
        update = request.get_json(force=True, silent=True) or {}
        log.info(f"Update: {json.dumps(update, ensure_ascii=False)[:800]}")
        handle_message(update)
    except Exception as e:
        log.info(f"Webhook handler error: {e}")
    return jsonify(ok=True)


def register_webhook():
    if not RENDER_EXTERNAL_URL:
        log.info("No RENDER_EXTERNAL_URL, skip webhook registration")
        return
    check_token()  # сначала проверяем токен через /me
    webhook_url = f"{RENDER_EXTERNAL_URL}/webhook"
    r = max_api("subscriptions", {"url": webhook_url,
                                  "update_types": ["message_created", "bot_started"]})
    if r is not None and r.status_code == 200:
        log.info(f"Webhook register: 200 {r.text[:300]}")
    elif r is not None:
        log.info(f"Webhook register: {r.status_code} {r.text[:300]}")
    else:
        log.info("Webhook register: no response")


if __name__ == "__main__":
    register_webhook()
    port = int(os.environ.get("PORT", 8080))
    app.run(host="0.0.0.0", port=port)
