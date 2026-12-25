"""Mantenimiento del harness: diagnóstico, datos de otro proyecto, uso de tokens y el horario nocturno.

Lo que el supervisor no hace por sí mismo y sigue haciendo falta (rescatado del tablero anterior):
  flujo.cmd revisar                       diagnóstico: configuración, CLI, verificación, restos de turnos, horario
  flujo.cmd nuevo-proyecto <carpeta> --nombre "Proyecto X" --repo <carpeta del repo>
  flujo.cmd uso [--dias 7]                tokens por día, ejecutor y tarea (uso-*.csv que escribe cada turno)
  flujo.cmd pausa ["motivo"] | reanudar | extension | fin-extension      horario (solo en el principal)

El horario es el del usuario del principal: un satélite no lo aplica (ui.horario_aplica).
"""
import argparse
import csv
import datetime
import glob
import json
import os
import re
import shutil
import sys
import time

from harness.comun import configuracion, tiempos, ui

VIVO_VIEJO = 60  # segundos sin actualizarse para dar por muerto un progreso en vivo


def nuevo_proyecto(carpeta, nombre, repo, subtitulo):
    """Crea la carpeta de datos de otro proyecto. Copia de la configuración actual lo que no depende del proyecto
    (ejecutores, horario, paleta) y deja la sección «verificacion» como plantilla marcada para revisar."""
    carpeta, repo = os.path.abspath(carpeta), os.path.abspath(repo)
    if os.path.exists(os.path.join(carpeta, "config.json")):
        print(f"Ya existe {os.path.join(carpeta, 'config.json')}: no se toca.")
        return 1
    if not os.path.isdir(repo):
        print(f"Aviso: el repo {repo} no existe todavía.")
    hay_actual = os.path.exists(os.path.join(ui.DATOS, "config.json"))
    actual = ui.load_config() if hay_actual else {}
    cfg = {"proyecto": nombre, "subtitulo": subtitulo, "repo": repo,
           "cli_por_omision": actual.get("cli_por_omision") or ui.PLANTILLA["cli_por_omision"],
           "ejecutores": actual.get("ejecutores") or ui.PLANTILLA["ejecutores"]}
    # La verificación no se copia: depende del lenguaje y las herramientas de cada proyecto.
    cfg["verificacion"] = dict(ui.PLANTILLA["verificacion"], _nota=ui.NOTA_VERIFICACION)
    cfg["horario"] = actual.get("horario") or ui.PLANTILLA["horario"]
    if actual.get("paleta"):
        cfg["paleta"] = actual["paleta"]
    for sub in ("", "estado", "logs"):
        os.makedirs(os.path.join(carpeta, sub), exist_ok=True)
    with open(os.path.join(carpeta, "config.json"), "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    lanzador = ui.escribir_lanzador(carpeta)
    print(f"Datos de «{nombre}» creados en {carpeta}")
    print("Siguientes pasos:")
    print(f"  & '{lanzador}' revisar   # ajustar config.json hasta que diga «Todo listo»")
    print(f"  & '{lanzador}'           # interfaz de ese proyecto")
    print("El lanzador fija FLUJO_DATOS solo para su comando: no afecta a otras pestañas ni a otros proyectos.")
    return 0


def _modelos_configurados(cfg):
    """(clave de la CLI, su entrada, modelo) de cada modelo que el proyecto pide: el de cada CLI y el de cada
    ejecutor del supervisor."""
    clis = cfg.get("ejecutores") or {}
    vistos = []
    for clave, conf in clis.items():
        if conf.get("modelo"):
            vistos.append((clave, conf, conf["modelo"]))
    for e in (cfg.get("supervisor") or {}).get("ejecutores") or []:
        if e.get("modelo") and e.get("cli") in clis:
            vistos.append((e["cli"], clis[e["cli"]], e["modelo"]))
    return list({(c, m): (c, conf, m) for c, conf, m in vistos}.values())


def comprobar_modelo(cfg, clave, conf, modelo):
    """Aviso (no error) si la CLI lista sus modelos y el configurado no está: el modelo es cosa de cada proyecto y la
    lista de la CLI puede no traerlos todos, así que el harness no lo cambia ni lo da por malo. "" si está o si no se
    puede comprobar (la CLI no lista modelos, no está instalada o no respondió)."""
    from harness.ejecutores import ejecutor
    ad = ejecutor.adaptador(clave, cfg)
    if ad is None or not ad.listar_modelos:
        return ""
    exe = conf.get("exe", clave)
    if not (os.path.exists(exe) or shutil.which(exe)):
        return ""
    try:
        import subprocess
        r = subprocess.run([shutil.which(exe) or exe, *ad.listar_modelos], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=30, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return ""
    lista = (r.stdout or "") + (r.stderr or "")
    if r.returncode != 0 or not lista.strip():
        return ""
    nombre = modelo.split("#", 1)[0].strip()
    if nombre and nombre.lower() not in lista.lower():
        return (f"el modelo «{modelo}» de {clave} no aparece en «{exe} {' '.join(ad.listar_modelos)}»: si la CLI ya no "
                "lo tiene, los intentos fallarán al arrancar (cámbialo en config.json)")
    return ""


def revisar():
    """Diagnóstico rápido. Código 0 si no hay problemas (los avisos no cuentan), 1 si hay alguno."""
    R = ui.RESET
    problemas, avisos = 0, 0

    def linea(nivel, texto):
        nonlocal problemas, avisos
        sym, col = {"ok": ("✔", "ok"), "aviso": ("!", "aviso"), "mal": ("✖", "error")}[nivel]
        problemas += nivel == "mal"
        avisos += nivel == "aviso"
        print(f"  {ui.c(col)}{sym}{R} {texto}")

    print(f"{ui.c('marca')}▌{R} {ui.BOLD}Revisión del harness{R}  {ui.c('tenue')}{datetime.datetime.now():%H:%M}{R}")
    print(f"  {ui.c('tenue')}código {ui.HERE}{R}")
    print(f"  {ui.c('tenue')}datos  {ui.DATOS}{' (FLUJO_DATOS)' if os.environ.get('FLUJO_DATOS') else ''}{R}")
    if not os.path.isdir(ui.DATOS):
        linea("mal", f"la carpeta de datos no existe: {ui.DATOS}")
    cfg = ui.load_config()
    if not os.path.exists(os.path.join(ui.DATOS, "config.json")):
        linea("mal", "falta config.json")
    for ruta in configuracion.archivos(ui.DATOS):  # cada archivo por separado
        rel = os.path.relpath(ruta, ui.DATOS).replace("\\", "/")
        suyos = [t for a, t in cfg.get("_errores") or [] if a == rel]
        for t in suyos:
            linea("mal", f"{rel}: {t}")
        for a, t in cfg.get("_avisos") or []:
            if a == rel:
                linea("mal" if "también está" in t or "ya no rige" in t else "aviso", f"{rel}: {t}")
        if not suyos and os.path.exists(ruta):
            linea("ok", f"{rel} se lee bien")
    largo = os.path.join(ui.DATOS, "config.json")
    if not configuracion.repartida(ui.DATOS) and os.path.exists(largo):
        with open(largo, encoding="utf-8", errors="replace") as f:
            n = len(f.readlines())
        if n > 150:
            linea("ok", f"config.json tiene {n} renglones: «flujo.cmd ordenar-config» lo reparte en archivos cortos (opcional)")
    if (cfg.get("rol") or "").lower() == "satelite":
        linea("ok", f"rol: satélite «{(cfg.get('satelite') or {}).get('nombre', '?')}» (sin horario nocturno)")

    repo = cfg.get("repo", "")
    linea("ok" if repo and os.path.isdir(repo) else "mal", f"repo: {repo or '(sin definir)'}")

    for clave, conf in (cfg.get("ejecutores") or {}).items():
        if conf.get("api"):
            continue  # no usa una CLI: se revisa abajo
        exe = conf.get("exe", clave)
        ruta = exe if os.path.exists(exe) else shutil.which(exe)
        linea("ok" if ruta else "mal", f"ejecutor {clave}: {exe}{'' if ruta else ' (no se encuentra)'} · modelo {conf.get('modelo', '?')}")
        if clave == "claude" and not conf.get("permitidos"):
            linea("aviso", "ejecutor claude sin «permitidos»: en modo automático se negará todo comando que pida aprobación")
    from harness.api import alta
    for nivel, texto in alta.revisar(cfg):
        linea(nivel, texto)
    for clave, conf, modelo in _modelos_configurados(cfg):
        estado = comprobar_modelo(cfg, clave, conf, modelo)
        if estado:
            linea("aviso", estado)
    if cfg.get("cli_por_omision") not in (cfg.get("ejecutores") or {}):
        linea("mal", f"cli_por_omision «{cfg.get('cli_por_omision')}» no está en ejecutores")

    ver = ui.verificacion(cfg)
    if ver.get("_nota"):
        linea("aviso", f"verificacion: {ver['_nota']}")
    if not ver:
        linea("aviso", "sin sección «verificacion»: no se podrá verificar")
    else:
        for d in ver.get("path_extra", []):
            linea("ok" if os.path.isdir(os.path.expandvars(d)) else "mal", f"toolchain: {d}")
        candado = ver.get("candado", "")
        if candado and os.path.exists(candado):
            from harness.verificacion import fila, verificar
            edad = (time.time() - os.path.getmtime(candado)) / 60
            linea("aviso", f"candado ocupado desde hace {edad:.0f} min: {candado}" + (
                " (sin dueño: la próxima verificación lo retira)" if fila.huerfano(candado, verificar.procesos) else ""))
        elif candado:
            linea("ok" if os.path.isdir(os.path.dirname(candado)) else "mal", f"candado libre: {candado}")
        else:
            linea("aviso", "sin candado: las baterías no esperan turno (bien solo si nada más corre pruebas)")
        linea("ok", f"compilar: {' '.join(ver['compilar'])}" if ver.get("compilar")
              else "sin paso de compilación (bien si el lenguaje no lo necesita)")
        if ver.get("pruebas"):
            linea("ok", f"pruebas automáticas: {' '.join(ver['pruebas'])}")
            from harness.verificacion import verificar
            lentas = verificar.cerca_del_limite(ver)
            if lentas:
                linea("aviso", lentas)
        else:
            linea("mal", "sin pruebas automáticas (verificacion.pruebas): ninguna tarea se acepta sin ellas; si el "
                         "proyecto aún no tiene, la primera tarea las crea")
        linea("ok", f"pruebas de interfaz: {' '.join(ver['interfaz'])}" if ver.get("interfaz")
              else "sin pruebas de interfaz (bien si el proyecto no tiene interfaz)")
        for d in ver.get("variantes", []):
            linea("ok" if os.path.isdir(os.path.join(repo, d)) else "aviso", f"variante {d}"
                  + ("" if os.path.isdir(os.path.join(repo, d)) else " (la carpeta no existe todavía)"))

    from harness.hooks import orquestador
    carpeta_orq = (cfg.get("orquestador") or {}).get("carpeta", "")
    if carpeta_orq and orquestador.instalado(carpeta_orq):
        linea("ok", f"orquestador autónomo: hook en {carpeta_orq}")
    else:
        linea("aviso", "la sesión del orquestador no tiene el hook que la mantiene autónoma (sin él puede detenerse a "
                       "preguntar): «flujo.cmd orquestador --instalar --carpeta <carpeta de su sesión>»")
    from harness.nucleo import tanda
    for clave, valor in tanda.malos(cfg):
        linea("mal", f"{clave}: {json.dumps(valor, ensure_ascii=False)} no sirve; rige el de por omisión")
    linea("ok", f"se llama al orquestador: {tanda.describir(cfg)}")
    sup = cfg.get("supervisor") or {}
    usa_mecanico = cfg.get("recetas") or any((e.get("cli") or "") == "mecanico" for e in sup.get("ejecutores") or [])
    if usa_mecanico and not (cfg.get("mecanico") or {}).get("permitidos"):
        linea("aviso", "el mecánico corre comandos con tus permisos y solo una lista mínima de prohibidos: define "
                       "«mecanico.permitidos» para negar todo lo que no esté en ella")
    from harness.mecanico import mec
    libro = mec.leer(ui.DATOS, cfg.get("recetas"))
    for r, n, t in libro.errores:
        linea("mal", f"ajustes/mec.txt, renglón {r}{f' (mec {n})' if n else ''}: {t}")
    propios = [n for n, m in libro.mecs.items() if m.renglon]
    if propios:
        from harness.nucleo import ajustes
        quienes = {e["nombre"]: mec.lista_de(configuracion.conf_de(cfg, e["cli"], e["nombre"])) for e in ajustes.ejecutores(cfg)}
        linea("ok", f"mec: {', '.join(sorted(propios))} · los pueden usar: "
              + (" · ".join(f"{q} ({'todos' if x is True else ', '.join(sorted(x))})" for q, x in quienes.items() if x)
                 or "solo el orquestador y el mecánico (tecla c, «Órdenes mec»)"))
        for q, x in quienes.items():
            sobran = sorted(x - set(libro.mecs)) if x is not True else []
            if sobran:
                linea("aviso", f"{q}: no existe «mec {sobran[0]}»")
    from harness.nucleo.comandos import nombres_ejecutores, nombres_sin_ejecutor
    for donde, n in nombres_sin_ejecutor(cfg):
        linea("mal", f"{donde}: «{n}» no es ningún ejecutor y no se aplica (hay: "
                     f"{', '.join(x for x, _ in nombres_ejecutores(cfg))})")
    if os.path.exists(os.path.join(ui.DATOS, "flujo.db")):
        from harness.nucleo import db as dbmod
        base = dbmod.abrir(ui.DATOS)
        for c in base.ciclos():
            linea("mal", f"{' y '.join(c)} se esperan entre sí: ninguna puede arrancar («flujo.cmd dependencias»)")
        from harness.nucleo import publicar
        for t in publicar.perdidas(cfg, repo, [m["clave"].split(":", 1)[1] for m in base.metas("publicada:")]) if repo else []:
            linea("mal", f"{t} figura como publicada, pero su trabajo no está en la rama remota: «flujo.cmd publicar {t}»")
        base.cerrar()
    for clave, valor in tiempos.malos(cfg):
        linea("mal", f"{clave}: {json.dumps(valor, ensure_ascii=False)} no es un tiempo válido; rige el de por omisión")
    linea("ok", "tiempos límite (se cambian en config.json, sin cerrar nada):")
    for renglon in tiempos.lista(cfg):
        print(f"      {ui.c('tenue')}{renglon}{R}")
    est = os.path.join(ui.DATOS, "estado")
    for path in glob.glob(os.path.join(est, "*.vivo.json")):
        viejo = time.time() - os.path.getmtime(path) > VIVO_VIEJO
        linea("aviso" if viejo else "ok", f"{os.path.basename(path)}: "
              + ("resto de un turno que ya no corre (se puede borrar)" if viejo else "turno en curso"))
    for path in glob.glob(os.path.join(est, "*.detener")) + glob.glob(os.path.join(est, "*.ajustes.json")):
        vivo = re.sub(r"\.(detener|ajustes\.json)$", ".vivo.json", path)
        if os.path.exists(vivo) and time.time() - os.path.getmtime(vivo) <= VIVO_VIEJO:
            continue  # es del turno que está corriendo
        linea("aviso", f"{os.path.basename(path)}: resto de un turno anterior (se puede borrar)")

    if os.path.exists(ui.PAUSA):
        linea("aviso", f"flujo en pausa: {ui.motivo_pausa()} · se quita con «flujo.cmd reanudar»")
    else:
        linea("ok", "sin pausa")
    if ui.horario_aplica(cfg):
        if ui.extension_activa():
            linea("aviso", "tiempo extra activo (el corte nocturno no aplica) · se quita con «flujo.cmd fin-extension»")
        h = cfg.get("horario") or {}
        linea("ok" if h.get("cierre_desde") and h.get("todo_detenido") else "aviso",
              f"horario: nada nuevo desde {h.get('cierre_desde', '?')}, todo detenido a {h.get('todo_detenido', '?')}")

    ok = problemas == 0
    print(f"{ui.c('ok' if ok else 'error')}▌{R} {'Todo listo' if ok else f'{problemas} problema(s)'}"
          f"{f' · {avisos} aviso(s)' if avisos else ''}")
    return 0 if ok else 1


def reporte_uso(dias):
    """Tokens por día y ejecutor, con el detalle por tarea, de los últimos `dias` días (uso-*.csv)."""
    desde = (datetime.date.today() - datetime.timedelta(days=dias - 1)).isoformat()
    filas = []
    for path in sorted(glob.glob(os.path.join(ui.DATOS, "uso-*.csv"))):
        cli = os.path.basename(path)[4:-4].capitalize()
        with open(path, encoding="utf-8", newline="") as f:
            for row in csv.DictReader(f):
                if row.get("fin", "")[:10] >= desde:
                    filas.append((row["fin"][:10], cli, row))
    if not filas:
        print(f"Sin turnos registrados en los últimos {dias} días.")
        return
    R = ui.RESET
    total = 0
    for dia in sorted({x[0] for x in filas}):
        print(f"{ui.c('marca_clara')}{dia}{R}")
        for cli in sorted({x[1] for x in filas if x[0] == dia}):
            rows = [r for d, c, r in filas if d == dia and c == cli]
            tok = sum(int(r.get("total_tokens") or 0) for r in rows)
            seg = sum(float(r.get("duracion_s") or 0) for r in rows)
            total += tok
            print(f"  {ui.BOLD}{cli:<12}{R} {tok:>12,} tokens  {len(rows)} turno{'s' if len(rows) != 1 else ''}  "
                  f"{int(seg // 60)} min")
            for bloque in dict.fromkeys(r.get("bloque", "") for r in rows):
                rb = [r for r in rows if r.get("bloque", "") == bloque]
                ult = rb[-1]
                print(f"    {ui.c('tenue')}{ult.get('fin', '')[11:16]}  {bloque or '(sin tarea)':<12} "
                      f"{sum(int(r.get('total_tokens') or 0) for r in rb):>10,}  {len(rb)} turno{'s' if len(rb) != 1 else ''}"
                      f" · {ult.get('modelo', '')} · {ult.get('esfuerzo', '')} · {ult.get('estado', '')}{R}")
    print(f"{ui.c('ia')}Total {total:,} tokens en {len(filas)} turnos (últimos {dias} días){R}")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "tablero":  # nombre anterior: «flujo.cmd tablero revisar» sigue funcionando
        argv = argv[1:]
    ap = argparse.ArgumentParser(prog="flujo.cmd", description="Mantenimiento del harness.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("revisar")
    n = sub.add_parser("nuevo-proyecto")
    n.add_argument("carpeta", help="carpeta de datos del proyecto nuevo (se crea)")
    n.add_argument("--nombre", required=True)
    n.add_argument("--repo", required=True, help="carpeta del repo del proyecto")
    n.add_argument("--subtitulo", default="")
    sub.add_parser("uso").add_argument("--dias", type=int, default=7)
    sub.add_parser("pausa").add_argument("motivo", nargs="?", default="pausa pedida por el usuario")
    sub.add_parser("reanudar")
    sub.add_parser("extension")
    sub.add_parser("fin-extension")
    a = ap.parse_args(argv)

    if a.cmd == "nuevo-proyecto":  # (aquí es normal no tener datos todavía)
        return nuevo_proyecto(a.carpeta, a.nombre, a.repo, a.subtitulo)
    cfg = ui.load_config()  # copia portátil recién extraída: crea su config.json antes de cualquier comando
    if a.cmd == "revisar":
        return revisar()
    if a.cmd == "uso":
        reporte_uso(a.dias)
        return 0
    if a.cmd == "pausa":
        ui.pausar(a.motivo)
        print(f"Pausa creada: {ui.motivo_pausa()}")
        return 0
    if a.cmd == "reanudar":
        quitadas = []
        try:
            os.remove(ui.PAUSA)
            quitadas.append("la del horario")
        except OSError:
            pass
        if os.path.exists(os.path.join(ui.DATOS, "flujo.db")):  # la del supervisor (tecla p, o intentos sin avance)
            from harness.nucleo import db as dbmod
            base = dbmod.abrir(ui.DATOS)
            try:
                if base.meta("pausa") == "1":
                    quitadas.append(f"la del supervisor ({base.meta('pausa_motivo') or 'sin motivo'})")
                    base.poner_meta("pausa", "0")
                    base.poner_meta("racha_sin_avance", 0)
                    base.evento("pausa", "Reanudado con «flujo.cmd reanudar»")
            finally:
                base.cerrar()
        print(f"Pausa quitada ({' y '.join(quitadas)}): el flujo sigue." if quitadas else "No había pausa.")
        return 0
    if not ui.horario_aplica(cfg):
        print("Este harness es un satélite: el horario nocturno no aplica aquí.")
        return 0
    if a.cmd == "extension":
        os.makedirs(os.path.dirname(ui.EXTENSION), exist_ok=True)
        with open(ui.EXTENSION, "w", encoding="utf-8") as f:
            f.write(f"{datetime.datetime.now():%Y-%m-%d %H:%M} el usuario dio más tiempo\n")
        print(f"Tiempo extra activo: el corte de las {(cfg.get('horario') or {}).get('cierre_desde', '02:45')} "
              "no aplica hasta fin-extension (o 24 h).")
        return 0
    try:  # fin-extension
        os.remove(ui.EXTENSION)
        print("Tiempo extra terminado.")
    except OSError:
        print("No había tiempo extra.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
