import sqlite3
import json
import logging
from pathlib import Path
from typing import Optional, List
from bot.config import DB_FILE, DEFAULT_VOLUME
from bot.music_library import Song

log = logging.getLogger("iSai.db")


def _get_connection(db_file: Path = DB_FILE):
    return sqlite3.connect(db_file, timeout=10.0)


def init_db(db_file: Path = DB_FILE):
    """Initializes the database schema."""
    with _get_connection(db_file) as conn:
        cursor = conn.cursor()
        cursor.execute('PRAGMA journal_mode=WAL')

        cursor.execute('''
            CREATE TABLE IF NOT EXISTS player_state (
                guild_id INTEGER PRIMARY KEY,
                volume REAL,
                loop_song BOOLEAN,
                loop_queue BOOLEAN,
                autoplay BOOLEAN,
                text_channel_id INTEGER,
                last_message_id INTEGER,
                current_song_json TEXT
            )
        ''')

        cursor.execute('''
            CREATE TABLE IF NOT EXISTS queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER,
                song_json TEXT,
                position INTEGER
            )
        ''')

        cursor.execute('''
            CREATE TABLE IF NOT EXISTS history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER,
                song_json TEXT,
                position INTEGER
            )
        ''')

        conn.commit()
        log.info(f"Database initialized at {db_file}")


def get_player_state(guild_id: int, db_file: Path = DB_FILE) -> dict:
    with _get_connection(db_file) as conn:
        cursor = conn.cursor()
        cursor.execute(
            'SELECT volume, loop_song, loop_queue, autoplay, text_channel_id, last_message_id, current_song_json '
            'FROM player_state WHERE guild_id = ?',
            (guild_id,),
        )
        row = cursor.fetchone()

        if row:
            return {
                'volume': row[0] if row[0] is not None else DEFAULT_VOLUME,
                'loop_song': bool(row[1]),
                'loop_queue': bool(row[2]),
                'autoplay': bool(row[3]),
                'text_channel_id': row[4],
                'last_message_id': row[5],
                'current_song': Song.from_dict(json.loads(row[6])) if row[6] else None,
            }

        state = {
            'volume': DEFAULT_VOLUME,
            'loop_song': False,
            'loop_queue': False,
            'autoplay': False,
            'text_channel_id': None,
            'last_message_id': None,
            'current_song': None,
        }
        cursor.execute('''
            INSERT INTO player_state (guild_id, volume, loop_song, loop_queue, autoplay, text_channel_id, last_message_id, current_song_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ''', (guild_id, state['volume'], 0, 0, 0, None, None, None))
        conn.commit()
        return state


def update_player_state(guild_id: int, db_file: Path = DB_FILE, **kwargs):
    valid_keys = {'volume', 'loop_song', 'loop_queue', 'autoplay', 'text_channel_id', 'last_message_id', 'current_song_json'}
    updates = []
    values = []

    for k, v in kwargs.items():
        if k in valid_keys:
            updates.append(f"{k} = ?")
            if isinstance(v, bool):
                values.append(int(v))
            elif k == 'current_song_json':
                values.append(json.dumps(v.to_dict()) if v else None)
            else:
                values.append(v)

    if not updates:
        return

    values.append(guild_id)
    query = f"UPDATE player_state SET {', '.join(updates)} WHERE guild_id = ?"

    with _get_connection(db_file) as conn:
        cursor = conn.cursor()
        cursor.execute('SELECT 1 FROM player_state WHERE guild_id = ?', (guild_id,))
        if not cursor.fetchone():
            get_player_state(guild_id, db_file=db_file)
        cursor.execute(query, tuple(values))
        conn.commit()


# --- Queue Methods ---
def enqueue(guild_id: int, song: Song, db_file: Path = DB_FILE) -> int:
    with _get_connection(db_file) as conn:
        cursor = conn.cursor()
        cursor.execute('SELECT MAX(position) FROM queue WHERE guild_id = ?', (guild_id,))
        max_pos = cursor.fetchone()[0]
        pos = (max_pos or 0) + 1

        cursor.execute(
            'INSERT INTO queue (guild_id, song_json, position) VALUES (?, ?, ?)',
            (guild_id, json.dumps(song.to_dict()), pos),
        )
        conn.commit()

        cursor.execute('SELECT COUNT(*) FROM queue WHERE guild_id = ?', (guild_id,))
        return cursor.fetchone()[0]


def get_queue(guild_id: int, db_file: Path = DB_FILE) -> List[Song]:
    with _get_connection(db_file) as conn:
        cursor = conn.cursor()
        cursor.execute('SELECT song_json FROM queue WHERE guild_id = ? ORDER BY position ASC', (guild_id,))
        rows = cursor.fetchall()
        return [Song.from_dict(json.loads(row[0])) for row in rows]


def get_queue_length(guild_id: int, db_file: Path = DB_FILE) -> int:
    with _get_connection(db_file) as conn:
        cursor = conn.cursor()
        cursor.execute('SELECT COUNT(*) FROM queue WHERE guild_id = ?', (guild_id,))
        return cursor.fetchone()[0]


def pop_next(guild_id: int, db_file: Path = DB_FILE) -> Optional[Song]:
    with _get_connection(db_file) as conn:
        cursor = conn.cursor()
        cursor.execute('SELECT id, song_json FROM queue WHERE guild_id = ? ORDER BY position ASC LIMIT 1', (guild_id,))
        row = cursor.fetchone()

        if row:
            cursor.execute('DELETE FROM queue WHERE id = ?', (row[0],))
            conn.commit()
            return Song.from_dict(json.loads(row[1]))
        return None


def clear_queue(guild_id: int, db_file: Path = DB_FILE):
    with _get_connection(db_file) as conn:
        cursor = conn.cursor()
        cursor.execute('DELETE FROM queue WHERE guild_id = ?', (guild_id,))
        conn.commit()


def shuffle_queue(guild_id: int, db_file: Path = DB_FILE):
    import random
    with _get_connection(db_file) as conn:
        cursor = conn.cursor()
        cursor.execute('SELECT id FROM queue WHERE guild_id = ?', (guild_id,))
        ids = [row[0] for row in cursor.fetchall()]

        if not ids:
            return

        random.shuffle(ids)
        for i, doc_id in enumerate(ids):
            cursor.execute('UPDATE queue SET position = ? WHERE id = ?', (i, doc_id))
        conn.commit()


def push_front(guild_id: int, song: Song, db_file: Path = DB_FILE):
    with _get_connection(db_file) as conn:
        cursor = conn.cursor()
        cursor.execute('SELECT MIN(position) FROM queue WHERE guild_id = ?', (guild_id,))
        min_pos = cursor.fetchone()[0]
        pos = (min_pos or 0) - 1

        cursor.execute(
            'INSERT INTO queue (guild_id, song_json, position) VALUES (?, ?, ?)',
            (guild_id, json.dumps(song.to_dict()), pos),
        )
        conn.commit()


# --- History Methods ---
def push_history(guild_id: int, song: Song, max_len: int = 10, db_file: Path = DB_FILE):
    with _get_connection(db_file) as conn:
        cursor = conn.cursor()
        cursor.execute('SELECT MAX(position) FROM history WHERE guild_id = ?', (guild_id,))
        max_pos = cursor.fetchone()[0]
        pos = (max_pos or 0) + 1

        cursor.execute(
            'INSERT INTO history (guild_id, song_json, position) VALUES (?, ?, ?)',
            (guild_id, json.dumps(song.to_dict()), pos),
        )

        cursor.execute('SELECT COUNT(*) FROM history WHERE guild_id = ?', (guild_id,))
        count = cursor.fetchone()[0]

        if count > max_len:
            limit = count - max_len
            cursor.execute(
                'DELETE FROM history WHERE id IN (SELECT id FROM history WHERE guild_id = ? ORDER BY position ASC LIMIT ?)',
                (guild_id, limit),
            )

        conn.commit()


def pop_history(guild_id: int, db_file: Path = DB_FILE) -> Optional[Song]:
    with _get_connection(db_file) as conn:
        cursor = conn.cursor()
        cursor.execute('SELECT id, song_json FROM history WHERE guild_id = ? ORDER BY position DESC LIMIT 1', (guild_id,))
        row = cursor.fetchone()

        if row:
            cursor.execute('DELETE FROM history WHERE id = ?', (row[0],))
            conn.commit()
            return Song.from_dict(json.loads(row[1]))
        return None


def get_history(guild_id: int, db_file: Path = DB_FILE) -> List[Song]:
    with _get_connection(db_file) as conn:
        cursor = conn.cursor()
        cursor.execute('SELECT song_json FROM history WHERE guild_id = ? ORDER BY position ASC', (guild_id,))
        rows = cursor.fetchall()
        return [Song.from_dict(json.loads(row[0])) for row in rows]


def clear_history(guild_id: int, db_file: Path = DB_FILE):
    with _get_connection(db_file) as conn:
        cursor = conn.cursor()
        cursor.execute('DELETE FROM history WHERE guild_id = ?', (guild_id,))
        conn.commit()
