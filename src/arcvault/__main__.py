"""Command-line entry point.

  python -m arcvault watch            # Step 1 trigger: watch inbox/ and process new files
  python -m arcvault serve            # Step 1 trigger: webhook at POST http://localhost:8000/ingest
  python -m arcvault seed             # simulate arrivals: drop the 5 sample messages into inbox/
  python -m arcvault process FILE     # process one message file directly
"""
import argparse
import json
import shutil
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from .llm import LLMClient
from .pipeline import process_message
from .storage import save_record

INBOX = Path("inbox")
PROCESSED = INBOX / "processed"
FAILED = INBOX / "failed"
SAMPLES = Path("data/samples")


def log_record(r):
    tag = "ESCALATED" if r["escalated"] else "routed   "
    print(f"  [{tag}] {r['id']}: {r['category']} / {r['priority']} / conf {r['confidence']:.2f}"
          f"  ->  {r['final_queue']}")
    for reason in r["escalation_reasons"]:
        print(f"             reason: {reason}")


def handle_payload(llm, payload, fallback_id=None):
    if isinstance(payload, str):
        payload = {"message": payload}
    msg = (payload.get("message") or "").strip()
    if not msg:
        raise ValueError("payload has no 'message'")
    record = process_message(llm, msg, source=payload.get("source", "unknown"),
                             external_id=payload.get("id") or fallback_id,
                             received_at=payload.get("received_at"))
    save_record(record)
    log_record(record)
    return record


def read_file(path):
    text = path.read_text(encoding="utf-8")
    return json.loads(text) if path.suffix == ".json" else {"message": text, "source": "File"}


def cmd_watch(args):
    llm = LLMClient()
    for d in (INBOX, PROCESSED, FAILED):
        d.mkdir(parents=True, exist_ok=True)
    print(f"Watching {INBOX}/ for new .json/.txt messages (Ctrl+C to stop) ...")
    while True:
        for f in sorted(INBOX.glob("*")):
            if f.suffix not in (".json", ".txt") or not f.is_file():
                continue
            print(f"New message: {f.name}")
            try:
                handle_payload(llm, read_file(f), fallback_id=f.stem)
                shutil.move(str(f), PROCESSED / f.name)
            except Exception as e:  # never let one bad file kill the watcher
                print(f"  FAILED: {type(e).__name__}: {e}", file=sys.stderr)
                shutil.move(str(f), FAILED / f.name)
        if args.once:
            return
        time.sleep(args.interval)


def cmd_serve(args):
    llm = LLMClient()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            if self.path != "/ingest":
                self.send_error(404)
                return
            try:
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                record = handle_payload(llm, json.loads(body))
                out, code = json.dumps(record).encode(), 200
            except Exception as e:
                out, code = json.dumps({"error": str(e)}).encode(), 400
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(out)

    print(f"Webhook listening on http://localhost:{args.port}/ingest")
    HTTPServer(("0.0.0.0", args.port), Handler).serve_forever()


def cmd_seed(args):
    INBOX.mkdir(exist_ok=True)
    for f in sorted(SAMPLES.glob("*.json")):
        shutil.copy(f, INBOX / f.name)
        print(f"dropped {f.name} into {INBOX}/")
        time.sleep(args.delay)


def cmd_check(args):
    """Connection test: one tiny request to the configured LLM."""
    from . import config
    print(f"Base URL : {config.LLM_BASE_URL}")
    print(f"Model    : {config.LLM_MODEL}")
    llm = LLMClient()
    print(f"API key  : {llm.api_key[:15]}... ({len(llm.api_key)} chars)")
    out = llm.chat_json("Reply with JSON only.", 'Return {"ok": true}', lambda d: d, "check")
    print(f"Reply    : {out}  ->  connection OK")


def cmd_process(args):
    handle_payload(LLMClient(), read_file(Path(args.file)), fallback_id=Path(args.file).stem)


def main():
    p = argparse.ArgumentParser(prog="arcvault")
    sub = p.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser("watch"); w.add_argument("--interval", type=float, default=2.0)
    w.add_argument("--once", action="store_true", help="process what is in inbox/ then exit")
    s = sub.add_parser("serve"); s.add_argument("--port", type=int, default=8000)
    sd = sub.add_parser("seed"); sd.add_argument("--delay", type=float, default=1.0)
    pr = sub.add_parser("process"); pr.add_argument("file")
    sub.add_parser("check", help="test the connection to the LLM")
    args = p.parse_args()
    {"watch": cmd_watch, "serve": cmd_serve, "seed": cmd_seed,
     "process": cmd_process, "check": cmd_check}[args.cmd](args)


if __name__ == "__main__":
    main()
