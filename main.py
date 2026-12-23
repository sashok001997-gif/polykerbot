import os
import json
import requests
from pathlib import Path
from datetime import datetime, timezone

WALLET = os.environ["POLYMARKET_WALLET"].strip()
BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"].strip()
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()

STATE_FILE = Path("alert_state.json")
COMMAND_STATE_FILE = Path("commands_state.json")
STATUS_FILE = Path("status.json")

DATA_API = "https://data-api.polymarket.com"
CLOB_API = "https://clob.polymarket.com"

LEVELS = [
    ("⚠️ ПЕРВОЕ ПРЕДУПРЕЖДЕНИЕ", 0.05),
    ("🚨 ВТОРОЕ ПРЕДУПРЕЖДЕНИЕ", 0.10),
]

HEADERS = {"User-Agent": "Polykerbot/1.0"}


def read_json(path, default=None):
    try:
        return json.loads(path.read_text())
    except Exception:
        return default if default is not None else {}


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2))


def telegram(method, payload):
    r = requests.post(
        f"https://api.telegram.org/bot{BOT_TOKEN}/{method}",
        json=payload,
        timeout=20
    )
    r.raise_for_status()
    data = r.json()

    if not data.get("ok"):
        raise RuntimeError(f"Telegram API error: {data}")

    return data["result"]


def send(text, chat_id=None):
    telegram(
        "sendMessage",
        {
            "chat_id": chat_id or CHAT_ID,
            "text": text,
            "disable_web_page_preview": True
        }
    )


def fetch_positions():
    r = requests.get(
        f"{DATA_API}/v2/positions",
        params={"user": WALLET, "limit": 500},
        headers=HEADERS,
        timeout=30
    )
    r.raise_for_status()

    result = r.json()

    if isinstance(result, list):
        return result

    if isinstance(result, dict):
        return result.get("data") or []

    return []


def get_sell_price(token_id):
    r = requests.get(
        f"{CLOB_API}/price",
        params={"token_id": str(token_id), "side": "SELL"},
        headers=HEADERS,
        timeout=20
    )
    r.raise_for_status()
    return float(r.json()["price"])


def position_info(p):
    token_id = (
        p.get("asset")
        or p.get("asset_id")
        or p.get("token_id")
        or p.get("tokenId")
    )

    avg = p.get("avg_price") or p.get("avgPrice")
    size = p.get("size") or p.get("current_size") or 0

    if not token_id or avg is None:
        return None

    avg = float(avg)
    size = float(size)

    if avg <= 0 or size <= 0:
        return None

    current = get_sell_price(token_id)
    title = p.get("title") or p.get("question") or "Рынок Polymarket"
    outcome = p.get("outcome") or "позиция"

    pnl = (current - avg) * size
    drop = (avg - current) / avg * 100

    return {
        "title": title,
        "outcome": outcome,
        "avg": avg,
        "current": current,
        "size": size,
        "pnl": pnl,
        "drop": drop
    }


def show_positions(chat_id):
    positions = fetch_positions()
    messages = []
    skipped = 0

    for p in positions:
        try:
            info = position_info(p)

            if not info:
                continue

            sign = "+" if info["pnl"] >= 0 else ""

            messages.append(
                f"📊 {info['title']}\n"
                f"Исход: {info['outcome']}\n"
                f"Цена входа: {info['avg'] * 100:.2f}¢\n"
                f"Цена продажи: {info['current'] * 100:.2f}¢\n"
                f"Размер: {info['size']:.4f} shares\n"
                f"Результат: {sign}${info['pnl']:.2f}\n"
                f"Изменение цены: {info['drop']:+.2f}%"
            )

        except Exception as e:
            print(f"Ошибка позиции: {e}")
            skipped += 1

    if not messages:
        send("Открытых позиций не найдено.", chat_id)
        return

    send(
        f"Открытые позиции: {len(messages)}\n\n"
        + "\n\n━━━━━━━━━━━━━━\n\n".join(messages[:10]),
        chat_id
    )

    if len(messages) > 10:
        send(f"Показаны первые 10 из {len(messages)} позиций.", chat_id)

    if skipped:
        send(f"Не удалось получить данные по {skipped} позициям.", chat_id)


def show_status(chat_id):
    status = read_json(STATUS_FILE, {})

    last_run = status.get("last_run", "Пока нет данных")
    count = status.get("positions", 0)
    alerts = status.get("alerts", 0)

    send(
        "🤖 Polykerbot — статус\n\n"
        "Состояние: работает\n"
        f"Последняя проверка: {last_run}\n"
        f"Позиций при последней проверке: {count}\n"
        f"Отправлено предупреждений: {alerts}\n\n"
        "Автоматическая проверка примерно каждые 5 минут.",
        chat_id
    )


def process_commands():
    state = read_json(COMMAND_STATE_FILE, {"offset": 0})
    offset = int(state.get("offset", 0))

    updates = telegram(
        "getUpdates",
        {
            "offset": offset,
            "timeout": 0,
            "allowed_updates": ["message"]
        }
    )

    for update in updates:
        state["offset"] = update["update_id"] + 1

        msg = update.get("message", {})
        chat = msg.get("chat", {})
        chat_id = str(chat.get("id", ""))
        text = msg.get("text", "").strip().split()[0].lower() if msg.get("text") else ""

        if chat_id != CHAT_ID:
            continue

        if text in ["/start", "/help"]:
            send(
                "Привет! Я Polykerbot.\n\n"
                "Доступные команды:\n"
                "/positions — открытые позиции\n"
                "/status — состояние бота\n"
                "/help — список команд",
                chat_id
            )

        elif text == "/positions":
            show_positions(chat_id)

        elif text == "/status":
            show_status(chat_id)

    write_json(COMMAND_STATE_FILE, state)


def monitor():
    state = read_json(STATE_FILE, {})
    positions = fetch_positions()

    active_keys = set()
    alerts_sent = 0

    for p in positions:
        token_id = (
            p.get("asset")
            or p.get("asset_id")
            or p.get("token_id")
            or p.get("tokenId")
        )

        avg = p.get("avg_price") or p.get("avgPrice")
        size = p.get("size") or p.get("current_size") or 0

        if not token_id or avg is None:
            continue

        try:
            avg = float(avg)
            size = float(size)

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

        drop_pct = (avg - current) / avg

        for label, threshold in LEVELS:
            level_key = str(threshold)

            if drop_pct >= threshold and level_key not in sent_levels:
                send(
                    f"{label}\n\n"
                    f"Рынок: {title}\n"
                    f"Исход: {outcome}\n"
                    f"Вход: {avg * 100:.2f}¢\n"
                    f"Текущая цена продажи: {current * 100:.2f}¢\n"
                    f"Падение: {drop_pct * 100:.2f}%\n"
                    f"Размер: {size:.4f} shares\n\n"
                    "Это уведомление, не автоматическое закрытие позиции."
                )

                sent_levels.add(level_key)
                alerts_sent += 1

        state[key] = sorted(sent_levels)

    state = {
        k: v for k, v in state.items()
        if k in active_keys
    }

    write_json(STATE_FILE, state)

    write_json(
        STATUS_FILE,
        {
            "last_run": datetime.now(timezone.utc).strftime("%d.%m.%Y %H:%M UTC"),
            "positions": len(positions),
            "alerts": alerts_sent
        }
    )

    print(
        f"Проверено позиций: {len(positions)}; "
        f"отправлено предупреждений: {alerts_sent}"
    )


def main():
    if not WALLET.startswith("0x") or len(WALLET) != 42:
        raise ValueError("Некорректный POLYMARKET_WALLET")

    process_commands()
    monitor()


if __name__ == "__main__":
    main()
