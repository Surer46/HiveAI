"""Estilo visual común del harness (2026-12-10): brillo en degradado, cargas fluidas, banners de los agentes y
renglones de acción en estilo árbol. Solo funciones puras que devuelven texto con ANSI de 24 bits: las usan la
pantalla de ejecutor.py y la interfaz de Textual (app.py, que lo convierte con Text.from_ansi), así se ven igual.

Reglas de estilo acordadas con el usuario:
- El brillo animado va solo en lo que está trabajando (estado principal, nombre de un trabajo activo). Títulos,
  separadores y etiquetas van en texto normal.
- Carga principal: braille de 8 cuadros con color continuo. Panel de segundo plano: rombo (subagente) y arco
  (comando), también con color continuo; el rombo respira.
- Iconos de acción separados de la etiqueta por dos espacios (✎ y ⊘ se dibujan anchos en Windows y con uno se
  montan); las cargas animadas (⣾ ◜ ◇), por uno.
"""
import math
import re

from harness.comun import ui

R = "\033[0m"
_ESC = re.compile(r"\033\[[0-9;?]*[A-Za-z]")


# ----------------------------------------------------------------------------------------------- color

def hex_rgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def tono(nombre):
    """Color de la paleta de ui.py (config.json -> paleta puede cambiarla) como tupla RGB."""
    return hex_rgb(ui.PALETA.get(nombre, nombre if nombre.startswith("#") else "#E2E8F0"))


def mezcla(a, b, t):
    return tuple(round(x + (y - x) * t) for x, y in zip(a, b))


def fg(c, s=""):
    return f"\033[38;2;{c[0]};{c[1]};{c[2]}m{s}"


def bg(c, s=""):
    return f"\033[48;2;{c[0]};{c[1]};{c[2]}m{s}"


def pinta(nombre, s):
    """Texto en un color de la paleta, cerrado con reset."""
    return fg(tono(nombre), s) + R


def visible(s):
    return len(_ESC.sub("", s))


def recortar(s, n):
    """Corta un renglón con colores a n columnas visibles (con «…»), para que la terminal no lo parta en dos."""
    if visible(s) <= n:
        return s
    out, vis, i = [], 0, 0
    while i < len(s):
        m = _ESC.match(s, i)
        if m:
            out.append(m.group())
            i = m.end()
            continue
        if vis >= n - 1:
            out.append("…")
            break
        out.append(s[i])
        vis += 1
        i += 1
    return "".join(out) + R


DEGRADADO = ["#1D4ED8", "#2563EB", "#3B82F6", "#38BDF8", "#5EEAD4", "#A5B4FC", "#C4B5FD"]
FONDO_INTERFAZ = "#0B1220"  # el fondo de la interfaz (app.py, $fondo)
BASE_BRILLO, CLARO_BRILLO = (59, 91, 154), (224, 242, 254)


def _paleta_ida_vuelta(hexes):
    pal = [hex_rgb(h) for h in hexes]
    return pal + pal[-2:0:-1]


_CICLO = _paleta_ida_vuelta(DEGRADADO[1:6])


def ciclo(t, vel=1.2):
    """Color que recorre el degradado azul de ida y vuelta, continuo en el tiempo."""
    x = (t * vel) % len(_CICLO)
    a = int(x)
    return mezcla(_CICLO[a], _CICLO[(a + 1) % len(_CICLO)], x - a)


# ----------------------------------------------------------------------------------------------- animaciones

def brillo(texto, t, ancho=6, vel=14, base=BASE_BRILLO, claro=CLARO_BRILLO):
    """Una banda clara cruza el texto de izquierda a derecha y vuelve a empezar (para lo que está trabajando)."""
    ciclo_len = len(texto) + 2 * ancho
    pos = (t * vel) % ciclo_len - ancho
    out = []
    for i, ch in enumerate(texto):
        k = max(0.0, 1 - abs(i - pos) / ancho)
        k = k * k * (3 - 2 * k)
        out.append(fg(mezcla(base, claro, k), ch))
    return "".join(out) + R


def pulso(texto, t):
    """Todo el texto sube y baja de brillo (para «esperando»)."""
    k = (math.sin(t * 2.5) + 1) / 2
    return fg(mezcla(BASE_BRILLO, hex_rgb("#A5B4FC"), k), texto) + R


CARGA = "⣾⣽⣻⢿⡿⣟⣯⣷"     # carga principal: un punto que gira alrededor de un bloque
ROMBO = "◇◈◆◈"           # subagente (segundo plano)
ARCO = "◜◠◝◞◡◟"          # comando (segundo plano)


def carga(t):
    return fg(ciclo(t), CARGA[int(t / 0.07) % len(CARGA)]) + R


def rombo(t):
    fase = t / 0.14
    k = (1 - math.cos(2 * math.pi * fase / len(ROMBO))) / 2  # lleno = claro, vacío = tenue
    c = ciclo(t)
    c = mezcla(mezcla(c, tono("borde"), 0.55), mezcla(c, CLARO_BRILLO, 0.35), k)
    return fg(c, ROMBO[int(fase) % len(ROMBO)]) + R


def arco(t):
    return fg(ciclo(t), ARCO[int(t / 0.08) % len(ARCO)]) + R


def duracion(s):
    s = int(max(0, s))
    h, r = divmod(s, 3600)
    m, s = divmod(r, 60)
    if h:
        return f"{h}h {m:02d}m"
    return f"{m}m {s:02d}s" if m else f"{s}s"


def estado(texto, t, desde, inicio=None):
    """Renglón de estado principal: carga, texto con brillo y tiempos."""
    cola = f"  {duracion(t - desde)}" + (f" · total {duracion(t - inicio)}" if inicio is not None else "")
    return f"  {carga(t)} {brillo(texto, t - desde)}{pinta('tenue', cola)}"  # cargas angostas: un espacio basta


# ----------------------------------------------------------------------------------------------- renglones de acción

FONDO_MAS, FONDO_MENOS = (18, 52, 34), (64, 22, 28)


def accion(sym, col, etiqueta, objeto, extra=""):
    """«  ✎   Edita  ruta  +3 -1»: icono, tres espacios, etiqueta en su color, objeto en texto normal."""
    return f"  {pinta(col, sym)}  {pinta(col, etiqueta)}  {pinta('texto', objeto)}{extra}"  # 2: ✎ y ⊘ son anchos


def detalle(texto):
    return f"     {pinta('tenue', '⎿')}  {texto}"


def cambios(mas, menos):
    if not mas and not menos:
        return "  " + pinta("tenue", "sin cambios medibles")
    return f"  {pinta('ok', f'+{mas}')} {pinta('error', f'-{menos}')}"


def renglon_diff(signo, num, texto, ancho, ancho_num=4):
    c, f = (tono("ok"), FONDO_MAS) if signo == "+" else (tono("error"), FONDO_MENOS)
    cuerpo = f"{num:>{ancho_num}} {signo} {texto.expandtabs(4)}"
    room = max(10, ancho - 10)
    cuerpo = (cuerpo[: room - 1] + "…") if len(cuerpo) > room else cuerpo.ljust(room)
    return "        " + bg(f, fg(c, cuerpo)) + R


def negado(que, motivo):
    return accion("⊘", "aviso", "Negado", que, "  " + pinta("tenue", motivo) if motivo else "")


# ----------------------------------------------------------------------------------------------- segundo plano

def separador(titulo, ancho, acento=None):
    """«── En segundo plano · 2 activos ─────»: título en texto normal, línea que se desvanece. Con `acento` (un color
    de la paleta, p. ej. «aviso» para «Para ti») el título y la línea van en ese color."""
    izq = "── "
    der = " " + "─" * max(0, ancho - len(izq) - len(titulo) - 1)
    ini, fin = (hex_rgb(DEGRADADO[1]), tono("borde")) if not acento else \
        (tono(acento), mezcla(tono(acento), (11, 18, 32), 0.75))
    linea = "".join(fg(mezcla(ini, fin, i / max(1, len(der))), ch) for i, ch in enumerate(der))
    return fg(fin if acento else tono("borde"), izq) + pinta(acento or "texto", titulo) + linea + R


def trabajo_fondo(tipo, nombre, ultimo_renglon, t, inicio, fin=None, ultimo=False):
    """Una rama del árbol de segundo plano. tipo: «Subagente» o «Comando». Devuelve 1 o 2 renglones."""
    rama, cont = ("└─", "   ") if ultimo else ("├─", "│  ")
    if fin is not None:
        return [f"  {pinta('borde', rama)} {pinta('ok', '✔')} {pinta('tenue', tipo)}  {pinta('tenue', nombre)}  "
                f"{pinta('ok', 'listo')}{pinta('tenue', ' · ' + duracion(fin - inicio))}"]
    sym = rombo(t - inicio) if tipo == "Subagente" else arco(t - inicio)
    out = [f"  {pinta('borde', rama)} {sym} {pinta('tenue', tipo)}  {brillo(nombre, t - inicio)}"
           f"{pinta('tenue', '  ' + duracion(t - inicio))}"]
    if ultimo_renglon:
        out.append(f"  {pinta('borde', cont)}   {pinta('tenue', '⎿ ')}{pinta('texto', ultimo_renglon)}")
    return out


# ----------------------------------------------------------------------------------------------- banners

# Letras de 5×6 px (I de 3). «#» = trazo. Para otra CLI, agregar aquí las letras que falten.
GLIFOS = {
    "A": ".###.|#...#|#...#|#####|#...#|#...#", "B": "####.|#...#|####.|#...#|#...#|####.",
    "C": ".####|#....|#....|#....|#....|.####", "D": "####.|#...#|#...#|#...#|#...#|####.",
    "E": "#####|#....|####.|#....|#....|#####", "F": "#####|#....|####.|#....|#....|#....",
    "G": ".####|#....|#....|#..##|#...#|.####", "H": "#...#|#...#|#####|#...#|#...#|#...#",
    "I": "###|.#.|.#.|.#.|.#.|###", "J": "....#|....#|....#|....#|#...#|.###.",
    "K": "#...#|#..#.|###..|#..#.|#...#|#...#", "L": "#....|#....|#....|#....|#....|#####",
    "M": "#...#|##.##|#.#.#|#...#|#...#|#...#", "N": "#...#|##..#|#.#.#|#..##|#...#|#...#",
    "O": ".###.|#...#|#...#|#...#|#...#|.###.", "P": "####.|#...#|#...#|####.|#....|#....",
    "Q": ".###.|#...#|#...#|#.#.#|#..#.|.##.#", "R": "####.|#...#|#...#|####.|#..#.|#...#",
    "S": ".####|#....|.###.|....#|....#|####.", "T": "#####|..#..|..#..|..#..|..#..|..#..",
    "U": "#...#|#...#|#...#|#...#|#...#|.###.", "V": "#...#|#...#|#...#|#...#|.#.#.|..#..",
    "W": "#...#|#...#|#...#|#.#.#|##.##|#...#", "X": "#...#|.#.#.|..#..|..#..|.#.#.|#...#",
    "Y": "#...#|.#.#.|..#..|..#..|..#..|..#..", "Z": "#####|...#.|..#..|.#...|#....|#####",
}

# Degradado por agente (izquierda → derecha) y subtítulo. config.json -> "banners" puede cambiarlos.
BANNERS = {
    "HIVEAI": ("harness", ["#1D4ED8", "#3B82F6", "#38BDF8", "#5EEAD4", "#A5B4FC", "#C4B5FD"]),
    "GEMINI": ("Gemini · agy", ["#2563EB", "#3B82F6", "#38BDF8", "#818CF8", "#C4B5FD"]),
    "CLAUDE": ("Claude Code", ["#C2410C", "#EA580C", "#F59E0B", "#FCD34D"]),
    "OPENCODE": ("OpenCode", ["#64748B", "#94A3B8", "#CBD5E1", "#F1F5F9"]),
    "FALSO": ("ejecutor falso · pruebas", ["#475569", "#64748B", "#94A3B8"]),
    "MECANICO": ("ejecutor mecánico · sin IA, sin tokens", ["#0F766E", "#14B8A6", "#5EEAD4", "#CCFBF1"]),
}


def _mapa(palabra, escala):
    filas = [[] for _ in range(6)]
    letras = [ch for ch in palabra.upper() if ch in GLIFOS]
    for n, ch in enumerate(letras):
        g = GLIFOS[ch].split("|")
        for y in range(6):
            filas[y] += [c == "#" for c in g[y] for _ in range(escala)]
            if n < len(letras) - 1:
                filas[y] += [False] * escala
    return filas


def _degradado(paleta, x):
    pal = [hex_rgb(h) for h in paleta]
    if len(pal) == 1:
        return pal[0]
    p = x * (len(pal) - 1)
    a = min(int(p), len(pal) - 2)
    return mezcla(pal[a], pal[a + 1], p - a)


def datos_banner(palabra, cfg=None):
    sub, pal = BANNERS.get(palabra.upper(), (palabra.title(), DEGRADADO))
    propio = ((cfg or {}).get("banners") or {}).get(palabra.upper()) or {}
    return propio.get("subtitulo", sub), propio.get("degradado", pal)


def ancho_banner(palabra, escala=2):
    m = _mapa(palabra, escala)
    return len(m[0]) if m and m[0] else 0


def banner(palabra, columnas=80, banda=None, cfg=None):
    """Tres renglones de medios bloques (6 px de alto): degradado continuo por columna, luz desde arriba y sombra
    de 1 px. Trazo doble si cabe en `columnas`; si no, sencillo. `banda`: posición del brillo de entrada (o None)."""
    _, paleta = datos_banner(palabra, cfg)
    escala = 2 if ancho_banner(palabra, 2) + 4 <= columnas else 1  # banner_adaptativo decide si ni el 1 cabe
    px = _mapa(palabra, escala)
    if not px[0]:
        return []
    ancho = len(px[0])
    # Sombra apenas más oscura que el fondo azul de la interfaz y teñida con el banner: da relieve sin dejar huecos
    # negros dentro de las letras (antes se mezclaba con casi negro).
    sombra = mezcla(hex_rgb(FONDO_INTERFAZ), hex_rgb(paleta[0]), 0.22)

    def color_px(x, y):
        if px[y][x]:
            c = _degradado(paleta, x / max(1, ancho - 1))
            c = mezcla(c, (255, 255, 255), 0.10 * (1 - y / 5))
            if banda is not None:
                k = max(0.0, 1 - abs(x - banda) / 6)
                c = mezcla(c, (240, 249, 255), 0.85 * k * k)
            return c
        if y > 0 and x >= escala and px[y - 1][x - escala]:
            return sombra
        return None

    renglones = []
    for fila in range(3):
        out = []
        for x in range(ancho):
            a, b = color_px(x, fila * 2), color_px(x, fila * 2 + 1)
            if a and b:
                out.append(fg(a) + bg(b) + "▀" + R)  # R y no «49m»: el fondo «por defecto» se pinta negro en Textual
            elif a:
                out.append(fg(a) + "▀")
            elif b:
                out.append(fg(b) + "▄")
            else:
                out.append(" ")
        renglones.append("".join(out) + R)
    return renglones


def escala_banner(palabra, columnas, margen=4):
    """2 (trazo doble), 1 (sencillo) o 0 (no cabe: va el título en una línea) según el ancho disponible."""
    for escala in (2, 1):
        if ancho_banner(palabra, escala) + margen <= columnas:
            return escala
    return 0


def banner_adaptativo(palabra, columnas, banda=None, cfg=None, margen=4):
    """El banner que cabe en `columnas`: grande, chico o, si ni el chico cabe, una sola línea en degradado.
    Hay que volver a llamarlo cuando cambia el ancho (la ventana se achica o se agranda)."""
    escala = escala_banner(palabra, columnas, margen)
    if escala:
        return banner(palabra, ancho_banner(palabra, escala) + margen, banda, cfg)
    return [banner_linea(palabra, cfg)]


def banner_linea(palabra, cfg=None):
    """El banner en un solo renglón, con su degradado: para cuando falta alto (un panel bajo y ancho)."""
    _, paleta = datos_banner(palabra, cfg)
    letras = " ".join(palabra.upper())
    return "".join(fg(_degradado(paleta, i / max(1, len(letras) - 1)), ch) for i, ch in enumerate(letras)) + R


def subtitulo_banner(palabra, cfg=None):
    sub, paleta = datos_banner(palabra, cfg)
    return f"{fg(_degradado(paleta, 0.5), '▌')}{R} {pinta('tenue', sub)}"
