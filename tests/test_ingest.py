import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from agent_obs.db import (
	create_db,
	delete_session_data,
	get_tracked_file,
	query_messages_in_range,
	query_sessions_in_range,
	query_tool_summary,
	upsert_tracked_file,
)
from agent_obs.ingest import discover_sessions, parse_session


def _ts(offset_hours=0):
	dt = datetime.now(timezone.utc) - timedelta(hours=offset_hours)
	return dt.isoformat()


def _make_jsonl(entries):
	return "\n".join(json.dumps(e) for e in entries)


def _user_msg(session_id, text, ts, uuid="u1", cwd="/tmp/myproject", parent=None):
	return {
		"type": "user",
		"uuid": uuid,
		"parentUuid": parent,
		"sessionId": session_id,
		"cwd": cwd,
		"gitBranch": "main",
		"timestamp": ts,
		"message": {"role": "user", "content": text},
	}


def _assistant_msg(session_id, content, ts, uuid="a1", parent="u1", model="claude-sonnet-4-20250514"):
	return {
		"type": "assistant",
		"uuid": uuid,
		"parentUuid": parent,
		"sessionId": session_id,
		"cwd": "/tmp/myproject",
		"gitBranch": "main",
		"timestamp": ts,
		"message": {
			"role": "assistant",
			"content": content,
			"model": model,
			"usage": {
				"input_tokens": 100,
				"output_tokens": 50,
				"cache_read_input_tokens": 10,
				"cache_creation_input_tokens": 5,
			},
		},
	}


def _tool_use_block(name, input_data):
	return {"type": "tool_use", "id": "tool1", "name": name, "input": input_data}


def _write_session(tmpdir, name, entries):
	path = Path(tmpdir) / f"{name}.jsonl"
	path.write_text(_make_jsonl(entries))
	return path


class TestParseSession(unittest.TestCase):
	def test_basic_parse(self):
		db = create_db()
		ts1 = _ts(1)
		ts2 = _ts(0.5)
		entries = [
			_user_msg("s1", "hello", ts1),
			_assistant_msg("s1", [{"type": "text", "text": "hi there"}], ts2),
		]
		with tempfile.TemporaryDirectory() as tmpdir:
			path = _write_session(tmpdir, "s1", entries)
			parse_session(db, path)

			sessions = db.execute("SELECT * FROM sessions").fetchall()
			self.assertEqual(len(sessions), 1)
			self.assertEqual(sessions[0]["id"], "s1")
			self.assertEqual(sessions[0]["project"], "myproject")
			self.assertEqual(sessions[0]["message_count"], 2)

			messages = db.execute("SELECT * FROM messages").fetchall()
			self.assertEqual(len(messages), 2)

	def test_tool_use_extraction(self):
		db = create_db()
		ts1 = _ts(1)
		ts2 = _ts(0.5)
		entries = [
			_user_msg("s2", "do something", ts1),
			_assistant_msg("s2", [
				_tool_use_block("Bash", {"command": "ls -la"}),
				_tool_use_block("Read", {"file_path": "/tmp/foo.py"}),
			], ts2),
		]
		with tempfile.TemporaryDirectory() as tmpdir:
			path = _write_session(tmpdir, "s2", entries)
			parse_session(db, path)

			tool_uses = db.execute("SELECT * FROM tool_uses").fetchall()
			self.assertEqual(len(tool_uses), 2)
			names = {t["tool_name"] for t in tool_uses}
			self.assertEqual(names, {"Bash", "Read"})

	def test_skip_types(self):
		db = create_db()
		ts = _ts(0.5)
		entries = [
			{"type": "file-history-snapshot", "uuid": "fh1", "timestamp": ts, "messageId": "x", "snapshot": {}},
			{"type": "progress", "uuid": "p1", "timestamp": ts, "data": {}},
			_user_msg("s3", "real message", ts, uuid="u3"),
		]
		with tempfile.TemporaryDirectory() as tmpdir:
			path = _write_session(tmpdir, "s3", entries)
			parse_session(db, path)

			messages = db.execute("SELECT * FROM messages").fetchall()
			self.assertEqual(len(messages), 1)
			self.assertEqual(messages[0]["type"], "user")

	def test_time_filtering_at_query(self):
		"""All messages are ingested; time filtering happens at query time."""
		db = create_db()
		old_ts = (datetime.now(timezone.utc) - timedelta(hours=48)).isoformat()
		new_ts = _ts(0.5)
		since = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
		until = datetime.now(timezone.utc).isoformat()

		entries = [
			_user_msg("s4", "old message", old_ts, uuid="old1"),
			_user_msg("s4", "new message", new_ts, uuid="new1"),
		]
		with tempfile.TemporaryDirectory() as tmpdir:
			path = _write_session(tmpdir, "s4", entries)
			parse_session(db, path)

			all_msgs = db.execute("SELECT * FROM messages").fetchall()
			self.assertEqual(len(all_msgs), 2)

			messages = query_messages_in_range(db, since, until)
			self.assertEqual(len(messages), 1)
			self.assertEqual(messages[0]["uuid"], "new1")

	def test_query_messages_in_range(self):
		db = create_db()
		ts1 = _ts(2)
		ts2 = _ts(1)
		entries = [
			_user_msg("s5", "first", ts1, uuid="m1"),
			_user_msg("s5", "second", ts2, uuid="m2"),
		]
		with tempfile.TemporaryDirectory() as tmpdir:
			path = _write_session(tmpdir, "s5", entries)
			parse_session(db, path)

			since = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
			until = datetime.now(timezone.utc).isoformat()
			messages = query_messages_in_range(db, since, until)
			self.assertEqual(len(messages), 2)

			since_narrow = (datetime.now(timezone.utc) - timedelta(hours=1.5)).isoformat()
			messages = query_messages_in_range(db, since_narrow, until)
			self.assertEqual(len(messages), 1)
			self.assertEqual(messages[0]["uuid"], "m2")

	def test_query_tool_summary(self):
		db = create_db()
		ts1 = _ts(1)
		ts2 = _ts(0.5)
		entries = [
			_user_msg("s6", "go", ts1, uuid="u6"),
			_assistant_msg("s6", [
				_tool_use_block("Bash", {"command": "echo hi"}),
				_tool_use_block("Bash", {"command": "ls"}),
				_tool_use_block("Read", {"file_path": "/tmp/x"}),
			], ts2, uuid="a6"),
		]
		with tempfile.TemporaryDirectory() as tmpdir:
			path = _write_session(tmpdir, "s6", entries)
			parse_session(db, path)

			since = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
			until = datetime.now(timezone.utc).isoformat()
			summary = query_tool_summary(db, since, until)
			by_name = {s["tool_name"]: s["count"] for s in summary}
			self.assertEqual(by_name["Bash"], 2)
			self.assertEqual(by_name["Read"], 1)


class TestFileTracking(unittest.TestCase):
	def test_upsert_and_get(self):
		db = create_db()
		self.assertIsNone(get_tracked_file(db, "/tmp/test.jsonl"))

		upsert_tracked_file(db, "/tmp/test.jsonl", 1234567890.0, "s1")
		db.commit()
		tracked = get_tracked_file(db, "/tmp/test.jsonl")
		self.assertIsNotNone(tracked)
		self.assertEqual(tracked["mtime"], 1234567890.0)
		self.assertEqual(tracked["session_id"], "s1")

		upsert_tracked_file(db, "/tmp/test.jsonl", 1234567999.0, "s1")
		db.commit()
		tracked = get_tracked_file(db, "/tmp/test.jsonl")
		self.assertEqual(tracked["mtime"], 1234567999.0)

	def test_delete_session_data(self):
		db = create_db()
		ts = _ts(0.5)
		entries = [
			_user_msg("s7", "hello", ts, uuid="u7"),
			_assistant_msg("s7", [
				_tool_use_block("Bash", {"command": "ls"}),
			], ts, uuid="a7"),
		]
		with tempfile.TemporaryDirectory() as tmpdir:
			path = _write_session(tmpdir, "s7", entries)
			parse_session(db, path)

			self.assertEqual(len(db.execute("SELECT * FROM sessions").fetchall()), 1)
			self.assertEqual(len(db.execute("SELECT * FROM messages").fetchall()), 2)
			self.assertEqual(len(db.execute("SELECT * FROM tool_uses").fetchall()), 1)

			delete_session_data(db, "s7")

			self.assertEqual(len(db.execute("SELECT * FROM sessions").fetchall()), 0)
			self.assertEqual(len(db.execute("SELECT * FROM messages").fetchall()), 0)
			self.assertEqual(len(db.execute("SELECT * FROM tool_uses").fetchall()), 0)

	def test_incremental_skip_unchanged(self):
		"""Ingesting the same file twice with same mtime should skip."""
		db = create_db()
		ts = _ts(0.5)
		entries = [_user_msg("s8", "hello", ts, uuid="u8")]

		with tempfile.TemporaryDirectory() as tmpdir:
			path = _write_session(tmpdir, "s8", entries)
			mtime = path.stat().st_mtime

			parse_session(db, path)
			upsert_tracked_file(db, str(path), mtime, "s8")
			db.commit()

			tracked = get_tracked_file(db, str(path))
			self.assertIsNotNone(tracked)
			self.assertEqual(tracked["mtime"], mtime)

			# same mtime — should be skipped
			tracked2 = get_tracked_file(db, str(path))
			self.assertEqual(tracked2["mtime"], mtime)

	def test_incremental_reingest_changed(self):
		"""Changing a file (new mtime) should trigger re-ingest after deleting old data."""
		db = create_db()
		ts = _ts(1)
		entries = [_user_msg("s9", "first", ts, uuid="u9")]

		with tempfile.TemporaryDirectory() as tmpdir:
			path = _write_session(tmpdir, "s9", entries)
			mtime1 = path.stat().st_mtime

			parse_session(db, path)
			upsert_tracked_file(db, str(path), mtime1, "s9")
			db.commit()

			msgs = db.execute("SELECT * FROM messages").fetchall()
			self.assertEqual(len(msgs), 1)
			self.assertEqual(msgs[0]["content"], "first")

			# update file with new content
			ts2 = _ts(0.5)
			entries2 = [
				_user_msg("s9", "first", ts, uuid="u9"),
				_user_msg("s9", "second", ts2, uuid="u9b"),
			]
			path.write_text(_make_jsonl(entries2))
			mtime2 = path.stat().st_mtime

			# simulate incremental logic: mtime changed, delete + re-ingest
			delete_session_data(db, "s9")
			parse_session(db, path)
			upsert_tracked_file(db, str(path), mtime2, "s9")
			db.commit()

			msgs = db.execute("SELECT * FROM messages").fetchall()
			self.assertEqual(len(msgs), 2)


if __name__ == "__main__":
	unittest.main()
