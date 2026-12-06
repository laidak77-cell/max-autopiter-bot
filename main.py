
# -*- coding: utf-8 -*-
"""
MAX-бот подбора автозапчастей MotorHand.
Транспорт: platform-api2.max.ru, токен в заголовке Authorization (без Bearer),
с автоматическим фолбэком на "Bearer <token>" при 401.
Логика: меню при старте (bot_started), inline-кнопки, поиск по артикулу,
прямые предложения первыми, аналоги по команде "аналоги", группировка складов.
"""

import os
import re
import json
import logging
import threading

import requests
from flask import Flask, request, jsonify

# ---------------------------------------------------------------- settings

MAX_TOKEN = (os.environ.get("MAX_TOKEN") or "").strip()
MHBOT_URL = (os.environ.get("MHBOT_URL") or "https://motorhand.ru/wp-json/mhbot/v1/offers").strip()
MHBOT_TOKEN = (os.environ.get("MHBOT_TOKEN") or "").strip()
PUBLIC_URL = (os.environ.get("RENDER_EXTERNAL_URL") or os.environ.get("PUBLIC_URL") or "").strip().rstrip("/")
PORT = int(os.environ.get("PORT") or "8080")

MAX_API = "https://platform-api2.max.ru"

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s: %(message)s")
log = logging.getLogger("bot")

app = Flask(__name__)

# chat_id -> {"mode": "article|vin|photo", "last": {"article":..., "direct":[...], "analogs":[...]}}
STATE = {}

# ---------------------------------------------------------------- max api

_auth_bearer = {"on": False}


def _auth_header():
    return "Bearer " + MAX_TOKEN if _auth_bearer["on"] else MAX_TOKEN


def max_request(method, path, params=None, payload=None):
    """Запрос к MAX API: сначала plain Authorization, при 401 — Bearer."""
    headers = {"Content-Type": "application/json", "Authorization": _auth_header()}
    r = requests.request(method, MAX_API + path, params=params or {}, json=payload,
                         headers=headers, timeout=20)
    if r.status_code == 401:
        _auth_bearer["on"] = True
        headers["Authorization"] = _auth_header()
        r = requests.request(method, MAX_API + path, params=params or {}, json=payload,
                             headers=headers, timeout=20)
    log.info("MAX API %s (%s) -> %s %s", path, "bearer" if _auth_bearer["on"] else "plain",
             r.status_code, r.text[:200])
    return r


def send_text(chat_id, text, buttons=None):
    body = {"text": text}
    if buttons:
        body["attachments"] = [{"type": "inline_keyboard",
                                "payload": {"buttons": buttons}}]
    return max_request("POST", "/messages",
                       params={"chat_id": chat_id}, payload=body)


MENU_BUTTONS = [
    [
        {"type": "callback", "text": "🔍 По артикулу", "payload": "mode:article"},
        {"type": "callback", "text": "🚗 По VIN", "payload": "mode:vin"},
    ],
    [
        {"type": "callback", "text": "📷 Фото СТС", "payload": "mode:photo"},
    ],
]

MENU_TEXT = (
    "Привет! Я бот подбора автозапчастей MotorHand. 🚗\n\n"
    "Найду цены, наличие и сроки поставки. "
    "Выберите способ поиска кнопкой ниже — или просто пришлите артикул детали "
    "(например, OC597)."
)


def send_menu(chat_id):
    send_text(chat_id, MENU_TEXT, MENU_BUTTONS)


# ---------------------------------------------------------------- helpers

CYR2LAT = str.maketrans({
    "А": "A", "В": "B", "Е": "E", "К": "K", "М": "M", "Н": "H",
    "О": "O", "Р": "P", "С": "C", "Т": "T", "У": "Y", "Х": "X",
    "а": "A", "в": "B", "е": "E", "к": "K", "м": "M", "н": "H",
    "о": "O", "р": "P", "с": "C", "т": "T", "у": "Y", "х": "X",
})

ART_RE = re.compile(r"^[A-Z0-9][A-Z0-9\-_/]{3,19}$")
VIN_RE = re.compile(r"^[A-HJ-NPR-Z0-9]{17}$")


def normalize_article(text):
    """'  оС597 ' -> 'OC597'; возвращает None, если на артикул не похоже."""
    s = (text or "").strip().upper().translate(CYR2LAT)
    s = re.sub(r"\s+", "", s)
    if ART_RE.match(s):
        return s
    return None


def is_vin(text):
    return bool(VIN_RE.match((text or "").strip().upper()))


def fmt_price(v):
    try:
        p = float(str(v).replace(",", ".").replace(" ", ""))
    except (TypeError, ValueError):
        return str(v)
    s = f"{p:,.2f}".replace(",", " ").replace(".", ",")
    return s + " \u20bd"


def group_offers(offers):
    """Склеивает одинаковые позиции, собирая склады в одну строку."""
    grouped = {}
    for o in offers:
        key = (o.get("brand", ""), o.get("number", ""), o.get("name", ""),
               str(o.get("price", "")))
        wh = o.get("warehouse", "")
        line = f"{o.get('stock', '')} шт. {o.get('days', '')} дн."
        if wh:
            line += " (" + wh + ")"
        g = grouped.setdefault(key, {"offer": o, "warehouses": []})
        g["warehouses"].append(line)
    out = []
    for g in grouped.values():
        o = g["offer"]
        out.append({
            "brand": o.get("brand", ""), "number": o.get("number", ""),
            "name": o.get("name", ""), "price": o.get("price", ""),
            "stocks": g["warehouses"],
        })
    return out


def price_sort(o):
    try:
        return float(str(o.get("price", "0")).replace(",", ".").replace(" ", ""))
    except (TypeError, ValueError):
        return float("inf")


def split_direct_analogs(data, article):
    """Понимает оба формата двери: {direct, analogs} и {offers}."""
    direct = data.get("direct") if isinstance(data, dict) else None
    analogs = data.get("analogs") if isinstance(data, dict) else None
    if direct is None and analogs is None:
        offers = data.get("offers", []) if isinstance(data, dict) else []
        norm = article.upper()
        direct, analogs = [], []
        for o in offers:
            num = str(o.get("number", "")).upper().replace(" ", "")
            (direct if num == norm else analogs).append(o)
    direct = sorted(direct or [], key=price_sort)
    analogs = sorted(analogs or [], key=price_sort)
    return direct, analogs


def fetch_prices(article):
    r = requests.get(MHBOT_URL, params={"article": article, "token": MHBOT_TOKEN},
                     timeout=30)
    log.info("Price API -> %s %s", r.status_code, r.text[:200])
    if r.status_code != 200:
        return None
    data = r.json()
    if not data.get("ok"):
        return data
    direct, analogs = split_direct_analogs(data, article)
    return {"direct": direct, "analogs": analogs}


def format_offers(header, rows, limit):
    lines = [header]
    for i, o in enumerate(group_offers(rows)[:limit], 1):
        lines.append(
            f"{i}. {o['name']} [{o['brand']}] ({o['number']}) — {fmt_price(o['price'])}\n"
            "   " + "; ".join(o["stocks"])
        )
    return "\n".join(lines)


def answer_article(chat_id, article):
    st = STATE.setdefault(chat_id, {})
    st["mode"] = "article"
    if not article:
        send_text(chat_id, "🔍 Пришлите артикул детали (например, OC597) — покажу цены, наличие и сроки.")
        return
    try:
        result = fetch_prices(article)
    except Exception as e:  # noqa: BLE001
        log.exception("price fetch failed")
        send_text(chat_id, f"По артикулу {article}: сервис цен недоступен ({e}). Попробуйте чуть позже.")
        return
    if result is None:
        send_text(chat_id, f"По артикулу {article}: сервис цен ответил ошибкой. Попробуйте чуть позже.")
        return
    if result.get("error"):
        send_text(chat_id, f"По артикулу {article}: сервис цен ответил: {result['error']}.")
        return
    direct, analogs = result["direct"], result["analogs"]
    st["last"] = {"article": article, "direct": direct, "analogs": analogs}
    if direct:
        head = f"Точные предложения по номеру {article}: {len(direct)}. Топ-{min(len(direct), 10)} дешёвых:"
        text = format_offers(head, direct, 10)
        if analogs:
            best = analogs[0]
            text += (f"\n\nЕсть ещё {len(analogs)} аналогов от "
                     f"{fmt_price(best.get('price'))} ({best.get('brand', '')}) — "
                     "напишите «аналоги», чтобы посмотреть.")
    elif analogs:
        text = (f"Прямых предложений по номеру {article} сейчас нет.\n"
                f"Нашлось {len(analogs)} аналогов, самый дешёвый: "
                f"{analogs[0].get('name', '')} [{analogs[0].get('brand', '')}] "
                f"({analogs[0].get('number', '')}) — {fmt_price(analogs[0].get('price'))}.\n"
                "Напишите «аналоги», чтобы показать топ-5.")
    else:
        text = f"По номеру {article} сейчас ничего не нашлось. Попробуйте другой артикул."
    text += "\n\nЧтобы вернуться в меню, напишите «меню»."
    send_text(chat_id, text)


def answer_analogs(chat_id):
    st = STATE.get(chat_id) or {}
    last = st.get("last")
    if not last or not last.get("analogs"):
        send_text(chat_id, "Сначала пришлите артикул — потом покажу аналоги.")
        return
    send_text(chat_id, format_offers(f"Аналоги для {last['article']}, топ-5 дешёвых:",
                                     last["analogs"], 5) +
              "\n\nЧтобы вернуться в меню, напишите «меню».")


# ---------------------------------------------------------------- callbacks

def parse_callback(raw):
    """payload может быть 'mode:article', 'mode_article', JSON или вложенным."""
    def dig(p):
        if p is None:
            return None
        if isinstance(p, dict):
            if "mode" in p:
                return f"mode:{p['mode']}"
            for k in ("payload", "button", "data", "value"):
                if k in p:
                    r = dig(p[k])
                    if r:
                        return r
            return None
        if isinstance(p, str):
            s = p.strip()
            if s.startswith("{"):
                try:
                    return dig(json.loads(s))
                except ValueError:
                    pass
            if s.startswith("mode:"):
                return s
            if s.startswith("mode_"):
                return "mode:" + s[5:]
            return None
        return None
    return dig(raw)


def handle_callback(chat_id, payload):
    log.info("Callback payload: %r", payload)
    act = parse_callback(payload)
    mode = act.split(":", 1)[1] if act and ":" in act else ""
    if mode == "article":
        STATE.setdefault(chat_id, {})["mode"] = "article"
        send_text(chat_id, "🔍 Пришлите артикул детали (например, OC597) — покажу цены, наличие и сроки.")
    elif mode == "vin":
        STATE.setdefault(chat_id, {})["mode"] = "vin"
        send_text(chat_id, "🚗 Пришлите VIN вашего автомобиля — это 17 символов (буквы и цифры, без I, O, Q).")
    elif mode == "photo":
        STATE.setdefault(chat_id, {})["mode"] = "photo"
        send_text(chat_id, "📷 Пришлите фото СТС или ПТС — я вытащу из него VIN и подберу запчасти. "
                           "Пока фото не распознаётся автоматически: если знаете VIN, пришлите его текстом.")
    else:
        log.info("Callback payload не распознан: %r", payload)
        send_menu(chat_id)


def handle_message(chat_id, text):
    t = (text or "").strip()
    low = t.lower()
    st = STATE.setdefault(chat_id, {})

    if low in ("привет", "меню", "старт", "start", "hello", "hi", "начать"):
        send_menu(chat_id)
        return
    if low == "аналоги":
        answer_analogs(chat_id)
        return

    if is_vin(t):
        send_text(chat_id, "🚗 По VIN поиск пока не подключён: подберу по артикулу. "
                           "Пришлите артикул детали (например, OC597) — покажу цены, наличие и сроки.")
        return

    art = normalize_article(t)
    if art:
        answer_article(chat_id, art)
        return

    if st.get("mode") == "vin":
        send_text(chat_id, "Это не похоже на VIN: нужно ровно 17 символов (буквы и цифры, без I, O, Q). "
                           "Или напишите «меню».")
        return

    send_text(chat_id, "Не понял запрос 🤔\nПришлите артикул детали (например, OC597) "
                       "или напишите «меню», чтобы выбрать способ поиска.")


# ---------------------------------------------------------------- webhook

@app.route("/healthz")
def healthz():
    return jsonify(ok=True)


@app.route("/webhook", methods=["POST"])
def webhook():
    try:
        update = request.get_json(force=True, silent=True) or {}
        log.info("Update (%s): %s", update.get("update_type") or update.get("type"),
                 json.dumps(update, ensure_ascii=False)[:500])

        utype = update.get("update_type") or update.get("type") or ""

        if utype == "bot_started":
            chat = (update.get("chat") or update.get("chat_id"))
            chat_id = chat.get("chat_id") if isinstance(chat, dict) else chat
            if chat_id is not None:
                send_menu(int(chat_id) if str(chat_id).isdigit() else chat_id)
            return jsonify(ok=True)

        if utype == "message_callback":
            cb = update.get("callback") or update
            payload = cb.get("payload")
            chat = cb.get("chat") or update.get("chat")
            chat_id = chat.get("chat_id") if isinstance(chat, dict) else cb.get("chat_id")
            if chat_id is not None:
                handle_callback(chat_id, payload)
            return jsonify(ok=True)

        message = update.get("message") or {}
        body = message.get("body") or message
        chat = message.get("recipient") or {}
        chat_id = chat.get("chat_id")
        text = body.get("text") or ""
        sender = (message.get("sender") or {}).get("user_id")
        if chat_id is None and sender is not None:
            chat_id = sender
        if chat_id is not None and text:
            handle_message(chat_id, text)
        return jsonify(ok=True)
    except Exception:  # noqa: BLE001
        log.exception("webhook error")
        return jsonify(ok=True)


# ---------------------------------------------------------------- startup

def register_webhook():
    log.info("Сервис цен: URL=%s токен=%s...", MHBOT_URL, (MHBOT_TOKEN or "ПУСТО!")[:4])
    if not MAX_TOKEN:
        log.error("MAX_TOKEN не задан!")
        return
    try:
        r = max_request("GET", "/me")
        if r.status_code == 200:
            log.info("Token OK")
    except Exception:  # noqa: BLE001
        log.exception("me check failed")
    if not PUBLIC_URL:
        log.warning("RENDER_EXTERNAL_URL не задан — вебхук не регистрирую")
        return
    try:
        r = max_request("POST", "/subscriptions", params={"url": PUBLIC_URL + "/webhook",
                                                          "update_types": "message_created,message_callback,bot_started"})
        log.info("Webhook register: %s %s", r.status_code, r.text[:200])
    except Exception:  # noqa: BLE001
        log.exception("webhook register failed")


threading.Thread(target=register_webhook, daemon=True).start()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=PORT)
