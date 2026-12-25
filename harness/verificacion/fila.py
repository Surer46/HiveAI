"""La fila del candado de verificación: empieza la que pidió turno primero, no la que lo encuentra libre.

Cada una deja un archivo en «<candado>.fila»/ con su hora y lo toca mientras espera. Uno que nadie toca, o cuyo proceso ya
murió, no cuenta.

El candado dice qué proceso lo tomó: si a la verificación la matan (un plazo de la terminal, un cierre), no llega a
borrarlo, y el siguiente lo retira en vez de esperar a nadie.
"""
import datetime
import os
import re
import time

from harness.nucleo import turno_unico

OLVIDADO_S = 180  # sin señales en este tiempo, ya no está esperando


def huerfano(candado, procesos):
    """¿Lo dejó una verificación del harness que ya no existe? Uno que no escribió el harness se respeta siempre.
    `procesos` es verificar.procesos: solo se consulta si hace falta."""
    try:
        with open(candado, encoding="utf-8", errors="replace") as f:
            texto = f.read().strip()
        desde = os.path.getmtime(candado)
    except OSError:
        return False
    m = re.fullmatch(r"orquestador [\d-]+ [\d:]+(?: · .* · proceso (\d+))?", texto)
    if not m or time.time() - desde < 2:  # recién creado: puede faltarle el texto
        return False
    pid = m.group(1)
    if pid and turno_unico.vive(pid, desde):
        return False
    filas = procesos()
    if not filas:
        return bool(pid)  # sin la lista de procesos solo se sabe lo del número
    if pid:
        return not any(x[1] == pid for x in filas)  # sus pruebas pueden seguir corriendo sin ella
    # Hasta la 4.4.2 no llevaba número: es huérfano si no corre ninguna otra verificación con candado tomado.
    return not any("harness.verificacion.verificar" in x[4] and not turno_unico.soy(x[0]) for x in filas)


class Fila:
    def __init__(self, candado, nombre):
        self.candado, self.carpeta, self.tomado = candado, candado + ".fila", False
        os.makedirs(self.carpeta, exist_ok=True)
        self.nombre = nombre
        self.mio = f"{time.time_ns():020d}-{os.getpid()}"
        with open(os.path.join(self.carpeta, self.mio), "w", encoding="utf-8") as f:
            f.write(nombre)

    def antes(self):
        """Quién pidió turno antes («fila: 2 antes, sigue T038»), o ""."""
        try:
            os.utime(os.path.join(self.carpeta, self.mio))
        except OSError:
            pass
        delante = []
        for x in sorted(os.listdir(self.carpeta)):
            if x >= self.mio:
                break
            ruta = os.path.join(self.carpeta, x)
            try:
                viva = time.time() - os.path.getmtime(ruta) < OLVIDADO_S and turno_unico.vive(x.partition("-")[2])
                if not viva:
                    os.remove(ruta)
                    continue
                with open(ruta, encoding="utf-8") as f:
                    delante.append(f.read().strip())
            except OSError:
                continue  # acaba de salir
        return f"fila: {len(delante)} antes, sigue {delante[0]}" if delante else ""

    def tomar(self):
        """Crea el candado si no existe (de una vez: dos no pueden creerlo). ¿Quedó a nuestro nombre?"""
        try:
            with open(self.candado, "x", encoding="utf-8") as f:
                f.write(f"orquestador {datetime.datetime.now():%Y-%m-%d %H:%M:%S} · {self.nombre} · proceso {os.getpid()}")
        except FileExistsError:
            return False
        self.tomado = True
        self.salir()
        return True

    def salir(self):
        try:
            os.remove(os.path.join(self.carpeta, self.mio))
        except OSError:
            pass

    def soltar(self):
        self.salir()
        if self.tomado:
            try:
                os.remove(self.candado)
            except OSError:
                pass
