"""
بات مدیریت گروه تلگرام - نسخه کامل
ساخته‌شده برای مدیریت اعضا، حذف اسپم، فیلتر کلمات، ضد فلود، سیستم اخطار و ...
"""

import os
import re
import sqlite3
import time
from collections import defaultdict
from datetime import datetime

from dotenv import load_dotenv
from telegram import Update, ChatPermissions, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ChatMemberStatus, ParseMode
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    ChatMemberHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters,
)

load_dotenv()
BOT_TOKEN = os.getenv("BOT_TOKEN")
DB_PATH = "group_bot.db"

# ---------------------------------------------------------------------------
# دیتابیس
# ---------------------------------------------------------------------------

def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = db()
    c = conn.cursor()
    c.execute("""CREATE TABLE IF NOT EXISTS settings (
        chat_id INTEGER PRIMARY KEY,
        welcome_text TEXT DEFAULT 'به گروه خوش اومدی {name} عزیز!',
        rules_text TEXT DEFAULT 'قوانینی هنوز تنظیم نشده.',
        warn_limit INTEGER DEFAULT 3,
        flood_count INTEGER DEFAULT 5,
        flood_seconds INTEGER DEFAULT 7,
        filter_links INTEGER DEFAULT 1,
        filter_words TEXT DEFAULT '',
        captcha INTEGER DEFAULT 1
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS warnings (
        chat_id INTEGER, user_id INTEGER, count INTEGER DEFAULT 0,
        PRIMARY KEY (chat_id, user_id)
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS stats (
        chat_id INTEGER, user_id INTEGER, username TEXT, msg_count INTEGER DEFAULT 0,
        PRIMARY KEY (chat_id, user_id)
    )""")
    conn.commit()
    conn.close()


def get_settings(chat_id):
    conn = db()
    c = conn.cursor()
    c.execute("SELECT * FROM settings WHERE chat_id=?", (chat_id,))
    row = c.fetchone()
    if not row:
        c.execute("INSERT INTO settings (chat_id) VALUES (?)", (chat_id,))
        conn.commit()
        c.execute("SELECT * FROM settings WHERE chat_id=?", (chat_id,))
        row = c.fetchone()
    conn.close()
    return dict(row)


def update_setting(chat_id, field, value):
    get_settings(chat_id)  # ensure row exists
    conn = db()
    c = conn.cursor()
    c.execute(f"UPDATE settings SET {field}=? WHERE chat_id=?", (value, chat_id))
    conn.commit()
    conn.close()


def add_warning(chat_id, user_id):
    get_settings(chat_id)
    conn = db()
    c = conn.cursor()
    c.execute("INSERT INTO warnings (chat_id, user_id, count) VALUES (?,?,1) "
              "ON CONFLICT(chat_id,user_id) DO UPDATE SET count = count + 1", (chat_id, user_id))
    conn.commit()
    c.execute("SELECT count FROM warnings WHERE chat_id=? AND user_id=?", (chat_id, user_id))
    count = c.fetchone()["count"]
    conn.close()
    return count


def reset_warning(chat_id, user_id):
    conn = db()
    c = conn.cursor()
    c.execute("DELETE FROM warnings WHERE chat_id=? AND user_id=?", (chat_id, user_id))
    conn.commit()
    conn.close()


def get_warning(chat_id, user_id):
    conn = db()
    c = conn.cursor()
    c.execute("SELECT count FROM warnings WHERE chat_id=? AND user_id=?", (chat_id, user_id))
    row = c.fetchone()
    conn.close()
    return row["count"] if row else 0


def bump_stats(chat_id, user_id, username):
    conn = db()
    c = conn.cursor()
    c.execute("INSERT INTO stats (chat_id, user_id, username, msg_count) VALUES (?,?,?,1) "
              "ON CONFLICT(chat_id,user_id) DO UPDATE SET msg_count = msg_count + 1, username=?",
              (chat_id, user_id, username, username))
    conn.commit()
    conn.close()


def top_stats(chat_id, limit=10):
    conn = db()
    c = conn.cursor()
    c.execute("SELECT username, msg_count FROM stats WHERE chat_id=? ORDER BY msg_count DESC LIMIT ?",
              (chat_id, limit))
    rows = c.fetchall()
    conn.close()
    return rows


# ---------------------------------------------------------------------------
# ابزارهای کمکی
# ---------------------------------------------------------------------------

flood_tracker = defaultdict(list)  # (chat_id, user_id) -> [timestamps]
LINK_REGEX = re.compile(r"(https?://|t\.me/|telegram\.me/|www\.)", re.IGNORECASE)


async def is_admin(update: Update, context: ContextTypes.DEFAULT_TYPE, user_id=None) -> bool:
    user_id = user_id or update.effective_user.id
    member = await context.bot.get_chat_member(update.effective_chat.id, user_id)
    return member.status in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER)


def get_target_user(update: Update):
    """کاربر هدف دستور را از ریپلای پیام برمی‌گرداند."""
    if update.message.reply_to_message:
        return update.message.reply_to_message.from_user
    return None


async def admin_only_guard(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    if update.effective_chat.type == "private":
        await update.message.reply_text("این دستور فقط داخل گروه کار می‌کنه.")
        return False
    if not await is_admin(update, context):
        await update.message.reply_text("⛔️ فقط ادمین‌های گروه می‌تونن این دستور رو اجرا کنن.")
        return False
    return True


# ---------------------------------------------------------------------------
# دستورات عمومی
# ---------------------------------------------------------------------------

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "سلام! من بات مدیریت گروه هستم 🤖\n"
        "برای دیدن لیست دستورات از /help استفاده کن.\n"
        "برای فعال شدن کامل، من رو ادمین گروهت کن با دسترسی‌های: حذف پیام، بن کاربر، سنجاق پیام."
    )


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (
        "📋 *دستورات ادمین:*\n"
        "/ban - بن کردن (ریپلای کن)\n"
        "/unban - آزاد کردن کاربر بن‌شده (ریپلای یا آیدی عددی)\n"
        "/kick - اخراج کاربر (ریپلای)\n"
        "/mute [دقیقه] - سکوت کاربر (ریپلای)\n"
        "/unmute - رفع سکوت (ریپلای)\n"
        "/warn - اخطار به کاربر (ریپلای)\n"
        "/unwarn - کم کردن یک اخطار (ریپلای)\n"
        "/warnings - دیدن تعداد اخطار (ریپلای)\n"
        "/pin - سنجاق کردن پیام (ریپلای)\n"
        "/unpin - برداشتن سنجاق (ریپلای)\n"
        "/promote - ادمین کردن (ریپلای)\n"
        "/demote - عزل از ادمینی (ریپلای)\n"
        "/purge - حذف پیام‌ها از پیام ریپلای‌شده تا الان\n"
        "/lock - قفل کردن گروه (فقط ادمین‌ها پیام بدن)\n"
        "/unlock - باز کردن قفل گروه\n"
        "/setwelcome متن - تنظیم پیام خوش‌آمد (از {name} برای اسم استفاده کن)\n"
        "/setrules متن - تنظیم قوانین گروه\n"
        "/setwarnlimit عدد - تعداد اخطار تا بن خودکار\n"
        "/setflood تعداد ثانیه - تنظیم آستانه ضد فلود\n"
        "/filterword add|remove|list کلمه - مدیریت کلمات ممنوعه\n"
        "/togglelinks on|off - فیلتر لینک روشن/خاموش\n"
        "/settings - نمایش تنظیمات فعلی گروه\n\n"
        "📋 *دستورات عمومی:*\n"
        "/rules - نمایش قوانین گروه\n"
        "/stats - فعال‌ترین اعضا"
    )
    await update.message.reply_text(text, parse_mode=ParseMode.MARKDOWN)


async def cmd_rules(update: Update, context: ContextTypes.DEFAULT_TYPE):
    s = get_settings(update.effective_chat.id)
    await update.message.reply_text(s["rules_text"])


async def cmd_stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    rows = top_stats(update.effective_chat.id)
    if not rows:
        await update.message.reply_text("هنوز آماری ثبت نشده.")
        return
    text = "📊 *فعال‌ترین اعضا:*\n"
    for i, r in enumerate(rows, 1):
        text += f"{i}. {r['username']} — {r['msg_count']} پیام\n"
    await update.message.reply_text(text, parse_mode=ParseMode.MARKDOWN)


async def cmd_settings(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await admin_only_guard(update, context):
        return
    s = get_settings(update.effective_chat.id)
    text = (
        f"⚙️ *تنظیمات گروه:*\n"
        f"سقف اخطار: {s['warn_limit']}\n"
        f"ضد فلود: {s['flood_count']} پیام در {s['flood_seconds']} ثانیه\n"
        f"فیلتر لینک: {'روشن' if s['filter_links'] else 'خاموش'}\n"
        f"کپچا برای اعضای جدید: {'روشن' if s['captcha'] else 'خاموش'}\n"
        f"کلمات فیلترشده: {s['filter_words'] or 'ندارد'}"
    )
    await update.message.reply_text(text, parse_mode=ParseMode.MARKDOWN)


# ---------------------------------------------------------------------------
# دستورات مدیریتی (ادمین)
# ---------------------------------------------------------------------------

async def cmd_ban(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await admin_only_guard(update, context):
        return
    target = get_target_user(update)
    if not target:
        await update.message.reply_text("روی پیام کاربر مورد نظر ریپلای کن.")
        return
    await context.bot.ban_chat_member(update.effective_chat.id, target.id)
    await update.message.reply_text(f"🚫 {target.first_name} از گروه بن شد.")


async def cmd_unban(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await admin_only_guard(update, context):
        return
    target = get_target_user(update)
    user_id = target.id if target else (int(context.args[0]) if context.args else None)
    if not user_id:
        await update.message.reply_text("ریپلای کن یا آیدی عددی کاربر رو بده.")
        return
    await context.bot.unban_chat_member(update.effective_chat.id, user_id)
    await update.message.reply_text("✅ کاربر آزاد شد.")


async def cmd_kick(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await admin_only_guard(update, context):
        return
    target = get_target_user(update)
    if not target:
        await update.message.reply_text("روی پیام کاربر مورد نظر ریپلای کن.")
        return
    chat_id = update.effective_chat.id
    await context.bot.ban_chat_member(chat_id, target.id)
    await context.bot.unban_chat_member(chat_id, target.id)
    await update.message.reply_text(f"👢 {target.first_name} اخراج شد.")


async def cmd_mute(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await admin_only_guard(update, context):
        return
    target = get_target_user(update)
    if not target:
        await update.message.reply_text("روی پیام کاربر مورد نظر ریپلای کن.")
        return
    minutes = int(context.args[0]) if context.args and context.args[0].isdigit() else None
    until = int(time.time()) + minutes * 60 if minutes else 0
    await context.bot.restrict_chat_member(
        update.effective_chat.id, target.id,
        permissions=ChatPermissions(can_send_messages=False),
        until_date=until if minutes else None,
    )
    dur = f"برای {minutes} دقیقه" if minutes else "به‌صورت نامحدود"
    await update.message.reply_text(f"🔇 {target.first_name} {dur} سایلنت شد.")


async def cmd_unmute(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await admin_only_guard(update, context):
        return
    target = get_target_user(update)
    if not target:
        await update.message.reply_text("روی پیام کاربر مورد نظر ریپلای کن.")
        return
    await context.bot.restrict_chat_member(
        update.effective_chat.id, target.id,
        permissions=ChatPermissions(
            can_send_messages=True, can_send_other_messages=True,
            can_add_web_page_previews=True, can_send_polls=True,
        ),
    )
    await update.message.reply_text(f"🔊 {target.first_name} دوباره می‌تونه پیام بده.")


async def cmd_warn(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await admin_only_guard(update, context):
        return
    target = get_target_user(update)
    if not target:
        await update.message.reply_text("روی پیام کاربر مورد نظر ریپلای کن.")
        return
    chat_id = update.effective_chat.id
    count = add_warning(chat_id, target.id)
    limit = get_settings(chat_id)["warn_limit"]
    if count >= limit:
        await context.bot.ban_chat_member(chat_id, target.id)
        reset_warning(chat_id, target.id)
        await update.message.reply_text(f"🚫 {target.first_name} به سقف اخطار رسید و بن شد.")
    else:
        await update.message.reply_text(f"⚠️ {target.first_name} اخطار گرفت ({count}/{limit})")


async def cmd_unwarn(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await admin_only_guard(update, context):
        return
    target = get_target_user(update)
    if not target:
        await update.message.reply_text("روی پیام کاربر مورد نظر ریپلای کن.")
        return
    reset_warning(update.effective_chat.id, target.id)
    await update.message.reply_text(f"✅ اخطارهای {target.first_name} پاک شد.")


async def cmd_warnings(update: Update, context: ContextTypes.DEFAULT_TYPE):
    target = get_target_user(update) or update.effective_user
    count = get_warning(update.effective_chat.id, target.id)
    await update.message.reply_text(f"{target.first_name}: {count} اخطار")


async def cmd_pin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await admin_only_guard(update, context):
        return
    if not update.message.reply_to_message:
        await update.message.reply_text("روی پیامی که می‌خوای پین کنی ریپلای بزن.")
        return
    await context.bot.pin_chat_message(update.effective_chat.id, update.message.reply_to_message.message_id)
    await update.message.reply_text("📌 پیام سنجاق شد.")


async def cmd_unpin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await admin_only_guard(update, context):
        return
    await context.bot.unpin_chat_message(update.effective_chat.id)
    await update.message.reply_text("📌 سنجاق برداشته شد.")


async def cmd_promote(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await admin_only_guard(update, context):
        return
    target = get_target_user(update)
    if not target:
        await update.message.reply_text("روی پیام کاربر مورد نظر ریپلای کن.")
        return
    await context.bot.promote_chat_member(
        update.effective_chat.id, target.id,
        can_delete_messages=True, can_restrict_members=True,
        can_pin_messages=True, can_invite_users=True,
    )
    await update.message.reply_text(f"⭐️ {target.first_name} ادمین شد.")


async def cmd_demote(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await admin_only_guard(update, context):
        return
    target = get_target_user(update)
    if not target:
        await update.message.reply_text("روی پیام کاربر مورد نظر ریپلای کن.")
        return
    await context.bot.promote_chat_member(
        update.effective_chat.id, target.id,
        can_delete_messages=False, can_restrict_members=False,
        can_pin_messages=False, can_invite_users=False,
    )
    await update.message.reply_text(f"⬇️ {target.first_name} از ادمینی عزل شد.")


async def cmd_purge(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await admin_only_guard(update, context):
        return
    if not update.message.reply_to_message:
        await update.message.reply_text("روی پیامی که می‌خوای حذف از اونجا شروع بشه ریپلای بزن.")
        return
    chat_id = update.effective_chat.id
    start_id = update.message.reply_to_message.message_id
    end_id = update.message.message_id
    for msg_id in range(start_id, end_id + 1):
        try:
            await context.bot.delete_message(chat_id, msg_id)
        except Exception:
            pass


async def cmd_lock(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await admin_only_guard(update, context):
        return
    await context.bot.set_chat_permissions(
        update.effective_chat.id, ChatPermissions(can_send_messages=False)
    )
    await update.message.reply_text("🔒 گروه قفل شد. فقط ادمین‌ها می‌تونن پیام بدن.")


async def cmd_unlock(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await admin_only_guard(update, context):
        return
    await context.bot.set_chat_permissions(
        update.effective_chat.id,
        ChatPermissions(can_send_messages=True, can_send_other_messages=True,
                         can_add_web_page_previews=True, can_send_polls=True),
    )
    await update.message.reply_text("🔓 قفل گروه برداشته شد.")


# ---------------------------------------------------------------------------
# دستورات تنظیمات
# ---------------------------------------------------------------------------

async def cmd_setwelcome(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await admin_only_guard(update, context):
        return
    text = update.message.text.split(" ", 1)
    if len(text) < 2:
        await update.message.reply_text("مثال: /setwelcome سلام {name} خوش اومدی!")
        return
    update_setting(update.effective_chat.id, "welcome_text", text[1])
    await update.message.reply_text("✅ پیام خوش‌آمد تنظیم شد.")


async def cmd_setrules(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await admin_only_guard(update, context):
        return
    text = update.message.text.split(" ", 1)
    if len(text) < 2:
        await update.message.reply_text("مثال: /setrules قانون اول: احترام به همه")
        return
    update_setting(update.effective_chat.id, "rules_text", text[1])
    await update.message.reply_text("✅ قوانین گروه تنظیم شد.")


async def cmd_setwarnlimit(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await admin_only_guard(update, context):
        return
    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text("مثال: /setwarnlimit 3")
        return
    update_setting(update.effective_chat.id, "warn_limit", int(context.args[0]))
    await update.message.reply_text("✅ سقف اخطار تنظیم شد.")


async def cmd_setflood(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await admin_only_guard(update, context):
        return
    if len(context.args) != 2 or not all(a.isdigit() for a in context.args):
        await update.message.reply_text("مثال: /setflood 5 7  (۵ پیام در ۷ ثانیه)")
        return
    update_setting(update.effective_chat.id, "flood_count", int(context.args[0]))
    update_setting(update.effective_chat.id, "flood_seconds", int(context.args[1]))
    await update.message.reply_text("✅ تنظیمات ضد فلود ذخیره شد.")


async def cmd_filterword(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await admin_only_guard(update, context):
        return
    if len(context.args) < 1:
        await update.message.reply_text("مثال: /filterword add کلمه  یا  /filterword list")
        return
    chat_id = update.effective_chat.id
    action = context.args[0].lower()
    s = get_settings(chat_id)
    words = [w for w in s["filter_words"].split(",") if w]

    if action == "list":
        await update.message.reply_text("کلمات فیلترشده: " + (", ".join(words) if words else "هیچ‌کدام"))
        return
    if len(context.args) < 2:
        await update.message.reply_text("لطفاً کلمه رو هم بنویس.")
        return
    word = context.args[1].lower()
    if action == "add" and word not in words:
        words.append(word)
    elif action == "remove" and word in words:
        words.remove(word)
    update_setting(chat_id, "filter_words", ",".join(words))
    await update.message.reply_text("✅ لیست کلمات فیلترشده به‌روزرسانی شد.")


async def cmd_togglelinks(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await admin_only_guard(update, context):
        return
    if not context.args or context.args[0].lower() not in ("on", "off"):
        await update.message.reply_text("مثال: /togglelinks on  یا  /togglelinks off")
        return
    update_setting(update.effective_chat.id, "filter_links", 1 if context.args[0].lower() == "on" else 0)
    await update.message.reply_text("✅ تنظیمات فیلتر لینک به‌روزرسانی شد.")


# ---------------------------------------------------------------------------
# عضو جدید + کپچا
# ---------------------------------------------------------------------------

async def on_new_member(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    s = get_settings(chat_id)
    for member in update.message.new_chat_members:
        if member.is_bot:
            continue
        name = member.first_name
        welcome = s["welcome_text"].replace("{name}", name)

        if s["captcha"]:
            await context.bot.restrict_chat_member(
                chat_id, member.id, permissions=ChatPermissions(can_send_messages=False)
            )
            kb = InlineKeyboardMarkup([[InlineKeyboardButton(
                "✅ من ربات نیستم", callback_data=f"captcha_{member.id}")]])
            await update.message.reply_text(
                f"{welcome}\nبرای شرکت در گفتگو، روی دکمه زیر بزن (۵ دقیقه فرصت داری).",
                reply_markup=kb,
            )
        else:
            await update.message.reply_text(welcome)


async def on_captcha_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    expected_id = int(query.data.split("_")[1])
    if query.from_user.id != expected_id:
        await query.answer("این دکمه برای شما نیست.", show_alert=True)
        return
    chat_id = query.message.chat_id
    await context.bot.restrict_chat_member(
        chat_id, expected_id,
        permissions=ChatPermissions(can_send_messages=True, can_send_other_messages=True,
                                     can_add_web_page_previews=True, can_send_polls=True),
    )
    await query.answer("خوش اومدی! ✅")
    await query.edit_message_text("✅ کاربر تایید شد و می‌تونه پیام بده.")


# ---------------------------------------------------------------------------
# پردازش پیام‌های معمولی: آمار، فیلتر لینک/کلمات، ضد فلود
# ---------------------------------------------------------------------------

async def on_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.effective_user or update.effective_chat.type == "private":
        return
    chat_id = update.effective_chat.id
    user = update.effective_user
    text = update.message.text or update.message.caption or ""

    bump_stats(chat_id, user.id, user.username or user.first_name)

    if await is_admin(update, context):
        return  # ادمین‌ها از فیلترها مستثنی هستن

    s = get_settings(chat_id)

    # فیلتر لینک
    if s["filter_links"] and LINK_REGEX.search(text):
        await update.message.delete()
        count = add_warning(chat_id, user.id)
        await context.bot.send_message(chat_id, f"🔗 {user.first_name} ارسال لینک مجاز نیست. اخطار: {count}/{s['warn_limit']}")
        if count >= s["warn_limit"]:
            await context.bot.ban_chat_member(chat_id, user.id)
            reset_warning(chat_id, user.id)
        return

    # فیلتر کلمات
    words = [w for w in s["filter_words"].split(",") if w]
    if words and any(w in text.lower() for w in words):
        await update.message.delete()
        count = add_warning(chat_id, user.id)
        await context.bot.send_message(chat_id, f"🚫 {user.first_name} از کلمات ممنوعه استفاده کرد. اخطار: {count}/{s['warn_limit']}")
        if count >= s["warn_limit"]:
            await context.bot.ban_chat_member(chat_id, user.id)
            reset_warning(chat_id, user.id)
        return

    # ضد فلود
    key = (chat_id, user.id)
    now = time.time()
    flood_tracker[key] = [t for t in flood_tracker[key] if now - t < s["flood_seconds"]]
    flood_tracker[key].append(now)
    if len(flood_tracker[key]) > s["flood_count"]:
        await context.bot.restrict_chat_member(
            chat_id, user.id, permissions=ChatPermissions(can_send_messages=False),
            until_date=int(now) + 300,
        )
        await context.bot.send_message(chat_id, f"⏱ {user.first_name} به‌خاطر فلود ۵ دقیقه سایلنت شد.")
        flood_tracker[key] = []


# ---------------------------------------------------------------------------
# اجرای بات
# ---------------------------------------------------------------------------

def main():
    if not BOT_TOKEN: 8744661952:AAEzSJJ1K9hMDRGt-PxIUlDxm50gGKJKNkg
        raise SystemExit("توکن بات پیدا نشد! فایل .env رو بساز و BOT_TOKEN رو توش بذار.")

    init_db()
    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("rules", cmd_rules))
    app.add_handler(CommandHandler("stats", cmd_stats))
    app.add_handler(CommandHandler("settings", cmd_settings))

    app.add_handler(CommandHandler("ban", cmd_ban))
    app.add_handler(CommandHandler("unban", cmd_unban))
    app.add_handler(CommandHandler("kick", cmd_kick))
    app.add_handler(CommandHandler("mute", cmd_mute))
    app.add_handler(CommandHandler("unmute", cmd_unmute))
    app.add_handler(CommandHandler("warn", cmd_warn))
    app.add_handler(CommandHandler("unwarn", cmd_unwarn))
    app.add_handler(CommandHandler("warnings", cmd_warnings))
    app.add_handler(CommandHandler("pin", cmd_pin))
    app.add_handler(CommandHandler("unpin", cmd_unpin))
    app.add_handler(CommandHandler("promote", cmd_promote))
    app.add_handler(CommandHandler("demote", cmd_demote))
    app.add_handler(CommandHandler("purge", cmd_purge))
    app.add_handler(CommandHandler("lock", cmd_lock))
    app.add_handler(CommandHandler("unlock", cmd_unlock))

    app.add_handler(CommandHandler("setwelcome", cmd_setwelcome))
    app.add_handler(CommandHandler("setrules", cmd_setrules))
    app.add_handler(CommandHandler("setwarnlimit", cmd_setwarnlimit))
    app.add_handler(CommandHandler("setflood", cmd_setflood))
    app.add_handler(CommandHandler("filterword", cmd_filterword))
    app.add_handler(CommandHandler("togglelinks", cmd_togglelinks))

    app.add_handler(MessageHandler(filters.StatusUpdate.NEW_CHAT_MEMBERS, on_new_member))
    app.add_handler(CallbackQueryHandler(on_captcha_button, pattern=r"^captcha_"))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_message))

    print("بات با موفقیت اجرا شد و در حال گوش دادن به پیام‌هاست...")
    app.run_polling()


if __name__ == "__main__":
    main()
