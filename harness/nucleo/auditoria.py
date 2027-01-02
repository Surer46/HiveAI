"""Auditoría automática de cada tarea: la arma el harness, no el modelo.

Cuando una tarea queda «por revisar», «bloqueada» o «aceptada», el supervisor escribe en el repo del proyecto
Auditorias/auditoria-<fecha>-<tarea>.md con lo que ya sabe la base y git:
  estado y motivo, rama y commit, intentos (quién, modelo, resultado, duración, consumo o «no reportado»,
  verificación), cambios (git diff --stat contra lo publicado, o la rama base si no se publica), permisos negados, la entrega del ejecutor
  (DECISIÓN, DUDA, PENDIENTE) y los prompts enviados.
El orquestador no crea otra auditoría ni reescribe esta: su veredicto va en la última sección con
«flujo.cmd veredicto <tarea> acepta|corrige|descarta "motivo"», que la edita en su lugar (y acumula los veredictos
si hubo correcciones). Al regenerarse la auditoría, esa sección se conserva.
"""
import datetime
import glob
import json
import os
import re
import subprocess

from harness.api import medidas

VEREDICTO = "## Veredicto del orquestador"
SIN_VEREDICTO = "_Pendiente: el orquestador escribe aquí si acepta, pide corrección o descarta, y por qué._"
MAX_DIFF = 60  # renglones del git diff --stat


def _git(cwd, *args):
    try:
        r = subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=30)
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


_integradas = {}  # repo -> (punta de la base, {punta de una rama ya unida: dónde estaba la base justo antes})


def _desde(repo, rama_base, rama):
    """El punto contra el que se ve lo que hizo `rama`: la base o, si ya la tiene unida (entonces no habría diferencia), la base
    justo antes de unirla."""
    punta, base = _git(repo, "rev-parse", "-q", "--verify", f"{rama}^{{commit}}"), _git(repo, "rev-parse", "-q", "--verify", rama_base)
    if not punta or not base:
        return rama_base
    if _integradas.get(repo, ("",))[0] != base:  # una lectura de la historia para todas las de la ronda
        unidas = {}
        for x in _git(repo, "log", "--first-parent", "--merges", "--format=%P", base).splitlines():
            antes, *ramas = x.split()
            for r in ramas:
                unidas.setdefault(r, antes)
        _integradas[repo] = (base, unidas)
    return _integradas[repo][1].get(punta, rama_base)


def cambio(db, tarea, repo, rama_base="main"):
    """El «git diff --stat» de la tarea; el último renglón es el resumen. "" si no cambió nada. El de una cerrada se guarda: no
    vuelve a cambiar, y la ronda lo pide por cada una de sus tareas cada vez que se cierra otra (SXGPC 050)."""
    rama, clave = tarea.get("rama") or f"tarea/{tarea['id']}", f"cambio:{tarea['id']}"
    punta = _git(repo, "rev-parse", "-q", "--verify", f"{rama}^{{commit}}")
    guardado = json.loads(db.meta(clave) or "{}")
    cerrada = tarea["estado"] in ("aceptada", "cancelada")
    if guardado and (not punta or (cerrada and guardado["cerrada"] and guardado["punta"] == punta)):
        return guardado["stat"]  # sin la rama (ya se limpió), lo último que se supo
    partes = _git(repo, "diff", "--stat", f"{_desde(repo, rama_base, rama)}...{rama}").splitlines() if punta else []
    if len(partes) > MAX_DIFF:
        partes = partes[:MAX_DIFF - 1] + [f"… {len(partes) - MAX_DIFF} renglones más", partes[-1]]
    stat = "\n".join(partes)
    if stat:
        db.poner_meta(clave, json.dumps({"punta": punta, "cerrada": cerrada, "stat": stat}, ensure_ascii=False))
    return stat


def _miles(n):
    return "no reportado" if n is None else f"{n:,}".replace(",", " ")


def _dur(s):
    if s is None:
        return "—"
    s = int(s)
    return f"{s // 60} min {s % 60:02d} s" if s >= 60 else f"{s} s"


def _celda(t):
    return str(t or "").replace("|", "\\|").replace("\n", " ")


def ruta(repo, tarea):
    """La auditoría de esa tarea si ya existe (se reescribe la misma), o una nueva con la fecha de hoy."""
    carpeta = os.path.join(repo, "Auditorias")
    previas = sorted(glob.glob(os.path.join(carpeta, f"auditoria-*-{tarea}.md")))
    return previas[-1] if previas else os.path.join(carpeta, f"auditoria-{datetime.date.today().isoformat()}-{tarea}.md")


def rutas(repo):
    """{tarea: su auditoría} de todas, con una sola lectura de la carpeta. ruta() la recorre entera por cada tarea: con cientos,
    la interfaz gastaba dos tercios de un núcleo en eso (SXGPC 048)."""
    carpeta, out = os.path.join(repo, "Auditorias"), {}
    try:
        nombres = sorted(os.listdir(carpeta))
    except OSError:
        return out
    for x in nombres:
        m = re.fullmatch(r"auditoria-\d{4}-\d\d-\d\d-(.+)\.md", x)
        if m:
            out[m.group(1)] = os.path.join(carpeta, x)
    return out


def veredicto_previo(path):
    try:
        with open(path, encoding="utf-8") as f:
            texto = f.read()
    except OSError:
        return None
    i = texto.find(VEREDICTO)
    return texto[i + len(VEREDICTO):].strip() if i >= 0 else None


def armar(db, tarea, repo, rama_base="main", publicada=""):
    """Texto de la auditoría de una tarea (dict de db.tarea). `publicada`: se está por subir y la copia que viaja al
    remoto ya lo dice (si la subida falla, se reescribe)."""
    tid = tarea["id"]
    intentos = db.intentos(tid)
    estado = tarea["estado"]
    titulo_estado = {"por_revisar": "por revisar (pruebas en verde)", "aceptada": "aceptada",
                     "bloqueada": "no aceptada: bloqueada, pasa a «Para ti»",
                     "fallida": "no aceptada: fallida", "cancelada": "descartada por el orquestador",
                     "pendiente": "de vuelta en la cola para una corrección"}.get(estado, estado)
    rama = tarea.get("rama") or f"tarea/{tid}"
    commit = _git(repo, "log", "-1", "--format=%h %s", rama)
    lineas = [f"# Auditoría {tid}: {tarea['titulo']}", "",
              "_Escrita por el harness con los datos de la base y de git; el orquestador solo agrega su veredicto._",
              "",
              f"- **Estado:** {titulo_estado}"]
    if tarea.get("nota") and estado != "por_revisar":
        lineas.append(f"- **Motivo:** {tarea['nota']}")
    # Sin el commit (queda en la base): así el texto que se sube es el mismo que queda en la carpeta del usuario.
    publicada = re.sub(r" \([0-9a-f]+\)$", "", publicada or db.meta(f"publicada:{tid}") or "")
    sin_publicar = db.meta(f"publicar_pendiente:{tid}")
    if publicada:
        lineas.append(f"- **Publicada:** {publicada}")
    elif sin_publicar:
        lineas.append(f"- **Sin publicar:** {sin_publicar}")
    lineas += [f"- **Rama:** `{rama}`" + (f" · último commit `{commit}`" if commit else ""),
               f"- **Archivos declarados:** {', '.join(tarea.get('archivos') or []) or 'ninguno (corrió sola)'}",
               f"- **Asignada a:** {tarea.get('ejecutor') or 'el primer ejecutor libre'}"]
    if intentos:
        ini = min(i["inicio"] for i in intentos if i.get("inicio"))
        fin = max((i["fin"] or i["inicio"]) for i in intentos)
        reportados = [i["total"] for i in intentos if i["total"] is not None]
        sin = sum(1 for i in intentos if i["total"] is None and i.get("fin"))
        lineas += [f"- **Intentos:** {len(intentos)} de {tarea.get('max_intentos')} permitidos",
                   f"- **Duración:** {_dur(fin - ini)} de principio a fin · trabajo de los ejecutores "
                   f"{_dur(sum(i['duracion_s'] or 0 for i in intentos))}",
                   f"- **Consumo:** {_miles(sum(reportados)) if reportados else 'no reportado'} tokens"
                   + (f" · {sin} intento(s) sin reportar" if sin else "")]
    lineas += ["", "## Intentos", "",
               "| # | Ejecutor | Modelo · esfuerzo | Resultado | Duración | Tokens | Verificación |",
               "|---|---|---|---|---|---|---|"]
    for i in intentos:
        verif = (i.get("verificacion") or "—").splitlines()[0]
        tokens = _miles(i["total"])
        if i["total"] is not None:
            tokens += (f" (entrada {_miles(i['entrada'])} · salida {_miles(i['salida'])} · razonamiento "
                       f"{_miles(i['razonamiento'])} · caché {_miles(i['cache'])})")
        lineas.append(f"| {i['n']} | {_celda(i['ejecutor'])} ({i['cli']}) | {_celda(i['modelo'] or '—')} · "
                      f"{_celda(i['esfuerzo'] or '—')} | {_celda(i['estado'])} | {_dur(i['duracion_s'])} | {tokens} | "
                      f"{_celda(verif)} |")
    if not intentos:
        lineas.append("| — | no llegó a correr | | | | | |")

    for i in intentos:
        m = medidas.medir(i["log"]) if (i.get("cli") or "").startswith("api-") and i.get("log") else None
        if m:
            lineas += ["", f"- Intento {i['n']}, por API: {m['peticiones']} peticiones · contexto máximo "
                           f"{_miles(m['contexto'])} tokens · " + (
                               f"{m['fallos']} fallo(s) de caché, que reenviaron {_miles(m['reenviado'])} tokens"
                               if m["fallos"] else "sin fallos de caché")]
    lineas += ["", "## Cambios", ""]
    stat = cambio(db, tarea, repo, rama_base)
    if stat:
        lineas += ["```", stat, "```"]
    else:
        lineas.append(f"Sin commits en `{rama}` respecto de `{rama_base}`.")

    ult = next((i for i in reversed(intentos) if i.get("verificacion")), None)
    lineas += ["", "## Verificación", ""]
    lineas += (["```", ult["verificacion"].strip(), "```"] if ult else ["No se llegó a verificar."])

    negados = [(i["n"], x) for i in intentos for x in i.get("negados") or []]
    lineas += ["", "## Permisos negados y comandos cortados", ""]
    lineas += [f"- Intento {n}: `{_celda(x.get('accion'))}` — {_celda(x.get('motivo'))}" for n, x in negados] \
        or ["Ninguno."]

    alertas = [(i["n"], x) for i in intentos for x in i.get("alertas") or []]
    guiones = [(n, x) for n, x in alertas if x.startswith("mec ")]
    alertas = [x for x in alertas if x not in guiones]
    if guiones:
        lineas += ["", "## Guiones protegidos que la tarea cambió (revísalo)", "",
                   "_Un mec los usa para medir o comprobar: si la tarea los cambió, su «OK» puede no valer._", ""]
        lineas += [f"- Intento {n}: {_celda(x)}" for n, x in guiones]
    if alertas:  # sin esta sección cuando no hay nada: las auditorías anteriores no cambian
        lineas += ["", "## Código que abre otros programas (revísalo)", "",
                   "_Así se rodea una negativa de permisos. Si la tarea no lo necesitaba, no se acepta así._", ""]
        lineas += [f"- Intento {n}: {_celda(x)}" for n, x in alertas]

    entrega = next((i["entrega"] for i in reversed(intentos) if i.get("entrega")), {})
    lineas += ["", "## Entrega del ejecutor", ""]
    if entrega:
        lineas += [f"- **DECISIÓN:** {entrega.get('decision', '—')}", f"- **DUDA:** {entrega.get('duda', '—')}",
                   f"- **PENDIENTE:** {entrega.get('pendiente', '—')}"]
    else:
        lineas.append("El ejecutor no dejó DECISIÓN, DUDA ni PENDIENTE.")

    lineas += ["", "## Prompts y registros", ""]
    for i in intentos:
        prompt = os.path.relpath(i["prompt"], repo) if i.get("prompt") else "—"
        lineas.append(f"- Intento {i['n']}: prompt `{prompt.replace(os.sep, '/')}` · registro "
                      f"`{os.path.basename(i['log']) if i.get('log') else '—'}`")
    return "\n".join(lineas) + "\n"


def duplicadas(repo, tarea):
    """Más de una auditoría para la misma tarea (alguien creó otra en vez de editar la existente)."""
    return sorted(glob.glob(os.path.join(repo, "Auditorias", f"auditoria-*-{tarea}.md")))


DECISIONES = {"acepta": "Aceptada", "corrige": "Pide corrección", "descarta": "Descartada",
              "reintenta": "Reintento"}  # «reintenta»: flujo.cmd reintentar (una bloqueada vuelve a la cola)


def poner_veredicto(path, decision, texto, quien="orquestador"):
    """Agrega el veredicto a la sección final de la auditoría existente (sin crear otro archivo)."""
    with open(path, encoding="utf-8") as f:
        actual = f.read()
    i = actual.find(VEREDICTO)
    cuerpo = actual[:i].rstrip() if i >= 0 else actual.rstrip()
    previo = (actual[i + len(VEREDICTO):].strip() if i >= 0 else "").replace(SIN_VEREDICTO, "").strip()
    ahora = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    nuevo = f"- **{DECISIONES[decision]}** ({ahora}, {quien}): " + texto.strip().replace("\n", "\n  ")
    seccion = (previo + "\n" + nuevo).strip()
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"{cuerpo}\n\n{VEREDICTO}\n\n{seccion}\n")


def escribir(db, tarea, repo, rama_base="main", publicada=""):
    """Escribe (o reescribe) la auditoría conservando el veredicto del orquestador. Devuelve la ruta. Si la tarea es
    de una ronda, pone al día también el resumen de la ronda."""
    path = ruta(repo, tarea["id"])
    previo = veredicto_previo(path)
    texto = armar(db, tarea, repo, rama_base, publicada) + f"\n{VEREDICTO}\n\n{previo or SIN_VEREDICTO}\n"
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(texto)
    if tarea.get("ronda"):
        escribir_ronda(db, tarea["ronda"], repo, rama_base)
    return path


def ruta_ronda(repo, ronda):
    carpeta = os.path.join(repo, "Auditorias")
    previas = sorted(glob.glob(os.path.join(carpeta, f"ronda-*-{ronda}.md")))
    return previas[-1] if previas else os.path.join(carpeta, f"ronda-{datetime.date.today().isoformat()}-{ronda}.md")


ESTADOS_CORTOS = {"por_revisar": "por revisar", "aceptada": "aceptada", "bloqueada": "bloqueada",
                  "fallida": "fallida", "cancelada": "descartada", "pendiente": "en cola", "corriendo": "corriendo",
                  "verificando": "verificando"}


def escribir_ronda(db, ronda, repo, rama_base="main"):
    """Resumen de una ronda («- Ronda: R3» en las tareas): una fila por tarea con su estado, ejecutor, consumo, cambios
    y su auditoría; arriba, cuántas faltan. No reemplaza las auditorías de cada tarea: las junta. Devuelve la ruta."""
    tareas = [t for t in db.tareas() if t.get("ronda") == ronda]
    path = ruta_ronda(repo, ronda)
    cerradas = [t for t in tareas if t["estado"] in ("aceptada", "cancelada")]
    por_revisar = [t for t in tareas if t["estado"] == "por_revisar"]
    total = 0
    filas = []
    for t in tareas:
        intentos = db.intentos(t["id"])
        tok = sum(i["total"] or 0 for i in intentos)
        total += tok
        ejecutores = ", ".join(dict.fromkeys(i["ejecutor"] for i in intentos if i.get("ejecutor"))) or "—"
        stat = (cambio(db, t, repo, rama_base).splitlines() or ["—"])[-1].strip()
        aud = os.path.relpath(ruta(repo, t["id"]), os.path.dirname(path)).replace(os.sep, "/")
        filas.append(f"| {t['id']} | {_celda(t['titulo'])} | {ESTADOS_CORTOS.get(t['estado'], t['estado'])} | "
                     f"{_celda(ejecutores)} | {len(intentos)} | {_miles(tok)} | {_celda(stat)} | [auditoría]({aud}) |")
    lineas = [f"# Ronda {ronda}", "",
              f"- **Tareas:** {len(tareas)} · cerradas {len(cerradas)} · por revisar {len(por_revisar)}"
              f" · en curso o en cola {len(tareas) - len(cerradas) - len(por_revisar)}",
              f"- **Tokens de la ronda:** {_miles(total)}",
              f"- **Actualizado:** {datetime.datetime.now():%Y-%m-%d %H:%M}", "",
              "| Tarea | Título | Estado | Ejecutor | Intentos | Tokens | Cambios | Auditoría |",
              "|---|---|---|---|---|---|---|---|", *filas, ""]
    if por_revisar:
        lineas += ["Por revisar: " + ", ".join(t["id"] for t in por_revisar)
                   + " (el veredicto va en la auditoría de cada tarea).", ""]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lineas))
    return path
