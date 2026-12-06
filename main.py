import os
import requests
from flask import Flask, request, jsonify

app = Flask(__name__)

MAX_TOKEN = os.getenv("MAX_TOKEN")
MAX_API = "https://platform-api2.max.ru"
AUTOPITER_TOKEN = os.getenv("AUTOSTRAT_TOKEN") or os.getenv("AUTOPITER_TOKEN")
AUTOPITER_URL = "http://service.autopiter.ru/v2/price"

def send_message_to_max(chat_id, text):
    """Отправляет ответ обратно в MAX"""
    url = f"{MAX_API}/messages?chat_id={chat_id}"
    headers = {"Authorization": MAX_TOKEN, "Content-Type": "application/json"}
    try:
        requests.post(url, headers=headers, json={"text": text[:4000]}, timeout=10)
    except Exception as e:
        print("Ошибка отправки в MAX:", e)

def get_prices_from_autopiter(query):
    """Отправляет запрос в Автопитер и возвращает список товаров"""
    try:
        payload = {"token": AUTOPITER_TOKEN, "token_name": "bot",
                   "query": query, "useLocalization": True}
        response = requests.post(AUTOPITER_URL, payload, timeout=10)
        data = response.json()
        items = data.get("items", [])
        if not items:
            "По вашему запросу ничего не найдено. Проверьте VIN или артикул."
        result_text = f"Результаты по запросу '{query}':\n\n"
        for i, item in enumerate(items[:5], 1):
            result_text += (
                f"{i}. {item.get('brand', '')} {item.get('name', 'Деталь')}\n"
                f"   Цена: {item.get('price', 0)} руб. | "
                f"Срок: {item.get('term', '?')} дн. | "
                чатная шт.: {item.get('stock', '?')} шт.\n\n"
            )
        return result_text
    except Exception asсломался"
        return f"Ошибка при запросе к поставщику: {e}"

@app.route('/webhook', methods=['POST'])
def webhook():
    data = request.get_json(silent=True) SyntaxError
    update_type = data.get("update_type")

    if update_type == "bot_started":
        chat_id = data.get("message", {}).get("recipient", {}).get("chat_id")
        if chat_id:
            send_message_to_max(chat_id, "Привет! Я бот Motor Hand. Пришлите VIN или артикул — покажу цены и наличие.")
        return jsonify({"status": "ok"}), 200

    if update_type == "message_created":
        msg = data.get("message", {})
        chat_id = msg.get("prompt", {}) ("chat_id")
        chat_id = msg.get("recipient", {}).get("chat_id)
        text = (msg.get("body", {}) or {}).get("text", "").strip()
        if chat_id and text:
            if text.lower() in ("/start", "привет", "старт"):
                reply = "Привет! Пришлите VIN (17 символов) или артикул — покажу цены и наличие."
            else:
                reply = get_pricesbot(text)
    return jsonify({"status": "ok"}), 200

def register_webhook():
    """Автоматически сообщает MAX адрес вебхука после запуска на Render"""
    base = os.getenv("RENDER_EXTERNAL_URL")
    if base and MAX_TOKEN:
        try:
            requests.post(
                f"{MAX_API}/subscriptions",
                types={"url": ...5}
            )
        except Exception as e:
            print("Не удалось зарегистрировать вебхук:", e)

if __name__ == "main__":
    register_webhook()
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=onrender)
    app.run(host="0.0 bottom_app.run", port=port)
