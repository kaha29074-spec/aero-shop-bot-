import asyncio
import logging
import os
import html
import aiosqlite

from dotenv import load_dotenv
from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import Message, CallbackQuery, ReplyKeyboardMarkup, KeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder

load_dotenv()
TOKEN = os.getenv("BOT_TOKEN")
ADMIN_ID = int(os.getenv("ADMIN_ID", "8507313456"))
DB_PATH = os.getenv("DB_PATH", "aero_shop.db")
SITE_URL = os.getenv("SITE_URL", "").strip()

import database as db
# database.py captures DB_PATH on import; keep both modules on the same file.
db.DB_PATH = DB_PATH

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("aero_shop")

if not TOKEN:
    raise RuntimeError("Не найден BOT_TOKEN в Variables Railway.")

bot = Bot(token=TOKEN)
dp = Dispatcher(storage=MemoryStorage())
CART = {}

DEFAULT_CATEGORIES = [
    ("AI & Нейросети", "✦"), ("Премиум-подписки", "◆"),
    ("Игровые товары", "◈"), ("Аккаунты", "◇"),
    ("Подарочные карты", "▣"), ("Другое", "•"),
]


class AddProduct(StatesGroup):
    name = State()
    description = State()
    price = State()
    category = State()
    photo = State()
    quantity = State()
    mode = State()
    inventory_entries = State()


class InventoryAdd(StatesGroup):
    quantity = State()
    mode = State()
    entries = State()


class AddCategory(StatesGroup):
    name = State()
    icon = State()
    photo = State()


class CategoryPhoto(StatesGroup):
    photo = State()


class ShopBanner(StatesGroup):
    media = State()


class PaymentSettings(StatesGroup):
    details = State()


class ContentSettings(StatesGroup):
    text = State()


class TopUp(StatesGroup):
    amount = State()
    proof = State()


def is_admin(user_id: int) -> bool:
    return user_id == ADMIN_ID


def money(value):
    return f"{int(value):,}".replace(",", " ") + " ₽"


CONTENT_DEFAULTS = {
    "welcome": "A E R O   S H O P\n\nПодписки и цифровые товары\nПремиальный выбор в одном месте.\n\nВыберите нужный раздел:",
    "rules": "ПРАВИЛА AERO SHOP\n\n1. Проверяйте товар и цену перед оплатой.\n2. Заказ передаётся в работу после проверки оплаты.\n3. Не передавайте посторонним коды доступа и платёжные данные.\n4. По вопросам заказа обращайтесь в поддержку.",
    "faq": "FAQ\n\nКак купить? Выберите товар в каталоге и добавьте его в корзину.\n\nКак оплатить? Можно оплатить переводом или с баланса.\n\nКогда подтвердят оплату? После проверки оплаты администратором.",
    "support": "ПОДДЕРЖКА AERO SHOP\n\nПо вопросам заказов напишите администратору.",
    "about": "AERO SHOP\n\nМагазин цифровых товаров и подписок. Каталог, заказы, баланс и ручная проверка оплаты.",
    "site_prize": "🎁 Перейти на сайт: {url}",
}

async def content_text(key):
    value = await db.get_setting("content_" + key, "")
    return value or CONTENT_DEFAULTS.get(key, "")


async def extra_db(sql, params=(), fetch=False, many=False):
    async with aiosqlite.connect(DB_PATH) as conn:
        conn.row_factory = aiosqlite.Row
        cur = await conn.execute(sql, params)
        rows = await cur.fetchall() if many else ([await cur.fetchone()] if fetch else None)
        await conn.commit()
        if many:
            return [dict(x) for x in rows]
        if fetch:
            return dict(rows[0]) if rows[0] else None
        return cur.lastrowid


async def approve_topup_atomic(topup_id):
    """Однократно меняет статус заявки и зачисляет деньги в одной транзакции."""
    async with aiosqlite.connect(DB_PATH) as conn:
        await conn.execute("BEGIN IMMEDIATE")
        cur = await conn.execute(
            "SELECT user_id, amount, status FROM shop_topups WHERE id=?",
            (topup_id,),
        )
        req = await cur.fetchone()
        if not req or req[2] != "pending":
            await conn.rollback()
            return None
        await conn.execute(
            "UPDATE shop_topups SET status='approved' WHERE id=? AND status='pending'",
            (topup_id,),
        )
        await conn.execute(
            "INSERT OR IGNORE INTO shop_users(user_id, balance) VALUES(?, 0)",
            (req[0],),
        )
        await conn.execute(
            "UPDATE shop_users SET balance=balance+? WHERE user_id=?",
            (req[1], req[0]),
        )
        await conn.commit()
        return {"user_id": req[0], "amount": req[1]}


async def init_extra():
    async with aiosqlite.connect(DB_PATH) as conn:
        await conn.executescript("""
        CREATE TABLE IF NOT EXISTS shop_users (
            user_id INTEGER PRIMARY KEY,
            full_name TEXT NOT NULL DEFAULT '',
            username TEXT NOT NULL DEFAULT '',
            notify INTEGER NOT NULL DEFAULT 1,
            balance INTEGER NOT NULL DEFAULT 0,
            joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS shop_new_user_notified (
            user_id INTEGER PRIMARY KEY,
            notified_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS shop_topups (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            amount INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            proof TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS shop_stock (
            product_id INTEGER PRIMARY KEY,
            available INTEGER NOT NULL DEFAULT 1
        );
        CREATE TABLE IF NOT EXISTS shop_inventory_mode (
            product_id INTEGER PRIMARY KEY,
            enabled INTEGER NOT NULL DEFAULT 1,
            delivery_mode TEXT NOT NULL DEFAULT 'auto'
        );
        CREATE TABLE IF NOT EXISTS shop_manual_stock (
            product_id INTEGER PRIMARY KEY,
            quantity INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS shop_inventory (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            product_id INTEGER NOT NULL,
            payload TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'available',
            order_id INTEGER UNIQUE,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            sold_at TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS idx_shop_inventory_available
            ON shop_inventory(product_id, status, id);
        CREATE TABLE IF NOT EXISTS shop_deliveries (
            order_id INTEGER PRIMARY KEY,
            product_id INTEGER NOT NULL,
            inventory_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            payload TEXT NOT NULL,
            sent INTEGER NOT NULL DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        """)
        try:
            await conn.execute("ALTER TABLE shop_inventory_mode ADD COLUMN delivery_mode TEXT NOT NULL DEFAULT 'auto'")
        except Exception:
            pass
        await conn.commit()


async def register_user(user):
    await extra_db("""
        INSERT INTO shop_users(user_id, full_name, username)
        VALUES(?,?,?)
        ON CONFLICT(user_id) DO UPDATE SET
        full_name=excluded.full_name, username=excluded.username
    """, (user.id, user.full_name or "", user.username or ""))
    if not is_admin(user.id):
        # Atomic deduplication: simultaneous /start updates can no longer notify twice.
        async with aiosqlite.connect(DB_PATH) as conn:
            cur = await conn.execute(
                "INSERT OR IGNORE INTO shop_new_user_notified(user_id) VALUES(?)",
                (user.id,),
            )
            await conn.commit()
            inserted = cur.rowcount == 1
        if inserted:
            username = f"@{user.username}" if user.username else "не указан"
            try:
                await bot.send_message(
                    ADMIN_ID,
                    "НОВЫЙ ПОЛЬЗОВАТЕЛЬ AERO SHOP\n\n"
                    f"Имя: {user.full_name}\nUsername: {username}\nID: {user.id}"
                )
            except Exception:
                logger.exception("Не удалось отправить уведомление о новом пользователе")


async def inventory_managed(product_id):
    row = await extra_db(
        "SELECT enabled FROM shop_inventory_mode WHERE product_id=?",
        (product_id,), fetch=True
    )
    return bool(row and row["enabled"])


async def product_delivery_mode(product_id):
    row = await extra_db("SELECT delivery_mode FROM shop_inventory_mode WHERE product_id=?", (product_id,), fetch=True)
    return (row["delivery_mode"] if row else "legacy")


async def inventory_count(product_id):
    row = await extra_db(
        "SELECT COUNT(*) AS n FROM shop_inventory WHERE product_id=? AND status='available'",
        (product_id,), fetch=True
    )
    return int(row["n"] if row else 0)


async def product_stock_count(product_id):
    """Returns managed stock for either manual or automatic fulfilment."""
    if not await inventory_managed(product_id):
        return None
    if await product_delivery_mode(product_id) == "manual":
        row = await extra_db(
            "SELECT quantity FROM shop_manual_stock WHERE product_id=?",
            (product_id,), fetch=True
        )
        return max(0, int(row["quantity"])) if row else 0
    return await inventory_count(product_id)


async def product_available(product_id):
    managed_count = await product_stock_count(product_id)
    if managed_count is not None:
        return managed_count > 0
    row = await extra_db("SELECT available FROM shop_stock WHERE product_id=?", (product_id,), fetch=True)
    if row is None:
        await extra_db("INSERT OR IGNORE INTO shop_stock(product_id, available) VALUES(?,1)", (product_id,))
        return True
    return bool(row["available"])


async def consume_manual_stock(product_id, quantity=1):
    async with aiosqlite.connect(DB_PATH) as conn:
        await conn.execute("BEGIN IMMEDIATE")
        cur = await conn.execute("UPDATE shop_manual_stock SET quantity=quantity-? WHERE product_id=? AND quantity>=?", (quantity, product_id, quantity))
        await conn.commit()
        return cur.rowcount == 1


async def add_inventory_lines(product_id, lines):
    clean = [line.strip() for line in lines if line.strip()]
    async with aiosqlite.connect(DB_PATH) as conn:
        await conn.execute("BEGIN IMMEDIATE")
        await conn.execute(
            "INSERT INTO shop_inventory_mode(product_id, enabled, delivery_mode) VALUES(?,1,'auto') "
            "ON CONFLICT(product_id) DO UPDATE SET enabled=1, delivery_mode='auto'",
            (product_id,)
        )
        await conn.executemany(
            "INSERT INTO shop_inventory(product_id, payload) VALUES(?,?)",
            [(product_id, item) for item in clean]
        )
        await conn.commit()
    return len(clean)


async def deliver_paid_order(order):
    """Claims exactly one inventory row per order and sends it only to that buyer."""
    product_id = order.get("product_id")
    if not product_id or not await inventory_managed(product_id):
        return None
    if await product_delivery_mode(product_id) == "manual":
        return None  # admin fulfils these orders manually; stock is counted separately

    async with aiosqlite.connect(DB_PATH) as conn:
        conn.row_factory = aiosqlite.Row
        await conn.execute("BEGIN IMMEDIATE")
        existing = await conn.execute(
            "SELECT payload, user_id, sent FROM shop_deliveries WHERE order_id=?",
            (order["id"],)
        )
        delivery = await existing.fetchone()
        if delivery is None:
            cur = await conn.execute(
                "SELECT id, payload FROM shop_inventory "
                "WHERE product_id=? AND status='available' ORDER BY id LIMIT 1",
                (product_id,)
            )
            item = await cur.fetchone()
            if item is None:
                await conn.rollback()
                return False
            await conn.execute(
                "UPDATE shop_inventory SET status='sold', order_id=?, sold_at=CURRENT_TIMESTAMP "
                "WHERE id=? AND status='available'",
                (order["id"], item["id"])
            )
            await conn.execute(
                "INSERT INTO shop_deliveries(order_id, product_id, inventory_id, user_id, payload) "
                "VALUES(?,?,?,?,?)",
                (order["id"], product_id, item["id"], order["user_id"], item["payload"])
            )
            payload = item["payload"]
            sent = 0
        else:
            payload = delivery["payload"]
            sent = int(delivery["sent"])
        await conn.commit()

    if sent:
        return True
    await bot.send_message(
        order["user_id"],
        f"ВАШ ТОВАР AERO SHOP\nЗаказ №{order['id']} • {html.escape(str(order['name']))}\n\n"
        f"Данные для получения:\n<code>{html.escape(str(payload))}</code>",
        parse_mode="HTML"
    )
    await extra_db("UPDATE shop_deliveries SET sent=1 WHERE order_id=?", (order["id"],))
    return True


async def retry_pending_deliveries(product_id):
    rows = await extra_db(
        "SELECT orders.id, orders.user_id, orders.product_id, products.name "
        "FROM orders JOIN products ON products.id=orders.product_id "
        "LEFT JOIN shop_deliveries d ON d.order_id=orders.id "
        "JOIN shop_inventory_mode m ON m.product_id=orders.product_id AND m.delivery_mode='auto' "
        "WHERE orders.product_id=? AND orders.status IN ('Оплачен', 'Оплачен — ожидает выдачи') "
        "AND (d.order_id IS NULL OR d.sent=0) ORDER BY orders.id",
        (product_id,), many=True
    )
    for order in rows:
        try:
            result = await deliver_paid_order(order)
            if result is True:
                await db.update_order(order["id"], "Оплачен")
            elif result is False:
                break
        except Exception:
            logger.exception("Не удалось выдать товар по заказу %s", order["id"])


async def notify_stock(product):
    users = await extra_db("SELECT user_id FROM shop_users WHERE notify=1", many=True)
    for user in users:
        try:
            await bot.send_message(
                user["user_id"],
                f"ТОВАР СНОВА В НАЛИЧИИ\n\n{product['name']}\nЦена: {money(product['price'])}\nОткройте каталог AERO SHOP."
            )
        except Exception:
            logger.info("Не удалось уведомить пользователя %s", user["user_id"])


async def notify_new_product(product):
    users = await extra_db("SELECT user_id FROM shop_users WHERE notify=1", many=True)
    for user in users:
        try:
            await bot.send_message(
                user["user_id"],
                f"НОВИНКА В AERO SHOP\n\n{product['name']}\n{product['description']}\nЦена: {money(product['price'])}"
            )
        except Exception:
            logger.info("Не удалось уведомить пользователя %s", user["user_id"])


def home_keyboard(user_id):
    # Постоянная клавиатура в точности по расположению с референса.
    rows = [
        [KeyboardButton(text="🛒 Каталог")],
        [KeyboardButton(text="💸 Мои покупки"), KeyboardButton(text="➕ Пополнить баланс")],
        [KeyboardButton(text="💼 Профиль"), KeyboardButton(text="💰 Мой баланс")],
        [KeyboardButton(text="🎁 Приз за покупку на сайте")],
        [KeyboardButton(text="🛡️ Поддержка"), KeyboardButton(text="ℹ️ Правила")],
    ]
    return ReplyKeyboardMarkup(
        keyboard=rows,
        resize_keyboard=True,
        is_persistent=True,
        input_field_placeholder="Выберите раздел магазина",
    )


def back_keyboard(destination="home"):
    kb = InlineKeyboardBuilder()
    kb.button(text="Назад", callback_data=destination)
    return kb.as_markup()


def admin_keyboard():
    kb = InlineKeyboardBuilder()
    items = [
        ("Добавить товар", "admin_add"), ("Товары и наличие", "admin_products"),
        ("База выдачи", "admin_inventory"),
        ("Категории", "admin_categories"), ("Фото категорий", "admin_category_photos"),
        ("Баннер магазина", "admin_banner"), ("Все заказы", "admin_orders"),
        ("Заявки на пополнение", "admin_topups"), ("Настройки оплаты", "admin_payment"),
        ("Тексты / Правила / FAQ", "admin_content"),
        ("Статистика", "admin_stats"), ("Главное меню", "home")
    ]
    for label, data in items:
        kb.button(text=label, callback_data=data)
    kb.adjust(1)
    return kb.as_markup()


async def edit_msg(callback, text, markup=None):
    msg = callback.message
    if msg.photo or msg.animation:
        await msg.edit_caption(caption=text, reply_markup=markup)
    else:
        await msg.edit_text(text, reply_markup=markup)


async def seed_categories():
    categories = await db.get_categories()
    names = {x["name"] for x in categories}
    for name, icon in DEFAULT_CATEGORIES:
        if name not in names:
            try:
                await db.add_category(name, icon)
            except Exception:
                logger.exception("Не удалось добавить категорию %s", name)


async def show_home_message(message):
    caption = await content_text("welcome")
    banner = await db.get_setting("shop_banner", "")
    markup = home_keyboard(message.from_user.id)
    if banner.startswith("animation:"):
        await message.answer_animation(banner.split(":", 1)[1], caption=caption, reply_markup=markup)
    elif banner.startswith("photo:"):
        await message.answer_photo(banner.split(":", 1)[1], caption=caption, reply_markup=markup)
    else:
        await message.answer(caption, reply_markup=markup)


async def show_home_callback(callback):
    caption = await content_text("welcome")
    banner = await db.get_setting("shop_banner", "")
    markup = home_keyboard(callback.from_user.id)
    if banner.startswith("animation:"):
        await callback.message.answer_animation(banner.split(":", 1)[1], caption=caption, reply_markup=markup)
    elif banner.startswith("photo:"):
        await callback.message.answer_photo(banner.split(":", 1)[1], caption=caption, reply_markup=markup)
    else:
        await callback.message.answer(caption, reply_markup=markup)
    await callback.answer()


@dp.message(CommandStart())
async def start(message: Message, state: FSMContext):
    await state.clear()
    await register_user(message.from_user)
    await show_home_message(message)


@dp.callback_query(F.data == "home")
async def home(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await show_home_callback(callback)


@dp.message(F.text == "🛒 Каталог")
async def home_catalog_button(message: Message):
    cats = await db.get_categories()
    kb = InlineKeyboardBuilder()
    for cat in cats:
        kb.button(text=f"{cat['icon']} {cat['name']}", callback_data=f"category:{cat['id']}")
    kb.adjust(1)
    await message.answer("КАТАЛОГ AERO SHOP\n\nВыберите категорию:", reply_markup=kb.as_markup())


@dp.message(F.text == "💸 Мои покупки")
async def home_orders_button(message: Message):
    rows = await db.get_user_orders(message.from_user.id)
    text = "МОИ ПОКУПКИ\n\n" if rows else "У вас пока нет покупок."
    for order in rows:
        text += f"№{order['id']} • {order['name']}\n{money(order['price'])} • {order['status']}\n\n"
    await message.answer(text)


@dp.message(F.text == "➕ Пополнить баланс")
async def home_topup_button(message: Message, state: FSMContext):
    await register_user(message.from_user)
    await state.clear()
    await state.set_state(TopUp.amount)
    await message.answer("Введите сумму пополнения в рублях (от 50 до 100 000):")


@dp.message(F.text == "💼 Профиль")
async def home_profile_button(message: Message):
    user = message.from_user
    row = await extra_db("SELECT balance FROM shop_users WHERE user_id=?", (user.id,), fetch=True)
    balance = row["balance"] if row else 0
    username = f"@{user.username}" if user.username else "не указан"
    await message.answer(
        f"ПРОФИЛЬ\n\nИмя: {html.escape(user.full_name or '')}\n"
        f"Username: {html.escape(username)}\nID: {user.id}\nБаланс: {money(balance)}"
    )


@dp.message(F.text == "💰 Мой баланс")
async def home_wallet_button(message: Message):
    row = await extra_db("SELECT balance FROM shop_users WHERE user_id=?", (message.from_user.id,), fetch=True)
    balance = row["balance"] if row else 0
    await message.answer(f"МОЙ БАЛАНС\n\nДоступно: {money(balance)}")


@dp.message(F.text == "🎁 Приз за покупку на сайте")
async def home_site_prize_button(message: Message):
    url = (await db.get_setting("site_url", SITE_URL) or "").strip()
    if url:
        text = (await content_text("site_prize")).replace("{url}", html.escape(url))
        await message.answer(text, parse_mode="HTML")
    else:
        await message.answer("Ссылка на сайт пока не настроена. Её можно добавить в админ-панели.")


@dp.message(F.text == "🛡️ Поддержка")
async def home_support_button(message: Message):
    await message.answer(await content_text("support"))


@dp.message(F.text == "ℹ️ Правила")
async def home_rules_button(message: Message):
    await message.answer(await content_text("rules"))


@dp.callback_query(F.data == "catalog")
async def catalog(callback: CallbackQuery):
    cats = await db.get_categories()
    kb = InlineKeyboardBuilder()
    for cat in cats:
        kb.button(text=f"{cat['icon']} {cat['name']}", callback_data=f"category:{cat['id']}")
    kb.button(text="Главное меню", callback_data="home")
    kb.adjust(1)
    await edit_msg(callback, "КАТАЛОГ AERO SHOP\n\nВыберите категорию:", kb.as_markup())
    await callback.answer()


@dp.callback_query(F.data.startswith("category:"))
async def category_products(callback: CallbackQuery):
    try:
        cat_id = int(callback.data.split(":", 1)[1])
    except ValueError:
        await callback.answer("Некорректная категория", show_alert=True)
        return
    cats = await db.get_categories()
    cat = next((x for x in cats if x["id"] == cat_id), None)
    if not cat:
        await callback.answer("Категория не найдена", show_alert=True)
        return
    products = [p for p in await db.get_products() if p["category"] == cat["name"]]
    kb = InlineKeyboardBuilder()
    for p in products:
        available = await product_available(p["id"])
        managed = await inventory_managed(p["id"])
        if managed and await product_delivery_mode(p["id"]) == "manual":
            stockrow = await extra_db("SELECT quantity FROM shop_manual_stock WHERE product_id=?", (p["id"],), fetch=True)
            count = int(stockrow["quantity"] if stockrow else 0)
        else:
            count = await inventory_count(p["id"]) if managed else None
        suffix = f" • {count} шт." if managed and available else ""
        label = f"{p['name']} — {money(p['price'])}{suffix}" if available else f"{p['name']} — нет в наличии"
        kb.button(text=label[:60], callback_data=f"product:{p['id']}")
    kb.button(text="Назад к категориям", callback_data="catalog")
    kb.adjust(1)
    caption = f"{cat['name'].upper()}\n\n" + ("Выберите товар:" if products else "Пока нет товаров.")
    if cat.get("photo"):
        await callback.message.answer_photo(cat["photo"], caption=caption, reply_markup=kb.as_markup())
    else:
        await edit_msg(callback, caption, kb.as_markup())
    await callback.answer()


@dp.callback_query(F.data.startswith("product:"))
async def product_detail(callback: CallbackQuery):
    try:
        product_id = int(callback.data.split(":", 1)[1])
    except ValueError:
        await callback.answer("Некорректный товар", show_alert=True)
        return
    product = await db.get_product(product_id)
    if not product:
        await callback.answer("Товар не найден", show_alert=True)
        return
    available = await product_available(product_id)
    managed = await inventory_managed(product_id)
    if managed and await product_delivery_mode(product_id) == "manual":
        stockrow = await extra_db("SELECT quantity FROM shop_manual_stock WHERE product_id=?", (product_id,), fetch=True)
        remaining = int(stockrow["quantity"] if stockrow else 0)
    else:
        remaining = await inventory_count(product_id) if managed else None
    kb = InlineKeyboardBuilder()
    if available:
        kb.button(text="⚡ Купить сейчас", callback_data=f"buy_now:{product_id}")
        kb.button(text="🛒 Добавить в корзину", callback_data=f"addcart:{product_id}")
    else:
        kb.button(text="Нет в наличии", callback_data="noop")
    kb.button(text="В каталог", callback_data="catalog")
    kb.adjust(1)
    text = f"{product['name']}\n\n{product['description']}\n\nЦена: {money(product['price'])}"
    if managed:
        text += f"\nВ наличии: {remaining} шт."
    if not available:
        text += "\n\nСейчас товара нет в наличии. Можно включить уведомления о поступлении."
    if product.get("photo"):
        await callback.message.answer_photo(product["photo"], caption=text, reply_markup=kb.as_markup())
    else:
        await callback.message.answer(text, reply_markup=kb.as_markup())
    await callback.answer()


@dp.callback_query(F.data == "noop")
async def noop(callback: CallbackQuery):
    await callback.answer("Товар пока отсутствует.", show_alert=True)


async def cart_stock_valid(user_id):
    items = CART.get(user_id, [])
    for pid in set(items):
        product = await db.get_product(pid)
        if not product or not await product_available(pid):
            return False
        if await inventory_managed(pid):
            if await product_delivery_mode(pid) == "manual":
                stockrow = await extra_db("SELECT quantity FROM shop_manual_stock WHERE product_id=?", (pid,), fetch=True)
                available_count = int(stockrow["quantity"] if stockrow else 0)
            else:
                available_count = await inventory_count(pid)
            if items.count(pid) > available_count:
                return False
    return bool(items)


@dp.callback_query(F.data.startswith("addcart:"))
async def add_to_cart(callback: CallbackQuery):
    try:
        pid = int(callback.data.split(":", 1)[1])
    except ValueError:
        await callback.answer("Некорректный товар", show_alert=True)
        return
    product = await db.get_product(pid)
    if not product or not await product_available(pid):
        await callback.answer("Товар сейчас недоступен.", show_alert=True)
        return
    managed_count = await product_stock_count(pid)
    if managed_count is not None:
        in_cart = CART.get(callback.from_user.id, []).count(pid)
        if in_cart >= managed_count:
            await callback.answer("В корзине уже максимальное доступное количество.", show_alert=True)
            return
    CART.setdefault(callback.from_user.id, []).append(pid)
    kb = InlineKeyboardBuilder()
    kb.button(text="🛒 Открыть корзину", callback_data="cart")
    kb.button(text="Продолжить покупки", callback_data="catalog")
    kb.adjust(1)
    await callback.message.answer(
        f"Добавлено в корзину: {html.escape(product['name'])}\n\n"
        "Теперь можно перейти к оформлению или продолжить покупки.",
        reply_markup=kb.as_markup(),
        parse_mode="HTML",
    )
    await callback.answer("Добавлено в корзину")


@dp.callback_query(F.data.startswith("buy_now:"))
async def buy_now(callback: CallbackQuery):
    try:
        pid = int(callback.data.split(":", 1)[1])
    except ValueError:
        await callback.answer("Некорректный товар", show_alert=True)
        return
    product = await db.get_product(pid)
    if not product or not await product_available(pid):
        await callback.answer("Товар сейчас недоступен.", show_alert=True)
        return
    # Покупка сразу использует тот же проверенный механизм оформления,
    # но не требует предварительно добавлять товар в корзину.
    CART[callback.from_user.id] = [pid]
    wallet = await extra_db(
        "SELECT balance FROM shop_users WHERE user_id=?",
        (callback.from_user.id,), fetch=True
    )
    balance = wallet["balance"] if wallet else 0
    kb = InlineKeyboardBuilder()
    if balance >= product["price"]:
        kb.button(text="Оплатить с баланса", callback_data="pay_wallet")
    kb.button(text="Оплата переводом", callback_data="pay_manual")
    kb.button(text="Назад к товару", callback_data=f"product:{pid}")
    kb.adjust(1)
    await callback.message.answer(
        f"БЫСТРАЯ ПОКУПКА\n\n{html.escape(product['name'])}\n"
        f"Сумма: {money(product['price'])}\nБаланс: {money(balance)}\n\n"
        "Выберите способ оплаты:",
        reply_markup=kb.as_markup(), parse_mode="HTML"
    )
    await callback.answer()


@dp.callback_query(F.data == "cart")
async def cart(callback: CallbackQuery):
    items = CART.get(callback.from_user.id, [])
    products = []
    for pid in items:
        p = await db.get_product(pid)
        if p and await product_available(pid):
            products.append(p)
    CART[callback.from_user.id] = [p["id"] for p in products]
    if not products:
        await edit_msg(callback, "Корзина пока пуста.", back_keyboard())
        await callback.answer()
        return
    total = sum(p["price"] for p in products)
    text = "ВАША КОРЗИНА\n\n" + "\n".join(f"• {p['name']} — {money(p['price'])}" for p in products)
    text += f"\n\nИтого: {money(total)}"
    kb = InlineKeyboardBuilder()
    kb.button(text="Оформить заказ", callback_data="checkout")
    kb.button(text="Очистить корзину", callback_data="clearcart")
    kb.button(text="Главное меню", callback_data="home")
    kb.adjust(1)
    await edit_msg(callback, text, kb.as_markup())
    await callback.answer()


@dp.callback_query(F.data == "clearcart")
async def clear_cart(callback: CallbackQuery):
    CART[callback.from_user.id] = []
    await edit_msg(callback, "Корзина очищена.", back_keyboard())
    await callback.answer()


@dp.callback_query(F.data == "checkout")
async def checkout(callback: CallbackQuery):
    user_id = callback.from_user.id
    if not await cart_stock_valid(user_id):
        await callback.answer("Количество товара изменилось. Обновите корзину.", show_alert=True)
        return
    products = []
    for pid in CART.get(user_id, []):
        p = await db.get_product(pid)
        if p and await product_available(pid):
            products.append(p)
    if not products:
        await callback.answer("Корзина пуста или товары закончились.", show_alert=True)
        return
    total = sum(p["price"] for p in products)
    wallet = await extra_db("SELECT balance FROM shop_users WHERE user_id=?", (user_id,), fetch=True)
    balance = wallet["balance"] if wallet else 0
    kb = InlineKeyboardBuilder()
    if balance >= total:
        kb.button(text="Оплатить с баланса", callback_data="pay_wallet")
    kb.button(text="Оплата переводом", callback_data="pay_manual")
    kb.button(text="Назад в корзину", callback_data="cart")
    kb.adjust(1)
    await edit_msg(callback, f"ОФОРМЛЕНИЕ\n\nСумма: {money(total)}\nБаланс: {money(balance)}\n\nВыберите способ оплаты:", kb.as_markup())
    await callback.answer()


async def create_orders_from_cart(user_id):
    if not await cart_stock_valid(user_id):
        return [], 0
    products = []
    for pid in CART.get(user_id, []):
        p = await db.get_product(pid)
        if p and await product_available(pid):
            products.append(p)
    if not products:
        return [], 0
    order_ids = []
    for p in products:
        order_ids.append(await db.create_order(user_id, p["id"]))
    CART[user_id] = []
    return order_ids, sum(p["price"] for p in products)


@dp.callback_query(F.data == "pay_manual")
async def pay_manual(callback: CallbackQuery):
    user_id = callback.from_user.id
    if not await cart_stock_valid(user_id):
        await callback.answer("Количество товара изменилось. Вернитесь в корзину.", show_alert=True)
        return
    products = []
    for pid in CART.get(user_id, []):
        p = await db.get_product(pid)
        if p and await product_available(pid):
            products.append(p)
    if not products:
        await callback.answer("Корзина пуста.", show_alert=True)
        return
    payment = await db.get_setting("payment_details", "Реквизиты пока не настроены. Обратитесь в поддержку.")
    order_ids, total = await create_orders_from_cart(user_id)
    if not order_ids:
        await callback.answer("Остаток изменился. Обновите корзину.", show_alert=True)
        return
    kb = InlineKeyboardBuilder()
    for oid in order_ids:
        kb.button(text=f"Я оплатил заказ №{oid}", callback_data=f"paid:{oid}")
    kb.button(text="Главное меню", callback_data="home")
    kb.adjust(1)
    await edit_msg(callback, f"ЗАКАЗ СОЗДАН\n\nСумма: {money(total)}\nРеквизиты:\n{payment}\n\nПосле оплаты нажмите кнопку ниже.", kb.as_markup())
    await callback.answer("Заказ создан")


@dp.callback_query(F.data == "pay_wallet")
async def pay_wallet(callback: CallbackQuery):
    user_id = callback.from_user.id
    if not await cart_stock_valid(user_id):
        await callback.answer("Количество товара изменилось. Вернитесь в корзину.", show_alert=True)
        return
    products = []
    for pid in CART.get(user_id, []):
        p = await db.get_product(pid)
        if p and await product_available(pid):
            products.append(p)
    total = sum(p["price"] for p in products)
    wallet = await extra_db("SELECT balance FROM shop_users WHERE user_id=?", (user_id,), fetch=True)
    if not products or not wallet or wallet["balance"] < total:
        await callback.answer("Недостаточно средств или товар закончился.", show_alert=True)
        return
    await extra_db("UPDATE shop_users SET balance=balance-? WHERE user_id=?", (total, user_id))
    order_ids, _ = await create_orders_from_cart(user_id)
    if not order_ids:
        await extra_db("UPDATE shop_users SET balance=balance+? WHERE user_id=?", (total, user_id))
        await callback.answer("Остаток изменился. Деньги не списаны, обновите корзину.", show_alert=True)
        return
    for oid in order_ids:
        await db.update_order(oid, "Оплачен")
        order = await db.get_order(oid)
        if order:
            try:
                if await product_delivery_mode(order["product_id"]) == "manual":
                    ok = await consume_manual_stock(order["product_id"])
                    result = "manual" if ok else False
                    if ok:
                        await bot.send_message(ADMIN_ID, f"РУЧНАЯ ВЫДАЧА\nЗаказ №{oid}\nТовар: {order['name']}\nПокупатель: {user_id}")
                        await bot.send_message(user_id, f"Оплата заказа №{oid} прошла. Администратор скоро отправит товар.")
                else:
                    result = await deliver_paid_order(order)
                if result is False:
                    await db.update_order(oid, "Оплачен — ожидает выдачи")
                    await bot.send_message(ADMIN_ID, f"НЕТ ОСТАТКА ДЛЯ ВЫДАЧИ\nЗаказ №{oid} • {order['name']}\nПополните базу выдачи.")
                    await bot.send_message(user_id, f"Оплата заказа №{oid} прошла, но товар временно закончился. Администратор уведомлён; выдача придёт автоматически после пополнения.")
                elif result is None:
                    await bot.send_message(user_id, f"Оплата заказа №{oid} прошла успешно. Администратор обработает заказ.")
            except Exception:
                logger.exception("Ошибка автоматической выдачи заказа %s", oid)
                await bot.send_message(ADMIN_ID, f"Ошибка автоматической выдачи заказа №{oid}.")
    await bot.send_message(ADMIN_ID, f"ОПЛАТА С БАЛАНСА\nПользователь: {user_id}\nСумма: {money(total)}\nЗаказы: {', '.join(map(str, order_ids))}")
    await edit_msg(callback, f"Оплата с баланса прошла успешно.\nСписано: {money(total)}", back_keyboard())
    await callback.answer()


@dp.callback_query(F.data.startswith("paid:"))
async def paid(callback: CallbackQuery):
    try:
        oid = int(callback.data.split(":", 1)[1])
    except ValueError:
        await callback.answer("Некорректный заказ", show_alert=True)
        return
    order = await db.get_order(oid)
    if not order or order["user_id"] != callback.from_user.id:
        await callback.answer("Заказ не найден", show_alert=True)
        return
    if order["status"] != "Ожидает оплаты":
        await callback.answer("Заявка уже отправлена.", show_alert=True)
        return
    await db.update_order(oid, "Ожидает проверки оплаты")
    kb = InlineKeyboardBuilder()
    kb.button(text="Подтвердить", callback_data=f"approve:{oid}")
    kb.button(text="Отклонить", callback_data=f"reject:{oid}")
    kb.adjust(1)
    await bot.send_message(ADMIN_ID, f"ПРОВЕРКА ОПЛАТЫ\n\nЗаказ №{oid}\nПокупатель: {callback.from_user.id}\nТовар: {order['name']}\nСумма: {money(order['price'])}", reply_markup=kb.as_markup())
    await callback.message.answer("Заявка отправлена администратору.")
    await callback.answer()


@dp.callback_query(F.data.startswith("approve:"))
async def approve(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    oid = int(callback.data.split(":", 1)[1])
    order = await db.get_order(oid)
    if not order or order["status"] != "Ожидает проверки оплаты":
        await callback.answer("Заказ уже обработан.", show_alert=True)
        return
    await db.update_order(oid, "Оплачен")
    try:
        if await product_delivery_mode(order["product_id"]) == "manual":
            ok = await consume_manual_stock(order["product_id"])
            if not ok:
                await db.update_order(oid, "Оплачен — ожидает выдачи")
                await bot.send_message(ADMIN_ID, f"НЕТ ОСТАТКА\nЗаказ №{oid}. Пополните ручное наличие.")
                await bot.send_message(order["user_id"], f"Оплата заказа №{oid} подтверждена. Товар временно закончился, администратор уведомлён.")
            else:
                await bot.send_message(ADMIN_ID, f"РУЧНАЯ ВЫДАЧА\nЗаказ №{oid}\nТовар: {order['name']}\nПокупатель: {order['user_id']}\nСумма: {money(order['price'])}")
                await bot.send_message(order["user_id"], f"Оплата заказа №{oid} подтверждена. Администратор скоро отправит товар.")
            result = "manual"
        else:
            result = await deliver_paid_order(order)
        if result is False:
            await db.update_order(oid, "Оплачен — ожидает выдачи")
            await bot.send_message(
                order["user_id"],
                f"Оплата заказа №{oid} подтверждена, но товар временно закончился. "
                "Администратор уведомлён; товар придёт автоматически после пополнения базы."
            )
            await bot.send_message(ADMIN_ID, f"НЕТ ОСТАТКА ДЛЯ ВЫДАЧИ\nЗаказ №{oid} • {order['name']}\nДобавьте данные в базу выдачи.")
        elif result is None:
            await bot.send_message(order["user_id"], f"Оплата заказа №{oid} подтверждена. Администратор обработает заказ.")
    except Exception:
        logger.exception("Ошибка выдачи заказа %s", oid)
        await bot.send_message(ADMIN_ID, f"Ошибка автоматической выдачи заказа №{oid}. Проверьте базу выдачи.")
        await bot.send_message(order["user_id"], f"Оплата заказа №{oid} подтверждена. Возникла задержка с выдачей, администратор уже уведомлён.")
    await edit_msg(callback, f"Заказ №{oid} подтверждён.")
    await callback.answer()


@dp.callback_query(F.data.startswith("reject:"))
async def reject(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    oid = int(callback.data.split(":", 1)[1])
    order = await db.get_order(oid)
    if not order or order["status"] != "Ожидает проверки оплаты":
        await callback.answer("Заказ уже обработан.", show_alert=True)
        return
    await db.update_order(oid, "Оплата не подтверждена")
    await bot.send_message(order["user_id"], f"Оплата заказа №{oid} не подтверждена. Обратитесь в поддержку.")
    await edit_msg(callback, f"Заказ №{oid} отклонён.")
    await callback.answer()


@dp.callback_query(F.data == "wallet")
async def wallet(callback: CallbackQuery):
    row = await extra_db("SELECT balance FROM shop_users WHERE user_id=?", (callback.from_user.id,), fetch=True)
    balance = row["balance"] if row else 0
    kb = InlineKeyboardBuilder()
    kb.button(text="Пополнить баланс", callback_data="topup")
    kb.button(text="Главное меню", callback_data="home")
    kb.adjust(1)
    await edit_msg(callback, f"МОЙ БАЛАНС\n\nДоступно: {money(balance)}", kb.as_markup())
    await callback.answer()


@dp.callback_query(F.data == "topup")
async def topup_start(callback: CallbackQuery, state: FSMContext):
    await register_user(callback.from_user)
    await state.clear()
    await state.set_state(TopUp.amount)
    await callback.message.answer("Введите сумму пополнения в рублях (от 50 до 100 000):")
    await callback.answer()


@dp.message(TopUp.amount)
async def topup_amount(message: Message, state: FSMContext):
    try:
        amount = int((message.text or "").strip())
        if not 50 <= amount <= 100000:
            raise ValueError
    except ValueError:
        await message.answer("Введите целое число от 50 до 100 000.")
        return
    await state.update_data(amount=amount)
    await state.set_state(TopUp.proof)
    payment = await db.get_setting("payment_details", "Реквизиты пока не настроены. Обратитесь к администратору.")
    await message.answer(f"Сумма пополнения: {money(amount)}\n\nРеквизиты:\n{payment}\n\nПосле перевода отправьте скриншот чека или напишите «готово».")


@dp.message(TopUp.proof)
async def topup_proof(message: Message, state: FSMContext):
    await register_user(message.from_user)
    data = await state.get_data()
    proof = message.photo[-1].file_id if message.photo else (message.text or "")[:1000]
    if not proof:
        await message.answer("Отправьте скриншот или текстовое подтверждение.")
        return
    tid = await extra_db("INSERT INTO shop_topups(user_id, amount, proof) VALUES(?,?,?)", (message.from_user.id, data["amount"], proof))
    await state.clear()
    kb = InlineKeyboardBuilder()
    kb.button(text="Подтвердить", callback_data=f"topup_ok:{tid}")
    kb.button(text="Отклонить", callback_data=f"topup_no:{tid}")
    kb.adjust(1)
    caption = f"ЗАЯВКА НА ПОПОЛНЕНИЕ №{tid}\nПользователь: {message.from_user.id}\nСумма: {money(data['amount'])}\nПодтверждение: {proof if len(proof) < 400 else 'фото/длинный текст'}"
    if message.photo:
        await bot.send_photo(ADMIN_ID, message.photo[-1].file_id, caption=caption, reply_markup=kb.as_markup())
    else:
        await bot.send_message(ADMIN_ID, caption, reply_markup=kb.as_markup())
    await message.answer("Заявка отправлена. Баланс будет пополнен после проверки администратором.", reply_markup=home_keyboard(message.from_user.id))


@dp.callback_query(F.data.startswith("topup_ok:"))
async def topup_approve(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    tid = int(callback.data.split(":")[1])
    req = await extra_db("SELECT * FROM shop_topups WHERE id=?", (tid,), fetch=True)
    if not req or req["status"] != "pending":
        await callback.answer("Заявка уже обработана.", show_alert=True)
        return
    approved = await approve_topup_atomic(tid)
    if not approved:
        await callback.answer("Заявка уже обработана.", show_alert=True)
        return
    await bot.send_message(approved["user_id"], f"Пополнение подтверждено. На баланс зачислено {money(approved['amount'])}.")
    await edit_msg(callback, f"Заявка №{tid} подтверждена.")
    await callback.answer()


@dp.callback_query(F.data.startswith("topup_no:"))
async def topup_reject(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    tid = int(callback.data.split(":")[1])
    req = await extra_db("SELECT * FROM shop_topups WHERE id=?", (tid,), fetch=True)
    if not req or req["status"] != "pending":
        await callback.answer("Заявка уже обработана.", show_alert=True)
        return
    await extra_db("UPDATE shop_topups SET status='rejected' WHERE id=? AND status='pending'", (tid,))
    await bot.send_message(req["user_id"], f"Заявка на пополнение №{tid} отклонена. Если это ошибка, обратитесь в поддержку.")
    await edit_msg(callback, f"Заявка №{tid} отклонена.")
    await callback.answer()


@dp.callback_query(F.data == "notifications")
async def notifications(callback: CallbackQuery):
    row = await extra_db("SELECT notify FROM shop_users WHERE user_id=?", (callback.from_user.id,), fetch=True)
    enabled = bool(row["notify"]) if row else True
    kb = InlineKeyboardBuilder()
    kb.button(text="Выключить уведомления" if enabled else "Включить уведомления", callback_data="notify_toggle")
    kb.button(text="Назад", callback_data="home")
    kb.adjust(1)
    await edit_msg(callback, f"УВЕДОМЛЕНИЯ\n\nСейчас: {'включены' if enabled else 'выключены'}.\n\nУведомления касаются новинок и поступления товаров.", kb.as_markup())
    await callback.answer()


@dp.callback_query(F.data == "notify_toggle")
async def notify_toggle(callback: CallbackQuery):
    row = await extra_db("SELECT notify FROM shop_users WHERE user_id=?", (callback.from_user.id,), fetch=True)
    current = int(row["notify"]) if row else 1
    await extra_db("UPDATE shop_users SET notify=? WHERE user_id=?", (0 if current else 1, callback.from_user.id))
    await notifications(callback)


@dp.callback_query(F.data == "orders")
async def orders(callback: CallbackQuery):
    rows = await db.get_user_orders(callback.from_user.id)
    text = "МОИ ЗАКАЗЫ\n\n" if rows else "У вас пока нет заказов."
    for order in rows:
        text += f"№{order['id']} • {order['name']}\n{money(order['price'])} • {order['status']}\n\n"
    await edit_msg(callback, text, back_keyboard())
    await callback.answer()


@dp.callback_query(F.data == "support")
async def support(callback: CallbackQuery):
    await edit_msg(callback, await content_text("support"), back_keyboard())
    await callback.answer()


@dp.callback_query(F.data == "profile")
async def profile(callback: CallbackQuery):
    user = callback.from_user
    row = await extra_db("SELECT balance FROM shop_users WHERE user_id=?", (user.id,), fetch=True)
    balance = row["balance"] if row else 0
    username = f"@{user.username}" if user.username else "не указан"
    await edit_msg(callback, f"ПРОФИЛЬ\n\nИмя: {user.full_name}\nUsername: {username}\nID: {user.id}\nБаланс: {money(balance)}", back_keyboard())
    await callback.answer()


@dp.callback_query(F.data == "rules")
async def rules(callback: CallbackQuery):
    await edit_msg(callback, await content_text("rules"), back_keyboard())
    await callback.answer()


@dp.callback_query(F.data == "faq")
async def faq(callback: CallbackQuery):
    await edit_msg(callback, await content_text("faq"), back_keyboard())
    await callback.answer()


@dp.message(F.text == "/faq")
async def faq_command(message: Message):
    await message.answer(await content_text("faq"))


@dp.callback_query(F.data == "about")
async def about(callback: CallbackQuery):
    await edit_msg(callback, await content_text("about"), back_keyboard())
    await callback.answer()


@dp.message(F.text == "/admin")
async def admin_command(message: Message):
    if not is_admin(message.from_user.id):
        await message.answer("Нет доступа.")
        return
    await message.answer("AERO ADMIN\n\nПанель управления магазином:", reply_markup=admin_keyboard())


@dp.callback_query(F.data == "admin")
async def admin(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    await edit_msg(callback, "AERO ADMIN\n\nПанель управления магазином:", admin_keyboard())
    await callback.answer()


@dp.callback_query(F.data == "admin_content")
async def admin_content(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    kb = InlineKeyboardBuilder()
    for key, label in [("welcome", "Приветствие"), ("rules", "Правила"), ("faq", "FAQ"), ("support", "Поддержка"), ("about", "О магазине"), ("site_url", "Ссылка сайта"), ("site_prize", "Текст кнопки сайта")]:
        kb.button(text=label, callback_data=f"content_edit:{key}")
    kb.button(text="Назад в админку", callback_data="admin")
    kb.adjust(1)
    await edit_msg(callback, "РЕДАКТИРОВАНИЕ МАГАЗИНА\n\nВыбери раздел. Отправь новый текст следующим сообщением — он сохранится в базе и будет показываться покупателям.", kb.as_markup())
    await callback.answer()


@dp.callback_query(F.data.startswith("content_edit:"))
async def content_edit_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    key = callback.data.split(":", 1)[1]
    allowed = {"welcome", "rules", "faq", "support", "about", "site_url", "site_prize"}
    if key not in allowed:
        await callback.answer("Неизвестный раздел", show_alert=True)
        return
    current = (await db.get_setting("site_url", SITE_URL) or "") if key == "site_url" else await content_text(key)
    await state.clear()
    await state.set_state(ContentSettings.text)
    await state.update_data(content_key=key)
    await callback.message.answer(f"Текущее значение:\n\n{current[:3000]}\n\nОтправь новое значение одним сообщением. Для ссылки сайта отправь URL. Чтобы очистить ссылку, отправь —")
    await callback.answer()


@dp.message(ContentSettings.text)
async def content_edit_save(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await state.clear()
        return
    data = await state.get_data()
    key = data.get("content_key")
    value = (message.text or "").strip()
    if not key or not value:
        await message.answer("Отправь текст обычным сообщением.")
        return
    if key == "site_url":
        if value == "—":
            value = ""
        elif not value.startswith(("https://", "http://")):
            await message.answer("Ссылка должна начинаться с https:// или http://")
            return
        await db.set_setting("site_url", value)
    else:
        await db.set_setting("content_" + key, value)
    await state.clear()
    await message.answer("Изменения сохранены. Новое содержимое уже будет показываться покупателям.", reply_markup=admin_keyboard())


@dp.callback_query(F.data == "admin_add")
async def admin_add(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    await state.clear()
    await state.set_state(AddProduct.name)
    await callback.message.answer("Введите название товара:")
    await callback.answer()


@dp.message(AddProduct.name)
async def add_name(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    name = (message.text or "").strip()
    if not name:
        await message.answer("Название не может быть пустым.")
        return
    await state.update_data(name=name)
    await state.set_state(AddProduct.description)
    await message.answer("Введите описание товара:")


@dp.message(AddProduct.description)
async def add_description(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    description = (message.text or "").strip()
    if not description:
        await message.answer("Описание не может быть пустым.")
        return
    await state.update_data(description=description)
    await state.set_state(AddProduct.price)
    await message.answer("Введите цену в рублях:")


@dp.message(AddProduct.price)
async def add_price(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    try:
        price = int((message.text or "").strip())
        if price <= 0:
            raise ValueError
    except ValueError:
        await message.answer("Введите положительное целое число.")
        return
    await state.update_data(price=price)
    cats = await db.get_categories()
    kb = InlineKeyboardBuilder()
    for cat in cats:
        kb.button(text=cat["name"], callback_data=f"choosecat:{cat['id']}")
    kb.adjust(1)
    await state.set_state(AddProduct.category)
    await message.answer("Выберите категорию:", reply_markup=kb.as_markup())


@dp.callback_query(F.data.startswith("choosecat:"))
async def choose_category(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    cat_id = int(callback.data.split(":")[1])
    cats = await db.get_categories()
    cat = next((x for x in cats if x["id"] == cat_id), None)
    if not cat:
        await callback.answer("Категория не найдена", show_alert=True)
        return
    await state.update_data(category=cat["name"])
    await state.set_state(AddProduct.photo)
    await callback.message.answer("Отправьте фото товара или /skip.")
    await callback.answer()


async def save_product(message, state, photo):
    data = await state.get_data()
    await state.update_data(photo=photo)
    await state.set_state(AddProduct.quantity)
    await message.answer(
        "Сколько единиц товара добавить в наличие?\n"
        "Введите число от 0 до 100. Если пока нет данных для выдачи, введите 0."
    )


@dp.message(AddProduct.quantity)
async def add_product_quantity(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    try:
        quantity = int((message.text or "").strip())
        if not 0 <= quantity <= 100:
            raise ValueError
    except ValueError:
        await message.answer("Введите целое число от 0 до 100.")
        return
    await state.update_data(quantity=quantity)
    kb = InlineKeyboardBuilder()
    kb.button(text="📦 Только количество (выдаю вручную)", callback_data="newstockmode:manual")
    kb.button(text="🔐 Количество + данные (автовыдача)", callback_data="newstockmode:auto")
    kb.adjust(1)
    await state.set_state(AddProduct.mode)
    await message.answer("Выберите способ учёта товара:", reply_markup=kb.as_markup())


@dp.callback_query(F.data.startswith("newstockmode:"))
async def new_product_stock_mode(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    mode = callback.data.split(":", 1)[1]
    data = await state.get_data()
    if "name" not in data or "quantity" not in data:
        await callback.answer("Сценарий добавления товара устарел. Начните заново.", show_alert=True)
        return
    pid = await db.add_product(data["name"], data["description"], data["price"], data["category"], data.get("photo"))
    await extra_db(
        "INSERT INTO shop_inventory_mode(product_id, enabled, delivery_mode) VALUES(?,1,?) "
        "ON CONFLICT(product_id) DO UPDATE SET enabled=1, delivery_mode=excluded.delivery_mode",
        (pid, mode)
    )
    quantity = int(data["quantity"])
    await state.update_data(product_id=pid, quantity=quantity)
    if mode == "manual":
        await extra_db("INSERT INTO shop_manual_stock(product_id, quantity) VALUES(?,?) ON CONFLICT(product_id) DO UPDATE SET quantity=excluded.quantity", (pid, quantity))
        await state.clear()
        product = await db.get_product(pid)
        await callback.message.answer(f"Товар «{product['name']}» добавлен. В наличии: {quantity} шт.\nПосле оплаты заказ появится у администратора для ручной выдачи.", reply_markup=admin_keyboard())
        if quantity > 0:
            await notify_new_product(product)
    elif quantity == 0:
        await finish_new_product(callback.message, state)
    else:
        await state.set_state(AddProduct.inventory_entries)
        await callback.message.answer(f"Теперь отправьте одним сообщением ровно {quantity} строк — по одной записи на каждую единицу товара.\nПример: логин | пароль. Каждая запись будет автоматически отправлена покупателю после подтверждения оплаты.")
    await callback.answer()


async def finish_new_product(message, state):
    data = await state.get_data()
    product = await db.get_product(data["product_id"])
    await state.clear()
    count = await inventory_count(product["id"])
    await message.answer(
        f"Товар «{product['name']}» добавлен.\nЗаписей в базе выдачи: {count}.",
        reply_markup=admin_keyboard()
    )
    if count > 0:
        await notify_new_product(product)


@dp.message(AddProduct.inventory_entries)
async def add_product_inventory_entries(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    data = await state.get_data()
    lines = [line.strip() for line in (message.text or "").splitlines() if line.strip()]
    expected = int(data["quantity"])
    if len(lines) != expected:
        await message.answer(
            f"Получено строк: {len(lines)}, а нужно: {expected}.\n"
            "Отправьте все записи одним сообщением, по одной на строку."
        )
        return
    if any(len(line) > 3500 for line in lines):
        await message.answer("Одна из записей слишком длинная. Максимум 3500 символов на одну запись.")
        return
    await add_inventory_lines(data["product_id"], lines)
    await finish_new_product(message, state)


@dp.message(AddProduct.photo, F.photo)
async def add_photo(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    await save_product(message, state, message.photo[-1].file_id)


@dp.message(AddProduct.photo, F.text == "/skip")
async def skip_photo(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    await save_product(message, state, None)


@dp.callback_query(F.data == "admin_products")
async def admin_products(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    products = await db.get_products()
    kb = InlineKeyboardBuilder()
    for product in products:
        count = await product_stock_count(product["id"])
        status = f"{count} шт." if count is not None else "старый учёт"
        kb.button(text=f"{product['name'][:25]} • {status}", callback_data=f"stock:{product['id']}")
    kb.button(text="Назад", callback_data="admin")
    kb.adjust(1)
    await edit_msg(callback, "ТОВАРЫ И НАЛИЧИЕ\n\nВыберите товар для управления остатками и базой выдачи.", kb.as_markup())
    await callback.answer()


@dp.callback_query(F.data == "admin_inventory")
async def admin_inventory(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    products = await db.get_products()
    kb = InlineKeyboardBuilder()
    for product in products:
        count = await product_stock_count(product["id"])
        status = f"{count} в наличии" if count is not None else "учёт не настроен"
        kb.button(text=f"{product['name'][:28]} • {status}", callback_data=f"stock:{product['id']}")
    kb.button(text="Назад", callback_data="admin")
    kb.adjust(1)
    await edit_msg(callback, "БАЗА ВЫДАЧИ AERO SHOP\n\nВыберите товар, чтобы добавить новые записи и посмотреть остаток.", kb.as_markup())
    await callback.answer()


@dp.callback_query(F.data.startswith("stock:"))
async def stock_manage(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    try:
        pid = int(callback.data.split(":", 1)[1])
    except ValueError:
        await callback.answer("Некорректный товар", show_alert=True)
        return
    product = await db.get_product(pid)
    if not product:
        await callback.answer("Товар не найден.", show_alert=True)
        return
    mode = await product_delivery_mode(pid)
    count = await product_stock_count(pid)
    count_text = f"{count} шт." if count is not None else "не настроено"
    mode_text = "ручная выдача" if mode == "manual" else "автоматическая выдача" if mode == "auto" else "старый режим наличия"
    description = (
        "После оплаты администратор выдаёт товар вручную."
        if mode == "manual" else
        "Каждая запись выдаётся одному покупателю и после продажи больше не используется."
        if mode == "auto" else
        "Для этого товара используется прежний учёт наличия."
    )
    kb = InlineKeyboardBuilder()
    kb.button(text="Пополнить наличие / добавить данные", callback_data=f"inventory_add:{pid}")
    kb.button(text="Назад к товарам", callback_data="admin_products")
    kb.adjust(1)
    await edit_msg(
        callback,
        f"{product['name']}\n\nСпособ: {mode_text}\nВ наличии: {count_text}\n\n{description}",
        kb.as_markup()
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("inventory_add:"))
async def inventory_add_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    try:
        pid = int(callback.data.split(":", 1)[1])
    except ValueError:
        await callback.answer("Некорректный товар", show_alert=True)
        return
    product = await db.get_product(pid)
    if not product:
        await callback.answer("Товар не найден", show_alert=True)
        return
    await state.clear()
    await state.update_data(product_id=pid)
    await state.set_state(InventoryAdd.quantity)
    await callback.message.answer(f"Сколько новых записей добавить для «{product['name']}»? Введите число от 1 до 100.")
    await callback.answer()


@dp.message(InventoryAdd.quantity)
async def inventory_add_quantity(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    try:
        quantity = int((message.text or "").strip())
        if not 1 <= quantity <= 100:
            raise ValueError
    except ValueError:
        await message.answer("Введите целое число от 1 до 100.")
        return
    await state.update_data(quantity=quantity)
    kb = InlineKeyboardBuilder()
    kb.button(text="📦 Только увеличить количество", callback_data="invaddmode:manual")
    kb.button(text="🔐 Добавить количество и данные", callback_data="invaddmode:auto")
    kb.adjust(1)
    await state.set_state(InventoryAdd.mode)
    await message.answer("Как пополнить товар?", reply_markup=kb.as_markup())


@dp.callback_query(F.data.startswith("invaddmode:"))
async def inventory_add_choose_mode(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    data = await state.get_data()
    pid = int(data.get("product_id", 0))
    quantity = int(data.get("quantity", 0))
    mode = callback.data.split(":", 1)[1]
    product = await db.get_product(pid)
    if not product or quantity < 1 or mode not in {"manual", "auto"}:
        await callback.answer("Начните пополнение заново.", show_alert=True)
        return
    if mode == "manual":
        previous = await extra_db(
            "SELECT quantity FROM shop_manual_stock WHERE product_id=?",
            (pid,), fetch=True
        )
        previous_count = int(previous["quantity"]) if previous else 0
        await extra_db("INSERT INTO shop_inventory_mode(product_id, enabled, delivery_mode) VALUES(?,1,'manual') ON CONFLICT(product_id) DO UPDATE SET enabled=1, delivery_mode='manual'", (pid,))
        await extra_db("INSERT INTO shop_manual_stock(product_id, quantity) VALUES(?,?) ON CONFLICT(product_id) DO UPDATE SET quantity=quantity+excluded.quantity", (pid, quantity))
        updated = await extra_db(
            "SELECT quantity FROM shop_manual_stock WHERE product_id=?",
            (pid,), fetch=True
        )
        current_count = int(updated["quantity"]) if updated else 0
        if previous_count == 0 and current_count > 0:
            await notify_stock(product)
        waiting = await extra_db(
            "SELECT COUNT(*) AS n FROM orders WHERE product_id=? AND status='Оплачен — ожидает выдачи'",
            (pid,), fetch=True
        )
        if waiting and waiting["n"]:
            await bot.send_message(
                ADMIN_ID,
                f"ЕСТЬ ЗАКАЗЫ ДЛЯ РУЧНОЙ ВЫДАЧИ\nТовар: {product['name']}\nОжидают выдачи: {waiting['n']}\nПроверьте список заказов."
            )
        await state.clear()
        await callback.message.answer(f"Добавлено: {quantity} шт.\nТеперь в наличии: {current_count} шт.\nЗаказы будут ждать ручной выдачи администратора.", reply_markup=admin_keyboard())
    elif mode == "auto":
        await state.set_state(InventoryAdd.entries)
        await callback.message.answer(f"Отправьте одним сообщением ровно {quantity} строк — по одной записи на товар.\nПример: логин | пароль.")
    await callback.answer()


@dp.message(InventoryAdd.entries)
async def inventory_add_entries(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    data = await state.get_data()
    lines = [line.strip() for line in (message.text or "").splitlines() if line.strip()]
    expected = int(data["quantity"])
    if len(lines) != expected:
        await message.answer(f"Получено строк: {len(lines)}, нужно: {expected}. Отправьте записи одним сообщением.")
        return
    if any(len(line) > 3500 for line in lines):
        await message.answer("Одна из записей слишком длинная. Максимум 3500 символов на одну запись.")
        return
    pid = int(data["product_id"])
    product = await db.get_product(pid)
    before = await inventory_count(pid)
    added = await add_inventory_lines(pid, lines)
    await state.clear()
    after = await inventory_count(pid)
    if before == 0 and after > 0 and product:
        await notify_stock(product)
    if product:
        await retry_pending_deliveries(pid)
    current_count = await inventory_count(pid)
    await message.answer(
        f"Добавлено записей: {added}.\nСвободно сейчас: {current_count}.",
        reply_markup=admin_keyboard()
    )


@dp.callback_query(F.data == "admin_categories")
async def admin_categories(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    cats = await db.get_categories()
    kb = InlineKeyboardBuilder()
    for cat in cats:
        kb.button(text=f"Скрыть: {cat['name']}", callback_data=f"hidecat:{cat['id']}")
    kb.button(text="Новая категория", callback_data="newcat")
    kb.button(text="Назад", callback_data="admin")
    kb.adjust(1)
    await edit_msg(callback, "УПРАВЛЕНИЕ КАТЕГОРИЯМИ", kb.as_markup())
    await callback.answer()


@dp.callback_query(F.data.startswith("hidecat:"))
async def hide_category(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    await db.delete_category(int(callback.data.split(":")[1]))
    await callback.answer("Категория скрыта.")
    await admin_categories(callback)


@dp.callback_query(F.data == "newcat")
async def new_category(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    await state.clear()
    await state.set_state(AddCategory.name)
    await callback.message.answer("Введите название категории:")
    await callback.answer()


@dp.message(AddCategory.name)
async def category_name(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    name = (message.text or "").strip()
    if not name:
        await message.answer("Введите название.")
        return
    await state.update_data(name=name)
    await state.set_state(AddCategory.icon)
    await message.answer("Введите символ категории, например ✦ или ◆:")


@dp.message(AddCategory.icon)
async def category_icon(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    await state.update_data(icon=(message.text or "✦").strip()[:8])
    await state.set_state(AddCategory.photo)
    await message.answer("Отправьте фото категории или /skip.")


async def save_category(message, state, photo):
    data = await state.get_data()
    try:
        await db.add_category(data["name"], data["icon"], photo)
    except Exception:
        await message.answer("Не удалось создать категорию. Возможно, название уже занято.")
        await state.clear()
        return
    await state.clear()
    await message.answer("Категория создана.", reply_markup=admin_keyboard())


@dp.message(AddCategory.photo, F.photo)
async def category_photo_new(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    await save_category(message, state, message.photo[-1].file_id)


@dp.message(AddCategory.photo, F.text == "/skip")
async def category_photo_skip(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    await save_category(message, state, None)


@dp.callback_query(F.data == "admin_category_photos")
async def admin_category_photos(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    cats = await db.get_categories()
    kb = InlineKeyboardBuilder()
    for cat in cats:
        kb.button(text=cat["name"], callback_data=f"setcatphoto:{cat['id']}")
    kb.button(text="Назад", callback_data="admin")
    kb.adjust(1)
    await edit_msg(callback, "Выберите категорию для изменения фото:", kb.as_markup())
    await callback.answer()


@dp.callback_query(F.data.startswith("setcatphoto:"))
async def set_category_photo_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    await state.clear()
    await state.update_data(category_id=int(callback.data.split(":")[1]))
    await state.set_state(CategoryPhoto.photo)
    await callback.message.answer("Отправьте новое фото категории:")
    await callback.answer()


@dp.message(CategoryPhoto.photo, F.photo)
async def save_category_photo(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    data = await state.get_data()
    cats = await db.get_categories()
    cat = next((x for x in cats if x["id"] == data["category_id"]), None)
    if not cat:
        await state.clear()
        await message.answer("Категория не найдена.")
        return
    await db.update_category(cat["id"], cat["name"], cat["icon"], message.photo[-1].file_id)
    await state.clear()
    await message.answer("Фото категории обновлено.", reply_markup=admin_keyboard())


@dp.callback_query(F.data == "admin_banner")
async def admin_banner(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    await state.clear()
    await state.set_state(ShopBanner.media)
    await callback.message.answer("Отправьте фото или GIF для главного меню.")
    await callback.answer()


@dp.message(ShopBanner.media, F.photo)
async def save_banner_photo(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    await db.set_setting("shop_banner", f"photo:{message.photo[-1].file_id}")
    await state.clear()
    await message.answer("Баннер сохранён.", reply_markup=admin_keyboard())


@dp.message(ShopBanner.media, F.animation)
async def save_banner_animation(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    await db.set_setting("shop_banner", f"animation:{message.animation.file_id}")
    await state.clear()
    await message.answer("GIF сохранён.", reply_markup=admin_keyboard())


@dp.message(ShopBanner.media)
async def invalid_banner(message: Message):
    await message.answer("Отправьте фото или GIF.")


@dp.callback_query(F.data == "admin_payment")
async def admin_payment(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    current = await db.get_setting("payment_details", "")
    preview = current.strip() if isinstance(current, str) else ""
    if not preview:
        preview = "Реквизиты ещё не добавлены."
    await state.set_state(PaymentSettings.details)
    await callback.message.answer(
        "НАСТРОЙКИ ОПЛАТЫ\n\n"
        f"Текущие реквизиты:\n{preview}\n\n"
        "Отправьте новые реквизиты одним сообщением. Они будут показаны покупателям "
        "при оплате переводом и пополнении баланса."
    )
    await callback.answer()


@dp.message(PaymentSettings.details)
async def save_payment(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await state.clear()
        return
    details = (message.text or "").strip()
    if not details:
        await message.answer("Нужен текст с реквизитами.")
        return
    await db.set_setting("payment_details", details)
    await state.clear()
    await message.answer("Реквизиты сохранены.", reply_markup=admin_keyboard())


@dp.callback_query(F.data == "admin_orders")
async def admin_orders(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    rows = await db.get_all_orders()
    text = "ВСЕ ЗАКАЗЫ\n\n"
    if not rows:
        text = "Заказов пока нет."
    for o in rows[:30]:
        text += f"№{o['id']} • {o['name']}\n{money(o['price'])} • {o['status']}\nПокупатель: {o['user_id']}\n────────────\n"
    await edit_msg(callback, text[:4000], back_keyboard("admin"))
    await callback.answer()


@dp.callback_query(F.data == "admin_topups")
async def admin_topups(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    rows = await extra_db("SELECT * FROM shop_topups WHERE status='pending' ORDER BY id DESC LIMIT 20", many=True)
    if not rows:
        await edit_msg(callback, "Нет заявок на пополнение.", back_keyboard("admin"))
    else:
        for req in rows:
            kb = InlineKeyboardBuilder()
            kb.button(text="Подтвердить", callback_data=f"topup_ok:{req['id']}")
            kb.button(text="Отклонить", callback_data=f"topup_no:{req['id']}")
            await callback.message.answer(f"Заявка №{req['id']}\nПользователь: {req['user_id']}\nСумма: {money(req['amount'])}", reply_markup=kb.as_markup())
        await callback.answer()
        return
    await callback.answer()


@dp.callback_query(F.data == "admin_stats")
async def admin_stats(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    rows = await db.get_all_orders()
    paid = [x for x in rows if x["status"] == "Оплачен"]
    users = await extra_db("SELECT COUNT(*) AS n FROM shop_users", fetch=True)
    topups = await extra_db("SELECT COALESCE(SUM(amount),0) AS total FROM shop_topups WHERE status='approved'", fetch=True)
    text = (
        "СТАТИСТИКА AERO SHOP\n\n"
        f"Пользователей: {users['n']}\n"
        f"Заказов: {len(rows)}\n"
        f"Оплачено заказов: {len(paid)}\n"
        f"Выручка заказов: {money(sum(x['price'] for x in paid))}\n"
        f"Подтверждённые пополнения: {money(topups['total'])}"
    )
    await edit_msg(callback, text, back_keyboard("admin"))
    await callback.answer()


async def main():
    await db.init_db()
    await init_extra()
    await seed_categories()
    logger.info("AERO SHOP запущен")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
