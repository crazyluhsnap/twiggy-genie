"""SQLite persistence. One short-lived connection per unit of work (WAL mode)."""
import contextlib
import sqlite3

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id TEXT PRIMARY KEY, email TEXT UNIQUE, name TEXT, password_hash TEXT,
  address TEXT, city TEXT, lat REAL, lng REAL,
  diet TEXT NOT NULL DEFAULT 'nonveg', allergens TEXT NOT NULL DEFAULT '[]',
  budget INTEGER NOT NULL DEFAULT 500, is_eval INTEGER NOT NULL DEFAULT 0, created_at REAL);
CREATE TABLE IF NOT EXISTS tokens(
  token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  kind TEXT NOT NULL, created_at REAL NOT NULL, expires_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS restaurants(
  id TEXT PRIMARY KEY, name TEXT NOT NULL, city TEXT, area TEXT, lat REAL, lng REAL,
  cuisines TEXT NOT NULL, rating REAL, avg_prep_time INTEGER, is_open INTEGER NOT NULL DEFAULT 1,
  description TEXT, price_for_two INTEGER);
CREATE TABLE IF NOT EXISTS dishes(
  id TEXT PRIMARY KEY, restaurant_id TEXT NOT NULL REFERENCES restaurants(id),
  name TEXT NOT NULL, description TEXT, category TEXT, price INTEGER NOT NULL,
  diet TEXT NOT NULL, jain_friendly INTEGER NOT NULL DEFAULT 0, spice_level INTEGER NOT NULL DEFAULT 0,
  allergens TEXT NOT NULL DEFAULT '[]', prep_time INTEGER NOT NULL DEFAULT 15, rating REAL,
  available INTEGER NOT NULL DEFAULT 1);
CREATE INDEX IF NOT EXISTS idx_dishes_rest ON dishes(restaurant_id);
CREATE TABLE IF NOT EXISTS carts(
  user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE, restaurant_id TEXT, updated_at REAL);
CREATE TABLE IF NOT EXISTS cart_items(
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, dish_id TEXT NOT NULL REFERENCES dishes(id),
  quantity INTEGER NOT NULL, added_at REAL, PRIMARY KEY(user_id, dish_id));
CREATE TABLE IF NOT EXISTS confirmations(
  id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  cart_hash TEXT NOT NULL, total INTEGER NOT NULL, flags TEXT NOT NULL DEFAULT '[]',
  created_at REAL NOT NULL, expires_at REAL NOT NULL, used_at REAL, superseded INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS orders(
  id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  restaurant_id TEXT NOT NULL, restaurant_name TEXT, items TEXT NOT NULL,
  subtotal INTEGER NOT NULL, delivery_fee INTEGER NOT NULL, total INTEGER NOT NULL,
  status TEXT NOT NULL, placed_at REAL NOT NULL, eta_minutes INTEGER NOT NULL, prep_minutes INTEGER NOT NULL,
  address TEXT, cancelled_at REAL, group_code TEXT);
CREATE INDEX IF NOT EXISTS idx_orders_user ON orders(user_id, placed_at);
CREATE TABLE IF NOT EXISTS order_events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, order_id TEXT NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
  status TEXT NOT NULL, ts REAL NOT NULL, UNIQUE(order_id, status));
CREATE TABLE IF NOT EXISTS groups(
  code TEXT PRIMARY KEY, owner_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  restaurant_id TEXT NOT NULL, created_at REAL NOT NULL, status TEXT NOT NULL DEFAULT 'open');
CREATE TABLE IF NOT EXISTS group_items(
  id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT NOT NULL REFERENCES groups(code) ON DELETE CASCADE,
  member_name TEXT NOT NULL, diet TEXT NOT NULL DEFAULT 'nonveg', allergens TEXT NOT NULL DEFAULT '[]',
  dish_id TEXT NOT NULL REFERENCES dishes(id), quantity INTEGER NOT NULL, added_at REAL NOT NULL);
"""


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(config.DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextlib.contextmanager
def db():
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    with db() as conn:
        conn.executescript(SCHEMA)
