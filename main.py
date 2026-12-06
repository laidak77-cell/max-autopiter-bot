import os
import requests
from flask import Flask, request, jsonify

app = Flask(__name__)

MAX_TOKEN = os.getenv("MAX_TOKEN")
AUTOPITER_TOKEN = os.getenv("AUTOPITER_TOKEN")

MAX_API = "https://platform-api2.max.ru"
AUTOPITER_URL = "http://service.autopiter.ru/v2/price"


def send_message_to_max(chat_id, text):
    url = f"{MAX_API}/messages?chat_id={chat_id}"
    headers = {
        "Authorization": MAX_TOKEN,
        "Content-Type": "application/json"
    }
    payload = {"text": text[:4000]}
    try:
        response = requests.post(url, headers=headers, json=payload, timeout=10)
        if response.status_code != 200:
            print(f"MAX send error: {response.status_code} - {response.text}")
    except Exception as e:
        print(f"Network error sending to MAX: {e}")


def get_prices_from_autopiter(query):
    try:
        payload = {
            "token": AUTOPITER_TOKEN,
            "query": query,
            "useLocalization": True
        }
        response = requests.post(AUTOPITER_URL, json=payload, timeout=10)
        data = response.json()

        items = data.get("items", [])
        if not items:
            return "По вашему запросу ничего не найдено. Проверьте VIN или артикул."

        result_text = f"Результаты по запросу '{query}':\n\n"
        for i, item in enumerate(items[:5], 1):
            brand = item.get("brand", "Неизвестно")
            name = item.get("name", "Деталь")
            price = item.get("price", 0)
            term = item.get("term", "?")
            stock = item.get("stock", "?")
            result_text += (
                f"{i}. {brand} {name}\n"
                f"   Цена: {price} руб. | Срок: {term} дн. | На складе: {stock} шт.\n\n"
            )
        return result_text
    except Exception as e:
        return f"Ошибка при запросе к поставщику: {e}"


@app.route("/webhook", methods=["POST"])
def webhook():
    data = request.get_json(silent=True) or {}
    update_type = data.get("update_type")

    if update_type == "bot_started":
        msg = data.get("message", {})
        chat_id = msg.get("recipient", {}).get("chat_id")
        if chat_id:
            send_message_to_max(
                chat_id,
                "Привет! Я бот Motor Hand. Пришлите VIN (17 символов) или артикул детали - покажу варианты с ценами, сроками и наличием."
            )
        return jsonify({"status": "ok"}), 200

    if update_type == "message_created":
        msg = data.get("message", {})
        chat_id = msg.get("recipient", {}).get("chat_id")
        body = msg.get("body", {}) or {}
        text = body.get("text", "").strip()

        if chat_id and text:
            if text.lower() in ("/start", "привет", "старт", "hi"):
                reply = "Привет! Пришлите VIN (17 символов) или артикул - покажу цены и наличие."
            else:
                reply = get_prices_from_autopiter(text)
            send_message_to_max(chat_id, reply)

        return jsonify({"status": "ok"}), 200

    return jsonify({"status": "unknown event"}), 200


@app.route("/", methods=["GET"])
def index():
    return "Bot is running", 200


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
