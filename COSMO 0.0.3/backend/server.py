"""
COSMO 0.0.3 — Server principale
===============================

    HUD (browser)  <--WebSocket 8765-->  questo server  <--HTTP stream-->  Ollama (11434)

Novità 0.0.2:
- Voce integrata (backend/voice.py: faster-whisper + edge-tts), niente più
  dipendenza dalla repo esterna. Degrada da sola se le librerie mancano.
- Autopilota missioni: dopo ogni scambio applica i comandi detti in chat
  ("elimina la missione X"), rileva nuove missioni e le pianifica subito.
- Eliminazione missioni: via chat, via pulsante ✕ nell'HUD (delete_mission).
- L'HUD viene aggiornato in push dopo ogni cambiamento (anche dallo scheduler).

Avvio:  python -m backend.server
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import tempfile
import time
import uuid
from pathlib import Path

import websockets

from backend import config, db, llm, memory, missions, system, voice

logging.basicConfig(level=logging.INFO, format="[%(name)s] %(message)s")
log = logging.getLogger("cosmo.server")

VOICE_AVAILABLE = False  # impostata in main() dopo init_stt()

SENTENCE_END_RE = re.compile(r'[.!?]["\')\]]*(?:\s+|$)|\n+')

CLIENTS: set = set()
SESSION_HISTORY: dict[str, list[dict]] = {}


# ── Utility invio ──────────────────────────────────────────────

async def send(ws, payload: dict):
    try:
        await ws.send(json.dumps(payload))
    except websockets.exceptions.ConnectionClosed:
        pass


async def broadcast(payload: dict):
    for ws in list(CLIENTS):
        await send(ws, payload)


async def console_event(source: str, message: str):
    await broadcast({"type": "console", "source": source, "message": message})


async def push_memory_stats():
    await broadcast({"type": "memory_stats", **memory.memory_stats()})


async def push_missions():
    await broadcast({
        "type": "missions_list",
        "missions": [
            {"id": m["id"], "title": m["title"], "status": m["status"],
             "reason": m.get("reason") or "", "deadline": m.get("deadline"),
             "payload": m.get("payload") or {}}
            for m in db.list_missions()
        ],
        "stats": db.mission_stats(),
    })


# ── Chat ───────────────────────────────────────────────────────

def _session_history(session_id: str) -> list[dict]:
    if session_id not in SESSION_HISTORY:
        system = config.SYSTEM_PROMPT + memory.build_recall()
        SESSION_HISTORY[session_id] = [{"role": "system", "content": system}]
    return SESSION_HISTORY[session_id]


async def handle_chat(ws, session_id: str, request_id: str, user_text: str,
                      voice_reply: bool = False):
    history = _session_history(session_id)
    history.append({"role": "user", "content": user_text})

    await send(ws, {"type": "chat_started", "session_id": session_id, "request_id": request_id})
    await send(ws, {"type": "response_status", "stage": "thinking",
                    "label": "COSMO sta pensando", "detail": "",
                    "session_id": session_id, "request_id": request_id})

    t0 = time.perf_counter()
    response_started = False
    full_text: list[str] = []

    # ── voce a frasi: coda + worker che sintetizza in ordine senza bloccare il testo ──
    voice_queue: asyncio.Queue | None = None
    voice_buffer = ""
    if voice_reply and VOICE_AVAILABLE:
        voice_queue = asyncio.Queue()

        async def voice_worker():
            seq = 0
            while True:
                item = await voice_queue.get()
                if item is None:
                    break
                sentence, is_last = item
                seq += 1
                text_to_speak = sentence.strip()
                if not text_to_speak:
                    if is_last:
                        await send(ws, {"type": "tts_audio", "audio": "", "format": "mp3",
                                        "seq": seq, "done": True,
                                        "session_id": session_id, "request_id": request_id})
                    continue
                try:
                    audio_bytes = await voice.synthesize(text_to_speak)
                    await send(ws, {"type": "tts_audio",
                                    "audio": base64.b64encode(audio_bytes).decode("ascii"),
                                    "format": "mp3", "seq": seq, "done": is_last,
                                    "session_id": session_id, "request_id": request_id})
                except Exception as exc:
                    log.warning("errore TTS (frase %s): %s", seq, exc)

        asyncio.create_task(voice_worker())

    try:
        async for text in llm.stream_chat(history):
            if not response_started:
                response_started = True
                await send(ws, {"type": "response_status", "stage": "streaming",
                                "label": "COSMO sta scrivendo", "detail": "",
                                "session_id": session_id, "request_id": request_id})
            full_text.append(text)
            await send(ws, {"type": "content", "text": text,
                            "session_id": session_id, "request_id": request_id})
            if voice_queue is not None:
                voice_buffer += text
                m = SENTENCE_END_RE.search(voice_buffer)
                while m:
                    await voice_queue.put((voice_buffer[:m.end()], False))
                    voice_buffer = voice_buffer[m.end():]
                    m = SENTENCE_END_RE.search(voice_buffer)
    except Exception as exc:
        history.pop()
        await send(ws, {"type": "error",
                        "message": f"Errore di connessione al modello: {exc}",
                        "session_id": session_id, "request_id": request_id})
        if voice_queue is not None:
            await voice_queue.put(("", True))
            await voice_queue.put(None)
        return

    final_content = "".join(full_text).strip()
    history.append({"role": "assistant", "content": final_content})

    await send(ws, {"type": "response_done", "content": final_content,
                    "session_id": session_id, "request_id": request_id,
                    "duration_ms": int((time.perf_counter() - t0) * 1000)})
    await send(ws, {"type": "response_status", "stage": "complete",
                    "label": "Risposta completata", "detail": "",
                    "session_id": session_id, "request_id": request_id})

    if voice_queue is not None:
        await voice_queue.put((voice_buffer, True))
        await voice_queue.put(None)

    # ── autopilota post-scambio: memoria + comandi + missioni, in background ──
    asyncio.create_task(_post_exchange_tasks(session_id, user_text, final_content))


async def _post_exchange_tasks(session_id: str, user_text: str, assistant_text: str):
    try:
        saved = 0
        if config.MEMORY_ENABLED:
            saved = await memory.extract_facts(session_id, user_text, assistant_text,
                                               notify=console_event)
            await push_memory_stats()
        changed = await missions.autopilot_after_exchange(user_text, saved,
                                                          notify=console_event)
        if changed:
            await push_missions()
    except Exception as exc:
        log.warning("post-exchange tasks falliti: %s", exc)


# ── Voce (input) ───────────────────────────────────────────────

async def handle_voice_input(ws, session_id: str, request_id: str, audio_b64: str, mime: str):
    if not VOICE_AVAILABLE:
        await send(ws, {"type": "error",
                        "message": "Voce non attiva: installa faster-whisper e edge-tts "
                                   "(pip install faster-whisper edge-tts).",
                        "session_id": session_id, "request_id": request_id,
                        "voice_reset": True})
        return
    tmp_path = None
    try:
        suffix = ".webm" if "webm" in (mime or "") else ".wav"
        audio_bytes = base64.b64decode(audio_b64)
        with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as f:
            f.write(audio_bytes)
            tmp_path = Path(f.name)
        try:
            text = await asyncio.wait_for(
                asyncio.to_thread(voice.transcribe_file, tmp_path), timeout=30.0)
        except asyncio.TimeoutError:
            await send(ws, {"type": "error", "message": "Trascrizione troppo lenta, riascolto.",
                            "session_id": session_id, "request_id": request_id,
                            "voice_reset": True})
            return
    except Exception as exc:
        await send(ws, {"type": "error", "message": f"Errore trascrizione: {exc}",
                        "session_id": session_id, "request_id": request_id,
                        "voice_reset": True})
        return
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)

    if not text:
        await send(ws, {"type": "voice_status", "state": "listening",
                        "session_id": session_id, "request_id": request_id})
        return
    await send(ws, {"type": "voice_transcript", "text": text,
                    "session_id": session_id, "request_id": request_id})
    await handle_chat(ws, session_id, request_id, text, voice_reply=True)


# ── Dispatcher WebSocket ───────────────────────────────────────

async def ws_handler(ws):
    CLIENTS.add(ws)
    session_id = str(uuid.uuid4())
    db.open_session(session_id)
    await send(ws, {"type": "session_info", "session_id": session_id,
                    "model": config.MODEL, "voice": VOICE_AVAILABLE,
                    "memory": config.MEMORY_ENABLED, "missions": config.MISSIONS_ENABLED,
                    "autopilot": config.MISSION_AUTOPILOT, "version": "0.0.3"})
    await send(ws, {"type": "memory_stats", **memory.memory_stats()})
    await send(ws, {"type": "backup_info", **system.backup_info()})
    await send(ws, {"type": "system_stats", **system.stats()})
    log.info("client connesso, sessione %s", session_id[:8])
    await console_event("system", f"sessione {session_id[:8]} aperta")

    try:
        async for raw in ws:
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue
            mtype = msg.get("type")
            request_id = str(msg.get("request_id") or f"req-{uuid.uuid4().hex[:8]}")
            sid = str(msg.get("session_id") or session_id)

            if mtype == "chat":
                content = str(msg.get("content") or "").strip()
                if content:
                    asyncio.create_task(handle_chat(ws, sid, request_id, content))

            elif mtype == "voice_input":
                audio_b64 = msg.get("audio")
                if audio_b64:
                    asyncio.create_task(handle_voice_input(
                        ws, sid, request_id, audio_b64, str(msg.get("mime") or "")))

            elif mtype == "voice_command":
                await send(ws, {"type": "voice_command_response", "status": "ok",
                                "action": msg.get("action"),
                                "voice_available": VOICE_AVAILABLE})

            elif mtype == "get_memory":
                await send(ws, {"type": "memory_stats", **memory.memory_stats()})

            elif mtype in ("list_missions", "mission_stats"):
                await push_missions()

            elif mtype == "create_mission":
                title = str(msg.get("title") or "").strip()
                if title:
                    mid = await missions.create_mission(
                        title, str(msg.get("reason") or "richiesta utente"),
                        msg.get("deadline"), source="user_request")
                    await console_event("missions",
                                        f"missione creata: {title}" if mid
                                        else f"missione già esistente: {title}")
                    if mid:
                        await missions.advance_mission(mid)
                    await push_missions()

            elif mtype == "delete_mission":
                mid = str(msg.get("id") or "")
                if mid:
                    ok = await missions.delete_mission(mid, "eliminata dall'HUD",
                                                       notify=console_event)
                    if not ok:
                        await console_event("missions", "missione non trovata")
                    await push_missions()

            elif mtype == "run_mission_loop":
                await console_event("missions", "loop missioni avviato manualmente")
                result = await missions.run_mission_loop(notify=console_event)
                await console_event("missions", f"loop completato: {result}")
                await push_missions()

            elif mtype == "detect_missions":
                created = await missions.detect_missions_from_facts(notify=console_event)
                await console_event("missions", f"{len(created)} missioni rilevate")
                await push_missions()

            elif mtype == "get_decisions":
                await send(ws, {"type": "decisions_list",
                                "decisions": db.recent_decisions(int(msg.get("limit") or 30))})

            elif mtype == "run_backup":
                result = await asyncio.to_thread(system.run_backup)
                await console_event("system",
                                    f"backup ok: {result.get('file')}" if result.get("ok")
                                    else f"backup fallito: {result.get('reason')}")
                await broadcast({"type": "backup_info", **system.backup_info()})

            elif mtype == "ping":
                await send(ws, {"type": "pong", "t": time.time()})

    except websockets.exceptions.ConnectionClosed:
        pass
    finally:
        CLIENTS.discard(ws)
        db.close_session(session_id)
        log.info("client disconnesso (%s)", session_id[:8])
        history = SESSION_HISTORY.pop(session_id, None)
        if history:
            asyncio.create_task(memory.summarize_session(session_id, history))


# ── Main ───────────────────────────────────────────────────────

async def main():
    global VOICE_AVAILABLE
    db.init()

    if config.VOICE_ENABLED and voice.available():
        # caricamento Whisper in thread per non bloccare l'event loop
        VOICE_AVAILABLE = await asyncio.to_thread(voice.init_stt)
    if config.VOICE_ENABLED and not VOICE_AVAILABLE:
        log.info("voce disattivata — installa: pip install faster-whisper edge-tts")

    log.info("COSMO 0.0.3 — in ascolto su ws://%s:%s", config.HOST, config.PORT)
    log.info("modello: %s @ %s", config.MODEL, config.OLLAMA_BASE_URL)
    log.info("memoria: %s | missioni: %s (autopilota: %s) | voce: %s",
             "ON" if config.MEMORY_ENABLED else "OFF",
             "ON" if config.MISSIONS_ENABLED else "OFF",
             "ON" if config.MISSION_AUTOPILOT else "OFF",
             "ON" if VOICE_AVAILABLE else "OFF")
    if not await llm.health_check():
        log.warning("ATTENZIONE: Ollama non risponde su %s — avvialo con `ollama serve`",
                    config.OLLAMA_BASE_URL)

    async def system_stats_loop():
        while True:
            await broadcast({"type": "system_stats", **system.stats()})
            await asyncio.sleep(config.SYSTEM_STATS_INTERVAL_S)

    async def backup_loop():
        while True:
            await asyncio.sleep(config.BACKUP_INTERVAL_S)
            result = await asyncio.to_thread(system.run_backup)
            if result.get("ok"):
                log.info("backup automatico: %s", result["file"])
                await console_event("system", f"backup automatico: {result['file']}")
            else:
                log.warning("backup automatico fallito: %s", result.get("reason"))
                await console_event("error", f"backup fallito: {result.get('reason')}")
            await broadcast({"type": "backup_info", **system.backup_info()})

    stats_task = asyncio.create_task(system_stats_loop())
    backup_task = asyncio.create_task(backup_loop())

    scheduler = None
    if config.MISSIONS_ENABLED:
        scheduler = asyncio.create_task(
            missions.mission_scheduler(notify=console_event, on_change=push_missions))

    async with websockets.serve(ws_handler, config.HOST, config.PORT,
                                max_size=20 * 1024 * 1024):
        try:
            await asyncio.Future()
        finally:
            stats_task.cancel()
            backup_task.cancel()
            if scheduler:
                scheduler.cancel()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n[cosmo] arresto.")
