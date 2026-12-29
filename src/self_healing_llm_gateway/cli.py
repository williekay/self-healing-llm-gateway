"""CLI: serve (default), history, models. No-arg run still serves, as before."""
from __future__ import annotations
import argparse, json, logging

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="self-healing-llm-gateway")
    sub = parser.add_subparsers(dest="command")
    serve_cmd = sub.add_parser("serve", help="run the gateway HTTP server")
    serve_cmd.add_argument("--host", default=None)
    serve_cmd.add_argument("--port", type=int, default=None)
    hist = sub.add_parser("history", help="show audited requests from SQLite")
    hist.add_argument("--status", default=None)
    hist.add_argument("--q", default=None)
    hist.add_argument("--limit", type=int, default=20)
    hist.add_argument("--offset", type=int, default=0)
    sub.add_parser("models", help="list models/providers as JSON")
    args = parser.parse_args(argv)

    from .config import Settings, build_service
    settings = Settings.from_env()
    if args.command in (None, "serve"):
        from .logging_setup import configure_logging
        from .server import serve
        configure_logging("INFO")
        if getattr(args, "host", None):
            settings.host = args.host
        if getattr(args, "port", None):
            settings.port = args.port
        serve(settings)
        return 0
    service = build_service(settings)
    if args.command == "history":
        print(json.dumps(service.history(status=args.status, query=args.q,
                                         limit=args.limit, offset=args.offset), indent=2))
    else:
        print(json.dumps(service.models(), indent=2))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
