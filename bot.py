import asyncio, csv, io, logging, os, random, sqlite3, time, html
from contextlib import closing

from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import CommandStart, Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.enums import ParseMode
from aiogram.exceptions import (
    TelegramBadRequest, TelegramRetryAfter, TelegramForbiddenError
)
from aiogram.types import (
    Message, CallbackQuery, FSInputFile, BufferedInputFile,
    InlineKeyboardMarkup, InlineKeyboardButton
)

# ==================== НАСТРОЙКИ ====================
# Токен и админы берутся из переменных окружения:
#   BOT_TOKEN  - токен от @BotFather
#   ADMIN_IDS  - Telegram ID админов через запятую (узнать: @userinfobot)
TOKEN = os.getenv("BOT_TOKEN", "").strip()
if not TOKEN:
    raise SystemExit("Не задана переменная окружения BOT_TOKEN")
ADMIN_IDS = {int(x) for x in os.getenv("ADMIN_IDS", "").replace(" ", "").split(",") if x}
if not ADMIN_IDS:
    print("Внимание: ADMIN_IDS не задана, админ-панель никому не доступна")

# Простые значения (меняются в админке: Настройки)
DEFAULTS = {
    "channel_1": "https://t.me/КАНАЛ_1",
    "channel_2": "https://t.me/КАНАЛ_2",
    "prize_link": "https://t.me/КАНАЛ_1",
    "check_sub": "0",          # 1 = проверять подписку на «Готово»
    "channel_1_id": "",        # @юзернейм или -100... для проверки
    "channel_2_id": "",
}
LABELS = {
    "channel_1": "Канал 1",
    "channel_2": "Канал 2",
    "prize_link": "Ссылка большой кнопки",
    "channel_1_id": "ID канала 1 для проверки",
    "channel_2_id": "ID канала 2 для проверки",
}

# Тексты (меняются в админке: Тексты)
TEXTS = {
    "start_caption": ("Стартовое сообщение (подпись к картинке)",
        "Выбери любую <b>ROBLOX КОРОБКУ</b> 🟦\n\n"
        "Открой коробку и участвуй в розыгрыше 🎁"),
    "loading_title": ("Заголовок загрузки",
        "Открываем коробку, пожалуйста подождите..."),
    "final_caption": ("Подпись к финальной картинке",
        "🎉 <b>Ты участвуешь в розыгрыше!</b>\n\n"
        "Чтобы не пропустить итоги, нажми на кнопку 👇"),
    "channels_head": ("Заголовок «Вступи в каналы»",
        "🧀 <b>ВСТУПИ В КАНАЛЫ</b> 👇"),
    "prize_head": ("Заголовок «Жми и участвуй»",
        "🎁 <b>ЖМИ И УЧАСТВУЙ</b> 👇"),
    "done_text": ("Финальное подтверждение",
        "✅ <b>Ты в списке участников!</b>\n\n"
        "Следи за новостями в каналах."),
    # надписи на кнопках (простой текст)
    "btn_continue": ("Кнопка «Продолжить»", "Продолжить"),
    "btn_join1": ("Кнопка «Вступить 1»", "ВСТУПИТЬ 1️⃣"),
    "btn_join2": ("Кнопка «Вступить 2»", "ВСТУПИТЬ 2️⃣"),
    "btn_done": ("Кнопка «Готово»", "Готово ✅"),
    "btn_prize": ("Большая кнопка", "УЧАСТВОВАТЬ В РОЗЫГРЫШЕ"),
}

# Премиум-значки (меняются в админке: Премиум-значки)
ICONS = {
    "ico_continue": "Значок на «Продолжить»",
    "ico_join1": "Значок на «Вступить 1»",
    "ico_join2": "Значок на «Вступить 2»",
    "ico_done": "Значок на «Готово»",
    "ico_prize": "Значок на большой кнопке",
    "emo_green": "Зелёный кружок загрузки",
    "emo_white": "Белый кружок загрузки",
}
# ===================================================

ALL_DEFAULTS = {
    **DEFAULTS,
    **{k: v[1] for k, v in TEXTS.items()},
    **{k: "" for k in ICONS},
}

logging.basicConfig(level=logging.INFO)
BASE = os.path.dirname(os.path.abspath(__file__))
bot = Bot(TOKEN)
dp = Dispatcher()
busy = set()
DB = os.path.join(BASE, "bot.db")


# ---------- База данных ----------
def run(sql, args=()):
    with closing(sqlite3.connect(DB)) as c:
        c.row_factory = sqlite3.Row
        cur = c.execute(sql, args)
        c.commit()
        return cur.fetchall()

def init_db():
    run("""CREATE TABLE IF NOT EXISTS users(
        user_id INTEGER PRIMARY KEY, username TEXT, first_name TEXT,
        joined_at INTEGER, opened INTEGER DEFAULT 0,
        done INTEGER DEFAULT 0, blocked INTEGER DEFAULT 0)""")
    run("CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT)")

def get_s(key):
    r = run("SELECT value FROM settings WHERE key=?", (key,))
    return r[0][0] if r else ALL_DEFAULTS[key]

def set_s(key, value):
    run("INSERT OR REPLACE INTO settings(key, value) VALUES(?, ?)", (key, value))

def reset_s(key):
    run("DELETE FROM settings WHERE key=?", (key,))

def upsert_user(u):
    run("""INSERT INTO users(user_id, username, first_name, joined_at)
           VALUES(?,?,?,?)
           ON CONFLICT(user_id) DO UPDATE SET
           username=excluded.username, first_name=excluded.first_name,
           blocked=0""",
        (u.id, u.username, u.first_name, int(time.time())))

def mark(uid, field):
    if field in ("opened", "done", "blocked"):
        run(f"UPDATE users SET {field}=1 WHERE user_id=?", (uid,))


# ---------- Хелперы ----------
def circle(emoji_id, fallback):
    if emoji_id:
        return f'<tg-emoji emoji-id="{emoji_id}">{fallback}</tg-emoji>'
    return fallback

def render(key):
    return get_s(key)

def btn(label_key, icon_key, **kw):
    extra = {}
    icon = get_s(icon_key)
    if icon:
        extra["icon_custom_emoji_id"] = icon
    return InlineKeyboardButton(text=get_s(label_key), **extra, **kw)

def loading_text(percent):
    filled = percent // 10
    bar = (circle(get_s("emo_green"), "🟢") * filled
           + circle(get_s("emo_white"), "⚪") * (10 - filled))
    return f"{render('loading_title')}\n{bar}\n\n{percent}%"

async def safe_edit(msg, text, kb=None):
    try:
        await msg.edit_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
    except TelegramRetryAfter as e:
        await asyncio.sleep(e.retry_after)
    except TelegramBadRequest:
        pass


# ---------- Клавиатуры для пользователей ----------
boxes_kb = InlineKeyboardMarkup(inline_keyboard=[[
    InlineKeyboardButton(text="🎁", callback_data="box_1"),
    InlineKeyboardButton(text="🎁", callback_data="box_2"),
    InlineKeyboardButton(text="🎁", callback_data="box_3"),
]])

def continue_kb():
    return InlineKeyboardMarkup(inline_keyboard=[[
        btn("btn_continue", "ico_continue", callback_data="continue")
    ]])

def channels_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [btn("btn_join1", "ico_join1", url=get_s("channel_1")),
         btn("btn_join2", "ico_join2", url=get_s("channel_2"))],
        [btn("btn_done", "ico_done", callback_data="done")],
    ])

def prize_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [btn("btn_prize", "ico_prize", url=get_s("prize_link"))],
        [btn("btn_done", "ico_done", callback_data="done2")],
    ])


# ---------- Пользовательский сценарий ----------
async def send_card(message, filename, text, kb):
    """Картинка с подписью; если файла нет, отправляет просто текст."""
    path = os.path.join(BASE, filename)
    if os.path.exists(path):
        await message.answer_photo(
            photo=FSInputFile(path), caption=text,
            parse_mode=ParseMode.HTML, reply_markup=kb)
    else:
        logging.warning("Нет файла %s рядом с bot.py, шлю только текст", path)
        await message.answer(text, parse_mode=ParseMode.HTML, reply_markup=kb)

@dp.message(CommandStart())
async def start(message: Message):
    upsert_user(message.from_user)
    await send_card(message, "box.jpg", render("start_caption"), boxes_kb)

@dp.callback_query(F.data.startswith("box_"))
async def pick_box(call: CallbackQuery):
    await call.answer()
    uid = call.from_user.id
    if uid in busy:
        return
    busy.add(uid)
    try:
        mark(uid, "opened")
        msg = await call.message.answer(
            loading_text(1), parse_mode=ParseMode.HTML)
        percent = 1
        while percent < 100:
            await asyncio.sleep(0.45)
            percent = min(100, percent + random.randint(10, 22))
            await safe_edit(msg, loading_text(percent))
        await asyncio.sleep(0.3)
        await msg.delete()
        await send_card(call.message, "final.jpg",
                        render("final_caption"), continue_kb())
    finally:
        busy.discard(uid)

@dp.callback_query(F.data == "continue")
async def on_continue(call: CallbackQuery):
    await call.answer()
    await call.message.answer(
        render("channels_head"),
        parse_mode=ParseMode.HTML,
        reply_markup=channels_kb(),
    )

async def is_subscribed(uid):
    """True/False, либо None, если проверить не вышло (бот не админ и т.п.)."""
    for key in ("channel_1_id", "channel_2_id"):
        chat = get_s(key).strip()
        if not chat:
            continue
        try:
            m = await bot.get_chat_member(chat, uid)
        except Exception:
            return None
        if m.status in ("left", "kicked"):
            return False
    return True

@dp.callback_query(F.data == "done")
async def on_done(call: CallbackQuery):
    if get_s("check_sub") == "1":
        if await is_subscribed(call.from_user.id) is False:
            await call.answer(
                "Сначала подпишись на оба канала, потом жми «Готово»",
                show_alert=True)
            return
    await call.answer()
    await call.message.edit_reply_markup(reply_markup=None)
    await call.message.answer(
        render("prize_head"),
        parse_mode=ParseMode.HTML,
        reply_markup=prize_kb(),
    )

@dp.callback_query(F.data == "done2")
async def on_done2(call: CallbackQuery):
    await call.answer()
    mark(call.from_user.id, "done")
    await call.message.edit_reply_markup(reply_markup=None)
    await call.message.answer(
        render("done_text"), parse_mode=ParseMode.HTML)


# ==================== АДМИН-ПАНЕЛЬ ====================
admin = Router()
admin.message.filter(F.from_user.id.in_(ADMIN_IDS))
admin.callback_query.filter(F.from_user.id.in_(ADMIN_IDS))

class BC(StatesGroup):
    wait_msg = State()
    confirm = State()

class SetS(StatesGroup):
    value = State()

class TxtS(StatesGroup):
    value = State()

class IcoS(StatesGroup):
    value = State()

def menu_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📊 Статистика", callback_data="adm:stats")],
        [InlineKeyboardButton(text="📣 Рассылка", callback_data="adm:bc")],
        [InlineKeyboardButton(text="📄 Экспорт участников", callback_data="adm:export")],
        [InlineKeyboardButton(text="✏️ Тексты", callback_data="adm:texts")],
        [InlineKeyboardButton(text="💎 Премиум-значки", callback_data="adm:icons")],
        [InlineKeyboardButton(text="⚙️ Настройки", callback_data="adm:set")],
    ])

def back_kb():
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="⬅️ В меню", callback_data="adm:menu")
    ]])

async def show(call: CallbackQuery, text, kb=None):
    try:
        await call.message.edit_text(text, parse_mode=ParseMode.HTML,
                                     reply_markup=kb)
    except TelegramBadRequest:
        pass

@admin.message(Command("admin"))
async def admin_cmd(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("🛠 <b>Админ-панель</b>",
                         parse_mode=ParseMode.HTML, reply_markup=menu_kb())

@admin.message(Command("cancel"))
async def admin_cancel(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Отменено.", reply_markup=menu_kb())

@admin.callback_query(F.data == "adm:menu")
async def adm_menu(call: CallbackQuery, state: FSMContext):
    await call.answer()
    await state.clear()
    await show(call, "🛠 <b>Админ-панель</b>", menu_kb())

# --- Статистика ---
@admin.callback_query(F.data == "adm:stats")
async def adm_stats(call: CallbackQuery):
    await call.answer()
    r = run("""SELECT COUNT(*) t, SUM(opened) o, SUM(done) d,
               SUM(blocked) b, SUM(joined_at > ?) n FROM users""",
            (int(time.time()) - 86400,))[0]
    t, o, d, b, n = (r[k] or 0 for k in ("t", "o", "d", "b", "n"))
    await show(call,
        "📊 <b>Статистика</b>\n\n"
        f"Всего запустили бота: <b>{t}</b>\n"
        f"За последние 24 часа: <b>{n}</b>\n"
        f"Открыли коробку: <b>{o}</b>\n"
        f"Дошли до конца («Готово»): <b>{d}</b>\n"
        f"Заблокировали бота: <b>{b}</b>",
        back_kb())

# --- Рассылка ---
@admin.callback_query(F.data == "adm:bc")
async def adm_bc(call: CallbackQuery, state: FSMContext):
    await call.answer()
    await state.set_state(BC.wait_msg)
    await show(call,
        "📣 Пришли сообщение для рассылки (текст, фото, видео, "
        "с кнопками и форматированием).\n\n/cancel — отмена")

@admin.message(StateFilter(BC.wait_msg))
async def bc_got(message: Message, state: FSMContext):
    await state.update_data(chat_id=message.chat.id, msg_id=message.message_id)
    await state.set_state(BC.confirm)
    total = run("SELECT COUNT(*) FROM users WHERE blocked=0")[0][0]
    await message.copy_to(message.chat.id)   # предпросмотр
    await message.answer(
        f"Отправить это сообщение <b>{total}</b> пользователям?",
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="✅ Отправить", callback_data="adm:bc_go"),
            InlineKeyboardButton(text="❌ Отмена", callback_data="adm:menu"),
        ]]))

@admin.callback_query(F.data == "adm:bc_go", StateFilter(BC.confirm))
async def bc_go(call: CallbackQuery, state: FSMContext):
    await call.answer()
    data = await state.get_data()
    await state.clear()
    await show(call, "⏳ Рассылка идёт...")
    users = run("SELECT user_id FROM users WHERE blocked=0")
    ok = fail = 0
    for row in users:
        uid = row["user_id"]
        try:
            await bot.copy_message(uid, data["chat_id"], data["msg_id"])
            ok += 1
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after)
            try:
                await bot.copy_message(uid, data["chat_id"], data["msg_id"])
                ok += 1
            except Exception:
                fail += 1
        except TelegramForbiddenError:
            mark(uid, "blocked")
            fail += 1
        except Exception:
            fail += 1
        await asyncio.sleep(0.05)
    await call.message.answer(
        f"✅ Рассылка завершена.\nДоставлено: <b>{ok}</b>\nНе доставлено: <b>{fail}</b>",
        parse_mode=ParseMode.HTML, reply_markup=back_kb())

# --- Экспорт ---
@admin.callback_query(F.data == "adm:export")
async def adm_export(call: CallbackQuery):
    await call.answer()
    rows = run("SELECT * FROM users ORDER BY joined_at")
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["user_id", "username", "first_name", "joined_at",
                "opened", "done", "blocked"])
    for r in rows:
        w.writerow([r["user_id"], r["username"], r["first_name"],
                    time.strftime("%Y-%m-%d %H:%M", time.localtime(r["joined_at"])),
                    r["opened"], r["done"], r["blocked"]])
    await call.message.answer_document(
        BufferedInputFile(buf.getvalue().encode("utf-8-sig"), "users.csv"),
        caption=f"Всего: {len(rows)}")

# --- Простые настройки ---
@admin.callback_query(F.data == "adm:set")
async def adm_set(call: CallbackQuery, state: FSMContext):
    await call.answer()
    await state.clear()
    text = "⚙️ <b>Настройки</b>\n\n" + "\n".join(
        f"{LABELS[k]}: <code>{html.escape(get_s(k))}</code>" for k in LABELS)
    kb = [[InlineKeyboardButton(text=f"✏️ {LABELS[k]}",
                                callback_data=f"adm:edit:{k}")] for k in LABELS]
    on = get_s("check_sub") == "1"
    kb.append([InlineKeyboardButton(
        text="🔐 Проверка подписки: " + ("ВКЛ ✅" if on else "ВЫКЛ"),
        callback_data="adm:togglesub")])
    kb.append([InlineKeyboardButton(text="⬅️ В меню", callback_data="adm:menu")])
    text += ("\n\n🔐 Для проверки подписки бот должен быть админом в обоих "
             "каналах, а в полях «ID канала» укажи @юзернейм или -100…")
    await show(call, text, InlineKeyboardMarkup(inline_keyboard=kb))

@admin.callback_query(F.data == "adm:togglesub")
async def adm_togglesub(call: CallbackQuery, state: FSMContext):
    set_s("check_sub", "0" if get_s("check_sub") == "1" else "1")
    await adm_set(call, state)

@admin.callback_query(F.data.startswith("adm:edit:"))
async def adm_edit(call: CallbackQuery, state: FSMContext):
    await call.answer()
    key = call.data.split(":")[2]
    await state.set_state(SetS.value)
    await state.update_data(key=key)
    await show(call,
        f"✏️ <b>{LABELS[key]}</b>\nСейчас: <code>{html.escape(get_s(key))}</code>\n\n"
        "Пришли новое значение.\n/cancel — отмена")

@admin.message(StateFilter(SetS.value), F.text)
async def adm_save(message: Message, state: FSMContext):
    data = await state.get_data()
    set_s(data["key"], message.text.strip())
    await state.clear()
    await message.answer(
        f"✅ Сохранено: <b>{LABELS[data['key']]}</b>",
        parse_mode=ParseMode.HTML, reply_markup=menu_kb())

# --- Тексты ---
@admin.callback_query(F.data == "adm:texts")
async def adm_texts(call: CallbackQuery, state: FSMContext):
    await call.answer()
    await state.clear()
    kb = [[InlineKeyboardButton(text=f"✏️ {TEXTS[k][0]}",
                                callback_data=f"adm:txt:{k}")] for k in TEXTS]
    kb.append([InlineKeyboardButton(text="⬅️ В меню", callback_data="adm:menu")])
    await show(call,
        "✏️ <b>Тексты бота</b>\nВыбери, что изменить:",
        InlineKeyboardMarkup(inline_keyboard=kb))

@admin.callback_query(F.data.startswith("adm:txt:"))
async def adm_txt(call: CallbackQuery, state: FSMContext):
    await call.answer()
    key = call.data.split(":")[2]
    await state.set_state(TxtS.value)
    await state.update_data(key=key)
    is_btn = key.startswith("btn_")
    hint = ("Надпись на кнопке — простой текст. Значок меняется в разделе "
            "«Премиум-значки»." if is_btn else
            "Можно жирный/курсив и премиум-эмодзи прямо в тексте.")
    # показываем, как выглядит сейчас
    await call.message.answer(f"Сейчас:\n\n{render(key)}",
                              parse_mode=None if is_btn else ParseMode.HTML)
    await call.message.answer(
        f"✏️ <b>{TEXTS[key][0]}</b>\n\nПришли новый текст.\n{html.escape(hint)}\n\n"
        "/cancel — отмена",
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="↩️ Вернуть по умолчанию",
                                 callback_data=f"adm:txtreset:{key}")
        ]]))

@admin.callback_query(F.data.startswith("adm:txtreset:"))
async def adm_txt_reset(call: CallbackQuery, state: FSMContext):
    await call.answer("Сброшено")
    key = call.data.split(":")[2]
    reset_s(key)
    await state.clear()
    await call.message.answer(
        f"↩️ Вернул по умолчанию: <b>{TEXTS[key][0]}</b>",
        parse_mode=ParseMode.HTML, reply_markup=menu_kb())

@admin.message(StateFilter(TxtS.value), F.text)
async def adm_txt_save(message: Message, state: FSMContext):
    key = (await state.get_data())["key"]
    is_btn = key.startswith("btn_")
    new = message.text.strip() if is_btn else message.html_text
    set_s(key, new)
    await state.clear()
    await message.answer("✅ Сохранено. Так это выглядит:")
    try:
        await message.answer(render(key),
                             parse_mode=None if is_btn else ParseMode.HTML)
    except TelegramBadRequest:
        pass
    await message.answer("🛠 <b>Админ-панель</b>",
                         parse_mode=ParseMode.HTML, reply_markup=menu_kb())

# --- Премиум-значки ---
@admin.callback_query(F.data == "adm:icons")
async def adm_icons(call: CallbackQuery, state: FSMContext):
    await call.answer()
    await state.clear()
    kb = [[InlineKeyboardButton(
        text=f"{'✅' if get_s(k) else '▫️'} {ICONS[k]}",
        callback_data=f"adm:ico:{k}")] for k in ICONS]
    kb.append([InlineKeyboardButton(text="⬅️ В меню", callback_data="adm:menu")])
    await show(call,
        "💎 <b>Премиум-значки</b>\n✅ — значок задан, ▫️ — обычный.\n"
        "Выбери место:", InlineKeyboardMarkup(inline_keyboard=kb))

@admin.callback_query(F.data.startswith("adm:ico:"))
async def adm_ico(call: CallbackQuery, state: FSMContext):
    await call.answer()
    key = call.data.split(":")[2]
    await state.set_state(IcoS.value)
    await state.update_data(key=key)
    await call.message.answer(
        f"💎 <b>{ICONS[key]}</b>\n\n"
        "Пришли одно премиум-эмодзи (нужен Telegram Premium).\n"
        "/cancel — отмена",
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="🗑 Убрать значок",
                                 callback_data=f"adm:icoclear:{key}")
        ]]))

@admin.callback_query(F.data.startswith("adm:icoclear:"))
async def adm_ico_clear(call: CallbackQuery, state: FSMContext):
    await call.answer("Убрано")
    key = call.data.split(":")[2]
    set_s(key, "")
    await state.clear()
    await call.message.answer(
        f"🗑 Значок убран: <b>{ICONS[key]}</b>",
        parse_mode=ParseMode.HTML, reply_markup=menu_kb())

@admin.message(StateFilter(IcoS.value), F.text)
async def adm_ico_save(message: Message, state: FSMContext):
    ids = [e.custom_emoji_id for e in (message.entities or [])
           if e.type == "custom_emoji"]
    if not ids:
        await message.answer(
            "Не вижу премиум-эмодзи. Пришли его ещё раз или /cancel.")
        return
    key = (await state.get_data())["key"]
    set_s(key, ids[0])
    await state.clear()
    await message.answer(
        f"✅ Значок сохранён: <b>{ICONS[key]}</b>",
        parse_mode=ParseMode.HTML, reply_markup=menu_kb())

# ======================================================

async def main():
    init_db()
    dp.include_router(admin)
    try:
        me = await bot.get_me()
    except Exception as e:
        raise SystemExit(f"Не удалось подключиться к Telegram (проверь BOT_TOKEN): {e}")
    print(f"Бот @{me.username} запущен. Админы: {sorted(ADMIN_IDS)}")
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
