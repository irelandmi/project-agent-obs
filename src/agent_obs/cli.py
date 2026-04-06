import argparse
import sys
from datetime import datetime, timedelta, timezone

from agent_obs.db import (
	open_db,
	query_gobs_repos,
	query_messages_in_range,
	query_sessions_in_range,
	query_tool_summary,
)
from agent_obs.correlate import build_mapping, init_correlation, query_repo_activity
from agent_obs.ingest import ingest_all
from agent_obs.summarize import ClaudeSummarizer, _format_repos, _format_sessions, _format_tool_counts


def _parse_since(args) -> str:
	now = datetime.now(timezone.utc)
	if args.hours:
		since = now - timedelta(hours=args.hours)
	elif args.days:
		since = now - timedelta(days=args.days)
	elif args.since:
		since = datetime.fromisoformat(args.since)
		if since.tzinfo is None:
			since = since.replace(tzinfo=timezone.utc)
	else:
		since = now - timedelta(hours=24)
	return since.isoformat()


def cmd_summary(args):
	since = _parse_since(args)
	until = datetime.now(timezone.utc).isoformat()

	db = open_db()
	ingest_all(db)

	sessions = query_sessions_in_range(db, since, until)
	messages = query_messages_in_range(db, since, until)
	tool_counts = query_tool_summary(db, since, until)
	repos = query_gobs_repos(db)

	init_correlation(db)
	build_mapping(db)
	repo_activity = query_repo_activity(db, since, until)

	if args.no_llm:
		print(f"## Sessions ({len(sessions)})")
		print(_format_sessions(sessions))
		print(f"\n## Tool Usage")
		print(_format_tool_counts(tool_counts))
		if repo_activity:
			print(f"\n## Repo Activity (correlated)")
			for r in repo_activity:
				print(f"- **{r['name']}** — {r['tool_call_count']} tool calls ({r['tools_used']})")
		print(f"\n## Repos ({len(repos)})")
		print(_format_repos(repos))
		return

	summarizer = ClaudeSummarizer()
	context = {
		"template": "timerange",
		"since": since,
		"until": until,
		"sessions": sessions,
		"tool_counts": tool_counts,
		"repos": repos,
		"repo_activity": repo_activity,
	}
	try:
		result = summarizer.summarize(messages, context)
	except RuntimeError as e:
		print(f"Error running claude: {e}", file=sys.stderr)
		sys.exit(1)
	print(result)


def cmd_ingest(args):
	since = _parse_since(args)
	until = datetime.now(timezone.utc).isoformat()

	db = open_db()
	ingested, total = ingest_all(db)

	sessions = query_sessions_in_range(db, since, until)
	messages = query_messages_in_range(db, since, until)
	tool_counts = query_tool_summary(db, since, until)
	repos = query_gobs_repos(db)

	print(f"Files discovered: {total}")
	print(f"Files ingested: {ingested}")
	print(f"Sessions: {len(sessions)}")
	print(f"Messages: {len(messages)}")
	print(f"Tool uses: {sum(t['count'] for t in tool_counts)}")
	print(f"Repos: {len(repos)}")

	if tool_counts:
		print("\nTool breakdown:")
		for t in tool_counts:
			print(f"  {t['tool_name']}: {t['count']}")


def main():
	parser = argparse.ArgumentParser(prog="agent-obs", description="Claude Code work summarizer")
	sub = parser.add_subparsers(dest="command")

	summary_p = sub.add_parser("summary", help="Summarize work done")
	summary_time = summary_p.add_mutually_exclusive_group()
	summary_time.add_argument("--hours", type=float)
	summary_time.add_argument("--days", type=float)
	summary_time.add_argument("--since", type=str)
	summary_p.add_argument("--no-llm", action="store_true", help="Skip LLM, print structured data")

	ingest_p = sub.add_parser("ingest", help="Ingest and print stats")
	ingest_time = ingest_p.add_mutually_exclusive_group()
	ingest_time.add_argument("--hours", type=float)
	ingest_time.add_argument("--days", type=float)
	ingest_time.add_argument("--since", type=str)

	args = parser.parse_args()
	if args.command == "summary":
		cmd_summary(args)
	elif args.command == "ingest":
		cmd_ingest(args)
	else:
		parser.print_help()
		sys.exit(1)


if __name__ == "__main__":
	main()
