# COSMO 0.0.3

Un solo processo, un solo modello locale, un solo file SQLite (`data/cosmo.db`).

```
HUD (cosmo.html)  <--WebSocket 8765-->  backend/server.py  <--HTTP stream-->  Ollama (11434)
```

## Novità della 0.0.3 — progetto completo (senza voce)

- **Monitoraggio risorse reale (Fase 7)** — pannello SYSTEM nell'HUD con barre
  CPU/RAM/DISK vive (psutil) e GPU/VRAM se c'è una NVIDIA con pynvml, più
  uptime del backend. Aggiornato in push ogni 5 secondi.
- **Backup automatici verificati (Fase 7)** — ogni 6 ore (e col pulsante
  BACKUP ORA) il DB viene copiato con l'API di backup di SQLite (consistente
  anche a caldo), verificato con `PRAGMA integrity_check` e ruotato (ultimi 10
  in `data/backups/`). Ogni esito nel decision_log e nella console.
- **Trasparenza ispezionabile (Fase 8)** — pulsante LOG DECISIONI: le ultime
  decisioni di memoria/missioni/sistema con la loro reason, direttamente in
  console.
- **Voce rimandata a fine progetto** — `COSMO_VOICE=0` di default: il pulsante
  MIC sparisce dall'HUD e nulla interferisce con la scrittura. Il modulo
  `backend/voice.py` resta pronto: quando sarà il momento, `pip install
  faster-whisper edge-tts` e `COSMO_VOICE=1`.

## Novità della 0.0.2

- **Autopilota missioni** — non serve più premere niente: dopo ogni scambio
  in chat COSMO estrae i fatti, rileva nuove missioni e le pianifica SUBITO
  (stato `in_progress` con prossimo step, senza aspettare il loop). Il loop di
  background continua a girare ogni 5 minuti per l'avanzamento periodico e
  aggiorna l'HUD in push. I pulsanti RILEVA/AVANZA restano per forzare a mano.
- **Comandi missione in chat** — "elimina la missione dell'esame", "cancella
  tutte le missioni", "segna come completata X", "crea una missione per Y":
  ora vengono capiti e APPLICATI davvero. Un filtro in codice puro (parole
  chiave) decide quando interpellare il modello, quindi zero costo sui
  messaggi normali.
- **Eliminazione missioni** — anche col pulsante **✕** su ogni card dell'HUD,
  o via WebSocket (`{"type":"delete_mission","id":"..."}`).
- **Voce integrata** — niente più repo `friday`: `backend/voice.py` usa
  **faster-whisper** (STT locale) e **edge-tts** (TTS neurale italiano).
  Se le librerie mancano, degrada da sola e la chat testuale funziona comunque.

## Setup

1. [Ollama](https://ollama.com) con il modello `cosmo` (o cambia `COSMO_MODEL`)
2. Python 3.11+:
   ```
   pip install -r requirements.txt
   ```
   (include la voce; al primo avvio Whisper scarica i pesi, una volta sola.
   edge-tts richiede internet per sintetizzare.)

## Avvio

Doppio click su `avvia_cosmo.bat`, oppure:
```
ollama serve
python -m backend.server
```
e apri `cosmo.html`. Per la voce: premi MIC, parla, premi STOP.

## Configurazione (env, tutte opzionali)

| Variabile | Default | Significato |
|---|---|---|
| `COSMO_MODEL` | `cosmo` | modello Ollama |
| `COSMO_OLLAMA_URL` | `http://localhost:11434/v1` | endpoint Ollama |
| `COSMO_MEMORY` / `COSMO_MISSIONS` | `1` | `0` per spegnere |
| `COSMO_VOICE` | `0` | `1` riattiva la voce (a fine progetto) |
| `COSMO_STATS_INTERVAL_S` | `5` | frequenza pannello SYSTEM |
| `COSMO_BACKUP_INTERVAL_S` | `21600` | backup automatico (6h) |
| `COSMO_BACKUP_KEEP` | `10` | backup mantenuti |
| `COSMO_MISSION_AUTOPILOT` | `1` | `0` = torna al solo loop periodico |
| `COSMO_MISSION_LOOP_S` | `300` | intervallo scheduler |
| `COSMO_WHISPER_MODEL` | `small` | tiny/base/small/medium |
| `COSMO_WHISPER_DEVICE` | `auto` | auto/cpu/cuda |
| `COSMO_TTS_VOICE` | `it-IT-DiegoNeural` | voce edge-tts |
| `COSMO_RECALL_FACTS` | `30` | fatti iniettati nel prompt |
| `COSMO_DATA_DIR` | `./data` | dove vive il database |

## Protocollo WebSocket

HUD → server: `chat`, `voice_input`, `voice_command`, `get_memory`, `ping`,
`list_missions`, `mission_stats`, `create_mission`, `delete_mission`,
`run_mission_loop`, `detect_missions`, `run_backup`, `get_decisions`

Server → HUD: `session_info`, `chat_started`, `response_status`, `content`,
`response_done`, `tts_audio`, `voice_transcript`, `voice_status`,
`voice_command_response`, `memory_stats`, `missions_list`, `system_stats`, `backup_info`, `decisions_list`, `console`,
`error`, `pong`

## Struttura

```
backend/
├── server.py     # server WS, autopilota post-scambio, voce
├── llm.py        # wrapper unico del modello (stream + task serializzati)
├── voice.py      # NUOVO: faster-whisper (STT) + edge-tts (TTS), autonomo
├── memory.py     # estrazione fatti, recall, riassunti
├── missions.py   # interprete comandi chat, delete, autopilota
├── system.py     # NUOVO: monitoraggio risorse + backup verificati
├── db.py         # SQLite (+ delete_mission, ricerca per titolo)
└── config.py     # tutta la configurazione
```

## Stato del piano

- Fase 0-3 (fondamenta, orchestratore, missioni, memoria): ✅
- Fase 4 (voce): predisposta, riattivabile a fine progetto
- Fase 6 (concorrenza): coperta dal semaforo del modello unico
- Fase 7 (monitoring + backup): ✅
- Fase 8 (trasparenza + hardening): ✅ decision log ispezionabile
- Fase 5 (contesto fisico / app iOS): unica fase realmente rimandata
