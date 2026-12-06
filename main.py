# -*- coding: utf-8 -*-
"""MAX-бот подбора автозапчастей MotorHand (Railway + Flask). Версия 6."""
import os, re, json, logging
import requests
from flask import Flask, request

MAX_TOKEN = os.environ.get("MAX_TOKEN", "").strip()
MHBOT_URL = os.environ.get("MHBOT_URL", "").strip().rstrip("/")
MHBOT_TOKEN = os.environ.get("MHBOT_TOKEN", "").strip()
API = "https://botapi.max.ru"

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("bot")

app = Flask(__name__)

MODES = {}   # chat_id -> "article" | "vin" | "photo"
LASTQ = {}   # chat_id -> последний артикул (для команды «аналоги»)

RU_LAT = str.maketrans("АВСЕКМНОРСТУХ", "ABCEKMHOPCTYX")

def norm_article(s):
    return (s or "").strip().upper().translate(RU_LAT).replace(" ", "").replace("-", "")

MENU_TEXT = ("Привет! Я бот подбора автозапчастей MotorHand. 🚗\n\n"
             "Найду цены, наличие и сроки поставки. Выберите способ поиска кнопкой ниже — "
             "или просто пришлите артикул детали (например, OC597).")

HELP_TEXT = ("Что я умею:\n"
             "• артикул (например, OC597) — цены и наличие\n"
             "• VIN (17 символов) — подбор по автомобилю\n"
             "• фото СТС/ПТС — скоро: распознавание VIN\n"
             "• «аналоги» — показать аналоги последнего поиска\n"
             "• «меню» — вернуться к кнопкам")


def send_text(chat_id, text, menu=False):
    body = {"text": text}
    if menu:
        body["attachments"] = [{
            "type": "inline_keyboard",
            "payload": {"buttons": [
                [{"type": "callback", "text": "🔍 По артикулу", "payload": "article"},
                 {"type": "callback", "text": "🚗 По VIN", "payload": "vin"}],
                [{"type": "callback", "text": "📷 Фото СТС", "payload": "photo"}]
            ]}
        }]
    try:
        r = requests.post(f"{API}/messages", params={"access_token": MAX_TOKEN},
                          json=body, timeout=15)
        log.info("MAX API messages -> %s %s", r.status_code, r.text[:200])
    except Exception as e:
        log.error("MAX send error: %s", e)


def register_webhook():
    base = os.environ.get("RENDER_EXTERNAL_URL", "").strip()
    if not base:
        log.warning("RENDER_EXTERNAL_URL не задан — вебхук не зарегистрирую")
        return
    hook = base.rstrip("/") + "/webhook"
    try:
        r = requests.post(f"{API}/subscriptions", params={"access_token": MAX_TOKEN},
                          json={"url": hook,
                                "types": ["bot_started", "message_created", "message_callback"]},
                          timeout=15)
        log.info("Webhook register: %s %s", r.status_code, r.text[:200])
    except Exception as e:
        log.error("Webhook register error: %s", e)


# ---------- Сервис цен ----------

def fetch_offers(article):
    if not MHBOT_URL or not MHBOT_TOKEN:
        return None, None, "не настроены переменные MHBOT_URL / MHBOT_TOKEN"
    try:
        r = requests.get(MHBOT_URL,
                         params={"article": article, "token": MHBOT_TOKEN},
                         headers={"Authorization": f"Bearer {MHBOT_TOKEN}"},
                         timeout=30)
    except Exception as e:
        return None, None, f"не смог достучаться до сервиса цен ({e})"
    if r.status_code == 401:
        return None, None, "сервис цен ответил кодом 401 (проверьте MHBOT_TOKEN)"
    if r.status_code != 200:
        return None, None, f"сервис цен ответил кодом {r.status_code}"
    try:
        j = r.json()
    except Exception:
        return None, None, "сервис цен вернул не-JSON ответ"
    if not j.get("ok"):
        code = j.get("code") or j.get("error") or "ошибка"
        if code == "vin_not_supported":
            return None, None, "по VIN дверь пока не ищет — используйте артикул"
        return None, None, f"дверь сообщила: {code}"

    direct = j.get("direct") if isinstance(j.get("direct"), list) else None
    analogs = j.get("analogs") if isinstance(j.get("analogs"), list) else None
    if direct is None or analogs is None:
        # старый формат двери: делим сами
        offers = j.get("offers") if isinstance(j.get("offers"), list) else []
        want = norm_article(article)
        direct, analogs = [], []
        for o in offers:
            if norm_article(str(o.get("number", ""))) == want:
                direct.append(o)
            else:
                analogs.append(o)
    return direct, analogs, None


def group_offers(offers, limit=10):
    """Склеиваем одинаковые позиции с разных складов в одну строку."""
    seen, order = {}, []
    for o in offers:
        try:
            price = float(str(o.get("price", "0")).replace(" ", "").replace(",", "."))
        except ValueError:
            price = 10 ** 12
        key = (str(o.get("brand", "")), norm_article(str(o.get("number", ""))),
               (str(o.get("name") or "")).strip().lower(), price)
        if key not in seen:
            seen[key] = {"brand": str(o.get("brand") or "?"),
                         "number": str(o.get("number") or ""),
                         "name": (str(o.get("name") or "").strip() or "Запчасть"),
                         "price": price, "wh": []}
            order.append(key)
        wh = (str(o.get("warehouse") or "").strip()) or "склад"
        try:
            stock = int(float(str(o.get("stock", "0")))) or None
        except ValueError:
            stock = None
        try:
            days = int(float(str(o.get("days", "0")))) or None
        except ValueError:
            days = None
        seen[key]["wh"].append((wh, stock, days))
    grouped = [seen[k] for k in order]
    grouped.sort(key=lambda g: g["price"])
    return grouped[:limit]


def fmt_line(i, g):
    price_s = "{:.2f}".format(g["price"]).rstrip("0").rstrip(".") if g["price"] < 10 ** 12 else "?"
    parts = []
    for (w, s, d) in g["wh"][:3]:
        chunk = w
        if s is not None:
            chunk += f" {s} шт."
        if d is not None:
            chunk += f" {d} дн."
        parts.append(chunk)
    tail = f" и ещё {len(g['wh']) - 3} скл." if len(g["wh"]) > 3 else ""
    num = f" ({g['number']})" if g["number"] and norm_article(g["number"]) else ""
    return f"{i}. {g['name']} [{g['brand']}]{num} — {price_s} руб. ({'; '.join(parts)}{tail})"


def show_analogs(chat_id):
    article = LASTQ.get(chat_id)
    if not article:
        send_text(chat_id, "Сначала найдите деталь по артикулу, потом напишите «аналоги».")
        return
    direct, analogs, err = fetch_offers(article)
    if err:
        send_text(chat_id, f"По артикулу {article}: {err}")
        return
    if not analogs:
        send_text(chat_id, f"По артикулу {article} аналогов не нашлось.")
        return
    lines = ["Самые дешёвые аналоги (топ-5):"]
    for i, g in enumerate(group_offers(analogs, limit=5), 1):
        lines.append(fmt_line(i, g))
    lines.append("")
    lines.append("Чтобы вернуться в меню, напишите «меню».")
    send_text(chat_id, "\n".join(lines))


def do_article(chat_id, article):
    MODES[chat_id] = "article"
    LASTQ[chat_id] = article
    direct, analogs, err = fetch_offers(article)
    if err:
        send_text(chat_id, f"По артикулу {article}: {err}\nЧтобы вернуться в меню, напишите «меню».")
        return
    lines = []
    if direct:
        lines.append(f"Прямые предложения по номеру {article} (топ-{min(10, len(direct))} дешёвых):")
        for i, g in enumerate(group_offers(direct, limit=10), 1):
            lines.append(fmt_line(i, g))
    else:
        lines.append(f"Прямых предложений по номеру {article} сейчас нет.")
    if analogs:
        cheapest = group_offers(analogs, limit=1)
        if cheapest:
            g = cheapest[0]
            price_s = "{:.2f}".format(g["price"]).rstrip("0").rstrip(".") if g["price"] < 10 ** 12 else "?"
            lines.append("")
            lines.append(f"Есть ещё аналоги ({len(analogs)} предл.), самый дешёвый: "
                         f"{g['name']} [{g['brand']}] — {price_s} руб. Напишите «аналоги», чтобы показать топ-5.")
    lines.append("")
    lines.append("Чтобы вернуться в меню, напишите «меню».")
    send_text(chat_id, "\n".join(lines))


def do_vin(chat_id, vin):
    MODES[chat_id] = "vin"
    try:
        r = requests.get(MHBOT_URL, params={"vin": vin, "token": MHBOT_TOKEN},
                         headers={"Authorization": f"Bearer {MHBOT_TOKEN}"}, timeout=30)
        j = r.json() if r.status_code == 200 else {}
    except Exception as e:
        send_text(chat_id, f"Не смог достучаться до сервиса цен ({e})")
        return
    if j.get("ok"):
        send_text(chat_id, f"По VIN {vin} найдено предложений: {j.get('count', '?')}\n(подробная выдача — следующий шаг)")
    else:
        code = j.get("code") or j.get("error") or f"код {r.status_code}"
        send_text(chat_id, f"По VIN {vin}: {code}\n"
                           f"Пока я умею искать по VIN только через доработку двери на сайте — "
                           f"попробуйте найти деталь по артикулу.")


def handle_photo(chat_id):
    MODES[chat_id] = "photo"
    send_text(chat_id, "📷 Фото получил! Пока я не умею распознавать документ автоматически.\n"
                       "Если знаете VIN — пришлите его текстом (17 символов), подберу по нему.")


MENU_WORDS = {"меню", "меню.", "start", "старт", "начать"}
GREET_WORDS = {"привет", "здравствуйте", "hi", "hello", "ку"}


def handle_text(chat_id, text):
    low = text.lower().strip()
    if low in MENU_WORDS or low in GREET_WORDS:
        MODES.pop(chat_id, None)
        send_text(chat_id, MENU_TEXT, menu=True)
        return
    if low in ("помощь", "help"):
        send_text(chat_id, HELP_TEXT, menu=True)
        return
    if "аналог" in low:
        show_analogs(chat_id)
        return

    clean = text.strip()
    # VIN: ровно 17 символов букв и цифр
    if re.fullmatch(r"[A-Za-zА-Яа-яЁё0-9]{17}", clean):
        do_vin(chat_id, clean.upper().translate(RU_LAT))
        return
    # Артикул: латиница/цифры (русские двойники транслитерируем), от 4 символов
    candidate = norm_article(clean)
    if re.fullmatch(r"[A-Z0-9]{4,20}", candidate) and any(c.isdigit() for c in candidate):
        do_article(chat_id, candidate)
        return

    MODES.pop(chat_id, None)
    send_text(chat_id, "Не понял запрос 🤔 Пришлите артикул детали (например, OC597), VIN (17 символов) "
                       "или напишите «меню».")


@app.route("/webhook", methods=["POST"])
def webhook():
    data = request.get_json(silent=True) or {}
    ut = data.get("update_type")
    message = data.get("message") or {}
    chat_id = ((message.get("recipient") or {}).get("chat_id"))
    log.info("Update (%s): %s", ut, json.dumps(data, ensure_ascii=False)[:250])
    if chat_id is None:
        return "ok"

    if ut == "bot_started":
        MODES.pop(chat_id, None)
        send_text(chat_id, MENU_TEXT, menu=True)
        return "ok"

    if ut == "message_callback":
        payload = ((message.get("callback") or {}).get("payload"))
        if isinstance(payload, dict):
            payload = payload.get("command") or payload.get("payload") or ""
        payload = str(payload)
        log.info("Callback payload: %r", payload)
        if payload == "article":
            MODES[chat_id] = "article"
            send_text(chat_id, "🔍 Пришлите артикул детали (например, OC597) — покажу цены, наличие и сроки.")
        elif payload == "vin":
            MODES[chat_id] = "vin"
            send_text(chat_id, "🚗 Пришлите VIN вашего автомобиля — это 17 символов (буквы и цифры, без I, O, Q).")
        elif payload == "photo":
            MODES[chat_id] = "photo"
            send_text(chat_id, "📷 Пришлите фото СТС или ПТС — я вытащу из него VIN и подберу запчасти.\n"
                               "Пока фото не распознаётся автоматически: если знаете VIN, пришлите его текстом.")
        else:
            MODES.pop(chat_id, None)
            send_text(chat_id, MENU_TEXT, menu=True)
        return "ok"

    if ut == "message_created":
        body = message.get("body") or {}
        attachments = body.get("attachments") or []
        if any((a or {}).get("type") == "image" for a in attachments):
            handle_photo(chat_id)
            return "ok"
        text = (body.get("text") or "").strip()
        if text:
            handle_text(chat_id, text)
        return "ok"

    return "ok"


@app.route("/", methods=["GET"])
def index():
    return "Bot is running", 200


if __name__ == "__main__":
    log.info("Сервис цен: URL=%s токен=%s",
             MHBOT_URL or "НЕ ЗАДАН",
             (MHBOT_TOKEN[:4] + "…") if MHBOT_TOKEN else "ПУСТО!")
    register_webhook()
    port = int(os.environ.get("PORT", 8080))
    app.run(host="0.0.0.0", port=port)
