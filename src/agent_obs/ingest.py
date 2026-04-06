import json
import os
import sqlite3
from pathlib import Path

from agent_obs.db import (
	delete_session_data,
	get_tracked_file,
	insert_gobs_repo,
	insert_message,
	insert_session,
	insert_tool_use,
	reset_ephemeral_tables,
	upsert_tracked_file,
)

SKIP_TYPES = {"file-history-snapshot", "progress"}
CLAUDE_PROJECTS_DIR = Path.home() / ".claude" / "projects"
GOBS_DB_PATH = Path.home() / ".local" / "share" / "gobs" / "repos.db"


def discover_sessions() -> list[Path]:
	if not CLAUDE_PROJECTS_DIR.exists():
		return []
	paths = []
	for project_dir in CLAUDE_PROJECTS_DIR.iterdir():
		if not project_dir.is_dir():
			continue
		for jsonl in project_dir.glob("*.jsonl"):
			paths.append(jsonl)
	return paths


def _extract_tool_uses(session_id: str, msg_uuid: str, content: list, timestamp: str) -> list[dict]:
	tool_uses = []
	if not isinstance(content, list):
		return tool_uses
	for block in content:
		if isinstance(block, dict) and block.get("type") == "tool_use":
			input_data = block.get("input", {})
			summary = ""
			if isinstance(input_data, dict):
				if "command" in input_data:
					summary = input_data["command"][:200]
				elif "pattern" in input_data:
					summary = input_data["pattern"][:200]
				elif "file_path" in input_data:
					summary = input_data["file_path"][:200]
				elif "prompt" in input_data:
					summary = input_data["prompt"][:200]
			tool_uses.append({
				"session_id": session_id,
				"message_uuid": msg_uuid,
				"tool_name": block.get("name", "unknown"),
				"input_summary": summary,
				"has_error": 0,
				"timestamp": timestamp,
			})
	return tool_uses


def parse_session(db: sqlite3.Connection, path: Path):
	session_id = path.stem
	message_count = 0
	min_ts = ""
	max_ts = ""
	first_cwd = ""
	git_branch = ""

	with open(path) as f:
		for line in f:
			line = line.strip()
			if not line:
				continue
			try:
				entry = json.loads(line)
			except json.JSONDecodeError:
				continue

			entry_type = entry.get("type", "")
			if entry_type in SKIP_TYPES:
				continue
			if entry_type == "system":
				continue

			timestamp = entry.get("timestamp", "")

			msg = entry.get("message", {})
			uuid = entry.get("uuid", "")
			if not uuid:
				continue

			if not first_cwd and entry.get("cwd"):
				first_cwd = entry["cwd"]
			if not git_branch and entry.get("gitBranch"):
				git_branch = entry["gitBranch"]

			role = msg.get("role", "")
			content = msg.get("content", "")
			content_str = json.dumps(content) if not isinstance(content, str) else content
			model = msg.get("model", "")

			usage = msg.get("usage", {})
			input_tokens = usage.get("input_tokens", 0)
			output_tokens = usage.get("output_tokens", 0)
			cache_read = usage.get("cache_read_input_tokens", 0)
			cache_creation = usage.get("cache_creation_input_tokens", 0)

			msg_data = {
				"uuid": uuid,
				"session_id": session_id,
				"parent_uuid": entry.get("parentUuid", ""),
				"type": entry_type,
				"role": role,
				"content": content_str,
				"model": model,
				"timestamp": timestamp,
				"input_tokens": input_tokens,
				"output_tokens": output_tokens,
				"cache_read_tokens": cache_read,
				"cache_creation_tokens": cache_creation,
			}
			insert_message(db, msg_data)
			message_count += 1
			if timestamp:
				if not min_ts or timestamp < min_ts:
					min_ts = timestamp
				if not max_ts or timestamp > max_ts:
					max_ts = timestamp

			if entry_type == "assistant" and isinstance(content, list):
				for tu in _extract_tool_uses(session_id, uuid, content, timestamp):
					insert_tool_use(db, tu)

	if message_count == 0:
		return

	project = os.path.basename(first_cwd) if first_cwd else path.parent.name

	insert_session(db, {
		"id": session_id,
		"project": project,
		"project_dir": first_cwd,
		"slug": path.parent.name,
		"cwd": first_cwd,
		"git_branch": git_branch,
		"start_ts": min_ts,
		"end_ts": max_ts,
		"message_count": message_count,
	})
	db.commit()


def load_gobs_data(db: sqlite3.Connection):
	if not GOBS_DB_PATH.exists():
		return

	gobs_db = sqlite3.connect(f"file:{GOBS_DB_PATH}?mode=ro", uri=True)
	gobs_db.row_factory = sqlite3.Row

	rows = gobs_db.execute("""
		SELECT r.id, r.name, r.path, r.current_branch, r.primary_language, r.last_edited,
			s.modified_count, s.untracked_count, s.ahead, s.behind,
			c.date as last_commit_date, c.message as last_commit_message
		FROM repositories r
		LEFT JOIN status_snapshots s ON s.repo_id = r.id
			AND s.id = (SELECT MAX(id) FROM status_snapshots WHERE repo_id = r.id)
		LEFT JOIN commits c ON c.repo_id = r.id
			AND c.id = (SELECT MAX(id) FROM commits WHERE repo_id = r.id)
		ORDER BY r.last_edited DESC
	""").fetchall()

	for row in rows:
		tags_rows = gobs_db.execute(
			"SELECT tag FROM tags WHERE repo_id = ?", (row["id"],)
		).fetchall()
		tags = json.dumps([t["tag"] for t in tags_rows])

		insert_gobs_repo(db, {
			"id": row["id"],
			"name": row["name"],
			"path": row["path"],
			"current_branch": row["current_branch"] or "",
			"primary_language": row["primary_language"] or "",
			"modified_count": row["modified_count"] or 0,
			"untracked_count": row["untracked_count"] or 0,
			"ahead": row["ahead"] or 0,
			"behind": row["behind"] or 0,
			"last_commit_date": row["last_commit_date"] or "",
			"last_commit_message": row["last_commit_message"] or "",
			"last_edited": row["last_edited"] or "",
			"tags": tags,
		})

	gobs_db.close()


def ingest_all(db: sqlite3.Connection) -> tuple[int, int]:
	paths = discover_sessions()
	total = len(paths)
	ingested = 0

	for path in paths:
		mtime = path.stat().st_mtime
		session_id = path.stem
		tracked = get_tracked_file(db, str(path))

		if tracked and tracked["mtime"] == mtime:
			continue

		if tracked:
			delete_session_data(db, tracked["session_id"])

		parse_session(db, path)
		upsert_tracked_file(db, str(path), mtime, session_id)
		db.commit()
		ingested += 1

	reset_ephemeral_tables(db)
	load_gobs_data(db)
	db.commit()

	return ingested, total
