"""Correlate tool calls with repositories by matching file paths to repo roots."""

import sqlite3


SCHEMA = """
DROP TABLE IF EXISTS tool_repo_map;
CREATE TABLE tool_repo_map (
	tool_use_id INTEGER NOT NULL REFERENCES tool_uses(id),
	repo_id INTEGER NOT NULL REFERENCES gobs_repos(id),
	file_path TEXT DEFAULT '',
	PRIMARY KEY (tool_use_id, repo_id)
);
"""


def init_correlation(db: sqlite3.Connection):
	db.executescript(SCHEMA)


def _extract_path(tool_name: str, input_summary: str) -> str | None:
	if not input_summary:
		return None
	if tool_name in ("Read", "Edit", "Write"):
		return input_summary
	if tool_name == "Bash":
		# best-effort: pull paths from cd/cat/etc — not reliable enough
		return None
	if tool_name in ("Glob", "Grep"):
		return input_summary
	return None


def build_mapping(db: sqlite3.Connection):
	repos = db.execute("SELECT id, path FROM gobs_repos").fetchall()
	if not repos:
		return

	# normalize: ensure trailing slash for prefix matching
	repo_paths = [(r["id"], r["path"].rstrip("/") + "/") for r in repos]
	# sort longest first so we match the most specific repo
	repo_paths.sort(key=lambda r: len(r[1]), reverse=True)

	tool_uses = db.execute("SELECT id, tool_name, input_summary FROM tool_uses").fetchall()

	mappings = []
	for tu in tool_uses:
		file_path = _extract_path(tu["tool_name"], tu["input_summary"])
		if not file_path:
			continue
		for repo_id, repo_prefix in repo_paths:
			if file_path.startswith(repo_prefix):
				mappings.append((tu["id"], repo_id, file_path))
				break

	if mappings:
		db.executemany(
			"INSERT OR IGNORE INTO tool_repo_map (tool_use_id, repo_id, file_path) VALUES (?, ?, ?)",
			mappings,
		)
		db.commit()


def query_repo_activity(db: sqlite3.Connection, since: str, until: str) -> list[dict]:
	rows = db.execute("""
		SELECT g.name, g.path, g.current_branch,
			COUNT(trm.tool_use_id) as tool_call_count,
			COUNT(DISTINCT tu.tool_name) as distinct_tools,
			GROUP_CONCAT(DISTINCT tu.tool_name) as tools_used
		FROM tool_repo_map trm
		JOIN gobs_repos g ON trm.repo_id = g.id
		JOIN tool_uses tu ON trm.tool_use_id = tu.id
		WHERE tu.timestamp >= ? AND tu.timestamp <= ?
		GROUP BY g.id
		ORDER BY tool_call_count DESC
	""", (since, until)).fetchall()
	return [dict(r) for r in rows]


def query_repo_files(db: sqlite3.Connection, repo_id: int, since: str, until: str) -> list[dict]:
	rows = db.execute("""
		SELECT trm.file_path, tu.tool_name, tu.timestamp, tu.has_error
		FROM tool_repo_map trm
		JOIN tool_uses tu ON trm.tool_use_id = tu.id
		WHERE trm.repo_id = ? AND tu.timestamp >= ? AND tu.timestamp <= ?
		ORDER BY tu.timestamp
	""", (repo_id, since, until)).fetchall()
	return [dict(r) for r in rows]


def query_unmatched_tools(db: sqlite3.Connection, since: str, until: str) -> list[dict]:
	rows = db.execute("""
		SELECT tu.tool_name, tu.input_summary, tu.timestamp
		FROM tool_uses tu
		LEFT JOIN tool_repo_map trm ON tu.id = trm.tool_use_id
		WHERE trm.tool_use_id IS NULL
			AND tu.tool_name IN ('Read', 'Edit', 'Write')
			AND tu.timestamp >= ? AND tu.timestamp <= ?
		ORDER BY tu.timestamp
	""", (since, until)).fetchall()
	return [dict(r) for r in rows]
