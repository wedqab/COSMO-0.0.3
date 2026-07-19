"""
COSMO 0.0.3 — Sistema: monitoraggio risorse + backup (Fase 7)
=============================================================
- `stats()`        → CPU, RAM, disco reali (psutil) + GPU/VRAM se disponibile
                     (pynvml, opzionale) + uptime del processo
- `run_backup()`   → copia consistente del DB (API di backup SQLite, sicura
                     anche a caldo), verifica integrità (PRAGMA integrity_check),
                     rotazione (tiene gli ultimi N)
- `backup_loop()`  → backup automatico periodico in background

Tutto degrada con grazia: senza psutil i pannelli mostrano 0, senza GPU
il campo resta null, un backup fallito viene loggato ma non ferma nulla.
"""

from __future__ import annotations

import logging
import sqlite3
import time
from datetime import datetime
from pathlib import Path

from backend import config, db

log = logging.getLogger("cosmo.system")

_started = time.time()

try:
    import psutil  # type: ignore
    _psutil_ok = True
except ImportError:
    _psutil_ok = False
    log.info("psutil non installato — monitoraggio risorse disattivo")

_gpu_ok = False
try:
    import pynvml  # type: ignore
    pynvml.nvmlInit()
    _gpu_ok = True
except Exception:
    pass  # niente GPU NVIDIA o pynvml assente: campo gpu=null


def stats() -> dict:
    """Snapshot risorse per il pannello SYSTEM dell'HUD."""
    out = {"cpu": 0.0, "ram": 0.0, "ram_used_gb": 0.0, "ram_total_gb": 0.0,
           "disk": 0.0, "gpu": None, "vram": None,
           "uptime_s": int(time.time() - _started)}
    if _psutil_ok:
        try:
            out["cpu"] = psutil.cpu_percent(interval=None)
            vm = psutil.virtual_memory()
            out["ram"] = vm.percent
            out["ram_used_gb"] = round(vm.used / 2**30, 1)
            out["ram_total_gb"] = round(vm.total / 2**30, 1)
            out["disk"] = psutil.disk_usage(str(config.ROOT_DIR)).percent
        except Exception as exc:
            log.debug("psutil stats fallite: %s", exc)
    if _gpu_ok:
        try:
            h = pynvml.nvmlDeviceGetHandleByIndex(0)
            out["gpu"] = pynvml.nvmlDeviceGetUtilizationRates(h).gpu
            mem = pynvml.nvmlDeviceGetMemoryInfo(h)
            out["vram"] = round(mem.used / mem.total * 100, 1)
        except Exception:
            pass
    return out


def _verify(path: Path) -> bool:
    """PRAGMA integrity_check sul file di backup."""
    try:
        cx = sqlite3.connect(str(path))
        ok = cx.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        cx.close()
        return ok
    except Exception:
        return False


def run_backup() -> dict:
    """Backup consistente + verifica + rotazione. Ritorna l'esito."""
    ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    dest = config.BACKUP_DIR / f"cosmo_{ts}.db"
    try:
        src = sqlite3.connect(str(config.DB_PATH))
        dst = sqlite3.connect(str(dest))
        with dst:
            src.backup(dst)  # API ufficiale: consistente anche con il server attivo
        src.close(); dst.close()
        if not _verify(dest):
            dest.unlink(missing_ok=True)
            db.log_decision("system", "BACKUP_FAIL", "verifica integrità fallita")
            return {"ok": False, "reason": "verifica integrità fallita"}
        # rotazione
        backups = sorted(config.BACKUP_DIR.glob("cosmo_*.db"))
        while len(backups) > config.BACKUP_KEEP:
            backups.pop(0).unlink(missing_ok=True)
        db.log_decision("system", "BACKUP", f"backup verificato: {dest.name}")
        return {"ok": True, "file": dest.name, "count": len(backups),
                "size_kb": round(dest.stat().st_size / 1024, 1)}
    except Exception as exc:
        db.log_decision("system", "BACKUP_FAIL", str(exc))
        return {"ok": False, "reason": str(exc)}


def backup_info() -> dict:
    """Stato backup per l'HUD: quanti, ultimo quando."""
    try:
        backups = sorted(config.BACKUP_DIR.glob("cosmo_*.db"))
        last = backups[-1].name if backups else None
        return {"count": len(backups), "last": last}
    except Exception:
        return {"count": 0, "last": None}
