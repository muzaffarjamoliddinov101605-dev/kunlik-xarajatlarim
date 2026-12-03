import urllib.request
import json
import sqlite3
import time
import csv
import io
from datetime import datetime, timedelta

# ==================== SOZLAMALAR ====================
BOT_TOKEN = "8963567656:AAEa-Vx3UIkIv8vuwbQwgiPyoETJzRmi8Tg"
API_URL = f"https://api.telegram.org/bot{BOT_TOKEN}/"

REMINDER_TIMES = ["10:00", "13:00", "16:00", "19:00", "21:00"]

# ==================== DATABASE ====================
def init_db():
    conn = sqlite3.connect("expenses.db")
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            type TEXT,
            amount REAL,
            category TEXT,
            note TEXT,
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

def ensure_default_categories(user_id):
    conn = sqlite3.connect("expenses.db")
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM categories WHERE user_id = ?", (user_id,))
    if cur.fetchone()[0] == 0:
        for e, n in DEFAULT_EXPENSE:
            cur.execute("INSERT INTO categories (user_id, type, name, emoji) VALUES (?, 'expense', ?, ?)", (user_id, n, e))
        for e, n in DEFAULT_INCOME:
            cur.execute("INSERT INTO categories (user_id, type, name, emoji) VALUES (?, 'income', ?, ?)", (user_id, n, e))
        conn.commit()
    conn.close()

def get_categories(user_id, cat_type):
    conn = sqlite3.connect("expenses.db")
    cur = conn.cursor()
    cur.execute("SELECT id, emoji, name FROM categories WHERE user_id = ? AND type = ? ORDER BY id", (user_id, cat_type))
    rows = cur.fetchall()
    conn.close()
    return rows

# ==================== API ====================
def api_request(method, data=None):
    url = API_URL + method
    if data is None: data = {}
    data = json.dumps(data).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception as e:
        print(f"API: {e}")
        return None

def send_message(chat_id, text, reply_markup=None):
    data = {"chat_id": chat_id, "text": text, "parse_mode": "HTML"}
    if reply_markup: data["reply_markup"] = reply_markup
    return api_request("sendMessage", data)

def edit_message(chat_id, message_id, text, reply_markup=None):
    data = {"chat_id": chat_id, "message_id": message_id, "text": text, "parse_mode": "HTML"}
    if reply_markup: data["reply_markup"] = reply_markup
    return api_request("editMessageText", data)

def answer_callback(callback_id, text=None, show_alert=False):
    data = {"callback_query_id": callback_id}
    if text: data.update({"text": text, "show_alert": show_alert})
    return api_request("answerCallbackQuery", data)

# ==================== KEYBOARDS ====================
def main_menu():
    return {"inline_keyboard": [
        [{"text": "➕ Yangi yozuv", "callback_data": "new_entry"}],
        [{"text": "📊 Hisobotlar", "callback_data": "reports"}, {"text": "💰 Balans", "callback_data": "balance"}],
        [{"text": "🎯 Byudjet", "callback_data": "budget"}, {"text": "🏷 Kategoriyalar", "callback_data": "manage_cats"}],
        [{"text": "📋 Oxirgi yozuvlar", "callback_data": "last10"}, {"text": "📥 Eksport", "callback_data": "export_excel"}]
    ]}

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

def categories_kb(user_id, kind):
    cats = get_categories(user_id, kind)
    buttons = []
    row = []
    for cid, emoji, name in cats:
        row.append({"text": f"{emoji} {name}", "callback_data": f"cat_{cid}"})
        if len(row) == 2:
            buttons.append(row)
            row = []
    if row: buttons.append(row)
    buttons.append([{"text": "❌ Bekor qilish", "callback_data": "back_main"}])
    return {"inline_keyboard": buttons}

def reports_kb():
    return {"inline_keyboard": [
        [{"text": "📅 Bugun", "callback_data": "rep_today"}, {"text": "📆 Kecha", "callback_data": "rep_yesterday"}],
        [{"text": "📊 Bu oy", "callback_data": "rep_month"}, {"text": "📈 Diagramma", "callback_data": "rep_chart"}],
        [{"text": "⬅️ Orqaga", "callback_data": "back_main"}]
    ]}

def back_only():
    return {"inline_keyboard": [[{"text": "⬅️ Bosh menyu", "callback_data": "back_main"}]]}

def cats_manage_kb():
    return {"inline_keyboard": [
        [{"text": "➕ Qo‘shish", "callback_data": "add_cat_menu"}],
        [{"text": "✏️ Tahrirlash", "callback_data": "edit_cat_menu"}],
        [{"text": "🗑 O‘chirish", "callback_data": "del_cat_menu"}],
        [{"text": "⬅️ Orqaga", "callback_data": "back_main"}]
    ]}

def cats_list_kb(user_id, action):
    """action: edit or del"""
    cats = get_categories(user_id, "expense") + get_categories(user_id, "income")
    buttons = []
    for cid, emoji, name in cats:
        buttons.append([{"text": f"{emoji} {name}", "callback_data": f"{action}_cat_{cid}"}])
    buttons.append([{"text": "⬅️ Orqaga", "callback_data": "manage_cats"}])
    return {"inline_keyboard": buttons}

# ==================== FORMAT ====================
def get_period_data(user_id, start, end):
    conn = sqlite3.connect("expenses.db")
    cur = conn.cursor()
    cur.execute("""
        SELECT type, amount, category, note, created_at FROM transactions
        WHERE user_id = ? AND created_at BETWEEN ? AND ?
        ORDER BY created_at DESC
    """, (user_id, start.isoformat(), end.isoformat()))
    rows = cur.fetchall()
    conn.close()
    return rows

def format_list(rows, user_id):
    if not rows:
        return "Hozircha yozuv yo‘q."
    conn = sqlite3.connect("expenses.db")
    cur = conn.cursor()
    cur.execute("SELECT id, emoji, name FROM categories WHERE user_id = ?", (user_id,))
    cat_map = {str(r[0]): f"{r[1]} {r[2]}" for r in cur.fetchall()}
    conn.close()

    lines = []
    exp = inc = 0
    for t, amt, cat, note, dt in rows:
        tm = datetime.fromisoformat(dt).strftime("%d.%m %H:%M")
        name = cat_map.get(str(cat), "—")
        note_s = f" · {note}" if note else ""
        if t == "expense":
            lines.append(f"🔴 −{amt:,.0f}  {name}{note_s}  <i>{tm}</i>")
            exp += amt
        else:
            lines.append(f"🟢 +{amt:,.0f}  {name}{note_s}  <i>{tm}</i>")
            inc += amt
    text = "\n".join(lines)
    text += f"\n\n━━━━━━━━━━━━━━━━\n"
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
    lines = ["<b>Diagramma</b>\n"]
    for name, val in data:
        pct = val / total * 100
        bar_len = int(pct / 5)
        bar = "●" * bar_len + "○" * (20 - bar_len)
        lines.append(f"{name}\n<code>{bar}</code> {pct:.0f}%  ·  {val:,.0f}")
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

# ==================== HANDLERS ====================
def handle_start(chat_id, user_id, name):
    ensure_default_categories(user_id)
    clear_state(user_id)
    text = (
        f"<b>Kunlik Xarajatlarim</b>\n\n"
        f"Salom, {name}.\n\n"
        f"Summani yozing — qolganini bot so‘raydi."
    )
    send_message(chat_id, text, main_menu())

def handle_callback(cb):
    cid = cb["id"]
    data = cb["data"]
    msg = cb["message"]
    chat_id = msg["chat"]["id"]
    mid = msg["message_id"]
    uid = cb["from"]["id"]
    ensure_default_categories(uid)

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

    if data.startswith("type_"):
        kind = data.split("_")[1]
        st = get_state(uid)
        if st["state"] != "waiting_type":
            answer_callback(cid, "Avval summani kiriting", True)
            return
        st["data"]["type"] = kind
        set_state(uid, "waiting_category", st["data"])
        edit_message(chat_id, mid, "<b>Kategoriyani tanlang</b>", categories_kb(uid, kind))
        answer_callback(cid)
        return

    if data.startswith("cat_"):
        cat_id = data.split("_")[1]
        st = get_state(uid)
        if st["state"] != "waiting_category":
            answer_callback(cid)
            return
        st["data"]["category"] = cat_id
        set_state(uid, "waiting_note", st["data"])
        edit_message(chat_id, mid, "<b>Izoh</b>\n\nYozing yoki pastdagi tugmani bosing.", note_kb())
        answer_callback(cid)
        return

    if data == "save_no_note":
        st = get_state(uid)
        if st["state"] != "waiting_note":
            answer_callback(cid)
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

    if data == "rep_today":
        now = datetime.now()
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        rows = get_period_data(uid, start, now)
        edit_message(chat_id, mid, "<b>Bugun</b>\n\n" + format_list(rows, uid), back_only())
        answer_callback(cid)
        return

    if data == "rep_yesterday":
        y = datetime.now() - timedelta(days=1)
        start = y.replace(hour=0, minute=0, second=0, microsecond=0)
        end = y.replace(hour=23, minute=59, second=59)
        rows = get_period_data(uid, start, end)
        edit_message(chat_id, mid, "<b>Kecha</b>\n\n" + format_list(rows, uid), back_only())
        answer_callback(cid)
        return

    if data == "rep_month":
        now = datetime.now()
        start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        rows = get_period_data(uid, start, now)
        edit_message(chat_id, mid, "<b>Bu oy</b>\n\n" + format_list(rows, uid), back_only())
        answer_callback(cid)
        return

    if data == "rep_chart":
        now = datetime.now()
        start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        conn = sqlite3.connect("expenses.db")
        cur = conn.cursor()
        cur.execute("""
            SELECT category, SUM(amount) FROM transactions
            WHERE user_id = ? AND type = 'expense' AND created_at >= ?
            GROUP BY category ORDER BY SUM(amount) DESC
        """, (uid, start.isoformat()))
        rows = cur.fetchall()
        conn.close()
        cats = {str(c[0]): f"{c[1]} {c[2]}" for c in get_categories(uid, "expense")}
        chart_data = [(cats.get(str(cid), "—"), amt) for cid, amt in rows]
        text = make_pie_text(chart_data)
        edit_message(chat_id, mid, text, back_only())
        answer_callback(cid)
        return

    if data == "balance":
        now = datetime.now()
        start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        conn = sqlite3.connect("expenses.db")
        cur = conn.cursor()
        cur.execute("""
            SELECT type, SUM(amount) FROM transactions
            WHERE user_id = ? AND created_at >= ? GROUP BY type
        """, (uid, start.isoformat()))
        d = {r[0]: r[1] or 0 for r in cur.fetchall()}
        conn.close()
        inc = d.get("income", 0)
        exp = d.get("expense", 0)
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
        conn = sqlite3.connect("expenses.db")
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
            _, exp = get_month_simple(uid)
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

    if data == "last10":
        conn = sqlite3.connect("expenses.db")
        cur = conn.cursor()
        cur.execute("""
            SELECT type, amount, category, note, created_at FROM transactions
            WHERE user_id = ? ORDER BY id DESC LIMIT 10
        """, (uid,))
        rows = cur.fetchall()
        conn.close()
        edit_message(chat_id, mid, "<b>Oxirgi yozuvlar</b>\n\n" + format_list(rows, uid), back_only())
        answer_callback(cid)
        return

    if data == "manage_cats":
        edit_message(chat_id, mid, "<b>Kategoriyalar</b>\n\nNima qilmoqchisiz?", cats_manage_kb())
        answer_callback(cid)
        return

    if data == "add_cat_menu":
        kb = {"inline_keyboard": [
            [{"text": "🔴 Xarajat", "callback_data": "add_cat_expense"}, {"text": "🟢 Daromad", "callback_data": "add_cat_income"}],
            [{"text": "⬅️ Orqaga", "callback_data": "manage_cats"}]
        ]}
        edit_message(chat_id, mid, "<b>Yangi kategoriya</b>\n\nTurini tanlang:", kb)
        answer_callback(cid)
        return

    if data == "add_cat_expense":
        set_state(uid, "adding_cat", {"type": "expense"})
        edit_message(chat_id, mid, "Yangi xarajat kategoriyasi nomini yozing:\n\nMasalan: 🍔 Restoran", back_only())
        answer_callback(cid)
        return

    if data == "add_cat_income":
        set_state(uid, "adding_cat", {"type": "income"})
        edit_message(chat_id, mid, "Yangi daromad kategoriyasi nomini yozing:\n\nMasalan: 💼 Bonus", back_only())
        answer_callback(cid)
        return

    if data == "edit_cat_menu":
        edit_message(chat_id, mid, "<b>Tahrirlash</b>\n\nQaysi kategoriyani o‘zgartirasiz?", cats_list_kb(uid, "edit"))
        answer_callback(cid)
        return

    if data.startswith("edit_cat_"):
        cat_id = data.split("_")[2]
        set_state(uid, "editing_cat", {"id": cat_id})
        edit_message(chat_id, mid, "Yangi nomni yozing:\n\nMasalan: 🍔 Ovqat", back_only())
        answer_callback(cid)
        return

    if data == "del_cat_menu":
        edit_message(chat_id, mid, "<b>O‘chirish</b>\n\nQaysi kategoriyani o‘chirasiz?", cats_list_kb(uid, "del"))
        answer_callback(cid)
        return

    if data.startswith("del_cat_"):
        cat_id = data.split("_")[2]
        conn = sqlite3.connect("expenses.db")
        cur = conn.cursor()
        cur.execute("DELETE FROM categories WHERE id = ? AND user_id = ?", (cat_id, uid))
        conn.commit()
        conn.close()
        edit_message(chat_id, mid, "✅ Kategoriya o‘chirildi.", cats_manage_kb())
        answer_callback(cid)
        return

    if data == "export_excel":
        now = datetime.now()
        start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        rows = get_period_data(uid, start, now)
        if not rows:
            answer_callback(cid, "Bu oyda yozuv yo‘q", True)
            return
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(["Sana", "Tur", "Summa", "Kategoriya", "Izoh"])
        cats = {str(c[0]): f"{c[1]} {c[2]}" for c in get_categories(uid, "expense") + get_categories(uid, "income")}
        for t, amt, cat, note, dt in rows:
            ds = datetime.fromisoformat(dt).strftime("%Y-%m-%d %H:%M")
            tur = "Xarajat" if t == "expense" else "Daromad"
            writer.writerow([ds, tur, amt, cats.get(str(cat), cat), note or ""])
        csv_text = output.getvalue()
        send_message(chat_id, f"<b>Excel (CSV)</b>\n\n<pre>{csv_text[:3000]}</pre>\n\nNusxa oling va .csv saqlang.")
        answer_callback(cid)
        return

def get_month_simple(uid):
    now = datetime.now()
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    conn = sqlite3.connect("expenses.db")
    cur = conn.cursor()
    cur.execute("SELECT type, SUM(amount) FROM transactions WHERE user_id = ? AND created_at >= ? GROUP BY type", (uid, start.isoformat()))
    d = {r[0]: r[1] or 0 for r in cur.fetchall()}
    conn.close()
    return d.get("income", 0), d.get("expense", 0)

def save_transaction(uid, data, note):
    conn = sqlite3.connect("expenses.db")
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO transactions (user_id, type, amount, category, note, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (uid, data["type"], data["amount"], data["category"], note, datetime.now().isoformat())
    )
    conn.commit()
    conn.close()

def handle_message(message):
    chat_id = message["chat"]["id"]
    uid = message["from"]["id"]
    text = message.get("text", "").strip()
    name = message["from"].get("first_name", "")

    if text == "/start":
        handle_start(chat_id, uid, name)
        return

    st = get_state(uid)

    if st["state"] == "waiting_amount":
        try:
            amount = float(text.replace(",", ".").replace(" ", ""))
            if amount <= 0: raise ValueError
        except:
            send_message(chat_id, "Noto‘g‘ri summa.")
            return
        set_state(uid, "waiting_type", {"amount": amount})
        send_message(chat_id, f"<b>{amount:,.0f} so‘m</b>\n\nBu nima?", type_kb())
        return

    if st["state"] == "waiting_note":
        note = "" if text == "-" else text
        save_transaction(uid, st["data"], note)
        send_message(chat_id, "✅ Saqlandi", main_menu())
        clear_state(uid)
        return

    if st["state"] == "waiting_budget":
        try:
            limit = float(text.replace(",", ".").replace(" ", ""))
            conn = sqlite3.connect("expenses.db")
            cur = conn.cursor()
            cur.execute("INSERT INTO budgets (user_id, monthly_limit) VALUES (?, ?) ON CONFLICT(user_id) DO UPDATE SET monthly_limit = ?", (uid, limit, limit))
            conn.commit()
            conn.close()
            send_message(chat_id, f"Byudjet {limit:,.0f} so‘m belgilandi.", main_menu())
            clear_state(uid)
        except:
            send_message(chat_id, "Noto‘g‘ri summa.")
        return

    if st["state"] == "adding_cat":
        parts = text.split(maxsplit=1)
        if len(parts) == 2 and len(parts[0]) <= 2:
            emoji, cname = parts
        else:
            emoji, cname = "📦", text
        conn = sqlite3.connect("expenses.db")
        cur = conn.cursor()
        cur.execute("INSERT INTO categories (user_id, type, name, emoji) VALUES (?, ?, ?, ?)", (uid, st["data"]["type"], cname, emoji))
        conn.commit()
        conn.close()
        send_message(chat_id, f"✅ Qo‘shildi: {emoji} {cname}", main_menu())
        clear_state(uid)
        return

    if st["state"] == "editing_cat":
        parts = text.split(maxsplit=1)
        if len(parts) == 2 and len(parts[0]) <= 2:
            emoji, cname = parts
        else:
            emoji, cname = "📦", text
        conn = sqlite3.connect("expenses.db")
        cur = conn.cursor()
        cur.execute("UPDATE categories SET name = ?, emoji = ? WHERE id = ? AND user_id = ?", (cname, emoji, st["data"]["id"], uid))
        conn.commit()
        conn.close()
        send_message(chat_id, f"✅ Yangilandi: {emoji} {cname}", main_menu())
        clear_state(uid)
        return

    # Agar summa yozsa — avtomatik yangi yozuv
    try:
        amount = float(text.replace(",", ".").replace(" ", ""))
        if amount > 0:
            set_state(uid, "waiting_type", {"amount": amount})
            send_message(chat_id, f"<b>{amount:,.0f} so‘m</b>\n\nBu nima?", type_kb())
            return
    except:
        pass

    send_message(chat_id, "Summani yozing yoki menyudan tanlang.", main_menu())

# ==================== ESLATMA ====================
def check_reminders():
    now = datetime.now()
    ct = now.strftime("%H:%M")
    today = now.strftime("%Y-%m-%d")
    if ct not in REMINDER_TIMES:
        return
    conn = sqlite3.connect("expenses.db")
    cur = conn.cursor()
    cur.execute("SELECT DISTINCT user_id FROM transactions")
    users = [r[0] for r in cur.fetchall()]
    for uid in users:
        cur.execute("SELECT 1 FROM reminder_log WHERE user_id=? AND date=? AND time=?", (uid, today, ct))
        if cur.fetchone():
            continue
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        cur.execute("SELECT COUNT(*) FROM transactions WHERE user_id=? AND type='expense' AND created_at>=?", (uid, start.isoformat()))
        if cur.fetchone()[0] == 0:
            send_message(uid, "Eslatma\n\nBugun xarajat qo‘shdingizmi?")
        cur.execute("INSERT OR IGNORE INTO reminder_log (user_id, date, time) VALUES (?,?,?)", (uid, today, ct))
    conn.commit()
    conn.close()

# ==================== MAIN ====================
def main():
    print("Bot ishga tushdi")
    offset = 0
    last = time.time()
    while True:
        try:
            if time.time() - last > 30:
                check_reminders()
                last = time.time()
            res = api_request("getUpdates", {"offset": offset, "timeout": 20, "allowed_updates": ["message", "callback_query"]})
            if not res or not res.get("ok"):
                time.sleep(3)
                continue
            for u in res.get("result", []):
                offset = u["update_id"] + 1
                if "message" in u:
                    handle_message(u["message"])
                elif "callback_query" in u:
                    handle_callback(u["callback_query"])
        except KeyboardInterrupt:
            break
        except Exception as e:
            print(e)
            time.sleep(5)

if __name__ == "__main__":
    main()
