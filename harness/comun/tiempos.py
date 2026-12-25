"""Los tiempos límite del harness: todos salen de config.json y aquí está la lista completa, con su valor por omisión.

Cada clave es «sección.nombre» de config.json. Un valor que no sirve (texto, negativo) no detiene a nadie: rige el de
por omisión y «flujo.cmd revisar» lo marca. Los cambios rigen sin cerrar nada, también para lo que ya está corriendo.
"""
import fnmatch
import math

from harness.comun import configuracion, ui

# clave: (por omisión, unidad, ¿0 = sin límite?, para qué)
TIEMPOS = {
    "supervisor.max_min_tarea": (60, "min", True, "un intento completo de un ejecutor"),
    "supervisor.espera_cuota_min": (60, "min", False, "ejecutor sin cuota, si la CLI no dijo hasta cuándo"),
    "limites.max_min_comando": (10, "min", True, "un comando de shell del ejecutor, también si la CLI lo pasó a segundo plano"),
    "limites.max_min_respuesta_api": (10, "min", True, "el silencio de una API antes de darla por caída"),
    "mecanico.max_min_paso": (0, "min", True, "un paso del mecánico"),
    "verificacion.max_min_paso": (0, "min", True, "un paso de la verificación (compilar, pruebas, interfaz)"),
    "verificacion.max_min_espera": (30, "min", True, "la espera del turno (candado y «ocupado»)"),
    "verificacion.sin_tocar_s": (210, "s", False, "PC sin uso antes de una prueba que escribe con el teclado"),
    "publicar.max_s_git": (180, "s", False, "una orden de git al publicar"),
    "coordinacion.max_s_git": (120, "s", False, "una orden de git con los satélites"),
    "coordinacion.intervalo_s": (120, "s", False, "cada cuánto se revisa GitHub"),
    # Sin valor propio, el doble de supervisor.max_min_tarea (ver plazo_satelite).
    "coordinacion.max_min_respuesta": (None, "min", True, "la respuesta de un satélite"),
}


def _crudo(cfg, clave):
    seccion, nombre = clave.split(".")
    sec = cfg.get(seccion)
    return sec.get(nombre) if isinstance(sec, dict) else None


def valido(clave, valor):
    if isinstance(valor, bool) or not isinstance(valor, (int, float)) or not math.isfinite(valor):
        return False
    return valor > 0 or (valor == 0 and TIEMPOS[clave][2])


def _propio(cfg, clave, nombre):
    """Lo que ese ejecutor dice en su archivo para esa clave, o None."""
    campo = next((k for k, v in configuracion.LIMITES_PROPIOS.items() if v == clave), None)
    e = next((x for x in (cfg.get("supervisor") or {}).get("ejecutores") or [] if nombre and x.get("nombre") == nombre), {})
    return (e.get("conf") or {}).get(campo)


def tiempo(cfg, clave, nombre=""):
    """El valor que rige, en la unidad de la clave; con `nombre`, primero el propio de ese ejecutor. 0 = sin límite (solo
    en las que lo admiten)."""
    valor = _propio(cfg, clave, nombre)
    if valido(clave, valor):
        return valor
    valor = _crudo(cfg, clave)
    return valor if valido(clave, valor) else TIEMPOS[clave][0]


def vivo(clave, anterior, nombre=""):
    """El valor que dice la configuración ahora mismo, para lo que ya está corriendo. Si algún archivo no se puede leer
    (se está guardando), sigue el anterior: un guardado a medias no debe cortar nada."""
    cfg = configuracion.cargar(ui.DATOS)
    return anterior if cfg["_errores"] else tiempo(cfg, clave, nombre)


# ----------------------------------------------------------------------------------------------- por comando
# «limites.max_min_comando_patron»: {"*correr_pruebas*": 10, "*godot*": 2}. Un guion suelto que no cierra no merece la misma
# espera que la batería completa. Rige el primero que coincide; si ninguno, max_min_comando. Un ejecutor puede tener los suyos
# en su archivo, y van antes que los generales.
PATRONES = "max_min_comando_patron"


def _patron_valido(p, v):
    return bool(str(p).strip()) and valido("limites.max_min_comando", v)


def _patrones(cfg, nombre):
    e = next((x for x in (cfg.get("supervisor") or {}).get("ejecutores") or [] if nombre and x.get("nombre") == nombre), {})
    out = []
    for d in ((e.get("conf") or {}).get(PATRONES), (cfg.get("limites") or {}).get(PATRONES)):
        out += [(p, v) for p, v in d.items() if _patron_valido(p, v)] if isinstance(d, dict) else []
    return out


def limite_comando(cfg, nombre, comando):
    """Minutos que puede durar ese comando de ese ejecutor; 0 = sin límite."""
    texto = " ".join(str(comando).split()).lower()
    if "mec" in texto:
        from harness.mecanico import mec  # cada paso tiene su límite y lo corta mec: aquí vale la suma
        if mec.es_llamada(comando):
            entero = mec.tope(cfg, nombre, comando)
            if entero is not None:
                return entero
    for p, v in _patrones(cfg, nombre):
        if fnmatch.fnmatchcase(texto, " ".join(p.split()).lower().replace("[", "[[]")):
            return v
    return tiempo(cfg, "limites.max_min_comando", nombre)


def plazo_satelite(cfg):
    """Minutos que se espera la respuesta de un satélite; 0 = sin límite."""
    propio = tiempo(cfg, "coordinacion.max_min_respuesta")
    return tiempo(cfg, "supervisor.max_min_tarea") * 2 if propio is None else propio


def malos(cfg):
    """[(clave, valor)] de los que están escritos en config.json y no sirven."""
    out = [(k, _crudo(cfg, k)) for k in TIEMPOS if _crudo(cfg, k) is not None and not valido(k, _crudo(cfg, k))]
    for e in (cfg.get("supervisor") or {}).get("ejecutores") or []:
        out += [(f"{e['nombre']}: {campo}", (e.get("conf") or {})[campo]) for campo, k in configuracion.LIMITES_PROPIOS.items()
                if campo in (e.get("conf") or {}) and not valido(k, e["conf"][campo])]
    for donde, d in [("limites", (cfg.get("limites") or {}).get(PATRONES))] + [
            (e["nombre"], (e.get("conf") or {}).get(PATRONES)) for e in (cfg.get("supervisor") or {}).get("ejecutores") or []]:
        if d is not None and not isinstance(d, dict):
            out.append((f"{donde}.{PATRONES}", d))
        out += [(f"{donde}.{PATRONES} «{p}»", v) for p, v in (d.items() if isinstance(d, dict) else ())
                if not _patron_valido(p, v)]
    return out


def lista(cfg):
    """Un renglón por tiempo, con el valor que rige."""
    out = []
    for clave, (_, unidad, _, para) in TIEMPOS.items():
        v = plazo_satelite(cfg) if clave == "coordinacion.max_min_respuesta" else tiempo(cfg, clave)
        out.append(f"{clave} = {f'{v:g} {unidad}' if v else 'sin límite'} · {para}")
        for e in (cfg.get("supervisor") or {}).get("ejecutores") or []:
            p = _propio(cfg, clave, e["nombre"])
            if valido(clave, p):
                out.append(f"  {e['nombre']}: {f'{p:g} {unidad}' if p else 'sin límite'}")
        if clave == "limites.max_min_comando":
            out += [f"  si coincide con «{p}»: {f'{v:g} min' if v else 'sin límite'}" for p, v in _patrones(cfg, "")]
    return out
