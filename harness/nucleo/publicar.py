"""Publicar en el remoto (GitHub u otro) lo que ya pasó las pruebas, tiene su auditoría y el orquestador aceptó.

Solo si el proyecto lo activó («publicar» en config.json, desde la interfaz con la tecla g) y tiene ese remoto en git.
Nunca toca la carpeta de trabajo del usuario: integra en un worktree propio (<worktrees>/publicar):
  1. trae lo último del remoto (git fetch);
  2. parte de <remoto>/<rama> y une la rama de la tarea (merge --no-ff, con mensaje que nombra la tarea);
     Un conflicto trivial se resuelve solo: en los archivos de «union» (por omisión *.md y *.txt), si en cada choque los
     dos lados solo agregaron renglones en el mismo punto (dos secciones nuevas en DECISIONES.md), se quedan ambos.
     Cualquier otro conflicto no se toca;
  3. si la unión no es idéntica a lo que ya se probó en una tarea (el remoto trae otra integrada mientras tanto), corre otra
     vez las pruebas del proyecto: cada tarea pasó sola, pero la combinación no se había probado. Si fallan, no sube
     («verificar_integracion», activo por omisión);
  4. agrega los registros de la tarea (su prompt y su auditoría) en un commit aparte, si «incluir_registros»;
  5. sube (git push <remoto> HEAD:<rama>). Si el remoto avanzó mientras tanto, lo intenta una vez más.
Con «grupo» mayor que 1 (lo asigna el orquestador: «flujo.cmd grupo N»), une varias de la fila, cada una con su commit, y las
prueba juntas una sola vez. La que choca sale del grupo; si las pruebas fallan, lo parte por la mitad hasta dar con la
culpable. Las que cambian el guion de las pruebas, o algo de «aparte», van solas.
Un conflicto o un rechazo (credenciales, rama protegida) no se fuerza nunca: se aborta y la tarea pasa a «Para ti».
Las credenciales son las que el usuario ya tenga en git; el harness no las pide ni las guarda.

config.json -> "publicar": {"activo": false, "remoto": "origin", "rama": "main", "incluir_registros": true,
                             "verificar_integracion": true, "union": ["*.md", "*.txt"], "avanzar_local": false,
                             "grupo": 1, "aparte": []}

La rama local del usuario queda atrás al publicar. «flujo.cmd al-dia» la avanza (solo si puede sin unir: --ff-only, sin
tocar lo que tenga a medias); con «avanzar_local» en true, se hace solo después de cada publicación.
"""
import fnmatch
import glob
import json
import os
import shutil
import subprocess

from harness.comun import rutas, tiempos, ui

POR_OMISION = {"activo": False, "remoto": "origin", "rama": "main", "incluir_registros": True,
               "verificar_integracion": True, "union": ["*.md", "*.txt"], "avanzar_local": False, "limpiar_ramas": False,
               "grupo": 1, "aparte": []}


def unir_agregados(texto):
    """Resuelve un archivo con marcas de conflicto en formato diff3 si en cada choque la base está vacía (los dos lados
    solo agregaron renglones): deja lo de un lado y después lo del otro. None si algún choque cambia algo existente."""
    out, parte, actual = [], None, {"nuestro": [], "base": [], "suyo": []}
    for linea in texto.splitlines(keepends=True):
        if parte is None and linea.startswith("<<<<<<< "):
            parte, actual = "nuestro", {"nuestro": [], "base": [], "suyo": []}
        elif parte == "nuestro" and linea.startswith("||||||| "):
            parte = "base"
        elif parte in ("nuestro", "base") and linea.rstrip("\r\n") == "=======":
            parte = "suyo"
        elif parte == "suyo" and linea.startswith(">>>>>>> "):
            if any(x.strip() for x in actual["base"]):
                return None
            nuestro = actual["nuestro"]
            if nuestro and not nuestro[-1].endswith("\n"):
                nuestro[-1] += "\n"
            out += nuestro + actual["suyo"]
            parte = None
        elif parte:
            actual[parte].append(linea)
        else:
            out.append(linea)
    return None if parte else "".join(out)


def resolver_triviales(wt, patrones):
    """Intenta resolver los conflictos de una unión en curso con unir_agregados. Devuelve la lista de archivos
    resueltos, o None si algún conflicto no es trivial (entonces no toca nada)."""
    import fnmatch
    _, out = _git(wt, "diff", "--name-only", "--diff-filter=U")
    archivos = [x for x in out.splitlines() if x.strip()]
    if not archivos or not all(any(fnmatch.fnmatch(os.path.basename(f).lower(), p.lower()) or
                                   fnmatch.fnmatch(f.lower(), p.lower()) for p in patrones) for f in archivos):
        return None
    nuevos = {}
    for f in archivos:
        _git(wt, "checkout", "--conflict=diff3", "--", f)
        with open(os.path.join(wt, f), encoding="utf-8", errors="replace", newline="") as h:
            unido = unir_agregados(h.read())
        if unido is None:
            return None
        nuevos[f] = unido
    for f, texto in nuevos.items():
        with open(os.path.join(wt, f), "w", encoding="utf-8", newline="") as h:
            h.write(texto)
        _git(wt, "add", "--", f)
    return archivos


def config_publicar(cfg):
    p = dict(POR_OMISION)
    p["rama"] = (cfg.get("supervisor") or {}).get("rama_base") or cfg.get("rama_principal") or p["rama"]
    p.update(cfg.get("publicar") or {})
    return p


def base_del_cambio(cfg, repo):
    """Contra qué se compara el trabajo de una tarea: la misma rama de la que nace (Supervisor._preparar_worktree). Con publicación
    activa (o en un satélite), lo publicado: el `main` local puede llevar mil commits de atraso (SXGPC 050). Si no, la rama local."""
    p = config_publicar(cfg)
    local = (cfg.get("supervisor") or {}).get("rama_base") or cfg.get("rama_principal") or "main"
    remota = f"{p['remoto']}/{p['rama']}" if p["activo"] else ""
    if str(cfg.get("rol") or "").lower() == "satelite":
        remota = f"{(cfg.get('coordinacion') or {}).get('remoto') or 'origin'}/{local}"
    return remota if remota and _git(repo, "rev-parse", "-q", "--verify", f"refs/remotes/{remota}")[0] == 0 else local


def compartidos(cfg):
    """Los patrones que dos tareas pueden tocar a la vez porque la publicación los une sola («union»). Sin publicación
    activa, ninguno: nadie los uniría."""
    p = config_publicar(cfg)
    return tuple(p.get("union") or ()) if p["activo"] else ()


def _git(cwd, *args, timeout=None):
    timeout = timeout or tiempos.tiempo(ui.load_config(), "publicar.max_s_git")
    try:
        r = subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout)
    except (OSError, subprocess.SubprocessError) as e:
        return 1, str(e)
    return r.returncode, (r.stdout + r.stderr).strip()


def url_remoto(repo, remoto):
    """La dirección del remoto, o "" si el proyecto no lo tiene configurado."""
    cod, out = _git(repo, "remote", "get-url", remoto, timeout=20)
    return out.strip() if cod == 0 else ""


def poner_remoto(repo, remoto, url):
    """Agrega (o cambia) el remoto del proyecto. Lo usa la interfaz cuando el usuario escribe la dirección."""
    actual = url_remoto(repo, remoto)
    cod, out = _git(repo, "remote", "set-url" if actual else "add", remoto, url, timeout=20)
    if cod:
        raise ValueError(f"no se pudo configurar el remoto: {out[-200:]}")


def lista_para_publicar(cfg, repo):
    """(sí/no, motivo): activada y con remoto."""
    p = config_publicar(cfg)
    if not p["activo"]:
        return False, "publicación desactivada (tecla g en la interfaz)"
    if not url_remoto(repo, p["remoto"]):
        return False, f"el proyecto no tiene el remoto «{p['remoto']}» configurado"
    return True, ""


def identidad(repo):
    """Argumentos de git para firmar los commits de integración si el repo no tiene user.email."""
    cod, out = _git(repo, "config", "user.email", timeout=20)
    return () if cod == 0 and out.strip() else ("-c", "user.name=flujo", "-c", "user.email=flujo@localhost")


def carpeta_worktrees(cfg, repo):
    return os.path.abspath((cfg.get("supervisor") or {}).get("worktrees") or (repo.rstrip("\\/") + "-wt"))


def diferencia_local(cfg, repo):
    """(commits que le faltan a la rama local, commits locales sin subir), según lo último traído; None si no se sabe."""
    p = config_publicar(cfg)
    cod, out = _git(repo, "rev-list", "--left-right", "--count", f"{p['remoto']}/{p['rama']}...{p['rama']}", timeout=20)
    try:
        return tuple(int(x) for x in out.split()) if cod == 0 else None
    except ValueError:
        return None


def avanzar_local(cfg, repo):
    """Avanza la rama del usuario hasta lo publicado, en su carpeta, solo con --ff-only: git se niega si pisaría algo a
    medias. Los registros (Prompts/, Auditorias/) que el harness ya había dejado ahí no estorban: se apartan en
    .git/flujo-registros y vuelven si su contenido era distinto del publicado. Devuelve (ok, texto)."""
    p = config_publicar(cfg)
    rama, remota = p["rama"], f"{p['remoto']}/{p['rama']}"
    dif = diferencia_local(cfg, repo)
    if dif is None:
        return False, f"no se pudo comparar {rama} con {remota}"
    atras, adelante = dif
    if not atras:
        return True, f"{rama} ya está al día con {remota}"
    if adelante:
        return False, f"{rama} tiene {adelante} commit(s) sin subir: hay que unirlos a mano"
    if _git(repo, "rev-parse", "--abbrev-ref", "HEAD")[1] != rama:
        return False, f"tu carpeta no está en {rama}"
    if _git(repo, "diff", "--cached", "--quiet")[0]:
        return False, "hay cambios preparados (git add) en tu carpeta"
    aparte = os.path.join(_git(repo, "rev-parse", "--absolute-git-dir")[1], "flujo-registros")
    if any(fs for _, _, fs in os.walk(aparte)):
        return False, f"quedaron registros apartados en {aparte} de un intento anterior: revísalos"
    _, out = _git(repo, "-c", "core.quotepath=off", "diff", "--name-only", "HEAD", remota, "--", "Prompts", "Auditorias")
    movidos = []
    try:
        for rel in out.splitlines():
            origen, guardado = os.path.join(repo, rel), os.path.join(aparte, rel)
            if not os.path.isfile(origen):
                continue
            os.makedirs(os.path.dirname(guardado), exist_ok=True)
            os.replace(origen, guardado)
            movidos.append(rel)
            _git(repo, "checkout", "-q", "--", rel)  # si git lo seguía, vuelve a su versión (si no, no hace nada)
        cod, out = _git(repo, "merge", "-q", "--ff-only", remota)
    finally:
        for rel in movidos:
            guardado = os.path.join(aparte, rel)
            if _git(repo, "hash-object", "--path", rel, guardado)[1] != _git(repo, "rev-parse", f"HEAD:{rel}")[1]:
                os.makedirs(os.path.dirname(os.path.join(repo, rel)), exist_ok=True)
                os.replace(guardado, os.path.join(repo, rel))
        shutil.rmtree(aparte, ignore_errors=True)
    if cod:
        return False, f"git no pudo avanzar {rama} sin pisar algo tuyo: {out[-300:]}"
    return True, f"{rama} avanzó {atras} commit(s) hasta {remota}" + _tras_avanzar(cfg, repo)


def _tras_avanzar(cfg, repo):
    """«publicar.tras_avanzar»: un comando del proyecto que deja lista la carpeta del usuario con lo nuevo (importar,
    instalar dependencias). Si falla, se dice: la rama ya avanzó."""
    cmd = config_publicar(cfg).get("tras_avanzar")
    if not cmd:
        return ""
    env = dict(os.environ)
    env["PATH"] = os.pathsep.join([os.path.expandvars(x) for x in ui.verificacion(cfg).get("path_extra") or []]
                                  + [env.get("PATH", "")])
    log = os.path.join(ui.DATOS, "logs", "tras-avanzar.log")
    os.makedirs(os.path.dirname(log), exist_ok=True)
    with open(log, "w", encoding="utf-8") as f:
        proc = subprocess.Popen(cmd, shell=isinstance(cmd, str), cwd=repo, env=env, stdin=subprocess.DEVNULL, stdout=f,
                                stderr=subprocess.STDOUT)
        try:
            cod = proc.wait(timeout=600)
        except subprocess.TimeoutExpired:
            ui.matar_arbol(proc)
            return f" · «tras_avanzar» pasó de 10 min y se cortó (ver {log})"
    return " · «tras_avanzar» terminó bien" if cod == 0 else f" · «tras_avanzar» falló con código {cod} (ver {log})"


class EnPausa(Exception):
    """El flujo está en pausa: la unión no se pudo probar todavía. No es un fallo de la tarea."""


def tamano_grupo(cfg):
    n = config_publicar(cfg).get("grupo")
    return n if isinstance(n, int) and not isinstance(n, bool) and n >= 1 else 1


def va_aparte(cfg, repo, tarea):
    """¿Cambia el guion de las pruebas, o algo de «aparte»? Esa se publica sola: si fallan, se sabe que es ella."""
    p, ver = config_publicar(cfg), ui.verificacion(cfg) or {}
    cod, out = _git(repo, "diff", "--name-only", f"{p['remoto']}/{p['rama']}...{tarea.get('rama') or 'tarea/' + tarea['id']}")
    if cod:
        return True  # no se puede saber: sola, como siempre
    guiones = [str(x).replace("\\", "/").removeprefix("./") for c in ("pruebas", "compilar") for x in ver.get(c) or []]
    patrones = [str(x).replace("\\", "/") for x in p.get("aparte") or []]
    return any(g == f or g.endswith("/" + f) for f in out.splitlines() for g in guiones) or any(
        fnmatch.fnmatch(f, x) or f.startswith(x.rstrip("/") + "/") for f in out.splitlines() for x in patrones)


def verificar_union(cfg, wt, tareas):
    """Corre la batería del proyecto sobre la unión en el worktree de publicación. Devuelve (ok, por qué no, ¿falló alguna
    prueba?). Si se corta por tiempo o por falta de memoria, sin que nada falle, se repite una vez."""
    est, por_que = _probar_union(cfg, wt, tareas)
    if est.get("sin_tiempo") or est.get("sin_memoria"):
        est, por_que = _probar_union(cfg, wt, tareas)
    fallan = any(p.get("codigo") for p in est.get("pasos") or []) and not (est.get("sin_tiempo") or est.get("sin_memoria"))
    return bool(est.get("ok")), por_que, fallan


def _probar_union(cfg, wt, tareas):
    """Una corrida: (su estado, por qué no se puede subir)."""
    nombre = (f"publicar-{tareas[0]['id']}" + (f"-y-{len(tareas) - 1}-mas" if len(tareas) > 1 else "")).lower()
    final = os.path.join(ui.DATOS, "estado", f"verificacion-{nombre}.json")
    if os.path.exists(final):
        os.remove(final)  # el de un intento anterior no dice nada de esta unión
    env = rutas.entorno(FLUJO_DATOS=ui.DATOS, PYTHONIOENCODING="utf-8")
    r = subprocess.run(rutas.comando("verificar", nombre, "--repo", wt), cwd=ui.DATOS, env=env, capture_output=True,
                       stdin=subprocess.DEVNULL)
    if r.returncode == 3:
        raise EnPausa(ui.motivo_pausa())
    try:
        with open(final, encoding="utf-8") as f:
            est = json.load(f)
    except (OSError, ValueError):
        return {}, "las pruebas de la unión se cortaron sin dejar resultado: no se sube; reinténtala"
    if est.get("sin_turno"):
        return {}, f"las pruebas de la unión no llegaron a correr ({est['sin_turno'][:200]}): no se sube; reinténtala"
    if est.get("detenida"):
        raise EnPausa(est["detenida"])
    if est.get("sin_tiempo"):
        return est, (f"las pruebas de la unión no terminaron en {est['sin_tiempo']}. Ninguna falló: no se sube; reinténtala, o "
                     "sube ese límite")
    if est.get("sin_memoria"):
        return est, "las pruebas de la unión fallaron porque la PC se quedó sin memoria: no se sube; reinténtala"
    malos = [p.get("paso", "?") for p in est.get("pasos") or [] if p.get("codigo") != 0]
    p = config_publicar(cfg)
    return est, (f"la unión con lo último de {p['remoto']}/{p['rama']} no pasa las pruebas "
                                 f"({(est.get('error') or ', '.join(malos) or 'sin detalle')[:160]}): no se sube; hace falta "
                                 "una tarea que lo concilie")


def contiene(wt, que, donde):
    """¿`donde` trae el commit `que`?"""
    return _git(wt, "merge-base", "--is-ancestor", que, donde)[0] == 0


def perdidas(cfg, repo, publicadas):
    """De las tareas dadas por publicadas, las que tienen su rama fuera de la rama remota (según lo último traído)."""
    p = config_publicar(cfg)
    remota = f"{p['remoto']}/{p['rama']}"
    if _git(repo, "rev-parse", "-q", "--verify", f"refs/remotes/{remota}")[0]:
        return []
    return [t for t in publicadas if _git(repo, "rev-parse", "-q", "--verify", f"refs/heads/tarea/{t}")[0] == 0
            and not contiene(repo, f"tarea/{t}", remota)]


def _partir_del_remoto(wt, remoto, rama):
    """El worktree, limpio y en lo último de la rama remota. Devuelve por qué no se pudo, o ""."""
    cod, out = _git(wt, "fetch", remoto, rama)
    if cod:
        c2, hay = _git(wt, "ls-remote", "--heads", remoto, rama)
        if c2 == 0 and not hay.strip():
            return (f"{remoto} todavía no tiene la rama {rama} (repositorio recién creado): la primera subida la hace el "
                    f"usuario una vez, con «git push -u {remoto} {rama}»")
        return f"no se pudo traer {remoto}/{rama}: {out[-200:]}"
    _git(wt, "merge", "--abort")
    _git(wt, "reset", "-q", "--hard")
    _git(wt, "clean", "-qfd")
    cod, out = _git(wt, "checkout", "-q", "--detach", f"{remoto}/{rama}")
    return f"no se pudo partir de {remoto}/{rama}: {out[-200:]}" if cod else ""


def _unir(wt, p, tarea, rama_tarea, identidad):
    """Une una tarea a lo que haya en el worktree, en su propio commit. Devuelve por qué no se pudo, o ""."""
    mensaje = (f"{tarea['id']}: {tarea['titulo']}\n\nIntegrada por el harness tras pruebas, auditoría y visto bueno del "
               "orquestador.")
    cod, out = _git(wt, *identidad, "merge", "--no-ff", "-m", mensaje, rama_tarea)
    if not cod:
        return ""
    resueltos = resolver_triviales(wt, p.get("union") or [])
    if resueltos is None:
        _git(wt, "merge", "--abort")
        return f"conflicto al integrar {rama_tarea} en {p['remoto']}/{p['rama']}: {out.splitlines()[-1][:200]}"
    cod, out = _git(wt, *identidad, "commit", "-q", "-m", mensaje + "\n\nConflictos triviales resueltos solos (los dos lados "
                    f"agregaron): {', '.join(resueltos)}.")
    if cod:
        _git(wt, "merge", "--abort")
        return f"no se pudo cerrar la unión: {out[-200:]}"
    return ""


def _agregar_registros(repo, wt, tarea, identidad):
    copiados = []
    patrones = [f"Prompts/prompts-*-{tarea['id']}.md", f"Prompts/prompts-*-{tarea['id']}-*.md",
                f"Auditorias/auditoria-*-{tarea['id']}.md"]
    if tarea.get("ronda"):
        patrones.append(f"Auditorias/ronda-*-{tarea['ronda']}.md")
    for patron in patrones:
        for origen in glob.glob(os.path.join(repo, patron)):
            rel = os.path.relpath(origen, repo)
            os.makedirs(os.path.dirname(os.path.join(wt, rel)), exist_ok=True)
            shutil.copy2(origen, os.path.join(wt, rel))
            copiados.append(rel)
    if copiados:
        _git(wt, "add", "--", *copiados)
        _git(wt, *identidad, "commit", "-q", "-m", f"{tarea['id']}: registros (prompt y auditoría)")


def _subir(cfg, repo, wt, tareas, identidad, contar):
    """Une, prueba y sube estas tareas juntas. Devuelve ([(tarea, ok, texto)], [grupos que hay que volver a intentar]): las que
    chocan con otra del grupo se intentan después, y si las pruebas fallan, cada mitad por su lado."""
    p = config_publicar(cfg)
    remoto, rama = p["remoto"], p["rama"]
    todas = lambda ts, texto: [(t, False, texto) for t in ts]  # noqa: E731
    ultimo = ""
    for vuelta in (1, 2):  # si el remoto avanzó entre el fetch y el push, una vez más, con sus pruebas
        error = _partir_del_remoto(wt, remoto, rama)
        if error:
            return todas(tareas, error), []
        dentro, fuera, luego, trabajo = [], [], [], {}
        for t in tareas:
            rama_tarea = t.get("rama") or f"tarea/{t['id']}"
            cod, sha = _git(wt, "rev-parse", "--verify", f"{rama_tarea}^{{commit}}")
            if cod:
                fuera.append((t, False, f"no existe la rama {rama_tarea}"))
                continue
            antes = _git(wt, "rev-parse", "HEAD")[1]
            error = _unir(wt, p, t, rama_tarea, identidad)
            if not error:
                dentro.append(t)
                trabajo[t["id"]] = sha
                continue
            _git(wt, "reset", "-q", "--hard", antes)
            if dentro:  # quizá solo choca con otra del grupo, que aún puede no subir
                luego.append(t)
            else:
                fuera.append((t, False, error))
        otra_vez = [luego] if luego else []
        if luego:
            contar(f"{', '.join(t['id'] for t in luego)}: choca al unirse con el grupo; se intenta después, sin las otras")
        if not dentro:
            return fuera, otra_vez
        union = _git(wt, "rev-parse", "HEAD")[1]
        arbol = _git(wt, "rev-parse", "HEAD^{tree}")[1]
        # Idéntica a lo que una tarea ya probó en su verificación: repetir las pruebas no diría nada nuevo.
        probada = any(_git(wt, "rev-parse", f"{sha}^{{tree}}")[1] == arbol for sha in trabajo.values())
        if p.get("verificar_integracion", True) and not probada and ui.verificacion(cfg).get("pruebas"):
            ok_union, resumen, fallan = verificar_union(cfg, wt, dentro)
            if not ok_union:
                _git(wt, "reset", "-q", "--hard", f"{remoto}/{rama}")
                if fallan and len(dentro) > 1:
                    m = len(dentro) // 2
                    contar(f"{', '.join(t['id'] for t in dentro)}: juntas no pasan las pruebas; se prueba cada mitad para dar con "
                           "la culpable")
                    return fuera, [dentro[:m], dentro[m:]] + otra_vez
                return fuera + todas(dentro, resumen), otra_vez
        # Lo que se sube es justo lo que se unió y se probó: si alguien movió el worktree, no se sube nada.
        if _git(wt, "rev-parse", "HEAD")[1] != union:
            return fuera + todas(dentro, "algo cambió el worktree de publicación mientras corrían las pruebas: no se sube; "
                                         "reinténtala"), otra_vez
        if p["incluir_registros"]:
            for t in dentro:
                _agregar_registros(repo, wt, t, identidad)
        falta = [t for t in dentro if not contiene(wt, trabajo[t["id"]], "HEAD")]
        if falta:
            return fuera + todas(dentro, f"la unión no trae el trabajo de {', '.join(t['id'] for t in falta)}: no se sube; "
                                         "reinténtala"), otra_vez
        cod, out = _git(wt, "push", remoto, f"HEAD:refs/heads/{rama}")
        if cod == 0:
            _, sha = _git(wt, "rev-parse", "--short", "HEAD")
            trajo = _git(wt, "fetch", remoto, rama)[0] == 0
            return fuera + [(t, False, f"se subió {sha}, pero {remoto}/{rama} no trae el trabajo de {t['id']}: revísalo")
                            if trajo and not contiene(wt, trabajo[t["id"]], f"{remoto}/{rama}") else
                            (t, True, f"publicada en {remoto}/{rama} ({sha})") for t in dentro], otra_vez
        ultimo = out
        if "rejected" not in out and "fetch first" not in out and "non-fast-forward" not in out:
            break  # credenciales, rama protegida u otro: no se reintenta ni se fuerza
    return fuera + todas(dentro, f"el remoto rechazó la subida: {ultimo.splitlines()[-1][:200] if ultimo else 'sin detalle'}"), otra_vez


def publicar_grupo(cfg, repo, wt_dir, tareas, identidad=(), contar=lambda texto: None):
    """Integra y sube las tareas aceptadas, en ese orden. Da (tarea, ok, texto) de cada una en cuanto se sabe. No lanza
    excepciones por fallos de git: los cuenta; con el flujo en pausa, EnPausa (las que falten siguen sin publicar). Usa un
    worktree único: quien la llama tiene el turno de publicación (comandos.publicar_tarea)."""
    ok, motivo = lista_para_publicar(cfg, repo)
    wt = os.path.join(wt_dir, "publicar")
    if ok and not os.path.exists(os.path.join(wt, ".git")):
        p = config_publicar(cfg)
        os.makedirs(wt_dir, exist_ok=True)
        _git(repo, "worktree", "prune")
        _git(repo, "fetch", p["remoto"], p["rama"])
        cod, out = _git(repo, "worktree", "add", "-f", "--detach", wt, "HEAD")
        if cod:
            ok, motivo = False, f"no se pudo preparar el worktree de publicación: {out[-200:]}"
    if not ok:
        yield from ((t, False, motivo) for t in tareas)
        return
    grupos, malas = [list(tareas)], []
    while grupos:
        grupo = []
        for t in grupos.pop(0):
            # Si nació de una que no subió, trae su trabajo: subirla sería subir el de la otra.
            de = next((m for m in malas if m["id"] in (t.get("depende") or []) and contiene(
                wt, m.get("rama") or f"tarea/{m['id']}", t.get("rama") or f"tarea/{t['id']}")), None)
            if de:
                malas.append(t)
                yield t, False, f"parte de {de['id']}, que no se pudo subir: primero esa"
            else:
                grupo.append(t)
        if not grupo:
            continue
        hechas, otros = _subir(cfg, repo, wt, grupo, identidad, contar)
        for t, bien, texto in hechas:
            if not bien:
                malas.append(t)
            yield t, bien, texto
        grupos = otros + grupos
