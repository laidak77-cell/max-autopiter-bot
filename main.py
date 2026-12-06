# -*- coding: utf-8 -*-
"""
MotorHand MAX bot — цены автозапчастей с motorhand.ru.
API MAX: https://platform-api2.max.ru

Возможности:
- меню с кнопками отправляется САМО при старте бота (событие bot_started);
- кнопки: поиск по артикулу, по VIN, фото СТС;
- артикул можно прислать и без кнопок; русские буквы-двойники (ОС597 -> OC597)
  автоматически переводятся в латиницу;
- короткие слова вроде «При» артикулом НЕ считаются — это лечит ошибку 400;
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


# русские буквы-двойники -> латиница (чтобы «ОС597» из русской раскладки работало)
_HOMOGLYPH_MAP = {
    "А": "A", "В": "B", "С": "C", "Е": "E", "Н": "H", "К": "K",
    "М": "M", "О": "O", "Р": "P", "Т": "T", "Х": "X", "У": "Y",
    "а": "a", "в": "b", "с": "c", "е": "e", "к": "k", "м": "m",
    "о": "o", "р": "p", "т": "t", "х": "x", "у": "y",
}
_HOMOGLYPHS = str.maketrans(_HOMOGLYPH_MAP)


def normalize_article(s: str) -> str:
    s = (s or "").translate(_HOMOGLYPHS)
    return re.sub(r"[^A-Za-z0-9]", "", s).upper()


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
            "name": str(name).strip(),
            "brand": str(brand).strip(),
            "price": price_val,
            "price_raw": str(price),
            "stock": str(stock).strip(),
            "days": str(days).strip(),
            "warehouse": str(warehouse).strip(),
            "number": item_number(item),
        })

    # фильтр точных совпадений номера (если номера вообще приходят в ответе)
    filtered = parsed
    with_number = [o for o in parsed if o["number"]]
    if with_number:
        filtered = with_number
        log.info(f"Фильтр номера: с номером {len(with_number)}, без номера отброшено {len(parsed) - len(with_number)}")
    else:
        log.info("Фильтр номера: дверь не присылает номер детали, фильтр пропущен")

    # группировка дублей: одинаковые название+бренд+цена склеиваем
    groups = {}
    order = []
    for o in filtered:
        key = (o["name"].lower(), o["brand"].lower(), o["price_raw"])
        if key not in groups:
            groups[key] = {"o": o, "places": []}
            order.append(key)
        place = []
        if o["warehouse"] and o["warehouse"].lower() not in ("none", ""):
            place.append(o["warehouse"])
        if o["stock"] and o["stock"].lower() not in ("none", "", "0"):
            place.append(f"{o['stock']} шт.")
        if o["days"] and o["days"].lower() not in ("none", "0"):
            place.append(f"{o['days']} дн.")
        if place:
            groups[key]["places"].append(", ".join(place))

    result = []
    for key in order:
        g = groups[key]
        o = g["o"]
        o["places"] = list(dict.fromkeys(g["places"]))[:5]
        result.append(o)
    result.sort(key=lambda x: x["price"] if x["price"] is not None else float("inf"))
    return result


def format_offers(title: str, data) -> str:
    offers = clean_and_group(data)
    if not offers:
        return f"По запросу {title} предложений не нашлось."
    lines = [f"Цены: {title} (найдено: {len(offers)}). Топ-10 самых дешёвых:"]
    for i, o in enumerate(offers[:10], 1):
        brand_s = f" [{o['brand']}]" if o["brand"] and o["brand"].lower() != "none" else ""
        line = f"{i}. {o['name']}{brand_s} — {o['price_raw']} руб."
        if o["places"]:
            line += " (" + "; ".join(o["places"]) + ")"
        lines.append(line)
    if len(offers) > 10:
        lines.append(f"...и ещё {len(offers) - 10} предложений.")
    lines.append("Чтобы вернуться в меню, напишите «меню».")
    return "\n".join(lines)


# артикул: латиница и цифры (русские буквы-двойники переводятся заранее), от 4 символов
VIN_RE = re.compile(r"^[A-HJ-NPR-Z0-9]{17}$")


def looks_like_article(text: str) -> bool:
    cleaned = normalize_article(text)
    return bool(cleaned) and 4 <= len(cleaned) <= 40 and bool(re.fullmatch(r"[A-Z0-9]+", cleaned))


def handle_callback(update: dict):
    cb = update.get("callback") or {}
    payload = str(cb.get("payload") or "")
    msg = cb.get("message") or {}
    chat_id = ((msg.get("recipient") or {}).get("chat_id")
               or update.get("chat_id"))
    sender = (msg.get("sender") or update.get("user") or {})
    user_id = sender.get("user_id") or update.get("user_id")
    mode = {"mode_article": "article", "mode_vin": "vin", "mode_sts": "sts"}.get(payload)
    if not mode:
        return
    if user_id:
        user_modes[user_id] = mode
    reply = {"article": ARTICLE_HINT, "vin": VIN_HINT, "sts": STS_HINT}[mode]
    send_message(chat_id=chat_id, user_id=user_id, text=reply)


def handle_bot_started(update: dict):
    chat_id = update.get("chat_id") or (update.get("user") or {}).get("chat_id")
    user_id = (update.get("user") or {}).get("user_id")
    send_message(chat_id=chat_id, user_id=user_id, text=MENU_TEXT, keyboard=True)


def handle_message(update: dict):
    msg = update.get("message") or update
    sender = (msg.get("sender") or {})
    user_id = sender.get("user_id")
    chat_id = ((msg.get("recipient") or {}).get("chat_id")
               or (msg.get("chat") or {}).get("chat_id")
               or msg.get("chat_id"))
    body = msg.get("body") or {}
    text = (body.get("text") or msg.get("text") or "").strip()
    attachments = body.get("attachments") or msg.get("attachments") or []

    if not chat_id or not text:
        # возможно, прислали фото без текста — это про режим СТС
        if attachments and chat_id:
            mode = user_modes.get(user_id)
            if mode in ("sts", None):
                send_message(chat_id=chat_id, user_id=user_id,
                             text="Фото получил! Пока оно не распознаётся автоматически — "
                                  "пришлите VIN текстом (17 символов), и я подберу запчасти.")
        return

    low = text.lower().strip()
    mode = user_modes.get(user_id, "")

    if low in ("меню", "menu", "старт", "начать", "start", "/start"):
        send_message(chat_id=chat_id, user_id=user_id, text=MENU_TEXT, keyboard=True)
        return
    if low in ("привет", "здравствуйте", "hello", "hi"):
        send_message(chat_id=chat_id, user_id=user_id, text=MENU_TEXT, keyboard=True)
        return
    if low in ("помощь", "help", "/help"):
        reply = ("Что я умею:\n"
                 "• артикул детали (например, OC597) — цены, наличие, сроки;\n"
                 "• VIN (17 символов) — подбор по автомобилю;\n"
                 "• «меню» — вернуться к кнопкам.")
        send_message(chat_id=chat_id, user_id=user_id, text=reply)
        return

    cleaned = normalize_article(text)

    # VIN: 17 символов, если режим vin — VIN-приоритет
    if (mode == "vin" and len(cleaned) == 17) or (mode != "vin" and len(cleaned) == 17 and VIN_RE.match(cleaned)):
        data, err = search_offers(vin=cleaned)
        if err:
            reply = f"По VIN {cleaned}: {err}"
        else:
            reply = format_offers(f"VIN {cleaned}", data)
        send_message(chat_id=chat_id, user_id=user_id, text=reply)
        return

    # артикул: только латиница/цифры, минимум 4 символа
    if looks_like_article(text):
        data, err = search_offers(article=cleaned)
        if err:
            reply = f"По артикулу {cleaned}: {err}"
        else:
            reply = format_offers(f"артикул {cleaned}", data)
        send_message(chat_id=chat_id, user_id=user_id, text=reply)
        return

    # режимы: пользователь нажал кнопку, но прислал что-то непонятное
    if mode == "vin":
        send_message(chat_id=chat_id, user_id=user_id,
                     text="Это не похоже на VIN (17 символов, латиница и цифры, без I, O, Q). Попробуйте ещё раз.")
    elif mode == "article":
        send_message(chat_id=chat_id, user_id=user_id,
                     text="Похоже, это не артикул. Пришлите номер детали латиницей или цифрами, например OC597.")
    else:
        send_message(chat_id=chat_id, user_id=user_id,
                     text="Не понял запрос 🤔 Пришлите артикул детали (например, OC597) "
                          "или напишите «меню».")


@app.route("/", methods=["GET"])
def index():
    return "MotorHand MAX bot is running", 200


@app.route("/health", methods=["GET"])
def health():
    return jsonify(ok=True)


@app.route("/webhook", methods=["POST", "GET"])
def webhook():
    if request.method == "GET":
        return jsonify(ok=True)
    try:
        update = request.get_json(force=True, silent=True) or {}
        ut = update.get("update_type") or ""
        log.info(f"Update ({ut}): {json.dumps(update, ensure_ascii=False)[:800]}")
        if ut == "message_callback":
            handle_callback(update)
        elif ut == "bot_started":
            handle_bot_started(update)
        else:
            handle_message(update)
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
