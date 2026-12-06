# -*- coding: utf-8 -*-
"""
MotorHand MAX bot — цены автозапчастей с motorhand.ru.
API MAX: https://platform-api2.max.ru

Особенности:
- токен MAX в заголовке Authorization БЕЗ Bearer (по документации MAX);
- chat_id/user_id при отправке — в query-параметрах, в теле только текст;
- при открытии чата с ботом (bot_started) бот САМ пишет меню с кнопками;
- кнопки: поиск по артикулу, по VIN, фото СТС;
- токен сервиса цен передаётся параметром ?token=... и в заголовке.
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

# режимы пользователей: user_id -> "article" | "vin" | "sts"
user_modes = {}

MENU_TEXT = ("Привет! Я бот подбора автозапчастей MotorHand. 🚗\n\n"
             "Выберите способ поиска кнопкой ниже.\n"
             "Также можно просто прислать артикул детали (например, OC597).")

ARTICLE_HINT = "Пришлите артикул детали (например, OC597) — покажу цены, наличие и сроки."
VIN_HINT = "Пришлите VIN вашего автомобиля — это 17 символов (буквы и цифры, без I, O, Q)."
STS_HINT = ("Пришлите фото СТС или ПТС — я вытащу из него VIN и подберу запчасти.\n"
            "Пока фото не распознаётся автоматически: если знаете VIN, пришлите его текстом.")


def menu_keyboard():
    return {
        "type": "inline_keyboard",
        "payload": {"buttons": [
            [{"type": "callback", "text": "🔍 По артикулу", "payload": "mode_article"},
             {"type": "callback", "text": "🚗 По VIN", "payload": "mode_vin"}],
            [{"type": "callback", "text": "📷 Фото СТС", "payload": "mode_sts"}]
        ]}
    }


def max_api(method: str, payload: dict = None, http_get: bool = False, params: dict = None):
    """Запрос к MAX Bot API: Authorization: <token> без Bearer, при 401 — с Bearer,
    при SSL-сбое — повтор без проверки сертификата."""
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


def send_message(chat_id=None, user_id=None, text: str = "", keyboard: bool = False):
    """Отправка сообщения: адресат в query-параметрах, в теле текст (+ кнопки)."""
    params = {}
    if chat_id is not None:
        params["chat_id"] = chat_id
    if user_id is not None:
        params["user_id"] = user_id
    if not params:
        log.info("send_message: нет адресата, пропуск")
        return None
    payload = {"text": text}
    if keyboard:
        payload["attachments"] = [menu_keyboard()]
    r = max_api("messages", payload, params=params)
    if r is not None and r.status_code == 400 and chat_id is not None and user_id is None:
        log.info("chat_id не принят, пробую user_id")
        send_message(chat_id=None, user_id=user_id, text=text, keyboard=keyboard)
    return r


def check_token():
    r = max_api("me", http_get=True)
    if r is not None and r.status_code == 200:
        try:
            info = r.json()
            log.info(f"Token OK. Bot: {info.get('name') or info.get('first_name')} (id={info.get('user_id')})")
        except Exception:
            log.info("Token OK (200)")
    else:
        log.info("Token check failed - см. строку MAX API me выше")


def normalize_article(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", s or "").upper()


def search_offers(article: str = "", vin: str = ""):
    """Поиск цен на motorhand.ru: по артикулу или по VIN. Токен — в query и в заголовке."""
    params = {}
    if article:
        params["article"] = article
    if vin:
        params["vin"] = vin
    try:
        headers = {}
        if MHBOT_TOKEN:
            params["token"] = MHBOT_TOKEN.strip()
            headers["Authorization"] = f"Bearer {MHBOT_TOKEN.strip()}"
        r = requests.get(MHBOT_URL, params=params, headers=headers, timeout=20)
        if r.status_code != 200:
            return None, f"сервис цен ответил кодом {r.status_code}"
        data = r.json()
        if isinstance(data, dict):
            if data.get("error") or data.get("message") and not (data.get("offers") or data.get("data") or data.get("rows")):
                err = data.get("message") or data.get("error")
                return None, f"сервис цен ответил: {err}"
            data = data.get("offers") or data.get("data") or data.get("rows") or []
        if not data:
            return None, "предложений не нашлось"
        return data, None
    except Exception as e:
        return None, f"ошибка запроса к сайту: {e}"


def format_offers(title: str, data) -> str:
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
        return f"По запросу «{title}» предложений не нашлось."
    offers.sort(key=lambda x: x["price"] if x["price"] is not None else float("inf"))
    lines = [f"Цены: {title} (найдено: {len(offers)}). Топ-10 самых дешёвых:"]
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
    lines.append("Чтобы вернуться в меню, напишите «меню».")
    return "\n".join(lines)


VIN_RE = re.compile(r"^[A-HJ-NPR-Z0-9]{17}$")
ARTICLE_RE = re.compile(r"^[A-Za-zА-Яа-я0-9\-_. ]{3,40}$")


def has_photo(msg: dict) -> bool:
    body = msg.get("body") or {}
    atts = body.get("attachments") or msg.get("attachments") or []
    if isinstance(atts, list):
        for a in atts:
            if isinstance(a, dict) and (a.get("type") == "image" or "image" in str(a.get("type", "")).lower()):
                return True
            if isinstance(a, dict) and a.get("payload", {}).get("type") == "image":
                return True
    return False


def handle_update(update: dict):
    utype = update.get("update_type", "message_created")

    # 1) Пользователь открыл чат с ботом / нажал «Начать» — сразу меню с кнопками
    if utype == "bot_started":
        user = update.get("user") or {}
        uid = user.get("user_id")
        if uid:
            user_modes[uid] = "article"
            send_message(user_id=uid, text=MENU_TEXT, keyboard=True)
        return

    # 2) Нажатие кнопки
    if utype == "message_callback":
        cb = update.get("callback") or {}
        payload = cb.get("payload") or ""
        user = cb.get("user") or (update.get("message") or {}).get("sender") or {}
        uid = user.get("user_id")
        chat_id = ((update.get("message") or {}).get("recipient") or {}).get("chat_id")
        if not uid:
            return
        if payload == "mode_article":
            user_modes[uid] = "article"
            send_message(chat_id=chat_id, user_id=uid, text="🔍 " + ARTICLE_HINT)
        elif payload == "mode_vin":
            user_modes[uid] = "vin"
            send_message(chat_id=chat_id, user_id=uid, text="🚗 " + VIN_HINT)
        elif payload == "mode_sts":
            user_modes[uid] = "sts"
            send_message(chat_id=chat_id, user_id=uid, text="📷 " + STS_HINT)
        return

    # 3) Обычное сообщение
    msg = update.get("message") or update
    chat_id = ((msg.get("recipient") or {}).get("chat_id")
               or (msg.get("chat") or {}).get("chat_id")
               or msg.get("chat_id"))
    sender = msg.get("sender") or {}
    user_id = sender.get("user_id") or (msg.get("from") or {}).get("user_id")
    body = msg.get("body") or {}
    text = (body.get("text") or msg.get("text") or "").strip()

    mode = user_modes.get(user_id, "article")

    # Фото в режиме СТС (или в любом) — подтверждаем приём, просим VIN текстом
    if has_photo(msg):
        if mode == "sts":
            send_message(chat_id=chat_id, user_id=user_id,
                         text="Фото получил! 📷 Пока автоматическое распознавание СТС в настройке.\n"
                              "Если знаете VIN — пришлите его текстом (17 символов), а я подберу запчасти.")
        else:
            send_message(chat_id=chat_id, user_id=user_id,
                         text="Фото получил. Если хотите подобрать по документу — нажмите «📷 Фото СТС» в меню (напишите «меню»), "
                              "или пришлите артикул/VIN текстом.")
        return

    if not text:
        return
    low = text.lower().strip()

    if low in ("привет", "здравствуйте", "hello", "hi", "start", "/start", "начать", "меню", "menu"):
        user_modes[user_id] = "article"
        send_message(chat_id=chat_id, user_id=user_id, text=MENU_TEXT, keyboard=True)
        return
    if low in ("помощь", "help", "/help"):
        reply = ("Я умею искать цены по артикулу и VIN.\n\n"
                 "🔍 Артикул: просто пришлите номер детали, например OC597\n"
                 "🚗 VIN: напишите «вин», затем прислать VIN из 17 символов\n"
                 "📷 СТС: нажмите кнопку «Фото СТС» в меню")
        send_message(chat_id=chat_id, user_id=user_id, text=reply)
        return
    if low in ("вин", "vin"):
        user_modes[user_id] = "vin"
        send_message(chat_id=chat_id, user_id=user_id, text=VIN_HINT)
        return
    if low in ("артикул", "поиск"):
        user_modes[user_id] = "article"
        send_message(chat_id=chat_id, user_id=user_id, text=ARTICLE_HINT)
        return

    clean = text.strip()

    # режим VIN: строка из 17 символов или похоже на VIN
    if mode == "vin":
        cand = re.sub(r"[^A-Za-z0-9]", "", clean).upper()
        if VIN_RE.match(cand):
            data, err = search_offers(vin=cand)
            if err:
                reply = f"По VIN {cand}: {err}"
            else:
                reply = format_offers(f"VIN {cand}", data)
            send_message(chat_id=chat_id, user_id=user_id, text=reply)
            return
        if ARTICLE_RE.match(clean):
            # не похоже на VIN — считаем артикулом
            pass
        else:
            send_message(chat_id=chat_id, user_id=user_id,
                         text="VIN должен состоять из 17 букв и цифр (без I, O, Q). Попробуйте ещё раз "
                              "или напишите «меню».")
            return

    # режим СТС без фото
    if mode == "sts":
        cand = re.sub(r"[^A-Za-z0-9]", "", clean).upper()
        if VIN_RE.match(cand):
            user_modes[user_id] = "vin"
            data, err = search_offers(vin=cand)
            reply = (f"По VIN {cand}: {err}" if err else format_offers(f"VIN {cand}", data))
            send_message(chat_id=chat_id, user_id=user_id, text=reply)
            return
        send_message(chat_id=chat_id, user_id=user_id,
                     text="Жду фото СТС/ПТС 📷 или VIN текстом (17 символов).")
        return

    # обычный поиск по артикулу
    if ARTICLE_RE.match(clean):
        article = normalize_article(clean)
        data, err = search_offers(article=article)
        if err:
            reply = f"По артикулу {article}: {err}"
        else:
            reply = format_offers(f"артикул {article}", data)
        send_message(chat_id=chat_id, user_id=user_id, text=reply)
        return

    send_message(chat_id=chat_id, user_id=user_id,
                 text="Не понял запрос 🤔 Пришлите артикул детали (например, OC597) или напишите «меню».")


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
        handle_update(update)
    except Exception as e:
        log.info(f"Webhook handler error: {e}")
    return jsonify(ok=True)


def register_webhook():
    if not RENDER_EXTERNAL_URL:
        log.info("No RENDER_EXTERNAL_URL, skip webhook registration")
        return
    check_token()
    webhook_url = f"{RENDER_EXTERNAL_URL}/webhook"
    r = max_api("subscriptions", {"url": webhook_url,
                                  "update_types": ["message_created", "bot_started", "message_callback"]})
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
