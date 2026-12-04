import urllib.request
import urllib.error
import json
import sqlite3
import time
import csv
import io
import os
import math
import html
import traceback
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

# ==================== SOZLAMALAR ====================
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
DB_PATH = os.getenv("DB_PATH", "expenses.db")  # Render Disk ulanganda: /var/data/expenses.db
API_URL = f"https://api.telegram.org/bot{BOT_TOKEN}/"
TZ = ZoneInfo("Asia/Tashkent")

DEFAULT_REMINDERS = ["10:00", "13:00", "16:00", "19:00", "21:00"]

NO_STATE_MSG = "Sessiya tugagan. ➕ Yangi yozuv tugmasidan qaytadan boshlang."


def log(*args):
    print(*args, flush=True)


def esc(value):
    """Foydalanuvchi yozgan matnni HTML uchun xavfsiz qiladi."""
    return html.escape(str(value), quote=False)


def db():
    return sqlite3.connect(DB_PATH)


def parse_amount(text):
    """'45000', '45 000', '45,000', '12,5' kabi yozuvlarni songa aylantiradi."""
    t = text.replace(" ", "").replace("\u00a0", "")
    if "," in t and "." not in t:
        parts = t.split(",")
        if parts[0] and all(len(p) == 3 for p in parts[1:]):
            t = "".join(parts)  # 45,000 -> 45000
        else:
            t = t.replace(",", ".")  # 12,5 -> 12.5
    value = float(t)
    if not math.isfinite(value) or value <= 0:
        raise ValueError("noto'g'ri summa")
    return value


def parse_times(text):
    """'9:00, 14:00' -> ['09:00', '14:00']. Xato bo'lsa None."""
    result = []
    for t in text.split(","):
        t = t.strip()
        if not t:
            continue
        try:
            result.append(datetime.strptime(t, "%H:%M").strftime("%H:%M"))
        except ValueError:
            return None
    return result or None


# ==================== DATABASE ====================
def init_db():
    conn = db()
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            type TEXT,
            amount REAL,
            category TEXT,
            note TEXT,
            wallet TEXT DEFAULT 'Asosiy',
            created_at TEXT
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS budgets (
            user_id INTEGER PRIMARY KEY,
            monthly_limit REAL DEFAULT 0
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS categories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            type TEXT,
            name TEXT,
            emoji TEXT
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS reminder_log (
            user_id INTEGER,
            date TEXT,
            time TEXT,
            PRIMARY KEY (user_id, date, time)
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS wallets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            name TEXT,
            UNIQUE(user_id, name)
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS goals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            name TEXT,
            target REAL,
            current REAL DEFAULT 0
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS recurring (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            type TEXT,
            amount REAL,
            category TEXT,
            note TEXT,
            wallet TEXT,
            day_of_month INTEGER,
            last_added TEXT
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS user_settings (
            user_id INTEGER PRIMARY KEY,
            reminders TEXT DEFAULT '10:00,13:00,16:00,19:00,21:00'
        )
    """)
    conn.commit()
    conn.close()


init_db()

DEFAULT_EXPENSE = [
    ("🍔", "Oziq-ovqat"), ("🚕", "Transport"), ("🛍", "Xaridlar"),
    ("💡", "Kommunal"), ("🎬", "Ko‘ngilochar"), ("💊", "Salomatlik"),
    ("📚", "Ta’lim"), ("🏠", "Uy-joy"), ("📦", "Boshqa")
]
DEFAULT_INCOME = [
    ("💼", "Maosh"), ("💻", "Freelance"), ("🎁", "Sovg‘a"),
    ("💰", "Investitsiya"), ("📦", "Boshqa")
]


def ensure_defaults(user_id):
    conn = db()
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM categories WHERE user_id = ?", (user_id,))
    if cur.fetchone()[0] == 0:
        for e, n in DEFAULT_EXPENSE:
            cur.execute("INSERT INTO categories (user_id, type, name, emoji) VALUES (?, 'expense', ?, ?)", (user_id, n, e))
        for e, n in DEFAULT_INCOME:
            cur.execute("INSERT INTO categories (user_id, type, name, emoji) VALUES (?, 'income', ?, ?)", (user_id, n, e))
    cur.execute("INSERT OR IGNORE INTO wallets (user_id, name) VALUES (?, 'Asosiy')", (user_id,))
    cur.execute("INSERT OR IGNORE INTO user_settings (user_id) VALUES (?)", (user_id,))
    conn.commit()
    conn.close()


def get_categories(user_id, cat_type):
    conn = db()
    cur = conn.cursor()
    cur.execute("SELECT id, emoji, name FROM categories WHERE user_id = ? AND type = ? ORDER BY id", (user_id, cat_type))
    rows = cur.fetchall()
    conn.close()
    return rows


def get_wallets(user_id):
    """[(id, name), ...]"""
    conn = db()
    cur = conn.cursor()
    cur.execute("SELECT id, name FROM wallets WHERE user_id = ? ORDER BY id", (user_id,))
    rows = cur.fetchall()
    conn.close()
    return rows


# ==================== TELEGRAM API ====================
def api_request(method, data=None):
    url = API_URL + method
    body = json.dumps(data or {}).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            detail = e.read().decode("utf-8")[:200]
        except Exception:
            detail = ""
        if "message is not modified" in detail:
            return None
        log(f"API xato ({method}): HTTP {e.code} {detail}")
        if e.code == 409:
            log("409: shu token bilan boshqa bot nusxasi ishlayapti. Uni to‘xtating.")
        return None
    except Exception as e:
        log(f"API xato ({method}): {e}")
        return None


def send_message(chat_id, text, reply_markup=None):
    data = {"chat_id": chat_id, "text": text, "parse_mode": "HTML"}
    if reply_markup:
        data["reply_markup"] = reply_markup
    return api_request("sendMessage", data)


def edit_message(chat_id, message_id, text, reply_markup=None):
    data = {"chat_id": chat_id, "message_id": message_id, "text": text, "parse_mode": "HTML"}
    if reply_markup:
        data["reply_markup"] = reply_markup
    return api_request("editMessageText", data)


def answer_callback(callback_id, text=None, show_alert=False):
    data = {"callback_query_id": callback_id}
    if text:
        data.update({"text": text, "show_alert": show_alert})
    return api_request("answerCallbackQuery", data)


# ==================== KEYBOARDS ====================
def main_menu():
    return {"inline_keyboard": [
        [{"text": "➕ Yangi yozuv", "callback_data": "new_entry"}, {"text": "🗑 Oxirgi o‘chirish", "callback_data": "delete_last"}],
        [{"text": "📊 Hisobotlar", "callback_data": "reports"}, {"text": "💰 Balans", "callback_data": "balance"}],
        [{"text": "🎯 Byudjet", "callback_data": "budget"}, {"text": "🏆 Maqsadlar", "callback_data": "goals"}],
        [{"text": "💼 Hamyonlar", "callback_data": "wallets"}, {"text": "🔄 Takrorlanuvchi", "callback_data": "recurring"}],
        [{"text": "🔍 Qidiruv", "callback_data": "search"}, {"text": "📥 Eksport", "callback_data": "export"}],
        [{"text": "⚙️ Sozlamalar", "callback_data": "settings"}, {"text": "🏷 Kategoriyalar", "callback_data": "manage_cats"}]
    ]}


def back_only():
    return {"inline_keyboard": [[{"text": "⬅️ Orqaga", "callback_data": "back_main"}]]}


def type_kb():
    return {"inline_keyboard": [
        [{"text": "🟢 Daromad", "callback_data": "type_income"}, {"text": "🔴 Xarajat", "callback_data": "type_expense"}],
        [{"text": "❌ Bekor qilish", "callback_data": "back_main"}]
    ]}


def note_kb():
    return {"inline_keyboard": [
        [{"text": "⏭ Izohsiz saqlash", "callback_data": "save_no_note"}],
        [{"text": "❌ Bekor qilish", "callback_data": "back_main"}]
    ]}


def wallet_kb(user_id):
    buttons = [[{"text": name, "callback_data": f"wallet_{wid}"}] for wid, name in get_wallets(user_id)]
    buttons.append([{"text": "❌ Bekor qilish", "callback_data": "back_main"}])
    return {"inline_keyboard": buttons}


def categories_kb(user_id, kind):
    cats = get_categories(user_id, kind)
    buttons = []
    row = []
    for cid, emoji, name in cats:
        row.append({"text": f"{emoji} {name}", "callback_data": f"cat_{cid}"})
        if len(row) == 2:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)
    buttons.append([{"text": "❌ Bekor qilish", "callback_data": "back_main"}])
    return {"inline_keyboard": buttons}


def reports_kb():
    return {"inline_keyboard": [
        [{"text": "📅 Bugun", "callback_data": "rep_today"}, {"text": "📆 Kecha", "callback_data": "rep_yesterday"}],
        [{"text": "📊 Bu oy", "callback_data": "rep_month"}, {"text": "📈 Bu hafta", "callback_data": "rep_week"}],
        [{"text": "📉 Diagramma", "callback_data": "rep_chart"}, {"text": "⬅️ Orqaga", "callback_data": "back_main"}]
    ]}


# ==================== FORMAT ====================
def get_period_data(user_id, start, end):
    conn = db()
    cur = conn.cursor()
    cur.execute("""
        SELECT type, amount, category, note, created_at, wallet FROM transactions
        WHERE user_id = ? AND created_at BETWEEN ? AND ?
        ORDER BY created_at DESC
    """, (user_id, start.isoformat(), end.isoformat()))
    rows = cur.fetchall()
    conn.close()
    return rows


def format_list(rows, user_id):
    if not rows:
        return "Hozircha yozuv yo‘q."
    conn = db()
    cur = conn.cursor()
    cur.execute("SELECT id, emoji, name FROM categories WHERE user_id = ?", (user_id,))
    cat_map = {str(r[0]): f"{r[1]} {r[2]}" for r in cur.fetchall()}
    conn.close()

    lines = []
    exp = inc = 0
    for t, amt, cat, note, dt, wallet in rows:
        tm = datetime.fromisoformat(dt).strftime("%d.%m %H:%M")
        name = esc(cat_map.get(str(cat), "—"))
        note_s = f" · {esc(note)}" if note else ""
        w_s = f" [{esc(wallet)}]" if wallet and wallet != "Asosiy" else ""
        if t == "expense":
            lines.append(f"🔴 −{amt:,.0f}  {name}{note_s}{w_s}  <i>{tm}</i>")
            exp += amt
        else:
            lines.append(f"🟢 +{amt:,.0f}  {name}{note_s}{w_s}  <i>{tm}</i>")
            inc += amt
    text = "\n".join(lines[:25])
    if len(lines) > 25:
        text += "\n..."
    text += "\n\n━━━━━━━━━━━━━━━━\n"
    text += f"Daromad: <b>{inc:,.0f}</b>\n"
    text += f"Xarajat: <b>{exp:,.0f}</b>\n"
    text += f"Balans: <b>{inc - exp:,.0f}</b> so‘m"
    return text


def make_pie_text(data):
    if not data:
        return "Ma’lumot yo‘q."
    total = sum(v for _, v in data)
    if total == 0:
        return "Ma’lumot yo‘q."
    lines = ["<b>Diagramma (bu oy)</b>\n"]
    for name, val in data:
        pct = val / total * 100
        bar_len = int(pct / 5)
        bar = "●" * bar_len + "○" * (20 - bar_len)
        lines.append(f"{esc(name)}\n<code>{bar}</code> {pct:.0f}%  ·  {val:,.0f}")
    lines.append(f"\nJami: <b>{total:,.0f}</b> so‘m")
    return "\n".join(lines)


# ==================== HOLAT ====================
user_states = {}


def set_state(uid, state, data=None):
    user_states[uid] = {"state": state, "data": data or {}}


def get_state(uid):
    return user_states.get(uid, {"state": None, "data": {}})


def clear_state(uid):
    user_states.pop(uid, None)


# ==================== YORDAMCHI ====================
def get_month_totals(uid):
    now = datetime.now(TZ)
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    conn = db()
    cur = conn.cursor()
    cur.execute("SELECT type, SUM(amount) FROM transactions WHERE user_id = ? AND created_at >= ? GROUP BY type", (uid, start.isoformat()))
    d = {r[0]: r[1] or 0 for r in cur.fetchall()}
    conn.close()
    return d.get("income", 0), d.get("expense", 0)


def check_budget_alert(uid, chat_id):
    conn = db()
    cur = conn.cursor()
    cur.execute("SELECT monthly_limit FROM budgets WHERE user_id = ?", (uid,))
    row = cur.fetchone()
    conn.close()
    if not row or row[0] <= 0:
        return
    limit = row[0]
    _, exp = get_month_totals(uid)
    pct = exp / limit * 100
    if 80 <= pct < 100:
        send_message(chat_id, f"⚠️ Byudjet ogohlantirishi\n\n{pct:.0f}% sarflandi ({exp:,.0f} / {limit:,.0f})")
    elif pct >= 100:
        send_message(chat_id, f"🚨 Byudjet oshib ketdi!\n\n{pct:.0f}% ({exp:,.0f} / {limit:,.0f})")


def save_transaction(uid, data, note):
    conn = db()
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO transactions (user_id, type, amount, category, note, wallet, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (uid, data["type"], data["amount"], data["category"], note, data.get("wallet", "Asosiy"), datetime.now(TZ).isoformat())
    )
    conn.commit()
    conn.close()
    if data["type"] == "expense":
        check_budget_alert(uid, uid)


# ==================== HANDLERS ====================
def handle_start(chat_id, user_id, name):
    ensure_defaults(user_id)
    clear_state(user_id)
    text = (
        f"<b>Kunlik Xarajatlarim</b>\n\n"
        f"Salom, {esc(name)}!\n\n"
        f"Summani yozing — qolganini bot so‘raydi.\n"
        f"Yoki menyudan tanlang."
    )
    send_message(chat_id, text, main_menu())


def handle_callback(cb):
    try:
        process_callback(cb)
    except Exception:
        traceback.print_exc()
        answer_callback(cb["id"], "Xatolik yuz berdi. Qaytadan urinib ko‘ring.", True)


def process_callback(cb):
    cid = cb["id"]
    data = cb.get("data", "")
    msg = cb.get("message")
    if not msg:
        answer_callback(cid)
        return
    chat_id = msg["chat"]["id"]
    mid = msg["message_id"]
    uid = cb["from"]["id"]
    ensure_defaults(uid)

    if data == "back_main":
        clear_state(uid)
        edit_message(chat_id, mid, "<b>Bosh menyu</b>", main_menu())
        answer_callback(cid)
        return

    if data == "new_entry":
        set_state(uid, "waiting_amount")
        edit_message(chat_id, mid, "<b>Summani kiriting</b>\n\nMasalan: 45000", back_only())
        answer_callback(cid)
        return

    if data == "delete_last":
        conn = db()
        cur = conn.cursor()
        cur.execute("SELECT id, type, amount FROM transactions WHERE user_id = ? ORDER BY id DESC LIMIT 1", (uid,))
        row = cur.fetchone()
        if row:
            cur.execute("DELETE FROM transactions WHERE id = ?", (row[0],))
            conn.commit()
            sign = "−" if row[1] == "expense" else "+"
            edit_message(chat_id, mid, f"✅ Oxirgi yozuv o‘chirildi: {sign}{row[2]:,.0f}", main_menu())
        else:
            edit_message(chat_id, mid, "O‘chirish uchun yozuv yo‘q.", main_menu())
        conn.close()
        answer_callback(cid)
        return

    if data.startswith("type_"):
        kind = data.split("_")[1]
        st = get_state(uid)
        if st["state"] != "waiting_type":
            answer_callback(cid, NO_STATE_MSG, True)
            return
        st["data"]["type"] = kind
        set_state(uid, "waiting_wallet", st["data"])
        edit_message(chat_id, mid, "<b>Hamyonni tanlang</b>", wallet_kb(uid))
        answer_callback(cid)
        return

    if data.startswith("wallet_"):
        st = get_state(uid)
        if st["state"] != "waiting_wallet":
            answer_callback(cid, NO_STATE_MSG, True)
            return
        wid = data.split("_", 1)[1]
        conn = db()
        cur = conn.cursor()
        cur.execute("SELECT name FROM wallets WHERE id = ? AND user_id = ?", (wid, uid))
        row = cur.fetchone()
        conn.close()
        if not row:
            answer_callback(cid, "Hamyon topilmadi", True)
            return
        st["data"]["wallet"] = row[0]
        set_state(uid, "waiting_category", st["data"])
        edit_message(chat_id, mid, "<b>Kategoriyani tanlang</b>", categories_kb(uid, st["data"]["type"]))
        answer_callback(cid)
        return

    if data.startswith("cat_"):
        cat_id = data.split("_")[1]
        st = get_state(uid)
        if st["state"] != "waiting_category":
            answer_callback(cid, NO_STATE_MSG, True)
            return
        st["data"]["category"] = cat_id
        set_state(uid, "waiting_note", st["data"])
        edit_message(chat_id, mid, "<b>Izoh</b>\n\nYozing yoki pastdagi tugmani bosing.", note_kb())
        answer_callback(cid)
        return

    if data == "save_no_note":
        st = get_state(uid)
        if st["state"] != "waiting_note":
            answer_callback(cid, NO_STATE_MSG, True)
            return
        save_transaction(uid, st["data"], "")
        edit_message(chat_id, mid, "✅ <b>Saqlandi</b>", main_menu())
        clear_state(uid)
        answer_callback(cid)
        return

    if data == "reports":
        edit_message(chat_id, mid, "<b>Hisobotlar</b>", reports_kb())
        answer_callback(cid)
        return

    if data in ("rep_today", "rep_yesterday", "rep_month", "rep_week"):
        now = datetime.now(TZ)
        if data == "rep_today":
            start = now.replace(hour=0, minute=0, second=0, microsecond=0)
            end = now
            title = "Bugun"
        elif data == "rep_yesterday":
            y = now - timedelta(days=1)
            start = y.replace(hour=0, minute=0, second=0, microsecond=0)
            end = y.replace(hour=23, minute=59, second=59)
            title = "Kecha"
        elif data == "rep_week":
            start = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
            end = now
            title = "Bu hafta"
        else:
            start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
            end = now
            title = "Bu oy"
        rows = get_period_data(uid, start, end)
        edit_message(chat_id, mid, f"<b>{title}</b>\n\n" + format_list(rows, uid), back_only())
        answer_callback(cid)
        return

    if data == "rep_chart":
        now = datetime.now(TZ)
        start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        conn = db()
        cur = conn.cursor()
        cur.execute("""
            SELECT category, SUM(amount) FROM transactions
            WHERE user_id = ? AND type = 'expense' AND created_at >= ?
            GROUP BY category ORDER BY SUM(amount) DESC
        """, (uid, start.isoformat()))
        rows = cur.fetchall()
        conn.close()
        cats = {str(c[0]): f"{c[1]} {c[2]}" for c in get_categories(uid, "expense")}
        chart_data = [(cats.get(str(c_id), "—"), amt) for c_id, amt in rows]
        edit_message(chat_id, mid, make_pie_text(chart_data), back_only())
        answer_callback(cid)
        return

    if data == "balance":
        inc, exp = get_month_totals(uid)
        text = (
            f"<b>Balans · Bu oy</b>\n\n"
            f"Daromad     {inc:,.0f}\n"
            f"Xarajat     {exp:,.0f}\n"
            f"━━━━━━━━━━━━━━\n"
            f"Sof balans  <b>{inc - exp:,.0f}</b> so‘m"
        )
        edit_message(chat_id, mid, text, back_only())
        answer_callback(cid)
        return

    if data == "budget":
        conn = db()
        cur = conn.cursor()
        cur.execute("SELECT monthly_limit FROM budgets WHERE user_id = ?", (uid,))
        row = cur.fetchone()
        limit = row[0] if row else 0
        conn.close()
        if limit == 0:
            text = "<b>Byudjet</b>\n\nHali belgilanmagan."
            kb = {"inline_keyboard": [
                [{"text": "Belgilash", "callback_data": "set_budget"}],
                [{"text": "⬅️ Orqaga", "callback_data": "back_main"}]
            ]}
        else:
            _, exp = get_month_totals(uid)
            left = limit - exp
            pct = min(exp / limit * 100, 100)
            bar = "█" * int(pct // 5) + "░" * (20 - int(pct // 5))
            text = (
                f"<b>Byudjet</b>\n\n"
                f"Limit       {limit:,.0f}\n"
                f"Sarflangan  {exp:,.0f}\n"
                f"<code>{bar}</code> {pct:.0f}%\n\n"
                f"Qolgan      <b>{left:,.0f}</b>"
            )
            kb = {"inline_keyboard": [
                [{"text": "O‘zgartirish", "callback_data": "set_budget"}],
                [{"text": "⬅️ Orqaga", "callback_data": "back_main"}]
            ]}
        edit_message(chat_id, mid, text, kb)
        answer_callback(cid)
        return

    if data == "set_budget":
        set_state(uid, "waiting_budget")
        edit_message(chat_id, mid, "<b>Oylik byudjet</b>\n\nSummani kiriting:", back_only())
        answer_callback(cid)
        return

    if data == "goals":
        conn = db()
        cur = conn.cursor()
        cur.execute("SELECT id, name, target, current FROM goals WHERE user_id = ?", (uid,))
        rows = cur.fetchall()
        conn.close()
        if not rows:
            text = "<b>Maqsadlar</b>\n\nHali maqsad yo‘q."
        else:
            lines = ["<b>Maqsadlar</b>\n"]
            for gid, name, target, current in rows:
                pct = min(current / target * 100, 100) if target > 0 else 0
                lines.append(f"🏆 {esc(name)}\n{current:,.0f} / {target:,.0f} ({pct:.0f}%)")
            text = "\n\n".join(lines)
        kb = {"inline_keyboard": [
            [{"text": "➕ Yangi maqsad", "callback_data": "add_goal"}],
            [{"text": "⬅️ Orqaga", "callback_data": "back_main"}]
        ]}
        edit_message(chat_id, mid, text, kb)
        answer_callback(cid)
        return

    if data == "add_goal":
        set_state(uid, "waiting_goal_name")
        edit_message(chat_id, mid, "Maqsad nomini yozing:\n\nMasalan: Telefon", back_only())
        answer_callback(cid)
        return

    if data == "wallets":
        wallets = get_wallets(uid)
        text = "<b>Hamyonlar</b>\n\n" + "\n".join(f"• {esc(name)}" for _, name in wallets)
        kb = {"inline_keyboard": [
            [{"text": "➕ Yangi hamyon", "callback_data": "add_wallet"}],
            [{"text": "⬅️ Orqaga", "callback_data": "back_main"}]
        ]}
        edit_message(chat_id, mid, text, kb)
        answer_callback(cid)
        return

    if data == "add_wallet":
        set_state(uid, "waiting_wallet_name")
        edit_message(chat_id, mid, "Yangi hamyon nomini yozing:\n\nMasalan: Karta yoki Naqd", back_only())
        answer_callback(cid)
        return

    if data == "recurring":
        conn = db()
        cur = conn.cursor()
        cur.execute("SELECT id, type, amount, note, day_of_month FROM recurring WHERE user_id = ?", (uid,))
        rows = cur.fetchall()
        conn.close()
        if not rows:
            text = "<b>Takrorlanuvchi to‘lovlar</b>\n\nHali yo‘q."
        else:
            lines = ["<b>Takrorlanuvchi</b>\n"]
            for rid, t, amt, note, day in rows:
                sign = "−" if t == "expense" else "+"
                lines.append(f"{sign}{amt:,.0f} · {esc(note or '—')} (har oyning {day}-kunida)")
            text = "\n".join(lines)
        kb = {"inline_keyboard": [
            [{"text": "➕ Qo‘shish", "callback_data": "add_recurring"}],
            [{"text": "⬅️ Orqaga", "callback_data": "back_main"}]
        ]}
        edit_message(chat_id, mid, text, kb)
        answer_callback(cid)
        return

    if data == "add_recurring":
        set_state(uid, "waiting_rec_amount")
        edit_message(chat_id, mid, "Takrorlanuvchi summani kiriting:", back_only())
        answer_callback(cid)
        return

    if data == "search":
        set_state(uid, "waiting_search")
        edit_message(chat_id, mid, "Qidirish uchun so‘z yoki summa yozing:\n\nMasalan: restoran yoki 50000", back_only())
        answer_callback(cid)
        return

    if data == "export":
        now = datetime.now(TZ)
        start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        rows = get_period_data(uid, start, now)
        if not rows:
            answer_callback(cid, "Bu oyda yozuv yo‘q", True)
            return
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(["Sana", "Tur", "Summa", "Kategoriya", "Izoh", "Hamyon"])
        cats = {str(c[0]): f"{c[1]} {c[2]}" for c in get_categories(uid, "expense") + get_categories(uid, "income")}
        for t, amt, cat, note, dt, wallet in rows:
            ds = datetime.fromisoformat(dt).strftime("%Y-%m-%d %H:%M")
            tur = "Xarajat" if t == "expense" else "Daromad"
            writer.writerow([ds, tur, amt, cats.get(str(cat), cat), note or "", wallet])
        csv_text = output.getvalue()
        send_message(chat_id, f"<b>Eksport (CSV)</b>\n\n<pre>{esc(csv_text[:3500])}</pre>\n\nNusxa oling va .csv fayl sifatida saqlang.")
        answer_callback(cid)
        return

    if data == "settings":
        conn = db()
        cur = conn.cursor()
        cur.execute("SELECT reminders FROM user_settings WHERE user_id = ?", (uid,))
        row = cur.fetchone()
        conn.close()
        times = row[0] if row else ",".join(DEFAULT_REMINDERS)
        text = f"<b>Sozlamalar</b>\n\nEslatma vaqtlari:\n{times.replace(',', ', ')}"
        kb = {"inline_keyboard": [
            [{"text": "Eslatma vaqtlarini o‘zgartirish", "callback_data": "set_reminders"}],
            [{"text": "⬅️ Orqaga", "callback_data": "back_main"}]
        ]}
        edit_message(chat_id, mid, text, kb)
        answer_callback(cid)
        return

    if data == "set_reminders":
        set_state(uid, "waiting_reminders")
        edit_message(chat_id, mid, "Yangi eslatma vaqtlarini vergul bilan yozing:\n\nMasalan: 09:00,14:00,20:00", back_only())
        answer_callback(cid)
        return

    # ---------- Kategoriyalar ----------
    if data == "manage_cats":
        kb = {"inline_keyboard": [
            [{"text": "🔴 Xarajat kategoriyalari", "callback_data": "cats_expense"}],
            [{"text": "🟢 Daromad kategoriyalari", "callback_data": "cats_income"}],
            [{"text": "⬅️ Orqaga", "callback_data": "back_main"}]
        ]}
        edit_message(chat_id, mid, "<b>Kategoriyalar</b>\n\nTurini tanlang:", kb)
        answer_callback(cid)
        return

    if data in ("cats_expense", "cats_income"):
        kind = "expense" if data == "cats_expense" else "income"
        title = "Xarajat kategoriyalari" if kind == "expense" else "Daromad kategoriyalari"
        cats = get_categories(uid, kind)
        buttons = []
        for cat_id, emoji, name in cats:
            buttons.append([{"text": f"{emoji} {name}", "callback_data": f"catmenu_{cat_id}"}])
        buttons.append([{"text": "➕ Yangi qo‘shish", "callback_data": f"add_cat_{kind}"}])
        buttons.append([{"text": "⬅️ Orqaga", "callback_data": "manage_cats"}])
        edit_message(chat_id, mid, f"<b>{title}</b>", {"inline_keyboard": buttons})
        answer_callback(cid)
        return

    if data.startswith("catmenu_"):
        cat_id = data.split("_")[1]
        conn = db()
        cur = conn.cursor()
        cur.execute("SELECT emoji, name, type FROM categories WHERE id = ? AND user_id = ?", (cat_id, uid))
        row = cur.fetchone()
        conn.close()
        if not row:
            answer_callback(cid, "Topilmadi", True)
            return
        emoji, name, kind = row
        kb = {"inline_keyboard": [
            [{"text": "✏️ Tahrirlash", "callback_data": f"edit_cat_{cat_id}"}],
            [{"text": "🗑 O‘chirish", "callback_data": f"del_cat_{cat_id}"}],
            [{"text": "⬅️ Orqaga", "callback_data": f"cats_{kind}"}]
        ]}
        edit_message(chat_id, mid, f"<b>{emoji} {esc(name)}</b>\n\nNima qilmoqchisiz?", kb)
        answer_callback(cid)
        return

    if data.startswith("add_cat_"):
        kind = data.split("_")[2]
        set_state(uid, "adding_cat", {"type": kind})
        edit_message(chat_id, mid, "Yangi kategoriya nomini yozing:\n\nMasalan: 🍔 Restoran", back_only())
        answer_callback(cid)
        return

    if data.startswith("edit_cat_"):
        cat_id = data.split("_")[2]
        set_state(uid, "editing_cat", {"id": cat_id})
        edit_message(chat_id, mid, "Yangi nomni yozing:\n\nMasalan: 🍔 Ovqat", back_only())
        answer_callback(cid)
        return

    if data.startswith("del_cat_"):
        cat_id = data.split("_")[2]
        conn = db()
        cur = conn.cursor()
        cur.execute("SELECT type FROM categories WHERE id = ? AND user_id = ?", (cat_id, uid))
        row = cur.fetchone()
        kind = row[0] if row else "expense"
        cur.execute("DELETE FROM categories WHERE id = ? AND user_id = ?", (cat_id, uid))
        conn.commit()
        conn.close()
        edit_message(chat_id, mid, "✅ O‘chirildi.", {"inline_keyboard": [[{"text": "⬅️ Orqaga", "callback_data": f"cats_{kind}"}]]})
        answer_callback(cid)
        return

    answer_callback(cid)


def split_emoji_name(text):
    """'🍔 Restoran' -> ('🍔', 'Restoran'); emoji bo'lmasa ('📦', text)."""
    parts = text.split(maxsplit=1)
    if len(parts) == 2 and len(parts[0]) <= 2:
        return parts[0], parts[1]
    return "📦", text


def handle_message(message):
    chat_id = message["chat"]["id"]
    uid = message["from"]["id"]
    text = (message.get("text") or "").strip()
    name = message["from"].get("first_name", "")

    if text == "/start":
        handle_start(chat_id, uid, name)
        return

    ensure_defaults(uid)
    st = get_state(uid)
    state = st["state"]

    if state == "waiting_amount":
        try:
            amount = parse_amount(text)
        except ValueError:
            send_message(chat_id, "Noto‘g‘ri summa. Faqat raqam yozing, masalan: 45000")
            return
        set_state(uid, "waiting_type", {"amount": amount})
        send_message(chat_id, f"<b>{amount:,.0f} so‘m</b>\n\nBu nima?", type_kb())
        return

    if state == "waiting_note":
        note = "" if text == "-" else text
        save_transaction(uid, st["data"], note)
        send_message(chat_id, "✅ Saqlandi", main_menu())
        clear_state(uid)
        return

    if state == "waiting_budget":
        try:
            limit = parse_amount(text)
        except ValueError:
            send_message(chat_id, "Noto‘g‘ri summa.")
            return
        conn = db()
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO budgets (user_id, monthly_limit) VALUES (?, ?) ON CONFLICT(user_id) DO UPDATE SET monthly_limit = ?",
            (uid, limit, limit)
        )
        conn.commit()
        conn.close()
        send_message(chat_id, f"Byudjet {limit:,.0f} so‘m belgilandi.", main_menu())
        clear_state(uid)
        return

    if state == "waiting_goal_name":
        set_state(uid, "waiting_goal_target", {"name": text[:100]})
        send_message(chat_id, "Maqsad summasini kiriting:")
        return

    if state == "waiting_goal_target":
        try:
            target = parse_amount(text)
        except ValueError:
            send_message(chat_id, "Noto‘g‘ri summa.")
            return
        conn = db()
        cur = conn.cursor()
        cur.execute("INSERT INTO goals (user_id, name, target) VALUES (?, ?, ?)", (uid, st["data"]["name"], target))
        conn.commit()
        conn.close()
        send_message(chat_id, f"✅ Maqsad qo‘shildi: {esc(st['data']['name'])} — {target:,.0f}", main_menu())
        clear_state(uid)
        return

    if state == "waiting_wallet_name":
        wname = text[:30]
        conn = db()
        cur = conn.cursor()
        try:
            cur.execute("INSERT INTO wallets (user_id, name) VALUES (?, ?)", (uid, wname))
            conn.commit()
            send_message(chat_id, f"✅ Hamyon qo‘shildi: {esc(wname)}", main_menu())
        except sqlite3.IntegrityError:
            send_message(chat_id, "Bu nom allaqachon bor.")
        conn.close()
        clear_state(uid)
        return

    if state == "waiting_rec_amount":
        try:
            amount = parse_amount(text)
        except ValueError:
            send_message(chat_id, "Noto‘g‘ri summa.")
            return
        set_state(uid, "waiting_rec_day", {"amount": amount})
        send_message(chat_id, "Har oyning nechanchi kunida qo‘shilsin? (1-28)")
        return

    if state == "waiting_rec_day":
        try:
            day = int(text)
            if not 1 <= day <= 28:
                raise ValueError
        except ValueError:
            send_message(chat_id, "1 dan 28 gacha raqam kiriting.")
            return
        conn = db()
        cur = conn.cursor()
        cur.execute(
            """INSERT INTO recurring (user_id, type, amount, note, wallet, day_of_month)
               VALUES (?, 'expense', ?, ?, 'Asosiy', ?)""",
            (uid, st["data"]["amount"], "Takrorlanuvchi", day)
        )
        conn.commit()
        conn.close()
        send_message(chat_id, f"✅ Har oyning {day}-kunida {st['data']['amount']:,.0f} so‘m qo‘shiladi.", main_menu())
        clear_state(uid)
        return

    if state == "waiting_search":
        conn = db()
        cur = conn.cursor()
        like = f"%{text}%"
        cur.execute("""
            SELECT type, amount, category, note, created_at, wallet FROM transactions
            WHERE user_id = ? AND (note LIKE ? OR CAST(amount AS TEXT) LIKE ?)
            ORDER BY id DESC LIMIT 15
        """, (uid, like, like))
        rows = cur.fetchall()
        conn.close()
        if rows:
            send_message(chat_id, "<b>Qidiruv natijasi</b>\n\n" + format_list(rows, uid), main_menu())
        else:
            send_message(chat_id, "Hech narsa topilmadi.", main_menu())
        clear_state(uid)
        return

    if state == "waiting_reminders":
        times = parse_times(text)
        if not times:
            send_message(chat_id, "Noto‘g‘ri format. Masalan: 09:00,14:00,20:00")
            return
        conn = db()
        cur = conn.cursor()
        cur.execute("UPDATE user_settings SET reminders = ? WHERE user_id = ?", (",".join(times), uid))
        conn.commit()
        conn.close()
        send_message(chat_id, "✅ Eslatma vaqtlari yangilandi.", main_menu())
        clear_state(uid)
        return

    if state == "editing_cat":
        emoji, cname = split_emoji_name(text)
        conn = db()
        cur = conn.cursor()
        cur.execute("UPDATE categories SET name = ?, emoji = ? WHERE id = ? AND user_id = ?", (cname, emoji, st["data"]["id"], uid))
        conn.commit()
        conn.close()
        send_message(chat_id, f"✅ Yangilandi: {emoji} {esc(cname)}", main_menu())
        clear_state(uid)
        return

    if state == "adding_cat":
        emoji, cname = split_emoji_name(text)
        conn = db()
        cur = conn.cursor()
        cur.execute("INSERT INTO categories (user_id, type, name, emoji) VALUES (?, ?, ?, ?)", (uid, st["data"]["type"], cname, emoji))
        conn.commit()
        conn.close()
        send_message(chat_id, f"✅ Qo‘shildi: {emoji} {esc(cname)}", main_menu())
        clear_state(uid)
        return

    # Holat yo'q va summa yozilsa — avtomatik yangi yozuv
    try:
        amount = parse_amount(text)
    except ValueError:
        send_message(chat_id, "Summani yozing yoki menyudan tanlang.", main_menu())
        return
    set_state(uid, "waiting_type", {"amount": amount})
    send_message(chat_id, f"<b>{amount:,.0f} so‘m</b>\n\nBu nima?", type_kb())


# ==================== ESLATMA + TAKRORLANUVCHI ====================
def check_reminders_and_recurring():
    now = datetime.now(TZ)
    current_time = now.strftime("%H:%M")
    today = now.strftime("%Y-%m-%d")
    day = now.day

    conn = db()
    cur = conn.cursor()

    # Takrorlanuvchi to'lovlar
    cur.execute("SELECT id, user_id, type, amount, category, note, wallet, day_of_month, last_added FROM recurring")
    for rid, uid, t, amt, cat, note, wallet, dom, last in cur.fetchall():
        if day == dom and last != today:
            cur.execute(
                """INSERT INTO transactions (user_id, type, amount, category, note, wallet, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (uid, t, amt, cat or "0", note, wallet, now.isoformat())
            )
            cur.execute("UPDATE recurring SET last_added = ? WHERE id = ?", (today, rid))
            conn.commit()
            send_message(uid, f"🔄 Takrorlanuvchi qo‘shildi: {amt:,.0f} so‘m")

    # Eslatmalar
    cur.execute("SELECT DISTINCT user_id FROM transactions UNION SELECT user_id FROM user_settings")
    users = [r[0] for r in cur.fetchall()]
    for uid in users:
        cur.execute("SELECT reminders FROM user_settings WHERE user_id = ?", (uid,))
        row = cur.fetchone()
        times = [x.strip() for x in (row[0] if row else ",".join(DEFAULT_REMINDERS)).split(",")]
        if current_time not in times:
            continue
        cur.execute("SELECT 1 FROM reminder_log WHERE user_id=? AND date=? AND time=?", (uid, today, current_time))
        if cur.fetchone():
            continue
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        cur.execute("SELECT COUNT(*) FROM transactions WHERE user_id=? AND type='expense' AND created_at>=?", (uid, start.isoformat()))
        if cur.fetchone()[0] == 0:
            send_message(uid, "🔔 Eslatma\n\nBugun xarajat qo‘shdingizmi?")
        cur.execute("INSERT OR IGNORE INTO reminder_log (user_id, date, time) VALUES (?,?,?)", (uid, today, current_time))
        conn.commit()

    conn.commit()
    conn.close()


# ==================== MAIN ====================
def main():
    if not BOT_TOKEN:
        log("BOT_TOKEN topilmadi! Render > Environment bo‘limida BOT_TOKEN ni kiriting.")
        return
    log("Bot ishga tushdi (Toshkent vaqti bilan)")
    offset = 0
    last_check = 0
    while True:
        try:
            if time.time() - last_check > 30:
                try:
                    check_reminders_and_recurring()
                except Exception:
                    traceback.print_exc()
                last_check = time.time()

            res = api_request("getUpdates", {"offset": offset, "timeout": 20, "allowed_updates": ["message", "callback_query"]})
            if not res or not res.get("ok"):
                time.sleep(5)
                continue

            for u in res.get("result", []):
                offset = u["update_id"] + 1
                try:
                    if "message" in u:
                        handle_message(u["message"])
                    elif "callback_query" in u:
                        handle_callback(u["callback_query"])
                except Exception:
                    traceback.print_exc()
        except KeyboardInterrupt:
            break
        except Exception:
            traceback.print_exc()
            time.sleep(5)


if __name__ == "__main__":
    main()
