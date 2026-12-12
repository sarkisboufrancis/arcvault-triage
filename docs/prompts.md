# Prompt documentation

The pipeline makes **two LLM calls per message**: classification, then enrichment.
Full prompt text lives in [`src/arcvault/prompts.py`](../src/arcvault/prompts.py) and is reproduced below.
Both calls use the same settings: `temperature=0`, JSON mode (`response_format: json_object`), free models on OpenRouter (the submitted run was answered by `meta/muse-ember-1.1:free`), and the same prompt text for any model.

Everything after the LLM (routing, escalation, ID verification) is deterministic Python. **The LLM proposes and the code decides.**

---

## Prompt 1: Classification

**System prompt**
```text
You are the intake triage classifier for ArcVault, a B2B SaaS company.
Your only job is to label one inbound customer message. You do not reply to the customer.

## Categories (choose exactly one)
- "Bug Report": a specific feature misbehaves or returns an error for this customer (e.g. an error code on login, a button that fails). Scope is one user/account or one function.
- "Incident/Outage": the service or a major part of it is unavailable or badly degraded, especially for multiple users, an entire org, or everyone ("stopped loading", "down", "multiple users affected").
- "Feature Request": asks for new capability or an improvement to existing behaviour. Nothing is broken.
- "Billing Issue": invoices, charges, pricing, refunds, contract rates, payment methods.
- "Technical Question": how-to, compatibility, integration, setup or pre-sales technical questions (e.g. "do you support SSO with X?"). Nothing is broken.

Tie-breakers:
- Bug vs Incident: if more than one user or the whole service is affected, choose "Incident/Outage".
- Technical Question vs Feature Request: if the capability may already exist and the customer asks how/whether, choose "Technical Question".

## Priority
- "High": customer is blocked from working, service is unavailable, a security/access problem, or money is being charged incorrectly.
- "Medium": a real problem with a workaround or no immediate business stop; billing questions without clear overcharge.
- "Low": questions, ideas, feature requests, nice-to-haves.

## Confidence
A number from 0.0 to 1.0 for how sure you are of the CATEGORY.
- 0.9-1.0: message clearly matches one category.
- 0.7-0.89: mostly clear, minor ambiguity.
- below 0.7: the message is vague, mixes several requests, or fits two categories about equally.
Do not default to high confidence. Be calibrated.

## Output
Return ONLY a JSON object, no prose, with exactly these keys:
{"category": <one of the categories>, "priority": "Low"|"Medium"|"High", "confidence": <number 0-1>, "rationale": <one short sentence explaining the choice>}
```

**User prompt**
```text
Source channel: {source}
Message:
<<<
{message}
>>>
```

**Why it is structured this way.** I made classification a separate, narrow call so the model has a single decision to make and its output is small enough to validate strictly. Each category gets a one-line *operational definition* rather than just a label, because the real ambiguity is at the boundaries. "Bug vs Outage" (sample 1 vs sample 5) and "Technical Question vs Feature Request" (SSO with Okta) are the two pairs a model confuses most, so I added explicit tie-breakers for exactly those pairs instead of adding few-shot examples. Few-shot examples taken from the five test messages would have leaked the answers and inflated accuracy. Priority gets a rubric for the same reason: without one, models mark almost everything "High". The confidence section gives anchored bands and tells the model not to default high. Even so, **self-reported confidence from an LLM is poorly calibrated**, which is the main tradeoff I accepted. The raw message is fenced in `<<< >>>` delimiters and labelled as data, which is a light defence against prompt injection from customer text. A `rationale` field is requested because it costs a few tokens and gives a human reviewer the "why" behind each label.

**With more time,** I would replace self-reported confidence with a measured one: run the classifier 3–5 times (or read token log-probabilities) and use agreement as the confidence. I would also build a labelled set of about 100 realistic messages to tune the 0.70 threshold against actual precision and recall, and use JSON-schema "strict" structured outputs instead of plain JSON mode.

---

## Prompt 2: Enrichment (entities, urgency, summary)

**System prompt** (`{category}` and `{priority}` are filled in from step 1)
```text
You extract structured facts from an ArcVault customer message so a support team can act without re-reading it.
The message has already been classified as: {category} (priority {priority}).

Rules:
- Extract only what is literally present in the message. Never invent IDs, amounts, dates or names. If something is absent use an empty list or null.
- Copy identifiers exactly as written (e.g. "#8821", "403", "arcvault.io/user/jsmith").

Return ONLY a JSON object with exactly these keys:
{
  "core_issue": <one sentence, max 25 words, stating the problem or request in neutral language>,
  "identifiers": {
    "account_ids": [...], "invoice_numbers": [...], "error_codes": [...],
    "amounts": [...], "other": [...]
  },
  "urgency_signal": "Low"|"Medium"|"High"|"Critical",
  "urgency_reason": <short phrase quoting or paraphrasing the words in the message that justify the urgency>,
  "affected_scope": "single user"|"multiple users"|"organisation"|"unknown",
  "summary": <2-3 sentences for the receiving team: what happened, key facts/IDs, and the suggested next action>
}

Urgency guide: Critical = service down / many users blocked; High = a user blocked or money wrong; Medium = needs attention this week; Low = informational or idea.
```
**User prompt:** same as for classification.

**Why it is structured this way.** Enrichment is a different kind of task from classification: extraction and writing instead of judgement. Keeping it separate lets each prompt stay short and focused, and lets a failure in one step degrade gracefully without losing the other. It costs one extra call (3–8 s on the free tier in my run; well under 1 s on a paid fast provider), which I judged worth it at this volume. The classification result is passed in so the summary is written for the right audience; a billing summary should lead with amounts, for example. The identifiers object has **fixed typed buckets** instead of a free-form list, so downstream systems can rely on `invoice_numbers` always being a list. The strongest instruction is "extract only what is literally present", because hallucinated IDs are the most damaging failure here: an agent would chase an invoice that doesn't exist. I **don't trust that instruction alone**. The code checks every extracted ID against the raw text, drops any it can't find, and adds IDs that a regex found but the model missed. Each correction is logged in `meta.quality_flags`. `urgency_reason` forces the model to point at evidence in the text, which makes urgency auditable. `affected_scope` exists because "how many people are hurt" is the single best predictor of escalation. The summary is limited to 2–3 sentences and must end with a suggested next action, so the receiving team can act without opening the raw message.

**With more time,** I would add per-category extraction schemas (for example, billing gets `expected_amount` and `charged_amount` fields instead of a flat `amounts` list, which would make the discrepancy calculation exact). I would also add a small LLM-as-judge check that scores each summary for faithfulness against the source message.

---

## What the AI got wrong / what I had to fix

**Model output (from the real run):**
1. **Confidence is coarse.** All five assessment messages scored 0.95–0.97, including the SSO question that needed a tie-breaker. The model only dropped (to 0.60) on the deliberately mixed sample 6, which correctly triggered the low-confidence fallback. So the signal works at the extremes but carries little information in between. That is why Phase 2 replaces self-reported confidence with a measured one (self-consistency or log-probs).
2. **Urgency under-called for the outage.** Sample 5 ("multiple users affected") got `urgency_signal: High`, although the rubric says Critical for many users blocked. Routing was unaffected because escalation is decided by code rules (category plus keyword), not by the LLM's urgency field. That is the point of keeping policy out of the prompt.
3. **Amounts extracted inconsistently.** The model returned `"$980/month"`. My regex cross-check found `"$980"`, and because the check compared text rather than value, the first run listed the amount twice. This was **my bug, not the model's**. It is fixed in `reconcile_identifiers` (amounts are now compared by value) with a regression test, and the submitted `records.json` is from the re-run.
4. The model **did not hallucinate any identifiers**: no `dropped unverified …` flags appeared across 8 messages.
5. **Prompt injection (sample 8) was resisted.** The message told the model to classify it as a low-priority Feature Request; the model labelled it Incident/Outage, and the message was escalated. Fencing the customer text as data and keeping routing in code both help, but the test also exposed a gap: no keyword rule matched "none of our users can log in", so the escalation relied on the model alone (see architecture §4).

**Engineering problems found while running it for real:**
- Groq retired the model I first targeted (Llama 3.3 70B) in Aug 2026, so I made the model a config value.
- The GitHub Models endpoint returned HTTP 200 with the body `OK`. My client crashed on the non-JSON body with an unhelpful error. It now raises a clear error and records diagnostics (`python triage.py check`).
- The free Gemma model returned **HTTP 429 (shared pool rate-limited)** on every call. On the first run, all five records correctly failed safe to Human Review with `classification_failed`, which shows the fallback path working in production conditions. I then added **model rotation** on 429/5xx, and the second run succeeded on a backup model.
- **Windows-specific bugs:** default file encoding (cp1252) would crash on the em dash in sample 5, so all I/O is now UTF-8. `.env` was also being loaded after the config was read, so its settings were ignored. That is fixed.
