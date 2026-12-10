import asyncio
import logging
import os
import re
import aiosqlite

from dotenv import load_dotenv
from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import Message, CallbackQuery
from aiogram.utils.keyboard import InlineKeyboardBuilder

import database as db

load_dotenv()
TOKEN = os.getenv("BOT_TOKEN")
ADMIN_ID = int(os.getenv("ADMIN_ID", "8507313456"))
DB_PATH = os.getenv("DB_PATH", "aero_shop.db")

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


class TopUp(StatesGroup):
    amount = State()
    proof = State()


def is_admin(user_id: int) -> bool:
    return user_id == ADMIN_ID


def money(value):
    return f"{int(value):,}".replace(",", " ") + " ₽"


# Оригинальные знаки брендов в их фирменных цветах.
# Изображения загружаются напрямую из Iconify; дополнительные файлы не нужны.
BRAND_ICONS = {
    "spotify": ("spotify", "1DB954"),
    "twitter": ("x", "000000"),
    "telegram": ("telegram", "26A5E4"),
    "gmail": ("gmail", "EA4335"),
    "gemini": ("googlegemini", "8E75B2"),
    "youtube": ("youtube", "FF0033"),
    "netflix": ("netflix", "E50914"),
    "chatgpt": ("openai", "000000"),
    "openai": ("openai", "000000"),
    "capcut": ("capcut", "000000"),
}


def brand_icon_url(product_name):
    name = (product_name or "").casefold()
    icon = None

    for keyword, value in BRAND_ICONS.items():
        if keyword in name:
            icon = value
            break

    # Буква X сама по себе — короткое название, поэтому ищем её отдельно.
    if icon is None and re.search(r"(?<!\\w)x(?!\\w)", name):
        icon = ("x", "000000")

    if not icon:
        return None

    icon_name, color = icon
    return (
        f"https://api.iconify.design/simple-icons/{icon_name}.png"
        f"?color=%23{color}&width=512&height=512"
    )


async def send_brand_icon(message, product_name):
    url = brand_icon_url(product_name)
    if not url:
        return False

    try:
        await message.answer_photo(url)
        return True
    except Exception:
        logger.warning("Не удалось отправить логотип бренда для товара: %s", product_name)
        return False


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
        """)
        await conn.commit()


async def register_user(user):
    old = await extra_db("SELECT user_id FROM shop_users WHERE user_id=?", (user.id,), fetch=True)
    await extra_db("""
        INSERT INTO shop_users(user_id, full_name, username)
        VALUES(?,?,?)
        ON CONFLICT(user_id) DO UPDATE SET
        full_name=excluded.full_name, username=excluded.username
    """, (user.id, user.full_name or "", user.username or ""))
    if not old and not is_admin(user.id):
        username = f"@{user.username}" if user.username else "не указан"
        try:
            await bot.send_message(
                ADMIN_ID,
                "НОВЫЙ ПОЛЬЗОВАТЕЛЬ AERO SHOP\n\n"
                f"Имя: {user.full_name}\nUsername: {username}\nID: {user.id}"
            )
        except Exception:
            logger.exception("Не удалось отправить уведомление о новом пользователе")


async def product_available(product_id):
    row = await extra_db("SELECT available FROM shop_stock WHERE product_id=?", (product_id,), fetch=True)
    if row is None:
        await extra_db("INSERT OR IGNORE INTO shop_stock(product_id, available) VALUES(?,1)", (product_id,))
        return True
    return bool(row["available"])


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
    kb = InlineKeyboardBuilder()
    for title, data in [
        ("Каталог товаров", "catalog"), ("Корзина", "cart"),
        ("Мои заказы", "orders"), ("Баланс", "wallet"),
        ("Поддержка", "support"), ("Профиль", "profile"),
        ("Уведомления", "notifications"), ("Правила", "rules"),
        ("FAQ", "faq"), ("О магазине", "about")
    ]:
        kb.button(text=title, callback_data=data)
    if is_admin(user_id):
        kb.button(text="Админ-панель", callback_data="admin")
    kb.adjust(2, 2, 2, 2, 2, 1)
    return kb.as_markup()


def back_keyboard(destination="home"):
    kb = InlineKeyboardBuilder()
    kb.button(text="Назад", callback_data=destination)
    return kb.as_markup()


def admin_keyboard():
    kb = InlineKeyboardBuilder()
    items = [
        ("Добавить товар", "admin_add"), ("Товары и наличие", "admin_products"),
        ("Категории", "admin_categories"), ("Фото категорий", "admin_category_photos"),
        ("Баннер магазина", "admin_banner"), ("Все заказы", "admin_orders"),
        ("Заявки на пополнение", "admin_topups"), ("Настройки оплаты", "admin_payment"),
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
    caption = (
        "A E R O   S H O P\n\n"
        "Подписки и цифровые товары\n"
        "Премиальный выбор в одном месте.\n\n"
        "Выберите нужный раздел:"
    )
    banner = await db.get_setting("shop_banner", "")
    markup = home_keyboard(message.from_user.id)
    if banner.startswith("animation:"):
        await message.answer_animation(banner.split(":", 1)[1], caption=caption, reply_markup=markup)
    elif banner.startswith("photo:"):
        await message.answer_photo(banner.split(":", 1)[1], caption=caption, reply_markup=markup)
    else:
        await message.answer(caption, reply_markup=markup)


async def show_home_callback(callback):
    caption = (
        "A E R O   S H O P\n\n"
        "Подписки и цифровые товары\n"
        "Премиальный выбор в одном месте.\n\n"
        "Выберите нужный раздел:"
    )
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
        label = f"{p['name']} — {money(p['price'])}" if available else f"{p['name']} — нет в наличии"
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
    kb = InlineKeyboardBuilder()
    if available:
        kb.button(text="Добавить в корзину", callback_data=f"addcart:{product_id}")
    else:
        kb.button(text="Нет в наличии", callback_data="noop")
    kb.button(text="В каталог", callback_data="catalog")
    kb.adjust(1)
    text = f"{product['name']}\n\n{product['description']}\n\nЦена: {money(product['price'])}"
    if not available:
        text += "\n\nСейчас товара нет в наличии. Можно включить уведомления о поступлении."
    if product.get("photo"):
        # Логотип бренда отправляется отдельным изображением в сообщении,
        # а затем показывается обычная карточка товара.
        await send_brand_icon(callback.message, product["name"])
        await callback.message.answer_photo(product["photo"], caption=text, reply_markup=kb.as_markup())
    else:
        icon_url = brand_icon_url(product["name"])
        if icon_url:
            try:
                # Если у товара нет своего фото, логотип становится изображением карточки.
                await callback.message.answer_photo(
                    icon_url, caption=text, reply_markup=kb.as_markup()
                )
            except Exception:
                logger.warning("Не удалось загрузить логотип; отправляю карточку текстом.")
                await callback.message.answer(text, reply_markup=kb.as_markup())
        else:
            await callback.message.answer(text, reply_markup=kb.as_markup())
    await callback.answer()


@dp.callback_query(F.data == "noop")
async def noop(callback: CallbackQuery):
    await callback.answer("Товар пока отсутствует.", show_alert=True)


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
    CART.setdefault(callback.from_user.id, []).append(pid)
    await callback.answer("Добавлено в корзину")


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
    for oid in order_ids:
        await db.update_order(oid, "Оплачен")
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
    await bot.send_message(order["user_id"], f"Оплата заказа №{oid} подтверждена.")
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
    await edit_msg(callback, "ПОДДЕРЖКА AERO SHOP\n\nПо вопросам заказов напишите администратору.", back_keyboard())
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
    await edit_msg(callback, "ПРАВИЛА AERO SHOP\n\n1. Проверяйте товар и цену перед оплатой.\n2. Заказ передаётся в работу после проверки оплаты.\n3. Не передавайте посторонним коды доступа и платёжные данные.\n4. По вопросам заказа обращайтесь в поддержку.", back_keyboard())
    await callback.answer()


@dp.callback_query(F.data == "faq")
async def faq(callback: CallbackQuery):
    await edit_msg(callback, "FAQ\n\nКак купить? Выберите товар в каталоге и добавьте его в корзину.\n\nКак оплатить? Можно оплатить переводом или с баланса.\n\nКогда подтвердят оплату? После ручной проверки администратором.", back_keyboard())
    await callback.answer()


@dp.callback_query(F.data == "about")
async def about(callback: CallbackQuery):
    await edit_msg(callback, "AERO SHOP\n\nМагазин цифровых товаров и подписок. Каталог, заказы, баланс и ручная проверка оплаты.", back_keyboard())
    await callback.answer()


@dp.callback_query(F.data == "admin")
async def admin(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    await edit_msg(callback, "AERO ADMIN\n\nПанель управления магазином:", admin_keyboard())
    await callback.answer()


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
    pid = await db.add_product(data["name"], data["description"], data["price"], data["category"], photo)
    product = await db.get_product(pid)
    await product_available(pid)
    await state.clear()
    await message.answer("Товар добавлен.", reply_markup=admin_keyboard())
    await notify_new_product(product)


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
    for p in products:
        available = await product_available(p["id"])
        status = "В наличии" if available else "Нет в наличии"
        kb.button(text=f"{p['name'][:30]} • {status}", callback_data=f"stock:{p['id']}")
    kb.button(text="Назад", callback_data="admin")
    kb.adjust(1)
    await edit_msg(callback, "ТОВАРЫ И НАЛИЧИЕ\n\nНажмите на товар, чтобы изменить наличие.", kb.as_markup())
    await callback.answer()


@dp.callback_query(F.data.startswith("stock:"))
async def stock_toggle(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    pid = int(callback.data.split(":")[1])
    product = await db.get_product(pid)
    if not product:
        await callback.answer("Товар не найден.", show_alert=True)
        return
    current = await product_available(pid)
    new_value = 0 if current else 1
    await extra_db("INSERT INTO shop_stock(product_id,available) VALUES(?,?) ON CONFLICT(product_id) DO UPDATE SET available=excluded.available", (pid, new_value))
    if new_value:
        await notify_stock(product)
    await admin_products(callback)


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
    await state.set_state(PaymentSettings.details)
    await callback.message.answer("Отправьте новые реквизиты оплаты одним сообщением:")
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
