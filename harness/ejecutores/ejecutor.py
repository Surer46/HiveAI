r"""Lanza un turno de un ejecutor de IA por su CLI (Gemini por AGY, Claude Code...) con un prompt archivado y muestra su
avance en vivo, con estilo de CLI de IA (recuadros por tipo de acción, líneas cambiadas, línea de estado animada).

Uso:
  python ejecutor.py --cli gemini --bloque T22 --prompt <repo>\Prompts\prompts-AAAA-MM-DD-T22.md      (conversación nueva)
  python ejecutor.py --cli gemini --bloque T22 --prompt <repo>\Prompts\prompts-...-T22-respuesta.md --conv ID
  python ejecutor.py --replay logs\gemini-T22-....jsonl [--detalle]   (repite una corrida guardada sin llamar a la IA)
  python ejecutor.py --cli gemini --limpiar T22 T22b                   (borra conversaciones de bloques ya aceptados)

--cli elige el adaptador (por omisión, "cli_por_omision" de config.json). Cada adaptador sabe tres cosas de su CLI:
cómo lanzarla, cómo leer sus eventos y cómo se llaman sus herramientas. Todo lo demás (pantalla, medición de cambios,
registros, pausa nocturna) es común. Para otra CLI: copiar un adaptador, cambiar esas tres cosas y registrarlo en
ADAPTADORES y en config.json ("ejecutores").

El prompt es el Markdown archivado en Prompts/; el ejecutor recibe solo su bloque ```text.

- Modo de aceptar ediciones, sin saltarse permisos. Trabaja en el repo de config.json.
- Colores (gama azul): aqua = leer/buscar, cielo = comando, índigo = editar, azul claro = plan,
  violeta = modelo y esfuerzo, ámbar = pregunta o permiso; verde/rojo = líneas añadidas/quitadas.
- Al terminar escribe estado/<prefijo>-<bloque>.json y una fila en uso-<prefijo>.csv (modelo, esfuerzo, duración, tokens).
"""
import argparse
import csv
import datetime
import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time

from harness.comun import configuracion, estilo, rutas, tiempos, ui
from harness.mecanico import mec
from harness.ejecutores import adaptadores
from harness.ejecutores.adaptadores import (  # noqa: F401  (se reexportan: los usan la interfaz y las pruebas)
    ADAPTADORES, IMAGENES, adaptador, clis_disponibles)

LOGS = os.path.join(ui.DATOS, "logs")
ESTADO = os.path.join(ui.DATOS, "estado")
REPO_PREFIX = ""
R, B = ui.RESET, ui.BOLD

# etiqueta -> título del recuadro que la agrupa
CATEGORIA = {
    "Lee": "Lectura", "Lista": "Lectura", "Busca": "Lectura", "Web": "Lectura",
    "Edita": "Edición", "Escribe": "Edición",
    "Comando": "Comandos", "Estado": "Comandos", "Entrada": "Comandos",
    "Pregunta": "Pregunta", "Agente": "Agentes", "Navegador": "Navegador", "Espera": "Comandos",
    "Tarea": "Otras", "Mensaje": "Otras", "MCP": "Otras", "Imagen": "Otras", "Memoria": "Otras", "Fin": "Otras",
    "Habilidad": "Otras", "Programa": "Otras",
}
# claves de parámetros, en orden de preferencia, para describir una acción en una línea
CLAVES_DESC = ("CommandLine", "command", "TargetFile", "AbsolutePath", "Path", "file_path", "notebook_path", "path",
               "SearchPath", "DirectoryPath", "pattern", "Query", "query", "Url", "url", "description")
CLAVES_RUTA = ("Path", "TargetFile", "AbsolutePath", "file_path", "notebook_path")
PREVIEW = 4          # renglones cambiados que se ven por edición en la vista compacta
MAX_GUARDADAS = 400  # renglones cambiados que se guardan en el log por edición (para --detalle)


def adaptador_de_log(path):
    """Adivina el adaptador por el prefijo del nombre del log (gemini-..., claude-...; neon-... es el nombre anterior de gemini)."""
    base = os.path.basename(path)
    if base.startswith("neon-"):
        return ADAPTADORES["gemini"]
    if base.startswith("api-"):
        return adaptadores.AdaptadorApi(re.split(r"-(?:S-|T?\d)", base)[0], {})
    return next((a for a in ADAPTADORES.values() if base.startswith(a.prefijo + "-")), ADAPTADORES["gemini"])


# ----------------------------------------------------------------------------------------------- utilidades

ANCHO = None  # la interfaz lo fija al ancho de la pestaña del ejecutor mientras dibuja su historial


def cols():
    if ANCHO:
        return ANCHO
    return max(40, shutil.get_terminal_size((100, 40)).columns - 1)


def fit(text, width):
    """Recorta texto plano a `width` columnas (una sola línea) con elipsis."""
    text = " ".join(str(text).split())
    return text if len(text) <= width else text[: max(0, width - 1)] + "…"


def short_path(p):
    """Ruta relativa al repo; si está fuera del repo pero junto a él (p. ej. entregas), relativa a su carpeta padre."""
    p = str(p)
    for base in (REPO_PREFIX, os.path.dirname(REPO_PREFIX) if REPO_PREFIX else ""):
        if base and p.lower().startswith(base.lower() + os.sep):
            return p[len(base):].lstrip("\\/")
    return p


def plan_de(params):
    """Pasos de un plan (agy: steps[title,status]; Claude: todos[content,activeForm,status]) -> (hechos, total, título)."""
    steps = params.get("steps") or params.get("todos")
    if not isinstance(steps, list):
        return None
    cur = next((x for x in steps if x.get("status") == "in_progress"), None)
    done = sum(1 for x in steps if x.get("status") in ("done", "completed"))
    title = (cur.get("title") or cur.get("activeForm") or cur.get("content") or "") if cur else "listo"
    return done, len(steps), title


def describir(params):
    for key in CLAVES_DESC:
        if params.get(key):
            return str(params[key])
    return json.dumps(params, ensure_ascii=False)


def ruta_editada(params):
    return next((str(params[k]) for k in CLAVES_RUTA if params.get(k)), "")


def read_lines(path):
    """Contenido del archivo en líneas; None si todavía no existe (archivo nuevo)."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read().splitlines()
    except OSError:
        return None


def diff_lines(before, after):
    """Renglones quitados y añadidos entre dos versiones, como en git diff: [signo, número, texto].
    El número es el de la versión anterior para '-' y el de la nueva para '+'."""
    before, after, out = before or [], after or [], []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, before, after, autojunk=False).get_opcodes():
        if op != "equal":
            out += [["-", i + 1, before[i]] for i in range(i1, i2)]
            out += [["+", j + 1, after[j]] for j in range(j1, j2)]
    return out


_LINK = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_BOLD = re.compile(r"\*\*([^*]+)\*\*")
_CODE = re.compile(r"`([^`]+)`")


def md_inline(text):
    """Markdown en línea a colores de terminal: enlace -> solo su texto, **negrita**, `código` en aqua."""
    text = _LINK.sub(lambda m: m.group(1), text)
    text = _BOLD.sub(lambda m: f"{B}{m.group(1)}{R}{ui.c('texto')}", text)
    return _CODE.sub(lambda m: f"{ui.c('aqua')}{m.group(1)}{R}{ui.c('texto')}", text)


def dur(secs):
    secs = int(secs)
    return f"{secs // 60}m {secs % 60:02d}s" if secs >= 60 else f"{secs}s"


# ----------------------------------------------------------------------------------------------- pantalla

class Screen:
    """Salida tipo CLI de IA: acciones en estilo árbol (icono, etiqueta, objeto; debajo ⎿ o el diff) y un renglón de
    estado animado al pie (carga braille y texto con brillo). Mismo estilo que la interfaz (estilo.py)."""

    def __init__(self, animate=True, detalle=False):
        self.kind, self.text, self.since = "pensando", "Pensando", time.time()
        self.lock, self.stop, self.start = threading.Lock(), False, time.time()
        self.animate = animate
        self.detalle = detalle  # True: todas las líneas cambiadas; False: las primeras PREVIEW
        self.buf = ""           # texto de la IA en curso; se imprime completo al cerrar el párrafo
        self.box = None         # grupo de acciones del mismo tipo: {"cat", "sym", "col", "label", "last", "n", ...}
        self.last_plan = ""
        self.nlines = 0
        self.on_tick = None     # función que se llama cada segundo (progreso en vivo)

    def set(self, kind, text):
        with self.lock:
            self.kind, self.text, self.since = kind, text, time.time()

    def _status(self):
        return estilo.recortar(estilo.estado(self.text, time.time(), self.since, self.start), cols() - 1)

    def line(self, s=""):
        self.nlines += 1
        with self.lock:
            sys.stdout.write("\r\033[K" + estilo.recortar(s, cols() - 1) + "\n")
            sys.stdout.flush()

    def rewrite_last(self, s):
        """Reemplaza el último renglón impreso (para ir sumando acciones del mismo tipo). Los renglones se recortan al
        ancho, así que nunca se parten y subir uno basta."""
        with self.lock:
            sys.stdout.write("\r\033[K\033[1A\r\033[K" + estilo.recortar(s, cols() - 1) + "\n")
            sys.stdout.flush()

    # Acciones del mismo tipo seguidas van juntas; al cambiar de tipo, un renglón en blanco las separa.
    def close_box(self):
        if self.box:
            self.line()
            self.box = None

    def open_box(self, cat, sym, col, label=""):
        if not self.box or self.box["cat"] != cat:
            self.close_box()
            self.box = {"cat": cat, "sym": sym, "col": col, "label": label, "last": None, "n": 0, "stats": None,
                        "at": -1}
        self.box.update(sym=sym, col=col, label=label or self.box["label"])

    def _item(self, text, n, stats=None):
        extra = f" {ui.c('tenue')}×{n}{R}" if n > 1 else ""
        if stats is not None:
            extra += estilo.cambios(stats[0], stats[1])
        b = self.box
        return estilo.accion(b["sym"], b["col"], b["label"], text, extra)

    def plan(self, hechos, total, title):
        if title == self.last_plan:
            return  # mismo paso: no repetir
        self.last_plan = title
        self.close_box()
        self.line(estilo.accion("≡", "marca_clara", f"Paso {hechos}/{total}", title))
        self.line()

    def tool(self, label, sym, col, desc):
        self.flush_text()
        item = desc if label in ("Comando", "Estado", "Entrada") else short_path(desc)
        self.set("comando" if col == "cielo" else "pensando", f"{label} {item}")
        self.open_box(CATEGORIA.get(label, label), sym, col, label)
        if item == self.box["last"] and self.box["at"] == self.nlines and self.box["label"] == label:
            self.box["n"] += 1
            self.rewrite_last(self._item(item, self.box["n"], self.box["stats"]))
        else:
            self.box["last"], self.box["n"], self.box["stats"] = item, 1, None
            self.line(self._item(item, 1))
            self.box["at"] = self.nlines

    def edit_done(self, path, added, removed, lines=(), total_lines=0):
        """Suma las líneas añadidas y quitadas al renglón del archivo y, debajo, muestra qué cambió. Si entre medio se
        imprimió otra cosa (herramientas en paralelo), abre un renglón nuevo para el archivo."""
        item = short_path(path)
        b = self.box
        if b and b["cat"] == "Edición" and b["last"] == item and b["at"] == self.nlines:
            st = b["stats"] or [0, 0]
            b["stats"] = [st[0] + added, st[1] + removed]
            self.rewrite_last(self._item(item, b["n"], b["stats"]))
        else:
            self.flush_text()
            self.open_box("Edición", "✎", "indigo", "Edita")
            self.box["last"], self.box["n"], self.box["stats"] = item, 1, [added, removed]
            self.line(self._item(item, 1, self.box["stats"]))
            self.box["at"] = self.nlines
        if not lines:
            return
        shown = lines if self.detalle else lines[:PREVIEW]
        width = len(str(max(x[1] for x in shown)))
        for sign, num, text in shown:
            self.line(estilo.renglon_diff(sign, num, text, cols(), width))
        resto = max(total_lines, len(lines)) - len(shown)
        if resto > 0:
            pista = "más en el log" if self.detalle else "más · --detalle para verlas"
            self.line(estilo.detalle(ui.c("tenue") + f"… {resto} {pista}" + R))
        # el diff ocupa renglones: la siguiente edición del mismo archivo abre renglón propio
        self.box["at"] = -1

    def negado(self, que, motivo):
        """Una acción que la CLI negó por permisos: va aparte, en ámbar, para que el orquestador vea qué falta."""
        self.flush_text()
        self.close_box()
        self.line(estilo.negado(que, fit(motivo, 40)))
        self.line()

    def text_delta(self, s):
        self.buf += s
        self.set("pensando", "Escribiendo respuesta")

    def flush_text(self):
        """Imprime el texto de la IA con barra lateral, envuelto al ancho de la pestaña."""
        text, self.buf = self.buf.strip(), ""
        if not text:
            return
        self.close_box()
        width = cols() - 4
        for para in text.split("\n"):
            for ln in (ui.wrap(md_inline(para), width) if para.strip() else [""]):
                self.line(f"{ui.c('marca')}┃{R} {ui.c('texto')}{ln}{R}")
        self.line()

    def run(self):
        last_tick = 0.0
        while not self.stop:
            if self.animate:
                with self.lock:
                    sys.stdout.write("\r\033[K" + self._status())
                    sys.stdout.flush()
            if self.on_tick and time.time() - last_tick >= 1:
                last_tick = time.time()
                try:
                    self.on_tick()
                except OSError:
                    pass
            time.sleep(1 / 30)


def mostrar_banner(palabra, cfg=None):
    """Banner del agente con el brillo de entrada (una pasada de ~0.8 s si la salida es una terminal)."""
    ancho = cols()
    filas = estilo.banner_adaptativo(palabra, ancho, cfg=cfg)
    if not filas:
        return
    print()
    escala = estilo.escala_banner(palabra, ancho)
    if sys.stdout.isatty() and escala:
        w = estilo.ancho_banner(palabra, escala)
        sys.stdout.write("\033[?25l")
        pasos = 40
        for i in range(pasos + 1):
            banda = -8 + (w + 16) * i / pasos
            sys.stdout.write("".join("  " + x + "\n" for x in estilo.banner_adaptativo(palabra, ancho, banda, cfg)))
            sys.stdout.flush()
            time.sleep(0.8 / pasos)
            if i < pasos:
                sys.stdout.write("\033[3F")
        sys.stdout.write("\033[?25h")
    else:
        print("\n".join("  " + x for x in filas))
    print()
    print("  " + estilo.subtitulo_banner(palabra, cfg))
    print()


def header(ad, bloque, model, effort, prompt_name, conv):
    now = datetime.datetime.now().strftime("%H:%M:%S")
    mostrar_banner(ad.banner, ui.load_config())
    left = f"{ui.c('marca')}▌{R} {B}{ui.c('texto')}{ad.nombre}{R}  {ui.c('marca_clara')}{bloque}{R}"
    pad = max(2, cols() - ui.visible_len(left) - len(now) - 1)
    print(left + " " * pad + f"{ui.c('tenue')}{now}{R}")
    print(f"{ui.c('marca')}▌{R} {ui.c('ia')}{fit(f'{model} · esfuerzo {effort}', cols() - 3)}{R}")
    print(f"{ui.c('marca')}▌{R} {ui.c('tenue')}{fit(prompt_name + ' · ' + (('continúa ' + conv[:8]) if conv else 'conversación nueva'), cols() - 3)}{R}")
    print()


def footer(ok, status, code, duration, tools, usage, resp_rel, diff=None, negados=()):
    col = "ok" if ok else "error"
    print()
    print(f"{ui.c(col)}▌{R} {B}{ui.c(col)}{'✔' if ok else '✖'} {status}{R}  {ui.c('tenue')}código {code} · {dur(duration)} · {tools} acciones{R}")
    if negados:
        print(f"{ui.c(col)}▌{R} {ui.c('aviso')}⊘ {len(negados)} negada{'s' if len(negados) != 1 else ''} por permisos{R}  "
              f"{ui.c('tenue')}{fit(' · '.join(x['accion'] for x in negados), cols() - 30)}{R}")
    if diff:
        add, rem = sum(v[0] for v in diff.values()), sum(v[1] for v in diff.values())
        print(f"{ui.c(col)}▌{R} {ui.c('tenue')}cambios{R} {ui.c('ok')}+{add}{R} {ui.c('error')}-{rem}{R}  "
              f"{ui.c('tenue')}en {len(diff)} archivo{'s' if len(diff) != 1 else ''}{R}")
    print(f"{ui.c(col)}▌{R} {ui.c('tenue')}tokens{R} {B}{ui.c('texto')}{usage.get('total_tokens', 0):,}{R}  "
          f"{ui.c('tenue')}{fit('entrada %s · salida %s · razonamiento %s · caché %s' % tuple(format(usage.get(k, 0), ',') for k in ('input_tokens', 'output_tokens', 'thinking_tokens', 'cache_read_tokens')), cols() - 24)}{R}")
    print(f"{ui.c(col)}▌{R} {ui.c('tenue')}respuesta {fit(resp_rel, cols() - 13)}{R}")


# ----------------------------------------------------------------------------------------------- procesamiento

def nuevo_acc(conv=""):
    return {"conv_id": conv, "status": "SIN_RESULTADO", "response": "", "usage": {}, "duration": 0.0, "tools": 0,
            "diff": {}, "snap": {}, "edits": {}, "descs": {}, "negados": [], "base": {}, "fondo": {},
            "comandos": {}, "arrancados": set(), "en_fila": False, "en_fondo": {}, "cortados": [], "colgados": [], "alertas": []}


# Guardián de comandos colgados («limites.max_min_comando» de config.json y sus patrones; 0 = sin límite). Un comando de
# shell del ejecutor que pasa ese tiempo (un Godot que nunca cierra, SXGPC 2026-12) se corta solo: la CLI recibe el error y
# sigue su turno. Si no se puede cortar solo el comando, se detiene el turno entero con el motivo. Al segundo
# («limites.max_cuelgues») también: quien repite un guion que se cuelga gasta el turno esperando (SXGPC 2026-12-16: cinco
# cortes, 50 minutos).
# Código que abre otros programas, escrito o lanzado por el ejecutor: así se rodea una negativa de permisos (SXGPC T074: un
# guion de Godot con OS.execute corrió el Python que se le había negado). Solo se avisa: lo revisa el orquestador.
ALERTAS = [r"\bOS\.(?:execute(?:_with_pipe)?|create_process|create_instance|shell_open)\b",
           r"\bsubprocess\.(?:run|Popen|call|check_call|check_output)\b", r"\bos\.(?:system|popen|exec[lv]p?e?|spawn\w*|startfile)\b",
           r"\bchild_process\b", r"\bProcess\.Start\b", r"Runtime\.getRuntime\(\)\.exec", r"\bShellExecute\w*",
           r"\bStart-Process\b", r"\bInvoke-Expression\b", r"\bshell_exec\b"]
NO_ESCRIBEN = ("Lee", "Lista", "Busca", "Navegador", "Memoria", "Espera", "Agente", "Pregunta", "Plan", "Tarea")
_alertas = []


def cargar_alertas(cfg):
    """«limites.alertas» de config.json ([] = ninguna) o las de siempre. Una expresión mal escrita se ignora."""
    global _alertas
    lista = (cfg.get("limites") or {}).get("alertas")
    _alertas = []
    for p in ALERTAS if lista is None else lista:
        try:
            _alertas.append(re.compile(p))
        except (re.error, TypeError):
            pass


def alerta(params):
    texto = json.dumps(params, ensure_ascii=False).replace("\\n", "\n")
    return next((m.group(0) for p in _alertas for m in [p.search(texto)] if m), "")


QUIEN = os.environ.get("FLUJO_EJECUTOR", "")  # el ejecutor de este turno: lo suyo va antes que lo general
MAX_CUELGUES = 2
_cfg_viva = {}


def _configuracion_viva():
    """Si el usuario cambia un límite a mitad del turno, rige también para lo que ya corre. A medio guardar, la anterior."""
    global _cfg_viva
    cfg = configuracion.cargar(ui.DATOS)
    if not cfg["_errores"] or not _cfg_viva:
        _cfg_viva = cfg
    return _cfg_viva


def max_cuelgues(cfg):
    v = (cfg.get("limites") or {}).get("max_cuelgues")
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else MAX_CUELGUES


def _otro_cuelgue(acc, scr, cfg, motivo):
    """Anota un comando colgado. True si ya son demasiados y se detiene el turno."""
    acc["colgados"].append(motivo)
    tope = max_cuelgues(cfg)
    if not tope or len(acc["colgados"]) < tope:
        return False
    acc["detener"] = acc["por_cuelgues"] = f"{len(acc['colgados'])} comandos colgados en el mismo turno"
    scr.set("comando", f"Deteniendo: {acc['detener']}")
    ui.matar_arbol(acc["proc"])
    return True


PROMPT_EN_ARCHIVO = (f"Tu encargo completo está en el archivo «{rutas.ENCARGO}», en la carpeta de trabajo. Léelo entero, hasta el final, "
                     "antes de hacer nada, y sigue sus instrucciones como si estuvieran aquí. No lo cambies ni lo borres.")


def fin_de_comando(acc, cid):
    """Terminó (o se cortó) ese comando. Los que esperaban detrás de él en la fila empiezan a contar desde ahora."""
    if cid not in acc["comandos"]:
        return
    orden = list(acc["comandos"])
    acc["comandos"].pop(cid, None)
    if acc["en_fila"]:
        for x in orden[orden.index(cid) + 1:]:
            if x not in acc["arrancados"] and x in acc["comandos"]:
                acc["comandos"][x] = (time.time(), acc["comandos"][x][1])


def espera_en_fila(acc, cid):
    """¿Todavía no empieza porque hay otro del mismo mensaje delante? (SXGPC T250: cuatro mediciones de 50 s en un mensaje, y las
    dos últimas se cortaron por «más de 2 min» sin haberlos corrido)."""
    return acc["en_fila"] and cid not in acc["arrancados"] and next(iter(acc["comandos"]), cid) != cid


def vigilar_comandos(acc, scr):
    if "proc" not in acc or not (acc["comandos"] or acc["en_fondo"]):
        return
    cfg, ahora = _configuracion_viva(), time.time()
    for cid in list(acc["comandos"]):
        inicio, desc = acc["comandos"].get(cid) or (ahora, "")
        limite = tiempos.limite_comando(cfg, QUIEN, desc)
        if not limite or ahora - inicio < limite * 60 or espera_en_fila(acc, cid):
            continue
        fin_de_comando(acc, cid)
        motivo = f"comando colgado más de {limite:g} min: {fit(desc, 200)}"
        acc["cortados"].append(motivo)
        # Desde 2 s antes del anuncio (algunas CLIs lanzan el comando antes de anunciarlo), pero nunca antes del primer
        # evento de la CLI: la CLI ya existía entonces, así que no se corta a sí misma.
        desde = max(inicio - 2, acc.get("t_primer_evento") or inicio)
        if _otro_cuelgue(acc, scr, cfg, motivo):
            return
        if ui.matar_lanzados_desde(acc["proc"], desde):
            scr.line(f"  {ui.c('aviso')}⏹ Cortado{R}  {ui.c('texto')}{motivo}{R}")
        else:
            acc["detener"] = motivo
            scr.set("comando", f"Deteniendo: {motivo}")
            ui.matar_arbol(acc["proc"])
            return
    for cid, (inicio, desc, pid) in list(acc["en_fondo"].items()):
        limite = tiempos.limite_comando(cfg, QUIEN, desc)
        if limite and ahora - inicio >= limite * 60:
            motivo = f"comando en segundo plano más de {limite:g} min: {fit(desc, 200)}"
            if cortar_en_fondo(acc, scr, cid, motivo) and _otro_cuelgue(acc, scr, cfg, motivo):
                return


def cortar_en_fondo(acc, scr, cid, motivo):
    """Corta un comando que la CLI dejó en segundo plano (un Godot sin «quit» retuvo media hora las pruebas de otra
    tarea, SXGPC 2026-12-15). Si ya había terminado solo, no hay nada que contar."""
    inicio, _, pid = acc["en_fondo"].pop(cid)
    if ui.matar_pid(pid, inicio):
        acc["cortados"].append(motivo)
        scr.line(f"  {ui.c('aviso')}⏹ Cortado{R}  {ui.c('texto')}{motivo}{R}")
        return True
    return False


# ----------------------------------------------------------------------------------------------- medición de cambios
# Antes se copiaba el archivo cuando la CLI anunciaba la edición y se comparaba al terminar. AGY (y OpenCode) aplican
# la edición antes de que el anuncio llegue, así que la copia ya traía el cambio y salía «+0 -0» (35 de 80 ediciones
# en una muestra de logs de SXGPC, 2026-12-10). Ahora la base de cada archivo no depende de cuándo llega el anuncio:
# la primera vez es el archivo tal como estaba al empezar el turno (foto del árbol con git, también lo no seguido;
# vacía si el archivo no existía) y después, lo último que se midió. Sin git (o un archivo ignorado por .gitignore)
# se usa la copia al anunciar (el método anterior).
SIN_BASE = object()


def _git(cwd, *args):
    try:
        r = subprocess.run(["git", "-C", cwd, *args], capture_output=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.decode("utf-8", "replace") if r.returncode == 0 else None


def preparar_base(acc, repo):
    """Foto del árbol de trabajo al empezar el turno (ver foto_arbol)."""
    top = (_git(repo, "rev-parse", "--show-toplevel") or "").strip()
    if not top:
        return
    ref = foto_arbol(top)
    if ref:
        acc["git"] = {"top": os.path.normcase(os.path.abspath(top)), "ref": ref, "sin_seguir": set()}


def cambios_del_turno(acc):
    """Lo que cambió en el árbol durante el turno, según git (foto al empezar contra foto al terminar). Es la fuente de
    verdad del resultado: cuenta también lo que se cambió con comandos de shell y funciona con cualquier CLI, aunque no
    anuncie sus ediciones. None si no hay git."""
    g = acc.get("git")
    if not g:
        return None
    nueva = foto_arbol(g["top"])
    if not nueva:
        return None
    salida = _git(g["top"], "diff-tree", "-r", "--numstat", "--no-renames", g["ref"], nueva) or ""
    out = {}
    for linea in salida.splitlines():
        partes = linea.split("\t", 2)
        if len(partes) != 3:
            continue
        mas, menos, ruta = partes
        out[ruta.replace("/", os.sep)] = {"añadidas": int(mas) if mas.isdigit() else 0,
                                          "quitadas": int(menos) if menos.isdigit() else 0}
    return out


def foto_arbol(top):
    """El árbol de trabajo como un «tree» de git: incluye cambios sin commit y archivos sin seguimiento (respeta
    .gitignore). Se arma con un índice temporal, así no toca el índice ni el árbol del repo."""
    indice = os.path.join(ESTADO, f"indice-{os.getpid()}-{time.time_ns()}.tmp")
    env = dict(os.environ, GIT_INDEX_FILE=indice)
    try:
        if _git(top, "rev-parse", "--verify", "-q", "HEAD") is not None:
            subprocess.run(["git", "-C", top, "read-tree", "HEAD"], env=env, capture_output=True, timeout=60)
        subprocess.run(["git", "-C", top, "add", "-A"], env=env, capture_output=True, timeout=120)
        r = subprocess.run(["git", "-C", top, "write-tree"], env=env, capture_output=True, timeout=60)
        ref = r.stdout.decode().strip() if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        ref = ""
    finally:
        try:
            os.remove(indice)
        except OSError:
            pass
    return ref


def contenido_base(acc, path):
    """Renglones del archivo al empezar el turno; None si no existía; SIN_BASE si no se puede saber por git."""
    g = acc.get("git")
    if not g:
        return SIN_BASE
    full = os.path.normcase(os.path.abspath(path))
    if not full.startswith(g["top"] + os.sep) or full in g["sin_seguir"]:
        return SIN_BASE
    rel = os.path.relpath(full, g["top"]).replace(os.sep, "/")
    texto = _git(g["top"], "show", f"{g['ref']}:{rel}")
    return None if texto is None else texto.splitlines()


def ruta_completa(path):
    """Las CLIs a veces dan rutas relativas al repo; el harness corre en otra carpeta."""
    return path if not path or os.path.isabs(path) else os.path.join(REPO_PREFIX or ".", path)


def record_diff(scr, acc, ev):
    path = ev.get("path", "")
    tot = acc["diff"].setdefault(short_path(path), [0, 0])
    tot[0] += ev.get("added", 0)
    tot[1] += ev.get("removed", 0)
    scr.edit_done(path, ev.get("added", 0), ev.get("removed", 0), ev.get("lines") or [], ev.get("total_lines", 0))


def procesar(ad, ev, scr, acc):
    """Procesa un evento crudo de la CLI. En una corrida real (acc tiene "raw") mide los cambios de cada edición:
    guarda el archivo al empezar la herramienta, lo compara al terminar y escribe un evento "cambio_medido" en el log
    para que --replay lo muestre igual ("neon_diff" en los logs anteriores al 2026-12-01)."""
    if ev.get("event") in ("cambio_medido", "neon_diff"):
        record_diff(scr, acc, ev)
        return
    if ev.get("event") == "ejecutor_inicio":
        return
    if ev.get("event") == "salida_texto":
        texto = ev.get("texto", "")
        if hasattr(ad, "texto_de_salida"):  # el adaptador genérico la trata como texto de la IA
            scr.text_delta(texto + "\n")
        else:
            scr.line(f"  {ui.c('tenue')}{fit(texto, cols() - 4)}{R}")
        return
    acc.setdefault("t_primer_evento", time.time())
    for n in ad.traducir(ev):
        t = n["t"]
        if t == "init":
            acc["conv_id"] = n["conv"] or acc["conv_id"]
        elif t == "tool":
            acc["tools"] += 1
            nombre, params = n["nombre"], n["params"]
            label, sym, col = ad.estilo(nombre)
            padre = acc["fondo"].get(n.get("padre"))
            if padre is not None:  # acción de un subagente: va a su rama del panel de segundo plano, no al flujo
                padre["ultimo"] = f"{label} {short_path(describir(params))}"
                if n.get("id") is not None:
                    padre["hijos"].add(n["id"])
                continue
            if (label == "Comando" and not n.get("fondo") and ad.clave != "mecanico" and padre is None
                    and n.get("id") is not None):
                acc["en_fila"] = ad.comandos_en_fila
                acc["comandos"][n["id"]] = (time.time(), describir(params))  # para el guardián de colgados
            if label == "Agente" or n.get("fondo"):
                acc["fondo"][n["id"]] = {"tipo": "Subagente" if label == "Agente" else "Comando",
                                         "nombre": str(params.get("description") or describir(params)),
                                         "inicio": time.time(), "fin": None, "ultimo": "", "hijos": set(),
                                         "persiste": label != "Agente"}
            if label == "Plan":
                p = plan_de(params)
                if p:
                    scr.flush_text()
                    scr.set("pensando", f"Plan {p[0]}/{p[1]} · {p[2]}")
                    scr.plan(*p)
                continue
            acc["descs"][n["id"]] = f"{nombre} {describir(params)}"
            hallada = alerta(params) if label not in NO_ESCRIBEN and "raw" in acc else ""
            if hallada:
                que = f"{label} {fit(describir(params), 120)}: abre otro programa («{hallada}»)"
                if que not in acc["alertas"]:
                    acc["alertas"].append(que)
                    scr.line(f"  {ui.c('aviso')}⚑ {que}{R}")
            leida = ruta_editada(params) if label == "Lee" else ""
            if leida.lower().endswith(IMAGENES):
                acc["imagenes"] = acc.get("imagenes", 0) + 1
                if adaptadores.LIMITE_IMAGENES and acc["imagenes"] > adaptadores.LIMITE_IMAGENES and "raw" in acc and not acc.get("detener"):
                    # Se corta en el momento (no en el próximo latido). Si la CLI ya había terminado, el intento queda
                    # igual como DETENIDO: superó la muestra aunque no hubiera nada que cortar.
                    lim = adaptadores.LIMITE_IMAGENES
                    acc["detener"] = (f"leyó más de {lim} imágenes en el turno (la muestra máxima es "
                                      f"{lim}; ampliar requiere justificarlo)")
                    scr.set("comando", f"Deteniendo: {acc['detener']}")
                    if "proc" in acc:
                        ui.matar_arbol(acc["proc"])
            path = ruta_completa(ruta_editada(params)) if nombre in ad.edicion else ""
            if path and "raw" in acc:
                clave = os.path.normcase(os.path.abspath(path))
                base = acc["base"].get(clave, SIN_BASE)
                if base is SIN_BASE:
                    base = contenido_base(acc, path)
                if base is SIN_BASE:
                    base = read_lines(path)
                acc["snap"][n["id"]] = base
                acc["edits"][n["id"]] = path
            scr.tool(label, sym, col, describir(params))
        elif t == "arranca":
            acc["arrancados"].add(n["id"])
            if n["id"] in acc["comandos"]:
                acc["comandos"][n["id"]] = (time.time(), acc["comandos"][n["id"]][1])
        elif t == "tool_fin":
            fin_de_comando(acc, n["id"])
            f = acc["fondo"].get(n["id"])
            if f is not None and not f["persiste"]:
                f["fin"] = time.time()  # un comando en segundo plano sigue hasta el final del turno
            if any(n["id"] in x["hijos"] for x in acc["fondo"].values()):
                continue
            if "raw" in acc and n["id"] in acc["snap"]:
                path = acc["edits"].pop(n["id"])
                ahora = read_lines(path)
                lines = diff_lines(acc["snap"].pop(n["id"]), ahora)
                acc["base"][os.path.normcase(os.path.abspath(path))] = ahora
                ev_diff = {"event": "cambio_medido", "path": path, "added": sum(x[0] == "+" for x in lines),
                           "removed": sum(x[0] == "-" for x in lines), "lines": lines[:MAX_GUARDADAS],
                           "total_lines": len(lines)}
                acc["raw"].write(json.dumps(ev_diff, ensure_ascii=False) + "\n")
                record_diff(scr, acc, ev_diff)
            scr.set("pensando", "Pensando")
        elif t == "en_fondo":
            acc["en_fondo"][n["id"]] = (n["inicio"], n["desc"], n["pid"])
        elif t == "negado":
            que = acc["descs"].get(n["id"], "herramienta")
            acc["negados"].append({"accion": que, "motivo": n.get("motivo", "")})
            scr.negado(que, n.get("motivo", ""))
        elif t == "texto":
            scr.text_delta(n["delta"])
            acc["ultimo_texto"] = n["delta"]
        elif t == "uso_parcial":
            u, tot = n.get("uso") or {}, acc.setdefault("usage", {})
            tot["input_tokens"] = tot.get("input_tokens", 0) + int(u.get("input", 0) or 0)
            tot["output_tokens"] = tot.get("output_tokens", 0) + int(u.get("output", 0) or 0)
            tot["thinking_tokens"] = tot.get("thinking_tokens", 0) + int(u.get("reasoning", 0) or 0)
            tot["cache_read_tokens"] = tot.get("cache_read_tokens", 0) + int((u.get("cache") or {}).get("read", 0) or 0)
            tot["total_tokens"] = tot["input_tokens"] + tot["output_tokens"]
        elif t == "salida":  # salida de un comando del mecánico: renglón tenue dentro de su recuadro
            scr.line(f"     {ui.c('tenue')}{fit(n.get('texto', ''), cols() - 7)}{R}")
        elif t == "texto_fin":
            scr.flush_text()
            scr.set("pensando", "Pensando")
        elif t == "fin":
            if n.get("error"):
                scr.flush_text()
                scr.close_box()
                for ln in ui.wrap(f"✖ {n['error']}", cols() - 4):
                    scr.line(f"  {ui.c('error')}{ln}{R}")
            acc["conv_id"] = n.get("conv") or acc["conv_id"]
            for f in acc["fondo"].values():
                f["fin"] = f["fin"] or time.time()
            acc["status"], acc["response"] = n["status"], n["respuesta"]
            # Un turno que acaba en error puede no traer el total: queda lo que se fue sumando por partes, que ya se
            # gastó (cuenta para los topes).
            if (n["uso"] or {}).get("total_tokens") or not (acc.get("usage") or {}).get("total_tokens"):
                acc["usage"] = n["uso"]
            acc["duration"] = n["duracion"]


def escribir_vivo(path, ad, bloque, model, effort, scr, acc):
    """Progreso en vivo (lo lee el supervisor como latido y la interfaz para mostrar el turno). Se reescribe cada
    segundo y se borra al terminar; si queda uno viejo (el proceso murió), se ignora porque no se actualiza."""
    data = {"cli": ad.clave, "nombre": ad.nombre, "bloque": bloque, "modelo": model, "esfuerzo": effort,
            "pid": os.getpid(), "inicio": scr.start, "actualizado": time.time(), "tipo": scr.kind, "accion": scr.text,
            "acciones": acc["tools"], "añadidas": sum(v[0] for v in acc["diff"].values()),
            "quitadas": sum(v[1] for v in acc["diff"].values()), "archivos": len(acc["diff"]),
            "tokens": (acc.get("usage") or {}).get("total_tokens"), "imagenes": acc.get("imagenes", 0)}
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    ui.reemplazar(tmp, path, obligatorio=False)  # un latido perdido no importa; detener el turno, sí


class PantallaMuda(Screen):
    def line(self, s=""):
        self.nlines += 1

    def rewrite_last(self, s):
        pass


def resultado_del_registro(clave, log):
    """Lo que dice el registro de un turno cuyo proceso murió sin escribir su resultado: si la CLI alcanzó a terminar, su estado,
    consumo y respuesta; si no, solo el consumo. {} si no hay nada."""
    ad = adaptador(clave)
    acc, scr = nuevo_acc(), PantallaMuda(animate=False)
    try:
        with open(log, encoding="utf-8", errors="replace") as f:
            for ln in f if ad else ():
                try:
                    procesar(ad, json.loads(ln), scr, acc)
                except Exception:  # un renglón a medias o con formato inesperado: el resto se aprovecha
                    continue
    except (OSError, TypeError):
        return {}
    est = {"uso": acc["usage"]} if acc["usage"] else {}
    if acc["status"] == "SIN_RESULTADO":
        return est
    resp = log[:-len(".jsonl")] + ".md" if log.endswith(".jsonl") else log + ".md"
    with open(resp, "w", encoding="utf-8") as f:
        f.write(acc["response"])
    return {**est, "status": acc["status"], "respuesta": resp, "log": log, "duracion_s": round(acc["duration"], 1),
            "negados": acc["negados"], "alertas": acc["alertas"], "conversation_id": acc["conv_id"]}


# ----------------------------------------------------------------------------------------------- modos

def limpiar(ad, exe, bloques):
    """Borra la conversación de cada bloque aceptado, para no acumular caché en la PC.
    Solo toca la conversación registrada en estado/<prefijo>-<bloque>.json; los logs y el CSV de uso se conservan."""
    for bloque in bloques:
        path = os.path.join(ESTADO, f"{ad.prefijo}-{bloque}.json")
        try:
            with open(path, encoding="utf-8") as f:
                est = json.load(f)
        except (OSError, ValueError):
            print(f"{ui.c('aviso')}▌{R} {bloque}: sin estado/{ad.prefijo}-{bloque}.json; no se borra nada.")
            continue
        conv = est.get("conversation_id", "")
        if not conv or est.get("conversacion_borrada"):
            print(f"{ui.c('tenue')}▌ {bloque}: {'ya estaba borrada' if conv else 'sin conversation_id'}.{R}")
            continue
        ok, out = ad.limpiar(exe, conv)
        print(f"{ui.c('ok' if ok else 'error')}▌{R} {bloque}: {out}")
        if ok:
            est["conversacion_borrada"] = True
            with open(path, "w", encoding="utf-8") as f:
                json.dump(est, f, ensure_ascii=False, indent=2)


def replay(ad, path, detalle=False):
    """Reproduce una corrida guardada (para ver el formato sin gastar cuota)."""
    acc = nuevo_acc()
    scr = Screen(animate=False, detalle=detalle)
    bloque = re.sub(r"-\d{8}-\d{6}\.jsonl$", "", os.path.basename(path))[len(ad.prefijo) + 1:]
    eventos = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            try:
                eventos.append(json.loads(line))
            except ValueError:
                continue
    global REPO_PREFIX
    inicio = next((ev for ev in eventos if ev.get("event") == "ejecutor_inicio"), {})
    REPO_PREFIX = inicio.get("repo", REPO_PREFIX)
    modelo = next((n.get("modelo") for ev in eventos for n in ad.traducir(ev) if n["t"] == "init"), "") or "?"
    esfuerzo = inicio.get("esfuerzo") or ad.esfuerzo_por_omision(modelo, {})
    header(ad, bloque, modelo, esfuerzo, "repetición de " + os.path.basename(path), inicio.get("conv", ""))
    for ev in eventos:
        procesar(ad, ev, scr, acc)
    scr.flush_text()
    scr.close_box()
    footer(acc["status"] == "SUCCESS", acc["status"], 0, acc["duration"], acc["tools"], acc["usage"], "(repetición)",
           acc["diff"], acc["negados"])


def resolver_exe(exe):
    """Ruta del ejecutable de la CLI. Si es un .cmd de npm que solo llama a un .exe (claude.cmd), devuelve ese .exe:
    así no pasa por cmd.exe, que altera comillas, paréntesis, % o & en los argumentos."""
    path = shutil.which(exe) or exe
    if path.lower().endswith(".cmd") and os.path.exists(path):
        with open(path, encoding="utf-8", errors="replace") as f:
            m = re.search(r'"%dp0%\\([^"]+\.exe)"', f.read(), re.I)
        if m:
            real = os.path.join(os.path.dirname(path), m.group(1))
            if os.path.exists(real):
                return real
    return path


def main():
    global REPO_PREFIX
    cfg = ui.load_config()
    ap = argparse.ArgumentParser(description="Lanza un turno de un ejecutor de IA por su CLI.")
    ap.add_argument("--cli", default="", help="adaptador: " + ", ".join(ADAPTADORES))
    ap.add_argument("--repo", default="", help="carpeta donde trabaja el ejecutor (por omisión, \"repo\" de config.json)")
    ap.add_argument("--bloque")
    ap.add_argument("--prompt", help="Markdown archivado en Prompts/ (o texto plano)")
    ap.add_argument("--conv", default="", help="conversación o sesión para continuar")
    ap.add_argument("--model", default="")
    ap.add_argument("--effort", default="", help="low|medium|high|xhigh|max; vacío = el del modelo o de config.json")
    ap.add_argument("--replay", default="", help="reproduce un logs/*.jsonl sin llamar a la IA")
    ap.add_argument("--detalle", action="store_true", help="muestra todas las líneas cambiadas, no solo las primeras")
    ap.add_argument("--limpiar", nargs="+", metavar="BLOQUE", help="borra la conversación de esos bloques")
    ap.add_argument("--log", default="", help="ruta del registro jsonl del turno (la elige el supervisor)")
    ap.add_argument("--sin-estilo", action="store_true",
                    help="no antepone la instrucción de estilo de respuesta (estilo_ejecutores de config.json)")
    args = ap.parse_args()
    adaptadores.LIMITE_IMAGENES = int((cfg.get("limites") or {}).get("imagenes_por_turno",
                                                                      adaptadores.LIMITE_IMAGENES) or 0)
    repo = os.path.abspath(args.repo) if args.repo else cfg.get("repo", "")
    REPO_PREFIX = repo
    cargar_alertas(cfg)
    ui.init_terminal()

    if args.replay:
        ad = adaptador(args.cli, cfg) if args.cli else adaptador_de_log(args.replay)  # la ruta del repo sale del log
        replay(ad, args.replay, args.detalle)
        return
    clave = args.cli or cfg.get("cli_por_omision", "gemini")
    ad = adaptador(clave, cfg)
    if ad is None:
        ap.error(f"--cli {clave}: no hay adaptador ni «comando» en config.json (hay: {', '.join(clis_disponibles(cfg))})")
    if ui.errores_de_config(cfg):
        sys.exit(ui.errores_de_config(cfg))
    conf = mec.con_permisos(configuracion.conf_de(cfg, clave, QUIEN), clave)
    exe = resolver_exe(conf.get("exe", clave))
    if args.limpiar:
        limpiar(ad, exe, args.limpiar)
        return
    if not args.bloque or not args.prompt:
        ap.error("--bloque y --prompt son obligatorios (o usa --replay / --limpiar)")
    if ui.pausado(cfg):
        sys.exit(f"Flujo en pausa ({ui.motivo_pausa()}). Se reanuda cuando el usuario lo indique.")
    os.makedirs(LOGS, exist_ok=True)
    os.makedirs(ESTADO, exist_ok=True)

    with open(args.prompt, encoding="utf-8") as f:
        prompt = f.read()
    # Prompt archivado en Markdown (Prompts/prompts-<fecha>-<bloque>.md): el ejecutor recibe solo el bloque ```text.
    if args.prompt.lower().endswith(".md"):
        m = re.search(r"```text\s*\n(.*?)\n```", prompt, re.S)
        if not m:
            sys.exit(f"{args.prompt}: no tiene un bloque ```text con el prompt.")
        prompt = m.group(1)
    prompt = prompt.strip()
    # Estilo de respuesta del ejecutor (por omisión «caveman», para gastar menos tokens): va antes del prompt.
    estilo = "" if args.sin_estilo else ui.texto_estilo(cfg, conf)
    if estilo:
        prompt = f"{estilo}\n\n{prompt}"
    model = args.model or conf.get("modelo", "")
    effort_flag = args.effort or (conf.get("esfuerzo", "") if clave != "gemini" else "")
    model, effort_flag = ad.ajustar(model, effort_flag)
    effort = effort_flag or ad.esfuerzo_por_omision(model, conf)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    raw_path = os.path.abspath(args.log) if args.log else os.path.join(LOGS, f"{ad.prefijo}-{args.bloque}-{stamp}.jsonl")
    resp_path = raw_path[:-len(".jsonl")] + ".md" if raw_path.endswith(".jsonl") else raw_path + ".md"
    os.makedirs(os.path.dirname(raw_path), exist_ok=True)
    estado_path = os.path.join(ESTADO, f"{ad.prefijo}-{args.bloque}.json")
    if os.path.exists(estado_path):
        os.remove(estado_path)
    ajustes = os.path.join(ESTADO, f"{ad.prefijo}-{args.bloque}.ajustes.json")
    contador_imagenes = os.path.join(ESTADO, f"{ad.prefijo}-{args.bloque}.imagenes")
    os.environ["FLUJO_CONTADOR_IMAGENES"] = contador_imagenes  # para el hook de Claude (limite_lecturas.py)
    os.environ["FLUJO_LIMITE_IMAGENES"] = str(adaptadores.LIMITE_IMAGENES)
    avisos_mec = os.path.join(ESTADO, f"{ad.prefijo}-{args.bloque}.mec")  # guiones protegidos que cambió la tarea (mec.py)
    os.environ.update(FLUJO_MEC_AVISOS=avisos_mec, FLUJO_CARPETA=repo, FLUJO_DATOS=ui.DATOS)
    mec.con_lanzador(os.environ)
    for x in (contador_imagenes, avisos_mec):
        if os.path.exists(x):
            os.remove(x)
    cmd = ad.comando(exe, prompt, model, effort_flag, args.conv, conf, ajustes)

    header(ad, args.bloque, model, effort, os.path.basename(args.prompt), args.conv)
    scr = Screen(detalle=args.detalle)
    acc = nuevo_acc(args.conv)
    vivo_path = os.path.join(ESTADO, f"{ad.prefijo}-{args.bloque}.vivo.json")
    detener_path = os.path.join(ESTADO, f"{ad.prefijo}-{args.bloque}.detener")

    def latido():
        escribir_vivo(vivo_path, ad, args.bloque, model, effort, scr, acc)
        # Parada limpia: estado/<prefijo>-<bloque>.detener (lo crea el supervisor) o la hora de todo_detenido (03:00)
        # sin tiempo extra (solo en el principal).
        if "proc" in acc and not acc.get("detener"):
            motivo = ui.motivo_para_detener(cfg, detener_path)
            if motivo:
                acc["detener"] = motivo
                scr.set("comando", f"Deteniendo: {motivo}")
                ui.matar_arbol(acc["proc"])
            else:
                vigilar_comandos(acc, scr)

    scr.on_tick = latido
    th = threading.Thread(target=scr.run, daemon=True)
    th.start()
    preparar_base(acc, repo)
    # Un prompt que va como argumento y no cabe en la línea de comandos (Windows: 32 767 caracteres; cmd.exe, 8 191) va en un
    # archivo del worktree que la CLI lee. Se quita al terminar, antes de medir los cambios.
    encargo = ""
    if not ad.prompt_por_stdin and len(subprocess.list2cmdline(cmd)) > (8000 if exe.lower().endswith((".cmd", ".bat")) else 30000):
        encargo = os.path.join(repo, rutas.ENCARGO)
        with open(encargo, "w", encoding="utf-8") as f:
            f.write(prompt)
        cmd = ad.comando(exe, PROMPT_EN_ARCHIVO, model, effort_flag, args.conv, conf, ajustes)
    with open(raw_path, "w", encoding="utf-8") as raw:
        acc["raw"] = raw
        raw.write(json.dumps({"event": "ejecutor_inicio", "cli": clave, "repo": repo, "modelo": model,
                              "esfuerzo": effort, "conv": args.conv, "prompt": os.path.basename(args.prompt)},
                             ensure_ascii=False) + "\n")
        entrada = subprocess.PIPE if ad.prompt_por_stdin else subprocess.DEVNULL
        try:
            proc = subprocess.Popen(cmd, cwd=repo, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=ad.entorno(conf, ajustes),
                                    stdin=entrada, text=True, encoding="utf-8", errors="replace")
        except OSError as e:  # el motivo queda en el registro y en el resultado: antes se perdía («SALIDA_1» a secas)
            motivo = f"no se pudo abrir {os.path.basename(exe)}: {e}"
            raw.write(json.dumps({"event": "salida_texto", "texto": motivo}, ensure_ascii=False) + "\n")
            acc["status"], acc["response"] = "NO_ARRANCA", motivo
            proc = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read(); sys.exit(1)"], stdout=subprocess.PIPE,
                                    stdin=entrada, text=True, encoding="utf-8")
        acc["proc"] = proc
        try:
            if ad.prompt_por_stdin:
                proc.stdin.write(prompt)
                proc.stdin.close()
            for line in proc.stdout:
                try:
                    ev = json.loads(line)
                    if not isinstance(ev, dict):
                        raise ValueError
                    raw.write(line)
                except ValueError:  # salida de texto (CLIs sin JSON): se guarda como evento para verla después
                    if not line.strip():
                        continue
                    ev = {"event": "salida_texto", "texto": line.rstrip("\r\n")}
                    raw.write(json.dumps(ev, ensure_ascii=False) + "\n")
                raw.flush()
                try:
                    procesar(ad, ev, scr, acc)
                except Exception as e:  # un evento con formato inesperado no debe dejar a la IA trabajando sin nadie
                    scr.line(f"{ui.c('aviso')}⚠ evento no reconocido ({type(e).__name__}: {fit(e, 60)}); sigue en el log{R}")
            proc.wait()
            st = ad.fin_por_salida(proc.returncode, acc)
            if st and acc.get("status") == "SIN_RESULTADO":
                acc["status"] = st
                acc["response"] = acc.get("response") or acc.get("ultimo_texto", "")
        except KeyboardInterrupt:
            # Ctrl+C: se detiene la CLI y se escribe el estado igual, para que nadie se quede esperando.
            acc["status"] = "INTERRUMPIDO"
            ui.matar_arbol(proc)
            proc.wait()
    for cid, (_, desc, _) in list(acc["en_fondo"].items()):  # nada del turno queda corriendo después del turno
        cortar_en_fondo(acc, scr, cid, f"comando que seguía en segundo plano al terminar el turno: {fit(desc, 80)}")
    if acc.get("detener"):
        acc["status"] = "DETENIDO"
        acc["response"] = (acc["response"] + "\n\n" if acc["response"] else "") + f"Detenido: {acc['detener']}."
        scr.flush_text()
        scr.close_box()
        scr.line(f"  {ui.c('aviso')}⏹ Detenido{R}  {ui.c('texto')}{acc['detener']}{R}")
    scr.flush_text()
    scr.close_box()
    scr.stop = True
    th.join(timeout=1)
    # La pantalla ya paró, pero falta medir los cambios (en un repo grande, medio minuto): el latido sigue hasta escribir el
    # resultado. Sin él, un supervisor reiniciado daba por muerto un turno bien terminado (SXGPC 048).
    listo = threading.Event()

    def seguir_vivo():
        while not listo.wait(1):
            try:
                os.utime(vivo_path)
            except OSError:
                pass
    cierre = threading.Thread(target=seguir_vivo, daemon=True)
    cierre.start()
    sys.stdout.write("\r\033[K")
    if os.path.exists(avisos_mec):
        with open(avisos_mec, encoding="utf-8") as f:
            acc["alertas"] += [x for x in dict.fromkeys(json.loads(y) for y in f if y.strip()) if x not in acc["alertas"]]
    for tmp in (ajustes, detener_path, contador_imagenes, avisos_mec):
        try:
            os.remove(tmp)
        except OSError:
            pass

    if encargo and os.path.exists(encargo):
        os.remove(encargo)
    usage, duration, status, conv_id = acc["usage"], acc["duration"], acc["status"], acc["conv_id"]
    duration = duration or time.time() - scr.start  # la CLI no la dio (OpenCode): el reloj del harness
    cambios = cambios_del_turno(acc)
    with open(resp_path, "w", encoding="utf-8") as f:
        f.write(acc["response"])
    with open(estado_path, "w", encoding="utf-8") as f:
        json.dump({"cli": clave, "bloque": args.bloque, "modelo": model, "esfuerzo": effort, "uso": usage,
                   "duracion_s": round(duration, 1), "conversation_id": conv_id, "status": status,
                   "exit_code": proc.returncode, "respuesta": resp_path, "log": raw_path,
                   "cambios": cambios if cambios is not None else
                   {k: {"añadidas": v[0], "quitadas": v[1]} for k, v in acc["diff"].items()},
                   "negados": acc["negados"], "comandos_cortados": acc["cortados"], "alertas": acc["alertas"], "por_cuelgues": acc.get("por_cuelgues", ""), "uso_reportado": bool(usage),
                   "fin": datetime.datetime.now().isoformat(timespec="seconds")}, f, ensure_ascii=False, indent=2)
    # El latido se borra recién con el resultado escrito: quien siga este turno por archivos (un supervisor que se
    # reinició) nunca ve un momento sin latido ni resultado (antes lo daba por muerto mientras se medían los cambios).
    listo.set()
    cierre.join(timeout=2)
    try:
        os.remove(vivo_path)
    except OSError:
        pass
    uso_csv = os.path.join(ui.DATOS, f"uso-{ad.prefijo}.csv")
    nuevo = not os.path.exists(uso_csv)
    with open(uso_csv, "a", encoding="utf-8", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        if nuevo:
            w.writerow(["fin", "bloque", "modelo", "esfuerzo", "estado", "duracion_s", "input_tokens", "output_tokens",
                        "thinking_tokens", "cache_read_tokens", "total_tokens", "conversation_id", "prompt"])
        w.writerow([datetime.datetime.now().isoformat(timespec="seconds"), args.bloque, model, effort, status,
                    round(duration, 1), usage.get("input_tokens", 0), usage.get("output_tokens", 0),
                    usage.get("thinking_tokens", 0), usage.get("cache_read_tokens", 0), usage.get("total_tokens", 0),
                    conv_id, os.path.basename(args.prompt)])
    footer(status == "SUCCESS" and proc.returncode == 0, status, proc.returncode, duration, acc["tools"], usage,
           os.path.relpath(resp_path, ui.DATOS), acc["diff"], acc["negados"])


if __name__ == "__main__":
    main()
