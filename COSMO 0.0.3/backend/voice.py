"""
COSMO 0.0.2 — Voce integrata (STT + TTS)
========================================
Niente più dipendenza dalla repo `friday`: la voce vive qui dentro.

- STT: faster-whisper (locale, gratuito). Modello configurabile
  (COSMO_WHISPER_MODEL: tiny/base/small/medium — small è un buon compromesso).
- TTS: edge-tts (voce neurale italiana it-IT-DiegoNeural, richiede internet).

Degrada con grazia: se le librerie non sono installate, `available()` è False
e la chat testuale funziona comunque. Installazione:

    pip install faster-whisper edge-tts
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Optional

from backend import config

log = logging.getLogger("cosmo.voice")

_stt_ok = False
_tts_ok = False
_whisper_model = None

try:
    from faster_whisper import WhisperModel  # type: ignore
    _stt_ok = True
except ImportError:
    log.info("faster-whisper non installato — STT disattivo")

try:
    import edge_tts  # type: ignore
    _tts_ok = True
except ImportError:
    log.info("edge-tts non installato — TTS disattivo")


def available() -> bool:
    return _stt_ok and _tts_ok


def init_stt() -> bool:
    """Carica il modello Whisper (bloccante, chiamare all'avvio del server).
    Al primo avvio scarica i pesi da HuggingFace (una volta sola)."""
    global _whisper_model
    if not _stt_ok:
        return False
    if _whisper_model is not None:
        return True
    try:
        log.info("caricamento Whisper '%s' (device=%s)...",
                 config.WHISPER_MODEL, config.WHISPER_DEVICE)
        _whisper_model = WhisperModel(
            config.WHISPER_MODEL,
            device=config.WHISPER_DEVICE,
            compute_type="int8",
        )
        log.info("Whisper pronto")
        return True
    except Exception as exc:
        log.warning("caricamento Whisper fallito: %s", exc)
        return False


def transcribe_file(path: Path, language: str = "it") -> str:
    """Trascrizione bloccante (il server la invoca via asyncio.to_thread)."""
    if _whisper_model is None:
        raise RuntimeError("Whisper non inizializzato")
    segments, _info = _whisper_model.transcribe(
        str(path), language=language, vad_filter=True, beam_size=5)
    return " ".join(s.text.strip() for s in segments).strip()


async def synthesize(text: str, voice: Optional[str] = None) -> bytes:
    """Sintesi vocale → bytes MP3."""
    if not _tts_ok:
        raise RuntimeError("edge-tts non installato")
    communicate = edge_tts.Communicate(text, voice or config.TTS_VOICE)
    buf = bytearray()
    async for chunk in communicate.stream():
        if chunk["type"] == "audio":
            buf.extend(chunk["data"])
    return bytes(buf)
