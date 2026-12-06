# -*- coding: utf-8 -*-
"""
MotorHand MAX bot - цены автозапчастей с motorhand.ru.
API MAX: https://platform-api2.max.ru
Токен MAX - в заголовке Authorization БЕЗ Bearer.
Токен сервиса цен - параметром ?token=... (проверено браузерным тестом).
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

# режимы ожидания ввода: user_id -> "article" | "vin" | "photo"
USER_MODE = {}


def max_api(method: str, payload: dict = None, http_get: bool = False, query: dict = None):
    url = f"{API_URL}/{method}"
    base_headers = {"Content-Type": "application/json"}

    def attempt(auth_value: str, verify: bool):
        headers = dict(base_headers)
        headers["Authorization"] = auth_value
        if http_get:
            return session.get(url, headers=headers, params=query, timeout=15, verify=verify)
        return session.post(url, json=payload or {}, headers=headers, params=query,
                            timeout=15, verify=verify)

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
    r = max_api("me", http_get=True)
    if r is not None and r.status_code == 200:
        try:
            info = r.json()
            log.info(f"Token OK. Bot: {info.get('name') or info.get('first_name')} (id={info.get('user_id')})")
        except Exception:
            log.info("Token OK (200)")
    else:
        log.info("Token check failed - см. строку MAX API me выше")


# ---------- Сервис цен ----------

def normalize_number(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", (s or "").upper()).translate(
        str.maketrans({"О": "O", "Е": "E", "А": "A", "Р": "P", "Н": "H",
                       "К": "K", "Х": "X", "С": "C", "В": "B", "М": "M", "Т": "T"}))


def cyrillic_to_latin(s: str) -> str:
    table = str.maketrans({"О": "O", "о": "o", "Е": "E", "е": "e", "А": "A", "а": "a",
                           "Р": "P", "р": "p", "Н": "H", "н": "h", "К": "K", "к": "k",
                           "Х": "X", "х": "x", "С": "C", "с": "c", "В": "B", "в": "b",
                           "М": "M", "м": "m", "Т": "T", "т": "t"})
    return (s or "").translate(table)


def search_offers(article: str = "", vin: str = ""):
    try:
        params = {"token": MHBOT_TOKEN}
        if article:
            params["article"] = article
        if vin:
            params["vin"] = vin
        r = requests.get(MHBOT_URL, params=params, timeout=25)
        if r.status_code == 401:
            return None, "401: дверь не приняла токен"
        if r.status_code != 200:
            return None, f"сервис цен ответил кодом {r.status_code}"
        data = r.json()
        if isinstance(data, dict):
            if data.get("ok") is False:
                return None, f"дверь вернула ошибку: {data.get('error', 'неизвестно')}"
            data = data.get("offers") or data.get("data") or data.get("rows") or []
        if not data:
            return None, "предложений не нашлось"
        return data, None
    except Exception as e:
        return None, f"ошибка запроса к сайту: {e}"


def parse_offers(data):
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
        number = item.get("number") or item.get("article") or ""
        try:
            price_val = float(re.sub(r"[^\d.,]", "", str(price)).replace(",", "."))
        except Exception:
            price_val = None
        offers.append({"name": str(name), "brand": str(brand), "price": price_val,
                       "price_raw": str(price), "stock": str(stock), "days": str(days),
                       "warehouse": str(warehouse), "number": str(number)})
    return offers


def group_offers(offers):
    """Склеивает предложения с одинаковыми названием/брендом/ценой/номером."""
    grouped = {}
    order = []
    for o in offers:
        key = (o["number"].strip().upper(), o["brand"].strip().lower(),
               o["name"].strip().lower(), o["price_raw"])
        if key not in grouped:
            grouped[key] = {"item": o, "places": []}
            order.append(key)
        if o["stock"].lower() not in ("none", "", "0") or o["warehouse"]:
            grouped[key]["places"].append((o["warehouse"], o["stock"], o["days"]))
    return [grouped[k] for k in order]


def format_places(places):
    parts = []
    for wh, stock, days in places:
        bits = []
        if wh and wh.lower() not in ("none", ""):
            bits.append(wh)
        if stock and stock.lower() not in ("none", "", "0"):
            bits.append(f"{stock} шт.")
        if days and days.lower() not in ("none", "0"):
            bits.append(f"{days} дн.")
        if bits:
            parts.append(" ".join(bits))
    return "; ".join(parts)


def format_offers(article: str, data) -> str:
    offers = parse_offers(data)
    if not offers:
        return f"По артикулу {article} предложений не нашлось."

    requested = normalize_number(article)
    exact = [o for o in offers if normalize_number(o["number"]) == requested and requested]
    analogs = [o for o in offers if normalize_number(o["number"]) != requested]

    log.info(f"Фильтр номера: точных {len(exact)}, аналогов {len(analogs)} из {len(offers)}")

    if exact:
        exact.sort(key=lambda x: x["price"] if x["price"] is not None else float("inf"))
        lines = [f"По артикулу {article} точных предложений: {len(exact)}. Топ-10 дешёвых:"]
        for i, g in enumerate(group_offers(exact)[:10], 1):
            o = g["item"]
            brand_s = f" [{o['brand']}]" if o["brand"] else ""
            line = f"{i}. {o['name']}{brand_s} - {o['price_raw']} руб."
            pl = format_places(g["places"])
            if pl:
                line += f" ({pl})"
            lines.append(line)
        lines.append("Чтобы вернуться в меню, напишите «меню».")
        return "\n".join(lines)

    analogs.sort(key=lambda x: x["price"] if x["price"] is not None else float("inf"))
    if not analogs:
        return f"По артикулу {article} предложений не нашлось."
    # группируем аналоги по номеру и бренду, берём самые дешёвые группы
    groups = {}
    order = []
    for o in analogs:
        key = (o["number"].strip().upper(), o["brand"].strip().lower())
        if key not in groups:
            groups[key] = {"item": o, "places": []}
            order.append(key)
        if o["stock"].lower() not in ("none", "", "0") or o["warehouse"]:
            groups[key]["places"].append((o["warehouse"], o["stock"], o["days"]))
    lines = [f"Прямых предложений по номеру {article} сейчас нет. Самые дешёвые аналоги:"]
    for i, k in enumerate(order[:10], 1):
        o = groups[k]["item"]
        brand_s = f" [{o['brand']}]" if o["brand"] else ""
        num_s = f" ({o['number']})" if o["number"] else ""
        line = f"{i}. {o['name']}{brand_s}{num_s} - {o['price_raw']} руб."
        pl = format_places(groups[k]["places"])
        if pl:
            line += f" ({pl})"
        lines.append(line)
    if len(order) > 10:
        lines.append(f"...и ещё {len(order) - 10} аналогов.")
    lines.append("Чтобы вернуться в меню, напишите «меню».")
    return "\n".join(lines)


ARTICLE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9\-_. ]{3,39}$")
VIN_RE = re.compile(r"^[A-HJ-NPR-Z0-9]{17}$")


# ---------- Кнопки и меню ----------

MENU_KEYBOARD = {
    "type": "inline_keyboard",
    "payload": {
        "buttons": [
            [
                {"type": "callback", "text": "🔍 По артикулу", "payload": "mode_article"},
                {"type": "callback", "text": "🚗 По VIN", "payload": "mode_vin"},
            ],
            [
                {"type": "callback", "text": "📷 Фото СТС", "payload": "mode_photo"},
            ],
        ]
    },
}


def menu_text():
    return ("Привет! Я бот подбора автозапчастей MotorHand. 🚗\n\n"
            "Найду цены, наличие и сроки поставки.\n"
            "Выберите способ поиска кнопкой ниже — или просто пришлите артикул детали "
            "(например, OC597).")


def send_menu(chat_id: str):
    max_api("messages", {"text": menu_text(), "attachments": [MENU_KEYBOARD]},
            query={"chat_id": chat_id})
    log.info(f"Меню отправлено в чат {chat_id}")


def extract_chat_id(update: dict):
    cb = update.get("message_callback") or {}
    if cb:
        msg = cb.get("message") or {}
        cid = (msg.get("recipient") or {}).get("chat_id") or (msg.get("chat") or {}).get("chat_id")
        return cid
    msg = update.get("message") or update
    return ((msg.get("recipient") or {}).get("chat_id")
            or (msg.get("chat") or {}).get("chat_id")
            or msg.get("chat_id"))


def extract_user_id(update: dict):
    cb = update.get("message_callback") or {}
    if cb:
        sender = (cb.get("user") or {})
        return sender.get("user_id") or cb.get("user_id")
    msg = update.get("message") or update
    return (msg.get("sender") or {}).get("user_id") or msg.get("user_id")


def extract_callback_payload(update: dict):
    cb = update.get("message_callback") or {}
    if not cb:
        return None
    return ((cb.get("callback") or {}).get("payload") or cb.get("payload"))


def handle_message(update: dict):
    update_type = update.get("update_type", "message_created")
    chat_id = extract_chat_id(update)
    user_id = extract_user_id(update)
    if not chat_id:
        return

    if update_type == "bot_started":
        send_menu(chat_id)
        return

    if update_type == "message_callback":
        payload = extract_callback_payload(update)
        if user_id:
            USER_MODE[user_id] = {"mode_article": "article", "mode_vin": "vin",
                                  "mode_photo": "photo"}.get(payload)
        prompts = {
            "mode_article": "🔍 Пришлите артикул детали (например, OC597) — покажу цены, наличие и сроки.",
            "mode_vin": "🚗 Пришлите VIN вашего автомобиля — это 17 символов (буквы и цифры, без I, O, Q).",
            "mode_photo": "📷 Пришлите фото СТС или ПТС — я вытащу из него VIN и подберу запчасти. Пока фото не распознаётся автоматически: если знаете VIN, пришлите его текстом.",
        }
        if payload in prompts:
            max_api("messages", {"text": prompts[payload]}, query={"chat_id": chat_id})
        return

    # обычное сообщение
    msg = update.get("message") or update
    body = msg.get("body") or {}
    text = (body.get("text") or msg.get("text") or "").strip()
    low = text.lower().strip()

    if low in ("привет", "здравствуйте", "hello", "hi", "start", "/start", "начать", "меню"):
        USER_MODE.pop(user_id, None)
        send_menu(chat_id)
        return

    if low in ("помощь", "help", "/help"):
        max_api("messages", {"text": ("Я ищу цены по артикулу (например, OC597), по VIN "
                                      "и по фото СТС/ПТС. Напишите «меню», чтобы вернуться к кнопкам.")},
                query={"chat_id": chat_id})
        return

    mode = USER_MODE.get(user_id)

    # фото/вложение
    if body.get("attachments") or msg.get("attachments"):
        max_api("messages", {"text": "📷 Фото пока не распознаётся автоматически. Если знаете VIN — пришлите его текстом, или введите артикул детали (например, OC597)."},
                query={"chat_id": chat_id})
        return

    if mode == "vin":
        vin_up = cyrillic_to_latin(text).upper().replace(" ", "")
        if VIN_RE.match(vin_up):
            USER_MODE.pop(user_id, None)
            data, err = search_offers(vin=vin_up)
            if err:
                reply = f"По VIN {vin_up}: {err}"
            else:
                reply = format_offers(vin_up, data)
            max_api("messages", {"text": reply}, query={"chat_id": chat_id})
        else:
            max_api("messages", {"text": "🚗 Это не похоже на VIN. VIN — это ровно 17 символов: буквы и цифры, без I, O и Q. Или напишите «меню»."},
                    query={"chat_id": chat_id})
        return

    if mode == "photo":
        max_api("messages", {"text": "📷 Жду фото СТС или ПТС. Пока фото не распознаётся автоматически: пришлите VIN текстом (17 символов) или артикул (например, OC597)."},
                query={"chat_id": chat_id})
        return

    # без режима: артикул?
    candidate = cyrillic_to_latin(text).strip()
    if ARTICLE_RE.match(candidate) and any(ch.isdigit() for ch in candidate):
        USER_MODE.pop(user_id, None)
        article = normalize_number(candidate.replace(" ", ""))
        data, err = search_offers(article=article)
        if err:
            reply = f"По артикулу {article}: {err}"
        else:
            reply = format_offers(article, data)
        max_api("messages", {"text": reply}, query={"chat_id": chat_id})
    elif len(text) >= 4:
        max_api("messages", {"text": "Не понял запрос 🤔 Пришлите артикул детали (например, OC597) или напишите «меню»."},
                query={"chat_id": chat_id})
    else:
        max_api("messages", {"text": "Не понял запрос 🤔 Пришлите артикул детали (например, OC597) или напишите «меню»."},
                query={"chat_id": chat_id})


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
        log.info(f"Update ({update.get('update_type', '?')}): {json.dumps(update, ensure_ascii=False)[:600]}")
        handle_message(update)
    except Exception as e:
        log.info(f"Webhook handler error: {e}")
    return jsonify(ok=True)


def register_webhook():
    if not RENDER_EXTERNAL_URL:
        log.info("No RENDER_EXTERNAL_URL, skip webhook registration")
        return
    check_token()
    token_mask = (MHBOT_TOKEN[:4] + "..." if MHBOT_TOKEN else "ПУСТО!")
    log.info(f"Сервис цен: URL={MHBOT_URL}, токен={token_mask}")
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
