"""Minimal OpenAI-compatible chat client (works with Groq, OpenAI, Ollama, etc.).

Standard library only, so the project runs with zero installs.
Handles: retries with backoff on 429/5xx, JSON-mode output, and one
"repair" retry when the model returns JSON that fails validation.
"""
import json
import os
import time
import urllib.error
import urllib.request

from . import config


class LLMError(RuntimeError):
    pass


class LLMClient:
    def __init__(self, api_key=None, model=None, base_url=None):
        self.api_key = api_key or next(
            (os.getenv(k) for k in config.LLM_API_KEY_ENVS if os.getenv(k)), None)
        if not self.api_key:
            raise LLMError(f"Missing API key: set one of {config.LLM_API_KEY_ENVS} (see .env.example)")
        self.model = model or config.LLM_MODEL
        self.base_url = (base_url or config.LLM_BASE_URL).rstrip("/")
        self.calls = []  # per-call telemetry: latency, tokens

    def _post(self, payload):
        req = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(payload).encode(),
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                "User-Agent": "arcvault-triage/1.0",
            },
            method="POST",
        )
        delay = 2.0
        for attempt in range(1, config.LLM_MAX_RETRIES + 1):
            try:
                with urllib.request.urlopen(req, timeout=config.LLM_TIMEOUT_S) as resp:
                    raw = resp.read().decode("utf-8", errors="replace")
                    try:
                        return json.loads(raw)
                    except json.JSONDecodeError:
                        raise LLMError(
                            f"API returned a non-JSON reply (HTTP {resp.status}, url {resp.geturl()}): "
                            f"{raw[:300]!r}. A company proxy/VPN or a wrong LLM_BASE_URL can cause this.")
            except urllib.error.HTTPError as e:
                body = e.read().decode(errors="replace")[:500]
                retryable = e.code == 429 or e.code >= 500
                if not retryable or attempt == config.LLM_MAX_RETRIES:
                    raise LLMError(f"HTTP {e.code}: {body}") from e
                retry_after = e.headers.get("retry-after")
                time.sleep(float(retry_after) if retry_after else delay)
                delay *= 2
            except (urllib.error.URLError, TimeoutError) as e:
                if attempt == config.LLM_MAX_RETRIES:
                    raise LLMError(f"Network error: {e}") from e
                time.sleep(delay)
                delay *= 2

    def chat_json(self, system, user, validator, step):
        """Call the model in JSON mode and validate the result.

        `validator(dict) -> dict` must raise ValueError on bad output. On failure we
        send the error back to the model once ("repair" turn) before giving up.
        """
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        last_err = None
        for attempt in range(2):
            payload = {
                "model": self.model,
                "messages": messages,
                "temperature": config.LLM_TEMPERATURE,
                "response_format": {"type": "json_object"},
            }
            if self.model.startswith("openai/gpt-oss"):
                payload["reasoning_effort"] = "low"  # classification needs little reasoning
            t0 = time.time()
            data = self._post(payload)
            usage = data.get("usage", {})
            self.calls.append({
                "step": step,
                "attempt": attempt + 1,
                "latency_ms": int((time.time() - t0) * 1000),
                "prompt_tokens": usage.get("prompt_tokens"),
                "completion_tokens": usage.get("completion_tokens"),
            })
            content = data["choices"][0]["message"].get("content") or ""
            try:
                return validator(json.loads(content))
            except (json.JSONDecodeError, ValueError, TypeError) as e:
                last_err = e
                messages += [
                    {"role": "assistant", "content": content},
                    {"role": "user", "content": f"Your output was invalid: {e}. Return ONLY the corrected JSON object."},
                ]
        raise LLMError(f"{step}: invalid output after repair attempt: {last_err}")
