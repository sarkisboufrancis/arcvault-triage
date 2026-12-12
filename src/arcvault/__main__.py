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
import urllib.error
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
    """Connection test: one tiny request to the configured LLM.
    Also writes output/diagnostics.txt (no secrets) to help debug network issues."""
    import platform
    import urllib.request
    from . import config
    llm = LLMClient()
    lines = [f"python   : {sys.version.split()[0]} on {platform.platform()}",
             f"base url : {config.LLM_BASE_URL}",
             f"model    : {config.LLM_MODEL}",
             f"key      : {llm.api_key[:11]}... ({len(llm.api_key)} chars)",
             f"proxies  : {urllib.request.getproxies()}"]
    payload = {"model": config.LLM_MODEL, "temperature": 0,
               "messages": [{"role": "user", "content": 'Return the JSON {"ok": true}'}]}
    req = urllib.request.Request(
        f"{config.LLM_BASE_URL.rstrip('/')}/chat/completions",
        data=json.dumps(payload).encode(), method="POST",
        headers={"Authorization": f"Bearer {llm.api_key}", "Content-Type": "application/json",
                 "Accept": "application/json", "User-Agent": "arcvault-triage/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            body = r.read()
            lines += [f"status   : {r.status}", f"final url: {r.geturl()}",
                      f"headers  : {dict(r.headers)}", f"body     : {body[:600]!r}"]
    except urllib.error.HTTPError as e:
        lines += [f"status   : HTTP {e.code}", f"headers  : {dict(e.headers)}",
                  f"body     : {e.read()[:600]!r}"]
    except Exception as e:
        lines += [f"error    : {type(e).__name__}: {e}"]
    import socket
    lines.append("--- probes (GET, no key) ---")
    for url in ["https://models.github.ai/catalog/models",
                "https://models.inference.ai.azure.com/models",
                "https://api.groq.com/openai/v1/models",
                "https://openrouter.ai/api/v1/models",
                "https://api.github.com/zen"]:
        host = url.split("/")[2]
        try:
            ips = sorted({a[4][0] for a in socket.getaddrinfo(host, 443)})[:3]
        except Exception as e:
            ips = [f"DNS error {e}"]
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "arcvault"}), timeout=20) as r:
                res = f"{r.status} {r.headers.get('Content-Type')} {r.read(80)!r}"
        except urllib.error.HTTPError as e:
            res = f"HTTP {e.code} {e.headers.get('Content-Type')}"
        except Exception as e:
            res = f"{type(e).__name__}: {e}"
        lines.append(f"{host:32} {ips} -> {res}")
    report = "\n".join(lines)
    Path("output").mkdir(exist_ok=True)
    Path("output/diagnostics.txt").write_text(report, encoding="utf-8")
    print(report)
    print("\n(saved to output/diagnostics.txt)")
    out = llm.chat_json("Reply with JSON only. Return exactly {\"ok\": true}.", 'Return {"ok": true}', lambda d: d, "check")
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
