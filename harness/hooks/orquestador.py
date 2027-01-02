"""La autonomía del orquestador: que lo llamen solo cuando hay algo suyo, y entonces lo haga sin preguntar.

Lo suyo es una auditoría por revisar o una tarea que terminó bloqueada. Nada más: con la cola vacía o mientras el
supervisor trabaja, no se le llama (2026-12-14: antes se le llamaba en cada turno). En la 1.4.2 lo hacían no_parar.py
y avisar_fin.py; esto es lo mismo, mirando la base del supervisor:

  flujo.cmd hook-orquestador          hook Stop: si al terminar su turno queda algo suyo, no lo deja terminar y le dice
                                      qué hacer, sin preguntar al usuario. Si no, lo deja ir.
  flujo.cmd hook-orquestador --despertar
                                      hook PostToolUse en segundo plano (asyncRewake, sin gastar tokens): si hay trabajo
                                      en curso, espera; cuando se completa la tanda (tanda.py: por omisión, cada tarea
                                      que queda por revisar o bloqueada), despierta a la sesión con el aviso. Uno a la
                                      vez; sin nada que esperar, termina enseguida.
  flujo.cmd esperar [--max-min 360]   lo mismo a mano (en segundo plano), para una sesión sin los hooks.
  flujo.cmd orquestador --instalar --carpeta <dir>
                                      deja los dos hooks en <dir>/.claude/settings.local.json (sin tocar lo demás) y lo
                                      saca de git (.git/info/exclude, solo local).

Nunca lo retiene: con pausa, en el horario de cierre (solo en el principal) o en la segunda vuelta del hook
(stop_hook_active: lo que falta es del usuario y ya lo dijo).
"""
import argparse
import json
import os
import sys
import time

from harness.comun import configuracion, rutas, ui
from harness.nucleo import db as dbmod
from harness.nucleo import relevo, tanda, turno_unico

LATIDO_VIEJO = 30      # segundos sin latido del supervisor: no está corriendo
SUPERVISOR_CAIDO = 120  # este silencio, si estaba vivo al empezar a esperar, es una caída (un reinicio tarda segundos)
ESPERA = "esperando.json"  # lo escribe «flujo.cmd esperar» mientras espera (pid y latido)


def _base():
    path = os.path.join(ui.DATOS, "flujo.db")
    return dbmod.abrir(ui.DATOS) if os.path.exists(path) else None


def alguien_espera():
    try:
        with open(os.path.join(ui.DATOS, "estado", ESPERA), encoding="utf-8") as f:
            d = json.load(f)
        return time.time() - float(d.get("latido", 0)) < LATIDO_VIEJO
    except (OSError, ValueError):
        return False


def para_el_orquestador(base, cfg, entregar=False, ignorar=()):
    """Lo que le toca al orquestador ahora, en renglones (vacío si nada, o si la tanda todavía se está juntando). Lo que ya
    se le avisó y sigue sin veredicto es suyo: se le recuerda. Con `entregar`, se lo lleva todo aunque no toque. Lo que
    sale de aquí queda como avisado: no cuenta para la tanda siguiente."""
    nuevas, avisadas = tanda.por_revisar(base)
    por = tanda.motivo(base, cfg, ignorar=ignorar)
    if not por and not entregar and not avisadas:
        return []
    revisar, bloq = avisadas + nuevas, tanda.bloqueadas(base)
    pub = tanda.sin_publicar(base) if tanda.leer(cfg)["entregas"] > 1 else []
    topes = tanda.cerca_del_tope(base, cfg, nuevas=True) if tanda.leer(cfg)["entregas"] > 1 else []
    tanda.marcar(base, nuevas, bloq, pub, topes)
    out = []
    if por and tanda.leer(cfg)["entregas"] > 1:
        out.append(f"Motivo: {por}")
    if revisar:
        out.append(f"{len(revisar)} por revisar ({', '.join(t['id'] for t in revisar)}): «flujo.cmd entregas» te da sus "
                   "auditorías y sus diffs completos en un paso; léelos y da tu "
                   "veredicto con «flujo.cmd veredicto <tarea...> acepta|corrige|descarta \"motivo\"» (varias a la vez si "
                   "el motivo es el mismo)")
        for t in revisar:
            out += ["  " + x for x in tanda.resumen(base, cfg, t)]
    if bloq:
        out.append(f"{len(bloq)} bloqueada(s) ({', '.join(t['id'] for t in bloq)}): lee su auditoría y "
                   "decide. Si el error fue tuyo (prompt, dependencia, configuración), «flujo.cmd reintentar <tarea> "
                   "\"motivo\" [--prompt <archivo>] [--desde-cero]»; si no, reasigna o descarta. Solo si de verdad la "
                   "decisión es del usuario, déjalo en «Para ti»")
        out += [f"  {t['id']}  {t['titulo']}  ·  {tanda._corto(t.get('nota') or 'sin nota', tanda.MAX_TEXTO)}" for t in bloq]
    for t, _, tope in topes:
        out.append(f"{t['id']} está cerca de su tope de {f'{tope:,}'.replace(',', ' ')} tokens y al llegar se detiene. Si va por "
                   "mal camino, «flujo.cmd asignar» la pasa a otro con su avance; si va bien, no hagas nada")
    if pub:
        out.append(f"{len(pub)} aceptada(s) sin publicar: corrige la causa y «flujo.cmd publicar <tarea>»")
        out += [f"  {t['id']}  {t['titulo']}  ·  {tanda._corto(m, tanda.MAX_TEXTO)}" for t, m in pub]
    return out


def _config(anterior=None):
    """La de ahora mismo: un cambio de la tanda rige también para quien ya está esperando. A medio guardar, la anterior."""
    cfg = configuracion.cargar(ui.DATOS)
    return anterior if cfg["_errores"] and anterior is not None else cfg


def _hay_en_curso(base):
    return bool(base.tareas("pendiente", "corriendo", "verificando"))


def _latido(base):
    return float(base.meta("supervisor_latido") or 0)


def _supervisor_caido(base, cfg):
    """Se cerró con trabajo que podía seguir, y no por una pausa ni por el tope del día. Callado pero con su proceso vivo está
    ocupado: no es una caída."""
    if time.time() - _latido(base) < SUPERVISOR_CAIDO or base.meta("pausa") == "1":
        return False
    if float(base.meta("supervisor_cerrado") or 0) + 60 > _latido(base):
        return False  # lo cerró el usuario
    if turno_unico.abierto(ui.DATOS):
        return False
    tope = (cfg.get("limites") or {}).get("tokens_por_dia")
    if tope and sum(c["total"] or 0 for c in base.consumo()) >= tope:
        return False
    return bool(base.tareas("corriendo", "verificando")) or len(base.detenidas()) < len(base.tareas("pendiente"))


def hook_stop():
    """Hook Stop: imprime {"decision": "block", "reason": ...} si el orquestador no debe terminar todavía."""
    try:
        datos = json.load(sys.stdin)
    except (ValueError, OSError):
        datos = {}
    if datos.get("stop_hook_active"):
        return 0  # segunda vuelta: lo que queda es del usuario y ya lo dijo
    cfg = ui.load_config()
    if os.path.exists(ui.PAUSA) or (ui.en_cierre(cfg) and not ui.extension_activa()):
        return 0
    base = _base()
    if base is None:
        return 0
    try:
        if relevo.retirada(base, datos):
            return 0  # entregó el relevo: lo que haya es de la sesión nueva
        tareas = para_el_orquestador(base, cfg)
        if not tareas:
            return 0  # nada suyo, o la tanda no está completa: termina su turno (el despertador lo llamará cuando lo haya)
        razon = ("Hay trabajo tuyo y el flujo es autónomo: hazlo ahora, sin preguntar al usuario si quiere que lo "
                 "hagas (flujo-autonomo.md).\n" + "\n".join(tareas) + "\nSolo para lo de «Para ti» (instalar, "
                 "permisos, producto, subir sin publicación activa) se pregunta al usuario.")
    finally:
        base.cerrar()
    print(json.dumps({"decision": "block", "reason": razon}, ensure_ascii=False))
    return 0


def esperar(max_min):
    """Bloquea hasta que haya algo para el orquestador (o pausa) y lo resume; código 0. 2 si se venció el plazo."""
    path = os.path.join(ui.DATOS, "estado", ESPERA)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    inicio, cfg = time.time(), None
    try:
        while True:
            cfg = _config(cfg)
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"pid": os.getpid(), "latido": time.time(), "desde": inicio}, f)
            base = _base()
            if base is not None:
                try:
                    tareas = para_el_orquestador(base, cfg)
                finally:
                    base.cerrar()
                if tareas:
                    print("[flujo] Hay trabajo para el orquestador (hazlo sin preguntar; flujo-autonomo.md):")
                    for t in tareas:
                        print(f"  {t}")
                    return 0
            if os.path.exists(ui.PAUSA):
                print(f"[flujo] El flujo está en pausa: {ui.motivo_pausa()}")
                return 0
            if max_min and time.time() - inicio > max_min * 60:
                print(f"[flujo] Sin novedad tras {max_min:g} min; el supervisor sigue trabajando. Vuelve a esperar.")
                return 2
            time.sleep(5)
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def despertar(limite_s=6 * 3600 - 120):
    """Hook asíncrono (asyncRewake): con trabajo en curso o una tanda a medias, espera sin gastar tokens y, cuando la tanda
    se cumple (tanda.py), despierta a la sesión con el aviso (código 2). Sin nada que esperar, o si ya hay otro esperando,
    termina enseguida (código 0) y no la despierta. Claude Code lo corta a las 6 horas: un poco antes, entrega lo que haya."""
    try:
        hook = json.load(sys.stdin)
    except (ValueError, OSError):
        hook = {}
    base = _base()
    if base is None:
        return 0
    cfg = _config()
    try:
        if relevo.retirada(base, hook if isinstance(hook, dict) else {}) or alguien_espera():
            return 0
        # Lo que ya tocaba antes de empezar se lo da el hook de fin de turno: aquí cuenta solo lo que llegue después.
        ya_toca = bool(tanda.motivo(base, cfg))
        if not _hay_en_curso(base) and (ya_toca or not tanda.conocidas(base)):
            return 0
        ignorar = tanda.conocidas(base) if ya_toca else set()
        estaba_vivo, sin_latir = time.time() - _latido(base) < LATIDO_VIEJO, 0
    finally:
        base.cerrar()
    path = os.path.join(ui.DATOS, "estado", ESPERA)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    inicio = time.time()
    try:
        while time.time() - inicio < limite_s:
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"pid": os.getpid(), "latido": time.time(), "desde": inicio}, f)
            if os.path.exists(ui.PAUSA):
                return 0
            cfg = _config(cfg)
            o = tanda.leer(cfg)
            base = _base()
            try:
                if float(base.meta("relevo") or 0) > inicio:
                    return 0  # hubo relevo: la sesión nueva pone a su propio despertador
                vence = time.time() - inicio + 10 >= limite_s and bool(tanda.conocidas(base) - ignorar)
                sin_latir = sin_latir + 1 if _supervisor_caido(base, cfg) else 0  # una vez sola puede ser la PC que despertó
                caido = estaba_vivo and sin_latir >= 3 and o["entregas"] > 1 and o["urgentes"]
                estaba_vivo = estaba_vivo or time.time() - _latido(base) < LATIDO_VIEJO
                if vence or caido or tanda.motivo(base, cfg, ignorar=ignorar):
                    tareas = para_el_orquestador(base, cfg, entregar=True, ignorar=ignorar)
                    if caido:
                        tareas.insert(0, "URGENTE: el supervisor se cerró con trabajo en la cola. Si el usuario no lo "
                                         "cerró a propósito, ábrelo («flujo.cmd correr» en segundo plano)")
                    print("[flujo] Hay trabajo para ti. Hazlo sin preguntar al usuario (flujo-autonomo.md):\n"
                          + "\n".join(tareas), file=sys.stderr)
                    return 2
                if not _hay_en_curso(base) and not tanda.conocidas(base) - ignorar:
                    return 0  # terminó sin nada para el orquestador (p. ej. lo aceptó el mecánico)
            finally:
                base.cerrar()
            time.sleep(5)
        return 0
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def comando_hook(datos, *extra):
    return (f'python "{rutas.archivo("flujo.py").replace(os.sep, "/")}" hook-orquestador '
            f'--datos "{datos.replace(os.sep, "/")}"' + "".join(f" {x}" for x in extra))


def instalar(carpeta):
    """Deja los hooks del orquestador (Stop y el despertador PostToolUse asíncrono) en
    <carpeta>/.claude/settings.local.json sin tocar lo demás (reinstalar no duplica) y lo saca de git si <carpeta> es
    la raíz de un repo. Devuelve un texto."""
    carpeta = os.path.abspath(carpeta)
    path = os.path.join(carpeta, ".claude", "settings.local.json")
    ajustes = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            ajustes = json.load(f)
    hooks = ajustes.setdefault("hooks", {})
    for evento in ("Stop", "PostToolUse"):  # quita una instalación anterior antes de poner la de ahora
        grupos = hooks.setdefault(evento, [])
        for g in grupos:
            g["hooks"] = [h for h in g.get("hooks", []) if "hook-orquestador" not in h.get("command", "")]
        grupos[:] = [g for g in grupos if g.get("hooks")]
    hooks["Stop"].append({"hooks": [{"type": "command", "command": comando_hook(ui.DATOS), "timeout": 30}]})
    hooks["PostToolUse"].append({"matcher": "*", "hooks": [{"type": "command", "asyncRewake": True, "timeout": 21600,
                                                             "command": comando_hook(ui.DATOS, "--despertar")}]})
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(ajustes, f, ensure_ascii=False, indent=2)
    excluido = ""
    exclude = os.path.join(carpeta, ".git", "info", "exclude")
    if os.path.isdir(os.path.join(carpeta, ".git")):
        actual = open(exclude, encoding="utf-8").read() if os.path.exists(exclude) else ""
        if "/.claude/settings.local.json" not in actual.split():
            os.makedirs(os.path.dirname(exclude), exist_ok=True)
            with open(exclude, "a", encoding="utf-8") as f:
                f.write(("" if actual.endswith("\n") or not actual else "\n") + "/.claude/settings.local.json\n")
            excluido = " y quedó fuera de git (.git/info/exclude)"
    cfg = configuracion.secciones(ui.DATOS)
    if cfg["_errores"]:
        raise ValueError(ui.errores_de_config(cfg))
    cfg["orquestador"] = {**(cfg.get("orquestador") or {}), "carpeta": carpeta}  # conserva su tanda
    configuracion.guardar_secciones(ui.DATOS, cfg)
    return f"Hook del orquestador en {path}{excluido}. Rige desde el próximo turno de esa sesión."


def instalado(carpeta):
    try:
        with open(os.path.join(carpeta, ".claude", "settings.local.json"), encoding="utf-8") as f:
            ajustes = json.load(f)
    except (OSError, ValueError):
        return False
    hooks = ajustes.get("hooks") or {}
    tiene = lambda ev, marca: any(marca(h.get("command", "")) for g in hooks.get(ev, [])  # noqa: E731
                                  for h in g.get("hooks", []))
    return (tiene("Stop", lambda c: "hook-orquestador" in c and "--despertar" not in c)
            and tiene("PostToolUse", lambda c: "hook-orquestador" in c and "--despertar" in c))


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "hook-orquestador":
        return despertar() if "--despertar" in argv else hook_stop()
    ap = argparse.ArgumentParser(prog="flujo.cmd")
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("esperar", help="espera a que haya trabajo para el orquestador (en segundo plano)")
    e.add_argument("--max-min", type=float, default=360)
    o = sub.add_parser("orquestador", help="instala el hook que mantiene autónomo al orquestador")
    o.add_argument("--instalar", action="store_true", required=True)
    o.add_argument("--carpeta", required=True, help="carpeta donde corre la sesión del orquestador")
    a = ap.parse_args(argv)
    if a.cmd == "esperar":
        return esperar(a.max_min)
    print(instalar(a.carpeta))
    return 0


if __name__ == "__main__":
    sys.exit(main())
