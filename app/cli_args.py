import argparse
import os

from app.domain.contracts import PROFILE


def parser():
    root = argparse.ArgumentParser(prog="python3 -m app", description=PROFILE["summary"])
    root.add_argument("--db", default=os.environ.get("CATALOG_DB", "data/catalog.sqlite3"),
                      help="SQLite state file")
    root.add_argument("--actor", default="local-operator")
    root.add_argument("--role", choices=("editor", "publisher", "viewer"), default="publisher")
    commands = root.add_subparsers(dest="command", required=True)
    for name, help_text in {
        "seed": "Load the local sample data", "profile": "Print fields and operation names",
        "demo": "Run the sample catalog and query cases", "status": "Check database and active generation",
        "releases": "Inspect release and policy history",
    }.items():
        commands.add_parser(name, help=help_text)
    search = commands.add_parser("search", help="Run a query from JSON")
    search.add_argument("input")
    search.add_argument("--observe", action="store_true")
    preview = commands.add_parser("preview", help="Preview a staged policy on a draft snapshot")
    preview.add_argument("input")
    for name in ("ingest", "stage", "publish", "rollback", "operate"):
        edit = commands.add_parser(name, help="Apply a versioned JSON change")
        edit.add_argument("input")
        edit.add_argument("--key", required=True, help="Retry key, unique per actor")
    responses = commands.add_parser("feedback", help="Record feedback on a visible result")
    responses.add_argument("input")
    metrics = commands.add_parser("measurements", help="Read indicators for a released version")
    metrics.add_argument("generation", type=int)
    changes = commands.add_parser("deltas", help="Page through staged change metadata")
    changes.add_argument("--after", type=int, default=0)
    changes.add_argument("--ceiling", type=int)
    changes.add_argument("--limit", type=int, default=25)
    events = commands.add_parser("audit", help="Read the mutation trail")
    events.add_argument("--after", type=int, default=0)
    serve = commands.add_parser("serve", help="Start the standard-library HTTP service")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", default=8000, type=int)
    serve.add_argument("--seed", action="store_true")
    sheet_demo = commands.add_parser("sheet-demo",
                                    help="Run the full 验课单 scenario end to end "
                                         "(100 checks, 1500 suspended courses, idempotent "
                                         "issue/retry, late card signature, concurrency SLA)")
    sheet_verify = commands.add_parser("verify-sheet",
                                       help="Build the verification sheet and dispatch decision "
                                            "from a JSON spec (omit input for the canonical shift)")
    sheet_verify.add_argument("input", nargs="?",
                              help="JSON spec file, '-' for stdin; omitted uses the canonical fixture")
    sheet_issue = commands.add_parser("issue-sheet",
                                       help="Issue the 验课单 with an idempotency key; "
                                            "retry with the same key returns the original sheet")
    sheet_issue.add_argument("input")
    sheet_issue.add_argument("--key", required=True, help="Retry key, unique per actor")
    sheet_get = commands.add_parser("get-sheet", help="Read a stored 验课单 with live card receipt")
    sheet_get.add_argument("sheet_id")
    sheet_sign = commands.add_parser("sign-card",
                                     help="Record a paper course-card signature or late supplement")
    sheet_sign.add_argument("input")
    return root
