"""Las tareas tal como las escribe el orquestador y la entrega tal como la deja el ejecutor.

- Leer una tarea en Markdown (entrada/*.md): título, Ejecutor, Modelo, Archivos, Depende de, Ronda, Tipo, Receta...
- Encolarla: recetas, comandos del mecánico revisados contra la lista de prohibidos, Contexto como tarea previa.
- Los ejecutores del proyecto y sus nombres (con alias y satélites).
- La entrega: las líneas DECISIÓN, DUDA, PENDIENTE y LECCIÓN de la respuesta del ejecutor.
"""
import json
import os
import re
import time


INSTRUCCION_ENTREGA = ("Al terminar, escribe al final de tu respuesta exactamente tres renglones, uno cada uno:\n"
                       "DECISIÓN: <la decisión principal que tomaste>\nDUDA: <lo que no pudiste resolver, o «ninguna»>\n"
                       "PENDIENTE: <lo que queda por hacer, o «nada»>\n"
                       "No hagas commit ni cambies de rama: el harness integra y verifica.\n"
                       "Si hay muchas imágenes o archivos parecidos: cuéntalos, revisa una muestra de 5 como máximo y "
                       "amplía solo si lo justificas en DUDA.")


RE_ENTREGA = re.compile(r"^\s*(DECISI[OÓ]N|DUDA|PENDIENTE|LECCI[OÓ]N)\s*:\s*(.+)$", re.M | re.I)


NADA = {"ninguna", "ninguno", "nada", "-", "—", "no", "n/a"}


MAX_TRASPASO = 700  # recorte por omisión de recortar_texto


MAX_ENTREGA = 1500  # caracteres de cada renglón de la entrega (una DUDA cortada no se puede contestar)


CLAVES_MD = {"ejecutor": "ejecutor", "modelo": "modelo", "esfuerzo": "esfuerzo", "archivos": "archivos",
             "prioridad": "prioridad", "intentos": "max_intentos", "titulo": "titulo", "título": "titulo",
             "tipo": "tipo", "depende de": "depende", "depende": "depende", "contexto": "contexto",
             "receta": "receta", "mec": "receta", "verificar": "verificar", "ronda": "ronda", "aunque falle": "aunque_falle"}


BLOQUE_COMANDOS = r"```(?:bash|sh|shell|powershell|ps1|cmd|bat)\s*\n(.*?)\n```"


def leer_tarea_md(texto):
    """Tarea escrita por el orquestador: título (# ...), datos (- Clave: valor) y el prompt en un bloque ```text.
    Una tarea de «- Tipo: comando» la corre el mecánico (sin IA): sus pasos van en un bloque ```bash (uno por
    renglón) o salen de una «- Receta:» de config.json."""
    m = re.search(r"```text\s*\n(.*?)\n```", texto, re.S)
    c = re.search(BLOQUE_COMANDOS, texto, re.S)
    marca = min((x.start() for x in (m, c) if x), default=len(texto))
    cab = texto[:marca]
    t = {"descripcion": m.group(1).strip() if m else "", "archivos": [], "prioridad": 0, "tipo": "ia"}
    if c:
        t["pasos"] = [x.strip() for x in c.group(1).splitlines() if x.strip() and not x.strip().startswith("#")]
    tit = re.search(r"^#\s+(.+)$", cab, re.M)
    if tit:
        t["titulo"] = tit.group(1).strip()
    for k, v in re.findall(r"^\s*[-*]\s*([^:\n]+?)\s*:\s*(.*)$", cab, re.M):
        clave = CLAVES_MD.get(k.strip().lower())
        if not clave or not v.strip():
            continue
        if clave in ("archivos", "depende"):
            t[clave] = [x.strip() for x in re.split(r"[,\s]+", v) if x.strip()]
        elif clave in ("prioridad", "max_intentos"):
            t[clave] = int(v.strip())
        elif clave == "contexto":
            t[clave] = [x.strip() for x in v.split(";") if x.strip()]
        elif clave == "aunque_falle":
            t[clave] = v.strip().lower() in ("si", "sí", "true", "1")
        elif clave == "verificar":
            t[clave] = v.strip().lower() not in ("no", "false", "0")
        elif clave == "tipo":
            t[clave] = "comando" if v.strip().lower() in ("comando", "mecanico", "mecánico") else "ia"
        else:
            t[clave] = v.strip()
    if not t.get("titulo"):
        raise ValueError("falta el título (# ...)")
    if t.get("receta") and not m and not re.search(r"^\s*[-*]\s*Tipo\s*:", cab, re.M | re.I):
        t["tipo"] = "comando"  # solo dice qué mec o receta correr: no hace falta repetirlo
    if t["tipo"] == "comando":
        if not t.get("pasos") and not t.get("receta"):
            raise ValueError("una tarea de comando necesita un bloque ```bash con los pasos, una «- Mec:» o una «- Receta:»")
    elif not t["descripcion"]:
        raise ValueError("falta el bloque ```text con el prompt")
    return t


# ----------------------------------------------------------------------------------------------- mecánico
# Una red mínima, no un aislamiento: los comandos solo salen del orquestador o de config.json y corren en el worktree,
# pero con los permisos del usuario. Para cerrarlo de verdad, «mecanico.permitidos» (todo lo demás se niega).
PROHIBIDOS_MECANICO = ("*git push*", "*git reset --hard*", "*git clean -*", "*git checkout -- *", "*git branch -d*",
                       "*git worktree remove*", "*rm -rf /*", "*rm -rf ~*", "*rmdir /s*", "*rd /s*",
                       "*remove-item*-recurse*", "*pip install*", "*npm install*", "*curl *", "*wget *",
                       "*invoke-webrequest*", "*invoke-restmethod*", "*shutdown*", "*format c:*", "*del /s*",
                       "*reg delete*", "*schtasks*")


def receta(cfg, nombre):
    """(pasos, cache, verificar) de una receta de config.json. Acepta la forma corta: una lista de pasos."""
    r = (cfg.get("recetas") or {}).get(nombre)
    if r is None:
        from harness.mecanico import mec
        nombre = nombre.strip().removeprefix("mec ").strip()
        if mec.es_mec(cfg, nombre):  # «- Mec: captura aiz»: un mec del proyecto, con sus datos
            return [f"mec {nombre}"], None, True
        raise ValueError(f"no hay una receta «{nombre}» (hay: {', '.join(cfg.get('recetas') or {}) or 'ninguna'})")
    if isinstance(r, list):
        return list(r), None, False
    return list(r.get("pasos") or []), r.get("cache"), bool(r.get("verificar", False))


def revisar_pasos(cfg, pasos):
    """Los comandos del mecánico solo salen del orquestador o de config.json, nunca de un ejecutor de IA; aun así,
    se revisan contra «mecanico.prohibidos» (y «mecanico.permitidos», si la hay). Devuelve el primer paso no permitido."""
    import fnmatch
    mec = cfg.get("mecanico") or {}
    prohibidos = [x.lower() for x in (mec.get("prohibidos") or PROHIBIDOS_MECANICO)]
    permitidos = [x.lower() for x in (mec.get("permitidos") or [])]
    for paso in pasos:
        p = paso.lower()
        if any(fnmatch.fnmatch(p, x) for x in prohibidos):
            return paso
        if permitidos and not any(fnmatch.fnmatch(p, x) for x in permitidos):
            return paso
    return None


def comprobar_mec(cfg, pasos):
    from harness.mecanico import mec
    mec.comprobar_pasos(cfg, pasos)


def encolar(base, cfg, t, max_intentos=3, id=None):
    """Encola una tarea y devuelve su id. Con «- Aunque falle: sí», sale aunque falle el comando del que depende."""
    tid = _encolar(base, cfg, t, max_intentos, id)
    if t.get("aunque_falle"):
        base.poner_meta(f"aunque_falle:{tid}", "1")
    return tid


def _encolar(base, cfg, t, max_intentos, id):
    """Encola una tarea leída de entrada/ (o armada por un comando): resuelve recetas, revisa los pasos del mecánico y
    convierte el «Contexto» en una tarea de comando previa de la que depende. Devuelve el id."""
    t = dict(t)
    if t.get("receta"):
        pasos, cache, verificar = receta(cfg, t["receta"])
        t.setdefault("pasos", pasos)
        t.setdefault("cache", cache)
        t.setdefault("verificar", verificar)
    depende = list(t.get("depende") or [])
    for d in depende:
        if not base.tarea(d):
            raise ValueError(f"depende de {d}, que no existe")
    if t.get("contexto"):  # comandos (o recetas) que el mecánico corre antes; el resultado llega al prompt
        pasos = []
        for x in t["contexto"]:
            pasos += receta(cfg, x)[0] if x in (cfg.get("recetas") or {}) else [x]
        malo = revisar_pasos(cfg, pasos)
        if malo:
            raise ValueError(f"comando no permitido para el mecánico: «{malo}»")
        comprobar_mec(cfg, pasos)
        ctx = base.agregar(f"Contexto para: {t['titulo']}", "", [f".contexto/{time.time_ns()}"], t.get("prioridad", 0),
                           max_intentos=1, tipo="comando", pasos=pasos, verificar=False)
        depende.append(ctx)
    if t.get("tipo") == "comando":
        malo = revisar_pasos(cfg, t.get("pasos") or [])
        if malo:
            raise ValueError(f"comando no permitido para el mecánico: «{malo}»")
        comprobar_mec(cfg, t.get("pasos") or [])
        return base.agregar(t["titulo"], t.get("descripcion", ""), t.get("archivos") or [], t.get("prioridad", 0),
                            max_intentos=1, tipo="comando", depende=depende, pasos=t["pasos"], cache=t.get("cache"),
                            verificar=t.get("verificar", True), ronda=t.get("ronda"))
    return base.agregar(t["titulo"], t["descripcion"], t.get("archivos") or [], t.get("prioridad", 0),
                        t.get("ejecutor"), t.get("max_intentos", max_intentos), id=id, modelo=t.get("modelo"),
                        esfuerzo=t.get("esfuerzo"), depende=depende, ronda=t.get("ronda"))


def tope_de_tarea(base, cfg, tid):
    """El tope de tokens de esa tarea: el suyo si el usuario se lo amplió, o el general. 0 = sin tope."""
    general = (cfg.get("limites") or {}).get("tokens_por_tarea", 500000) or 0
    propio = int(base.meta(f"tope_tarea:{tid}") or 0)
    return max(general, propio) if general else 0


def gasto_de_tarea(base, tid):
    return sum(i["total"] or 0 for i in base.intentos(tid))


def pasada_de_tope(base, cfg, tid):
    """Por qué esa tarea ya no puede tener otro turno de IA, o "". Una que solo espera sus pruebas no gasta."""
    tope = tope_de_tarea(base, cfg, tid)
    gasto = gasto_de_tarea(base, tid) if tope else 0
    if not tope or gasto < tope or base.meta(f"solo_verificar:{tid}"):
        return ""
    return f"{tid} ya gastó {gasto:,} de los {tope:,} tokens de su tope".replace(",", " ")


def aviso_de_tope(base, cfg, tid):
    return (f"{pasada_de_tope(base, cfg, tid)}: volver a lanzarla la bloquearía otra vez. Opciones: descartarla y abrir una más "
            f"corta, o ampliar el tope de ESTA tarea si el usuario lo permite: «flujo.cmd reintentar {tid} \"motivo\" "
            "--ampliar-tope <tokens> --permiso \"lo que dijo el usuario\"» (el usuario también puede: tecla r en Cola)")


def nombres_ejecutores(cfg):
    sup = cfg.get("supervisor") or {}
    confs = sup.get("ejecutores") or [{"nombre": c.get("nombre", k), "cli": k}
                                      for k, c in (cfg.get("ejecutores") or {}).items()]
    return [(c["nombre"], c["cli"]) for c in confs] + [(x["nombre"], "satelite") for x in satelites_de(cfg)]


def satelites_de(cfg):
    """Los satélites registrados en el principal: [{"nombre": "Ana", "alias": [...]}]."""
    if (cfg.get("rol") or "principal") != "principal":
        return []
    return [x for x in (cfg.get("satelites") or []) if x.get("nombre")]


def resolver_ejecutor(cfg, nombre):
    """Nombre del ejecutor tal como está en la configuración (acepta el nombre o la CLI, sin importar mayúsculas)."""
    if not nombre:
        return None
    for e in (cfg.get("supervisor") or {}).get("ejecutores") or []:  # el identificador de su archivo es único
        if e.get("id") == nombre.strip().lower():
            return e["nombre"]
    for n, cli in nombres_ejecutores(cfg):
        if nombre.strip().lower() in (n.lower(), cli.lower()) and cli != "satelite":
            return n
    for x in satelites_de(cfg):  # un satélite por su nombre o cualquiera de sus alias
        if nombre.strip().lower() in [x["nombre"].lower()] + [a.lower() for a in x.get("alias") or []]:
            return x["nombre"]
    raise ValueError(f"no hay un ejecutor «{nombre}» (hay: {', '.join(n for n, _ in nombres_ejecutores(cfg))})")


def slug(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-") or "x"


def recortar_texto(texto, n=MAX_TRASPASO):
    """Para dárselo a un modelo: el final (donde suelen estar los errores), con aviso de lo omitido."""
    texto = (texto or "").strip()
    if len(texto) <= n:
        return texto
    return f"[… {len(texto) - n} caracteres omitidos]\n" + texto[-n:]


def bloque_cambios(base, tid):
    """Las notas que llegaron con la tarea ya empezada («flujo.cmd nota»): abren el prompt y mandan sobre el encargo. "" si no hay."""
    notas = json.loads(base.meta(f"notas_ya:{tid}") or "[]")
    return (f"CAMBIO PEDIDO A MITAD DE TRABAJO en {tid}. Manda sobre el encargo de abajo si se contradicen; entre estos cambios, vale "
            "lo último:\n" + "\n".join("- " + x.strip().replace("\n", "\n  ") for x in notas)) if notas else ""


def entrega_del_registro(log, cola=256 * 1024):
    """Respaldo: DECISIÓN/DUDA/PENDIENTE en los textos del final del registro del turno (algunas CLIs los dejan en un
    mensaje anterior y la respuesta final es solo «Listo»)."""
    try:
        with open(log, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - cola))
            crudo = f.read().decode("utf-8", "replace")
    except (OSError, TypeError):
        return {}
    textos = []

    def juntar(x):
        if isinstance(x, str):
            if RE_ENTREGA.search(x):
                textos.append(x)
        elif isinstance(x, dict):
            for v in x.values():
                juntar(v)
        elif isinstance(x, list):
            for v in x:
                juntar(v)
    for ln in crudo.splitlines():
        try:
            juntar(json.loads(ln))
        except ValueError:
            continue
    return entrega_de("\n".join(textos))


def entrega_de(respuesta):
    """DECISIÓN, DUDA y PENDIENTE de la respuesta del ejecutor (una línea cada una)."""
    out = {}
    for m in RE_ENTREGA.finditer(respuesta or ""):
        clave = m.group(1).upper().replace("Ó", "O")
        out[{"DECISION": "decision", "DUDA": "duda", "PENDIENTE": "pendiente",
             "LECCION": "leccion"}[clave]] = m.group(2).strip()[:MAX_ENTREGA]
    return out


def duda_de(entrega):
    """La DUDA de una entrega, o "" si no dejó ninguna («ninguna», «nada», «sin dudas»...)."""
    duda = ((entrega or {}).get("duda") or "").strip()
    simple = duda.lower().strip(" .«»\"*_")
    if not simple or simple in NADA or re.match(r"(?:ningun[ao]|nada|sin dudas?)\b", simple):
        return ""
    return duda
