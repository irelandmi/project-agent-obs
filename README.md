# agent-obs

CLI tool that ingests [Claude Code](https://docs.anthropic.com/en/docs/claude-code) session logs and produces summaries of what you've been working on.

Parses JSONL session files from `~/.claude/projects/`, loads repository metadata from [gobs](https://github.com/irelandmi/project-gobs), correlates tool calls to repos, and optionally generates a natural-language summary via Claude.

## Requirements

- Python 3.13+
- [Claude Code](https://docs.anthropic.com/en/docs/claude-code) installed and used (session logs in `~/.claude/projects/`)
- **Claude Pro/Max subscription or API credits** — the `summary` command shells out to `claude -p` for LLM-generated summaries. Use `--no-llm` to skip this.
- [gobs](https://github.com/irelandmi/project-gobs) (optional) — enriches output with repository status, branches, and tags. Without it, repo-level data is omitted. Reads from `~/.local/share/gobs/repos.db`.

## Install

```sh
uv pip install -e .
```

## Usage

### Ingest and print stats

```sh
agent-obs ingest --hours 8
agent-obs ingest --days 7
agent-obs ingest --since 2026-04-01T00:00:00
```

Scans session logs, ingests new/changed files, and prints counts of sessions, messages, tool uses, and repos. Shows both total files discovered and how many were actually ingested (new or modified since last run).

### Generate a summary

```sh
# LLM summary (requires claude CLI + subscription)
agent-obs summary --hours 4

# Structured data only, no LLM call
agent-obs summary --hours 4 --no-llm
```

`--hours`, `--days`, and `--since` are mutually exclusive. Defaults to the last 24 hours if none is specified.

### What it shows

- **Sessions** — project, branch, message count, time range
- **Tool usage** — breakdown by tool name with error counts
- **Repo activity** — tool calls correlated to repositories by file path
- **Repository status** — branch, dirty files, ahead/behind (from gobs)

## Architecture

Session data is persisted in a local SQLite database at `~/.local/share/agent-obs/agent-obs.db`. Ingestion is incremental — only new or modified JSONL files are re-parsed (tracked by file mtime).

**Persistent tables** — `sessions`, `messages`, `tool_uses`, `file_tracking` survive across runs. File tracking stores the mtime of each ingested JSONL file so unchanged files are skipped on subsequent runs.

**Ephemeral tables** — `gobs_repos` and `tool_repo_map` are dropped and recreated each run to reflect the current state of your repositories.

```
~/.claude/projects/**/*.jsonl  →  ingest (incremental)  →  ~/.local/share/agent-obs/agent-obs.db  →  summary/stats
~/.local/share/gobs/repos.db  →  load (each run)        ↗
```

| Module | Role |
|---|---|
| `ingest.py` | Discover and parse Claude Code JSONL sessions |
| `db.py` | Schema and query functions |
| `correlate.py` | Map tool calls to repos by file path prefix |
| `summarize.py` | Build prompts and shell out to `claude -p` |
| `cli.py` | Argument parsing and command dispatch |
