"""Persistence: master JSON file, one JSONL file per queue, a CSV for Sheets, an HTML report."""
import csv
import html
import json
import re
from pathlib import Path

OUTPUT_DIR = Path("output")


def _slug(name):
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")


def load_records(out_dir=OUTPUT_DIR):
    p = Path(out_dir) / "records.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else []


def save_record(record, out_dir=OUTPUT_DIR):
    """Upsert by id (re-processing a message replaces its record: idempotent)."""
    out_dir = Path(out_dir)
    (out_dir / "queues").mkdir(parents=True, exist_ok=True)
    records = [r for r in load_records(out_dir) if r["id"] != record["id"]]
    records.append(record)
    records.sort(key=lambda r: r["id"])
    (out_dir / "records.json").write_text(json.dumps(records, indent=2, ensure_ascii=False), encoding="utf-8")

    # Rebuild queue files from the master list so they never drift out of sync.
    for f in (out_dir / "queues").glob("*.json"):
        f.unlink()
    by_queue = {}
    for r in records:
        by_queue.setdefault(r["final_queue"] or "Unrouted", []).append(r)
    for q, rs in by_queue.items():
        (out_dir / "queues" / f"{_slug(q)}.json").write_text(json.dumps(rs, indent=2, ensure_ascii=False), encoding="utf-8")

    write_csv(records, out_dir / "records.csv")
    write_html(records, out_dir / "report.html")
    return records


CSV_COLS = ["id", "source", "category", "priority", "confidence", "urgency_signal",
            "affected_scope", "intended_queue", "final_queue", "escalated",
            "escalation_reasons", "core_issue", "account_ids", "invoice_numbers",
            "error_codes", "amounts", "other_identifiers", "summary", "raw_message"]


def _flat(r):
    ids = r.get("identifiers", {})
    return {
        **{k: r.get(k) for k in CSV_COLS},
        "escalation_reasons": "; ".join(r.get("escalation_reasons", [])),
        "account_ids": ", ".join(ids.get("account_ids", [])),
        "invoice_numbers": ", ".join(ids.get("invoice_numbers", [])),
        "error_codes": ", ".join(ids.get("error_codes", [])),
        "amounts": ", ".join(ids.get("amounts", [])),
        "other_identifiers": ", ".join(ids.get("other", [])),
    }


def write_csv(records, path):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CSV_COLS)
        w.writeheader()
        for r in records:
            w.writerow(_flat(r))


def write_html(records, path):
    e = html.escape
    cards = []
    for r in records:
        ids = r.get("identifiers", {})
        id_rows = "".join(
            f"<li><b>{e(k.replace('_', ' '))}:</b> {e(', '.join(v))}</li>" for k, v in ids.items() if v)
        reasons = "".join(f"<li>{e(x)}</li>" for x in r.get("escalation_reasons", []))
        flags = "".join(f"<li>{e(x)}</li>" for x in r.get("meta", {}).get("quality_flags", []))
        cards.append(f"""
<article class="card {'esc' if r['escalated'] else ''}">
  <header><span class="id">{e(r['id'])} · {e(r['source'])}</span>
    <span class="queue">→ {e(str(r['final_queue']))}</span></header>
  <blockquote>{e(r['raw_message'])}</blockquote>
  <div class="chips"><span>{e(str(r['category']))}</span><span>Priority: {e(r['priority'])}</span>
    <span>Confidence: {r['confidence']:.0%}</span><span>Urgency: {e(r['urgency_signal'])}</span>
    <span>Scope: {e(r.get('affected_scope', ''))}</span></div>
  <p><b>Core issue:</b> {e(str(r['core_issue']))}</p>
  <p><b>Summary for team:</b> {e(r['summary'])}</p>
  {'<p><b>Identifiers</b></p><ul>' + id_rows + '</ul>' if id_rows else ''}
  {'<p class="escl"><b>⚠ Escalated</b> (standard queue would be ' + e(str(r['intended_queue'])) + ')</p><ul>' + reasons + '</ul>' if r['escalated'] else ''}
  {'<details><summary>Quality checks</summary><ul>' + flags + '</ul></details>' if flags else ''}
</article>""")
    n_esc = sum(r["escalated"] for r in records)
    path.write_text(f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<title>ArcVault triage output</title><style>
body{{font:15px/1.5 system-ui,sans-serif;max-width:960px;margin:2rem auto;padding:0 1rem;color:#1d232a;background:#f6f7f9}}
h1{{margin-bottom:.2rem}} .sub{{color:#5b6672;margin-top:0}}
.card{{background:#fff;border:1px solid #dde2e8;border-left:5px solid #2f6fdf;border-radius:8px;padding:1rem 1.2rem;margin:1rem 0}}
.card.esc{{border-left-color:#d4452f}}
header{{display:flex;justify-content:space-between;font-weight:600}} .id{{color:#5b6672}}
.queue{{color:#2f6fdf}} .esc .queue{{color:#d4452f}}
blockquote{{margin:.6rem 0;padding:.5rem .8rem;background:#f1f3f6;border-radius:6px;color:#3a434d}}
.chips span{{display:inline-block;background:#eef2f8;border-radius:99px;padding:2px 10px;margin:2px 4px 2px 0;font-size:13px}}
.escl{{color:#d4452f}} ul{{margin-top:0}}
</style></head><body>
<h1>ArcVault intake triage: output</h1>
<p class="sub">{len(records)} messages processed · {n_esc} escalated to human review · model: {e(records[0]['meta']['model'] if records else '')}</p>
{''.join(cards)}
</body></html>""", encoding="utf-8")
