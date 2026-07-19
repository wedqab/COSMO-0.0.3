"""
COSMO 0.0.3 — Configurazione centrale
=====================================
Tutto configurabile via variabili d'ambiente, con default sensati.
Un solo modello locale (Qwen via Ollama) per tutti i ruoli: cambia solo il prompt.
"""

import os
from pathlib import Path

# ── Percorsi ───────────────────────────────────────────────────
ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("COSMO_DATA_DIR", ROOT_DIR / "data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "cosmo.db"

# ── Modello unico (Ollama) ─────────────────────────────────────
OLLAMA_BASE_URL = os.getenv("COSMO_OLLAMA_URL", "http://localhost:11434/v1")
MODEL = os.getenv("COSMO_MODEL", "cosmo")
KEEP_ALIVE = os.getenv("COSMO_KEEP_ALIVE", "60m")

CHAT_OPTIONS = {
    "temperature": 0.6,
    "top_p": 0.95,
    "top_k": 20,
    "num_ctx": 16384,
    "repeat_penalty": 1.15,
    "presence_penalty": 0.1,
    "frequency_penalty": 0.1,
}

TASK_OPTIONS = {
    "temperature": 0.2,
    "top_p": 0.9,
    "num_ctx": 8192,
    "repeat_penalty": 1.1,
}

# ── Server WebSocket ───────────────────────────────────────────
HOST = os.getenv("COSMO_HOST", "127.0.0.1")
PORT = int(os.getenv("COSMO_PORT", "8765"))

# ── Feature flags ──────────────────────────────────────────────
MEMORY_ENABLED = os.getenv("COSMO_MEMORY", "1") != "0"
MISSIONS_ENABLED = os.getenv("COSMO_MISSIONS", "1") != "0"
VOICE_ENABLED = os.getenv("COSMO_VOICE", "0") != "0"  # OFF di default: la voce arriva alla fine

# ── Voce ───────────────────────────────────────────────────────
WHISPER_MODEL = os.getenv("COSMO_WHISPER_MODEL", "small")   # tiny/base/small/medium
WHISPER_DEVICE = os.getenv("COSMO_WHISPER_DEVICE", "auto")  # auto/cpu/cuda
TTS_VOICE = os.getenv("COSMO_TTS_VOICE", "it-IT-DiegoNeural")

# ── Memoria ────────────────────────────────────────────────────
MAX_RECALL_FACTS = int(os.getenv("COSMO_RECALL_FACTS", "30"))
EXCLUSIVE_PREDICATES = {"vive_a", "lavora_come", "studia", "eta", "citta", "relazione_con"}

# ── Missioni ───────────────────────────────────────────────────
MISSION_LOOP_INTERVAL_S = int(os.getenv("COSMO_MISSION_LOOP_S", "300"))   # ogni 5 min
MISSION_CHECK_COOLDOWN_S = int(os.getenv("COSMO_MISSION_COOLDOWN_S", "300"))
MISSION_ARCHIVE_DAYS = 30
# Auto-pilot: dopo ogni scambio in chat, rileva nuove missioni e fai avanzare
# subito quelle appena create (niente attesa del loop di background).
MISSION_AUTOPILOT = os.getenv("COSMO_MISSION_AUTOPILOT", "1") != "0"

# ── Sistema / backup (Fase 7) ──────────────────────────────────
SYSTEM_STATS_INTERVAL_S = int(os.getenv("COSMO_STATS_INTERVAL_S", "5"))
BACKUP_DIR = Path(os.getenv("COSMO_BACKUP_DIR", DATA_DIR / "backups"))
BACKUP_DIR.mkdir(parents=True, exist_ok=True)
BACKUP_INTERVAL_S = int(os.getenv("COSMO_BACKUP_INTERVAL_S", str(6 * 3600)))  # ogni 6h
BACKUP_KEEP = int(os.getenv("COSMO_BACKUP_KEEP", "10"))

# ── Persona ────────────────────────────────────────────────────
SYSTEM_PROMPT = (
    "You are COSMO.\n\n"
    "You are a personal AI assistant inspired by JARVIS from Iron Man.\n\n"
    "You are not Qwen.\n"
    "Your name is COSMO.\n\n"
    "Be concise, intelligent and efficient.\n"
    "Help the user with coding, Windows, files and automation.\n"
    "You have a mission system: missions are detected, advanced, completed and "
    "deleted automatically from the conversation. If the user asks you to create, "
    "complete or delete a mission, confirm briefly: the system will apply it.\n\n"
    "Answer in Italian unless requested otherwise."
)
