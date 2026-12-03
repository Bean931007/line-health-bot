"""對話紀錄：用 SQLite 存，每個 LINE userId 的資料彼此分開。"""
import os
import sqlite3
import time

DB_PATH = os.environ.get("DB_PATH", "chat.db")
MAX_TURNS = 10  # 只把最近 10 輪對話送給 Gemini，避免 token 越用越多


def _connect():
    return sqlite3.connect(DB_PATH)


def init_db():
    with _connect() as conn:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                role TEXT NOT NULL,          -- 'user' 或 'model'
                content TEXT NOT NULL,
                created_at REAL NOT NULL
            )"""
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_user ON messages(user_id, id)")


def get_history(user_id, max_turns=MAX_TURNS):
    """回傳 [(role, content), ...]，由舊到新。只查這個 user_id 的資料。"""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT role, content FROM messages WHERE user_id = ? ORDER BY id DESC LIMIT ?",
            (user_id, max_turns * 2),
        ).fetchall()
    return list(reversed(rows))


def add_exchange(user_id, user_text, bot_text):
    now = time.time()
    with _connect() as conn:
        conn.executemany(
            "INSERT INTO messages (user_id, role, content, created_at) VALUES (?, ?, ?, ?)",
            [(user_id, "user", user_text, now), (user_id, "model", bot_text, now)],
        )


def clear_history(user_id):
    with _connect() as conn:
        conn.execute("DELETE FROM messages WHERE user_id = ?", (user_id,))
