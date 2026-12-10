
import aiosqlite
import os

DB_PATH = os.getenv("DB_PATH", "aero_shop.db")


async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS categories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                icon TEXT DEFAULT '📦',
                photo TEXT,
                active INTEGER DEFAULT 1
            )
        """)

        await db.execute("""
            CREATE TABLE IF NOT EXISTS products (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                description TEXT NOT NULL,
                price INTEGER NOT NULL,
                category TEXT DEFAULT 'Другое',
                photo TEXT,
                active INTEGER DEFAULT 1
            )
        """)

        await db.execute("""
            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                product_id INTEGER NOT NULL,
                status TEXT DEFAULT 'Ожидает оплаты',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        await db.execute("""
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
        """)

        await db.commit()


async def add_category(name, icon="📦", photo=None):
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute("""
            INSERT INTO categories (name, icon, photo)
            VALUES (?, ?, ?)
        """, (name, icon, photo))
        await db.commit()
        return cursor.lastrowid


async def get_categories():
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("""
            SELECT * FROM categories
            WHERE active=1 ORDER BY id
        """)
        return [dict(row) for row in await cursor.fetchall()]


async def update_category(category_id, name, icon, photo=None):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            UPDATE categories
            SET name=?, icon=?, photo=?
            WHERE id=?
        """, (name, icon, photo, category_id))
        await db.commit()


async def delete_category(category_id):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            UPDATE categories SET active=0 WHERE id=?
        """, (category_id,))
        await db.commit()


async def add_product(name, description, price,
                      category="Другое", photo=None):
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute("""
            INSERT INTO products
            (name, description, price, category, photo)
            VALUES (?, ?, ?, ?, ?)
        """, (name, description, price, category, photo))
        await db.commit()
        return cursor.lastrowid


async def get_products():
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("""
            SELECT * FROM products
            WHERE active=1 ORDER BY id DESC
        """)
        return [dict(row) for row in await cursor.fetchall()]


async def get_product(product_id):
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("""
            SELECT * FROM products
            WHERE id=? AND active=1
        """, (product_id,))
        row = await cursor.fetchone()
        return dict(row) if row else None


async def create_order(user_id, product_id):
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute("""
            INSERT INTO orders (user_id, product_id)
            VALUES (?, ?)
        """, (user_id, product_id))
        await db.commit()
        return cursor.lastrowid


async def get_order(order_id):
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("""
            SELECT orders.*, products.name, products.price
            FROM orders
            JOIN products ON products.id = orders.product_id
            WHERE orders.id=?
        """, (order_id,))
        row = await cursor.fetchone()
        return dict(row) if row else None


async def update_order(order_id, status):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            UPDATE orders SET status=? WHERE id=?
        """, (status, order_id))
        await db.commit()


async def get_user_orders(user_id):
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("""
            SELECT orders.*, products.name, products.price
            FROM orders
            JOIN products ON products.id = orders.product_id
            WHERE orders.user_id=?
            ORDER BY orders.id DESC
        """, (user_id,))
        return [dict(row) for row in await cursor.fetchall()]


async def get_all_orders():
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("""
            SELECT orders.*, products.name, products.price
            FROM orders
            JOIN products ON products.id = orders.product_id
            ORDER BY orders.id DESC
        """)
        return [dict(row) for row in await cursor.fetchall()]


async def set_setting(key, value):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            INSERT INTO settings (key, value)
            VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value
        """, (key, value))
        await db.commit()


async def get_setting(key, default=""):
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute("""
            SELECT value FROM settings WHERE key=?
        """, (key,))
        row = await cursor.fetchone()
        return row[0] if row else default
