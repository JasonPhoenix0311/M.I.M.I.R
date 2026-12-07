"""Memoria persistente de conversaciones (SQLite local, en data/mimir.db)."""

import sqlite3
import time
from contextlib import contextmanager

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    title       TEXT NOT NULL,
    mode        TEXT NOT NULL DEFAULT 'general',
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id  INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role             TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content          TEXT NOT NULL,
    created_at       REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conversation_id, id);

-- Lo que Mimir ha aprendido del usuario (Fase 2).
CREATE TABLE IF NOT EXISTS facts (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    category         TEXT NOT NULL,
    project          TEXT,
    content          TEXT NOT NULL,
    importance       INTEGER NOT NULL DEFAULT 2,
    source           TEXT NOT NULL DEFAULT 'auto',      -- 'auto' (aprendido) o 'manual'
    conversation_id  INTEGER REFERENCES conversations(id) ON DELETE SET NULL,
    created_at       REAL NOT NULL,
    updated_at       REAL NOT NULL
);

-- Búsqueda de texto completo en el historial (sin acentos, sin mayúsculas).
CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
    content, content='messages', content_rowid='id',
    tokenize='unicode61 remove_diacritics 2'
);
CREATE TRIGGER IF NOT EXISTS messages_ai AFTER INSERT ON messages BEGIN
    INSERT INTO messages_fts(rowid, content) VALUES (new.id, new.content);
END;
CREATE TRIGGER IF NOT EXISTS messages_ad AFTER DELETE ON messages BEGIN
    INSERT INTO messages_fts(messages_fts, rowid, content) VALUES ('delete', old.id, old.content);
END;
"""

FACT_CATEGORIES = {
    "perfil": "Quién es",
    "habilidad": "Habilidades",
    "proyecto": "Proyectos",
    "objetivo": "Objetivos",
    "preferencia": "Preferencias",
    "complicidad": "Complicidad",   # bromas internas, anécdotas, lo que le hace reír
    "contexto": "Contexto",
}


@contextmanager
def _db():
    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init() -> None:
    with _db() as conn:
        had_fts = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name = 'messages_fts'"
        ).fetchone()
        conn.executescript(SCHEMA)
        if not had_fts:  # indexa los mensajes que ya existían antes de la Fase 2
            conn.execute("INSERT INTO messages_fts(messages_fts) VALUES ('rebuild')")
        # Mensajes ocultos: Mimir los recuerda pero la interfaz no los muestra (p. ej. Luz Nocturna).
        cols = [r[1] for r in conn.execute("PRAGMA table_info(messages)")]
        if "hidden" not in cols:
            conn.execute("ALTER TABLE messages ADD COLUMN hidden INTEGER NOT NULL DEFAULT 0")
        conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")


# ---------------------------------------------------------------- chat único (etapa de entrenamiento)

MAIN_TITLE = "Mimir · entrenamiento"


def main_conversation_id() -> int:
    """La conversación única donde va todo (texto, voz, orbe, concentración)."""
    with _db() as conn:
        row = conn.execute("SELECT value FROM meta WHERE key = 'main_conversation'").fetchone()
        if row and conn.execute("SELECT 1 FROM conversations WHERE id = ?", (int(row[0]),)).fetchone():
            return int(row[0])
        now = time.time()
        cid = conn.execute(
            "INSERT INTO conversations (title, mode, created_at, updated_at) VALUES (?, 'general', ?, ?)",
            (MAIN_TITLE, now, now)).lastrowid
        conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('main_conversation', ?)", (str(cid),))
        return cid


def create_conversation(title: str, mode: str) -> int:
    now = time.time()
    with _db() as conn:
        cur = conn.execute(
            "INSERT INTO conversations (title, mode, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (title[:80] or "Nueva conversación", mode, now, now),
        )
        return cur.lastrowid


def conversation_exists(conv_id: int) -> bool:
    with _db() as conn:
        return conn.execute("SELECT 1 FROM conversations WHERE id = ?", (conv_id,)).fetchone() is not None


def backup_db(label: str = "copia") -> str:
    """Copia de seguridad consistente de la base de datos (aunque Mimir esté abierto)."""
    from datetime import datetime

    folder = config.DATA_DIR / "backups"
    folder.mkdir(exist_ok=True)
    dest = folder / f"mimir-{label}-{datetime.now():%Y%m%d-%H%M%S}.db"
    src = sqlite3.connect(config.DB_PATH)
    dst = sqlite3.connect(dest)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return str(dest)


def merge_into_main(clean_garbage: bool = False) -> dict:
    """Mueve todas las conversaciones al chat único, en orden cronológico.

    clean_garbage: borra además las "transcripciones" que Whisper inventó repitiendo su pista
    (y la respuesta de Mimir a cada una). No toca nada más.
    """
    from .voice import _prompt_leak

    main = main_conversation_id()
    removed = moved = 0
    with _db() as conn:
        others = [r[0] for r in conn.execute("SELECT id FROM conversations WHERE id != ?", (main,))]
        if clean_garbage:
            for cid in others + [main]:
                msgs = conn.execute("SELECT id, role, content FROM messages WHERE conversation_id = ? ORDER BY id",
                                    (cid,)).fetchall()
                for i, m in enumerate(msgs):
                    if m["role"] == "user" and _prompt_leak(m["content"]):
                        conn.execute("DELETE FROM messages WHERE id = ?", (m["id"],))
                        removed += 1
                        if i + 1 < len(msgs) and msgs[i + 1]["role"] == "assistant":
                            conn.execute("DELETE FROM messages WHERE id = ?", (msgs[i + 1]["id"],))
                            removed += 1
        if others:
            q = ",".join("?" * len(others))
            moved = conn.execute(f"UPDATE messages SET conversation_id = ? WHERE conversation_id IN ({q})",
                                 (main, *others)).rowcount
            conn.execute(f"UPDATE facts SET conversation_id = ? WHERE conversation_id IN ({q})", (main, *others))
            conn.execute(f"DELETE FROM conversations WHERE id IN ({q})", others)
        conn.execute("UPDATE conversations SET updated_at = ? WHERE id = ?", (time.time(), main))
    return {"main": main, "merged_conversations": len(others), "moved_messages": moved, "removed_garbage": removed}


def add_message(conv_id: int, role: str, content: str, hidden: bool = False) -> None:
    now = time.time()
    with _db() as conn:
        conn.execute(
            "INSERT INTO messages (conversation_id, role, content, created_at, hidden) VALUES (?, ?, ?, ?, ?)",
            (conv_id, role, content, now, int(hidden)),
        )
        conn.execute("UPDATE conversations SET updated_at = ? WHERE id = ?", (now, conv_id))


def get_messages(conv_id: int, limit: int | None = None, include_hidden: bool = True) -> list[dict]:
    """include_hidden=True para el contexto del modelo; False para mostrar en la interfaz."""
    vis = "" if include_hidden else " AND hidden = 0"
    with _db() as conn:
        if limit:
            rows = conn.execute(
                f"SELECT * FROM (SELECT role, content, id FROM messages WHERE conversation_id = ?{vis} "
                "ORDER BY id DESC LIMIT ?) ORDER BY id",
                (conv_id, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                f"SELECT role, content FROM messages WHERE conversation_id = ?{vis} ORDER BY id", (conv_id,)
            ).fetchall()
    return [{"role": r["role"], "content": r["content"]} for r in rows]


def list_conversations() -> list[dict]:
    with _db() as conn:
        rows = conn.execute(
            "SELECT id, title, mode, updated_at FROM conversations ORDER BY updated_at DESC"
        ).fetchall()
    return [dict(r) for r in rows]


def delete_conversation(conv_id: int) -> None:
    with _db() as conn:
        conn.execute("DELETE FROM conversations WHERE id = ?", (conv_id,))


# ---------------------------------------------------------------- hechos (Fase 2)

def list_facts() -> list[dict]:
    with _db() as conn:
        rows = conn.execute(
            "SELECT id, category, project, content, importance, source, updated_at FROM facts "
            "ORDER BY importance DESC, updated_at DESC"
        ).fetchall()
    return [dict(r) for r in rows]


def add_fact(category: str, content: str, project: str | None = None, importance: int = 2,
             source: str = "auto", conversation_id: int | None = None) -> int:
    now = time.time()
    category = category if category in FACT_CATEGORIES else "contexto"
    with _db() as conn:
        cur = conn.execute(
            "INSERT INTO facts (category, project, content, importance, source, conversation_id, "
            "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (category, project or None, content.strip(), max(1, min(int(importance), 3)),
             source, conversation_id, now, now),
        )
        return cur.lastrowid


def update_fact(fact_id: int, content: str | None = None, importance: int | None = None,
                category: str | None = None, project: str | None = None) -> bool:
    sets, args = ["updated_at = ?"], [time.time()]
    if content:
        sets.append("content = ?"); args.append(content.strip())
    if importance:
        sets.append("importance = ?"); args.append(max(1, min(int(importance), 3)))
    if category in FACT_CATEGORIES:
        sets.append("category = ?"); args.append(category)
    if project is not None:
        sets.append("project = ?"); args.append(project or None)
    with _db() as conn:
        cur = conn.execute(f"UPDATE facts SET {', '.join(sets)} WHERE id = ?", (*args, fact_id))
        return cur.rowcount > 0


def get_fact(fact_id: int) -> dict | None:
    with _db() as conn:
        row = conn.execute("SELECT * FROM facts WHERE id = ?", (fact_id,)).fetchone()
    return dict(row) if row else None


def delete_fact(fact_id: int) -> bool:
    with _db() as conn:
        return conn.execute("DELETE FROM facts WHERE id = ?", (fact_id,)).rowcount > 0


# ---------------------------------------------------------------- búsqueda en historial

def search_messages(query: str, limit: int = 8, exclude_conversation: int | None = None) -> list[dict]:
    """Busca en todas las conversaciones pasadas. Devuelve fragmentos con contexto."""
    import re

    words = [w for w in re.findall(r"\w+", query, flags=re.UNICODE) if len(w) > 2]
    if not words:
        return []
    fts_query = " OR ".join(f'"{w}"*' for w in words)
    with _db() as conn:
        rows = conn.execute(
            "SELECT m.conversation_id, c.title, m.role, m.created_at, "
            "snippet(messages_fts, 0, '«', '»', ' … ', 40) AS fragmento "
            "FROM messages_fts JOIN messages m ON m.id = messages_fts.rowid "
            "JOIN conversations c ON c.id = m.conversation_id "
            "WHERE messages_fts MATCH ? AND (? IS NULL OR m.conversation_id != ?) "
            "ORDER BY bm25(messages_fts) LIMIT ?",
            (fts_query, exclude_conversation, exclude_conversation, limit),
        ).fetchall()
    return [dict(r) for r in rows]
