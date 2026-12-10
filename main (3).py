import asyncio
import logging
import os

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
logger = logging.getLogger(__name__)

if not TOKEN:
    raise RuntimeError("Не найден BOT_TOKEN. Добавьте BOT_TOKEN в Variables на Railway.")

bot = Bot(token=TOKEN)
dp = Dispatcher(storage=MemoryStorage())

# Корзина хранится в памяти и очищается при перезапуске бота.
CART = {}

DEFAULT_CATEGORIES = [
    ("AI & Нейросети", "✦"),
    ("Премиум-подписки", "◆"),
    ("Игровые товары", "◈"),
    ("Аккаунты", "◇"),
    ("Подарочные карты", "▣"),
    ("Другое", "•"),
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


def is_admin(user_id: int) -> bool:
    return user_id == ADMIN_ID


def home_keyboard(user_id: int):
    kb = InlineKeyboardBuilder()
    kb.button(text="✦ Каталог товаров", callback_data="catalog")
    kb.button(text="🛒 Корзина", callback_data="cart")
    kb.button(text="▣ Мои заказы", callback_data="orders")
    kb.button(text="◈ Поддержка", callback_data="support")
    kb.button(text="◇ Профиль", callback_data="profile")
    kb.button(text="▤ Правила", callback_data="rules")
    kb.button(text="? FAQ", callback_data="faq")
    kb.button(text="✧ О магазине", callback_data="about")
    kb.button(text="◎ Язык / Language", callback_data="language")
    if is_admin(user_id):
        kb.button(text="⚙️ Админ-панель", callback_data="admin")
    kb.adjust(1, 2, 2, 2, 2, 1)
    return kb.as_markup()



async def edit_callback_message(callback: CallbackQuery, text: str, reply_markup=None):
    """Edit text or caption depending on whether the source message has media."""
    if callback.message.photo or callback.message.animation:
        await callback.message.edit_caption(caption=text, reply_markup=reply_markup)
    else:
        await callback.message.edit_text(text, reply_markup=reply_markup)

def back_keyboard(destination="home"):
    kb = InlineKeyboardBuilder()
    kb.button(text="⬅️ Назад", callback_data=destination)
    return kb.as_markup()


def admin_keyboard():
    kb = InlineKeyboardBuilder()
    kb.button(text="➕ Добавить товар", callback_data="admin_add")
    kb.button(text="📂 Категории", callback_data="admin_categories")
    kb.button(text="🖼 Фото категорий", callback_data="admin_category_photos")
    kb.button(text="🎞 Баннер главного меню", callback_data="admin_banner")
    kb.button(text="🛍 Список товаров", callback_data="admin_products")
    kb.button(text="📦 Все заказы", callback_data="admin_orders")
    kb.button(text="💳 Настройки оплаты", callback_data="admin_payment")
    kb.button(text="📊 Статистика", callback_data="admin_stats")
    kb.button(text="🏠 Главное меню", callback_data="home")
    kb.adjust(1)
    return kb.as_markup()


async def seed_categories():
    categories = await db.get_categories()
    existing = {category["name"] for category in categories}
    for name, icon in DEFAULT_CATEGORIES:
        if name not in existing:
            try:
                await db.add_category(name, icon)
            except Exception:
                # Возможна ситуация, когда категория уже есть, но скрыта.
                logger.exception("Не удалось создать категорию %s", name)


async def show_home(message: Message):
    caption = (
        "✦ A E R O   S H O P ✦\n\n"
        "Подписки и цифровые товары\n"
        "Премиальный выбор в одном месте.\n\n"
        "Выберите нужный раздел:"
    )
    banner = await db.get_setting("shop_banner", "")
    keyboard = home_keyboard(message.from_user.id)

    if banner.startswith("animation:"):
        await message.answer_animation(
            banner.removeprefix("animation:"),
            caption=caption,
            reply_markup=keyboard,
        )
    elif banner.startswith("photo:"):
        await message.answer_photo(
            banner.removeprefix("photo:"),
            caption=caption,
            reply_markup=keyboard,
        )
    else:
        await message.answer(caption, reply_markup=keyboard)


async def show_home_from_callback(callback: CallbackQuery):
    caption = (
        "✦ A E R O   S H O P ✦\n\n"
        "Подписки и цифровые товары\n"
        "Премиальный выбор в одном месте.\n\n"
        "Выберите нужный раздел:"
    )
    banner = await db.get_setting("shop_banner", "")
    keyboard = home_keyboard(callback.from_user.id)
    if banner.startswith("animation:"):
        await callback.message.answer_animation(
            banner.removeprefix("animation:"), caption=caption, reply_markup=keyboard
        )
    elif banner.startswith("photo:"):
        await callback.message.answer_photo(
            banner.removeprefix("photo:"), caption=caption, reply_markup=keyboard
        )
    else:
        await callback.message.answer(caption, reply_markup=keyboard)
    await callback.answer()


@dp.message(CommandStart())
async def start(message: Message, state: FSMContext):
    await state.clear()
    await show_home(message)


@dp.callback_query(F.data == "home")
async def home(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await show_home_from_callback(callback)


@dp.callback_query(F.data == "catalog")
async def catalog(callback: CallbackQuery):
    categories = await db.get_categories()
    kb = InlineKeyboardBuilder()
    for category in categories:
        kb.button(
            text=f"{category['icon']}  {category['name']}",
            callback_data=f"category:{category['id']}",
        )
    kb.button(text="🏠 Главное меню", callback_data="home")
    kb.adjust(1)
    await edit_callback_message(callback, 
        "✦ КАТАЛОГ AERO SHOP ✦\n\nВыберите категорию:",
        reply_markup=kb.as_markup(),
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("category:"))
async def category_products(callback: CallbackQuery):
    try:
        category_id = int(callback.data.split(":", 1)[1])
    except (ValueError, IndexError):
        await callback.answer("Некорректная категория", show_alert=True)
        return

    categories = await db.get_categories()
    category = next((item for item in categories if item["id"] == category_id), None)
    if not category:
        await callback.answer("Категория не найдена", show_alert=True)
        return

    products = [
        product for product in await db.get_products()
        if product["category"] == category["name"]
    ]
    kb = InlineKeyboardBuilder()
    for product in products:
        kb.button(
            text=f"✦ {product['name']} — {product['price']} ₽",
            callback_data=f"product:{product['id']}",
        )
    kb.button(text="⬅️ К категориям", callback_data="catalog")
    kb.adjust(1)

    caption = (
        f"{category['icon']}  {category['name'].upper()}\n\n"
        + ("Выберите товар:" if products else "В этой категории пока нет товаров.")
    )
    if category.get("photo"):
        await callback.message.answer_photo(
            category["photo"], caption=caption, reply_markup=kb.as_markup()
        )
    else:
        await edit_callback_message(callback, caption, reply_markup=kb.as_markup())
    await callback.answer()


@dp.callback_query(F.data.startswith("product:"))
async def product_detail(callback: CallbackQuery):
    try:
        product_id = int(callback.data.split(":", 1)[1])
    except (ValueError, IndexError):
        await callback.answer("Некорректный товар", show_alert=True)
        return
    product = await db.get_product(product_id)
    if not product:
        await callback.answer("Товар не найден", show_alert=True)
        return

    kb = InlineKeyboardBuilder()
    kb.button(text="🛒 Добавить в корзину", callback_data=f"addcart:{product_id}")
    kb.button(text="⬅️ В каталог", callback_data="catalog")
    kb.adjust(1)
    text = (
        f"✦ {product['name']} ✦\n\n{product['description']}\n\n"
        f"💳 Стоимость: {product['price']} ₽"
    )
    if product.get("photo"):
        await callback.message.answer_photo(product["photo"], caption=text, reply_markup=kb.as_markup())
    else:
        await callback.message.answer(text, reply_markup=kb.as_markup())
    await callback.answer()


@dp.callback_query(F.data.startswith("addcart:"))
async def add_to_cart(callback: CallbackQuery):
    try:
        product_id = int(callback.data.split(":", 1)[1])
    except (ValueError, IndexError):
        await callback.answer("Некорректный товар", show_alert=True)
        return
    product = await db.get_product(product_id)
    if not product:
        await callback.answer("Товар недоступен", show_alert=True)
        return
    CART.setdefault(callback.from_user.id, []).append(product_id)
    await callback.answer("Добавлено в корзину!")


@dp.callback_query(F.data == "cart")
async def cart(callback: CallbackQuery):
    user_id = callback.from_user.id
    items = CART.get(user_id, [])
    products = []
    for product_id in items:
        product = await db.get_product(product_id)
        if product:
            products.append(product)
    CART[user_id] = [product["id"] for product in products]

    if not products:
        await edit_callback_message(callback, "🛒 Корзина пока пуста.", reply_markup=back_keyboard())
        await callback.answer()
        return

    total = sum(product["price"] for product in products)
    text = "🛒 ТВОЯ КОРЗИНА\n\n"
    for product in products:
        text += f"• {product['name']} — {product['price']} ₽\n"
    text += f"\nИтого: {total} ₽"

    kb = InlineKeyboardBuilder()
    kb.button(text="💳 Оформить заказ", callback_data="checkout")
    kb.button(text="🗑 Очистить корзину", callback_data="clearcart")
    kb.button(text="⬅️ Главное меню", callback_data="home")
    kb.adjust(1)
    await edit_callback_message(callback, text, reply_markup=kb.as_markup())
    await callback.answer()


@dp.callback_query(F.data == "clearcart")
async def clear_cart(callback: CallbackQuery):
    CART[callback.from_user.id] = []
    await edit_callback_message(callback, "🗑 Корзина очищена.", reply_markup=back_keyboard())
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
        "Реквизиты пока не настроены. Обратитесь в поддержку.",
    )
    total = sum(product["price"] for product in products)
    text = "✦ ОФОРМЛЕНИЕ ЗАКАЗА ✦\n\n"
    for product in products:
        text += f"• {product['name']} — {product['price']} ₽\n"
    text += f"\nИтого: {total} ₽\n\nРеквизиты для оплаты:\n{payment}\n\nПосле перевода нажмите кнопку оплаты."

    order_ids = []
    for product in products:
        order_ids.append(await db.create_order(user_id, product["id"]))
    CART[user_id] = []

    kb = InlineKeyboardBuilder()
    for order_id in order_ids:
        kb.button(text=f"✅ Я оплатил заказ №{order_id}", callback_data=f"paid:{order_id}")
    kb.button(text="🏠 Главное меню", callback_data="home")
    kb.adjust(1)
    await edit_callback_message(callback, text, reply_markup=kb.as_markup())
    await callback.answer("Заказ создан!")


@dp.callback_query(F.data.startswith("paid:"))
async def paid(callback: CallbackQuery):
    try:
        order_id = int(callback.data.split(":", 1)[1])
    except (ValueError, IndexError):
        await callback.answer("Некорректный заказ", show_alert=True)
        return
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
        f"🔔 ПРОВЕРКА ОПЛАТЫ\n\nЗаказ №{order_id}\n"
        f"Покупатель: {callback.from_user.id}\nТовар: {order['name']}\n"
        f"Сумма: {order['price']} ₽",
        reply_markup=kb.as_markup(),
    )
    await callback.message.answer("✅ Заявка на проверку оплаты отправлена администратору.")
    await callback.answer()


@dp.callback_query(F.data.startswith("approve:"))
async def approve(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    order_id = int(callback.data.split(":", 1)[1])
    order = await db.get_order(order_id)
    if not order or order["status"] != "Ожидает проверки оплаты":
        await callback.answer("Заказ уже обработан", show_alert=True)
        return
    await db.update_order(order_id, "Оплачен")
    await bot.send_message(order["user_id"], f"✅ Оплата заказа №{order_id} подтверждена!")
    await edit_callback_message(callback, f"✅ Заказ №{order_id} подтверждён.")
    await callback.answer()


@dp.callback_query(F.data.startswith("reject:"))
async def reject(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    order_id = int(callback.data.split(":", 1)[1])
    order = await db.get_order(order_id)
    if not order or order["status"] != "Ожидает проверки оплаты":
        await callback.answer("Заказ уже обработан", show_alert=True)
        return
    await db.update_order(order_id, "Оплата не подтверждена")
    await bot.send_message(
        order["user_id"],
        f"❌ Оплата заказа №{order_id} не подтверждена. Обратитесь в поддержку.",
    )
    await edit_callback_message(callback, f"❌ Заказ №{order_id} отклонён.")
    await callback.answer()


@dp.callback_query(F.data == "orders")
async def orders(callback: CallbackQuery):
    user_orders = await db.get_user_orders(callback.from_user.id)
    if not user_orders:
        text = "📦 У тебя пока нет заказов."
    else:
        text = "📦 МОИ ЗАКАЗЫ\n\n"
        for order in user_orders:
            text += f"№{order['id']} • {order['name']}\n{order['price']} ₽ • {order['status']}\n\n"
    await edit_callback_message(callback, text, reply_markup=back_keyboard())
    await callback.answer()


@dp.callback_query(F.data == "support")
async def support(callback: CallbackQuery):
    await edit_callback_message(callback, 
        "◈ ПОДДЕРЖКА AERO SHOP\n\nПо вопросам заказов нажмите кнопку ниже, чтобы связаться с администратором.",
        reply_markup=back_keyboard(),
    )
    await callback.answer()


@dp.callback_query(F.data == "profile")
async def profile(callback: CallbackQuery):
    user = callback.from_user
    username = f"@{user.username}" if user.username else "не указан"
    await edit_callback_message(callback, 
        "◇ ТВОЙ ПРОФИЛЬ\n\n"
        f"Имя: {user.full_name}\nИмя пользователя: {username}\nID: {user.id}",
        reply_markup=back_keyboard(),
    )
    await callback.answer()


@dp.callback_query(F.data == "rules")
async def rules(callback: CallbackQuery):
    await edit_callback_message(callback, 
        "▤ ПРАВИЛА AERO SHOP\n\n"
        "1. Перед оплатой проверьте название и стоимость товара.\n"
        "2. Заказ передаётся в работу после проверки оплаты администратором.\n"
        "3. Не отправляйте платёжные данные и коды доступа посторонним.\n"
        "4. По вопросам заказа обращайтесь в поддержку.",
        reply_markup=back_keyboard(),
    )
    await callback.answer()


@dp.callback_query(F.data == "faq")
async def faq(callback: CallbackQuery):
    await edit_callback_message(callback, 
        "? ЧАСТЫЕ ВОПРОСЫ\n\n"
        "Как купить товар? Откройте каталог, выберите товар и добавьте его в корзину.\n\n"
        "Как оплатить? При оформлении заказа бот покажет реквизиты.\n\n"
        "Когда заказ будет подтверждён? После ручной проверки администратором.",
        reply_markup=back_keyboard(),
    )
    await callback.answer()


@dp.callback_query(F.data == "about")
async def about(callback: CallbackQuery):
    await edit_callback_message(callback, 
        "✧ AERO SHOP\n\nМагазин цифровых товаров и подписок.\nУдобный каталог, оформление заказов и ручная проверка оплаты.",
        reply_markup=back_keyboard(),
    )
    await callback.answer()


@dp.callback_query(F.data == "language")
async def language(callback: CallbackQuery):
    await callback.answer("Пока доступен русский язык.", show_alert=True)


@dp.callback_query(F.data == "admin")
async def admin(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    await edit_callback_message(callback, "✦ AERO ADMIN ✦\n\nПанель управления магазином:", reply_markup=admin_keyboard())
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
    await state.update_data(name=(message.text or "").strip())
    await state.set_state(AddProduct.description)
    await message.answer("Введите описание товара:")


@dp.message(AddProduct.description)
async def add_description(message: Message, state: FSMContext):
    await state.update_data(description=(message.text or "").strip())
    await state.set_state(AddProduct.price)
    await message.answer("Введите цену товара в рублях:")


@dp.message(AddProduct.price)
async def add_price(message: Message, state: FSMContext):
    try:
        price = int((message.text or "").strip())
        if price <= 0:
            raise ValueError
    except ValueError:
        await message.answer("Введите положительное целое число.")
        return
    await state.update_data(price=price)
    categories = await db.get_categories()
    kb = InlineKeyboardBuilder()
    for category in categories:
        kb.button(text=f"{category['icon']} {category['name']}", callback_data=f"choosecat:{category['id']}")
    kb.adjust(1)
    await state.set_state(AddProduct.category)
    await message.answer("Выберите категорию товара:", reply_markup=kb.as_markup())


@dp.callback_query(F.data.startswith("choosecat:"))
async def choose_category(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    category_id = int(callback.data.split(":", 1)[1])
    categories = await db.get_categories()
    category = next((item for item in categories if item["id"] == category_id), None)
    if not category:
        await callback.answer("Категория не найдена", show_alert=True)
        return
    await state.update_data(category=category["name"])
    await state.set_state(AddProduct.photo)
    await callback.message.answer("Отправьте фото товара или напишите /skip, чтобы пропустить.")
    await callback.answer()


@dp.message(AddProduct.photo, F.photo)
async def add_photo(message: Message, state: FSMContext):
    data = await state.get_data()
    await db.add_product(data["name"], data["description"], data["price"], data["category"], message.photo[-1].file_id)
    await state.clear()
    await message.answer("✅ Товар успешно добавлен!", reply_markup=admin_keyboard())


@dp.message(AddProduct.photo, F.text == "/skip")
async def skip_photo(message: Message, state: FSMContext):
    data = await state.get_data()
    await db.add_product(data["name"], data["description"], data["price"], data["category"], None)
    await state.clear()
    await message.answer("✅ Товар добавлен без фотографии!", reply_markup=admin_keyboard())


@dp.callback_query(F.data == "admin_categories")
async def admin_categories(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    categories = await db.get_categories()
    kb = InlineKeyboardBuilder()
    for category in categories:
        kb.button(text=f"🗑 Скрыть: {category['name']}", callback_data=f"hidecat:{category['id']}")
    kb.button(text="➕ Новая категория", callback_data="newcat")
    kb.button(text="⬅️ Назад", callback_data="admin")
    kb.adjust(1)
    await edit_callback_message(callback, "📂 УПРАВЛЕНИЕ КАТЕГОРИЯМИ", reply_markup=kb.as_markup())
    await callback.answer()


@dp.callback_query(F.data.startswith("hidecat:"))
async def hide_category(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    category_id = int(callback.data.split(":", 1)[1])
    await db.delete_category(category_id)
    await callback.answer("Категория скрыта")
    await admin_categories(callback)


@dp.callback_query(F.data == "newcat")
async def new_category(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    await state.clear()
    await state.set_state(AddCategory.name)
    await callback.message.answer("Введите название новой категории:")
    await callback.answer()


@dp.message(AddCategory.name)
async def category_name(message: Message, state: FSMContext):
    name = (message.text or "").strip()
    if not name:
        await message.answer("Название не должно быть пустым. Введите название:")
        return
    await state.update_data(name=name)
    await state.set_state(AddCategory.icon)
    await message.answer("Введите короткий символ для кнопки категории, например ✦ или ◆:")


@dp.message(AddCategory.icon)
async def category_icon(message: Message, state: FSMContext):
    icon = (message.text or "").strip() or "✦"
    await state.update_data(icon=icon)
    await state.set_state(AddCategory.photo)
    await message.answer("Теперь отправьте изображение категории. Или напишите /skip.")


@dp.message(AddCategory.photo, F.photo)
async def category_photo_new(message: Message, state: FSMContext):
    data = await state.get_data()
    try:
        await db.add_category(data["name"], data["icon"], message.photo[-1].file_id)
    except Exception:
        logger.exception("Не удалось добавить категорию")
        await message.answer("Не удалось создать категорию. Возможно, такое название уже существует.")
        await state.clear()
        return
    await state.clear()
    await message.answer("✅ Категория создана с фотографией!", reply_markup=admin_keyboard())


@dp.message(AddCategory.photo, F.text == "/skip")
async def category_photo_skip(message: Message, state: FSMContext):
    data = await state.get_data()
    try:
        await db.add_category(data["name"], data["icon"], None)
    except Exception:
        logger.exception("Не удалось добавить категорию")
        await message.answer("Не удалось создать категорию. Возможно, такое название уже существует.")
        await state.clear()
        return
    await state.clear()
    await message.answer("✅ Категория создана!", reply_markup=admin_keyboard())


@dp.callback_query(F.data == "admin_category_photos")
async def admin_category_photos(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    categories = await db.get_categories()
    kb = InlineKeyboardBuilder()
    for category in categories:
        kb.button(text=f"🖼 {category['name']}", callback_data=f"setcatphoto:{category['id']}")
    kb.button(text="⬅️ Назад", callback_data="admin")
    kb.adjust(1)
    await edit_callback_message(callback, "Выберите категорию, для которой хотите загрузить или заменить изображение:", reply_markup=kb.as_markup())
    await callback.answer()


@dp.callback_query(F.data.startswith("setcatphoto:"))
async def set_category_photo_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    category_id = int(callback.data.split(":", 1)[1])
    await state.clear()
    await state.update_data(category_id=category_id)
    await state.set_state(CategoryPhoto.photo)
    await callback.message.answer("Отправьте фотографию для этой категории:")
    await callback.answer()


@dp.message(CategoryPhoto.photo, F.photo)
async def save_category_photo(message: Message, state: FSMContext):
    data = await state.get_data()
    categories = await db.get_categories()
    category = next((item for item in categories if item["id"] == data["category_id"]), None)
    if not category:
        await state.clear()
        await message.answer("Категория не найдена.")
        return
    await db.update_category(category["id"], category["name"], category["icon"], message.photo[-1].file_id)
    await state.clear()
    await message.answer("✅ Изображение категории сохранено!", reply_markup=admin_keyboard())


@dp.callback_query(F.data == "admin_banner")
async def admin_banner(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    await state.clear()
    await state.set_state(ShopBanner.media)
    await callback.message.answer("Отправьте фото или GIF для заставки главного меню. GIF отправляйте как анимацию, не как документ.")
    await callback.answer()


@dp.message(ShopBanner.media, F.photo)
async def save_shop_banner_photo(message: Message, state: FSMContext):
    await db.set_setting("shop_banner", f"photo:{message.photo[-1].file_id}")
    await state.clear()
    await message.answer("✅ Фото главного меню сохранено!", reply_markup=admin_keyboard())


@dp.message(ShopBanner.media, F.animation)
async def save_shop_banner_animation(message: Message, state: FSMContext):
    await db.set_setting("shop_banner", f"animation:{message.animation.file_id}")
    await state.clear()
    await message.answer("✅ GIF-заставка главного меню сохранена!", reply_markup=admin_keyboard())


@dp.message(ShopBanner.media)
async def invalid_shop_banner(message: Message):
    await message.answer("Пожалуйста, отправьте фотографию или GIF-анимацию.")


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
        for product in products:
            text += f"№{product['id']} — {product['name']} — {product['price']} ₽\n"
    await edit_callback_message(callback, text, reply_markup=back_keyboard("admin"))
    await callback.answer()


@dp.callback_query(F.data == "admin_payment")
async def admin_payment(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    await state.set_state(PaymentSettings.details)
    await callback.message.answer("💳 Отправьте новые реквизиты оплаты одним сообщением:")
    await callback.answer()


@dp.message(PaymentSettings.details)
async def save_payment(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await state.clear()
        return
    details = (message.text or "").strip()
    if not details:
        await message.answer("Отправьте реквизиты обычным текстовым сообщением.")
        return
    await db.set_setting("payment_details", details)
    await state.clear()
    await message.answer("✅ Реквизиты сохранены!", reply_markup=admin_keyboard())


@dp.callback_query(F.data == "admin_orders")
async def admin_orders(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    all_orders = await db.get_all_orders()
    if not all_orders:
        text = "📦 Заказов пока нет."
    else:
        text = "📦 ВСЕ ЗАКАЗЫ AERO SHOP\n\n"
        for order in all_orders:
            text += (
                f"№{order['id']} — {order['name']}\n"
                f"{order['price']} ₽ — {order['status']}\n"
                f"Покупатель: {order['user_id']}\n──────────────\n"
            )
    await edit_callback_message(callback, text, reply_markup=back_keyboard("admin"))
    await callback.answer()


@dp.callback_query(F.data == "admin_stats")
async def admin_stats(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    all_orders = await db.get_all_orders()
    paid_orders = [order for order in all_orders if order["status"] == "Оплачен"]
    revenue = sum(order["price"] for order in paid_orders)
    waiting = sum(1 for order in all_orders if order["status"] == "Ожидает проверки оплаты")
    text = (
        "📊 СТАТИСТИКА AERO SHOP\n\n"
        f"📦 Всего заказов: {len(all_orders)}\n"
        f"✅ Оплачено: {len(paid_orders)}\n"
        f"⏳ На проверке: {waiting}\n"
        f"💰 Выручка по подтверждённым заказам: {revenue} ₽"
    )
    await edit_callback_message(callback, text, reply_markup=back_keyboard("admin"))
    await callback.answer()


async def main():
    await db.init_db()
    await seed_categories()
    logger.info("AERO SHOP запущен")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
