r"""HiveAI: punto de entrada único del harness. Lo llama el flujo.cmd del proyecto.

  flujo.cmd                          interfaz: arranca, muestra y detiene a los ejecutores (app.py + supervisor.py)
  flujo.cmd demo                     la interfaz con ejecutores falsos y un repo de juguete (sin cuota)
  flujo.cmd correr                   el supervisor sin interfaz (imprime eventos; termina sin trabajo)
  flujo.cmd tarea "título" [--desc ...] [--archivos ...] [--ejecutor ...]   agrega una tarea a la cola
  flujo.cmd cola [--todas]           las tareas abiertas (o todas)
  flujo.cmd ramas [--limpiar]        las ramas de tareas ya publicadas, que se pueden borrar
  flujo.cmd entregas [tareas...]     las auditorías y los diffs completos de lo que espera veredicto, en un paso
  flujo.cmd relevo [--notas <archivo>]   escribe RELEVO.md para seguir en una sesión nueva del orquestador
  flujo.cmd respaldar <destino.db>   copia consistente de la base (flujo.db), aunque el harness corra
  flujo.cmd config [ejecutor]        la configuración que rige y de qué archivo sale cada parte
  flujo.cmd ordenar-config           reparte config.json en archivos cortos (ajustes/), uno por ejecutor
  flujo.cmd revisar                  diagnóstico: configuración, CLI, verificación, restos de turnos y horario
  flujo.cmd nuevo-proyecto <carpeta> --nombre "..." --repo <repo>     datos de otro proyecto
  flujo.cmd uso [--dias 7]           tokens por día, ejecutor y tarea
  flujo.cmd pausa | reanudar | extension | fin-extension               horario nocturno (solo en el principal)
  flujo.cmd cuota                    cuota de cada ejecutor: disponible o hasta cuándo no, último corte, consumo
  flujo.cmd ronda <nombre>           resumen conjunto de las tareas de una ronda («- Ronda:» en la tarea)
  flujo.cmd tira <salida.png> <imágenes...> [--recorte X,Y,AN,AL]       tira comparativa de capturas (sin IA)
  flujo.cmd esperar                  espera (en segundo plano) a que haya trabajo para el orquestador y lo resume
  flujo.cmd nota <tarea> "texto" [--ya]                                agrega algo a su encargo; --ya: le llega ahora, sin perder su avance
  flujo.cmd detener <tarea> ["motivo"]                                 para una en curso: queda retenida, con su avance
  flujo.cmd mec [nombre datos...] [--ver | --completa]                  las órdenes propias del proyecto (ajustes/mec.txt)
  flujo.cmd tanda [entregas] [--espera MIN]                             cada cuántas entregas se llama al orquestador
  flujo.cmd grupo [N] ["motivo"] [--aparte PATRON...]                   cuántas aceptadas se prueban y se publican juntas
  flujo.cmd orquestador --instalar --carpeta <dir>                      hook que mantiene autónomo al orquestador
  flujo.cmd hook-orquestador         el hook Stop de la sesión del orquestador (lo llama Claude Code)
  flujo.cmd ejecutor [...]           un turno de un ejecutor de IA
  flujo.cmd verificar [...]          una batería de verificación
  flujo.cmd pruebas [...]            pruebas del propio harness
  flujo.cmd version                  la versión del harness y sus carpetas
  flujo.cmd instalar-cli [--quitar]  el comando «hiveai» en tu PATH: «hiveai <comando>» desde la carpeta de cualquier proyecto
  flujo.cmd actualizar [--instalar | --volver]   la última versión publicada en GitHub («harness.releases»)
  flujo.cmd publicar-version [<zip>] [--notas <archivo>]   sube el ZIP como versión de GitHub (con «gh»)
  flujo.cmd empaquetar [--salida <carpeta>] [--sin-pruebas]
                                     arma el ZIP portátil (HiveAI-<versión>.zip) para extraer en otro proyecto

Mapa del código: README.md y docs/ARQUITECTURA.md.
"""
import os
import runpy
import subprocess
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)  # el paquete harness/ vive junto a este archivo
if "--datos" in sys.argv[:-1]:  # los hooks de Claude Code dicen así de qué proyecto son (antes de leer la config)
    _i = sys.argv.index("--datos")
    os.environ["FLUJO_DATOS"] = os.path.abspath(sys.argv[_i + 1])
    del sys.argv[_i:_i + 2]

from harness.comun import rutas  # noqa: E402

# comando -> parte del harness (rutas.MODULOS); se corre como módulo en este mismo proceso
SCRIPTS = {"ejecutor": "ejecutor", "verificar": "verificar", "app": "app"}
# Rescatados del tablero anterior; «tablero <comando>» sigue funcionando como alias.
MANTENIMIENTO = ("revisar", "nuevo-proyecto", "uso", "pausa", "reanudar", "extension", "fin-extension", "tablero")
SUPERVISOR = ("correr", "tarea", "entrada", "asignar", "reactivar", "auditoria", "veredicto", "cola", "respaldar",
              "ejecutor-agregar", "ejecutor-quitar", "cli-agregar", "pendientes", "lecciones", "leccion-aprobar",
              "leccion-descartar", "leccion-recomendar", "clave", "api-agregar", "ordenar-config", "config", "receta", "publicar", "satelite", "cuota", "ronda", "reintentar",
              "nota", "archivos", "al-dia", "retener", "soltar", "detener", "dependencias", "tanda", "grupo", "entregas", "relevo", "ramas")
# Lo que lleva el ZIP (además del flujo.cmd portátil y la marca .portatil, que se generan): el punto de entrada y las
# carpetas del código, la documentación, la configuración para las CLIs y las pruebas. Nunca datos de un proyecto.
CARPETAS_ZIP = ("harness", "docs", "config", "pruebas")
ARCHIVOS_ZIP = ("flujo.py", "README.md")


def contenido_zip():
    out = list(ARCHIVOS_ZIP)
    for carpeta in CARPETAS_ZIP:
        for raiz, dirs, archivos in os.walk(os.path.join(HERE, carpeta)):
            dirs[:] = sorted(d for d in dirs if d != "__pycache__")
            out += sorted(os.path.relpath(os.path.join(raiz, f), HERE).replace(os.sep, "/") for f in archivos
                          if not f.endswith(".pyc"))
    return out


def empaquetar(args):
    from harness.comun import ui
    salida = os.path.join(HERE, "dist")
    if "--salida" in args:
        salida = os.path.abspath(args[args.index("--salida") + 1])
    if "--sin-pruebas" not in args:
        print("Corriendo las pruebas antes de empaquetar...", flush=True)
        r = subprocess.run([sys.executable, os.path.join(HERE, "pruebas", "pruebas.py")])
        if r.returncode != 0:
            sys.exit("Hay pruebas en rojo: no se arma el ZIP.")
    contenido = contenido_zip()
    faltan = [f for f in contenido if not os.path.exists(os.path.join(HERE, f))]
    if faltan:
        sys.exit(f"Faltan archivos para el ZIP: {', '.join(faltan)}")
    os.makedirs(salida, exist_ok=True)
    zip_path = os.path.join(salida, f"HiveAI-{ui.VERSION}.zip")
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        for f in contenido:
            z.write(os.path.join(HERE, f), f"flujo/{f}")
        z.writestr("flujo/flujo.cmd", ui.LANZADOR_PORTATIL.replace("\n", "\r\n"))
        z.writestr("flujo/.portatil", f"flujo {ui.VERSION}\n")
    print(f"ZIP listo: {zip_path} ({os.path.getsize(zip_path) // 1024} KB, versión {ui.VERSION})")
    print("Se extrae dentro de la carpeta del proyecto (queda <proyecto>\\flujo\\) y se abre con flujo\\flujo.cmd.")


def preparar_demo(d=None):
    """Carpeta temporal con un repo de juguete, tres ejecutores falsos y tareas de ejemplo (una falla las pruebas
    y otra el ejecutor, para ver reintentos y «Para ti»). Devuelve la carpeta de datos."""
    import json
    import tempfile
    d = d or tempfile.mkdtemp(prefix="flujo-demo-")
    os.makedirs(d, exist_ok=True)
    repo = os.path.join(d, "repo")
    os.makedirs(os.path.join(repo, "src"))
    archivos = {"README.md": "# Proyecto de demostración\n", "src/caja.py": "def total(xs):\n    return sum(xs)\n",
                "src/ticket.py": "def linea(p, c):\n    return f'{p} x{c}'\n",
                "check.py": ("import os, sys\nfor r, ds, fs in os.walk('.'):\n    ds[:] = [x for x in ds if x != '.git']\n"
                             "    for f in fs:\n        if open(os.path.join(r, f), errors='replace').read().startswith('ROTO'):\n"
                             "            print('FAILED', f); sys.exit(1)\nprint('12 passed')\n")}
    for nombre, texto in archivos.items():
        with open(os.path.join(repo, nombre), "w", encoding="utf-8") as f:
            f.write(texto)
    for args in (["init", "-q", "-b", "main"], ["add", "-A"],
                 ["-c", "user.name=demo", "-c", "user.email=demo@localhost", "commit", "-qm", "inicio"]):
        subprocess.run(["git", "-C", repo] + args, check=True, capture_output=True)
    cfg = {"proyecto": "Demostración", "subtitulo": "ejecutores falsos", "repo": repo, "cli_por_omision": "falso",
           "ejecutores": {"falso": {"nombre": "Falso"}},
           "verificacion": {"pruebas": [sys.executable, "check.py"], "compilar": [], "variantes": [], "interfaz": [],
                            "candado": "", "ocupado": [], "path_extra": []},
           "supervisor": {"ejecutores": [{"nombre": "Falso A", "cli": "falso"}, {"nombre": "Falso B", "cli": "falso"},
                                         {"nombre": "Falso C", "cli": "falso"}],
                          "max_intentos": 3, "worktrees": os.path.join(d, "wt"), "detener_si_vacio": True},
           "estilo_ejecutores": "",
           # La demo falla a propósito (reintentos y «Para ti»); la pausa por racha la cortaría a la mitad.
           "limites": {"intentos_sin_avance": 0}}
    with open(os.path.join(d, "config.json"), "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.environ["FLUJO_DATOS"] = d
    from harness.nucleo import db
    base = db.abrir(d)
    for titulo, desc, arch in [
        ("Redondeo del total", "FALSO: segundos 16", ["src/caja.py"]),
        ("Formato de la línea del ticket", "FALSO: segundos 12", ["src/ticket.py"]),
        ("Documentar la caja", "FALSO: segundos 10", ["README.md"]),
        ("Impuestos en el total", "FALSO: segundos 14", ["src/caja.py"]),
        ("Cambio que rompe las pruebas", "FALSO: segundos 8\nFALSO: rompe src/roto.py", ["src/roto.py"]),
        ("CLI que falla y no informa consumo", "FALSO: segundos 6\nFALSO: falla\nFALSO: sin-uso", ["docs/"]),
    ]:
        # «Impuestos» toca el mismo archivo que «Redondeo»: parte de su rama en vez de esperar el veredicto.
        base.agregar(titulo, desc, arch, depende=["T001"] if titulo.startswith("Impuestos") else ())
    base.cerrar()
    return d


REINICIAR = 75  # lo mismo que recarga.REINICIAR (aquí sin importarlo: flujo.py no se recarga a sí mismo)


def con_recarga(parte, args):
    """Corre la interfaz o «correr» en otro proceso y lo vuelve a lanzar cuando sale pidiendo reinicio porque cambió
    el código del harness (recarga.py). Los ejecutores no se enteran: son otros procesos y el supervisor nuevo los
    retoma. flujo.py mismo no se recarga: sus cambios rigen la próxima vez que se abra el harness."""
    while True:
        try:
            r = subprocess.run(rutas.comando(parte, *args), env=rutas.entorno())
        except KeyboardInterrupt:
            return 130
        if r.returncode != REINICIAR:
            return r.returncode
        print("Harness actualizado: se reinicia con el código nuevo…", flush=True)


def main():
    # Con la salida redirigida (pipe, archivo), Windows usa cp1252 y los símbolos del tablero (▌ ✔) la romperían.
    for flujo in (sys.stdout, sys.stderr):
        try:
            flujo.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    args = sys.argv[1:]
    nombre = args[0].lower() if args else "app"
    if nombre in ("-h", "--help", "ayuda"):
        print(__doc__)
        return
    if nombre in ("hiveai", "instalar-cli", "version", "--version"):
        from harness.comun import cli, ui
        if nombre == "hiveai":
            sys.exit(cli.correr(args[1:]))
        if nombre == "instalar-cli":
            try:
                print(cli.instalar(HERE, quitar="--quitar" in args))
            except (OSError, ValueError) as e:
                sys.exit(f"No se pudo: {e}")
            return
        print(f"HiveAI {ui.VERSION} · código {HERE} · datos {ui.DATOS}")
        return
    if nombre in ("actualizar", "publicar-version"):
        from harness.comun import releases, ui
        cfg = ui.load_config()
        try:
            if nombre == "publicar-version":
                ruta = next((x for x in args[1:] if x.endswith(".zip")),
                            os.path.join(HERE, "dist", f"HiveAI-{ui.VERSION}.zip"))
                notas = args[args.index("--notas") + 1] if "--notas" in args[:-1] else ""
                print(releases.publicar_version(cfg, ruta, notas))
            elif "--volver" in args:
                print(releases.volver(ui.DATOS))
            elif "--instalar" in args:
                print(releases.instalar(cfg, ui.DATOS))
            else:
                print(releases.describir(cfg))
        except (OSError, ValueError) as e:
            sys.exit(f"No se pudo: {e}")
        return
    if nombre == "empaquetar":
        empaquetar(args[1:])
        return
    if nombre == "demo":
        print("Demostración en", preparar_demo())
        nombre, args = "app", ["app"]
    if not args:
        nombre, args = "app", ["app"]
    if nombre == "app":
        sys.exit(con_recarga("app", args[1:]))
    if nombre == "correr":
        sys.exit(con_recarga("supervisor", args))
    if nombre in ("esperar", "orquestador", "hook-orquestador"):
        from harness.hooks import orquestador
        sys.exit(orquestador.main(args))
    if nombre == "mec":
        from harness.mecanico import mec
        sys.exit(mec.main(args[1:]))
    if nombre == "tira":
        from harness.mecanico import tira
        sys.exit(tira.main(args[1:]))
    if nombre in MANTENIMIENTO:
        from harness.nucleo import mantenimiento
        sys.exit(mantenimiento.main(args))
    if nombre in SUPERVISOR:
        from harness.comun import consola
        falto = consola.perdido()
        if falto:  # mejor no hacer nada que guardar una nota a medias
            sys.exit(f"No se hizo nada: flujo.cmd solo recibe el primer renglón y se perdieron {len(falto.splitlines())} "
                     "renglón(es). Escribe el texto en un archivo y usa --archivo <ruta>.")
        from harness.nucleo import supervisor
        sys.exit(supervisor.main(args))
    if nombre == "pruebas":
        sys.argv = [os.path.join(HERE, "pruebas", "pruebas.py")] + args[1:]
        runpy.run_path(sys.argv[0], run_name="__main__")
        return
    if nombre not in SCRIPTS:
        sys.exit(f"«{nombre}» no es un comando del harness. Usa: {', '.join(sorted(set(SCRIPTS)))}, "
                 f"{', '.join(SUPERVISOR)}, {', '.join(MANTENIMIENTO[:-1])}, mec, tira, esperar, orquestador, pruebas, demo o empaquetar.")
    modulo = rutas.MODULOS[SCRIPTS[nombre]]
    sys.argv = [modulo] + args[1:]
    runpy.run_module(modulo, run_name="__main__", alter_sys=True)


if __name__ == "__main__":
    main()
