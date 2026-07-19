"""
COSMO 0.0.2 — Wrapper unico del modello
=======================================
Un solo modello locale (Qwen via Ollama) condiviso da tutti i ruoli.

- `stream_chat()`  → streaming token-per-token (canale conversazione/voce)
- `complete()`     → risposta completa non-stream (memoria, missioni, riassunti)
- `complete_json()`→ come sopra ma con parsing JSON robusto

La concorrenza verso l'unica istanza in VRAM è governata da un semaforo:
la chat (priorità alta) non aspetta; i task di servizio si mettono in coda.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import AsyncIterator, Optional

import httpx

from backend import config

log = logging.getLogger("cosmo.llm")

_task_semaphore = asyncio.Semaphore(1)
_JSON_RE = re.compile(r"\{.*\}", re.DOTALL)


async def stream_chat(messages: list[dict], options: Optional[dict] = None) -> AsyncIterator[str]:
    """Streaming token-per-token dal modello."""
    payload = {
        "model": config.MODEL,
        "messages": messages,
        "stream": True,
        "keep_alive": config.KEEP_ALIVE,
        "temperature": (options or config.CHAT_OPTIONS).get("temperature", 0.6),
        "options": options or config.CHAT_OPTIONS,
    }
    async with httpx.AsyncClient(timeout=180.0) as client:
        async with client.stream(
            "POST", f"{config.OLLAMA_BASE_URL}/chat/completions", json=payload
        ) as resp:
            if resp.status_code != 200:
                body = await resp.aread()
                raise RuntimeError(f"Ollama HTTP {resp.status_code}: {body[:400]!r}")
            async for line in resp.aiter_lines():
                if not line.startswith("data: "):
                    continue
                data_str = line[6:]
                if data_str.strip() == "[DONE]":
                    break
                try:
                    chunk = json.loads(data_str)
                    text = chunk["choices"][0].get("delta", {}).get("content")
                except (json.JSONDecodeError, KeyError, IndexError):
                    continue
                if text:
                    yield text


async def complete(system: str, user: str, options: Optional[dict] = None,
                   timeout: float = 120.0) -> str:
    """Risposta completa non-stream. Serializzata: un task di servizio alla volta."""
    payload = {
        "model": config.MODEL,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "stream": False,
        "keep_alive": config.KEEP_ALIVE,
        "options": options or config.TASK_OPTIONS,
    }
    async with _task_semaphore:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(f"{config.OLLAMA_BASE_URL}/chat/completions", json=payload)
            resp.raise_for_status()
            data = resp.json()
            return (data["choices"][0]["message"].get("content") or "").strip()


async def complete_json(system: str, user: str, options: Optional[dict] = None) -> Optional[dict]:
    """complete() + parsing JSON tollerante."""
    try:
        raw = await complete(system, user, options)
    except Exception as exc:
        log.warning("complete_json: chiamata modello fallita: %s", exc)
        return None
    cleaned = raw.replace("```json", "").replace("```", "").strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        m = _JSON_RE.search(cleaned)
        if m:
            try:
                return json.loads(m.group(0))
            except json.JSONDecodeError:
                pass
    log.warning("complete_json: risposta non-JSON dal modello: %r", raw[:200])
    return None


async def health_check() -> bool:
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(f"{config.OLLAMA_BASE_URL.rstrip('/v1')}/api/tags")
            return resp.status_code == 200
    except Exception:
        return False
