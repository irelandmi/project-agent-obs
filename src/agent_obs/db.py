import sqlite3
from pathlib import Path

DB_PATH = Path.home() / ".local" / "share" / "agent-obs" / "agent-obs.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
	id TEXT PRIMARY KEY,
	project TEXT NOT NULL,
	project_dir TEXT NOT NULL,
	slug TEXT DEFAULT '',
	cwd TEXT DEFAULT '',
	git_branch TEXT DEFAULT '',
	start_ts TEXT,
	end_ts TEXT,
	message_count INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS messages (
	uuid TEXT PRIMARY KEY,
	session_id TEXT NOT NULL REFERENCES sessions(id),
	parent_uuid TEXT,
	type TEXT NOT NULL,
	role TEXT DEFAULT '',
	content TEXT DEFAULT '',
	model TEXT DEFAULT '',
	timestamp TEXT NOT NULL,
	input_tokens INTEGER DEFAULT 0,
	output_tokens INTEGER DEFAULT 0,
	cache_read_tokens INTEGER DEFAULT 0,
	cache_creation_tokens INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS tool_uses (
	id INTEGER PRIMARY KEY AUTOINCREMENT,
	session_id TEXT NOT NULL REFERENCES sessions(id),
	message_uuid TEXT NOT NULL REFERENCES messages(uuid),
	tool_name TEXT NOT NULL,
	input_summary TEXT DEFAULT '',
	has_error INTEGER DEFAULT 0,
	timestamp TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS file_tracking (
	path TEXT PRIMARY KEY,
	mtime REAL NOT NULL,
	session_id TEXT NOT NULL
);
"""

EPHEMERAL_SCHEMA = """
DROP TABLE IF EXISTS tool_repo_map;
DROP TABLE IF EXISTS gobs_repos;

CREATE TABLE gobs_repos (
	id INTEGER PRIMARY KEY,
	name TEXT NOT NULL,
	path TEXT NOT NULL,
	current_branch TEXT DEFAULT '',
	primary_language TEXT DEFAULT '',
	modified_count INTEGER DEFAULT 0,
	untracked_count INTEGER DEFAULT 0,
	ahead INTEGER DEFAULT 0,
	behind INTEGER DEFAULT 0,
	last_commit_date TEXT DEFAULT '',
	last_commit_message TEXT DEFAULT '',
	last_edited TEXT DEFAULT '',
	tags TEXT DEFAULT '[]'
);
"""


def create_db(path: str | None = None) -> sqlite3.Connection:
	if path is None:
		db = sqlite3.connect(":memory:")
	else:
		Path(path).parent.mkdir(parents=True, exist_ok=True)
		db = sqlite3.connect(path)
		db.execute("PRAGMA journal_mode=WAL")
	db.row_factory = sqlite3.Row
	db.executescript(SCHEMA)
	return db


def open_db() -> sqlite3.Connection:
	return create_db(str(DB_PATH))


def reset_ephemeral_tables(db: sqlite3.Connection):
	db.executescript(EPHEMERAL_SCHEMA)


def get_tracked_file(db: sqlite3.Connection, path: str) -> dict | None:
	row = db.execute("SELECT * FROM file_tracking WHERE path = ?", (path,)).fetchone()
	return dict(row) if row else None


def upsert_tracked_file(db: sqlite3.Connection, path: str, mtime: float, session_id: str):
	db.execute(
		"INSERT OR REPLACE INTO file_tracking (path, mtime, session_id) VALUES (?, ?, ?)",
		(path, mtime, session_id),
	)


def delete_session_data(db: sqlite3.Connection, session_id: str):
	db.execute("DELETE FROM tool_uses WHERE session_id = ?", (session_id,))
	db.execute("DELETE FROM messages WHERE session_id = ?", (session_id,))
	db.execute("DELETE FROM sessions WHERE id = ?", (session_id,))


def insert_session(db: sqlite3.Connection, data: dict):
	db.execute(
		"""INSERT OR REPLACE INTO sessions
		(id, project, project_dir, slug, cwd, git_branch, start_ts, end_ts, message_count)
		VALUES (:id, :project, :project_dir, :slug, :cwd, :git_branch, :start_ts, :end_ts, :message_count)""",
		data,
	)


def insert_message(db: sqlite3.Connection, data: dict):
	db.execute(
		"""INSERT OR REPLACE INTO messages
		(uuid, session_id, parent_uuid, type, role, content, model, timestamp,
		 input_tokens, output_tokens, cache_read_tokens, cache_creation_tokens)
		VALUES (:uuid, :session_id, :parent_uuid, :type, :role, :content, :model, :timestamp,
		 :input_tokens, :output_tokens, :cache_read_tokens, :cache_creation_tokens)""",
		data,
	)


def insert_tool_use(db: sqlite3.Connection, data: dict):
	db.execute(
		"""INSERT INTO tool_uses
		(session_id, message_uuid, tool_name, input_summary, has_error, timestamp)
		VALUES (:session_id, :message_uuid, :tool_name, :input_summary, :has_error, :timestamp)""",
		data,
	)


def insert_gobs_repo(db: sqlite3.Connection, data: dict):
	db.execute(
		"""INSERT OR REPLACE INTO gobs_repos
		(id, name, path, current_branch, primary_language, modified_count, untracked_count,
		 ahead, behind, last_commit_date, last_commit_message, last_edited, tags)
		VALUES (:id, :name, :path, :current_branch, :primary_language, :modified_count, :untracked_count,
		 :ahead, :behind, :last_commit_date, :last_commit_message, :last_edited, :tags)""",
		data,
	)


def query_messages_in_range(db: sqlite3.Connection, since: str, until: str) -> list[dict]:
	rows = db.execute(
		"""SELECT m.*, s.project, s.project_dir, s.git_branch
		FROM messages m
		JOIN sessions s ON m.session_id = s.id
		WHERE m.timestamp >= ? AND m.timestamp <= ?
		ORDER BY m.timestamp""",
		(since, until),
	).fetchall()
	return [dict(r) for r in rows]


def query_sessions_in_range(db: sqlite3.Connection, since: str, until: str) -> list[dict]:
	rows = db.execute(
		"""SELECT * FROM sessions
		WHERE (start_ts >= ? AND start_ts <= ?)
		   OR (end_ts >= ? AND end_ts <= ?)
		ORDER BY start_ts""",
		(since, until, since, until),
	).fetchall()
	return [dict(r) for r in rows]


def query_tool_summary(db: sqlite3.Connection, since: str, until: str) -> list[dict]:
	rows = db.execute(
		"""SELECT tool_name, COUNT(*) as count, SUM(has_error) as errors
		FROM tool_uses
		WHERE timestamp >= ? AND timestamp <= ?
		GROUP BY tool_name
		ORDER BY count DESC""",
		(since, until),
	).fetchall()
	return [dict(r) for r in rows]


def query_gobs_repos(db: sqlite3.Connection) -> list[dict]:
	rows = db.execute("SELECT * FROM gobs_repos ORDER BY last_edited DESC").fetchall()
	return [dict(r) for r in rows]
