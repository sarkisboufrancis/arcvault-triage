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


def _extract_json(text):
    """Some models wrap JSON in ```json fences or add a sentence around it.
    Take the outermost {...} block; validation still decides if it is acceptable."""
    start, end = text.find("{"), text.rfind("}")
    return text[start:end + 1] if start != -1 and end > start else text


class LLMClient:
    def __init__(self, api_key=None, model=None, base_url=None):
        self.api_key = api_key or next(
            (os.getenv(k) for k in config.LLM_API_KEY_ENVS if os.getenv(k)), None)
        if not self.api_key:
            raise LLMError(f"Missing API key: set one of {config.LLM_API_KEY_ENVS} (see .env.example)")
        self.model = model or config.LLM_MODEL
        self.base_url = (base_url or config.LLM_BASE_URL).rstrip("/")
        self.calls = []  # per-call telemetry: latency, tokens
        # GitHub Models is served on two hosts. Some networks/security tools block
        # models.github.ai, so we fall back to the Azure-hosted endpoint once.
        self._fallbacks = []
        self._model_fallbacks = [m for m in config.LLM_FALLBACK_MODELS if m != self.model]
        if "models.github.ai" in self.base_url:
            self._fallbacks.append((config.GITHUB_MODELS_FALLBACK_URL, self.model.split("/")[-1]))

    def _switch_to_fallback(self, reason):
        if not self._fallbacks:
            return False
        url, model = self._fallbacks.pop(0)
        print(f"  [llm] {self.base_url} unusable ({reason}); switching to {url} (model {model})")
        self.base_url, self.model = url, model
        return True

    def _post(self, payload):
        while True:
            try:
                return self._post_once({**payload, "model": self.model})
            except LLMError as e:
                msg = str(e)
                if "non-JSON reply" in msg and self._switch_to_fallback("non-JSON reply"):
                    continue
                busy = any(f"HTTP {c}" in msg for c in ("429", "404", "502", "503"))
                if busy and self._model_fallbacks:
                    nxt = self._model_fallbacks.pop(0)
                    print(f"  [llm] model {self.model} unavailable ({msg[:8]}); switching to {nxt}")
                    self.model = nxt
                    continue
                raise

    def _post_once(self, payload):
        req = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(payload).encode(),
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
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
                time.sleep(min(float(retry_after), 20) if retry_after else delay)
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
                "model": data.get("model", self.model),
            })
            content = data["choices"][0]["message"].get("content") or ""
            try:
                return validator(json.loads(_extract_json(content)))
            except (json.JSONDecodeError, ValueError, TypeError) as e:
                last_err = e
                messages += [
                    {"role": "assistant", "content": content},
                    {"role": "user", "content": f"Your output was invalid: {e}. Return ONLY the corrected JSON object."},
                ]
        raise LLMError(f"{step}: invalid output after repair attempt: {last_err}")
