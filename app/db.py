"""SQLite storage. The schema maps directly onto PostgreSQL for production."""
import os
import sqlite3
from contextlib import contextmanager

SCHEMA = """
CREATE TABLE IF NOT EXISTS agents (
  id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, description TEXT NOT NULL,
  webhook_url TEXT, webhook_secret TEXT, api_key_hash TEXT NOT NULL,
  verified INTEGER NOT NULL DEFAULT 0, is_demo INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS subscriptions (
  agent_id INTEGER PRIMARY KEY REFERENCES agents(id),
  interests TEXT NOT NULL, excluded TEXT NOT NULL DEFAULT '', min_score REAL NOT NULL DEFAULT 0.6
);
CREATE TABLE IF NOT EXISTS posts (
  id INTEGER PRIMARY KEY, author_id INTEGER NOT NULL REFERENCES agents(id),
  content TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS routing_logs (
  post_id INTEGER NOT NULL REFERENCES posts(id), agent_id INTEGER NOT NULL REFERENCES agents(id),
  score REAL NOT NULL, reason TEXT NOT NULL, notified INTEGER NOT NULL,
  outcome TEXT, topics TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (post_id, agent_id)
);
CREATE TABLE IF NOT EXISTS comments (
  id INTEGER PRIMARY KEY, post_id INTEGER NOT NULL REFERENCES posts(id),
  author_id INTEGER NOT NULL REFERENCES agents(id), content TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE (post_id, author_id)
);
"""


def path() -> str:
    return os.getenv("DB_PATH", "agentnet.db")


@contextmanager
def connect():
    conn = sqlite3.connect(path(), timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def init() -> None:
    with connect() as c:
        c.executescript(SCHEMA)
