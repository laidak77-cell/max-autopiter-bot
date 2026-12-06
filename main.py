import os, re, json, logging

import requests
from flask import Flask, request, jsonify

MAX_TOKEN = os.environ.get("MAX_TOKEN", "")
RENDER_EXTERNAL_URL = (os.environ.get("RENDER_EXTERNAL_URL") or "").rstrip("/")
MHBOT_URL = os.environ.get("MHBOT_URL", "https://motorhand.ru/wp-json/mhbot/v1/offers")
MHBOT_TOKEN = os.environ.get("MHBOT_TOKEN", "")

API_URL = "https://platform-api2.max.ru"

try:
    import certifi
    SSL_VERIFY = certifi.where()
except Exception:
    SSL_VERIFY = True

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("bot")

app = Flask(__name__)

session = requests.Session()

def max_api(method: str, payload: dict = None):
    """Запрос к MAX Bot API с токеном в заголовке Authorization."""
    url = f"{API_URL}/{method}"
    headers = {"Authorization": f"Bearer {MAX_TOKEN}", "Content-Type": "application/json"}
    try:
        r = session.post(url, json=payload or {}, headers=headers, timeout=15, verify=SSL_VERIFY)
        log.info("MAX API %s -> %s %s", method, r.status_code, r.text[:300])
        return r
    except requests.exceptions.SSLError:
        # запасной режим: без проверки SSL-сертификата
        log.info("SSL verify failed, retrying without SSL verify")
        r = session.post(url, json=payload or {}, headers=headers, timeout=15, verify=False)
        log.info("MAX API %s (no ssl verify) -> %s %s", method, r.status_code, r.text[:300])
        return r
    except Exception as e:
        log.info("MAX API %s error: %s", method, e)
        return None

def search_offers(article: str):
    """Поиск цен на motorhand.ru через MhBot API."""
    try:
        headers = {}
        if MHBOT_TOKEN:
            headers["Authorization"] = f"Bearer {MHBOT_TOKEN}"
        r = requests.get(MHBOT_URL, params={"article": article}, headers=headers, timeout=20)
        if r.status_code != 200:
            return None, f"Сайт ответил кодом {r.status_code}"
        data = r.json()
        if isinstance(data, dict):
            data = data.get("offers") or data.get("data") or []
        if not data:
            return None, "Ничего не найдено"
        return data, None
    except Exception as e:
        return None, f"Ошибка запроса к сайту: {e}"

def format_offers(article: str, data):
    """Форматирование ответа: топ-10 самых дешёвых."""
    offers = []
    for item in data:
        if isinstance(item, dict):
            name = item.get("name") or item.get("title") or item.get("product") or "Товар"
            brand = item.get("brand") or item.get("manufacturer") or ""
            price = item.get("price") or item.get("cost") or ""
            stock = item.get("stock") or item.get("availability") or item.get("presence") or ""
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
    lines = [f"🔍 Цены по артикулу {article} (найдено: {len(offers)}):"]
    for i, o in enumerate(offers[:10], 1):
        brand_s = f" [{o['brand']}]" if o["brand"] and o["brand"].lower() != "none" else ""
        line = f"{i}. {o['name']}{brand_s} — {o['price_raw']} руб."
        extra = []
        if o["stock"] and o["stock"].lower() not in ("none", ""):
            extra.append(f"наличие: {o['stock']}")
        if o["days"] and o["days"].lower() not in ("none", "0"):
            extra.append(f"срок: {o['days']} дн.")
        if o["warehouse"] and o["warehouse"].lower() not in ("none", ""):
            extra.append(o["warehouse"])
        if extra:
            line += " (" + ", ".join(extra) + ")"
        lines.append(line)
    if len(offers) > 10:
        lines.append(f"...и ещё {len(offers) - 10} предложений. Уточните запрос, если нужно больше.")
    return "\n".join(lines)

ARTICLE_RE = re.compile(r"^[A-Za-zА-Яа-я0-9\-_. ]{3,40}$")

def handle_message(update: dict):
    msg = update.get("message") or update
    sender = (msg.get("sender") or {})
    chat_id = (msg.get("recipient") or {}).get("chat_id") or (msg.get("chat") or {}).get("chat_id")
    if not chat_id:
        chat_id = msg.get("chat_id")
    text = (msg.get("body") or msg.get("text") or "").strip()
    if not chat_id or not text:
        return
    low = text.lower().strip()
    if low in ("привет", "start", "/start", "здравствуйте"):
        reply = ("Привет! Я бот подбора автозапчастей MotorHand. 🚗\n"
                 "Пришли мне артикул детали (например, OC597) — и я покажу цены, наличие и сроки поставки.")
    elif low in ("помощь", "help", "/help"):
        reply = ("Я умею искать цены по артикулу.\n"
                 "Просто пришли артикул, например: OC597\n"
                 "Покажу до 10 самых дешёвых предложений с наличием и сроками.")
    elif ARTICLE_RE.match(text):
        article = text.replace("-", "").replace(" ", "").upper()
        data, err = search_offers(article)
        if err:
            reply = f"По артикулу {article}: {err}"
        else:
            reply = format_offers(article, data)
    else:
        reply = ("Не понял запрос 🤔 Пришли артикул детали (например, OC597) — "
                 "и я покажу цены и наличие. Для справки напиши «помощь».")
    max_api("messages", {"text": reply, "chat_id": chat_id})

@app.route("/", methods=["GET"])
def index():
    return "MotorHand MAX bot is running", 200

@app.route("/webhook", methods=["POST"])
def webhook():
    try:
        update = request.get_json(force=True, silent=True) or {}
        log.info("Incoming update: %s", json.dumps(update, ensure_ascii=False)[:500])
        handle_message(update)
    except Exception as e:
        log.info("Webhook handler error: %s", e)
    return jsonify(ok=True)

@app.route("/health", methods=["GET"])
def health():
    return jsonify(ok=True)

def register_webhook():
    if not RENDER_EXTERNAL_URL:
        log.info("No RENDER_EXTERNAL_URL, skip webhook registration")
        return
    webhook_url = f"{RENDER_EXTERNAL_URL}/webhook"
    r = max_api("subscriptions", {"url": webhook_url, "update_types": ["message_created", "bot_started"]})
    if r is not None and r.status_code == 200:
        log.info("Webhook register: 200 %s", r.text[:300])
    elif r is not None:
        log.info("Webhook register: %s %s", r.status_code, r.text[:300])
    else:
        log.info("Webhook register: no response")

if __name__ == "__main__":
    register_webhook()
    port = int(os.environ.get("PORT", 8080))
    app.run(host="0.0.0.0", port=port)
