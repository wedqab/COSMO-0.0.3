"""
COSMO 0.0.2 — Sistema Missioni (autopilota + comandi in chat)
=============================================================
Ciclo di vita: open → in_progress → waiting → done / expired → archived
(oppure eliminazione definitiva su richiesta dell'utente)

Novità 0.0.2:
- `interpret_user_command()` → capisce dai messaggi in chat comandi come
  "elimina la missione X", "segna come completata Y", "crea una missione per Z"
  e li APPLICA davvero. Gate in codice puro (parole chiave) prima di
  scomodare il modello: zero costo sul 95% dei messaggi.
- `autopilot_after_exchange()` → dopo ogni scambio: applica i comandi,
  rileva nuove missioni e fa avanzare SUBITO quelle appena create.
  Niente più attesa del loop di background.
- `delete_mission()` → eliminazione vera, via chat, via HUD (pulsante ✕) o
  via WebSocket.

Ogni azione è registrata nel decision_log con reason (trasparenza).
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime
from typing import Callable, Optional

from backend import config, db, llm

log = logging.getLogger("cosmo.missions")

ACTIVE_STATUSES = ("open", "in_progress", "waiting")

# Gate in codice puro: il modello viene interpellato per interpretare un comando
# solo se il messaggio parla di missioni/compiti E contiene un verbo d'azione.
_CMD_TOPIC_RE = re.compile(r"\bmission[ei]\b|\bobiettiv[oi]\b", re.IGNORECASE)
_CMD_VERB_RE = re.compile(
    r"\belimin\w+|\bcancell\w+|\brimuov\w+|\btogli\w*|\bcomplet\w+|\bchiud\w+|"
    r"\bsegna\w*|\bcrea\w*|\baggiungi\w*|\bnuova\b|\bfatt[ao]\b|\bfinit[ao]\b",
    re.IGNORECASE)

DETECTION_PROMPT = """Sei il modulo rilevamento missioni di COSMO.
Dai fatti recenti sull'utente, identifica al massimo 2 possibili missioni:
compiti concreti con un obiettivo chiaro che COSMO può aiutare a portare avanti
(es. preparare materiale per una scadenza, seguire un progetto menzionato).

Rispondi SOLO con JSON valido:
{"missions": [{"title": "...", "reason": "perché serve", "deadline": "YYYY-MM-DDTHH:MM:SS oppure null"}]}

Regole:
- solo missioni con valore reale; se non ce ne sono: {"missions": []}
- title breve e azionabile
- non inventare scadenze: deadline null se non nota
- NON proporre missioni identiche o molto simili a quelle già attive elencate"""

PLANNING_PROMPT = """Sei l'agente pianificazione di COSMO.
Analizza la missione e decidi il prossimo step.

Regole:
- Se appena creata, scomponila in step concreti (max 5)
- Se ci sono progressi, aggiorna gli step completati
- Completata → status "done" | Scaduta/irrilevante → "expired"
- Nulla di nuovo da fare ora → "waiting"

Rispondi SOLO con JSON valido:
{"status": "open|in_progress|waiting|done|expired",
 "reason": "spiegazione della decisione",
 "next_step": "prossimo step o null",
 "payload_updates": {"steps": [], "completed_steps": [], "context": ""}}"""

COMMAND_PROMPT = """Sei l'interprete comandi missioni di COSMO.
L'utente ha scritto un messaggio che sembra riguardare le missioni.
Dato il messaggio e l'elenco delle missioni esistenti (con id), decidi quali
comandi applicare.

Rispondi SOLO con JSON valido:
{"commands": [
  {"action": "delete", "mission_id": "id dalla lista"},
  {"action": "complete", "mission_id": "id dalla lista"},
  {"action": "create", "title": "...", "reason": "...", "deadline": "YYYY-MM-DDTHH:MM:SS oppure null"}
]}

Regole:
- "elimina/cancella/rimuovi/togli" → action delete
- "ho finito/completata/segna come fatta/chiudi" → action complete
- "crea/aggiungi una missione per..." → action create
- se l'utente dice "tutte le missioni", genera un comando per OGNI missione elencata
- usa SOLO mission_id presenti nella lista; se il riferimento è ambiguo o non
  trovi la missione, non generare il comando
- se non c'è nessun comando reale (l'utente ne parla soltanto): {"commands": []}"""


def looks_like_command(user_text: str) -> bool:
    """Gate rapido in codice puro: vale la pena interpellare il modello?"""
    return bool(_CMD_TOPIC_RE.search(user_text) and _CMD_VERB_RE.search(user_text))


async def create_mission(title: str, reason: str = "", deadline: Optional[str] = None,
                         initial_steps: Optional[list[str]] = None,
                         source: str = "user_request") -> Optional[str]:
    if db.mission_exists_with_title(title):
        return None
    mid = db.create_mission(title, reason, deadline, initial_steps, source)
    db.log_decision("missions", "CREATE", reason, mission_id=mid)
    return mid


async def delete_mission(mission_id: str, reason: str = "richiesta utente",
                         notify: Optional[Callable] = None) -> bool:
    mission = db.get_mission(mission_id)
    if not mission:
        return False
    ok = db.delete_mission(mission_id)
    if ok:
        db.log_decision("missions", "DELETE", reason, mission_id=mission_id)
        if notify:
            await notify("missions", f"missione eliminata: {mission['title']}")
    return ok


async def interpret_user_command(user_text: str,
                                 notify: Optional[Callable] = None) -> int:
    """Interpreta ed esegue comandi missione espressi in chat.
    Ritorna quanti comandi sono stati applicati."""
    if not config.MISSIONS_ENABLED or not looks_like_command(user_text):
        return 0
    existing = db.list_missions()
    if_list = "\n".join(f"- id={m['id']} | {m['title']} | stato={m['status']}"
                        for m in existing) or "(nessuna missione)"
    data = await llm.complete_json(
        COMMAND_PROMPT, f"Messaggio utente:\n{user_text}\n\nMissioni esistenti:\n{if_list}")
    if not data or not isinstance(data.get("commands"), list):
        return 0

    applied = 0
    valid_ids = {m["id"] for m in existing}
    for cmd in data["commands"][:20]:
        action = str(cmd.get("action") or "").lower()
        if action == "delete":
            mid = str(cmd.get("mission_id") or "")
            if mid in valid_ids and await delete_mission(mid, "comando in chat", notify):
                applied += 1
        elif action == "complete":
            mid = str(cmd.get("mission_id") or "")
            if mid in valid_ids:
                db.update_mission(mid, status="done", reason="completata dall'utente in chat",
                                  touch_check=True)
                db.log_decision("missions", "COMPLETE", "comando in chat", mission_id=mid)
                if notify:
                    m = db.get_mission(mid)
                    await notify("missions", f"missione completata: {m['title'] if m else mid}")
                applied += 1
        elif action == "create":
            title = str(cmd.get("title") or "").strip()
            if title:
                mid = await create_mission(title, str(cmd.get("reason") or "comando in chat"),
                                           cmd.get("deadline"), source="user_request")
                if mid:
                    if notify:
                        await notify("missions", f"missione creata: {title}")
                    # pianificala subito
                    await advance_mission(mid)
                    applied += 1
    return applied


async def detect_missions_from_facts(notify: Optional[Callable] = None,
                                     auto_advance: bool = True) -> list[str]:
    """Analizza i fatti recenti e crea missioni; se auto_advance, le pianifica subito."""
    if not config.MISSIONS_ENABLED:
        return []
    facts = db.recent_facts(20)
    if not facts:
        return []
    facts_text = "\n".join(f"- {f['subject']} {f['predicate']} {f['object']}" for f in facts)
    active = [m["title"] for m in db.list_missions() if m["status"] in ACTIVE_STATUSES]
    active_text = "\n".join(f"- {t}" for t in active) or "(nessuna)"
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    data = await llm.complete_json(
        DETECTION_PROMPT,
        f"Data odierna: {now}\n\nMissioni già attive:\n{active_text}\n\nFatti:\n{facts_text}")

    created = []
    if data and isinstance(data.get("missions"), list):
        for m in data["missions"][:2]:
            title = str(m.get("title") or "").strip()
            if not title or db.mission_exists_with_title(title):
                continue
            mid = db.create_mission(title, str(m.get("reason") or ""),
                                    m.get("deadline"), source="auto_detection")
            db.log_decision("missions", "CREATE", str(m.get("reason") or ""), mission_id=mid)
            created.append(mid)
            if notify:
                await notify("missions", f"nuova missione: {title}")
    if auto_advance:
        for mid in created:
            await advance_mission(mid)
    return created


async def advance_mission(mission_id: str) -> dict:
    """Fa avanzare una missione tramite l'agente pianificazione."""
    mission = db.get_mission(mission_id)
    if not mission:
        return {"status": "error", "reason": "missione inesistente"}

    # Deadline superata? Scade senza consultare il modello (codice puro).
    if mission.get("deadline"):
        try:
            if datetime.fromisoformat(mission["deadline"]) < datetime.now():
                db.update_mission(mission_id, status="expired",
                                  reason="deadline superata", touch_check=True)
                db.log_decision("missions", "EXPIRE", "deadline superata", mission_id=mission_id)
                return {"status": "expired", "reason": "deadline superata"}
        except ValueError:
            pass

    ctx = (f"Missione: {mission['title']}\nStato: {mission['status']}\n"
           f"Deadline: {mission.get('deadline') or 'nessuna'}\n"
           f"Payload: {mission['payload']}\n"
           f"Data odierna: {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    data = await llm.complete_json(PLANNING_PROMPT, ctx)
    if not data:
        db.update_mission(mission_id, touch_check=True)
        return {"status": mission["status"], "reason": "pianificazione non disponibile"}

    new_status = data.get("status") if data.get("status") in (
        "open", "in_progress", "waiting", "done", "expired") else mission["status"]
    reason = str(data.get("reason") or "")
    payload = mission["payload"]
    updates = data.get("payload_updates")
    if isinstance(updates, dict):
        payload.update({k: v for k, v in updates.items() if v})
    if data.get("next_step"):
        payload["next_step"] = data["next_step"]

    db.update_mission(mission_id, status=new_status, reason=reason,
                      payload=payload, touch_check=True)
    db.log_decision("missions", f"ADVANCE→{new_status}", reason, mission_id=mission_id)
    return {"status": new_status, "reason": reason}


async def autopilot_after_exchange(user_text: str, facts_saved: int,
                                   notify: Optional[Callable] = None) -> bool:
    """Autopilota post-scambio: comandi in chat + rilevamento + avanzamento immediato.
    Ritorna True se qualcosa è cambiato (l'HUD va aggiornato)."""
    if not (config.MISSIONS_ENABLED and config.MISSION_AUTOPILOT):
        return False
    changed = False
    try:
        if await interpret_user_command(user_text, notify):
            changed = True
    except Exception as exc:
        log.warning("interpretazione comando fallita: %s", exc)
    try:
        if facts_saved and await detect_missions_from_facts(notify, auto_advance=True):
            changed = True
    except Exception as exc:
        log.warning("rilevamento missioni fallito: %s", exc)
    return changed


async def run_mission_loop(notify: Optional[Callable] = None) -> dict:
    """Un giro dello scheduler: controlla le missioni attive rispettando il cooldown."""
    if not config.MISSIONS_ENABLED:
        return {"checked": 0}
    checked, completed = 0, 0
    now = datetime.utcnow()
    for m in db.list_missions():
        if m["status"] not in ACTIVE_STATUSES:
            continue
        last = m.get("last_checked_at")
        if last:
            try:
                elapsed = (now - datetime.fromisoformat(last)).total_seconds()
                if elapsed < config.MISSION_CHECK_COOLDOWN_S:
                    continue
            except ValueError:
                pass
        result = await advance_mission(m["id"])
        checked += 1
        if result.get("status") == "done":
            completed += 1
            if notify:
                await notify("missions", f"missione completata: {m['title']}")
    archived = db.archive_old_missions()
    return {"checked": checked, "completed": completed, "archived": archived}


async def mission_scheduler(notify: Optional[Callable] = None,
                            on_change: Optional[Callable] = None) -> None:
    """Loop di background eterno. Avviato dal server."""
    log.info("scheduler missioni attivo (ogni %ss)", config.MISSION_LOOP_INTERVAL_S)
    while True:
        await asyncio.sleep(config.MISSION_LOOP_INTERVAL_S)
        try:
            result = await run_mission_loop(notify)
            if result.get("checked"):
                log.info("mission loop: %s", result)
                if on_change:
                    await on_change()
        except Exception as exc:
            log.warning("mission loop fallito: %s", exc)
