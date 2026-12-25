"""Un turno de un ejecutor por API: conversa con el modelo y corre sus herramientas hasta que entrega.

Lo lanza ejecutor.py como una CLI más (AdaptadorApi): así tiene worktree, registro en vivo, topes, parada limpia y
medición de cambios con git, igual que los demás. El prompt llega por la entrada estándar y los eventos salen en JSON,
uno por renglón, con el mismo formato que la CLI falsa.

  python -m harness.api.api_cli <entrada de «ejecutores»> --modelo M [--esfuerzo E] --bloque T001
"""
import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")))
from harness.api import claves, dia, proveedores, ritmo  # noqa: E402
from harness.api.clientes import ErrorApi, cliente  # noqa: E402
from harness.api.herramientas import HERRAMIENTAS, Fallo, Negado, Taller  # noqa: E402
from harness.comun import configuracion, rutas, tiempos, ui  # noqa: E402

MAX_VUELTAS = 150  # respuestas del modelo por turno («max_vueltas» en su entrada)
A_LA_VISTA = ("file_path", "pattern", "command", "archivos", "desde", "renglones")
SISTEMA = """\
Eres un ejecutor de código. Trabajas solo, sin nadie que conteste preguntas, en la carpeta de un proyecto con git.
Usa las herramientas para leer, cambiar y comprobar. Termina la tarea completa antes de entregar; tu último mensaje, sin
llamadas a herramientas, es la entrega.
Las rutas son relativas a la raíz del proyecto. El sistema es {sistema}.
Comandos permitidos (uno por llamada, * es cualquier texto): {permitidos}
Lo que no está en esa lista se niega: no lo intentes de otra forma, anótalo en la entrega.
Para leer, listar y buscar usa leer, listar y buscar, no la consola. Lee solo el tramo que necesites: cada respuesta tuya
reenvía toda la conversación. Pide juntas las herramientas que no dependan unas de otras.
Un comando no lleva redirección ni otro detrás, aunque el encargo lo escriba así: recibes su salida y, si es larga, la
ruta de un archivo con todo, que puedes leer."""


def e(**x):
    print(json.dumps(x, ensure_ascii=False), flush=True)


def para_registro(d):
    """Los parámetros que se ven en el registro: el contenido de un archivo no hace falta (git guarda el cambio)."""
    return {k: v if k in A_LA_VISTA else f"[{len(str(v))} caracteres]" for k, v in d.items()}


def instrucciones(conf):
    sistema = SISTEMA.format(sistema="Windows (cmd)" if os.name == "nt" else "Linux o macOS (sh)",
                             permitidos=" · ".join(conf.get("permitidos") or []) or "ninguno")
    reglas = conf.get("reglas_sistema")  # archivo propio del proyecto, como en el ejecutor de Claude Code
    for ruta in (os.path.join(ui.DATOS, reglas), rutas.archivo("config", reglas)) if reglas else ():
        if os.path.isfile(ruta):
            with open(ruta, encoding="utf-8") as f:
                return f"{sistema}\n\n{f.read().strip()}"
    return sistema


class Cuenta:
    """El consumo del turno. Sin nada informado queda vacío: «no reportado», nunca un 0 inventado."""

    def __init__(self):
        self.total = {}

    def sumar(self, u):
        if not u:
            return
        t = self.total or dict.fromkeys(
            ("input_tokens", "output_tokens", "thinking_tokens", "cache_read_tokens", "total_tokens"), 0)
        t["input_tokens"] += u["input"]
        t["output_tokens"] += u["output"]
        t["cache_read_tokens"] += u["cache"]["read"]
        t["total_tokens"] = t["input_tokens"] + t["output_tokens"]
        self.total = t
        e(tipo="uso", uso=u)


def usar(taller, iid, nombre, params):
    """Una herramienta: (texto, ¿error?, imagen)."""
    try:
        taller.revisar(nombre, params)
        e(tipo="tool", id=iid, nombre=nombre, params=para_registro(params))
        texto, imagen = taller.usar(nombre, params)
        return texto, False, imagen
    except Negado as x:
        que = (params or {}).get("command") or (params or {}).get("file_path") or ""
        e(tipo="negado", id=iid, motivo=f"{nombre} {que}: {x}"[:400])
        return f"Negado: {x}", True, None
    except Fallo as x:
        return str(x), True, None
    except (OSError, ValueError, TypeError) as x:
        return f"{type(x).__name__}: {x}", True, None
    finally:
        e(tipo="tool_fin", id=iid)


def conversar(conf, modelo, esfuerzo, bloque, prompt, raiz, cuenta):
    """Hasta la entrega. Devuelve (estado, respuesta)."""
    p = proveedores.resolver(conf)
    c = cliente(p, claves.obtener(p), modelo, instrucciones(conf), HERRAMIENTAS, esfuerzo=esfuerzo,
                max_salida=conf.get("max_salida"), max_contexto=p["max_contexto"], avisar=lambda t: e(tipo="aviso", texto=t),
                tokens_minuto=ritmo.leer(conf, modelo, os.environ.get("FLUJO_EJECUTOR", "") or bloque),
                cache_1h=conf.get("cache_1h") is True,
                espera=tiempos.tiempo(ui.load_config(), "limites.max_min_respuesta_api",
                                      os.environ.get("FLUJO_EJECUTOR", "")) * 60)
    quien, tope = os.environ.get("FLUJO_EJECUTOR", "") or bloque, dia.tope(conf)
    c.al_aprender = lambda n: (ritmo.guardar(quien, modelo, n),
                               e(tipo="aviso", texto=f"aprendido: {modelo} admite {n:,} tokens por minuto; desde ahora se va a ese ritmo"
                                 .replace(",", " ")))

    def contar():
        n = dia.peticiones(ui.DATOS, quien, p["proveedor"])
        if tope and n >= tope:
            raise ErrorApi("cuota", f"límite diario propio ({n} de {tope} peticiones, «max_peticiones_dia»); retry after "
                                    f"{dia.segundos_hasta_reinicio(p['proveedor'])} s")
        dia.sumar(ui.DATOS, quien, p["proveedor"])
    c.antes_de_pedir = contar
    taller = Taller(raiz, conf, bloque, os.path.join(ui.DATOS, "logs"),
                    int(os.environ.get("FLUJO_LIMITE_IMAGENES") or 0), p["imagenes"])
    c.usuario(prompt)
    tropiezos, n = 0, 0
    for _ in range(int(conf.get("max_vueltas") or MAX_VUELTAS)):
        t = c.turno()
        cuenta.sumar(t.uso)
        for x in t.textos:
            e(tipo="texto", texto=x)
        if t.fin == "rechazo":
            return "RECHAZADO", "el proveedor rechazó la petición por sus políticas"
        if t.fin == "sin_contexto":
            return "ERROR", "la conversación ya no cabe en el contexto del modelo"
        if t.llamadas:
            tropiezos, res = 0, []
            for cid, nombre, params in t.llamadas:
                n += 1
                texto, error, imagen = usar(taller, f"h{n}", nombre, params)
                res.append((cid, texto, error, imagen))
            c.resultados(res)
        elif t.fin == "listo" and t.textos:
            return "SUCCESS", "\n\n".join(t.textos)
        else:
            tropiezos += 1
            if tropiezos > 3:
                return "ERROR", "el modelo cortó o dejó vacía su respuesta varias veces seguidas"
            c.usuario("Tu respuesta se cortó por largo. Sigue desde donde quedaste." if t.fin == "cortado" else
                      "Tu respuesta llegó vacía. Sigue con la tarea o entrega.")
    return "ERROR", "llegó al máximo de vueltas del turno («max_vueltas»)"


def correr(conf, modelo, esfuerzo, bloque, prompt, raiz):
    """Devuelve (estado, respuesta, uso)."""
    cuenta = Cuenta()
    try:
        if not modelo:
            raise ValueError("falta el «modelo» de este ejecutor en config.json")
        estado, texto = conversar(conf, modelo, esfuerzo, bloque, prompt, raiz, cuenta)
    except claves.SinClave as x:
        estado, texto = "ERROR", f"invalid api key: {x}"
    except ErrorApi as x:
        estado, texto = "CUOTA" if x.tipo == "cuota" else "ERROR", str(x)
    except ValueError as x:
        estado, texto = "ERROR", f"configuración: {x}"
    return estado, texto, cuenta.total


def main():
    for f in (sys.stdin, sys.stdout):
        try:
            f.reconfigure(encoding="utf-8")
        except Exception:
            pass
    ap = argparse.ArgumentParser()
    ap.add_argument("entrada")
    ap.add_argument("--modelo", default="")
    ap.add_argument("--esfuerzo", default="")
    ap.add_argument("--bloque", default="x")
    a = ap.parse_args()
    from harness.mecanico import mec
    conf = mec.con_permisos(configuracion.conf_de(ui.load_config(), a.entrada, os.environ.get("FLUJO_EJECUTOR", "")), a.entrada)
    prompt, t0 = sys.stdin.read(), time.time()
    e(tipo="init", conv="", modelo=a.modelo)
    estado, texto, uso = correr(conf, a.modelo, a.esfuerzo, a.bloque, prompt, os.getcwd())
    e(tipo="fin", status=estado, respuesta=texto, uso=uso, duracion=round(time.time() - t0, 2), conv="")


if __name__ == "__main__":
    main()
