"""Los comandos de flujo.cmd que manejan la cola y el proyecto (lo que no es el bucle del supervisor).

pendientes, veredicto, publicar, cuota, ronda, ejecutores y CLIs, satélites, lecciones, cola... y «correr» sin
interfaz. El bucle que reparte, lanza, vigila y verifica está en supervisor.py.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time

from harness.api import dia
from harness.comun import configuracion, memoria, ui
from harness.nucleo import auditoria, publicar, tanda, turno_unico
from harness.nucleo import db as dbmod
from harness.nucleo import satelites as sat
from harness.nucleo.lecciones import decidir_leccion, describir, listar_lecciones, recomendar_leccion
from harness.nucleo.supervisor import DUDA, SIN_MEMORIA, SIN_TIEMPO, SIN_TURNO, Supervisor
from harness.nucleo.tareas import (BLOQUE_COMANDOS, aviso_de_tope, bloque_cambios, comprobar_mec, encolar, gasto_de_tarea, leer_tarea_md, nombres_ejecutores,
                                   pasada_de_tope, receta, revisar_pasos,
                                   resolver_ejecutor, tope_de_tarea)


# ----------------------------------------------------------------------------------------------- pendientes
def pendientes(base, cfg, datos):
    """Lo único que tiene que mirar el orquestador, en pocas líneas: qué revisar, qué está bloqueado y si hay que
    planear. Así no lee el tablero, los registros ni la cola entera."""
    repo = os.path.abspath(cfg.get("repo") or ".")
    rama_base = (cfg.get("supervisor") or {}).get("rama_base") or cfg.get("rama_principal") or "main"
    out = []
    revisar = base.tareas("por_revisar")
    alimentan = {d for x in base.tareas() for d in (x.get("depende") or [])}
    bloqueadas = [t for t in base.tareas("bloqueada", "fallida")
                  if not (t["tipo"] == "comando" and t["id"] in alimentan)]  # su error es el dato de otra tarea
    if revisar:
        juntando = not tanda.por_revisar(base)[1] and not tanda.motivo(base, cfg) and tanda.avance(base, cfg)
        out.append(f"POR REVISAR ({len(revisar)}): " + (f"tanda a medias ({juntando}); se te llama cuando se complete. Si "
                   "prefieres adelantarte: " if juntando else "lee la auditoría y el diff y da tu veredicto ya, sin preguntar "
                   "al usuario: ") + "«flujo.cmd veredicto <tarea...> acepta|corrige|descarta \"motivo\"». "
                   "«flujo.cmd entregas» da las auditorías y los diffs completos en un paso")
        for t in revisar:
            out += ["  " + x for x in tanda.resumen(base, cfg, t)]
    if bloqueadas:
        out.append(f"BLOQUEADAS ({len(bloqueadas)}): decide. Si el error fue tuyo (prompt, dependencia, configuración): "
                   "«flujo.cmd reintentar <tarea> \"motivo\" [--prompt <archivo>] [--desde-cero] [--depende <tarea>...]»; si no, reasigna "
                   "(asignar) o descarta (veredicto ... descarta). Si paró por una DUDA, contéstala: «reintentar "
                   "<tarea> \"respuesta\"»")
        for t in bloqueadas:
            out.append(f"  {t['id']}  {t['titulo']}  ·  {(t.get('nota') or '').splitlines()[0][:400] if t.get('nota') else ''}"
                       + (f"  ·  retenida: {base.meta('retenida:' + t['id'])}" if base.meta("retenida:" + t["id"]) else ""))
    for t, _, tope in tanda.cerca_del_tope(base, cfg):
        que = f"al llegar a {tope:,} tokens se detiene".replace(",", " ")
        out.append(f"CERCA DE SU TOPE: {t['id']} ({t.get('asignada') or t.get('ejecutor') or 'sin ejecutor'}); {que}")
    fila = fila_de_publicacion(base)
    if fila:
        out.append("PUBLICÁNDOSE: " + ", ".join(f"{t} (desde {time.strftime('%H:%M', time.localtime(d))})"
                                                for t, d, _ in fila) + "; de una en una, "
                   + ("se reanudan al quitar la pausa" if ui.pausado(cfg) else "no hay que hacer nada"
                      if supervisor_atiende(base) or any(turno_unico.vive(x[2]) for x in fila) else
                      "pero el supervisor no está corriendo: ábrelo («flujo.cmd») y las sube"))
        solas, tope = [x for x in fila if not turno_unico.vive(x[2])], publicar.tamano_grupo(cfg)
        if len(solas) > max(tope, 1):
            out.append(f"  {len(solas)} esperan y se publican {_de_cuantas(tope)}: «flujo.cmd grupo N» prueba y sube varias juntas")
    from harness.verificacion import verificar
    lentas = verificar.cerca_del_limite(ui.verificacion(cfg) or {})
    if lentas:
        out.append(f"PRUEBAS CERCA DE SU LÍMITE: {lentas}")
    sin_publicar = base.metas("publicar_pendiente:")
    if sin_publicar:
        out.append(f"SIN PUBLICAR ({len(sin_publicar)}): aceptadas que no subieron; «flujo.cmd publicar <tarea>»")
        for m in sin_publicar:
            out.append(f"  {m['clave'].split(':', 1)[1]}  ·  {m['valor'][:260]}")
    rondas = {}
    for t in base.tareas():
        if t.get("ronda"):
            rondas.setdefault(t["ronda"], []).append(t)
    for r, ts in rondas.items():
        abiertas = [t for t in ts if t["estado"] not in ("aceptada", "cancelada")]
        if abiertas:
            out.append(f"RONDA {r}: {len(ts) - len(abiertas)}/{len(ts)} cerradas · "
                       f"{os.path.relpath(auditoria.ruta_ronda(repo, r), repo)}")
    motivos = {k: v for k, v in motivos_de_espera(base, cfg).items() if "Archivos" in v or "pisa archivos" in v}
    if motivos:
        out.append(f"EN ESPERA POR ARCHIVOS ({len(motivos)}): no corren en paralelo aunque haya ejecutores libres")
        for tid, m in motivos.items():
            out.append(f"  {tid}  ·  {m}")
    for c in base.ciclos():
        out.append(f"SE ESPERAN ENTRE SÍ: {' y '.join(c)}; ninguna puede arrancar. Quita una dependencia: «flujo.cmd "
                   "dependencias <tarea> [otras...]» (sin nada, ninguna)")
    retenidas = [(t, base.meta(f"retenida:{t['id']}")) for t in base.tareas("pendiente")
                 if base.meta(f"retenida:{t['id']}")]
    if retenidas:
        out.append(f"RETENIDAS ({len(retenidas)}): no salen hasta «flujo.cmd soltar <tarea>»")
        out += [f"  {t['id']}  {t['titulo']}  ·  {m}" for t, m in retenidas]
    esperan = [t for t in base.tareas("pendiente", "corriendo") if (t.get("nota") or "").startswith("espera cuota")]
    if esperan:
        out.append(f"ESPERAN CUOTA ({len(esperan)}): siguen solas cuando vuelva (flujo.cmd cuota; «reactivar» lo adelanta)")
        for t in esperan:
            out.append(f"  {t['id']}  {t['titulo']}  ·  {t['nota'][:120]}")
    lecciones = listar_lecciones(datos)
    if lecciones:
        faltan = [str(x["n"]) for x in lecciones if not x["recomienda"]]
        out.append(f"LECCIONES PROPUESTAS ({len(lecciones)}): las decide el usuario (tecla l o flujo.cmd lecciones)"
                   + (f". Da tu recomendación de: {', '.join(faltan)} con «flujo.cmd leccion-recomendar <n> "
                      "aprobar|descartar \"motivo\"». Aprobar solo lo que sirva en muchas tareas: va en todos los "
                      "prompts" if faltan else ""))
    sin_sesion = [n for n, _ in nombres_ejecutores(cfg) if "sesión" in base.fuera_hasta(n)]
    if sin_sesion:
        out.append(f"SIN SESIÓN ({len(sin_sesion)}): {', '.join(sin_sesion)}: el usuario inicia sesión en su CLI y "
                   "corre «flujo.cmd reactivar <ejecutor>»")
    dif = publicar.diferencia_local(cfg, repo) if publicar.lista_para_publicar(cfg, repo)[0] else None
    if dif and dif[1]:
        out.append(f"RAMA LOCAL: {dif[1]} commit(s) sin subir; las tareas nacen de lo publicado y no los ven")
    elif dif and dif[0]:
        out.append(f"RAMA LOCAL: {dif[0]} commit(s) detrás de lo publicado; «flujo.cmd al-dia» la avanza")
    activas = base.tareas("pendiente", "corriendo", "verificando")
    if not activas and not revisar and not bloqueadas:
        out.append("COLA VACÍA: planea las siguientes tareas (entrada/*.md)")
    elif not out:
        out.append(f"Nada para ti: {len(activas)} tarea(s) en curso o en cola.")
    return "\n".join(en_pausa(base, cfg) + out)


def en_pausa(base, cfg):
    """El renglón que dice que nada sale y por qué, o nada."""
    motivo = ui.motivo_de_pausa(cfg, base)
    aviso = ui.aviso_de_cierre(cfg)
    return [f"EN PAUSA ({motivo}): no sale nada nuevo. " + (aviso[0].upper() + aviso[1:] if aviso else
            "Cuando el usuario diga que se retoma: «flujo.cmd reanudar»")] if motivo else []


def estado_cuota(base, cfg):
    """Por ejecutor: si tiene cuota, hasta cuándo no (y si lo dijo la CLI o es estimado), su último corte y lo que
    lleva hoy contra su tope. Lo que muestra «flujo.cmd cuota»."""
    sup = cfg.get("supervisor") or {}
    confs = sup.get("ejecutores") or [{"nombre": n, "cli": c} for n, c in nombres_ejecutores(cfg) if c != "satelite"]
    topes = (cfg.get("limites") or {}).get("tokens_por_dia_ejecutor") or {}
    hoy = {c["ejecutor"]: c for c in base.consumo()}
    hora = lambda t: time.strftime("%d/%m %H:%M", time.localtime(t))  # noqa: E731
    out = []
    for c in confs:
        n = c["nombre"]
        hasta = base.sin_cuota(n)
        corte = json.loads(base.meta(f"corte:{n}") or "{}")
        if hasta:
            fuente = "lo dijo la CLI" if corte.get("informado") else "estimado"
            linea = f"⊘ {n}: sin cuota hasta {hora(hasta)} ({fuente})"
            if corte.get("sesion"):
                linea = f"⊘ {n}: sesión vencida; inicia sesión en su CLI y «flujo.cmd reactivar {n}»"
        else:
            linea = f"✔ {n}: con cuota"
        if c.get("proveedor"):
            linea += f" · proveedor {c['proveedor']}"
        gasto = (hoy.get(n) or {}).get("total") or 0
        linea += f" · hoy {gasto:,} tokens".replace(",", " ")
        if topes.get(n):
            linea += f" de {topes[n]:,}".replace(",", " ")
        conf = configuracion.conf_de(cfg, c.get("cli"), n)
        if conf.get("api"):
            hechas, tope = dia.peticiones(base.dir, n, str(conf["api"]).lower()), dia.tope(conf)
            linea += f" · {hechas}{f' de {tope}' if tope else ''} peticiones hoy" if hechas or tope else ""
        if (hoy.get(n) or {}).get("no_reportados"):
            linea += f" ({hoy[n]['no_reportados']} sin informar)"
        if corte:
            linea += f" · último corte {hora(corte['cuando'])} en {corte.get('tarea', '?')}"
        out.append(linea)
    hay = ", ".join(n for n, _ in nombres_ejecutores(cfg))
    out += [f"✖ {donde}: «{n}» no es ningún ejecutor y no se aplica (hay: {hay})" for donde, n in nombres_sin_ejecutor(cfg)]
    return "\n".join(out) or "Sin ejecutores."


# ----------------------------------------------------------------------------------------------- ejecutores y CLIs
def _leer_config(datos):
    """(datos, secciones) para cambiar algo y guardarlo con _guardar_config, que lo devuelve al archivo de cada sección.
    Con un archivo mal escrito no se guarda nada: se perdería lo que tiene."""
    cfg = configuracion.secciones(datos)
    if cfg["_errores"]:
        raise ValueError(ui.errores_de_config(cfg))
    return datos, cfg


def _guardar_config(datos, cfg):
    """La actualización en caliente lo toma (no hay que reiniciar nada)."""
    configuracion.guardar_secciones(datos, cfg)


# De la CLI en sí: se copia de otro ejecutor que use la misma. Los permisos y límites, no: son de cada uno.
DE_LA_MISMA_CLI = ("exe", "comando", "prompt_por_stdin", "banner", "ventana", "porcentaje", "sin_hooks", "url", "protocolo",
                   "clave")


def permisos_minimos(cfg, cli):
    """Para empezar: ver el estado de git y correr las pruebas del proyecto, en el formato de esa CLI."""
    pruebas = subprocess.list2cmdline(ui.verificacion(cfg).get("pruebas") or [])
    si = ["git status*", "git diff*", "git log*", "git show*"] + ([pruebas + "*"] if pruebas else [])
    no = ["git push*", "git reset*", "git checkout*", "git merge*", "git rebase*"]
    if cli == "claude":
        en_claude = lambda xs: [f"{t}({x})" for t in ("Bash", "PowerShell") for x in xs]  # noqa: E731
        return {"permitidos": en_claude(si), "prohibidos": en_claude(no)}
    return {"permitidos": si, "prohibidos": no} if cli == "opencode" or cli.startswith("api-") else {}


def _agregar_archivo(datos, nombre, cli, conf, copiar_de=""):
    """Configuración repartida: el ejecutor nuevo es un archivo. Devuelve una línea."""
    cfg = configuracion.cargar(datos)
    if cfg["_errores"]:
        raise ValueError(ui.errores_de_config(cfg))
    id, lista = configuracion.slug(nombre), cfg["supervisor"]["ejecutores"]
    ruta = configuracion.ruta_ejecutor(datos, id)
    previo = configuracion.leer_json(ruta)[0] if os.path.exists(ruta) else {}
    if previo.get("activo") is False and not copiar_de:  # estaba apartado: vuelve con lo suyo
        configuracion.escribir(ruta, {**{k: v for k, v in previo.items() if k != "activo"}, **conf, "nombre": nombre})
        return (f"{nombre} ({cli}) vuelve a estar activo: {len(lista) + 1} ejecutores · conserva los permisos y límites de "
                f"ajustes/ejecutores/{id}.json")
    if previo or os.path.exists(ruta) or any(x["nombre"].lower() == nombre.lower() for x in lista):
        raise ValueError(f"ya hay un ejecutor «{nombre}» (ajustes/ejecutores/{id}.json)")
    igual = (cfg.get("ejecutores") or {}).get(cli) or {}
    d = {"nombre": nombre, **({} if conf.get("api") else {"cli": cli}), **conf}
    d.update({k: igual[k] for k in DE_LA_MISMA_CLI if k in igual and k not in d})
    if copiar_de:
        otro = resolver_ejecutor(cfg, copiar_de)
        fila = next(x for x in lista if x["nombre"] == otro)
        if (fila["cli"] == "claude") != (cli == "claude"):
            raise ValueError("los permisos de Claude Code se escriben en otro formato: no se pueden copiar entre ellos")
        permisos = {k: list(v) for k, v in configuracion.conf_de(cfg, fila["cli"], otro).items()
                    if k in ("permitidos", "prohibidos")}
    else:
        permisos = permisos_minimos(cfg, cli)
    configuracion.escribir(ruta, {**d, **permisos})
    return (f"{nombre} ({cli}) agregado: {len(lista) + 1} ejecutores · sus permisos"
            f"{' (copiados de ' + otro + ')' if copiar_de else ' (los mínimos)' if permisos else ''} y límites están en "
            f"ajustes/ejecutores/{id}.json")


def nombres_sin_ejecutor(cfg):
    """[(dónde, nombre)] de lo que config.json pide para un ejecutor que no existe: se buscan por su nombre exacto, así
    que un tope o un respaldo mal escrito no se aplica."""
    hay = {n for n, _ in nombres_ejecutores(cfg)} | {"Mecánico"}
    topes = (cfg.get("limites") or {}).get("tokens_por_dia_ejecutor") or {}
    respaldo = (cfg.get("supervisor") or {}).get("respaldo") or {}
    return ([("limites.tokens_por_dia_ejecutor", n) for n in topes if n not in hay]
            + [("supervisor.respaldo", n) for n in dict.fromkeys([*respaldo, *(x for v in respaldo.values() for x in v)])
               if n not in hay])


def agregar_ejecutor(datos, nombre, cli, modelo="", esfuerzo="", proveedor="", copiar_de=""):
    """Suma un ejecutor al proyecto (otra instancia de una CLI conocida). Rige en segundos, sin detener a nadie."""
    from harness.ejecutores import ejecutor
    path, cfg = _leer_config(datos)
    repartida = configuracion.repartida(datos)
    if repartida:
        cfg = configuracion.cargar(datos)
    if ejecutor.adaptador(cli, cfg) is None:
        raise ValueError(f"no conozco la CLI «{cli}» (hay: {', '.join(ejecutor.clis_disponibles(cfg))}); "
                         "una nueva se declara con «flujo.cmd cli-agregar»")
    if repartida:
        igual = (cfg.get("ejecutores") or {}).get(cli) or {}
        conf = {"api": igual["api"]} if igual.get("api") else {}
        conf.update({k: v for k, v in (("modelo", modelo or igual.get("modelo")), ("esfuerzo", esfuerzo),
                                       ("proveedor", proveedor)) if v})
        return _agregar_archivo(datos, nombre, cli, conf, copiar_de)
    if copiar_de:
        raise ValueError("con un solo config.json, los permisos son de cada CLI; «flujo.cmd ordenar-config» los hace de "
                         "cada ejecutor")
    sup = cfg.setdefault("supervisor", {})
    lista = sup.get("ejecutores") or [{"nombre": n, "cli": c} for n, c in nombres_ejecutores(cfg)]
    if any(x["nombre"].lower() == nombre.lower() for x in lista):
        raise ValueError(f"ya hay un ejecutor «{nombre}»")
    nuevo = {"nombre": nombre, "cli": cli}
    if modelo:
        nuevo["modelo"] = modelo
    if esfuerzo:
        nuevo["esfuerzo"] = esfuerzo
    if proveedor:
        nuevo["proveedor"] = proveedor
    sup["ejecutores"] = lista + [nuevo]
    _guardar_config(path, cfg)
    return f"{nombre} ({cli}) agregado: {len(sup['ejecutores'])} ejecutores"


def quitar_ejecutor(datos, nombre, base=None):
    path, cfg = _leer_config(datos)
    if configuracion.repartida(datos):
        lista = configuracion.cargar(datos)["supervisor"]["ejecutores"]
        e = next((x for x in lista if nombre.lower() in (x["nombre"].lower(), x["id"])), None)
        if not e:
            raise ValueError(f"no hay un ejecutor «{nombre}»")
        if len(lista) == 1:
            raise ValueError("no se puede quitar el último ejecutor")
        if base is not None and base.meta(f"slot:{e['nombre']}"):
            raise ValueError(f"{e['nombre']} está trabajando: se quita cuando quede libre")
        for x in lista:  # deja de ser respaldo de los demás
            ruta = configuracion.ruta_ejecutor(datos, x["id"])
            d = configuracion.leer_json(ruta)[0]
            if e["id"] in (d.get("respaldo") or []):
                configuracion.escribir(ruta, {**d, "respaldo": [y for y in d["respaldo"] if y != e["id"]]})
        ruta = configuracion.ruta_ejecutor(datos, e["id"])
        configuracion.escribir(ruta, {**configuracion.leer_json(ruta)[0], "activo": False})
        return (f"{e['nombre']} quitado: quedan {len(lista) - 1} ejecutores. Su archivo sigue en "
                f"ajustes/ejecutores/{e['id']}.json con «activo»: false; bórralo si ya no lo quieres")
    sup = cfg.setdefault("supervisor", {})
    lista = sup.get("ejecutores") or [{"nombre": n, "cli": c} for n, c in nombres_ejecutores(cfg)]
    resto = [x for x in lista if x["nombre"].lower() != nombre.lower()]
    if len(resto) == len(lista):
        raise ValueError(f"no hay un ejecutor «{nombre}»")
    if not resto:
        raise ValueError("no se puede quitar el último ejecutor")
    if base is not None and base.meta(f"slot:{nombre}"):
        raise ValueError(f"{nombre} está trabajando: se quita cuando quede libre")
    sup["ejecutores"] = resto
    ido = next(x["nombre"] for x in lista if x not in resto)  # su tope y su lugar como respaldo se van con él
    ((cfg.get("limites") or {}).get("tokens_por_dia_ejecutor") or {}).pop(ido, None)
    if sup.get("respaldo"):
        sup["respaldo"] = {k: [x for x in v if x != ido] for k, v in sup["respaldo"].items() if k != ido}
    _guardar_config(path, cfg)
    return f"{nombre} quitado: quedan {len(resto)} ejecutores"


def agregar_cli(datos, clave, comando, nombre="", modelo="", banner="", exe=""):
    """Declara una CLI nueva con el adaptador genérico (sin escribir Python)."""
    from harness.ejecutores import ejecutor
    path, cfg = _leer_config(datos)
    if clave in ejecutor.ADAPTADORES:
        raise ValueError(f"«{clave}» ya tiene adaptador propio")
    if not comando:
        raise ValueError("falta el comando (con {prompt}, o el prompt va por la entrada estándar)")
    conf = {"nombre": nombre or clave.title(), "exe": exe or comando[0].replace("{exe}", clave), "comando": comando}
    if modelo:
        conf["modelo"] = modelo
    if banner:
        conf["banner"] = banner.upper()
    cfg.setdefault("ejecutores", {})[clave] = conf
    _guardar_config(path, {**cfg, "ejecutores": cfg["ejecutores"]})
    return f"CLI «{clave}» declarada ({conf['nombre']}); súmala con «flujo.cmd ejecutor-agregar <nombre> --cli {clave}»"


def registrar_satelite(datos, nombre, alias=()):
    """Principal: registra un satélite para poder asignarle tareas con «- Ejecutor: <nombre o alias>»."""
    path, cfg = _leer_config(datos)
    lista = [x for x in cfg.get("satelites") or [] if x.get("nombre", "").lower() != nombre.lower()]
    lista.append({"nombre": nombre, "alias": list(alias)})
    cfg["satelites"] = lista
    cfg.setdefault("coordinacion", {"remoto": "origin", "intervalo_s": 120})
    _guardar_config(path, cfg)
    return f"Satélite «{nombre}» registrado ({len(lista)} en total). Asígnale tareas con «- Ejecutor: {nombre}»."


def unirse_como_satelite(datos, url, nombre, carpeta=""):
    """Satélite: clona el proyecto (si hace falta) y deja esta copia del harness con rol satélite."""
    if not nombre:
        raise ValueError("falta --nombre: el nombre con el que te registró el principal")
    path, cfg = _leer_config(datos)
    repo = cfg.get("repo") or ""
    if not repo or not os.path.isdir(os.path.join(repo, ".git")):
        repo = os.path.abspath(carpeta or os.path.join(os.path.dirname(os.path.abspath(datos)),
                                                       re.sub(r"\.git$", "", url.rstrip("/\\").split("/")[-1]) or "proyecto"))
        if not os.path.isdir(os.path.join(repo, ".git")):
            r = subprocess.run(["git", "clone", "-q", url, repo], capture_output=True, text=True, encoding="utf-8",
                               errors="replace")
            if r.returncode:
                raise ValueError(f"no se pudo clonar {url}: {(r.stderr or r.stdout).strip()[-200:]}")
    cfg.update(repo=repo, rol="satelite", satelite={"nombre": nombre})
    cfg["coordinacion"] = dict({"remoto": "origin", "intervalo_s": 120, "esperar": True}, **(cfg.get("coordinacion") or {}))
    cfg.pop("satelites", None)
    _guardar_config(path, cfg)
    return (f"Listo: esta copia del harness es el satélite «{nombre}» del proyecto en {repo}. Abre flujo.cmd: revisa "
            f"GitHub cada {cfg['coordinacion']['intervalo_s']:.0f} s y toma lo que el principal te asigne. Define la "
            "verificación del proyecto en config.json si aún no está.")


def _medida(texto):
    """Cuánto se guardó: así se nota si la terminal cortó algo."""
    n = len(texto.strip().splitlines())
    return f"{n} renglón{'es' if n != 1 else ''}, {len(texto.strip())} caracteres".replace("renglónes", "renglones")


def dar_veredicto(base, cfg, tid, decision, motivo, quien="orquestador", avisar=None, ejecutor=None, subir=True,
                  archivos=None):
    """Veredicto sobre una tarea cerrada, escrito en su auditoría existente (nunca en otra). Lo usan
    «flujo.cmd veredicto» (el orquestador) y la tecla v de la interfaz (el usuario). Devuelve una línea.
    Al aceptar, si el supervisor corre la sube él. Si no, se sube aquí; con `subir` en falso, solo queda en la fila."""
    t = base.tarea(tid)
    if not t:
        raise ValueError(f"no existe la tarea {tid}")
    if t["estado"] not in ("por_revisar", "bloqueada", "fallida", "aceptada") and (t["estado"], decision) != ("pendiente", "descarta"):
        raise ValueError(f"{tid} está {t['estado'].replace('_', ' ')}: el veredicto va cuando se cierra")
    if archivos and decision != "corrige":
        raise ValueError("--archivos va con «corrige»: son los que puede tocar la corrección")
    if decision == "corrige" and not motivo.strip():
        raise ValueError("una corrección necesita el motivo: es lo que recibe el ejecutor")
    repo = os.path.abspath(cfg.get("repo") or ".")
    sup_cfg = cfg.get("supervisor") or {}
    rama_base = sup_cfg.get("rama_base") or cfg.get("rama_principal") or "main"
    path = auditoria.ruta(repo, tid)
    if not os.path.exists(path):
        path = auditoria.escribir(base, t, repo, rama_base)
    auditoria.poner_veredicto(path, decision, motivo or "sin motivo", quien)
    cambio = {"acepta": {"estado": "aceptada"}, "descarta": {"estado": "cancelada"},
              "corrige": {"estado": "pendiente", "nota": f"corrección pedida por el {quien}: {motivo}",
                          # al menos dos: con uno solo, un tropiezo de la suite la bloqueaba
                          "max_intentos": max(t.get("max_intentos") or 0, (t.get("intentos") or 0) + 2)}}[decision]
    if ejecutor and decision != "corrige":
        raise ValueError("--ejecutor va con «corrige»: es quien hace la corrección")
    if decision == "corrige":  # aparte de la nota: reasignarla o un corte de cuota no la borra
        base.encargar(tid, motivo, quien)
        if ejecutor:
            cambio["ejecutor"] = ejecutor
        if archivos:
            cambio["archivos"] = archivos
    else:
        base.encargos_atendidos(tid)
    if decision != "acepta":  # ya no hay nada que publicar, ni que retener
        for clave in ("publicar_pendiente", "visto_publicar") + (("retenida",) if decision == "descarta" else ()):
            base.borrar_meta(f"{clave}:{tid}")
    if decision == "acepta" and publicar.lista_para_publicar(cfg, repo)[0]:
        base.poner_meta(f"publicando:{tid}", time.time())  # antes de aceptarla: nadie toma sus archivos mientras sube
        # Y ya en la fila, a nombre de este proceso: si lo cortan antes de terminar (un plazo de la terminal), el supervisor la
        # toma. Antes entraba al final y una orden cortada la dejaba «publicando» sin que nadie la subiera (SXGPC 047).
        _a_la_fila(base, tid, os.getpid())
    base.actualizar(tid, **cambio)
    t = base.tarea(tid)  # la auditoría refleja el estado nuevo; la sección del veredicto se conserva
    base.evento("veredicto", f"{tid}: {auditoria.DECISIONES[decision].lower()} ({quien}) · {motivo}", tid)
    extra, a_la_fila = "", False
    if decision == "acepta" and publicar.lista_para_publicar(cfg, repo)[0] and (not subir or supervisor_atiende(base)):
        a_la_fila = True
    elif decision == "acepta":
        try:
            extra = " · " + publicar_tarea(base, cfg, tid, avisar)
        finally:
            _soltar_fila(base, tid)
    elif decision == "descarta":
        limpiar_remota(base, cfg, tid)
        esperan = [x["id"] for x in base.tareas("pendiente") if tid in (x.get("depende") or [])]
        if esperan:
            extra = f" · OJO: {', '.join(esperan)} dependía(n) de ella y ya no sale(n): «flujo.cmd dependencias»"
    else:
        extra = f" · {_medida(motivo)}" + (f" → {ejecutor}" if ejecutor else "") + (
            f" · archivos: {', '.join(archivos)}" if archivos else "") + _aun_no_sale(base, tid) + aviso_si_no_corre(base)
    try:
        if decision != "acepta" or not base.meta(f"publicada:{tid}"):  # publicada: la que se subió ya es la definitiva
            path = auditoria.escribir(base, base.tarea(tid), repo, rama_base)
    except Exception:
        _soltar_fila(base, tid)  # si no, quedaría a nombre de un proceso vivo (la interfaz) que no la va a subir
        raise
    base.poner_meta(f"auditada:{tid}", repr(base.tarea(tid)["actualizada"]))
    if a_la_fila:  # lo último: desde aquí la puede tomar otro proceso
        antes = [x[0] for x in fila_de_publicacion(base) if x[0] != tid]
        _a_la_fila(base, tid)
        extra = " · en fila para publicar" + (f", detrás de {', '.join(antes)}" if antes else "") + (
            "; la sube el supervisor y no hay que esperarla (si no sube, se avisa)" if supervisor_atiende(base) else "")
    return f"{tid}: {auditoria.DECISIONES[decision].lower()} · {os.path.relpath(path, repo)}{extra}"


def supervisor_atiende(base):
    """¿Hay un supervisor (o la interfaz abierta, aunque no tenga nada en curso) que publique lo que quede en la fila?"""
    return time.time() - float(base.meta("supervisor_atiende") or 0) < 30


def _a_la_fila(base, tid, pid=""):
    """Un lugar en la fila de publicación, el que ya tenía si lo tenía. Sin `pid` no la sube nadie todavía."""
    desde = next((x[1] for x in fila_de_publicacion(base) if x[0] == tid), time.time())
    base.poner_meta(f"publicar_fila:{tid}", json.dumps({"desde": desde, "pid": pid}))


def _soltar_fila(base, tid):
    """Si sigue en la fila a nombre de este proceso, que la pueda subir otro."""
    if any(x[0] == tid and x[2] == os.getpid() for x in fila_de_publicacion(base)):
        _a_la_fila(base, tid)


def _publicacion_vista(base, tid):
    """Quien dio la orden ya leyó por qué no subió: no se le avisa otra vez."""
    motivo = base.meta(f"publicar_pendiente:{tid}")
    if motivo:
        base.poner_meta(f"visto_publicar:{tid}", motivo)


def dar_veredictos(base, cfg, tareas, decision, motivo, ejecutor=None, archivos=None):
    """El mismo veredicto para una o varias, en orden. Un tropiezo con una no detiene a las demás. Primero se registran todos
    y después se publica: si cortan la orden a mitad de una subida, no se pierde ningún veredicto. Imprime una línea por tarea y devuelve los fallos."""
    tareas = list(dict.fromkeys(tareas))
    faltan = [t for t in tareas if not base.tarea(t)]
    if faltan:  # mal escrita: no se hace nada a medias
        raise ValueError(f"no existe la tarea {', '.join(faltan)}")
    fallos = []
    for tid in tareas:
        try:
            print(dar_veredicto(base, cfg, tid, decision, motivo, avisar=lambda t: print(t, flush=True),
                                ejecutor=ejecutor, subir=len(tareas) == 1, archivos=archivos), flush=True)
            if len(tareas) == 1:
                _publicacion_vista(base, tid)
        except ValueError as e:
            fallos.append(str(e))
    if len(tareas) > 1 and not supervisor_atiende(base):
        for tid in tareas:
            if any(x[0] == tid for x in fila_de_publicacion(base)):  # si no, ya subió con una anterior
                print(f"{tid}: {publicar_tarea(base, cfg, tid, lambda t: print(t, flush=True))}", flush=True)
        for tid in tareas:
            _publicacion_vista(base, tid)
    return fallos


def poner_tanda(base, datos, entregas=None, espera=None, al_vaciarse=None, urgentes=None):
    """Cambia lo que se pida de la tanda (rige en segundos, también para el despertador que ya espera) y la describe."""
    from harness.nucleo import ajustes
    cambios = {"entregas": entregas, "espera_max_min": espera, "al_vaciarse": al_vaciarse and al_vaciarse == "si",
               "urgentes": urgentes and urgentes == "si"}
    cambios = {f"orquestador.tanda.{k}": v for k, v in cambios.items() if v is not None}
    if cambios:
        ajustes.poner(datos, cambios)
    cfg = configuracion.cargar(datos)
    ahora = tanda.avance(base, cfg)
    return f"Orquestador: {tanda.describir(cfg)}" + (f"\nAhora: {ahora}" if ahora else "")


def motivos_de_espera(base, cfg):
    """{tarea: por qué no arranca} para las pendientes: lo de la cola (dependencias, archivos) y lo de su ejecutor
    (ocupado o sin cuota). Así se ve por qué dos ejecutores libres no corren a la vez."""
    activas = base.tareas("corriendo", "verificando")
    ocupados = {t.get("asignada"): t["id"] for t in activas if t.get("asignada")}
    cuenta, gastan = {}, {}  # qué cuenta usa cada ejecutor y quiénes la gastan ahora (verificar no gasta)
    for c in (cfg.get("supervisor") or {}).get("ejecutores") or []:
        cuenta[c["nombre"]] = (c.get("proveedor") or c["nombre"]).lower()
    for t in activas:
        if t["estado"] == "corriendo" and t.get("asignada"):
            gastan.setdefault(cuenta.get(t["asignada"]), []).append(t["asignada"])

    def tope_de(e):
        n = ((cfg.get("limites") or {}).get("a_la_vez") or {}).get(cuenta.get(e))
        return n if isinstance(n, int) and not isinstance(n, bool) and n > 0 else 0
    out = {}
    for t in base.tareas("pendiente"):
        motivo = base.motivo_espera(t)
        e = t.get("ejecutor")
        if not motivo and e and base.sin_cuota(e):
            motivo = f"espera a {e}: fuera hasta {base.fuera_hasta(e)}"
        elif not motivo and e and e in ocupados:
            motivo = f"asignada a {e}, que está con {ocupados[e]}"
        elif not motivo and e and tope_de(e) and len(gastan.get(cuenta.get(e), [])) >= tope_de(e):
            motivo = (f"{e} comparte la cuenta «{cuenta[e]}» con {', '.join(gastan[cuenta[e]])} y su límite es {tope_de(e)} a la vez "
                      "(limites.a_la_vez)")
        motivo = motivo or memoria.falta(cfg)
        if motivo:
            out[t["id"]] = motivo
    return out


def aviso_si_no_corre(base):
    """Si el supervisor no está corriendo, lo que se acaba de encolar no arranca solo: se avisa en la misma línea."""
    if time.time() - float(base.meta("supervisor_latido") or 0) < 30:
        return ""
    return " · el supervisor no está corriendo: ábrelo («flujo.cmd») o «flujo.cmd correr» en segundo plano"


def reintentar(base, cfg, tid, motivo, quien="orquestador", prompt=None, intentos=0, desde_cero=False,
               ampliar=0, permiso="", pasos=None, solo_verificar=False, depende=()):
    """Devuelve a la cola una tarea bloqueada o fallida con intentos nuevos: el error fue del orquestador (un prompt
    equivocado, una dependencia, la configuración), no del ejecutor. Con `prompt`, el corregido reemplaza al anterior;
    con `desde_cero`, se descarta lo que dejaron los intentos anteriores; con `solo_verificar`, corre las pruebas sobre lo que
    ya hay en su rama, sin llamar a la IA. En una de comando se corrigen sus `pasos`. `depende` suma tareas a las que ya espera, en
    el mismo cambio que la devuelve a la cola: no alcanza a salir sin ellas. El orquestador tiene un tope por tarea
    («limites.reintentos_orquestador», 2): pasado, la decisión es del usuario (tecla r). El tope de tokens por tarea
    sigue valiendo. Si el harness estaba pausado por intentos seguidos sin avance, la pausa se levanta: su causa era
    este error. Devuelve una línea."""
    t = base.tarea(tid)
    if not t:
        raise ValueError(f"no existe la tarea {tid}")
    if t["estado"] not in ("bloqueada", "fallida") and not (t["estado"] == "pendiente" and prompt):
        raise ValueError(f"{tid} está {t['estado'].replace('_', ' ')}: se reintenta una bloqueada o fallida " + {
            "pendiente": "(a una que no ha salido, «--prompt <archivo>» le cambia el encargo; si está retenida, «soltar» la deja salir)",
            "corriendo": f"(a una en curso, «flujo.cmd nota {tid} \"texto\" --ya» le da el cambio y la relanza con su avance)",
        }.get(t["estado"], "(una por revisar se corrige con «veredicto <tarea> corrige»)"))
    if not motivo.strip():
        raise ValueError("el reintento necesita el motivo: qué estaba mal y qué se corrigió")
    if t["estado"] == "pendiente" and (desde_cero or ampliar or solo_verificar or depende or intentos):
        raise ValueError(f"{tid} está pendiente: «--prompt» solo le cambia el encargo, sin otras opciones")
    if ampliar and (ampliar < 0 or not permiso.strip()):
        raise ValueError("ampliar el tope de una tarea lo decide el usuario: agrega --permiso \"lo que dijo\" (queda en la auditoría)")
    if solo_verificar and (prompt or desde_cero or t["tipo"] == "comando" or not t.get("rama")):
        raise ValueError("--solo-verificar prueba lo que una tarea de IA ya dejó en su rama: no va con --prompt ni --desde-cero")
    if prompt and t["tipo"] == "comando" and not pasos:
        raise ValueError(f"{tid} es de comando: el archivo tiene que traer sus pasos en un bloque ```bash (o una «- Receta:»)")
    malo = revisar_pasos(cfg, pasos or [])
    if malo:
        raise ValueError(f"comando no permitido para el mecánico: «{malo}»")
    comprobar_mec(cfg, pasos or [])
    if t["estado"] == "pendiente":
        return _cambiar_encargo(base, t, motivo, prompt, pasos)
    depende = list(dict.fromkeys([*(t.get("depende") or []), *depende])) if depende else None
    revisar_dependencias(base, tid, depende or [])
    if pasada_de_tope(base, cfg, tid) and not ampliar and not solo_verificar:
        raise ValueError(aviso_de_tope(base, cfg, tid))
    limites = cfg.get("limites") or {}
    hechos = int(base.meta(f"reintentos:{tid}") or 0)
    tope = int(limites.get("reintentos_orquestador", 2) or 0)
    # Contestar una duda o volver a verificar algo que no tuvo turno no es corregir un error propio: no cuenta.
    respuesta = (t.get("nota") or "").startswith((DUDA, SIN_TURNO, SIN_TIEMPO, SIN_MEMORIA)) or solo_verificar
    if quien == "orquestador" and tope and hechos >= tope and not respuesta:
        raise ValueError(f"{tid} ya se reintentó {hechos} veces por el orquestador (tope "
                         "limites.reintentos_orquestador): ahora decide el usuario (tecla r en la interfaz)")
    ampliada = ""
    if ampliar and tope_de_tarea(base, cfg, tid):
        nuevo_tope = max(gasto_de_tarea(base, tid), tope_de_tarea(base, cfg, tid)) + ampliar
        base.poner_meta(f"tope_tarea:{tid}", nuevo_tope)
        ampliada = f" · tope de esta tarea ampliado a {nuevo_tope:,} tokens ({permiso.strip()})".replace(",", " ")
    sup_cfg = cfg.get("supervisor") or {}
    nuevos = intentos or int(sup_cfg.get("max_intentos", 3))
    repo = os.path.abspath(cfg.get("repo") or ".")
    cambio = {"estado": "pendiente", "asignada": None, "max_intentos": (t.get("intentos") or 0) + nuevos,
              "nota": f"reintento ({quien}): {motivo}"}
    if prompt or desde_cero:  # hay trabajo nuevo que hacer: no basta con verificar
        base.borrar_meta(f"solo_verificar:{tid}")
    if solo_verificar:
        base.poner_meta(f"solo_verificar:{tid}", "pedido")
    if depende:
        cambio["depende"] = depende
    if pasos:
        cambio["pasos"] = json.dumps(pasos)
    elif prompt:
        cambio["descripcion"] = prompt
    if desde_cero and t.get("rama"):
        rama = t["rama"]
        for bloque in subprocess.run(["git", "-C", repo, "worktree", "list", "--porcelain"], capture_output=True,
                                     text=True, encoding="utf-8", errors="replace").stdout.split("\n\n"):
            if f"branch refs/heads/{rama}" in bloque:  # un worktree la tiene: se suelta antes de borrarla
                wt = bloque.splitlines()[0].split(" ", 1)[1]
                subprocess.run(["git", "-C", wt, "checkout", "-q", "--detach"], capture_output=True)
        subprocess.run(["git", "-C", repo, "branch", "-D", rama], capture_output=True)
        cambio["rama"] = None
    base.borrar_meta(f"ultimo_fallo:{tid}")  # con lo que se corrigió, el próximo fallo cuenta de nuevo
    if quien == "orquestador" and not solo_verificar:  # su respuesta o su corrección llega aunque la tarea cambie de manos
        base.encargar(tid, motivo, quien)
    base.actualizar(tid, **cambio)
    if quien == "orquestador" and not respuesta:
        base.poner_meta(f"reintentos:{tid}", hechos + 1)
    levantada = ""
    if base.meta("pausa") == "1" and "sin avance" in (base.meta("pausa_motivo") or ""):
        base.poner_meta("pausa", "0")
        base.poner_meta("racha_sin_avance", 0)
        levantada = " · se levanta la pausa por intentos sin avance (su causa era este error)"
    rama_base = sup_cfg.get("rama_base") or cfg.get("rama_principal") or "main"
    path = auditoria.ruta(repo, tid)
    if not os.path.exists(path):
        path = auditoria.escribir(base, t, repo, rama_base)
    detalle = motivo + (" · pasos corregidos" if pasos else " · prompt corregido" if prompt else "") + (
        " · solo verificar" if solo_verificar else "") + (" · desde cero" if desde_cero else "") \
        + (f" · depende de {', '.join(depende)}" if depende else "") \
        + f" · {nuevos} intento(s) nuevo(s)" + ampliada
    auditoria.poner_veredicto(path, "reintenta", detalle, quien)
    auditoria.escribir(base, base.tarea(tid), repo, rama_base)
    base.evento("tarea", f"{tid}: vuelve a la cola ({quien}): {detalle}{levantada}", tid)
    return f"{tid} vuelve a la cola con {nuevos} intento(s) nuevo(s) · motivo: {_medida(motivo)}{levantada}" + ampliada \
        + (" · solo se verifica, sin llamar a la IA" if solo_verificar else _margen(base, cfg, tid)) + _aun_no_sale(base, tid) \
        + aviso_si_no_corre(base) + ("\nPasos nuevos (los corre cmd.exe):\n" + "\n".join(f"  {x}" for x in pasos) if pasos else "")


def _cambiar_encargo(base, t, motivo, prompt, pasos):
    """El encargo nuevo de una que no corre: sigue en su sitio de la cola, con sus intentos, y retenida si lo estaba."""
    tid, campo, valor = t["id"], *(("pasos", json.dumps(pasos)) if pasos else ("descripcion", prompt))
    if not base.x(f"UPDATE tareas SET {campo}=?, actualizada=? WHERE id=? AND estado='pendiente'", (valor, time.time(), tid)).rowcount:
        raise ValueError(f"{tid} acaba de salir: «flujo.cmd nota {tid} \"texto\" --ya» le da el cambio")
    base.borrar_meta(f"solo_verificar:{tid}")  # hay trabajo nuevo que hacer: no basta con verificar
    base.evento("tarea", f"{tid}: {'pasos corregidos' if pasos else 'prompt corregido'} sin moverla de la cola: {motivo}", tid)
    retenida = base.meta(f"retenida:{tid}")
    return f"{tid}: encargo cambiado; sigue en su sitio de la cola" + (
        f", retenida ({retenida}): «flujo.cmd soltar {tid}» la deja salir" if retenida else _aun_no_sale(base, tid)) + (
        "\nPasos nuevos (los corre cmd.exe):\n" + "\n".join(f"  {x}" for x in pasos) if pasos else "")


def revisar_dependencias(base, tid, ids):
    faltan = [x for x in ids if not base.tarea(x)]
    if faltan:
        raise ValueError(f"no existe: {', '.join(faltan)}")
    if tid in base._alcanza(ids):
        raise ValueError(f"{tid} no puede depender de {', '.join(ids)}: se esperarían entre sí")


def poner_dependencias(base, tid, ids):
    """De qué tareas depende una que no ha salido o que se paró (sin nada: de ninguna). Reemplaza las que tenía."""
    t = base.tarea(tid)
    if not t:
        raise ValueError(f"no existe la tarea {tid}")
    if t["estado"] not in QUIETAS:
        raise ValueError(f"{tid} está {t['estado'].replace('_', ' ')}: las dependencias se cambian en una pendiente, bloqueada o fallida")
    revisar_dependencias(base, tid, ids)
    base.actualizar(tid, depende=ids)
    base.evento("tarea", f"{tid}: depende de {', '.join(ids) or 'ninguna'}", tid)
    return f"{tid} depende de {', '.join(ids) or 'ninguna'}" + _sigue_parada(t) + aviso_si_no_corre(base)


QUIETAS = ("pendiente", "bloqueada", "fallida")


def _sigue_parada(t):
    return "" if t["estado"] == "pendiente" else f" · sigue {t['estado']}: «flujo.cmd reintentar {t['id']}» la devuelve a la cola"


def _aun_no_sale(base, tid):
    motivo = base.motivo_espera(base.tarea(tid))
    return f" · OJO: todavía no sale: {motivo}" if motivo else ""


def leer_correccion(cfg, t, texto):
    """(prompt, pasos) de un archivo corregido: un .md de entrada completo, solo su bloque, o el texto tal cual."""
    if t and t["tipo"] == "comando":
        bloque = re.search(BLOQUE_COMANDOS, texto, re.S)
        nombre = re.search(r"^\s*[-*]\s*(?:Receta|Mec)\s*:\s*(\S.*)$", texto, re.M | re.I)
        pasos = [x.strip() for x in bloque.group(1).splitlines() if x.strip() and not x.strip().startswith("#")] if bloque else \
            receta(cfg, nombre.group(1).strip())[0] if nombre else []
        return texto.strip(), pasos
    m = re.search(r"```text\s*\n(.*?)\n```", texto, re.S)
    return (m.group(1) if m else texto).strip(), None


def detener(base, tid, motivo):
    """Detiene una tarea en curso sin perder su avance: queda en la cola, retenida, hasta «soltar»."""
    t = base.tarea(tid)
    if not t:
        raise ValueError(f"no existe la tarea {tid}")
    if t["estado"] == "pendiente":
        return retener(base, tid, motivo)
    if t["estado"] not in dbmod.ACTIVOS:
        raise ValueError(f"{tid} está {t['estado'].replace('_', ' ')}: no hay nada que detener")
    if aviso_si_no_corre(base):
        raise ValueError("el supervisor no está corriendo: ábrelo («flujo.cmd») para detenerla con su avance a salvo")
    base.poner_meta(f"pedido_detener:{tid}", motivo.strip())
    return f"{tid}: se detiene en segundos y queda retenida en la cola con su avance; «flujo.cmd soltar {tid}» la deja seguir"


def _margen(base, cfg, tid):
    """« · le quedan 120 000 tokens de su tope», si ya gastó más de la mitad."""
    tope = tope_de_tarea(base, cfg, tid)
    queda = tope - gasto_de_tarea(base, tid) if tope else 0
    return f" · OJO: le quedan {queda:,} tokens de su tope de {tope:,}".replace(",", " ") if tope and queda < tope / 2 else ""


def retener(base, tid, motivo):
    """La tarea sigue en la cola, pero no se lanza hasta «soltar»."""
    t = base.tarea(tid)
    if not t:
        raise ValueError(f"no existe la tarea {tid}")
    if t["estado"] not in QUIETAS:
        raise ValueError(f"{tid} está {t['estado'].replace('_', ' ')}: se retiene una pendiente, bloqueada o fallida"
                         + (" («flujo.cmd detener» para una en curso)" if t["estado"] in dbmod.ACTIVOS else ""))
    if not motivo.strip():
        raise ValueError("falta el motivo: es lo que se ve en la cola")
    base.poner_meta(f"retenida:{tid}", motivo.strip())
    base.evento("tarea", f"{tid}: retenida ({motivo.strip()})", tid)
    return f"{tid} retenida: no se lanza hasta «flujo.cmd soltar {tid}»" + _sigue_parada(t)


def soltar(base, tid):
    if not base.meta(f"retenida:{tid}"):
        raise ValueError(f"{tid} no está retenida")
    base.borrar_meta(f"retenida:{tid}")
    base.evento("tarea", f"{tid}: ya no está retenida", tid)
    t = base.tarea(tid)
    if t and t["estado"] in ("bloqueada", "fallida"):
        return f"{tid} ya no está retenida" + _sigue_parada(t)
    return f"{tid} vuelve a su lugar en la cola" + _aun_no_sale(base, tid) + aviso_si_no_corre(base)


def agregar_nota(base, tid, texto, reemplaza=False, ya=False):
    """Con `reemplaza`, anula las anteriores. Las que llegan con la tarea empezada (en curso, o con `ya`) abren el prompt. Una nota del orquestador para una tarea que sigue abierta: va en el prompt de su próximo intento, solo en esa
    tarea (instrucciones.md va a todas)."""
    t = base.tarea(tid)
    if not t:
        raise ValueError(f"no existe la tarea {tid}")
    subiendo = ya and t["estado"] == "aceptada" and any(x["id"] == tid for x in base.publicandose())
    if t["estado"] in ("por_revisar", "aceptada", "cancelada") and not subiendo:
        raise ValueError(f"{tid} está {t['estado'].replace('_', ' ')}: ya no tiene otro intento al que darle la nota" + (
            f" (para pedirle un cambio: «flujo.cmd veredicto {tid} corrige»)" if t["estado"] == "por_revisar" else ""))
    if not texto.strip():
        raise ValueError("la nota está vacía")
    previas = [x for k in ("notas", "notas_ya") for x in json.loads(base.meta(f"{k}:{tid}") or "[]")]
    if reemplaza:
        for k in ("notas", "notas_ya"):
            base.borrar_meta(f"{k}:{tid}")
    clave = "notas_ya" if t["estado"] in dbmod.ACTIVOS or (ya and t.get("intentos")) else "notas"
    notas = ([] if reemplaza else previas) + [texto.strip()]
    # En una sola instrucción: dos órdenes a la vez no se pisan.
    base.x("INSERT INTO meta(clave, valor) VALUES(?, json_array(?)) ON CONFLICT(clave) DO UPDATE SET valor=json_insert(valor, '$[#]', ?)",
           (f"{clave}:{tid}", texto.strip(), texto.strip()))
    base.evento("tarea", f"{tid}: nota del orquestador: {texto.strip()}", tid)
    guardada = f"nota guardada ({_medida(texto)}" + (
        f"; reemplaza {len(previas)} anterior(es))" if reemplaza and previas else
        f"; van {len(notas)}, todas le llegan: --reemplaza anula las anteriores)" if len(notas) > 1 else ")")
    if ya and (t["estado"] in dbmod.ACTIVOS or subiendo):
        return f"{tid}: {guardada}"
    if t["estado"] in dbmod.ACTIVOS:
        return (f"{tid}: {guardada}; está en curso, así que solo le llega si hace falta otro intento" + (
            f". Para que le llegue ahora, con su avance: «flujo.cmd nota {tid} --ya»" if t["estado"] == "corriendo" and t["tipo"] == "ia"
            else ""))
    return f"{tid}: {guardada}; le llega en su próximo intento" + (
        " (está bloqueada: «flujo.cmd reintentar» la devuelve a la cola)" if t["estado"] in ("bloqueada", "fallida") else "")


def nota_ya(base, cfg, tid, texto="", reemplaza=False, avisar=lambda texto: None, paso=0.3):
    """«nota --ya»: la nota, y la tarea en curso se detiene y sigue con ella, sin perder su avance. Vuelve cuando el intento nuevo
    ya arrancó. Sin texto, hace llegar las que ya estaban guardadas. La parada y el relanzamiento los hace el supervisor: si
    cortan esta orden, terminan igual."""
    t = base.tarea(tid)
    if not t:
        raise ValueError(f"no existe la tarea {tid}")
    if t["tipo"] == "comando":
        raise ValueError(f"{tid} es de comando: no lee notas. «flujo.cmd detener {tid}» y «flujo.cmd reintentar {tid} \"motivo\" --prompt "
                         f"<archivo>» le cambian los pasos; después, «flujo.cmd soltar {tid}»")
    if texto:
        dicho = agregar_nota(base, tid, texto, reemplaza, ya=True)
    elif bloque_cambios(base, tid):
        dicho = f"{tid}: nota ya guardada"
    else:
        raise ValueError(f"{tid} no tiene notas sin entregar: falta el texto, entre comillas, o --archivo <ruta>")
    t = base.tarea(tid)
    if t["estado"] == "aceptada":
        return f"{dicho} · se está publicando: no se corta. Ya no tiene otro intento: si el cambio hace falta, va en una tarea nueva"
    verificando = (" · está verificando: no se corta. Si no pasa las pruebas, le llega en el siguiente intento; si pasa, pídelo con "
                   f"«flujo.cmd veredicto {tid} corrige»")
    if t["estado"] == "verificando":
        return dicho + verificando
    if t["estado"] not in dbmod.ACTIVOS:
        retenida = base.meta(f"retenida:{tid}")
        return (dicho if texto else f"{dicho}; le llega en su próximo intento") + " · no está en curso" + (
            f", está retenida ({retenida}): «flujo.cmd soltar {tid}» la deja salir" if retenida else "")
    if aviso_si_no_corre(base):
        raise ValueError(dicho + aviso_si_no_corre(base) + ". Sin él no se puede relanzar")
    ya_estaba = _intento_con_cambios(base, tid)
    if ya_estaba:
        return f"{tid}: el intento {ya_estaba['n']}, en curso, ya tiene esa nota"
    base.borrar_meta(f"respuesta_ya:{tid}")
    base.poner_meta(f"pedido_ya:{tid}", "1")
    avisar(f"{dicho} · se detiene a {t.get('asignada') or 'su ejecutor'} para relanzarla con ella…")
    limite, quieta = time.time() + 240, 0
    while time.time() < limite:
        nuevo = _intento_con_cambios(base, tid)
        if nuevo:
            n = int(base.meta(f"conserva_ya:{tid}") or 0)
            return (f"{tid} relanzada (intento {nuevo['n']}) con tu nota; " + (
                f"conserva {n} archivo{'s' if n != 1 else ''} cambiado{'s' if n != 1 else ''}" if n else
                "todavía no había cambiado ningún archivo") + _margen(base, cfg, tid))
        respuesta = base.meta(f"respuesta_ya:{tid}")
        t = base.tarea(tid)
        if respuesta and respuesta.startswith("está verificando"):
            return dicho + verificando
        if respuesta:
            raise ValueError(f"{tid}: nota guardada, pero {respuesta}" + (
                f" (está {t['estado'].replace('_', ' ')})" if respuesta == "ya no está en curso" else ""))
        # Parada y sin que nadie la esté relanzando, dos vistas seguidas: el supervisor no pudo.
        quieta = quieta + 1 if t["estado"] not in dbmod.ACTIVOS and not base.meta(f"cambio_ya:{tid}") \
            and not base.meta(f"pedido_ya:{tid}") else 0
        if quieta >= 2:
            por = ui.motivo_de_pausa(cfg, base)
            por = f"el harness está en pausa ({por})" if por else motivos_de_espera(base, cfg).get(tid) or t.get("nota") or "sin motivo"
            raise ValueError(f"{tid}: se detuvo con su avance y la nota va en su próximo intento, pero todavía no sale: {por}")
        time.sleep(paso)
    raise ValueError(f"{tid}: nota guardada, pero el supervisor no la relanzó en 4 minutos: mira «flujo.cmd cola»")


def _intento_con_cambios(base, tid):
    """El intento que corre ahora mismo, si su prompt ya trae todas las notas que llegaron a mitad de trabajo."""
    ult = (base.intentos(tid) or [None])[-1]
    if not ult or ult.get("fin"):
        return None
    slot = json.loads(base.meta(f"slot:{ult['ejecutor']}") or "{}")
    if slot.get("intento") != ult["id"] or slot.get("parada") or slot.get("fase") != "trabajando":
        return None
    try:
        with open(ult["prompt"], encoding="utf-8") as f:
            return ult if bloque_cambios(base, tid) + "\n\n" in f.read() else None
    except (OSError, TypeError):
        return None


def cambiar_archivos(base, tid, archivos):
    """Corrige los archivos que declaró una tarea que no está corriendo."""
    t = base.tarea(tid)
    if not t:
        raise ValueError(f"no existe la tarea {tid}")
    if t["estado"] not in ("pendiente", "bloqueada", "fallida", "por_revisar"):
        raise ValueError(f"{tid} está {t['estado'].replace('_', ' ')}: los archivos se corrigen antes de que corra (o al pedirle una "
                         "corrección: «veredicto … corrige … --archivos»)")
    # Por revisar no cambia de fecha: para el orquestador no es una entrega nueva.
    base.actualizar(tid, archivos=archivos)
    if t["estado"] == "por_revisar":
        base.x("UPDATE tareas SET actualizada=? WHERE id=?", (t["actualizada"], tid))
    base.evento("tarea", f"{tid}: archivos declarados: {', '.join(archivos)}", tid)
    return f"{tid}: {', '.join(archivos)}"


def listar_cola(base, cfg, todas=False):
    """Un renglón por tarea abierta, con el motivo si no arranca. Las cerradas solo se cuentan, salvo con `todas`."""
    motivos, tareas = motivos_de_espera(base, cfg), base.tareas()
    subiendo = {m["clave"].split(":", 1)[1] for p in ("publicar_pendiente:", "publicar_fila:") for m in base.metas(p)}
    abiertas = [t for t in tareas if todas or t["estado"] not in ("aceptada", "cancelada")
                or (t["estado"] == "aceptada" and t["id"] in subiendo)]
    out = [f"{x['id']}  {x['estado']:<12} {x['intentos']}/{x['max_intentos']}  {x['titulo']}"
           + (f"  ·  {motivos[x['id']]}" if x["id"] in motivos else "")
           + ("  ·  sin terminar de publicar" if x["estado"] == "aceptada" and x["id"] in subiendo else "") for x in abiertas]
    if len(tareas) > len(abiertas):
        out.append(f"{len(tareas) - len(abiertas)} cerrada(s) más: «flujo.cmd cola --todas»")
    return "\n".join(en_pausa(base, cfg) + (out or ["Cola vacía."]))


def limpiar_remota(base, cfg, tid):
    """Una tarea de satélite ya integrada (o descartada): se borra su rama remota, su rama local y su archivo en la
    rama de coordinación. Solo ramas tarea/ que creó el harness; si algo falla, se avisa y no bloquea."""
    d = base.meta(f"remota:{tid}")
    if not d:
        return
    d = json.loads(d)
    repo = os.path.abspath(cfg.get("repo") or ".")
    remoto = (cfg.get("coordinacion") or {}).get("remoto") or "origin"
    ok, out = sat.borrar_rama_remota(repo, d["rama"], remoto)
    if d.get("worktree") and os.path.exists(d["worktree"]):
        subprocess.run(["git", "-C", d["worktree"], "checkout", "-q", "--detach"], capture_output=True)
    subprocess.run(["git", "-C", repo, "branch", "-D", f"tarea/{tid}"], capture_output=True)
    canal = sat.Canal(repo, publicar.carpeta_worktrees(cfg, repo), "principal", remoto, publicar.identidad(repo))
    canal.preparar()
    canal.borrar(f"tareas/{sat.slug(d['satelite'])}/{tid}.md")
    canal.subir(f"{tid}: cerrada")
    base.borrar_meta(f"remota:{tid}")
    base.evento("remoto", f"{tid}: ramas limpias ({d['rama']})" if ok else f"{tid}: no se pudo borrar {d['rama']}: {out[-120:]}",
                tid)


def fila_de_publicacion(base):
    """[(tarea, desde, número de proceso)] de las que se están publicando o esperan su turno, en orden."""
    out = []
    for m in base.metas("publicar_fila:"):
        try:
            d = json.loads(m["valor"])
            out.append((m["clave"].split(":", 1)[1], float(d["desde"]), d["pid"]))
        except (ValueError, KeyError, TypeError):
            continue
    return sorted(out, key=lambda x: x[1])


def publicaciones_cortadas(base):
    """Las aceptadas cuyo proceso murió antes de terminar de publicarlas (se cerró la terminal, venció un plazo)."""
    return ordenar_por_dependencias(base, [t for t, _, pid in fila_de_publicacion(base) if not turno_unico.vive(pid)
                                           and (base.tarea(t) or {}).get("estado") == "aceptada"])


def _turno_de_publicar(base, cfg, repo, tid, avisar):
    """Espera el turno y devuelve el candado (se suelta al cerrarlo). Todas comparten un worktree: dos a la vez se borran
    la unión una a otra. Salen en el orden en que se aceptaron."""
    ruta = os.path.join(publicar.carpeta_worktrees(cfg, repo), "publicar.lock")
    avisado = False
    while True:
        antes = [x for x in fila_de_publicacion(base) if x[0] != tid and turno_unico.vive(x[2])]
        yo = next((x[1] for x in fila_de_publicacion(base) if x[0] == tid), 0)
        antes = [x for x in antes if x[1] < yo]
        f, dice = turno_unico.candado(ruta, tid) if not antes else (None, "")
        if f:
            return f
        if not avisado:
            avisado = True
            primero = antes[0] if antes else (dice, None, None)
            desde = f" (desde {time.strftime('%H:%M', time.localtime(primero[1]))})" if primero[1] else ""
            texto = (f"{tid}: aceptada · en fila para publicar, detrás de {', '.join(x[0] for x in antes) or dice}{desde}; "
                     "se publica sola cuando le toque")
            base.evento("publicando", texto, tid)
            if avisar:
                avisar(texto)
        base.poner_meta(f"publicando:{tid}", time.time())  # sigue viva: sus archivos continúan ocupados
        time.sleep(1)


def _tomar_grupo(base, cfg, repo, tid):
    """[tareas] que se publican con `tid`: las que esperan en la fila sin que nadie las suba, en su orden, hasta «publicar.grupo».
    Con el turno en la mano. Las que van aparte esperan el suyo, y también las que dependen de una que no va en el grupo."""
    tope, fila = publicar.tamano_grupo(cfg), fila_de_publicacion(base)
    elegidas = [tid]
    if tope > 1 and not publicar.va_aparte(cfg, repo, base.tarea(tid)):
        esperan = {x[0] for x in fila}
        for x in ordenar_por_dependencias(base, [x[0] for x in fila if x[0] != tid and not turno_unico.vive(x[2])]):
            t = base.tarea(x)
            if len(elegidas) >= tope:
                break
            if not t or t["estado"] != "aceptada" or any(d in esperan and d not in elegidas for d in t.get("depende") or []):
                continue
            if not publicar.va_aparte(cfg, repo, t):
                elegidas.append(x)
                _a_la_fila(base, x, os.getpid())
        desde = {x[0]: x[1] for x in fila}
        elegidas = ordenar_por_dependencias(base, sorted(elegidas, key=lambda x: desde.get(x, 0)))
    return [base.tarea(x) for x in elegidas]


def ordenar_por_dependencias(base, ids):
    """El mismo orden, con cada tarea después de las que necesita."""
    out = []

    def poner(x, camino=()):
        if x in out or x in camino:
            return
        for d in (base.tarea(x) or {}).get("depende") or []:
            if d in ids:
                poner(d, camino + (x,))
        out.append(x)
    for x in ids:
        poner(x)
    return out


def _cerrar_publicacion(base, cfg, repo, rama_base, tid, ok, texto):
    """Deja anotado cómo terminó y la saca de la fila. Devuelve la línea para quien la pidió."""
    if ok:
        base.poner_meta(f"publicada:{tid}", texto)
        base.borrar_meta(f"publicar_pendiente:{tid}")
        base.evento("publicado", f"{tid}: {texto}", tid)
    else:
        base.poner_meta(f"publicar_pendiente:{tid}", texto)
        base.evento("bloqueo", f"{tid}: aceptada pero sin publicar ({texto}); «flujo.cmd publicar {tid}» la reintenta", tid)
        auditoria.escribir(base, base.tarea(tid), repo, rama_base)
    base.borrar_meta(f"publicar_fila:{tid}")
    base.borrar_meta(f"publicando:{tid}")
    if ok:
        limpiar_remota(base, cfg, tid)
        from harness.nucleo import ramas
        return texto + ramas.tras_publicar(base, cfg, repo, tid)
    return f"sin publicar: {texto}"


def pedir_publicacion(base, cfg, tid):
    """«publicar <tarea>» con el supervisor en marcha: queda en la fila y la sube él. None si no es el caso."""
    t = base.tarea(tid)
    if not t or t["estado"] != "aceptada" or not supervisor_atiende(base) or not publicar.lista_para_publicar(
            cfg, os.path.abspath(cfg.get("repo") or "."))[0] or any(
            x[0] == tid and turno_unico.vive(x[2]) for x in fila_de_publicacion(base)):
        return None
    base.borrar_meta(f"publicar_pendiente:{tid}")
    base.borrar_meta(f"visto_publicar:{tid}")  # si vuelve a fallar por lo mismo, también se avisa
    _a_la_fila(base, tid)
    orden = [x[0] for x in fila_de_publicacion(base)]
    antes = orden[:orden.index(tid)]
    return (f"{tid}: en fila para publicar" + (f", detrás de {', '.join(antes)}" if antes else "")
            + "; la sube el supervisor y no hay que esperarla (si no sube, se avisa)")


def publicar_tarea(base, cfg, tid, avisar=None, en_fila=False):
    """Sube una tarea aceptada al remoto si el proyecto lo activó (pruebas, auditoría y visto bueno ya pasaron), con otras de la
    fila si «publicar.grupo» lo permite. Si se está publicando otra, espera su turno y lo dice al instante (`avisar` recibe el
    texto). Un fallo no se fuerza: queda «sin publicar» con el motivo (pendientes y Para ti) y se reintenta con «flujo.cmd
    publicar <tarea>». Con `en_fila`, solo si sigue en la fila. Devuelve una línea."""
    repo, avisar = os.path.abspath(cfg.get("repo") or "."), avisar or (lambda texto: None)
    t = base.tarea(tid)
    if not t or t["estado"] != "aceptada":
        return f"{tid} no está aceptada: no se publica"
    listo, motivo = publicar.lista_para_publicar(cfg, repo)
    if not listo:
        return f"sin publicar ({motivo})"
    rama_base = (cfg.get("supervisor") or {}).get("rama_base") or cfg.get("rama_principal") or "main"
    p = publicar.config_publicar(cfg)
    fila = {x[0]: x for x in fila_de_publicacion(base)}
    if en_fila and tid not in fila:
        return f"{tid} ya no está en la fila: subió con otras"
    if tid in fila and turno_unico.vive(fila[tid][2]) and not turno_unico.soy(fila[tid][2]):
        return f"{tid} ya se está publicando o espera su turno (proceso {fila[tid][2]})"
    base.poner_meta(f"publicando:{tid}", time.time())
    _a_la_fila(base, tid, os.getpid())
    turno, faltan, suya, alguna = None, [tid], "", False
    try:
        turno = _turno_de_publicar(base, cfg, repo, tid, avisar)
        if not any(x[0] == tid and turno_unico.soy(x[2]) for x in fila_de_publicacion(base)):
            return f"{tid}: la subió otro proceso mientras esperaba"
        tareas = _tomar_grupo(base, cfg, repo, tid)
        faltan = [x["id"] for x in tareas]
        if len(tareas) > 1:
            base.evento("publicando", f"{', '.join(faltan)}: se unen y se prueban juntas, en una sola corrida", tid)
        for x in tareas:
            base.poner_meta(f"publicando:{x['id']}", time.time())
            # La auditoría que viaja ya dice «Publicada»: así la del remoto y la de la carpeta del usuario son la misma.
            base.poner_meta(f"auditada:{x['id']}", repr(x["actualizada"]))
            auditoria.escribir(base, x, repo, rama_base, publicada=f"publicada en {p['remoto']}/{p['rama']}")
        for x, ok, texto in publicar.publicar_grupo(cfg, repo, publicar.carpeta_worktrees(cfg, repo), tareas,
                                                    publicar.identidad(repo), lambda m: base.evento("publicando", m, tid)):
            faltan.remove(x["id"])
            alguna = alguna or ok
            linea = _cerrar_publicacion(base, cfg, repo, rama_base, x["id"], ok, texto)
            if x["id"] == tid:
                suya = linea
            else:
                avisar(f"{x['id']}: {linea}")
    except publicar.EnPausa as e:  # siguen en la fila, con su lugar: las sube el supervisor al reanudar
        texto = f"en pausa ({str(e)[:120] or 'sin motivo'}): sigue en la fila y se publica sola al reanudar"
        for x in faltan:
            auditoria.escribir(base, base.tarea(x), repo, rama_base)
            _a_la_fila(base, x)
            base.borrar_meta(f"publicando:{x}")
            base.evento("publicando", f"{x}: {texto}", x)
        suya = suya or texto
    except Exception as e:  # nadie lee la salida de este proceso: que quede dicho
        for x in faltan:
            linea = _cerrar_publicacion(base, cfg, repo, rama_base, x, False, f"{type(e).__name__}: {str(e)[:200]}")
            suya = linea if x == tid else suya
    finally:  # si lo cortan (Ctrl+C), las que faltan siguen en la fila y las retoma el supervisor
        if turno:
            turno.close()
    if alguna and p.get("avanzar_local"):
        suya += " · " + publicar.avanzar_local(cfg, repo)[1]
    return suya


def poner_grupo(base, datos, n=None, motivo="", aparte=None):
    """Cuántas se publican juntas (lo asigna el orquestador, que sabe cuáles se llevan bien) y qué va siempre aparte."""
    from harness.nucleo import ajustes
    from harness.verificacion import verificar
    if n is not None:
        ajustes.poner(datos, {"publicar.grupo": n})
    if aparte is not None:
        ajustes.poner_lista(datos, "publicar.aparte", aparte)
    cfg = configuracion.cargar(datos)
    tope, solas = publicar.tamano_grupo(cfg), publicar.config_publicar(cfg).get("aparte") or []
    if n is not None or aparte is not None:
        base.evento("publicando", f"Publicación: {_de_cuantas(tope)}" + (f" ({motivo})" if motivo else ""))
    fila = fila_de_publicacion(base)
    suben, esperan = [x[0] for x in fila if turno_unico.vive(x[2])], [x[0] for x in fila if not turno_unico.vive(x[2])]
    out = [f"Publicación: {_de_cuantas(tope)}. Van solas las que cambian el guion de las pruebas"
           + (f" o {', '.join(solas)}" if solas else "")]
    if suben:
        out.append(f"Subiendo: {', '.join(suben)}")
    if esperan:
        corridas, dura = -(-len(esperan) // tope), verificar.duracion_habitual()
        out.append(f"Esperan {len(esperan)}: {', '.join(esperan)} · {corridas} corrida(s) de pruebas o más"
                   + (f", de unos {dura:.0f} min cada una" if dura else ""))
    return "\n".join(out)


def _de_cuantas(tope):
    return "de una en una" if tope == 1 else f"en grupos de hasta {tope}, probados juntos"


def correr_sin_interfaz():
    from harness.nucleo import recarga
    otro = turno_unico.tomar(ui.DATOS)
    if otro:
        print(turno_unico.aviso(otro))
        return 4
    mal = ui.errores_de_config(ui.load_config())
    if mal:
        print(mal)
        return 5
    base = dbmod.abrir(ui.DATOS)
    ultimo = (base.eventos(0, 1) or [{"id": 0}])[-1]["id"]  # antes de crear el supervisor: se ven sus avisos de arranque
    sup = Supervisor(base=base)
    imprimir = lambda e: print(f"{time.strftime('%H:%M:%S', time.localtime(e['ts']))}  {e['texto']}", flush=True)  # noqa: E731
    vig = recarga.Vigilante(sup.datos)
    sup.iniciar()
    ultima_revision = 0.0
    try:
        while not sup.terminado:
            for e in sup.db.eventos(ultimo):
                ultimo = e["id"]
                imprimir(e)
            if time.time() - ultima_revision >= 1:
                ultima_revision = time.time()
                r = vig.revisar()
                if r and r[0] == "error":
                    sup._ev("error", f"Código nuevo con error; sigo con la versión que corre: {r[1]}")
                elif r:
                    sup._ev("actualizacion", f"Harness actualizado ({', '.join(r[1])}): se reinicia en caliente; "
                                             f"{len(sup.ocupados())} ejecutor(es) siguen trabajando")
                    sup.parar(esperar=True)
                    for e in sup.db.eventos(ultimo):
                        imprimir(e)
                    return recarga.REINICIAR
            time.sleep(0.3)
    except KeyboardInterrupt:
        base.poner_meta("supervisor_cerrado", time.time())
        sup.detener_todo("Ctrl+C en la terminal", "salida")
        sup.parar()
        while sup.ocupados():
            sup.paso()
            time.sleep(0.3)
    for e in sup.db.eventos(ultimo):
        imprimir(e)
    base.borrar_meta("supervisor_atiende")  # ya no hay quien publique: un veredicto sube la suya él mismo
    return 0


def _completar_texto(a):
    """El texto de la orden: el escrito, o el de --archivo. También reparte las partes de «veredicto»."""
    campo = "texto" if a.cmd == "nota" else "motivo"
    if a.cmd == "veredicto":
        i = next((i for i, x in enumerate(a.partes) if x in ("acepta", "corrige", "descarta")), 0)
        if not i or len(a.partes) > i + 2:
            raise ValueError("uso: flujo.cmd veredicto <tarea...> acepta|corrige|descarta \"motivo\" (entre comillas), o "
                             "--archivo <ruta>")
        a.tarea, a.decision, a.motivo = a.partes[:i], a.partes[i], (a.partes[i + 1:] or [None])[0]
    if a.cmd == "entrada" or not hasattr(a, "archivo"):  # el de «entrada» es la tarea, no un texto aparte
        return
    if a.archivo:
        if getattr(a, campo):
            raise ValueError("el texto va en la orden o en --archivo, no en los dos")
        if a.archivo == "-":
            texto = sys.stdin.buffer.read().decode("utf-8-sig", "replace")
        else:
            with open(a.archivo, encoding="utf-8-sig") as f:
                texto = f.read()
        if not texto.strip():
            raise ValueError(f"{a.archivo} está vacío")
        setattr(a, campo, texto.replace("\r\n", "\n").strip())
    elif not getattr(a, campo):
        if getattr(a, "ya", False):  # «nota T003 --ya»: hace llegar las que ya están guardadas
            a.texto = ""
            return
        if a.cmd != "asignar":
            raise ValueError(f"falta el {campo}: entre comillas, o --archivo <ruta>")
        a.motivo = "pedido del orquestador"


CUAL_ORDEN = ("Cuál usar: nota = agregar algo; nota --ya = cambiarle algo a una en curso sin que pierda su avance; detener = que pare y "
              "espere; reintentar = una bloqueada o fallida; reintentar --prompt = encargo nuevo para una que no está corriendo.")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    ui.init_terminal()
    if not argv or argv[0] in ("correr", "--sin-interfaz"):
        return correr_sin_interfaz()
    ap = argparse.ArgumentParser(prog="flujo.cmd", description="Cola de tareas del harness.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("tarea", help="agrega una tarea a la cola")
    t.add_argument("titulo")
    t.add_argument("--desc", default="", help="qué hay que hacer y cómo se comprueba")
    t.add_argument("--archivos", nargs="*", default=[], help="archivos o carpetas que toca (sin nada: corre sola)")
    t.add_argument("--ejecutor", default=None, help="a qué ejecutor va (nombre o CLI); sin nada, el primero libre")
    t.add_argument("--modelo", default=None)
    t.add_argument("--esfuerzo", default=None)
    t.add_argument("--prioridad", type=int, default=0)
    e = sub.add_parser("entrada", help="encola una tarea escrita en Markdown (lo mismo que dejarla en entrada/)")
    e.add_argument("archivo")
    g = sub.add_parser("asignar", help="cambia el ejecutor de una tarea; si corre, emergencia: se detiene y su avance "
                                       "pasa al otro")
    g.add_argument("tarea")
    g.add_argument("ejecutor", help="nombre o CLI; «cualquiera» para el que convenga")
    g.add_argument("motivo", nargs="?")
    g.add_argument("--ya", action="store_true", help=argparse.SUPPRESS)  # aceptado; ya es el comportamiento
    rc = sub.add_parser("receta", help="encola una receta de config.json para el mecánico (sin IA)")
    rc.add_argument("nombre", help="una receta, o un mec del proyecto («captura aiz», entre comillas si lleva datos)")
    rc.add_argument("--archivos", nargs="*", default=[])
    rc.add_argument("--depende", nargs="*", default=[])
    st = sub.add_parser("satelite", help="mini harness: registrar un satélite (principal) o unirse como satélite")
    st.add_argument("accion", choices=["registrar", "unirse"])
    st.add_argument("valor", help="registrar: nombre del satélite · unirse: dirección del repositorio")
    st.add_argument("--alias", nargs="*", default=[])
    st.add_argument("--nombre", default="", help="unirse: con qué nombre te registró el principal")
    st.add_argument("--carpeta", default="", help="unirse: dónde clonar el proyecto (por omisión, junto a los datos)")
    pb = sub.add_parser("publicar", help="sube una tarea aceptada al remoto (si la publicación está activa)")
    pb.add_argument("tarea")
    pb.add_argument("--del-supervisor", action="store_true", help=argparse.SUPPRESS)  # nadie lee su salida: si falla, se avisa
    sub.add_parser("pendientes", help="lo que necesita al orquestador: por revisar, bloqueadas, cola vacía")
    sub.add_parser("lecciones", help="las lecciones que propusieron los ejecutores y esperan tu decisión")
    la = sub.add_parser("leccion-aprobar", help="aprueba una lección: va en las instrucciones de cada tarea")
    la.add_argument("n", type=int)
    la.add_argument("--texto", default="", help="la redacción con la que el usuario la aprueba, si la cambió")
    lr = sub.add_parser("leccion-recomendar", help="lo que opina el orquestador de una lección (la decide el usuario)")
    lr.add_argument("n", type=int)
    lr.add_argument("opcion", choices=("aprobar", "descartar"))
    lr.add_argument("motivo", nargs="?")
    ld = sub.add_parser("leccion-descartar", help="descarta una lección propuesta, o retira una aprobada")
    ld.add_argument("n", type=int)
    au = sub.add_parser("auditoria", help="escribe (o reescribe) la auditoría de una tarea y muestra dónde quedó")
    au.add_argument("tarea")
    v = sub.add_parser("veredicto", help="el veredicto del orquestador, escrito en la auditoría que ya existe")
    v.add_argument("partes", nargs="+", metavar="tarea... acepta|corrige|descarta [motivo]",
                   help="una o varias tareas, si la decisión y el motivo son los mismos · acepta (queda aceptada) · corrige "
                        "(vuelve a la cola con el motivo) · descarta")
    v.add_argument("--ejecutor", help="con «corrige»: quién hace la corrección (nombre o CLI), sin otra orden")
    v.add_argument("--archivos", nargs="+", help="con «corrige»: la lista completa de archivos que puede tocar la corrección")
    ri = sub.add_parser("reintentar", help="devuelve a la cola una tarea bloqueada o fallida (el error fue del "
                                           "orquestador: prompt, dependencia, configuración), con intentos nuevos; con --prompt, "
                                           "también cambia el encargo de una pendiente",
                        description="Para una que se PARÓ (bloqueada o fallida) por un error del encargo: vuelve a la cola con intentos "
                                    "nuevos. Con --prompt vale también para una pendiente o retenida: le cambia el encargo entero "
                                    "sin moverla de su sitio. " + CUAL_ORDEN)
    ri.add_argument("tarea")
    ri.add_argument("motivo", nargs="?", help="qué estaba mal y qué se corrigió (queda en la auditoría)")
    ri.add_argument("--prompt", help="archivo con el prompt corregido (un .md de entrada con su bloque text, o texto); en una de "
                                       "comando, sus pasos nuevos en un bloque bash (los corre cmd.exe)")
    ri.add_argument("--solo-verificar", action="store_true", help="el trabajo ya está en su rama: corre las pruebas, sin IA")
    ri.add_argument("--intentos", type=int, default=0, help="intentos nuevos (por omisión, supervisor.max_intentos)")
    ri.add_argument("--ampliar-tope", type=int, default=0, metavar="TOKENS",
                    help="más tokens para ESTA tarea; solo si el usuario lo permitió")
    ri.add_argument("--permiso", default="", help="con --ampliar-tope: lo que dijo el usuario (queda en la auditoría)")
    ri.add_argument("--desde-cero", action="store_true", help="descarta lo que dejaron los intentos anteriores")
    ri.add_argument("--depende", nargs="+", default=[], metavar="TAREA",
                    help="no sale hasta que estén estas tareas (se suman a las que ya espera)")
    de = sub.add_parser("detener", help="detiene una tarea en curso y la deja retenida en la cola, con su avance, hasta «soltar»",
                        description="Para que una tarea en curso PARE y no siga hasta que digas («soltar»). Si solo quieres cambiarle "
                                    "algo y que siga, es «nota --ya». " + CUAL_ORDEN)
    de.add_argument("tarea")
    de.add_argument("motivo", nargs="?", default="pedido del orquestador")
    rt = sub.add_parser("retener", help="una pendiente, bloqueada o fallida no se lanza hasta «soltar»; el motivo queda a la vista")
    rt.add_argument("tarea")
    rt.add_argument("motivo", nargs="?")
    so = sub.add_parser("soltar", help="vuelve a dejar salir una tarea retenida")
    so.add_argument("tarea")
    de = sub.add_parser("dependencias", help="cambia de qué tareas depende una pendiente, bloqueada o fallida (sin nada: de ninguna)")
    de.add_argument("tarea")
    de.add_argument("de", nargs="*")
    nt = sub.add_parser("nota", help="agrega algo al encargo de una tarea abierta: va en su próximo intento, o ahora mismo con --ya",
                        description="Para AGREGAR o cambiar algo de un encargo que sigue valiendo. Sin --ya va en el próximo intento. "
                                    "Con --ya, la que está en curso se detiene, guarda su avance y sigue con la nota (no cuenta como "
                                    "intento fallido); vuelve cuando ya arrancó. " + CUAL_ORDEN)
    nt.add_argument("tarea")
    nt.add_argument("texto", nargs="?")
    nt.add_argument("--ya", action="store_true", help="que le llegue ahora: la detiene y la relanza con su avance (sin texto, hace "
                                                      "llegar las notas ya guardadas). Si verifica o se publica, no la corta")
    nt.add_argument("--reemplaza", action="store_true", help="anula las notas anteriores de esa tarea")
    for x in (g, lr, v, ri, rt, nt):
        x.add_argument("--archivo", help="lee el texto de un archivo («-»: la entrada estándar). Para más de un renglón: "
                                         "flujo.cmd pierde lo que sigue a un salto de línea")
    ar = sub.add_parser("archivos", help="corrige los archivos que declaró una tarea que no está corriendo")
    ar.add_argument("tarea")
    ar.add_argument("archivos", nargs="+")
    sub.add_parser("al-dia", help="avanza la rama de tu carpeta hasta lo publicado (solo si no pisa nada: --ff-only)")
    ea = sub.add_parser("ejecutor-agregar", help="suma un ejecutor al proyecto (rige en segundos, sin detener a nadie)")
    ea.add_argument("nombre")
    ea.add_argument("--cli", required=True)
    ea.add_argument("--modelo", default="")
    ea.add_argument("--esfuerzo", default="")
    ea.add_argument("--copiar-permisos-de", default="", dest="copiar_de", help="parte de los permisos de otro ejecutor (configuración repartida)")
    eq = sub.add_parser("ejecutor-quitar", help="quita un ejecutor que esté libre")
    eq.add_argument("nombre")
    ca = sub.add_parser("cli-agregar", help="declara una CLI de IA nueva con el adaptador genérico")
    ca.add_argument("clave")
    ca.add_argument("--comando", required=True,
                    help='la línea de la CLI con {exe} {modelo} {esfuerzo} {prompt}, p. ej. "{exe} exec {prompt}"')
    ca.add_argument("--nombre", default="")
    ca.add_argument("--exe", default="")
    ca.add_argument("--modelo", default="")
    ca.add_argument("--banner", default="")
    sub.add_parser("ordenar-config", help="reparte config.json: un archivo por ejecutor en ajustes/ (guarda el original)")
    co = sub.add_parser("config", help="la configuración que rige, y de qué archivo sale cada parte")
    co.add_argument("ejecutor", nargs="?", default="")
    cl = sub.add_parser("clave", help="MECAI: claves de API: poner (la escribes en tu terminal, sin verse), lista, probar, quitar")
    cl.add_argument("accion", choices=("poner", "lista", "probar", "quitar"))
    cl.add_argument("proveedor", nargs="?", default="")
    cl.add_argument("--url", default="", help="solo si no es uno de los conocidos, o usa otra dirección")
    aa = sub.add_parser("api-agregar", help="MECAI: suma un ejecutor que trabaja por API, sin CLI (anthropic, gemini, lmstudio...)")
    aa.add_argument("proveedor")
    aa.add_argument("--modelo", required=True, help="«flujo.cmd clave probar <proveedor>» los lista")
    aa.add_argument("--nombre", default="")
    aa.add_argument("--esfuerzo", default="")
    aa.add_argument("--copiar-permisos-de", default="", dest="copiar_de", help="parte de los permisos de otro ejecutor")
    aa.add_argument("--tope-dia", type=int, default=0, help="tokens por día: al llegar, queda fuera hasta mañana")
    aa.add_argument("--url", default="")
    c = sub.add_parser("reactivar", help="vuelve a usar un ejecutor que estaba fuera por falta de cuota")
    c.add_argument("ejecutor")
    rm = sub.add_parser("ramas", help="las ramas de tareas que ya se pueden borrar (con --limpiar, las borra)")
    rm.add_argument("--limpiar", action="store_true", help="borra las aceptadas que ya están enteras en lo publicado")
    rm.add_argument("--descartadas", action="store_true", help="también las de tareas descartadas (su trabajo se pierde)")
    cq = sub.add_parser("cola", help="lista las tareas abiertas")
    cq.add_argument("--todas", action="store_true", help="también las aceptadas y las descartadas")
    en = sub.add_parser("entregas", help="las auditorías y los diffs completos de lo que espera veredicto, en un paso")
    en.add_argument("tareas", nargs="*", help="solo estas (sin nada: todas las que están por revisar)")
    rv = sub.add_parser("relevo", help="escribe RELEVO.md para seguir en una sesión nueva del orquestador")
    rv.add_argument("--notas", help="archivo con lo que solo sabe esta sesión: acuerdos, lo que está a medias, decisiones")
    rv.add_argument("--deshacer", action="store_true", help="vuelve a llamar a la sesión que había entregado el relevo")
    td = sub.add_parser("tanda", help="cada cuántas entregas se llama al orquestador (sin nada: la muestra)")
    td.add_argument("entregas", nargs="?", type=int, help="1 = en cuanto termina cada tarea")
    td.add_argument("--espera", type=float, help="minutos que puede esperar la más antigua")
    td.add_argument("--al-vaciarse", choices=("si", "no"), help="entregar lo que haya si nada puede seguir")
    td.add_argument("--urgentes", choices=("si", "no"), help="lo bloqueado o sin publicar, al momento")
    gr = sub.add_parser("grupo", help="cuántas aceptadas se unen, se prueban y se suben juntas (sin nada: lo muestra)")
    gr.add_argument("n", nargs="?", type=int, help="1 = de una en una")
    gr.add_argument("motivo", nargs="?", default="", help="por qué ese número; queda en los eventos")
    gr.add_argument("--aparte", nargs="*", metavar="PATRON", help="las que cambien estos archivos o carpetas van solas (sin nada: ninguno)")
    ro = sub.add_parser("ronda", help="resumen de una ronda («- Ronda: R3» en las tareas): estado, consumo y auditorías")
    ro.add_argument("nombre")
    sub.add_parser("cuota", help="cuota de cada ejecutor: disponible o hasta cuándo no, último corte y consumo de hoy")
    r = sub.add_parser("respaldar", help="copia consistente de la base (aunque el harness esté corriendo)")
    r.add_argument("destino")
    a = ap.parse_args(argv)
    try:
        _completar_texto(a)
    except (OSError, ValueError) as e:
        sys.exit(str(e))
    cfg = ui.load_config()
    base = dbmod.abrir(ui.DATOS)
    base.compartidos = publicar.compartidos(cfg)
    if (cfg.get("rol") or "").lower() == "satelite":  # sus tareas propias no chocan con los números del principal
        base.poner_meta("prefijo_id", f"S-{sat.slug((cfg.get('satelite') or {}).get('nombre', ''))}-")
    try:
        if a.cmd == "tarea":
            print(base.agregar(a.titulo, a.desc, a.archivos, a.prioridad, resolver_ejecutor(cfg, a.ejecutor),
                               int((cfg.get("supervisor") or {}).get("max_intentos", 3)),
                               modelo=a.modelo, esfuerzo=a.esfuerzo))
        elif a.cmd == "entrada":
            with open(a.archivo, encoding="utf-8") as f:
                t = leer_tarea_md(f.read())
            t["ejecutor"] = resolver_ejecutor(cfg, t.get("ejecutor"))
            print(encolar(base, cfg, t, int((cfg.get("supervisor") or {}).get("max_intentos", 3))))
        elif a.cmd == "asignar":
            t = base.tarea(a.tarea)
            if not t:
                raise ValueError(f"no existe la tarea {a.tarea}")
            nuevo = None if a.ejecutor.lower() == "cualquiera" else resolver_ejecutor(cfg, a.ejecutor)
            if t["estado"] in dbmod.ACTIVOS:  # la tiene el supervisor (interfaz o «correr»): se le deja el pedido
                base.poner_meta(f"pedido_reasignar:{a.tarea}", json.dumps({"ejecutor": nuevo, "motivo": a.motivo},
                                                                          ensure_ascii=False))
                print(f"{a.tarea}: emergencia pedida → {nuevo or 'el que convenga'}; se guarda su avance")
            else:
                if t["estado"] in ("por_revisar", "aceptada", "cancelada"):
                    raise ValueError(f"{a.tarea} ya está {t['estado'].replace('_', ' ')}")
                if t["tipo"] == "ia" and pasada_de_tope(base, cfg, a.tarea):
                    raise ValueError(aviso_de_tope(base, cfg, a.tarea))
                base.actualizar(a.tarea, ejecutor=nuevo,
                                **({"estado": "pendiente"} if t["estado"] in ("bloqueada", "fallida") else {}))
                base.evento("emergencia", f"{a.tarea} reasignada a {nuevo or 'cualquier ejecutor'} ({a.motivo})",
                            a.tarea)
                print(f"{a.tarea} → {nuevo or 'cualquier ejecutor'}")
        elif a.cmd == "auditoria":
            t = base.tarea(a.tarea)
            if not t:
                raise ValueError(f"no existe la tarea {a.tarea}")
            sup_cfg = cfg.get("supervisor") or {}
            print(auditoria.escribir(base, t, os.path.abspath(cfg.get("repo") or "."),
                                     sup_cfg.get("rama_base") or cfg.get("rama_principal") or "main"))
        elif a.cmd == "receta":
            print(encolar(base, cfg, {"titulo": f"Receta {a.nombre}", "tipo": "comando", "receta": a.nombre,
                                      "archivos": a.archivos, "depende": a.depende}))
        elif a.cmd == "satelite":
            print(registrar_satelite(ui.DATOS, a.valor, a.alias) if a.accion == "registrar"
                  else unirse_como_satelite(ui.DATOS, a.valor, a.nombre, a.carpeta))
        elif a.cmd == "publicar":
            pedida = None if a.del_supervisor else pedir_publicacion(base, cfg, a.tarea)
            print(pedida or publicar_tarea(base, cfg, a.tarea, lambda t: print(t, flush=True), en_fila=a.del_supervisor))
            if not a.del_supervisor and not pedida:
                _publicacion_vista(base, a.tarea)
        elif a.cmd == "pendientes":
            print(pendientes(base, cfg, ui.DATOS))
        elif a.cmd == "lecciones":
            print(describir(ui.DATOS))
        elif a.cmd == "leccion-recomendar":
            print(recomendar_leccion(ui.DATOS, a.n, a.opcion, a.motivo))
        elif a.cmd in ("leccion-aprobar", "leccion-descartar"):
            print(decidir_leccion(ui.DATOS, a.n, a.cmd == "leccion-aprobar", getattr(a, "texto", ""),
                                  "flujo.cmd"))
        elif a.cmd == "veredicto":
            fallos = dar_veredictos(base, cfg, a.tarea, a.decision, a.motivo,
                                    resolver_ejecutor(cfg, a.ejecutor) if a.ejecutor else None, a.archivos)
            if fallos:
                raise ValueError("\n".join(fallos))
        elif a.cmd == "ramas":
            from harness.nucleo import ramas
            print(ramas.limpiar(base, cfg, os.path.abspath(cfg.get("repo") or "."), a.limpiar, a.descartadas))
        elif a.cmd == "entregas":
            from harness.nucleo import relevo
            print(relevo.entregas(base, cfg, ui.DATOS, a.tareas))
        elif a.cmd == "relevo":
            from harness.nucleo import relevo
            notas = None
            if a.notas:
                if not os.path.isfile(a.notas):
                    raise ValueError(f"no existe {a.notas}")
                with open(a.notas, encoding="utf-8-sig") as f:
                    notas = f.read()
            print(relevo.deshacer(base) if a.deshacer else relevo.escribir(base, cfg, ui.DATOS, notas))
        elif a.cmd == "tanda":
            print(poner_tanda(base, ui.DATOS, a.entregas, a.espera, a.al_vaciarse, a.urgentes))
        elif a.cmd == "grupo":
            print(poner_grupo(base, ui.DATOS, a.n, a.motivo, a.aparte))
        elif a.cmd == "reintentar":
            prompt = pasos = None
            if a.prompt:
                if not os.path.isfile(a.prompt):
                    raise ValueError(f"no existe {a.prompt}")
                with open(a.prompt, encoding="utf-8") as f:
                    texto = f.read()
                prompt, pasos = leer_correccion(cfg, base.tarea(a.tarea), texto)
            print(reintentar(base, cfg, a.tarea, a.motivo, prompt=prompt, intentos=a.intentos,
                             desde_cero=a.desde_cero, ampliar=a.ampliar_tope, permiso=a.permiso, pasos=pasos,
                             solo_verificar=a.solo_verificar, depende=a.depende))
        elif a.cmd == "detener":
            print(detener(base, a.tarea, a.motivo))
        elif a.cmd == "retener":
            print(retener(base, a.tarea, a.motivo))
        elif a.cmd == "soltar":
            print(soltar(base, a.tarea))
        elif a.cmd == "dependencias":
            print(poner_dependencias(base, a.tarea, a.de))
        elif a.cmd == "nota":
            print(nota_ya(base, cfg, a.tarea, a.texto, a.reemplaza, lambda x: print(x, flush=True)) if a.ya else
                  agregar_nota(base, a.tarea, a.texto, a.reemplaza))
        elif a.cmd == "archivos":
            print(cambiar_archivos(base, a.tarea, a.archivos))
        elif a.cmd == "al-dia":
            ok, texto = publicar.avanzar_local(cfg, os.path.abspath(cfg.get("repo") or "."))
            if not ok:
                raise ValueError(texto)
            print(texto)
        elif a.cmd == "ejecutor-agregar":
            print(agregar_ejecutor(ui.DATOS, a.nombre, a.cli, a.modelo, a.esfuerzo, copiar_de=a.copiar_de))
        elif a.cmd == "ejecutor-quitar":
            print(quitar_ejecutor(ui.DATOS, a.nombre, base))
        elif a.cmd == "cli-agregar":
            import shlex
            print(agregar_cli(ui.DATOS, a.clave, shlex.split(a.comando, posix=os.name != "nt"), a.nombre, a.modelo,
                              a.banner, a.exe))
        elif a.cmd == "ordenar-config":
            guardado, escritos = configuracion.ordenar(ui.DATOS)
            print(f"Configuración repartida y comprobada: rige exactamente lo mismo. Original en {os.path.basename(guardado)}")
            print("\n".join(f"  {x}" for x in escritos))
        elif a.cmd == "config":
            print(configuracion.describir(ui.DATOS, a.ejecutor))
        elif a.cmd == "clave":
            from harness.api import alta
            print(alta.mandar(cfg, a.accion, a.proveedor, a.url))
        elif a.cmd == "api-agregar":
            from harness.api import alta
            print(alta.agregar_api(ui.DATOS, a.proveedor, a.modelo, a.nombre, a.url, a.esfuerzo, a.tope_dia, a.copiar_de))
        elif a.cmd == "reactivar":
            n = resolver_ejecutor(cfg, a.ejecutor)
            confs = (cfg.get("supervisor") or {}).get("ejecutores") or []
            prov = next(((c.get("proveedor") or "").lower() for c in confs if c["nombre"] == n), "")
            juntos = [c["nombre"] for c in confs if prov and (c.get("proveedor") or "").lower() == prov] or [n]
            from harness.nucleo.cuota import mismo_modelo, modelo_del_limite
            modelo = modelo_del_limite((json.loads(base.meta(f"corte:{n}") or "{}")).get("texto", ""))
            if modelo:  # el corte fue de un modelo: vuelven solo los de ese modelo
                modelos = {c["nombre"]: c.get("modelo") or configuracion.conf_de(cfg, c["cli"], c["nombre"]).get("modelo") for c in confs}
                juntos = [x for x in juntos if x == n or mismo_modelo(modelo, modelos.get(x))]
            for x in juntos:  # el mismo proveedor vuelve para todos
                base.poner_sin_cuota(x, 0)
            base.evento("cuota", f"{', '.join(juntos)} reactivado a mano")
            print(f"{', '.join(juntos)} vuelve a recibir tareas")
        elif a.cmd == "cuota":
            print(estado_cuota(base, cfg))
        elif a.cmd == "ronda":
            if not any(t.get("ronda") == a.nombre for t in base.tareas()):
                raise ValueError(f"no hay tareas en la ronda «{a.nombre}»")
            sup_cfg = cfg.get("supervisor") or {}
            print(auditoria.escribir_ronda(base, a.nombre, os.path.abspath(cfg.get("repo") or "."),
                                           sup_cfg.get("rama_base") or cfg.get("rama_principal") or "main"))
    except ValueError as e:
        sys.exit(str(e))
    if a.cmd in ("tarea", "entrada", "asignar", "reactivar", "auditoria", "veredicto", "ejecutor-agregar",
                 "ejecutor-quitar", "cli-agregar", "pendientes", "lecciones", "leccion-aprobar", "leccion-descartar",
                 "leccion-recomendar", "clave", "api-agregar", "ordenar-config", "config", "receta", "publicar", "satelite", "cuota", "ronda", "reintentar",
                 "nota", "archivos", "al-dia", "retener", "soltar", "detener", "dependencias", "tanda", "grupo", "entregas", "relevo", "ramas"):
        return 0
    elif a.cmd == "cola":
        print(listar_cola(base, cfg, a.todas))
    elif a.cmd == "respaldar":
        print(base.respaldar(a.destino))
    return 0


if __name__ == "__main__":
    sys.exit(main())
