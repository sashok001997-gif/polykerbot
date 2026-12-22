import os
import json
import time
import requests
from pathlib import Path

WALLET = os.environ["POLYMARKET_WALLET"].strip()
BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"].strip()
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
STATE_FILE = Path("alert_state.json")

DATA_API = "https://data-api.polymarket.com"
CLOB_API = "https://clob.polymarket.com"

# Alerts fire when the current executable sell price falls 5% or 10%
# below the position's average entry price. These are configurable.
LEVELS = [
    ("⚠️ ПЕРВОЕ ПРЕДУПРЕЖДЕНИЕ", 0.05),
    ("🚨 ВТОРОЕ ПРЕДУПРЕЖДЕНИЕ", 0.10),
]
HEADERS = {"User-Agent": "Polykerbot/1.0"}

def load_state():
    try:
        return json.loads(STATE_FILE.read_text())
    except Exception:
        return {}

def save_state(state):
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2))

def telegram(method, payload):
    r = requests.post(
        f"https://api.telegram.org/bot{BOT_TOKEN}/{method}",
        json=payload, timeout=20
    )
    r.raise_for_status()
    data = r.json()
    if not data.get("ok"):
        raise RuntimeError(f"Telegram API error: {data}")
    return data["result"]

def resolve_chat_id():
    global CHAT_ID
    if CHAT_ID:
        return CHAT_ID
    updates = telegram("getUpdates", {"timeout": 0, "allowed_updates": ["message"]})
    for update in reversed(updates):
        msg = update.get("message", {})
        if msg.get("text", "").startswith("/start"):
            CHAT_ID = str(msg["chat"]["id"])
            return CHAT_ID
    raise RuntimeError("Не найден chat_id. Открой @Polykerbot и отправь ему /start.")

def send(text):
    telegram("sendMessage", {
        "chat_id": resolve_chat_id(),
        "text": text,
        "disable_web_page_preview": True
    })

def fetch_positions():
    # The Data API's public positions endpoint returns open positions for a wallet.
    r = requests.get(
        f"{DATA_API}/positions",
        params={"user": WALLET, "sizeThreshold": 0, "limit": 500},
        headers=HEADERS, timeout=30
    )
    r.raise_for_status()
    data = r.json()
    if isinstance(data, dict):
        data = data.get("data", [])
    return data if isinstance(data, list) else []

def get_sell_price(token_id):
    # SELL is the best bid: a more conservative estimate of what could be sold now.
    r = requests.get(
        f"{CLOB_API}/price",
        params={"token_id": str(token_id), "side": "SELL"},
        headers=HEADERS, timeout=20
    )
    r.raise_for_status()
    result = r.json()
    return float(result["price"])

def main():
    if not WALLET.startswith("0x") or len(WALLET) != 42:
        raise ValueError("POLYMARKET_WALLET выглядит некорректно.")
    state = load_state()
    positions = fetch_positions()
    active_keys = set()
    alerts_sent = 0

    for p in positions:
        token_id = p.get("asset") or p.get("tokenId") or p.get("token_id")
        avg = p.get("avgPrice") or p.get("avg_price")
        size = p.get("size", 0)
        if not token_id or not avg:
            continue
        try:
            avg = float(avg)
            size = float(size or 0)
            if avg <= 0 or size <= 0:
                continue
            current = get_sell_price(token_id)
        except Exception as e:
            print(f"Пропуск позиции: {e}")
            continue

        key = str(token_id)
        active_keys.add(key)
        sent_levels = set(state.get(key, []))
        title = p.get("title") or p.get("question") or "Рынок Polymarket"
        outcome = p.get("outcome") or "позиция"
        entry_cents = avg * 100
        current_cents = current * 100
        drop_pct = (avg - current) / avg

        for label, threshold in LEVELS:
            level_key = str(threshold)
            if drop_pct >= threshold and level_key not in sent_levels:
                message = (
                    f"{label}\n\n"
                    f"Рынок: {title}\n"
                    f"Исход: {outcome}\n"
                    f"Вход: {entry_cents:.2f}¢\n"
                    f"Текущая цена продажи (best bid): {current_cents:.2f}¢\n"
                    f"Падение от средней цены входа: {drop_pct*100:.2f}%\n"
                    f"Размер позиции: {size:.4f} shares\n\n"
                    f"Это уведомление, не автоматическое закрытие позиции."
                )
                send(message)
                sent_levels.add(level_key)
                alerts_sent += 1
        state[key] = sorted(sent_levels)

    # Keep state only for positions still open; re-opened tokens can alert afresh.
    state = {k: v for k, v in state.items() if k in active_keys}
    save_state(state)
    print(f"Проверено позиций: {len(positions)}; отправлено предупреждений: {alerts_sent}")

if __name__ == "__main__":
    main()
