"""OpenAI-compatible chat client (stdlib only).

Works with cloud providers (OpenAI, OpenRouter, Gemini/Anthropic compat endpoints...) and local
servers (llama.cpp llama-server, Ollama, LM Studio, vLLM). For a local llama-server, LocalServer
starts it on demand and stops it to free VRAM before image generation.
"""
import json
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

LOG = Path(tempfile.gettempdir()) / "ai_comicmaker-llama-server.log"


@dataclass
class LLMConfig:
    base_url: str = "http://127.0.0.1:8080/v1"
    model: str = "local"
    api_key: str = ""
    server_cmd: list[str] = field(default_factory=list)  # e.g. ["llama-server", "-m", "model.gguf", "--port", "8080"]
    timeout: float = 600
    ctx: int = 32768  # context size in tokens: sizes the thinking budget and when to compact the interview


def _request(cfg: LLMConfig, path: str, body: dict | None = None, timeout: float | None = None):
    req = urllib.request.Request(
        cfg.base_url.rstrip("/") + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {cfg.api_key}"} if cfg.api_key else {})},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout or cfg.timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"LLM HTTP {e.code}: {e.read().decode(errors='replace')[:500]}") from e


def tokens(messages: list[dict]) -> int:
    # ponytail: ~3 chars per token, pessimistic on purpose; use the server's /tokenize if it ever matters
    return sum(len(m["content"]) for m in messages) // 3 + 8 * len(messages)


def chat(cfg: LLMConfig, messages: list[dict], schema: dict | None = None, temperature: float = 0.7,
         think: int | None = None) -> str:
    """think = max thinking tokens (0 = none, None = a third of the free context). Only our own llama-server
    gets the budget: when it runs out the model is told to stop thinking and answer, so thinking can never
    fill the context."""
    body = {"model": cfg.model, "messages": messages, "temperature": temperature}
    if schema:
        body["response_format"] = {"type": "json_schema", "json_schema": {"name": "result", "schema": schema}}
    if cfg.server_cmd:
        room = max(0, (cfg.ctx - tokens(messages)) // 3)
        budget = room if think is None else min(think, room)
        if budget < 256:
            body["chat_template_kwargs"] = {"enable_thinking": False}
        else:
            body["thinking_budget_tokens"] = budget
            body["reasoning_budget_message"] = "\nEnough thinking: write the final answer now.\n"
    choice = _request(cfg, "/chat/completions", body)["choices"][0]
    content = choice["message"].get("content") or ""
    if choice.get("finish_reason") == "length":
        raise RuntimeError("The model ran out of context before finishing its reply: raise the context size in Setup.")
    return re.sub(r"<think>.*?</think>", "", content, flags=re.S).strip()  # reasoning models


def chat_json(cfg: LLMConfig, messages: list[dict], schema: dict, think: int | None = 0) -> dict:
    try:
        text = chat(cfg, messages, schema, think=think)
    except RuntimeError as e:
        if "HTTP 400" not in str(e):
            raise
        # provider rejects json_schema: ask in the prompt instead
        hint = {"role": "system", "content": "Reply ONLY with JSON matching this schema:\n" + json.dumps(schema)}
        text = chat(cfg, [*messages, hint], think=think)
    return parse_json(text)


def parse_json(text: str) -> dict:
    """Parse JSON from a model reply, tolerating ```json fences and surrounding chatter."""
    m = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if m:
        text = m.group(1)
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end < start:
        raise ValueError(f"No JSON object in model reply: {text[:200]!r}")
    return json.loads(text[start:end + 1])


class LocalServer:
    """Starts cfg.server_cmd (if set) and waits until the API answers; stopping it frees the VRAM."""

    def __init__(self, cfg: LLMConfig):
        self.cfg, self.proc = cfg, None

    def start(self, wait: float = 300):
        if not self.cfg.server_cmd or self.running():
            return
        self.log = open(LOG, "w", encoding="utf-8", errors="replace")
        self.proc = subprocess.Popen(self.cfg.server_cmd, stdout=self.log, stderr=subprocess.STDOUT,
                                     creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                tail = Path(LOG).read_text(errors="replace")[-1500:]
                raise RuntimeError(f"LLM server exited with code {self.proc.returncode}:\n{tail}")
            try:
                _request(self.cfg, "/models", timeout=2)
                return
            except (OSError, RuntimeError):
                time.sleep(1)
        self.stop()
        raise TimeoutError("LLM server did not become ready")

    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def stop(self):
        if self.running():
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *_):
        self.stop()
