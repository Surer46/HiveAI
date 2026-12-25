"""La configuración del proyecto, en un solo config.json o repartida en archivos pequeños. El resto del harness recibe
siempre lo mismo: todo unido.

  config.json                     lo general; puede traerlo todo, como siempre
  ajustes/<sección>.json          esa sección de config.json (verificacion, limites, publicar...)
  ajustes/ejecutores/<id>.json    un ejecutor: su CLI o API, modelo, permisos, límites, tope y respaldo

- El nombre del archivo es el identificador del ejecutor: no puede haber dos iguales.
- Los permisos y límites de ese archivo son solo suyos: nada se hereda de otro ejecutor, aunque usen la misma CLI o API.
- Un archivo mal escrito nunca se cambia en silencio por los valores por omisión (se perderían los topes de gasto): queda
  en «_errores» con su renglón, el que corre sigue con lo último válido y el harness no arranca hasta corregirlo.
"""
import copy
import glob
import json
import os
import re

CARPETA = "ajustes"
# Lo que un ejecutor tiene propio en vez de lo general: campo de su archivo -> clave de tiempos.py
LIMITES_PROPIOS = {"max_min_comando": "limites.max_min_comando", "max_min_tarea": "supervisor.max_min_tarea",
                   "max_min_respuesta_api": "limites.max_min_respuesta_api"}
DEL_REPARTO = ("nombre", "activo", "orden", "cli", "proveedor", "tope_dia", "respaldo")
DE_LA_CLI = ("api", "url", "protocolo", "clave", "exe", "comando", "prompt_por_stdin", "banner", "modelo", "esfuerzo",
             "permitidos", "prohibidos", "mec", "max_contexto", "max_salida", "max_vueltas", "max_peticiones_dia", "max_tokens_minuto", "cache_1h", "max_min_comando_patron", "imagenes", "reglas_sistema",
             "ventana", "porcentaje", "sin_hooks", "estilo")
CONOCIDOS = {*DEL_REPARTO, *DE_LA_CLI, *LIMITES_PROPIOS}

_ultimo = {}  # ruta -> último texto válido (en este proceso)


def slug(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-") or "x"


def leer_json(ruta):
    """(dict, ""), o ({}, qué tiene mal y dónde)."""
    try:
        with open(ruta, encoding="utf-8-sig") as f:
            texto = f.read()
    except (OSError, UnicodeDecodeError) as e:
        return {}, f"no se puede leer ({e})"
    repetidas = []

    def pares(xs):
        vistas = set()
        for k, _ in xs:
            if k in vistas:
                repetidas.append(k)
            vistas.add(k)
        return dict(xs)
    try:
        d = json.loads(texto, object_pairs_hook=pares)
    except json.JSONDecodeError as e:
        renglones = texto.splitlines()
        cerca = renglones[e.lineno - 1].strip()[:60] if e.lineno <= len(renglones) else ""
        return {}, (f"renglón {e.lineno}, columna {e.colno}: {_en_claro(e.msg)}" + (f" · cerca de: {cerca}" if cerca else ""))
    if not isinstance(d, dict):
        return {}, "tiene que ser un objeto: { ... }"
    if repetidas:
        return {}, f"«{repetidas[0]}» está escrita dos veces en el mismo bloque"
    _ultimo[os.path.abspath(ruta)] = d
    return copy.deepcopy(d), ""


def _en_claro(msg):
    for ingles, claro in (("Expecting ',' delimiter", "falta una coma o un cierre antes de aquí"),
                          ("Expecting property name", "sobra una coma antes de aquí, o falta un nombre entre comillas"),
                          ("Illegal trailing comma", "sobra una coma"), ("Expecting value", "falta un valor"),
                          ("Expecting ':'", "faltan los dos puntos"), ("Extra data", "sobra texto después del cierre"),
                          ("Invalid \\", "una barra \\ va doble: \\\\"), ("Unterminated string", "falta cerrar unas comillas"),
                          ("Invalid control", "un texto no puede partirse en dos renglones")):
        if msg.startswith(ingles):
            return claro
    return msg


def archivos(datos):
    """Todos los que forman la configuración, existan o no los repartidos."""
    return ([os.path.join(datos, "config.json")] + sorted(glob.glob(os.path.join(datos, CARPETA, "*.json")))
            + sorted(glob.glob(os.path.join(datos, CARPETA, "ejecutores", "*.json"))))


def repartida(datos):
    """¿Cada ejecutor tiene su archivo?"""
    return bool(glob.glob(os.path.join(datos, CARPETA, "ejecutores", "*.json")))


def ruta_ejecutor(datos, id):
    return os.path.join(datos, CARPETA, "ejecutores", id + ".json")


def secciones(datos):
    """config.json con las secciones de ajustes/*.json ya en su lugar (sin los ejecutores repartidos). Trae «_errores» y
    «_avisos»: [(archivo, texto)]."""
    errores, avisos = [], []

    def tomar(ruta):
        rel = os.path.relpath(ruta, datos).replace("\\", "/")
        d, mal = leer_json(ruta)
        if mal:
            errores.append((rel, mal))
            d = copy.deepcopy(_ultimo.get(os.path.abspath(ruta)) or {})
        return rel, d
    principal = os.path.join(datos, "config.json")
    cfg = tomar(principal)[1] if os.path.exists(principal) else {}
    for ruta in sorted(glob.glob(os.path.join(datos, CARPETA, "*.json"))):
        nombre = os.path.basename(ruta)[:-5]
        rel, d = tomar(ruta)
        if nombre in ("ejecutores", "proyecto", "repo"):
            errores.append((rel, f"«{nombre}» no va en un archivo de sección"))
            continue
        if nombre in cfg:
            avisos.append((rel, f"«{nombre}» también está en config.json: rige este archivo; quítala de config.json"))
        cfg[nombre] = d
    cfg["_errores"], cfg["_avisos"] = errores, avisos
    return cfg


def _ejecutor(cfg, id, rel, d, errores, avisos):
    """Un archivo de ejecutor como entrada de «supervisor.ejecutores»; None si no sirve."""
    if id != slug(id):
        errores.append((rel, f"el nombre del archivo es su identificador: minúsculas, números y guiones ({slug(id)}.json)"))
        return None
    if not (d.get("api") or d.get("cli")):
        errores.append((rel, "falta «cli» (gemini, claude, opencode...) o «api» (gemini, nvidia, lmstudio...)"))
        return None
    if d.get("api") and d.get("cli"):
        errores.append((rel, "lleva «cli» o «api», no las dos"))
        return None
    for k in ("permitidos", "prohibidos", "respaldo"):
        if k in d and not (isinstance(d[k], list) and all(isinstance(x, str) for x in d[k])):
            errores.append((rel, f"«{k}» tiene que ser una lista de textos"))
            return None
    tope = d.get("tope_dia", 0)
    if isinstance(tope, bool) or not isinstance(tope, int) or tope < 0:
        errores.append((rel, "«tope_dia» es un número entero de tokens (0 = sin tope)"))
        return None
    raros = [k for k in d if k not in CONOCIDOS and not k.startswith("_")]
    if raros:
        avisos.append((rel, f"no conozco {', '.join(f'«{k}»' for k in raros)}: se ignora (¿mal escrito?)"))
    clave = "api-" + str(d["api"]).lower() if d.get("api") else d["cli"]
    base = (cfg.get("ejecutores") or {}).get(clave) or {}
    conf = {**base, **{k: v for k, v in d.items() if k not in DEL_REPARTO}, "nombre": d.get("nombre") or id}
    e = {"id": id, "nombre": d.get("nombre") or id, "cli": clave, "conf": conf}
    e.update({k: d[k] for k in ("modelo", "esfuerzo", "proveedor") if d.get(k)})
    if d.get("api"):
        e.setdefault("proveedor", clave)
    return e


def cargar(datos):
    """La configuración completa, con la forma de siempre."""
    cfg = secciones(datos)
    errores, avisos = cfg["_errores"], cfg["_avisos"]
    rutas = sorted(glob.glob(os.path.join(datos, CARPETA, "ejecutores", "*.json")))
    if not rutas:
        return cfg
    sup = cfg.setdefault("supervisor", {})
    sueltos = sup.get("ejecutores") or []
    if sueltos:
        avisos.append(("config.json", "«supervisor.ejecutores» ya no rige: cada ejecutor tiene su archivo en "
                                      "ajustes/ejecutores; quítala"))
    filas, crudos = [], {}
    for ruta in rutas:
        id, rel = os.path.basename(ruta)[:-5], os.path.relpath(ruta, datos).replace("\\", "/")
        d, mal = leer_json(ruta)
        if mal:
            errores.append((rel, mal))
            d = copy.deepcopy(_ultimo.get(os.path.abspath(ruta)) or {})
            if not d:
                continue
        e = _ejecutor(cfg, id, rel, d, errores, avisos)
        if e:
            filas.append(e)
            crudos[id] = (rel, d)
    por_nombre = {}
    for e in filas:
        otro = por_nombre.setdefault(e["nombre"].lower(), e)
        if otro is not e:
            errores.append((crudos[e["id"]][0], f"el nombre «{e['nombre']}» ya es de {crudos[otro['id']][0]}"))
    por_id = {e["id"]: e["nombre"] for e in filas}
    clis = cfg.setdefault("ejecutores", {})
    for e in filas:
        clis.setdefault(e["cli"], e["conf"])
    activos = [e for e in filas if crudos[e["id"]][1].get("activo", True)]
    activos.sort(key=lambda e: (crudos[e["id"]][1].get("orden", 1000), e["id"]))
    sup["ejecutores"] = activos
    for e in activos:
        rel, d = crudos[e["id"]]
        if d.get("tope_dia"):
            lim = cfg.setdefault("limites", {})
            lim["tokens_por_dia_ejecutor"] = {**(lim.get("tokens_por_dia_ejecutor") or {}), e["nombre"]: d["tope_dia"]}
        if d.get("respaldo"):
            for x in d["respaldo"]:
                if x not in por_id:
                    errores.append((rel, f"«respaldo» nombra a «{x}», que no es ningún archivo de ajustes/ejecutores "
                                         f"(hay: {', '.join(por_id)})"))
            sup["respaldo"] = {**(sup.get("respaldo") or {}), e["nombre"]: [por_id[x] for x in d["respaldo"] if x in por_id]}
    return cfg


def conf_de(cfg, cli, nombre=""):
    """Cómo trabaja ese ejecutor: lo de su archivo si lo tiene; si no, lo de su CLI en config.json."""
    for e in (cfg.get("supervisor") or {}).get("ejecutores") or []:
        if e.get("nombre") == nombre and e.get("cli") == cli and "conf" in e:
            return e["conf"]
    return (cfg.get("ejecutores") or {}).get(cli) or {}


# ----------------------------------------------------------------------------------------------- escribir
def escribir(ruta, d):
    """Entero y de una vez: quien lo lea a la mitad ve el anterior o el nuevo, nunca uno cortado."""
    os.makedirs(os.path.dirname(ruta), exist_ok=True)
    with open(ruta + ".tmp", "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(ruta + ".tmp", ruta)


def guardar_secciones(datos, cfg):
    """Guarda lo que devolvió secciones(), cada una en el archivo del que salió. Solo toca los que cambiaron."""
    cfg = {k: v for k, v in cfg.items() if not k.startswith("_")}
    for ruta in glob.glob(os.path.join(datos, CARPETA, "*.json")):
        nombre = os.path.basename(ruta)[:-5]
        if nombre in cfg:
            nuevo = cfg.pop(nombre)
            if leer_json(ruta)[0] != nuevo:
                escribir(ruta, nuevo)
    ruta = os.path.join(datos, "config.json")
    if not os.path.exists(ruta) or leer_json(ruta)[0] != cfg:
        escribir(ruta, cfg)


def comparable(cfg):
    """Lo que de verdad rige, sin importar cómo esté repartido: sirve para comprobar que ordenar no cambió nada."""
    cfg = copy.deepcopy({k: v for k, v in cfg.items() if not k.startswith("_")})
    sup = cfg.get("supervisor") or {}
    lista = sup.pop("ejecutores", None) or [{"nombre": c.get("nombre", k), "cli": k}
                                            for k, c in (cfg.get("ejecutores") or {}).items()]
    original = {**cfg, "supervisor": {"ejecutores": lista}}
    filas = []
    for e in lista:
        conf = {k: v for k, v in conf_de(original, e["cli"], e["nombre"]).items() if k != "nombre"}
        conf["modelo"], conf["esfuerzo"] = e.get("modelo") or conf.get("modelo"), e.get("esfuerzo") or conf.get("esfuerzo")
        filas.append((e["nombre"], e["cli"], (e.get("proveedor") or e["nombre"]).lower(), conf))
    en_uso = {e["cli"] for e in lista}
    otras = {k: {a: b for a, b in v.items() if a != "nombre"} for k, v in (cfg.pop("ejecutores", None) or {}).items()
             if k not in en_uso}
    if not (cfg.get("supervisor") or {}):
        cfg.pop("supervisor", None)
    return {"general": cfg, "ejecutores": filas, "sin uso": otras}


def ordenar(datos):
    """Reparte config.json: un archivo por ejecutor, y verificacion y limites aparte. Guarda el original y comprueba que
    lo que rige sea idéntico; si no, lo deja todo como estaba. Devuelve (respaldo, [archivos])."""
    import datetime
    import shutil
    principal, carpeta = os.path.join(datos, "config.json"), os.path.join(datos, CARPETA)
    if repartida(datos):
        raise ValueError("la configuración ya está repartida en ajustes/")
    antes = cargar(datos)
    if antes["_errores"]:
        raise ValueError("; ".join(f"{a}: {t}" for a, t in antes["_errores"]))
    cfg = copy.deepcopy({k: v for k, v in antes.items() if not k.startswith("_")})
    ya = {os.path.basename(x) for x in glob.glob(os.path.join(carpeta, "*.json"))}
    clis, sup, lim = cfg.pop("ejecutores", None) or {}, cfg.get("supervisor") or {}, cfg.get("limites") or {}
    lista = sup.pop("ejecutores", None) or [{"nombre": c.get("nombre", k), "cli": k} for k, c in clis.items()]
    ids = {}
    for e in lista:
        id = slug(e["nombre"])
        if id in ids.values():
            raise ValueError(f"dos ejecutores darían el mismo archivo {id}.json: cambia el nombre de uno")
        ids[e["nombre"]] = id
    topes, respaldo, nuevos = lim.get("tokens_por_dia_ejecutor") or {}, sup.get("respaldo") or {}, {}

    def archivo(nombre, clave, conf, extra, orden):
        d = {"nombre": nombre}
        d.update({"api": conf["api"]} if conf.get("api") and clave == "api-" + conf["api"].lower() else {"cli": clave})
        d.update({k: v for k, v in {**conf, **extra}.items() if k not in ("nombre", "cli", "api") and v not in (None, "")})
        largos = {k: d.pop(k) for k in ("permitidos", "prohibidos") if k in d}  # lo largo, al final
        return {**d, **orden, **largos}
    for n, e in enumerate(lista, 1):
        conf = clis.get(e["cli"]) or {}
        extra = {k: v for k, v in e.items() if k not in ("nombre", "cli")}
        if topes.get(e["nombre"]):
            extra["tope_dia"] = topes.pop(e["nombre"])
        suyo = respaldo.get(e["nombre"])
        if suyo and all(x in ids for x in suyo):
            extra["respaldo"] = [ids[x] for x in respaldo.pop(e["nombre"])]
        nuevos[ids[e["nombre"]]] = archivo(e["nombre"], e["cli"], conf, extra, {"orden": n})
    for clave in [k for k in clis if k not in {e["cli"] for e in lista}]:  # declaradas que nadie usa: quedan a mano
        id = slug(clave)
        id = id if id not in nuevos else id + "-sin-uso"
        nombre = clis[clave].get("nombre") or clave
        usados = {x["nombre"].lower() for x in nuevos.values()}
        nuevos[id] = archivo(nombre if nombre.lower() not in usados else id, clave, clis[clave], {}, {"activo": False})
    for d, k in ((lim, "tokens_por_dia_ejecutor"), (sup, "respaldo"), (cfg, "supervisor")):
        if k in d and not d[k]:
            del d[k]
    partes = {k: cfg.pop(k) for k in ("verificacion", "limites") if cfg.get(k) and k + ".json" not in ya}
    guardado = os.path.join(datos, f"config.json.antes-de-ordenar-{datetime.datetime.now():%Y%m%d-%H%M%S}")
    shutil.copy2(principal, guardado)
    escritos = []
    try:
        for k, v in partes.items():
            escritos.append(os.path.join(carpeta, k + ".json"))
            escribir(escritos[-1], v)
        for id, d in nuevos.items():
            escritos.append(ruta_ejecutor(datos, id))
            escribir(escritos[-1], d)
        escribir(principal, cfg)
        despues = cargar(datos)
        if despues["_errores"] or _limpio(comparable(despues)) != _limpio(comparable(antes)):
            raise ValueError("el resultado no quedó idéntico al original"
                             + "".join(f"; {a}: {t}" for a, t in despues["_errores"]))
    except Exception:
        shutil.copy2(guardado, principal)
        for x in escritos:
            if os.path.exists(x):
                os.remove(x)
        os.remove(guardado)
        raise
    return guardado, [os.path.relpath(x, datos).replace("\\", "/") for x in escritos]


def _limpio(d):
    """Sin lo vacío: escribir «limites: {}» o no escribirlo es lo mismo."""
    if isinstance(d, dict):
        out = {k: _limpio(v) for k, v in d.items()}
        return {k: v for k, v in out.items() if v not in (None, "", {}, [])}
    return [_limpio(x) for x in d] if isinstance(d, (list, tuple)) else d


def describir(datos, quien=""):
    """Lo que muestra «flujo.cmd config»: cada parte con el archivo del que sale."""
    cfg = cargar(datos)
    out = [f"✖ {a}: {t}" for a, t in cfg["_errores"]] + [f"! {a}: {t}" for a, t in cfg["_avisos"]]
    lista = (cfg.get("supervisor") or {}).get("ejecutores") or []
    texto = lambda v: json.dumps(v, ensure_ascii=False, indent=2)  # noqa: E731
    if quien:
        e = next((x for x in lista if quien.lower() in (x["nombre"].lower(), x.get("id", ""), x["cli"].lower())), None)
        if not e:
            raise ValueError(f"no hay un ejecutor «{quien}» (hay: {', '.join(x['nombre'] for x in lista)})")
        donde = f"ajustes/ejecutores/{e['id']}.json" if e.get("id") else f"config.json, ejecutores.{e['cli']}"
        tope = ((cfg.get("limites") or {}).get("tokens_por_dia_ejecutor") or {}).get(e["nombre"])
        vale = {**{k: v for k, v in e.items() if k != "conf"}, **conf_de(cfg, e["cli"], e["nombre"]), "nombre": e["nombre"],
                **{k: e[k] for k in ("modelo", "esfuerzo") if e.get(k)}, **({"tope_dia": tope} if tope else {})}
        return "\n".join(out + [f"# {e['nombre']}  ←  {donde}", texto(vale)])
    for k, v in cfg.items():
        if k.startswith("_") or k == "ejecutores":
            continue
        donde = f"ajustes/{k}.json" if os.path.exists(os.path.join(datos, CARPETA, k + ".json")) else "config.json"
        if k == "supervisor":
            v = {a: b for a, b in v.items() if a != "ejecutores"}
        out += [f"# {k}  ←  {donde}", texto(v)]
    out.append("# ejecutores  («flujo.cmd config <ejecutor>» muestra uno completo)")
    for e in lista:
        donde = f"ajustes/ejecutores/{e['id']}.json" if e.get("id") else "config.json"
        out.append(f"{e['nombre']} · {e['cli']} · {e.get('modelo') or conf_de(cfg, e['cli'], e['nombre']).get('modelo') or '—'}"
                   f"  ←  {donde}")
    return "\n".join(out)
