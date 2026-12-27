r"""Batería de verificación del orquestador, con el turno del candado. Sirve para cualquier lenguaje: los comandos
los define cada proyecto en config.json, sección "verificacion" (ver «Pruebas y verificación» en flujo-autonomo.md).

Tres niveles, en este orden:
  compilar   (opcional) compila o empaqueta; una vez por variante. Vacío en lenguajes que no compilan.
  pruebas    pruebas automáticas (unitarias y de integración); una vez por variante. Obligatorio.
  interfaz   (opcional) pruebas de interfaz o de extremo a extremo, una a la vez y por nombre.
"variantes" son carpetas o configuraciones (Release/Debug, perfiles...): {dir} se reemplaza por cada una; sin
variantes, cada nivel corre una sola vez. En "interfaz", {prueba} se reemplaza por el nombre de la prueba.

Uso:
  python verificar.py b23b24 --interfaz test_b20_csv_import test_b22_taxes_invoice_data
        compila cada variante, corre las pruebas en cada una y después las de interfaz
  python verificar.py t21 --solo-interfaz --sin-tocar test_t21_unicode_fiscal
        solo interfaz; las de --sin-tocar esperan antes a que la PC lleve un rato sin uso (escriben con el teclado)
  python verificar.py rapida --pruebas build_release --interfaz test_t1_touch_profile
        pruebas solo en esa variante (--pruebas sin nada: ninguna)
  python verificar.py rama --repo <otra carpeta> --variantes build_be_release build_be_debug
(Nombres anteriores que se siguen aceptando: --dirs, --ctest, --gui, --solo-gui.)

- Respeta la pausa nocturna: si el flujo está en pausa (o es hora de cierre sin tiempo extra), no arranca (código 3).
- Espera su turno, por orden de llegada: mientras exista el candado o corra un proceso de la lista "ocupado", no empieza.
  Tampoco si casi no queda memoria (supervisor.min_memoria_mb).
- Cada paso escribe su salida completa en logs/verificacion-<nombre>-<fecha>/ y una línea de resumen en pantalla.
- Al terminar escribe estado/verificacion-<nombre>.json (pasos, códigos, horas). Mientras corre, el tablero muestra su
  avance (estado/verificacion-<nombre>.vivo.json). Código de salida 0 solo si todo pasó.
"""
import argparse
import datetime
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import time

from harness.comun import memoria, tiempos, ui
from harness.verificacion.fila import Fila, huerfano

LOGS = os.path.join(ui.DATOS, "logs")
ESTADO = os.path.join(ui.DATOS, "estado")
R, B = ui.RESET, ui.BOLD
ESPERA = "verificacion.max_min_espera"  # cuánto se espera el turno; 0 = sin límite
TOPE = "verificacion.max_min_paso"  # tiempo máximo de un paso; 0 (por omisión) = sin límite


def ahora():
    return datetime.datetime.now().strftime("%H:%M:%S")


def ocupado(conf):
    """Motivo por el que no se puede empezar, o "" si el turno está libre."""
    if conf.get("candado") and huerfano(conf["candado"], procesos):
        try:
            os.remove(conf["candado"])
            print(f"{ui.c('aviso')}Se retiró un candado sin dueño: su verificación ya no existe.{R}", flush=True)
        except OSError:
            pass
    if conf.get("candado") and os.path.exists(conf["candado"]):
        try:
            with open(conf["candado"], encoding="utf-8", errors="replace") as f:
                return "candado de " + f.read().strip()
        except OSError:
            return "candado"
    if conf.get("ocupado"):
        lista = subprocess.run(["tasklist"], capture_output=True, text=True, errors="replace").stdout.lower()
        for proc in conf["ocupado"]:
            if proc.lower() in lista:
                if conf.get("ocupado_ignora_turnos") and not [x for x in procesos() if proc.lower() in x[2].lower()
                                                              and not de_un_turno(x[0])]:
                    continue  # todos los lanzó el turno de algún ejecutor, en su propio worktree
                return f"corre {proc}"
    return ""


_lista = {"cuando": 0.0, "filas": []}


def procesos():
    """[(número, número de su padre, nombre, hora, comando)] de lo que corre en Windows (se guarda 2 segundos)."""
    if os.name != "nt":
        return []
    if time.time() - _lista["cuando"] > 2:
        ps = ("[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-CimInstance Win32_Process | ForEach-Object { "
              "'{0}|{1}|{2}|{3:HH:mm}|{4}' -f $_.ProcessId,$_.ParentProcessId,$_.Name,$_.CreationDate,$_.CommandLine }")
        try:
            r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=30)
            _lista["filas"] = [tuple(x.split("|", 4)) for x in r.stdout.splitlines() if x.count("|") >= 4]
        except (OSError, subprocess.SubprocessError):
            _lista["filas"] = []
        _lista["cuando"] = time.time()
    return _lista["filas"]


def de_un_turno(pid):
    """¿Ese proceso lo lanzó el turno de un ejecutor (y no una verificación, el usuario u otro programa)?"""
    por_pid, vistos = {x[0]: x for x in procesos()}, set()
    while pid in por_pid and pid not in vistos:
        vistos.add(pid)
        if "harness.ejecutores.ejecutor" in por_pid[pid][4]:
            return True
        pid = por_pid[pid][1]
    return False


def quien_ocupa(conf):
    """Los procesos de «ocupado» que corren, con su número, su hora y su comando: para saber a quién se esperó."""
    nombres = [p.lower() for p in conf.get("ocupado") or []]
    if not nombres:
        return ""
    return "; ".join(f"PID {pid} desde las {hora}: {' '.join((orden or nombre).split())[:200]}"
                     for pid, _, nombre, hora, orden in procesos() if any(n in nombre.lower() for n in nombres))[:800]


def segundos_sin_uso():
    """Segundos desde la última entrada de teclado o ratón del usuario (Windows). None si no se puede saber."""
    try:
        import ctypes

        class LASTINPUTINFO(ctypes.Structure):
            _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]

        info = LASTINPUTINFO(ctypes.sizeof(LASTINPUTINFO), 0)
        if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
            return None
        return (ctypes.windll.kernel32.GetTickCount() - info.dwTime) / 1000.0
    except (AttributeError, OSError):
        return None


CERCA = 0.8  # parte de max_min_paso desde la que se avisa que las pruebas se acercan al límite


def duracion_habitual():
    """Minutos del paso más largo en las últimas verificaciones (la mediana), o 0 si aún no se sabe."""
    duran = []
    for ruta in sorted(glob.glob(os.path.join(ESTADO, "verificacion-*.json")), key=os.path.getmtime, reverse=True):
        if ruta.endswith(".vivo.json"):
            continue
        try:
            with open(ruta, encoding="utf-8") as f:
                seg = [p.get("segundos") or 0 for p in json.load(f).get("pasos") or []]
        except (OSError, ValueError):
            continue
        if any(seg):
            duran.append(max(seg) / 60)
        if len(duran) == 5:
            break
    return sorted(duran)[len(duran) // 2] if len(duran) >= 3 else 0


def cerca_del_limite(conf):
    """Aviso si las últimas verificaciones se acercan a max_min_paso, o "". Al pasarlo se cortan sin que nada haya fallado."""
    limite = tiempos.tiempo({"verificacion": conf}, TOPE)
    media = duracion_habitual() if limite else 0
    return (f"las pruebas tardan unos {media:.0f} min y se cortan a los {limite:g} ({TOPE}): súbelo, o que tarden menos"
            if media and media >= limite * CERCA else "")


class Bateria:
    def __init__(self, nombre, repo, conf, total):
        self.nombre, self.repo, self.conf, self.total = nombre, repo, conf, total
        self.inicio, self.pasos, self.accion = time.time(), [], "Esperando turno"
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        self.logdir = os.path.join(LOGS, f"verificacion-{nombre}-{stamp}")
        self.vivo = os.path.join(ESTADO, f"verificacion-{nombre}.vivo.json")
        self.detener_path = os.path.join(ESTADO, f"verificacion-{nombre}.detener")
        self.detenida, self.sin_turno = "", ""
        os.makedirs(self.logdir, exist_ok=True)
        os.makedirs(ESTADO, exist_ok=True)
        self.env = dict(os.environ)
        extra = [os.path.expandvars(p) for p in conf.get("path_extra", [])]
        self.env["PATH"] = os.pathsep.join(extra + [self.env.get("PATH", "")])
        self.env["FLUJO_CARPETA"] = repo
        self.env.pop("FLUJO_EJECUTOR", None)
        try:
            from harness.mecanico import mec
            mec.con_lanzador(self.env)  # las pruebas también pueden ser un mec
        except OSError:
            pass

    def latido(self, tipo="comando"):
        """Progreso en vivo, con el mismo formato que ejecutor.py."""
        ok = sum(1 for p in self.pasos if p["codigo"] == 0)
        data = {"cli": "verificar", "nombre": "Orquestador", "bloque": f"verificación {self.nombre}",
                "pid": os.getpid(), "modelo": "", "esfuerzo": "", "inicio": self.inicio, "actualizado": time.time(), "tipo": tipo,
                "fase": "verificando",
                "accion": self.accion, "acciones": len(self.pasos), "añadidas": 0, "quitadas": 0, "archivos": 0,
                "resumen": f"{len(self.pasos)}/{self.total} pasos · {ok} en verde"}
        tmp = self.vivo + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        ui.reemplazar(tmp, self.vivo, obligatorio=False)  # un latido perdido no detiene la batería

    def esperar(self, motivo_fn, texto, tipo="pensando", tope="", avance=None):
        """Espera mientras motivo_fn() devuelva texto, avisando una vez y latiendo cada pocos segundos. Con `tope` (una
        clave de tiempos.py) se rinde al pasar ese tiempo y lo deja en self.sin_turno. Si `avance()` cambia, la fila se
        mueve y el tiempo empieza de nuevo: solo se rinde ante un turno que nadie suelta."""
        avisado, t0, visto = False, time.time(), avance() if avance else None
        limite = tiempos.tiempo({"verificacion": self.conf}, tope) if tope else 0
        while True:
            motivo = motivo_fn()
            if not motivo:
                return
            if avance and avance() != visto:
                visto, t0 = avance(), time.time()
            self.accion = f"{texto}: {motivo}"
            if not avisado:
                print(f"{ui.c('tenue')}{ahora()}  {texto}: {motivo}{R}", flush=True)
                avisado = True
            self.latido(tipo)
            parar = ui.motivo_para_detener(ui.load_config(), self.detener_path)
            if parar:  # también mientras espera turno o la PC sin tocar
                self.detenida = parar
                return
            limite = tiempos.vivo(tope, limite) if tope else 0  # se lee cada vez: rige también para esta espera
            if limite and time.time() - t0 > limite * 60:
                quien = quien_ocupa(self.conf)
                self.sin_turno = self.detenida = (f"no hubo turno en {limite:g} min ({tope}): {motivo}"
                                                  + (f" · {quien}" if quien else ""))
                return
            time.sleep(5)

    def paso(self, clave, cmd, resumen=None):
        """Corre un comando en el repo con su salida a un log; imprime una línea con código y resumen."""
        self.accion = clave
        self.latido()
        log = os.path.join(self.logdir, re.sub(r"[^\w.-]+", "_", clave) + ".log")
        ini, t0, limite, cortado = ahora(), time.time(), tiempos.tiempo({"verificacion": self.conf}, TOPE), ""
        # Windows busca el programa en el PATH de este proceso, no en el de env: se resuelve aquí con el PATH ampliado.
        exe = shutil.which(cmd[0], path=self.env["PATH"])
        codigo = 127
        with open(log, "w", encoding="utf-8", errors="replace") as f:
            if not exe:
                f.write(f"No se encontró {cmd[0]} en el PATH (con path_extra de config.json).\n")
            else:
                proc = subprocess.Popen([exe] + cmd[1:], cwd=self.repo, env=self.env, stdout=f, stderr=subprocess.STDOUT)
                while proc.poll() is None:
                    self.latido()
                    motivo = ui.motivo_para_detener(ui.load_config(), self.detener_path)
                    if motivo:  # estado/verificacion-<nombre>.detener o las 03:00 sin tiempo extra (en el principal)
                        self.detenida = motivo
                        ui.matar_arbol(proc)
                    # Se lee cada vez: si el usuario lo cambia, rige también para el paso que ya corre.
                    limite = tiempos.vivo(TOPE, limite)
                    if limite and not motivo and time.time() - t0 > limite * 60:
                        cortado = f"cortado: pasó de {limite:g} min ({TOPE})"
                        ui.matar_arbol(proc)
                        break
                    time.sleep(1)
                proc.wait()
                codigo = proc.returncode or (1 if cortado else 0)
        with open(log, encoding="utf-8", errors="replace") as f:
            texto = f.read()
        extra = (resumen(texto) if resumen else "") if exe else f"no se encontró {cmd[0]}"
        if cortado:
            extra = cortado + (f" · {extra}" if extra else "")
        p = {"paso": clave, "codigo": codigo, "inicio": ini, "fin": ahora(), "resumen": extra,
             "segundos": round(time.time() - t0), "log": os.path.relpath(log, ui.DATOS), "sin_memoria": memoria.fue_por_memoria(codigo, texto)}
        if p["sin_memoria"]:
            p["resumen"] = "la PC se quedó sin memoria" + (f" · {extra}" if extra else "")
        if codigo and exe:
            p["fallas"], p["n_fallas"] = (final_de(texto), 0) if resumen is resumen_compilacion \
                else fallas_pruebas(texto, self.conf)
        if cortado and not p["n_fallas"]:  # ninguna prueba dijo que fallara: solo faltó tiempo
            p["sin_tiempo"] = f"{limite:g} min ({TOPE}) · última línea: {(final_de(texto) or ['sin salida'])[-1][-120:]}"
        self.pasos.append(p)
        col = "ok" if codigo == 0 else "error"
        print(f"{ui.c(col)}{'✔' if codigo == 0 else '✖'}{R} {clave:<34} {ui.c('tenue')}código {codigo} · "
              f"{ini}-{p['fin']}{R}  {extra}", flush=True)
        return codigo

    def falta(self, clave, motivo):
        """Un paso que no se puede correr por la configuración: cuenta como fallido."""
        p = {"paso": clave, "codigo": 1, "inicio": ahora(), "fin": ahora(), "resumen": motivo, "log": ""}
        self.pasos.append(p)
        print(f"{ui.c('error')}✖{R} {clave:<34} {ui.c('tenue')}{motivo}{R}", flush=True)

    def cerrar(self):
        for tmp in (self.vivo, self.detener_path):
            try:
                os.remove(tmp)
            except OSError:
                pass


def resumen_compilacion(texto):
    return f"{len(re.findall(r'warning:', texto, re.I))} advertencias"


# Líneas de resumen de los ejecutores de pruebas más comunes. Un comando de pruebas puede correr varias suites (un
# script que corre las de Laravel y las del panel): se juntan todas, en orden, no solo la última. Si ninguna aparece,
# la última línea con texto.
RESUMENES = (r"\d+% tests passed.*",                       # CTest
             r"test result: .*",                            # cargo test
             r"(?:Passed|Failed)!\s+-.*",                   # dotnet test
             r"Tests run: \d+, Failures: \d+.*",            # Maven / Surefire
             r"Tests?:\s+\d+.*(?:passed|failed).*",         # Jest / Pest / Laravel
             r"^\s*Tests?\s{2,}\d+.*(?:passed|failed).*",   # Vitest («Tests  12 passed (12)»)
             r"^OK \(\d+ tests?.*\)",                        # PHPUnit
             r"^\s*\d+ passing\b.*",                         # Mocha
             r"=+ .*(?:passed|failed|error).* =+",          # pytest
             r"^(?:ok|FAIL)\s+\S+\s+(?:\d+\.\d+s|\(cached\)|\[).*",  # go test (con su tiempo: «ok <prueba>» no basta)
             r"^Ran \d+ tests? in .*",                       # unittest
             r"^\d+ pruebas?, \d+ fallos?.*",                # corredores propios en español
             r"^RESULTADO: .*")

# Renglones que nombran una prueba que falló. Son lo primero que necesita quien reintenta.
FALLAS = (r"^\s*(?:FALLA|FALLÓ|FAIL|FAILED|not ok|--- FAIL|✗|✕|✖|×)[: \t]+\S.*",  # la mayoría (pytest, go, TAP...)
          r"^ERROR: \w+ \([\w.]+\).*",                      # unittest
          r"^ERROR \S+::\S+.*",                             # pytest, al preparar
          r"^\s*● .*",                                      # Jest
          r"^\s*Failed \S+ \[.*",                          # dotnet test
          r"^test \S+ \.\.\. FAILED.*")                    # cargo test
MAX_FALLAS, MAX_RENGLON, COLA = 20, 300, 15


def _patrones(conf, clave, omision):
    """Los de config.json («verificacion.resumen» o «verificacion.fallas», expresiones regulares) o los de siempre. Una
    expresión mal escrita se ignora con aviso: no tumba la batería."""
    buenos = []
    for p in (conf or {}).get(clave) or omision:
        try:
            buenos.append(re.compile(p, re.M))
        except re.error as e:
            print(f"{ui.c('aviso')}verificacion.{clave}: expresión no válida «{p}» ({e}); se ignora{R}", flush=True)
    return buenos


def final_de(texto):
    return [x.rstrip()[:MAX_RENGLON] for x in texto.splitlines() if x.strip()][-COLA:]


def fallas_pruebas(texto, conf=None):
    """(renglones de las pruebas que fallaron, cuántas son). Si no se reconoce ninguna, los últimos renglones de la
    salida y 0: casi siempre ahí está el error."""
    hallados = []
    for patron in _patrones(conf, "fallas", FALLAS):
        hallados += [(m.start(), " ".join(m.group(0).split())[:MAX_RENGLON]) for m in patron.finditer(texto)]
    vistos = list(dict.fromkeys(x for _, x in sorted(hallados)))
    return (vistos[:MAX_FALLAS], len(vistos)) if vistos else (final_de(texto), 0)


def resumen_pruebas(texto, conf=None):
    hallados = []
    for patron in _patrones(conf, "resumen", RESUMENES):
        for m in patron.finditer(texto):
            hallados.append((m.start(), " ".join(m.group(0).strip("= \t").split())[:90]))
    if hallados:
        vistos = list(dict.fromkeys(x for _, x in sorted(hallados)))
        return " · ".join(vistos[-6:])[:400]
    lineas = [x.strip() for x in texto.splitlines() if x.strip()]
    return lineas[-1][:90] if lineas else "sin salida"


def comando(conf, clave, **reemplazos):
    """El comando de un nivel con {dir}/{prueba} reemplazados."""
    out = []
    for x in conf.get(clave) or []:
        for k, v in reemplazos.items():
            x = x.replace("{" + k + "}", v)
        out.append(x)
    return out


def main():
    cfg = ui.load_config()
    conf = ui.verificacion(cfg)
    ap = argparse.ArgumentParser(description="Batería de verificación con el turno del candado.")
    ap.add_argument("nombre", help="nombre corto de la batería (para logs y estado)")
    ap.add_argument("--repo", default="", help="carpeta del proyecto (por omisión, \"repo\" de config.json)")
    ap.add_argument("--variantes", "--dirs", nargs="+", default=None, dest="variantes",
                    help="variantes a compilar y probar (por omisión, las de config.json)")
    ap.add_argument("--pruebas", "--ctest", nargs="*", default=None, dest="pruebas",
                    help="variantes donde correr las pruebas automáticas (por omisión, todas; sin nada, ninguna)")
    ap.add_argument("--sin-compilar", action="store_true")
    ap.add_argument("--solo-interfaz", "--solo-gui", action="store_true", dest="solo_interfaz",
                    help="ni compilar ni pruebas automáticas")
    ap.add_argument("--interfaz", "--gui", nargs="*", default=[], dest="interfaz",
                    help="pruebas de interfaz o de extremo a extremo, por nombre")
    ap.add_argument("--sin-tocar", nargs="*", default=[],
                    help="pruebas de interfaz que escriben con el teclado: esperan a que la PC lleve un rato sin uso")
    args = ap.parse_args()
    ui.init_terminal()

    if ui.pausado(cfg):
        print(f"Flujo en pausa ({ui.motivo_pausa()}). No se inicia la batería.")
        sys.exit(3)
    if not conf:
        sys.exit("config.json no tiene la sección \"verificacion\".")
    if (args.interfaz or args.sin_tocar) and not conf.get("interfaz"):
        sys.exit("config.json no define verificacion.interfaz: no hay cómo lanzar una prueba de interfaz.")
    repo = os.path.abspath(args.repo) if args.repo else cfg["repo"]
    variantes = args.variantes if args.variantes is not None else conf.get("variantes", [])
    todas = variantes or [""]  # sin variantes, una sola vez
    res_pruebas = lambda texto: resumen_pruebas(texto, conf)  # noqa: E731
    compilar = [] if (args.sin_compilar or args.solo_interfaz or not conf.get("compilar")) else todas
    pruebas = [] if args.solo_interfaz else (todas if args.pruebas is None else args.pruebas)
    total = len(compilar) + len(pruebas) + len(args.interfaz) + len(args.sin_tocar)
    if not args.solo_interfaz:
        total += len(conf.get("arreglos") or [])  # los arreglos cuentan como pasos (siempre en verde)
    bat = Bateria(args.nombre, repo, conf, total)
    print(f"{ui.c('marca')}▌{R} {B}Verificación {args.nombre}{R}  {ui.c('tenue')}{repo} · {ahora()}{R}", flush=True)

    candado = conf.get("candado", "")  # vacío: el proyecto no usa candado (pruebas que no se pisan entre sí)
    fila, error = Fila(candado, args.nombre) if candado else None, ""

    def turno():
        """Por qué todavía no toca, o "" si ya se puede empezar (con el candado a nuestro nombre)."""
        motivo = (fila.antes() if fila else "") or ocupado(conf) or memoria.falta(ui.load_config(), para_pruebas=True)
        return motivo or ("candado" if fila and not fila.tomar() else "")

    def avance():
        """Cambia cuando otra verificación toma o suelta el turno."""
        try:
            with open(candado, encoding="utf-8", errors="replace") as f:
                return f.read()
        except OSError:
            return ""
    tras_arreglos = None
    try:
        bat.esperar(turno, "Esperando turno", tope=ESPERA, avance=avance if fila else None)
        if fila and fila.tomado:  # un mec pesado que llamen las pruebas no espera el turno que ya tienen
            bat.env["FLUJO_MEC_TURNOS"] = "pesado"
        # Arreglos automáticos (formateadores, lint --fix): antes de compilar y probar, para que un detalle de formato
        # no cueste un reintento de IA. Lo que cambien entra en el commit de la tarea. Si uno falla, no tumba la
        # batería (las pruebas dirán si importa).
        for i, arreglo in enumerate([] if args.solo_interfaz else (conf.get("arreglos") or [])):
            if bat.detenida:
                break
            r = subprocess.run(arreglo, shell=True, cwd=repo, env=bat.env, capture_output=True, text=True,
                               encoding="utf-8", errors="replace")
            ultima = ([x for x in (r.stdout + r.stderr).splitlines() if x.strip()] or [""])[-1][:90]
            bat.pasos.append({"paso": f"arreglo {i + 1}: {arreglo}", "codigo": 0, "inicio": ahora(), "fin": ahora(),
                              "resumen": (f"código {r.returncode} · " if r.returncode else "") + ultima})
            print(f"{ui.c('tenue')}· arreglo {arreglo} · código {r.returncode}{R}", flush=True)
        if conf.get("arreglos") and not args.solo_interfaz:
            # Lo que quedó sin seguimiento después de los arreglos (y antes de compilar): eso sí es de la tarea y
            # entra al commit; lo que aparezca después (compilados, informes) no.
            g = subprocess.run(["git", "-C", repo, "ls-files", "--others", "--exclude-standard", "-z"],
                               capture_output=True, text=True, encoding="utf-8", errors="replace")
            tras_arreglos = [x for x in g.stdout.split("\0") if x]
        for d in compilar:
            if bat.detenida:
                break
            bat.paso(f"compilar {d}".strip(), comando(conf, "compilar", dir=d or "."), resumen_compilacion)
        for d in pruebas:
            if bat.detenida:
                break
            if not conf.get("pruebas"):
                bat.falta(f"pruebas {d}".strip(), "config.json no define verificacion.pruebas")
                continue
            bat.paso(f"pruebas {d}".strip(), comando(conf, "pruebas", dir=d or "."), res_pruebas)
        for t in args.interfaz:
            if bat.detenida:
                break
            bat.paso(t, comando(conf, "interfaz", prueba=t), res_pruebas)
        espera = tiempos.tiempo({"verificacion": conf}, "verificacion.sin_tocar_s")
        for t in args.sin_tocar:
            def falta():
                s = segundos_sin_uso()
                return "" if s is None or s >= espera else f"PC usada hace {int(s)} s (hacen falta {espera:g} s)"
            bat.esperar(falta, f"{t} espera la PC sin tocar")
            if bat.detenida:
                break
            bat.paso(t, comando(conf, "interfaz", prueba=t), res_pruebas)
    except KeyboardInterrupt:
        error = "interrumpida por el usuario"
        print(f"{ui.c('aviso')}Interrumpida por el usuario.{R}")
    except Exception as e:  # cualquier otro fallo: se libera el candado y se escribe el estado igual
        error = f"{type(e).__name__}: {e}"
        print(f"{ui.c('error')}Error inesperado: {error}{R}")
    finally:
        if fila:
            fila.soltar()
        bat.cerrar()

    if bat.detenida:
        error = f"detenida: {bat.detenida}"
        print(f"{ui.c('aviso')}⏹ Detenida: {bat.detenida}{R}")
    ok = len(bat.pasos) == total and all(p["codigo"] == 0 for p in bat.pasos)
    estado = {"nombre": args.nombre, "repo": repo, "ok": ok, "error": error, "pasos": bat.pasos, "total": total, "sin_turno": bat.sin_turno,
              "detenida": bat.detenida,
              "sin_tiempo": next((p["sin_tiempo"] for p in bat.pasos if p.get("sin_tiempo")), "")
              if all(p["codigo"] == 0 or p.get("sin_tiempo") for p in bat.pasos) else "",
              "sin_memoria": any(p.get("sin_memoria") for p in bat.pasos),
              "logs": os.path.relpath(bat.logdir, ui.DATOS), "fin": datetime.datetime.now().isoformat(timespec="seconds")}
    if tras_arreglos is not None:
        estado["sin_seguimiento_tras_arreglos"] = tras_arreglos
    with open(os.path.join(ESTADO, f"verificacion-{args.nombre}.json"), "w", encoding="utf-8") as f:
        json.dump(estado, f, ensure_ascii=False, indent=2)
    col = "ok" if ok else "error"
    print(f"{ui.c(col)}▌{R} {B}{ui.c(col)}{'✔ Todo en verde' if ok else '✖ Con fallos'}{R}  "
          f"{ui.c('tenue')}{len(bat.pasos)}/{total} pasos · candado liberado {ahora()} · logs {estado['logs']}{R}", flush=True)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
