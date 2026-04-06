"""Summarizer that shells out to `claude -p` (Claude Code headless mode)."""

import json
import os
import subprocess
from pathlib import Path
from string import Template
from typing import Protocol, runtime_checkable

PROMPTS_DIR = Path(__file__).parent / "prompts"


@runtime_checkable
class Summarizer(Protocol):
	def summarize(self, messages: list[dict], context: dict) -> str: ...


def _format_sessions(sessions: list[dict]) -> str:
	lines = []
	for s in sessions:
		lines.append(f"- **{s['project']}** ({s['git_branch']}) — {s['message_count']} messages, {s['start_ts']} to {s['end_ts']}")
	return "\n".join(lines) or "No sessions found."


def _format_tool_counts(tool_counts: list[dict]) -> str:
	lines = []
	for t in tool_counts:
		err = f" ({t['errors']} errors)" if t["errors"] else ""
		lines.append(f"- {t['tool_name']}: {t['count']}{err}")
	return "\n".join(lines) or "No tool usage."


def _format_repos(repos: list[dict]) -> str:
	lines = []
	for r in repos:
		tags = json.loads(r.get("tags", "[]"))
		tag_str = f" [{', '.join(tags)}]" if tags else ""
		status = []
		if r["modified_count"]:
			status.append(f"{r['modified_count']}M")
		if r["untracked_count"]:
			status.append(f"{r['untracked_count']}U")
		if r["ahead"]:
			status.append(f"↑{r['ahead']}")
		if r["behind"]:
			status.append(f"↓{r['behind']}")
		status_str = f" ({', '.join(status)})" if status else ""
		lines.append(f"- **{r['name']}** [{r['current_branch']}]{status_str}{tag_str} — {r['last_commit_message'][:80]}")
	return "\n".join(lines) or "No repository data."


def _format_repo_activity(repo_activity: list[dict]) -> str:
	lines = []
	for r in repo_activity:
		lines.append(f"- **{r['name']}** — {r['tool_call_count']} tool calls ({r['tools_used']})")
	return "\n".join(lines) or "No correlated repo activity."


def _format_messages(messages: list[dict]) -> str:
	lines = []
	for m in messages:
		role = m.get("role", m.get("type", ""))
		content = m.get("content", "")
		if isinstance(content, str):
			try:
				content = json.loads(content)
			except (json.JSONDecodeError, TypeError):
				pass
		if isinstance(content, list):
			parts = []
			for block in content:
				if isinstance(block, dict):
					if block.get("type") == "text":
						parts.append(block.get("text", ""))
					elif block.get("type") == "tool_use":
						parts.append(f"[tool: {block.get('name', '?')}]")
					elif block.get("type") == "tool_result":
						parts.append("[tool_result]")
			content = " ".join(parts)
		if isinstance(content, str) and len(content) > 500:
			content = content[:500] + "..."
		lines.append(f"**{role}**: {content}")
	return "\n".join(lines)


def _build_prompt(messages: list[dict], context: dict) -> str:
	template_name = context.get("template", "timerange")
	template_path = PROMPTS_DIR / f"{template_name}.txt"
	template = Template(template_path.read_text())

	projects = list({s["project"] for s in context.get("sessions", [])})
	total_tokens = sum(
		m.get("input_tokens", 0) + m.get("output_tokens", 0)
		for m in messages
	)

	return template.safe_substitute(
		since=context.get("since", ""),
		until=context.get("until", ""),
		session_count=len(context.get("sessions", [])),
		sessions=_format_sessions(context.get("sessions", [])),
		tool_counts=_format_tool_counts(context.get("tool_counts", [])),
		total_messages=len(messages),
		total_tokens=total_tokens,
		repos=_format_repos(context.get("repos", [])),
		repo_activity=_format_repo_activity(context.get("repo_activity", [])),
		projects=", ".join(projects) or "None",
		project=context.get("project", ""),
		branch=context.get("branch", ""),
		duration=context.get("duration", ""),
		message_count=len(messages),
		tool_summary=_format_tool_counts(context.get("tool_counts", [])),
		conversation=_format_messages(messages[:100]),
	)


class ClaudeSummarizer:
	def summarize(self, messages: list[dict], context: dict) -> str:
		prompt = _build_prompt(messages, context)
		env = {k: v for k, v in os.environ.items() if k != "CLAUDECODE"}
		result = subprocess.run(
			["claude", "-p"],
			input=prompt,
			capture_output=True,
			text=True,
			env=env,
		)
		if result.returncode != 0:
			raise RuntimeError(f"claude -p failed: {result.stderr}")
		return result.stdout.strip()
