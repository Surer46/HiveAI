"""Memoria libre de la PC: no lanzar nada más cuando casi no queda, y reconocer un fallo que fue por eso.

Sin memoria virtual, un motor o un navegador falla al azar y parece culpa de la tarea (2026-12-15: Godot no pudo reservar
memoria con 280 MB libres de 21 GB). «supervisor.min_memoria_mb» es el mínimo para lanzar un ejecutor o una verificación
(1024 por omisión; 0 = no mirarla).
"""
import ctypes
import os
import re

MINIMO_MB = 1024
VECES = 2  # cuántas veces se repite una tarea por esto sin contarlo como fallo: si sigue igual, quizá sí es de la tarea
CODIGOS = {0xC0000017, 0xC000012D, 0xC000009A}  # sin memoria, límite de confirmación, recursos insuficientes
RE_FALTA = re.compile(r'Parameter "mem" is null|\bMemoryError\b|\bbad_alloc\b|\bout of memory\b|OutOfMemory|'
                      r"cannot allocate memory|insufficient memory|paging file is too small|archivo de paginaci[oó]n", re.I)


def libre_mb():
    """Memoria virtual que todavía se puede reservar, en MB. None si no se puede saber."""
    falsa = os.environ.get("FLUJO_MEMORIA_LIBRE_MB")  # para las pruebas: un número o un archivo que lo tiene
    if falsa:
        try:
            if os.path.exists(falsa):
                with open(falsa, encoding="utf-8") as f:
                    falsa = f.read()
            return int(falsa)
        except (OSError, ValueError):
            return None
    if os.name != "nt":
        return None

    class Estado(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong)] + [
            (n, ctypes.c_ulonglong) for n in ("totalFisica", "libreFisica", "totalPagina", "librePagina", "totalVirtual",
                                              "libreVirtual", "libreExtendida")]
    e = Estado(dwLength=ctypes.sizeof(Estado))
    try:
        return int(e.librePagina // 2**20) if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(e)) else None
    except (AttributeError, OSError):
        return None


def minimo(cfg):
    v = (cfg.get("supervisor") or {}).get("min_memoria_mb")
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else MINIMO_MB


def falta(cfg, para_pruebas=False):
    """Por qué no conviene lanzar nada ahora, o "". Las pruebas pueden pedir más («verificacion.min_memoria_mb»)."""
    m = minimo(cfg)
    suyo = (cfg.get("verificacion") or {}).get("min_memoria_mb") if para_pruebas else 0
    if isinstance(suyo, int) and not isinstance(suyo, bool) and suyo > m:
        libre = libre_mb()
        return "" if libre is None or libre >= suyo else (
            f"queda poca memoria virtual para las pruebas ({libre} MB libres; hacen falta {suyo}, verificacion.min_memoria_mb)")
    libre = libre_mb() if m else None
    if libre is None or libre >= m:
        return ""
    return f"queda poca memoria virtual ({libre} MB libres; hacen falta {m}, supervisor.min_memoria_mb)"


def fue_por_memoria(codigo, texto):
    """¿Ese proceso falló porque la PC se quedó sin memoria?"""
    return bool(codigo) and ((codigo & 0xFFFFFFFF) in CODIGOS or bool(RE_FALTA.search(texto or "")))
