
import asyncio
import logging
import os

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
ADMIN_ID = 8507313456

logging.basicConfig(level=logging.INFO)

bot = Bot(token=TOKEN)
dp = Dispatcher(storage=MemoryStorage())

CART = {}

DEFAULT_CATEGORIES = [
    ("AI & Нейросети", "🤖"),
    ("Премиум-подписки", "💎"),
    ("Игровые товары", "🎮"),
    ("Аккаунты", "👤"),
    ("Подарочные карты", "🎁"),
    ("Другое", "📦"),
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


class PaymentSettings(StatesGroup):
    details = State()


def is_admin(user_id):
    return user_id == ADMIN_ID


def home_keyboard(user_id):
    kb = InlineKeyboardBuilder()
    kb.button(text="🛍 Каталог товаров", callback_data="catalog")
    kb.button(text="🛒 Корзина", callback_data="cart")
    kb.button(text="📦 Мои заказы", callback_data="orders")
    kb.button(text="💬 Поддержка", callback_data="support")

    if is_admin(user_id):
        kb.button(text="⚙️ Админ-панель", callback_data="admin")

    kb.adjust(2, 2, 1)
    return kb.as_markup()


def back_keyboard(destination="home"):
    kb = InlineKeyboardBuilder()
    kb.button(text="⬅️ Назад", callback_data=destination)
    return kb.as_markup()


async def seed_categories():
    categories = await db.get_categories()
    existing = {c["name"] for c in categories}

    for name, icon in DEFAULT_CATEGORIES:
        if name not in existing:
            try:
                await db.add_category(name, icon)
            except Exception:
                logging.exception("Не удалось создать категорию")


async def show_home(message):
    await message.answer(
        "✦ A E R O   S H O P ✦\n\n"
        "Цифровые товары. Премиальные подписки.\n"
        "Всё необходимое — в одном магазине.\n\n"
        "Выберите нужный раздел:",
        reply_markup=home_keyboard(message.from_user.id)
    )


@dp.message(CommandStart())
async def start(message: Message, state: FSMContext):
    await state.clear()
    await show_home(message)


@dp.callback_query(F.data == "home")
async def home(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await callback.message.edit_text(
        "✦ A E R O   S H O P ✦\n\nГлавное меню",
        reply_markup=home_keyboard(callback.from_user.id)
    )
    await callback.answer()


@dp.callback_query(F.data == "catalog")
async def catalog(callback: CallbackQuery):
    categories = await db.get_categories()
    kb = InlineKeyboardBuilder()

    for category in categories:
        kb.button(
            text=f"{category['icon']} {category['name']}",
            callback_data=f"category:{category['id']}"
        )

    kb.button(text="🏠 Главное меню", callback_data="home")
    kb.adjust(1)

    await callback.message.edit_text(
        "✦ КАТАЛОГ AERO SHOP ✦\n\n"
        "Выберите категорию товаров:",
        reply_markup=kb.as_markup()
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("category:"))
async def category_products(callback: CallbackQuery):
    category_id = int(callback.data.split(":")[1])
    categories = await db.get_categories()

    category = next(
        (c for c in categories if c["id"] == category_id),
        None
    )

    if not category:
        await callback.answer("Категория не найдена", show_alert=True)
        return

    products = await db.get_products()
    products = [
        p for p in products
        if p["category"] == category["name"]
    ]

    kb = InlineKeyboardBuilder()

    for product in products:
        kb.button(
            text=f"✦ {product['name']} — {product['price']} ₽",
            callback_data=f"product:{product['id']}"
        )

    kb.button(text="⬅️ К категориям", callback_data="catalog")
    kb.adjust(1)

    await callback.message.edit_text(
        f"{category['icon']} {category['name'].upper()}\n\n"
        + (
            "Выберите товар:"
            if products else
            "В этой категории пока нет товаров."
        ),
        reply_markup=kb.as_markup()
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("product:"))
async def product_detail(callback: CallbackQuery):
    product_id = int(callback.data.split(":")[1])
    product = await db.get_product(product_id)

    if not product:
        await callback.answer("Товар не найден", show_alert=True)
        return

    kb = InlineKeyboardBuilder()
    kb.button(
        text="🛒 Добавить в корзину",
        callback_data=f"addcart:{product_id}"
    )
    kb.button(text="⬅️ В каталог", callback_data="catalog")
    kb.adjust(1)

    text = (
        f"✦ {product['name']} ✦\n\n"
        f"{product['description']}\n\n"
        f"💳 Стоимость: {product['price']} ₽"
    )

    if product.get("photo"):
        await callback.message.answer_photo(
            product["photo"],
            caption=text,
            reply_markup=kb.as_markup()
        )
    else:
        await callback.message.answer(
            text,
            reply_markup=kb.as_markup()
        )

    await callback.answer()


@dp.callback_query(F.data.startswith("addcart:"))
async def add_to_cart(callback: CallbackQuery):
    product_id = int(callback.data.split(":")[1])
    product = await db.get_product(product_id)

    if not product:
        await callback.answer("Товар недоступен", show_alert=True)
        return

    user_id = callback.from_user.id
    CART.setdefault(user_id, [])
    CART[user_id].append(product_id)

    await callback.answer("✦ Добавлено в корзину!")


@dp.callback_query(F.data == "cart")
async def cart(callback: CallbackQuery):
    user_id = callback.from_user.id
    items = CART.get(user_id, [])

    if not items:
        await callback.message.edit_text(
            "🛒 Твоя корзина пока пуста.",
            reply_markup=back_keyboard()
        )
        await callback.answer()
        return

    products = []
    total = 0

    for product_id in items:
        product = await db.get_product(product_id)
        if product:
            products.append(product)
            total += product["price"]

    CART[user_id] = [
        p["id"] for p in products
    ]

    if not products:
        await callback.message.edit_text(
            "Корзина пуста.",
            reply_markup=back_keyboard()
        )
        await callback.answer()
        return

    text = "🛒 ТВОЯ КОРЗИНА\n\n"

    for product in products:
        text += f"• {product['name']} — {product['price']} ₽\n"

    text += f"\nИтого: {total} ₽"

    kb = InlineKeyboardBuilder()
    kb.button(text="💳 Оформить заказ", callback_data="checkout")
    kb.button(text="🗑 Очистить корзину", callback_data="clearcart")
    kb.button(text="⬅️ Главное меню", callback_data="home")
    kb.adjust(1)

    await callback.message.edit_text(text, reply_markup=kb.as_markup())
    await callback.answer()


@dp.callback_query(F.data == "clearcart")
async def clear_cart(callback: CallbackQuery):
    CART[callback.from_user.id] = []
    await callback.message.edit_text(
        "🗑 Корзина очищена.",
        reply_markup=back_keyboard()
    )
    await callback.answer()


@dp.callback_query(F.data == "checkout")
async def checkout(callback: CallbackQuery):
    user_id = callback.from_user.id
    items = CART.get(user_id, [])

    if not items:
        await callback.answer("Корзина пуста", show_alert=True)
        return

    products = []

    for product_id in items:
        product = await db.get_product(product_id)
        if product:
            products.append(product)

    if not products:
        await callback.answer("Товары недоступны", show_alert=True)
        return

    payment = await db.get_setting(
        "payment_details",
        "Реквизиты пока не настроены. Обратитесь к администратору."
    )

    text = "✦ ОФОРМЛЕНИЕ ЗАКАЗА ✦\n\n"

    for product in products:
        text += f"• {product['name']} — {product['price']} ₽\n"

    total = sum(p["price"] for p in products)
    text += f"\nИтого: {total} ₽\n\n"
    text += f"Реквизиты для оплаты:\n{payment}\n\n"
    text += "После перевода нажмите «Я оплатил»."

    order_ids = []

    for product in products:
        order_id = await db.create_order(user_id, product["id"])
        order_ids.append(order_id)

    CART[user_id] = []

    kb = InlineKeyboardBuilder()
    for order_id in order_ids:
        kb.button(
            text=f"✅ Оплатил заказ №{order_id}",
            callback_data=f"paid:{order_id}"
        )
    kb.button(text="🏠 Главное меню", callback_data="home")
    kb.adjust(1)

    await callback.message.edit_text(
        text,
        reply_markup=kb.as_markup()
    )
    await callback.answer("Заказ создан!")


@dp.callback_query(F.data.startswith("paid:"))
async def paid(callback: CallbackQuery):
    order_id = int(callback.data.split(":")[1])
    order = await db.get_order(order_id)

    if not order or order["user_id"] != callback.from_user.id:
        await callback.answer("Заказ не найден", show_alert=True)
        return

    if order["status"] != "Ожидает оплаты":
        await callback.answer("Заказ уже обрабатывается", show_alert=True)
        return

    await db.update_order(order_id, "Ожидает проверки оплаты")

    kb = InlineKeyboardBuilder()
    kb.button(text="✅ Подтвердить", callback_data=f"approve:{order_id}")
    kb.button(text="❌ Отклонить", callback_data=f"reject:{order_id}")
    kb.adjust(1)

    await bot.send_message(
        ADMIN_ID,
        f"🔔 ПРОВЕРКА ОПЛАТЫ\n\n"
        f"Заказ №{order_id}\n"
        f"Покупатель: {callback.from_user.id}\n"
        f"Товар: {order['name']}\n"
        f"Сумма: {order['price']} ₽",
        reply_markup=kb.as_markup()
    )

    await callback.message.answer(
        "✅ Заявка на проверку оплаты отправлена администратору."
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("approve:"))
async def approve(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return

    order_id = int(callback.data.split(":")[1])
    order = await db.get_order(order_id)

    if not order or order["status"] != "Ожидает проверки оплаты":
        await callback.answer("Заказ уже обработан", show_alert=True)
        return

    await db.update_order(order_id, "Оплачен")

    await bot.send_message(
        order["user_id"],
        f"✅ Оплата заказа №{order_id} подтверждена!"
    )

    await callback.message.edit_text(
        f"✅ Заказ №{order_id} подтверждён."
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("reject:"))
async def reject(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return

    order_id = int(callback.data.split(":")[1])
    order = await db.get_order(order_id)

    if not order or order["status"] != "Ожидает проверки оплаты":
        await callback.answer("Заказ уже обработан", show_alert=True)
        return

    await db.update_order(order_id, "Оплата не подтверждена")

    await bot.send_message(
        order["user_id"],
        f"❌ Оплата заказа №{order_id} не подтверждена. "
        "Обратитесь в поддержку."
    )

    await callback.message.edit_text(
        f"❌ Заказ №{order_id} отклонён."
    )
    await callback.answer()


@dp.callback_query(F.data == "orders")
async def orders(callback: CallbackQuery):
    orders_list = await db.get_user_orders(callback.from_user.id)

    if not orders_list:
        text = "📦 У тебя пока нет заказов."
    else:
        text = "📦 МОИ ЗАКАЗЫ\n\n"
        for order in orders_list:
            text += (
                f"№{order['id']} • {order['name']}\n"
                f"{order['price']} ₽ • {order['status']}\n\n"
            )

    await callback.message.edit_text(
        text,
        reply_markup=back_keyboard()
    )
    await callback.answer()


@dp.callback_query(F.data == "support")
async def support(callback: CallbackQuery):
    await callback.message.edit_text(
        "💬 ПОДДЕРЖКА AERO SHOP\n\n"
        "По вопросам заказов свяжитесь с администратором.",
        reply_markup=back_keyboard()
    )
    await callback.answer()


def admin_keyboard():
    kb = InlineKeyboardBuilder()
    kb.button(text="➕ Добавить товар", callback_data="admin_add")
    kb.button(text="📂 Управление категориями", callback_data="admin_categories")
    kb.button(text="🛍 Список товаров", callback_data="admin_products")
    kb.button(text="📦 Все заказы", callback_data="admin_orders")
    kb.button(text="💳 Настройки оплаты", callback_data="admin_payment")
    kb.button(text="📊 Статистика", callback_data="admin_stats")
    kb.button(text="🏠 Главное меню", callback_data="home")
    kb.adjust(1)
    return kb.as_markup()


@dp.callback_query(F.data == "admin")
async def admin(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return

    await callback.message.edit_text(
        "✦ AERO ADMIN ✦\n\nПанель управления магазином:",
        reply_markup=admin_keyboard()
    )
    await callback.answer()


@dp.callback_query(F.data == "admin_add")
async def admin_add(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return

    await state.clear()
    await state.set_state(AddProduct.name)

    await callback.message.answer("Введите название нового товара:")
    await callback.answer()


@dp.message(AddProduct.name)
async def add_name(message: Message, state: FSMContext):
    await state.update_data(name=message.text.strip())
    await state.set_state(AddProduct.description)
    await message.answer("Введите описание товара:")


@dp.message(AddProduct.description)
async def add_description(message: Message, state: FSMContext):
    await state.update_data(description=message.text.strip())
    await state.set_state(AddProduct.price)
    await message.answer("Введите цену товара в рублях:")


@dp.message(AddProduct.price)
async def add_price(message: Message, state: FSMContext):
    try:
        price = int(message.text)
        if price <= 0:
            raise ValueError
    except ValueError:
        await message.answer("Введите положительное целое число.")
        return

    await state.update_data(price=price)
    categories = await db.get_categories()

    kb = InlineKeyboardBuilder()
    for category in categories:
        kb.button(
            text=f"{category['icon']} {category['name']}",
            callback_data=f"choosecat:{category['id']}"
        )
    kb.adjust(1)

    await state.set_state(AddProduct.category)
    await message.answer(
        "Выберите категорию товара:",
        reply_markup=kb.as_markup()
    )


@dp.callback_query(F.data.startswith("choosecat:"))
async def choose_category(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return

    category_id = int(callback.data.split(":")[1])
    categories = await db.get_categories()
    category = next(
        (c for c in categories if c["id"] == category_id),
        None
    )

    if not category:
        await callback.answer("Категория не найдена", show_alert=True)
        return

    await state.update_data(category=category["name"])
    await state.set_state(AddProduct.photo)

    await callback.message.answer(
        "Отправьте фотографию товара.\n"
        "Или напишите /skip, чтобы пропустить."
    )
    await callback.answer()


@dp.message(AddProduct.photo, F.photo)
async def add_photo(message: Message, state: FSMContext):
    photo_id = message.photo[-1].file_id
    data = await state.get_data()

    await db.add_product(
        data["name"],
        data["description"],
        data["price"],
        data["category"],
        photo_id
    )

    await state.clear()
    await message.answer(
        "✅ Товар успешно добавлен!",
        reply_markup=admin_keyboard()
    )


@dp.message(AddProduct.photo, F.text == "/skip")
async def skip_photo(message: Message, state: FSMContext):
    data = await state.get_data()

    await db.add_product(
        data["name"],
        data["description"],
        data["price"],
        data["category"],
        None
    )

    await state.clear()
    await message.answer(
        "✅ Товар добавлен без фотографии!",
        reply_markup=admin_keyboard()
    )


@dp.callback_query(F.data == "admin_categories")
async def admin_categories(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return

    categories = await db.get_categories()
    kb = InlineKeyboardBuilder()

    for category in categories:
        kb.button(
            text=f"🗑 Скрыть: {category['name']}",
            callback_data=f"hidecat:{category['id']}"
        )

    kb.button(text="➕ Новая категория", callback_data="newcat")
    kb.button(text="⬅️ Назад", callback_data="admin")
    kb.adjust(1)

    await callback.message.edit_text(
        "📂 УПРАВЛЕНИЕ КАТЕГОРИЯМИ",
        reply_markup=kb.as_markup()
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("hidecat:"))
async def hide_category(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return

    category_id = int(callback.data.split(":")[1])
    await db.delete_category(category_id)

    await callback.answer("Категория скрыта")
    await admin_categories(callback)


@dp.callback_query(F.data == "newcat")
async def new_category(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return

    await state.set_state(AddCategory.name)
    await callback.message.answer("Введите название новой категории:")
    await callback.answer()


@dp.message(AddCategory.name)
async def category_name(message: Message, state: FSMContext):
    await state.update_data(name=message.text.strip())
    await state.set_state(AddCategory.icon)
    await message.answer("Введите эмодзи для категории, например 🤖 или 💎:")


@dp.message(AddCategory.icon)
async def category_icon(message: Message, state: FSMContext):
    data = await state.get_data()

    try:
        await db.add_category(data["name"], message.text.strip())
    except Exception:
        await message.answer("Не удалось создать категорию. Возможно, она уже существует.")
        await state.clear()
        return

    await state.clear()
    await message.answer(
        "✅ Категория создана!",
        reply_markup=admin_keyboard()
    )


@dp.callback_query(F.data == "admin_products")
async def admin_products(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return

    products = await db.get_products()

    if not products:
        text = "Товаров пока нет."
    else:
        text = "🛍 ТОВАРЫ МАГАЗИНА\n\n"
        for p in products:
            text += f"№{p['id']} — {p['name']} — {p['price']} ₽\n"

    await callback.message.edit_text(
        text,
        reply_markup=back_keyboard("admin")
    )
    await callback.answer()


@dp.callback_query(F.data == "admin_payment")
async def admin_payment(callback: CallbackQuery, state: FSMContext):
@dp.callback_query(F.data == "admin_payment")
async def admin_payment(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return

    await state.set_state(PaymentSettings.details)
    await callback.message.answer(
        "💳 Отправьте новые реквизиты оплаты одним сообщением:"
    )
    await callback.answer()


@dp.message(PaymentSettings.details)
async def save_payment(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await state.clear()
        return

    details = (message.text or "").strip()

    if not details:
        await message.answer("Отправьте реквизиты текстовым сообщением.")
        return

    await db.set_setting("payment_details", details)
    await state.clear()

    await message.answer(
        "✅ Реквизиты сохранены!",
        reply_markup=admin_keyboard()
    )


@dp.callback_query(F.data == "admin_orders")
async def admin_orders(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return

    all_orders = await db.get_all_orders()

    if not all_orders:
        text = "📦 Заказов пока нет."
    else:
        text = "📦 ВСЕ ЗАКАЗЫ\n\n"
        for order in all_orders:
            text += (
                f"№{order['id']} — {order['name']}\n"
                f"{order['price']} ₽ — {order['status']}\n"
                f"Покупатель: {order['user_id']}\n\n"
            )

    await callback.message.edit_text(
        text,
        reply_markup=back_keyboard("admin")
    )
    await callback.answer()


@dp.callback_query(F.data == "admin_stats")
async def admin_stats(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return

    all_orders = await db.get_all_orders()
    paid = [o for o in all_orders if o["status"] == "Оплачен"]

    revenue = sum(o["price"] for o in paid)

    text = (
        "📊 СТАТИСТИКА AERO SHOP\n\n"
        f"📦 Всего заказов: {len(all_orders)}\n"
        f"✅ Оплачено: {len(paid)}\n"
        f"💰 Выручка: {revenue} ₽"
    )

    await callback.message.edit_text(
        text,
        reply_markup=back_keyboard("admin")
    )
    await callback.answer()


async def main():
    if not TOKEN:
        raise ValueError("Не найден BOT_TOKEN в переменных Railway.")

    await db.init_db()
    await seed_categories()

    logging.info("AERO SHOP запущен!")

    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
