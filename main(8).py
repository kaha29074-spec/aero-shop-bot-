import asyncio
import logging
import os
import html
import json
import re
import aiosqlite
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

from dotenv import load_dotenv
from aiogram import Bot, Dispatcher, F
from aiogram.exceptions import TelegramForbiddenError
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.base import BaseStorage, StorageKey
from aiogram.types import Message, CallbackQuery, ReplyKeyboardMarkup, KeyboardButton, InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder


BUTTON_STYLES = {
    "catalog": "primary",
    "topup": "success",
    "prize": "primary",
    "buy_now": "success",
    "add_cart": "primary",
    "checkout": "success",
    "clear_cart": "danger",
    "pay_wallet": "success",
    "pay_manual": "primary",
    "approve": "success",
    "reject": "danger",
}


def make_reply_btn(text, style_key=None):
    """Создаёт reply-кнопку с поддержкой style в новых версиях aiogram."""
    style = BUTTON_STYLES.get(style_key) if style_key else None
    if style:
        try:
            return KeyboardButton(text=text, style=style)
        except TypeError:
            pass
    return KeyboardButton(text=text)


def make_inline_btn(text, callback_data, style_key=None):
    """Создаёт inline-кнопку; на старом aiogram безопасно убирает style."""
    style = BUTTON_STYLES.get(style_key) if style_key else None
    if style:
        try:
            return InlineKeyboardButton(text=text, callback_data=callback_data, style=style)
        except TypeError:
            pass
    return InlineKeyboardButton(text=text, callback_data=callback_data)


load_dotenv()
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("aero_shop")
TOKEN = os.getenv("BOT_TOKEN")
ADMIN_ID = int(os.getenv("ADMIN_ID", "8507313456"))
ADMIN_IDS = {ADMIN_ID}
for _raw_admin in os.getenv("ADMIN_IDS", "").split(","):
    try:
        if _raw_admin.strip():
            ADMIN_IDS.add(int(_raw_admin.strip()))
    except ValueError:
        logger.warning("Некорректный ID в ADMIN_IDS: %r", _raw_admin)
DB_PATH = os.getenv("DB_PATH", "aero_shop.db")
SITE_URL = os.getenv("SITE_URL", "").strip()

import database as db
# database.py captures DB_PATH on import; keep both modules on the same file.
db.DB_PATH = DB_PATH

if not TOKEN:
    raise RuntimeError("Не найден BOT_TOKEN в Variables Railway.")

bot = Bot(token=TOKEN)


class SQLiteFSMStorage(BaseStorage):
    """Хранит состояния диалогов и данные форм в той же постоянной SQLite-базе."""
    def __init__(self, path: str):
        self.path = path

    @staticmethod
    def _key(key: StorageKey) -> str:
        parts = (
            getattr(key, "bot_id", 0), getattr(key, "chat_id", 0),
            getattr(key, "user_id", 0), getattr(key, "thread_id", None),
            getattr(key, "business_connection_id", None), getattr(key, "destiny", "default"),
        )
        return json.dumps(parts, ensure_ascii=False, separators=(",", ":"))

    async def _ensure(self, conn):
        await conn.execute("""CREATE TABLE IF NOT EXISTS shop_fsm_storage (
            storage_key TEXT PRIMARY KEY,
            state TEXT,
            data_json TEXT NOT NULL DEFAULT '{}',
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )""")

    async def set_state(self, key: StorageKey, state=None) -> None:
        value = state.state if hasattr(state, "state") else state
        async with aiosqlite.connect(self.path, timeout=30) as conn:
            await conn.execute("PRAGMA busy_timeout=30000")
            await self._ensure(conn)
            await conn.execute(
                "INSERT INTO shop_fsm_storage(storage_key,state) VALUES(?,?) "
                "ON CONFLICT(storage_key) DO UPDATE SET state=excluded.state, updated_at=CURRENT_TIMESTAMP",
                (self._key(key), value),
            )
            await conn.commit()

    async def get_state(self, key: StorageKey):
        async with aiosqlite.connect(self.path, timeout=30) as conn:
            await self._ensure(conn)
            cur = await conn.execute("SELECT state FROM shop_fsm_storage WHERE storage_key=?", (self._key(key),))
            row = await cur.fetchone()
            return row[0] if row else None

    async def set_data(self, key: StorageKey, data: dict) -> None:
        payload = json.dumps(data or {}, ensure_ascii=False)
        async with aiosqlite.connect(self.path, timeout=30) as conn:
            await conn.execute("PRAGMA busy_timeout=30000")
            await self._ensure(conn)
            await conn.execute(
                "INSERT INTO shop_fsm_storage(storage_key,data_json) VALUES(?,?) "
                "ON CONFLICT(storage_key) DO UPDATE SET data_json=excluded.data_json, updated_at=CURRENT_TIMESTAMP",
                (self._key(key), payload),
            )
            await conn.commit()

    async def get_data(self, key: StorageKey) -> dict:
        async with aiosqlite.connect(self.path, timeout=30) as conn:
            await self._ensure(conn)
            cur = await conn.execute("SELECT data_json FROM shop_fsm_storage WHERE storage_key=?", (self._key(key),))
            row = await cur.fetchone()
            if not row:
                return {}
            try:
                data = json.loads(row[0])
                return data if isinstance(data, dict) else {}
            except (TypeError, ValueError, json.JSONDecodeError):
                logger.exception("Повреждены данные FSM для ключа %s", self._key(key))
                return {}

    async def close(self) -> None:
        return None


dp = Dispatcher(storage=SQLiteFSMStorage(DB_PATH))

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


class ProductSearch(StatesGroup):
    query = State()


class OrderReceipt(StatesGroup):
    proof = State()

class PromoCreate(StatesGroup):
    code = State()
    discount = State()
    limit = State()

class Marketing(StatesGroup):
    content = State()

class ManualDelivery(StatesGroup):
    payload = State()

class UserSearch(StatesGroup):
    query = State()

class BalanceEdit(StatesGroup):
    amount = State()

class ReferralSettings(StatesGroup):
    percent = State()

class ProductEdit(StatesGroup):
    price = State()
    description = State()


def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS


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


@asynccontextmanager
async def get_conn(immediate=False):
    """Открывает короткое SQLite-соединение с единым busy_timeout."""
    conn = await aiosqlite.connect(DB_PATH, timeout=5)
    conn.row_factory = aiosqlite.Row
    try:
        await conn.execute("PRAGMA busy_timeout=5000")
        if immediate:
            await conn.execute("BEGIN IMMEDIATE")
        yield conn
        if conn.in_transaction:
            await conn.commit()
    except Exception:
        if conn.in_transaction:
            await conn.rollback()
        raise
    finally:
        await conn.close()


async def extra_db(sql, params=(), fetch=False, many=False):
    async with get_conn() as conn:
        cur = await conn.execute(sql, params)
        if many:
            return [dict(x) for x in await cur.fetchall()]
        if fetch:
            row = await cur.fetchone()
            return dict(row) if row else None
        return cur.lastrowid


async def approve_topup_atomic(topup_id):
    """Однократно меняет статус заявки и зачисляет деньги в одной транзакции."""
    async with aiosqlite.connect(DB_PATH, timeout=30) as conn:
        await conn.execute("PRAGMA busy_timeout=30000")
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
        CREATE TABLE IF NOT EXISTS shop_fsm_storage (
            storage_key TEXT PRIMARY KEY,
            state TEXT,
            data_json TEXT NOT NULL DEFAULT '{}',
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS shop_favorites (
            user_id INTEGER NOT NULL,
            product_id INTEGER NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(user_id, product_id)
        );
        CREATE INDEX IF NOT EXISTS idx_shop_orders_user_created
            ON orders(user_id, created_at);
        CREATE TABLE IF NOT EXISTS shop_topups (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            amount INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            proof TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS idx_shop_topups_status_created
            ON shop_topups(status, created_at);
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
        await conn.executescript("""
        CREATE TABLE IF NOT EXISTS shop_cart (
            user_id INTEGER NOT NULL,
            product_id INTEGER NOT NULL,
            quantity INTEGER NOT NULL DEFAULT 1 CHECK(quantity > 0),
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(user_id, product_id)
        );
        CREATE TABLE IF NOT EXISTS shop_cart_promos (
            user_id INTEGER PRIMARY KEY,
            code TEXT NOT NULL,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS shop_order_reserves (
            order_id INTEGER PRIMARY KEY,
            product_id INTEGER NOT NULL,
            mode TEXT NOT NULL,
            expires_at TIMESTAMP NOT NULL
        );
        CREATE TABLE IF NOT EXISTS shop_order_meta (
            order_id INTEGER PRIMARY KEY,
            final_price INTEGER NOT NULL,
            promo_code TEXT,
            proof TEXT
        );
        CREATE TABLE IF NOT EXISTS shop_promos (
            code TEXT PRIMARY KEY,
            discount_percent INTEGER NOT NULL,
            max_uses INTEGER NOT NULL,
            used_count INTEGER NOT NULL DEFAULT 0,
            active INTEGER NOT NULL DEFAULT 1
        );
        CREATE TABLE IF NOT EXISTS shop_promo_uses (
            user_id INTEGER NOT NULL,
            code TEXT NOT NULL,
            used_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(user_id, code)
        );
        CREATE TABLE IF NOT EXISTS shop_referral_bonuses (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id INTEGER NOT NULL UNIQUE,
            referrer_id INTEGER NOT NULL,
            invited_id INTEGER NOT NULL,
            amount INTEGER NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS shop_marketing_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            admin_id INTEGER NOT NULL,
            sent INTEGER NOT NULL DEFAULT 0,
            failed INTEGER NOT NULL DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS shop_manual_deliveries (
            order_id INTEGER PRIMARY KEY,
            admin_id INTEGER NOT NULL,
            payload TEXT NOT NULL,
            delivered_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        """)
        # Guarded migrations: existing data and tables remain untouched.
        cols = {r[1] for r in await (await conn.execute("PRAGMA table_info(shop_users)")).fetchall()}
        if "referrer_id" not in cols:
            await conn.execute("ALTER TABLE shop_users ADD COLUMN referrer_id INTEGER")
        cols = {r[1] for r in await (await conn.execute("PRAGMA table_info(shop_manual_stock)")).fetchall()}
        if "reserved" not in cols:
            await conn.execute("ALTER TABLE shop_manual_stock ADD COLUMN reserved INTEGER NOT NULL DEFAULT 0")
        try:
            await conn.execute("ALTER TABLE shop_inventory_mode ADD COLUMN delivery_mode TEXT NOT NULL DEFAULT 'auto'")
        except Exception:
            pass
        await conn.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('ref_percent','5')")
        await conn.commit()


async def get_cart(user_id: int):
    rows = await extra_db(
        "SELECT product_id, quantity FROM shop_cart WHERE user_id=? ORDER BY product_id",
        (user_id,), many=True
    )
    return [int(row["product_id"]) for row in rows
            for _ in range(max(1, int(row["quantity"]))) ]


async def set_cart(user_id: int, items):
    safe_items = [int(x) for x in items if str(x).isdigit() and int(x) > 0]
    counts = {}
    for pid in safe_items:
        counts[pid] = counts.get(pid, 0) + 1
    async with aiosqlite.connect(DB_PATH, timeout=30) as conn:
        await conn.execute("PRAGMA busy_timeout=5000")
        await conn.execute("BEGIN IMMEDIATE")
        await conn.execute("DELETE FROM shop_cart WHERE user_id=?", (user_id,))
        if counts:
            await conn.executemany(
                "INSERT INTO shop_cart(user_id,product_id,quantity) VALUES(?,?,?)",
                [(user_id, pid, qty) for pid, qty in counts.items()]
            )
        await conn.commit()


async def claim_order_status(order_id: int, old_status: str, new_status: str) -> bool:
    async with aiosqlite.connect(DB_PATH, timeout=30) as conn:
        await conn.execute("PRAGMA busy_timeout=30000")
        await conn.execute("BEGIN IMMEDIATE")
        cur = await conn.execute(
            "UPDATE orders SET status=? WHERE id=? AND status=?",
            (new_status, order_id, old_status),
        )
        await conn.commit()
        return cur.rowcount == 1


async def reject_topup_atomic(topup_id: int):
    async with aiosqlite.connect(DB_PATH, timeout=30) as conn:
        await conn.execute("PRAGMA busy_timeout=30000")
        await conn.execute("BEGIN IMMEDIATE")
        cur = await conn.execute(
            "UPDATE shop_topups SET status='rejected' WHERE id=? AND status='pending'",
            (topup_id,),
        )
        await conn.commit()
        return cur.rowcount == 1


async def create_wallet_orders_atomic(user_id: int, product_ids):
    """Списание баланса, создание заказов и резерв товара — одна SQLite-транзакция."""
    product_ids = [int(x) for x in product_ids]
    if not product_ids:
        return None
    created = []
    async with aiosqlite.connect(DB_PATH, timeout=30) as conn:
        conn.row_factory = aiosqlite.Row
        await conn.execute("PRAGMA busy_timeout=30000")
        await conn.execute("BEGIN IMMEDIATE")
        try:
            cur = await conn.execute(
                "SELECT product_id, quantity FROM shop_cart WHERE user_id=? ORDER BY product_id",
                (user_id,),
            )
            cart_rows = await cur.fetchall()
            saved_cart = [int(row["product_id"]) for row in cart_rows
                          for _ in range(max(1, int(row["quantity"]))) ]
            if saved_cart != product_ids:
                raise ValueError("Корзина уже изменилась или заказ оформлен. Обновите корзину")
            cur = await conn.execute("SELECT balance FROM shop_users WHERE user_id=?", (user_id,))
            wallet = await cur.fetchone()
            if not wallet:
                raise ValueError("Профиль пользователя не найден")
            total = 0
            products = []
            for pid in product_ids:
                cur = await conn.execute("SELECT id, name, price, active FROM products WHERE id=?", (pid,))
                product = await cur.fetchone()
                if not product or not product["active"]:
                    raise ValueError("Один из товаров больше недоступен")
                total += int(product["price"])
                products.append(dict(product))
            subtotal = total
            promo_code = None
            discount_percent = 0
            promo_link = await (await conn.execute("SELECT code FROM shop_cart_promos WHERE user_id=?", (user_id,))).fetchone()
            if promo_link:
                promo_code = promo_link["code"]
                promo_row = await (await conn.execute("SELECT * FROM shop_promos WHERE code=? AND active=1", (promo_code,))).fetchone()
                already_used = await (await conn.execute("SELECT 1 FROM shop_promo_uses WHERE user_id=? AND code=?", (user_id, promo_code))).fetchone()
                if promo_row and not already_used and int(promo_row["used_count"]) < int(promo_row["max_uses"]):
                    discount_percent = int(promo_row["discount_percent"])
                else:
                    promo_code = None
            discount_amount = subtotal * discount_percent // 100
            total = subtotal - discount_amount
            if int(wallet["balance"]) < total:
                raise ValueError("Недостаточно средств с учётом скидки")

            # Проверка и списание остатков внутри той же транзакции.
            cumulative_price = 0
            cumulative_discount = 0
            for product in products:
                pid = product["id"]
                cur = await conn.execute("SELECT enabled, delivery_mode FROM shop_inventory_mode WHERE product_id=?", (pid,))
                mode_row = await cur.fetchone()
                inventory_id = None
                payload = None
                if mode_row and int(mode_row["enabled"]):
                    if mode_row["delivery_mode"] == "manual":
                        cur = await conn.execute(
                            "UPDATE shop_manual_stock SET quantity=quantity-1 WHERE product_id=? AND quantity-reserved>=1", (pid,)
                        )
                        if cur.rowcount != 1:
                            raise ValueError(f"Товар «{product['name']}» закончился")
                    else:
                        cur = await conn.execute(
                            "SELECT id, payload FROM shop_inventory WHERE product_id=? AND status='available' ORDER BY id LIMIT 1", (pid,)
                        )
                        item = await cur.fetchone()
                        if not item:
                            raise ValueError(f"Товар «{product['name']}» закончился")
                        inventory_id, payload = item["id"], item["payload"]
                else:
                    cur = await conn.execute("SELECT available FROM shop_stock WHERE product_id=?", (pid,))
                    legacy = await cur.fetchone()
                    if legacy and not int(legacy["available"]):
                        raise ValueError(f"Товар «{product['name']}» закончился")

                cur = await conn.execute(
                    "INSERT INTO orders(user_id, product_id, status) VALUES(?,?,'Оплачен')",
                    (user_id, pid),
                )
                oid = cur.lastrowid
                if inventory_id is not None:
                    cur = await conn.execute(
                        "UPDATE shop_inventory SET status='sold', order_id=?, sold_at=CURRENT_TIMESTAMP "
                        "WHERE id=? AND status='available'", (oid, inventory_id)
                    )
                    if cur.rowcount != 1:
                        raise ValueError(f"Не удалось зарезервировать товар «{product['name']}»")
                    await conn.execute(
                        "INSERT INTO shop_deliveries(order_id, product_id, inventory_id, user_id, payload, sent) "
                        "VALUES(?,?,?,?,?,0)", (oid, pid, inventory_id, user_id, payload)
                    )
                next_cumulative = cumulative_price + int(product["price"])
                item_discount = (next_cumulative * discount_percent // 100) - cumulative_discount
                cumulative_price = next_cumulative
                cumulative_discount += item_discount
                item_final = int(product["price"]) - item_discount
                await conn.execute(
                    "INSERT OR REPLACE INTO shop_order_meta(order_id,final_price,promo_code) VALUES(?,?,?)",
                    (oid, item_final, promo_code)
                )
                created.append({"id": oid, "product_id": pid, "name": product["name"], "price": item_final,
                                "manual": bool(mode_row and int(mode_row["enabled"]) and mode_row["delivery_mode"] == "manual"),
                                "auto_reserved": inventory_id is not None})

            if promo_code:
                await conn.execute("INSERT OR IGNORE INTO shop_promo_uses(user_id,code) VALUES(?,?)", (user_id, promo_code))
                await conn.execute("UPDATE shop_promos SET used_count=used_count+1 WHERE code=?", (promo_code,))
            await conn.execute("DELETE FROM shop_cart_promos WHERE user_id=?", (user_id,))
            cur = await conn.execute(
                "UPDATE shop_users SET balance=balance-? WHERE user_id=? AND balance>=?",
                (total, user_id, total),
            )
            if cur.rowcount != 1:
                raise ValueError("Баланс изменился. Повторите покупку")
            await conn.execute("DELETE FROM shop_cart WHERE user_id=?", (user_id,))
            await conn.commit()
            return {"orders": created, "total": total}
        except Exception:
            await conn.rollback()
            raise


async def register_user(user, referrer_id=None):
    existed = await extra_db("SELECT user_id FROM shop_users WHERE user_id=?", (user.id,), fetch=True)
    await extra_db("""
        INSERT INTO shop_users(user_id, full_name, username)
        VALUES(?,?,?)
        ON CONFLICT(user_id) DO UPDATE SET
        full_name=excluded.full_name, username=excluded.username
    """, (user.id, user.full_name or "", user.username or ""))
    if not existed and referrer_id and referrer_id != user.id:
        await extra_db(
            "UPDATE shop_users SET referrer_id=? WHERE user_id=? AND referrer_id IS NULL",
            (int(referrer_id), user.id)
        )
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


async def order_needs_manual_delivery_button(order):
    status = str(order["status"])
    if status not in ("Оплачен", "Оплачен — ожидает выдачи"):
        return False
    if status == "Оплачен — ожидает выдачи":
        return True
    mode_row = await extra_db(
        "SELECT m.delivery_mode FROM orders o "
        "LEFT JOIN shop_inventory_mode m ON m.product_id=o.product_id "
        "WHERE o.id=?",
        (int(order["id"]),), fetch=True
    )
    return bool(mode_row and mode_row["delivery_mode"] == "manual")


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
            "SELECT quantity,reserved FROM shop_manual_stock WHERE product_id=?",
            (product_id,), fetch=True
        )
        return max(0, int(row["quantity"]) - int(row["reserved"])) if row else 0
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


async def consume_manual_stock(product_id, quantity=1, order_id=None):
    async with aiosqlite.connect(DB_PATH, timeout=5) as conn:
        await conn.execute("PRAGMA busy_timeout=5000")
        await conn.execute("BEGIN IMMEDIATE")
        if order_id is not None:
            reserve = await (await conn.execute(
                "SELECT 1 FROM shop_order_reserves WHERE order_id=? AND product_id=? AND mode='manual'",
                (order_id, product_id)
            )).fetchone()
        else:
            reserve = None
        if reserve:
            cur = await conn.execute(
                "UPDATE shop_manual_stock SET quantity=quantity-?, reserved=MAX(0,reserved-?) "
                "WHERE product_id=? AND quantity>=? AND reserved>=?",
                (quantity, quantity, product_id, quantity, quantity)
            )
            if cur.rowcount == 1:
                await conn.execute("DELETE FROM shop_order_reserves WHERE order_id=?", (order_id,))
        else:
            cur = await conn.execute(
                "UPDATE shop_manual_stock SET quantity=quantity-? WHERE product_id=? AND quantity-reserved>=?",
                (quantity, product_id, quantity)
            )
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
            item = await (await conn.execute(
                "SELECT id,payload FROM shop_inventory WHERE product_id=? AND order_id=? AND status='reserved' LIMIT 1",
                (product_id, order["id"])
            )).fetchone()
            if item is None:
                item = await (await conn.execute(
                    "SELECT id,payload FROM shop_inventory WHERE product_id=? AND status='available' ORDER BY id LIMIT 1",
                    (product_id,)
                )).fetchone()
            if item is None:
                await conn.rollback()
                return False
            await conn.execute(
                "UPDATE shop_inventory SET status='sold', order_id=?, sold_at=CURRENT_TIMESTAMP "
                "WHERE id=? AND status IN ('available','reserved')",
                (order["id"], item["id"])
            )
            await conn.execute("DELETE FROM shop_order_reserves WHERE order_id=?", (order["id"],))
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
    # Атомарно захватываем доставку: повторный callback не отправит тот же товар параллельно.
    async with aiosqlite.connect(DB_PATH, timeout=30) as conn:
        await conn.execute("PRAGMA busy_timeout=30000")
        cur = await conn.execute(
            "UPDATE shop_deliveries SET sent=2 WHERE order_id=? AND sent=0", (order["id"],)
        )
        await conn.commit()
        if cur.rowcount != 1:
            return True
    try:
        await bot.send_message(
            order["user_id"],
            f"ВАШ ТОВАР AERO SHOP\nЗаказ №{order['id']} • {html.escape(str(order['name']))}\n\n"
            f"Данные для получения:\n<code>{html.escape(str(payload))}</code>",
            parse_mode="HTML"
        )
    except Exception:
        await extra_db("UPDATE shop_deliveries SET sent=0 WHERE order_id=? AND sent=2", (order["id"],))
        raise
    await extra_db("UPDATE shop_deliveries SET sent=1 WHERE order_id=? AND sent=2", (order["id"],))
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
        [make_reply_btn("Каталог", "catalog")],
        [make_reply_btn("Мои покупки"), make_reply_btn("Пополнить баланс", "topup")],
        [make_reply_btn("Профиль"), make_reply_btn("Мой баланс")],
        [make_reply_btn("Приз за покупку на сайте", "prize")],
        [make_reply_btn("Поддержка"), make_reply_btn("Правила")],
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
        ("Статистика", "admin_stats"), ("Промокоды", "admin_promos"),
        ("Рассылка", "admin_marketing"), ("Поиск пользователя", "admin_user_search"),
        ("Реферальные настройки", "admin_referrals"), ("Главное меню", "home")
    ]
    for label, data in items:
        kb.button(text=label, callback_data=data)
    kb.adjust(2, 2, 2, 2, 2, 2, 1)
    return kb.as_markup()


async def edit_msg(callback, text, markup=None, parse_mode=None):
    msg = callback.message
    try:
        if msg.photo or msg.animation:
            await msg.edit_caption(caption=text, reply_markup=markup, parse_mode=parse_mode)
        else:
            await msg.edit_text(text, reply_markup=markup, parse_mode=parse_mode)
    except Exception as exc:
        # Telegram отвечает ошибкой, если текст/клавиатура не изменились.
        if "message is not modified" in str(exc).lower():
            return
        logger.warning("Не удалось отредактировать сообщение: %s", exc)
        try:
            await msg.answer(text, reply_markup=markup, parse_mode=parse_mode)
        except Exception:
            logger.exception("Не удалось отправить запасное сообщение")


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
    referrer_id = None
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) == 2 and parts[1].startswith("ref_"):
        try:
            referrer_id = int(parts[1][4:])
        except ValueError:
            referrer_id = None
    await register_user(message.from_user, referrer_id=referrer_id)
    await show_home_message(message)


@dp.callback_query(F.data == "home")
async def home(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await show_home_callback(callback)


@dp.message(F.text == "Каталог")
async def home_catalog_button(message: Message):
    cats = await db.get_categories()
    kb = InlineKeyboardBuilder()
    for cat in cats:
        kb.button(text=f"{cat['icon']} {cat['name']}", callback_data=f"category:{cat['id']}")
    kb.button(text="🔎 Поиск товаров", callback_data="search_products")
    kb.button(text="⭐ Избранное", callback_data="favorites")
    kb.adjust(1)
    await message.answer("КАТАЛОГ AERO SHOP\n\nВыберите категорию или найдите товар:", reply_markup=kb.as_markup())


@dp.message(F.text == "Мои покупки")
async def home_orders_button(message: Message):
    rows = await db.get_user_orders(message.from_user.id)
    text = "МОИ ПОКУПКИ\n\n" if rows else "У вас пока нет покупок."
    for order in rows:
        text += f"№{order['id']} • {order['name']}\n{money(order['price'])} • {order['status']}\n\n"
    await message.answer(text)


@dp.message(F.text == "Пополнить баланс")
async def home_topup_button(message: Message, state: FSMContext):
    await register_user(message.from_user)
    await state.clear()
    await state.set_state(TopUp.amount)
    await message.answer("Введите сумму пополнения в рублях (от 50 до 100 000):")


@dp.message(F.text == "Профиль")
async def home_profile_button(message: Message):
    user = message.from_user
    row = await extra_db("SELECT balance FROM shop_users WHERE user_id=?", (user.id,), fetch=True)
    balance = row["balance"] if row else 0
    username = f"@{user.username}" if user.username else "не указан"
    await message.answer(
        f"ПРОФИЛЬ\n\nИмя: {html.escape(user.full_name or '')}\n"
        f"Username: {html.escape(username)}\nID: {user.id}\nБаланс: {money(balance)}"
    )


@dp.message(F.text == "Мой баланс")
async def home_wallet_button(message: Message):
    row = await extra_db("SELECT balance FROM shop_users WHERE user_id=?", (message.from_user.id,), fetch=True)
    balance = row["balance"] if row else 0
    await message.answer(f"МОЙ БАЛАНС\n\nДоступно: {money(balance)}")


@dp.message(F.text == "Приз за покупку на сайте")
async def home_site_prize_button(message: Message):
    url = (await db.get_setting("site_url", SITE_URL) or "").strip()
    if url:
        text = (await content_text("site_prize")).replace("{url}", html.escape(url))
        await message.answer(text, parse_mode="HTML")
    else:
        await message.answer("Ссылка на сайт пока не настроена. Её можно добавить в админ-панели.")


@dp.message(F.text == "Поддержка")
async def home_support_button(message: Message):
    await message.answer(await content_text("support"))


@dp.message(F.text == "Правила")
async def home_rules_button(message: Message):
    await message.answer(await content_text("rules"))


@dp.callback_query(F.data == "catalog")
async def catalog(callback: CallbackQuery):
    cats = await db.get_categories()
    kb = InlineKeyboardBuilder()
    for cat in cats:
        kb.button(text=f"{cat['icon']} {cat['name']}", callback_data=f"category:{cat['id']}")
    kb.button(text="🔎 Поиск товаров", callback_data="search_products")
    kb.button(text="⭐ Избранное", callback_data="favorites")
    kb.button(text="Главное меню", callback_data="home")
    kb.adjust(1)
    await edit_msg(callback, "КАТАЛОГ AERO SHOP\n\nВыберите категорию или найдите товар:", kb.as_markup())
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
        kb.add(make_inline_btn("⚡ Купить сейчас", f"buy_now:{product_id}", "buy_now"))
        kb.add(make_inline_btn("🛒 Добавить в корзину", f"addcart:{product_id}", "add_cart"))
    else:
        kb.button(text="Нет в наличии", callback_data="noop")
    kb.button(text="⭐ В избранное", callback_data=f"fav:{product_id}")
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


@dp.callback_query(F.data == "search_products")
async def search_products_start(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await state.set_state(ProductSearch.query)
    await callback.message.answer("🔎 Напишите название товара или ключевое слово:")
    await callback.answer()


@dp.message(ProductSearch.query)
async def search_products_result(message: Message, state: FSMContext):
    query = (message.text or "").strip().casefold()
    if len(query) < 2:
        await message.answer("Введите минимум 2 символа для поиска.")
        return
    products = await db.get_products()
    found = [p for p in products if query in (str(p.get("name", "")) + " " + str(p.get("description", "")) + " " + str(p.get("category", ""))).casefold()]
    await state.clear()
    kb = InlineKeyboardBuilder()
    for product in found[:20]:
        available = await product_available(product["id"])
        suffix = "" if available else " — нет в наличии"
        kb.button(text=f"{product['name']} • {money(product['price'])}{suffix}"[:60], callback_data=f"product:{product['id']}")
    kb.button(text="К каталогу", callback_data="catalog")
    kb.adjust(1)
    await message.answer(
        f"РЕЗУЛЬТАТЫ ПОИСКА\n\nНайдено: {len(found)}" if found else "По вашему запросу ничего не найдено.",
        reply_markup=kb.as_markup(),
    )


@dp.callback_query(F.data == "favorites")
async def favorites(callback: CallbackQuery):
    rows = await extra_db(
        "SELECT p.id, p.name, p.price FROM shop_favorites f JOIN products p ON p.id=f.product_id "
        "WHERE f.user_id=? AND p.active=1 ORDER BY f.created_at DESC LIMIT 50",
        (callback.from_user.id,), many=True,
    )
    kb = InlineKeyboardBuilder()
    for product in rows:
        kb.button(text=f"{product['name']} • {money(product['price'])}"[:60], callback_data=f"product:{product['id']}")
    kb.button(text="К каталогу", callback_data="catalog")
    kb.adjust(1)
    await edit_msg(callback, "⭐ ИЗБРАННОЕ\n\n" + ("Ваши сохранённые товары:" if rows else "Пока нет сохранённых товаров."), kb.as_markup())
    await callback.answer()


@dp.callback_query(F.data.startswith("fav:"))
async def favorite_toggle(callback: CallbackQuery):
    try:
        product_id = int(callback.data.split(":", 1)[1])
    except ValueError:
        await callback.answer("Некорректный товар", show_alert=True)
        return
    product = await db.get_product(product_id)
    if not product:
        await callback.answer("Товар не найден", show_alert=True)
        return
    row = await extra_db(
        "SELECT 1 AS yes FROM shop_favorites WHERE user_id=? AND product_id=?",
        (callback.from_user.id, product_id), fetch=True,
    )
    if row:
        await extra_db("DELETE FROM shop_favorites WHERE user_id=? AND product_id=?", (callback.from_user.id, product_id))
        await callback.answer("Удалено из избранного")
    else:
        await extra_db("INSERT OR IGNORE INTO shop_favorites(user_id, product_id) VALUES(?,?)", (callback.from_user.id, product_id))
        await callback.answer("Добавлено в избранное ⭐")


@dp.callback_query(F.data == "noop")
async def noop(callback: CallbackQuery):
    await callback.answer("Товар пока отсутствует.", show_alert=True)


async def calculate_cart_total(user_id, products):
    subtotal = sum(int(p["price"]) for p in products)
    row = await extra_db("SELECT code FROM shop_cart_promos WHERE user_id=?", (user_id,), fetch=True)
    if not row:
        return subtotal, subtotal, 0, None
    code = row["code"]
    promo = await extra_db("SELECT * FROM shop_promos WHERE code=? AND active=1", (code,), fetch=True)
    used = await extra_db("SELECT 1 AS yes FROM shop_promo_uses WHERE user_id=? AND code=?", (user_id, code), fetch=True)
    if not promo or used or int(promo["used_count"]) >= int(promo["max_uses"]):
        await extra_db("DELETE FROM shop_cart_promos WHERE user_id=?", (user_id,))
        return subtotal, subtotal, 0, None
    discount = subtotal * int(promo["discount_percent"]) // 100
    return subtotal, max(0, subtotal - discount), discount, code


async def cart_stock_valid(user_id):
    items = await get_cart(user_id)
    for pid in set(items):
        product = await db.get_product(pid)
        if not product or not await product_available(pid):
            return False
        if await inventory_managed(pid):
            if await product_delivery_mode(pid) == "manual":
                stockrow = await extra_db("SELECT quantity,reserved FROM shop_manual_stock WHERE product_id=?", (pid,), fetch=True)
                available_count = max(0, int(stockrow["quantity"] - stockrow["reserved"])) if stockrow else 0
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
        in_cart = (await get_cart(callback.from_user.id)).count(pid)
        if in_cart >= managed_count:
            await callback.answer("В корзине уже максимальное доступное количество.", show_alert=True)
            return
    cart_items = await get_cart(callback.from_user.id)
    cart_items.append(pid)
    await set_cart(callback.from_user.id, cart_items)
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
    await set_cart(callback.from_user.id, [pid])
    wallet = await extra_db(
        "SELECT balance FROM shop_users WHERE user_id=?",
        (callback.from_user.id,), fetch=True
    )
    balance = wallet["balance"] if wallet else 0
    kb = InlineKeyboardBuilder()
    if balance >= product["price"]:
        kb.add(make_inline_btn("Оплатить с баланса", "pay_wallet", "pay_wallet"))
    kb.add(make_inline_btn("Оплата переводом", "pay_manual", "pay_manual"))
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
    items = await get_cart(callback.from_user.id)
    products_by_id = {}
    for pid in set(items):
        p = await db.get_product(pid)
        if p and await product_available(pid):
            products_by_id[pid] = p
    valid_items = [pid for pid in items if pid in products_by_id]
    if valid_items != items:
        await set_cart(callback.from_user.id, valid_items)
        items = valid_items
    if not items:
        await edit_msg(callback, "Корзина пока пуста.", back_keyboard())
        await callback.answer()
        return
    products = [products_by_id[pid] for pid in items]
    subtotal, total, discount, promo_code = await calculate_cart_total(callback.from_user.id, products)
    lines = []
    kb = InlineKeyboardBuilder()
    for pid, product in products_by_id.items():
        quantity = items.count(pid)
        lines.append(f"• {html.escape(product['name'])} — {money(product['price'])} × {quantity}")
        kb.button(text=f"− {product['name'][:18]}", callback_data=f"cart_dec:{pid}")
        kb.button(text=f"+ {product['name'][:18]}", callback_data=f"cart_inc:{pid}")
        kb.button(text=f"Удалить {product['name'][:15]}", callback_data=f"cart_remove:{pid}")
    text = "ВАША КОРЗИНА\n\n" + "\n".join(lines)
    if promo_code and discount:
        text += f"\n\nПромокод {promo_code}: −{money(discount)}"
    text += f"\n\nИтого: {money(total)}"
    kb.add(make_inline_btn("Оформить заказ", "checkout", "checkout"))
    kb.button(text="Применить промокод", callback_data="apply_promo")
    kb.add(make_inline_btn("Очистить корзину", "clearcart", "clear_cart"))
    kb.button(text="Главное меню", callback_data="home")
    kb.adjust(2, 1, 1)
    await edit_msg(callback, text, kb.as_markup())
    await callback.answer()


@dp.callback_query(F.data.startswith("cart_inc:"))
async def cart_increment(callback: CallbackQuery):
    pid = parse_int_tail(callback.data)
    product = await db.get_product(pid) if pid else None
    items = await get_cart(callback.from_user.id)
    stock = await product_stock_count(pid) if pid else None
    if not product or (stock is not None and items.count(pid) >= stock):
        await callback.answer("Больше нет доступного количества.", show_alert=True)
        return
    items.append(pid)
    await set_cart(callback.from_user.id, items)
    await cart(callback)


@dp.callback_query(F.data.startswith("cart_dec:"))
async def cart_decrement(callback: CallbackQuery):
    pid = parse_int_tail(callback.data)
    items = await get_cart(callback.from_user.id)
    if pid in items:
        items.remove(pid)
    await set_cart(callback.from_user.id, items)
    await cart(callback)


@dp.callback_query(F.data.startswith("cart_remove:"))
async def cart_remove(callback: CallbackQuery):
    pid = parse_int_tail(callback.data)
    items = [x for x in await get_cart(callback.from_user.id) if x != pid]
    await set_cart(callback.from_user.id, items)
    await cart(callback)


@dp.callback_query(F.data == "clearcart")
async def clear_cart(callback: CallbackQuery):
    await set_cart(callback.from_user.id, [])
    await extra_db("DELETE FROM shop_cart_promos WHERE user_id=?", (callback.from_user.id,))
    await edit_msg(callback, "Корзина очищена.", back_keyboard())
    await callback.answer()


@dp.callback_query(F.data == "checkout")
async def checkout(callback: CallbackQuery):
    user_id = callback.from_user.id
    if not await cart_stock_valid(user_id):
        await callback.answer("Количество товара изменилось. Обновите корзину.", show_alert=True)
        return
    products = []
    for pid in await get_cart(user_id):
        p = await db.get_product(pid)
        if p and await product_available(pid):
            products.append(p)
    if not products:
        await callback.answer("Корзина пуста или товары закончились.", show_alert=True)
        return
    subtotal, total, discount, promo_code = await calculate_cart_total(user_id, products)
    wallet = await extra_db("SELECT balance FROM shop_users WHERE user_id=?", (user_id,), fetch=True)
    balance = wallet["balance"] if wallet else 0
    kb = InlineKeyboardBuilder()
    if balance >= total:
        kb.add(make_inline_btn("Оплатить с баланса", "pay_wallet", "pay_wallet"))
    kb.add(make_inline_btn("Оплата переводом", "pay_manual", "pay_manual"))
    kb.button(text="Назад в корзину", callback_data="cart")
    kb.adjust(1)
    discount_line = f"\nСкидка ({promo_code}): −{money(discount)}" if promo_code and discount else ""
    await edit_msg(callback, f"ОФОРМЛЕНИЕ\n\nТовары: {money(subtotal)}{discount_line}\nК оплате: {money(total)}\nБаланс: {money(balance)}\n\nВыберите способ оплаты:", kb.as_markup())
    await callback.answer()


async def create_orders_from_cart(user_id):
    if not await cart_stock_valid(user_id):
        return [], 0
    products = []
    for pid in await get_cart(user_id):
        p = await db.get_product(pid)
        if p:
            products.append(p)
    if not products:
        return [], 0
    order_ids = []
    subtotal = sum(int(p["price"]) for p in products)
    promo_code = None
    discount_percent = 0
    promo_link = await extra_db("SELECT code FROM shop_cart_promos WHERE user_id=?", (user_id,), fetch=True)
    if promo_link:
        promo_code = promo_link["code"]
        promo_row = await extra_db("SELECT * FROM shop_promos WHERE code=? AND active=1", (promo_code,), fetch=True)
        already_used = await extra_db("SELECT 1 AS yes FROM shop_promo_uses WHERE user_id=? AND code=?", (user_id, promo_code), fetch=True)
        if promo_row and not already_used and int(promo_row["used_count"]) < int(promo_row["max_uses"]):
            discount_percent = int(promo_row["discount_percent"])
        else:
            promo_code = None
    final_total = subtotal - (subtotal * discount_percent // 100)
    # Ручная оплата создаёт заказы одной транзакцией; остаток окончательно
    # проверяется/списывается при подтверждении оплаты.
    async with aiosqlite.connect(DB_PATH, timeout=30) as conn:
        await conn.execute("PRAGMA busy_timeout=30000")
        await conn.execute("BEGIN IMMEDIATE")
        try:
            cur = await conn.execute(
                "SELECT product_id, quantity FROM shop_cart WHERE user_id=? ORDER BY product_id",
                (user_id,),
            )
            cart_rows = await cur.fetchall()
            saved_cart = [int(row[0]) for row in cart_rows
                          for _ in range(max(1, int(row[1]))) ]
            requested_cart = [int(p["id"]) for p in products]
            if not saved_cart or saved_cart != requested_cart:
                raise ValueError("Корзина уже изменилась или заказ оформлен. Обновите корзину")
            cumulative_price = 0
            cumulative_discount = 0
            for p in products:
                cur = await conn.execute("SELECT active FROM products WHERE id=?", (p["id"],))
                row = await cur.fetchone()
                if not row or not row[0]:
                    raise ValueError("Один из товаров больше недоступен")
                cur = await conn.execute(
                    "INSERT INTO orders(user_id, product_id, status) VALUES(?,?,'Ожидает оплаты')",
                    (user_id, p["id"]),
                )
                oid = cur.lastrowid
                order_ids.append(oid)
                mode_cur = await conn.execute(
                    "SELECT enabled,delivery_mode FROM shop_inventory_mode WHERE product_id=?", (p["id"],)
                )
                mode_row = await mode_cur.fetchone()
                if mode_row and mode_row[0] and mode_row[1] == "manual":
                    reserve_cur = await conn.execute(
                        "UPDATE shop_manual_stock SET reserved=reserved+1 WHERE product_id=? AND quantity-reserved>=1",
                        (p["id"],)
                    )
                    if reserve_cur.rowcount != 1:
                        raise ValueError(f"Не хватает свободного остатка: {p['name']}")
                    await conn.execute(
                        "INSERT INTO shop_order_reserves(order_id,product_id,mode,expires_at) "
                        "VALUES(?,?,'manual',datetime('now','+30 minutes'))", (oid, p["id"])
                    )
                elif mode_row and mode_row[0] and mode_row[1] == "auto":
                    stock_item = await (await conn.execute(
                        "SELECT id FROM shop_inventory WHERE product_id=? AND status='available' ORDER BY id LIMIT 1",
                        (p["id"],)
                    )).fetchone()
                    if not stock_item:
                        raise ValueError(f"Не хватает записей для товара: {p['name']}")
                    reserve_cur = await conn.execute(
                        "UPDATE shop_inventory SET status='reserved',order_id=? WHERE id=? AND status='available'",
                        (oid, stock_item["id"])
                    )
                    if reserve_cur.rowcount != 1:
                        raise ValueError(f"Не удалось зарезервировать товар: {p['name']}")
                    await conn.execute(
                        "INSERT INTO shop_order_reserves(order_id,product_id,mode,expires_at) "
                        "VALUES(?,?,'auto',datetime('now','+30 minutes'))", (oid, p["id"])
                    )
                next_cumulative = cumulative_price + int(p["price"])
                item_discount = (next_cumulative * discount_percent // 100) - cumulative_discount
                cumulative_price = next_cumulative
                cumulative_discount += item_discount
                item_final = int(p["price"]) - item_discount
                await conn.execute(
                    "INSERT OR REPLACE INTO shop_order_meta(order_id,final_price,promo_code) VALUES(?,?,?)",
                    (oid, item_final, promo_code)
                )
            if promo_code:
                await conn.execute("INSERT OR IGNORE INTO shop_promo_uses(user_id,code) VALUES(?,?)", (user_id, promo_code))
                await conn.execute("UPDATE shop_promos SET used_count=used_count+1 WHERE code=?", (promo_code,))
                await conn.execute("DELETE FROM shop_cart_promos WHERE user_id=?", (user_id,))
            await conn.execute("DELETE FROM shop_cart WHERE user_id=?", (user_id,))
            await conn.commit()
        except Exception:
            await conn.rollback()
            raise
    return order_ids, final_total


@dp.callback_query(F.data == "pay_manual")
async def pay_manual(callback: CallbackQuery):
    user_id = callback.from_user.id
    if not await cart_stock_valid(user_id):
        await callback.answer("Количество товара изменилось. Вернитесь в корзину.", show_alert=True)
        return
    products = []
    for pid in await get_cart(user_id):
        p = await db.get_product(pid)
        if p and await product_available(pid):
            products.append(p)
    if not products:
        await callback.answer("Корзина пуста.", show_alert=True)
        return
    payment = await db.get_setting("payment_details", "Реквизиты пока не настроены. Обратитесь в поддержку.")
    try:
        order_ids, total = await create_orders_from_cart(user_id)
    except ValueError as exc:
        await callback.answer(str(exc), show_alert=True)
        return
    except Exception:
        logger.exception("Ошибка создания заказа с оплатой переводом")
        await callback.answer("Не удалось создать заказ. Попробуйте ещё раз.", show_alert=True)
        return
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
    items = await get_cart(user_id)
    if not items:
        await callback.answer("Корзина пуста.", show_alert=True)
        return
    try:
        result = await create_wallet_orders_atomic(user_id, items)
    except ValueError as exc:
        await callback.answer(str(exc), show_alert=True)
        return
    except Exception:
        logger.exception("Ошибка атомарной покупки с баланса user=%s", user_id)
        await callback.answer("Не удалось оформить покупку. Деньги не списаны.", show_alert=True)
        return

    await set_cart(user_id, [])
    for order in result["orders"]:
        try:
            await award_referral_bonus(order["id"])
        except Exception:
            logger.exception("Не удалось начислить реферальный бонус по заказу %s", order["id"])
    for order in result["orders"]:
        try:
            if order["manual"]:
                await bot.send_message(
                    ADMIN_ID,
                    f"РУЧНАЯ ВЫДАЧА\nЗаказ №{order['id']}\nТовар: {order['name']}\nПокупатель: {user_id}\nСумма: {money(order['price'])}"
                )
                await bot.send_message(user_id, f"Оплата заказа №{order['id']} прошла. Администратор скоро отправит товар.")
            elif order["auto_reserved"]:
                delivery_order = await db.get_order(order["id"])
                if delivery_order:
                    await deliver_paid_order(delivery_order)
            else:
                await bot.send_message(user_id, f"Оплата заказа №{order['id']} прошла успешно. Администратор обработает заказ.")
        except Exception:
            logger.exception("Ошибка выдачи заказа %s после успешной оплаты", order["id"])
            try:
                await bot.send_message(ADMIN_ID, f"НУЖНА ПРОВЕРКА ВЫДАЧИ\nЗаказ №{order['id']}. Оплата сохранена, повторите выдачу из админ-панели/базы.")
            except Exception:
                logger.exception("Не удалось уведомить администратора о сбое выдачи")
    try:
        await bot.send_message(ADMIN_ID, f"ОПЛАТА С БАЛАНСА\nПользователь: {user_id}\nСумма: {money(result['total'])}\nЗаказы: {', '.join(str(x['id']) for x in result['orders'])}")
    except Exception:
        logger.exception("Не удалось отправить уведомление об оплате")
    await edit_msg(callback, f"Оплата с баланса прошла успешно.\nСписано: {money(result['total'])}", back_keyboard())
    await callback.answer("Покупка оплачена")


@dp.callback_query(F.data.startswith("paid:"))
async def paid(callback: CallbackQuery, state: FSMContext):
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
    await state.clear()
    await state.update_data(receipt_order_id=oid)
    await state.set_state(OrderReceipt.proof)
    await callback.message.answer(
        f"Отправьте фото чека по заказу №{oid}. Если хотите отправить заявку без фото, нажмите кнопку ниже.",
        reply_markup=InlineKeyboardBuilder().button(text="Отправить без фото", callback_data=f"receipt_skip:{oid}").as_markup()
    )
    await callback.answer()


@dp.message(OrderReceipt.proof, F.photo)
async def order_receipt_photo(message: Message, state: FSMContext):
    data = await state.get_data()
    oid = int(data.get("receipt_order_id", 0))
    await submit_order_receipt(message, state, oid, message.photo[-1].file_id)


@dp.message(OrderReceipt.proof)
async def order_receipt_invalid(message: Message):
    await message.answer("Отправьте именно фото чека или нажмите «Отправить без фото».")


@dp.callback_query(F.data.startswith("receipt_skip:"))
async def order_receipt_skip(callback: CallbackQuery, state: FSMContext):
    try:
        oid = int(callback.data.split(":", 1)[1])
    except ValueError:
        await callback.answer("Некорректный заказ", show_alert=True)
        return
    order = await db.get_order(oid)
    if not order or order["user_id"] != callback.from_user.id or order["status"] != "Ожидает оплаты":
        await callback.answer("Заказ не найден или уже обработан", show_alert=True)
        return
    await submit_order_receipt(callback.message, state, oid, None, user_id=callback.from_user.id)
    await callback.answer("Заявка отправлена")


async def submit_order_receipt(message, state, oid, proof, user_id=None):
    user_id = user_id or message.from_user.id
    order = await db.get_order(oid)
    if not order or order["user_id"] != user_id:
        await message.answer("Заказ не найден.")
        await state.clear()
        return
    if not await claim_order_status(oid, "Ожидает оплаты", "Ожидает проверки оплаты"):
        await message.answer("Заявка уже отправлена или заказ обработан.")
        await state.clear()
        return
    await extra_db(
        "INSERT INTO shop_order_meta(order_id,final_price,proof) VALUES(?,?,?) "
        "ON CONFLICT(order_id) DO UPDATE SET proof=excluded.proof",
        (oid, int(order["price"]), proof)
    )
    kb = InlineKeyboardBuilder()
    kb.add(make_inline_btn("Подтвердить", f"approve:{oid}", "approve"))
    kb.add(make_inline_btn("Отклонить", f"reject:{oid}", "reject"))
    kb.adjust(1)
    caption = f"ПРОВЕРКА ОПЛАТЫ\n\nЗаказ №{oid}\nПокупатель: {user_id}\nТовар: {html.escape(str(order['name']))}\nСумма: {money(order['price'])}"
    if proof:
        try:
            await bot.send_photo(ADMIN_ID, proof, caption=caption, reply_markup=kb.as_markup())
        except Exception:
            await bot.send_message(ADMIN_ID, caption + "\nФото чека не удалось переслать.", reply_markup=kb.as_markup())
    else:
        await bot.send_message(ADMIN_ID, caption + "\nЧек не приложен.", reply_markup=kb.as_markup())
    await message.answer("Заявка отправлена администратору.")
    await state.clear()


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
    if not await claim_order_status(oid, "Ожидает проверки оплаты", "Оплачен"):
        await callback.answer("Заказ уже обрабатывается или обработан.", show_alert=True)
        return
    try:
        await award_referral_bonus(oid)
    except Exception:
        logger.exception("Ошибка реферального бонуса для заказа %s", oid)
    try:
        if await product_delivery_mode(order["product_id"]) == "manual":
            ok = await consume_manual_stock(order["product_id"], order_id=oid)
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
    if not await claim_order_status(oid, "Ожидает проверки оплаты", "Оплата не подтверждена"):
        await callback.answer("Заказ уже обрабатывается или обработан.", show_alert=True)
        return
    reserve = await extra_db("SELECT product_id,mode FROM shop_order_reserves WHERE order_id=?", (oid,), fetch=True)
    if reserve and reserve["mode"] == "manual":
        await extra_db("UPDATE shop_manual_stock SET reserved=MAX(0,reserved-1) WHERE product_id=?", (reserve["product_id"],))
        await extra_db("DELETE FROM shop_order_reserves WHERE order_id=?", (oid,))
    elif reserve and reserve["mode"] == "auto":
        await extra_db("UPDATE shop_inventory SET status='available',order_id=NULL WHERE order_id=? AND status='reserved'", (oid,))
        await extra_db("DELETE FROM shop_order_reserves WHERE order_id=?", (oid,))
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
    kb.add(make_inline_btn("Подтвердить", f"topup_ok:{tid}", "approve"))
    kb.add(make_inline_btn("Отклонить", f"topup_no:{tid}", "reject"))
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
    if not await reject_topup_atomic(tid):
        await callback.answer("Заявка уже обработана.", show_alert=True)
        return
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
    referral_link = f"https://t.me/{(await bot.get_me()).username}?start=ref_{user.id}"
    invited = await extra_db("SELECT COUNT(*) AS n FROM shop_users WHERE referrer_id=?", (user.id,), fetch=True)
    earned = await extra_db("SELECT COALESCE(SUM(amount),0) AS n FROM shop_referral_bonuses WHERE referrer_id=?", (user.id,), fetch=True)
    await edit_msg(callback, f"ПРОФИЛЬ\n\nИмя: {html.escape(user.full_name or '')}\nUsername: {html.escape(username)}\nID: {user.id}\nБаланс: {money(balance)}\n\nПриглашено: {invited['n']}\nЗаработано по рефералам: {money(earned['n'])}\nСсылка: <code>{html.escape(referral_link)}</code>", back_keyboard(), parse_mode="HTML")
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
    kb.button(text="Изменить цену", callback_data=f"editprice:{pid}")
    kb.button(text="Изменить описание", callback_data=f"editdesc:{pid}")
    kb.button(text="Скрыть товар", callback_data=f"deactivate:{pid}")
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


@dp.callback_query(F.data.startswith("editprice:"))
async def edit_product_price_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    pid = parse_int_tail(callback.data)
    product = await db.get_product(pid) if pid else None
    if not product:
        await callback.answer("Товар не найден", show_alert=True)
        return
    await state.clear()
    await state.update_data(edit_product_id=pid)
    await state.set_state(ProductEdit.price)
    await callback.message.answer(f"Текущая цена: {money(product['price'])}. Введите новую цену в рублях:")
    await callback.answer()


@dp.message(ProductEdit.price)
async def edit_product_price_save(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await state.clear()
        return
    try:
        price = int((message.text or "").strip())
        if not 1 <= price <= 100000000:
            raise ValueError
    except ValueError:
        await message.answer("Введите целую цену от 1 до 100 000 000.")
        return
    data = await state.get_data()
    await extra_db("UPDATE products SET price=? WHERE id=?", (price, int(data['edit_product_id'])))
    await state.clear()
    await message.answer("Цена обновлена.", reply_markup=admin_keyboard())


@dp.callback_query(F.data.startswith("editdesc:"))
async def edit_product_description_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    pid = parse_int_tail(callback.data)
    product = await db.get_product(pid) if pid else None
    if not product:
        await callback.answer("Товар не найден", show_alert=True)
        return
    await state.clear()
    await state.update_data(edit_product_id=pid)
    await state.set_state(ProductEdit.description)
    await callback.message.answer("Отправьте новое описание товара:")
    await callback.answer()


@dp.message(ProductEdit.description)
async def edit_product_description_save(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await state.clear()
        return
    description = (message.text or "").strip()
    if not description or len(description) > 3500:
        await message.answer("Описание должно содержать от 1 до 3500 символов.")
        return
    data = await state.get_data()
    await extra_db("UPDATE products SET description=? WHERE id=?", (description, int(data['edit_product_id'])))
    await state.clear()
    await message.answer("Описание обновлено.", reply_markup=admin_keyboard())


@dp.callback_query(F.data.startswith("deactivate:"))
async def deactivate_product(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    pid = parse_int_tail(callback.data)
    if not pid:
        await callback.answer("Некорректный товар", show_alert=True)
        return
    await extra_db("UPDATE products SET active=0 WHERE id=?", (pid,))
    await callback.answer("Товар скрыт из каталога.")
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
    kb = InlineKeyboardBuilder()
    kb.button(text="Все", callback_data="admin_orders_filter:all")
    kb.button(text="Ожидают проверки", callback_data="admin_orders_filter:verify")
    kb.button(text="Ожидают выдачи", callback_data="admin_orders_filter:delivery")
    for o in rows[:20]:
        if await order_needs_manual_delivery_button(o):
            kb.button(text=f"Выдать заказ №{o['id']}", callback_data=f"manual_deliver:{o['id']}")
    kb.button(text="Назад", callback_data="admin")
    kb.adjust(2, 1, 1)
    await edit_msg(callback, text[:3500], kb.as_markup())
    await callback.answer()


@dp.callback_query(F.data.startswith("admin_orders_filter:"))
async def admin_orders_filter(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    mode = callback.data.split(":", 1)[1]
    rows = await db.get_all_orders()
    if mode == "verify":
        rows = [o for o in rows if o["status"] == "Ожидает проверки оплаты"]
        title = "ЗАКАЗЫ: ОЖИДАЮТ ПРОВЕРКИ"
    elif mode == "delivery":
        rows = [o for o in rows if o["status"] == "Оплачен — ожидает выдачи"]
        title = "ЗАКАЗЫ: ОЖИДАЮТ ВЫДАЧИ"
    else:
        title = "ВСЕ ЗАКАЗЫ"
    text = title + "\n\n"
    kb = InlineKeyboardBuilder()
    kb.button(text="Все", callback_data="admin_orders_filter:all")
    kb.button(text="Ожидают проверки", callback_data="admin_orders_filter:verify")
    kb.button(text="Ожидают выдачи", callback_data="admin_orders_filter:delivery")
    for order in rows[:20]:
        text += f"№{order['id']} • {html.escape(str(order['name']))}\n{money(order['price'])} • {order['status']}\nПокупатель: {order['user_id']}\n\n"
        if await order_needs_manual_delivery_button(order):
            kb.button(text=f"Выдать №{order['id']}", callback_data=f"manual_deliver:{order['id']}")
    kb.button(text="Назад", callback_data="admin")
    kb.adjust(2, 1, 1)
    await edit_msg(callback, text[:3500] if rows else title + "\n\nНет заказов.", kb.as_markup())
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
            kb.add(make_inline_btn("Подтвердить", f"topup_ok:{req['id']}", "approve"))
            kb.add(make_inline_btn("Отклонить", f"topup_no:{req['id']}", "reject"))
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
    revenue = 0
    for order in paid:
        meta = await extra_db("SELECT final_price FROM shop_order_meta WHERE order_id=?", (order["id"],), fetch=True)
        revenue += int(meta["final_price"] if meta else order["price"])
    text = (
        "СТАТИСТИКА AERO SHOP\n\n"
        f"Пользователей: {users['n']}\n"
        f"Заказов: {len(rows)}\n"
        f"Оплачено заказов: {len(paid)}\n"
        f"Выручка заказов: {money(revenue)}\n"
        f"Подтверждённые пополнения: {money(topups['total'])}"
    )
    await edit_msg(callback, text, back_keyboard("admin"))
    await callback.answer()


# ============================================================
# РЕФЕРАЛЬНАЯ ПРОГРАММА, РЕЗЕРВЫ, ПРОМОКОДЫ И АДМИН-ИНСТРУМЕНТЫ
# ============================================================

async def award_referral_bonus(order_id: int):
    """Начисляет бонус пригласившему строго один раз на подтверждённый заказ."""
    async with aiosqlite.connect(DB_PATH, timeout=5) as conn:
        conn.row_factory = aiosqlite.Row
        await conn.execute("PRAGMA busy_timeout=5000")
        await conn.execute("BEGIN IMMEDIATE")
        order = await (await conn.execute(
            "SELECT user_id, product_id FROM orders WHERE id=?", (order_id,)
        )).fetchone()
        if not order:
            await conn.rollback()
            return False
        buyer = await (await conn.execute(
            "SELECT referrer_id FROM shop_users WHERE user_id=?", (order["user_id"],)
        )).fetchone()
        if not buyer or not buyer["referrer_id"]:
            await conn.rollback()
            return False
        exists = await (await conn.execute(
            "SELECT 1 FROM shop_referral_bonuses WHERE order_id=?", (order_id,)
        )).fetchone()
        if exists:
            await conn.rollback()
            return False
        product = await (await conn.execute(
            "SELECT COALESCE(m.final_price,p.price) AS price FROM products p "
            "LEFT JOIN shop_order_meta m ON m.order_id=? WHERE p.id=?",
            (order_id, order["product_id"])
        )).fetchone()
        setting = await (await conn.execute(
            "SELECT value FROM settings WHERE key='ref_percent'"
        )).fetchone()
        percent = max(0, min(30, int(setting[0]) if setting else 5))
        amount = int((int(product["price"]) * percent) // 100) if product else 0
        if amount <= 0:
            await conn.rollback()
            return False
        referrer_id = int(buyer["referrer_id"])
        await conn.execute(
            "INSERT OR IGNORE INTO shop_users(user_id,balance) VALUES(?,0)", (referrer_id,)
        )
        await conn.execute(
            "INSERT INTO shop_referral_bonuses(order_id,referrer_id,invited_id,amount) VALUES(?,?,?,?)",
            (order_id, referrer_id, order["user_id"], amount)
        )
        await conn.execute(
            "UPDATE shop_users SET balance=balance+? WHERE user_id=?", (amount, referrer_id)
        )
        await conn.commit()
    try:
        await bot.send_message(referrer_id, f"Реферальный бонус за заказ приглашённого пользователя: {money(amount)}")
    except Exception:
        logger.exception("Не удалось отправить реферальное уведомление")
    return True


async def expire_order_reserves_loop():
    while True:
        try:
            async with aiosqlite.connect(DB_PATH, timeout=5) as conn:
                conn.row_factory = aiosqlite.Row
                await conn.execute("PRAGMA busy_timeout=5000")
                await conn.execute("BEGIN IMMEDIATE")
                rows = await (await conn.execute(
                    "SELECT r.order_id,r.product_id,r.mode,o.user_id,o.status "
                    "FROM shop_order_reserves r JOIN orders o ON o.id=r.order_id "
                    "WHERE r.expires_at<=datetime('now') AND o.status IN ('Ожидает оплаты','Ожидает проверки оплаты')"
                )).fetchall()
                for row in rows:
                    if row["mode"] == "manual":
                        await conn.execute(
                            "UPDATE shop_manual_stock SET reserved=MAX(0,reserved-1) WHERE product_id=?",
                            (row["product_id"],)
                        )
                    elif row["mode"] == "auto":
                        await conn.execute(
                            "UPDATE shop_inventory SET status='available',order_id=NULL WHERE order_id=? AND status='reserved'",
                            (row["order_id"],)
                        )
                    await conn.execute(
                        "UPDATE orders SET status='Отменён — истёк срок оплаты' WHERE id=? AND status='Ожидает оплаты'",
                        (row["order_id"],)
                    )
                    await conn.execute("DELETE FROM shop_order_reserves WHERE order_id=?", (row["order_id"],))
                await conn.commit()
            for row in rows:
                try:
                    await bot.send_message(row["user_id"], f"Заказ №{row['order_id']} отменён: время резерва истекло (30 минут). Создайте новый заказ, если товар ещё нужен.")
                except Exception:
                    pass
        except Exception:
            logger.exception("Ошибка очистки резервов заказов")
        await asyncio.sleep(120)


@dp.callback_query(F.data == "admin_promos")
async def admin_promos(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    rows = await extra_db("SELECT * FROM shop_promos ORDER BY code LIMIT 30", many=True)
    kb = InlineKeyboardBuilder()
    kb.button(text="Создать промокод", callback_data="promo_create")
    for row in rows:
        state = "активен" if row["active"] else "выключен"
        kb.button(text=f"{row['code']} • {row['discount_percent']}% • {state}"[:60], callback_data=f"promo_toggle:{row['code']}")
    kb.button(text="Назад", callback_data="admin")
    kb.adjust(1)
    await edit_msg(callback, "ПРОМОКОДЫ\n\nНажмите на промокод, чтобы включить или выключить его.", kb.as_markup())
    await callback.answer()


@dp.callback_query(F.data == "promo_create")
async def promo_create_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    await state.clear()
    await state.set_state(PromoCreate.code)
    await callback.message.answer("Введите код промокода (латинские буквы и цифры, до 24 символов):")
    await callback.answer()


@dp.message(PromoCreate.code)
async def promo_create_code(message: Message, state: FSMContext):
    current = await state.get_data()
    if not current.get("apply_for_cart") and not is_admin(message.from_user.id):
        await state.clear()
        return
    code = re.sub(r"[^A-Z0-9_-]", "", (message.text or "").upper())[:24]
    if current.get("apply_for_cart"):
        promo = await extra_db("SELECT * FROM shop_promos WHERE code=? AND active=1", (code,), fetch=True)
        if not promo or promo["used_count"] >= promo["max_uses"]:
            await message.answer("Промокод не найден или лимит его использований исчерпан.")
            await state.clear()
            return
        used = await extra_db("SELECT 1 AS yes FROM shop_promo_uses WHERE user_id=? AND code=?", (message.from_user.id, code), fetch=True)
        if used:
            await message.answer("Вы уже использовали этот промокод.")
            await state.clear()
            return
        await extra_db(
            "INSERT INTO shop_cart_promos(user_id,code) VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET code=excluded.code",
            (message.from_user.id, code)
        )
        await state.clear()
        await message.answer(f"Промокод {code} применён. Скидка: {promo['discount_percent']}%.")
        return
    if len(code) < 3:
        await message.answer("Код должен содержать минимум 3 символа.")
        return
    await state.update_data(code=code)
    await state.set_state(PromoCreate.discount)
    await message.answer("Введите скидку в процентах от 1 до 90:")


@dp.message(PromoCreate.discount)
async def promo_create_discount(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await state.clear()
        return
    try:
        discount = int((message.text or "").strip())
        if not 1 <= discount <= 90:
            raise ValueError
    except ValueError:
        await message.answer("Введите целое число от 1 до 90.")
        return
    await state.update_data(discount=discount)
    await state.set_state(PromoCreate.limit)
    await message.answer("Сколько раз промокод можно использовать? Введите число от 1 до 100000:")


@dp.message(PromoCreate.limit)
async def promo_create_limit(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await state.clear()
        return
    try:
        limit = int((message.text or "").strip())
        if not 1 <= limit <= 100000:
            raise ValueError
    except ValueError:
        await message.answer("Введите число от 1 до 100000.")
        return
    data = await state.get_data()
    try:
        await extra_db(
            "INSERT INTO shop_promos(code,discount_percent,max_uses) VALUES(?,?,?)",
            (data["code"], data["discount"], limit)
        )
    except Exception:
        await message.answer("Такой промокод уже существует.")
        await state.clear()
        return
    await state.clear()
    await message.answer(f"Промокод {data['code']} создан: скидка {data['discount']}%, лимит {limit}.", reply_markup=admin_keyboard())


@dp.callback_query(F.data.startswith("promo_toggle:"))
async def promo_toggle(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    code = callback.data.split(":", 1)[1].upper()
    await extra_db("UPDATE shop_promos SET active=1-active WHERE code=?", (code,))
    await admin_promos(callback)


@dp.callback_query(F.data == "apply_promo")
async def apply_promo_start(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await state.set_state(PromoCreate.code)
    await state.update_data(apply_for_cart=True)
    await callback.message.answer("Введите промокод:")
    await callback.answer()


@dp.callback_query(F.data == "admin_marketing")
async def admin_marketing_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    await state.clear()
    await state.set_state(Marketing.content)
    await callback.message.answer("Отправьте текст рассылки. Можно приложить фото с подписью одним сообщением:")
    await callback.answer()


@dp.message(Marketing.content)
async def admin_marketing_preview(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await state.clear()
        return
    text = (message.caption or message.text or "").strip()
    if not text and not message.photo:
        await message.answer("Добавьте текст или фото с подписью.")
        return
    await state.update_data(marketing_text=text, marketing_photo=message.photo[-1].file_id if message.photo else None)
    kb = InlineKeyboardBuilder()
    kb.button(text="Отправить подписчикам", callback_data="marketing_send")
    kb.button(text="Отмена", callback_data="marketing_cancel")
    kb.adjust(1)
    if message.photo:
        await message.answer_photo(message.photo[-1].file_id, caption="ПРЕДПРОСМОТР РАССЫЛКИ\n\n" + text[:900], reply_markup=kb.as_markup())
    else:
        await message.answer("ПРЕДПРОСМОТР РАССЫЛКИ\n\n" + text, reply_markup=kb.as_markup())


@dp.callback_query(F.data == "marketing_cancel")
async def marketing_cancel(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    await state.clear()
    await edit_msg(callback, "Рассылка отменена.", back_keyboard("admin"))
    await callback.answer()


@dp.callback_query(F.data == "marketing_send")
async def marketing_send(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    data = await state.get_data()
    text = data.get("marketing_text", "")
    photo = data.get("marketing_photo")
    users = await extra_db("SELECT user_id FROM shop_users WHERE notify=1", many=True)
    sent = failed = 0
    for user in users:
        try:
            if photo:
                await bot.send_photo(user["user_id"], photo, caption=text[:1024])
            else:
                await bot.send_message(user["user_id"], text)
            sent += 1
        except (TelegramForbiddenError, Exception):
            failed += 1
        await asyncio.sleep(0.05)
    await extra_db("INSERT INTO shop_marketing_log(admin_id,sent,failed) VALUES(?,?,?)", (callback.from_user.id, sent, failed))
    await state.clear()
    await edit_msg(callback, f"Рассылка завершена.\nДоставлено: {sent}\nОшибок: {failed}", back_keyboard("admin"))
    await callback.answer()


@dp.callback_query(F.data == "admin_user_search")
async def admin_user_search_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    await state.clear()
    await state.set_state(UserSearch.query)
    await callback.message.answer("Введите Telegram ID или @username пользователя:")
    await callback.answer()


@dp.message(UserSearch.query)
async def admin_user_search_result(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await state.clear()
        return
    query = (message.text or "").strip().lstrip("@")
    if query.isdigit():
        row = await extra_db("SELECT * FROM shop_users WHERE user_id=?", (int(query),), fetch=True)
    else:
        row = await extra_db("SELECT * FROM shop_users WHERE username=? COLLATE NOCASE", (query,), fetch=True)
    await state.clear()
    if not row:
        await message.answer("Пользователь не найден.", reply_markup=admin_keyboard())
        return
    orders = await db.get_user_orders(row["user_id"])
    kb = InlineKeyboardBuilder()
    kb.button(text="Изменить баланс", callback_data=f"balance_edit:{row['user_id']}")
    kb.button(text="Назад", callback_data="admin")
    kb.adjust(1)
    await message.answer(
        f"ПОЛЬЗОВАТЕЛЬ\nID: {row['user_id']}\nИмя: {html.escape(row['full_name'])}\n"
        f"Username: @{html.escape(row['username']) if row['username'] else 'нет'}\n"
        f"Баланс: {money(row['balance'])}\nЗаказов: {len(orders)}\n\nПоследние заказы:\n" +
        ("\n".join(f"№{o['id']} • {html.escape(str(o['name']))} • {o['status']}" for o in orders[:10]) or "нет"),
        reply_markup=kb.as_markup(), parse_mode="HTML"
    )


@dp.callback_query(F.data.startswith("balance_edit:"))
async def balance_edit_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    uid = parse_int_tail(callback.data)
    if not uid:
        await callback.answer("Некорректный ID", show_alert=True)
        return
    await state.clear()
    await state.update_data(balance_user_id=uid)
    await state.set_state(BalanceEdit.amount)
    await callback.message.answer("Введите сумму изменения баланса: положительное число для начисления, отрицательное для списания.")
    await callback.answer()


def parse_int_tail(value):
    try:
        return int(value.rsplit(":", 1)[1])
    except (ValueError, IndexError, AttributeError):
        return None


@dp.message(BalanceEdit.amount)
async def balance_edit_save(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await state.clear()
        return
    try:
        amount = int((message.text or "").strip())
        if amount == 0 or abs(amount) > 10000000:
            raise ValueError
    except ValueError:
        await message.answer("Введите ненулевое целое число, не более 10 000 000 по модулю.")
        return
    data = await state.get_data()
    uid = int(data["balance_user_id"])
    async with aiosqlite.connect(DB_PATH, timeout=5) as conn:
        await conn.execute("PRAGMA busy_timeout=5000")
        await conn.execute("BEGIN IMMEDIATE")
        row = await (await conn.execute("SELECT balance FROM shop_users WHERE user_id=?", (uid,))).fetchone()
        if not row or int(row[0]) + amount < 0:
            await conn.rollback()
            await message.answer("Пользователь не найден или недостаточно средств для списания.")
            return
        await conn.execute("UPDATE shop_users SET balance=balance+? WHERE user_id=?", (amount, uid))
        await conn.commit()
    await state.clear()
    await message.answer(f"Баланс пользователя {uid} изменён на {money(amount)}.", reply_markup=admin_keyboard())
    try:
        await bot.send_message(uid, f"Администратор изменил ваш баланс на {money(amount)}.")
    except Exception:
        pass


@dp.callback_query(F.data == "admin_referrals")
async def admin_referrals(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    percent = await db.get_setting("ref_percent", "5")
    await state.clear()
    await state.set_state(ReferralSettings.percent)
    await callback.message.answer(f"Текущий реферальный бонус: {percent}%. Введите новое значение от 0 до 30:")
    await callback.answer()


@dp.message(ReferralSettings.percent)
async def admin_referrals_save(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await state.clear()
        return
    try:
        percent = int((message.text or "").strip())
        if not 0 <= percent <= 30:
            raise ValueError
    except ValueError:
        await message.answer("Введите число от 0 до 30.")
        return
    await db.set_setting("ref_percent", str(percent))
    await state.clear()
    await message.answer(f"Реферальный процент установлен: {percent}%.", reply_markup=admin_keyboard())


@dp.callback_query(F.data.startswith("manual_deliver:"))
async def manual_deliver_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    oid = parse_int_tail(callback.data)
    order = await db.get_order(oid) if oid else None
    if not order or order["status"] not in ("Оплачен — ожидает выдачи", "Оплачен"):
        await callback.answer("Заказ не найден или не ожидает выдачи.", show_alert=True)
        return
    await state.clear()
    await state.update_data(delivery_order_id=oid)
    await state.set_state(ManualDelivery.payload)
    await callback.message.answer(f"Введите данные для выдачи по заказу №{oid}:")
    await callback.answer()


@dp.message(ManualDelivery.payload)
async def manual_deliver_finish(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await state.clear()
        return
    payload = (message.text or "").strip()
    if not payload or len(payload) > 3500:
        await message.answer("Введите данные длиной от 1 до 3500 символов.")
        return
    data = await state.get_data()
    oid = int(data["delivery_order_id"])
    order = await db.get_order(oid)
    if not order:
        await state.clear()
        await message.answer("Заказ не найден.")
        return
    await extra_db(
        "INSERT INTO shop_manual_deliveries(order_id,admin_id,payload) VALUES(?,?,?) "
        "ON CONFLICT(order_id) DO UPDATE SET admin_id=excluded.admin_id,payload=excluded.payload,delivered_at=CURRENT_TIMESTAMP",
        (oid, message.from_user.id, payload)
    )
    await db.update_order(oid, "Выполнен")
    await state.clear()
    try:
        await bot.send_message(order["user_id"], f"ДАННЫЕ ПО ЗАКАЗУ №{oid}\n\n<code>{html.escape(payload)}</code>", parse_mode="HTML")
    except Exception:
        logger.exception("Не удалось отправить ручную выдачу заказа %s", oid)
        await message.answer("Выдача записана, но сообщение покупателю не отправилось. Проверьте Telegram пользователя.")
        return
    await message.answer(f"Заказ №{oid} выдан покупателю.", reply_markup=admin_keyboard())



async def main():
    await db.init_db()
    await init_extra()
    # WAL + busy_timeout уменьшают конфликты при одновременных запросах к SQLite.
    async with aiosqlite.connect(DB_PATH, timeout=30) as conn:
        await conn.execute("PRAGMA journal_mode=WAL")
        await conn.execute("PRAGMA synchronous=FULL")
        await conn.execute("PRAGMA busy_timeout=30000")
        # Если процесс упал во время отправки, возвращаем доставку в очередь.
        await conn.execute("UPDATE shop_deliveries SET sent=0 WHERE sent=2")
        await conn.commit()
    await seed_categories()
    # После рестарта повторяем выдачу уже оплаченных заказов с незавершённой доставкой.
    pending = await extra_db(
        "SELECT DISTINCT product_id FROM shop_deliveries WHERE sent=0", many=True
    )
    for row in pending:
        await retry_pending_deliveries(row["product_id"])
    logger.info("AERO SHOP запущен")
    reserve_task = asyncio.create_task(expire_order_reserves_loop())
    try:
        await dp.start_polling(bot)
    finally:
        reserve_task.cancel()
        try:
            await reserve_task
        except asyncio.CancelledError:
            pass


if __name__ == "__main__":
    asyncio.run(main())
