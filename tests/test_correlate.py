import unittest
from datetime import datetime, timedelta, timezone

from agent_obs.correlate import build_mapping, init_correlation, query_repo_activity, query_repo_files, query_unmatched_tools
from agent_obs.db import create_db, insert_gobs_repo, insert_message, insert_session, insert_tool_use, reset_ephemeral_tables


def _ts(offset_hours=0):
	dt = datetime.now(timezone.utc) - timedelta(hours=offset_hours)
	return dt.isoformat()


def _setup_db():
	db = create_db()
	reset_ephemeral_tables(db)
	init_correlation(db)

	insert_gobs_repo(db, {
		"id": 1, "name": "my-app", "path": "/Users/dev/workspace/my-app",
		"current_branch": "main", "primary_language": "Python",
		"modified_count": 2, "untracked_count": 0, "ahead": 0, "behind": 0,
		"last_commit_date": _ts(1), "last_commit_message": "feat: stuff",
		"last_edited": _ts(0), "tags": "[]",
	})
	insert_gobs_repo(db, {
		"id": 2, "name": "other-repo", "path": "/Users/dev/workspace/other-repo",
		"current_branch": "dev", "primary_language": "Rust",
		"modified_count": 0, "untracked_count": 0, "ahead": 0, "behind": 0,
		"last_commit_date": _ts(2), "last_commit_message": "init",
		"last_edited": _ts(1), "tags": "[]",
	})

	insert_session(db, {
		"id": "s1", "project": "my-app", "project_dir": "/Users/dev/workspace/my-app",
		"slug": "", "cwd": "/Users/dev/workspace/my-app", "git_branch": "main",
		"start_ts": _ts(2), "end_ts": _ts(0), "message_count": 3,
	})

	ts = _ts(1)
	insert_message(db, {
		"uuid": "m1", "session_id": "s1", "parent_uuid": "", "type": "user",
		"role": "user", "content": "fix bug", "model": "", "timestamp": ts,
		"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "cache_creation_tokens": 0,
	})
	insert_message(db, {
		"uuid": "m2", "session_id": "s1", "parent_uuid": "m1", "type": "assistant",
		"role": "assistant", "content": "[]", "model": "sonnet", "timestamp": ts,
		"input_tokens": 100, "output_tokens": 50, "cache_read_tokens": 0, "cache_creation_tokens": 0,
	})

	insert_tool_use(db, {
		"session_id": "s1", "message_uuid": "m2", "tool_name": "Read",
		"input_summary": "/Users/dev/workspace/my-app/src/main.py",
		"has_error": 0, "timestamp": ts,
	})
	insert_tool_use(db, {
		"session_id": "s1", "message_uuid": "m2", "tool_name": "Edit",
		"input_summary": "/Users/dev/workspace/my-app/src/main.py",
		"has_error": 0, "timestamp": ts,
	})
	insert_tool_use(db, {
		"session_id": "s1", "message_uuid": "m2", "tool_name": "Read",
		"input_summary": "/Users/dev/workspace/other-repo/Cargo.toml",
		"has_error": 0, "timestamp": ts,
	})
	insert_tool_use(db, {
		"session_id": "s1", "message_uuid": "m2", "tool_name": "Read",
		"input_summary": "/tmp/random/file.txt",
		"has_error": 0, "timestamp": ts,
	})
	insert_tool_use(db, {
		"session_id": "s1", "message_uuid": "m2", "tool_name": "Bash",
		"input_summary": "ls -la",
		"has_error": 0, "timestamp": ts,
	})

	db.commit()
	return db


class TestCorrelate(unittest.TestCase):
	def test_build_mapping(self):
		db = _setup_db()
		build_mapping(db)

		rows = db.execute("SELECT * FROM tool_repo_map").fetchall()
		self.assertEqual(len(rows), 3)  # 2 my-app + 1 other-repo

	def test_repo_activity(self):
		db = _setup_db()
		build_mapping(db)

		since = _ts(3)
		until = _ts(-1)
		activity = query_repo_activity(db, since, until)

		by_name = {r["name"]: r for r in activity}
		self.assertIn("my-app", by_name)
		self.assertIn("other-repo", by_name)
		self.assertEqual(by_name["my-app"]["tool_call_count"], 2)
		self.assertEqual(by_name["other-repo"]["tool_call_count"], 1)

	def test_repo_files(self):
		db = _setup_db()
		build_mapping(db)

		since = _ts(3)
		until = _ts(-1)
		files = query_repo_files(db, 1, since, until)

		paths = [f["file_path"] for f in files]
		self.assertTrue(all("/my-app/" in p for p in paths))
		self.assertEqual(len(files), 2)

	def test_unmatched_tools(self):
		db = _setup_db()
		build_mapping(db)

		since = _ts(3)
		until = _ts(-1)
		unmatched = query_unmatched_tools(db, since, until)

		# /tmp/random/file.txt doesn't match any repo
		self.assertEqual(len(unmatched), 1)
		self.assertIn("/tmp/random", unmatched[0]["input_summary"])

	def test_no_repos_no_crash(self):
		db = create_db()
		reset_ephemeral_tables(db)
		init_correlation(db)
		build_mapping(db)
		rows = db.execute("SELECT * FROM tool_repo_map").fetchall()
		self.assertEqual(len(rows), 0)

	def test_longest_prefix_wins(self):
		"""Nested repo paths should match the most specific one."""
		db = create_db()
		reset_ephemeral_tables(db)
		init_correlation(db)

		insert_gobs_repo(db, {
			"id": 10, "name": "parent", "path": "/Users/dev/workspace",
			"current_branch": "", "primary_language": "", "modified_count": 0,
			"untracked_count": 0, "ahead": 0, "behind": 0,
			"last_commit_date": "", "last_commit_message": "",
			"last_edited": "", "tags": "[]",
		})
		insert_gobs_repo(db, {
			"id": 11, "name": "child", "path": "/Users/dev/workspace/child",
			"current_branch": "", "primary_language": "", "modified_count": 0,
			"untracked_count": 0, "ahead": 0, "behind": 0,
			"last_commit_date": "", "last_commit_message": "",
			"last_edited": "", "tags": "[]",
		})

		insert_session(db, {
			"id": "sx", "project": "x", "project_dir": "", "slug": "", "cwd": "",
			"git_branch": "", "start_ts": _ts(1), "end_ts": _ts(0), "message_count": 1,
		})
		insert_message(db, {
			"uuid": "mx", "session_id": "sx", "parent_uuid": "", "type": "assistant",
			"role": "assistant", "content": "[]", "model": "", "timestamp": _ts(0.5),
			"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "cache_creation_tokens": 0,
		})
		insert_tool_use(db, {
			"session_id": "sx", "message_uuid": "mx", "tool_name": "Read",
			"input_summary": "/Users/dev/workspace/child/src/lib.rs",
			"has_error": 0, "timestamp": _ts(0.5),
		})

		db.commit()
		build_mapping(db)

		rows = db.execute("SELECT repo_id FROM tool_repo_map").fetchall()
		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0]["repo_id"], 11)  # child, not parent


if __name__ == "__main__":
	unittest.main()
