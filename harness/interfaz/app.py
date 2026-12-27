r"""Interfaz del harness en la terminal (Textual): un solo lugar para arrancar, ver y detener a los ejecutores.

  flujo.cmd                 abre la interfaz y arranca el supervisor (supervisor.py) en este mismo proceso
  flujo.cmd demo            lo mismo con ejecutores falsos y un repo de juguete (no gasta cuota)

La lógica vive en supervisor.py y db.py; aquí solo se muestra y se manda. Cada ejecutor tiene su pestaña, que sigue
en vivo el registro de su turno (logs/*.jsonl) con la misma pantalla de ejecutor.py (estilo.py): acciones en árbol,
diffs, el renglón de estado con brillo y el panel «En segundo plano».

Pestañas fijas: 1 Tablero · 2 Ejecutores (todos los del proyecto, en una lista; [ y ], rueda o clic para cambiar)
        · 3 Cola · 4 Auditorías.
Teclas: 1-4 pestañas · tab/shift+tab siguiente/anterior · [ ] ejecutor · n nuevo ejecutor · a agregar tarea
        p pausar/reanudar
        d detener la tarea del ejecutor visible · e reasignar (emergencia: su avance pasa al otro ejecutor)
        s detener todo · r reintentar una tarea bloqueada · c ajustes · q salir
"""
import asyncio
import functools
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import traceback

from rich.ansi import AnsiDecoder
from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.css.query import NoMatches
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import (Button, ContentSwitcher, DataTable, Input, Label, Markdown, OptionList, Static,
                             TabbedContent, TabPane, TextArea)
from textual.widgets.option_list import Option

from harness.comun import configuracion, estilo, ui
from harness.ejecutores import ejecutor
from harness.mecanico import mec
from harness.nucleo import ajustes, auditoria, publicar, recarga, tanda
from harness.nucleo.comandos import _guardar_config, _leer_config, agregar_ejecutor, dar_veredicto, reintentar
from harness.nucleo.lecciones import decidir_leccion, listar_lecciones
from harness.nucleo.tareas import pasada_de_tope, tope_de_tarea
from harness.nucleo.supervisor import Supervisor
from harness.nucleo.tareas import resolver_ejecutor

MAX_RENGLONES = 800   # historial por ejecutor
FPS = 30


def tablas_adaptadas(md, ancho):
    """Las tablas de un Markdown que no caben en `ancho` columnas se vuelven fichas verticales (un dato por renglón);
    las que caben quedan como tabla. Así el visor de auditorías se lee igual en horizontal que en vertical."""
    lineas, out, i = md.splitlines(), [], 0
    celdas = lambda l: [c.strip().replace("\\|", "|") for c in l.strip().strip("|").split(" | ")]  # noqa: E731
    while i < len(lineas):
        l = lineas[i]
        sep = lineas[i + 1] if i + 1 < len(lineas) else ""
        if l.lstrip().startswith("|") and re.fullmatch(r"\s*\|?(\s*:?-+:?\s*\|)+\s*:?-*:?\s*\|?\s*", sep or "x"):
            cab = celdas(l)
            filas = []
            i += 2
            while i < len(lineas) and lineas[i].lstrip().startswith("|"):
                filas.append(celdas(lineas[i]))
                i += 1
            anchos = [max([len(cab[k])] + [len(f[k]) for f in filas if k < len(f)]) for k in range(len(cab))]
            if sum(anchos) + 3 * len(cab) + 1 <= ancho:
                out += [l, sep] + ["| " + " | ".join(f) + " |" for f in filas]
                continue
            for f in filas:
                titulo = f"Intento {f[0]}" if cab[0] == "#" else f"{cab[0]}: {f[0]}"
                out += ["", f"**{titulo}**", ""]
                out += [f"- **{h}:** {v}" for h, v in zip(cab[1:], f[1:]) if v and v not in ("—", "-")]
            out.append("")
            continue
        out.append(l)
        i += 1
    return "\n".join(out)


def ansi(s, ellipsis=True):
    return Text.from_ansi(s, no_wrap=True, overflow="ellipsis" if ellipsis else "crop")


@functools.lru_cache(maxsize=6000)
def _renglon(s):
    """Un renglón ya interpretado, o None si deja un color abierto para el siguiente."""
    d = AnsiDecoder()
    t = d.decode_line(s)
    return None if d.style else t


def ansi_historial(renglones):
    """Lo mismo que ansi(), sin volver a interpretar los renglones que no cambiaron: el historial llega a 800 y se rehacía entero
    con cada acción."""
    partes = [_renglon(x) for x in renglones]
    if None in partes or any("\n" in x for x in renglones):
        return ansi("\n".join(renglones))
    return Text("\n", no_wrap=True, overflow="ellipsis", tab_size=8).join(partes)


# ----------------------------------------------------------------------------------------------- seguir un turno

class PantallaLista(ejecutor.Screen):
    """La pantalla de ejecutor.py, pero en una lista de renglones en vez de la terminal (sin hilo propio)."""

    def __init__(self):
        super().__init__(animate=False)
        self.renglones = []
        self.version = 0

    def line(self, s=""):
        self.nlines += 1
        self.renglones.append(s)
        if len(self.renglones) > MAX_RENGLONES:
            del self.renglones[: len(self.renglones) - MAX_RENGLONES]
        self.version += 1

    def rewrite_last(self, s):
        if self.renglones:
            self.renglones[-1] = s
        else:
            self.renglones.append(s)
        self.version += 1


class Seguidor:
    """Sigue el registro jsonl de los turnos de un ejecutor y lo pasa por ejecutor.procesar().

    El historial se dibuja para el ancho de su pestaña. Por eso se guardan los eventos de los últimos turnos: si la
    ventana cambia de tamaño, se vuelve a dibujar todo desde ellos (separadores, diffs y texto quedan en su lugar)."""
    TURNOS = 6  # turnos que se pueden volver a dibujar

    def __init__(self, slot):
        self.slot = slot
        self.ad = ejecutor.adaptador(slot.cli) or ejecutor.ADAPTADORES["falso"]
        self.pant = PantallaLista()
        self.log = ""
        self.f = None
        self.resto = ""
        self.acc = ejecutor.nuevo_acc()
        self.repo = ""
        self.inicio = 0.0
        self.ancho = None
        self.turnos = []   # [{"titulo": str, "repo": str, "eventos": [...]}]

    # --------------------------------------------------------------------------------------- dibujar
    def _dibujar(self, pant, acc, turno, eventos):
        """Pasa eventos por la pantalla con el ancho de la pestaña (y la ruta del repo de ese turno)."""
        antes = (ejecutor.REPO_PREFIX, ejecutor.ANCHO)
        ejecutor.REPO_PREFIX, ejecutor.ANCHO = turno["repo"], self.ancho
        try:
            for ev in eventos:
                if ev.get("event") == "ejecutor_inicio":
                    turno["repo"] = ejecutor.REPO_PREFIX = ev.get("repo", "")
                    continue
                try:
                    ejecutor.procesar(self.ad, ev, pant, acc)
                except Exception as e:  # un evento raro no tumba la interfaz
                    pant.line(estilo.pinta("aviso", f"  ⚠ evento no reconocido ({type(e).__name__})"))
            if acc.get("status") not in (None, "SIN_RESULTADO") and not acc.get("_cerrado"):
                acc["_cerrado"] = True
                pant.flush_text()
                pant.close_box()
                ok = acc["status"] == "SUCCESS"
                u = acc.get("usage") or {}
                tokens = f"{u.get('total_tokens', 0):,} tokens".replace(",", " ") if u else "consumo no reportado"
                pant.line(f"  {estilo.pinta('ok' if ok else 'error', '✔' if ok else '✖')}  "
                          f"{estilo.pinta('texto', acc['status'])}  "
                          f"{estilo.pinta('tenue', tokens + ' · ' + str(acc['tools']) + ' acciones')}")
                pant.line()
        finally:
            ejecutor.REPO_PREFIX, ejecutor.ANCHO = antes

    def _cabecera(self, pant, turno):
        pant.flush_text()
        pant.close_box()
        pant.line()
        pant.line("  " + estilo.separador(turno["titulo"], max(20, min(100, (self.ancho or ejecutor.cols()) - 4))))
        pant.line()

    def poner_ancho(self, ancho):
        """La pestaña cambió de tamaño: se vuelve a dibujar el historial completo con el ancho nuevo."""
        ancho = max(30, ancho)
        if ancho == self.ancho:
            return
        self.ancho = ancho
        if not self.turnos:
            return
        nueva = PantallaLista()
        for turno in self.turnos:  # cuentas de usar y tirar: el estado real del turno (self.acc) no se toca
            self._cabecera(nueva, turno)
            self._dibujar(nueva, ejecutor.nuevo_acc(), turno, turno["eventos"])
        nueva.kind, nueva.text, nueva.since = self.pant.kind, self.pant.text, self.pant.since
        nueva.version = self.pant.version + 1
        self.pant = nueva

    # --------------------------------------------------------------------------------------- leer
    def leer(self):
        s = self.slot
        if s.log and s.log != self.log and os.path.exists(s.log):
            self._nuevo_turno(s)
        if not self.f:
            return
        datos = self.f.read()
        if not datos:
            return
        datos = self.resto + datos
        lineas = datos.split("\n")
        self.resto = lineas.pop()
        eventos = []
        for ln in lineas:
            try:
                eventos.append(json.loads(ln))
            except ValueError:
                continue
        turno = self.turnos[-1]
        turno["eventos"] += eventos
        self._dibujar(self.pant, self.acc, turno, eventos)

    def _nuevo_turno(self, s):
        if self.f:
            self.f.close()
        self.log = s.log
        self.f = open(s.log, encoding="utf-8", errors="replace")
        self.resto = ""
        self.acc = ejecutor.nuevo_acc()
        self.pant.set("pensando", "Pensando")
        self.inicio = s.inicio or time.time()
        t = s.tarea or {}
        turno = {"titulo": f"{t.get('id', '?')} · {t.get('titulo', '')} · intento {t.get('intentos') or 1}",
                 "repo": "", "eventos": []}
        self.turnos = (self.turnos + [turno])[-self.TURNOS:]
        self._cabecera(self.pant, turno)

    def fondo_activo(self, t):
        """Trabajos de segundo plano para el panel: los que corren y los que terminaron hace poco."""
        out = []
        for f in self.acc.get("fondo", {}).values():
            if f["fin"] is None or t - f["fin"] < 6:
                out.append(f)
        return out


# ----------------------------------------------------------------------------------------------- widgets

class Flujo(VerticalScroll):
    """Historial de acciones de un ejecutor; se queda abajo salvo que el usuario suba a leer."""

    def compose(self):
        yield Static(id="texto")

    def poner(self, renglones):
        abajo = self.scroll_y >= self.max_scroll_y - 1
        self.query_one("#texto", Static).update(ansi_historial(renglones))
        if abajo:
            self.call_after_refresh(self.scroll_end, animate=False)


class PanelEjecutor(Vertical):
    BAJO = 26  # renglones: con menos, el banner va en un renglón y los recuadros sin márgenes

    def __init__(self, seguidor, **kw):
        super().__init__(**kw)
        self.seg = seguidor
        self.version = -1

    def compose(self):
        yield Static(id="banner-ej", classes="banner-ejecutor")
        yield Static(id="cabecera", classes="cabecera")
        yield Flujo(classes="flujo")
        yield Static(id="vivo", classes="vivo")

    def on_resize(self, ev):
        """El banner se arma para el ancho real del panel (grande, chico o una línea) y se rehace al cambiar."""
        ad = self.seg.ad
        palabra = ad.banner if ad else self.seg.slot.cli.upper()
        sub = estilo.subtitulo_banner(palabra)
        bajo = ev.size.height < self.BAJO
        self.set_class(bajo, "bajo")
        if bajo:  # poco alto: el banner en un renglón, junto a su subtítulo; lo que importa es lo que hace el ejecutor
            texto = "  " + estilo.banner_linea(palabra) + "   " + sub
        else:
            filas = estilo.banner_adaptativo(palabra, ev.size.width)
            texto = "\n".join("  " + x for x in filas) + ("\n\n  " + sub if len(filas) > 1 else "\n  " + sub)
        self.query_one("#banner-ej", Static).update(ansi(texto))

    def refrescar(self):
        flujo = self.query_one(Flujo)
        ancho = flujo.content_region.width - 1  # menos la barra de desplazamiento
        if ancho > 0:
            self.seg.poner_ancho(ancho)
        if self.seg.pant.version != self.version:
            self.version = self.seg.pant.version
            flujo.poner(self.seg.pant.renglones)

    MAX_VIVO = 10  # renglones como máximo: el estado y hasta ~4 trabajos en segundo plano con su última acción

    def animar(self, t):
        s = self.seg.slot
        tarea = s.tarea or {}
        cab = (f"\033[1m{estilo.pinta('texto', s.nombre)}  "
               f"{estilo.pinta('marca_clara', tarea.get('id', ''))}  "
               f"{estilo.pinta('ia', s.modelo or 'modelo de config.json')}  "
               f"{estilo.pinta('tenue', s.fase + (' · ' + s.detalle if s.detalle else ''))}")
        cabecera = self.query_one("#cabecera", Static)
        cabecera.update(ansi(estilo.recortar(cab, max(10, cabecera.content_region.width))))
        filas = []
        if s.fase == "trabajando" and self.seg.acc.get("status") not in (None, "SIN_RESULTADO"):
            filas.append(f"  {estilo.carga(t)} {estilo.brillo('Turno terminado · el supervisor revisa el resultado', t)}")
        elif s.fase == "trabajando":
            p = self.seg.pant
            filas.append(estilo.estado(p.text, t, p.since, s.inicio))
        elif s.fase == "verificando":
            filas.append(f"  {estilo.arco(t)} {estilo.brillo('Verificando con las pruebas del proyecto', t)}"
                         f"{estilo.pinta('tenue', '  ' + estilo.duracion(t - s.inicio))}")
        elif s.fase == "deteniendo":
            filas.append(f"  {estilo.pulso('Deteniendo · ' + s.detalle, t)}")
        elif s.fase == "remoto":
            filas.append(f"  {estilo.rombo(t)} {estilo.brillo(s.detalle or 'en un satélite', t)}"
                         f"{estilo.pinta('tenue', '  por GitHub · ' + estilo.duracion(t - s.inicio))}")
        elif self.app.sup.db.sin_cuota(s.nombre):
            hasta = self.app.sup.db.fuera_hasta(s.nombre)
            filas.append("  " + estilo.pinta("aviso", f"⊘  fuera hasta {hasta} · sus tareas pasan a otro ejecutor"))
        else:
            filas.append("  " + estilo.pinta("tenue", "○ libre · " + (
                "el supervisor paró: nada de la cola puede salir (flujo.cmd cola)" if self.app.sup.terminado
                and self.app.sup.db.tareas("pendiente") else "esperando una tarea de la cola")))
        # El panel ya tiene su relleno: el estado va pegado a su borde, sin sangría propia.
        filas = [x[2:] if x.startswith("  ") else x for x in filas]
        vivo = self.query_one("#vivo", Static)
        ancho = max(20, vivo.content_region.width)
        alto = self.MAX_VIVO
        fondo = self.seg.fondo_activo(t) if s.fase in ("trabajando", "deteniendo") else []
        if not fondo:  # sin trabajos en segundo plano, el panel es solo el estado (una línea)
            vivo.update(ansi("\n".join(estilo.recortar(x, ancho) for x in filas)))
            return
        activos = sum(1 for f in fondo if f["fin"] is None)
        filas += ["", "\033[1m" + estilo.pinta("texto", "En segundo plano")
                  + estilo.pinta("tenue", f"  {activos} activo{'s' if activos != 1 else ''}")]
        arbol = []
        for i, f in enumerate(fondo):
            arbol += estilo.trabajo_fondo(f["tipo"], f["nombre"], f["ultimo"], t, f["inicio"], f["fin"],
                                          ultimo=i == len(fondo) - 1)
        cabe = alto - len(filas)
        if len(arbol) > cabe:
            arbol = arbol[:cabe - 1] + ["  " + estilo.pinta("tenue", f"   … y {len(fondo)} trabajos en total")]
        filas += arbol
        vivo.update(ansi("\n".join(estilo.recortar(x, ancho) for x in filas[:alto])))


class Caja(Static):
    """Sección del tablero con el mismo estilo que «En segundo plano»: un encabezado (título y línea que se
    desvanece) y el contenido debajo, sin recuadro. Su tamaño lo fija el CSS, no el contenido: nada se mueve."""

    def __init__(self, titulo, acento=None, **kw):
        super().__init__(**kw)
        self.titulo, self.acento, self._compacto = titulo, acento, False

    @property
    def compacto(self):  # sin el renglón en blanco
        return self._compacto or self.has_class("apretada")

    @compacto.setter
    def compacto(self, v):
        self._compacto = v

    def on_resize(self, ev):
        """Con menos de seis renglones de alto, los márgenes de adentro no dejaban lugar para el contenido: se quitan."""
        self.set_class(self.outer_size.height < 6, "apretada")

    @property
    def ancho(self):
        return max(10, self.content_region.width)

    @property
    def alto(self):
        return max(1, self.content_region.height - (1 if self.compacto else 2))  # menos el título y el renglón en blanco

    def poner(self, lineas, titulo=None):
        """Título en negrita (y su cuenta en tenue) y el contenido debajo, dentro del panel."""
        nombre, _, cuenta = (titulo or self.titulo).partition(" · ")
        encabezado = f"\033[1m{estilo.pinta(self.acento or 'texto', nombre)}" + (
            estilo.pinta("tenue", "  " + cuenta) if cuenta else "")
        cuerpo = [estilo.recortar(x, self.ancho) for x in lineas[:self.alto]]
        self.update(ansi("\n".join([encabezado] + ([] if self.compacto else [""]) + cuerpo)))


def anotar_error(datos, que, e):
    """Un fallo de la pantalla queda escrito (logs/interfaz-errores.log): no tiene dónde más verse."""
    try:
        path = os.path.join(datos, "logs", "interfaz-errores.log")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {que}: " + "".join(
                traceback.format_exception(type(e), e, e.__traceback__))[-4000:] + "\n")
    except (OSError, MemoryError):
        pass


def revivir_dibujo(driver):
    """Textual escribe en la terminal desde un hilo propio que muere con la primera excepción (sin memoria, por ejemplo). Desde
    ahí su fila se llena y la pantalla se queda bloqueada para siempre, con el supervisor andando. Se pone otro hilo y se
    vacía la fila del muerto, que suelta a quien esperaba. True si hizo falta."""
    viejo = getattr(driver, "_writer_thread", None)
    if viejo is None or viejo.is_alive() or not hasattr(viejo, "_queue"):
        return False
    nuevo = type(viejo)(viejo._file)
    nuevo.start()
    driver._writer_thread = nuevo
    for _ in range(20):  # el que esperaba lugar puede dejar algo más
        while not viejo._queue.empty():
            viejo._queue.get_nowait()
        time.sleep(0.02)
    return True


class BarraTeclas(Static):
    """Las teclas, abajo: primero las de la pestaña abierta y después las de siempre. Si no caben en un renglón, siguen en
    otro (la barra de Textual cortaba las que no cabían: en una ventana angosta no aparecían). Un clic en una la usa."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.zonas = []  # (renglón, desde, hasta, acción)

    def on_resize(self, ev):
        self.poner()

    def teclas(self):
        app = self.app
        propias, generales = [], []
        for b in app.BINDINGS:
            if not b.show or not b.description:
                continue
            nombre = b.action.split("(")[0]
            if nombre in app.POR_PESTANA:
                if app.check_action(nombre, ()):
                    propias.append(b)
            else:
                generales.append(b)
        return propias, generales

    def poner(self):
        ancho = max(10, (self.size.width or self.app.size.width) - 2)
        propias, generales = self.teclas()
        renglones, actual, x, self.zonas = [], Text(), 0, []
        for i, b in enumerate(propias + generales):
            tecla = b.key_display or b.key
            pieza = len(tecla) + 1 + len(b.description)
            sep = 4 if i == len(propias) and propias and x else 2 if x else 0
            if x and x + sep + pieza > ancho:
                renglones.append(actual)
                actual, x, sep = Text(), 0, 0
            actual.append(" " * sep)
            x += sep
            self.zonas.append((len(renglones), x, x + pieza, b.action))
            actual.append(tecla, style="bold #FBBF24")
            actual.append(" " + b.description, style="#94A3B8")
            x += pieza
        renglones.append(actual)
        self.update(Text("\n").join(renglones))

    async def on_click(self, ev):
        x = ev.x - 1  # el relleno de la izquierda
        for renglon, desde, hasta, accion in self.zonas:
            if renglon == ev.y and desde <= x < hasta:
                await self.app.run_action(accion)
                return


class ParaTi(Caja):
    """«Para ti»: con lecciones por decidir, un clic abre las preguntas (lo mismo que la tecla l)."""

    def on_click(self, ev):
        if self.app._cache.get("lecciones"):
            self.app.action_lecciones()


class ListaEjecutores(Static):
    """Columna con un renglón doble por ejecutor (estado animado, tarea y acción). Clic o rueda del ratón para elegir."""

    def on_click(self, ev):
        i = (ev.y - 3) // 2  # relleno de arriba + título + renglón en blanco; dos renglones por ejecutor
        if 0 <= i < len(self.app.seguidores):
            self.app.elegir(i)

    def on_mouse_scroll_down(self, ev):
        self.app.elegir(self.app.sel + 1)

    def on_mouse_scroll_up(self, ev):
        self.app.elegir(self.app.sel - 1)


class SelectorEjecutor(Static):
    """En ventanas angostas, la lista se vuelve una línea: ◀ 2/3 Falso B ▶ (clic en las flechas o rueda)."""

    def on_click(self, ev):
        ancho = self.size.width
        if ev.x <= 6:
            self.app.elegir(self.app.sel - 1)
        elif ev.x >= ancho - 6:
            self.app.elegir(self.app.sel + 1)

    def on_mouse_scroll_down(self, ev):
        self.app.elegir(self.app.sel + 1)

    def on_mouse_scroll_up(self, ev):
        self.app.elegir(self.app.sel - 1)


class PanelEjecutores(Horizontal):
    """Una sola pestaña para todos los ejecutores del proyecto (1, 2, 3…): la lista a la izquierda y la vista en vivo
    del elegido a la derecha. Con poco ancho, la lista se vuelve un selector de una línea."""

    def __init__(self, seguidores, **kw):
        super().__init__(**kw)
        self.seguidores = seguidores

    def compose(self):
        yield ListaEjecutores(id="ej-lista")
        with Vertical(id="ej-der"):
            yield SelectorEjecutor(id="ej-selector")
            with ContentSwitcher(id="ej-switch", initial="ej0"):
                for i, seg in enumerate(self.seguidores):
                    yield PanelEjecutor(seg, id=f"ej{i}")

    def on_resize(self, ev):
        angosto = ev.size.width < 100
        self.query_one("#ej-lista").display = not angosto
        self.query_one("#ej-selector").display = angosto


class PanelTablero(Vertical):
    """Diseño fijo: banner, ejecutores (dos renglones cada uno), cola y Para ti lado a lado (se llevan el espacio
    que sobra) y una franja corta de eventos abajo."""

    def __init__(self, n_ejecutores, **kw):
        super().__init__(**kw)
        self.n = n_ejecutores

    def compose(self):
        yield Static(id="banner", classes="banner")
        caja = Caja("Ejecutores", id="ejecutores", classes="caja")
        caja.styles.height = 2 * self.n + 4  # título, renglón en blanco y el relleno de arriba y abajo
        yield caja
        with Horizontal(id="fila-media"):
            yield Caja("Cola y consumo", id="resumen", classes="caja")
            yield ParaTi("Para ti", acento="aviso", id="parati", classes="caja")
        yield Caja("Eventos", id="eventos", classes="caja")

    BAJO = 34  # renglones: con menos, el banner va en un renglón y cada caja se compacta, para que se vea todo

    def on_resize(self, ev):
        """Angosto: «Cola» y «Para ti» una debajo de la otra; ancho: lado a lado. Bajo (una terminal ancha y de pocos
        renglones): banner de un renglón, un renglón por ejecutor y cajas sin márgenes; muy bajo, sin eventos."""
        bajo = ev.size.height < self.BAJO
        self.set_class(bajo, "bajo")
        for c in self.query(Caja):
            c.compacto = bajo
        self.query_one("#ejecutores").styles.height = self.n + 1 if bajo else 2 * self.n + 4
        self.query_one("#eventos").display = ev.size.height >= 20 + (self.n if bajo else 2 * self.n)
        fila = self.query_one("#fila-media")
        apilar = ev.size.width < 90
        fila.styles.layout = "vertical" if apilar else "horizontal"
        for c in fila.children:
            c.styles.width = "100%" if apilar else "1fr"
            c.styles.height = "1fr" if apilar else "100%"
        parati = self.query_one("#parati")
        parati.styles.margin = (1, 0, 0, 0) if apilar else (0, 0, 0, 1)


class PanelAuditorias(Vertical):
    """Lo que hace el harness con las auditorías: verificaciones en curso y sus últimos movimientos (arriba), las
    tareas cerradas con su veredicto (izquierda) y la auditoría elegida, formateada (derecha)."""

    def compose(self):
        yield Caja("Lo que hace el harness", id="aud-actividad", classes="caja")
        with Horizontal(id="aud-fila"):
            yield DataTable(id="aud-lista", cursor_type="row", zebra_stripes=True)
            with VerticalScroll(id="aud-visor"):
                yield Markdown("_Elige una tarea de la lista para ver su auditoría._", id="aud-md")

    def on_resize(self, ev):
        fila = self.query_one("#aud-fila")
        apilar = ev.size.width < 110
        fila.styles.layout = "vertical" if apilar else "horizontal"
        self.query_one("#aud-lista").styles.width = "100%" if apilar else 64
        self.query_one("#aud-lista").styles.height = 10 if apilar else "100%"
        self.query_one("#aud-visor").styles.margin = (1, 0, 0, 0) if apilar else (0, 0, 0, 1)


class Veredicto(ModalScreen):
    """El veredicto del usuario sobre una tarea cerrada (lo mismo que «flujo.cmd veredicto» del orquestador)."""
    BINDINGS = [Binding("escape", "cancelar", "Cancelar")]

    def __init__(self, tarea):
        super().__init__()
        self.tarea = tarea

    def compose(self):
        with Vertical(id="dialogo"):
            yield Label(f"Veredicto · {self.tarea['id']} {self.tarea['titulo']}", classes="titulo")
            yield Label("Se escribe en su auditoría existente. «Corrige» la devuelve a la cola con el motivo.")
            yield Input(placeholder="Motivo (obligatorio para corregir)", id="motivo")
            yield OptionList(Option("Acepta", id="acepta"), Option("Corrige", id="corrige"),
                             Option("Descarta", id="descarta"), id="opciones")

    def on_input_submitted(self, ev):
        self.query_one("#opciones", OptionList).focus()

    def on_option_list_option_selected(self, ev):
        self.dismiss({"decision": ev.option.id, "motivo": self.query_one("#motivo", Input).value.strip()})

    def action_cancelar(self):
        self.dismiss(None)


class PreguntaLeccion(ModalScreen):
    """Una lección propuesta, como pregunta con opciones (clic, o flechas y Enter). Primero la que recomienda el
    orquestador. La respuesta queda en LECCIONES.md."""
    BINDINGS = [Binding("escape", "cancelar", "Cancelar")]

    def __init__(self, leccion, i, total):
        super().__init__()
        self.leccion, self.i, self.total = leccion, i, total

    def compose(self):
        x = self.leccion
        opciones = {"aprobar": "Aprobar: va en las instrucciones de todas las tareas",
                    "descartar": "Descartar: queda en el registro, pero no se usa"}
        orden = sorted(opciones, key=lambda k: k != x["recomienda"])
        with Vertical(id="dialogo"):
            yield Label(f"¿Aprobar esta lección?  ·  {self.i} de {self.total}", classes="titulo")
            # Sin markup: el texto del ejecutor puede traer corchetes.
            yield Label(x["texto"], classes="leccion", markup=False)
            yield Label(f"La propone {x['ejecutor']} ({x['tarea']}, {x['fecha']}).", markup=False)
            yield Label(f"El orquestador recomienda {x['recomienda']}: {x['porque']}" if x["recomienda"] else
                        "El orquestador todavía no dio su recomendación.", id="recomendacion", markup=False)
            yield OptionList(*[Option(opciones[k] + (" (recomendada)" if k == x["recomienda"] else ""), id=k)
                               for k in orden], Option("Decidir después", id="despues"), id="opciones")
            yield Input(placeholder="Otra redacción (opcional): Enter la aprueba con este texto", id="redaccion")

    def on_mount(self):
        self.query_one("#opciones", OptionList).focus()

    def on_option_list_option_selected(self, ev):
        self.dismiss({"opcion": ev.option.id, "redaccion": self.query_one("#redaccion", Input).value.strip()})

    def on_input_submitted(self, ev):
        if ev.value.strip():
            self.dismiss({"opcion": "aprobar", "redaccion": ev.value.strip()})

    def action_cancelar(self):
        self.dismiss(None)


class NuevoEjecutor(ModalScreen):
    """Suma un ejecutor al proyecto: nombre, modelo (opcional) y su CLI (Enter en la lista lo agrega)."""
    BINDINGS = [Binding("escape", "cancelar", "Cancelar")]

    def __init__(self, clis):
        super().__init__()
        self.clis = clis  # [(clave, nombre visible)]

    def compose(self):
        with Vertical(id="dialogo"):
            yield Label("Nuevo ejecutor", classes="titulo")
            yield Label("Se guarda en config.json y rige en segundos (actualización en caliente); nadie se detiene. "
                        "Una CLI nueva se declara con «flujo.cmd cli-agregar».")
            yield Input(placeholder="Nombre (p. ej. Gemini 2)", id="nombre")
            yield Input(placeholder="Modelo (opcional; si no, el de la CLI en config.json)", id="modelo")
            yield OptionList(*[Option(f"{nombre}  ·  {clave}", id=clave) for clave, nombre in self.clis], id="opciones")

    def on_input_submitted(self, ev):
        self.focus_next()

    def on_option_list_option_selected(self, ev):
        nombre = self.query_one("#nombre", Input).value.strip()
        if not nombre:
            self.query_one("#nombre", Input).focus()
            return
        self.dismiss({"nombre": nombre, "cli": ev.option.id, "modelo": self.query_one("#modelo", Input).value.strip()})

    def action_cancelar(self):
        self.dismiss(None)


class NuevaApi(ModalScreen):
    """Alta de un ejecutor por API, primer paso: el proveedor y su clave."""
    BINDINGS = [Binding("escape", "cancelar", "Cancelar")]

    def compose(self):
        from harness.api.proveedores import PROVEEDORES, es_local
        with Vertical(id="dialogo"):
            yield Label("MECAI · Ejecutor por API", classes="titulo")
            yield Label("Trabaja directo con el proveedor, sin CLI. La clave se guarda cifrada con tu cuenta de Windows, "
                        "fuera del proyecto, y no va en config.json. Un servidor local no la necesita.")
            yield Input(placeholder="Clave de API (vacío: la ya guardada, o servidor local)", password=True, id="clave")
            yield Input(placeholder="Otra dirección (opcional), p. ej. http://localhost:8080/v1", id="url")
            yield OptionList(*[Option(v[0] + ("  ·  local" if es_local(v[2]) else ""), id=k)
                               for k, v in PROVEEDORES.items()], id="opciones")

    def on_input_submitted(self, ev):
        self.focus_next()

    def on_option_list_option_selected(self, ev):
        self.dismiss({"proveedor": ev.option.id, "clave": self.query_one("#clave", Input).value.strip(),
                      "url": self.query_one("#url", Input).value.strip()})

    def action_cancelar(self):
        self.dismiss(None)


class ModeloApi(ModalScreen):
    """Segundo paso: el modelo, de la lista que dio el servidor (escribir la filtra), y el nombre del ejecutor."""
    BINDINGS = [Binding("escape", "cancelar", "Cancelar")]

    def __init__(self, nombre, modelos, nota):
        super().__init__()
        self.nombre, self.modelos, self.nota = nombre, sorted(modelos), nota

    def compose(self):
        with Vertical(id="dialogo"):
            yield Label(f"MECAI · Modelo de {self.nombre}", classes="titulo")
            yield Label(self.nota, markup=False)
            yield Input(value=f"{self.nombre} API", placeholder="Nombre del ejecutor", id="nombre")
            yield Input(placeholder="Tope de tokens por día, p. ej. 600000 (vacío: sin tope; una API se cobra por uso)",
                        type="integer", id="tope")
            yield Input(placeholder="Modelo: escribe para filtrar; Enter usa lo escrito", id="modelo")
            yield OptionList(*self._opciones(""), id="opciones")

    def on_mount(self):
        self.query_one("#tope", Input).focus()

    def _opciones(self, filtro):
        return [Option(Text(m), id=f"m{i}") for i, m in enumerate(self.modelos) if filtro.lower() in m.lower()]

    def on_input_changed(self, ev):
        if ev.input.id == "modelo":
            lista = self.query_one("#opciones", OptionList)
            lista.clear_options()
            lista.add_options(self._opciones(ev.value.strip()))
            lista.highlighted = 0 if lista.option_count else None  # Enter en la lista elige la primera

    def on_input_submitted(self, ev):
        if ev.input.id != "modelo":
            self.focus_next()
        elif ev.value.strip():
            self._listo(ev.value.strip())

    def on_option_list_option_selected(self, ev):
        self._listo(self.modelos[int(ev.option.id[1:])])

    def _listo(self, modelo):
        self.dismiss({"modelo": modelo, "nombre": self.query_one("#nombre", Input).value.strip(),
                      "tope": max(0, int(self.query_one("#tope", Input).value or 0))})

    def action_cancelar(self):
        self.dismiss(None)


class Ajustes(ModalScreen):
    """Los ajustes del proyecto, por grupos: un clic (o Enter) cambia el elegido. Cada cambio se guarda al momento en su
    archivo; el harness lo aplica al cerrar esta pantalla, sin detener a nadie."""
    BINDINGS = [Binding("escape", "cerrar", "Cerrar")]

    def __init__(self, datos):
        super().__init__()
        self.datos, self.filas = datos, {}

    def compose(self):
        with Vertical(id="dialogo"):
            yield Label("Ajustes", classes="titulo")
            yield Label("Enter o clic cambia el elegido; Esc cierra. Se guarda al momento y rige en segundos, sin detener a "
                        "nadie. En gris, lo que está por omisión.")
            yield OptionList(id="opciones")

    def on_mount(self):
        self._llenar()
        self.query_one("#opciones", OptionList).focus()

    def on_resize(self, ev):
        self._llenar()

    def _llenar(self):
        lista = self.query_one("#opciones", OptionList)
        elegido = lista.highlighted
        cfg = configuracion.cargar(self.datos)
        ancho = max(30, min(110, self.size.width * 96 // 100) - 12)
        nombre = max(18, ancho * 6 // 10)
        opciones, self.filas = [], {}
        for titulo, xs in ajustes.grupos(self.datos, cfg):
            opciones.append(Option(Text(("\n" if opciones else "") + titulo, style="bold #93C5FD"), disabled=True))
            for a in xs:
                v, escrito = ajustes.valor(cfg, a)
                t = Text("  " + (a.nombre if len(a.nombre) <= nombre - 4 else a.nombre[:nombre - 5] + "…").ljust(nombre - 2))
                vale, cabe = a.mostrar(v), ancho - nombre - 2
                t.append(vale if len(vale) <= cabe else vale[:cabe - 1] + "…", style="bold #FBBF24" if escrito else "#64748B")
                clave = f"a{len(self.filas)}"
                self.filas[clave] = a
                opciones.append(Option(t, id=clave))
        lista.clear_options()
        lista.add_options(opciones)
        lista.highlighted = elegido if elegido is not None and elegido < len(opciones) else 1 if len(opciones) > 1 else None

    def on_option_list_option_selected(self, ev):
        a = self.filas[ev.option.id]
        cfg = configuracion.cargar(self.datos)
        v, escrito = ajustes.valor(cfg, a)
        if a.tipo == "si_no":
            self._guardar(a, not v)
        else:
            self.app.push_screen(EditarAjuste(a, cfg, v if escrito else None), lambda r: r and self._guardar(a, r["valor"]))

    def _guardar(self, a, v):
        try:
            ajustes.guardar(self.datos, a, v)
        except (OSError, ValueError) as e:
            self.app.notify(str(e), severity="error", timeout=12, markup=False)
        self._llenar()

    def action_cerrar(self):
        self.dismiss(None)


class EditarAjuste(ModalScreen):
    """Un ajuste: su valor y para qué sirve. Si es un modelo, con la lista que ofrece su CLI o su API."""
    BINDINGS = [Binding("escape", "cancelar", "Cancelar")]

    def __init__(self, ajuste, cfg, actual):
        super().__init__()
        self.ajuste, self.cfg, self.actual, self.modelos = ajuste, cfg, actual, []

    def compose(self):
        a = self.ajuste
        with Vertical(id="dialogo"):
            yield Label((f"{a.ejecutor['nombre']} · " if a.ejecutor else "") + a.nombre, classes="titulo", markup=False)
            notas = [a.ayuda, f"0: {a.cero}." if a.cero else "", f"Por omisión: {a.mostrar(a.omision)}."
                     if a.omision is not None else ""]
            yield Label(" ".join(x for x in notas if x) or "Vacío: se quita.", markup=False)
            yield Input(value="" if self.actual is None else str(self.actual), id="valor",
                        placeholder="Vacío: por omisión" + (f" ({a.unidad})" if a.unidad else ""))
            yield Label("", id="error", markup=False)
            if a.tipo == "modelo":
                yield OptionList(id="opciones")

    def on_mount(self):
        self.query_one("#valor", Input).focus()
        if self.ajuste.tipo != "modelo":
            return
        self.query_one("#error", Label).update("Pidiendo la lista de modelos…")

        def trabajo():  # en otro hilo: la CLI o la red pueden tardar
            try:
                lista, nota = ajustes.modelos(self.cfg, self.ajuste.ejecutor), ""
            except Exception as e:
                lista, nota = [], f"No se pudo leer la lista: {e}"
            if self.is_attached:
                self.app.call_from_thread(self._con_modelos, lista, nota or (
                    "Elige uno, o escribe para filtrar." if lista else "No da una lista: escríbelo."))
        threading.Thread(target=trabajo, daemon=True).start()

    def _con_modelos(self, lista, nota):
        if not self.is_attached:
            return
        self.modelos = lista
        self.query_one("#error", Label).update(nota)
        self._filtrar("")

    def _filtrar(self, filtro):
        lista = self.query_one("#opciones", OptionList)
        lista.clear_options()
        lista.add_options([Option(Text(m), id=f"m{i}") for i, m in enumerate(self.modelos) if filtro.lower() in m.lower()])

    def on_input_changed(self, ev):
        if self.modelos:
            self._filtrar("" if ev.value.strip() == (self.actual or "") else ev.value.strip())

    def on_input_submitted(self, ev):
        try:
            self.dismiss({"valor": self.ajuste.leer(ev.value)})
        except ValueError as e:
            self.query_one("#error", Label).update(str(e))

    def on_option_list_option_selected(self, ev):
        self.dismiss({"valor": self.modelos[int(ev.option.id[1:])]})

    def action_cancelar(self):
        self.dismiss(None)


class NuevaTarea(ModalScreen):
    BINDINGS = [Binding("escape", "cancelar", "Cancelar")]

    def compose(self):
        with Vertical(id="dialogo"):
            yield Label("Nueva tarea", classes="titulo")
            yield Input(placeholder="Título (obligatorio)", id="titulo")
            yield Input(placeholder="Qué hay que hacer y cómo se comprueba", id="desc")
            yield Input(placeholder="Archivos o carpetas que toca, separados por espacio (vacío: corre sola)",
                        id="archivos")
            yield Input(placeholder="Solo para este ejecutor (nombre o CLI; vacío: cualquiera)", id="ejecutor")
            with Horizontal(classes="botones"):
                yield Button("Agregar", variant="primary", id="ok")
                yield Button("Cancelar", id="no")

    def on_button_pressed(self, ev):
        self._cerrar(ev.button.id == "ok")

    def on_input_submitted(self, ev):
        self._cerrar(True)

    def action_cancelar(self):
        self.dismiss(None)

    def _cerrar(self, ok):
        if not ok:
            self.dismiss(None)
            return
        titulo = self.query_one("#titulo", Input).value.strip()
        if not titulo:
            self.query_one("#titulo", Input).focus()
            return
        self.dismiss({"titulo": titulo, "desc": self.query_one("#desc", Input).value.strip(),
                      "archivos": self.query_one("#archivos", Input).value.split(),
                      "ejecutor": self.query_one("#ejecutor", Input).value.strip() or None})


class EditorMec(ModalScreen):
    """Las órdenes del proyecto (ajustes/mec.txt). No se guarda con errores, ni encima de lo que otro cambió mientras tanto."""
    BINDINGS = [Binding("escape", "cancelar", "Cancelar"), Binding("ctrl+s", "guardar", "Guardar")]

    def __init__(self, datos):
        super().__init__()
        self.ruta = os.path.join(datos, mec.ARCHIVO)
        self.antes = self._leer()

    def _leer(self):
        try:
            with open(self.ruta, encoding="utf-8-sig") as f:
                return f.read()
        except FileNotFoundError:
            return ""

    def compose(self):
        with Vertical(id="dialogo"):
            yield Label("Órdenes del proyecto (mec)", classes="titulo")
            yield Label("Variables arriba («godot = C:/…»). Después, «mec nombre dato:» y sus pasos, uno por renglón, en el orden en "
                        "que corren. Quién las usa: tecla c.", markup=False)
            yield TextArea(self.antes, id="texto", show_line_numbers=True, soft_wrap=False)
            yield Label("", id="error", markup=False)
            with Horizontal(classes="botones"):
                yield Button("Guardar (Ctrl+S)", variant="primary", id="ok")
                yield Button("Cancelar", id="no")

    def on_mount(self):
        self.query_one("#texto").focus()
        self._revisar()

    def on_text_area_changed(self, ev):
        self._revisar()

    def _revisar(self):
        libro = mec.interpretar(self.query_one("#texto", TextArea).text)
        self.query_one("#error", Label).update(
            "  ".join(f"Renglón {r}: {t}." for r, _, t in libro.errores[:2]) if libro.errores else
            f"Listo: {', '.join('mec ' + libro.mecs[n].firma() for n in libro.mecs)}" if libro.mecs else "Ninguna todavía.")
        return libro

    def on_button_pressed(self, ev):
        self.action_guardar() if ev.button.id == "ok" else self.dismiss(None)

    def action_cancelar(self):
        self.dismiss(None)

    def action_guardar(self):
        if self._revisar().errores:
            self.app.notify("Corrige lo que se indica abajo: así no se guarda", severity="warning")
            return
        try:
            if self._leer() != self.antes:
                raise ValueError("el archivo cambió mientras lo editabas: copia lo tuyo, cierra y vuelve a abrirlo")
            os.makedirs(os.path.dirname(self.ruta), exist_ok=True)
            with open(self.ruta + ".tmp", "w", encoding="utf-8") as f:
                f.write(self.query_one("#texto", TextArea).text.rstrip() + "\n")
            os.replace(self.ruta + ".tmp", self.ruta)
        except (OSError, ValueError) as e:
            self.app.notify(f"No se guardó: {e}", severity="error", timeout=12, markup=False)
            return
        self.dismiss(True)


class Reasignar(ModalScreen):
    """Reasignación de emergencia: a qué ejecutor pasa la tarea (Enter elige) y, si quieres, por qué."""
    BINDINGS = [Binding("escape", "cancelar", "Cancelar")]

    def __init__(self, tarea, actual, ejecutores):
        super().__init__()
        self.tarea, self.actual, self.ejecutores = tarea, actual, ejecutores

    def compose(self):
        with Vertical(id="dialogo"):
            yield Label(f"Reasignar {self.tarea['id']} · {self.tarea['titulo']}", classes="titulo")
            yield Label(f"Ahora: {self.actual or 'sin ejecutor fijo'}. Si está corriendo, se detiene y su avance pasa "
                        "al elegido (no gasta un intento).")
            yield Input(placeholder="Motivo (opcional): va lento, se trabó, mal camino…", id="motivo")
            yield OptionList(*[Option(n, id=n) for n in self.ejecutores if n != self.actual],
                             Option("Cualquiera (el que convenga)", id="*"), id="opciones")

    def on_mount(self):
        self.query_one("#opciones", OptionList).focus()

    def on_option_list_option_selected(self, ev):
        motivo = self.query_one("#motivo", Input).value.strip() or "pedido del usuario"
        self.dismiss({"ejecutor": None if ev.option.id == "*" else ev.option.id, "motivo": motivo})

    def on_input_submitted(self, ev):
        self.query_one("#opciones", OptionList).focus()

    def action_cancelar(self):
        self.dismiss(None)


AYUDA = """\
# Teclas

**En todas las pestañas**

| Tecla | Qué hace |
|---|---|
| `1` `2` `3` `4` · `tab` | Tablero · Ejecutores · Cola · Auditorías · pestaña siguiente |
| `a` | agregar una tarea |
| `n` | sumar un ejecutor (rige en segundos) |
| `l` | responder las lecciones propuestas (o clic en «Para ti») |
| `k` | MECAI: sumar un ejecutor por API (Anthropic, Gemini, LM Studio…), con su clave y modelo |
| `c` | ajustes: modelo y tope de cada ejecutor, cuándo se llama al orquestador, topes, tiempos y horario |
| `m` | mec: las órdenes propias del proyecto, con sus variables y sus pasos en orden |
| `u` | actualizaciones: si hay una versión nueva de HiveAI en GitHub, qué trae, e instalarla |
| `g` | publicar en GitHub: dirección del remoto, rama y si lo aceptado sube solo |
| `p` | pausar o reanudar (lo que corre termina) |
| `s` | detener todo |
| `?` | esta ayuda |
| `q` | salir (las tareas en curso vuelven a la cola) |

**Ejecutores**

| Tecla | Qué hace |
|---|---|
| `[` `]` · rueda · clic | ejecutor anterior · siguiente |
| `d` | detener su tarea (queda en Para ti) |
| `e` | reasignar su tarea a otro ejecutor (su avance pasa con ella) |

**Cola**

| Tecla | Qué hace |
|---|---|
| `e` | reasignar la tarea elegida |
| `r` | reintentar una tarea bloqueada |

**Auditorías**

| Tecla | Qué hace |
|---|---|
| `v` | veredicto: acepta, corrige o descarta (se escribe en su auditoría) |
| `r` | reintentar una tarea bloqueada |

`Esc` cierra esta ayuda.
"""


class Actualizar(ModalScreen):
    """Tecla u: la versión publicada en GitHub, lo que trae y un botón para instalarla."""
    BINDINGS = [Binding("escape", "cerrar", "Cerrar")]

    def __init__(self, cfg, datos):
        super().__init__()
        self.cfg, self.datos, self.nueva = cfg, datos, None

    def compose(self):
        with VerticalScroll(id="dialogo"):
            yield Label("Actualizaciones", classes="titulo")
            yield Label(f"Tienes HiveAI {ui.VERSION}. Buscando en GitHub…", id="estado", markup=False)
            yield Markdown("", id="notas")
            with Horizontal(classes="botones"):
                yield Button("Instalar", variant="primary", id="instalar", disabled=True)
                yield Button("Cerrar", id="cerrar")

    def on_mount(self):
        from harness.comun import releases
        if not releases.repositorio(self.cfg):
            self.query_one("#estado", Label).update("Falta el repositorio donde se publican las versiones: «Repositorio de "
                                                    "versiones» en los ajustes (tecla c), como dueño/HiveAI.")
            return

        def trabajo():
            try:
                u, error = releases.ultima(self.cfg), ""
            except ValueError as e:
                u, error = None, str(e)
            self.app.call_from_thread(self._listo, u, error)
        threading.Thread(target=trabajo, daemon=True).start()

    def _listo(self, u, error):
        from harness.comun import releases
        if not self.is_attached:
            return
        if error:
            self.query_one("#estado", Label).update(f"No se pudo consultar: {error}")
            return
        if releases.version(u["version"]) <= releases.version(ui.VERSION):
            self.query_one("#estado", Label).update(f"Tienes la última versión ({ui.VERSION}).")
            return
        self.nueva = u
        self.query_one("#estado", Label).update(f"Hay una versión nueva: {u['version']}. Instalarla no toca tus datos ni detiene "
                                                "lo que corre; la anterior queda guardada («flujo.cmd actualizar --volver»).")
        self.query_one("#notas", Markdown).update(u["notas"] or "_Sin notas._")
        self.query_one("#instalar", Button).disabled = False

    def on_button_pressed(self, ev):
        if ev.button.id == "cerrar":
            self.dismiss(None)
            return
        from harness.comun import releases
        ev.button.disabled = True
        estado = self.query_one("#estado", Label)

        def trabajo():
            try:
                texto = releases.instalar(self.cfg, self.datos, lambda t: self.app.call_from_thread(estado.update, t))
            except (OSError, ValueError) as e:
                texto = f"No se instaló: {e}"
            self.app.call_from_thread(estado.update, texto)
        threading.Thread(target=trabajo, daemon=True).start()

    def action_cerrar(self):
        self.dismiss(None)


class Publicar(ModalScreen):
    """Publicación en el remoto (GitHub u otro): dirección, rama y si lo aceptado sube solo."""
    BINDINGS = [Binding("escape", "cancelar", "Cancelar")]

    def __init__(self, conf, url):
        super().__init__()
        self.conf, self.url = conf, url

    def compose(self):
        estado = "activa" if self.conf["activo"] else "desactivada"
        with Vertical(id="dialogo"):
            yield Label("Publicar en el remoto", classes="titulo")
            yield Label(f"Ahora: {estado}. Si está activa, cada tarea aceptada (pruebas, auditoría y visto bueno) se "
                        "integra y sube sola. Nunca se fuerza: un conflicto o un rechazo pasa a Para ti. Usa las "
                        "credenciales de git que ya tengas.")
            yield Input(value=self.url, placeholder="Dirección del repositorio (p. ej. https://github.com/usuario/proyecto.git)",
                        id="url")
            yield Input(value=self.conf["remoto"], placeholder="Nombre del remoto (origin)", id="remoto")
            yield Input(value=self.conf["rama"], placeholder="Rama de destino (main)", id="rama")
            yield OptionList(Option("Activar la publicación automática", id="activar"),
                             Option("Desactivarla", id="desactivar"),
                             Option("Solo guardar la dirección del remoto", id="remoto"), id="opciones")

    def on_input_submitted(self, ev):
        self.focus_next()

    def on_option_list_option_selected(self, ev):
        v = lambda i: self.query_one(i, Input).value.strip()  # noqa: E731
        self.dismiss({"url": v("#url"), "remoto": v("#remoto") or "origin", "rama": v("#rama") or "main",
                      "accion": ev.option.id})

    def action_cancelar(self):
        self.dismiss(None)


class Ayuda(ModalScreen):
    BINDINGS = [Binding("escape", "cerrar", "cerrar"), Binding("question_mark", "cerrar", "cerrar")]

    def compose(self):
        with VerticalScroll(id="dialogo"):
            yield Markdown(AYUDA)

    def action_cerrar(self):
        self.dismiss(None)


class Confirmar(ModalScreen):
    BINDINGS = [Binding("escape", "no", "Cancelar")]

    def __init__(self, pregunta, si, no="Cancelar"):
        super().__init__()
        self.pregunta, self.si, self.no = pregunta, si, no

    def compose(self):
        with Vertical(id="dialogo"):
            yield Label(self.pregunta, classes="titulo")
            with Horizontal(classes="botones"):
                yield Button(self.si, variant="error", id="si")
                yield Button(self.no, id="no")

    def on_button_pressed(self, ev):
        self.dismiss(ev.button.id == "si")

    def action_no(self):
        self.dismiss(False)


# ----------------------------------------------------------------------------------------------- aplicación

class FlujoApp(App):
    TITLE = "HiveAI"
    CSS = """
    /* Paneles: fondo apenas más claro que la pantalla y una barra de acento a la izquierda; sin recuadros. */
    $fondo: #0B1220;
    $panel: #111B2E;
    $panel-foco: #16233B;
    $acento: #3B82F6;
    $apagado: #1E2A44;
    Screen { background: $fondo; }
    TabbedContent { height: 1fr; }
    Tabs { background: $fondo; }
    Tab { color: #64748B; }
    Tab.-active { color: #E2E8F0; text-style: bold; }
    Underline > .underline--bar { color: $acento; background: $apagado; }
    #barra { height: 1; background: $panel; padding: 0 1; }
    /* Renglones sin partir (se recortan con …) en lo que dibuja el harness; el visor de auditorías sí envuelve. */
    .caja, #barra, .cabecera, .vivo, #texto, .banner, .banner-ejecutor { text-wrap: nowrap; text-overflow: ellipsis; }
    .banner, .banner-ejecutor { height: auto; padding: 1 0 0 0; }
    .cabecera { height: 3; margin: 1 1 0 1; padding: 1 2; background: $panel; border-left: tall $acento; }
    .flujo { height: 1fr; margin: 1 1 0 1; scrollbar-size-vertical: 1; scrollbar-color: $apagado;
             scrollbar-background: $fondo; }
    .vivo { height: auto; max-height: 12; margin: 1 1 1 1; padding: 1 2; background: $panel;
            border-left: tall $apagado; }
    PanelTablero { height: 1fr; padding: 0 1; }
    .caja { background: $panel; border-left: tall $acento; padding: 1 2; }
    .caja.apretada { padding: 0 2; }
    #ejecutores { margin: 1 0 0 0; }
    #fila-media { height: 1fr; min-height: 8; margin: 1 0 0 0; }
    #fila-media > .caja { height: 100%; }
    #resumen { width: 1fr; }
    #parati { width: 1fr; margin: 0 0 0 1; border-left: tall #F59E0B; }
    #eventos { height: 9; margin: 1 0 1 0; border-left: tall $apagado; }
    DataTable { height: 1fr; margin: 1; background: $panel; }
    NuevaTarea, Confirmar, Reasignar, Veredicto, NuevoEjecutor, PreguntaLeccion, NuevaApi, ModeloApi, Ayuda, Publicar, Ajustes, EditarAjuste, Actualizar { align: center middle;
        background: #0B1220 70%; }
    Ayuda #dialogo { max-height: 90%; }
    Ayuda Markdown { background: $panel; }
    BarraTeclas { height: auto; max-height: 6; background: $panel; padding: 0 1; }
    /* Poco alto: lo que importa cabe, sin márgenes ni banner grande. */
    PanelTablero.bajo .caja { padding: 0 2; }
    PanelTablero.bajo #ejecutores, PanelTablero.bajo #fila-media { margin: 0; }
    PanelTablero.bajo #fila-media { min-height: 3; }
    PanelTablero.bajo #fila-media > #parati { margin: 0 0 0 1; }
    PanelTablero.bajo #eventos { height: 5; margin: 0; }
    PanelTablero.bajo .banner { padding: 0; }
    PanelEjecutor.bajo .banner-ejecutor { padding: 0; }
    PanelEjecutor.bajo .cabecera { height: 1; padding: 0 2; margin: 0 1; }
    PanelEjecutor.bajo .flujo { margin: 0 1; }
    PanelEjecutor.bajo .vivo { margin: 0 1; padding: 0 2; }
    PanelEjecutores { height: 1fr; }
    #ej-lista { width: 36; height: 100%; margin: 1 0 1 1; padding: 1 1; background: $panel; border-left: tall $acento;
                overflow-y: auto; }
    #ej-der { width: 1fr; height: 100%; }
    #ej-switch { height: 1fr; }
    #ej-selector { height: 3; margin: 1 1 0 1; padding: 1 2; background: $panel; border-left: tall $acento;
                   display: none; }
    PanelAuditorias { height: 1fr; padding: 0 1; }
    #aud-actividad { height: 9; margin: 1 0 0 0; }
    #aud-fila { height: 1fr; margin: 1 0 1 0; }
    #aud-lista { width: 64; height: 100%; margin: 0; scrollbar-size-horizontal: 0; }
    #aud-visor { width: 1fr; height: 100%; background: $panel; border-left: tall $apagado; padding: 0 2;
                 scrollbar-size-vertical: 1; scrollbar-color: $apagado; }
    #aud-md { background: $panel; }
    #dialogo { width: 90; max-width: 96%; height: auto; padding: 1 3; background: $panel; border: none;
               border-left: tall $acento; }
    .titulo { text-style: bold; color: #E2E8F0; margin: 0 0 1 0; }
    #dialogo Label { color: #94A3B8; width: 100%; }
    #dialogo .titulo { color: #E2E8F0; }
    #dialogo .leccion { color: #E2E8F0; margin: 0 0 1 0; width: 100%; }
    #dialogo #recomendacion { color: #FBBF24; width: 100%; }
    /* Campos de texto: un bloque de fondo con barra a la izquierda que se ilumina con el foco. */
    #dialogo Input { margin: 1 0 0 0; height: 3; padding: 1 1; background: $fondo; color: #E2E8F0;
                     border: none; border-left: tall $apagado; }
    #dialogo Input:focus { background: $panel-foco; border-left: tall $acento; }
    #dialogo Input > .input--placeholder { color: #475569; }
    #opciones { height: auto; max-height: 12; margin: 1 0 0 0; padding: 0 1; background: $fondo; border: none;
                border-left: tall $apagado; }
    #opciones:focus { border-left: tall $acento; background: $panel-foco; }
    #opciones > .option-list--option-highlighted { background: #1D4ED8; color: #FFFFFF; text-style: bold; }
    Ajustes #dialogo, EditorMec #dialogo { width: 110; height: 90%; }
    EditorMec TextArea { height: 1fr; margin: 1 0 0 0; background: $fondo; border: none; border-left: tall $apagado; }
    EditorMec TextArea:focus { border-left: tall $acento; }
    Ajustes #opciones { height: 1fr; max-height: 100%; }
    #dialogo #error { color: #FBBF24; margin: 1 0 0 0; }
    .botones { height: auto; margin: 1 0 0 0; align-horizontal: right; }
    .botones Button { margin: 0 0 0 2; min-width: 14; height: 3; border: none; background: $apagado; color: #CBD5E1; }
    .botones Button:focus { background: $panel-foco; text-style: bold; }
    .botones Button.-primary { background: #1D4ED8; color: #FFFFFF; }
    .botones Button.-error { background: #7F1D1D; color: #FEE2E2; }
    """
    BINDINGS = [
        # La barra de abajo muestra solo las de la pestaña abierta (check_action); «?» las muestra todas.
        Binding("left_square_bracket", "ejecutor(-1)", "anterior", key_display="["),
        Binding("right_square_bracket", "ejecutor(1)", "siguiente", key_display="]"),
        Binding("d", "detener", "detener"),
        Binding("e", "reasignar", "reasignar"),
        Binding("r", "reintentar", "reintentar"),
        Binding("v", "veredicto", "veredicto"),
        Binding("a", "agregar", "tarea"),
        Binding("n", "nuevo_ejecutor", "ejecutor"),
        Binding("k", "nueva_api", "MECAI"),
        Binding("l", "lecciones", "lecciones"),
        Binding("c", "ajustes", "ajustes"),
        Binding("m", "mec", "mec"),
        Binding("g", "publicar", "publicar"),
        Binding("u", "actualizar", "actualizar"),
        Binding("p", "pausa", "pausa"),
        Binding("s", "detener_todo", "detener todo", show=False),
        Binding("question_mark", "ayuda", "ayuda", key_display="?"),
        Binding("q", "salir", "salir"),
        *[Binding(str(i), f"pestana({i})", show=False) for i in range(1, 10)],
        Binding("tab", "siguiente", show=False, priority=True),
        Binding("shift+tab", "anterior", show=False, priority=True),
    ]

    # Teclas que solo tienen sentido en ciertas pestañas: fuera de ellas no se muestran ni se ejecutan.
    POR_PESTANA = {"ejecutor": {"p-ej"}, "detener": {"p-ej"}, "reasignar": {"p-ej", "p-cola"},
                   "reintentar": {"p-cola", "p-aud"}, "veredicto": {"p-aud"}}

    def check_action(self, action, parameters):
        if action in self.POR_PESTANA:
            if isinstance(self.screen, ModalScreen):  # con un diálogo abierto no se usan
                return False
            try:
                return self.query_one(TabbedContent).active in self.POR_PESTANA[action] or False
            except NoMatches:
                return False
        return True

    def on_tabbed_content_tab_activated(self, ev):
        self.refresh_bindings()  # la barra de abajo cambia con la pestaña
        try:
            self.query_one(BarraTeclas).poner()
        except NoMatches:
            pass

    def action_ayuda(self):
        self.push_screen(Ayuda())

    def __init__(self, supervisor=None, salir_al_terminar=False, banner_animado=True, vigilar_codigo=True):
        super().__init__()
        self.sup = supervisor or Supervisor()
        self.vigilar_codigo = vigilar_codigo
        self._revisando = False
        self._actualizacion = None
        if self.sup.db.meta("ui:reinicio") == "1":  # viene de una actualización en caliente: sin animación de entrada
            self.sup.db.poner_meta("ui:reinicio", "0")
            banner_animado = False
            self._pestana_inicial = self.sup.db.meta("ui:pestana")
        else:
            self._pestana_inicial = None
        self.seguidores = [Seguidor(s) for s in self.sup.slots]
        self.salir_al_terminar = salir_al_terminar
        self.t0 = time.time()
        self.banner_hasta = self.t0 + (0.9 if banner_animado else 0)
        self.ultimo_evento = 0
        self.eventos = []
        self._reactivar_cada = 0.0
        self._db_cada = 0.0
        self._cache = {}
        try:
            self.sel = int(self.sup.db.meta("ui:ejecutor") or 0) % max(1, len(self.seguidores))
        except ValueError:
            self.sel = 0

    # ------------------------------------------------------------------------------------------- armado
    def compose(self) -> ComposeResult:
        yield Static(id="barra")
        with TabbedContent(id="pestanas"):
            with TabPane("1 Tablero", id="p-tablero"):
                yield PanelTablero(len(self.seguidores))
            with TabPane("2 Ejecutores", id="p-ej"):
                yield PanelEjecutores(self.seguidores)
            with TabPane("3 Cola", id="p-cola"):
                yield DataTable(id="cola", cursor_type="row", zebra_stripes=True)
            with TabPane("4 Auditorías", id="p-aud"):
                yield PanelAuditorias()
        yield BarraTeclas(id="teclas")

    def on_mount(self):

        self.sup.iniciar()
        self.set_interval(0.1, self.refrescar)
        self.set_interval(1 / FPS, self.animar)
        if self.seguidores:
            self.query_one("#ej-switch", ContentSwitcher).current = f"ej{self.sel}"
        if self._pestana_inicial:
            try:
                self.query_one(TabbedContent).active = self._pestana_inicial
            except Exception:
                pass
        if self.vigilar_codigo:
            self._buscar_version()
            self.set_interval(3600, self._buscar_version)
            self.vig = recarga.Vigilante(self.sup.datos)
            self.set_interval(1.0, self._revisar_codigo)
        self.refrescar()
        if not self.is_headless:
            threading.Thread(target=self._vigilar_dibujo, daemon=True).start()

    # ------------------------------------------------------------------------------------------- que la pantalla no se congele
    def _vigilar_dibujo(self):
        while not self._exit:
            time.sleep(2)
            try:
                if not self._exit and revivir_dibujo(self._driver):
                    self.sup.db.evento("error", "La pantalla se había congelado (murió el hilo que la dibuja); se recuperó. "
                                                "Detalle en logs/interfaz-errores.log")
                    self.call_from_thread(self.refresh, layout=True)
            except Exception as e:  # sin memoria también puede fallar esto: se intenta en la próxima vuelta
                anotar_error(self.sup.datos, "al recuperar la pantalla", e)

    def _fallo_de_dibujo(self, que, e):
        """Un error al dibujar no cierra la interfaz ni la deja quieta: se anota y la próxima vuelta lo intenta de nuevo."""
        if self.is_headless:  # en las pruebas no se esconde
            raise e
        if time.time() - self._cache.get("fallo_dibujo", 0) > 60:
            self._cache["fallo_dibujo"] = time.time()
            anotar_error(self.sup.datos, que, e)

    # ------------------------------------------------------------------------------------------- actualización en caliente
    def _revisar_codigo(self):
        """Cada segundo, en otro hilo (validar tarda unos segundos): ¿cambió el código del harness o config.json?"""
        if self._actualizacion and not isinstance(self.screen, ModalScreen):
            self._aplicar_codigo(self._actualizacion)
            return
        if self._revisando:
            return
        self._revisando = True

        def trabajo():
            try:
                r = self.vig.revisar()
            finally:
                self._revisando = False
            if r:
                self.call_from_thread(self._aplicar_codigo, r)
        threading.Thread(target=trabajo, daemon=True).start()

    def _aplicar_codigo(self, r):
        if r[0] == "error":
            self.sup.db.evento("error", f"Código nuevo con error; sigo con la versión que corre: {r[1]}")
            self.notify(f"El código nuevo del harness tiene un error; sigo con la versión que corre.\n{r[1][:200]}",
                        severity="error", timeout=12)
            return
        if isinstance(self.screen, ModalScreen):  # no se corta un diálogo abierto: se aplica al cerrarlo
            self._actualizacion = r
            return
        n = len(self.sup.ocupados())
        self.sup.db.evento("actualizacion", f"Harness actualizado ({', '.join(r[1])}): se reinicia en caliente; "
                                            f"{n} ejecutor(es) siguen trabajando")
        self.sup.db.poner_meta("ui:pestana", self.query_one(TabbedContent).active)
        self.sup.db.poner_meta("ui:reinicio", "1")
        self.sup.parar(esperar=True)
        self.exit(return_code=recarga.REINICIAR)

    # ------------------------------------------------------------------------------------------- refresco
    def refrescar(self):
        try:
            self._refrescar()
        except NoMatches:  # la pantalla se está desmontando (al salir): no hay nada que actualizar
            pass
        except Exception as e:
            self._fallo_de_dibujo("al refrescar", e)

    def _refrescar(self):
        for seg in self.seguidores:
            seg.leer()
        if self.query_one(TabbedContent).active == "p-ej":
            self.query_one(f"#ej{self.sel}", PanelEjecutor).refrescar()
        if time.time() - self._db_cada >= 0.5:
            self._db_cada = time.time()
            self._leer_base()
        if self.sup.terminado and self.salir_al_terminar:
            self.exit()
        elif self.sup.terminado and time.time() - self._reactivar_cada >= 2:
            # Lo que se hace desde la terminal (veredicto corrige, reintentar, reanudar, una tarea en entrada/) también
            # lo despierta, no solo las teclas de la interfaz.
            self._reactivar_cada = time.time()
            self.sup.db.poner_meta("supervisor_atiende", time.time())  # sin nada en curso, pero lo despierta
            if self.sup.hay_trabajo_nuevo():
                self.sup.terminado = False
                self.sup.iniciar()

    def _leer_base(self):
        db = self.sup.db
        nuevos = db.eventos(self.ultimo_evento)
        if nuevos:
            self.ultimo_evento = nuevos[-1]["id"]
            self.eventos = (self.eventos + nuevos)[-60:]
        self._cache["tareas"] = db.tareas()
        self._cache["tanda"] = tanda.avance(db, self.sup.cfg)
        antes, ahora = self._cache.get("lecciones"), len(listar_lecciones(self.sup.datos))
        self._cache["lecciones"] = ahora
        if antes is not None and ahora > antes:
            self.notify("Un ejecutor propone una lección: pulsa l o haz clic en «Para ti» para responder", timeout=8)
        from harness.nucleo.db import inicio_del_dia
        m = db.q("SELECT COUNT(*) AS n, COALESCE(SUM(duracion_s), 0) AS s FROM intentos WHERE cli='mecanico' "
                 "AND inicio >= ?", (inicio_del_dia(),))[0]
        self._cache["mecanico"] = (m["n"], m["s"])
        self._cache["consumo"] = db.consumo()
        tabla = self.query_one("#cola", DataTable)
        intentos = {}
        for it in db.q("SELECT tarea, SUM(total) AS total, COUNT(*) AS n, MAX(ejecutor) AS ejecutor, "
                       "SUM(CASE WHEN total IS NULL AND fin IS NOT NULL THEN 1 ELSE 0 END) AS sin FROM intentos "
                       "GROUP BY tarea"):
            intentos[it["tarea"]] = it
        filas = []
        for t in self._cache["tareas"]:
            it = intentos.get(t["id"]) or {}
            tok = f"{it['total']:,}".replace(",", " ") if it.get("total") else ("no reportado" if it.get("sin") else "—")
            filas.append((t["id"], t["estado"].replace("_", " "), f"{t['intentos']}/{t['max_intentos']}",
                          t.get("asignada") or it.get("ejecutor") or "",
                          tok, t["titulo"]))
        self._poner_tabla(tabla, "cola", self.COLUMNAS_COLA, filas)
        self._etiqueta()
        self._lista_auditorias(intentos)

    # Columnas de las tablas: (título, posición en la fila, ancho mínimo de la tabla para mostrarla). La primera es la
    # clave de la fila; en ventanas angostas se ocultan las menos importantes.
    COLUMNAS_COLA = (("Tarea", 0, 0), ("Estado", 1, 0), ("Intentos", 2, 70), ("Ejecutor", 3, 90), ("Tokens", 4, 110),
                     ("Título", 5, 0))
    COLUMNAS_AUD = (("Tarea", 0, 0), ("Estado", 1, 60), ("Veredicto", 2, 0), ("Int.", 3, 56), ("Tokens", 4, 60),
                    ("Título", 5, 0))

    def _poner_tabla(self, tabla, clave, columnas, filas):
        ancho = tabla.size.width or self.size.width
        visibles = [c for c in columnas if ancho >= c[2]]
        firma = tuple(c[0] for c in visibles)
        datos = [tuple(f[c[1]] for c in visibles) for f in filas]
        if self._cache.get(clave + "-cols") != firma:
            tabla.clear(columns=True)
            tabla.add_columns(*firma)
            self._cache[clave + "-cols"], self._cache[clave] = firma, None
        if datos != self._cache.get(clave):
            self._cache[clave] = datos
            fila = tabla.cursor_row
            tabla.clear()
            for d, f in zip(datos, filas):
                tabla.add_row(*d, key=f[0])
            if datos:
                tabla.move_cursor(row=min(max(fila, 0), len(datos) - 1))

    PESTANAS = {"p-tablero": ("1 Tablero", "1 Tablero"), "p-cola": ("3 Cola", "3 Cola"),
                "p-aud": ("4 Auditorías", "4 Audit.")}
    ANGOSTO = 64  # columnas: con menos, las pestañas usan su nombre corto para que quepan todas

    def _etiqueta(self):
        n = sum(1 for x in self.seguidores if x.slot.ocupado)
        angosto = self.size.width < self.ANGOSTO
        etiquetas = {k: v[angosto] for k, v in self.PESTANAS.items()}
        etiquetas["p-ej"] = f"{'2 Ejec.' if angosto else '2 Ejecutores'} · {n}/{len(self.seguidores)}"
        for k, texto in etiquetas.items():
            if self._cache.get("tab:" + k) != texto:
                self._cache["tab:" + k] = texto
                try:
                    self.query_one(TabbedContent).get_tab(k).label = texto
                except Exception:
                    pass

    # ------------------------------------------------------------------------------------------- ejecutores
    def elegir(self, i):
        """Muestra el ejecutor i (da la vuelta en los extremos) y abre la pestaña Ejecutores."""
        if not self.seguidores:
            return
        self.sel = i % len(self.seguidores)
        self.query_one("#ej-switch", ContentSwitcher).current = f"ej{self.sel}"
        self.query_one(TabbedContent).active = "p-ej"
        self.sup.db.poner_meta("ui:ejecutor", self.sel)
        self.refrescar()

    def action_ejecutor(self, d):
        self.elegir(self.sel + d)

    def _simbolo(self, s, t):
        if s.fase == "trabajando":
            return estilo.carga(t)
        if s.fase == "remoto":
            return estilo.rombo(t)
        if s.fase == "verificando":
            return estilo.arco(t)
        if s.fase == "deteniendo":
            return estilo.pinta("aviso", "◌")
        if self.sup.db.sin_cuota(s.nombre):
            return estilo.pinta("aviso", "⊘")
        return estilo.pinta("tenue", "○")

    def _lista_ejecutores(self, t):
        lista = self.query_one("#ej-lista", ListaEjecutores)
        if lista.display:
            ancho = max(10, lista.content_region.width)
            filas = ["\033[1m" + estilo.pinta("texto", "Ejecutores") + estilo.pinta("tenue", "  [ ] o rueda · n nuevo"), ""]
            for i, seg in enumerate(self.seguidores):
                s = seg.slot
                elegido = i == self.sel
                marca = estilo.pinta("marca", "▌") if elegido else " "
                nombre = ("\033[1m" + estilo.pinta("texto", s.nombre)) if elegido else estilo.pinta("tenue", s.nombre)
                tarea = estilo.pinta("marca_clara", "  " + s.tarea["id"]) if s.tarea else ""
                filas.append(estilo.recortar(f"{marca} {self._simbolo(s, t)} {nombre}{tarea}", ancho))
                sub = seg.pant.text if s.fase == "trabajando" else (
                    "verificando" if s.fase == "verificando" else ("sin cuota" if self.sup.db.sin_cuota(s.nombre)
                                                                    else s.fase))
                filas.append(estilo.recortar(f"{marca}   {estilo.pinta('tenue', sub)}", ancho))
            lista.update(ansi("\n".join(filas)))
        sel = self.query_one("#ej-selector", SelectorEjecutor)
        if sel.display and self.seguidores:
            s = self.seguidores[self.sel].slot
            ancho = max(20, sel.content_region.width)
            centro = (f"{self.sel + 1}/{len(self.seguidores)}  {self._simbolo(s, t)}  \033[1m"
                      f"{estilo.pinta('texto', s.nombre)}" + (estilo.pinta("marca_clara", "  " + s.tarea["id"])
                                                              if s.tarea else estilo.pinta("tenue", "  " + s.fase)))
            izq, der = estilo.pinta("marca", "◀"), estilo.pinta("marca", "▶")
            hueco = max(1, (ancho - estilo.visible(centro) - 2) // 2)
            sel.update(ansi(estilo.recortar(izq + " " * hueco + centro + " " * hueco + der, ancho)))

    def animar(self):
        try:
            self._animar()
        except NoMatches:
            pass
        except Exception as e:
            self._fallo_de_dibujo("al dibujar", e)

    def _animar(self):
        t = time.time()
        self._barra(t)
        activo = self.query_one(TabbedContent).active
        if activo == "p-tablero":
            self._tablero(t)
        elif activo == "p-aud":
            self._actividad_auditorias(t)
        elif activo == "p-ej" and self.seguidores:
            self._lista_ejecutores(t)
            self.query_one(f"#ej{self.sel}", PanelEjecutor).animar(t)

    def _barra(self, t):
        sup = self.sup
        if sup.terminado:
            est = estilo.pinta("aviso" if sup.pausado or sup.tope_dia_alcanzado() else "tenue",
                               (sup.motivo_fin or "sin trabajo").rstrip(".")
                               + (" · p para reanudar" if sup.pausado else " · a para agregar"))
        elif sup.pausado:
            est = estilo.pulso("en pausa", t)
        else:
            n = len(sup.ocupados())
            est = estilo.pinta("ok", "en marcha") + estilo.pinta("tenue", f" · {n} trabajando")
            callado = t - sup._ult_latido if sup._ult_latido else 0
            if callado > 60:  # el reloj de la derecha anda y esto no: lo parado es el supervisor, no la pantalla
                est = estilo.pinta("aviso", f"el supervisor no responde hace {estilo.duracion(callado)}")
            elif sup.falta_memoria:
                est += estilo.pinta("aviso", " · poca memoria: no se lanza nada nuevo")
        total = sum(c["total"] or 0 for c in self._cache.get("consumo", []))
        sin = sum(c["no_reportados"] or 0 for c in self._cache.get("consumo", []))
        tokens = f"tokens hoy {total:,}".replace(",", " ") + (
            f" de {sup.tope_dia:,}".replace(",", " ") if sup.tope_dia else "") + (f" · {sin} sin reportar" if sin else "")
        pub = publicar.config_publicar(self.sup.cfg)
        sube = estilo.pinta("tenue", f"   ↑ publica en {pub['remoto']}/{pub['rama']}") if pub["activo"] else ""
        if sup.rol == "satelite":
            sube = estilo.pinta("tenue", f"   satélite «{sup.mi_nombre}» · revisa GitHub cada {sup.intervalo:.0f} s")
        izq = (f"{estilo.pinta('marca', '▌')} {estilo.pinta('texto', 'HiveAI')} "
               f"{estilo.pinta('tenue', '· ' + self.sup.cfg.get('proyecto', ''))}   {est}{sube}")
        nueva = self._cache.get("version_nueva")
        der = (estilo.pinta("aviso", f"↑ {nueva} (u)   ") if nueva else "") + estilo.pinta(
            "tenue", f"{tokens}   {time.strftime('%H:%M:%S')}")
        ancho = max(20, self.size.width - 2)
        hueco = max(2, ancho - estilo.visible(izq) - estilo.visible(der))
        self.query_one("#barra", Static).update(ansi(izq + " " * hueco + der))

    def _tablero(self, t):
        panel = self.query_one(PanelTablero)
        # Banner con el brillo de entrada (una pasada), después fijo.
        ancho = panel.size.width or self.size.width
        bajo = panel.has_class("bajo")
        if bajo:
            if self._cache.get("banner_ancho") != (ancho, True):
                self._cache["banner_ancho"] = (ancho, True)
                panel.query_one("#banner", Static).update(ansi(estilo.recortar(
                    "  " + estilo.banner_linea("HIVEAI", self.sup.cfg) + "   " + estilo.subtitulo_banner("HIVEAI", self.sup.cfg),
                    max(10, ancho))))
        elif t < self.banner_hasta or self._cache.get("banner_ancho") != ancho:
            escala = estilo.escala_banner("HIVEAI", ancho)
            w = estilo.ancho_banner("HIVEAI", escala or 1)
            k = (t - self.t0) / max(0.01, self.banner_hasta - self.t0)
            banda = -8 + (w + 16) * k if t < self.banner_hasta else None
            filas = estilo.banner_adaptativo("HIVEAI", ancho, banda, self.sup.cfg)
            sub = estilo.subtitulo_banner("HIVEAI", self.sup.cfg)
            panel.query_one("#banner", Static).update(
                ansi("\n".join("  " + x for x in filas) + ("\n\n  " + sub if len(filas) > 1 else "\n  " + sub)))
            self._cache["banner_ancho"] = ancho if t >= self.banner_hasta else None
        cj = panel.query_one("#ejecutores", Caja)
        w = cj.ancho
        filas = []
        for seg in self.seguidores:
            s = seg.slot
            # El estado sigue a cada nombre con la misma separación (sin columna fija): un nombre largo lo corre.
            nombre = estilo.pinta("texto", s.nombre[:24])
            tid = (s.tarea or {}).get("id", "")
            tarea = " " + estilo.pinta("marca_clara", tid) if tid else ""
            der = ""
            if s.fase == "trabajando":
                nf = len([f for f in seg.acc.get("fondo", {}).values() if f["fin"] is None])
                der = (f"+{nf} en fondo  " if nf else "") + estilo.duracion(t - s.inicio)
                izq = f"{estilo.carga(t)} {nombre}{tarea}  {estilo.brillo(seg.pant.text, t - seg.pant.since)}"
            elif s.fase == "verificando":
                der = estilo.duracion(t - s.inicio)
                izq = f"{estilo.arco(t)} {nombre}{tarea}  {estilo.brillo('verificando con las pruebas', t)}"
            elif s.fase == "deteniendo":
                izq = f"{estilo.pinta('aviso', '◌')} {nombre}{tarea}  {estilo.pulso('deteniendo', t)}"
            elif s.fase == "remoto":
                der = estilo.duracion(t - s.inicio)
                izq = f"{estilo.rombo(t)} {nombre}{tarea}  {estilo.brillo('satélite · por GitHub', t)}"
            elif self.sup.db.sin_cuota(s.nombre):
                hasta = self.sup.db.fuera_hasta(s.nombre)
                izq = f"{estilo.pinta('aviso', '⊘')} {nombre}  {estilo.pinta('aviso', 'fuera hasta ' + hasta)}"
            else:
                izq = f"{estilo.pinta('tenue', '○')} {nombre}  {estilo.pinta('tenue', 'libre')}"
            filas.append(self._a_los_lados(izq, estilo.pinta("tenue", der), w))
            if cj.compacto:  # un renglón por ejecutor
                continue
            if s.tarea:
                sub = f"{s.tarea.get('titulo', '')} · intento {s.tarea.get('intentos') or 1}"
                if s.worktree:
                    sub += f" · {os.path.basename(s.worktree)}"
            elif self.sup.db.sin_cuota(s.nombre):
                sub = f"sus tareas pasan a otro ejecutor · flujo.cmd reactivar {s.nombre}"
            else:
                sub = "el supervisor paró: nada de la cola puede salir (flujo.cmd cola)" if self.sup.terminado \
                    and self.sup.db.tareas("pendiente") else "esperando una tarea de la cola"
            filas.append(estilo.recortar(f"    {estilo.pinta('tenue', '⎿  ' + sub)}", w))
        trabajando = sum(1 for x in self.seguidores if x.slot.ocupado)
        cj.poner(filas, f"Ejecutores · {trabajando} de {len(self.seguidores)} trabajando")
        # Cola y consumo: siempre dos renglones.
        tareas = self._cache.get("tareas", [])
        cuenta = {}
        for x in tareas:
            cuenta[x["estado"]] = cuenta.get(x["estado"], 0) + 1
        orden = ("pendiente", "corriendo", "verificando", "por_revisar", "bloqueada", "fallida", "aceptada")
        partes = [f"{cuenta[e]} {e.replace('_', ' ')}" for e in orden if cuenta.get(e)]
        cons = self._cache.get("consumo", [])
        total = sum(c["total"] or 0 for c in cons)
        sin = sum(c["no_reportados"] or 0 for c in cons)
        res = [estilo.pinta("texto", "Estado  ") + estilo.pinta("tenue", " · ".join(partes) or "vacía"),
               estilo.pinta("texto", "Hoy     ") + estilo.pinta("tenue", f"{total:,} tokens".replace(",", " ")
                                                              + (f" · {sin} sin reportar" if sin else "")),
               estilo.pinta("tenue", "        " + " · ".join(f"{c['ejecutor']} {c['total']:,}".replace(",", " ")
                                                         for c in cons))]
        n_mec, s_mec = self._cache.get("mecanico", (0, 0))
        if n_mec:
            res.append(estilo.pinta("texto", "Mecánico") + estilo.pinta(
                "tenue", f"  {n_mec} corrida(s) · {estilo.duracion(s_mec)} · 0 tokens (trabajo que no hizo la IA)"))
        caja = panel.query_one("#resumen", Caja)
        libres = caja.alto - len(res) - 1
        listas = [("Siguen", [x for x in tareas if x["estado"] == "pendiente"], "marca_clara"),
                  ("Por revisar", [x for x in tareas if x["estado"] == "por_revisar"], "ok")]
        for titulo, lista, col in listas:
            if not lista or libres < 2:
                continue
            res += ["", estilo.pinta("texto", titulo)]
            libres -= 2
            cabe = min(len(lista), libres if len(lista) <= libres else libres - 1)
            for x in lista[:max(0, cabe)]:
                quien = f" → {x['ejecutor']}" if x.get("ejecutor") else ""
                res.append(f"  {estilo.pinta(col, x['id'])} {estilo.pinta('texto', x['titulo'])}"
                           f"{estilo.pinta('tenue', quien)}")
            libres -= max(0, cabe)
            if len(lista) > cabe and libres >= 0:
                res.append(estilo.pinta("tenue", f"  … y {len(lista) - cabe} más"))
                libres -= 1
        caja.poner(res, f"Cola · {len(tareas)} tarea{'s' if len(tareas) != 1 else ''}"
                   + (f" · tanda: {self._cache['tanda'].partition(' · ')[0]}" if self._cache.get("tanda") else ""))
        # Para ti: un renglón por tarea; si no caben, «… y N más».
        caja = panel.query_one("#parati", Caja)
        bloq = [x for x in tareas if x["estado"] == "bloqueada"]
        n_lec = self._cache.get("lecciones", 0)
        if not bloq and not n_lec:
            pt = [estilo.pinta("tenue", "Nada pendiente.")]
        elif not bloq:
            pt = []
        else:
            alto = caja.alto - (1 if n_lec else 0)  # el primer renglón es el de las lecciones
            cabe = alto if len(bloq) <= alto else max(0, alto - 1)
            pt = []
            for x in bloq[:cabe]:
                nota = (x.get("nota") or "").splitlines()[0] if x.get("nota") else ""
                pt.append(f"{estilo.pinta('aviso', '◆')} {estilo.pinta('texto', x['id'] + ' ' + x['titulo'])}"
                          + (estilo.pinta("tenue", " · " + nota) if nota else ""))
            if len(bloq) > cabe:
                pt.append(estilo.pinta("tenue", f"… y {len(bloq) - cabe} más (pestaña Cola)"))
        if n_lec:
            pt.insert(0, f"{estilo.pinta('marca_clara', '✎')} {estilo.pinta('texto', f'{n_lec} lección(es) por decidir')}"
                         f"{estilo.pinta('tenue', ' · tecla l o clic aquí')}")
        caja.poner(pt, f"Para ti · {len(bloq)}" if bloq else "Para ti")
        # Eventos: los últimos que caben, el más nuevo abajo.
        caja = panel.query_one("#eventos", Caja)
        ev = []
        for e in self.eventos[-caja.alto:]:
            col = {"bloqueo": "aviso", "error": "error", "verificado": "ok", "detenido": "aviso",
                   "limite": "aviso", "emergencia": "aviso", "actualizacion": "marca_clara"}.get(e["tipo"], "texto")
            ev.append(estilo.recortar(f"{estilo.pinta('tenue', time.strftime('%H:%M:%S', time.localtime(e['ts'])))}  "
                                      f"{estilo.pinta(col, e['texto'])}", caja.ancho))
        caja.poner(ev)

    @staticmethod
    def _a_los_lados(izq, der, ancho):
        """Un renglón con `der` pegado al borde derecho; `izq` se recorta con «…» si no cabe."""
        libre = ancho - estilo.visible(der) - (2 if der else 0)
        izq = estilo.recortar(izq, max(5, libre))
        return izq + " " * max(0, ancho - estilo.visible(izq) - estilo.visible(der)) + der

    # ------------------------------------------------------------------------------------------- acciones
    def _ids(self):
        return ["p-tablero", "p-ej", "p-cola", "p-aud"]

    def action_pestana(self, i):
        ids = self._ids()
        if 1 <= i <= len(ids):
            self.query_one(TabbedContent).active = ids[i - 1]
            self.refrescar()

    def _mover(self, d):
        ids = self._ids()
        tc = self.query_one(TabbedContent)
        tc.active = ids[(ids.index(tc.active) + d) % len(ids)]
        self.refrescar()

    def action_siguiente(self):
        if isinstance(self.screen, ModalScreen):
            self.screen.focus_next()
        else:
            self._mover(1)

    def action_anterior(self):
        if isinstance(self.screen, ModalScreen):
            self.screen.focus_previous()
        else:
            self._mover(-1)

    def action_agregar(self):
        def listo(r):
            if r:
                try:
                    ejecutor_ = resolver_ejecutor(self.sup.cfg, r["ejecutor"])
                except ValueError as e:
                    self.notify(str(e), severity="error")
                    return
                tid = self.sup.db.agregar(r["titulo"], r["desc"], r["archivos"], ejecutor=ejecutor_,
                                          max_intentos=self.sup.max_intentos)
                self.notify(f"{tid} agregada a la cola")
                if self.sup.terminado:  # el supervisor se había detenido sin trabajo: vuelve a arrancar
                    self.sup.terminado = False
                    self.sup.iniciar()
                self._db_cada = 0
        self.push_screen(NuevaTarea(), listo)

    def action_pausa(self):
        if self.sup.pausado:  # la de esta tecla, la de «flujo.cmd pausa» o la del horario
            aviso = self.sup.reanudar()
            if aviso:
                self.notify(f"Sigue en pausa: {aviso}", severity="warning", timeout=12, markup=False)
            else:
                self.notify("Reanudado")
        else:
            self.sup.pausar()
            self.notify("En pausa: lo que corre termina; no se lanza nada nuevo")

    def _slot_visible(self):
        if self.query_one(TabbedContent).active == "p-ej" and self.seguidores:
            return self.seguidores[self.sel].slot
        return None

    def action_detener(self):
        s = self._slot_visible()
        if not s or not s.tarea:
            self.notify("Abre la pestaña de un ejecutor que esté trabajando", severity="warning")
            return

        def listo(si):
            if si:
                self.sup.detener(s, "pedido por el usuario desde la interfaz")
        self.push_screen(Confirmar(f"¿Detener {s.tarea['id']} de {s.nombre}? Queda en «Para ti».", "Detener"), listo)

    def action_detener_todo(self):
        def listo(si):
            if si:
                self.sup.detener_todo("pedido por el usuario desde la interfaz")
        self.push_screen(Confirmar("¿Detener todo? Se pausa el harness y se detiene lo que corre.", "Detener todo"),
                         listo)

    def action_reasignar(self):
        """En la pestaña de un ejecutor: su tarea en curso. En Cola: la tarea elegida."""
        s = self._slot_visible()
        tarea = s.tarea if s and s.tarea else None
        if tarea is None and self.query_one(TabbedContent).active == "p-cola":
            tabla = self.query_one("#cola", DataTable)
            if tabla.row_count:
                tarea = self.sup.db.tarea(tabla.get_row_at(tabla.cursor_row)[0])
        if tarea is None:
            self.notify("Abre la pestaña de un ejecutor que trabaja, o elige una tarea en Cola", severity="warning")
            return
        actual = s.nombre if s and s.tarea else (self.sup.db.tarea(tarea["id"]) or {}).get("ejecutor")

        def listo(r):
            if not r:
                return
            try:
                self.notify(self.sup.reasignar(tarea["id"], r["ejecutor"], r["motivo"]))
            except (ValueError, RuntimeError) as e:
                self.notify(str(e), severity="error")
                return
            if self.sup.terminado:
                self.sup.terminado = False
                self.sup.iniciar()
            self._db_cada = 0
        self.push_screen(Reasignar(tarea, actual, [x.nombre for x in self.sup.slots if x.cli != "mecanico"]), listo)

    # ------------------------------------------------------------------------------------------- auditorías
    CERRADAS = ("por_revisar", "bloqueada", "aceptada", "cancelada", "fallida")
    VEREDICTOS = {"Aceptada": "aceptada", "Pide corrección": "corrección", "Descartada": "descartada"}

    def _veredicto_de(self, tid):
        """Último veredicto escrito en la auditoría (se lee del archivo, con caché por fecha de modificación)."""
        path = self._cache.get("aud-rutas", {}).get(tid)
        try:
            m = os.path.getmtime(path)
        except (OSError, TypeError):
            return "sin auditoría", None
        clave = ("ver", path)
        if self._cache.get(clave, (None,))[0] != m:
            sec = auditoria.veredicto_previo(path) or ""
            ult = [x for x in sec.splitlines() if x.startswith("- **")]
            texto = "pendiente"
            if ult:
                nombre = ult[-1][4:].split("**", 1)[0]
                texto = self.VEREDICTOS.get(nombre, nombre.lower())
            self._cache[clave] = (m, texto)
        return self._cache[clave][1], path

    def _lista_auditorias(self, intentos):
        tabla = self.query_one("#aud-lista", DataTable)
        self._cache["aud-rutas"] = auditoria.rutas(self.sup.repo)
        filas = []
        for t in self._cache.get("tareas", []):
            hay_veredicto = t["estado"] == "pendiente" and (t.get("nota") or "").startswith("corrección pedida")
            if t["estado"] not in self.CERRADAS and not hay_veredicto:
                continue
            ver, _ = self._veredicto_de(t["id"])
            it = intentos.get(t["id"]) or {}
            tok = f"{it['total']:,}".replace(",", " ") if it.get("total") else ("no rep." if it.get("sin") else "—")
            filas.append((t["id"], t["estado"].replace("_", " "), ver, str(t["intentos"]), tok, t["titulo"]))
        self._poner_tabla(tabla, "aud", self.COLUMNAS_AUD, filas)
        self._mostrar_auditoria()

    def _mostrar_auditoria(self):
        tabla = self.query_one("#aud-lista", DataTable)
        if not tabla.row_count:
            return
        tid = tabla.get_row_at(tabla.cursor_row)[0]
        _, path = self._veredicto_de(tid)
        try:
            m = os.path.getmtime(path) if path else None
        except OSError:
            m = None
        ancho = max(20, self.query_one("#aud-visor").content_region.width - 4)
        if self._cache.get("aud-vista") == (tid, m, ancho):
            return
        self._cache["aud-vista"] = (tid, m, ancho)
        try:
            with open(path, encoding="utf-8") as f:
                texto = tablas_adaptadas(f.read(), ancho)  # tabla si cabe; si no, una ficha por fila
        except (OSError, TypeError):
            texto = f"_{tid} todavía no tiene auditoría._"
        self.query_one("#aud-md", Markdown).update(texto)

    def on_data_table_row_highlighted(self, ev):
        if ev.data_table.id == "aud-lista":
            self._mostrar_auditoria()

    def _actividad_auditorias(self, t):
        caja = self.query_one("#aud-actividad", Caja)
        filas = []
        for s in self.sup.slots:
            if s.fase == "verificando" and s.tarea:
                filas.append(f"{estilo.arco(t)}   {estilo.brillo('Verificando ' + s.tarea['id'], t)}"
                             f"{estilo.pinta('tenue', '  en el worktree de ' + s.nombre + ' · ' + estilo.duracion(t - s.inicio))}")
        if not filas:
            filas.append(estilo.pinta("tenue", "○   Sin verificaciones en curso"))
        tipos = {"auditoria": ("✎", "indigo"), "verificado": ("✔", "ok"), "veredicto": ("◆", "marca_clara"),
                 "reintento": ("↻", "aviso"), "bloqueo": ("⊘", "aviso"), "verificando": ("$", "cielo")}
        recientes = [e for e in self.eventos if e["tipo"] in tipos][-(caja.alto - len(filas) - 1):]
        if recientes:
            filas.append("")
        for e in recientes:
            sym, col = tipos[e["tipo"]]
            filas.append(f"{estilo.pinta(col, sym)}   {estilo.pinta('tenue', time.strftime('%H:%M:%S', time.localtime(e['ts'])))}"
                         f"  {estilo.pinta('texto', e['texto'])}")
        ver = sum(1 for s in self.sup.slots if s.fase == "verificando")
        caja.poner(filas, "Lo que hace el harness · " + (f"{ver} verificando · " if ver else "")
                   + "v veredicto sobre la tarea elegida")

    def action_veredicto(self):
        if self.query_one(TabbedContent).active != "p-aud":
            self.notify("En la pestaña Auditorías, elige una tarea y pulsa v", severity="warning")
            return
        tabla = self.query_one("#aud-lista", DataTable)
        if not tabla.row_count:
            return
        tarea = self.sup.db.tarea(tabla.get_row_at(tabla.cursor_row)[0])

        def listo(r):
            if not r:
                return
            if r["decision"] == "acepta" and publicar.lista_para_publicar(self.sup.cfg, self.sup.repo)[0]:
                self.notify(f"{tarea['id']}: aceptada · se publica en el remoto…")

            def trabajo():  # en otro hilo: publicar (fetch, merge, push) puede tardar unos segundos
                try:
                    texto, error = dar_veredicto(self.sup.db, self.sup.cfg, tarea["id"], r["decision"], r["motivo"], quien="usuario",
                                                 avisar=lambda x: self.call_from_thread(self.notify, x)), False
                except ValueError as e:
                    texto, error = str(e), True
                self.call_from_thread(self.notify, texto, severity="error" if error or "sin publicar:" in texto
                                      else "information", timeout=8)
                if not error and r["decision"] == "corrige" and self.sup.terminado:
                    self.sup.terminado = False
                    self.sup.iniciar()
                self._db_cada = 0
            threading.Thread(target=trabajo, daemon=True).start()
        self.push_screen(Veredicto(tarea), listo)

    def action_lecciones(self):
        """Las lecciones pendientes, una pregunta tras otra. Esc deja el resto para después."""
        if isinstance(self.screen, ModalScreen):
            return
        pendientes = listar_lecciones(self.sup.datos)
        if not pendientes:
            self.notify("No hay lecciones por decidir")
            return

        def preguntar(i):
            if i >= len(pendientes):
                return
            # Se vuelve a leer: la recomendación pudo llegar con las preguntas abiertas, o decidirse desde la terminal.
            x = next((y for y in listar_lecciones(self.sup.datos) if y["n"] == pendientes[i]["n"]), None)
            if x is None:
                preguntar(i + 1)
                return

            def listo(r):
                if not r:
                    return
                if r["opcion"] != "despues":
                    try:
                        self.notify(decidir_leccion(self.sup.datos, x["n"], r["opcion"] == "aprobar", r["redaccion"]))
                    except (OSError, ValueError) as e:
                        self.notify(str(e), severity="error")
                    self._db_cada = 0
                preguntar(i + 1)
            self.push_screen(PreguntaLeccion(x, i + 1, len(pendientes)), listo)
        preguntar(0)

    def action_ajustes(self):
        if isinstance(self.screen, ModalScreen):
            return
        mal = ui.errores_de_config(configuracion.cargar(self.sup.datos))
        if mal:
            self.notify(mal, severity="error", timeout=12, markup=False)
            return
        self.push_screen(Ajustes(self.sup.datos))

    def action_mec(self):
        if not isinstance(self.screen, ModalScreen):
            self.push_screen(EditorMec(self.sup.datos), lambda r: r and self.notify("Guardado: rige desde la próxima llamada"))

    def action_actualizar(self):
        if not isinstance(self.screen, ModalScreen):
            self.push_screen(Actualizar(self.sup.cfg, self.sup.datos))

    def _buscar_version(self):
        """Una vez al día, si el proyecto lo pide: ¿hay una versión nueva? Solo avisa; instalar lo decide el usuario."""
        from harness.comun import releases
        h = self.sup.cfg.get("harness") or {}
        if not releases.repositorio(self.sup.cfg) or not h.get("buscar", True):
            return
        if time.time() - float(self.sup.db.meta("version_buscada") or 0) < 86400:
            nueva = self.sup.db.meta("version_nueva") or ""
            self._cache["version_nueva"] = nueva if releases.version(nueva) > releases.version(ui.VERSION) else ""
            return
        self.sup.db.poner_meta("version_buscada", time.time())

        def trabajo():
            try:
                u = releases.hay_nueva(self.sup.cfg)
            except ValueError:
                return
            self.sup.db.poner_meta("version_nueva", u["version"] if u else "")
            if u:
                self._cache["version_nueva"] = u["version"]
                self.call_from_thread(self.notify, f"Hay una versión nueva de HiveAI: {u['version']}. Tecla u para verla.",
                                      timeout=12)
        threading.Thread(target=trabajo, daemon=True).start()

    def action_publicar(self):
        p = publicar.config_publicar(self.sup.cfg)
        self.push_screen(Publicar(p, publicar.url_remoto(self.sup.repo, p["remoto"])), self._publicar_listo)

    def _publicar_listo(self, r):
        if not r:
            return
        try:
            if r["url"] and r["url"] != publicar.url_remoto(self.sup.repo, r["remoto"]):
                publicar.poner_remoto(self.sup.repo, r["remoto"], r["url"])
            if r["accion"] != "remoto":
                path, cfg = _leer_config(self.sup.datos)
                actual = dict(cfg.get("publicar") or {})
                actual.update(remoto=r["remoto"], rama=r["rama"], activo=r["accion"] == "activar")
                actual.setdefault("incluir_registros", True)
                if actual["activo"] and not publicar.url_remoto(self.sup.repo, r["remoto"]):
                    raise ValueError("para activar la publicación, el proyecto necesita la dirección del remoto")
                cfg["publicar"] = actual
                _guardar_config(path, cfg)  # la actualización en caliente lo aplica en segundos
        except ValueError as e:
            self.notify(str(e), severity="error")
            return
        self.notify({"activar": f"Publicación activa: lo aceptado sube a {r['remoto']}/{r['rama']}",
                     "desactivar": "Publicación desactivada: nada sube solo",
                     "remoto": "Remoto guardado; la publicación sigue como estaba"}[r["accion"]], timeout=8)

    def action_nuevo_ejecutor(self):
        cfg = self.sup.cfg
        clis = []
        for clave in ejecutor.clis_disponibles(cfg):
            ad = ejecutor.adaptador(clave, cfg)
            clis.append((clave, ((cfg.get("ejecutores") or {}).get(clave) or {}).get("nombre") or ad.nombre))

        def listo(r):
            if not r:
                return
            try:
                self.notify(agregar_ejecutor(self.sup.datos, r["nombre"], r["cli"], r["modelo"])
                            + " · aparece en unos segundos")
            except ValueError as e:
                self.notify(str(e), severity="error")
        self.push_screen(NuevoEjecutor(clis), listo)

    def action_nueva_api(self):
        """Clave y proveedor → se comprueba con el servidor → modelo de su lista → config.json."""
        if isinstance(self.screen, ModalScreen):
            return
        from harness.api import alta, claves
        from harness.api.clientes import ErrorApi

        def con_proveedor(r):
            if not r:
                return
            self.notify("Comprobando con el servidor…")

            def trabajo():  # en otro hilo: la red puede tardar
                modelos = []
                try:
                    p = alta.conexion(self.sup.cfg, r["proveedor"], r["url"])
                    nota = alta.guardar_clave(p, r["clave"]) if r["clave"] else "Se usa la clave guardada, si hace falta."
                    try:
                        modelos = alta.modelos(p)
                    except ErrorApi as e:
                        if e.tipo == "sesion":
                            raise
                        nota += f" No se pudo leer su lista de modelos: {e}"
                except (OSError, ValueError, ErrorApi, claves.SinClave) as e:
                    self.call_from_thread(self.notify, str(e), severity="error", timeout=12, markup=False)
                    return
                self.call_from_thread(self.push_screen, ModeloApi(p["nombre"], modelos, nota),
                                      lambda m: con_modelo(r, m))
            threading.Thread(target=trabajo, daemon=True).start()

        def con_modelo(r, m):
            if not m:
                return
            try:
                self.notify(alta.agregar_api(self.sup.datos, r["proveedor"], m["modelo"], m["nombre"], r["url"],
                                             tope_dia=m["tope"]), timeout=15, markup=False)
            except (OSError, ValueError) as e:
                self.notify(str(e), severity="error")
        self.push_screen(NuevaApi(), con_proveedor)

    def action_reintentar(self):
        tabla = self.query_one("#cola", DataTable)
        if self.query_one(TabbedContent).active != "p-cola" or not tabla.row_count:
            self.notify("En la pestaña Cola, elige una tarea bloqueada y pulsa r", severity="warning")
            return
        tid = tabla.get_row_at(tabla.cursor_row)[0]
        t = self.sup.db.tarea(tid)
        if t["estado"] not in ("bloqueada", "fallida"):
            self.notify(f"{tid} no está bloqueada", severity="warning")
            return
        if t["tipo"] == "ia" and pasada_de_tope(self.sup.db, self.sup.cfg, tid):
            mas = tope_de_tarea(self.sup.db, self.sup.cfg, tid) // 2

            def ampliar(si):
                if si:
                    self._reintentar(tid, mas)
            self.push_screen(Confirmar(f"{pasada_de_tope(self.sup.db, self.sup.cfg, tid)}. ¿Darle {mas:,} más y reintentarla?"
                                       .replace(",", " "), "Ampliar y reintentar"), ampliar)
            return
        self._reintentar(tid)

    def _reintentar(self, tid, ampliar=0):
        try:  # lo mismo que «flujo.cmd reintentar», sin el tope del orquestador: lo decide el usuario
            reintentar(self.sup.db, self.sup.cfg, tid, "el usuario la devuelve a la cola", quien="usuario", intentos=1,
                       ampliar=ampliar, permiso="desde la interfaz" if ampliar else "")
        except ValueError as e:
            self.notify(str(e), severity="warning")
            return
        if self.sup.terminado:
            self.sup.terminado = False
            self.sup.iniciar()
        self.notify(f"{tid} vuelve a la cola")

    def action_salir(self):
        if not self.sup.ocupados():
            self._cerrado_a_proposito()
            self.sup.parar()
            self.exit()
            return

        def listo(si):
            if si:
                self._cerrado_a_proposito()
                self.sup.detener_todo("cierre de la interfaz", "salida")
                self.notify("Deteniendo a los ejecutores; las tareas vuelven a la cola…")
                self.set_interval(0.3, self._esperar_y_salir)
        n = len(self.sup.ocupados())
        self.push_screen(Confirmar(f"Hay {n} ejecutor(es) trabajando. ¿Detenerlos y salir? Sus tareas vuelven a la cola "
                                   "y se retoman al abrir de nuevo.", "Detener y salir"), listo)

    def _cerrado_a_proposito(self):
        self.sup.db.poner_meta("supervisor_cerrado", time.time())  # para no avisar al orquestador de una caída
        self.sup.db.borrar_meta("supervisor_atiende")

    def _esperar_y_salir(self):
        self._cerrado_a_proposito()
        if not self.sup.ocupados():
            self.sup.db.poner_meta("pausa", "0")
            self.sup.parar()
            self.exit()


def autoprueba():
    """La usa recarga.py antes de aplicar código nuevo: importa todo y monta la interfaz sin pantalla, con una base
    temporal (no toca la cola real ni lanza nada). Código 0 si todo anduvo."""
    from harness.nucleo import db as dbmod
    cfg = ui.load_config()
    d = tempfile.mkdtemp(prefix="flujo-autoprueba-")
    try:
        sup = Supervisor(datos=d, cfg=cfg, base=dbmod.abrir(d))

        async def correr():
            app = FlujoApp(sup, banner_animado=False, vigilar_codigo=False)
            async with app.run_test(size=(120, 40)) as pilot:
                for tecla in ("2", "1", str(len(sup.slots) + 2)):
                    await pilot.press(tecla)
                    await pilot.pause(0.2)
                sup.parar(esperar=True)
        asyncio.run(correr())
        sup.db.cerrar()
    finally:
        shutil.rmtree(d, ignore_errors=True)
    print("autoprueba ok")
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    ui.load_config()
    if "--autoprueba" in argv:
        sys.exit(autoprueba())
    mal = ui.errores_de_config(ui.load_config())
    if mal:
        print(mal)
        sys.exit(5)
    from harness.nucleo import turno_unico
    otro = turno_unico.tomar(ui.DATOS)
    if otro:
        print(turno_unico.aviso(otro))
        if sys.stdin.isatty():  # abierto con doble clic, la ventana se cerraría sin dejar leerlo
            try:
                input("Pulsa Enter para cerrar.")
            except EOFError:
                pass
        sys.exit(4)
    threading.excepthook = lambda x: anotar_error(ui.DATOS, f"hilo {x.thread.name if x.thread else '?'}",
                                                  x.exc_value or x.exc_type())
    app = FlujoApp(salir_al_terminar="--salir-al-terminar" in argv)
    app.run()
    sys.exit(app.return_code or 0)


if __name__ == "__main__":
    main()
