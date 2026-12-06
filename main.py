# -*- coding: utf-8 -*-
"""MAX-бот подбора автозапчастей: Railway -> дверь на motorhand.ru -> Autopiter.
Версия 7: транспорт возвращён к проверенному (который давал 'messages (plain) -> 200').
Логика: меню при старте, кнопки, прямые предложения первыми, аналоги по слову 'аналоги'.
"""

import os
import re
import json
import logging
import requests
from flask import Flask, request, jsonify

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("bot")

MAX_TOKEN = os.environ.get("MAX_TOKEN", "")
MH_URL = os.environ.get("MHBOT_URL", "https://motorhand.ru/wp-json/mhbot/v1/offers")
MH_TOKEN = os.environ.get("MHBOT_TOKEN", "")
BASE_URL = os.environ.get("RENDER_EXTERNAL_URL", "")
API = "https://botapi.max.ru"

last_analogs = {}  # chat_id -> список аналогов последнего запроса

app = Flask(__name__)

# ---------------------------------------------------------------- helper

def log_token_mask():
    t = MH_TOKEN or ""
    log.info("Сервис цен: URL=%s токен=%s", MH_URL, (t[:4] + "…") if t else "ПУСТО!")

def api_call(path, params=None, payload=None):
    params = dict(params or {})
    params["access_token"] = MAX_TOKEN
    url = API + path
    if payload is None:
        r = requests.get(url, params=params, timeout=15)
    else:
        r = requests.post(url, params=params, json=payload, timeout=15)
    log.info("MAX API %s -> %s %s", path, r.status_code, r.text[:160])
    return r

def send_message(chat_id, text, buttons=None):
    payload = {"chat_id": chat_id, "text": text}
    if buttons:
        payload["attachments"] = {"payload": {"buttons": [
            {"type": "callback", "text": t, "payload": p} for t, p in buttons
        ]}}
    api_call("/messages", payload=payload)

MENU = [
    ["🔍 По артикулу", "mode:article"],
    ["🚗 По VIN", "mode:vin"],
    ["📷 Фото СТС", "mode:photo"],
]

def send_menu(chat_id, extra=""):
    text = ("Привет! Я бот подбора автозапчастей MotorHand. 🚗\n\n"
            "Найду цены, наличие и сроки поставки. "
            "Выберите способ поиска кнопкой ниже — или просто пришлите артикул детали (например, OC597).")
    if extra:
        text = extra + "\n\n" + text
    send_message(chat_id, text, MENU)

# ---------------------------------------------------------------- цены

CYR2LAT = str.maketrans("АВСЕНКМРТХУОВ", "ABCEKMPTXHУOB".replace("У","Y").replace("О","O").replace("В","B"))

def norm_article(s):
    return re.sub(r"[^A-Z0-9]", "", (s or "").upper().translate(CYR2LAT))

def is_article(text):
    return bool(re.fullmatch(r"[A-Z0-9]{4,}", text))

def is_vin(text):
    if not re.fullmatch(r"[A-Z0-9]{17}", text):
        return False
    return not re.search(r"[IOQ]", text)

def fmt_price(p):
    try:
        v = float(str(p).replace(" ", "").replace(",", "."))
        return ("%g" % v) + " руб."
    except Exception:
        return str(p)

def fetch_offers(article):
    r = requests.get(MH_URL, params={"article": article, "token": MH_TOKEN}, timeout=20)
    log.info("Сервис цен -> %s %s", r.status_code, r.text[:200])
    if r.status_code != 200:
        return None, "сервис цен ответил кодом %s" % r.status_code
    try:
        data = r.json()
    except Exception:
        return None, "сервис цен вернул не-JSON"
    if not data.get("ok"):
        return None, "сервис цен: %s" % (data.get("error") or data.get("message") or "ошибка")
    return data, None

def group_offers(offers):
    groups = {}
    order = []
    for o in offers:
        key = (o.get("brand", ""), o.get("number", ""), o.get("name", ""), str(o.get("price", "")))
        if key not in groups:
            groups[key] = []
            order.append(key)
        wh = o.get("warehouse", "")
        st = o.get("stock", "")
        d = o.get("days", "")
        groups[key].append("%s %s шт. %s дн." % (wh, st, d) if wh else "%s шт. %s дн." % (st, d))
    out = []
    for key in order:
        brand, number, name, price = key
        title = "%s [%s]" % (name or "деталь", brand)
        if number:
            title += " (%s)" % number
        out.append((title, fmt_price(price), "; ".join(groups[key])))
    return out

def price_answer(chat_id, article):
    data, err = fetch_offers(article)
    if err:
        send_message(chat_id, "По артикулу %s: %s. Попробуйте позже." % (article, err))
        return
    direct = data.get("direct") or []
    analogs = data.get("analogs") or []
    if not direct and not analogs:
        offers = data.get("offers") or []
        # старый формат двери: делим сами по номеру
        direct = [o for o in offers if norm_article(o.get("number", "")) == norm_article(article)]
        analogs = [o for o in offers if o not in direct]
    def price_key(o):
        try:
            return float(str(o.get("price", "0")).replace(" ", "").replace(",", "."))
        except Exception:
            return 1e9
    direct.sort(key=price_key)
    analogs.sort(key=price_key)

    lines = []
    if direct:
        lines.append("По артикулу %s точных предложений: %d. Топ самых дешёвых:" % (article, len(direct)))
        for i, (title, price, wh) in enumerate(group_offers(direct[:10]), 1):
            lines.append("%d. %s - %s (%s)" % (i, title, price, wh))
    else:
        lines.append("Прямых предложений по номеру %s сейчас нет." % article)
    if analogs:
        last_analogs[chat_id] = analogs[:10]
        if direct:
            lines.append("Есть ещё %d аналогов от %s (%s) — напишите «аналоги», чтобы посмотреть топ-5."
                         % (len(analogs), fmt_price(analogs[0].get("price", "")), analogs[0].get("brand", "")))
        else:
            lines.append("Нашлось %d аналогов, самый дешёвый: %s [%s] (%s) — напишите «аналоги», чтобы показать топ-5."
                         % (len(analogs), analogs[0].get("name", ""), analogs[0].get("brand", ""), fmt_price(analogs[0].get("price", ""))))
    send_message(chat_id, "\n".join(lines))

def analogs_answer(chat_id):
    items = last_analogs.get(chat_id) or []
    if not items:
        send_message(chat_id, "Аналоги пока не запрашивались. Пришлите артикул — найду цены, потом напишите «аналоги».")
        return
    lines = ["Аналоги (топ-5 самых дешёвых):"]
    for i, (title, price, wh) in enumerate(group_offers(items[:5]), 1):
        lines.append("%d. %s - %s (%s)" % (i, title, price, wh))
    send_message(chat_id, "\n".join(lines))

# ---------------------------------------------------------------- webhook

@app.route("/webhook", methods=["POST"])
def webhook():
    try:
        upd = request.get_json(force=True, silent=True) or {}
        log.info("Update (%s): %s", upd.get("update_type") or upd.get("type"),
                 json.dumps(upd, ensure_ascii=False)[:300])
        ut = upd.get("update_type") or upd.get("type")

        if ut == "bot_started":
            chat = (upd.get("chat") or {})
            send_menu(chat.get("chat_id"))
            return jsonify({"ok": True})

        if ut == "message_callback":
            log.info("Callback payload: %s", json.dumps(upd.get("payload") or upd.get("callback") or {}, ensure_ascii=False)[:200])
            pl = upd.get("payload") or {}
            data = pl.get("payload") if isinstance(pl, dict) else pl
            cmd = (data.get("payload") if isinstance(data, dict) else data) or ""
            cmd = str(cmd)
            if cmd.startswith("mode:"):
                cmd = cmd[5:]
            chat_id = (upd.get("chat") or {}).get("chat_id") or upd.get("chat_id")
            if cmd == "article":
                send_message(chat_id, "🔍 Пришлите артикул детали (например, OC597) — покажу цены, наличие и сроки.")
            elif cmd == "vin":
                send_message(chat_id, "🚗 Пришлите VIN вашего автомобиля — это 17 символов (буквы и цифры, без I, O, Q).")
            elif cmd == "photo":
                send_message(chat_id, "📷 Пришлите фото СТС или ПТС — я вытащу из него VIN и подберу запчасти.\n"
                                      "Пока фото не распознаётся автоматически: если знаете VIN, пришлите его текстом.")
            return jsonify({"ok": True})

        if ut == "message_created":
            msg = upd.get("message") or {}
            body = msg.get("body") or {}
            chat_id = (msg.get("recipient") or {}).get("chat_id")
            text = (body.get("text") or "").strip()
            if body.get("attachments") and not text:
                send_message(chat_id, "📷 Фото пока не распознаю автоматически. Пришлите VIN текстом — 17 символов.")
                return jsonify({"ok": True})
            t = text.lower()
            if t in ("привет", "start", "/start", "начать"):
                send_menu(chat_id)
            elif t == "меню":
                send_menu(chat_id, "Возвращаю меню.")
            elif t == "помощь":
                send_message(chat_id, "Что я умею:\n• артикул — покажу цены и сроки\n• VIN — подбор по автомобилю\n• «аналоги» — cheaper-варианты последнего запроса\n• «меню» — вернуть кнопки")
            elif t == "аналоги":
                analogs_answer(chat_id)
            elif is_vin(norm_article(text)):
                send_message(chat_id, "🚗 По VIN %s пока поиск не подключён — пришлите артикул детали (например, OC597)." % text.upper())
            else:
                na = norm_article(text)
                if is_article(na):
                    price_answer(chat_id, na)
                else:
                    send_message(chat_id, "Не понял запрос 🤔 Пришлите артикул детали (например, OC597) или напишите «меню».")
        return jsonify({"ok": True})
    except Exception as e:
        log.exception("webhook error: %s", e)
        return jsonify({"ok": True})

@app.route("/", methods=["GET"])
def index():
    return "bot ok", 200

def register_webhook():
    if not BASE_URL:
        log.warning("RENDER_EXTERNAL_URL не задан — вебхук не регистрирую")
        return
    r = api_call("/subscriptions", payload={"url": BASE_URL + "/webhook"})
    log.info("Webhook register: %s", r.status_code)

if __name__ == "__main__":
    log_token_mask()
    register_webhook()
    log.info("Bot started")
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8080)))
