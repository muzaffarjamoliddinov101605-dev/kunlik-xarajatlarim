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
DB_PATH = os.getenv("DB_PATH", "expenses.db")
API_URL = f"https://api.telegram.org/bot{BOT_TOKEN}/"
TZ = ZoneInfo("Asia/Tashkent")

DEFAULT_REMINDERS = ["10:00", "13:00", "16:00", "19:00", "21:00"]
NO_STATE_MSG = "Sessiya tugagan. Menyudan qaytadan boshlang."

KIND_NAMES = {"month": "Oylik", "week": "Haftalik", "day": "Kunlik"}
KIND_ICONS = {"month": "📅", "week": "📆", "day": "🗓"}

FLOW_PREFIXES = (
    "type_", "wallet_", "cat_", "save_no_note", "rtype_", "rcat_", "rwallet_", "rnote_skip",
    "txedit_", "txdel_", "txyes_", "trfrom_", "trto_", "debt", "cbud", "quick"
)


def log(*args):
    print(*args, flush=True)


def esc(value):
    return html.escape(str(value), quote=False)


def db():
    return sqlite3.connect(DB_PATH)


def parse_amount(text):
    t = text.replace(" ", "").replace("\u00a0", "")
    if "," in t and "." not in t:
        parts = t.split(",")
        if parts[0] and all(len(p) == 3 for p in parts[1:]):
            t = "".join(parts)
        else:
            t = t.replace(",", ".")
    value = float(t)
    if not math.isfinite(value) or value <= 0:
        raise ValueError("noto'g'ri summa")
    return value


def parse_times(text):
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


def today_date():
    return datetime.now(TZ).date()


def parse_date(text):
    t = text.strip()
    for fmt in ("%d.%m.%Y", "%d.%m.%y", "%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(t, fmt).date()
        except ValueError:
            pass
    try:
        return datetime.strptime(t, "%d.%m").date().replace(year=today_date().year)
    except ValueError:
        return None


def bar(pct, filled_char="█", empty_char="░"):
    filled = int(min(max(pct, 0), 100) // 5)
    return filled_char * filled + empty_char * (20 - filled)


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
            created_at TEXT,
            to_wallet TEXT
        )
    """)
    # Yangi ustunlar (eski bazalar uchun)
    for col in ("to_wallet",):
        try:
            cur.execute(f"ALTER TABLE transactions ADD COLUMN {col} TEXT")
        except sqlite3.OperationalError:
            pass

    cur.execute("""
        CREATE TABLE IF NOT EXISTS budgets2 (
            user_id INTEGER, kind TEXT, period TEXT, amount REAL,
            PRIMARY KEY (user_id, kind, period)
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS category_budgets (
            user_id INTEGER, category_id INTEGER, period TEXT, amount REAL,
            PRIMARY KEY (user_id, category_id, period)
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS categories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER, type TEXT, name TEXT, emoji TEXT
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS reminder_log (
            user_id INTEGER, date TEXT, time TEXT,
            PRIMARY KEY (user_id, date, time)
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS wallets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER, name TEXT,
            UNIQUE(user_id, name)
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS goals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER, name TEXT, target REAL, current REAL DEFAULT 0,
            notified INTEGER DEFAULT 0
        )
    """)
    try:
        cur.execute("ALTER TABLE goals ADD COLUMN notified INTEGER DEFAULT 0")
    except sqlite3.OperationalError:
        pass

    cur.execute("""
        CREATE TABLE IF NOT EXISTS recurring (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER, type TEXT, amount REAL, category TEXT,
            note TEXT, wallet TEXT, day_of_month INTEGER, last_added TEXT
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS user_settings (
            user_id INTEGER PRIMARY KEY,
            reminders TEXT DEFAULT '10:00,13:00,16:00,19:00,21:00',
            last_monthly_report TEXT
        )
    """)
    try:
        cur.execute("ALTER TABLE user_settings ADD COLUMN last_monthly_report TEXT")
    except sqlite3.OperationalError:
        pass

    cur.execute("""
        CREATE TABLE IF NOT EXISTS debts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER, person TEXT, amount REAL,
            type TEXT, note TEXT, created_at TEXT, paid REAL DEFAULT 0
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
    cur.execute("SELECT COUNT(*) FROM wallets WHERE user_id = ?", (user_id,))
    if cur.fetchone()[0] == 0:
        cur.execute("INSERT INTO wallets (user_id, name) VALUES (?, 'Asosiy')", (user_id,))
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


def cat_map(user_id):
    conn = db()
    cur = conn.cursor()
    cur.execute("SELECT id, emoji, name FROM categories WHERE user_id = ?", (user_id,))
    result = {str(r[0]): f"{r[1]} {r[2]}" for r in cur.fetchall()}
    conn.close()
    return result


def get_wallets(user_id):
    conn = db()
    cur = conn.cursor()
    cur.execute("SELECT id, name FROM wallets WHERE user_id = ? ORDER BY id", (user_id,))
    rows = cur.fetchall()
    conn.close()
    return rows


def get_wallet(user_id, wid):
    conn = db()
    cur = conn.cursor()
    cur.execute("SELECT id, name FROM wallets WHERE id = ? AND user_id = ?", (wid, user_id))
    row = cur.fetchone()
    conn.close()
    return row


def wallet_balance(uid, wallet_name):
    conn = db()
    cur = conn.cursor()
    cur.execute("""
        SELECT type, SUM(amount) FROM transactions
        WHERE user_id = ? AND wallet = ? AND type != 'transfer'
        GROUP BY type
    """, (uid, wallet_name))
    d = {r[0]: r[1] or 0 for r in cur.fetchall()}
    cur.execute("""
        SELECT SUM(amount) FROM transactions
        WHERE user_id = ? AND type = 'transfer' AND wallet = ?
    """, (uid, wallet_name))
    out_tr = cur.fetchone()[0] or 0
    cur.execute("""
        SELECT SUM(amount) FROM transactions
        WHERE user_id = ? AND type = 'transfer' AND to_wallet = ?
    """, (uid, wallet_name))
    in_tr = cur.fetchone()[0] or 0
    conn.close()
    return (d.get("income", 0) - d.get("expense", 0)) - out_tr + in_tr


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
        [{"text": "➕ Yangi yozuv", "callback_data": "new_entry"}, {"text": "📋 Oxirgi yozuvlar", "callback_data": "last_tx"}],
        [{"text": "📊 Hisobotlar", "callback_data": "reports"}, {"text": "💰 Balans", "callback_data": "balance"}],
        [{"text": "🎯 Byudjet", "callback_data": "budget"}, {"text": "🏆 Maqsadlar", "callback_data": "goals"}],
        [{"text": "💼 Hamyonlar", "callback_data": "wallets"}, {"text": "🔄 Takrorlanuvchi", "callback_data": "recurring"}],
        [{"text": "💸 O‘tkazma", "callback_data": "transfer"}, {"text": "🤝 Qarzlar", "callback_data": "debts"}],
        [{"text": "🔍 Qidiruv", "callback_data": "search"}, {"text": "📥 Eksport", "callback_data": "export"}],
        [{"text": "⚙️ Sozlamalar", "callback_data": "settings"}, {"text": "🏷 Kategoriyalar", "callback_data": "manage_cats"}]
    ]}


def back_only():
    return {"inline_keyboard": [[{"text": "⬅️ Orqaga", "callback_data": "back_main"}]]}


def cancel_kb(target):
    return {"inline_keyboard": [[{"text": "❌ Bekor qilish", "callback_data": target}]]}


def confirm_kb(yes_cb, no_cb):
    return {"inline_keyboard": [[
        {"text": "✅ Ha, o‘chirish", "callback_data": yes_cb},
        {"text": "❌ Yo‘q", "callback_data": no_cb}
    ]]}


def type_kb(prefix="type"):
    return {"inline_keyboard": [
        [{"text": "🟢 Daromad", "callback_data": f"{prefix}_income"}, {"text": "🔴 Xarajat", "callback_data": f"{prefix}_expense"}],
        [{"text": "❌ Bekor qilish", "callback_data": "back_main"}]
    ]}


def note_kb(skip_cb="save_no_note"):
    return {"inline_keyboard": [
        [{"text": "⏭ Izohsiz saqlash", "callback_data": skip_cb}],
        [{"text": "❌ Bekor qilish", "callback_data": "back_main"}]
    ]}


def wallet_kb(user_id, prefix="wallet"):
    buttons = [[{"text": name, "callback_data": f"{prefix}_{wid}"}] for wid, name in get_wallets(user_id)]
    buttons.append([{"text": "❌ Bekor qilish", "callback_data": "back_main"}])
    return {"inline_keyboard": buttons}


def categories_kb(user_id, kind, prefix="cat"):
    cats = get_categories(user_id, kind)
    buttons = []
    row = []
    for cid, emoji, name in cats:
        row.append({"text": f"{emoji} {name}", "callback_data": f"{prefix}_{cid}"})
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
        SELECT id, type, amount, category, note, created_at, wallet, to_wallet FROM transactions
        WHERE user_id = ? AND created_at BETWEEN ? AND ?
        ORDER BY created_at DESC
    """, (user_id, start.isoformat(), end.isoformat()))
    rows = cur.fetchall()
    conn.close()
    return rows


def format_list(rows, user_id, with_edit=False):
    if not rows:
        return "Hozircha yozuv yo‘q.", None
    cats = cat_map(user_id)
    multi_wallet = len(get_wallets(user_id)) > 1
    lines = []
    exp = inc = 0
    buttons = []
    for row in rows[:20]:
        tid, t, amt, cat, note, dt, wallet, to_wallet = row
        tm = datetime.fromisoformat(dt).strftime("%d.%m %H:%M")
        name = esc(cats.get(str(cat), "—")) if cat else "—"
        note_s = f" · {esc(note)}" if note else ""
        w_s = f" [{esc(wallet)}]" if multi_wallet and wallet else ""
        if t == "expense":
            lines.append(f"🔴 −{amt:,.0f}  {name}{note_s}{w_s}  <i>{tm}</i>")
            exp += amt
        elif t == "income":
            lines.append(f"🟢 +{amt:,.0f}  {name}{note_s}{w_s}  <i>{tm}</i>")
            inc += amt
        elif t == "transfer":
            lines.append(f"💸 {amt:,.0f}  {esc(wallet)} → {esc(to_wallet or '?')}{note_s}  <i>{tm}</i>")
        if with_edit:
            buttons.append([{"text": f"✏️ #{tid}  {amt:,.0f}", "callback_data": f"txmenu_{tid}"}])
    text = "\n".join(lines)
    if len(rows) > 20:
        text += "\n..."
    text += "\n\n━━━━━━━━━━━━━━━━\n"
    text += f"Daromad: <b>{inc:,.0f}</b>\n"
    text += f"Xarajat: <b>{exp:,.0f}</b>\n"
    text += f"Farqi: <b>{inc - exp:,.0f}</b> so‘m"
    kb = {"inline_keyboard": buttons + [[{"text": "⬅️ Orqaga", "callback_data": "back_main"}]]} if with_edit else None
    return text, kb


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
        bar_txt = "●" * bar_len + "○" * (20 - bar_len)
        lines.append(f"{esc(name)}\n<code>{bar_txt}</code> {pct:.0f}%  ·  {val:,.0f}")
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


# ==================== HISOB-KITOB ====================
def totals_between(uid, d_from, d_to):
    conn = db()
    cur = conn.cursor()
    cur.execute("""
        SELECT type, SUM(amount) FROM transactions
        WHERE user_id = ? AND substr(created_at, 1, 10) BETWEEN ? AND ?
        AND type IN ('income', 'expense')
        GROUP BY type
    """, (uid, d_from, d_to))
    d = {r[0]: r[1] or 0 for r in cur.fetchall()}
    conn.close()
    return d.get("income", 0), d.get("expense", 0)


def get_month_totals(uid):
    d_from, d_to = period_range("month")
    return totals_between(uid, d_from, d_to)


def balance_until(uid, date_str):
    conn = db()
    cur = conn.cursor()
    cur.execute("""
        SELECT type, SUM(amount) FROM transactions
        WHERE user_id = ? AND substr(created_at, 1, 10) <= ?
        AND type IN ('income', 'expense')
        GROUP BY type
    """, (uid, date_str))
    d = {r[0]: r[1] or 0 for r in cur.fetchall()}
    conn.close()
    return d.get("income", 0) - d.get("expense", 0)


def daily_balances(uid, days):
    today = today_date()
    start = today - timedelta(days=days - 1)
    running = balance_until(uid, (start - timedelta(days=1)).isoformat())
    conn = db()
    cur = conn.cursor()
    cur.execute("""
        SELECT substr(created_at, 1, 10), type, SUM(amount) FROM transactions
        WHERE user_id = ? AND substr(created_at, 1, 10) BETWEEN ? AND ?
        AND type IN ('income', 'expense')
        GROUP BY 1, 2
    """, (uid, start.isoformat(), today.isoformat()))
    per = {}
    for d, t, s in cur.fetchall():
        item = per.setdefault(d, [0, 0])
        item[0 if t == "income" else 1] += s or 0
    conn.close()
    rows = []
    for i in range(days):
        d = start + timedelta(days=i)
        inc, exp = per.get(d.isoformat(), (0, 0))
        running += inc - exp
        rows.append((d, inc, exp, running))
    return rows


def period_range(kind):
    today = today_date()
    if kind == "day":
        start = today
    elif kind == "week":
        start = today - timedelta(days=today.weekday())
    else:
        start = today.replace(day=1)
    return start.isoformat(), today.isoformat()


def month_key():
    return today_date().strftime("%Y-%m")


# ---------- Byudjet ----------
def get_budget(uid, kind):
    period = month_key() if kind == "month" else ""
    conn = db()
    cur = conn.cursor()
    cur.execute("SELECT amount FROM budgets2 WHERE user_id = ? AND kind = ? AND period = ?", (uid, kind, period))
    row = cur.fetchone()
    conn.close()
    return row[0] if row else 0


def set_budget(uid, kind, amount):
    period = month_key() if kind == "month" else ""
    conn = db()
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO budgets2 (user_id, kind, period, amount) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(user_id, kind, period) DO UPDATE SET amount = excluded.amount",
        (uid, kind, period, amount)
    )
    conn.commit()
    conn.close()


def delete_budget(uid, kind):
    period = month_key() if kind == "month" else ""
    conn = db()
    cur = conn.cursor()
    cur.execute("DELETE FROM budgets2 WHERE user_id = ? AND kind = ? AND period = ?", (uid, kind, period))
    conn.commit()
    conn.close()


def previous_month_budget(uid):
    conn = db()
    cur = conn.cursor()
    cur.execute(
        "SELECT amount FROM budgets2 WHERE user_id = ? AND kind = 'month' AND period < ? ORDER BY period DESC LIMIT 1",
        (uid, month_key())
    )
    row = cur.fetchone()
    conn.close()
    return row[0] if row else 0


def budget_alert_lines(uid):
    lines = []
    for kind in ("day", "week", "month"):
        limit = get_budget(uid, kind)
        if limit <= 0:
            continue
        d_from, d_to = period_range(kind)
        _, spent = totals_between(uid, d_from, d_to)
        pct = spent / limit * 100
        if pct >= 100:
            lines.append(f"🚨 {KIND_NAMES[kind]} byudjet oshib ketdi: {pct:.0f}% ({spent:,.0f} / {limit:,.0f})")
        elif pct >= 80:
            lines.append(f"⚠️ {KIND_NAMES[kind]} byudjet: {pct:.0f}% sarflandi ({spent:,.0f} / {limit:,.0f})")
    # Kategoriya byudjetlari
    conn = db()
    cur = conn.cursor()
    cur.execute("SELECT category_id, amount FROM category_budgets WHERE user_id = ? AND period = ?", (uid, month_key()))
    for cid, lim in cur.fetchall():
        if lim <= 0:
            continue
        cur.execute("""
            SELECT SUM(amount) FROM transactions
            WHERE user_id = ? AND type = 'expense' AND category = ?
            AND substr(created_at, 1, 7) = ?
        """, (uid, str(cid), month_key()))
        spent = cur.fetchone()[0] or 0
        if spent >= lim * 0.8:
            cats = cat_map(uid)
            name = cats.get(str(cid), "Kategoriya")
            pct = spent / lim * 100
            icon = "🚨" if pct >= 100 else "⚠️"
            lines.append(f"{icon} {name}: {pct:.0f}% ({spent:,.0f} / {lim:,.0f})")
    conn.close()
    return lines


def save_transaction(uid, data, note):
    conn = db()
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO transactions (user_id, type, amount, category, note, wallet, created_at, to_wallet) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (uid, data["type"], data["amount"], data.get("category"), note, data.get("wallet", "Asosiy"),
         datetime.now(TZ).isoformat(), data.get("to_wallet"))
    )
    conn.commit()
    conn.close()
    if data["type"] == "expense":
        lines = budget_alert_lines(uid)
        if lines:
            send_message(uid, "\n".join(lines))


# ==================== EKRANLAR ====================
def balance_view(uid):
    today = today_date()
    inc, exp = get_month_totals(uid)
    total = balance_until(uid, today.isoformat())
    text = (
        f"<b>Balans</b>\n\n"
        f"Hozirgi umumiy balans: <b>{total:,.0f}</b> so‘m\n\n"
        f"<b>Bu oy</b>\n"
        f"Daromad     {inc:,.0f}\n"
        f"Xarajat     {exp:,.0f}\n"
        f"Farqi       <b>{inc - exp:,.0f}</b> so‘m"
    )
    kb = {"inline_keyboard": [
        [{"text": "📅 Oxirgi 14 kun", "callback_data": "baldays_14"}, {"text": "📅 Oxirgi 30 kun", "callback_data": "baldays_30"}],
        [{"text": "🔎 Sana bo‘yicha", "callback_data": "baldate"}],
        [{"text": "⬅️ Orqaga", "callback_data": "back_main"}]
    ]}
    return text, kb


def daily_balance_view(uid, days):
    rows = daily_balances(uid, days)
    lines = [f"<b>Kunlar bo‘yicha balans</b> (oxirgi {days} kun)\n", "<i>Sana · daromad / xarajat → kun oxiridagi balans</i>\n"]
    for d, inc, exp, bal in reversed(rows):
        if inc or exp:
            lines.append(f"{d.strftime('%d.%m')}  +{inc:,.0f} / −{exp:,.0f}  → <b>{bal:,.0f}</b>")
        else:
            lines.append(f"{d.strftime('%d.%m')}  —  → <b>{bal:,.0f}</b>")
    kb = {"inline_keyboard": [[{"text": "⬅️ Balans", "callback_data": "balance"}]]}
    return "\n".join(lines), kb


def balance_on_date_view(uid, d):
    start_bal = balance_until(uid, (d - timedelta(days=1)).isoformat())
    inc, exp = totals_between(uid, d.isoformat(), d.isoformat())
    end_bal = start_bal + inc - exp
    text = (
        f"<b>Balans · {d.strftime('%d.%m.%Y')}</b>\n\n"
        f"Kun boshida: {start_bal:,.0f}\n"
        f"Daromad: +{inc:,.0f}\n"
        f"Xarajat: −{exp:,.0f}\n"
        f"Kun oxirida: <b>{end_bal:,.0f}</b> so‘m"
    )
    kb = {"inline_keyboard": [[{"text": "⬅️ Balans", "callback_data": "balance"}]]}
    return text, kb


def budget_view(uid):
    lines = ["<b>Byudjet</b>\n"]
    for kind in ("month", "week", "day"):
        limit = get_budget(uid, kind)
        d_from, d_to = period_range(kind)
        _, spent = totals_between(uid, d_from, d_to)
        label = f"{KIND_ICONS[kind]} {KIND_NAMES[kind]}"
        if limit > 0:
            lines.append(f"{label}: {spent:,.0f} / {limit:,.0f} ({spent / limit * 100:.0f}%)")
        else:
            lines.append(f"{label}: belgilanmagan")
    kb = {"inline_keyboard": [
        [{"text": "📅 Oylik", "callback_data": "bud_month"},
         {"text": "📆 Haftalik", "callback_data": "bud_week"},
         {"text": "🗓 Kunlik", "callback_data": "bud_day"}],
        [{"text": "🏷 Kategoriya byudjetlari", "callback_data": "cbudgets"}],
        [{"text": "📜 Oylar tarixi", "callback_data": "budhist"}],
        [{"text": "⬅️ Orqaga", "callback_data": "back_main"}]
    ]}
    return "\n".join(lines), kb


def budget_kind_view(uid, kind):
    limit = get_budget(uid, kind)
    d_from, d_to = period_range(kind)
    _, spent = totals_between(uid, d_from, d_to)
    titles = {
        "month": f"Oylik byudjet ({today_date().strftime('%m.%Y')})",
        "week": "Haftalik byudjet (dushanbadan boshlab)",
        "day": "Kunlik byudjet (bugun)",
    }
    buttons = []
    if limit <= 0:
        text = f"<b>{titles[kind]}</b>\n\nHali belgilanmagan.\nSarflangan: {spent:,.0f}"
        buttons.append([{"text": "Belgilash", "callback_data": f"budset_{kind}"}])
        if kind == "month":
            prev = previous_month_budget(uid)
            if prev > 0:
                buttons.append([{"text": f"📋 Oldingi oydagini qo‘llash ({prev:,.0f})", "callback_data": "budcopy"}])
    else:
        pct = spent / limit * 100
        left = limit - spent
        left_line = f"Qolgan      <b>{left:,.0f}</b>" if left >= 0 else f"Oshib ketdi  <b>{-left:,.0f}</b>"
        text = (
            f"<b>{titles[kind]}</b>\n\n"
            f"Limit       {limit:,.0f}\n"
            f"Sarflangan  {spent:,.0f}\n"
            f"<code>{bar(pct)}</code> {pct:.0f}%\n\n"
            f"{left_line}"
        )
        buttons.append([
            {"text": "✏️ O‘zgartirish", "callback_data": f"budset_{kind}"},
            {"text": "🗑 O‘chirish", "callback_data": f"buddel_{kind}"}
        ])
    if kind == "month":
        buttons.append([{"text": "📜 Oylar tarixi", "callback_data": "budhist"}])
    buttons.append([{"text": "⬅️ Byudjet", "callback_data": "budget"}])
    return text, {"inline_keyboard": buttons}


def budget_history_view(uid):
    conn = db()
    cur = conn.cursor()
    cur.execute("SELECT period, amount FROM budgets2 WHERE user_id = ? AND kind = 'month'", (uid,))
    budgets = {r[0]: r[1] for r in cur.fetchall()}
    cur.execute("""
        SELECT substr(created_at, 1, 7), SUM(amount) FROM transactions
        WHERE user_id = ? AND type = 'expense' GROUP BY 1
    """, (uid,))
    spent = {r[0]: r[1] or 0 for r in cur.fetchall()}
    conn.close()
    months = sorted(set(budgets) | set(spent), reverse=True)[:12]
    if not months:
        text = "<b>Oylar tarixi</b>\n\nHali ma’lumot yo‘q."
    else:
        lines = ["<b>Oylar tarixi</b> (oxirgi 12 oy)\n"]
        for m in months:
            label = f"{m[5:]}.{m[:4]}"
            sp = spent.get(m, 0)
            lim = budgets.get(m)
            if lim:
                icon = "🚨" if sp > lim else "✅"
                lines.append(f"{icon} {label}: byudjet {lim:,.0f} · sarflangan {sp:,.0f} ({sp / lim * 100:.0f}%)")
            else:
                lines.append(f"▫️ {label}: byudjet yo‘q · sarflangan {sp:,.0f}")
        text = "\n".join(lines)
    kb = {"inline_keyboard": [[{"text": "⬅️ Byudjet", "callback_data": "budget"}]]}
    return text, kb


def category_budgets_view(uid):
    cats = get_categories(uid, "expense")
    conn = db()
    cur = conn.cursor()
    cur.execute("SELECT category_id, amount FROM category_budgets WHERE user_id = ? AND period = ?", (uid, month_key()))
    lims = {r[0]: r[1] for r in cur.fetchall()}
    conn.close()
    lines = ["<b>Kategoriya byudjetlari</b> (shu oy)\n"]
    buttons = []
    for cid, emoji, name in cats:
        lim = lims.get(cid, 0)
        if lim > 0:
            lines.append(f"{emoji} {esc(name)}: {lim:,.0f}")
        buttons.append([{"text": f"{emoji} {name}", "callback_data": f"cbud_{cid}"}])
    if not any(lims.values()):
        lines.append("Hali belgilanmagan.")
    buttons.append([{"text": "⬅️ Byudjet", "callback_data": "budget"}])
    return "\n".join(lines), {"inline_keyboard": buttons}


def category_budget_view(uid, cid):
    conn = db()
    cur = conn.cursor()
    cur.execute("SELECT emoji, name FROM categories WHERE id = ? AND user_id = ?", (cid, uid))
    row = cur.fetchone()
    if not row:
        conn.close()
        return None
    emoji, name = row
    cur.execute("SELECT amount FROM category_budgets WHERE user_id = ? AND category_id = ? AND period = ?",
                (uid, cid, month_key()))
    lim_row = cur.fetchone()
    limit = lim_row[0] if lim_row else 0
    cur.execute("""
        SELECT SUM(amount) FROM transactions
        WHERE user_id = ? AND type = 'expense' AND category = ?
        AND substr(created_at, 1, 7) = ?
    """, (uid, str(cid), month_key()))
    spent = cur.fetchone()[0] or 0
    conn.close()
    text = f"<b>{emoji} {esc(name)}</b>\n\nLimit: {limit:,.0f}\nSarflangan: {spent:,.0f}"
    if limit > 0:
        pct = spent / limit * 100
        text += f"\n<code>{bar(pct)}</code> {pct:.0f}%"
    buttons = [
        [{"text": "Belgilash / O‘zgartirish", "callback_data": f"cbudset_{cid}"}],
    ]
    if limit > 0:
        buttons.append([{"text": "🗑 O‘chirish", "callback_data": f"cbuddel_{cid}"}])
    buttons.append([{"text": "⬅️ Kategoriya byudjetlari", "callback_data": "cbudgets"}])
    return text, {"inline_keyboard": buttons}


# ---------- Maqsadlar ----------
def get_goal(uid, gid):
    conn = db()
    cur = conn.cursor()
    cur.execute("SELECT id, name, target, current, notified FROM goals WHERE id = ? AND user_id = ?", (gid, uid))
    row = cur.fetchone()
    conn.close()
    return row


def goals_view(uid):
    conn = db()
    cur = conn.cursor()
    cur.execute("SELECT id, name, target, current FROM goals WHERE user_id = ? ORDER BY id", (uid,))
    rows = cur.fetchall()
    conn.close()
    buttons = []
    if not rows:
        text = "<b>Maqsadlar</b>\n\nHali maqsad yo‘q."
    else:
        lines = ["<b>Maqsadlar</b>\n"]
        for gid, name, target, current in rows:
            pct = current / target * 100 if target > 0 else 0
            lines.append(f"🏆 {esc(name)}\n{current:,.0f} / {target:,.0f} ({min(pct, 100):.0f}%)")
            buttons.append([{"text": f"🏆 {name} · {min(pct, 100):.0f}%", "callback_data": f"goalmenu_{gid}"}])
        text = "\n\n".join(lines)
    buttons.append([{"text": "➕ Yangi maqsad", "callback_data": "add_goal"}])
    buttons.append([{"text": "⬅️ Orqaga", "callback_data": "back_main"}])
    return text, {"inline_keyboard": buttons}


def goal_view(uid, gid):
    row = get_goal(uid, gid)
    if not row:
        return None
    _, name, target, current, notified = row
    pct = current / target * 100 if target > 0 else 0
    text = (
        f"🏆 <b>{esc(name)}</b>\n\n"
        f"Yig‘ilgan: <b>{current:,.0f}</b> / {target:,.0f} ({min(pct, 100):.0f}%)\n"
        f"<code>{bar(pct)}</code>\n"
    )
    if current >= target:
        text += "\n🎉 Maqsadga erishildi!"
    else:
        text += f"\nQolgan: {target - current:,.0f}"
    kb = {"inline_keyboard": [
        [{"text": "➕ Pul qo‘shish", "callback_data": f"goaladd_{gid}"}, {"text": "➖ Pul olish", "callback_data": f"goalsub_{gid}"}],
        [{"text": "✏️ Nomi", "callback_data": f"goalrn_{gid}"}, {"text": "✏️ Maqsad summasi", "callback_data": f"goaltg_{gid}"}],
        [{"text": "🗑 O‘chirish", "callback_data": f"goaldel_{gid}"}],
        [{"text": "⬅️ Maqsadlar", "callback_data": "goals"}]
    ]}
    return text, kb


# ---------- Hamyonlar ----------
def wallets_view(uid):
    wallets = get_wallets(uid)
    lines = ["<b>Hamyonlar</b>\n"]
    buttons = []
    for wid, name in wallets:
        bal = wallet_balance(uid, name)
        lines.append(f"• {esc(name)}: <b>{bal:,.0f}</b> so‘m")
        buttons.append([{"text": f"💼 {name} · {bal:,.0f}", "callback_data": f"walmenu_{wid}"}])
    text = "\n".join(lines)
    buttons.append([{"text": "➕ Yangi hamyon", "callback_data": "add_wallet"}])
    buttons.append([{"text": "⬅️ Orqaga", "callback_data": "back_main"}])
    return text, {"inline_keyboard": buttons}


def wallet_view(uid, wid):
    row = get_wallet(uid, wid)
    if not row:
        return None
    bal = wallet_balance(uid, row[1])
    conn = db()
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM transactions WHERE user_id = ? AND (wallet = ? OR to_wallet = ?)", (uid, row[1], row[1]))
    count = cur.fetchone()[0]
    conn.close()
    text = f"💼 <b>{esc(row[1])}</b>\n\nBalans: <b>{bal:,.0f}</b> so‘m\nYozuvlar: {count}"
    kb = {"inline_keyboard": [
        [{"text": "✏️ Nomini o‘zgartirish", "callback_data": f"walren_{wid}"}],
        [{"text": "🗑 O‘chirish", "callback_data": f"waldel_{wid}"}],
        [{"text": "⬅️ Hamyonlar", "callback_data": "wallets"}]
    ]}
    return text, kb


# ---------- Qarzlar ----------
def debts_view(uid):
    conn = db()
    cur = conn.cursor()
    cur.execute("SELECT id, person, amount, type, paid FROM debts WHERE user_id = ? AND paid < amount ORDER BY id DESC", (uid,))
    rows = cur.fetchall()
    conn.close()
    buttons = []
    if not rows:
        text = "<b>Qarzlar</b>\n\nOchiq qarz yo‘q."
    else:
        lines = ["<b>Ochiq qarzlar</b>\n"]
        for did, person, amount, typ, paid in rows:
            left = amount - paid
            icon = "📤" if typ == "lent" else "📥"
            label = "bergan" if typ == "lent" else "olgan"
            lines.append(f"{icon} {esc(person)}: {left:,.0f} so‘m ({label})")
            buttons.append([{"text": f"{icon} {person} · {left:,.0f}", "callback_data": f"debtmenu_{did}"}])
        text = "\n".join(lines)
    buttons.append([{"text": "➕ Yangi qarz", "callback_data": "add_debt"}])
    buttons.append([{"text": "⬅️ Orqaga", "callback_data": "back_main"}])
    return text, {"inline_keyboard": buttons}


def debt_view(uid, did):
    conn = db()
    cur = conn.cursor()
    cur.execute("SELECT person, amount, type, note, paid FROM debts WHERE id = ? AND user_id = ?", (did, uid))
    row = cur.fetchone()
    conn.close()
    if not row:
        return None
    person, amount, typ, note, paid = row
    left = amount - paid
    icon = "📤 Bergan" if typ == "lent" else "📥 Olgan"
    text = (
        f"<b>{icon}</b>\n\n"
        f"Kim: {esc(person)}\n"
        f"Jami: {amount:,.0f}\n"
        f"To‘langan: {paid:,.0f}\n"
        f"Qolgan: <b>{left:,.0f}</b>\n"
        f"Izoh: {esc(note) if note else '—'}"
    )
    kb = {"inline_keyboard": [
        [{"text": "💰 To‘lov qo‘shish", "callback_data": f"debtpay_{did}"}],
        [{"text": "🗑 O‘chirish", "callback_data": f"debtdel_{did}"}],
        [{"text": "⬅️ Qarzlar", "callback_data": "debts"}]
    ]}
    return text, kb


# ---------- Takrorlanuvchi ----------
def get_recurring(uid, rid):
    conn = db()
    cur = conn.cursor()
    cur.execute(
        "SELECT id, type, amount, category, note, wallet, day_of_month FROM recurring WHERE id = ? AND user_id = ?",
        (rid, uid)
    )
    row = cur.fetchone()
    conn.close()
    return row


def recurring_view(uid):
    conn = db()
    cur = conn.cursor()
    cur.execute("SELECT id, type, amount, category, note, day_of_month FROM recurring WHERE user_id = ? ORDER BY id", (uid,))
    rows = cur.fetchall()
    conn.close()
    cats = cat_map(uid)
    buttons = []
    if not rows:
        text = "<b>Takrorlanuvchi to‘lovlar</b>\n\nHali yo‘q."
    else:
        lines = ["<b>Takrorlanuvchi</b>\n"]
        for rid, t, amt, cat, note, day in rows:
            icon = "🔴" if t == "expense" else "🟢"
            cname = cats.get(str(cat), "—")
            note_s = f" · {esc(note)}" if note else ""
            lines.append(f"{icon} {amt:,.0f} · {esc(cname)}{note_s} · har oyning {day}-kuni")
            buttons.append([{"text": f"{icon} {amt:,.0f} · {cname} · {day}-kun", "callback_data": f"recmenu_{rid}"}])
        text = "\n".join(lines)
    buttons.append([{"text": "➕ Qo‘shish", "callback_data": "add_recurring"}])
    buttons.append([{"text": "⬅️ Orqaga", "callback_data": "back_main"}])
    return text, {"inline_keyboard": buttons}


def rec_view(uid, rid):
    row = get_recurring(uid, rid)
    if not row:
        return None
    _, t, amt, cat, note, wallet, day = row
    cats = cat_map(uid)
    tur = "🔴 Xarajat" if t == "expense" else "🟢 Daromad"
    text = (
        f"🔄 <b>Takrorlanuvchi to‘lov</b>\n\n"
        f"Turi: {tur}\n"
        f"Summa: <b>{amt:,.0f}</b> so‘m\n"
        f"Kategoriya: {esc(cats.get(str(cat), '—'))}\n"
        f"Hamyon: {esc(wallet or '—')}\n"
        f"Har oyning <b>{day}</b>-kuni\n"
        f"Izoh: {esc(note) if note else '—'}"
    )
    kb = {"inline_keyboard": [
        [{"text": "💰 Summa", "callback_data": f"recamt_{rid}"}, {"text": "📅 Kun", "callback_data": f"recday_{rid}"}],
        [{"text": "📝 Izoh", "callback_data": f"recnote_{rid}"}, {"text": "🏷 Tur / kategoriya", "callback_data": f"rectype_{rid}"}],
        [{"text": "🗑 O‘chirish", "callback_data": f"recdel_{rid}"}],
        [{"text": "⬅️ Takrorlanuvchi", "callback_data": "recurring"}]
    ]}
    return text, kb


# ---------- Oxirgi yozuvlar ----------
def last_tx_view(uid):
    conn = db()
    cur = conn.cursor()
    cur.execute("""
        SELECT id, type, amount, category, note, created_at, wallet, to_wallet
        FROM transactions WHERE user_id = ? ORDER BY id DESC LIMIT 10
    """, (uid,))
    rows = cur.fetchall()
    conn.close()
    text, kb = format_list(rows, uid, with_edit=True)
    if not rows:
        text = "<b>Oxirgi yozuvlar</b>\n\nHozircha yo‘q."
        kb = back_only()
    else:
        text = "<b>Oxirgi 10 yozuv</b>\n\n" + text
    return text, kb


def tx_view(uid, tid):
    conn = db()
    cur = conn.cursor()
    cur.execute("""
        SELECT type, amount, category, note, wallet, to_wallet, created_at
        FROM transactions WHERE id = ? AND user_id = ?
    """, (tid, uid))
    row = cur.fetchone()
    conn.close()
    if not row:
        return None
    t, amt, cat, note, wallet, to_wallet, dt = row
    cats = cat_map(uid)
    tm = datetime.fromisoformat(dt).strftime("%d.%m.%Y %H:%M")
    if t == "transfer":
        text = f"💸 <b>O‘tkazma</b>\n\n{amt:,.0f} so‘m\n{esc(wallet)} → {esc(to_wallet)}\nIzoh: {esc(note or '—')}\n<i>{tm}</i>"
    else:
        icon = "🔴 Xarajat" if t == "expense" else "🟢 Daromad"
        text = (
            f"{icon}\n\n"
            f"Summa: <b>{amt:,.0f}</b>\n"
            f"Kategoriya: {esc(cats.get(str(cat), '—'))}\n"
            f"Hamyon: {esc(wallet)}\n"
            f"Izoh: {esc(note or '—')}\n"
            f"<i>{tm}</i>"
        )
    kb = {"inline_keyboard": [
        [{"text": "✏️ Summa", "callback_data": f"txamt_{tid}"}, {"text": "📝 Izoh", "callback_data": f"txnote_{tid}"}],
        [{"text": "🗑 O‘chirish", "callback_data": f"txdel_{tid}"}],
        [{"text": "⬅️ Oxirgi yozuvlar", "callback_data": "last_tx"}]
    ]}
    return text, kb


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


def item_id(data):
    return int(data.split("_", 1)[1])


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

    if not data.startswith(FLOW_PREFIXES):
        clear_state(uid)

    def show(view):
        if view:
            edit_message(chat_id, mid, view[0], view[1])

    def not_found():
        answer_callback(cid, "Topilmadi", True)

    if data == "back_main":
        edit_message(chat_id, mid, "<b>Bosh menyu</b>", main_menu())
        answer_callback(cid)
        return

    # Yangi yozuv
    if data == "new_entry":
        set_state(uid, "waiting_amount")
        edit_message(chat_id, mid, "<b>Summani kiriting</b>\n\nMasalan: 45000", back_only())
        answer_callback(cid)
        return

    if data == "last_tx":
        show(last_tx_view(uid))
        answer_callback(cid)
        return

    if data.startswith("txmenu_"):
        view = tx_view(uid, item_id(data))
        if not view:
            not_found()
            return
        show(view)
        answer_callback(cid)
        return

    if data.startswith("txamt_"):
        tid = item_id(data)
        set_state(uid, "tx_edit_amount", {"id": tid})
        edit_message(chat_id, mid, "Yangi summani yozing:", cancel_kb(f"txmenu_{tid}"))
        answer_callback(cid)
        return

    if data.startswith("txnote_"):
        tid = item_id(data)
        set_state(uid, "tx_edit_note", {"id": tid})
        edit_message(chat_id, mid, "Yangi izohni yozing (o‘chirish uchun: -):", cancel_kb(f"txmenu_{tid}"))
        answer_callback(cid)
        return

    if data.startswith("txdel_"):
        tid = item_id(data)
        edit_message(chat_id, mid, "Bu yozuv o‘chirilsinmi?", confirm_kb(f"txyes_{tid}", f"txmenu_{tid}"))
        answer_callback(cid)
        return

    if data.startswith("txyes_"):
        tid = item_id(data)
        conn = db()
        cur = conn.cursor()
        cur.execute("DELETE FROM transactions WHERE id = ? AND user_id = ?", (tid, uid))
        conn.commit()
        conn.close()
        show(last_tx_view(uid))
        answer_callback(cid, "O‘chirildi")
        return

    # Transfer
    if data == "transfer":
        set_state(uid, "tr_amount")
        edit_message(chat_id, mid, "<b>Hamyonlar orasida o‘tkazma</b>\n\nSummani kiriting:", back_only())
        answer_callback(cid)
        return

    if data.startswith("trfrom_"):
        st = get_state(uid)
        if st["state"] != "tr_from":
            answer_callback(cid, NO_STATE_MSG, True)
            return
        w = get_wallet(uid, item_id(data))
        if not w:
            not_found()
            return
        st["data"]["from"] = w[1]
        set_state(uid, "tr_to", st["data"])
        edit_message(chat_id, mid, "Qaysi hamyonga o‘tkaziladi?", wallet_kb(uid, "trto"))
        answer_callback(cid)
        return

    if data.startswith("trto_"):
        st = get_state(uid)
        if st["state"] != "tr_to":
            answer_callback(cid, NO_STATE_MSG, True)
            return
        w = get_wallet(uid, item_id(data))
        if not w:
            not_found()
            return
        if w[1] == st["data"]["from"]:
            answer_callback(cid, "Bir xil hamyonni tanlab bo‘lmaydi", True)
            return
        st["data"]["to"] = w[1]
        set_state(uid, "tr_note", st["data"])
        edit_message(chat_id, mid, "Izoh (ixtiyoriy):", note_kb("trnote_skip"))
        answer_callback(cid)
        return

    if data == "trnote_skip":
        st = get_state(uid)
        if st["state"] != "tr_note":
            answer_callback(cid, NO_STATE_MSG, True)
            return
        save_transaction(uid, {
            "type": "transfer", "amount": st["data"]["amount"],
            "wallet": st["data"]["from"], "to_wallet": st["data"]["to"]
        }, "")
        clear_state(uid)
        edit_message(chat_id, mid, "✅ O‘tkazma saqlandi", main_menu())
        answer_callback(cid)
        return

    # Type / wallet / cat (yangi yozuv)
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
        wallet = get_wallet(uid, item_id(data))
        if not wallet:
            not_found()
            return
        st["data"]["wallet"] = wallet[1]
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

    # Hisobotlar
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
            end = y.replace(hour=23, minute=59, second=59, microsecond=999999)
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
        text, _ = format_list(rows, uid)
        edit_message(chat_id, mid, f"<b>{title}</b>\n\n" + text, back_only())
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
        cats = cat_map(uid)
        chart_data = [(cats.get(str(c_id), "—"), amt) for c_id, amt in rows if c_id]
        edit_message(chat_id, mid, make_pie_text(chart_data), back_only())
        answer_callback(cid)
        return

    # Balans
    if data == "balance":
        show(balance_view(uid))
        answer_callback(cid)
        return

    if data in ("baldays_14", "baldays_30"):
        show(daily_balance_view(uid, item_id(data)))
        answer_callback(cid)
        return

    if data == "baldate":
        set_state(uid, "waiting_balance_date")
        edit_message(chat_id, mid, "<b>Sana bo‘yicha balans</b>\n\nSanani yozing:\nMasalan: 15.11.2026", cancel_kb("balance"))
        answer_callback(cid)
        return

    # Byudjet
    if data == "budget":
        show(budget_view(uid))
        answer_callback(cid)
        return

    if data in ("bud_month", "bud_week", "bud_day"):
        show(budget_kind_view(uid, data.split("_")[1]))
        answer_callback(cid)
        return

    if data == "budhist":
        show(budget_history_view(uid))
        answer_callback(cid)
        return

    if data == "cbudgets":
        show(category_budgets_view(uid))
        answer_callback(cid)
        return

    if data.startswith("cbud_"):
        view = category_budget_view(uid, item_id(data))
        if not view:
            not_found()
            return
        show(view)
        answer_callback(cid)
        return

    if data.startswith("cbudset_"):
        cid_val = item_id(data)
        set_state(uid, "waiting_cbudget", {"cid": cid_val})
        edit_message(chat_id, mid, "Shu kategoriya uchun oylik limitni yozing:", cancel_kb(f"cbud_{cid_val}"))
        answer_callback(cid)
        return

    if data.startswith("cbuddel_"):
        cid_val = item_id(data)
        conn = db()
        cur = conn.cursor()
        cur.execute("DELETE FROM category_budgets WHERE user_id = ? AND category_id = ? AND period = ?",
                    (uid, cid_val, month_key()))
        conn.commit()
        conn.close()
        show(category_budget_view(uid, cid_val))
        answer_callback(cid, "O‘chirildi")
        return

    if data == "budcopy":
        prev = previous_month_budget(uid)
        if prev > 0:
            set_budget(uid, "month", prev)
        show(budget_kind_view(uid, "month"))
        answer_callback(cid)
        return

    if data.startswith("budset_"):
        kind = data.split("_")[1]
        if kind not in KIND_NAMES:
            not_found()
            return
        set_state(uid, "waiting_budget", {"kind": kind})
        edit_message(chat_id, mid, f"<b>{KIND_NAMES[kind]} byudjet</b>\n\nSummani kiriting:", cancel_kb(f"bud_{kind}"))
        answer_callback(cid)
        return

    if data.startswith("buddel_"):
        kind = data.split("_")[1]
        if kind not in KIND_NAMES:
            not_found()
            return
        edit_message(chat_id, mid, f"{KIND_NAMES[kind]} byudjet o‘chirilsinmi?", confirm_kb(f"budyes_{kind}", f"bud_{kind}"))
        answer_callback(cid)
        return

    if data.startswith("budyes_"):
        kind = data.split("_")[1]
        if kind not in KIND_NAMES:
            not_found()
            return
        delete_budget(uid, kind)
        show(budget_kind_view(uid, kind))
        answer_callback(cid, "O‘chirildi")
        return

    # Maqsadlar
    if data == "goals":
        show(goals_view(uid))
        answer_callback(cid)
        return

    if data == "add_goal":
        set_state(uid, "waiting_goal_name")
        edit_message(chat_id, mid, "Maqsad nomini yozing:\n\nMasalan: Telefon", cancel_kb("goals"))
        answer_callback(cid)
        return

    if data.startswith("goalmenu_"):
        view = goal_view(uid, item_id(data))
        if not view:
            not_found()
            return
        show(view)
        answer_callback(cid)
        return

    if data.startswith(("goaladd_", "goalsub_", "goalrn_", "goaltg_")):
        gid = item_id(data)
        row = get_goal(uid, gid)
        if not row:
            not_found()
            return
        action = data.split("_")[0]
        prompts = {
            "goaladd": ("goal_add", "Qancha pul qo‘shasiz?"),
            "goalsub": ("goal_sub", f"Qancha pul olasiz? (yig‘ilgan: {row[3]:,.0f})"),
            "goalrn": ("goal_rename", "Yangi nomni yozing:"),
            "goaltg": ("goal_retarget", "Yangi maqsad summasini yozing:"),
        }
        state, prompt = prompts[action]
        set_state(uid, state, {"id": gid})
        edit_message(chat_id, mid, f"🏆 <b>{esc(row[1])}</b>\n\n{prompt}", cancel_kb(f"goalmenu_{gid}"))
        answer_callback(cid)
        return

    if data.startswith("goaldel_"):
        gid = item_id(data)
        row = get_goal(uid, gid)
        if not row:
            not_found()
            return
        edit_message(chat_id, mid, f"«{esc(row[1])}» maqsadi o‘chirilsinmi?", confirm_kb(f"goalyes_{gid}", f"goalmenu_{gid}"))
        answer_callback(cid)
        return

    if data.startswith("goalyes_"):
        conn = db()
        cur = conn.cursor()
        cur.execute("DELETE FROM goals WHERE id = ? AND user_id = ?", (item_id(data), uid))
        conn.commit()
        conn.close()
        show(goals_view(uid))
        answer_callback(cid, "O‘chirildi")
        return

    # Hamyonlar
    if data == "wallets":
        show(wallets_view(uid))
        answer_callback(cid)
        return

    if data == "add_wallet":
        set_state(uid, "waiting_wallet_name")
        edit_message(chat_id, mid, "Yangi hamyon nomini yozing:", cancel_kb("wallets"))
        answer_callback(cid)
        return

    if data.startswith("walmenu_"):
        view = wallet_view(uid, item_id(data))
        if not view:
            not_found()
            return
        show(view)
        answer_callback(cid)
        return

    if data.startswith("walren_"):
        wid = item_id(data)
        row = get_wallet(uid, wid)
        if not row:
            not_found()
            return
        set_state(uid, "wallet_rename", {"id": wid})
        edit_message(chat_id, mid, f"💼 <b>{esc(row[1])}</b>\n\nYangi nomni yozing:", cancel_kb(f"walmenu_{wid}"))
        answer_callback(cid)
        return

    if data.startswith("waldel_"):
        wid = item_id(data)
        row = get_wallet(uid, wid)
        if not row:
            not_found()
            return
        if len(get_wallets(uid)) <= 1:
            answer_callback(cid, "Oxirgi hamyonni o‘chirib bo‘lmaydi", True)
            return
        edit_message(chat_id, mid, f"«{esc(row[1])}» hamyoni o‘chirilsinmi?", confirm_kb(f"walyes_{wid}", f"walmenu_{wid}"))
        answer_callback(cid)
        return

    if data.startswith("walyes_"):
        if len(get_wallets(uid)) <= 1:
            answer_callback(cid, "Oxirgi hamyonni o‘chirib bo‘lmaydi", True)
            return
        conn = db()
        cur = conn.cursor()
        cur.execute("DELETE FROM wallets WHERE id = ? AND user_id = ?", (item_id(data), uid))
        conn.commit()
        conn.close()
        show(wallets_view(uid))
        answer_callback(cid, "O‘chirildi")
        return

    # Qarzlar
    if data == "debts":
        show(debts_view(uid))
        answer_callback(cid)
        return

    if data == "add_debt":
        set_state(uid, "debt_type")
        kb = {"inline_keyboard": [
            [{"text": "📤 Men berganman", "callback_data": "debttype_lent"}],
            [{"text": "📥 Men olganman", "callback_data": "debttype_borrowed"}],
            [{"text": "❌ Bekor", "callback_data": "debts"}]
        ]}
        edit_message(chat_id, mid, "<b>Yangi qarz</b>\n\nBu qanday qarz?", kb)
        answer_callback(cid)
        return

    if data.startswith("debttype_"):
        typ = data.split("_")[1]
        set_state(uid, "debt_person", {"type": typ})
        edit_message(chat_id, mid, "Kimning nomi?", cancel_kb("debts"))
        answer_callback(cid)
        return

    if data.startswith("debtmenu_"):
        view = debt_view(uid, item_id(data))
        if not view:
            not_found()
            return
        show(view)
        answer_callback(cid)
        return

    if data.startswith("debtpay_"):
        did = item_id(data)
        set_state(uid, "debt_pay", {"id": did})
        edit_message(chat_id, mid, "Qancha to‘lov qo‘shasiz?", cancel_kb(f"debtmenu_{did}"))
        answer_callback(cid)
        return

    if data.startswith("debtdel_"):
        did = item_id(data)
        edit_message(chat_id, mid, "Bu qarz o‘chirilsinmi?", confirm_kb(f"debtyes_{did}", f"debtmenu_{did}"))
        answer_callback(cid)
        return

    if data.startswith("debtyes_"):
        conn = db()
        cur = conn.cursor()
        cur.execute("DELETE FROM debts WHERE id = ? AND user_id = ?", (item_id(data), uid))
        conn.commit()
        conn.close()
        show(debts_view(uid))
        answer_callback(cid, "O‘chirildi")
        return

    # Takrorlanuvchi (qisqartirilgan, asosiy oqim saqlangan)
    if data == "recurring":
        show(recurring_view(uid))
        answer_callback(cid)
        return

    if data == "add_recurring":
        set_state(uid, "rec_type", {})
        edit_message(chat_id, mid, "<b>Takrorlanuvchi to‘lov</b>\n\nBu nima?", type_kb("rtype"))
        answer_callback(cid)
        return

    if data.startswith("rtype_"):
        kind = data.split("_")[1]
        st = get_state(uid)
        if st["state"] != "rec_type":
            answer_callback(cid, NO_STATE_MSG, True)
            return
        st["data"]["type"] = kind
        set_state(uid, "rec_amount", st["data"])
        edit_message(chat_id, mid, "<b>Summani kiriting</b>", back_only())
        answer_callback(cid)
        return

    if data.startswith("rcat_"):
        st = get_state(uid)
        if st["state"] != "rec_cat":
            answer_callback(cid, NO_STATE_MSG, True)
            return
        st["data"]["category"] = data.split("_")[1]
        set_state(uid, "rec_wallet", st["data"])
        edit_message(chat_id, mid, "<b>Hamyonni tanlang</b>", wallet_kb(uid, "rwallet"))
        answer_callback(cid)
        return

    if data.startswith("rwallet_"):
        st = get_state(uid)
        if st["state"] != "rec_wallet":
            answer_callback(cid, NO_STATE_MSG, True)
            return
        wallet = get_wallet(uid, item_id(data))
        if not wallet:
            not_found()
            return
        st["data"]["wallet"] = wallet[1]
        set_state(uid, "rec_day", st["data"])
        edit_message(chat_id, mid, "Har oyning nechanchi kunida? (1-28)", back_only())
        answer_callback(cid)
        return

    if data == "rnote_skip":
        st = get_state(uid)
        if st["state"] != "rec_note":
            answer_callback(cid, NO_STATE_MSG, True)
            return
        save_recurring(uid, st["data"], "")
        clear_state(uid)
        show(recurring_view(uid))
        answer_callback(cid)
        return

    if data.startswith("recmenu_"):
        view = rec_view(uid, item_id(data))
        if not view:
            not_found()
            return
        show(view)
        answer_callback(cid)
        return

    if data.startswith(("recamt_", "recday_", "recnote_")):
        rid = item_id(data)
        if not get_recurring(uid, rid):
            not_found()
            return
        action = data.split("_")[0]
        prompts = {
            "recamt": ("rec_edit_amount", "Yangi summani yozing:"),
            "recday": ("rec_edit_day", "Har oyning nechanchi kuni? (1-28)"),
            "recnote": ("rec_edit_note", "Yangi izohni yozing (o‘chirish: -)"),
        }
        state, prompt = prompts[action]
        set_state(uid, state, {"id": rid})
        edit_message(chat_id, mid, prompt, cancel_kb(f"recmenu_{rid}"))
        answer_callback(cid)
        return

    if data.startswith("rectype_"):
        rid = item_id(data)
        if not get_recurring(uid, rid):
            not_found()
            return
        set_state(uid, "rec_type", {"edit_id": rid})
        edit_message(chat_id, mid, "<b>Yangi turini tanlang</b>", type_kb("rtype"))
        answer_callback(cid)
        return

    if data.startswith("recdel_"):
        rid = item_id(data)
        edit_message(chat_id, mid, "Bu takrorlanuvchi o‘chirilsinmi?", confirm_kb(f"recyes_{rid}", f"recmenu_{rid}"))
        answer_callback(cid)
        return

    if data.startswith("recyes_"):
        conn = db()
        cur = conn.cursor()
        cur.execute("DELETE FROM recurring WHERE id = ? AND user_id = ?", (item_id(data), uid))
        conn.commit()
        conn.close()
        show(recurring_view(uid))
        answer_callback(cid, "O‘chirildi")
        return

    # Qidiruv / Eksport / Sozlamalar / Kategoriyalar (asosiy saqlangan)
    if data == "search":
        set_state(uid, "waiting_search")
        edit_message(chat_id, mid, "Qidirish uchun so‘z yoki summa yozing:", back_only())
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
        writer.writerow(["Sana", "Tur", "Summa", "Kategoriya", "Izoh", "Hamyon", "Qayerga"])
        cats = cat_map(uid)
        for tid, t, amt, cat, note, dt, wallet, to_wallet in rows:
            ds = datetime.fromisoformat(dt).strftime("%Y-%m-%d %H:%M")
            tur = {"expense": "Xarajat", "income": "Daromad", "transfer": "O‘tkazma"}.get(t, t)
            writer.writerow([ds, tur, amt, cats.get(str(cat), cat or ""), note or "", wallet or "", to_wallet or ""])
        csv_text = output.getvalue()
        send_message(chat_id, f"<b>Eksport (CSV)</b>\n\n<pre>{esc(csv_text[:3500])}</pre>")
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
            not_found()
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
        kb = {"inline_keyboard": [[{"text": "❌ Bekor qilish", "callback_data": f"cats_{kind}"}]]}
        edit_message(chat_id, mid, "Yangi kategoriya nomini yozing:\n\nMasalan: 🍔 Restoran", kb)
        answer_callback(cid)
        return

    if data.startswith("edit_cat_"):
        cat_id = data.split("_")[2]
        conn = db()
        cur = conn.cursor()
        cur.execute("SELECT type FROM categories WHERE id = ? AND user_id = ?", (cat_id, uid))
        row = cur.fetchone()
        conn.close()
        kind = row[0] if row else "expense"
        set_state(uid, "editing_cat", {"id": cat_id, "type": kind})
        kb = {"inline_keyboard": [[{"text": "❌ Bekor qilish", "callback_data": f"cats_{kind}"}]]}
        edit_message(chat_id, mid, "Yangi nomni yozing:", kb)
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
        # To'g'ridan-to'g'ri ro'yxatga qaytarish
        title = "Xarajat kategoriyalari" if kind == "expense" else "Daromad kategoriyalari"
        cats = get_categories(uid, kind)
        buttons = []
        for cid_, emoji, name in cats:
            buttons.append([{"text": f"{emoji} {name}", "callback_data": f"catmenu_{cid_}"}])
        buttons.append([{"text": "➕ Yangi qo‘shish", "callback_data": f"add_cat_{kind}"}])
        buttons.append([{"text": "⬅️ Orqaga", "callback_data": "manage_cats"}])
        edit_message(chat_id, mid, f"✅ O‘chirildi.\n\n<b>{title}</b>", {"inline_keyboard": buttons})
        answer_callback(cid)
        return

    answer_callback(cid)


def split_emoji_name(text):
    parts = text.split(maxsplit=1)
    if len(parts) == 2 and len(parts[0]) <= 2:
        return parts[0], parts[1]
    return "📦", text


def save_recurring(uid, data, note):
    conn = db()
    cur = conn.cursor()
    cur.execute(
        """INSERT INTO recurring (user_id, type, amount, category, note, wallet, day_of_month)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (uid, data["type"], data["amount"], data["category"], note, data["wallet"], data["day"])
    )
    conn.commit()
    conn.close()


def parse_day(text):
    day = int(text.strip())
    if not 1 <= day <= 28:
        raise ValueError("kun 1-28")
    return day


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

    def reply(view, prefix=""):
        if view:
            send_message(chat_id, prefix + view[0], view[1])

    # Yangi yozuv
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

    # Transfer
    if state == "tr_amount":
        try:
            amount = parse_amount(text)
        except ValueError:
            send_message(chat_id, "Noto‘g‘ri summa.")
            return
        set_state(uid, "tr_from", {"amount": amount})
        send_message(chat_id, "Qaysi hamyondan o‘tkaziladi?", wallet_kb(uid, "trfrom"))
        return

    if state == "tr_note":
        note = "" if text == "-" else text[:100]
        save_transaction(uid, {
            "type": "transfer", "amount": st["data"]["amount"],
            "wallet": st["data"]["from"], "to_wallet": st["data"]["to"]
        }, note)
        clear_state(uid)
        send_message(chat_id, "✅ O‘tkazma saqlandi", main_menu())
        return

    # Byudjet
    if state == "waiting_budget":
        kind = st["data"].get("kind", "month")
        try:
            limit = parse_amount(text)
        except ValueError:
            send_message(chat_id, "Noto‘g‘ri summa.")
            return
        set_budget(uid, kind, limit)
        clear_state(uid)
        reply(budget_kind_view(uid, kind), f"✅ {KIND_NAMES[kind]} byudjet belgilandi.\n\n")
        return

    if state == "waiting_cbudget":
        try:
            limit = parse_amount(text)
        except ValueError:
            send_message(chat_id, "Noto‘g‘ri summa.")
            return
        cid_val = st["data"]["cid"]
        conn = db()
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO category_budgets (user_id, category_id, period, amount) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(user_id, category_id, period) DO UPDATE SET amount = excluded.amount",
            (uid, cid_val, month_key(), limit)
        )
        conn.commit()
        conn.close()
        clear_state(uid)
        reply(category_budget_view(uid, cid_val), "✅ Limit belgilandi.\n\n")
        return

    # Balans sana
    if state == "waiting_balance_date":
        d = parse_date(text)
        if not d:
            send_message(chat_id, "Sana noto‘g‘ri. Masalan: 15.11.2026")
            return
        if d > today_date():
            send_message(chat_id, "Kelajak sanasini kiritib bo‘lmaydi.")
            return
        clear_state(uid)
        reply(balance_on_date_view(uid, d))
        return

    # Maqsadlar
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
        clear_state(uid)
        reply(goals_view(uid), f"✅ Maqsad qo‘shildi: {esc(st['data']['name'])} — {target:,.0f}\n\n")
        return

    if state in ("goal_add", "goal_sub"):
        gid = st["data"]["id"]
        row = get_goal(uid, gid)
        if not row:
            clear_state(uid)
            send_message(chat_id, "Maqsad topilmadi.", main_menu())
            return
        try:
            amount = parse_amount(text)
        except ValueError:
            send_message(chat_id, "Noto‘g‘ri summa.")
            return
        current = row[3]
        if state == "goal_sub" and amount > current:
            send_message(chat_id, f"Yig‘ilgan summadan ({current:,.0f}) ko‘p olib bo‘lmaydi.")
            return
        new_current = current + amount if state == "goal_add" else current - amount
        notified = row[4] if len(row) > 4 else 0
        conn = db()
        cur = conn.cursor()
        cur.execute("UPDATE goals SET current = ? WHERE id = ? AND user_id = ?", (new_current, gid, uid))
        if state == "goal_add" and new_current >= row[2] and not notified:
            cur.execute("UPDATE goals SET notified = 1 WHERE id = ?", (gid,))
            send_message(chat_id, f"🎉 Tabriklaymiz! «{esc(row[1])}» maqsadiga erishdingiz!")
        conn.commit()
        conn.close()
        clear_state(uid)
        sign = "+" if state == "goal_add" else "−"
        reply(goal_view(uid, gid), f"✅ {sign}{amount:,.0f} so‘m\n\n")
        return

    if state == "goal_rename":
        gid = st["data"]["id"]
        conn = db()
        cur = conn.cursor()
        cur.execute("UPDATE goals SET name = ? WHERE id = ? AND user_id = ?", (text[:100], gid, uid))
        conn.commit()
        conn.close()
        clear_state(uid)
        view = goal_view(uid, gid)
        if view:
            reply(view, "✅ Nom o‘zgartirildi.\n\n")
        return

    if state == "goal_retarget":
        gid = st["data"]["id"]
        try:
            target = parse_amount(text)
        except ValueError:
            send_message(chat_id, "Noto‘g‘ri summa.")
            return
        conn = db()
        cur = conn.cursor()
        cur.execute("UPDATE goals SET target = ?, notified = 0 WHERE id = ? AND user_id = ?", (target, gid, uid))
        conn.commit()
        conn.close()
        clear_state(uid)
        view = goal_view(uid, gid)
        if view:
            reply(view, "✅ Maqsad summasi o‘zgartirildi.\n\n")
        return

    # Hamyon
    if state == "waiting_wallet_name":
        wname = text[:30]
        if not wname:
            send_message(chat_id, "Nom yozing.")
            return
        conn = db()
        cur = conn.cursor()
        try:
            cur.execute("INSERT INTO wallets (user_id, name) VALUES (?, ?)", (uid, wname))
            conn.commit()
        except sqlite3.IntegrityError:
            conn.close()
            send_message(chat_id, "Bu nom allaqachon bor.")
            return
        conn.close()
        clear_state(uid)
        reply(wallets_view(uid), f"✅ Hamyon qo‘shildi: {esc(wname)}\n\n")
        return

    if state == "wallet_rename":
        wid = st["data"]["id"]
        wname = text[:30]
        row = get_wallet(uid, wid)
        if not row or not wname:
            send_message(chat_id, "Nom yozing.")
            return
        old = row[1]
        conn = db()
        cur = conn.cursor()
        try:
            cur.execute("UPDATE wallets SET name = ? WHERE id = ? AND user_id = ?", (wname, wid, uid))
        except sqlite3.IntegrityError:
            conn.close()
            send_message(chat_id, "Bu nom allaqachon bor.")
            return
        cur.execute("UPDATE transactions SET wallet = ? WHERE user_id = ? AND wallet = ?", (wname, uid, old))
        cur.execute("UPDATE transactions SET to_wallet = ? WHERE user_id = ? AND to_wallet = ?", (wname, uid, old))
        cur.execute("UPDATE recurring SET wallet = ? WHERE user_id = ? AND wallet = ?", (wname, uid, old))
        conn.commit()
        conn.close()
        clear_state(uid)
        view = wallet_view(uid, wid)
        if view:
            reply(view, "✅ Nom o‘zgartirildi.\n\n")
        return

    # Qarz
    if state == "debt_person":
        set_state(uid, "debt_amount", {"type": st["data"]["type"], "person": text[:50]})
        send_message(chat_id, "Summani yozing:")
        return

    if state == "debt_amount":
        try:
            amount = parse_amount(text)
        except ValueError:
            send_message(chat_id, "Noto‘g‘ri summa.")
            return
        set_state(uid, "debt_note", {"type": st["data"]["type"], "person": st["data"]["person"], "amount": amount})
        send_message(chat_id, "Izoh (ixtiyoriy, o‘tkazib yuborish uchun: -):")
        return

    if state == "debt_note":
        note = "" if text == "-" else text[:100]
        conn = db()
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO debts (user_id, person, amount, type, note, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (uid, st["data"]["person"], st["data"]["amount"], st["data"]["type"], note, datetime.now(TZ).isoformat())
        )
        conn.commit()
        conn.close()
        clear_state(uid)
        reply(debts_view(uid), "✅ Qarz qo‘shildi.\n\n")
        return

    if state == "debt_pay":
        did = st["data"]["id"]
        try:
            amount = parse_amount(text)
        except ValueError:
            send_message(chat_id, "Noto‘g‘ri summa.")
            return
        conn = db()
        cur = conn.cursor()
        cur.execute("SELECT amount, paid FROM debts WHERE id = ? AND user_id = ?", (did, uid))
        row = cur.fetchone()
        if not row:
            conn.close()
            clear_state(uid)
            return
        new_paid = min(row[0], row[1] + amount)
        cur.execute("UPDATE debts SET paid = ? WHERE id = ?", (new_paid, did))
        conn.commit()
        conn.close()
        clear_state(uid)
        reply(debt_view(uid, did), f"✅ +{amount:,.0f} to‘lov qo‘shildi.\n\n")
        return

    # Takrorlanuvchi
    if state == "rec_amount":
        try:
            amount = parse_amount(text)
        except ValueError:
            send_message(chat_id, "Noto‘g‘ri summa.")
            return
        st["data"]["amount"] = amount
        set_state(uid, "rec_cat", st["data"])
        send_message(chat_id, "<b>Kategoriyani tanlang</b>", categories_kb(uid, st["data"]["type"], "rcat"))
        return

    if state == "rec_day":
        try:
            day = parse_day(text)
        except ValueError:
            send_message(chat_id, "1 dan 28 gacha raqam kiriting.")
            return
        st["data"]["day"] = day
        set_state(uid, "rec_note", st["data"])
        send_message(chat_id, "<b>Izoh</b>", note_kb("rnote_skip"))
        return

    if state == "rec_note":
        note = "" if text == "-" else text[:100]
        save_recurring(uid, st["data"], note)
        clear_state(uid)
        reply(recurring_view(uid), "✅ Qo‘shildi\n\n")
        return

    if state in ("rec_edit_amount", "rec_edit_day", "rec_edit_note"):
        rid = st["data"]["id"]
        column = {"rec_edit_amount": "amount", "rec_edit_day": "day_of_month", "rec_edit_note": "note"}[state]
        try:
            if state == "rec_edit_amount":
                value = parse_amount(text)
            elif state == "rec_edit_day":
                value = parse_day(text)
            else:
                value = "" if text == "-" else text[:100]
        except ValueError:
            send_message(chat_id, "Noto‘g‘ri qiymat.")
            return
        conn = db()
        cur = conn.cursor()
        cur.execute(f"UPDATE recurring SET {column} = ? WHERE id = ? AND user_id = ?", (value, rid, uid))
        conn.commit()
        conn.close()
        clear_state(uid)
        view = rec_view(uid, rid)
        if view:
            reply(view, "✅ Saqlandi.\n\n")
        return

    # Yozuv tahriri
    if state == "tx_edit_amount":
        tid = st["data"]["id"]
        try:
            amount = parse_amount(text)
        except ValueError:
            send_message(chat_id, "Noto‘g‘ri summa.")
            return
        conn = db()
        cur = conn.cursor()
        cur.execute("UPDATE transactions SET amount = ? WHERE id = ? AND user_id = ?", (amount, tid, uid))
        conn.commit()
        conn.close()
        clear_state(uid)
        view = tx_view(uid, tid)
        if view:
            reply(view, "✅ Summa o‘zgartirildi.\n\n")
        return

    if state == "tx_edit_note":
        tid = st["data"]["id"]
        note = "" if text == "-" else text[:100]
        conn = db()
        cur = conn.cursor()
        cur.execute("UPDATE transactions SET note = ? WHERE id = ? AND user_id = ?", (note, tid, uid))
        conn.commit()
        conn.close()
        clear_state(uid)
        view = tx_view(uid, tid)
        if view:
            reply(view, "✅ Izoh o‘zgartirildi.\n\n")
        return

    # Qidiruv
    if state == "waiting_search":
        conn = db()
        cur = conn.cursor()
        like = f"%{text}%"
        cur.execute("""
            SELECT id, type, amount, category, note, created_at, wallet, to_wallet FROM transactions
            WHERE user_id = ? AND (note LIKE ? OR CAST(amount AS TEXT) LIKE ?)
            ORDER BY id DESC LIMIT 15
        """, (uid, like, like))
        rows = cur.fetchall()
        conn.close()
        if rows:
            text_out, _ = format_list(rows, uid)
            send_message(chat_id, "<b>Qidiruv natijasi</b>\n\n" + text_out, main_menu())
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
        kind = st["data"].get("type", "expense")
        conn = db()
        cur = conn.cursor()
        cur.execute("UPDATE categories SET name = ?, emoji = ? WHERE id = ? AND user_id = ?",
                    (cname, emoji, st["data"]["id"], uid))
        conn.commit()
        conn.close()
        clear_state(uid)
        title = "Xarajat kategoriyalari" if kind == "expense" else "Daromad kategoriyalari"
        cats = get_categories(uid, kind)
        buttons = []
        for cid_, em, nm in cats:
            buttons.append([{"text": f"{em} {nm}", "callback_data": f"catmenu_{cid_}"}])
        buttons.append([{"text": "➕ Yangi qo‘shish", "callback_data": f"add_cat_{kind}"}])
        buttons.append([{"text": "⬅️ Orqaga", "callback_data": "manage_cats"}])
        send_message(chat_id, f"✅ Yangilandi: {emoji} {esc(cname)}\n\n<b>{title}</b>", {"inline_keyboard": buttons})
        return

    if state == "adding_cat":
        emoji, cname = split_emoji_name(text)
        kind = st["data"]["type"]
        conn = db()
        cur = conn.cursor()
        cur.execute("INSERT INTO categories (user_id, type, name, emoji) VALUES (?, ?, ?, ?)",
                    (uid, kind, cname, emoji))
        conn.commit()
        conn.close()
        clear_state(uid)
        title = "Xarajat kategoriyalari" if kind == "expense" else "Daromad kategoriyalari"
        cats = get_categories(uid, kind)
        buttons = []
        for cid_, em, nm in cats:
            buttons.append([{"text": f"{em} {nm}", "callback_data": f"catmenu_{cid_}"}])
        buttons.append([{"text": "➕ Yangi qo‘shish", "callback_data": f"add_cat_{kind}"}])
        buttons.append([{"text": "⬅️ Orqaga", "callback_data": "manage_cats"}])
        send_message(chat_id, f"✅ Qo‘shildi: {emoji} {esc(cname)}\n\n<b>{title}</b>", {"inline_keyboard": buttons})
        return

    # Holat yo'q va summa yozilsa
    try:
        amount = parse_amount(text)
    except ValueError:
        send_message(chat_id, "Summani yozing yoki menyudan tanlang.", main_menu())
        return
    set_state(uid, "waiting_type", {"amount": amount})
    send_message(chat_id, f"<b>{amount:,.0f} so‘m</b>\n\nBu nima?", type_kb())


# ==================== ESLATMA + TAKRORLANUVCHI + OYLIK HISOBOT ====================
def check_reminders_and_recurring():
    now = datetime.now(TZ)
    current_time = now.strftime("%H:%M")
    today = now.strftime("%Y-%m-%d")
    day = now.day
    month_key_now = now.strftime("%Y-%m")

    conn = db()
    cur = conn.cursor()

    # Takrorlanuvchi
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
            icon = "🔴" if t == "expense" else "🟢"
            send_message(uid, f"🔄 Takrorlanuvchi qo‘shildi: {icon} {amt:,.0f} so‘m")

    # Oylik avtomatik hisobot (har oyning 1-kuni)
    if day == 1:
        cur.execute("SELECT DISTINCT user_id FROM user_settings")
        for (uid,) in cur.fetchall():
            cur.execute("SELECT last_monthly_report FROM user_settings WHERE user_id = ?", (uid,))
            row = cur.fetchone()
            if row and row[0] == month_key_now:
                continue
            # Oldingi oy
            prev = (now.replace(day=1) - timedelta(days=1))
            prev_month = prev.strftime("%Y-%m")
            cur.execute("""
                SELECT type, SUM(amount) FROM transactions
                WHERE user_id = ? AND substr(created_at, 1, 7) = ?
                AND type IN ('income', 'expense')
                GROUP BY type
            """, (uid, prev_month))
            d = {r[0]: r[1] or 0 for r in cur.fetchall()}
            inc = d.get("income", 0)
            exp = d.get("expense", 0)
            if inc or exp:
                text = (
                    f"📊 <b>O‘tgan oy hisoboti</b> ({prev.strftime('%m.%Y')})\n\n"
                    f"Daromad: {inc:,.0f}\n"
                    f"Xarajat: {exp:,.0f}\n"
                    f"Farqi: <b>{inc - exp:,.0f}</b> so‘m"
                )
                send_message(uid, text)
            cur.execute("UPDATE user_settings SET last_monthly_report = ? WHERE user_id = ?", (month_key_now, uid))
            conn.commit()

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
        log("BOT_TOKEN topilmadi!")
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
