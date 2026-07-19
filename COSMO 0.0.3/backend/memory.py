"""
COSMO 0.0.2 — Memoria persistente
=================================
- `extract_facts()`    → estrae fatti stabili dopo ogni scambio (background)
- `build_recall()`     → fatti noti + ultimo riassunto nel system prompt
- `summarize_session()`→ riassume alla disconnessione
"""

from __future__ import annotations

import logging
from typing import Callable, Optional

from backend import config, db, llm

log = logging.getLogger("cosmo.memory")

EXTRACTION_PROMPT = """Sei il modulo memoria di COSMO.
Dal seguente scambio di conversazione estrai SOLO fatti stabili e riutilizzabili
sull'utente o sul suo mondo (nome, studi, lavoro, città, progetti, preferenze,
scadenze, persone). Ignora chiacchiere, opinioni momentanee, richieste tecniche.

Rispondi SOLO con JSON valido, nessun testo intorno:
{"facts": [{"subject": "...", "predicate": "...", "object": "..."}]}

Regole:
- predicate in snake_case italiano (es. "vive_a", "studia", "lavora_come",
  "preferisce", "ha_progetto", "ha_scadenza", "conosce")
- massimo 5 fatti per scambio
- se non ci sono fatti stabili: {"facts": []}"""

SUMMARY_PROMPT = """Sei il modulo memoria di COSMO.
Riassumi la conversazione in massimo 5 frasi, in italiano, concentrandoti su:
cosa voleva l'utente, cosa è stato fatto/deciso, cosa resta in sospeso.
Rispondi solo con il riassunto, nessun preambolo."""


async def extract_facts(session_id: str, user_text: str, assistant_text: str,
                        notify: Optional[Callable] = None) -> int:
    if not config.MEMORY_ENABLED:
        return 0
    if notify:
        await notify("memory", "estrazione fatti in corso...")

    exchange = f"UTENTE: {user_text}\n\nCOSMO: {assistant_text[:2000]}"
    data = await llm.complete_json(EXTRACTION_PROMPT, exchange)

    saved = 0
    if data and isinstance(data.get("facts"), list):
        for f in data["facts"][:5]:
            try:
                if db.upsert_fact(str(f.get("subject", "")), str(f.get("predicate", "")),
                                  str(f.get("object", "")), source_session=session_id):
                    saved += 1
            except Exception as exc:
                log.warning("upsert_fact fallito: %s", exc)

    action = "UPDATE" if saved else "NONE"
    db.log_decision("memory", action, f"{saved} fatti salvati", session_id=session_id)
    if notify:
        await notify("memory", f"{saved} fatti salvati" if saved else "nessun fatto nuovo")
    return saved


def build_recall() -> str:
    if not config.MEMORY_ENABLED:
        return ""
    parts = []
    try:
        facts = db.recent_facts(config.MAX_RECALL_FACTS)
        if facts:
            lines = [f"- {f['subject']} {f['predicate'].replace('_', ' ')} {f['object']}"
                     for f in facts]
            parts.append("Fatti noti sull'utente (dalla memoria persistente):\n" + "\n".join(lines))
        summary = db.last_summary()
        if summary:
            parts.append(f"Riassunto dell'ultima sessione:\n{summary}")
    except Exception as exc:
        log.warning("build_recall fallito: %s", exc)
        return ""
    if not parts:
        return ""
    return "\n\n" + "\n\n".join(parts)


async def summarize_session(session_id: str, history: list[dict]) -> None:
    if not config.MEMORY_ENABLED:
        return
    turns = [m for m in history if m["role"] in ("user", "assistant")]
    if len(turns) < 2:
        return
    convo = "\n".join(f"{m['role'].upper()}: {m['content'][:500]}" for m in turns[-20:])
    try:
        summary = await llm.complete(SUMMARY_PROMPT, convo)
        if summary:
            db.add_summary(session_id, summary)
            db.log_decision("memory", "SUMMARY", "riassunto sessione salvato",
                            session_id=session_id)
    except Exception as exc:
        log.warning("summarize_session fallito: %s", exc)


def memory_stats() -> dict:
    try:
        return {
            "facts": db.fact_count(),
            "edges": db.edge_count(),
            "summaries": db.summary_count(),
        }
    except Exception:
        return {"facts": 0, "edges": 0, "summaries": 0}
