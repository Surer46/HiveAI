"""Para que el orquestador gaste menos: ver toda la tanda en un paso, y pasar a una sesión nueva sin perder nada.

Cada paso suyo vuelve a leer toda su conversación, así que su gasto es «pasos por tamaño de la conversación»:

  flujo.cmd entregas [tareas...]       las auditorías y los diffs completos de lo que espera su veredicto, juntos
                                       (estado/entregas.md). Si no cabe en una salida, dice qué renglones leer de cada tarea. Un
                                       diff enorme (orquestador.max_diff) no se copia: su lista de archivos y cómo verlo.
  flujo.cmd relevo [--notas <archivo>] escribe RELEVO.md: lo que la base sabe (pendientes, cola, ronda, decisiones) y las
                                       notas que solo conoce esta sesión. La sesión que lo corre deja de ser llamada.
"""
import json
import os
import re
import subprocess
import tempfile
import threading
import time

from harness.comun import ui
from harness.nucleo import auditoria, publicar, tanda
from harness.nucleo.lecciones import aprobadas

MAX_SALIDA = 25000  # caracteres que se imprimen; una salida más larga la cortaría la herramienta del orquestador
MAX_DIFF = 200000   # caracteres del diff de una tarea; más que eso no se revisa leyéndolo de corrido
MAX_ARCHIVOS = 200
NOTAS = "## Notas del orquestador"
SIN_NOTAS = ("_Sin notas. Lo acordado con el usuario, lo que está a medias y lo que no se ve en la base se agrega con "
             "«flujo.cmd relevo --notas <archivo>»._")
RE_ORDEN = re.compile(r"flujo(?:\.cmd|\.py)?[\"']*\s+relevo\b(?!\s+--deshacer)", re.I)


# ----------------------------------------------------------------------------------------------- entregas
def max_diff(cfg):
    """Caracteres del diff de una tarea que se copian en «entregas» (orquestador.max_diff). 0: sin tope."""
    orq = cfg.get("orquestador")
    n = orq.get("max_diff", MAX_DIFF) if isinstance(orq, dict) else MAX_DIFF
    return n if isinstance(n, int) and not isinstance(n, bool) and n >= 0 else MAX_DIFF


def _diff(repo, desde, rama, tope):
    """El diff completo o, si pasa de `tope` caracteres, sus archivos y la orden para verlo."""
    orden = ["git", "-C", repo, "-c", "core.quotepath=false", "diff", "--no-color", "--no-ext-diff"]
    rango, error = f"{desde}...{rama}", tempfile.TemporaryFile()
    try:
        with error, subprocess.Popen(orden + [rango], stdout=subprocess.PIPE, stderr=error) as p:
            reloj = threading.Timer(120, p.kill)
            reloj.start()
            try:  # no se lee más de lo que cabe: uno de un millón de renglones no llega a la memoria
                crudo = p.stdout.read(tope * 4 + 1) if tope else p.stdout.read()
                texto = crudo.decode("utf-8", "replace").replace("\r\n", "\n")
                largo = bool(tope) and (len(crudo) > tope * 4 or len(texto) > tope)
                if largo:
                    p.kill()
                cod = p.wait()
            finally:
                reloj.cancel()
            error.seek(0)
            dijo = error.read().decode("utf-8", "replace").strip()[-300:]
        if cod and not largo:
            return f"NO SE PUDO LEER EL DIFF: {dijo or 'tardó demasiado'} (míralo con «git diff {rango}»)"
        if not largo:
            return texto.rstrip() or f"Sin cambios respecto de {desde}."
        r = subprocess.run(orden + ["--numstat", rango], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    except (OSError, subprocess.SubprocessError) as e:
        return f"NO SE PUDO LEER EL DIFF ({type(e).__name__}): míralo con «git diff {rango}»"
    archivos = [x.split("\t", 2) for x in r.stdout.splitlines() if x.count("\t") >= 2]
    return "\n".join([f"NO SE COPIA: pasa de {tope:,} caracteres (orquestador.max_diff).".replace(",", " ")
                      + f" Son {len(archivos)} archivo(s). Para verlo:",
                      f"  git diff {rango} -- <archivo>", "", "  agregadas  quitadas  archivo"]
                     + [f"  {a:>9}  {q:>8}  {f}" for a, q, f in archivos[:MAX_ARCHIVOS]]
                     + ([f"  … y {len(archivos) - MAX_ARCHIVOS} más: git diff --stat {rango}"] if len(archivos) > MAX_ARCHIVOS else []))


def entregas(base, cfg, datos, ids=()):
    """Escribe estado/entregas.md y devuelve lo que se imprime: todo, o el índice si es largo."""
    repo = os.path.abspath(cfg.get("repo") or ".")
    rama_base = publicar.base_del_cambio(cfg, repo)
    if ids:
        ts = [base.tarea(x) for x in dict.fromkeys(ids)]
        faltan = [x for x, t in zip(dict.fromkeys(ids), ts) if not t]
        if faltan:
            raise ValueError(f"no existe la tarea {', '.join(faltan)}")
    else:
        nuevas, avisadas = tanda.por_revisar(base)
        ts = avisadas + nuevas
    if not ts:
        return "Nada por revisar."
    renglones, indice = [], []
    for t in ts:
        desde = len(renglones) + 1
        path = auditoria.ruta(repo, t["id"])
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                texto = f.read()
        else:
            texto = auditoria.armar(base, t, repo, rama_base)
        rama = t.get("rama") or f"tarea/{t['id']}"
        desde_git = auditoria._desde(repo, rama_base, rama)
        renglones += texto.rstrip().splitlines() + ["", f"## Diff completo de {t['id']} ({desde_git}...{rama})", ""]
        renglones += _diff(repo, desde_git, rama, max_diff(cfg)).split("\n") + ["", "=" * 100, ""]
        indice.append((t, desde, len(renglones)))
    destino = os.path.join(datos, "estado", "entregas.md")
    os.makedirs(os.path.dirname(destino), exist_ok=True)
    todo = "\n".join(renglones) + "\n"
    with open(destino, "w", encoding="utf-8", newline="\n") as f:
        f.write(todo)
    tanda.marcar(base, [t for t in ts if t["estado"] == "por_revisar"])  # ya las tiene: no cuentan para otra tanda
    cierre = "Veredicto: «flujo.cmd veredicto <tarea...> acepta|corrige|descarta \"motivo\"»"
    if len(todo) <= MAX_SALIDA:
        return todo + cierre
    return "\n".join([f"{len(ts)} tarea(s), {len(renglones)} renglones en {destino}. No cabe entero aquí: lee cada parte."]
                     + [f"  renglones {a} a {b}  ·  {t['id']}  {t['titulo']}" for t, a, b in indice] + [cierre])


# ----------------------------------------------------------------------------------------------- relevo
def ruta(datos):
    return os.path.join(datos, "RELEVO.md")


def _notas_previas(datos):
    try:
        with open(ruta(datos), encoding="utf-8") as f:
            texto = f.read()
    except OSError:
        return ""
    notas = texto.partition("\n" + NOTAS)[2].partition("\n")[2].strip()
    return "" if notas == SIN_NOTAS else notas


def escribir(base, cfg, datos, notas=None):
    """Escribe RELEVO.md y deja listo el cambio de sesión. Sin `notas`, conserva las del relevo anterior. Devuelve un texto."""
    from harness.nucleo.comandos import estado_cuota, listar_cola, pendientes
    if notas is not None and not notas.strip():
        raise ValueError("el archivo de notas está vacío")
    previas = _notas_previas(datos)
    cuerpo = notas.strip() if notas is not None else previas
    hora = lambda ts: time.strftime("%d/%m %H:%M", time.localtime(ts))  # noqa: E731
    veredictos = base.q("SELECT ts, texto FROM eventos WHERE tipo='veredicto' ORDER BY id DESC LIMIT 15")[::-1]
    pausa = ui.motivo_de_pausa(cfg, base)
    lineas = [f"# Relevo del orquestador · {cfg.get('proyecto', '')}", "",
              f"_Escrito por «flujo.cmd relevo» el {time.strftime('%Y-%m-%d %H:%M')}. Es una foto: lo de ahora lo dice "
              "«flujo.cmd pendientes»._", "",
              "## Para empezar", "",
              "1. Eres el orquestador de este proyecto. Las reglas: las del repositorio (`AGENTS.md` o `CLAUDE.md`) y "
              f"`{os.path.join(ui.HERE, 'docs', 'flujo-autonomo.md')}`.",
              "2. Lee las notas del final: es lo que la base no sabe.",
              "3. Corre `flujo.cmd pendientes` y sigue desde ahí.", "",
              "## Pendiente", "", "```", pendientes(base, cfg, datos), "```", "",
              "## Cola abierta", "", "```", listar_cola(base, cfg), "```", "",
              "## Últimos veredictos", ""]
    lineas += [f"- {hora(v['ts'])} · {' '.join(v['texto'].split())}" for v in veredictos] or ["Ninguno."]
    lineas += ["", "## Ejecutores", "", "```", estado_cuota(base, cfg), "```", "",
               f"- Se llama al orquestador: {tanda.describir(cfg)}",
               f"- Lecciones aprobadas que ya van en cada prompt: {len(aprobadas(datos))}"]
    if pausa:
        lineas.append(f"- EN PAUSA: {pausa}")
    lineas += ["", NOTAS, "", cuerpo or SIN_NOTAS]
    with open(ruta(datos) + ".tmp", "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lineas) + "\n")
    ui.reemplazar(ruta(datos) + ".tmp", ruta(datos))
    base.poner_meta("relevo", time.time())  # suelta al despertador que espera y retira a la sesión que lo pidió
    aviso = ("" if notas is not None else
             "\nCon las notas del relevo anterior: si algo cambió, vuelve a correrlo con --notas." if previas else
             "\nOJO: va sin notas. Escribe en un archivo lo acordado con el usuario, lo que está a medias y por qué, y lo que "
             "no conviene repetir, y corre «flujo.cmd relevo --notas <archivo>».")
    return (f"Relevo en {ruta(datos)}.{aviso}\nEl usuario abre una sesión nueva en la misma carpeta y escribe: "
            f"«Toma el relevo: lee {ruta(datos)}». A esta sesión ya no se la llama («flujo.cmd relevo --deshacer» lo revierte).")


def deshacer(base):
    for m in base.metas("sesion_retirada:"):
        base.borrar_meta(m["clave"])
    base.borrar_meta("relevo")
    return "Listo: se vuelve a llamar a la sesión anterior. Si ya abriste otra, quédate con una sola."


def retirada(base, hook):
    """¿La sesión de este hook entregó el relevo? Se reconoce porque fue ella la que corrió el comando: el hook que sigue a
    esa orden trae su texto y el identificador de la sesión."""
    sesion = str(hook.get("session_id") or "")
    if not sesion:
        return False
    orden = json.dumps(hook.get("tool_input") or {}, ensure_ascii=False).replace('\\"', '"')
    hace = time.time() - float(base.meta("relevo") or 0)
    if hace < 120 and RE_ORDEN.search(orden):
        base.poner_meta(f"sesion_retirada:{sesion}", time.time())
    return base.meta(f"sesion_retirada:{sesion}") is not None

