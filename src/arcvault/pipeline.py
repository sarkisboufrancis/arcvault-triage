"""The triage pipeline: classify -> enrich -> route -> escalate -> record.

LLM steps (classify, enrich) are probabilistic; everything after them is
plain deterministic Python, so routing and escalation are testable and auditable.
"""
import hashlib
import re
from datetime import datetime, timezone

from . import config, prompts
from .llm import LLMError

PIPELINE_VERSION = "1.0.0"


# ---------------------------------------------------------------- validators
def validate_classification(d):
    if not isinstance(d, dict):
        raise ValueError("expected a JSON object")
    cat = d.get("category")
    if cat not in config.CATEGORIES:
        raise ValueError(f"category must be one of {config.CATEGORIES}, got {cat!r}")
    pri = d.get("priority")
    if pri not in config.PRIORITIES:
        raise ValueError(f"priority must be one of {config.PRIORITIES}, got {pri!r}")
    conf = d.get("confidence")
    if isinstance(conf, str):
        conf = conf.strip().rstrip("%")
    conf = float(conf)
    if conf > 1:  # model answered on a 0-100 scale
        conf /= 100
    if not 0 <= conf <= 1:
        raise ValueError("confidence must be between 0 and 1")
    return {"category": cat, "priority": pri, "confidence": round(conf, 2),
            "rationale": str(d.get("rationale", "")).strip()}


ID_KEYS = ["account_ids", "invoice_numbers", "error_codes", "amounts", "other"]


def validate_enrichment(d):
    if not isinstance(d, dict):
        raise ValueError("expected a JSON object")
    for k in ["core_issue", "identifiers", "urgency_signal", "summary"]:
        if k not in d:
            raise ValueError(f"missing key {k!r}")
    if d["urgency_signal"] not in config.URGENCY_LEVELS:
        raise ValueError(f"urgency_signal must be one of {config.URGENCY_LEVELS}")
    ids = d["identifiers"] if isinstance(d["identifiers"], dict) else {}
    d["identifiers"] = {k: [str(x) for x in (ids.get(k) or []) if str(x).strip()] for k in ID_KEYS}
    d.setdefault("urgency_reason", "")
    d.setdefault("affected_scope", "unknown")
    return d


# ------------------------------------------------- deterministic extraction
MONEY_RE = re.compile(r"\$\s?(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d{1,2}))?")
INVOICE_RE = re.compile(r"(?i)\b(?:invoice|inv|order)\s*(?:no\.?|number)?\s*#?\s*(\d{3,})")
HTTP_ERR_RE = re.compile(r"(?i)\b([45]\d{2})\s*(?:error|forbidden|unauthori[sz]ed|not found)|\berror\s*(?:code)?\s*:?\s*([45]\d{2})\b")
ACCOUNT_URL_RE = re.compile(r"(?i)\barcvault\.io/[\w\-/]+")


def parse_amount(text):
    m = MONEY_RE.search(text)
    if not m:
        return None
    return float(m.group(1).replace(",", "") + ("." + m.group(2) if m.group(2) else ""))


def regex_entities(message):
    """Cheap, deterministic extraction used to cross-check the LLM."""
    return {
        "amounts": [m.group(0).replace(" ", "") for m in MONEY_RE.finditer(message)],
        "invoice_numbers": ["#" + m.group(1) for m in INVOICE_RE.finditer(message)],
        "error_codes": [g for m in HTTP_ERR_RE.finditer(message) for g in m.groups() if g],
        "account_ids": [m.group(0) for m in ACCOUNT_URL_RE.finditer(message)],
    }


def _norm(s):
    return re.sub(r"[^a-z0-9]", "", s.lower())


def reconcile_identifiers(llm_ids, message):
    """Keep LLM identifiers only if they literally appear in the message
    (guards against hallucinated IDs), then add anything regex found that the LLM missed."""
    msg = _norm(message)
    flags = []
    out = {}
    rx = regex_entities(message)
    for key in ID_KEYS:
        kept = []
        for v in llm_ids.get(key, []):
            if key == "other" or _norm(v) in msg:
                kept.append(v)
            else:
                flags.append(f"dropped unverified {key[:-1]} {v!r} (not in message)")
        for v in rx.get(key, []):
            if key == "amounts":  # compare money by value: "$980/month" == "$980"
                if parse_amount(v) in {parse_amount(k) for k in kept}:
                    continue
            if _norm(v) not in {_norm(k) for k in kept}:
                kept.append(v)
                flags.append(f"added {key[:-1]} {v!r} from regex (LLM missed it)")
        out[key] = kept
    return out, flags


# ------------------------------------------------------ routing/escalation
def billing_error_amount(amounts):
    """How much money is in dispute. With two+ amounts (charged vs expected) it is
    the discrepancy; with one amount it is that amount. Basis is configurable."""
    vals = sorted(v for v in (parse_amount(a) for a in amounts) if v is not None)
    if not vals:
        return None
    if config.BILLING_ESCALATION_BASIS == "max_amount" or len(vals) == 1:
        return vals[-1]
    return round(vals[-1] - vals[0], 2)


def decide_route(classification, identifiers, message):
    reasons = []
    category = classification.get("category")
    intended = config.ROUTING_MAP.get(category)

    if intended is None:
        reasons.append("classification failed or category unknown")
    conf = classification.get("confidence", 0.0)
    if conf < config.CONFIDENCE_THRESHOLD:
        reasons.append(f"low confidence ({conf:.2f} < {config.CONFIDENCE_THRESHOLD:.2f})")
    if category in config.ALWAYS_ESCALATE_CATEGORIES:
        reasons.append(f"category is {category}")
    low = message.lower()
    hits = [p for p in config.ESCALATION_PHRASES if p in low]
    if hits:
        reasons.append("escalation phrase(s): " + ", ".join(repr(h) for h in hits))
    if category == "Billing Issue":
        amt = billing_error_amount(identifiers.get("amounts", []))
        if amt is not None and amt > config.BILLING_ESCALATION_AMOUNT:
            reasons.append(f"billing error ${amt:,.2f} > ${config.BILLING_ESCALATION_AMOUNT:,.0f}")

    escalated = bool(reasons)
    return {
        "intended_queue": intended,
        "final_queue": config.QUEUE_ESCALATION if escalated else intended,
        "escalated": escalated,
        "escalation_reasons": reasons,
        "billing_error_amount": billing_error_amount(identifiers.get("amounts", []))
        if category == "Billing Issue" else None,
    }


# -------------------------------------------------------------- the pipeline
def message_id(source, message):
    return "msg_" + hashlib.sha256(f"{source}|{message}".encode()).hexdigest()[:10]


def process_message(llm, message, source="unknown", external_id=None, received_at=None):
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    record = {
        "id": external_id or message_id(source, message),
        "source": source,
        "received_at": received_at or now,
        "raw_message": message,
    }
    quality_flags = []
    calls_before = len(llm.calls)

    # Step 2: classification
    try:
        classification = llm.chat_json(
            prompts.CLASSIFY_SYSTEM,
            prompts.CLASSIFY_USER.format(source=source, message=message),
            validate_classification, "classify")
    except LLMError as e:
        classification = {"category": None, "priority": "High", "confidence": 0.0,
                          "rationale": f"LLM classification failed: {e}"}
        quality_flags.append("classification_failed")

    # Step 3: enrichment
    try:
        enrichment = llm.chat_json(
            prompts.ENRICH_SYSTEM.format(category=classification["category"] or "Unknown",
                                         priority=classification["priority"]),
            prompts.ENRICH_USER.format(source=source, message=message),
            validate_enrichment, "enrich")
    except LLMError as e:
        enrichment = {"core_issue": None, "identifiers": {k: [] for k in ID_KEYS},
                      "urgency_signal": "High", "urgency_reason": "enrichment failed",
                      "affected_scope": "unknown",
                      "summary": f"Automatic enrichment failed ({e}). Please read the raw message."}
        quality_flags.append("enrichment_failed")

    identifiers, id_flags = reconcile_identifiers(enrichment["identifiers"], message)
    quality_flags += id_flags

    # Steps 4 + 6: routing and escalation (deterministic)
    routing = decide_route(classification, identifiers, message)

    record.update({
        "category": classification["category"],
        "priority": classification["priority"],
        "confidence": classification["confidence"],
        "classification_rationale": classification["rationale"],
        "core_issue": enrichment["core_issue"],
        "identifiers": identifiers,
        "urgency_signal": enrichment["urgency_signal"],
        "urgency_reason": enrichment.get("urgency_reason", ""),
        "affected_scope": enrichment.get("affected_scope", "unknown"),
        **routing,
        "summary": enrichment["summary"],
        "meta": {
            "pipeline_version": PIPELINE_VERSION,
            "model": llm.model,  # model that answered last; per-call model is in llm_calls
            "processed_at": now,
            "llm_calls": llm.calls[calls_before:],
            "quality_flags": quality_flags,
        },
    })
    return record
