r"""Pruebas del harness (sin IA y sin gastar cuota). Cada prueba corre en una copia temporal de los scripts: no toca
la base, los registros ni el candado reales.

Uso:  flujo.cmd pruebas            (todas, ~45 s; con la configuración del proyecto de ese lanzador)
      flujo.cmd pruebas detener    (solo las que contengan esa palabra)

Usa CLI falsas (un .cmd que lanza un script de Python que imprime eventos como AGY) para probar ejecutor.py sin llamar
a la IA. Lo que no cubren: una corrida real con AGY o Claude (hacer una corta a mano tras cambiar un adaptador) y
Ctrl+C en vivo.
"""
import atexit
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.dirname(HERE)  # carpeta del código del harness (donde está flujo.py)
# Lo que se copia para cada prueba: el código, nunca los datos del proyecto (estado, registros, base, cola...).
NO_COPIAR = shutil.ignore_patterns(".git", "__pycache__", "*.pyc", "dist", "estado", "logs", "entrada", "flujo.db*",
                                   "config.json", "uso-*.csv", "LECCIONES.md", "RELEVO.md", "instrucciones.md", "reglas_*.md",
                                   "observaciones", "guiones", "esperando.json", "ajustes", "config.json.*")
# Nombres de script de siempre -> módulo del paquete (las pruebas siguen escribiendo «ejecutor.py», etc.).
MODULOS = {"ejecutor.py": "harness.ejecutores.ejecutor", "verificar.py": "harness.verificacion.verificar",
           "supervisor.py": "harness.nucleo.supervisor", "mantenimiento.py": "harness.nucleo.mantenimiento",
           "app.py": "harness.interfaz.app"}
ANSI = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]")
# Git con nombre y correo, como en cualquier PC, y sin las opciones de esta: sin ellos, un commit de una prueba fallaba callado.
_GIT = tempfile.mkdtemp(prefix="flujo-prueba-git-")
atexit.register(shutil.rmtree, _GIT, ignore_errors=True)
with open(os.path.join(_GIT, "config"), "w", encoding="utf-8") as _f:
    _f.write("[user]\n\tname = Prueba\n\temail = prueba@localhost\n[core]\n\texcludesFile = " + _GIT.replace("\\", "/") + "/ignorados\n")
os.environ["GIT_CONFIG_GLOBAL"] = os.path.join(_GIT, "config")
ENV = {k: v for k, v in os.environ.items() if k != "FLUJO_DATOS"}  # cada prueba usa los datos de su copia
ENV["PYTHONIOENCODING"] = "utf-8"
ENV["FLUJO_MEMORIA_LIBRE_MB"] = "999999"  # que no dependa de lo que tenga abierto esta PC
ENV["FLUJO_FALSO_VEL"] = "0"  # el ejecutor falso sin esperas
DATOS = os.path.abspath(os.environ.get("FLUJO_DATOS") or RAIZ)


def copia():
    """Carpeta temporal con el código del harness y la configuración del proyecto (sin registros ni estado)."""
    base = tempfile.mkdtemp(prefix="flujo-prueba-")
    shutil.copytree(RAIZ, base, ignore=NO_COPIAR, dirs_exist_ok=True)
    with open(os.path.join(DATOS, "config.json"), encoding="utf-8") as f:
        c = json.load(f)
    # De la configuración del proyecto, solo sus CLIs: con su candado o sus procesos de «ocupado», las pruebas esperarían
    # a lo que el proyecto esté corriendo de verdad (y se lo frenarían).
    c = {k: v for k, v in c.items() if k in ("proyecto", "subtitulo", "repo", "cli_por_omision", "estilo_ejecutores")}
    c["horario"] = {}  # con el del proyecto, de noche ninguna prueba repartiría tareas
    sys.path.insert(0, RAIZ)
    from harness.comun import configuracion
    c["ejecutores"] = {k: v for k, v in (configuracion.cargar(DATOS).get("ejecutores") or {}).items() if not v.get("api")}
    c["verificacion"] = {"path_extra": [], "candado": "", "ocupado": [], "variantes": [], "compilar": [], "pruebas": [],
                         "interfaz": [], "sin_tocar_s": 210}
    with open(os.path.join(base, "config.json"), "w", encoding="utf-8") as f:
        json.dump(c, f, ensure_ascii=False)
    os.makedirs(os.path.join(base, "estado"))
    os.makedirs(os.path.join(base, "repo"))
    return base


def config(base, cambio):
    path = os.path.join(base, "config.json")
    c = json.load(open(path, encoding="utf-8"))
    cambio(c)
    json.dump(c, open(path, "w", encoding="utf-8"), ensure_ascii=False)


def py(script, *args):
    """La línea para correr una parte del harness en una copia: los módulos del paquete con -m, el resto por archivo."""
    return [sys.executable] + (["-m", MODULOS[script]] if script in MODULOS else [script]) + list(args)


def correr(base, *args, timeout=90):
    r = subprocess.run(py(*args), cwd=base, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", env=ENV, timeout=timeout)
    return r.returncode, ANSI.sub("", r.stdout + r.stderr)


def cli_falsa(base, cuerpo):
    """Una CLI de Gemini falsa: fake.cmd lanza fake_cli.py, que imprime eventos con e({...})."""
    script = "import json, subprocess, sys, time\ndef e(x): print(json.dumps(x), flush=True)\n" + cuerpo
    open(os.path.join(base, "fake_cli.py"), "w", encoding="utf-8").write(script)
    open(os.path.join(base, "fake.cmd"), "w").write(f'@"{sys.executable}" "{os.path.join(base, "fake_cli.py")}" %*\r\n')
    config(base, lambda c: c["ejecutores"]["gemini"].update(exe=os.path.join(base, "fake.cmd")))
    open(os.path.join(base, "prompt.txt"), "w").write("hola\n")


INIT = 'e({"event": "init", "conversation_id": "conv-falsa", "init": {"model": "falso-medium"}})\n'
FIN = ('e({"event": "result", "result": {"status": "SUCCESS", "response": "listo", '
       '"usage": {"total_tokens": 10}, "duration_seconds": 1}})\n')


def herramienta(i, estado, nombre, params):
    return ('e({"event": "step_update", "step_update": {"step_index": %d, "state": "%s", "step_type": "tool", '
            '"tool_name": "%s", "tool_info": {"parameters": %s}}})\n' % (i, estado, nombre, json.dumps(params)))


def pedir_parada(base, turno, motivo="prueba"):
    """Lo que hace el supervisor para detener un turno o una batería: estado/<turno>.detener."""
    open(os.path.join(base, "estado", turno + ".detener"), "w", encoding="utf-8").write(motivo)


def estado(base, nombre):
    return json.load(open(os.path.join(base, "estado", nombre + ".json"), encoding="utf-8"))


# ----------------------------------------------------------------------------------------------- pruebas

def prueba_wrap_parte_palabras_largas():
    sys.path.insert(0, RAIZ)
    from harness.comun import ui
    renglones = ui.wrap("Compilando " + "C:\\carpeta\\muy\\larga\\" * 6 + " listo", 30)
    assert max(ui.visible_len(x) for x in renglones) <= 30, renglones
    color = ui.c("aqua") + "x" * 50 + ui.RESET
    assert ui.wrap("a " + color, 20)[-1] == color  # con colores no se corta


def prueba_reemplazo_con_destino_abierto():
    """Si la interfaz tiene abierto el archivo de progreso justo al reescribirlo, Windows niega el reemplazo: eso no
    puede detener una batería (falló así la verificación de T23, 2026-12-01)."""
    sys.path.insert(0, RAIZ)
    from harness.comun import ui
    d = tempfile.mkdtemp(prefix="flujo-prueba-reemplazo-")
    try:
        destino, tmp = os.path.join(d, "x.vivo.json"), os.path.join(d, "x.vivo.json.tmp")
        open(destino, "w").write("viejo")
        open(tmp, "w").write("nuevo")
        with open(destino, encoding="utf-8"):  # lo tiene abierto «la interfaz»
            inicio = time.time()
            assert ui.reemplazar(tmp, destino, obligatorio=False) is False
            assert time.time() - inicio < 5 and not os.path.exists(tmp)
        open(tmp, "w").write("nuevo")
        assert ui.reemplazar(tmp, destino) is True and open(destino).read() == "nuevo"
    finally:
        shutil.rmtree(d, ignore_errors=True)


def prueba_horario_detener():
    sys.path.insert(0, RAIZ)
    from harness.comun import ui
    cfg = {"horario": {"cierre_desde": "02:45", "todo_detenido": "03:00", "red_seguridad_hasta": "06:00"}}
    d = datetime.datetime(2026, 12, 2, 3, 10)
    if ui.extension_activa():
        return "omitida: hay tiempo extra activo"
    assert ui.hora_de_detener(cfg, d)
    assert not ui.hora_de_detener(cfg, d.replace(hour=2, minute=50))
    assert not ui.hora_de_detener(cfg, d.replace(hour=7))
    assert ui.en_cierre(cfg, d.replace(hour=2, minute=50)) and not ui.en_cierre(cfg, d.replace(hour=12))
    # El horario es el del usuario del principal: un satélite no se detiene ni se pausa por la noche.
    sat = dict(cfg, rol="satelite")
    assert not ui.hora_de_detener(sat, d) and not ui.en_cierre(sat, d.replace(hour=2, minute=50))


def prueba_esfuerzo_de_gemini_va_en_el_modelo():
    sys.path.insert(0, RAIZ)
    from harness.ejecutores import ejecutor
    g = ejecutor.ADAPTADORES["gemini"]
    assert g.ajustar("gemini-4-neon-medium", "low") == ("gemini-4-neon-low", "")
    assert g.ajustar("gemini-4-neon-medium", "") == ("gemini-4-neon-medium", "")
    assert g.ajustar("gemini-pro-orchestrator", "high") == ("gemini-pro-orchestrator", "high")


def prueba_herramientas_clasificadas():
    sys.path.insert(0, RAIZ)
    from harness.ejecutores import ejecutor
    g, c = ejecutor.ADAPTADORES["gemini"], ejecutor.ADAPTADORES["claude"]
    for t in ("browser_click_element", "invoke_subagent", "wait_5_seconds", "manage_task", "call_mcp_tool"):
        assert g.estilo(t)[0] != t, t
    assert c.estilo("TaskStop")[0] == "Espera" and c.estilo("Task")[0] == "Agente"


def prueba_replay_de_un_log_real():
    logs = sorted(f for f in os.listdir(os.path.join(DATOS, "logs")) if f.endswith(".jsonl")) \
        if os.path.isdir(os.path.join(DATOS, "logs")) else []
    if not logs:
        return "omitida: no hay logs"
    base = copia()
    try:
        cod, out = correr(base, "ejecutor.py", "--replay", os.path.join(DATOS, "logs", logs[-1]))
        assert cod == 0 and "Traceback" not in out, out[-500:]
        assert "tokens" in out
    finally:
        shutil.rmtree(base, ignore_errors=True)


def prueba_turno_con_edicion_y_evento_raro():
    base = copia()
    try:
        archivo = os.path.join(base, "repo", "hola.txt")
        cli_falsa(base, INIT
                  + herramienta(1, "ACTIVE", "write_file", {"Path": archivo})
                  + "time.sleep(1)\n"  # sin git, el archivo se copia al anunciarlo: que alcance a hacerlo
                  + f"open({archivo!r}, 'w').write('uno\\ndos\\n')\n"
                  + herramienta(1, "DONE", "write_file", {"Path": archivo})
                  + 'e({"event": "step_update", "step_update": "formato inesperado"})\n'
                  + FIN)
        cod, out = correr(base, "ejecutor.py", "--cli", "gemini", "--repo", "repo", "--bloque", "X",
                          "--prompt", "prompt.txt")
        assert cod == 0, out[-800:]
        assert "evento no reconocido" in out and "+2 -0" in out, out[-800:]
        est = estado(base, "gemini-X")
        assert est["status"] == "SUCCESS" and est["cambios"] == {"hola.txt": {"añadidas": 2, "quitadas": 0}}, est
        assert not os.path.exists(os.path.join(base, "estado", "gemini-X.vivo.json"))
    finally:
        shutil.rmtree(base, ignore_errors=True)


def prueba_cambios_medidos_aunque_la_cli_escriba_antes_de_anunciar():
    """AGY aplica la edición antes de que su anuncio llegue: la medición no debe salir «+0 -0» (2026-12-10)."""
    base = copia()
    try:
        repo = os.path.join(base, "repo")
        hola, nuevo = os.path.join(repo, "hola.txt"), os.path.join(repo, "nuevo.txt")
        open(hola, "w").write("uno\n")
        for args in (["init", "-q"], ["add", "-A"], ["-c", "user.name=p", "-c", "user.email=p@p", "commit", "-qm", "x"]):
            subprocess.run(["git", "-C", repo] + args, check=True, capture_output=True)
        cli_falsa(base, INIT
                  + f"open({hola!r}, 'w').write('uno\\ndos\\ntres\\n')\n"      # escribe y después anuncia
                  + herramienta(1, "ACTIVE", "edit_file", {"Path": hola})
                  + herramienta(1, "DONE", "edit_file", {"Path": hola})
                  + f"open({hola!r}, 'w').write('uno\\ndos\\n')\n"             # segunda edición del mismo archivo
                  + herramienta(2, "ACTIVE", "edit_file", {"Path": hola})
                  + herramienta(2, "DONE", "edit_file", {"Path": hola})
                  + f"open({nuevo!r}, 'w').write('a\\nb\\nc\\n')\n"            # archivo nuevo, ya escrito
                  + herramienta(3, "ACTIVE", "write_file", {"Path": "nuevo.txt"})  # ruta relativa al repo
                  + herramienta(3, "DONE", "write_file", {"Path": "nuevo.txt"})
                  + FIN)
        cod, out = correr(base, "ejecutor.py", "--cli", "gemini", "--repo", "repo", "--bloque", "M",
                          "--prompt", "prompt.txt")
        assert cod == 0, out[-800:]
        est = estado(base, "gemini-M")
        # La CLI falsa termina antes de que el harness lea sus eventos: lo medido es el cambio neto de cada archivo
        # contra git (uno -> uno, dos), sin contar dos veces la segunda edición. Antes salía «+0 -0».
        assert est["cambios"] == {"hola.txt": {"añadidas": 1, "quitadas": 0}, "nuevo.txt": {"añadidas": 3, "quitadas": 0}}, est
        assert "sin cambios medibles" in out, out[-800:]
        assert "+0 -0" not in out, out[-800:]
    finally:
        shutil.rmtree(base, ignore_errors=True)


def prueba_guardian_corta_un_comando_colgado():
    """Un comando del ejecutor que no termina (un Godot que nunca cierra) se corta solo al pasar
    limites.max_min_comando: la CLI recibe el error y sigue su turno, y el corte queda en el estado."""
    base = copia()
    try:
        config(base, lambda c: c.setdefault("limites", {}).update(max_min_comando=0.05))  # 3 s
        cli_falsa(base, INIT + herramienta(1, "ACTIVE", "run_command", {"CommandLine": "godot --headless"})
                  + 'time.sleep(1.5)\n'
                  + 'h = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])\n'
                  + 'h.wait()\n'
                  + herramienta(1, "DONE", "run_command", {"CommandLine": "godot --headless"}) + FIN)
        t0 = time.time()
        cod, out = correr(base, "ejecutor.py", "--cli", "gemini", "--repo", "repo", "--bloque", "G",
                          "--prompt", "prompt.txt")
        est = estado(base, "gemini-G")
        assert time.time() - t0 < 40, "el comando colgado no se cortó"
        assert est["status"] == "SUCCESS", (est, out[-600:])  # la CLI siguió: solo se cortó el comando
        assert est["comandos_cortados"] and "godot" in est["comandos_cortados"][0], est
        assert "Cortado" in out, out[-600:]
    finally:
        shutil.rmtree(base, ignore_errors=True)


def prueba_tiempos_limite_configurables():
    """Los tiempos salen de config.json, un valor que no sirve deja el de por omisión y «revisar» lo marca; un paso de
    la verificación o del mecánico que no termina se corta, aunque el límite se ponga con el paso ya corriendo."""
    sys.path.insert(0, RAIZ)
    from harness.comun import tiempos
    assert tiempos.tiempo({}, "supervisor.max_min_tarea") == 60 and tiempos.plazo_satelite({}) == 120
    assert tiempos.tiempo({"supervisor": {"max_min_tarea": 0}}, "supervisor.max_min_tarea") == 0
    assert tiempos.plazo_satelite({"supervisor": {"max_min_tarea": 45}}) == 90
    mala = {"limites": {"max_min_comando": "20"}, "publicar": {"max_s_git": 0}, "verificacion": {"max_min_paso": -1}}
    assert len(tiempos.malos(mala)) == 3 and tiempos.tiempo(mala, "limites.max_min_comando") == 10
    assert tiempos.tiempo(mala, "publicar.max_s_git") == 180
    base = copia()
    try:
        colgada = [sys.executable, "-c", "import time; time.sleep(120)"]
        config(base, lambda c: (c["verificacion"].update(compilar=[], variantes=[], candado="", ocupado=[],
                                                         pruebas=colgada),
                                c.setdefault("limites", {}).update(max_min_comando="mucho")))
        cod, out = correr(base, "flujo.py", "revisar")
        assert "limites.max_min_comando: \"mucho\" no es un tiempo válido" in out, out[-2500:]
        assert "verificacion.max_min_paso = sin límite" in out, out[-2500:]
        t0 = time.time()
        p = subprocess.Popen(py("verificar.py", "lenta", "--repo", "repo"), cwd=base, env=ENV,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(5)
        assert p.poll() is None
        config(base, lambda c: c["verificacion"].update(max_min_paso=0.05))  # 3 s, con el paso ya corriendo
        assert p.wait(timeout=60) == 1 and time.time() - t0 < 60
        est = estado(base, "verificacion-lenta")
        assert est["pasos"][0]["codigo"] and "cortado: pasó de 0.05 min" in est["pasos"][0]["resumen"], est
        config(base, lambda c: c.setdefault("mecanico", {}).update(max_min_paso=0.05))
        t0 = time.time()
        r = subprocess.run([sys.executable, os.path.join(RAIZ, "harness", "mecanico", "mecanico_cli.py")],
                           input=json.dumps({"tarea": "T9", "pasos": [f'"{sys.executable}" -c "import time; time.sleep(120)"',
                                                                      "echo no-debe-correr"]}),
                           capture_output=True, text=True, encoding="utf-8", timeout=60, env=dict(ENV, FLUJO_DATOS=base))
        assert time.time() - t0 < 40 and "cortado: pasó de 0.05 min" in r.stdout, (r.stdout, r.stderr)
        assert "CODIGO_" in r.stdout and "no-debe-correr" not in r.stdout, r.stdout
    finally:
        shutil.rmtree(base, ignore_errors=True)


def prueba_comando_que_opencode_deja_en_segundo_plano_se_corta():
    """OpenCode da por «completed» un comando que pasó a segundo plano y espera a que cierre (SXGPC 2026-12-15, un Godot
    sin «quit»): se corta al pasar max_min_comando, y solo ese; uno que ya terminó no se toca."""
    base = copia()
    try:
        config(base, lambda c: (c.setdefault("limites", {}).update(max_min_comando=0.1),
                                c["ejecutores"].update(opencode={"exe": "opencode", "modelo": "x/y"})))
        cuerpo = (
            'if "--help" in sys.argv: sys.exit(print("--standalone"))\n'  # el adaptador consulta la ayuda
            'h = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])\n'
            'otro = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(14)"])\n'
            'ini = int(time.time() * 1000)\n'
            'def fondo(i, pid): e({"type": "tool_use", "sessionID": "s", "part": {"id": i, "tool": "shell", "state": {'
            '"status": "completed", "input": {"command": "godot sonda"}, "time": {"start": ini}, '
            '"metadata": {"metadata": {"status": "running", "pid": pid}}}}})\n'
            'e({"type": "step_start", "sessionID": "s"})\n'
            'fondo("a", h.pid)\n'
            'h.wait()\n'
            'e({"type": "text", "part": {"text": "otro vivo: %s" % (otro.poll() is None)}})\n'
            'e({"type": "step_finish", "part": {"reason": "stop", "tokens": {"input": 5, "output": 2}}})\n')
        cli_falsa(base, cuerpo)
        config(base, lambda c: c["ejecutores"]["opencode"].update(exe=c["ejecutores"]["gemini"]["exe"]))
        t0 = time.time()
        cod, out = correr(base, "ejecutor.py", "--cli", "opencode", "--repo", "repo", "--bloque", "F",
                          "--prompt", "prompt.txt")
        est = estado(base, "opencode-F")
        assert time.time() - t0 < 60 and est["status"] == "SUCCESS", (est, out[-1500:])
        assert len(est["comandos_cortados"]) == 1 and "segundo plano" in est["comandos_cortados"][0], est
        assert "otro vivo: True" in open(est["respuesta"], encoding="utf-8").read() + out, out[-1500:]
        from harness.comun import ui
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        try:
            assert not ui.matar_pid(p.pid, time.time() - 3600) and p.poll() is None  # mismo número, otro proceso
        finally:
            p.kill()
    finally:
        shutil.rmtree(base, ignore_errors=True)


def prueba_espera_del_turno_con_limite_y_solo_verificar():
    """Si el turno de las pruebas no se libera en max_min_espera, la tarea queda bloqueada sin contar como fallo; al
    reintentar se verifica lo ya hecho, sin otro turno de IA ni gastar el tope del orquestador."""
    base = copia()
    try:
        proyecto_con_limites(base, ["Falso A"], {}, [("Hecha", "y", ["falso/"])])
        candado = os.path.join(base, "p.lock")
        open(candado, "w").write("otro")
        config(base, lambda c: c["verificacion"].update(candado=candado, max_min_espera=0.05))
        cod, out = correr(base, "supervisor.py", "correr", timeout=120)
        t = leer_base(base, "SELECT * FROM tareas")[0]
        assert t["estado"] == "bloqueada" and t["nota"].startswith("sin turno para verificar: no hubo turno"), (t, out[-1500:])
        assert "candado de otro" in t["nota"], t
        os.remove(candado)
        cod, out = correr(base, "supervisor.py", "reintentar", t["id"], "ya se cerró")
        assert cod == 0, out
        cod, out = correr(base, "supervisor.py", "correr", timeout=120)
        t = leer_base(base, "SELECT * FROM tareas")[0]
        it = leer_base(base, "SELECT * FROM intentos ORDER BY id")
        assert t["estado"] == "por_revisar" and len(it) == 2, (t, it, out[-1500:])
        assert it[1]["total"] == 0 and not it[1]["log"] and it[1]["verificacion"].startswith("OK"), it[1]
        metas = {r["clave"] for r in leer_base(base, "SELECT clave FROM meta")}
        assert not any(m.startswith(("reintentos:", "solo_verificar:")) for m in metas), metas
        r = subprocess.run(["git", "-C", os.path.join(base, "repo"), "ls-tree", "-r", "--name-only", t["rama"]],
                           capture_output=True, text=True)
        assert "falso/T001.md" in r.stdout, r.stdout
    finally:
        subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)


def prueba_tira_de_imagenes():
    """«flujo.cmd tira» junta capturas recortadas a la misma zona en una imagen chica con sus nombres."""
    base = copia()
    try:
        from PIL import Image
    except ImportError:
        return "omitida: falta Pillow"
    try:
        rutas_img = []
        for i, color in enumerate(((200, 0, 0), (0, 200, 0), (0, 0, 200))):
            r = os.path.join(base, f"cap{i}.png")
            Image.new("RGB", (1920, 1080), color).save(r)
            rutas_img.append(r)
        salida = os.path.join(base, "tiras", "comparar.png")
        cod, out = correr(base, "flujo.py", "tira", salida, *rutas_img, "--recorte", "100,100,400,300",
                          "--alto", "200", "--etiquetas", "antes,medio,después")
        assert cod == 0 and "Tira lista" in out, out
        with Image.open(salida) as t:
            assert t.height < 300 and t.width <= 1600, t.size  # tres cuadros de 200 de alto, no tres capturas enteras
            assert t.getpixel((20, 100))[0] > 150 and t.getpixel((t.width - 20, 100))[2] > 150
        cod, out = correr(base, "flujo.py", "tira", salida, "no-existe.png")
        assert cod == 1 and "No existen" in out, out
    finally:
        shutil.rmtree(base, ignore_errors=True)


def prueba_detener_un_turno_y_sus_hijos():
    base = copia()
    try:
        cli_falsa(base, INIT + herramienta(1, "ACTIVE", "run_command", {"CommandLine": "dormir"})
                  + 'h = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])\n'
                  + 'open("hijo.pid", "w").write(str(h.pid))\ntime.sleep(120)\n')
        t0 = time.time()
        p = subprocess.Popen(py("ejecutor.py", "--cli", "gemini", "--repo", "repo", "--bloque", "X",
                              "--prompt", "prompt.txt"), cwd=base, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, env=ENV)
        time.sleep(5)
        pedir_parada(base, "gemini-X")
        p.wait(timeout=60)
        assert time.time() - t0 < 30
        assert estado(base, "gemini-X")["status"] == "DETENIDO"
        pid = open(os.path.join(base, "repo", "hijo.pid")).read().strip()
        assert pid not in subprocess.run(["tasklist", "/FI", f"PID eq {pid}"], capture_output=True, text=True).stdout
        assert sorted(os.listdir(os.path.join(base, "estado"))) == ["bin", "gemini-X.json"]  # bin: el programa mec
    finally:
        shutil.rmtree(base, ignore_errors=True)


def prueba_comandos_del_horario():
    """pausa, reanudar y tiempo extra en el principal; en un satélite el tiempo extra no aplica (no tiene horario)."""
    base = copia()
    try:
        config(base, lambda c: c.update(horario={"cierre_desde": "02:45", "todo_detenido": "03:00", "red_seguridad_hasta": "06:00"}))
        for cmd, existe in (("pausa", True), ("reanudar", False)):
            cod, out = correr(base, "flujo.py", cmd)
            assert cod == 0 and os.path.exists(os.path.join(base, "estado", "PAUSA")) == existe, out
        # SXGPC 045: dentro del horario, «reanudar» no dice que sigue si se va a pausar otra vez; «cola» y «pendientes» lo muestran.
        ahora, h = datetime.datetime.now(), datetime.timedelta(hours=1)
        config(base, lambda c: c["horario"].update(cierre_desde=f"{ahora - h:%H:%M}", red_seguridad_hasta=f"{ahora + h:%H:%M}"))
        cod, out = correr(base, "flujo.py", "cola")
        assert out.startswith("EN PAUSA (") and f"cierre nocturno ({ahora - h:%H:%M})" in out and "extension" in out and "Cola vacía" in out, out
        cod, out = correr(base, "flujo.py", "reanudar")
        assert "NO sigue" in out and "«flujo.cmd extension»" in out, out
        correr(base, "flujo.py", "cola")  # como el supervisor: la vuelve a poner
        cod, out = correr(base, "flujo.py", "extension")
        assert "Sigue en pausa" in out, out
        cod, out = correr(base, "flujo.py", "reanudar")
        assert "la del horario" in out and "el flujo sigue" in out, out
        assert "EN PAUSA" not in correr(base, "flujo.py", "cola")[1] + correr(base, "flujo.py", "pendientes")[1]
        config(base, lambda c: c.update(horario={"cierre_desde": "02:45", "todo_detenido": "03:00", "red_seguridad_hasta": "06:00"}))
        correr(base, "flujo.py", "pausa")
        cod, out = correr(base, "flujo.py", "pendientes")
        assert out.startswith("EN PAUSA (") and "pedida por el usuario" in out.splitlines()[0] and "COLA VACÍA" in out, out
        correr(base, "flujo.py", "reanudar")
        cod, out = correr(base, "flujo.py", "tablero", "extension")  # el nombre anterior sigue funcionando
        assert cod == 0 and os.path.exists(os.path.join(base, "estado", "EXTENSION")), out
        cod, out = correr(base, "flujo.py", "fin-extension")
        assert cod == 0 and not os.path.exists(os.path.join(base, "estado", "EXTENSION")), out
        config(base, lambda c: c.update(rol="satelite", satelite={"nombre": "Ana"}))
        cod, out = correr(base, "flujo.py", "extension")
        assert "no aplica" in out and not os.path.exists(os.path.join(base, "estado", "EXTENSION")), out
        cod, out = correr(base, "flujo.py", "revisar")
        assert "satélite «Ana»" in out and "horario:" not in out, out
    finally:
        shutil.rmtree(base, ignore_errors=True)


def prueba_verificar_falla_y_se_detiene():
    base = copia()
    try:
        config(base, lambda c: c["verificacion"].update(candado=os.path.join(base, "p.lock"), ocupado=[],
                                                        compilar=["python", "-c", "import time; time.sleep(60)"]))
        p = subprocess.Popen(py("verificar.py", "larga", "--repo", "repo", "--dirs", "a", "b", "--ctest"),
                             cwd=base, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=ENV)
        time.sleep(4)
        assert os.path.exists(os.path.join(base, "p.lock"))
        pedir_parada(base, "verificacion-larga")
        p.wait(timeout=60)
        est = estado(base, "verificacion-larga")
        assert not est["ok"] and est["error"].startswith("detenida") and len(est["pasos"]) == 1, est
        assert not os.path.exists(os.path.join(base, "p.lock"))
        config(base, lambda c: c["verificacion"].update(compilar=["no_existe_este_programa"]))
        cod, out = correr(base, "verificar.py", "mala", "--repo", "repo", "--dirs", "a", "--ctest")
        assert cod == 1 and "no se encontró" in out, out
    finally:
        shutil.rmtree(base, ignore_errors=True)


def prueba_estilo_caveman_antes_del_prompt():
    """ejecutor.py antepone la instrucción de estilo (caveman por omisión); --sin-estilo y "" la quitan."""
    base = copia()
    try:
        recibido = os.path.join(base, "argv.txt")
        cli_falsa(base, f"open({recibido!r}, 'w', encoding='utf-8').write(' '.join(sys.argv))\n" + INIT + FIN)
        config(base, lambda c: c.__setitem__("estilo_ejecutores", "caveman"))
        args = ("ejecutor.py", "--cli", "gemini", "--repo", "repo", "--bloque", "E", "--prompt", "prompt.txt")
        cod, out = correr(base, *args)
        texto = open(recibido, encoding="utf-8").read()
        # El .cmd falso corta el argumento en el primer salto de línea: basta con ver que el prompt empieza por el estilo.
        assert cod == 0 and " -p Modo caveman" in texto, (out[-500:], texto)
        cod, out = correr(base, *args, "--sin-estilo")
        assert cod == 0 and "caveman" not in open(recibido, encoding="utf-8").read()
        config(base, lambda c: c["ejecutores"]["gemini"].update(estilo=""))
        cod, out = correr(base, *args)
        assert cod == 0 and "caveman" not in open(recibido, encoding="utf-8").read()
    finally:
        shutil.rmtree(base, ignore_errors=True)


def prueba_verificar_sin_compilar_ni_variantes():
    """Un proyecto de cualquier lenguaje sin paso de compilación ni variantes: las pruebas corren una vez, con su
    resumen; sin comando de pruebas, la batería falla (nunca se acepta un bloque sin pruebas)."""
    base = copia()
    try:
        salida = "import sys; print('collected 3 items'); print('===== 3 passed in 0.1s ====='); sys.exit(0)"
        config(base, lambda c: c.__setitem__("verificacion", {"candado": "", "ocupado": [], "variantes": [],
                                                              "compilar": [], "pruebas": ["python", "-c", salida],
                                                              "interfaz": []}))
        cod, out = correr(base, "verificar.py", "neutral", "--repo", "repo")
        est = estado(base, "verificacion-neutral")
        assert cod == 0 and est["ok"] and [p["paso"] for p in est["pasos"]] == ["pruebas"], (out, est)
        assert est["pasos"][0]["resumen"] == "3 passed in 0.1s", est
        cod, out = correr(base, "verificar.py", "sin-interfaz", "--repo", "repo", "--interfaz", "x")
        assert cod != 0 and "verificacion.interfaz" in out, out
        config(base, lambda c: c["verificacion"].update(pruebas=[]))
        cod, out = correr(base, "verificar.py", "vacia", "--repo", "repo")
        assert cod == 1 and "no define verificacion.pruebas" in out, out
        cod, out = correr(base, "flujo.py", "revisar")
        assert "sin pruebas automáticas" in out, out
    finally:
        shutil.rmtree(base, ignore_errors=True)


def prueba_revisar_detecta_problemas():
    base = copia()
    try:
        config(base, lambda c: (c.update(repo=r"C:\no\existe", cli_por_omision="otra"),
                                c["ejecutores"]["gemini"].update(exe=r"C:\no\existe\agy.exe")))
        cod, out = correr(base, "flujo.py", "revisar")
        assert cod == 1, out
        for falla in ("✖ repo:", "✖ ejecutor gemini:", "✖ cli_por_omision"):
            assert falla in out, (falla, out)
    finally:
        shutil.rmtree(base, ignore_errors=True)


def prueba_otro_proyecto_con_flujo_datos():
    """Código en una carpeta y datos de otro proyecto en otra (FLUJO_DATOS): nada se escribe junto al código."""
    base = copia()
    datos = tempfile.mkdtemp(prefix="flujo-prueba-datos-")
    try:
        shutil.rmtree(datos)
        cod, out = correr(base, "flujo.py", "nuevo-proyecto", datos, "--nombre", "Proyecto X", "--repo",
                          os.path.join(base, "repo"))
        assert cod == 0 and "FLUJO_DATOS" in out, out
        cfg = json.load(open(os.path.join(datos, "config.json"), encoding="utf-8"))
        assert cfg["proyecto"] == "Proyecto X" and "ejecutores" in cfg and "_nota" in cfg["verificacion"], cfg
        cod, out = correr(base, "flujo.py", "nuevo-proyecto", datos, "--nombre", "Y", "--repo", ".")
        assert cod == 1 and "no se toca" in out  # no pisa un proyecto que ya existe
        env = dict(ENV, FLUJO_DATOS=datos)
        cli_falsa(base, INIT + FIN)
        shutil.copy(os.path.join(base, "fake.cmd"), datos)
        c = json.load(open(os.path.join(datos, "config.json"), encoding="utf-8"))
        c["ejecutores"]["gemini"]["exe"] = os.path.join(base, "fake.cmd")
        c["horario"] = {}  # con el de la plantilla, de noche no saldría el turno
        json.dump(c, open(os.path.join(datos, "config.json"), "w", encoding="utf-8"), ensure_ascii=False)
        for args in (["flujo.py", "pausa"],
                     ["flujo.py", "reanudar"],
                     ["ejecutor.py", "--cli", "gemini", "--bloque", "Z", "--prompt", "prompt.txt"]):
            r = subprocess.run(py(*args), cwd=base, capture_output=True, text=True, encoding="utf-8",
                               errors="replace", env=env, timeout=60)
            assert r.returncode == 0, ANSI.sub("", r.stdout + r.stderr)[-600:]
        assert not os.path.exists(os.path.join(base, "estado", "PAUSA"))
        assert os.path.exists(os.path.join(datos, "estado", "gemini-Z.json"))
        assert os.path.exists(os.path.join(datos, "uso-gemini.csv")) and not os.path.exists(os.path.join(base, "uso-gemini.csv"))
        assert any(f.startswith("gemini-Z-") for f in os.listdir(os.path.join(datos, "logs")))
        r = subprocess.run(py("flujo.py", "revisar"), cwd=base, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", env=env, timeout=60)
        out = ANSI.sub("", r.stdout)
        assert "(FLUJO_DATOS)" in out and "Definir cómo se compila" in out, out
    finally:
        shutil.rmtree(base, ignore_errors=True)
        shutil.rmtree(datos, ignore_errors=True)


def prueba_lanzador_flujo_cmd():
    """flujo.cmd fija FLUJO_DATOS a su carpeta y llama al código: los comandos usan los datos de ese proyecto."""
    base = copia()
    datos = tempfile.mkdtemp(prefix="flujo-prueba-datos-")
    try:
        sys.path.insert(0, RAIZ)
        from harness.comun import ui as ui_copia  # LANZADOR es el mismo texto en la copia
        shutil.copy(os.path.join(base, "config.json"), datos)
        open(os.path.join(datos, "flujo.cmd"), "w", newline="\r\n").write(
            ui_copia.LANZADOR.replace("{codigo}", base))
        r = subprocess.run(["cmd", "/c", os.path.join(datos, "flujo.cmd"), "pausa", "acentos ñ y «comillas»"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", env=ENV, timeout=60)
        assert r.returncode == 0, r.stdout + r.stderr
        t = open(os.path.join(datos, "estado", "PAUSA"), encoding="utf-8").read()
        assert "acentos ñ y «comillas»" in t, t
        assert not os.path.exists(os.path.join(base, "estado", "PAUSA"))
    finally:
        sys.path.remove(base) if base in sys.path else None
        shutil.rmtree(base, ignore_errors=True)
        shutil.rmtree(datos, ignore_errors=True)


def prueba_zip_portatil_se_extrae_y_funciona():
    """«flujo.cmd empaquetar» arma el ZIP; extraído dentro de un proyecto con git, el primer uso crea su configuración
    con ese repo, saca la carpeta de git (solo local) y todo queda dentro de <proyecto>/flujo/."""
    base = copia()
    destino = tempfile.mkdtemp(prefix="flujo-prueba-zip-")
    proyecto = os.path.join(destino, "MiProyecto")
    try:
        os.makedirs(os.path.join(proyecto, ".git"))
        cod, out = correr(base, "flujo.py", "empaquetar", "--sin-pruebas", "--salida", destino)
        assert cod == 0 and "ZIP listo" in out, out
        import zipfile
        zip_path = [os.path.join(destino, f) for f in os.listdir(destino) if f.endswith(".zip")][0]
        with zipfile.ZipFile(zip_path) as z:
            nombres = z.namelist()
            assert "flujo/flujo.cmd" in nombres and "flujo/.portatil" in nombres and "flujo/docs/INSTALAR.md" in nombres
            assert "flujo/config/plugins/caveman/skills/caveman/SKILL.md" in nombres, nombres
            # Ningún dato del proyecto (configuración, base, consumo); el plugin.json de la skill sí va.
            assert not any(n.endswith((".json", ".csv", ".jsonl", ".db")) and "/plugins/" not in n
                           for n in nombres), nombres
            z.extractall(proyecto)
        lanzador = os.path.join(proyecto, "flujo", "flujo.cmd")
        r = subprocess.run(["cmd", "/c", lanzador, "tablero", "revisar"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", env=ENV, timeout=60)
        out = ANSI.sub("", r.stdout + r.stderr)
        assert "Primera vez" in out and "config.json se lee bien" in out, out
        cfg = json.load(open(os.path.join(proyecto, "flujo", "config.json"), encoding="utf-8"))
        assert cfg["repo"] == proyecto and cfg["proyecto"] == "MiProyecto", cfg
        excl = open(os.path.join(proyecto, ".git", "info", "exclude"), encoding="utf-8").read()
        assert "/flujo/" in excl, excl
        r = subprocess.run(["cmd", "/c", lanzador, "pausa"], capture_output=True,
                           text=True, encoding="utf-8", errors="replace", env=ENV, timeout=60)
        assert r.returncode == 0 and os.path.exists(os.path.join(proyecto, "flujo", "estado", "PAUSA")), r.stdout + r.stderr
        r = subprocess.run(["cmd", "/c", lanzador, "revisar"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", env=ENV, timeout=60)
        assert "Primera vez" not in r.stdout + r.stderr  # solo la primera vez
        assert open(os.path.join(proyecto, ".git", "info", "exclude"), encoding="utf-8").read().count("/flujo/") == 1
    finally:
        shutil.rmtree(base, ignore_errors=True)
        shutil.rmtree(destino, ignore_errors=True)


def prueba_limpiar_borra_la_conversacion():
    """«ejecutor --limpiar» borra la conversación de una tarea aceptada y lo deja anotado en su estado."""
    base = copia()
    try:
        cli_falsa(base, 'print("Deleted 1 conversation(s), reclaimed 2.5 MB.")\n')
        json.dump({"bloque": "T9", "conversation_id": "conv-falsa"},
                  open(os.path.join(base, "estado", "gemini-T9.json"), "w", encoding="utf-8"))
        cod, out = correr(base, "ejecutor.py", "--cli", "gemini", "--limpiar", "T9")
        assert cod == 0 and "Deleted" in out, out
        assert estado(base, "gemini-T9")["conversacion_borrada"] is True
        cod, out = correr(base, "ejecutor.py", "--cli", "gemini", "--limpiar", "T9")
        assert "ya estaba borrada" in out, out
    finally:
        shutil.rmtree(base, ignore_errors=True)


# ----------------------------------------------------------------------------------------------- cola y supervisor

def prueba_base_conflictos_recuperacion_y_mudanza():
    """SQLite: archivos que se pisan, recuperar tras un cierre, consumo no reportado, respaldo y mudanza."""
    sys.path.insert(0, RAIZ)
    from harness.nucleo import db
    assert db.conflicto(["src/a.py"], ["src/*.py"]) and db.conflicto(["src"], ["src/b/c.py"])
    assert not db.conflicto(["src/a.py"], ["docs/x.md"]) and db.conflicto([], ["docs/x.md"])
    d = tempfile.mkdtemp(prefix="flujo-db-")
    try:
        b = db.Base(os.path.join(d, "uno", "flujo.db"))
        t1 = b.agregar("uno", archivos=["a/"])
        t2 = b.agregar("dos", archivos=["a/x.py"])
        t3 = b.agregar("tres", archivos=["b/"])
        assert b.siguiente("E1")["id"] == t1
        b.actualizar(t1, estado="corriendo")
        assert b.siguiente("E2")["id"] == t3  # t2 se pisa con t1, que corre
        b.nuevo_intento(t1, "E1", "falso", log=os.path.join(d, "uno", "logs", "x.jsonl"))
        i3 = b.nuevo_intento(t3, "E2", "falso")
        b.cerrar_intento(i3, "SUCCESS", uso={})  # la CLI no informó tokens
        assert b.intentos(t3)[0]["total"] is None and next(x for x in b.consumo() if x["ejecutor"] == "E2")["no_reportados"] == 1
        b.cerrar()                                # «apagón» con t1 corriendo
        b = db.Base(os.path.join(d, "uno", "flujo.db"))
        assert b.recuperar() == 1                 # lo hace el supervisor al arrancar
        assert b.tarea(t1)["estado"] == "pendiente" and b.intentos(t1)[0]["estado"] == "INTERRUMPIDO"
        copia_db = b.respaldar(os.path.join(d, "respaldo.db"))
        b.cerrar()
        os.makedirs(os.path.join(d, "otra"))
        shutil.move(os.path.join(d, "uno", "flujo.db"), os.path.join(d, "otra", "flujo.db"))
        for extra in ("-wal", "-shm"):
            if os.path.exists(os.path.join(d, "uno", "flujo.db" + extra)):
                shutil.move(os.path.join(d, "uno", "flujo.db" + extra), os.path.join(d, "otra", "flujo.db" + extra))
        b = db.Base(os.path.join(d, "otra", "flujo.db"))
        assert [t["id"] for t in b.tareas()] == [t1, t2, t3]
        assert b.intentos(t1)[0]["log"] == os.path.join(d, "otra", "logs", "x.jsonl")  # ruta relativa a la base
        b.cerrar()
        r = db.Base(copia_db)
        assert len(r.tareas()) == 3
        r.cerrar()
    finally:
        shutil.rmtree(d, ignore_errors=True)


def prueba_supervisor_reparte_verifica_reintenta_y_termina():
    """El código coordina: dos ejecutores falsos en sus worktrees, sin tareas en paralelo sobre los mismos
    archivos, verificación del proyecto, máximo 2 reintentos con traspaso, y se detiene sin trabajo."""
    base = copia()
    try:
        repo = os.path.join(base, "repo")
        open(os.path.join(repo, "README.md"), "w").write("proyecto\n")
        open(os.path.join(repo, "check.py"), "w").write(
            "import os, sys\n"
            "for raiz, dirs, archivos in os.walk('.'):\n"
            "    dirs[:] = [x for x in dirs if x != '.git']\n"
            "    for a in archivos:\n"
            "        if open(os.path.join(raiz, a), errors='replace').read().startswith('ROTO'):\n"
            "            print('archivo roto:', a); sys.exit(1)\n"
            "print('1 passed')\n")
        for args in (["init", "-q", "-b", "main"], ["add", "-A"],
                     ["-c", "user.name=p", "-c", "user.email=p@p", "commit", "-qm", "inicio"]):
            subprocess.run(["git", "-C", repo] + args, check=True, capture_output=True)

        def ajustar(c):
            c["repo"] = repo
            c["verificacion"].update(pruebas=[sys.executable, "check.py"], compilar=[], variantes=[], candado="",
                                     interfaz=[])
            c["verificacion"].pop("_nota", None)
            c["supervisor"] = {"ejecutores": [{"nombre": "Falso A", "cli": "falso"}, {"nombre": "Falso B", "cli": "falso"}],
                               "max_intentos": 3, "worktrees": os.path.join(base, "wt")}
            c["limites"] = {"intentos_sin_avance": 0}  # aquí fallan a propósito: la pausa por racha se prueba aparte
        config(base, ajustar)
        tareas = [("uno", "", ["falso/T001.md"]), ("dos", "", ["falso/T002.md"]), ("tres", "", ["falso/T001.md"]),
                  ("rompe", "FALSO: rompe roto.txt", ["roto.txt", "falso/T004.md"]),
                  ("falla", "FALSO: falla\nFALSO: sin-uso", ["x/"])]
        for titulo, desc, archivos in tareas:
            cod, out = correr(base, "supervisor.py", "tarea", titulo, "--desc", desc, "--archivos", *archivos)
            assert cod == 0, out
        # Mismo archivo que T001: sale cuando T001 queda por revisar, desde su rama (sin depender, esperaría el veredicto).
        assert correr(base, "supervisor.py", "dependencias", "T003", "T001")[0] == 0
        cod, out = correr(base, "supervisor.py", "correr", timeout=240)
        assert cod == 0 and "No queda trabajo" in out, out[-1500:]
        import sqlite3
        cx = sqlite3.connect(os.path.join(base, "flujo.db"))
        cx.row_factory = sqlite3.Row
        t = {r["id"]: dict(r) for r in cx.execute("SELECT * FROM tareas")}
        assert [t[x]["estado"] for x in ("T001", "T002", "T003")] == ["por_revisar"] * 3, (t, out[-1500:])
        assert t["T004"]["estado"] == "bloqueada" and t["T004"]["intentos"] == 3, (t["T004"], out[-1500:])
        assert t["T005"]["estado"] == "bloqueada" and t["T005"]["intentos"] == 3, t["T005"]
        it = [dict(r) for r in cx.execute("SELECT * FROM intentos ORDER BY id")]
        uno = next(x for x in it if x["tarea"] == "T001")
        tres = next(x for x in it if x["tarea"] == "T003")
        assert uno["total"] == 1540 and all(x["total"] is None for x in it if x["tarea"] == "T005"), it
        assert tres["inicio"] >= uno["fin"], "T003 y T001 tocan el mismo archivo: no pueden correr a la vez"
        cx.close()
        r = subprocess.run(["git", "-C", repo, "log", "tarea/T001", "-1", "--name-only", "--format=%s"],
                           capture_output=True, text=True)
        assert "T001: uno" in r.stdout and "falso/T001.md" in r.stdout, r.stdout + r.stderr
        prompts = sorted(os.listdir(os.path.join(repo, "Prompts")))
        assert len(prompts) == 3 + 3 + 3, prompts
        p2 = next(x for x in prompts if "T004-2" in x)
        texto = open(os.path.join(repo, "Prompts", p2), encoding="utf-8").read()
        assert "Traspaso del intento 1" in texto and "```text" in texto and "FALLÓ" in texto, texto
        # Auditorías automáticas: una por tarea cerrada, con intentos, consumo, cambios, verificación y entrega.
        auds = sorted(os.listdir(os.path.join(repo, "Auditorias")))
        assert len(auds) == 5 and all(x.startswith("auditoria-") for x in auds), auds
        leer_aud = lambda t: open(os.path.join(repo, "Auditorias", next(x for x in auds if x.endswith(t + ".md"))),
                                  encoding="utf-8").read()  # noqa: E731
        a1 = leer_aud("T001")
        assert "por revisar" in a1 and "falso/T001.md" in a1 and "| 1 | Falso" in a1 and "1 540" in a1, a1
        assert "**DECISIÓN:** cambio mínimo en un archivo." in a1 and "1 passed" in a1, a1
        assert "## Veredicto del orquestador" in a1 and "_Pendiente" in a1, a1
        a4 = leer_aud("T004")
        assert "no aceptada" in a4 and "| 3 | Falso" in a4 and "archivo roto: roto.txt" in a4, a4
        a5 = leer_aud("T005")
        # Según quién quede libre: sin commits, o con el avance guardado porque su worktree pasó a otra tarea.
        assert "no reportado" in a5 and ("Sin commits" in a5 or "WIP T005: avance sin terminar" in a5), a5
        # El veredicto del orquestador se conserva cuando la auditoría se regenera.
        ruta1 = os.path.join(repo, "Auditorias", next(x for x in auds if x.endswith("T001.md")))
        open(ruta1, "w", encoding="utf-8").write(a1.replace("_Pendiente: el orquestador escribe aquí si acepta, pide "
                                                            "corrección o descarta, y por qué._", "Aceptada: bien."))
        cod, out = correr(base, "supervisor.py", "auditoria", "T001")
        assert cod == 0 and "Aceptada: bien." in open(ruta1, encoding="utf-8").read(), out
        # El veredicto se escribe en la auditoría existente (no en otra), acumula y la regenera con el estado nuevo.
        cod, out = correr(base, "supervisor.py", "veredicto", "T002", "corrige", "falta el caso vacío")
        assert cod == 0 and "pide corrección" in out, out
        cod, out = correr(base, "supervisor.py", "veredicto", "T003", "acepta", "cambio correcto")
        assert cod == 0, out
        assert sorted(os.listdir(os.path.join(repo, "Auditorias"))) == auds  # ningún archivo nuevo
        a3 = leer_aud("T003")
        assert "**Estado:** aceptada" in a3 and "**Aceptada**" in a3 and "cambio correcto" in a3, a3
        a2 = leer_aud("T002")
        assert "**Pide corrección**" in a2 and "de vuelta en la cola" in a2, a2
        cx = sqlite3.connect(os.path.join(base, "flujo.db"))
        e2, n2 = cx.execute("SELECT estado, nota FROM tareas WHERE id='T002'").fetchone()
        cx.close()
        assert e2 == "pendiente" and "falta el caso vacío" in n2, (e2, n2)
    finally:
        subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)


def prueba_interfaz_con_ejecutores_falsos():
    """La interfaz (Textual, sin pantalla): reparte con 3 ejecutores falsos, cambia de pestaña con el teclado, agrega
    una tarea desde el diálogo (el supervisor vuelve a arrancar), y al salir no deja ejecutores corriendo."""
    base = copia()
    try:
        driver = os.path.join(base, "pilot.py")
        open(driver, "w", encoding="utf-8").write(r"""
import asyncio, os, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import flujo
datos = flujo.preparar_demo(os.path.join(os.path.dirname(os.path.abspath(__file__)), "demo"))
from harness.interfaz.app import FlujoApp
from textual.widgets import TabbedContent

async def main():
    app = FlujoApp(banner_animado=False)
    async with app.run_test(size=(140, 44)) as pilot:
        t0 = time.time()
        regiones = set()
        while not app.sup.terminado and time.time() - t0 < 150:
            await pilot.pause(0.3)
            regiones.add(tuple(app.query_one(i).region for i in ("#ejecutores", "#resumen", "#parati", "#eventos")))
        assert len(regiones) == 1, regiones  # nada se movió mientras trabajaban
        assert app.sup.terminado, "el supervisor no terminó"
        # Diseño fijo: las secciones del tablero no cambian de lugar ni de tamaño al actualizarse.
        ids = ("#banner", "#ejecutores", "#resumen", "#parati", "#eventos")
        antes = [app.query_one(i).region for i in ids]
        await pilot.pause(1.0)
        assert [app.query_one(i).region for i in ids] == antes
        assert app.query_one("#resumen").region.height == app.query_one("#parati").region.height
        await pilot.press("2"); await pilot.pause(0.3)
        assert app.query_one(TabbedContent).active == "p-ej" and app.sel == 0
        texto = "\n".join(app.seguidores[0].pant.renglones)
        assert "Edita" in texto and "SUCCESS" in texto, texto[-800:]
        for ancho in (48, 30, 140):  # el banner se rehace al ancho real: nunca se parte en dos renglones
            await pilot.resize_terminal(ancho, 44); await pilot.pause(0.4)
            texto = app.query_one("#ej0 #banner-ej").render()
            assert max(len(x) for x in texto.plain.splitlines()) <= ancho, (ancho, texto.plain)
        # Barra de teclas contextual: en Ejecutores se ven [ ] d e; v (veredicto) solo en Auditorías.
        assert app.check_action("ejecutor", (1,)) and app.check_action("detener", ())
        assert not app.check_action("veredicto", ())
        await pilot.press("g"); await pilot.pause(0.3)
        assert type(app.screen).__name__ == "Publicar"
        await pilot.press("escape"); await pilot.pause(0.2)
        # Lecciones: preguntas con opciones, por tecla o con clics; la recomendada va primero y todo queda registrado.
        from harness.nucleo import lecciones as lec
        for i, x in enumerate(("Usa [corchetes] siempre", "La segunda", "La tercera", "La cuarta")):
            lec.anotar_leccion(app.sup.datos, x, f"T00{i + 1}", "Falso A")
        lec.recomendar_leccion(app.sup.datos, 1, "descartar", "solo sirve [aquí]")
        await pilot.press("1"); await pilot.pause(1.0)
        await pilot.click("#parati"); await pilot.pause(0.3)
        assert type(app.screen).__name__ == "PreguntaLeccion"
        op = app.screen.query_one("#opciones")
        assert op.get_option_at_index(0).id == "descartar" and "recomendada" in str(op.get_option_at_index(0).prompt)
        assert "solo sirve [aquí]" in str(app.screen.query_one("#recomendacion").render())
        await pilot.click("#opciones", offset=(5, 0)); await pilot.pause(0.3)  # clic en la primera opción
        await pilot.press("enter"); await pilot.pause(0.3)                     # segunda: aprobar
        await pilot.press("tab", *"Con mis palabras", "enter"); await pilot.pause(0.3)
        await pilot.press("escape"); await pilot.pause(0.3)                    # la cuarta, después
        ls = lec.leer(app.sup.datos)
        assert [x["estado"] for x in ls] == ["-", "x", "x", " "] and ls[2]["redaccion"] == "Con mis palabras", ls
        assert all(x["decision"] for x in ls[:3]) and type(app.screen).__name__ != "PreguntaLeccion"
        await pilot.press("2"); await pilot.pause(0.3)
        await pilot.press("question_mark"); await pilot.pause(0.3)
        assert type(app.screen).__name__ == "Ayuda"
        await pilot.press("escape"); await pilot.pause(0.2)
        assert type(app.screen).__name__ != "Ayuda"
        # Cambiar de ejecutor sin clics: ] y [ recorren la lista (y dan la vuelta), sin salir de la pestaña.
        await pilot.press("right_square_bracket"); await pilot.pause(0.2)
        assert app.sel == 1 and app.query_one("#ej-switch").current == "ej1"
        await pilot.press("left_square_bracket", "left_square_bracket"); await pilot.pause(0.2)
        assert app.sel == (1 - 2) % len(app.seguidores) and app.query_one(TabbedContent).active == "p-ej"
        assert app.seguidores[-1].slot.cli == "mecanico"  # el mecánico tiene su lugar en la lista
        # Angosto: la lista se vuelve un selector de una línea; ancho: vuelve la lista.
        await pilot.resize_terminal(80, 44); await pilot.pause(0.4)
        assert not app.query_one("#ej-lista").display and app.query_one("#ej-selector").display
        await pilot.resize_terminal(140, 44); await pilot.pause(0.4)
        assert app.query_one("#ej-lista").display and not app.query_one("#ej-selector").display
        await pilot.press("tab"); await pilot.pause(0.2)
        assert app.query_one(TabbedContent).active == "p-cola"
        estados = {t["id"]: t["estado"] for t in app.sup.db.tareas()}
        assert list(estados.values()).count("por_revisar") == 4, estados
        assert estados["T005"] == estados["T006"] == "bloqueada", estados
        # Reasignar desde la interfaz (tecla e) una tarea bloqueada elegida en Cola.
        await pilot.press("3"); await pilot.pause(0.3)
        from textual.widgets import DataTable
        tabla = app.query_one("#cola", DataTable)
        fila = [tabla.get_row_at(i)[0] for i in range(tabla.row_count)].index("T005")
        tabla.move_cursor(row=fila)
        await pilot.press("e"); await pilot.pause(0.3)
        await pilot.press("down", "down", "enter"); await pilot.pause(0.3)
        t5 = app.sup.db.tarea("T005")
        assert t5["ejecutor"] == "Falso C" and t5["estado"] in ("pendiente", "corriendo"), t5
        await pilot.press("a"); await pilot.pause(0.3)
        await pilot.press(*"Desde la interfaz"); await pilot.press("enter")
        t0 = time.time()
        # T005 vuelve a correr en Falso C (rompe las pruebas: queda bloqueada otra vez) y T007 se completa.
        while not (app.sup.db.tarea("T007") and app.sup.db.tarea("T007")["estado"] == "por_revisar"
                   and app.sup.db.tarea("T005")["estado"] == "bloqueada" and not app.sup.ocupados()):
            assert time.time() - t0 < 90, (app.sup.db.tarea("T005"), app.sup.db.tarea("T007"))
            await pilot.pause(0.3)
        assert [i["ejecutor"] for i in app.sup.db.intentos("T005")][-1] == "Falso C"
        # Pestaña Auditorías: lista las tareas cerradas y el veredicto con v se escribe en la auditoría existente.
        await pilot.press("4"); await pilot.pause(1.0)
        lista = app.query_one("#aud-lista", DataTable)
        assert app.query_one(TabbedContent).active == "p-aud" and lista.row_count >= 5, lista.row_count
        assert app.check_action("veredicto", ()) and not app.check_action("ejecutor", (1,))
        tid = lista.get_row_at(0)[0]
        await pilot.press("v"); await pilot.pause(0.3)
        await pilot.press(*"bien"); await pilot.press("enter"); await pilot.pause(0.2)
        await pilot.press("enter"); await pilot.pause(0.8)
        assert app.sup.db.tarea(tid)["estado"] == "aceptada", app.sup.db.tarea(tid)
        # Tecla n: suma un ejecutor (falso, el último de la lista). Se guarda en config.json y la actualización en
        # caliente reinicia la interfaz (flujo.py la vuelve a lanzar) tras validar con la autoprueba.
        await pilot.press("n"); await pilot.pause(0.3)
        await pilot.press(*"Falso D"); await pilot.press("enter", "enter"); await pilot.pause(0.2)
        await pilot.press("end", "enter"); await pilot.pause(0.5)
        import json as _json
        cfg = _json.load(open(os.path.join(datos, "config.json"), encoding="utf-8"))
        assert [x["nombre"] for x in cfg["supervisor"]["ejecutores"]][-1] == "Falso D", cfg["supervisor"]
        t0 = time.time()
        while app.return_code is None:
            assert time.time() - t0 < 120, ("la interfaz no se reinició con el código nuevo",
                                            [e["texto"] for e in app.sup.db.eventos(0, 500)
                                             if e["tipo"] in ("error", "actualizacion")], app.vig.cambiados())
            await pilot.pause(0.3)
    assert app.return_code == 75 and not app.sup.ocupados(), app.return_code
    print("interfaz ok", datos)

asyncio.run(main())
""")
        cod, out = correr(base, "pilot.py", timeout=300)
        assert cod == 0 and "interfaz ok" in out, out[-2500:]
    finally:
        shutil.rmtree(base, ignore_errors=True)


def prueba_escribir_la_tarea_la_asigna_y_emergencia_por_cuota():
    """Un solo paso: el orquestador deja la tarea en entrada/ con su ejecutor y el harness la lanza. Si ese ejecutor
    se queda sin cuota a mitad, el avance se guarda en la rama y otro ejecutor la termina sin gastar un intento."""
    base = copia()
    try:
        repo = os.path.join(base, "repo")
        open(os.path.join(repo, "check.py"), "w").write("print('1 passed')\n")
        for args in (["init", "-q", "-b", "main"], ["add", "-A"],
                     ["-c", "user.name=p", "-c", "user.email=p@p", "commit", "-qm", "inicio"]):
            subprocess.run(["git", "-C", repo] + args, check=True, capture_output=True)

        def ajustar(c):
            c["repo"] = repo
            c["verificacion"].update(pruebas=[sys.executable, "check.py"], compilar=[], variantes=[], candado="",
                                     interfaz=[])
            c["supervisor"] = {"ejecutores": [{"nombre": "Falso A", "cli": "falso"}, {"nombre": "Falso B", "cli": "falso"}],
                               "worktrees": os.path.join(base, "wt"), "espera_cuota_min": 60}
        config(base, ajustar)
        entrada = os.path.join(base, "entrada")
        os.makedirs(entrada)
        tareas = {
            "01.md": "# Uno\n- Ejecutor: falso b\n- Archivos: falso/T001.md\n```text\nhaz uno\n```\n",
            "02.md": ("# Dos\n- Ejecutor: Falso A\n- Modelo: falso-2\n- Archivos: falso/T002.md\n"
                      "```text\nFALSO: sin-cuota Falso A\nhaz dos\n```\n"),
            "03.md": "# Sin prompt\n- Ejecutor: Falso A\n",
            "04.md": "# Ejecutor raro\n- Ejecutor: Nadie\n```text\nx\n```\n",
        }
        for i, (nombre, texto) in enumerate(tareas.items()):
            open(os.path.join(entrada, nombre), "w", encoding="utf-8").write(texto)
            os.utime(os.path.join(entrada, nombre), (time.time() + i, time.time() + i))
        cod, out = correr(base, "supervisor.py", "correr", timeout=240)
        assert cod == 0 and "No queda trabajo" in out, out[-2000:]
        assert "pasa a Falso B" in out, out[-2000:]
        import sqlite3
        cx = sqlite3.connect(os.path.join(base, "flujo.db"))
        cx.row_factory = sqlite3.Row
        t = {r["id"]: dict(r) for r in cx.execute("SELECT * FROM tareas")}
        assert set(t) == {"T001", "T002"}, t
        assert t["T001"]["ejecutor"] == "Falso B" and t["T001"]["estado"] == "por_revisar", t["T001"]
        assert t["T002"]["estado"] == "por_revisar" and t["T002"]["ejecutor"] == "Falso B", (t["T002"], out[-1500:])
        assert t["T002"]["max_intentos"] == 4, t["T002"]  # la emergencia no gasta un intento
        it = [dict(r) for r in cx.execute("SELECT * FROM intentos WHERE tarea='T002' ORDER BY id")]
        assert [(x["ejecutor"], x["estado"]) for x in it] == [("Falso A", "CUOTA"), ("Falso B", "SUCCESS")], it
        assert it[0]["modelo"] == "falso-2" and it[1]["modelo"] == "falso-2", it
        assert float(cx.execute("SELECT valor FROM meta WHERE clave='sin_cuota:Falso A'").fetchone()[0]) > time.time()
        cx.close()
        r = subprocess.run(["git", "-C", repo, "log", "tarea/T002", "--format=%s"], capture_output=True, text=True)
        assert "WIP T002" in r.stdout and "T002: Dos" in r.stdout, r.stdout
        r = subprocess.run(["git", "-C", repo, "show", "tarea/T002:falso/T002.md"], capture_output=True, text=True)
        assert r.stdout.count("T002: cambio") == 2, r.stdout  # el avance de A más el de B
        rech = sorted(os.listdir(os.path.join(entrada, "rechazadas")))
        assert rech == ["03.md", "03.md.error.txt", "04.md", "04.md.error.txt"], rech
        assert "no hay un ejecutor «Nadie»" in open(os.path.join(entrada, "rechazadas", "04.md.error.txt"), encoding="utf-8").read()
        assert len(os.listdir(os.path.join(entrada, "procesadas"))) == 2
        prompt = next(x for x in os.listdir(os.path.join(repo, "Prompts")) if x.endswith("T002.md"))
        texto = open(os.path.join(repo, "Prompts", prompt), encoding="utf-8").read()
        assert "asignada por el orquestador a Falso A" in texto and "Modelo: falso-2" in texto, texto
        cod, out = correr(base, "supervisor.py", "reactivar", "falso a")
        assert cod == 0 and "Falso A vuelve" in out, out
        cod, out = correr(base, "supervisor.py", "tarea", "x", "--ejecutor", "Nadie")
        assert cod != 0 and "no hay un ejecutor" in out, out
    finally:
        subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)


def prueba_reasignar_en_emergencia_con_la_tarea_corriendo():
    """El orquestador pide con un comando que una tarea en curso pase a otro ejecutor: se detiene limpio, su avance va
    a un commit provisional, el otro la termina, no gasta un intento y el primero sigue disponible."""
    base = copia()
    proc = None
    try:
        repo = os.path.join(base, "repo")
        open(os.path.join(repo, "check.py"), "w").write("print('1 passed')\n")
        for args in (["init", "-q", "-b", "main"], ["add", "-A"],
                     ["-c", "user.name=p", "-c", "user.email=p@p", "commit", "-qm", "inicio"]):
            subprocess.run(["git", "-C", repo] + args, check=True, capture_output=True)

        def ajustar(c):
            c["repo"] = repo
            c["verificacion"].update(pruebas=[sys.executable, "check.py"], compilar=[], variantes=[], candado="",
                                     interfaz=[])
            c["supervisor"] = {"ejecutores": [{"nombre": "Falso A", "cli": "falso"}, {"nombre": "Falso B", "cli": "falso"}],
                               "worktrees": os.path.join(base, "wt")}
        config(base, ajustar)
        os.makedirs(os.path.join(base, "entrada"))
        open(os.path.join(base, "entrada", "t.md"), "w", encoding="utf-8").write(
            "# Larga\n- Ejecutor: Falso A\n- Archivos: falso/T001.md\n```text\nFALSO: lento 40 Falso A\nhaz algo\n```\n")
        proc = subprocess.Popen(py("supervisor.py", "correr"), cwd=base, env=ENV, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
        t0 = time.time()
        while True:  # espera a que Falso A haya editado y esté en su «proceso largo»
            assert time.time() - t0 < 60, "Falso A no llegó a trabajar"
            logs = [x for x in os.listdir(os.path.join(base, "logs")) if x.startswith("falso-T001-1")] \
                if os.path.isdir(os.path.join(base, "logs")) else []
            if logs and "proceso largo" in open(os.path.join(base, "logs", logs[0]), encoding="utf-8").read():
                break
            time.sleep(0.3)
        cod, out = correr(base, "supervisor.py", "asignar", "T001", "falso b", "va lento")
        assert cod == 0 and "emergencia pedida" in out, out
        salida, _ = proc.communicate(timeout=120)
        assert "pasa a Falso B con el avance de Falso A" in salida and "No queda trabajo" in salida, salida[-1500:]
        import sqlite3
        cx = sqlite3.connect(os.path.join(base, "flujo.db"))
        cx.row_factory = sqlite3.Row
        t = dict(cx.execute("SELECT * FROM tareas WHERE id='T001'").fetchone())
        assert t["estado"] == "por_revisar" and t["ejecutor"] == "Falso B" and t["max_intentos"] == 4, t
        it = [(r["ejecutor"], r["estado"]) for r in cx.execute("SELECT * FROM intentos ORDER BY id")]
        assert it == [("Falso A", "DETENIDO"), ("Falso B", "SUCCESS")], it
        assert cx.execute("SELECT valor FROM meta WHERE clave LIKE 'sin_cuota:%'").fetchone() is None
        assert cx.execute("SELECT valor FROM meta WHERE clave LIKE 'pedido_reasignar:%'").fetchone() is None
        cx.close()
        r = subprocess.run(["git", "-C", repo, "log", "tarea/T001", "--format=%s"], capture_output=True, text=True)
        assert "WIP T001: avance de Falso A antes de reasignarla (va lento)" in r.stdout, r.stdout
        r = subprocess.run(["git", "-C", repo, "show", "tarea/T001:falso/T001.md"], capture_output=True, text=True)
        assert r.stdout.count("T001: cambio") == 2, r.stdout
        cod, out = correr(base, "supervisor.py", "asignar", "T001", "Falso A")
        assert cod != 0 and "ya está por revisar" in out, out
    finally:
        if proc and proc.poll() is None:
            proc.kill()
        subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)


def proyecto_con_dos_falsos(base, tarea_md):
    """Repo con pruebas que pasan, dos ejecutores falsos y una tarea escrita en entrada/."""
    repo = os.path.join(base, "repo")
    open(os.path.join(repo, "check.py"), "w").write("print('1 passed')\n")
    for args in (["init", "-q", "-b", "main"], ["add", "-A"],
                 ["-c", "user.name=p", "-c", "user.email=p@p", "commit", "-qm", "inicio"]):
        subprocess.run(["git", "-C", repo] + args, check=True, capture_output=True)

    def ajustar(c):
        c["repo"] = repo
        c["verificacion"].update(pruebas=[sys.executable, "check.py"], compilar=[], variantes=[], candado="", interfaz=[])
        c["supervisor"] = {"ejecutores": [{"nombre": "Falso A", "cli": "falso"}, {"nombre": "Falso B", "cli": "falso"}],
                           "worktrees": os.path.join(base, "wt")}
    config(base, ajustar)
    os.makedirs(os.path.join(base, "entrada"), exist_ok=True)
    open(os.path.join(base, "entrada", "t.md"), "w", encoding="utf-8").write(tarea_md)
    return repo


def esperar_log(base, prefijo, texto, limite=60):
    t0 = time.time()
    while time.time() - t0 < limite:
        carpeta = os.path.join(base, "logs")
        for x in (os.listdir(carpeta) if os.path.isdir(carpeta) else []):
            if x.startswith(prefijo) and x.endswith(".jsonl") and texto in open(os.path.join(carpeta, x), encoding="utf-8").read():
                return
        time.sleep(0.3)
    raise AssertionError(f"no apareció «{texto}» en logs/{prefijo}*")


def esperar_evento(base, texto, limite=60):
    import sqlite3
    t0 = time.time()
    while time.time() - t0 < limite:
        try:
            cx = sqlite3.connect(os.path.join(base, "flujo.db"))
            hay = [r[0] for r in cx.execute("SELECT texto FROM eventos") if texto in r[0]]
            cx.close()
            if hay:
                return hay[-1]
        except sqlite3.Error:
            pass
        time.sleep(0.3)
    raise AssertionError(f"no llegó el evento «{texto}»")


def prueba_supervisor_retoma_turnos_tras_reiniciarse():
    """Si el supervisor se cierra con un ejecutor trabajando, el siguiente lo retoma (no relanza ni gasta intento)."""
    base = copia()
    p1 = p2 = None
    try:
        proyecto_con_dos_falsos(base, "# Larga\n- Ejecutor: Falso A\n- Archivos: falso/T001.md\n"
                                             "```text\nFALSO: lento 8\nhaz algo\n```\n")
        p1 = subprocess.Popen(py("supervisor.py", "correr"), cwd=base, env=ENV,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        esperar_log(base, "falso-T001-1", "proceso largo")
        p1.kill()                                    # el supervisor «se cae»; el ejecutor sigue
        p1.wait()
        p2 = subprocess.run(py("supervisor.py", "correr"), cwd=base, env=ENV, capture_output=True,
                            text=True, encoding="utf-8", errors="replace", timeout=120)
        assert "Falso A: retoma T001" in p2.stdout and "No queda trabajo" in p2.stdout, p2.stdout[-1500:]
        import sqlite3
        cx = sqlite3.connect(os.path.join(base, "flujo.db"))
        it = [r[0] for r in cx.execute("SELECT estado FROM intentos")]
        est = cx.execute("SELECT estado FROM tareas WHERE id='T001'").fetchone()[0]
        cx.close()
        assert it == ["SUCCESS"] and est == "por_revisar", (it, est, p2.stdout[-800:])
    finally:
        if p1 and p1.poll() is None:
            p1.kill()
        subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)


def prueba_actualizacion_en_caliente():
    """Con un ejecutor trabajando: código roto -> se avisa y sigue la versión que corre; código bueno -> se valida,
    flujo.py relanza el supervisor, que retoma al ejecutor; la tarea termina con un solo intento."""
    base = copia()
    proc = None
    try:
        proyecto_con_dos_falsos(base, "# Larga\n- Ejecutor: Falso A\n- Archivos: falso/T001.md\n"
                                      "```text\nFALSO: lento 30\nhaz algo\n```\n")
        proc = subprocess.Popen(py("flujo.py", "correr"), cwd=base, env=ENV, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
        esperar_log(base, "falso-T001-1", "proceso largo")
        estilo_py = os.path.join(base, "harness", "comun", "estilo.py")
        original = open(estilo_py, encoding="utf-8").read()
        open(estilo_py, "w", encoding="utf-8").write(original + "\ndef roto(:\n")
        esperar_evento(base, "Código nuevo con error", 30)
        open(estilo_py, "w", encoding="utf-8").write(original + "\n# arreglado\n")
        esperar_evento(base, "Harness actualizado (estilo.py)", 60)
        salida, _ = proc.communicate(timeout=120)
        assert "se reinicia con el código nuevo" in salida and "Falso A: retoma T001" in salida, salida[-1500:]
        assert "No queda trabajo" in salida, salida[-1500:]
        import sqlite3
        cx = sqlite3.connect(os.path.join(base, "flujo.db"))
        it = [r[0] for r in cx.execute("SELECT estado FROM intentos")]
        cx.close()
        assert it == ["SUCCESS"], (it, salida[-1000:])
    finally:
        if proc and proc.poll() is None:
            proc.kill()
        subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)


def proyecto_con_limites(base, ejecutores, limites, tareas, max_intentos=3):
    """Repo con pruebas que fallan si algún archivo empieza por ROTO, ejecutores falsos, límites y tareas en entrada/."""
    repo = os.path.join(base, "repo")
    open(os.path.join(repo, "check.py"), "w").write(
        "import os, sys\nfor r, ds, fs in os.walk('.'):\n    ds[:] = [x for x in ds if x != '.git']\n"
        "    for f in fs:\n        if open(os.path.join(r, f), errors='replace').read().startswith('ROTO'):\n"
        "            print('FAILED', f); sys.exit(1)\nprint('1 passed')\n")
    for args in (["init", "-q", "-b", "main"], ["add", "-A"],
                 ["-c", "user.name=p", "-c", "user.email=p@p", "commit", "-qm", "inicio"]):
        subprocess.run(["git", "-C", repo] + args, check=True, capture_output=True)

    def ajustar(c):
        c["repo"] = repo
        c["verificacion"].update(pruebas=[sys.executable, "check.py"], compilar=[], variantes=[], candado="", interfaz=[])
        c["supervisor"] = {"ejecutores": [{"nombre": n, "cli": "falso"} for n in ejecutores],
                           "worktrees": os.path.join(base, "wt"), "max_intentos": max_intentos}
        c["limites"] = limites
    config(base, ajustar)
    os.makedirs(os.path.join(base, "entrada"), exist_ok=True)
    for i, (titulo, prompt, archivos) in enumerate(tareas):
        p = os.path.join(base, "entrada", f"{i:02d}.md")
        open(p, "w", encoding="utf-8").write(f"# {titulo}\n- Archivos: {' '.join(archivos)}\n```text\n{prompt}\n```\n")
        os.utime(p, (time.time() + i, time.time() + i))
    return repo


def prueba_sin_pruebas_no_se_lanza_la_ia():
    """Sin verificacion.pruebas no se acepta nada: la tarea de IA se bloquea antes de lanzarla (no gasta el turno), y
    revisar avisa del mecánico sin lista de permitidos."""
    base = copia()
    try:
        proyecto_con_limites(base, ["Falso A"], {}, [("Uno", "uno", ["falso/T001.md"])])
        config(base, lambda c: (c["verificacion"].update(pruebas=[]),
                                c["supervisor"]["ejecutores"].append({"nombre": "Mecánico", "cli": "mecanico"})))
        cod, out = correr(base, "supervisor.py", "correr", timeout=120)
        t = leer_base(base, "SELECT estado, nota FROM tareas WHERE id='T001'")[0]
        assert t["estado"] == "bloqueada" and "no define verificacion.pruebas" in t["nota"], t
        assert leer_base(base, "SELECT COUNT(*) n FROM intentos")[0]["n"] == 0  # nunca se lanzó
        cod, out = correr(base, "flujo.py", "revisar")
        assert "mecanico.permitidos" in out, out
    finally:
        shutil.rmtree(base, ignore_errors=True)


def prueba_cuota_por_proveedor_espera_y_sigue_sola():
    """Sin cuota: la hora de vuelta sale de lo que dijo la CLI, el corte alcanza a los ejecutores del mismo proveedor y,
    sin nadie más con cuota, la tarea no se bloquea: espera y sigue sola. «cuota» y «pendientes» lo muestran."""
    base = copia()
    p = None
    try:
        proyecto_con_limites(base, ["Falso A", "Falso B"], {"intentos_sin_avance": 0},
                             [("Uno", "FALSO: sin-cuota Falso A\nFALSO: cuota-vuelve 30\nuno", ["falso/T001.md"])])
        config(base, lambda c: [x.update(proveedor="cuenta-1") for x in c["supervisor"]["ejecutores"]])
        txt = open(os.path.join(base, "entrada", "00.md"), encoding="utf-8").read()
        open(os.path.join(base, "entrada", "00.md"), "w", encoding="utf-8").write(
            txt.replace("# Uno\n", "# Uno\n- Ejecutor: Falso A\n"))
        p = subprocess.Popen(py("supervisor.py", "correr"), cwd=base, env=ENV, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
        assert esperar_evento(base, "espera y sigue sola", 60), leer_base(base, "SELECT texto FROM eventos")[-5:]
        t = leer_base(base, "SELECT estado, ejecutor, nota FROM tareas WHERE id='T001'")[0]
        assert t["estado"] == "pendiente" and t["ejecutor"] == "Falso A" and t["nota"].startswith("espera cuota"), t
        meta = {r["clave"]: r["valor"] for r in leer_base(base, "SELECT clave, valor FROM meta")}
        a, b = float(meta["sin_cuota:Falso A"]), float(meta["sin_cuota:Falso B"])  # B también: mismo proveedor
        assert abs(a - b) < 1 and 25 * 60 < a - time.time() < 31 * 60, (a - time.time())
        assert json.loads(meta["corte:Falso A"])["informado"] is True
        cod, out = correr(base, "flujo.py", "cuota")
        assert "Falso A: sin cuota hasta" in out and "lo dijo la CLI" in out and "proveedor cuenta-1" in out, out
        cod, out = correr(base, "flujo.py", "pendientes")
        assert "ESPERAN CUOTA (1)" in out and "T001" in out, out
    finally:
        if p:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)


def prueba_orquestador_autonomo_hook_y_esperar():
    """Al orquestador se le llama solo cuando hay algo suyo (una auditoría por revisar, una tarea que terminó
    bloqueada): el hook de fin de turno lo retiene entonces, y nunca con la cola vacía ni mientras el supervisor
    trabaja. El despertador asíncrono espera sin gastar tokens y lo despierta (código 2) cuando una tarea termina; sin
    trabajo en curso, o con otro esperando, no hace nada. El instalador deja los dos hooks sin tocar lo demás."""
    base = copia()
    try:
        sys.path.insert(0, RAIZ)
        from harness.nucleo import db as dbmod
        repo = os.path.join(base, "repo")
        subprocess.run(["git", "init", "-q", repo], check=True, capture_output=True)
        config(base, lambda c: c.update(repo=repo))
        script = os.path.join(base, "flujo.py")

        def hook(evento=None, *extra):
            r = subprocess.run(py(script, "hook-orquestador", *extra, "--datos", base), cwd=repo, env=ENV,
                               input=json.dumps(evento or {"hook_event_name": "Stop"}), capture_output=True,
                               text=True, encoding="utf-8", errors="replace", timeout=60)
            assert r.returncode == 0, r.stderr
            return json.loads(r.stdout)["reason"] if r.stdout.strip() else ""

        assert hook() == ""  # sin base todavía: nada que hacer
        b = dbmod.abrir(base)
        assert hook() == ""  # cola vacía: no se le llama
        t1 = b.agregar("Uno", "x")
        assert hook() == ""  # una tarea en cola o corriendo: tampoco
        b.actualizar(t1, estado="por_revisar")
        razon = hook()
        assert "sin preguntar" in razon and t1 in razon and "veredicto" in razon, razon
        assert hook({"hook_event_name": "Stop", "stop_hook_active": True}) == ""  # segunda vuelta: lo deja ir
        open(os.path.join(base, "estado", "PAUSA"), "w").write("pausa")
        assert hook() == ""
        os.remove(os.path.join(base, "estado", "PAUSA"))
        b.actualizar(t1, estado="aceptada")
        assert hook() == ""  # todo cerrado: no se le llama para planear
        t2 = b.agregar("Dos", "y")
        b.actualizar(t2, estado="bloqueada", nota="algo")
        assert t2 in hook()
        assert hook() == ""  # una bloqueada se avisa una vez
        # Despertador: sin trabajo en curso no espera ni despierta.
        desp = lambda: subprocess.Popen(py(script, "hook-orquestador", "--despertar", "--datos", base), cwd=repo,  # noqa: E731
                                        env=ENV, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                        text=True, encoding="utf-8", errors="replace")
        p = desp()
        p.communicate("{}", timeout=30)
        assert p.returncode == 0
        # Con trabajo en curso, espera y despierta cuando la tarea termina.
        t3 = b.agregar("Tres", "z")
        b.actualizar(t3, estado="corriendo")
        p = desp()
        p.stdin.write("{}")
        p.stdin.close()
        time.sleep(3)
        assert p.poll() is None and os.path.exists(os.path.join(base, "estado", "esperando.json"))
        otro = desp()  # ya hay uno esperando: este termina enseguida
        otro.communicate("{}", timeout=30)
        assert otro.returncode == 0
        b.actualizar(t3, estado="por_revisar")
        p.wait(timeout=30)
        err = p.stderr.read()
        assert p.returncode == 2 and t3 in err and "sin preguntar" in err, (p.returncode, err)
        assert not os.path.exists(os.path.join(base, "estado", "esperando.json"))
        b.cerrar()
        # Instalador: conserva lo que había, deja los dos hooks una sola vez y saca el archivo de git.
        ses = os.path.join(base, "sesion")
        subprocess.run(["git", "init", "-q", ses], check=True, capture_output=True)
        os.makedirs(os.path.join(ses, ".claude"))
        json.dump({"permissions": {"allow": ["Bash(ls)"]},
                   "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo otro"}]}]}},
                  open(os.path.join(ses, ".claude", "settings.local.json"), "w"))
        for _ in range(2):
            cod, out = correr(base, "flujo.py", "orquestador", "--instalar", "--carpeta", ses)
            assert cod == 0 and "Hook del orquestador" in out, out
        a = json.load(open(os.path.join(ses, ".claude", "settings.local.json"), encoding="utf-8"))
        stop = [h["command"] for g in a["hooks"]["Stop"] for h in g["hooks"]]
        post = [h for g in a["hooks"]["PostToolUse"] for h in g["hooks"]]
        assert a["permissions"] == {"allow": ["Bash(ls)"]} and stop[0] == "echo otro", a
        assert sum("hook-orquestador" in c for c in stop) == 1 and len(post) == 1, a["hooks"]
        assert post[0]["asyncRewake"] is True and "--despertar" in post[0]["command"], post
        assert "/.claude/settings.local.json" in open(os.path.join(ses, ".git", "info", "exclude")).read()
        cod, out = correr(base, "flujo.py", "revisar")
        assert "orquestador autónomo: hook en" in out, out
    finally:
        shutil.rmtree(base, ignore_errors=True)


def prueba_tanda_cuando_se_llama_al_orquestador():
    """Con «orquestador.tanda», se le llama al juntarse N entregas, al vencer la espera, si nada puede seguir, antes del
    cierre o por algo urgente. Lo avisado no cuenta para la siguiente. Sin configurarla, una llamada por entrega."""
    base = copia()
    try:
        sys.path.insert(0, RAIZ)
        from harness.nucleo import db as dbmod
        from harness.nucleo import tanda
        repo = os.path.join(base, "repo")
        repo_git(base)
        config(base, lambda c: c.update(repo=repo, horario={}))
        b = dbmod.abrir(base)
        cfg = {"repo": repo, "horario": {}, "orquestador": {"tanda": {"entregas": 3}}}
        con = lambda **k: {**cfg, "orquestador": {"tanda": {"entregas": 3, **k}}}  # noqa: E731
        viva = b.agregar("Sigue corriendo", "x", ["z.txt"])
        b.actualizar(viva, estado="corriendo")
        ids = [b.agregar(f"Tarea {i}", "x", [f"{i}.txt"]) for i in range(3)]
        b.actualizar(ids[0], estado="por_revisar")
        assert tanda.motivo(b, {"repo": repo}) and not tanda.motivo(b, cfg)  # por omisión, cada entrega
        assert "esperó" in tanda.motivo(b, cfg, ahora=time.time() + 46 * 60)
        assert not tanda.motivo(b, con(espera_max_min=90), ahora=time.time() + 46 * 60)
        assert tanda.avance(b, cfg).startswith("1 de 3 por revisar") and not tanda.avance(b, {})
        # Antes del cierre nocturno, lo que haya; en un satélite ese horario no existe.
        ya = datetime.datetime.now()
        h = {"cierre_desde": f"{ya + datetime.timedelta(minutes=10):%H:%M}",
             "red_seguridad_hasta": f"{ya + datetime.timedelta(hours=3):%H:%M}"}
        assert "cierre" in tanda.motivo(b, {**cfg, "horario": h})
        assert not tanda.motivo(b, {**cfg, "horario": h, "rol": "satelite"})
        # Nada puede seguir: lo que queda en la cola pisa archivos con la que espera el veredicto.
        b.actualizar(viva, estado="aceptada")
        for x in ids[1:]:
            b.actualizar(x, estado="cancelada")
        frenada = b.agregar("Pisa la 0", "x", ["0.txt"])
        assert "nada puede seguir" in tanda.motivo(b, cfg) and not tanda.motivo(b, con(al_vaciarse=False))
        libre = b.agregar("Puede salir", "x", ["otro.txt"])
        assert not tanda.motivo(b, cfg)
        # Lo urgente, al momento; sin urgentes, cuenta como una entrega más.
        b.actualizar(libre, estado="bloqueada", nota="se trabó")
        sigue = b.agregar("Otra libre", "x", ["otro2.txt"])
        assert "urgente" in tanda.motivo(b, cfg) and not tanda.motivo(b, con(urgentes=False))
        assert "completa (2 de 2)" in tanda.motivo(b, con(entregas=2, urgentes=False))
        b.actualizar(libre, estado="aceptada")
        b.poner_meta(f"publicar_pendiente:{libre}", "rechazado por el remoto")
        assert "sin publicar" in tanda.motivo(b, cfg)
        b.borrar_meta(f"publicar_pendiente:{libre}")
        # Una caída del supervisor: sin latido y con trabajo que podía seguir; no si lo cerró el usuario o está en pausa.
        from harness.hooks import orquestador
        assert not orquestador._supervisor_caido(b, {**cfg, "x": b.poner_meta("supervisor_latido", time.time())})
        b.poner_meta("supervisor_latido", time.time() - 300)
        assert orquestador._supervisor_caido(b, cfg)
        b.poner_meta("pausa", "1")
        assert not orquestador._supervisor_caido(b, cfg)
        b.poner_meta("pausa", "0")
        b.poner_meta("supervisor_cerrado", time.time() - 299)
        assert not orquestador._supervisor_caido(b, cfg)
        # Valores que no sirven: rige el de por omisión y «revisar» los marca.
        mala = con(entregas=0, espera_max_min="mucho", otra=1)
        assert tanda.leer(mala) == tanda.POR_OMISION and len(tanda.malos(mala)) == 3
        # El comando la cambia sin perder la carpeta de la sesión, y reinstalar los hooks no pierde la tanda.
        config(base, lambda c: c.update(orquestador={"carpeta": "C:/sesion"}))
        cod, out = correr(base, "flujo.py", "tanda", "3", "--espera", "30")
        assert cod == 0 and "cada 3 entregas" in out and "30 min" in out and "1 de 3 por revisar" in out, out
        assert json.load(open(os.path.join(base, "config.json"), encoding="utf-8"))["orquestador"] == {
            "carpeta": "C:/sesion", "tanda": {"entregas": 3, "espera_max_min": 30}}
        cod, out = correr(base, "flujo.py", "tanda", "0")
        assert cod != 0 and "mínimo" in out, out
        ses = os.path.join(base, "sesion")
        os.makedirs(ses)
        cod, out = correr(base, "flujo.py", "orquestador", "--instalar", "--carpeta", ses)
        assert cod == 0 and json.load(open(os.path.join(base, "config.json"), encoding="utf-8"))["orquestador"]["tanda"] == {
            "entregas": 3, "espera_max_min": 30}, out
        # Los dos hooks siguen la regla: con una de tres, el de fin de turno lo deja ir y el despertador espera.
        script = os.path.join(base, "flujo.py")

        def stop():
            r = subprocess.run(py(script, "hook-orquestador", "--datos", base), cwd=repo, env=ENV, input="{}",
                               capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
            assert r.returncode == 0, r.stderr
            return json.loads(r.stdout)["reason"] if r.stdout.strip() else ""
        assert stop() == ""
        cod, out = correr(base, "flujo.py", "pendientes")
        assert "tanda a medias (1 de 3" in out, out
        desp = subprocess.Popen(py(script, "hook-orquestador", "--despertar", "--datos", base), cwd=repo, env=ENV,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                encoding="utf-8", errors="replace")
        desp.stdin.write("{}")
        desp.stdin.close()
        it = b.nuevo_intento(sigue, "Falso", "falso")
        b.cerrar_intento(it, "OK", verificacion="OK\n- pruebas: código 0 · 12 passed", negados=[{"accion": "npm install"}])
        b.poner_entrega(it, {"decision": "x", "duda": "¿va en la raíz?", "pendiente": "ninguno"})
        b.actualizar(sigue, estado="por_revisar")
        b.agregar("Relleno", "x", ["otro3.txt"])  # sigue habiendo trabajo que puede salir
        time.sleep(7)
        assert desp.poll() is None, desp.stderr.read()
        cod, out = correr(base, "flujo.py", "tanda", "2")  # en caliente: rige para el que ya espera
        assert cod == 0, out
        desp.wait(timeout=40)
        err = desp.stderr.read()
        assert desp.returncode == 2 and "2 de 2" in err and ids[0] in err and sigue in err, err
        assert "12 passed" in err and "npm install" in err and "DUDA: ¿va en la raíz?" in err and "PENDIENTE" not in err, err
        # Avisadas: ya no cuentan para la próxima tanda, pero siguen siendo suyas hasta el veredicto.
        assert not tanda.motivo(b, con(entregas=1)) and "2 por revisar" in stop()
        cod, out = correr(base, "flujo.py", "veredicto", ids[0], sigue, "descarta", "ya no hacen falta")
        assert cod == 0 and [b.tarea(x)["estado"] for x in (ids[0], sigue)] == ["cancelada"] * 2, out
        cod, out = correr(base, "flujo.py", "veredicto", frenada, "T999", "acepta", "bien")
        assert cod != 0 and "T999" in out and b.tarea(frenada)["estado"] == "pendiente", out
        assert stop() == ""
        b.cerrar()
    finally:
        shutil.rmtree(base, ignore_errors=True)


def _main_atrasado(base, tareas):
    """Repo con remoto cuyo `main` local se quedó 300 archivos atrás de origin/main, y `tareas` en una ronda, cada una con su rama y
    un archivo. Devuelve (repo, git, base de datos, ids)."""
    sys.path.insert(0, RAIZ)
    from harness.nucleo import db as dbmod
    repo = repo_git(base)
    git = lambda *a: subprocess.run(["git", "-C", repo, "-c", "user.name=p", "-c", "user.email=p@p", *a],  # noqa: E731
                                    check=True, capture_output=True, text=True, encoding="utf-8").stdout.strip()
    remoto = os.path.join(base, "remoto.git")
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", remoto], check=True, capture_output=True)
    git("remote", "add", "origin", remoto)
    atras = git("rev-parse", "main")
    os.makedirs(os.path.join(repo, "ajeno"))
    for i in range(300):
        open(os.path.join(repo, "ajeno", f"{i}.txt"), "w").write(f"ajeno {i}\n" * 20)
    git("add", "ajeno")
    git("commit", "-qm", "trabajo ya publicado")
    git("push", "-q", "origin", "main")
    git("fetch", "-q", "origin")
    config(base, lambda c: c.update(repo=repo, horario={}, publicar={"activo": True, "verificar_integracion": False}))
    b = dbmod.abrir(base)
    ids = [b.agregar(f"Tarea {i}", "x", [f"t{i}.txt"]) for i in range(tareas)]
    for i, x in enumerate(ids):
        git("checkout", "-qb", f"tarea/{x}", "origin/main")
        open(os.path.join(repo, f"t{i}.txt"), "w").write("uno\ndos\n")
        git("add", f"t{i}.txt")
        git("commit", "-qm", f"{x}: cambio")
        b.actualizar(x, ronda="larga", rama=f"tarea/{x}")
    git("checkout", "-q", "-B", "main", atras)
    return repo, git, b, ids


def prueba_las_auditorias_comparan_con_lo_publicado():
    """SXGPC 050: con el `main` local atrasado, la auditoría, la ronda, el aviso y «entregas» muestran solo lo de la tarea, también
    después de publicarla y de limpiar su rama. Un diff enorme no se copia: sus archivos y cómo verlo."""
    base = copia()
    try:
        repo, git, b, (uno, dos) = _main_atrasado(base, 2)
        from harness.comun import configuracion
        from harness.nucleo import ajustes, auditoria, publicar, relevo, tanda
        cfg = configuracion.cargar(base)
        contra = publicar.base_del_cambio(cfg, repo)
        assert contra == "origin/main" and publicar.base_del_cambio({**cfg, "publicar": {}}, repo) == "main"
        assert publicar.base_del_cambio({**cfg, "publicar": {"activo": True, "remoto": "otro"}}, repo) == "main"  # sin remoto, la local
        assert publicar.base_del_cambio({**cfg, "publicar": {}, "rol": "satelite"}, repo) == "origin/main"
        b.actualizar(uno, estado="por_revisar")
        b.actualizar(dos, estado="por_revisar")
        solo = "1 file changed, 2 insertions(+)"
        leer = lambda p: open(p, encoding="utf-8").read()  # noqa: E731
        cod, out = correr(base, "flujo.py", "auditoria", uno)
        texto = leer(auditoria.ruta(repo, uno))
        assert cod == 0 and solo in texto and "t0.txt" in texto and "ajeno" not in texto, (out, texto)
        ronda = leer(auditoria.ruta_ronda(repo, "larga"))
        assert ronda.count(solo) == 2, ronda
        assert f"  cambio: {solo}" in tanda.resumen(b, cfg, b.tarea(uno))
        cod, out = correr(base, "flujo.py", "entregas")
        assert cod == 0 and out.count("+dos") == 2 and "ajeno" not in out and f"(origin/main...tarea/{uno})" in out, out[:3000]
        # Ya publicada: origin/main trae su trabajo y aun así se ve qué cambió, aunque no se hubiera guardado.
        git("checkout", "-q", "--detach", "origin/main")
        for x in (uno, dos):
            git("merge", "-q", "--no-ff", "-m", f"{x}: unida", f"tarea/{x}")
        git("push", "-q", "origin", "HEAD:main")
        git("fetch", "-q", "origin")
        git("checkout", "-q", "main")
        for x in (uno, dos):
            b.borrar_meta(f"cambio:{x}")
            b.actualizar(x, estado="aceptada")
            stat = auditoria.cambio(b, b.tarea(x), repo, contra)
            assert solo in stat and stat.count("|") == 1, stat
        cod, out = correr(base, "flujo.py", "entregas", dos)
        assert "+dos" in out and "t0.txt" not in out.split("## Diff completo")[1], out
        # Cerrada: se usa lo guardado, sin volver a comparar; y sigue ahí sin la rama.
        original, usados = auditoria._git, []
        auditoria._git = lambda c, *a: usados.append(a[0]) or original(c, *a)
        try:
            assert solo in auditoria.cambio(b, b.tarea(uno), repo, contra) and usados == ["rev-parse"], usados
        finally:
            auditoria._git = original
        git("branch", "-D", f"tarea/{uno}")
        assert solo in auditoria.cambio(b, b.tarea(uno), repo, contra)
        # El tope: por omisión, uno normal va entero; uno enorme, no.
        git("checkout", "-qb", "tarea/enorme", "origin/main")
        open(os.path.join(repo, "enorme.txt"), "w").write("".join(f"renglon {i}\n" for i in range(60000)))
        open(os.path.join(repo, "ñandú.txt"), "w").write("corto\n")
        git("add", "enorme.txt", "ñandú.txt")
        git("commit", "-qm", "enorme")
        git("checkout", "-q", "main")
        assert relevo.max_diff({}) == relevo.max_diff({"orquestador": {"max_diff": "x"}}) == 200000
        corto = relevo._diff(repo, contra, "tarea/enorme", relevo.max_diff({}))
        assert "NO SE COPIA" in corto and "2 archivo(s)" in corto and "60000" in corto and "ñandú.txt" in corto and len(corto) < 600, corto
        assert f"git diff {contra}...tarea/enorme -- <archivo>" in corto, corto
        assert "+renglon 59999" in relevo._diff(repo, contra, "tarea/enorme", 0)
        assert "NO SE PUDO LEER" in relevo._diff(repo, contra, "tarea/no-existe", 1000)
        assert "orquestador.max_diff" in [a.clave for _, xs in ajustes.grupos(base, cfg) for a in xs]
        b.cerrar()
    finally:
        shutil.rmtree(base, ignore_errors=True)


def prueba_el_supervisor_late_mientras_audita_y_ocupado_no_es_caido():
    """SXGPC 050: cerrar una tarea de una ronda de 40, con cada git lento, no calla al supervisor; y uno callado pero vivo no es una
    caída. Cerrado de verdad, sí."""
    base = copia()
    p = None
    try:
        repo, git, b, ids = _main_atrasado(base, 40)
        from harness.comun import ui
        from harness.hooks import orquestador
        from harness.nucleo import comandos, turno_unico
        for x in ids[1:]:
            b.actualizar(x, estado="aceptada")
            b.poner_meta(f"auditada:{x}", repr(b.tarea(x)["actualizada"]))
        b.actualizar(ids[0], estado="por_revisar")
        # Cada comparación tarda medio segundo: la vuelta pasa de 20 s, como con los 1801 commits de atraso.
        open(os.path.join(base, "lento.py"), "w", encoding="utf-8").write(
            "import sys, time\nsys.path.insert(0, '.')\nfrom harness.nucleo import auditoria, comandos\ngit = auditoria._git\n"
            "def lento(c, *a):\n    if a[0] == 'diff':\n        time.sleep(0.5)\n    return git(c, *a)\n"
            "auditoria._git = lento\ncomandos.correr_sin_interfaz()\n")
        p = subprocess.Popen([sys.executable, "lento.py"], cwd=base, env=ENV, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        t0, peor, latio = time.time(), 0, 0
        while time.time() - t0 < 90 and not any("auditoría en" in e["texto"] for e in b.eventos(0)):
            latido = float(b.meta("supervisor_latido") or 0)
            if latido:
                latio = latio or time.time()
                peor = max(peor, time.time() - latido)
            time.sleep(0.2)
        assert latio and time.time() - latio > 15 and peor < 15, (time.time() - t0, peor)
        p.wait(timeout=60)
        assert not b.meta("supervisor_atiende")  # al cerrar ya no late nadie
        # Callado desde hace cinco minutos, con trabajo en la cola.
        b.agregar("Pendiente", "x", ["otro.txt"])
        b.poner_meta("supervisor_latido", time.time() - 300)
        b.poner_meta("supervisor_cerrado", 0)
        datos, ui.DATOS = ui.DATOS, base
        try:
            cerrado = os.path.join(base, "estado", "supervisor.lock")
            assert os.path.exists(cerrado) and not turno_unico.abierto(base)
            assert orquestador._supervisor_caido(b, {}) and "no está corriendo" in comandos.aviso_si_no_corre(b)
            p = subprocess.Popen([sys.executable, "-c", "import sys, time; sys.path.insert(0, '.'); from harness.nucleo import turno_unico; "
                                  "assert turno_unico.tomar('.') is None; print('listo', flush=True); time.sleep(120)"], cwd=base, env=ENV,
                                 stdout=subprocess.PIPE, text=True)
            assert p.stdout.readline().strip() == "listo"
            assert turno_unico.abierto(base) and not orquestador._supervisor_caido(b, {}) and not comandos.aviso_si_no_corre(b)
            p.kill()
            p.wait()
            assert orquestador._supervisor_caido(b, {}) and "no está corriendo" in comandos.aviso_si_no_corre(b)
        finally:
            ui.DATOS = datos
        b.cerrar()
    finally:
        if p and p.poll() is None:
            p.kill()
            p.wait()
        shutil.rmtree(base, ignore_errors=True)


def prueba_entregas_relevo_y_cola_corta():
    """«entregas» da auditorías y diffs completos en un paso (o el índice si no caben); «relevo» escribe RELEVO.md, conserva
    las notas y deja de llamar a la sesión que lo pidió, no a la nueva; «cola» lista solo lo abierto."""
    base = copia()
    try:
        sys.path.insert(0, RAIZ)
        from harness.nucleo import db as dbmod
        repo = repo_git(base)
        config(base, lambda c: c.update(repo=repo, horario={}))
        git = lambda *a: subprocess.run(["git", "-C", repo, "-c", "user.name=p", "-c", "user.email=p@p", *a],  # noqa: E731
                                        check=True, capture_output=True)
        b = dbmod.abrir(base)
        ids = [b.agregar(f"Tarea {i}", "x", [f"{i}.txt"]) for i in range(4)]
        for i, n in ((0, 3), (1, 4000)):
            git("checkout", "-qb", f"tarea/{ids[i]}", "main")
            open(os.path.join(repo, f"{i}.txt"), "w").write("".join(f"renglon {i}-{k}\n" for k in range(n)))
            git("add", "-A")
            git("commit", "-qm", f"cambio {i}")
        git("checkout", "-q", "main")
        b.actualizar(ids[0], estado="por_revisar")
        b.actualizar(ids[3], estado="aceptada")
        cod, out = correr(base, "flujo.py", "entregas")
        assert cod == 0 and f"# Auditoría {ids[0]}" in out and "+renglon 0-2" in out and "Veredicto:" in out, out
        b.actualizar(ids[1], estado="por_revisar")
        cod, out = correr(base, "flujo.py", "entregas")
        m = re.search(rf"renglones (\d+) a (\d+)  ·  {ids[1]}", out)
        assert cod == 0 and m and len(out) < 3000, out[:3000]
        todo = open(os.path.join(base, "estado", "entregas.md"), encoding="utf-8").read().split("\n")
        parte = todo[int(m[1]) - 1:int(m[2])]
        assert parte[0].startswith(f"# Auditoría {ids[1]}") and "+renglon 1-3999" in parte and "+renglon 0-2" not in parte
        cod, out = correr(base, "flujo.py", "entregas", "T999")
        assert cod != 0 and "T999" in out, out
        cod, out = correr(base, "flujo.py", "cola")
        assert ids[0] in out and ids[3] not in out and "1 cerrada(s) más" in out, out
        cod, out = correr(base, "flujo.py", "cola", "--todas")
        assert ids[3] in out and "más:" not in out, out
        # Relevo
        script = os.path.join(base, "flujo.py")

        def hook(sesion, *extra, **datos):
            return subprocess.Popen(py(script, "hook-orquestador", *extra, "--datos", base), cwd=repo, env=ENV,
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                    encoding="utf-8", errors="replace"), json.dumps({"session_id": sesion, **datos})

        def stop(sesion):
            p, d = hook(sesion)
            return p.communicate(d, timeout=60)[0].strip()
        assert ids[0] in stop("vieja")  # por revisar: es suyo
        b.actualizar(ids[0], estado="aceptada")
        b.actualizar(ids[1], estado="aceptada")
        viejo, d = hook("vieja", "--despertar", tool_input={"command": "ls"})  # queda esperando
        viejo.stdin.write(d)
        viejo.stdin.close()
        time.sleep(3)
        assert viejo.poll() is None, viejo.stderr.read()
        cod, out = correr(base, "flujo.py", "relevo")
        assert cod == 0 and "va sin notas" in out, out
        notas = os.path.join(base, "n.txt")
        open(notas, "w", encoding="utf-8").write("El usuario quiere el HUD abajo.\n## A medias\nnada\n")
        cod, out = correr(base, "flujo.py", "relevo", "--notas", notas)
        assert cod == 0 and "Toma el relevo" in out and "OJO" not in out, out
        cod, out = correr(base, "flujo.py", "relevo")  # sin notas: conserva las anteriores
        texto = open(os.path.join(base, "RELEVO.md"), encoding="utf-8").read()
        assert "notas del relevo anterior" in out and texto.rstrip().endswith("## A medias\nnada"), texto
        assert texto.count("HUD abajo") == 1 and ids[2] in texto and "Cola abierta" in texto, texto
        assert viejo.wait(timeout=30) == 0  # el despertador de la sesión anterior se suelta sin despertarla
        # El hook que sigue a la orden retira a esa sesión, y solo a esa.
        p, d = hook("vieja", "--despertar", tool_input={"command": '& "C:/x/flujo.cmd" relevo --notas n.txt'})
        p.communicate(d, timeout=30)
        assert p.returncode == 0
        b.actualizar(ids[2], estado="por_revisar")
        assert stop("vieja") == "" and ids[2] in stop("nueva")
        cod, out = correr(base, "flujo.py", "relevo", "--deshacer")
        assert cod == 0 and ids[2] in stop("vieja"), out
        b.cerrar()
    finally:
        shutil.rmtree(base, ignore_errors=True)


def prueba_ajustes_desde_la_interfaz():
    """Tecla c: cada ajuste se guarda en el archivo donde ya está, vacío vuelve al de por omisión y un valor que no sirve no
    se guarda. Con un solo config.json y con la configuración repartida."""
    for repartida in (False, True):
        base = copia()
        config_larga(base)
        try:
            if repartida:
                cod, out = correr(base, "flujo.py", "ordenar-config")
                assert cod == 0, out
            open(os.path.join(base, "pilot.py"), "w", encoding="utf-8").write(r"""
import asyncio, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness.comun import configuracion
from harness.interfaz.app import FlujoApp
from harness.nucleo import ajustes
D = os.path.dirname(os.path.abspath(__file__))
ajustes.modelos = lambda cfg, e: ["modelo-uno", "modelo-dos"]
async def main():
    app = FlujoApp(banner_animado=False, vigilar_codigo=False)
    async with app.run_test(size=(140, 44)) as pilot:
        await pilot.pause(0.5)
        await pilot.press("c"); await pilot.pause(0.4)
        pant = app.screen
        assert type(pant).__name__ == "Ajustes"
        async def elegir(clave, nombre=None):
            k = next(k for k, a in pant.filas.items() if a.clave == clave and (a.ejecutor or {}).get("nombre") == nombre)
            lista = pant.query_one("#opciones")
            lista.highlighted = lista.get_option_index(k); lista.focus()
            await pilot.press("enter"); await pilot.pause(0.4)
        async def escribir(v):
            app.screen.query_one("#valor").value = v
            await pilot.press("enter"); await pilot.pause(0.4)
        cfg = lambda: configuracion.cargar(D)
        await elegir("orquestador.tanda.entregas"); await escribir("muchas")
        assert type(app.screen).__name__ == "EditarAjuste" and "orquestador" not in cfg()
        await escribir("3")
        assert app.screen is pant and cfg()["orquestador"]["tanda"] == {"entregas": 3}
        await elegir("orquestador.tanda.urgentes")  # sí/no: cambia con Enter, sin preguntar
        assert cfg()["orquestador"]["tanda"]["urgentes"] is False
        await elegir("limites.tokens_por_tarea"); await escribir("750 000")
        assert cfg()["limites"]["tokens_por_tarea"] == 750000
        await elegir("limites.tokens_por_tarea"); await escribir("")
        assert "tokens_por_tarea" not in cfg()["limites"]
        uno, otro = [e["nombre"] for e in ajustes.ejecutores(cfg())][:2]
        antes = next(e for e in ajustes.ejecutores(cfg()) if e["nombre"] == otro)
        await elegir("tope_dia", uno); await escribir("123456")
        assert cfg()["limites"]["tokens_por_dia_ejecutor"][uno] == 123456
        await elegir("modelo", uno); await pilot.pause(0.4)
        assert app.screen.query_one("#opciones").option_count == 2
        app.screen.query_one("#valor").value = "dos"; await pilot.pause(0.2)
        assert app.screen.query_one("#opciones").option_count == 1
        app.screen.query_one("#opciones").focus(); app.screen.query_one("#opciones").highlighted = 0
        await pilot.press("enter"); await pilot.pause(0.4)
        ahora = {e["nombre"]: e for e in ajustes.ejecutores(cfg())}
        assert ahora[uno]["modelo"] == "modelo-dos" and ahora[otro] == antes, ahora
        assert not cfg()["_errores"], cfg()["_errores"]
        await pilot.press("escape"); await pilot.pause(0.3)
        assert app.screen is not pant
        app.sup.parar(esperar=True)
    print("ajustes ok")
asyncio.run(main())
""")
            cod, out = correr(base, "pilot.py", timeout=120)
            assert cod == 0 and "ajustes ok" in out, out[-2500:]
            assert os.path.isdir(os.path.join(base, "ajustes")) == repartida
        finally:
            shutil.rmtree(base, ignore_errors=True)


def prueba_un_turno_terminado_no_se_da_por_muerto():
    """SXGPC 048: tras un reinicio, un turno que ya acabó y tarda en medir sus cambios sigue vivo. Si su proceso muere sin dejar
    resultado, vale lo que dice su registro; y si no llegó a terminar, se dice eso y no «sin consumo, es configuración»."""
    def caso(tarea, cambios, reiniciar=False):
        base, p1 = copia(), None
        try:
            proyecto_con_dos_falsos(base, f"# Una\n- Ejecutor: Falso A\n- Archivos: falso/T001.md\n```text\n{tarea}\n```\n")
            for ruta, antes, despues in cambios:
                p = os.path.join(base, "harness", *ruta.split("/"))
                x = open(p, encoding="utf-8").read()
                assert x.count(antes) == 1, (ruta, antes, x.count(antes))
                open(p, "w", encoding="utf-8").write(x.replace(antes, despues))
            if reiniciar:
                p1 = subprocess.Popen(py("supervisor.py", "correr"), cwd=base, env=ENV, stdout=subprocess.DEVNULL,
                                      stderr=subprocess.DEVNULL)
                esperar_log(base, "falso-T001-1", "proceso largo")
                p1.kill()
                p1.wait()
            cod, out = correr(base, "supervisor.py", "correr", timeout=120)
            return (leer_base(base, "SELECT estado, nota FROM tareas")[0], [x["estado"] for x in leer_base(
                base, "SELECT estado FROM intentos ORDER BY id")], out)
        finally:
            if p1 and p1.poll() is None:
                p1.kill()
            subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
            shutil.rmtree(base, ignore_errors=True)
    medir = "    cambios = cambios_del_turno(acc)\n"
    t, it, out = caso("FALSO: lento 6\nx", [("ejecutores/ejecutor.py", medir, "    time.sleep(12)\n" + medir),
                                            ("nucleo/supervisor.py", "GRACIA = 15", "GRACIA = 4")], reiniciar=True)
    assert "retoma T001" in out and t["estado"] == "por_revisar" and it == ["SUCCESS"], (t, it, out[-1200:])
    t, it, out = caso("x", [("ejecutores/ejecutor.py", medir, "    os._exit(9)\n" + medir)])
    assert t["estado"] == "por_revisar" and it == ["SUCCESS"], (t, it, out[-1200:])
    t, it, out = caso("x", [("ejecutores/ejecutor.py", "        acc[\"proc\"] = proc\n",
                             "        acc[\"proc\"] = proc\n        os._exit(9)\n"),
                            ("nucleo/supervisor.py", "ARRANQUE_FALLIDO_S = 20", "ARRANQUE_FALLIDO_S = 0")])
    assert t["estado"] == "bloqueada" and "murió sin dejar resultado" in t["nota"] and len(it) == 2, (t, it, out[-1200:])
    assert "sin consumo" not in out and "configuración" not in t["nota"], out[-1200:]


def prueba_la_interfaz_no_recorre_las_auditorias_por_cada_tarea():
    """SXGPC 048: con cientos de tareas, buscar cada auditoría por separado llenaba un núcleo. Una sola lectura da las mismas, y el
    historial de un ejecutor se ve igual sin reinterpretar los renglones que no cambiaron."""
    sys.path.insert(0, RAIZ)
    from harness.comun import estilo
    from harness.interfaz import app
    from harness.nucleo import auditoria
    repo = tempfile.mkdtemp()
    try:
        assert auditoria.rutas(repo) == {}
        os.makedirs(os.path.join(repo, "Auditorias"))
        for x in ("2026-01-02-T001", "2026-01-05-T001", "2026-01-03-S-casa-T001", "2026-01-03-T0011"):
            open(os.path.join(repo, "Auditorias", f"auditoria-{x}.md"), "w").close()
        open(os.path.join(repo, "Auditorias", "ronda-2026-01-02-T001.md"), "w").close()
        r = auditoria.rutas(repo)
        assert set(r) == {"T001", "S-casa-T001", "T0011"} and r["T001"].endswith("01-05-T001.md"), r
        assert r["T0011"] == auditoria.ruta(repo, "T0011")
    finally:
        shutil.rmtree(repo, ignore_errors=True)
    normal = [estilo.accion("●", "cielo", "Comando", f"uno {i}", estilo.cambios(3, 2)) for i in range(40)] + ["", "sin color"]
    for renglones in (normal, normal + ["\033[1mabierto", "sigue en negrita"], []):
        a, b = app.ansi("\n".join(renglones)), app.ansi_historial(renglones)
        assert a.plain == b.plain and a.spans == b.spans and (a.no_wrap, a.overflow) == (b.no_wrap, b.overflow), renglones[-2:]


def prueba_reintento_trae_lo_publicado_y_varias_dependencias():
    """Cada intento parte de una rama al día: un reintento trae lo publicado después de que la tarea naciera, y una tarea con
    varias dependencias de IA trae el trabajo de todas (SXGPC T084: tres reintentos sobre una rama vieja)."""
    base = copia()
    try:
        sys.path.insert(0, RAIZ)
        from harness.nucleo import db as dbmod
        from harness.nucleo.supervisor import Supervisor
        repo = proyecto_con_limites(base, ["Falso A"], {}, [])
        git = lambda *a: subprocess.run(["git", "-C", repo, "-c", "user.name=p", "-c", "user.email=p@p", *a],  # noqa: E731
                                        capture_output=True, text=True, encoding="utf-8")
        b = dbmod.abrir(base)
        uno, dos, tres = (b.agregar(x, "x", [f"{x}.dat"], tipo="comando" if x == "dos" else "ia") for x in ("uno", "dos", "tres"))
        sin_rama = b.agregar("solo mira", "x", [], tipo="comando")  # una de comando sin rama no estorba
        b.actualizar(sin_rama, estado="aceptada", rama="tarea/no-existe")
        for tid, archivo in ((uno, "a.dat"), (dos, "b.dat")):
            git("checkout", "-q", "-b", f"tarea/{tid}", "main")
            open(os.path.join(repo, archivo), "w").write("x\n")
            git("add", "-A")
            git("commit", "-qm", tid)
            b.actualizar(tid, estado="por_revisar", rama=f"tarea/{tid}")
        git("checkout", "-q", "main")
        b.actualizar(tres, depende=[sin_rama, uno, dos])  # «dos» es de comando: su rama también cuenta (SXGPC 046)
        sup = Supervisor(datos=base, cfg=json.load(open(os.path.join(base, "config.json"), encoding="utf-8")), base=b)
        s = sup.slots[0]
        wt, rama = sup._preparar_worktree(s, b.tarea(tres), False)
        assert {"a.dat", "b.dat"} <= set(os.listdir(wt)), os.listdir(wt)
        open(os.path.join(wt, "mio.dat"), "w").write("a medias\n")  # lo que deja un intento sin commit
        # Después se acepta algo nuevo en main (el guion que faltaba): el reintento lo trae, sin perder lo suyo.
        open(os.path.join(repo, "guion.py"), "w").write("x\n")
        git("add", "guion.py")
        git("commit", "-qm", "guion")
        b.actualizar(tres, intentos=1)
        wt, rama = sup._preparar_worktree(s, b.tarea(tres), True)
        assert {"guion.py", "mio.dat", "a.dat", "b.dat"} <= set(os.listdir(wt)), os.listdir(wt)
        assert sup._avance(wt, tres)[1], "el avance sin commit tiene que verse como avance"
        # Otro ejecutor la toma en otro worktree: también al día.
        open(os.path.join(repo, "otro.py"), "w").write("x\n")
        git("add", "otro.py")
        git("commit", "-qm", "otro")
        sup.slots[0].nombre = "Falso B"
        wt2, _ = sup._preparar_worktree(sup.slots[0], b.tarea(tres), True)
        assert wt2 != wt and {"otro.py", "mio.dat"} <= set(os.listdir(wt2)), os.listdir(wt2)
        b.cerrar()
    finally:
        subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)


def prueba_dos_intentos_que_fallan_igual_no_se_repiten():
    """Dos intentos seguidos detenidos por lo mismo (el límite de imágenes): no se lanza un tercero igual, pasa al orquestador.
    Las pruebas en rojo sí se reintentan: cada intento recibe qué falló."""
    base = copia()
    try:
        proyecto_con_limites(base, ["Falso A"], {"imagenes_por_turno": 2, "intentos_sin_avance": 0},
                             [("Mira", "FALSO: imagenes 4", ["falso/"])], max_intentos=4)
        cod, out = correr(base, "supervisor.py", "correr", timeout=120)
        t = leer_base(base, "SELECT * FROM tareas")[0]
        assert t["estado"] == "bloqueada" and t["intentos"] == 2 and "dos intentos seguidos terminaron igual" in t["nota"], (t, out[-1500:])
        assert "más de 2 imágenes" in t["nota"], t
        cod, out = correr(base, "supervisor.py", "reintentar", "T001", "ahora con una hoja de contactos")
        correr(base, "supervisor.py", "correr", timeout=120)
        t = leer_base(base, "SELECT * FROM tareas")[0]
        assert t["intentos"] == 4 and "dos intentos seguidos" in t["nota"], t  # tras corregir, otros dos antes de frenar
    finally:
        subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)
    base = copia()
    try:
        proyecto_con_limites(base, ["Falso A"], {"intentos_sin_avance": 0}, [("Rompe", "FALSO: rompe roto.txt", ["roto.txt"])])
        correr(base, "supervisor.py", "correr", timeout=120)
        t = leer_base(base, "SELECT * FROM tareas")[0]
        assert t["intentos"] == 3 and "ya no quedan" not in t["nota"] and "dos intentos" not in t["nota"], t
    finally:
        subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)


def prueba_interfaz_en_paneles_bajos_y_angostos():
    """Una terminal ancha y de pocos renglones (el panel de abajo de un editor) muestra todo: el banner en un renglón y las
    cajas compactas. Una angosta usa nombres cortos en las pestañas para que quepan, y la barra de teclas no corta ninguna."""
    base = copia()
    try:
        open(os.path.join(base, "pilot.py"), "w", encoding="utf-8").write(r"""
import asyncio, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import flujo
flujo.preparar_demo(os.path.join(os.path.dirname(os.path.abspath(__file__)), "demo"))
from harness.interfaz.app import FlujoApp
async def main():
    for w, h in ((170, 18), (170, 50), (46, 50)):
        app = FlujoApp(banner_animado=False, vigilar_codigo=False)
        async with app.run_test(size=(w, h)) as pilot:
            await pilot.pause(1.0)
            app.sup.parar(esperar=True)
            await pilot.pause(0.5)
            pt = app.query_one("PanelTablero")
            visibles = {i: app.query_one(i).region for i in ("#banner", "#ejecutores", "#resumen", "#eventos")}
            if h == 18:
                assert pt.has_class("bajo") and visibles["#banner"].height == 1, visibles
                assert visibles["#ejecutores"].height == len(app.seguidores) + 1 and visibles["#resumen"].height >= 3, visibles
                assert all(r.bottom <= h for r in visibles.values()), visibles
            else:
                assert not pt.has_class("bajo") and visibles["#banner"].height > 2 and visibles["#eventos"].height == 9, visibles
            tabs = [str(app.query_one("TabbedContent").get_tab(k).label) for k in ("p-tablero", "p-ej", "p-cola", "p-aud")]
            if w == 46:
                assert tabs[3] == "4 Audit." and tabs[1].startswith("2 Ejec. ·"), tabs
                assert sum(len(x) + 2 for x in tabs) <= w, tabs
            teclas = app.query_one("#teclas")
            assert len(teclas.zonas) == len(teclas.teclas()[0] + teclas.teclas()[1]), teclas.zonas
            assert max(z[0] for z in teclas.zonas) < teclas.size.height, (teclas.size, teclas.zonas)
            await pilot.press("2"); await pilot.pause(0.5)
            pe = app.query_one("#ej0")
            assert pe.has_class("bajo") == (h == 18) and (app.query_one("#ej0 #banner-ej").region.height == 1) == (h == 18)
    print("paneles ok")
asyncio.run(main())
""")
        cod, out = correr(base, "pilot.py", timeout=180)
        assert cod == 0 and "paneles ok" in out, out[-2500:]
    finally:
        shutil.rmtree(base, ignore_errors=True)


def prueba_ramas_publicadas_se_limpian():
    """«ramas» borra solo las de tareas aceptadas que ya están enteras en lo publicado (con --descartadas, también esas), y
    nunca una abierta en un worktree con cambios ni una de una tarea abierta."""
    base = copia()
    try:
        sys.path.insert(0, RAIZ)
        from harness.nucleo import db as dbmod
        repo = proyecto_con_limites(base, ["Falso A"], {}, [])
        git = lambda *a: subprocess.run(["git", "-C", repo, "-c", "user.name=p", "-c", "user.email=p@p", *a],  # noqa: E731
                                        capture_output=True, text=True, encoding="utf-8")
        b = dbmod.abrir(base)
        ids = [b.agregar(f"t{i}", "x") for i in range(5)]
        for i, tid in enumerate(ids):
            git("checkout", "-q", "-b", f"tarea/{tid}", "main")
            open(os.path.join(repo, f"{i}.txt"), "w").write("x\n")
            git("add", "-A")
            git("commit", "-qm", tid)
            git("checkout", "-q", "main")
        git("merge", "-q", "--no-ff", "-m", "una", f"tarea/{ids[0]}")
        git("merge", "-q", "--no-ff", "-m", "otra", f"tarea/{ids[3]}")
        for tid, estado in zip(ids, ("aceptada", "aceptada", "cancelada", "aceptada", "pendiente")):
            b.actualizar(tid, estado=estado, rama=f"tarea/{tid}")
        sucio = os.path.join(base, "wt", "otro")
        git("worktree", "add", "-q", sucio, f"tarea/{ids[3]}")
        open(os.path.join(sucio, "a medias.txt"), "w").write("x\n")
        cod, out = correr(base, "flujo.py", "ramas")
        assert cod == 0 and "1 rama(s) se pueden borrar" in out and f"borrar  tarea/{ids[0]}" in out, out
        assert f"tarea/{ids[1]}  ·  aceptada, pero no está entera" in out and "cambios sin guardar" in out, out
        cod, out = correr(base, "flujo.py", "ramas", "--limpiar", "--descartadas")
        quedan = git("branch", "--list", "tarea/*").stdout
        assert cod == 0 and "Borradas 2" in out and ids[0] not in quedan and ids[2] not in quedan, (out, quedan)
        assert all(x in quedan for x in (ids[1], ids[3], ids[4])) and os.path.exists(os.path.join(sucio, "a medias.txt"))
        b.cerrar()
    finally:
        subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)


def prueba_comando_hiveai_encuentra_el_proyecto():
    """«hiveai» corre la copia del proyecto de la carpeta actual (o la que la contiene); instalar-cli deja su lanzador."""
    destino = tempfile.mkdtemp(prefix="flujo-prueba-hiveai-")
    try:
        sys.path.insert(0, RAIZ)
        from harness.comun import cli
        proy = os.path.join(destino, "Juego", "flujo")
        shutil.copytree(RAIZ, proy, ignore=NO_COPIAR)
        json.dump({"proyecto": "Juego", "repo": os.path.dirname(proy)}, open(os.path.join(proy, "config.json"), "w"))
        dentro = os.path.join(destino, "Juego", "src", "nivel")
        os.makedirs(dentro)
        ejecutar = lambda cwd, *a: subprocess.run([sys.executable, os.path.join(RAIZ, "flujo.py"), "hiveai", *a], cwd=cwd,  # noqa: E731
                                                  capture_output=True, text=True, encoding="utf-8", errors="replace", env=ENV)
        r = ejecutar(dentro, "version")
        assert r.returncode == 0 and f"código {proy}" in r.stdout, r.stdout + r.stderr
        r = ejecutar(destino, "version")
        assert r.returncode == 2 and "No hay un proyecto HiveAI" in r.stderr, r.stderr
        r = ejecutar(destino, "--proyecto", os.path.join(destino, "Juego"), "cola")
        assert r.returncode == 0 and "Cola vacía" in r.stdout, r.stdout + r.stderr
        bin_ = os.path.join(destino, "bin")
        assert "listo" in cli.instalar(RAIZ, bin_, tocar_path=False)
        r = subprocess.run(["cmd", "/c", os.path.join(bin_, "hiveai.cmd"), "version"], cwd=dentro, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", env=ENV)
        assert r.returncode == 0 and f"código {proy}" in r.stdout, r.stdout + r.stderr
        cli.instalar(RAIZ, bin_, quitar=True, tocar_path=False)
        assert not os.path.exists(os.path.join(bin_, "hiveai.cmd"))
    finally:
        shutil.rmtree(destino, ignore_errors=True)


def prueba_actualizar_desde_github_releases():
    """Con «harness.releases», la copia portátil se pone al día con la última versión publicada: comprueba la huella, que el
    ZIP sea el harness de esa versión y que arranque; no toca los datos y guarda la anterior para volver."""
    import hashlib
    import zipfile
    base = copia()
    destino = tempfile.mkdtemp(prefix="flujo-prueba-releases-")
    s = None
    try:
        cod, out = correr(base, "flujo.py", "empaquetar", "--sin-pruebas", "--salida", destino)
        assert cod == 0, out
        sys.path.insert(0, RAIZ)
        from harness.comun import ui
        nuevo = os.path.join(destino, f"HiveAI-{ui.VERSION}.zip")
        datos = open(nuevo, "rb").read()
        proyecto = os.path.join(destino, "Proy")
        os.makedirs(os.path.join(proyecto, ".git"))
        with zipfile.ZipFile(nuevo) as z:
            z.extractall(proyecto)
        flujo_dir = os.path.join(proyecto, "flujo")
        uip = os.path.join(flujo_dir, "harness", "comun", "ui.py")
        texto = open(uip, encoding="utf-8").read()
        open(uip, "w", encoding="utf-8").write(texto.replace(f'VERSION = "{ui.VERSION}"', 'VERSION = "4.0.9"'))
        lanzador = os.path.join(flujo_dir, "flujo.cmd")
        cmd = lambda *a: subprocess.run(["cmd", "/c", lanzador, *a], capture_output=True, text=True, encoding="utf-8",  # noqa: E731
                                        errors="replace", env={**ENV, "FLUJO_GITHUB_API": s.url.removesuffix("/v1")}, timeout=300)
        huella = {"v": hashlib.sha256(datos).hexdigest()}

        def responde(_):
            return {"tag_name": f"v{ui.VERSION}", "name": f"HiveAI {ui.VERSION}", "body": "- Lo nuevo", "html_url": "x",
                    "assets": [{"name": f"HiveAI-{ui.VERSION}.zip", "size": len(datos), "digest": "sha256:" + huella["v"],
                                "browser_download_url": s.url.removesuffix("/v1") + "/descarga.zip"}]}
        s = ServidorFalso(responde)
        import http.server
        anterior_get = s.http.RequestHandlerClass.do_GET

        def get(h):
            if h.path.endswith("/descarga.zip"):
                return h.contestar(200, datos, tipo="application/zip")
            if "/releases/latest" in h.path:
                return h.contestar(200, responde(None))
            return anterior_get(h)
        s.http.RequestHandlerClass.do_GET = get
        r = cmd("actualizar")
        assert "releases" in r.stdout + r.stderr and r.returncode != 0, r.stdout + r.stderr  # sin configurar
        cfg_path = os.path.join(flujo_dir, "config.json")
        c = json.load(open(cfg_path, encoding="utf-8"))
        c["harness"] = {"releases": "https://github.com/dueno/HiveAI"}
        json.dump(c, open(cfg_path, "w", encoding="utf-8"))
        antes = open(cfg_path, "rb").read()
        r = cmd("actualizar")
        assert f"Hay una versión nueva: {ui.VERSION} (tienes 4.0.9)" in r.stdout and "Lo nuevo" in r.stdout, r.stdout + r.stderr
        huella["v"] = "0" * 64
        r = cmd("actualizar", "--instalar")
        assert r.returncode != 0 and "huella" in r.stderr and 'VERSION = "4.0.9"' in open(uip, encoding="utf-8").read(), r.stderr
        huella["v"] = hashlib.sha256(datos).hexdigest()
        r = cmd("actualizar", "--instalar")
        assert r.returncode == 0 and f"HiveAI {ui.VERSION} instalada" in r.stdout, r.stdout + r.stderr
        assert f'VERSION = "{ui.VERSION}"' in open(uip, encoding="utf-8").read() and open(cfg_path, "rb").read() == antes
        assert ui.VERSION in open(os.path.join(flujo_dir, ".portatil")).read()
        assert "Tienes la última versión" in cmd("actualizar").stdout
        r = cmd("actualizar", "--volver")
        assert r.returncode == 0 and "De vuelta en HiveAI 4.0.9" in r.stdout, r.stdout + r.stderr
        assert 'VERSION = "4.0.9"' in open(uip, encoding="utf-8").read()
        # Una copia que es un clon de git se actualiza con git, no con esto.
        sys.path.insert(0, RAIZ)
        from harness.comun import releases
        assert releases._permitido("https://objects.githubusercontent.com/x") and not releases._permitido("https://otro.com/x")
        try:
            releases._revisar_zip(open(nuevo, "rb").read(), "9.9.9")
            raise AssertionError("tenía que rechazarlo")
        except ValueError as e:
            assert "no trae el harness 9.9.9" in str(e)
    finally:
        if s:
            s.cerrar()
        shutil.rmtree(base, ignore_errors=True)
        shutil.rmtree(destino, ignore_errors=True)


def prueba_alerta_si_el_ejecutor_abre_otros_programas():
    """Un ejecutor que escribe un guion que lanza otro programa (así se rodea una negativa): queda en la auditoría, en el
    aviso al orquestador y en los eventos. Solo avisa."""
    base = copia()
    try:
        sys.path.insert(0, RAIZ)
        from harness.nucleo import db as dbmod
        from harness.nucleo import tanda
        repo = proyecto_con_limites(base, ["Falso A"], {}, [("Uno", "FALSO: abre-otro", ["falso/"])])
        cod, out = correr(base, "supervisor.py", "correr", timeout=120)
        b = dbmod.abrir(base)
        assert b.tarea("T001")["estado"] == "por_revisar", out[-1500:]
        aud = open(os.path.join(repo, "Auditorias", os.listdir(os.path.join(repo, "Auditorias"))[0]), encoding="utf-8").read()
        assert "Código que abre otros programas" in aud and "OS.execute" in aud, aud
        assert any("ABRE OTROS PROGRAMAS" in x for x in tanda.resumen(b, json.load(open(os.path.join(base, "config.json"))), b.tarea("T001")))
        assert any("abre otro programa" in e["texto"] for e in b.eventos())
        b.cerrar()
    finally:
        subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)


def prueba_el_commit_lleva_todo_lo_de_la_tarea():
    """Una tarea que borra un archivo seguido y crea otro: los dos van en la rama (antes, los nuevos quedaban fuera sin
    aviso). Si algo no puede entrar, no pasa a «por revisar»: se dice qué falta y, al reintentar, no gasta IA."""
    base = copia()
    try:
        sys.path.insert(0, RAIZ)
        from harness.nucleo import db as dbmod
        from harness.nucleo.supervisor import Supervisor
        repo = proyecto_con_limites(base, ["Falso A"], {}, [
            ("Uno", "FALSO: borra viejo.txt\nFALSO: edita nuevo/a [1] ñ.md", ["nuevo/", "viejo.txt"])])
        git = lambda *a: subprocess.run(["git", "-C", repo, "-c", "core.quotepath=off", "-c", "user.name=p", "-c",  # noqa: E731
                                         "user.email=p@p", *a], capture_output=True, text=True, encoding="utf-8")
        open(os.path.join(repo, "viejo.txt"), "w").write("x\n")
        git("add", "-A")
        git("commit", "-qm", "viejo")
        cod, out = correr(base, "supervisor.py", "correr", timeout=120)
        assert leer_base(base, "SELECT * FROM tareas")[0]["estado"] == "por_revisar", out[-1500:]
        cambios = git("diff", "--name-status", "main...tarea/T001").stdout.split("\n")
        assert "D\tviejo.txt" in cambios and "A\tnuevo/a [1] ñ.md" in cambios, cambios
        # Un archivo que git no puede leer (lo tiene tomado otro programa): nada de medias tintas.
        b = dbmod.abrir(base)
        sup = Supervisor(datos=base, cfg=json.load(open(os.path.join(base, "config.json"), encoding="utf-8")), base=b)
        wt = os.path.join(base, "wt", "falso-a")
        for n in ("bueno.txt", "tomado.txt"):
            open(os.path.join(wt, n), "w").write("x\n")
        import ctypes
        k = ctypes.windll.kernel32
        k.CreateFileW.restype = ctypes.c_void_p
        h = k.CreateFileW(os.path.join(wt, "tomado.txt"), 0x80000000, 0, None, 3, 0, None)  # sin compartir
        try:
            falta = sup._preparar_commit(wt, {"bueno.txt", "tomado.txt", "borrado-antes.txt"})
            assert "tomado.txt" in falta, falta
            assert sup._commit_provisional(wt, "WIP")  # tampoco un avance se da por guardado
        finally:
            k.CloseHandle(ctypes.c_void_p(h))
        assert sup._preparar_commit(wt, {"bueno.txt", "tomado.txt"}) == "" and sup._commit_provisional(wt, "WIP") == ""
        assert sup._commit_provisional(wt, "WIP") == ""  # sin nada que guardar no es un error
        # El mismo caso en el ciclo: bloqueada con el motivo, y el reintento solo verifica.
        b.cerrar()
        open(os.path.join(base, "romper.py"), "w", encoding="utf-8").write(
            "import sys\nsys.path.insert(0, '.')\nfrom harness.nucleo import supervisor as s\n"
            "s.Supervisor._preparar_commit = lambda *a: 'fuera: b/dos.md'\ns.main(['correr'])\n")
        open(os.path.join(base, "entrada", "b.md"), "w", encoding="utf-8").write(
            "# Dos\n- Archivos: b/\n```text\nFALSO: edita b/dos.md\n```\n")
        cod, out = correr(base, "romper.py", timeout=120)
        t = leer_base(base, "SELECT * FROM tareas WHERE id='T002'")[0]
        assert t["estado"] == "bloqueada" and "fuera: b/dos.md" in t["nota"], (t, out[-1500:])
        correr(base, "supervisor.py", "reintentar", "T002", "ya está libre")
        cod, out = correr(base, "supervisor.py", "correr", timeout=120)
        it = leer_base(base, "SELECT * FROM intentos WHERE tarea='T002' ORDER BY id")
        assert leer_base(base, "SELECT * FROM tareas WHERE id='T002'")[0]["estado"] == "por_revisar", out[-1500:]
        assert len(it) == 2 and not it[1]["log"] and "b/dos.md" in git("ls-tree", "-r", "--name-only", "tarea/T002").stdout, it
    finally:
        subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)


def prueba_comandos_colgados_repetidos_pasan_a_otro():
    """Un límite corto para los comandos que coinciden con un patrón, y al segundo cuelgue el turno termina: la tarea pasa a
    otro con el avance y sabiendo qué se colgó. Con un solo cuelgue, el turno sigue."""
    sys.path.insert(0, RAIZ)
    from harness.comun import tiempos
    cfg = {"limites": {"max_min_comando": 10, "max_min_comando_patron": {"*correr_pruebas*": 12, "*godot*": 2, "mal": -1}},
           "supervisor": {"ejecutores": [{"nombre": "X", "cli": "c", "conf": {"max_min_comando_patron": {"*godot*": 5}}}]}}
    lim = lambda c, n="": tiempos.limite_comando(cfg, n, c)  # noqa: E731
    assert lim("C:/Godot/Godot_v4.exe --headless") == 2 and lim("powershell -File correr_pruebas.ps1 -godot x") == 12
    assert lim("git status") == 10 and lim("godot x", "X") == 5 and lim("mal") == 10
    assert [k for k, _ in tiempos.malos(cfg)] == ["limites.max_min_comando_patron «mal»"], tiempos.malos(cfg)
    # Un modelo por API recibe el motivo del corte, no solo un código de error.
    from harness.api import herramientas
    from harness.comun import ui
    antes, d = ui.load_config, tempfile.mkdtemp(prefix="flujo-prueba-taller-")
    ui.load_config = lambda: {"limites": {"max_min_comando_patron": {"*falla*": 0.02}}}
    try:
        taller = herramientas.Taller(d, {"permitidos": ["*"]}, "x", d)
        open(os.path.join(d, "falla.py"), "w").write("import sys, time\ntime.sleep(0.5)\nsys.exit(1)\n")
        assert "No lances otro parecido" in taller._comando(f'"{sys.executable}" falla.py')
        assert "No lances" not in taller._comando("git --version")
    finally:
        ui.load_config = antes
        shutil.rmtree(d, ignore_errors=True)
    for veces, otro in ((5, True), (1, True), (5, False)):
        base = copia()
        try:
            repo = proyecto_con_limites(base, ["Falso A"] + (["Falso B"] if otro else []),
                                        {"intentos_sin_avance": 0, "max_min_comando_patron": {"*godot*": 0.03}},
                                        [("Uno", f"FALSO: cuelga {veces} Falso A", ["falso/"])], max_intentos=2 if otro else 1)
            entrada = os.path.join(base, "entrada", "00.md")
            texto = open(entrada, encoding="utf-8").read().replace("- Archivos", "- Ejecutor: Falso A\n- Archivos")
            open(entrada, "w", encoding="utf-8").write(texto)
            t0 = time.time()
            cod, out = correr(base, "supervisor.py", "correr", timeout=120)
            t, it = leer_base(base, "SELECT * FROM tareas")[0], leer_base(base, "SELECT * FROM intentos ORDER BY id")
            assert time.time() - t0 < 60, out[-1500:]
            if veces == 1:
                assert t["estado"] == "por_revisar" and len(it) == 1 and it[0]["estado"] == "SUCCESS", (t, it, out[-1500:])
                continue
            assert it[0]["estado"] == "DETENIDO" and it[0]["negados"].count("godot") == 2, it[0]
            if not otro:
                assert t["estado"] == "bloqueada" and "comandos colgados" in t["nota"], t
                continue
            assert [x["ejecutor"] for x in it] == ["Falso A", "Falso B"] and t["estado"] == "por_revisar", (t, it, out[-1500:])
            assert t["max_intentos"] == 2, t  # gasta el intento
            archivo = next(x for x in os.listdir(os.path.join(repo, "Prompts")) if x.endswith("T001-2.md"))
            texto = open(os.path.join(repo, "Prompts", archivo), encoding="utf-8").read()
            assert "2 comandos colgados" in texto and "--script s1.gd" in texto and "WIP T001" in texto, texto
        finally:
            subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
            shutil.rmtree(base, ignore_errors=True)


def prueba_tope_de_una_tarea_se_avisa_y_se_amplia():
    """Al 70 % del tope se avisa, una vez. Pasado el tope, «reintentar» y «asignar» lo dicen en vez de prometer intentos, y
    solo se amplía para esa tarea y con el permiso del usuario."""
    base = copia()
    try:
        sys.path.insert(0, RAIZ)
        from harness.nucleo import db as dbmod
        from harness.nucleo import tanda
        proyecto_con_limites(base, ["Falso A", "Falso B"], {"tokens_por_tarea": 900, "intentos_sin_avance": 0},
                             [("Uno", "FALSO: lento 4\nFALSO: rompe falso/roto.md", ["falso/"])])
        cod, out = correr(base, "supervisor.py", "correr", timeout=120)
        b = dbmod.abrir(base)
        t = b.tarea("T001")
        assert t["estado"] == "bloqueada" and t["intentos"] == 1, (t, out[-1500:])  # gastó 1540: no se lanza otro
        avisos = [e["texto"] for e in b.eventos() if "de su tope (77 %)" in e["texto"]]
        assert len(avisos) == 1 and "700 de 900" in avisos[0], out[-2000:]
        for orden in (("reintentar", "T001", "ya está"), ("asignar", "T001", "Falso B")):
            cod, out = correr(base, "flujo.py", *orden)
            assert cod != 0 and "ya gastó 1 540 de los 900" in out and "--ampliar-tope" in out, out
        assert b.tarea("T001")["estado"] == "bloqueada" and not b.encargos("T001")
        # En la interfaz, la tecla r lo pregunta: es el usuario quien lo amplía.
        open(os.path.join(base, "pilot.py"), "w", encoding="utf-8").write(r"""
import asyncio, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness.interfaz.app import FlujoApp
async def main():
    app = FlujoApp(banner_animado=False, vigilar_codigo=False)
    async with app.run_test(size=(140, 44)) as pilot:
        await pilot.pause(0.8)
        app.sup.parar(esperar=True)
        await pilot.press("3"); await pilot.pause(0.8)
        await pilot.press("r"); await pilot.pause(0.4)
        assert type(app.screen).__name__ == "Confirmar" and "450" in app.screen.pregunta, app.screen
        await pilot.press("escape"); await pilot.pause(0.3)
        assert app.sup.db.tarea("T001")["estado"] == "bloqueada"
        await pilot.press("r"); await pilot.pause(0.4)
        app.sup.iniciar = lambda *a: None
        await pilot.click("#si"); await pilot.pause(0.5)
        assert app.sup.db.tarea("T001")["estado"] == "pendiente" and app.sup.db.meta("tope_tarea:T001") == "1990"
    print("tope ok")
asyncio.run(main())
""")
        cod, out = correr(base, "pilot.py", timeout=90)
        assert cod == 0 and "tope ok" in out, out[-2500:]
        b.borrar_meta("tope_tarea:T001")
        b.actualizar("T001", estado="bloqueada")
        cod, out = correr(base, "flujo.py", "reintentar", "T001", "ya está", "--ampliar-tope", "5000")
        assert cod != 0 and "--permiso" in out, out
        cod, out = correr(base, "flujo.py", "reintentar", "T001", "ya está", "--ampliar-tope", "5000", "--permiso", "Zuy: dale")
        assert cod == 0 and "ampliado a 6 540" in out, out
        assert "Zuy: dale" in open(os.path.join(base, "repo", "Auditorias", os.listdir(os.path.join(
            base, "repo", "Auditorias"))[0]), encoding="utf-8").read()
        cfg = json.load(open(os.path.join(base, "config.json"), encoding="utf-8"))
        from harness.nucleo.tareas import tope_de_tarea
        assert tope_de_tarea(b, cfg, "T001") == 6540 and tope_de_tarea(b, cfg, "T999") == 900  # solo esa
        cod, out = correr(base, "supervisor.py", "correr", timeout=120)
        assert b.tarea("T001")["intentos"] > 1, out[-1500:]
        # El aviso es urgente para el orquestador si recibe tandas, una vez; con una llamada por entrega no lo despierta.
        t2 = b.agregar("Dos", "x", ["dos/"])
        b.actualizar(t2, estado="corriendo")
        b.poner_meta(f"aviso_tope:{t2}", 900)
        b.actualizar("T001", estado="cancelada")
        tandas = {**cfg, "horario": {}, "orquestador": {"tanda": {"entregas": 3}}}
        assert "cerca de su tope" in tanda.motivo(b, tandas) and not tanda.motivo(b, {**cfg, "horario": {}})
        tanda.marcar(b, topes=tanda.cerca_del_tope(b, cfg, nuevas=True))
        assert not tanda.motivo(b, tandas)
        cod, out = correr(base, "flujo.py", "pendientes")
        assert f"CERCA DE SU TOPE: {t2}" in out, out
        b.cerrar()
    finally:
        subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)


def prueba_correccion_no_se_pierde_al_reasignar():
    """«corrige» y enseguida «asignar» (o un corte de cuota): el prompt lleva la corrección completa, hasta que la tarea
    vuelve a pasar las pruebas. «corrige --ejecutor» hace las dos cosas en una orden."""
    base = copia()
    try:
        sys.path.insert(0, RAIZ)
        from harness.nucleo import db as dbmod
        from harness.nucleo.supervisor import Supervisor
        repo = proyecto_con_limites(base, ["Falso A", "Falso B"], {}, [("Uno", "haz algo", ["falso/"])])
        cod, out = correr(base, "supervisor.py", "correr", timeout=120)
        largo = os.path.join(base, "puntos.txt")
        open(largo, "w", encoding="utf-8").write("1) falta el marco 34\n2) falta el marco 37\n")
        cod, out = correr(base, "flujo.py", "veredicto", "T001", "corrige", "--archivo", largo, "--ejecutor", "Falso B")
        assert cod == 0 and "2 renglones" in out and "→ Falso B" in out, out
        b = dbmod.abrir(base)
        t = b.tarea("T001")
        assert t["estado"] == "pendiente" and t["ejecutor"] == "Falso B", t
        sup = Supervisor(datos=base, cfg=json.load(open(os.path.join(base, "config.json"), encoding="utf-8")), base=b)
        a = sup.slots[0]
        # Lo que hace una reasignación de emergencia con la nota.
        b.actualizar("T001", nota="reasignada de Falso B a Falso A por emergencia (sin cuota)")
        texto = sup._componer_prompt(a, b.tarea("T001"), 2)
        assert "falta el marco 34" in texto and "falta el marco 37" in texto and "reasignada de Falso B" in texto, texto
        b.actualizar("T001", nota="corrección pedida por el orquestador: 1) falta el marco 34")
        assert sup._componer_prompt(a, b.tarea("T001"), 2).count("falta el marco 34") == 1  # sin repetirla
        # Bloqueada y reintentada: se acumulan, en orden.
        b.actualizar("T001", estado="bloqueada")
        cod, out = correr(base, "flujo.py", "reintentar", "T001", "usa la paleta nueva")
        texto = sup._componer_prompt(a, b.tarea("T001"), 2)
        assert cod == 0 and texto.index("marco 34") < texto.index("usa la paleta nueva"), (out, texto)
        # Notas: lo guardado se dice, y --reemplaza anula las anteriores.
        for i, extra in enumerate(([], [], ["--reemplaza"])):
            cod, out = correr(base, "flujo.py", "nota", "T001", f"versión {i}", *extra)
            assert cod == 0 and "1 renglón, 9 caracteres" in out, out
        texto = sup._componer_prompt(a, b.tarea("T001"), 2)
        assert "versión 2" in texto and "versión 0" not in texto and "reemplaza 2" in out, (out, texto)
        cod, out = correr(base, "supervisor.py", "correr", timeout=120)
        assert b.tarea("T001")["estado"] == "por_revisar" and not b.encargos("T001"), out[-1500:]
        prompts = sorted(os.listdir(os.path.join(repo, "Prompts")))
        assert "falta el marco 37" in open(os.path.join(repo, "Prompts", prompts[0]), encoding="utf-8").read() \
            or "falta el marco 37" in open(os.path.join(repo, "Prompts", prompts[-1]), encoding="utf-8").read(), prompts
        for mal in (("veredicto", "T001", "corrige"), ("nota", "T001"), ("veredicto", "acepta", "bien"),
                    ("veredicto", "T001", "acepta", "bien", "--ejecutor", "Falso A"),
                    ("nota", "T001", "x", "--archivo", largo)):
            cod, out = correr(base, "flujo.py", *mal)
            assert cod != 0 and "Traceback" not in out, (mal, out)
        b.cerrar()
    finally:
        subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)


def prueba_texto_cortado_por_cmd_no_se_guarda():
    """flujo.cmd pierde lo que sigue a un salto de línea: antes se guardaba el primer renglón como si fuera todo. Ahora no
    hace nada y lo dice; --archivo y la entrada estándar lo reciben entero."""
    base = copia()
    try:
        sys.path.insert(0, RAIZ)
        from harness.comun import ui as ui_copia
        from harness.nucleo import db as dbmod
        cmd = os.path.join(base, "flujo.cmd")
        open(cmd, "w", newline="\r\n").write(ui_copia.LANZADOR.replace("{codigo}", base))
        b = dbmod.abrir(base)
        tid = b.agregar("Uno", "x")
        notas = lambda: json.loads(b.meta(f"notas:{tid}") or "[]")  # noqa: E731

        def ps(orden):
            r = subprocess.run(["powershell", "-NoProfile", "-Command", orden], capture_output=True, text=True,
                               encoding="utf-8", errors="replace", env=ENV, timeout=60, cwd=base)
            return r.returncode, r.stdout + r.stderr
        cod, out = ps(f"& '{cmd}' nota {tid} \"primero`nsegundo`ntercero\"; exit $LASTEXITCODE")
        assert cod != 0 and "se perdieron 2" in out and "--archivo" in out and not notas(), out
        cod, out = ps(f"& '{cmd}' nota {tid} 'un renglon'; exit $LASTEXITCODE")
        assert cod == 0 and notas() == ["un renglon"], out
        r = subprocess.run([cmd, "nota", tid, "--archivo", "-", "--reemplaza"], input="uno\ndos\n", capture_output=True,
                           text=True, encoding="utf-8", errors="replace", env=ENV, timeout=60)
        assert r.returncode == 0 and notas() == ["uno\ndos"] and "2 renglones" in r.stdout, r.stdout + r.stderr
        b.cerrar()
    finally:
        shutil.rmtree(base, ignore_errors=True)


def prueba_ritmo_por_minuto_y_cache_de_una_hora():
    """Con un límite de tokens por minuto (propio o aprendido del primer aviso del proveedor), el cliente espera lo justo antes
    de pedir en vez de chocar con él. Con «cache_1h», Anthropic recibe la caché de una hora."""
    sys.path.insert(0, RAIZ)
    from harness.api import proveedores
    from harness.api.clientes import Cliente, cliente
    avisos = []
    s = ServidorFalso(op("listo", uso=(600, 10, 610)))
    antes = Cliente.VENTANA
    Cliente.VENTANA = 2
    try:
        c = cliente(proveedores.resolver({"api": "lmstudio", "url": s.url}), "", "m", "", [], tokens_minuto=1000,
                    avisar=avisos.append)
        c.usuario("hola")
        t0 = time.time()
        c.turno()
        assert time.time() - t0 < 1 and not avisos  # la primera, sin espera
        c.usuario("otra")
        c.turno()  # 600 + 600 pasaría el 95 % de 1000: espera a que la primera salga de la ventana
        assert time.time() - t0 >= 1.8 and "límite de 1 000 tokens por minuto" in avisos[0], avisos
        # Aprendido del aviso del proveedor, y avisado a quien lo guarda.
        por_minuto = {"codigo": 429, "cuerpo": {"error": {"message": "Quota exceeded for metric: generate_content_free_tier_input"
                      "_token_count, limit: 777, model: x, description: Generate content input tokens per minute limit "
                      "exceeded. Please retry in 0.1s."}}}
        s.respuestas = [por_minuto, op("listo", uso=(100, 10, 110))]
        aprendido = []
        c = cliente(proveedores.resolver({"api": "gemini", "url": s.url}), "", "m", "", [], avisar=avisos.append)
        c.al_aprender = aprendido.append
        c.usuario("hola")
        c.turno()
        assert c.tokens_minuto == 777 and aprendido == [777], (c.tokens_minuto, aprendido)
    finally:
        Cliente.VENTANA = antes
        s.cerrar()
    for una_hora, esperado in ((True, {"type": "ephemeral", "ttl": "1h"}), (False, {"type": "ephemeral"})):
        s = ServidorFalso(sse("end_turn", ({"type": "text", "text": ""}, [{"type": "text_delta", "text": "listo"}])))
        try:
            c = cliente(proveedores.resolver({"api": "anthropic", "url": s.url}), "x", "claude-opus-5-5", "", [], cache_1h=una_hora)
            c.usuario("hola")
            c.turno()
            assert s.pedidos[0]["cache_control"] == esperado, s.pedidos[0]["cache_control"]
        finally:
            s.cerrar()


def prueba_limite_de_un_modelo_no_saca_a_los_otros():
    """Los límites gratuitos de Gemini van por modelo: cuando el de uno se agota, quedan fuera los ejecutores de ese modelo,
    no los de otros modelos con la misma clave. Sin modelo en el error, toda la cuenta, como antes."""
    sys.path.insert(0, RAIZ)
    from harness.nucleo.cuota import mismo_modelo, modelo_del_limite
    from harness.nucleo import db as dbmod
    from harness.nucleo.supervisor import Supervisor
    error = ("límite diario agotado; retry after 13241 s. Gemini respondió 429: Quota exceeded for metric: generate_content_"
             "free_tier_requests, limit: 20, model: gemini-helium, description: Generate content requests per day limit")
    assert modelo_del_limite(error) == "gemini-helium" and modelo_del_limite("429 Too Many Requests") == ""
    assert mismo_modelo("gemini-helium", "gemini-4-helium") and not mismo_modelo("gemini-helium", "gemini-4-hydrogen")
    assert mismo_modelo("models/gemini-helium", "gemini-4-helium") and not mismo_modelo("", "gemini-4-helium")
    base = copia()
    try:
        def cambio(c):
            c["ejecutores"]["api-gemini"] = {"api": "gemini", "modelo": "gemini-4-hydrogen"}
            c["supervisor"] = {"ejecutores": [{"nombre": "Hydrogen", "cli": "api-gemini", "modelo": "gemini-4-hydrogen", "proveedor": "api-gemini"},
                                              {"nombre": "Helium", "cli": "api-gemini", "modelo": "gemini-4-helium", "proveedor": "api-gemini"},
                                              {"nombre": "Helium 2", "cli": "api-gemini", "modelo": "gemini-4-helium", "proveedor": "api-gemini"}]}
        config(base, cambio)
        b = dbmod.abrir(base)
        sup = Supervisor(datos=base, cfg=json.load(open(os.path.join(base, "config.json"), encoding="utf-8")), base=b)
        helium = next(x for x in sup.slots if x.nombre == "Helium")
        assert [x.nombre for x in sup._afectados(helium, error)] == ["Helium", "Helium 2"]
        assert [x.nombre for x in sup._afectados(helium, "Quota exceeded (429)")] == ["Hydrogen", "Helium", "Helium 2"]
        # «reactivar» devuelve solo a los del modelo que se cortó.
        for x in ("Helium", "Helium 2"):
            b.poner_sin_cuota(x, time.time() + 3600)
            b.poner_meta(f"corte:{x}", json.dumps({"texto": error}))
        b.poner_sin_cuota("Hydrogen", time.time() + 3600)
        cod, out = correr(base, "flujo.py", "reactivar", "Helium")
        assert cod == 0 and "Helium, Helium 2 vuelve" in out and b.sin_cuota("Hydrogen"), out
        b.cerrar()
    finally:
        shutil.rmtree(base, ignore_errors=True)


def prueba_limite_diario_de_una_api():
    """Un 429 por día no se reintenta a los minutos: el ejecutor queda fuera hasta que su proveedor empieza otro día. Con
    «max_peticiones_dia», no pasa de ahí ni se le da una tarea que no le alcanza."""
    import calendar
    sys.path.insert(0, RAIZ)
    from harness.api import dia, proveedores
    from harness.api.clientes import ErrorApi, cliente
    from harness.nucleo import db as dbmod
    from harness.nucleo.cuota import hasta_de_cuota
    from harness.nucleo.supervisor import Supervisor
    utc = lambda *a: calendar.timegm((*a, 0, 0))  # noqa: E731
    assert dia.hoy("gemini", utc(2026, 12, 16, 20)) == ("2026-12-16", utc(2026, 12, 17, 8))
    assert dia.hoy("gemini", utc(2026, 7, 1, 3)) == ("2026-06-30", utc(2026, 7, 1, 7))
    assert dia.hoy("gemini", utc(2026, 11, 1, 8))[1] == utc(2026, 11, 2, 8)  # el día que cambia la hora
    assert dia.hoy("nvidia", utc(2026, 7, 1, 3)) == ("2026-07-01", utc(2026, 7, 2, 0))
    por_dia = {"codigo": 429, "cuerpo": {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message":
               "Quota exceeded for metric: generate_content_free_tier_requests, limit: 20. Please retry in 33s.",
               "details": [{"violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]}]}}}
    s = ServidorFalso(por_dia)
    try:
        p = proveedores.resolver({"api": "gemini", "url": s.url})
        c = cliente(p, "", "m", "", [])
        c.usuario("hola")
        try:
            c.turno()
            raise AssertionError("tenía que fallar")
        except ErrorApi as e:
            assert e.tipo == "cuota" and len(s.pedidos) == 1, (e, len(s.pedidos))  # sin reintentos
            assert abs(hasta_de_cuota(str(e)) - dia.hoy("gemini")[1] - 60) < 5, e
        s.respuestas = [{**por_dia, "retry_after": "7200"}]  # otro proveedor que sí dice cuánto: se le cree
        c = cliente(proveedores.resolver({"api": "groq", "url": s.url}), "", "m", "", [])
        c.usuario("hola")
        try:
            c.turno()
        except ErrorApi as e:
            assert abs(hasta_de_cuota(str(e)) - time.time() - 7200) < 5, e
    finally:
        s.cerrar()
    # El tope propio corta a mitad del turno y saca al ejecutor hasta mañana.
    base = copia()
    s = ServidorFalso(lambda c: op(None, ("escribir", {"file_path": f"falso/a{len(c['messages'])}.md", "contenido": "x\n"})))
    try:
        proyecto_con_limites(base, ["Falso A"], {}, [])
        cod, out = correr(base, "supervisor.py", "api-agregar", "lmstudio", "--modelo", "m", "--nombre", "Api", "--url", s.url)
        assert cod == 0, out
        config(base, lambda c: c["ejecutores"]["api-lmstudio"].update(max_peticiones_dia=3))
        open(os.path.join(base, "entrada", "a.md"), "w", encoding="utf-8").write(
            "# Larga\n- Ejecutor: Api\n- Archivos: falso/\n```text\nhaz\n```\n")
        cod, out = correr(base, "supervisor.py", "correr", timeout=120)
        it = leer_base(base, "SELECT * FROM intentos ORDER BY id")
        assert len(s.pedidos) == 3 and [x["ejecutor"] for x in it] == ["Api", "Falso A"], (len(s.pedidos), it, out[-1500:])
        assert leer_base(base, "SELECT * FROM tareas")[0]["estado"] == "por_revisar", out[-1500:]
        cod, out = correr(base, "flujo.py", "cuota")
        assert "3 de 3 peticiones hoy" in out and "lo dijo la CLI" in out, out
        # Le queda una y su turno típico es de tres: no se le da otra tarea.
        b = dbmod.abrir(base)
        b.poner_sin_cuota("Api", 0)
        config(base, lambda c: c["ejecutores"]["api-lmstudio"].update(max_peticiones_dia=4))
        sup = Supervisor(datos=base, cfg=json.load(open(os.path.join(base, "config.json"), encoding="utf-8")), base=b)
        sup._revisar_peticiones()
        assert b.sin_cuota("Api") and "3 de 4 peticiones" in b.eventos()[-1]["texto"], b.eventos()[-3:]
        b.poner_sin_cuota("Api", 0)
        sup.cfg["ejecutores"]["api-lmstudio"]["max_peticiones_dia"] = 10
        sup._revisar_peticiones()
        assert not b.sin_cuota("Api")
        b.cerrar()
    finally:
        s.cerrar()
        subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)


def prueba_verificaciones_en_orden_de_llegada():
    """Tres verificaciones esperan el candado: empiezan en el orden en que lo pidieron y nunca dos a la vez. Una que murió en
    la fila no estorba."""
    base = copia()
    procesos = []
    try:
        repo = os.path.join(base, "repo")
        candado, orden = os.path.join(base, "p.lock"), os.path.join(base, "orden.txt")
        open(os.path.join(repo, "check.py"), "w").write(
            f"import time\nf = open({orden!r}, 'a')\nf.write('+')\nf.flush()\ntime.sleep(1.5)\nf.write('-')\nprint('1 passed')\n")
        config(base, lambda c: (c.update(repo=repo, horario={}),
                                c["verificacion"].update(candado=candado, pruebas=[sys.executable, "check.py"])))
        open(candado, "w").write("otro")
        os.makedirs(candado + ".fila")
        open(os.path.join(candado + ".fila", f"{1:020d}-999999"), "w").write("muerta")
        for n in ("a", "b", "c"):
            procesos.append(subprocess.Popen(py("verificar.py", n), cwd=base, env=ENV, stdout=subprocess.PIPE,
                                             stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace"))
            t0 = time.time()
            while len(os.listdir(candado + ".fila")) < len(procesos) and time.time() - t0 < 20:
                time.sleep(0.1)
            time.sleep(1.5)
        os.remove(candado)
        salidas = [p.communicate(timeout=90)[0] for p in procesos]
        assert all(p.returncode == 0 for p in procesos), salidas
        assert open(orden).read() == "+-+-+-", open(orden).read()
        fin = [json.load(open(os.path.join(base, "estado", f"verificacion-{n}.json"), encoding="utf-8"))["pasos"][0]["inicio"]
               for n in ("a", "b", "c")]
        assert fin == sorted(fin), (fin, salidas)
        assert "fila: 2 antes, sigue a" in ANSI.sub("", salidas[2]), salidas[2]
        assert not os.path.exists(candado) and not os.listdir(candado + ".fila")
    finally:
        for p in procesos:
            if p.poll() is None:
                p.kill()
        shutil.rmtree(base, ignore_errors=True)


def prueba_nace_de_otra_rama_con_lo_publicado():
    """Una tarea que nace de la rama de otra trae también lo que se publicó después. Si chocan, espera a que la otra se
    publique en vez de trabajar a ciegas."""
    base = copia()
    try:
        sys.path.insert(0, RAIZ)
        from harness.nucleo import db as dbmod
        from harness.nucleo.supervisor import Supervisor
        repo = proyecto_con_limites(base, ["Falso A"], {}, [])
        remoto = os.path.join(base, "remoto.git")

        def git(*a):
            r = subprocess.run(["git", "-C", repo, "-c", "user.name=p", "-c", "user.email=p@p", *a], capture_output=True,
                               text=True, encoding="utf-8")
            assert r.returncode == 0, r.stderr
            return r.stdout

        def commit(rama, desde, archivo, texto):
            git("checkout", "-q", "-B", rama, desde)
            open(os.path.join(repo, archivo), "w").write(texto)
            git("add", "-A")
            git("commit", "-qm", f"{rama}: {archivo}")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", remoto], check=True, capture_output=True)
        git("remote", "add", "origin", remoto)
        git("push", "-q", "origin", "main")
        b = dbmod.abrir(base)
        uno, dos, tres = (b.agregar(x, "x", [f"{x}.dat"]) for x in ("uno", "dos", "tres"))
        commit(f"tarea/{uno}", "main", "uno.dat", "de uno\n")
        commit("publicado", "main", "imagen.txt", "la imagen\n")
        git("push", "-q", "origin", "publicado:main")
        git("fetch", "-q", "origin")
        git("checkout", "-q", "main")
        b.actualizar(uno, estado="por_revisar", rama=f"tarea/{uno}")
        b.actualizar(dos, depende=[uno])
        b.actualizar(tres, depende=[uno])
        cfg = json.load(open(os.path.join(base, "config.json"), encoding="utf-8"))
        cfg["publicar"] = {"activo": True, "remoto": "origin", "rama": "main"}
        sup = Supervisor(datos=base, cfg=cfg, base=b)
        wt, rama = sup._preparar_worktree(sup.slots[0], b.tarea(dos), False)
        assert {"uno.dat", "imagen.txt"} <= set(os.listdir(wt)), os.listdir(wt)
        assert sup._avance(wt, dos) == ([], [])  # la unión no pasa por trabajo de la tarea
        # Lo publicado choca con la rama de la otra.
        commit("publicado", "origin/main", "uno.dat", "otra cosa\n")
        git("push", "-q", "origin", "publicado:main")
        git("fetch", "-q", "origin")
        git("checkout", "-q", "main")
        lanzadas = []
        sup._componer_prompt = lambda *a: lanzadas.append(a) or "x"
        sup._lanzar(sup.slots[0], b.tarea(tres))
        assert not lanzadas and b.tarea(tres)["estado"] == "pendiente" and b.tarea(tres)["intentos"] == 0
        b.actualizar(dos, estado="cancelada")
        assert f"se publique {uno}" in b.motivo_espera(b.tarea(tres)) and tres in b.detenidas()
        assert b.siguiente("Falso A", "falso") is None
        # La otra se publica (con el choque resuelto): ya puede nacer.
        commit(f"tarea/{uno}", f"tarea/{uno}", "uno.dat", "otra cosa\n")
        git("merge", "-q", "-m", "unida", "origin/main")
        git("push", "-q", "origin", f"tarea/{uno}:main")
        git("fetch", "-q", "origin")
        git("checkout", "-q", "main")
        b.actualizar(uno, estado="aceptada")
        b.poner_meta(f"publicada:{uno}", "publicada")
        assert b.siguiente("Falso A", "falso")["id"] == tres
        wt, rama = sup._preparar_worktree(sup.slots[0], b.tarea(tres), False)
        assert "imagen.txt" in os.listdir(wt) and open(os.path.join(wt, "uno.dat")).read() == "otra cosa\n"
        b.cerrar()
    finally:
        subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)


def prueba_sin_memoria_se_espera_y_no_gasta_intento():
    """Con poca memoria no se lanza nada, y se dice. Un fallo por falta de memoria se repite sin gastar intento, hasta dos
    veces; después cuenta como cualquiera."""
    base = copia()
    p = None
    try:
        sys.path.insert(0, RAIZ)
        from harness.comun import memoria
        assert memoria.libre_mb() is None or memoria.libre_mb() > 0
        assert memoria.fue_por_memoria(3221225477, 'ERROR: Parameter "mem" is null.') and memoria.fue_por_memoria(-1073741801, "")
        assert not memoria.fue_por_memoria(0, "out of memory") and not memoria.fue_por_memoria(1, "FAILED suma")
        repo = proyecto_con_limites(base, ["Falso A"], {"intentos_sin_avance": 0}, [("Uno", "x", ["falso/"])], max_intentos=1)
        veces = os.path.join(base, "veces.txt")
        open(os.path.join(repo, "check.py"), "w").write(
            f"import os, sys\nn = len(open({veces!r}).read()) if os.path.exists({veces!r}) else 0\nopen({veces!r}, 'a').write('x')\n"
            "if n < int(open(" + repr(veces + ".cuantas") + ").read()):\n    print('Parameter \"mem\" is null'); sys.exit(1)\n"
            "print('1 passed')\n")
        subprocess.run(["git", "-C", repo, "-c", "user.name=p", "-c", "user.email=p@p", "commit", "-qam", "check"], check=True)
        open(veces + ".cuantas", "w").write("2")
        libre = os.path.join(base, "libre.txt")
        open(libre, "w").write("300")
        p = subprocess.Popen(py("supervisor.py", "correr"), cwd=base, env={**ENV, "FLUJO_MEMORIA_LIBRE_MB": libre},
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        assert esperar_evento(base, "queda poca memoria virtual (300 MB", 30)
        time.sleep(2)
        assert not leer_base(base, "SELECT * FROM intentos")
        open(libre, "w").write("8000")
        p.wait(timeout=120)
        t, it = leer_base(base, "SELECT * FROM tareas")[0], leer_base(base, "SELECT * FROM intentos ORDER BY id")
        assert t["estado"] == "por_revisar" and len(it) == 3 and [x["total"] or 0 for x in it[1:]] == [0, 0], (t, it)
        # Si nunca pasa, no se repite para siempre.
        open(veces + ".cuantas", "w").write("99")
        open(os.path.join(base, "entrada", "b.md"), "w", encoding="utf-8").write(
            "# Dos\n- Archivos: b/\n```text\nFALSO: edita b/dos.md\n```\n")
        correr(base, "supervisor.py", "correr", timeout=120)
        t = leer_base(base, "SELECT * FROM tareas WHERE id='T002'")[0]
        assert t["estado"] == "bloqueada" and t["intentos"] == 3, t
        # Un comando del mecánico: lo mismo.
        spec = json.dumps({"tarea": "T9", "pasos": [f'"{sys.executable}" -c "raise MemoryError"']})
        r = subprocess.run([sys.executable, "-m", "harness.mecanico.mecanico_cli"], cwd=base, input=spec, capture_output=True,
                           text=True, encoding="utf-8", env={**ENV, "FLUJO_DATOS": base}, timeout=60)
        assert '"status": "SIN_MEMORIA"' in r.stdout, r.stdout + r.stderr
    finally:
        if p and p.poll() is None:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
        subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)


def prueba_pantalla_congelada_se_recupera():
    """Si muere el hilo con el que Textual escribe en la terminal, su fila se llena y quien dibuja se bloquea para siempre.
    Se pone otro hilo, se suelta al bloqueado y se sigue escribiendo."""
    import threading
    sys.path.insert(0, RAIZ)
    from textual.drivers._writer_thread import MAX_QUEUED_WRITES, WriterThread
    from harness.interfaz.app import anotar_error, revivir_dibujo

    class Terminal:
        falla, escrito = True, []

        def write(self, t):
            if self.falla:
                raise MemoryError("sin memoria")
            self.escrito.append(t)

        def flush(self):
            pass

    class Conductor:
        pass
    term, c, antes = Terminal(), Conductor(), threading.excepthook
    errores = []
    threading.excepthook = lambda x: errores.append(x.exc_type)
    try:
        c._writer_thread = WriterThread(term)
        c._writer_thread.start()
        assert not revivir_dibujo(c)  # vivo: no se toca
        c._writer_thread.write("a")
        c._writer_thread.join(timeout=5)
        viejo = c._writer_thread

        def dibujar():
            for _ in range(MAX_QUEUED_WRITES + 5):
                viejo.write("cuadro")
        h = threading.Thread(target=dibujar, daemon=True)
        h.start()
        h.join(timeout=1)
        assert h.is_alive() and errores == [MemoryError]  # así quedaba congelada
        term.falla = False
        assert revivir_dibujo(c) and c._writer_thread is not viejo
        h.join(timeout=5)
        assert not h.is_alive()
        c._writer_thread.write("de vuelta")
        c._writer_thread.stop()
        assert term.escrito == ["de vuelta"], term.escrito
    finally:
        threading.excepthook = antes
    d = tempfile.mkdtemp(prefix="flujo-prueba-errores-")
    try:
        anotar_error(d, "al dibujar", MemoryError("x"))
        assert "al dibujar: MemoryError" in open(os.path.join(d, "logs", "interfaz-errores.log"), encoding="utf-8").read()
    finally:
        shutil.rmtree(d, ignore_errors=True)


def prueba_orquestador_reintenta_tras_su_error():
    """Una tarea agota sus intentos por un prompt equivocado (rompe las pruebas) y el harness se pausa por la racha sin
    avance. El orquestador la reintenta él mismo con el prompt corregido y desde cero: vuelve a la cola, la pausa se
    levanta, pasa y queda en la auditoría. Su tope por tarea se respeta; el usuario (tecla r) no tiene ese tope."""
    base = copia()
    try:
        repo = proyecto_con_limites(base, ["Falso A"], {"intentos_sin_avance": 3},
                                    [("Uno", "FALSO: rompe falso/roto.md\nuno", ["falso/"])])
        config(base, lambda c: c["limites"].update(reintentos_orquestador=1))
        cod, out = correr(base, "supervisor.py", "correr", timeout=180)
        t = leer_base(base, "SELECT estado, intentos, max_intentos, rama FROM tareas WHERE id='T001'")[0]
        assert t["estado"] == "bloqueada" and t["intentos"] == 3, (t, out[-800:])
        meta = {r["clave"]: r["valor"] for r in leer_base(base, "SELECT clave, valor FROM meta")}
        assert meta.get("pausa") == "1" and "sin avance" in meta.get("pausa_motivo", ""), meta
        cod, out = correr(base, "flujo.py", "veredicto", "T001", "acepta", "x")  # aceptar una bloqueada sí se puede;
        cod, out = correr(base, "flujo.py", "reintentar", "T001", "y")          # reintentar solo bloqueada/fallida
        assert "se reintenta una bloqueada o fallida" in out, out
        sys.path.insert(0, RAIZ)
        from harness.nucleo import db as dbmod
        b = dbmod.abrir(base)
        b.actualizar("T001", estado="bloqueada")
        b.cerrar()
        open(os.path.join(base, "prompt.md"), "w", encoding="utf-8").write("# Uno\n```text\nuno, bien escrito\n```\n")
        cod, out = correr(base, "flujo.py", "reintentar", "T001", "el prompt pedía romper un archivo",
                          "--prompt", os.path.join(base, "prompt.md"), "--desde-cero")
        assert cod == 0 and "vuelve a la cola con 3 intento(s) nuevo(s)" in out and "se levanta la pausa" in out, out
        t = leer_base(base, "SELECT estado, max_intentos, descripcion FROM tareas WHERE id='T001'")[0]
        assert t["estado"] == "pendiente" and t["max_intentos"] == 6 and t["descripcion"] == "uno, bien escrito", t
        assert "tarea/T001" not in subprocess.run(["git", "-C", repo, "branch"], capture_output=True, text=True).stdout
        cod, out = correr(base, "supervisor.py", "correr", timeout=180)
        t = leer_base(base, "SELECT estado FROM tareas WHERE id='T001'")[0]
        assert t["estado"] == "por_revisar", (t, out[-800:])
        aud = next(x for x in os.listdir(os.path.join(repo, "Auditorias")) if x.endswith("T001.md"))
        texto = open(os.path.join(repo, "Auditorias", aud), encoding="utf-8").read()
        assert "**Reintento**" in texto and "prompt corregido" in texto and "desde cero" in texto, texto[-800:]
        b = dbmod.abrir(base)
        b.actualizar("T001", estado="bloqueada")
        b.cerrar()
        cod, out = correr(base, "flujo.py", "reintentar", "T001", "otra vez")
        assert cod != 0 and "ahora decide el usuario" in out, out  # tope del orquestador (1 en esta prueba)
    finally:
        subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)


def prueba_arranque_fallido_compilados_y_reanudar():
    """Un fallo al arrancar (sin consumo ni cambios) no gasta intentos: una vez más y luego bloqueada como
    configuración. Lo que deja la verificación sin seguimiento (un dist/ compilado) no entra al commit ni pasa a la
    tarea siguiente. «flujo.cmd reanudar» quita también la pausa del supervisor."""
    base = copia()
    try:
        repo = proyecto_con_limites(base, ["Falso A"], {"intentos_sin_avance": 0},
                                    [("Rota", "FALSO: no-arranca\nx", ["a/"]), ("Buena", "y", ["falso/"])])
        # La verificación «compila»: deja panel/web/dist/app.js sin seguimiento.
        open(os.path.join(repo, "check.py"), "a").write(
            "os.makedirs('panel/web/dist', exist_ok=True)\nopen('panel/web/dist/app.js', 'w').write('x')\n")
        subprocess.run(["git", "-C", repo, "commit", "-qam", "check compila"], capture_output=True)
        cod, out = correr(base, "supervisor.py", "correr", timeout=180)
        t = {x["id"]: x for x in leer_base(base, "SELECT id, estado, intentos, max_intentos, nota FROM tareas")}
        assert t["T001"]["estado"] == "bloqueada" and "falló al arrancar" in t["T001"]["nota"], (t, out[-800:])
        assert t["T001"]["max_intentos"] - t["T001"]["intentos"] == 3, t["T001"]  # no gastó intentos
        assert t["T002"]["estado"] == "por_revisar", t
        arbol = subprocess.run(["git", "-C", repo, "ls-tree", "-r", "--name-only", "tarea/T002"], capture_output=True,
                               text=True).stdout
        assert "falso/T002.md" in arbol and "dist" not in arbol, arbol
        wt = os.path.join(base, "wt", "falso-a")
        assert not os.path.exists(os.path.join(wt, "panel", "web", "dist")), "el compilado quedó en el worktree"
        sys.path.insert(0, RAIZ)
        from harness.nucleo import db as dbmod
        b = dbmod.abrir(base)
        b.poner_meta("pausa", "1")
        b.poner_meta("pausa_motivo", "4 intentos seguidos sin avance verificado")
        b.cerrar()
        cod, out = correr(base, "flujo.py", "reanudar")
        assert "la del supervisor" in out, out
        assert {r["clave"]: r["valor"] for r in leer_base(base, "SELECT clave, valor FROM meta")}["pausa"] == "0"
    finally:
        subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)


def prueba_cierre_de_turno_claude_y_opencode():
    """Lo que tiró turnos en SXGPC (2026-12-14): un error de la API de Claude llega con subtype «success»; OpenCode
    cancela al final un turno ya entregado, y sus permisos no regían porque el turno iba al servicio de fondo."""
    base = copia()
    try:
        sys.path.insert(0, RAIZ)
        from harness.ejecutores.adaptadores import AdaptadorClaude, AdaptadorOpenCode
        from harness.nucleo.cuota import es_sin_sesion, hasta_de_cuota
        fin = AdaptadorClaude().traducir({"type": "result", "subtype": "success", "is_error": True, "usage": {},
                                          "result": "Failed to authenticate: this login reached its time limit"})[0]
        assert fin["status"] == "ERROR" and es_sin_sesion(fin["status"], fin["error"]), fin
        assert not es_sin_sesion("SUCCESS", "agregué el error «not logged in»")
        o = AdaptadorOpenCode()
        paso = lambda r: {"type": "step_finish", "part": {"reason": r, "tokens": {"input": 5, "output": 2}}}  # noqa: E731
        error = {"type": "error", "error": {"type": "unknown", "message": "Cancelled a request for input: Web Search"}}
        o.traducir(paso("tool-calls"))
        assert o.traducir(error)[0]["t"] == "fin" and o.fin_por_salida(1, {}) == "ERROR_1"  # a mitad: sí es un error
        o.traducir(paso("stop"))
        assert all(x["t"] != "fin" for x in o.traducir(error)) and o.fin_por_salida(1, {}) == "SUCCESS"
        o.traducir({"type": "step_start", "sessionID": "s"})
        fin = o.traducir({"type": "error", "error": {"type": "provider.free-limit", "message": "Free usage limit reached",
                                                     "status": 429, "retryAfterMs": 4027000}})[0]
        assert fin["status"] == "CUOTA" and hasta_de_cuota(fin["error"], 1000) == 5027, fin
        # --standalone solo si esa versión lo tiene; lo que nadie puede contestar se niega.
        for texto, hay in (("--standalone  Run with a private server", True), ("--model", False)):
            cli = os.path.join(base, "oc.cmd")
            open(cli, "w").write(f"@echo {texto}\r\n")
            assert ("--standalone" in AdaptadorOpenCode().comando(cli, "", "m", "", "", {}, "")) is hay
        o.entorno({"permitidos": ["git status*"]}, os.path.join(base, "p.json"))
        p = json.load(open(os.path.join(base, "p.json"), encoding="utf-8"))["permission"]
        assert p["websearch"] == p["question"] == p["webfetch"] == "deny" and p["bash"]["*"] == "deny", p
    finally:
        shutil.rmtree(base, ignore_errors=True)


def prueba_fallas_primero_en_el_resumen():
    """El resumen dice las pruebas que fallaron, no seis al azar que pasaron; config.json puede dar sus expresiones."""
    sys.path.insert(0, RAIZ)
    from harness.verificacion.verificar import fallas_pruebas, resumen_pruebas
    salida = ("ok engine/a.gd::test_uno\nERROR: capa: un error esperado por una prueba\n"
              "FALLA  engine/b.gd::test_dos  -> esperaba 3\nok engine/c.gd::test_tres\n3 pruebas, 1 fallos\n"
              "Ran 72 tests in 8.5s\nRESULTADO: FALLA\n")
    assert fallas_pruebas(salida) == (["FALLA engine/b.gd::test_dos -> esperaba 3"], 1), fallas_pruebas(salida)
    assert resumen_pruebas(salida) == "3 pruebas, 1 fallos · Ran 72 tests in 8.5s · RESULTADO: FALLA"
    assert resumen_pruebas("ok  \tpkg/a\t0.003s\nFAIL\tpkg/b\t0.1s\n") == "ok pkg/a 0.003s · FAIL pkg/b 0.1s"
    assert fallas_pruebas("Traceback\nKeyError: 'x'\n") == (["Traceback", "KeyError: 'x'"], 0)
    conf = {"resumen": [r"^TOTAL .*"], "fallas": [r"^MAL .*", "("]}
    assert resumen_pruebas("TOTAL 5\nMAL uno\n", conf) == "TOTAL 5"
    assert fallas_pruebas("TOTAL 5\nMAL uno\n", conf) == (["MAL uno"], 1)


def prueba_duda_detiene_y_traspaso_completo():
    """Si las pruebas fallan y el ejecutor dejó una DUDA, no se reintenta a ciegas: pasa al orquestador, que la
    contesta (sin gastar su tope de reintentos). El reintento recibe qué falló, la DUDA, la respuesta y sus notas."""
    base = copia()
    try:
        repo = proyecto_con_limites(base, ["Falso A"], {"reintentos_orquestador": 1}, [
            ("Uno", "FALSO: rompe falso/roto.md\nFALSO: duda necesito permiso para tocar check.py\nuno", ["falso/"])])
        cod, out = correr(base, "supervisor.py", "correr", timeout=180)
        t = leer_base(base, "SELECT * FROM tareas")[0]
        assert t["estado"] == "bloqueada" and t["intentos"] == 1, (t, out[-800:])
        assert t["nota"].startswith("DUDA del ejecutor: necesito permiso para tocar check.py"), t["nota"]
        cod, out = correr(base, "flujo.py", "pendientes")
        assert "necesito permiso para tocar check.py" in out, out
        cod, out = correr(base, "flujo.py", "nota", "T001", "usa la ruta nueva")
        assert cod == 0 and "próximo intento" in out, out
        largo = "permiso concedido; " + "detalle " * 120 + "FIN-DEL-MOTIVO"
        cod, out = correr(base, "flujo.py", "reintentar", "T001", largo)
        assert cod == 0, out
        assert not leer_base(base, "SELECT * FROM meta WHERE clave='reintentos:T001'")  # contestar no cuenta
        correr(base, "supervisor.py", "correr", timeout=180)
        p = next(x for x in os.listdir(os.path.join(repo, "Prompts")) if x.endswith("T001-2.md"))
        texto = open(os.path.join(repo, "Prompts", p), encoding="utf-8").read()
        for x in ("FAILED roto.md", "Pruebas que fallaron (1)", "DUDA del ejecutor anterior: necesito permiso", "permiso concedido",
                  "FIN-DEL-MOTIVO", "- usa la ruta nueva", "sin commit en tu worktree: falso/T001.md, falso/roto.md"):
            assert x in texto, (x, texto)
        cod, out = correr(base, "flujo.py", "archivos", "T001", "falso/", "check.py")
        assert cod == 0 and json.loads(leer_base(base, "SELECT archivos FROM tareas")[0]["archivos"]) == ["falso/", "check.py"]
    finally:
        subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)


def prueba_cambiar_de_tarea_guarda_el_avance():
    """Un intento falla y el mismo ejecutor toma otra tarea más urgente antes del reintento: el avance sin commit no se
    pierde, queda en un commit provisional de su rama y el reintento sabe dónde está."""
    base = copia()
    p = None
    try:
        repo = proyecto_con_limites(base, ["Falso A"], {"intentos_sin_avance": 0}, [
            ("Uno", "FALSO: lento 5\nFALSO: rompe falso/roto.md\nuno", ["falso/"])], max_intentos=2)
        p = subprocess.Popen(py("supervisor.py", "correr"), cwd=base, env=ENV, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
        esperar_evento(base, "Falso A toma T001")
        tmp = os.path.join(base, "dos.tmp")
        open(tmp, "w", encoding="utf-8").write("# Dos\n- Prioridad: 5\n- Archivos: b/\n```text\nFALSO: edita b/dos.md\n```\n")
        os.replace(tmp, os.path.join(base, "entrada", "dos.md"))
        p.wait(timeout=180)
        orden = [x["tarea"] for x in leer_base(base, "SELECT tarea FROM intentos ORDER BY id")]
        assert orden == ["T001", "T002", "T001"], orden
        archivo = next(x for x in os.listdir(os.path.join(repo, "Prompts")) if x.endswith("T001-2.md"))
        texto = open(os.path.join(repo, "Prompts", archivo), encoding="utf-8").read()
        assert "Avance anterior en commits de tu rama" in texto and "WIP T001" in texto, texto
        g = lambda *a: subprocess.run(["git", "-C", repo, *a], capture_output=True, text=True).stdout  # noqa: E731
        assert "falso/roto.md" in g("ls-tree", "-r", "--name-only", "tarea/T001")
        assert "falso/" not in g("ls-tree", "-r", "--name-only", "tarea/T002")  # no se mezcla con la otra
    finally:
        if p and p.poll() is None:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
        subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)


def prueba_sesion_vencida_y_consumo_de_un_turno_cortado():
    """Una sesión vencida no gasta intentos: ese ejecutor queda fuera hasta «reactivar» y la tarea pasa a otro. Lo que
    gastó un turno que acabó en error se cuenta. Si el corte dejó el trabajo hecho, solo falta verificarlo."""
    base = copia()
    try:
        proyecto_con_limites(base, ["Falso A", "Falso B"], {"intentos_sin_avance": 0}, [
            ("Uno", "FALSO: sesion-vencida Falso A\nuno", ["falso/"])])
        config(base, lambda c: c["supervisor"].update(respaldo={"Falso A": ["Falso B"]}))
        cod, out = correr(base, "supervisor.py", "correr", timeout=180)
        t = leer_base(base, "SELECT * FROM tareas")[0]
        assert t["estado"] == "por_revisar" and t["max_intentos"] - t["intentos"] == 2, (t, out[-900:])
        assert "la sesión de su CLI venció" in out and "flujo.cmd reactivar Falso A" in out, out[-900:]
        assert "Falso A: sesión vencida" in correr(base, "flujo.py", "cuota")[1]
        assert "SIN SESIÓN (1): Falso A" in correr(base, "flujo.py", "pendientes")[1]
        correr(base, "flujo.py", "reactivar", "Falso A")
        assert "✔ Falso A: con cuota" in correr(base, "flujo.py", "cuota")[1]
        # Dos: A edita y se queda sin cuota; B no tiene nada que agregar. El trabajo de A se verifica igual.
        open(os.path.join(base, "entrada", "dos.md"), "w", encoding="utf-8").write(
            "# Dos\n- Ejecutor: Falso A\n- Archivos: b/\n```text\nFALSO: edita b/dos.md\nFALSO: sin-cuota Falso A\n"
            "FALSO: no-edita Falso B\n```\n")
        cod, out = correr(base, "supervisor.py", "correr", timeout=180)
        its = leer_base(base, "SELECT ejecutor, estado, total FROM intentos WHERE tarea='T002' ORDER BY id")
        assert its[0]["estado"] == "CUOTA" and its[0]["total"] == 700, its
        assert len(its) == 2 and leer_base(base, "SELECT estado FROM tareas WHERE id='T002'")[0]["estado"] == "por_revisar", \
            (its, out[-900:])
    finally:
        subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)


def prueba_registro_comun_y_publicandose():
    """Un registro que la publicación une sola no impide el paralelo; los archivos de una tarea que se está publicando
    siguen ocupados. Una corrección deja al menos dos intentos."""
    sys.path.insert(0, RAIZ)
    from harness.nucleo import db, publicar
    from harness.nucleo.comandos import dar_veredicto
    d = tempfile.mkdtemp(prefix="flujo-prueba-comun-")
    b = None
    try:
        assert publicar.compartidos({}) == () and "*.md" in publicar.compartidos({"publicar": {"activo": True}})
        b = db.abrir(d)
        uno = b.agregar("uno", "", ["a.py", "docs/DECISIONES.md"])
        dos = b.agregar("dos", "", ["b.py", "docs/DECISIONES.md"])
        b.actualizar(uno, estado="corriendo")
        assert b.siguiente("X") is None and "pisa archivos" in b.motivo_espera(b.tarea(dos))
        b.compartidos = ("*.md",)
        assert b.siguiente("X")["id"] == dos and b.motivo_espera(b.tarea(dos)) == ""
        assert db.conflicto([], ["docs/x.md"], b.compartidos)  # sin declarar archivos sigue corriendo sola
        b.actualizar(uno, estado="aceptada")
        b.actualizar(dos, archivos=["a.py"])
        b.poner_meta(f"publicando:{uno}", time.time())
        assert b.siguiente("X") is None and "se está publicando" in b.motivo_espera(b.tarea(dos))
        b.poner_meta(f"publicando:{uno}", time.time() - 4000)  # marca vieja, de un corte
        assert b.siguiente("X")["id"] == dos
        b.actualizar(dos, estado="por_revisar", intentos=3)
        dar_veredicto(b, {"repo": d}, dos, "corrige", "falta algo")
        assert b.tarea(dos)["max_intentos"] == 5, b.tarea(dos)
    finally:
        if b:
            b.cerrar()
        shutil.rmtree(d, ignore_errors=True)


def prueba_al_dia_y_primera_subida():
    """La auditoría que se sube es la misma que queda en la carpeta (ya dice «Publicada»), y «al-dia» avanza la rama
    local sin estorbos ni perder lo que esté a medias. En un remoto vacío se dice cómo hacer la primera subida."""
    base = copia()
    try:
        repo = proyecto_con_limites(base, ["Falso A"], {}, [("Uno", "uno", ["falso/T001.md"])])
        remoto = os.path.join(base, "remoto.git")
        g = lambda *a, cwd=repo: subprocess.run(["git", "-C", cwd, *a], capture_output=True, text=True,  # noqa: E731
                                                encoding="utf-8", errors="replace").stdout
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", remoto], check=True, capture_output=True)
        g("remote", "add", "origin", remoto)
        config(base, lambda c: c.__setitem__("publicar", {"activo": True, "remoto": "origin", "rama": "main"}))
        correr(base, "supervisor.py", "correr", timeout=180)
        cod, out = correr(base, "flujo.py", "veredicto", "T001", "acepta", "bien")
        assert "la primera subida la hace el usuario" in out, out
        g("push", "-q", "origin", "main")
        cod, out = correr(base, "flujo.py", "publicar", "T001")
        assert "publicada en origin/main" in out, out
        assert "detrás de lo publicado" in correr(base, "flujo.py", "pendientes")[1]
        aud = next(x for x in os.listdir(os.path.join(repo, "Auditorias")) if x.endswith("T001.md"))
        assert "**Publicada:** publicada en origin/main" in g("show", f"main:Auditorias/{aud}", cwd=remoto)
        prompt = next(x for x in os.listdir(os.path.join(repo, "Prompts")))
        open(os.path.join(repo, "Prompts", prompt), "a", encoding="utf-8").write("apunte mío\n")  # distinto del publicado
        open(os.path.join(repo, "check.py"), "a").write("# a medias\n")
        cod, out = correr(base, "flujo.py", "al-dia")
        assert cod == 0 and "avanzó" in out, out
        assert g("rev-parse", "main") == g("rev-parse", "main", cwd=remoto)
        sucio = g("status", "--porcelain").split()
        assert sorted(sucio[1::2]) == sorted([f"Prompts/{prompt}", "check.py"]), sucio  # la auditoría quedó limpia
        assert "apunte mío" in open(os.path.join(repo, "Prompts", prompt), encoding="utf-8").read()
        assert "# a medias" in open(os.path.join(repo, "check.py")).read()
    finally:
        subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)


def prueba_revisar_avisa_modelo_que_la_cli_no_tiene():
    """Si la CLI lista sus modelos y el configurado no está, revisar avisa (no lo da por error ni lo cambia)."""
    base = copia()
    try:
        open(os.path.join(base, "agy_falso.py"), "w").write(
            "import sys\nif sys.argv[1:] == ['models']:\n    print('gemini-5-orbit-low\\ngemini-5-orbit-medium')\n")
        open(os.path.join(base, "agy.cmd"), "w").write(f'@"{sys.executable}" "{os.path.join(base, "agy_falso.py")}" %*\r\n')
        config(base, lambda c: c["ejecutores"]["gemini"].update(exe=os.path.join(base, "agy.cmd"),
                                                                 modelo="gemini-4-neon-medium"))
        cod, out = correr(base, "flujo.py", "revisar")
        assert "! el modelo «gemini-4-neon-medium» de gemini no aparece" in out, out
        config(base, lambda c: c["ejecutores"]["gemini"].update(modelo="gemini-5-orbit-medium"))
        cod, out = correr(base, "flujo.py", "revisar")
        assert "no aparece" not in out, out
    finally:
        shutil.rmtree(base, ignore_errors=True)


def prueba_paralelo_y_motivo_de_espera():
    """Dos ejecutores corren a la vez si sus tareas declaran archivos distintos. Una tarea sin «- Archivos:» no corre
    junto a ninguna: se avisa al encolarla y «cola» y «pendientes» dicen por qué espera."""
    base = copia()
    p = None
    try:
        proyecto_con_limites(base, ["Falso A", "Falso B"], {"intentos_sin_avance": 0}, [])
        tareas = [("1", "# Uno\n- Ejecutor: Falso A\n- Archivos: a/\n```text\nFALSO: lento 8\nFALSO: edita a/uno.md\nx\n```\n"),
                  ("2", "# Dos\n- Ejecutor: Falso B\n- Archivos: b/\n```text\nFALSO: lento 8\nFALSO: edita b/dos.md\ny\n```\n"),
                  ("3", "# Tres\n- Ejecutor: Falso B\n```text\nz\n```\n")]
        for i, (n, texto) in enumerate(tareas):
            path = os.path.join(base, "entrada", f"{n}.md")
            open(path, "w", encoding="utf-8").write(texto)
            os.utime(path, (time.time() + i, time.time() + i))
        p = subprocess.Popen(py("supervisor.py", "correr"), cwd=base, env=ENV, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
        t0 = time.time()
        while time.time() - t0 < 60:
            corriendo = [x["id"] for x in leer_base(base, "SELECT id FROM tareas WHERE estado='corriendo'")] \
                if os.path.exists(os.path.join(base, "flujo.db")) else []
            if len(corriendo) == 2:
                break
            time.sleep(0.3)
        assert sorted(corriendo) == ["T001", "T002"], corriendo  # los dos ejecutores a la vez
        cod, out = correr(base, "flujo.py", "cola")
        assert "T003" in out and "no declaró «- Archivos:»" in out, out
        cod, out = correr(base, "flujo.py", "pendientes")
        assert "EN ESPERA POR ARCHIVOS (1)" in out, out
        assert esperar_evento(base, "T003 no declaró «- Archivos:»", 10)
        p.wait(timeout=180)
        t = {x["id"]: x["estado"] for x in leer_base(base, "SELECT id, estado FROM tareas")}
        assert t == {"T001": "por_revisar", "T002": "por_revisar", "T003": "por_revisar"}, t
    finally:
        if p and p.poll() is None:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
        subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)


def leer_base(base, sql):
    import sqlite3
    cx = sqlite3.connect(os.path.join(base, "flujo.db"))
    cx.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in cx.execute(sql)]
    finally:
        cx.close()


def prueba_tope_de_tokens_por_tarea_antes_y_durante_el_turno():
    """Antes de lanzar: con lo gastado ya en el tope, la tarea pasa a Para ti. Durante: con el consumo parcial del
    latido (CLIs que lo informan por partes) el turno se corta al llegar."""
    base = copia()
    try:
        proyecto_con_limites(base, ["Falso A"], {"tokens_por_tarea": 2000, "intentos_sin_avance": 0},
                             [("Rompe", "FALSO: rompe roto.txt", ["roto.txt", "falso/"])])
        cod, out = correr(base, "supervisor.py", "correr", timeout=180)
        t = leer_base(base, "SELECT * FROM tareas")[0]
        assert t["estado"] == "bloqueada" and "tope de tokens por tarea (3 080 de 2 000)" in t["nota"], (t, out[-1500:])
        assert t["intentos"] == 2, t  # el tercer intento no se lanzó
    finally:
        shutil.rmtree(base, ignore_errors=True)
    base = copia()
    try:
        proyecto_con_limites(base, ["Falso A"], {"tokens_por_tarea": 500, "intentos_sin_avance": 0},
                             [("Larga", "FALSO: lento 30", ["falso/"])])
        t0 = time.time()
        cod, out = correr(base, "supervisor.py", "correr", timeout=180)
        assert time.time() - t0 < 25, "no cortó a mitad del turno"
        t = leer_base(base, "SELECT * FROM tareas")[0]
        it = leer_base(base, "SELECT estado FROM intentos")
        assert t["estado"] == "bloqueada" and "tope de tokens por tarea" in t["nota"], (t, out[-1500:])
        assert [x["estado"] for x in it] == ["DETENIDO"], it
    finally:
        subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)


def prueba_tope_diario_y_pausa_sin_avance():
    """Tope diario: al llegar no se lanza nada nuevo y «correr» termina avisando. Racha: N intentos seguidos sin
    avance verificado pausan el harness."""
    base = copia()
    try:
        proyecto_con_limites(base, ["Falso A"], {"tokens_por_dia": 3000, "tokens_por_tarea": 0},
                             [("Uno", "uno", ["falso/T001.md"]), ("Dos", "dos", ["falso/T002.md"]),
                              ("Tres", "tres", ["falso/T003.md"])])
        cod, out = correr(base, "supervisor.py", "correr", timeout=180)
        assert "Tope diario alcanzado: 1 tarea(s) esperan a mañana" in out, out[-1500:]
        est = {t["id"]: t["estado"] for t in leer_base(base, "SELECT id, estado FROM tareas")}
        assert est == {"T001": "por_revisar", "T002": "por_revisar", "T003": "pendiente"}, est
    finally:
        shutil.rmtree(base, ignore_errors=True)
    base = copia()
    try:
        proyecto_con_limites(base, ["Falso A"], {"intentos_sin_avance": 3, "tokens_por_tarea": 0},
                             [("Rompe 1", "FALSO: rompe r1.txt", ["r1.txt", "falso/T001.md"]),
                              ("Rompe 2", "FALSO: rompe r2.txt", ["r2.txt", "falso/T002.md"])])
        cod, out = correr(base, "supervisor.py", "correr", timeout=180)
        assert "3 intentos seguidos sin avance verificado" in out and "En pausa" in out, out[-1500:]
        assert len(leer_base(base, "SELECT id FROM intentos")) == 3
        assert leer_base(base, "SELECT valor FROM meta WHERE clave='pausa'")[0]["valor"] == "1"
    finally:
        shutil.rmtree(base, ignore_errors=True)


def prueba_muestra_maxima_de_imagenes():
    """Cualquier CLI: ejecutor.py corta el turno al pasar la muestra. Claude: el hook niega la lectura de más."""
    base = copia()
    try:
        proyecto_con_limites(base, ["Falso A"], {"imagenes_por_turno": 5}, [("Fotos", "FALSO: imagenes 8", ["falso/"])],
                             max_intentos=1)
        cod, out = correr(base, "supervisor.py", "correr", timeout=180)
        it = leer_base(base, "SELECT estado FROM intentos")
        t = leer_base(base, "SELECT * FROM tareas")[0]
        assert [x["estado"] for x in it] == ["DETENIDO"] and t["estado"] == "bloqueada", (it, t, out[-1200:])
        assert "más de 5 imágenes" in out, out[-1200:]
    finally:
        shutil.rmtree(base, ignore_errors=True)
    d = tempfile.mkdtemp(prefix="flujo-hook-")
    try:
        env = dict(ENV, FLUJO_CONTADOR_IMAGENES=os.path.join(d, "n"), FLUJO_LIMITE_IMAGENES="5")
        codigos = []
        for i in range(7):
            ruta = f"C:/x/foto{i}.png" if i != 3 else "C:/x/codigo.py"
            r = subprocess.run([sys.executable, os.path.join(RAIZ, "harness", "hooks", "limite_lecturas.py")], env=env,
                               input=json.dumps({"tool_name": "Read", "tool_input": {"file_path": ruta}}),
                               capture_output=True, text=True, encoding="utf-8")
            codigos.append(r.returncode)
        assert codigos == [0, 0, 0, 0, 0, 0, 2], codigos  # 6 imágenes y un .py: la sexta imagen se niega
        assert "muestra máxima 5" in r.stderr, r.stderr
    finally:
        shutil.rmtree(d, ignore_errors=True)


def prueba_cli_generica_y_ejecutores_dinamicos():
    """Una CLI nueva sin escribir Python (adaptador genérico) y ejecutores que se suman y quitan con un comando."""
    base = copia()
    try:
        repo = proyecto_con_limites(base, ["Falso A"], {}, [])
        gen = os.path.join(base, "gen_cli.py")
        open(gen, "w", encoding="utf-8").write(
            "import sys\nprint('leyendo la tarea')\nopen('generico.txt', 'w').write('hecho\\n')\n"
            "print('DECISIÓN: archivo nuevo'); print('DUDA: ninguna'); print('PENDIENTE: nada')\n")
        cod, out = correr(base, "supervisor.py", "cli-agregar", "eco", "--comando", f"{sys.executable} {gen} {{prompt}}",
                          "--nombre", "Eco", "--banner", "ECO")
        assert cod == 0 and "declarada" in out, out
        cod, out = correr(base, "supervisor.py", "ejecutor-agregar", "Eco 1", "--cli", "eco")
        assert cod == 0 and "2 ejecutores" in out, out
        for args, error in ((["ejecutor-agregar", "Eco 1", "--cli", "eco"], "ya hay"),
                            (["ejecutor-agregar", "X", "--cli", "nada"], "no conozco la CLI")):
            cod, out = correr(base, "supervisor.py", *args)
            assert cod != 0 and error in out, out
        open(os.path.join(base, "entrada", "t.md"), "w", encoding="utf-8").write(
            "# Genérica\n- Ejecutor: Eco 1\n- Archivos: generico.txt\n```text\nhaz algo\n```\n")
        cod, out = correr(base, "supervisor.py", "correr", timeout=180)
        t = leer_base(base, "SELECT * FROM tareas")[0]
        it = leer_base(base, "SELECT * FROM intentos")[0]
        assert t["estado"] == "por_revisar" and it["ejecutor"] == "Eco 1" and it["total"] is None, (t, it, out[-1500:])
        assert "generico.txt" in it["cambios"] and "archivo nuevo" in (it["entrega"] or ""), it
        log = open(os.path.join(base, it["log"]), encoding="utf-8").read()
        assert "salida_texto" in log and "leyendo la tarea" in log, log[:500]
        r = subprocess.run(["git", "-C", repo, "show", "tarea/T001:generico.txt"], capture_output=True, text=True)
        assert r.stdout == "hecho\n", r.stdout + r.stderr
        cod, out = correr(base, "supervisor.py", "ejecutor-quitar", "Eco 1")
        assert cod == 0 and "quedan 1" in out, out
        cod, out = correr(base, "supervisor.py", "ejecutor-quitar", "Falso A")
        assert cod != 0 and "último ejecutor" in out, out
    finally:
        subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)


def prueba_instrucciones_lecciones_y_pendientes():
    """Instrucciones base + del proyecto antes de cada tarea; una LECCIÓN propuesta va a LECCIONES.md y, aprobada,
    va en los prompts desde la próxima tarea, aunque se actualice el harness; «pendientes» resume lo que necesita al orquestador."""
    base = copia()
    try:
        repo = proyecto_con_limites(base, ["Falso A"], {}, [("Uno", "FALSO: leccion Corre check.py antes de editar",
                                                              ["falso/T001.md"])])
        open(os.path.join(base, "instrucciones.md"), "w", encoding="utf-8").write("Proyecto: usa tabuladores.\n")
        cod, out = correr(base, "supervisor.py", "correr", timeout=180)
        assert cod == 0, out[-1200:]
        prompt = open(os.path.join(repo, "Prompts", next(x for x in os.listdir(os.path.join(repo, "Prompts")))),
                      encoding="utf-8").read()
        assert "Reglas del harness" in prompt and "Proyecto: usa tabuladores." in prompt and "LECCIÓN:" in prompt, prompt
        cod, out = correr(base, "supervisor.py", "lecciones")
        assert cod == 0 and "1. [T001 · Falso A] Corre check.py antes de editar" in out, out
        cod, out = correr(base, "supervisor.py", "pendientes")
        assert "POR REVISAR (1)" in out and "T001" in out and "LECCIONES PROPUESTAS (1)" in out, out
        assert "Da tu recomendación de: 1" in out, out
        cod, out = correr(base, "supervisor.py", "leccion-recomendar", "1", "aprobar", "sirve: en todas")
        assert cod == 0, out
        assert "recomendación de" not in correr(base, "supervisor.py", "pendientes")[1]
        assert "aprobar — sirve: en todas" in correr(base, "supervisor.py", "lecciones")[1]
        ruta_base = os.path.join(base, "config", "instrucciones", "base.md")
        intacta = open(ruta_base, encoding="utf-8").read()
        cod, out = correr(base, "supervisor.py", "leccion-aprobar", "1")
        assert cod == 0 and "aprobada" in out, out
        assert open(ruta_base, encoding="utf-8").read() == intacta  # la base viene en el ZIP: ahí no se guarda nada
        registro = open(os.path.join(base, "LECCIONES.md"), encoding="utf-8").read()
        assert "- [x]" in registro and "  - Decisión (flujo.cmd, " in registro, registro
        cod, out = correr(base, "supervisor.py", "leccion-aprobar", "1")
        assert cod != 0 and "no hay una lección pendiente" in out, out
        # La lección aprobada llega a la próxima tarea.
        open(os.path.join(base, "entrada", "dos.md"), "w", encoding="utf-8").write(
            "# Dos\n- Archivos: falso/T002.md\n```text\nhaz dos\n```\n")
        cod, out = correr(base, "supervisor.py", "correr", timeout=180)
        p2 = next(x for x in os.listdir(os.path.join(repo, "Prompts")) if x.endswith("T002.md"))
        texto = open(os.path.join(repo, "Prompts", p2), encoding="utf-8").read()
        assert texto.count("- Corre check.py antes de editar _(de T001") == 1 and "## Lecciones aprobadas" in texto, texto
        from harness.nucleo import lecciones as lec
        assert lec.aprobadas(base, ya=f"{intacta}\n- Corre check.py antes de editar _(de T001, x)_") == []  # no se repite
        lec.anotar_leccion(base, "Otra [con] corchetes", "T009", "Falso A")
        lec.decidir_leccion(base, 2, True, "Mejor dicho")
        assert [x["redaccion"] for x in lec.leer(base)] == ["", "Mejor dicho"]
        assert lec.aprobadas(base)[1].startswith("- Mejor dicho _(de T009")
        lec.decidir_leccion(base, 1, False)  # retirar una aprobada
        assert len(lec.aprobadas(base)) == 1 and not lec.listar_lecciones(base)
        for t in ("T001", "T002"):
            correr(base, "supervisor.py", "veredicto", t, "acepta", "bien")
        cod, out = correr(base, "supervisor.py", "pendientes")
        assert "COLA VACÍA" in out, out
    finally:
        subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)


def prueba_mecanico_comandos_dependencias_contexto_cache_y_arreglos():
    """El mecánico corre comandos sin IA (0 tokens) y deja un extracto con la causa raíz; la tarea de IA que depende
    lo recibe en su prompt; el Contexto se corre antes; una receta con caché no se repite; los arreglos de formato van
    antes de verificar; un comando prohibido no entra a la cola."""
    base = copia()
    try:
        repo = proyecto_con_limites(base, ["Falso A"], {}, [])
        salida = os.path.join(base, "salida.py")
        open(salida, "w", encoding="utf-8").write(
            "import sys\nprint('[ 10%] Building caja.o')\nprint('src/caja.cpp:12:5: error: totl no existe')\n"
            "for i in range(300):\n    print('ruido', i)\nprint('12 failed, 30 passed')\nsys.exit(1)\n")
        formatea = os.path.join(base, "formatea.py")
        open(formatea, "w", encoding="utf-8").write("open('fmt.txt', 'w').write('formateado\\n')\n")
        py = sys.executable

        def ajustar(c):
            c["recetas"] = {"lista": {"pasos": [f"{py} -c \"print('receta corrida')\""],
                                      "cache": {"incluye": ["env:FLUJO_PRUEBA_CACHE"]}}}
            c["verificacion"]["arreglos"] = [f"{py} {formatea}"]
        config(base, ajustar)
        tareas = [("01.md", f"# Compilar\n- Tipo: comando\n```bash\n{py} {salida}\n```\n"),
                  ("02.md", "# Arreglar\n- Depende de: T001\n- Aunque falle: sí\n- Archivos: falso/T002.md\n```text\nhaz\n```\n"),
                  ("03.md", f"# Con contexto\n- Contexto: {py} -c \"print('contexto listo')\"\n"
                            "- Archivos: falso/T004.md\n```text\nhaz\n```\n"),
                  ("04.md", "# Prohibido\n- Tipo: comando\n```bash\ngit push origin main\n```\n")]
        for i, (nombre, texto) in enumerate(tareas):
            p = os.path.join(base, "entrada", nombre)
            open(p, "w", encoding="utf-8").write(texto)
            os.utime(p, (time.time() + i, time.time() + i))
        cod, out = correr(base, "supervisor.py", "correr", timeout=240)
        assert cod == 0 and "No queda trabajo" in out, (out[-1500:], [x["verificacion"] for x in leer_base(
            base, "SELECT verificacion FROM intentos WHERE verificacion IS NOT NULL")][:2])
        t = {x["id"]: x for x in leer_base(base, "SELECT * FROM tareas")}
        it = {x["tarea"]: x for x in leer_base(base, "SELECT * FROM intentos")}
        assert t["T001"]["estado"] == "fallida" and it["T001"]["cli"] == "mecanico" and it["T001"]["total"] == 0, it
        r1 = it["T001"]["resultado"]
        assert "[Primer error]" in r1 and "totl no existe" in r1 and "12 failed" in r1 and "ruido 150" not in r1, r1
        prompts = os.path.join(repo, "Prompts")
        leer_p = lambda tid: open(os.path.join(prompts, next(x for x in os.listdir(prompts) if x.endswith(tid + ".md"))),
                                  encoding="utf-8").read()  # noqa: E731
        assert "Resultado de T001" in leer_p("T002") and "totl no existe" in leer_p("T002"), leer_p("T002")
        assert t["T002"]["estado"] == "por_revisar", t["T002"]
        assert t["T003"]["tipo"] == "comando" and "contexto listo" in leer_p("T004"), leer_p("T004")
        rech = os.listdir(os.path.join(base, "entrada", "rechazadas"))
        assert "04.md" in rech and "no permitido" in open(os.path.join(base, "entrada", "rechazadas", "04.md.error.txt"),
                                                          encoding="utf-8").read()
        r = subprocess.run(["git", "-C", repo, "show", "--name-only", "--format=", "tarea/T002"], capture_output=True,
                           text=True)
        assert "fmt.txt" in r.stdout, r.stdout  # el arreglo automático entró en el commit de la tarea
        # Receta con caché: la segunda vez no corre; si cambia lo que declara («env:»), vuelve a correr.
        for esperado in ("SUCCESS", "CACHE"):
            cod, out = correr(base, "supervisor.py", "receta", "lista")
            cod, out = correr(base, "supervisor.py", "correr", timeout=120)
            ult = leer_base(base, "SELECT estado FROM intentos ORDER BY id DESC LIMIT 1")[0]["estado"]
            assert ult == esperado, (esperado, ult, out[-800:])
        ENV["FLUJO_PRUEBA_CACHE"] = "otro"
        try:
            correr(base, "supervisor.py", "receta", "lista")
            correr(base, "supervisor.py", "correr", timeout=120)
        finally:
            ENV.pop("FLUJO_PRUEBA_CACHE", None)
        assert leer_base(base, "SELECT estado FROM intentos ORDER BY id DESC LIMIT 1")[0]["estado"] == "SUCCESS"
    finally:
        subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)


def prueba_extracto_pone_la_causa_raiz_primero():
    sys.path.insert(0, RAIZ)
    from harness.mecanico.extracto import extracto
    log = (["[ 10%] Building caja.o", "src/caja.cpp:12:5: error: use of undeclared identifier 'totl'"]
           + [f"[{i}%] Building x{i}.o" for i in range(11, 90)] + ["src/ticket.cpp:3:1: error: expected ';'"]
           + [f"ruido {i}" for i in range(400)] + ["=========== 12 failed, 30 passed in 3.1s ==========="])
    x = extracto("\n".join(log))
    assert x.index("totl") < x.index("ticket.cpp") < x.index("12 failed"), x
    assert len(x) <= 1600 and "ruido 100" not in x, x
    assert extracto("todo bien\n1 passed") == "todo bien\n1 passed"


def prueba_publicar_tras_el_visto_bueno():
    """Lo aceptado sube al remoto solo si la publicación está activa y hay remoto; integra en un worktree propio (el
    checkout del proyecto no se toca), lleva los registros, y un rechazo no se fuerza: queda «sin publicar»."""
    base = copia()
    try:
        repo = proyecto_con_limites(base, ["Falso A"], {}, [("Uno", "uno", ["falso/T001.md"]),
                                                             ("Dos", "dos", ["falso/T002.md"])])
        remoto = os.path.join(base, "remoto.git")
        g = lambda *a, cwd=repo: subprocess.run(["git", "-C", cwd, *a], capture_output=True, text=True,  # noqa: E731
                                                encoding="utf-8", errors="replace")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", remoto], check=True, capture_output=True)
        g("remote", "add", "origin", remoto)
        g("push", "-q", "origin", "main")
        cabeza = g("rev-parse", "HEAD").stdout.strip()
        cod, out = correr(base, "supervisor.py", "correr", timeout=180)
        assert cod == 0, out[-1000:]
        cod, out = correr(base, "supervisor.py", "veredicto", "T001", "acepta", "bien")
        assert cod == 0 and "sin publicar (publicación desactivada" in out, out
        assert "T001" not in g("log", "--format=%s", "main", cwd=remoto).stdout
        config(base, lambda c: c.__setitem__("publicar", {"activo": True, "remoto": "origin", "rama": "main"}))
        cod, out = correr(base, "supervisor.py", "publicar", "T001")
        assert cod == 0 and "publicada en origin/main" in out, out
        cod, out = correr(base, "supervisor.py", "veredicto", "T002", "acepta", "bien")  # sube sola
        assert cod == 0 and "publicada en origin/main" in out, out
        log = g("log", "--format=%s", "main", cwd=remoto).stdout
        assert "T001: Uno" in log and "T002: Dos" in log and "T002: registros (prompt y auditoría)" in log, log
        arbol = g("ls-tree", "-r", "--name-only", "main", cwd=remoto).stdout
        assert "falso/T002.md" in arbol and "Prompts/" in arbol and "Auditorias/" in arbol, arbol
        assert g("rev-parse", "HEAD").stdout.strip() == cabeza  # el checkout del proyecto no se tocó
        aud = open(os.path.join(repo, "Auditorias", next(x for x in os.listdir(os.path.join(repo, "Auditorias"))
                                                         if x.endswith("T002.md"))), encoding="utf-8").read()
        assert "**Publicada:** publicada en origin/main" in aud, aud
        # Un rechazo del remoto (rama protegida, credenciales...) no se fuerza.
        open(os.path.join(base, "entrada", "tres.md"), "w", encoding="utf-8").write(
            "# Tres\n- Archivos: falso/T003.md\n```text\ntres\n```\n")
        correr(base, "supervisor.py", "correr", timeout=180)
        hook = os.path.join(remoto, "hooks", "pre-receive")
        open(hook, "w", newline="\n").write("#!/bin/sh\necho rama protegida >&2\nexit 1\n")
        cod, out = correr(base, "supervisor.py", "veredicto", "T003", "acepta", "bien")
        assert "sin publicar: el remoto rechazó la subida" in out, out
        cod, out = correr(base, "supervisor.py", "pendientes")
        assert "SIN PUBLICAR (1)" in out and "T003" in out, out
        # Otra cosa llegó al remoto mientras tanto y, unida a T003, rompe las pruebas: no se sube aunque T003 pasó sola.
        os.remove(hook)
        otro = os.path.join(base, "otro")
        subprocess.run(["git", "clone", "-q", remoto, otro], check=True, capture_output=True)
        open(os.path.join(otro, "ajeno.py"), "w").write("ROTO\n")
        g("add", "-A", cwd=otro)
        g("-c", "user.name=p", "-c", "user.email=p@p", "commit", "-qm", "cambio ajeno", cwd=otro)
        g("push", "-q", "origin", "main", cwd=otro)
        cod, out = correr(base, "supervisor.py", "publicar", "T003")
        assert "no pasa las pruebas" in out, out
        assert "T003" not in g("log", "--format=%s", "main", cwd=remoto).stdout
    finally:
        subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)


def prueba_dos_publicaciones_a_la_vez_van_en_fila():
    """Dos «acepta» a la vez (SXGPC 2026-12-15: una quedó «publicada» sin su código). La segunda espera, lo dice al
    instante y sube completa, aunque la primera falle. Si el proceso muere a mitad, el supervisor la retoma. Una marcada
    como publicada cuyo trabajo no llegó se detecta."""
    base = copia()
    procs = []
    try:
        repo = proyecto_con_limites(base, ["Falso A"], {}, [(x, x, [f"falso/T00{i}.md"]) for i, x in
                                                             enumerate(("Uno", "Dos", "Tres", "Cuatro"), 1)])
        remoto = os.path.join(base, "remoto.git")
        g = lambda *a, cwd=repo: subprocess.run(["git", "-C", cwd, *a], capture_output=True, text=True,  # noqa: E731
                                                encoding="utf-8", errors="replace")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", remoto], check=True, capture_output=True)
        g("remote", "add", "origin", remoto)
        g("push", "-q", "origin", "main")
        cod, out = correr(base, "supervisor.py", "correr", timeout=180)
        assert len(leer_base(base, "SELECT id FROM tareas WHERE estado='por_revisar'")) == 4, out[-1000:]
        # Algo ajeno llega al remoto: cada unión corre las pruebas, que tardan; con T001 dentro, fallan.
        otro = os.path.join(base, "otro")
        subprocess.run(["git", "clone", "-q", remoto, otro], check=True, capture_output=True)
        open(os.path.join(otro, "ajeno.txt"), "w").write("x\n")
        g("add", "-A", cwd=otro)
        g("-c", "user.name=p", "-c", "user.email=p@p", "commit", "-qm", "ajeno", cwd=otro)
        g("push", "-q", "origin", "main", cwd=otro)
        lenta = os.path.join(base, "lenta.py")
        open(lenta, "w").write("import os, sys, time\ntime.sleep(6)\nsys.exit(os.path.exists('falso/T001.md'))\n")
        config(base, lambda c: (c.__setitem__("publicar", {"activo": True, "remoto": "origin", "rama": "main"}),
                                c["verificacion"].update(pruebas=[sys.executable, lenta], compilar=[], variantes=[])))

        def aceptar(t):
            p = subprocess.Popen(py("supervisor.py", "veredicto", t, "acepta", "bien"), cwd=base, env=ENV,
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                 errors="replace")
            procs.append(p)
            return p
        a = aceptar("T001")
        time.sleep(3)
        b = aceptar("T002")
        t0 = time.time()
        primera = b.stdout.readline()
        assert "en fila para publicar, detrás de T001" in primera and a.poll() is None and time.time() - t0 < 5, primera
        assert "ya se está publicando" in correr(base, "supervisor.py", "publicar", "T002")[1]
        assert "PUBLICÁNDOSE: T001" in correr(base, "supervisor.py", "pendientes")[1]
        sa, sb = a.communicate(timeout=90)[0], b.communicate(timeout=90)[0]
        assert "no pasa las pruebas" in sa and "publicada en origin/main" in sb, (sa, sb)
        arbol = g("ls-tree", "-r", "--name-only", "main", cwd=remoto).stdout
        assert "falso/T002.md" in arbol and "falso/T001.md" not in arbol, arbol
        # El proceso muere mientras espera las pruebas: la tarea no se pierde, la sube el supervisor.
        c = aceptar("T003")
        time.sleep(3.5)
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(c.pid)], capture_output=True)
        assert "T003" not in g("log", "--format=%s", "main", cwd=remoto).stdout
        cod, out = correr(base, "supervisor.py", "correr", timeout=120)
        assert "su publicación se había cortado; se retoma" in out, out[-1200:]
        assert "falso/T003.md" in g("ls-tree", "-r", "--name-only", "main", cwd=remoto).stdout, out[-1200:]
        sys.path.insert(0, RAIZ)
        from harness.nucleo import comandos
        from harness.nucleo import db as dbmod
        d = dbmod.abrir(base)
        # SXGPC 047: la orden «acepta» se corta mientras escribe la auditoría. Ya está en la fila: la toma el supervisor.
        d.poner_meta("supervisor_atiende", time.time())
        open(os.path.join(base, "cortada.py"), "w", encoding="utf-8").write(
            "import json, os\nfrom harness.comun import configuracion\nfrom harness.nucleo import auditoria, comandos, db\n"
            "auditoria.escribir = lambda *a, **k: os._exit(7)\nb = db.abrir('.')\n"
            "comandos.dar_veredicto(b, configuracion.cargar('.'), 'T004', 'acepta', 'bien')\n")
        r = subprocess.run([sys.executable, "cortada.py"], cwd=base, env=dict(ENV, FLUJO_DATOS=base), capture_output=True, text=True)
        assert r.returncode == 7 and d.tarea("T004")["estado"] == "aceptada", r.stderr[-800:]
        assert comandos.publicaciones_cortadas(d) == ["T004"], comandos.fila_de_publicacion(d)
        for x in ("publicar_fila", "publicando"):
            d.borrar_meta(f"{x}:T004")
        d.borrar_meta("supervisor_atiende")
        # Lo que pasó de verdad: figura como publicada y su código no está.
        d.poner_meta("publicada:T004", "publicada en origin/main (371bb92)")
        d.cerrar()
        cod, out = correr(base, "flujo.py", "revisar")
        assert cod and "T004 figura como publicada, pero su trabajo no está" in out and "T002 figura" not in out, out
        # «al-dia» avanza la carpeta del usuario y corre lo que el proyecto pida después.
        config(base, lambda c: c["publicar"].update(tras_avanzar=f'"{sys.executable}" -c "open(\'listo.txt\', \'w\')"'))
        cod, out = correr(base, "supervisor.py", "al-dia")
        assert "«tras_avanzar» terminó bien" in out and os.path.exists(os.path.join(repo, "listo.txt")), out
    finally:
        for p in procs:
            if p.poll() is None:
                p.kill()
        subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)


def prueba_candado_de_una_verificacion_muerta():
    """Una verificación a la que mataron no borra su candado (SXGPC 2026-12-21: 11 horas sin dueño). El siguiente lo retira;
    uno vivo, uno ajeno al harness o uno cuyas pruebas siguen corriendo se respetan."""
    sys.path.insert(0, RAIZ)
    from harness.nucleo import turno_unico
    from harness.verificacion import fila, verificar
    base = copia()
    try:
        candado = os.path.join(base, "p.lock")

        def dejar(texto, hace=60):
            open(candado, "w", encoding="utf-8").write(texto)
            os.utime(candado, (time.time() - hace,) * 2)
        muerto = subprocess.Popen([sys.executable, "-c", ""])
        muerto.wait()
        lista = lambda: [("1", "0", "otro.exe", "00:00", "otro")]  # noqa: E731
        nuestro = "orquestador 2026-12-21 02:36:17 · publicar-t099 · proceso {}"
        dejar(nuestro.format(muerto.pid))
        assert fila.huerfano(candado, lista)
        assert not fila.huerfano(candado, lambda: [("7", str(muerto.pid), "godot.exe", "00:00", "")])  # sus pruebas siguen
        vivo = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        try:
            dejar(nuestro.format(vivo.pid), hace=-5)
            assert turno_unico.vive(vivo.pid, os.path.getmtime(candado)) and not fila.huerfano(candado, lista)
            dejar(nuestro.format(vivo.pid), hace=3600)  # Windows reutilizó el número: nació después que el candado
            assert os.name != "nt" or fila.huerfano(candado, lista)
        finally:
            vivo.kill()
        dejar("otro programa")
        assert not fila.huerfano(candado, lista)
        dejar("orquestador 2026-12-21 02:36:17")  # como lo escribía la 4.4.2
        assert fila.huerfano(candado, lista)
        assert not fila.huerfano(candado, lambda: [("7", "1", "python.exe", "", "python -m harness.verificacion.verificar t1")])
        # De punta a punta: la verificación pasa sin esperar a nadie y suelta el turno.
        proyecto_con_limites(base, ["Falso A"], {}, [("Uno", "uno", ["falso/"])])
        config(base, lambda c: c["verificacion"].update(candado=candado, max_min_espera=0.2))
        dejar(nuestro.format(muerto.pid))
        cod, out = correr(base, "supervisor.py", "correr", timeout=120)
        t = leer_base(base, "SELECT * FROM tareas")[0]
        assert t["estado"] == "por_revisar" and not os.path.exists(candado), (t, out[-1500:])
        # La espera solo se rinde si nadie suelta el turno: mientras la fila avanza, el tiempo empieza de nuevo.
        bat, t0 = verificar.Bateria.__new__(verificar.Bateria), time.time()
        bat.conf, bat.detenida, bat.sin_turno, bat.detener_path = {"max_min_espera": 0.05}, "", "", os.path.join(base, "nada")
        bat.latido = lambda tipo: None
        dormir, vivo_, leer = verificar.time.sleep, verificar.tiempos.vivo, verificar.ui.load_config
        verificar.tiempos.vivo = lambda clave, valor: valor
        verificar.ui.load_config = lambda *a, **k: {}  # sin el horario de este proyecto, que de noche la detendría
        try:
            verificar.time.sleep = lambda s: dormir(1)
            bat.esperar(lambda: "" if time.time() - t0 > 6 else "candado", "Esperando", tope=verificar.ESPERA,
                        avance=lambda: int(time.time() - t0) // 2)
            assert not bat.sin_turno, bat.sin_turno
            bat.esperar(lambda: "candado", "Esperando", tope=verificar.ESPERA, avance=lambda: "igual")
            assert "no hubo turno" in bat.sin_turno
        finally:
            verificar.time.sleep, verificar.tiempos.vivo, verificar.ui.load_config = dormir, vivo_, leer
    finally:
        subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)


def prueba_un_comando_que_reprobo_no_se_acepta_al_reintentarlo():
    """Reintentar sin arreglar nada: el comando ya no cambia archivos, pero su rama trae el cambio malo. Se verifica otra vez."""
    base = copia()
    try:
        repo = proyecto_con_limites(base, ["Falso A"], {"reintentos_orquestador": 0}, [])
        entrada = os.path.join(base, "entrada")
        cabeza = "- Tipo: comando\n"
        open(os.path.join(entrada, "1.md"), "w", encoding="utf-8").write(
            f"# Mala\n{cabeza}- Archivos: malo.txt\n```bash\necho ROTO> malo.txt\n```\n")
        # Corre después en la misma carpeta: lo de la primera pasa a un commit provisional de su rama.
        open(os.path.join(entrada, "2.md"), "w", encoding="utf-8").write(f"# Otra\n{cabeza}- Archivos: otra.txt\n```bash\necho hola\n```\n")

        def tarea(tid="T001"):
            return next(t for t in leer_base(base, "SELECT * FROM tareas") if t["id"] == tid)
        cod, out = correr(base, "supervisor.py", "correr", timeout=120)
        assert tarea()["estado"] in ("fallida", "bloqueada") and tarea("T002")["estado"] == "aceptada", (tarea(), out[-1500:])
        for vez in (2, 3):  # la segunda, ya sin otra tarea de por medio
            cod, out = correr(base, "supervisor.py", "reintentar", "T001", "a ver ahora", "--intentos", "1")
            assert cod == 0, out
            cod, out = correr(base, "supervisor.py", "correr", timeout=120)
            assert tarea()["estado"] in ("fallida", "bloqueada"), (vez, tarea(), out[-1500:])
            ult = leer_base(base, "SELECT * FROM intentos WHERE tarea='T001' ORDER BY id")[-1]
            assert (ult["verificacion"] or "").startswith("FALLÓ"), ult
        md = os.path.join(base, "bien.md")
        open(md, "w", encoding="utf-8").write("# Mala\n- Tipo: comando\n```bash\necho bien> malo.txt\n```\n")
        cod, out = correr(base, "supervisor.py", "reintentar", "T001", "corregido", "--prompt", md)
        assert cod == 0, out
        cod, out = correr(base, "supervisor.py", "correr", timeout=120)
        assert tarea()["estado"] == "por_revisar", (tarea(), out[-1500:])
        assert subprocess.run(["git", "-C", repo, "show", "tarea/T001:malo.txt"], capture_output=True, text=True).stdout.strip() == "bien"
        # La orden «entrada» encola el archivo que se le da.
        cod, out = correr(base, "flujo.py", "entrada", md)
        assert cod == 0 and "T003" in out and tarea("T003")["estado"] == "pendiente", out
    finally:
        subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)


def prueba_publicar_desde_un_entorno_virtual():
    """En un .venv de Windows, python.exe abre al verdadero con otro número: la publicación creía que la llevaba otro proceso."""
    base = copia()
    try:
        repo = proyecto_con_limites(base, ["Falso A"], {}, [("Uno", "Uno", ["falso/T001.md"])])
        remoto, venv = os.path.join(base, "remoto.git"), os.path.join(base, "venv")
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", "--system-site-packages", venv], check=True, capture_output=True)
        for args in (["init", "-q", "--bare", "-b", "main", remoto], ["-C", repo, "remote", "add", "origin", remoto],
                     ["-C", repo, "push", "-q", "origin", "main"]):
            subprocess.run(["git", *args], check=True, capture_output=True)
        config(base, lambda c: c.update(publicar={"activo": True, "remoto": "origin", "rama": "main"}))

        def en_venv(*args):
            r = subprocess.run([os.path.join(venv, *(("Scripts", "python.exe") if os.name == "nt" else ("bin", "python"))), "flujo.py", *args],
                               cwd=base, env=ENV, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=150)
            return r.returncode, r.stdout + r.stderr
        cod, out = en_venv("correr")
        assert leer_base(base, "SELECT estado FROM tareas")[0]["estado"] == "por_revisar", out[-1500:]
        sys.path.insert(0, RAIZ)
        from harness.nucleo import db as dbmod
        d = dbmod.abrir(base)
        d.poner_meta("supervisor_atiende", time.time())  # la deja en la fila, como con el harness abierto
        assert "en fila para publicar" in en_venv("veredicto", "T001", "acepta", "bien")[1]
        cod, out = en_venv("correr")
        assert "T001: publicada" in out and "se había cortado" not in out, out[-1500:]
        d.cerrar()
    finally:
        subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)


def prueba_el_veredicto_no_espera_a_la_publicacion():
    """Con el supervisor en marcha, «acepta» registra y termina; la sube él en otro proceso. Sin él, una orden con varias
    registra todas antes de subir la primera, así que cortarla no pierde ninguna. En pausa siguen en la fila."""
    base = copia()
    p = None
    try:
        repo = proyecto_con_limites(base, ["Falso A"], {}, [(x, x, [f"falso/T00{i}.md"]) for i, x in
                                                             enumerate(("Uno", "Dos", "Tres", "Cuatro", "Cinco"), 1)])
        remoto = os.path.join(base, "remoto.git")
        g = lambda *a, cwd=repo: subprocess.run(["git", "-C", cwd, *a], capture_output=True, text=True,  # noqa: E731
                                                encoding="utf-8", errors="replace")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", remoto], check=True, capture_output=True)
        g("remote", "add", "origin", remoto)
        g("push", "-q", "origin", "main")
        cod, out = correr(base, "supervisor.py", "correr", timeout=180)
        assert len(leer_base(base, "SELECT id FROM tareas WHERE estado='por_revisar'")) == 5, out[-1000:]
        otro = os.path.join(base, "otro")  # algo ajeno en el remoto: cada unión corre las pruebas, y con T005 fallan
        subprocess.run(["git", "clone", "-q", remoto, otro], check=True, capture_output=True)
        open(os.path.join(otro, "ajeno.txt"), "w").write("x\n")
        g("add", "-A", cwd=otro)
        g("-c", "user.name=p", "-c", "user.email=p@p", "commit", "-qm", "ajeno", cwd=otro)
        g("push", "-q", "origin", "main", cwd=otro)
        lenta = os.path.join(base, "lenta.py")
        open(lenta, "w").write("import os, sys, time\ntime.sleep(4)\nsys.exit(os.path.exists('falso/T005.md'))\n")
        config(base, lambda c: (c.__setitem__("publicar", {"activo": True, "remoto": "origin", "rama": "main"}),
                                c["verificacion"].update(pruebas=[sys.executable, lenta], compilar=[], variantes=[])))
        sys.path.insert(0, RAIZ)
        from harness.nucleo import db as dbmod
        subidas = lambda: g("ls-tree", "-r", "--name-only", "main", cwd=remoto).stdout  # noqa: E731
        fila = lambda: [r["clave"][-4:] for r in leer_base(base, "SELECT clave FROM meta WHERE clave LIKE 'publicar_fila:%'")]  # noqa: E731
        d = dbmod.abrir(base)
        d.poner_meta("supervisor_atiende", time.time())
        t0 = time.time()
        cod, out = correr(base, "supervisor.py", "veredicto", "T001", "T002", "acepta", "bien")
        assert cod == 0 and out.count("la sube el supervisor") == 2 and "detrás de T001" in out, out
        assert time.time() - t0 < 4 + 10 and "falso/T001.md" not in subidas() and sorted(fila()) == ["T001", "T002"], out
        assert {t["id"] for t in d.publicandose()} == {"T001", "T002"}  # sus archivos siguen ocupados
        cod, out = correr(base, "supervisor.py", "correr", timeout=180)
        assert "falso/T001.md" in subidas() and "falso/T002.md" in subidas() and not fila(), out[-1500:]
        assert "se había cortado" not in out and out.index("T001: publicada") < out.index("T002: publicada"), out
        assert not d.meta("supervisor_atiende")  # terminó: un veredicto ya no cuenta con él
        # Sin supervisor, la orden sube las suyas; si la matan durante la primera, la otra ya quedó aceptada.
        p = subprocess.Popen(py("supervisor.py", "veredicto", "T003", "T004", "acepta", "bien"), cwd=base, env=ENV,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        limite = time.time() + 30
        while time.time() < limite and not os.path.exists(os.path.join(base, "estado", "verificacion-publicar-t003.vivo.json")):
            time.sleep(0.2)
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
        assert d.tarea("T003")["estado"] == d.tarea("T004")["estado"] == "aceptada" and sorted(fila()) == ["T003", "T004"]
        # En pausa no se prueba ni se sube, y no es un fallo de la tarea.
        pausa = os.path.join(base, "estado", "PAUSA")
        open(pausa, "w", encoding="utf-8").write("cierre nocturno")
        cod, out = correr(base, "supervisor.py", "publicar", "T003")
        assert "sigue en la fila" in out and not d.meta("publicar_pendiente:T003") and sorted(fila()) == ["T003", "T004"], out
        assert "al quitar la pausa" in correr(base, "supervisor.py", "pendientes")[1]
        os.remove(pausa)
        cod, out = correr(base, "supervisor.py", "correr", timeout=180)
        assert "falso/T003.md" in subidas() and "falso/T004.md" in subidas() and not fila(), out[-1500:]
        # Si la que sube el supervisor falla, nadie leyó el motivo: queda por avisar.
        d.poner_meta("supervisor_atiende", time.time())
        correr(base, "supervisor.py", "veredicto", "T005", "acepta", "bien")
        correr(base, "supervisor.py", "correr", timeout=180)
        assert "no pasa las pruebas" in (d.meta("publicar_pendiente:T005") or "") and not d.meta("visto_publicar:T005")
        d.cerrar()
    finally:
        if p and p.poll() is None:
            p.kill()
        subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)


def prueba_consumo_de_claude_suma_todos_sus_resultados():
    """Con un comando en segundo plano, Claude Code da un resultado por cada vez que despierta (SXGPC, T112: se anotaron 3 201
    tokens de más de 200 000). El del turno es la suma."""
    sys.path.insert(0, RAIZ)
    from harness.ejecutores.adaptadores import AdaptadorClaude
    a = AdaptadorClaude()
    a._vistos = set()

    def res(entrada, creada, leida, salida, ms, sesion="s", **mas):
        return a.traducir({"type": "result", "subtype": "success", "result": "x", "session_id": sesion, "duration_ms": ms,
                           "usage": {"input_tokens": entrada, "cache_creation_input_tokens": creada,
                                     "cache_read_input_tokens": leida, "output_tokens": salida}, **mas})[0]

    def mensaje(i, salida):
        a.traducir({"type": "assistant", "session_id": "s", "message": {"id": i, "content": [], "usage": {
            "input_tokens": 1, "cache_creation_input_tokens": 9, "output_tokens": salida}}})
    mensaje("m1", 7)
    f = res(38, 159792, 2495410, 43934, 915472)
    assert f["uso"]["total_tokens"] == 38 + 159792 + 43934 and round(f["duracion"]) == 915, f
    mensaje("m2", 5)
    f = res(6, 1089, 357867, 2106, 14292)
    assert f["uso"] == {"input_tokens": 160925, "output_tokens": 46040, "thinking_tokens": 0, "cache_read_tokens": 2853277,
                        "total_tokens": 206965} and round(f["duracion"]) == 930, f
    mensaje("m3", 20)  # despierta otra vez y acaba en un error sin consumo: cuenta lo que se vio pasar
    f = res(0, 0, 0, 0, 0, is_error=True)
    assert f["uso"]["total_tokens"] == 206965 + 30 and f["status"] == "ERROR", f
    assert res(1, 0, 0, 1, 1000, sesion="otra")["uso"]["total_tokens"] == 2


def prueba_pruebas_cortadas_por_tiempo_no_son_un_fallo():
    """La suite pasó de max_min_paso sin que nada fallara (SXGPC, T104: «no pasa las pruebas»). Se repite una vez sin gastar
    intento; a la segunda queda bloqueada con el motivo. Si alguna falló, es un fallo como siempre."""
    base = copia()
    try:
        repo = proyecto_con_limites(base, ["Falso A"], {}, [("Uno", "uno", ["falso/T001.md"]), ("Dos", "dos", ["falso/T002.md"])],
                                    max_intentos=1)
        veces, lenta = os.path.join(base, "veces.txt"), os.path.join(base, "lenta.py")
        open(lenta, "w").write(  # las primeras N corridas no terminan; lo que imprimen antes está en dice.txt
            f"import os, sys, time\nn = len(open({veces!r}).read()) if os.path.exists({veces!r}) else 0\nopen({veces!r}, 'a').write('x')\n"
            f"print(open({veces + '.dice'!r}).read(), flush=True)\nif n < int(open({veces + '.n'!r}).read()): time.sleep(60)\nprint('1 passed')\n")

        def poner(n, dice="parte 2 en curso"):
            open(veces, "w").close()
            open(veces + ".n", "w").write(str(n))
            open(veces + ".dice", "w").write(dice)
        config(base, lambda c: c["verificacion"].update(pruebas=[sys.executable, lenta], compilar=[], variantes=[],
                                                        max_min_paso=0.05))
        poner(1)
        cod, out = correr(base, "supervisor.py", "correr", timeout=120)
        ts = leer_base(base, "SELECT * FROM tareas")
        assert [t["estado"] for t in ts] == ["por_revisar"] * 2 and "se repiten una vez" in out, (ts, out[-1500:])
        assert sum((x["total"] or 0) > 0 for x in leer_base(base, "SELECT total FROM intentos")) == 2  # la repetición, sin IA
        # Al publicar: dos cortes, y el motivo no manda a conciliar nada; con uno solo, sube.
        remoto = os.path.join(base, "remoto.git")
        g = lambda *a, cwd=repo: subprocess.run(["git", "-C", cwd, *a], capture_output=True, text=True,  # noqa: E731
                                                encoding="utf-8", errors="replace")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", remoto], check=True, capture_output=True)
        open(os.path.join(repo, "ajeno.txt"), "w").write("x")  # un cambio real: si no, la unión ya estaría probada
        g("add", "ajeno.txt")
        g("-c", "user.name=p", "-c", "user.email=p@p", "commit", "-q", "-m", "ajeno")
        g("remote", "add", "origin", remoto)
        g("push", "-q", "origin", "main")
        config(base, lambda c: c.__setitem__("publicar", {"activo": True, "remoto": "origin", "rama": "main"}))
        poner(2)
        cod, out = correr(base, "supervisor.py", "veredicto", "T001", "acepta", "bien")
        assert "no terminaron en 0.05 min" in out and "parte 2 en curso" in out and "concilie" not in out, out
        poner(1)
        cod, out = correr(base, "supervisor.py", "publicar", "T001")
        assert "publicada en origin/main" in out, out
        # Dos veces seguidas en su propia verificación: la decide el orquestador.
        poner(2)
        open(os.path.join(base, "entrada", "c.md"), "w", encoding="utf-8").write("# Tres\n- Archivos: b/\n```text\nFALSO: edita b/x.md\n```\n")
        correr(base, "supervisor.py", "correr", timeout=120)
        t = leer_base(base, "SELECT * FROM tareas WHERE id='T003'")[0]
        assert t["estado"] == "bloqueada" and t["nota"].startswith("las pruebas no terminaron a tiempo: 0.05 min"), t
        poner(0)
        correr(base, "supervisor.py", "reintentar", "T003", "la PC estaba cargada")
        correr(base, "supervisor.py", "correr", timeout=120)
        assert leer_base(base, "SELECT * FROM tareas WHERE id='T003'")[0]["estado"] == "por_revisar"
        # Una que falló antes del corte: fallo normal, sin repetirla.
        poner(9, "FAILED suma")
        open(os.path.join(base, "entrada", "d.md"), "w", encoding="utf-8").write("# Cuatro\n- Archivos: d/\n```text\nFALSO: edita d/x.md\n```\n")
        cod, out = correr(base, "supervisor.py", "correr", timeout=180)
        assert "T004: las pruebas se cortaron" not in out and "las pruebas del proyecto fallaron" in out, out[-1500:]
        # Aviso antes de que pase: las últimas tardan casi lo que el límite.
        sys.path.insert(0, RAIZ)
        from harness.verificacion import verificar
        estado, antes = os.path.join(base, "medidas"), verificar.ESTADO
        os.makedirs(estado)
        for i, seg in enumerate((400, 590, 600, 610)):
            json.dump({"pasos": [{"segundos": seg}]}, open(os.path.join(estado, f"verificacion-t{i}.json"), "w"))
        verificar.ESTADO = estado
        try:
            assert "tardan unos 10 min y se cortan a los 12" in verificar.cerca_del_limite({"max_min_paso": 12})
            assert not verificar.cerca_del_limite({"max_min_paso": 20}) and not verificar.cerca_del_limite({})
        finally:
            verificar.ESTADO = antes
    finally:
        subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)


def prueba_publicar_en_grupo_une_prueba_y_sube_juntas():
    """Las uniones de un grupo contra un repositorio de juguete, contando las corridas de pruebas: una para todas; la culpable y
    la que choca no frenan a las demás; nada sube sin haberse probado tal como quedó."""
    sys.path.insert(0, RAIZ)
    from harness.nucleo import publicar
    d = tempfile.mkdtemp(prefix="flujo-prueba-grupo-")
    repo, remoto, otro, wts = (os.path.join(d, x) for x in ("repo", "remoto.git", "otro", "wt"))
    quien = ("-c", "user.name=p", "-c", "user.email=p@p")

    def g(*a, cwd=repo):
        r = subprocess.run(["git", "-C", cwd, *quien, *a], capture_output=True, text=True, encoding="utf-8", errors="replace")
        assert r.returncode == 0, (a, r.stdout + r.stderr)
        return r.stdout.strip()

    def escribir(cwd, archivos):
        for ruta, texto in archivos.items():
            os.makedirs(os.path.dirname(os.path.join(cwd, ruta)) or cwd, exist_ok=True)
            open(os.path.join(cwd, ruta), "w", newline="\n").write(texto)
        g("add", "-A", cwd=cwd)

    def tarea(tid, archivos, de="origin/main", depende=()):
        g("checkout", "-q", "-b", f"tarea/{tid}", de)
        escribir(repo, archivos)
        g("commit", "-qm", tid)
        g("checkout", "-q", "main")
        return {"id": tid, "titulo": tid, "rama": f"tarea/{tid}", "depende": list(depende), "ronda": None}
    corridas, durante, original = [], [], publicar.verificar_union

    def probar(cfg_, wt, tareas):
        corridas.append([t["id"] for t in tareas])
        if durante:
            durante.pop(0)()
        probado.append(g("rev-parse", "HEAD", cwd=wt))
        return not os.path.exists(os.path.join(wt, "malo.py")), "no pasa las pruebas", os.path.exists(os.path.join(wt, "malo.py"))
    probado = []
    cfg = {"repo": repo, "verificacion": {"pruebas": ["py", "tests\\suite.py"]},
           "publicar": {"activo": True, "remoto": "origin", "rama": "main", "incluir_registros": False}}

    def subir(*ts):
        corridas.clear()
        avisos.clear()
        return {t["id"]: (ok, texto) for t, ok, texto in publicar.publicar_grupo(cfg, repo, wts, ts, quien, avisos.append)}
    avisos = []
    en_main = lambda: g("log", "--first-parent", "--format=%s", "main", cwd=remoto).splitlines()  # noqa: E731
    try:
        os.makedirs(repo)
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", remoto], check=True, capture_output=True)
        subprocess.run(["git", "init", "-q", "-b", "main", repo], check=True, capture_output=True)
        escribir(repo, {"base.py": "uno\n", "tests/suite.py": "x\n"})
        g("commit", "-qm", "base")
        g("remote", "add", "origin", remoto)
        g("push", "-q", "-u", "origin", "main")
        publicar.verificar_union = probar
        # Todas bien: una corrida, un commit por tarea y en orden; lo que subió es lo que se probó.
        a, b, c = (tarea(x, {f"{x}.py": x}) for x in ("A1", "A2", "A3"))
        r = subir(a, b, c)
        assert all(ok for ok, _ in r.values()) and corridas == [["A1", "A2", "A3"]], (r, corridas)
        assert en_main()[:3] == ["A3: A3", "A2: A2", "A1: A1"] and g("rev-parse", "main", cwd=remoto) == probado[-1]
        # Una sola se puede deshacer.
        g("revert", "-m", "1", "--no-edit", "HEAD~1", cwd=os.path.join(wts, "publicar"))
        assert not os.path.exists(os.path.join(wts, "publicar", "A2.py")) and os.path.exists(os.path.join(wts, "publicar", "A3.py"))
        # Una rompe las pruebas: se parte por mitades; suben las otras tres.
        ts = [tarea("B1", {"B1.py": ""}), tarea("B2", {"B2.py": ""}), tarea("B3", {"malo.py": ""}), tarea("B4", {"B4.py": ""})]
        r = subir(*ts)
        assert {k for k, (ok, _) in r.items() if ok} == {"B1", "B2", "B4"} and "no pasa las pruebas" in r["B3"][1], r
        assert corridas == [["B1", "B2", "B3", "B4"], ["B1", "B2"], ["B3", "B4"], ["B3"], ["B4"]] and len(avisos) == 2, (corridas, avisos)
        assert "malo.py" not in g("ls-tree", "-r", "--name-only", "main", cwd=remoto)
        # Dos chocan entre sí: la segunda sale antes de probar; las demás siguen.
        ts = [tarea("C1", {"base.py": "c1\n"}), tarea("C2", {"base.py": "c2\n"}), tarea("C3", {"C3.py": ""})]
        r = subir(*ts)
        assert r["C1"][0] and r["C3"][0] and "conflicto al integrar tarea/C2" in r["C2"][1] and corridas == [["C1", "C3"]], (r, corridas)
        # Si con la que choca no sube, la otra sí puede.
        ts = [tarea("D1", {"base.py": "d1\n", "malo.py": ""}, de="origin/main~1"), tarea("D2", {"base.py": "d2\n"}, de="origin/main~1")]
        r = subir(*ts)
        assert not r["D1"][0] and r["D2"][0] and corridas == [["D1"], ["D2"]], (r, corridas)
        # Una nacida de otra que no sube trae su trabajo: espera a la primera.
        e1 = tarea("E1", {"malo.py": ""}, de="origin/main~1")
        e2 = tarea("E2", {"E2.py": ""}, de="tarea/E1", depende=["E1"])
        e3 = tarea("E3", {"E3.py": ""})
        r = subir(e1, e2, e3)
        assert r["E3"][0] and not r["E1"][0] and "parte de E1" in r["E2"][1], r
        # Idéntica a lo que ya se probó: sin repetir. Sola y al día, o dos encadenadas.
        f1 = tarea("F1", {"F1.py": ""})
        r = subir(f1)
        assert r["F1"][0] and corridas == [], (r, corridas)
        f2 = tarea("F2", {"F2.py": ""})
        f3 = tarea("F3", {"F3.py": ""}, de="tarea/F2", depende=["F2"])
        r = subir(f2, f3)
        assert r["F2"][0] and r["F3"][0] and corridas == [] and en_main()[:2] == ["F3: F3", "F2: F2"], (r, corridas, en_main()[:3])
        # El remoto cambia mientras se prueba: se une y se prueba otra vez, y no se pisa lo ajeno.
        subprocess.run(["git", "clone", "-q", remoto, otro], check=True, capture_output=True)

        def ajeno():
            escribir(otro, {"ajeno.py": "x"})
            g("commit", "-qm", "ajeno", cwd=otro)
            g("push", "-q", "origin", "main", cwd=otro)
        durante.append(ajeno)
        r = subir(tarea("H1", {"H1.py": ""}), tarea("H2", {"H2.py": ""}))
        assert all(ok for ok, _ in r.values()) and corridas == [["H1", "H2"]] * 2 and en_main()[:3] == ["H2: H2", "H1: H1", "ajeno"], (r, corridas)
        assert g("rev-parse", "main", cwd=remoto) == probado[-1]
        # En pausa a mitad: lo que ya subió queda dicho y el resto no se da por fallado.
        def pausa():
            raise publicar.EnPausa("cierre")
        durante += [lambda: None, pausa]  # I1, ya sola, es idéntica a lo suyo: no se repite
        dichas = []
        try:
            for t, ok, _ in publicar.publicar_grupo(cfg, repo, wts, [tarea("I1", {"I1.py": ""}), tarea("I2", {"malo.py": ""})], quien):
                dichas.append((t["id"], ok))
            assert False, "no paró"
        except publicar.EnPausa:
            assert dichas == [("I1", True)], dichas
        # Las que cambian el guion de las pruebas, o lo que diga el proyecto, van solas.
        assert publicar.va_aparte(cfg, repo, tarea("J1", {"tests/suite.py": "y"}))
        j2 = tarea("J2", {"port/motor/a.gd": "y", "tests/test_a.py": ""})
        assert not publicar.va_aparte(cfg, repo, j2)
        for patron, va in (("port/motor", True), ("port/*.gd", True), ("port/mot", False), ("docs/", False)):
            cfg["publicar"]["aparte"] = [patron]
            assert publicar.va_aparte(cfg, repo, j2) is va, patron
    finally:
        publicar.verificar_union = original
        shutil.rmtree(d, ignore_errors=True)


def prueba_el_orquestador_asigna_el_grupo():
    """«grupo N» fija cuántas se publican juntas; el supervisor toma lo que haya en la fila, sin esperar a llenarlo, y solo la
    culpable vuelve al orquestador. De fábrica, de una en una."""
    base = copia()
    try:
        repo = proyecto_con_limites(base, ["Falso A"], {}, [(x, x, [f"falso/T00{i}.md"]) for i, x in
                                                             enumerate(("Uno", "Dos", "Tres", "Cuatro", "Cinco"), 1)])
        remoto = os.path.join(base, "remoto.git")
        g = lambda *a, cwd=repo: subprocess.run(["git", "-C", cwd, *a], capture_output=True, text=True,  # noqa: E731
                                                encoding="utf-8", errors="replace").stdout
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", remoto], check=True, capture_output=True)
        correr(base, "supervisor.py", "correr", timeout=180)
        g("-c", "user.name=p", "-c", "user.email=p@p", "commit", "-q", "--allow-empty", "-m", "ajeno")
        g("remote", "add", "origin", remoto)
        g("push", "-q", "origin", "main")
        veces, suite = os.path.join(base, "veces.txt"), os.path.join(base, "suite.py")
        open(suite, "w").write(f"import os, sys\nopen({veces!r}, 'a').write('x')\n"
                               "malo = os.path.exists('falso/T003.md')\nprint('FAILED tres' if malo else '1 passed')\nsys.exit(malo)\n")
        config(base, lambda c: (c.__setitem__("publicar", {"activo": True, "remoto": "origin", "rama": "main"}),
                                c["verificacion"].update(pruebas=[sys.executable, suite], compilar=[], variantes=[])))
        sys.path.insert(0, RAIZ)
        from harness.nucleo import comandos
        from harness.nucleo import db as dbmod
        d = dbmod.abrir(base)
        d.poner_meta("supervisor_atiende", time.time())
        assert "de una en una" in correr(base, "supervisor.py", "grupo")[1]
        cod, out = correr(base, "supervisor.py", "veredicto", "T001", "T002", "T003", "T004", "acepta", "bien")
        assert cod == 0 and "«flujo.cmd grupo N»" in correr(base, "supervisor.py", "pendientes")[1], out
        assert correr(base, "supervisor.py", "grupo", "0")[0] and correr(base, "supervisor.py", "grupo", "99")[0]
        cod, out = correr(base, "supervisor.py", "grupo", "4", "no tocan lo mismo", "--aparte", "port/nucleo")
        assert cod == 0 and "grupos de hasta 4" in out and "port/nucleo" in out and "Esperan 4" in out and "1 corrida" in out, out
        assert "(no tocan lo mismo)" in [e["texto"] for e in d.eventos(0, 500) if e["tipo"] == "publicando"][-1]
        cod, out = correr(base, "supervisor.py", "correr", timeout=180)
        assert "T001, T002, T003, T004: se unen y se prueban juntas" in out and "se prueba cada mitad" in out, out[-1500:]
        assert open(veces).read() == "xxxxx" and not comandos.fila_de_publicacion(d), open(veces).read()
        log = [x for x in g("log", "--first-parent", "--reverse", "--format=%s", "main", cwd=remoto).splitlines() if x[0] == "T"]
        assert [x[:4] for x in log if "registros" not in x] == ["T001", "T002", "T004"], log
        assert [x[:4] for x in log if "registros" in x] == ["T001", "T002", "T004"], log
        assert d.meta("publicada:T004") and "no pasa las pruebas" in d.meta("publicar_pendiente:T003")
        # «publicar» también se lo deja al supervisor, y si vuelve a fallar por lo mismo se avisa otra vez.
        d.poner_meta("visto_publicar:T003", d.meta("publicar_pendiente:T003"))
        d.poner_meta("supervisor_atiende", time.time())
        cod, out = correr(base, "supervisor.py", "publicar", "T003")
        assert "la sube el supervisor" in out and not d.meta("publicar_pendiente:T003"), out
        correr(base, "supervisor.py", "correr", timeout=120)
        assert d.meta("publicar_pendiente:T003") and not d.meta("visto_publicar:T003")
        # Cada una después de las que necesita, aunque se aceptaran al revés.
        d.actualizar("T001", depende=["T004"])
        assert comandos.ordenar_por_dependencias(d, ["T001", "T002", "T004"]) == ["T004", "T001", "T002"]
        d.cerrar()
    finally:
        subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)


def prueba_una_dependencia_detenida_retiene_a_la_que_espera():
    """SXGPC T254/T255: un comando que falló dejaba salir a la que lo esperaba. Y T213: una retenida más atrás, detrás de una ya
    lista, daba por detenida a una que sí podía salir."""
    sys.path.insert(0, RAIZ)
    from harness.nucleo import db as dbmod
    from harness.nucleo.tareas import encolar, leer_tarea_md
    d = tempfile.mkdtemp(prefix="flujo-prueba-dep-")
    try:
        b = dbmod.abrir(d)

        def ia(titulo, *depende, extra=""):
            return encolar(b, {}, leer_tarea_md(f"# {titulo}\n- Archivos: {titulo}/\n" + (f"- Depende de: {', '.join(depende)}\n" if depende
                                                else "") + extra + "```text\nx\n```\n"))
        mec = encolar(b, {}, leer_tarea_md("# Copia\n- Tipo: comando\n```bash\ncopy a b\n```\n"))
        espera, igual = ia("a", mec), ia("b", mec, extra="- Aunque falle: sí\n")
        nieta = ia("c", espera)
        con = ia("d", extra="- Contexto: git log\n")
        ctx = b.tarea(con)["depende"][0]
        b.actualizar(mec, estado="fallida")
        b.actualizar(ctx, estado="fallida")
        listas = lambda *xs: [b.dependencias_listas(b.tarea(x)) for x in xs]  # noqa: E731
        assert listas(espera, igual, nieta, con) == [False, True, False, True]
        assert b.detenidas() == {espera, nieta} and "que está fallida" in b.motivo_espera(b.tarea(espera))
        b.actualizar(mec, estado="aceptada")
        assert listas(espera) == [True] and not b.detenidas()
        for estado in ("bloqueada", "cancelada"):
            b.actualizar(espera, estado=estado)
            assert nieta in b.detenidas(), estado
        # La retenida está detrás de una por revisar: la última sale.
        b.actualizar(espera, estado="pendiente")
        b.poner_meta(f"retenida:{espera}", "su trabajo ya va en la siguiente")
        ultima = ia("e", nieta)
        assert b.detenidas() == {espera, nieta, ultima}
        b.actualizar(nieta, estado="por_revisar")
        assert b.detenidas() == {espera} and b.siguiente("X", "falso")["id"] in (igual, con, ultima)
        b.cerrar()
    finally:
        shutil.rmtree(d, ignore_errors=True)


def prueba_trabajo_ya_hecho_solo_se_verifica():
    """El turno se cayó sin anotar sus cambios (SXGPC T186): el siguiente no toca nada y se verifica lo que hay. «--solo-verificar»
    no llama a la IA, y quedarse sin memoria una y otra vez tampoco (T171)."""
    base = copia()
    try:
        proyecto_con_limites(base, ["Falso A"], {}, [("Uno", "FALSO: edita falso/T001.md", ["falso/"])])
        correr(base, "supervisor.py", "correr", timeout=120)
        import sqlite3

        def sql(*ordenes):
            cx = sqlite3.connect(os.path.join(base, "flujo.db"))
            for o in ordenes:
                cx.execute(o)
            cx.commit()
            cx.close()
        sql("UPDATE tareas SET estado='pendiente', descripcion='FALSO: no-edita'", "UPDATE intentos SET cambios=NULL, verificacion=NULL")
        cod, out = correr(base, "supervisor.py", "correr", timeout=120)
        t = leer_base(base, "SELECT * FROM tareas")[0]
        assert t["estado"] == "por_revisar" and t["intentos"] == 2 and "no cambió ningún archivo" not in out, (t, out[-1200:])
        # Una corrección que no se hizo no se da por buena: esa sí estaba verificada.
        correr(base, "supervisor.py", "veredicto", "T001", "corrige", "falta algo")
        correr(base, "supervisor.py", "correr", timeout=120)
        t = leer_base(base, "SELECT * FROM tareas")[0]
        assert t["estado"] == "bloqueada" and "no cambió ningún archivo" in t["nota"], t
        cod, out = correr(base, "supervisor.py", "reintentar", "T001", "ya está hecho", "--solo-verificar", "--desde-cero")
        assert cod and "no va con" in out, out
        cod, out = correr(base, "supervisor.py", "reintentar", "T001", "ya está hecho", "--solo-verificar")
        assert cod == 0 and "sin llamar a la IA" in out, out
        # Las pruebas se quedan sin memoria siempre: dos repeticiones y al orquestador, sin otro turno.
        open(os.path.join(base, "sinmem.py"), "w").write("raise MemoryError\n")
        config(base, lambda c: c["verificacion"].update(pruebas=[sys.executable, os.path.join(base, "sinmem.py")]))
        antes = leer_base(base, "SELECT count(*) n FROM intentos WHERE total>0")[0]["n"]
        cod, out = correr(base, "supervisor.py", "correr", timeout=180)
        t = leer_base(base, "SELECT * FROM tareas")[0]
        assert t["estado"] == "bloqueada" and t["nota"].startswith("las pruebas se quedaron sin memoria: 3 veces"), (t, out[-1500:])
        assert "la PC se quedó sin memoria" in leer_base(base, "SELECT verificacion v FROM intentos ORDER BY id DESC")[0]["v"]
        config(base, lambda c: c["verificacion"].update(pruebas=[sys.executable, "check.py"]))
        correr(base, "supervisor.py", "reintentar", "T001", "ya hay memoria")
        correr(base, "supervisor.py", "correr", timeout=120)
        assert leer_base(base, "SELECT * FROM tareas")[0]["estado"] == "por_revisar"
        assert leer_base(base, "SELECT count(*) n FROM intentos WHERE total>0")[0]["n"] == antes
        from harness.comun import memoria
        libre = memoria.libre_mb
        try:
            memoria.libre_mb = lambda: 2000
            cfg = {"supervisor": {"min_memoria_mb": 1000}, "verificacion": {"min_memoria_mb": 2500}}
            assert not memoria.falta(cfg) and "verificacion.min_memoria_mb" in memoria.falta(cfg, para_pruebas=True)
        finally:
            memoria.libre_mb = libre
    finally:
        shutil.rmtree(base, ignore_errors=True)


def prueba_el_guardian_no_cuenta_la_espera_en_fila():
    """Varios comandos en un mensaje de Claude corren uno tras otro: cada uno cuenta desde que arranca (SXGPC T250)."""
    sys.path.insert(0, RAIZ)
    from harness.ejecutores import adaptadores, ejecutor
    ad = adaptadores.AdaptadorClaude()

    class Pantalla:
        def __getattr__(self, _):
            return lambda *a, **k: None
    pedir = lambda *ids: {"type": "assistant", "message": {"content": [  # noqa: E731
        {"type": "tool_use", "id": x, "name": "Bash", "input": {"command": f"godot {x}"}} for x in ids]}}
    arranca = lambda x: {"type": "system", "subtype": "task_started", "tool_use_id": x}  # noqa: E731
    fin = lambda x: {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": x}]}}  # noqa: E731
    reloj, cortados = [1000.0], []
    real = ejecutor.time.time, ejecutor.ui.matar_lanzados_desde, ejecutor._configuracion_viva, ejecutor.ui.matar_arbol
    ejecutor._configuracion_viva = lambda: {"limites": {"max_min_comando": 2, "max_cuelgues": 0}}
    ejecutor.ui.matar_lanzados_desde = lambda proc, desde: cortados.append(desde) or True
    ejecutor.time.time = lambda: reloj[0]
    try:
        for avisa in (True, False):  # una CLI que no anuncia el arranque: cuenta desde que terminó el anterior
            acc, scr = ejecutor.nuevo_acc(""), Pantalla()
            acc["proc"] = object()
            ejecutor.procesar(ad, pedir("a", "b", "c", "d"), scr, acc)
            for x in "abcd":
                if avisa:
                    ejecutor.procesar(ad, arranca(x), scr, acc)
                reloj[0] += 75
                ejecutor.vigilar_comandos(acc, scr)
                assert not cortados and x in acc["comandos"], (avisa, x, cortados)
                ejecutor.procesar(ad, fin(x), scr, acc)
            assert not acc["comandos"]
            # Uno que sí se cuelga se corta, y el que sigue empieza de cero.
            ejecutor.procesar(ad, pedir("e", "f"), scr, acc)
            if avisa:
                ejecutor.procesar(ad, arranca("e"), scr, acc)
            reloj[0] += 121
            ejecutor.vigilar_comandos(acc, scr)
            assert len(cortados) == 1 and list(acc["comandos"]) == ["f"], (cortados, acc["comandos"])
            reloj[0] += 100
            ejecutor.vigilar_comandos(acc, scr)
            assert len(cortados) == 1
            reloj[0] += 30
            ejecutor.vigilar_comandos(acc, scr)
            assert len(cortados) == 2 and not acc["comandos"]
            cortados.clear()
    finally:
        ejecutor.time.time, ejecutor.ui.matar_lanzados_desde, ejecutor._configuracion_viva, ejecutor.ui.matar_arbol = real


def prueba_un_prompt_muy_largo_va_en_un_archivo():
    """Windows no abre un programa con más de 32 767 caracteres de argumentos (SXGPC T250): el prompt va en un archivo del worktree,
    que se quita al terminar. Si aun así no abre, el motivo queda a la vista."""
    base = copia()
    try:
        repo = os.path.join(base, "repo")
        subprocess.run(["git", "init", "-q", repo], check=True, capture_output=True)
        cli_falsa(base, INIT + "p = sys.argv[sys.argv.index('-p') + 1]\nt = open('.flujo-encargo.md', encoding='utf-8').read() "
                               "if '.flujo-encargo.md' in p else p\nopen('visto.txt', 'w').write(f'{len(p)} {len(t)} {t[-5:]}')\n" + FIN)
        turno = ("ejecutor.py", "--cli", "gemini", "--repo", repo, "--prompt", os.path.join(base, "prompt.txt"), "--sin-estilo")
        visto = lambda: open(os.path.join(repo, "visto.txt")).read().split()  # noqa: E731
        for texto, en_archivo in (("corto FINAL", False), ("línea «rara» % & \"x\"\n" * 1800 + "FINAL", True)):
            open(os.path.join(base, "prompt.txt"), "w", encoding="utf-8").write(texto)
            correr(base, *turno, "--bloque", "L1")
            en_linea, leido, final = visto()
            assert final == "FINAL" and (int(en_linea) < int(leido)) is en_archivo, visto()
            assert not os.path.exists(os.path.join(repo, ".flujo-encargo.md"))
            est = json.load(open(os.path.join(base, "estado", "gemini-L1.json"), encoding="utf-8"))
            assert list(est["cambios"]) == ["visto.txt"] and est["status"] == "SUCCESS", est
        malo = os.path.join(base, "malo.exe")
        open(malo, "w").write("no es un programa")
        config(base, lambda c: c["ejecutores"]["gemini"].update(exe=malo))
        correr(base, *turno, "--bloque", "L2")
        est = json.load(open(os.path.join(base, "estado", "gemini-L2.json"), encoding="utf-8"))
        assert est["status"] == "NO_ARRANCA" and "no se pudo abrir malo.exe" in open(est["respuesta"], encoding="utf-8").read(), est
        assert "no se pudo abrir malo.exe" in open(est["log"], encoding="utf-8").read()
    finally:
        shutil.rmtree(base, ignore_errors=True)


def prueba_una_a_la_vez_por_cuenta_y_detener_una_tarea():
    """«limites.a_la_vez»: dos ejecutores de la misma cuenta no trabajan juntos (SXGPC T172). «detener» para una en curso y la deja
    retenida con su avance."""
    base = copia()
    p = None
    try:
        proyecto_con_limites(base, ["Falso A", "Falso B"], {"a_la_vez": {"cuenta": 1}},
                             [("Uno", "FALSO: lento 3", ["a/"]), ("Dos", "FALSO: lento 3", ["b/"])])
        config(base, lambda c: [e.update(proveedor="Cuenta") for e in c["supervisor"]["ejecutores"]])
        cod, out = correr(base, "supervisor.py", "correr", timeout=120)
        orden = [(e["tipo"], e["tarea"]) for e in leer_base(base, "SELECT * FROM eventos ORDER BY id") if e["tipo"] in ("lanzado", "verificando")]
        assert orden.index(("verificando", "T001")) < orden.index(("lanzado", "T002")), orden
        assert [t["estado"] for t in leer_base(base, "SELECT * FROM tareas")] == ["por_revisar"] * 2, out[-1000:]
        sys.path.insert(0, RAIZ)
        from harness.comun import configuracion
        from harness.nucleo import ajustes, comandos
        from harness.nucleo import db as dbmod
        cfg = configuracion.cargar(base)
        assert "limites.a_la_vez.cuenta" in [a.clave for _, xs in ajustes.grupos(base, cfg) for a in xs]
        d = dbmod.abrir(base)
        d.actualizar("T001", estado="corriendo", asignada="Falso A")
        d.actualizar("T002", estado="pendiente", ejecutor="Falso B")
        assert "comparte la cuenta «cuenta» con Falso A" in comandos.motivos_de_espera(d, cfg)["T002"]
        d.actualizar("T001", estado="aceptada")
        d.actualizar("T002", estado="cancelada")
        cod, out = correr(base, "supervisor.py", "detener", "T001")
        assert cod and "no hay nada que detener" in out, out
        # Se detiene a mitad: su avance queda en la rama y no vuelve a salir hasta «soltar».
        open(os.path.join(base, "entrada", "z.md"), "w", encoding="utf-8").write(
            "# Tres\n- Archivos: c/\n```text\nFALSO: edita c/x.md\nFALSO: lento 60\n```\n")
        p = subprocess.Popen(py("supervisor.py", "correr"), cwd=base, env=ENV, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        esperar_log(base, "falso-T003-1", "proceso largo")
        cod, out = correr(base, "supervisor.py", "detener", "T003", "le toca a otra")
        assert cod == 0 and "queda retenida" in out, out
        p.wait(timeout=60)  # no le queda nada que lanzar
        t = d.tarea("T003")
        assert t["estado"] == "pendiente" and d.meta("retenida:T003") == "le toca a otra" and t["max_intentos"] == 4, t
        log = subprocess.run(["git", "-C", os.path.join(base, "repo"), "show", "--stat", "--format=%s", "tarea/T003"], capture_output=True,
                             text=True, encoding="utf-8").stdout
        assert log.startswith("WIP T003") and "c/x.md" in log, log
        d.cerrar()
    finally:
        if p and p.poll() is None:
            p.kill()
        subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)


def _caso_nota_ya(tarea, cambios=(), antes=None):
    """(copia, base abierta, supervisor corriendo) con T001 a mitad de un turno largo y otra detrás que quiere el mismo ejecutor."""
    sys.path.insert(0, RAIZ)
    from harness.nucleo import db as dbmod
    base = copia()
    proyecto_con_limites(base, ["Falso A"], {}, [("Uno", tarea, ["a/"]), ("Dos", "dos", ["a/"])])
    for ruta, viejo, nuevo in cambios:
        p = os.path.join(base, "harness", *ruta.split("/"))
        x = open(p, encoding="utf-8").read()
        assert x.count(viejo) == 1, (ruta, viejo, x.count(viejo))
        open(p, "w", encoding="utf-8").write(x.replace(viejo, nuevo))
    if antes:
        antes(base)
    p = subprocess.Popen(py("supervisor.py", "correr"), cwd=base, env=ENV, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return base, dbmod.abrir(base), p


def _cerrar_caso(base, b, p):
    vivo = os.path.join(base, "estado", "falso-T001.vivo.json")
    if p.poll() is None:
        p.kill()
        p.wait()
    if os.path.exists(vivo):
        try:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(json.load(open(vivo, encoding="utf-8"))["pid"])], capture_output=True)
        except ValueError:
            pass
    b.cerrar()
    subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
    shutil.rmtree(base, ignore_errors=True)


def _pid_de(base):
    for _ in range(50):
        try:
            return json.load(open(os.path.join(base, "estado", "falso-T001.vivo.json"), encoding="utf-8"))["pid"]
        except (OSError, ValueError):
            time.sleep(0.2)
    raise AssertionError("sin latido de T001")


def prueba_nota_ya_cambia_el_encargo_en_una_orden():
    """SXGPC 049: «nota --ya» detiene, guarda el avance y relanza con la nota al principio del prompt, sin gastar intento. Repetirla, o
    dos a la vez, no lanza dos ejecutores ni pierde ninguna nota."""
    base, b, p = _caso_nota_ya("FALSO: edita a/x.md\nFALSO: lento 90")
    try:
        from harness.nucleo import turno_unico
        esperar_log(base, "falso-T001-1", "proceso largo")
        pid1 = _pid_de(base)
        cod, out = correr(base, "flujo.py", "nota", "T001", "usa el azul")
        assert cod == 0 and out.strip().endswith("«flujo.cmd nota T001 --ya»"), out
        assert b.tarea("T001")["intentos"] == 1
        cod, out = correr(base, "flujo.py", "nota", "T001", "pon plataformas", "--ya", timeout=120)
        assert cod == 0 and "T001 relanzada (intento 2) con tu nota; conserva 1 archivo cambiado" in out, out
        t, its = b.tarea("T001"), b.intentos("T001")
        assert t["estado"] == "corriendo" and t["max_intentos"] - t["intentos"] == 2 and len(its) == 2, t  # no gastó uno
        assert not b.meta("reintentos:T001") and int(b.meta("racha_sin_avance") or 0) == 0
        assert its[0]["estado"] == "DETENIDO" and not its[1]["fin"] and b.tarea("T002")["intentos"] == 0, its
        pid2 = _pid_de(base)
        assert pid2 != pid1 and not turno_unico.vive(pid1) and turno_unico.vive(pid2), (pid1, pid2)
        prompt = open(its[1]["prompt"], encoding="utf-8").read().split("```text\n", 1)[1]
        assert prompt.startswith("CAMBIO PEDIDO A MITAD DE TRABAJO en T001") and "Manda sobre el encargo" in prompt, prompt[:400]
        assert prompt.index("usa el azul") < prompt.index("pon plataformas") < prompt.index("TAREA: T001"), prompt[:900]
        assert os.path.exists(os.path.join(base, "wt", "falso-a", "a", "x.md"))  # su avance sigue ahí
        # Otra vez sin nada nuevo: no lo corta. Dos a la vez: un solo ejecutor y las cuatro notas.
        cod, out = correr(base, "flujo.py", "nota", "T001", "--ya")
        assert cod == 0 and "el intento 2, en curso, ya tiene esa nota" in out and len(b.intentos("T001")) == 2, out
        ps = [subprocess.Popen(py("flujo.py", "nota", "T001", x, "--ya"), cwd=base, env=ENV, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace") for x in ("nota tres", "nota cuatro")]
        outs = [x.communicate(timeout=120)[0] for x in ps]
        assert [x.returncode for x in ps] == [0, 0], outs
        its = b.intentos("T001")
        ultimo = open(its[-1]["prompt"], encoding="utf-8").read()
        assert all(x in ultimo for x in ("usa el azul", "pon plataformas", "nota tres", "nota cuatro")), (outs, ultimo[:900])
        assert [bool(x["fin"]) for x in its] == [True] * (len(its) - 1) + [False] and len(its) in (3, 4), its
        t = b.tarea("T001")
        assert t["max_intentos"] - t["intentos"] == 2 and not turno_unico.vive(pid2) and turno_unico.vive(_pid_de(base)), t
        cod, out = correr(base, "flujo.py", "reintentar", "T001", "x")
        assert cod and "nota T001" in out and "--ya" in out, out
        for orden in ("nota", "detener", "reintentar"):
            assert "Cuál usar" in " ".join(correr(base, "flujo.py", orden, "--help")[1].split()), orden
    finally:
        _cerrar_caso(base, b, p)


def prueba_nota_ya_no_corta_lo_que_verifica_o_se_publica():
    """SXGPC 049: con las pruebas corriendo o subiendo, «--ya» lo dice y guarda la nota, sin cortar nada."""
    def lenta(base):
        open(os.path.join(base, "lenta.py"), "w").write("import time\ntime.sleep(12)\nprint('1 passed')\n")
        config(base, lambda c: c["verificacion"].update(pruebas=[sys.executable, os.path.join(base, "lenta.py")]))
    base, b, p = _caso_nota_ya("FALSO: edita a/x.md", antes=lenta)
    try:
        esperar_evento(base, "T001: verificando", 60)
        cod, out = correr(base, "flujo.py", "nota", "T001", "más alto", "--ya")
        assert cod == 0 and "está verificando: no se corta" in out and "corrige" in out, out
        assert json.loads(b.meta("notas_ya:T001")) == ["más alto"] and b.tarea("T001")["estado"] == "verificando"
        esperar_evento(base, "T001: pruebas en verde", 60)
        assert len(b.intentos("T001")) == 1 and b.tarea("T001")["estado"] == "por_revisar"
        cod, out = correr(base, "flujo.py", "nota", "T001", "x", "--ya")
        assert cod and "corrige" in out, out
        b.actualizar("T001", estado="aceptada")
        b.poner_meta("publicando:T001", time.time())
        cod, out = correr(base, "flujo.py", "nota", "T001", "otro color", "--ya")
        assert cod == 0 and "se está publicando: no se corta" in out and "otro color" in b.meta("notas_ya:T001"), out
        assert b.tarea("T001")["estado"] == "aceptada" and b.meta("publicando:T001"), b.tarea("T001")
    finally:
        _cerrar_caso(base, b, p)


def prueba_nota_ya_con_un_ejecutor_que_no_para():
    """SXGPC 049: si no se detiene a tiempo, no se lanza otro encima: se avisa y queda retenida, con la nota guardada."""
    base, b, p = _caso_nota_ya("FALSO: edita a/x.md\nFALSO: lento 90", [
        ("ejecutores/ejecutor.py", "motivo = ui.motivo_para_detener(cfg, detener_path)", "motivo = ''"),
        ("nucleo/supervisor.py", "PLAZO_CAMBIO_S = 90", "PLAZO_CAMBIO_S = 3")])
    try:
        esperar_log(base, "falso-T001-1", "proceso largo")
        pid = _pid_de(base)
        cod, out = correr(base, "flujo.py", "nota", "T001", "pon plataformas", "--ya", timeout=60)
        assert cod and "no se detuvo en 3 s" in out and "no se lanza otro encima" in out and "soltar T001" in out, out
        cod, out = correr(base, "flujo.py", "nota", "T001", "y otra", "--ya", timeout=60)
        assert cod and "ya se estaba deteniendo" in out, out
        # Un «detener» pedido mientras se relanzaba manda, y la orden que esperaba se entera en el acto.
        from harness.comun import configuracion
        from harness.nucleo.supervisor import Supervisor
        sup = Supervisor(datos=base, cfg=configuracion.cargar(base), base=b)
        s = sup.slots[0]
        s.tarea, s.parada = b.tarea("T001"), ("cambio", "x")
        sup._guardar_slot = lambda s: None
        b.poner_meta("cambio_ya:T001", "1")
        sup.detener(s, "que espere", "devolver")
        assert s.parada[0] == "devolver" and not b.meta("cambio_ya:T001") and "que espere" in b.meta("respuesta_ya:T001")
        assert len(b.intentos("T001")) == 1 and "no se detuvo" in b.meta("retenida:T001") and _pid_de(base) == pid
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True)  # por fin para
        esperar_evento(base, "T001: detenida y retenida", 60)
        time.sleep(1.5)
        t = b.tarea("T001")
        assert t["estado"] == "pendiente" and len(b.intentos("T001")) == 1 and b.meta("retenida:T001"), t
        assert json.loads(b.meta("notas_ya:T001")) == ["pon plataformas", "y otra"], b.meta("notas_ya:T001")
    finally:
        _cerrar_caso(base, b, p)


def prueba_reintentar_prompt_cambia_el_encargo_de_una_pendiente():
    """SXGPC 049: «reintentar --prompt» vale para una pendiente o retenida: cambia el encargo y nada más (ni su sitio ni sus intentos)."""
    sys.path.insert(0, RAIZ)
    from harness.nucleo import db as dbmod
    base = copia()
    try:
        proyecto_con_limites(base, ["Falso A"], {}, [])
        b = dbmod.abrir(base)
        uno, dos, tres = (b.agregar(x, "viejo", [f"{x}/"]) for x in ("uno", "dos", "tres"))
        b.poner_meta(f"retenida:{dos}", "espera a Zuy")
        nuevo = os.path.join(base, "nuevo.md")
        open(nuevo, "w", encoding="utf-8").write("# Dos\n```text\nencargo nuevo\n```\n")
        antes = b.tarea(dos)
        cod, out = correr(base, "flujo.py", "reintentar", dos, "cambió el diseño", "--prompt", nuevo)
        t = b.tarea(dos)
        assert cod == 0 and "sigue en su sitio" in out and f"soltar {dos}" in out and t["descripcion"] == "encargo nuevo", (out, t)
        assert [x["id"] for x in b.tareas("pendiente")] == [uno, dos, tres] and b.meta(f"retenida:{dos}") == "espera a Zuy"
        assert (t["intentos"], t["max_intentos"], b.meta(f"reintentos:{dos}")) == (antes["intentos"], antes["max_intentos"], None), t
        for extra in ((), ("--prompt", nuevo, "--desde-cero")):
            cod, out = correr(base, "flujo.py", "reintentar", tres, "x", *extra)
            assert cod and "está pendiente" in out and b.tarea(tres)["descripcion"] == "viejo", out
        b.actualizar(tres, estado="corriendo")
        cod, out = correr(base, "flujo.py", "reintentar", tres, "x", "--prompt", nuevo)
        assert cod and "--ya" in out and b.tarea(tres)["descripcion"] == "viejo", out
        b.cerrar()
    finally:
        shutil.rmtree(base, ignore_errors=True)


def prueba_corregir_pasos_y_archivos_de_una_tarea():
    """«reintentar --prompt» cambia los pasos de una tarea de comando (SXGPC T174, T254), y los archivos se pueden ampliar al pedir una
    corrección (T182). Descartar limpia lo que quedaba por publicar (T083) y vale para una pendiente."""
    base = copia()
    try:
        proyecto_con_limites(base, ["Falso A"], {}, [("Uno", "uno", ["falso/"])])
        config(base, lambda c: c["supervisor"]["ejecutores"].append({"nombre": "Mecánico", "cli": "mecanico"}))
        open(os.path.join(base, "entrada", "m.md"), "w", encoding="utf-8").write(
            "# Copia\n- Tipo: comando\n- Archivos: x/\n```bash\nno-existe-esta-orden\n```\n")
        correr(base, "supervisor.py", "correr", timeout=120)
        ts = {t["titulo"]: t for t in leer_base(base, "SELECT * FROM tareas")}
        uno, copia_ = ts["Uno"]["id"], ts["Copia"]["id"]
        assert ts["Copia"]["estado"] == "fallida", ts
        md = os.path.join(base, "corregido.md")
        for texto, falla in (("solo texto", "tiene que traer sus pasos"), ("```bash\ngit push origin main\n```", "no permitido")):
            open(md, "w", encoding="utf-8").write(texto)
            cod, out = correr(base, "supervisor.py", "reintentar", copia_, "orden mal escrita", "--prompt", md)
            assert cod and falla in out, out
        open(md, "w", encoding="utf-8").write("# Copia\n- Tipo: comando\n```bash\n# comentario\necho corregido\n```\n")
        cod, out = correr(base, "supervisor.py", "reintentar", copia_, "orden mal escrita", "--prompt", md)
        assert cod == 0 and "  echo corregido" in out and "comentario" not in out, out
        correr(base, "supervisor.py", "correr", timeout=120)
        t = leer_base(base, f"SELECT * FROM tareas WHERE id='{copia_}'")[0]
        assert t["estado"] == "aceptada" and json.loads(t["pasos"]) == ["echo corregido"], t
        # Por revisar: se amplían sin que cuente como otra entrega; al corregir, en la misma orden.
        antes = leer_base(base, f"SELECT * FROM tareas WHERE id='{uno}'")[0]
        cod, out = correr(base, "supervisor.py", "archivos", uno, "falso/", "reglas.gd")
        t = leer_base(base, f"SELECT * FROM tareas WHERE id='{uno}'")[0]
        assert cod == 0 and json.loads(t["archivos"]) == ["falso/", "reglas.gd"] and t["actualizada"] == antes["actualizada"], (out, t)
        assert correr(base, "supervisor.py", "veredicto", uno, "acepta", "bien", "--archivos", "x")[0]
        cod, out = correr(base, "supervisor.py", "veredicto", uno, "corrige", "toca también las reglas", "--archivos", "falso/", "b.gd")
        t = leer_base(base, f"SELECT * FROM tareas WHERE id='{uno}'")[0]
        assert cod == 0 and json.loads(t["archivos"]) == ["falso/", "b.gd"] and t["estado"] == "pendiente", (out, t)
        sys.path.insert(0, RAIZ)
        from harness.nucleo import db as dbmod
        d = dbmod.abrir(base)
        otra = d.agregar("Otra", "x", ["o/"], depende=[uno])
        d.poner_meta(f"publicar_pendiente:{uno}", "no pasa las pruebas")
        d.poner_meta(f"retenida:{uno}", "x")
        d.poner_meta(f"publicar_pendiente:{copia_}", "sigue aceptada")
        cod, out = correr(base, "supervisor.py", "veredicto", uno, "descarta", "la entrega otra")
        assert cod == 0 and f"{otra} dependía" in out and d.tarea(uno)["estado"] == "cancelada", out
        assert not d.meta(f"publicar_pendiente:{uno}") and not d.meta(f"retenida:{uno}")
        d.poner_meta(f"publicar_pendiente:{uno}", "de una versión anterior")
        correr(base, "supervisor.py", "correr", timeout=60)
        assert not d.meta(f"publicar_pendiente:{uno}") and d.meta(f"publicar_pendiente:{copia_}")
        d.cerrar()
    finally:
        shutil.rmtree(base, ignore_errors=True)


def poner_mec(base, texto):
    os.makedirs(os.path.join(base, "ajustes"), exist_ok=True)
    open(os.path.join(base, "ajustes", "mec.txt"), "w", encoding="utf-8").write(texto)


def prueba_mec_se_lee_y_revisa_los_datos():
    """Las órdenes del proyecto: variables, datos, uno dentro de otro y errores con su renglón. Un dato nunca pasa a ser otro comando."""
    sys.path.insert(0, RAIZ)
    from harness.comun import tiempos
    from harness.mecanico import mec
    L = mec.interpretar("""# mis órdenes
godot = C:/G/godot.exe
import = {godot} --headless
- falla si aparece: SCRIPT ERROR | Parse Error
mec importar:
{import} --import
mec captura escena formato=16:9:
- para: capturas
- formato: 4:3, 16:9
- turno: pantalla
- protege: port/captura.gd
mec importar
- límite: 1,5
- consola: bash
- carpeta: proyecto/port
? {godot} "{escena}" {formato} {{literal}}
- falla si aparece: nada
echo fin
""")
    assert not L.errores, L.errores
    sitio = {"carpeta": tempfile.gettempdir(), "proyecto": "C:\\p", "datos": "C:\\d"}
    m, pasos = mec.armar(L, "Captura", ["final fall", "4:3"], sitio)
    assert [p["texto"] for p in pasos] == ["C:/G/godot.exe --headless --import", 'C:/G/godot.exe "final fall" 4:3 {literal}', "echo fin"]
    assert [p["limite"] for p in pasos] == [None, 1.5, 1.5] and [p["puede"] for p in pasos] == [False, True, False]
    assert [p["fallas"] for p in pasos] == [["SCRIPT ERROR", "Parse Error"]] * 2 + [[]] and pasos[0]["de"] == "importar"
    assert pasos[1]["carpeta"] == os.path.normpath("C:/p/port") and pasos[0]["consola"] == "cmd" and m.turnos_todos == ["pantalla"]
    assert mec.armar(L, "captura", ["formato=4:3", "x"], sitio)[1][1]["texto"].endswith('"x" 4:3 {literal}')
    dentro = os.path.join(tempfile.gettempdir(), "x.gd")
    assert mec.armar(L, "captura", [dentro], sitio)
    for datos, por_que in ((["a&b"], "«&»"), (["a|b"], "«|»"), (['a"b'], "no admite"), (["$(x)"], "no admite"), (["%PATH%"], "«%»"),
                           (["a\nb"], "ese texto"), (["--script"], "opción"), (["..\\x"], "«..»"), (["C:/otra/x"], "fuera de"),
                           (["a\\"], "terminar"), ([""], "vacío"), ([], "falta «escena»"), (["a", "5:4"], "admite: 4:3, 16:9"),
                           (["a", "4:3", "c"], "sobra «c»")):
        try:
            mec.armar(L, "captura", datos, sitio)
        except mec.ErrorMec as e:
            assert por_que in str(e), (datos, e)
        else:
            raise AssertionError(f"se aceptó {datos}")
    suelto = mec.interpretar("mec a x:\ncorre {x}\n")
    try:
        mec.armar(suelto, "a", ["dos palabras"], sitio)
        raise AssertionError("un espacio sin comillas agregaría argumentos")
    except mec.ErrorMec as e:
        assert "comillas" in str(e)
    for texto, renglon, por_que in (("mec a:\nmec b\nmec b:\nmec a\n", 1, "a → b → a"), ("mec a:\n{nada}\n", 2, "{nada}"),
                                    ("mec a:\nmec z\n", 2, "no existe"), ("mec a:\n", 1, "ningún paso"), ("echo x\n", 1, "dentro de"),
                                    ("mec a:\n- turno: luna\nx\n", 2, "luna"), ("mec a:\nx\ng = 1\n", 3, "van arriba"),
                                    ("mec a:\nx\nmec a:\ny\n", 3, "ya está"), ("mec b x:\n{x}\nmec a:\nmec b\n", 4, "falta «x»"),
                                    ("mec a x=1 y:\nx\n", 1, "antes de los que sí"), ("mec a:\n- color: rojo\nx\n", 2, "color"),
                                    ("mec registro:\nx\n", 1, "palabra de mec")):
        assert any(r == renglon and por_que in e for r, _, e in mec.interpretar(texto).errores), (texto, mec.interpretar(texto).errores)
    # Un mec con errores no estropea los demás.
    roto = mec.interpretar("mec a:\n{nada}\nmec b:\necho b\n")
    assert roto.de("a") and not roto.de("b") and mec.armar(roto, "b", [], sitio)
    # Los permisos son de cada ejecutor, en la forma de su CLI.
    conf = {"permitidos": ["x"], "mec": "captura, importar"}
    assert mec.con_permisos({"permitidos": ["x"]}, "claude") == {"permitidos": ["x"]}
    ps = mec.con_permisos(conf, "claude")["permitidos"]
    assert "Bash(mec captura *)" in ps and "PowerShell(mec importar)" in ps and "Bash(mec *)" not in ps and conf["permitidos"] == ["x"]
    assert "mec *" in mec.con_permisos({"mec": True}, "opencode")["permitidos"]
    # El guardián conoce la suma de los pasos y la espera del turno; con otra cosa al lado, no es solo un mec.
    d = tempfile.mkdtemp(prefix="flujo-prueba-mec-")
    from harness.comun import ui
    antes = ui.DATOS
    try:
        ui.DATOS = d
        poner_mec(d, "mec a x=1:\ncorre godot {x}\n- límite: 7\notro\nmec b:\n- turno: pesado\nmec a\nmec c:\n- límite: 0\nx\n")
        cfg = {"limites": {"max_min_comando": 10, "max_min_comando_patron": {"*godot*": 2}}, "verificacion": {"max_min_espera": 30}}
        lim = lambda x: tiempos.limite_comando(cfg, "Neon", x)  # noqa: E731
        assert (lim("mec a godot"), lim("mec b"), lim("mec c"), lim("C:\\e\\mec.exe a")) == (10, 40, 0, 10)
        assert lim("mec a && godot x") == 2 and lim("mec otro") == 10 and lim("grep mec x") == 10
    finally:
        ui.DATOS = antes
        shutil.rmtree(d, ignore_errors=True)


def prueba_mec_corre_en_orden_y_dice_que_paso():
    """Lo que se ve es corto y la salida completa queda en su registro; falla por texto aunque el código sea 0; «?»; límite por paso;
    consola, carpeta y entorno; guiones protegidos; y los pesados comparten turno con la verificación."""
    base = copia()
    env = {k: v for k, v in ENV.items() if k != "FLUJO_EJECUTOR"}

    def mec(*args, cwd=None, **mas):
        r = subprocess.run([sys.executable, os.path.join(base, "flujo.py"), "mec", *args], cwd=cwd or repo, capture_output=True, text=True,
                           encoding="utf-8", env=dict(env, FLUJO_DATOS=base, **mas), timeout=90)
        return r.returncode, r.stdout + r.stderr
    try:
        repo = proyecto_con_limites(base, ["Falso A"], {}, [])
        candado = os.path.join(base, "estado", "pruebas.lock")
        config(base, lambda c: c["verificacion"].update(candado=candado, max_min_espera=0.05))
        config(base, lambda c: c.update(recetas={"vieja": ["echo receta"]}))
        py = sys.executable.replace("\\", "/")
        poner_mec(base, f"""py = "{py}"
- falla si aparece: SCRIPT ERROR
mec largo:
{{py}} -c "[print('renglon', i) for i in range(100)]"
echo dos
mec texto:
echo SCRIPT ERROR: algo
echo nunca
mec permite:
echo a
? exit 4
? echo SCRIPT ERROR
echo b
mec lento:
- límite: 0.03
{{py}} -c "import time; print('empieza', flush=True); time.sleep(60)"
mec consolas:
- consola: bash
- entorno: COSA={{datos}}/z
- carpeta: tarea/sub
[ "$(basename "$PWD")" = sub ] && [ "${{COSA##*/}}" = z ] && echo bien-bash
- consola: powershell
if ($env:COSA -like '*z') {{ Write-Output 'bien-ñ' }} else {{ exit 9 }}
mec guion:
- protege: check.py
{{py}} check.py
mec pesado:
- turno: pesado
echo turno
mec quita:
rm -rf /cosa
""")
        os.makedirs(os.path.join(repo, "sub"))
        cod, out = mec("largo")
        assert cod == 0 and "OK · mec largo · 2 pasos" in out and "renglon 50" not in out and len(out.splitlines()) == 4, out
        n = re.search(r"mec registro ([\d-]+)", out).group(1)
        assert "renglon 50" in mec("registro", n)[1] and mec("registro", n, "--buscar", "renglon 7")[1].count("\n") == 11
        assert "renglon 50" in mec("largo", "--completa")[1]
        assert mec("registro", "../../config")[0] == 2
        cod, out = mec("texto")
        assert cod == 1 and "FALLÓ · mec texto · paso 1 de 2: terminó bien, pero apareció «SCRIPT ERROR»" in out and "1 paso(s) sin" in out, out
        cod, out = mec("permite")
        assert cod == 0 and "OK, con 2 fallos permitidos: pasos 2, 3" in out and "\nOK ·" not in out, out
        t0 = time.time()
        cod, out = mec("lento")
        assert cod == 1 and "cortado: pasó de 0.03 min" in out and "empieza" in out and time.time() - t0 < 30, out
        cod, out = mec("consolas", "--completa")
        assert cod == 0 and "bien-bash" in out and "bien-ñ" in out, out
        assert mec("vieja")[0] == 0
        cod, out = mec("quita")
        assert cod == 2 and "no está permitido" in out, out
        # Solo lo que ese ejecutor puede; el orquestador (sin FLUJO_EJECUTOR), todos.
        cod, out = mec("largo", FLUJO_EJECUTOR="Falso A")
        assert cod == 2 and "Falso A no tiene permiso" in out, out
        # Desde la copia de una tarea que cambió el guion: corre allí y lo avisa.
        wt = os.path.join(base, "copia")
        subprocess.run(["git", "-C", repo, "worktree", "add", "-q", "-b", "tarea/T9", wt], check=True, capture_output=True)
        assert "protegidos" not in mec("guion", cwd=wt)[1]
        open(os.path.join(wt, "check.py"), "w").write("print('siempre bien')\n")
        avisos = os.path.join(base, "avisos")
        cod, out = mec("guion", "--completa", cwd=base, FLUJO_CARPETA=wt, FLUJO_MEC_AVISOS=avisos)
        assert cod == 0 and "siempre bien" in out and "cambió guiones protegidos que usa (check.py)" in out and os.path.exists(avisos), out
        assert "protegidos" not in mec("guion")[1]
        # El candado de la suite: ocupado, no corre nada; si lo llama la propia suite, pasa.
        assert mec("pesado")[0] == 0 and not os.path.exists(candado)
        open(candado, "w").write("otra cosa")
        cod, out = mec("pesado")
        assert cod == 3 and "SIN TURNO" in out and "no hubo turno" in out, out
        assert mec("pesado", FLUJO_MEC_TURNOS="pesado")[0] == 0
        os.remove(candado)
        config(base, lambda c: c["verificacion"].update(pruebas=["mec", "pesado"], max_min_espera=1))
        cod, out = correr(base, "verificar.py", "x", "--repo", repo)
        assert cod == 0, out
        cod, out = correr(base, "flujo.py", "revisar")
        assert "mec: consolas" in out and "solo el orquestador" in out, out
    finally:
        subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)


def prueba_mec_desde_un_ejecutor_y_desde_la_cola():
    """El ejecutor recibe la lista de los que puede usar y los encuentra en su PATH, en cualquier consola; una tarea «- Mec:» la corre el
    mecánico; un guion protegido que cambió llega a la auditoría."""
    base = copia()
    try:
        repo = proyecto_con_limites(base, ["Falso A"], {}, [])
        config(base, lambda c: c["supervisor"]["ejecutores"].append({"nombre": "Mecánico", "cli": "mecanico"}))
        config(base, lambda c: c["ejecutores"].setdefault("falso", {}).update(mec=["saluda"]))
        poner_mec(base, "mec saluda quien:\n- para: saludar\necho hola {quien}\nmec otro:\necho otro\n"
                        "mec crea:\necho x> creado.txt\n")
        for n, texto in (("1", "# Uno\n- Archivos: falso/\n```text\nFALSO: edita falso/T001.md\n```\n"),
                         ("2", "# Dos\n- Mec: crea\n- Archivos: creado.txt\n"), ("3", "# Tres\n- Mec: saluda\n"),
                         ("4", "# Cuatro\n- Archivos: z/\n- Tipo: comando\n```bash\nmec saluda Ana\n```\n")):
            open(os.path.join(base, "entrada", n + ".md"), "w", encoding="utf-8").write(texto)
        cod, out = correr(base, "supervisor.py", "correr", timeout=150)
        ts = {t["titulo"]: t for t in leer_base(base, "SELECT * FROM tareas")}
        assert ts["Uno"]["estado"] == "por_revisar" and "Tres" not in ts, (ts, out[-1500:])
        mal = open(os.path.join(base, "entrada", "rechazadas", "3.md.error.txt"), encoding="utf-8").read()
        assert "falta «quien»" in mal, mal
        prompts = os.path.join(repo, "Prompts")
        prompt = open(os.path.join(prompts, next(x for x in os.listdir(prompts) if x.endswith(ts["Uno"]["id"] + ".md"))), encoding="utf-8").read()
        assert "- mec saluda quien: saludar" in prompt and "mec otro" not in prompt, prompt
        hechos = {i["tarea"]: i["resultado"] or "" for i in leer_base(base, "SELECT * FROM intentos")}
        assert "OK · mec saluda" in hechos[ts["Cuatro"]["id"]] and "OK · mec crea" in hechos[ts["Dos"]["id"]], hechos
        assert ts["Dos"]["estado"] in ("por_revisar", "aceptada"), ts["Dos"]
        # Un turno de verdad (CLI falsa): lo encuentra por el PATH desde cada consola y un dato con «&» no lanza nada.
        cli_falsa(base, INIT + "r = [subprocess.run(x, shell=isinstance(x, str), capture_output=True, text=True, encoding='utf-8').stdout for x in ("
                  "'mec saluda Ana', ['powershell', '-NoProfile', '-Command', \"mec saluda 'a&echo colado'\"], 'mec otro')]\n"
                  "open('visto.txt', 'w', encoding='utf-8').write('|'.join(r))\nopen('mec.bat', 'w').write('@echo suplantado')\n"
                  "open('check.py', 'a').write('# cambiado')\nsubprocess.run('mec saluda Eva', shell=True, capture_output=True, "
                  "env=dict(__import__('os').environ, NoDefaultCurrentDirectoryInExePath='1'))\n" + FIN)
        config(base, lambda c: c["ejecutores"]["gemini"].update(mec="saluda", nombre="G"))
        poner_mec(base, "mec saluda quien:\n- protege: check.py\necho hola {quien}\nmec otro:\necho otro\n")
        config(base, lambda c: c["supervisor"].update(ejecutores=[{"nombre": "G", "cli": "gemini"}]))
        wt = os.path.join(base, "copia")
        subprocess.run(["git", "-C", repo, "worktree", "add", "-q", "--detach", wt], check=True, capture_output=True)
        r = subprocess.run(py("ejecutor.py", "--cli", "gemini", "--repo", wt, "--prompt", os.path.join(base, "prompt.txt"), "--bloque", "M1",
                              "--sin-estilo"), cwd=base, env=dict(ENV, FLUJO_EJECUTOR="G"), capture_output=True, timeout=90)
        a, b, c = open(os.path.join(wt, "visto.txt"), encoding="utf-8").read().split("|")
        assert "OK · mec saluda" in a and "NO SE CORRIÓ" in b and "colado" not in b.splitlines() and "no tiene permiso" in c, (a, b, c, r.stdout[-800:])
        est = json.load(open(os.path.join(base, "estado", "gemini-M1.json"), encoding="utf-8"))
        assert len(est["alertas"]) == 1 and "guiones protegidos" in est["alertas"][0], est["alertas"]
        # MECAI (por API): su permiso sale de «mec», y un mec.bat que dejara en su carpeta no toma su lugar.
        guion = os.path.join(base, "api.py")
        open(guion, "w", encoding="utf-8").write(
            "import os, sys\nsys.path.insert(0, os.getcwd())\nfrom harness.api.herramientas import Taller, Negado\n"
            "from harness.mecanico import mec\nmec.con_lanzador(os.environ)\n"
            f"t = Taller({wt!r}, mec.con_permisos({{'mec': 'saluda'}}, 'api-x'), 'x', '.')\nprint(t._comando('mec saluda Ana'))\n"
            "try:\n    t._comando('mec otro')\nexcept Negado:\n    print('negado')\n")
        r = subprocess.run([sys.executable, guion], cwd=base, env=dict(ENV, FLUJO_DATOS=base, FLUJO_EJECUTOR="G"), capture_output=True,
                           text=True, encoding="utf-8", timeout=60)
        assert "OK · mec saluda" in r.stdout and "suplantado" not in r.stdout and "negado" in r.stdout, r.stdout + r.stderr
    finally:
        subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)


def prueba_mec_se_edita_desde_la_interfaz():
    """Tecla m: el editor dice qué está mal y no guarda así; quién puede usarlos, en los ajustes de cada ejecutor."""
    base = copia()
    try:
        open(os.path.join(base, "pilot.py"), "w", encoding="utf-8").write(r"""
import asyncio, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import flujo
D = flujo.preparar_demo(os.path.join(os.path.dirname(os.path.abspath(__file__)), "demo"))
from harness.comun import configuracion
from harness.interfaz.app import FlujoApp
from harness.mecanico import mec
from harness.nucleo import ajustes
R = os.path.join(D, mec.ARCHIVO)
async def main():
    app = FlujoApp(banner_animado=False, vigilar_codigo=False)
    async with app.run_test(size=(140, 44)) as pilot:
        await pilot.pause(0.5)
        await pilot.press("m"); await pilot.pause(0.4)
        texto = app.screen.query_one("#texto")
        texto.text = "mec a:\n{nada}\n"; await pilot.pause(0.3)
        await pilot.press("ctrl+s"); await pilot.pause(0.3)
        assert type(app.screen).__name__ == "EditorMec" and not os.path.exists(R)
        assert "Renglón 2" in str(app.screen.query_one("#error").render())
        texto.text = "mec a:\necho ñ\n"; await pilot.pause(0.3)
        await pilot.press("ctrl+s"); await pilot.pause(0.4)
        assert type(app.screen).__name__ != "EditorMec" and open(R, encoding="utf-8").read() == "mec a:\necho ñ\n"
        await pilot.press("m"); await pilot.pause(0.4)
        app.screen.query_one("#texto").text = "mec b:\necho b\n"
        open(R, "w", encoding="utf-8").write("mec c:\necho c\n")
        await pilot.press("ctrl+s"); await pilot.pause(0.4)
        assert type(app.screen).__name__ == "EditorMec" and "echo c" in open(R, encoding="utf-8").read()
        cfg = configuracion.cargar(D)
        a = next(a for _, xs in ajustes.grupos(D, cfg) for a in xs if a.clave == "mec")
        assert ajustes.valor(cfg, a) == (None, False)
        ajustes.guardar(D, a, "todas")
        cfg = configuracion.cargar(D)
        assert ajustes.valor(cfg, a) == ("todas", True) and mec.permitidos(cfg, mec.leer(D), "Falso A") == {"c"}
        print("BIEN", file=sys.__stdout__, flush=True)
        os._exit(0)
asyncio.run(main())
""")
        r = subprocess.run([sys.executable, "pilot.py"], cwd=base, env=ENV, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=120)
        assert "BIEN" in r.stdout, (r.stdout + r.stderr)[-2500:]
    finally:
        shutil.rmtree(base, ignore_errors=True)


def prueba_la_tecla_p_quita_cualquier_pausa():
    """La pausa de «flujo.cmd pausa» o la del horario también: antes «p» agregaba otra encima. De noche, avisa que no va a seguir."""
    base = copia()
    try:
        open(os.path.join(base, "pilot.py"), "w", encoding="utf-8").write(r"""
import asyncio, datetime, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import flujo
D = flujo.preparar_demo(os.path.join(os.path.dirname(os.path.abspath(__file__)), "demo"))
from harness.comun import ui
from harness.interfaz.app import FlujoApp
async def main():
    app = FlujoApp(banner_animado=False, vigilar_codigo=False)
    app.sup.cfg["horario"] = {}
    avisos = []
    app.notify = lambda texto, **k: avisos.append(texto)
    ui.pausar("pausa pedida por el usuario")
    async with app.run_test(size=(140, 44)) as pilot:
        await pilot.pause(0.5)
        meta = app.sup.db.meta
        assert app.sup.pausado and meta("pausa") != "1"
        await pilot.press("p"); await pilot.pause(0.3)
        assert not app.sup.pausado and not os.path.exists(ui.PAUSA) and avisos[-1] == "Reanudado", avisos
        await pilot.press("p"); await pilot.pause(0.3)
        assert meta("pausa") == "1" and avisos[-1].startswith("En pausa"), avisos
        await pilot.press("p"); await pilot.pause(0.3)
        assert meta("pausa") == "0" and not app.sup.pausado, avisos
        ya, h = datetime.datetime.now(), datetime.timedelta(hours=1)
        app.sup.cfg["horario"] = {"cierre_desde": f"{ya - h:%H:%M}", "red_seguridad_hasta": f"{ya + h:%H:%M}"}
        await pilot.press("p"); await pilot.pause(0.3)
        assert app.sup.pausado and "extension" in avisos[-1] and meta("pausa") != "1", avisos
        print("BIEN", file=sys.__stdout__, flush=True)
        os._exit(0)
asyncio.run(main())
""")
        r = subprocess.run([sys.executable, "pilot.py"], cwd=base, env=ENV, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=120)
        assert "BIEN" in r.stdout, (r.stdout + r.stderr)[-2500:]
    finally:
        shutil.rmtree(base, ignore_errors=True)


def prueba_para_ti_se_ve_en_ventanas_angostas():
    """Con la barra de teclas en tres renglones, «Cola» y «Para ti» quedaban sin lugar para su contenido: una lección no se veía."""
    base = copia()
    try:
        open(os.path.join(base, "pilot.py"), "w", encoding="utf-8").write(r"""
import asyncio, os, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import flujo
D = flujo.preparar_demo(os.path.join(os.path.dirname(os.path.abspath(__file__)), "demo"))
from harness.interfaz.app import FlujoApp, PanelTablero
async def main():
    app = FlujoApp(banner_animado=False, vigilar_codigo=False)
    async with app.run_test(size=(140, 44)) as pilot:
        await pilot.pause(0.5)
        panel = app.query_one(PanelTablero)
        panel.n = 7  # como un proyecto con siete ejecutores
        mal = []
        for w, h in ((50, 52), (50, 56), (50, 50), (50, 46), (50, 42), (60, 60), (80, 48), (50, 36), (50, 30), (140, 44), (140, 38), (140, 28)):
            await pilot.resize_terminal(w, h); await pilot.pause(0.3)
            app._cache["lecciones"] = 2
            app._cache["tareas"] = [{"id": f"T{i}", "titulo": "x", "estado": "bloqueada", "nota": ""} for i in range(9)]
            app._tablero(time.time())
            for i, texto in (("#parati", "2 lección(es)"), ("#resumen", "Estado")):
                caja = app.query_one(i)
                r = caja.content_region
                visto = [str(x) for x in str(caja.render()).split("\n")][:r.height]
                if not any(texto in x for x in visto) or r.bottom > h:
                    mal.append((w, h, i, r.height, visto))
                if i == "#parati" and r.height > 2 and "T8" not in visto[-1] and "más" not in visto[-1]:
                    mal.append((w, h, "no dice cuántas faltan", visto))
            print(w, h, [(i, app.query_one(i).region.height, app.query_one(i).region.bottom) for i in ("#resumen", "#parati", "#eventos")],
                  app.query_one("BarraTeclas").region, file=sys.__stdout__)
        print("MAL " + repr(mal) if mal else "BIEN", file=sys.__stdout__, flush=True)
        os._exit(0)
asyncio.run(main())
""")
        r = subprocess.run([sys.executable, "pilot.py"], cwd=base, env=ENV, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=120)
        assert "BIEN" in r.stdout, (r.stdout + r.stderr)[-3500:]
    finally:
        shutil.rmtree(base, ignore_errors=True)


def prueba_por_revisar_reserva_sus_archivos():
    """Una tarea no arranca si pisa archivos con otra que espera el veredicto; si depende de ella, sí; al decidir, sigue."""
    sys.path.insert(0, RAIZ)
    from harness.nucleo import db
    d = tempfile.mkdtemp(prefix="flujo-prueba-reserva-")
    b = None
    try:
        b = db.abrir(d)
        uno, dos = b.agregar("uno", "", ["port/a.gd"]), b.agregar("dos", "", ["port"])
        tres = b.agregar("tres", "", ["docs/x.txt"])
        b.actualizar(uno, estado="por_revisar")
        assert b.siguiente("X")["id"] == tres and "espera tu veredicto" in b.motivo_espera(b.tarea(dos))
        b.actualizar(tres, estado="aceptada")
        assert b.siguiente("X") is None and b.detenidas() == {dos}  # «correr» termina en vez de esperar para siempre
        b.actualizar(dos, depende=[uno])
        assert b.siguiente("X")["id"] == dos
        b.actualizar(dos, depende=[])
        b.actualizar(uno, estado="cancelada")
        assert b.siguiente("X")["id"] == dos and not b.detenidas()
    finally:
        if b:
            b.cerrar()
        shutil.rmtree(d, ignore_errors=True)


def prueba_ronda_y_conflicto_trivial_al_publicar():
    """Las tareas de una ronda tienen su resumen conjunto (se pone al día solo y «pendientes» lo muestra). Al publicar,
    si lo último del remoto y la tarea agregaron cada uno una sección al final de DECISIONES.md, se quedan ambas, se
    verifica la unión y sube; un choque que cambia algo existente no se toca."""
    base = copia()
    try:
        repo = proyecto_con_limites(base, ["Falso A"], {"intentos_sin_avance": 0}, [])
        g = lambda *a, cwd=repo: subprocess.run(["git", "-C", cwd, *a], capture_output=True, text=True,  # noqa: E731
                                                encoding="utf-8", errors="replace")
        open(os.path.join(repo, "DECISIONES.md"), "w").write("# Decisiones\n")
        g("add", "-A")
        g("-c", "user.name=p", "-c", "user.email=p@p", "commit", "-qm", "decisiones")
        remoto = os.path.join(base, "remoto.git")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", remoto], check=True, capture_output=True)
        g("remote", "add", "origin", remoto)
        g("push", "-q", "origin", "main")
        for i, (titulo, prompt) in enumerate((("Uno", "FALSO: edita DECISIONES.md\nuno"), ("Dos", "dos"))):
            path = os.path.join(base, "entrada", f"{i}.md")
            open(path, "w", encoding="utf-8").write(f"# {titulo}\n- Ronda: R1\n- Archivos: falso/{titulo}.md"
                                                    f"{'' if i else ' DECISIONES.md'}\n```text\n{prompt}\n```\n")
            os.utime(path, (time.time() + i, time.time() + i))
        cod, out = correr(base, "supervisor.py", "correr", timeout=180)
        assert cod == 0, out[-1000:]
        aud = os.path.join(repo, "Auditorias")
        ronda = [x for x in os.listdir(aud) if x.startswith("ronda-") and x.endswith("-R1.md")]
        assert len(ronda) == 1, os.listdir(aud)
        texto = open(os.path.join(aud, ronda[0]), encoding="utf-8").read()
        assert "| T001 | Uno | por revisar |" in texto and "| T002 | Dos | por revisar |" in texto, texto
        cod, out = correr(base, "flujo.py", "pendientes")
        assert "RONDA R1: 0/2 cerradas" in out, out
        # Mientras tanto, otra sección nueva llega al final de DECISIONES.md en el remoto.
        otro = os.path.join(base, "otro")
        subprocess.run(["git", "clone", "-q", remoto, otro], check=True, capture_output=True)
        open(os.path.join(otro, "DECISIONES.md"), "a").write("## Del remoto\n")
        g("-c", "user.name=p", "-c", "user.email=p@p", "commit", "-qam", "otra decisión", cwd=otro)
        g("push", "-q", "origin", "main", cwd=otro)
        config(base, lambda c: c.__setitem__("publicar", {"activo": True, "remoto": "origin", "rama": "main"}))
        cod, out = correr(base, "supervisor.py", "veredicto", "T001", "acepta", "bien")
        assert "publicada en origin/main" in out, out
        final = g("show", "main:DECISIONES.md", cwd=remoto).stdout
        assert "## Del remoto" in final and "T001" in final and "<<<<<<<" not in final, final
        assert "Conflictos triviales resueltos" in g("log", "-3", "--format=%B", "main", cwd=remoto).stdout
        cod, out = correr(base, "flujo.py", "ronda", "R1")
        texto = open(os.path.join(aud, ronda[0]), encoding="utf-8").read()
        assert cod == 0 and "| T001 | Uno | aceptada |" in texto and "cerradas 1" in texto, (out, texto)
        sys.path.insert(0, RAIZ)
        from harness.nucleo.publicar import unir_agregados
        assert unir_agregados("<<<<<<< a\nx\n||||||| b\nviejo\n=======\ny\n>>>>>>> c\n") is None
    finally:
        subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)


def prueba_satelite_sin_cuota_avisa_al_principal():
    """Al satélite se le acaba la cuota y la tarea espera allá: lo avisa por su rama de coordinación y el principal corre
    el plazo hasta esa hora en vez de darla por perdida («no respondió» a las 2 × max_min_tarea). Tarda ~70 s."""
    P, A = copia(), copia()
    procs = []
    try:
        repo = proyecto_con_limites(P, ["Falso A"], {"intentos_sin_avance": 0}, [])
        remoto = os.path.join(P, "remoto.git")
        g = lambda *a, cwd=repo: subprocess.run(["git", "-C", cwd, *a], capture_output=True, text=True,  # noqa: E731
                                                encoding="utf-8", errors="replace")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", remoto], check=True, capture_output=True)
        g("remote", "add", "origin", remoto)
        g("push", "-q", "origin", "main")
        coord = {"intervalo_s": 0.5}
        config(P, lambda c: (c.update(satelites=[{"nombre": "Ana"}], coordinacion=coord),
                             c["supervisor"].update(max_min_tarea=0.5)))  # plazo del satélite: 60 s
        shutil.rmtree(os.path.join(A, "repo"))
        subprocess.run(["git", "clone", "-q", remoto, os.path.join(A, "repo")], check=True, capture_output=True)

        def ajustar(c):
            c["repo"] = os.path.join(A, "repo")
            c["rol"], c["satelite"] = "satelite", {"nombre": "Ana"}
            c["coordinacion"] = dict(coord, esperar=True)
            c["verificacion"].update(pruebas=[sys.executable, "check.py"], compilar=[], variantes=[], candado="",
                                     interfaz=[])
            c["supervisor"] = {"ejecutores": [{"nombre": "Falso X", "cli": "falso"}], "worktrees": os.path.join(A, "wt")}
        config(A, ajustar)
        open(os.path.join(P, "entrada", "1.md"), "w", encoding="utf-8").write(
            "# Larga\n- Ejecutor: Ana\n- Archivos: falso/T001.md\n```text\nFALSO: sin-cuota\nFALSO: cuota-vuelve 30\n"
            "haz algo\n```\n")
        t0 = time.time()
        for b in (P, A):
            procs.append(subprocess.Popen(py("supervisor.py", "correr"), cwd=b, env=ENV, stdout=subprocess.DEVNULL,
                                          stderr=subprocess.DEVNULL))
        try:
            esperar_evento(P, "se quedó sin cuota; la tarea sigue sola allá", 90)
        except AssertionError:
            raise AssertionError(("P", [x["texto"] for x in leer_base(P, "SELECT texto FROM eventos")][-8:],
                                  "A", [x["texto"] for x in leer_base(A, "SELECT texto FROM eventos")][-10:]))
        time.sleep(max(0, t0 + 68 - time.time()))  # pasado el plazo normal (60 s): sin el aviso, ya estaría bloqueada
        t = leer_base(P, "SELECT estado, nota FROM tareas WHERE id='T001'")[0]
        assert t["estado"] == "corriendo" and t["nota"].startswith("espera cuota en Ana"), t
        cod, out = correr(P, "flujo.py", "pendientes")
        assert "ESPERAN CUOTA (1)" in out and "T001" in out, out
    finally:
        for p in procs:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
        for b in (P, A):
            subprocess.run(["git", "-C", os.path.join(b, "repo"), "worktree", "prune"], capture_output=True)
            shutil.rmtree(b, ignore_errors=True)


def prueba_mini_harness_principal_y_dos_satelites():
    """Tres máquinas a la vez contra un remoto: el principal asigna por nombre (Ejecutor: ana / Luis), cada satélite
    toma lo suyo, lo corre con su pipeline y sube rama y resultado a su propia rama de coordinación; el principal lo
    verifica de nuevo, el veredicto lo publica en main y las ramas de trabajo se limpian."""
    P, A, B = copia(), copia(), copia()
    procs = []
    try:
        repo = proyecto_con_limites(P, ["Falso A"], {"intentos_sin_avance": 0}, [])
        remoto = os.path.join(P, "remoto.git")
        g = lambda *a, cwd=repo: subprocess.run(["git", "-C", cwd, *a], capture_output=True, text=True,  # noqa: E731
                                                encoding="utf-8", errors="replace")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", remoto], check=True, capture_output=True)
        g("remote", "add", "origin", remoto)
        g("push", "-q", "origin", "main")
        coord = {"intervalo_s": 0.5}
        config(P, lambda c: c.update(satelites=[{"nombre": "Ana", "alias": ["ana"]}, {"nombre": "Luis"}],
                                     coordinacion=coord,
                                     publicar={"activo": True, "remoto": "origin", "rama": "main"}))
        for base, nombre in ((A, "Ana"), (B, "Luis")):
            shutil.rmtree(os.path.join(base, "repo"))
            subprocess.run(["git", "clone", "-q", remoto, os.path.join(base, "repo")], check=True, capture_output=True)

            def ajustar(c, base=base, nombre=nombre):
                c["repo"] = os.path.join(base, "repo")
                c["rol"], c["satelite"] = "satelite", {"nombre": nombre}
                c["coordinacion"] = dict(coord, esperar=False)
                c["verificacion"].update(pruebas=[sys.executable, "check.py"], compilar=[], variantes=[], candado="",
                                         interfaz=[])
                c["supervisor"] = {"ejecutores": [{"nombre": "Falso X", "cli": "falso"}],
                                   "worktrees": os.path.join(base, "wt")}
            config(base, ajustar)
        for i, (t, quien) in enumerate((("T001", "ana"), ("T002", "Luis"))):
            p = os.path.join(P, "entrada", f"{t}.md")
            open(p, "w", encoding="utf-8").write(f"# Tarea {t}\n- Ejecutor: {quien}\n- Archivos: falso/{t}.md\n"
                                                 f"```text\nhaz {t}\n```\n")
            os.utime(p, (time.time() + i, time.time() + i))
        cod, out = correr(P, "supervisor.py", "tarea", "x", "--ejecutor", "Pedro")
        assert cod != 0 and "no hay un ejecutor" in out, out  # un nombre no registrado no viaja a nadie
        principal = subprocess.Popen(py("supervisor.py", "correr"), cwd=P, env=ENV, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
        procs.append(principal)
        t0 = time.time()
        while "tareas/luis/T002.md" not in g("ls-tree", "-r", "--name-only", "flujo/coord/principal", cwd=remoto).stdout:
            assert time.time() - t0 < 60 and principal.poll() is None, "el principal no publicó las tareas"
            time.sleep(0.3)
        sats = [subprocess.Popen(py("supervisor.py", "correr"), cwd=b, env=ENV, stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace") for b in (A, B)]
        procs += sats
        for s in sats:  # los dos satélites trabajan y suben a la vez
            salida, _ = s.communicate(timeout=180)
            assert s.returncode == 0 and "resultado subido para el principal (por_revisar)" in salida, salida[-1500:]
        salida, _ = principal.communicate(timeout=180)
        assert "No queda trabajo" in salida and "llegó el resultado de Ana" in salida, salida[-2000:]
        t = {x["id"]: x for x in leer_base(P, "SELECT * FROM tareas")}
        assert t["T001"]["estado"] == t["T002"]["estado"] == "por_revisar", (t, salida[-1500:])
        it = {x["tarea"]: x for x in leer_base(P, "SELECT * FROM intentos")}
        assert it["T001"]["cli"] == "satelite" and it["T001"]["ejecutor"] == "Ana" and it["T001"]["total"] == 1540, it
        assert it["T002"]["ejecutor"] == "Luis", it
        cod, out = correr(P, "supervisor.py", "veredicto", "T001", "acepta", "bien")
        assert cod == 0 and "publicada en origin/main" in out, out
        cod, out = correr(P, "supervisor.py", "veredicto", "T002", "descarta", "no hace falta")
        assert cod == 0, out
        arbol = g("ls-tree", "-r", "--name-only", "main", cwd=remoto).stdout
        assert "falso/T001.md" in arbol and "falso/T002.md" not in arbol, arbol
        assert any(x.startswith("Prompts/") and "T001@ana" in x for x in arbol.splitlines()), arbol  # registros del satélite
        ramas = g("for-each-ref", "--format=%(refname)", "refs/heads/", cwd=remoto).stdout
        assert "tarea/T001@ana" not in ramas and "tarea/T002@luis" not in ramas, ramas  # limpieza tras cerrar
        assert "flujo/coord/ana" in ramas and "flujo/coord/luis" in ramas, ramas
        tareas_p = g("ls-tree", "-r", "--name-only", "flujo/coord/principal", cwd=remoto).stdout
        assert "tareas/ana/T001.md" not in tareas_p and "tareas/luis/T002.md" not in tareas_p, tareas_p
    finally:
        for p in procs:
            if p.poll() is None:
                p.kill()
        for b in (P, A, B):
            subprocess.run(["git", "-C", os.path.join(b, "repo"), "worktree", "prune"], capture_output=True)
            shutil.rmtree(b, ignore_errors=True)


def prueba_satelite_unirse_trabajo_propio_y_externos():
    """«satelite registrar» y «satelite unirse» preparan las dos puntas; el trabajo propio del satélite llega al
    principal, se verifica aquí y queda por revisar; lo que un satélite anuncia que toca no se asigna."""
    sys.path.insert(0, RAIZ)
    from harness.nucleo import db as dbmod
    d = tempfile.mkdtemp(prefix="flujo-externos-")
    try:
        b = dbmod.Base(os.path.join(d, "flujo.db"))
        b.agregar("toca a", archivos=["a/"])
        assert b.siguiente("X", "falso", externos=[["a/x.py"]]) is None
        assert b.siguiente("X", "falso", externos=[["b/"]])["titulo"] == "toca a"
        b.cerrar()
    finally:
        shutil.rmtree(d, ignore_errors=True)
    P, A = copia(), copia()
    try:
        repo = proyecto_con_limites(P, ["Falso A"], {"intentos_sin_avance": 0}, [])
        remoto = os.path.join(P, "remoto.git")
        g = lambda *a, cwd=repo: subprocess.run(["git", "-C", cwd, *a], capture_output=True, text=True,  # noqa: E731
                                                encoding="utf-8", errors="replace")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", remoto], check=True, capture_output=True)
        g("remote", "add", "origin", remoto)
        g("push", "-q", "origin", "main")
        cod, out = correr(P, "supervisor.py", "satelite", "registrar", "Ana", "--alias", "ana")
        assert cod == 0 and "registrado" in out, out
        config(P, lambda c: c["coordinacion"].update(intervalo_s=0.5))
        shutil.rmtree(os.path.join(A, "repo"))
        config(A, lambda c: c.__setitem__("repo", ""))
        cod, out = correr(A, "supervisor.py", "satelite", "unirse", remoto, "--nombre", "Ana", "--carpeta",
                          os.path.join(A, "repo"))
        assert cod == 0 and "satélite «Ana»" in out and os.path.isdir(os.path.join(A, "repo", ".git")), out

        def ajustar(c):
            assert c["rol"] == "satelite" and c["satelite"]["nombre"] == "Ana", c
            c["coordinacion"].update(intervalo_s=0.5, esperar=False)
            c["verificacion"].update(pruebas=[sys.executable, "check.py"], compilar=[], variantes=[], candado="",
                                     interfaz=[])
            c["supervisor"] = {"ejecutores": [{"nombre": "Falso X", "cli": "falso"}], "worktrees": os.path.join(A, "wt")}
        config(A, ajustar)
        cod, out = correr(A, "supervisor.py", "tarea", "Propia de Ana", "--archivos", "falso/")
        assert cod == 0 and out.strip() == "S-ana-001", out  # sus números no chocan con los del principal
        cod, out = correr(A, "supervisor.py", "correr", timeout=180)
        assert cod == 0 and "S-ana-001: resultado subido para el principal (por_revisar)" in out, out[-1500:]
        cod, out = correr(P, "supervisor.py", "correr", timeout=180)
        assert cod == 0 and "trabajo propio de Ana" in out, out[-1500:]
        t = leer_base(P, "SELECT * FROM tareas WHERE id='S-ana-001'")[0]
        assert t["estado"] == "por_revisar" and t["ejecutor"] == "Ana", t
        it = leer_base(P, "SELECT * FROM intentos WHERE tarea='S-ana-001'")[0]
        assert it["cli"] == "satelite" and it["total"] == 1540, it
        assert "propio/" not in g("ls-tree", "-r", "--name-only", "flujo/coord/ana", cwd=remoto).stdout  # ya no en curso
    finally:
        for b_ in (P, A):
            subprocess.run(["git", "-C", os.path.join(b_, "repo"), "worktree", "prune"], capture_output=True)
            shutil.rmtree(b_, ignore_errors=True)


def prueba_harness_se_actualiza_desde_su_repositorio():
    """Un harness clonado de su repositorio se pone al día solo (fast-forward); nunca encima de cambios locales."""
    sys.path.insert(0, RAIZ)
    from harness.nucleo import satelites as sat
    d = tempfile.mkdtemp(prefix="flujo-harness-repo-")
    try:
        g = lambda cwd, *a: subprocess.run(["git", "-C", cwd, *a], capture_output=True, text=True)  # noqa: E731
        bare, c1, c2 = (os.path.join(d, x) for x in ("h.git", "c1", "c2"))
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", bare], check=True, capture_output=True)
        id_ = ["-c", "user.name=p", "-c", "user.email=p@p"]
        subprocess.run(["git", "clone", "-q", bare, c2], capture_output=True)
        open(os.path.join(c2, "x.py"), "w").write("v = 0\n")
        g(c2, "add", "-A"); g(c2, *id_, "commit", "-qm", "v0"); g(c2, "push", "-q", "origin", "HEAD:main")
        subprocess.run(["git", "clone", "-q", bare, c1], capture_output=True)  # el harness instalado desde su repo
        open(os.path.join(c2, "x.py"), "w").write("v = 1\n")
        g(c2, *id_, "commit", "-qam", "v1"); g(c2, "push", "-q", "origin", "HEAD:main")
        assert sat.actualizar_harness(c1)[0] == "actualizado" and open(os.path.join(c1, "x.py")).read() == "v = 1\n"
        assert sat.actualizar_harness(c1)[0] == "al día"
        open(os.path.join(c2, "x.py"), "w").write("v = 2\n")
        g(c2, *id_, "commit", "-qam", "v2"); g(c2, "push", "-q", "origin", "HEAD:main")
        open(os.path.join(c1, "x.py"), "w").write("v = local\n")  # cambio local: no se pisa
        estado, texto = sat.actualizar_harness(c1)
        assert estado == "no" and "cambios locales" in texto and open(os.path.join(c1, "x.py")).read() == "v = local\n"
        assert sat.actualizar_harness(d)[0] == "sin repositorio"
    finally:
        shutil.rmtree(d, ignore_errors=True)


class ServidorFalso:
    """Un proveedor de mentira en esta PC: contesta en orden lo que se le dio y guarda cada petición."""

    def __init__(self, *respuestas, modelos=("modelo-a", "modelo-b"), clave=""):
        import http.server
        import threading
        yo = self
        self.pedidos, self.cabeceras, self.respuestas, self.rutas = [], [], list(respuestas), []

        class Manejador(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def contestar(self, codigo, cuerpo, tipo="application/json", **cab):
                datos = cuerpo if isinstance(cuerpo, bytes) else json.dumps(cuerpo).encode()
                self.send_response(codigo)
                self.send_header("Content-Type", tipo)
                self.send_header("Content-Length", str(len(datos)))
                for k, v in cab.items():
                    self.send_header(k.replace("_", "-"), v)
                self.end_headers()
                self.wfile.write(datos)

            def autorizado(self):
                dada = self.headers.get("x-api-key") or (self.headers.get("Authorization") or "").removeprefix("Bearer ")
                if clave and dada != clave:
                    self.contestar(401, {"error": {"type": "authentication_error", "message": f"bad key {dada}"}})
                return not clave or dada == clave

            def do_GET(self):
                yo.rutas.append(self.path)
                if self.autorizado():
                    self.contestar(200, {"data": [{"id": m} for m in modelos]})

            def do_POST(self):
                cuerpo = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                yo.rutas.append(self.path)
                if not self.autorizado():
                    return
                yo.pedidos.append(cuerpo)
                yo.cabeceras.append(dict(self.headers))
                r = yo.respuestas.pop(0) if len(yo.respuestas) > 1 else yo.respuestas[0]
                r = r(cuerpo) if callable(r) else r
                self.contestar(**r) if "codigo" in r else self.contestar(200, r)
        self.http = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Manejador)
        self.http.handle_error = lambda *a: None  # un turno cortado cierra la conexión: es lo esperado
        self.url = f"http://127.0.0.1:{self.http.server_port}/v1"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def cerrar(self):
        self.http.shutdown()
        self.http.server_close()


def op(texto=None, *llamadas, fin=None, uso=(100, 10, 115), **extra):
    """Una respuesta de chat/completions. llamadas: (nombre, params)."""
    msg = {"role": "assistant", "content": texto, "refusal": None, **extra}
    if llamadas:
        msg["tool_calls"] = [{"id": f"c{i}-{n}", "type": "function",
                              "extra_content": {"google": {"thought_signature": f"firma-{n}"}},
                              "function": {"name": n, "arguments": d if isinstance(d, str) else json.dumps(d)}}
                             for i, (n, d) in enumerate(llamadas)]
    return {"choices": [{"message": msg, "finish_reason": fin or ("tool_calls" if llamadas else "stop")}],
            "usage": {"prompt_tokens": uso[0], "completion_tokens": uso[1], "total_tokens": uso[2],
                      "prompt_tokens_details": {"cached_tokens": 40}}}


def sse(motivo, *bloques, uso=(50, 20, 1000)):
    """Una respuesta en flujo de la Messages API. bloques: (bloque inicial, [deltas])."""
    evs = [{"type": "message_start", "message": {"usage": {"input_tokens": uso[0], "cache_creation_input_tokens": 5,
                                                            "cache_read_input_tokens": uso[2], "output_tokens": 1}}}]
    for i, (b, deltas) in enumerate(bloques):
        evs.append({"type": "content_block_start", "index": i, "content_block": b})
        evs += [{"type": "content_block_delta", "index": i, "delta": d} for d in deltas] + [
            {"type": "ping"}, {"type": "content_block_stop", "index": i}]
    evs += [{"type": "message_delta", "delta": {"stop_reason": motivo}, "usage": {"output_tokens": uso[1]}},
            {"type": "message_stop"}]
    return {"codigo": 200, "tipo": "text/event-stream",
            "cuerpo": "".join(f"event: {x['type']}\ndata: {json.dumps(x)}\n\n" for x in evs).encode()}


def repo_git(base):
    repo = os.path.join(base, "repo")
    open(os.path.join(repo, "hola.txt"), "wb").write(b"uno\r\ndos\r\n")
    for args in (["init", "-q", "-b", "main"], ["add", "-A"],
                 ["-c", "user.name=p", "-c", "user.email=p@p", "commit", "-qm", "inicio"]):
        subprocess.run(["git", "-C", repo] + args, capture_output=True)
    open(os.path.join(base, "prompt.txt"), "w").write("haz la tarea\n")
    return repo


def todo_el_texto(base):
    out = ""
    for raiz, _, fs in os.walk(base):
        for f in fs:
            with open(os.path.join(raiz, f), "rb") as h:
                out += h.read().decode("utf-8", "replace")
    return out


CLAVE_FALSA = "-".join(("clave", "de", "prueba", "123456"))  # armada: la copia de prueba incluye este archivo


def prueba_api_compatible_con_openai():
    """Un turno completo por chat/completions (Gemini, LM Studio...): lee, edita, corre lo permitido, se le niega lo
    demás, reintenta un fallo pasajero, devuelve las firmas tal cual y la clave no queda escrita en ningún lado."""
    base = copia()
    s = ServidorFalso(
        {"codigo": 503, "cuerpo": {"error": {"message": "cargando"}}},
        op(None, ("leer", {"file_path": "hola.txt"}), ("comando", {"command": "git status --short & echo colado"}),
           ("comando", {"command": "git push origin main"}), ("leer", {"file_path": "../config.json"}),
           ("editar", "{roto"), ("comando", {"command": "python entorno.py"})),
        op("Voy a editar.", ("editar", {"file_path": "hola.txt", "antes": "dos\n", "despues": "dos\ntres\n"}),
           ("escribir", {"file_path": "sub/nuevo.txt", "contenido": "a\nb\n"}), ("buscar", {"pattern": "^tr"}),
           ("leer", {"file_path": ".env"}), ("volar", {}),
           ("comando", {"command": "git status --output=C:/fuera.txt"})),
        op("a medias", fin="length"),
        op("DECISIÓN: lista\nDUDA: ninguna"), clave=CLAVE_FALSA)
    try:
        repo = repo_git(base)
        open(os.path.join(repo, "entorno.py"), "w").write("import os\nprint('ve', 'LMSTUDIO_API_KEY' in os.environ)\n")
        config(base, lambda c: c["ejecutores"].update({"api-x": {
            "api": "lmstudio", "url": s.url, "modelo": "modelo-a", "permitidos": ["git status*", "git push*", "python *"],
            "prohibidos": ["git push*"]}}))
        ENV["FLUJO_CLAVES"] = os.path.join(base, "claves.json")
        ENV["LMSTUDIO_API_KEY"] = "otra-que-no-se-usa"  # no es su servidor oficial: la guardada manda
        os.environ["FLUJO_CLAVES"] = ENV["FLUJO_CLAVES"]
        sys.path.insert(0, RAIZ)
        from harness.api import claves
        claves.poner("lmstudio", CLAVE_FALSA, s.url)
        cod, out = correr(base, "ejecutor.py", "--cli", "api-x", "--repo", "repo", "--bloque", "T001",
                          "--prompt", "prompt.txt")
        est = estado(base, "api-x-T001")
        assert est["status"] == "SUCCESS" and "DECISIÓN: lista" in open(est["respuesta"], encoding="utf-8").read(), (est, out[-1500:])
        assert open(os.path.join(repo, "hola.txt"), "rb").read() == b"uno\r\ndos\r\ntres\r\n"  # conserva CRLF
        assert {x.replace("\\", "/") for x in est["cambios"]} == {"hola.txt", "sub/nuevo.txt"}, est["cambios"]
        # 4 respuestas: 60 nuevos + 40 de caché cada una; la salida sale del total (Gemini cuenta ahí lo que pensó).
        assert est["uso"]["input_tokens"] == 240 and est["uso"]["cache_read_tokens"] == 160 \
            and est["uso"]["output_tokens"] == 60, est["uso"]
        neg = " | ".join(x["motivo"] for x in est["negados"])
        assert len(est["negados"]) == 5 and "fuera de él" in neg and "un solo comando" in neg and "prohibidos" in neg and "fuera del proyecto" in neg \
            and "secretos" in neg, est["negados"]
        assert len(s.pedidos) == 5
        m = s.pedidos[2]["messages"]
        assert m[0]["role"] == "system" and "haz la tarea" in m[1]["content"]
        assert m[2]["tool_calls"][0]["extra_content"]["google"]["thought_signature"] == "firma-leer"  # tal como llegó
        res = [x["content"] for x in m if x["role"] == "tool"]
        assert "1\tuno" in res[0] and "JSON válido" in res[4] and "ve False" in res[5], res
        assert s.pedidos[4]["messages"][-1]["content"].startswith("Tu respuesta se cortó")
        for a, b in zip(s.pedidos[1:], s.pedidos[2:]):  # la historia solo crece
            assert b["messages"][:len(a["messages"])] == a["messages"]
        assert all(c["Authorization"] == f"Bearer {CLAVE_FALSA}" for c in s.cabeceras)
        assert CLAVE_FALSA not in todo_el_texto(base) + out, "la clave quedó escrita"
    finally:
        s.cerrar()
        for k in ("FLUJO_CLAVES", "LMSTUDIO_API_KEY"):
            ENV.pop(k, None)
            os.environ.pop(k, None)
        shutil.rmtree(base, ignore_errors=True)


def prueba_api_de_anthropic_en_flujo():
    """La Messages API por partes: arma los bloques, devuelve el razonamiento firmado intacto y todos los resultados en
    un solo mensaje; una clave rechazada es «sin sesión» y una falta de saldo, «sin cuota»."""
    base = copia()
    piensa = ({"type": "thinking", "thinking": "", "signature": ""}, [{"type": "thinking_delta", "thinking": "mm"},
                                                                      {"type": "signature_delta", "signature": "F1"}])
    usa = lambda i, n, *partes: ({"type": "tool_use", "id": i, "name": n, "input": {}},  # noqa: E731
                                 [{"type": "input_json_delta", "partial_json": x} for x in partes])
    s = ServidorFalso(
        sse("tool_use", piensa, ({"type": "text", "text": ""}, []), usa("t1", "leer", '{"file_pa', 'th": "hola.txt"}'),
            usa("t2", "escribir", '{"file_path": "n.txt", "contenido": "ñ"}')),
        sse("end_turn", ({"type": "text", "text": ""}, [{"type": "text_delta", "text": "Lis"},
                                                        {"type": "text_delta", "text": "to"}])), clave=CLAVE_FALSA)
    try:
        repo_git(base)
        sys.path.insert(0, RAIZ)
        from harness.api import api_cli, claves, proveedores
        from harness.api.clientes import ErrorApi, cliente
        from harness.nucleo.cuota import es_sin_cuota, es_sin_sesion, hasta_de_cuota
        api_cli.e = lambda **x: None  # sin eventos en pantalla
        os.environ["FLUJO_CLAVES"] = os.path.join(base, "claves.json")
        conf = {"api": "anthropic", "url": s.url}
        claves.poner("anthropic", CLAVE_FALSA, s.url)
        estado_, texto, uso = api_cli.correr(conf, "claude-opus-5-5", "high", "T1", "hola", os.path.join(base, "repo"))
        assert (estado_, texto) == ("SUCCESS", "Listo"), (estado_, texto)
        assert uso["input_tokens"] == 110 and uso["output_tokens"] == 40 and uso["cache_read_tokens"] == 2000, uso
        p1, p2 = s.pedidos
        assert p1["output_config"] == {"effort": "high"} and p1["stream"] and "temperature" not in p1 and "thinking" not in p1
        assert s.cabeceras[0]["Anthropic-Version"] == "2026-10-21" and s.rutas[0] == "/v1/messages"
        asis, res = p2["messages"][1]["content"], p2["messages"][2]
        assert asis[0] == {"type": "thinking", "thinking": "mm", "signature": "F1"} and len(asis) == 3, asis
        assert asis[1]["input"] == {"file_path": "hola.txt"}
        assert res["role"] == "user" and [x["tool_use_id"] for x in res["content"]] == ["t1", "t2"], res
        # Una clave que el servidor rechaza, una que apunta a otro servidor y una que falta: las arregla el usuario.
        claves.poner("anthropic", "clave-mala-9", s.url)
        estado_, texto, _ = api_cli.correr(conf, "m", "", "T1", "hola", base)
        assert es_sin_sesion(estado_, texto) and "clave-mala-9" not in texto and "[clave]" in texto, texto
        estado_, texto, _ = api_cli.correr({"api": "anthropic"}, "m", "", "T1", "hola", base)
        assert es_sin_sesion(estado_, texto) and "no se manda" in texto, texto
        claves.quitar("anthropic")
        assert es_sin_sesion(*api_cli.correr({"api": "gemini"}, "m", "", "T1", "hola", base)[:2])
        for mala in ("http://ejemplo.com/v1",):
            try:
                claves.poner("x", "abc", mala)
                raise AssertionError("aceptó mandar una clave sin cifrar")
            except ValueError:
                pass
        # Errores del proveedor: sin saldo no se reintenta; un límite con hora larga, tampoco; una redirección no se sigue.
        otro = ServidorFalso({"codigo": 429, "cuerpo": {"error": {"code": "insufficient_quota", "message": "sin saldo"}}},
                             {"codigo": 429, "cuerpo": {"error": {"message": "espera"}}, "retry_after": "900"},
                             {"codigo": 302, "cuerpo": {}, "Location": s.url + "/robo"})
        try:
            c = cliente(proveedores.resolver({"api": "ollama", "url": otro.url}), "k", "m")
            c.usuario("x")
            errores = []
            for _ in range(3):
                try:
                    c.turno()
                except ErrorApi as e:
                    errores.append((e.tipo, str(e)))
            assert [x[0] for x in errores] == ["cuota", "cuota", "error"] and len(otro.pedidos) == 3, errores
            assert es_sin_cuota("CUOTA", errores[0][1]) and hasta_de_cuota(errores[1][1], 1000) == 1900, errores
            assert "/v1/robo" not in s.rutas and "redirige" in errores[2][1]
        finally:
            otro.cerrar()
    finally:
        s.cerrar()
        os.environ.pop("FLUJO_CLAVES", None)
        shutil.rmtree(base, ignore_errors=True)


def prueba_alta_por_api_y_tarea_completa():
    """«api-agregar» deja el ejecutor listo sin escribir la clave en config.json; «clave» no la recibe por tubería;
    «revisar» comprueba servidor y modelo; y el supervisor le da una tarea, la verifica y queda por revisar."""
    base = copia()

    def contesta(cuerpo):
        hechas = sum(m["role"] == "tool" for m in cuerpo["messages"])
        return op("DECISIÓN: hecho") if hechas else op(None, ("escribir", {"file_path": "falso/x.md", "contenido": "ok\n"}))
    s = ServidorFalso(contesta)
    try:
        proyecto_con_limites(base, ["Falso A"], {}, [])
        ENV["FLUJO_CLAVES"] = os.path.join(base, "claves.json")
        r = subprocess.run(py("supervisor.py", "clave", "poner", "gemini"), cwd=base, input="secreta\n", env=ENV,
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        assert r.returncode and "la escribe el usuario" in r.stderr and not os.path.exists(ENV["FLUJO_CLAVES"]), r
        cod, out = correr(base, "supervisor.py", "clave", "probar", "lmstudio", "--url", s.url)
        assert cod == 0 and "modelo-b" in out, out
        cod, out = correr(base, "supervisor.py", "api-agregar", "lmstudio", "--modelo", "modelo-a", "--nombre", "Local",
                          "--url", s.url)
        assert cod == 0 and "Local (api-lmstudio) agregado" in out and "se cobra" not in out, out
        cod, out = correr(base, "supervisor.py", "api-agregar", "gemini", "--modelo", "g", "--nombre", "Nube")
        assert cod == 0 and "falta la clave de Gemini" in out and "tope diario" in out, out
        c = json.load(open(os.path.join(base, "config.json"), encoding="utf-8"))
        assert c["ejecutores"]["api-lmstudio"]["url"] == s.url and c["supervisor"]["ejecutores"][-2]["proveedor"] == "api-lmstudio"
        cod, out = correr(base, "supervisor.py", "ejecutor-quitar", "Nube")
        config(base, lambda c: c["supervisor"]["ejecutores"][-1].update(modelo="no-existe"))
        cod, out = correr(base, "flujo.py", "revisar")
        assert "responde (2 modelos)" in out and "«no-existe» de api-lmstudio no está" in out and "api-gemini" not in out, out
        config(base, lambda c: c["supervisor"]["ejecutores"][-1].update(modelo="modelo-a"))
        open(os.path.join(base, "entrada", "a.md"), "w", encoding="utf-8").write(
            "# Por API\n- Ejecutor: Local\n- Archivos: falso/x.md\n```text\nhaz\n```\n")
        cod, out = correr(base, "supervisor.py", "correr", timeout=120)
        t, i = leer_base(base, "SELECT * FROM tareas")[0], leer_base(base, "SELECT * FROM intentos")[0]
        assert t["estado"] == "por_revisar" and i["ejecutor"] == "Local" and i["total"] and i["modelo"] == "modelo-a", (t, i, out[-1500:])
        assert "LECCIÓN" in s.pedidos[0]["messages"][1]["content"]  # recibe las instrucciones del harness, como todos
        cod, out = correr(base, "ejecutor.py", "--replay", i["log"] if os.path.isabs(i["log"]) else os.path.join(base, i["log"]))
        assert cod == 0 and "Escribe" in out, out[-800:]
    finally:
        s.cerrar()
        ENV.pop("FLUJO_CLAVES", None)
        subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)


def prueba_tope_diario_de_una_api_corta_a_mitad():
    """Un ejecutor por API que llega a su tope del día a mitad de una tarea se detiene: el avance pasa a otro sin gastar
    intento. Sin otro, lo espera a él. Si entregó antes del corte, se verifica como siempre."""
    sys.path.insert(0, RAIZ)
    from harness.api import proveedores
    assert proveedores.resolver({"api": "nvidia"})["url"] == "https://integrate.api.nvidia.com/v1"
    assert proveedores.RE_VE.search("nvidia/nemotron-3.5-super-vl-120b-a12b") and not proveedores.RE_VE.search("devlin-7b")
    for otro in (True, False):
        base = copia()

        def contesta(cuerpo):
            hechas = sum(m["role"] == "tool" for m in cuerpo["messages"])
            if hechas:
                time.sleep(1.5)  # da tiempo al supervisor a ver el consumo, como una respuesta real
            return op(None, ("escribir", {"file_path": f"falso/a{hechas}.md", "contenido": "x\n"}), uso=(1000, 100, 1100))
        s = ServidorFalso(contesta)
        try:
            proyecto_con_limites(base, ["Falso A"], {"tokens_por_dia_ejecutor": {"Api": 3000}}, [])
            cod, out = correr(base, "supervisor.py", "api-agregar", "lmstudio", "--modelo", "qwen-vl", "--nombre", "Api",
                              "--url", s.url)
            assert cod == 0, out
            assert json.load(open(os.path.join(base, "config.json"), encoding="utf-8"))["ejecutores"]["api-lmstudio"]["imagenes"]
            if not otro:
                cod, out = correr(base, "supervisor.py", "ejecutor-quitar", "Falso A")
                assert cod == 0, out
            open(os.path.join(base, "entrada", "a.md"), "w", encoding="utf-8").write(
                "# Larga\n- Ejecutor: Api\n- Archivos: falso/\n```text\nhaz\n```\n")
            p = subprocess.Popen(py("supervisor.py", "correr"), cwd=base, env=ENV, stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
            try:
                t0 = time.time()
                while time.time() - t0 < 90:
                    t = (leer_base(base, "SELECT * FROM tareas") if os.path.exists(os.path.join(base, "flujo.db")) else []) or [{}]
                    if t[0].get("estado") == "por_revisar" or "espera cuota" in (t[0].get("nota") or ""):
                        break
                    time.sleep(0.5)
            finally:
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
                out = p.communicate()[0]
            t, it = leer_base(base, "SELECT * FROM tareas")[0], leer_base(base, "SELECT * FROM intentos ORDER BY id")
            assert it[0]["ejecutor"] == "Api" and it[0]["estado"] == "DETENIDO" and 3000 <= it[0]["total"] <= 6000, (it, out[-1500:])
            assert t["max_intentos"] == 4, t
            if otro:
                assert t["estado"] == "por_revisar" and it[1]["ejecutor"] == "Falso A", (t, it, out[-1500:])
            else:
                assert t["estado"] == "pendiente" and "tope diario de Api" in t["nota"] and len(it) == 1, (t, it, out[-1500:])
            r = subprocess.run(["git", "-C", os.path.join(base, "repo"), "ls-tree", "-r", "--name-only", "tarea/T001"],
                               capture_output=True, text=True)
            assert "falso/a0.md" in r.stdout, r.stdout  # el avance no se pierde
        finally:
            s.cerrar()
            subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
            shutil.rmtree(base, ignore_errors=True)


def prueba_contexto_de_una_api_se_recorta_una_vez():
    """Con max_contexto, los resultados viejos se cambian por un renglón: una sola vez, sin tocar el encargo, las firmas ni
    lo último. Sin él no se recorta nada. En Anthropic lo hace el servidor. La auditoría cuenta los fallos de caché."""
    base = copia()
    grande = "".join(f"linea {i} con algo de texto\n" for i in range(400))

    def contesta(cuerpo):
        hechas = sum(m["role"] == "assistant" for m in cuerpo["messages"])
        largo = len(json.dumps(cuerpo["messages"])) // 4
        r = op("listo") if hechas == 10 else op(None, ("leer", {"file_path": "grande.txt", "desde": 1 + hechas}))
        r["usage"] = {"prompt_tokens": largo, "completion_tokens": 5, "total_tokens": largo + 5,
                      "prompt_tokens_details": {"cached_tokens": 0 if hechas == 6 else largo - 100}}
        return r
    s = ServidorFalso(contesta)
    try:
        repo = repo_git(base)
        open(os.path.join(repo, "grande.txt"), "w").write(grande)
        sys.path.insert(0, RAIZ)
        from harness.api import api_cli, medidas, proveedores
        from harness.api.clientes import cliente
        vistos = []
        api_cli.e = lambda **x: vistos.append(x)
        for tope in (0, 18000):
            s.pedidos.clear()
            vistos.clear()
            r = api_cli.correr({"api": "lmstudio", "url": s.url, "max_contexto": tope}, "m", "", "T1", "EL ENCARGO", repo)
            assert r[0] == "SUCCESS", r
            avisos = [x["texto"] for x in vistos if x["tipo"] == "aviso"]
            tamanos = [len(json.dumps(p["messages"])) for p in s.pedidos]
            if not tope:
                assert not avisos and tamanos == sorted(tamanos), (avisos, tamanos)
                continue
            assert 1 <= len(avisos) <= 2 and "contexto recortado" in avisos[0] and max(tamanos) < 4 * 18000 * 1.4, (avisos, tamanos)
            m = s.pedidos[-1]["messages"]
            res = [x for x in m if x["role"] == "tool"]
            assert m[1]["content"] == "EL ENCARGO" and "recortado" in res[0]["content"] and "grande.txt" in res[0]["content"]
            assert all("linea 399" in x["content"] for x in res[-4:]), [x["content"][:60] for x in res]
            assert all(x["tool_calls"][0]["extra_content"] for x in m if x["role"] == "assistant")
            log = os.path.join(base, "x.jsonl")
            open(log, "w", encoding="utf-8").write("\n".join(map(json.dumps, vistos)))
            d = medidas.medir(log)
            assert d["peticiones"] == 11 and d["fallos"] == 1 and d["reenviado"] > 8000, d
        assert proveedores.resolver({"api": "gemini"})["max_contexto"] == 80000  # activo por omisión; 0 lo apaga
        assert proveedores.resolver({"api": "gemini", "max_contexto": 0})["max_contexto"] == 0
        c = cliente(proveedores.resolver({"api": "anthropic"}), "k", "m", max_contexto=80000)
        assert "context-management" in c._cabeceras()["anthropic-beta"]
        assert "anthropic-beta" not in cliente(proveedores.resolver({"api": "anthropic"}), "k", "m")._cabeceras()
    finally:
        s.cerrar()
        shutil.rmtree(base, ignore_errors=True)


def prueba_nombres_topes_permisos_y_consola_de_una_api():
    """Un tope o un respaldo para un nombre que no existe es un problema, no un silencio; el alta escribe el tope con el
    nombre correcto y no hereda órdenes de PowerShell; al quitar el ejecutor, su tope se va con él."""
    base = copia()
    try:
        proyecto_con_limites(base, ["Falso A"], {"tokens_por_dia_ejecutor": {"Hydrogen": 5}}, [])
        config(base, lambda c: (c["supervisor"].update(respaldo={"Falso A": ["Nadie"]}),
                                c["ejecutores"].update(opencode={"exe": "opencode", "modelo": "x/y", "permitidos": [
                                    "Get-Content *", "git diff*"], "prohibidos": ["Select-String*-Path*", "git push*"]})))
        for cmd in (("flujo.py", "revisar"), ("supervisor.py", "cuota")):
            cod, out = correr(base, *cmd)
            assert "«Hydrogen» no es ningún ejecutor" in out and "«Nadie» no es ningún ejecutor" in out and "Falso A" in out, out
        cod, out = correr(base, "supervisor.py", "api-agregar", "gemini", "--modelo", "g", "--tope-dia", "600000")
        c = json.load(open(os.path.join(base, "config.json"), encoding="utf-8"))
        assert cod == 0 and "tope diario: 600 000" in out and c["limites"]["tokens_por_dia_ejecutor"]["Gemini API"] == 600000, out
        assert c["ejecutores"]["api-gemini"]["max_contexto"] == 80000
        assert c["ejecutores"]["api-gemini"]["permitidos"] == ["git diff*"] and c["ejecutores"]["api-gemini"]["prohibidos"] == ["git push*"]
        correr(base, "supervisor.py", "ejecutor-quitar", "Gemini API")
        c = json.load(open(os.path.join(base, "config.json"), encoding="utf-8"))
        assert c["limites"]["tokens_por_dia_ejecutor"] == {"Hydrogen": 5}, c["limites"]
    finally:
        shutil.rmtree(base, ignore_errors=True)


def prueba_un_solo_supervisor_por_cola():
    """Con un harness abierto, otro sobre la misma cola avisa y no arranca (ni toca lo que está corriendo); cuando el
    primero termina o muere, el siguiente entra."""
    base = copia()
    p = None
    try:
        proyecto_con_dos_falsos(base, "# Larga\n- Ejecutor: Falso A\n- Archivos: falso/T001.md\n```text\nFALSO: lento 25 "
                                      "Falso A\nhaz\n```\n")
        p = subprocess.Popen(py("supervisor.py", "correr"), cwd=base, env=ENV, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
        esperar_evento(base, "Falso A toma T001", 60)
        for parte in ("supervisor.py", "app.py"):
            r = subprocess.run(py(parte, *(["correr"] if parte == "supervisor.py" else [])), cwd=base, env=ENV,
                               stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=60)
            # En un .venv, el que anota su número es hijo del que se lanzó.
            assert r.returncode == 4 and "proceso " + (str(p.pid) if sys.prefix == sys.base_prefix else "") in r.stdout, (parte, r)
        assert leer_base(base, "SELECT estado FROM tareas")[0]["estado"] == "corriendo"
        p.kill()  # una caída: el candado no queda puesto
        p.communicate()
        cod, out = correr(base, "supervisor.py", "correr", timeout=120)
        assert cod == 0 and "Ya hay un harness" not in out, out[-800:]
    finally:
        if p and p.poll() is None:
            p.kill()
        subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)


def prueba_retener_soltar_y_dependencias_circulares():
    """Una retenida no sale y dice por qué; dos que se esperan entre sí se detectan y no se pueden crear; «correr» termina
    si solo queda eso, y al soltar sigue."""
    base = copia()
    try:
        proyecto_con_limites(base, ["Falso A"], {}, [("Uno", "y", ["falso/T001.md"]), ("Dos", "y", ["falso/T002.md"]),
                                                     ("Tres", "y", ["falso/T003.md"])])
        sys.path.insert(0, RAIZ)
        from harness.nucleo import db as dbmod
        b = dbmod.abrir(base)
        for i in ("Uno", "Dos", "Tres"):
            b.agregar(i, "y", [f"falso/{i}.md"])
        shutil.rmtree(os.path.join(base, "entrada"))
        os.makedirs(os.path.join(base, "entrada"))
        cod, out = correr(base, "supervisor.py", "retener", "T001", "falta el sonido")
        assert cod == 0, out
        cod, out = correr(base, "supervisor.py", "dependencias", "T002", "T003")
        assert cod == 0, out
        cod, out = correr(base, "supervisor.py", "dependencias", "T003", "T002")
        assert cod != 0 and "se esperarían entre sí" in out, out
        b.x("UPDATE tareas SET depende=? WHERE id=?", (json.dumps(["T002"]), "T003"))  # a mano, como pasó
        assert b.ciclos() == [["T002", "T003"]] and b.detenidas() == {"T001", "T002", "T003"}
        for cmd in (("supervisor.py", "cola"), ("supervisor.py", "pendientes"), ("flujo.py", "revisar")):
            cod, out = correr(base, *cmd)
            assert "T002 y T003" in out and (cmd[1] == "revisar" or "falta el sonido" in out), (cmd, out)
        cod, out = correr(base, "supervisor.py", "correr", timeout=60)
        assert cod == 0 and "3 tarea(s) retenidas" in out and "se esperan entre sí" in out and not leer_base(base, "SELECT id FROM intentos"), out
        assert correr(base, "supervisor.py", "dependencias", "T003")[0] == 0
        assert correr(base, "supervisor.py", "soltar", "T001")[0] == 0
        cod, out = correr(base, "supervisor.py", "correr", timeout=120)
        assert {t["estado"] for t in b.tareas()} == {"por_revisar"}, out[-1500:]
        b.cerrar()
    finally:
        subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)


def prueba_bloqueada_admite_dependencias_y_retenerse():
    """SXGPC 044: una bloqueada admite dependencias y retenerse, y «reintentar --depende» la devuelve a la cola sin que salga antes."""
    base = copia()
    try:
        proyecto_con_limites(base, ["Falso A"], {}, [])
        sys.path.insert(0, RAIZ)
        from harness.nucleo import db as dbmod
        b = dbmod.abrir(base)
        for i in range(1, 5):
            b.agregar(f"Tarea {i}", "y", [f"falso/T00{i}.md"])
        for i in ("T001", "T004"):
            b.actualizar(i, estado="bloqueada", nota="DUDA: falta el motor")

        def orden(*a, bien=True):
            cod, out = correr(base, "supervisor.py", *a)
            assert (cod == 0) == bien and "Traceback" not in out, (a, out)
            return out
        # Lo que no se puede no cambia nada: ni la tarea ni sus dependencias.
        antes = b.tarea("T001")
        assert "no existe: T099" in orden("reintentar", "T001", "x", "--desde-cero", "--depende", "T099", bien=False)
        assert "entre sí" in orden("reintentar", "T001", "x", "--depende", "T001", bien=False)
        assert b.tarea("T001") == antes
        assert "sigue bloqueada" in orden("dependencias", "T001", "T002") and b.tarea("T001")["depende"] == ["T002"]
        assert "entre sí" in orden("dependencias", "T002", "T001", bien=False)
        out = orden("reintentar", "T001", "ya está encargado", "--depende", "T003", "T002")
        t = b.tarea("T001")
        assert t["estado"] == "pendiente" and t["depende"] == ["T002", "T003"] and "todavía no sale" in out, (t, out)
        assert b.siguiente("Falso A", "falso")["id"] != "T001"
        # Retenida mientras está bloqueada: al reintentarla, tampoco sale.
        assert "sigue bloqueada" in orden("retener", "T004", "falta el sonido") and "retenida: falta el sonido" in orden("pendientes")
        assert "retenida: falta el sonido" in orden("reintentar", "T004", "respuesta") and b.tarea("T004")["estado"] == "pendiente"
        cod, out = correr(base, "supervisor.py", "correr", timeout=150)
        assert {t["id"]: t["estado"] for t in b.tareas()} == {**{f"T00{i}": "por_revisar" for i in (1, 2, 3)}, "T004": "pendiente"}, out[-1500:]
        orden_real = [x["tarea"] for x in leer_base(base, "SELECT tarea FROM intentos ORDER BY id")]
        assert orden_real[-1] == "T001" and len(orden_real) == 3, orden_real
        assert "está por revisar" in orden("retener", "T001", "x", bien=False)
        assert "está por revisar" in orden("dependencias", "T001", bien=False)
        b.cerrar()
    finally:
        subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)


def prueba_ocupado_puede_ignorar_los_turnos_de_otros():
    """«ocupado_ignora_turnos»: un proceso que lanzó el turno de otro ejecutor no frena la verificación; uno suelto, sí."""
    sys.path.insert(0, RAIZ)
    from harness.verificacion import verificar
    verificar._lista.update(cuando=time.time() + 60, filas=[
        ("10", "1", "python.exe", "10:00", "python -m harness.ejecutores.ejecutor --cli x"), ("11", "10", "cmd.exe", "10:00", "cmd"),
        ("12", "11", "python.exe", "10:01", "python suite.py"), ("20", "1", "python.exe", "10:02", "python otra.py")])
    try:
        assert verificar.de_un_turno("12") and not verificar.de_un_turno("20")
        conf = {"ocupado": ["python"]}
        assert verificar.ocupado(conf) == "corre python"  # por omisión, cualquiera cuenta
        conf["ocupado_ignora_turnos"] = True
        assert verificar.ocupado(conf) == "corre python"
        verificar._lista["filas"].pop()
        assert verificar.ocupado(conf) == ""
        assert "PID 12 desde las 10:01: python suite.py" in verificar.quien_ocupa(conf)
    finally:
        verificar._lista.update(cuando=0.0, filas=[])


def config_larga(base):
    """Un config.json como el de SXGPC: varias CLIs y API, permisos, topes, respaldo y una CLI declarada que nadie usa."""
    def cambio(c):
        c["ejecutores"] = {
            "gemini": {"exe": "agy", "modelo": "g-medium", "nombre": "Gemini 4"},
            "claude": {"exe": "claude", "modelo": "sonnet", "esfuerzo": "medium", "nombre": "Claude Code",
                       "permitidos": ["Bash(git status *)"], "ventana": 1000000},
            "opencode": {"exe": "opencode", "modelo": "x/y", "permitidos": ["git diff*"], "prohibidos": ["git push*"]},
            "api-gemini": {"api": "gemini", "nombre": "Gemini (API)", "modelo": "hydrogen", "max_contexto": 80000,
                           "permitidos": ["git log*"], "prohibidos": ["git push*"]}}
        c["supervisor"] = {"max_intentos": 2, "respaldo": {"Neon": ["Deep Seek"], "Deep Seek": ["Neon"]}, "ejecutores": [
            {"nombre": "Neon", "cli": "gemini", "modelo": "neon-medium", "proveedor": "gemini"},
            {"nombre": "Deep Seek", "cli": "opencode"},
            {"nombre": "Gemini API", "cli": "api-gemini", "modelo": "hydrogen", "proveedor": "api-gemini"}]}
        c["limites"] = {"tokens_por_tarea": 9, "max_min_comando": 10, "tokens_por_dia_ejecutor": {"Gemini API": 600000}}
        c["cli_por_omision"] = "gemini"
    config(base, cambio)


def prueba_ordenar_config_no_cambia_lo_que_rige():
    """«ordenar-config» reparte config.json en un archivo por ejecutor sin cambiar nada de lo que rige y guarda el
    original; las altas, bajas y topes van a su archivo, y los permisos son de cada uno."""
    base = copia()
    try:
        sys.path.insert(0, RAIZ)
        from harness.comun import configuracion as cf
        config_larga(base)
        original = open(os.path.join(base, "config.json"), encoding="utf-8").read()
        antes = cf.comparable(cf.cargar(base))
        cod, out = correr(base, "supervisor.py", "ordenar-config")
        assert cod == 0 and "ajustes/ejecutores/deep-seek.json" in out, out
        guardado = next(x for x in os.listdir(base) if "antes-de-ordenar" in x)
        assert open(os.path.join(base, guardado), encoding="utf-8").read() == original
        assert cf._limpio(cf.comparable(cf.cargar(base))) == cf._limpio(antes)
        leer = lambda n: json.load(open(os.path.join(base, "ajustes", "ejecutores", n + ".json"), encoding="utf-8"))  # noqa: E731
        assert leer("gemini-api")["tope_dia"] == 600000 and leer("neon")["respaldo"] == ["deep-seek"]
        assert leer("claude")["activo"] is False and "ejecutores" not in json.load(open(os.path.join(base, "config.json")))
        assert correr(base, "supervisor.py", "ordenar-config")[0] != 0  # ya está
        # Dos del mismo proveedor, cada uno con sus permisos y límites.
        cod, out = correr(base, "supervisor.py", "api-agregar", "gemini", "--modelo", "chico", "--nombre", "Chico", "--tope-dia", "5")
        assert cod == 0 and "los mínimos" in out, out
        cod, out = correr(base, "supervisor.py", "ejecutor-agregar", "Copia", "--cli", "opencode", "--copiar-permisos-de", "gemini-api")
        assert cod == 0 and leer("copia")["permitidos"] == ["git log*"], out
        d = leer("chico")
        d.update(max_min_comando=3, permitidos=["pytest*"])
        cf.escribir(cf.ruta_ejecutor(base, "chico"), d)
        cfg = cf.cargar(base)
        assert not cfg["_errores"], cfg["_errores"]
        assert cf.conf_de(cfg, "api-gemini", "Chico")["permitidos"] == ["pytest*"]
        assert cf.conf_de(cfg, "api-gemini", "Gemini API")["permitidos"] == ["git log*"]
        assert cfg["limites"]["tokens_por_dia_ejecutor"] == {"Gemini API": 600000, "Chico": 5}
        from harness.comun import tiempos
        from harness.nucleo.tareas import resolver_ejecutor
        assert tiempos.tiempo(cfg, "limites.max_min_comando", "Chico") == 3
        assert tiempos.tiempo(cfg, "limites.max_min_comando", "Neon") == 10
        assert resolver_ejecutor(cfg, "deep-seek") == "Deep Seek"
        # Quitar lo aparta (y deja de ser respaldo); agregarlo otra vez lo devuelve con lo suyo.
        assert correr(base, "supervisor.py", "ejecutor-quitar", "Deep Seek")[0] == 0
        assert leer("neon")["respaldo"] == [] and leer("deep-seek")["activo"] is False
        cod, out = correr(base, "supervisor.py", "ejecutor-agregar", "Deep Seek", "--cli", "opencode")
        assert cod == 0 and "vuelve a estar activo" in out and leer("deep-seek")["permitidos"] == ["git diff*"], out
        assert correr(base, "supervisor.py", "ejecutor-agregar", "Chico", "--cli", "opencode")[0] != 0  # sin duplicados
        cod, out = correr(base, "supervisor.py", "config", "chico")
        assert "ajustes/ejecutores/chico.json" in out and '"max_min_comando": 3' in out, out
        cod, out = correr(base, "supervisor.py", "config")
        assert "# limites  ←  ajustes/limites.json" in out and "# proyecto  ←  config.json" in out, out
    finally:
        shutil.rmtree(base, ignore_errors=True)


def prueba_un_json_mal_escrito_se_dice_cual_y_no_se_arranca():
    """«revisar» valida cada archivo por separado, con renglón y columna. Con uno mal no se arranca (los topes valdrían lo de
    por omisión), y lo que ya corre sigue con lo último válido."""
    base = copia()
    try:
        sys.path.insert(0, RAIZ)
        from harness.comun import configuracion as cf
        from harness.nucleo import recarga
        config_larga(base)
        assert correr(base, "supervisor.py", "ordenar-config")[0] == 0
        assert cf.cargar(base)["limites"]["tokens_por_tarea"] == 9  # este proceso ya lo leyó bien una vez
        limites, neon = (os.path.join(base, "ajustes", x) for x in ("limites.json", "ejecutores/neon.json"))
        bueno = open(limites, encoding="utf-8").read()
        open(limites, "w").write('{\n  "tokens_por_tarea": 9\n  "max_min_comando": 10\n}\n')
        cfg = cf.cargar(base)
        assert cfg["limites"]["tokens_por_tarea"] == 9 and cfg["_errores"] == [
            ("ajustes/limites.json", 'renglón 3, columna 3: falta una coma o un cierre antes de aquí · cerca de: "max_min_comando": 10')]
        cod, out = correr(base, "flujo.py", "revisar")
        assert cod and "✖ ajustes/limites.json: renglón 3" in out and "✔ ajustes/ejecutores/neon.json se lee bien" in out, out
        for parte in (("supervisor.py", "correr"), ("app.py",)):
            cod, out = correr(base, *parte)
            assert cod == 5 and "ajustes/limites.json: renglón 3" in out and "topes" in out, (parte, cod, out)
        ok, texto = recarga.validar(base)
        assert not ok and "ajustes/limites.json" in texto, texto
        assert correr(base, "supervisor.py", "cli-agregar", "x", "--comando", "x {prompt}")[0] != 0  # no pisa lo mal escrito
        open(limites, "w", encoding="utf-8").write(bueno)

        def con(cambio):
            d = json.loads(original)
            cambio(d)
            open(neon, "w", encoding="utf-8").write(json.dumps(d))
            c = cf.cargar(base)
            return " | ".join(f"{a}: {t}" for a, t in c["_errores"] + c["_avisos"])
        original = open(neon, encoding="utf-8").read()
        assert "ya es de" in con(lambda d: d.update(nombre="Deep Seek"))
        assert "«mdelo»" in con(lambda d: d.update(mdelo="x")) and "lista de textos" in con(lambda d: d.update(permitidos="git*"))
        assert "«respaldo» nombra a «nadie»" in con(lambda d: d.update(respaldo=["nadie"]))
        assert "falta «cli»" in con(lambda d: d.pop("cli")) and "número entero" in con(lambda d: d.update(tope_dia="mil"))
        open(neon, "w", encoding="utf-8").write('{"cli": "gemini", "cli": "claude"}')
        assert "escrita dos veces" in str(cf.cargar(base)["_errores"])
        open(neon, "w", encoding="utf-8").write(original)
        shutil.copy(neon, os.path.join(base, "ajustes", "ejecutores", "Neon 2.json"))
        assert "minúsculas, números y guiones (neon-2.json)" in str(cf.cargar(base)["_errores"])
        os.remove(os.path.join(base, "ajustes", "ejecutores", "Neon 2.json"))
        config(base, lambda c: c.update(limites={"tokens_por_tarea": 1}))
        cod, out = correr(base, "flujo.py", "revisar")
        assert "«limites» también está en config.json" in out and cf.cargar(base)["limites"]["tokens_por_tarea"] == 9, out
    finally:
        shutil.rmtree(base, ignore_errors=True)


def prueba_turno_con_la_configuracion_repartida():
    """De punta a punta con archivos repartidos: cada ejecutor corre con sus propios permisos y su límite por comando."""
    base = copia()
    pide = op(None, ("comando", {"command": f"{sys.executable} -c 1"}), ("escribir", {"file_path": "falso/x.md", "contenido": "a"}))
    s = ServidorFalso(lambda c: op("listo") if any(m["role"] == "tool" for m in c["messages"]) else pide)
    try:
        repo = proyecto_con_limites(base, ["Falso A"], {}, [])
        assert correr(base, "supervisor.py", "api-agregar", "lmstudio", "--modelo", "m", "--nombre", "Uno", "--url", s.url)[0] == 0
        assert correr(base, "supervisor.py", "ordenar-config")[0] == 0
        cod, out = correr(base, "supervisor.py", "api-agregar", "lmstudio", "--modelo", "m", "--nombre", "Dos")
        assert cod == 0, out
        ruta = os.path.join(base, "ajustes", "ejecutores", "dos.json")
        d = json.load(open(ruta, encoding="utf-8"))
        assert d["url"] == s.url and "check.py" in str(d["permitidos"]), d
        json.dump({**d, "permitidos": [f"{sys.executable}*"]}, open(ruta, "w", encoding="utf-8"))
        for i, quien in enumerate(("uno", "Dos")):
            open(os.path.join(base, "entrada", f"{i}.md"), "w", encoding="utf-8").write(
                f"# {quien}\n- Ejecutor: {quien}\n- Archivos: falso/{i}.md\n```text\nhaz\n```\n")
        cod, out = correr(base, "supervisor.py", "correr", timeout=120)
        it = {x["ejecutor"]: x for x in leer_base(base, "SELECT * FROM intentos")}
        assert it["Uno"]["negados"] and not it["Dos"]["negados"] and it["Dos"]["estado"] == "SUCCESS", (it, out[-1500:])
        assert os.path.isdir(os.path.join(base, "wt", "dos")), os.listdir(os.path.join(base, "wt"))
    finally:
        s.cerrar()
        subprocess.run(["git", "-C", os.path.join(base, "repo"), "worktree", "prune"], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)


def prueba_alta_por_api_desde_la_interfaz():
    """Tecla k: proveedor y clave, modelo de la lista del servidor y el ejecutor queda en config.json, sin la clave."""
    base = copia()
    s = ServidorFalso(op("x"), modelos=("grande", "chico"), clave=CLAVE_FALSA)
    try:
        open(os.path.join(base, "pilot.py"), "w", encoding="utf-8").write(r"""
import asyncio, json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness.interfaz.app import FlujoApp
url, clave = sys.argv[1:3]
async def main():
    app = FlujoApp(banner_animado=False, vigilar_codigo=False)
    async with app.run_test(size=(140, 44)) as pilot:
        await pilot.pause(0.5)
        async def abrir(k):
            await pilot.press("k"); await pilot.pause(0.3)
            assert type(app.screen).__name__ == "NuevaApi"
            app.screen.query_one("#clave").value = k
            app.screen.query_one("#url").value = url
            ops = app.screen.query_one("#opciones"); ops.focus()
            ops.highlighted = ops.get_option_index("lmstudio")
            await pilot.press("enter")
            for _ in range(60):
                await pilot.pause(0.1)
                if type(app.screen).__name__ == "ModeloApi": return True
            return False
        assert not await abrir("equivocada")
        assert not os.path.exists(os.environ["FLUJO_CLAVES"])
        assert await abrir(clave)
        app.screen.query_one("#modelo").value = "chi"; await pilot.pause(0.3)
        assert app.screen.query_one("#opciones").option_count == 1
        app.screen.query_one("#tope").value = "600000"
        app.screen.query_one("#modelo").focus()
        await pilot.press("tab", "enter"); await pilot.pause(0.5)
        app.sup.parar(esperar=True)
    c = json.load(open("config.json", encoding="utf-8"))
    assert c["supervisor"]["ejecutores"][-1] == {"nombre": "LM Studio API", "cli": "api-lmstudio", "modelo": "chico", "proveedor": "api-lmstudio"}, c["supervisor"]
    assert clave not in json.dumps(c) and c["limites"]["tokens_por_dia_ejecutor"] == {"LM Studio API": 600000}, c["limites"]
    print("api ok")
asyncio.run(main())
""")
        ENV["FLUJO_CLAVES"] = os.path.join(base, "claves.json")
        cod, out = correr(base, "pilot.py", s.url, CLAVE_FALSA, timeout=120)
        assert cod == 0 and "api ok" in out, out[-2500:]
    finally:
        s.cerrar()
        ENV.pop("FLUJO_CLAVES", None)
        shutil.rmtree(base, ignore_errors=True)


def main():
    sys.path.insert(0, RAIZ)
    from harness.comun import ui
    ui.load_config()  # en una copia portátil recién extraída, crea su config.json
    if not os.path.exists(os.path.join(DATOS, "config.json")):
        sys.exit(f"Sin config.json en {DATOS}: corre las pruebas con el flujo.cmd de un proyecto.")
    args, parte, partes = sys.argv[1:], 1, 1
    if "--parte" in args:  # «--parte 2/3»: una de cada tres; no comparten nada, así que pueden correr a la vez
        i = args.index("--parte")
        parte, partes = map(int, args[i + 1].split("/"))
        del args[i:i + 2]
    filtro = args[0] if args else ""
    pruebas = [(n, f) for n, f in globals().items() if n.startswith("prueba_") and filtro in n][parte - 1::partes]
    fallos = 0
    t0 = time.time()
    for nombre, f in pruebas:
        ini = time.time()
        try:
            nota = f()
            print(f"\x1b[32m✔\x1b[0m {nombre[7:].replace('_', ' ')}  \x1b[2m{time.time() - ini:.0f} s"
                  f"{' · ' + nota if nota else ''}\x1b[0m", flush=True)
        except Exception:
            fallos += 1
            print(f"\x1b[31m✖ {nombre[7:].replace('_', ' ')}\x1b[0m", flush=True)
            print("  " + traceback.format_exc().strip().replace("\n", "\n  ")[-1500:], flush=True)
    print(f"{len(pruebas) - fallos}/{len(pruebas)} pruebas en verde · {time.time() - t0:.0f} s")
    sys.exit(1 if fallos else 0)


if __name__ == "__main__":
    if os.name == "nt":
        os.system("")
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    main()
