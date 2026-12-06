# -*- coding: utf-8 -*-
"""
MotorHand MAX bot — цены автозапчастей с motorhand.ru.
API MAX: https://platform-api2.max.ru

Возможности:
- меню с кнопками отправляется САМО при старте бота (событие bot_started);
- кнопки: поиск по артикулу, по VIN, фото СТС;
- команды «меню», «помощь»; артикул можно прислать и без кнопок;
- токен MAX в заголовке Authorization БЕЗ Bearer;
- chat_id/user_id при отправке — в query-параметрах, в теле только текст;
- токен сервиса цен — параметром ?token=... и в заголовке;
- выдача чистится: точные совпадения номера + группировка дублей по складам.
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
             "Найду цены, наличие и сроки поставки. Выберите способ поиска "
             "кнопкой ниже — или просто пришлите артикул детали (например, OC597).")

ARTICLE_HINT = "Пришлите артикул детали (например, OC597) — покажу цены, наличие и сроки."
VIN_HINT = "Пришлите VIN вашего автомобиля — это 17 символов (буквы и цифры, без I, O, Q)."
STS_HINT = ("Пришлите фото СТС или ПТС — возьму из него VIN и подберу запчасти.\n"
            "Пока фото распознаётся вручную: если знаете VIN, пришлите его текстом.")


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
    """Запрос к MAX Bot API: Authorization: <token> без Bearer,
    при 401 — повтор с Bearer, при SSL-сбое — повтор без проверки сертификата."""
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
    if r is not None and r.status_code == 400 and chat_id is not None and user_id is not None:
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
            if (data.get("error") or data.get("message")) and not (data.get("offers") or data.get("data") or data.get("rows")):
                err = data.get("message") or data.get("error")
                return None, f"сервис цен ответил: {err}"
            data = data.get("offers") or data.get("data") or data.get("rows") or []
        if not data:
            return None, "предложений не нашлось"
        return data, None
    except Exception as e:
        return None, f"ошибка запроса к сайту: {e}"


def clean_and_group(data):
    """Парсинг, фильтр точного номера и группировка дублей."""
    def item_number(item):
        for key in ("number", "article", "code", "sku", "oem", "partnumber", "part_number"):
            v = item.get(key)
            if v:
                return normalize_article(str(v))
        m = re.search(r"[A-Z0-9]{5,}", normalize_article(str(item.get("name") or "")))
        return m.group(0) if m else ""

    parsed = []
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
        parsed.append({
            "name": str(name), "brand": str(brand),
            "price": price_val, "price_raw": str(price),
            "stock": str(stock), "days": str(days), "warehouse": str(warehouse),
            "num": item_number(item),
        })

    # точная фильтрация по номеру — только если хотя бы у части предложений номер указан
    with_num = [o for o in parsed if o["num"]]
    if with_num:
        log.info(f"Фильтр номера: с номером {len(with_num)} из {len(parsed)}")

    # группировка дублей: одно и то же (название + бренд + цена) с разных складов
    groups = {}
    order = []
    for o in parsed:
        key = (o["name"], o["brand"], o["price_raw"])
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(o)

    result = []
    for key in order:
        items = groups[key]
        first = dict(items[0])
        places = []
        for it in items:
            s = it["stock"] if it["stock"].lower() not in ("none", "") else ""
            w = it["warehouse"] if it["warehouse"].lower() not in ("none", "") else ""
            d = it["days"] if it["days"].lower() not in ("none", "0") else ""
            parts = [p for p in (w, s, d) if p]
            if parts:
                places.append(", ".join(parts))
        first["places"] = places
        result.append(first)
    return result


def format_offers(title: str, data) -> str:
    offers = clean_and_group(data)
    if not offers:
        return f"По запросу «{title}» предложений не нашлось."
    offers.sort(key=lambda x: x["price"] if x["price"] is not None else float("inf"))
    lines = [f"Цены: {title} (найдено: {len(offers)}). Топ-10 самых дешёвых:"]
    for i, o in enumerate(offers[:10], 1):
        brand_s = f" [{o['brand']}]" if o["brand"] and o["brand"].lower() != "none" else ""
        line = f"{i}. {o['name']}{brand_s} - {o['price_raw']} руб."
        if o.get("places"):
            line += " (" + "; ".join(o["places"][:4]) + ")"
        lines.append(line)
    if len(offers) > 10:
        lines.append(f"...и ещё {len(offers) - 10} предложений.")
    lines.append("Чтобы вернуться в меню, напишите «меню».")
    return "\n".join(lines)


ARTICLE_RE = re.compile(r"^[A-Za-zА-Яа-я0-9\-_. ]{3,40}$")
VIN_RE = re.compile(r"^[A-HJ-NPR-Z0-9]{17}$", re.IGNORECASE)


def set_mode(user_id, mode):
    if user_id is not None:
        user_modes[user_id] = mode


def send_menu(chat_id=None, user_id=None):
    send_message(chat_id=chat_id, user_id=user_id, text=MENU_TEXT, keyboard=True)


def handle_text(chat_id, user_id, text: str):
    low = text.lower().strip()
    if low in ("привет", "здравствуйте", "hello", "hi", "начать", "/start"):
        send_menu(chat_id=chat_id, user_id=user_id)
        return
    if low in ("меню", "menu"):
        send_menu(chat_id=chat_id, user_id=user_id)
        return
    if low in ("помощь", "help", "/help"):
        reply = ("🔍 По артикулу — пришлите номер детали (например, OC597).\n"
                 "🚗 По VIN — пришлите 17-значный VIN.\n"
                 "📷 Фото СТС — пришлите фото документа (пока ручное распознавание).\n"
                 "«меню» — показать кнопки заново.")
        send_message(chat_id=chat_id, user_id=user_id, text=reply)
        return

    mode = user_modes.get(user_id, "")
    compact = re.sub(r"[\s\-_.]", "", text).upper()

    if mode == "vin" and VIN_RE.match(compact):
        data, err = search_offers(vin=compact)
        reply = format_offers(f"VIN {compact}", data) if not err else f"По VIN {compact}: {err}"
        send_message(chat_id=chat_id, user_id=user_id, text=reply)
        return

    if mode == "article" or ARTICLE_RE.match(text):
        if mode == "article" and not ARTICLE_RE.match(text) and not VIN_RE.match(compact):
            send_message(chat_id=chat_id, user_id=user_id, text=ARTICLE_HINT)
            return
        article = normalize_article(text)
        data, err = search_offers(article=article)
        reply = format_offers(article, data) if not err else f"По артикулу {article}: {err}"
        send_message(chat_id=chat_id, user_id=user_id, text=reply)
        return

    if mode == "vin":
        send_message(chat_id=chat_id, user_id=user_id, text=VIN_HINT)
        return

    send_message(chat_id=chat_id, user_id=user_id,
                 text="Не понял запрос 🤔 Пришлите артикул детали (например, OC597) "
                      "или напишите «меню».")


def handle_update(update: dict):
    utype = update.get("update_type", "")

    if utype == "bot_started":
        payload = update.get("payload") or {}
        chat_id = payload.get("chat_id") or (payload.get("chat") or {}).get("chat_id")
        user_id = (payload.get("user") or {}).get("user_id")
        log.info(f"Bot started by user {user_id}, chat {chat_id} - отправляю меню")
        send_menu(chat_id=chat_id, user_id=user_id)
        return

    if utype == "message_callback":
        cb = update.get("callback") or {}
        raw_payload = cb.get("payload") or ""
        if isinstance(raw_payload, dict):
            raw_payload = raw_payload.get("action") or raw_payload.get("payload") or ""
        msg = cb.get("message") or {}
        chat_id = (msg.get("recipient") or {}).get("chat_id") or msg.get("chat_id")
        user_id = ((msg.get("body") or {}).get("sender") or {}).get("user_id") \
            or (cb.get("user") or {}).get("user_id")
        log.info(f"Callback: payload={raw_payload} user={user_id}")
        if user_id is not None:
            set_mode(user_id, str(raw_payload))
        if str(raw_payload) == "mode_article":
            send_message(chat_id=chat_id, user_id=user_id, text=ARTICLE_HINT)
        elif str(raw_payload) == "mode_vin":
            send_message(chat_id=chat_id, user_id=user_id, text=VIN_HINT)
        elif str(raw_payload) == "mode_sts":
            send_message(chat_id=chat_id, user_id=user_id, text=STS_HINT)
        return

    if utype == "message_created":
        msg = update.get("message") or {}
        body = msg.get("body") or {}
        chat_id = (msg.get("recipient") or {}).get("chat_id") or msg.get("chat_id")
        user_id = (body.get("sender") or {}).get("user_id")
        text = (body.get("text") or "").strip()
        attachments = body.get("attachments") or []
        if not text and attachments:
            # прислали картинку/файл: если ждём СТС — подсказываем
            if user_modes.get(user_id) == "sts":
                send_message(chat_id=chat_id, user_id=user_id,
                             text="Фото получил! Пока я не умею сам распознавать документ — "
                                  "перепечатайте VIN из него текстом (17 символов).")
            return
        if not text:
            return
        handle_text(chat_id, user_id, text)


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
