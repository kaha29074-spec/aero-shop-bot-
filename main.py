
import asyncio
import os
import logging

from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart
from aiogram.types import Message, CallbackQuery
from aiogram.utils.keyboard import InlineKeyboardBuilder
from dotenv import load_dotenv

import database as db

load_dotenv()

TOKEN = os.getenv("BOT_TOKEN")
ADMIN_ID = 8507313456

logging.basicConfig(level=logging.INFO)

bot = Bot(token=TOKEN)
dp = Dispatcher()


def main_menu(user_id):
    kb = InlineKeyboardBuilder()
    kb.button(text="🛍 Каталог товаров", callback_data="catalog")
    kb.button(text="📦 Мои заказы", callback_data="orders")
    kb.button(text="💬 Поддержка", callback_data="support")

    if user_id == ADMIN_ID:
        kb.button(text="⚙️ Админ-панель", callback_data="admin")

    kb.adjust(1)
    return kb.as_markup()


@dp.message(CommandStart())
async def start(message: Message):
    await message.answer(
        "✦ AERO SHOP ✦\n\n"
        "Добро пожаловать в наш магазин!\n"
        "Выбирай товары и оформляй заказы.",
        reply_markup=main_menu(message.from_user.id)
    )


@dp.callback_query(F.data == "home")
async def home(callback: CallbackQuery):
    await callback.message.edit_text(
        "✦ AERO SHOP ✦\n\nГлавное меню",
        reply_markup=main_menu(callback.from_user.id)
    )
    await callback.answer()


@dp.callback_query(F.data == "catalog")
async def catalog(callback: CallbackQuery):
    products = await db.get_products()
    kb = InlineKeyboardBuilder()

    if not products:
        await callback.message.edit_text(
            "🛍 Каталог пока пуст.\nЗагляни немного позже.",
            reply_markup=back_button()
        )
    else:
        for product in products:
            kb.button(
                text=f"{product['name']} • {product['price']} ₽",
                callback_data=f"product:{product['id']}"
            )
        kb.button(text="⬅️ Назад", callback_data="home")
        kb.adjust(1)

        await callback.message.edit_text(
            "🛍 КАТАЛОГ AERO SHOP\n\nВыбери товар:",
            reply_markup=kb.as_markup()
        )

    await callback.answer()


def back_button():
    kb = InlineKeyboardBuilder()
    kb.button(text="⬅️ Назад", callback_data="home")
    return kb.as_markup()


@dp.callback_query(F.data.startswith("product:"))
async def product_detail(callback: CallbackQuery):
    product_id = int(callback.data.split(":")[1])
    products = await db.get_products()
    product = next((p for p in products if p["id"] == product_id), None)

    if not product:
        await callback.answer("Товар не найден", show_alert=True)
        return

    kb = InlineKeyboardBuilder()
    kb.button(
        text="🛒 Оформить заказ",
        callback_data=f"buy:{product_id}"
    )
    kb.button(text="⬅️ В каталог", callback_data="catalog")
    kb.adjust(1)

    await callback.message.edit_text(
        f"✦ {product['name']} ✦\n\n"
        f"{product['description']}\n\n"
        f"💳 Цена: {product['price']} ₽",
        reply_markup=kb.as_markup()
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("buy:"))
async def buy_product(callback: CallbackQuery):
    product_id = int(callback.data.split(":")[1])
    product = await db.get_product(product_id)

    if not product:
        await callback.answer("Товар недоступен", show_alert=True)
        return

    order_id = await db.create_order(
        callback.from_user.id,
        product_id
    )

    kb = InlineKeyboardBuilder()
    kb.button(
        text="💳 Я оплатил",
        callback_data=f"paid:{order_id}"
    )
    kb.button(text="🏠 Главное меню", callback_data="home")
    kb.adjust(1)

    payment_details = await db.get_setting(
        "payment_details",
        "Реквизиты пока не настроены. Обратитесь к администратору."
    )

    await callback.message.edit_text(
        f"📦 ЗАКАЗ №{order_id}\n\n"
        f"Товар: {product['name']}\n"
        f"Сумма: {product['price']} ₽\n\n"
        f"💳 Реквизиты для оплаты:\n{payment_details}\n\n"
        "После перевода нажми «Я оплатил».\n"
        "Оплата будет проверена администратором.",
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
        await callback.answer("Этот заказ уже обрабатывается.", show_alert=True)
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

    await callback.message.edit_text(
        "✅ Информация об оплате отправлена администратору.\n"
        "Ожидай проверки."
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("approve:"))
async def approve(callback: CallbackQuery):
    if callback.from_user.id != ADMIN_ID:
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
        f"✅ Заказ №{order_id}: оплата подтверждена."
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("reject:"))
async def reject(callback: CallbackQuery):
    if callback.from_user.id != ADMIN_ID:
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
        "Обратись в поддержку."
    )

    await callback.message.edit_text(
        f"❌ Заказ №{order_id}: оплата отклонена."
    )
    await callback.answer()


@dp.callback_query(F.data == "orders")
async def orders(callback: CallbackQuery):
    orders_list = await db.get_user_orders(callback.from_user.id)

    if not orders_list:
        text = "📦 У тебя пока нет заказов."
    else:
        text = "📦 ТВОИ ЗАКАЗЫ\n\n"
        for order in orders_list:
            text += (
                f"№{order['id']} • {order['name']}\n"
                f"{order['price']} ₽ • {order['status']}\n\n"
            )

    await callback.message.edit_text(text, reply_markup=back_button())
    await callback.answer()


@dp.callback_query(F.data == "support")
async def support(callback: CallbackQuery):
    await callback.message.edit_text(
        "💬 Поддержка AERO SHOP\n\n"
        "По вопросам заказов обратись к администратору.",
        reply_markup=back_button()
    )
    await callback.answer()


@dp.callback_query(F.data == "admin")
async def admin(callback: CallbackQuery):
    if callback.from_user.id != ADMIN_ID:
        await callback.answer("Нет доступа", show_alert=True)
        return

    kb = InlineKeyboardBuilder()
    kb.button(text="➕ Добавить товар", callback_data="admin_add")
    kb.button(text="📦 Все заказы", callback_data="admin_orders")
    kb.button(text="🛍 Все товары", callback_data="catalog")
    kb.button(text="🏠 Главное меню", callback_data="home")
    kb.adjust(1)

    await callback.message.edit_text(
        "⚙️ AERO ADMIN\n\nПанель управления магазином:",
        reply_markup=kb.as_markup()
    )
    await callback.answer()


@dp.callback_query(F.data == "admin_orders")
async def admin_orders(callback: CallbackQuery):
    if callback.from_user.id != ADMIN_ID:
        await callback.answer("Нет доступа", show_alert=True)
        return

    all_orders = await db.get_all_orders()

    if not all_orders:
        text = "📦 Заказов пока нет."
    else:
        text = "📦 ВСЕ ЗАКАЗЫ\n\n"
        for order in all_orders:
            text += (
                f"№{order['id']} • {order['name']}\n"
                f"Покупатель: {order['user_id']}\n"
                f"{order['price']} ₽ • {order['status']}\n\n"
            )

    await callback.message.edit_text(text, reply_markup=back_button())
    await callback.answer()


@dp.callback_query(F.data == "admin_add")
async def admin_add(callback: CallbackQuery):
    if callback.from_user.id != ADMIN_ID:
        await callback.answer("Нет доступа", show_alert=True)
        return

    await callback.message.edit_text(
        "Добавление товаров подключим следующим этапом.",
        reply_markup=back_button()
    )
    await callback.answer()


async def main():
    if not TOKEN:
        raise RuntimeError("Не задан BOT_TOKEN в переменных окружения")

    await db.init_db()
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
