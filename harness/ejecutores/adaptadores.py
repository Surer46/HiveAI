"""Adaptadores: lo único que cambia de una CLI de IA a otra. Cada uno sabe tres cosas de su CLI: cómo se lanza
(comando), cómo se leen sus eventos (traducir, a eventos normalizados) y cómo se llaman sus herramientas (tools).
Todo lo demás (pantalla, medición de cambios, registros, topes) es común y vive en ejecutor.py.

Para otra CLI: o se declara en config.json y usa AdaptadorGenerico (sin escribir Python; «flujo.cmd cli-agregar»), o
se copia un adaptador, se cambian esas tres cosas y se registra en ADAPTADORES.
"""
import glob
import json
import os
import re
import shutil
import subprocess
import sys

from harness.comun import rutas, ui

# Muestra máxima de imágenes que un ejecutor puede leer en un turno («limites.imagenes_por_turno» de config.json;
# 0 = sin límite). Al pasarla, el turno se detiene: es un tope en código para cualquier CLI (corta en la siguiente
# imagen, porque la CLI ya la leyó). En Claude, además, un hook la niega antes de leerla (limite_lecturas.py).
LIMITE_IMAGENES = 5
IMAGENES = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff", ".ico", ".svg", ".psd")
# Herramientas sin estilo propio en un adaptador: se reconocen por partes del nombre (en orden), sea cual sea la CLI.
REGLAS_ESTILO = [
    (("wait", "Monitor", "TaskStop"), ("Espera", "◌", "cielo")),
    (("subagent", "Task", "Agent"), ("Agente", "◆", "ia")),
    (("browser",), ("Navegador", "◎", "cielo")),
    (("notebook_edit", "NotebookEdit"), ("Edita", "✎", "indigo")),
    (("notebook_execution", "run_workflow"), ("Comando", "$", "cielo")),
    (("read_resource", "list_", "search_marketplace", "ToolSearch"), ("Lista", "→", "aqua")),
    (("manage_task", "TodoRead"), ("Tarea", "•", "marca")),
    (("schedule", "Cron", "ScheduleWakeup"), ("Programa", "•", "marca")),
    (("send_message", "SendMessage", "manage_inbox", "PushNotification"), ("Mensaje", "•", "marca")),
    (("mcp",), ("MCP", "•", "marca")),
    (("generate_image",), ("Imagen", "•", "marca")),
    (("knowledge",), ("Memoria", "•", "marca")),
    (("Skill",), ("Habilidad", "•", "marca")),
    (("finish",), ("Fin", "•", "marca")),
]
# ----------------------------------------------------------------------------------------------- adaptadores
# Eventos normalizados que entrega traducir():
#   {"t": "init", "conv"}                       conversación o sesión
#   {"t": "tool", "id", "nombre", "params"}     empieza una herramienta
#   {"t": "tool_fin", "id"}                     terminó esa herramienta
#   {"t": "texto", "delta"} / {"t": "texto_fin"} texto de la IA (por partes) y fin del párrafo
#   {"t": "arranca", "id"}                      un comando ya anunciado empieza a correr (antes esperaba en fila)
#   {"t": "negado", "id", "motivo"}             la CLI negó una herramienta por falta de permiso
#   {"t": "fin", "status", "respuesta", "uso", "duracion", "conv"}   resultado final; status "SUCCESS" si terminó bien

class Adaptador:
    clave = nombre = prefijo = banner = ""
    tools = {}        # herramienta -> (etiqueta, símbolo, color)
    edicion = set()   # herramientas que modifican archivos (se miden sus cambios)
    prompt_por_stdin = False
    comandos_en_fila = False  # los comandos de un mismo mensaje corren uno tras otro, y la CLI anuncia cuándo empieza cada uno
    entrar = ""  # comando con el que el usuario inicia sesión en esa CLI (se le muestra si la sesión venció)
    listar_modelos = None  # argumentos con los que la CLI lista sus modelos («revisar» comprueba el configurado)

    def comando(self, exe, prompt, modelo, esfuerzo, conv, conf, ajustes):
        """Línea de comando del turno. `conf` es la entrada de config.json; `ajustes`, una ruta libre en estado/ por si
        la CLI necesita un archivo (permisos, por ejemplo)."""
        raise NotImplementedError

    def traducir(self, ev):
        raise NotImplementedError

    def esfuerzo_por_omision(self, modelo, conf):
        return conf.get("esfuerzo", "por omisión")

    def ajustar(self, modelo, esfuerzo):
        """(modelo, esfuerzo que se pasa a la CLI). Por omisión, sin cambios."""
        return modelo, esfuerzo

    def limpiar(self, exe, conv):
        return False, f"{self.nombre}: esta CLI no tiene comando para borrar conversaciones; no se borra nada."

    def entorno(self, conf, ajustes):
        """Variables de entorno del proceso de la CLI (None = las del orquestador)."""
        return None

    def fin_por_salida(self, codigo, acc):
        """Para CLIs sin evento de resultado: estado a partir del código de salida. None = no aplica."""
        return None

    def estilo(self, nombre):
        if nombre.startswith("ask_") or nombre == "AskUserQuestion":
            return ("Pregunta", "?", "aviso")
        if nombre in self.tools:
            return self.tools[nombre]
        for partes, estilo in REGLAS_ESTILO:
            if any(x in nombre for x in partes):
                return estilo
        return (nombre, "•", "marca")


class AdaptadorGemini(Adaptador):
    """Gemini por la CLI de AntiGravity (agy). Los registros anteriores al 2026-12-01 se llamaban neon-*."""
    clave, nombre, prefijo, banner = "gemini", "Gemini", "gemini", "GEMINI"
    listar_modelos = ["models"]
    tools = {
        "read_file": ("Lee", "→", "aqua"), "view_file": ("Lee", "→", "aqua"), "list_dir": ("Lista", "→", "aqua"),
        "grep_search": ("Busca", "⌕", "aqua"), "find_by_name": ("Busca", "⌕", "aqua"),
        "read_url_content": ("Web", "⌕", "aqua"), "search_web": ("Web", "⌕", "aqua"),
        "run_command": ("Comando", "$", "cielo"), "command_status": ("Estado", "$", "cielo"),
        "send_command_input": ("Entrada", "$", "cielo"),
        "write_to_file": ("Escribe", "✎", "indigo"), "write_file": ("Escribe", "✎", "indigo"),
        "create_file": ("Escribe", "✎", "indigo"), "edit_file": ("Edita", "✎", "indigo"),
        "replace_file_content": ("Edita", "✎", "indigo"), "multi_replace_file_content": ("Edita", "✎", "indigo"),
        "sed_file": ("Edita", "✎", "indigo"),
        "update_steps": ("Plan", "≡", "marca_clara"),
    }
    edicion = {"edit_file", "write_file", "write_to_file", "create_file", "replace_file_content",
               "multi_replace_file_content", "sed_file"}

    ESFUERZOS = ("low", "medium", "high", "xhigh", "max")

    def ajustar(self, modelo, esfuerzo):
        """AGY tiene un modelo por esfuerzo (gemini-4-neon-low, -medium, -high, -xhigh) y rechaza --effort junto con
        uno de ellos: el esfuerzo pedido se aplica cambiando el final del nombre del modelo."""
        base, _, fin = modelo.rpartition("-")
        if esfuerzo and base and fin in self.ESFUERZOS:
            return f"{base}-{esfuerzo}", ""
        return modelo, esfuerzo

    def comando(self, exe, prompt, modelo, esfuerzo, conv, conf, ajustes):
        cmd = [exe, "-p", prompt, "--mode", "accept-edits", "--output-format", "stream-json"]
        if modelo:  # sin modelo, el que la CLI tenga por omisión
            cmd += ["--model", modelo]
        if conv:
            cmd += ["--conversation", conv]
        if esfuerzo:  # solo con un modelo sin esfuerzo en el nombre
            cmd += ["--effort", esfuerzo]
        return cmd

    def esfuerzo_por_omision(self, modelo, conf):
        fin = (modelo or "").rsplit("-", 1)[-1]  # gemini-4-neon-medium -> medium
        return fin if fin in self.ESFUERZOS else ""

    def traducir(self, ev):
        kind = ev.get("event")
        if kind == "init":
            return [{"t": "init", "conv": ev.get("conversation_id", ""), "modelo": (ev.get("init") or {}).get("model", "")}]
        if kind == "step_update":
            su = ev.get("step_update", {})
            stype, state, sid = su.get("step_type"), su.get("state"), su.get("step_index")
            if stype == "tool":
                if state == "ACTIVE":
                    params = (su.get("tool_info") or {}).get("parameters") or {}
                    return [{"t": "tool", "id": sid, "nombre": su.get("tool_name", ""), "params": params}]
                if state == "DONE":
                    return [{"t": "tool_fin", "id": sid}]
            elif stype == "agent_response":
                out = [{"t": "texto", "delta": su["text_delta"]}] if su.get("text_delta") else []
                return out + ([{"t": "texto_fin"}] if state == "DONE" else [])
        if kind == "result":
            res = ev.get("result", {})
            return [{"t": "fin", "status": res.get("status", "SIN_RESULTADO"), "error": res.get("error", ""),
                     "respuesta": res.get("response", "") or res.get("error", ""),
                     "uso": res.get("usage", {}) or {}, "duracion": res.get("duration_seconds", 0.0) or 0.0,
                     "conv": res.get("conversation_id", "")}]
        return []

    def limpiar(self, exe, conv):
        res = subprocess.run([exe, "conversations", "clean", "-y", conv],
                             capture_output=True, text=True, encoding="utf-8", errors="replace")
        return res.returncode == 0, (res.stdout.strip().splitlines() or [res.stderr.strip()])[-1]


class AdaptadorClaude(Adaptador):
    """Claude Code (claude -p --output-format stream-json). El prompt va por la entrada estándar: en Windows la CLI
    es un .cmd y cmd.exe alteraría comillas, % o & de un prompt largo pasado como argumento."""
    clave, nombre, prefijo, banner = "claude", "Claude", "claude", "CLAUDE"
    entrar = "claude auth login"
    tools = {
        "Read": ("Lee", "→", "aqua"), "LS": ("Lista", "→", "aqua"),
        "Glob": ("Busca", "⌕", "aqua"), "Grep": ("Busca", "⌕", "aqua"),
        "WebFetch": ("Web", "⌕", "aqua"), "WebSearch": ("Web", "⌕", "aqua"),
        "Bash": ("Comando", "$", "cielo"), "PowerShell": ("Comando", "$", "cielo"),
        "BashOutput": ("Estado", "$", "cielo"), "KillShell": ("Estado", "$", "cielo"),
        "Edit": ("Edita", "✎", "indigo"), "MultiEdit": ("Edita", "✎", "indigo"),
        "NotebookEdit": ("Edita", "✎", "indigo"), "Write": ("Escribe", "✎", "indigo"),
        "TodoWrite": ("Plan", "≡", "marca_clara"), "Task": ("Agente", "◆", "ia"), "Agent": ("Agente", "◆", "ia"),
    }
    edicion = {"Edit", "MultiEdit", "Write", "NotebookEdit"}
    prompt_por_stdin = True
    comandos_en_fila = True
    _vistos = set()  # ids de mensajes ya contados en el consumo parcial (un turno por proceso)
    _cuenta = None  # (sesión, consumo y segundos de los resultados anteriores, lo parcial desde el último)

    def _sumar(self, sesion, uso, segundos):
        """El consumo del turno hasta este resultado. Si deja un comando en segundo plano, Claude Code cierra su mensaje, se
        despierta al terminar el comando y da otro resultado, solo con lo nuevo: el del turno es la suma."""
        previa, total, seg, parcial = self._cuenta or (sesion, {}, 0, {})
        if previa != sesion:
            total, seg = {}, 0
        if not uso["total_tokens"]:  # un error puede no traer el consumo: cuenta lo que se vio pasar
            uso = {k: parcial.get(k, 0) for k in uso}
        total = {k: total.get(k, 0) + v for k, v in uso.items()}
        self._cuenta = (sesion, total, seg + segundos, {})
        return total, seg + segundos

    def comando(self, exe, prompt, modelo, esfuerzo, conv, conf, ajustes):
        cmd = [exe, "-p", "--output-format", "stream-json", "--verbose", "--permission-mode", "acceptEdits",
               "--model", modelo]
        if esfuerzo:
            cmd += ["--effort", esfuerzo]
        if conv:
            cmd += ["--resume", conv]
        # «reglas_sistema» de config.json: archivo propio del proyecto (relativo a su carpeta de datos) con las formas
        # de comando permitidas; se añade al prompt del sistema para que el ejecutor no gaste cuota en órdenes que se
        # van a negar.
        reglas_md = conf.get("reglas_sistema")
        if reglas_md:
            ruta = reglas_md if os.path.isabs(reglas_md) else next(
                (x for x in (os.path.join(ui.DATOS, reglas_md), rutas.archivo("config", reglas_md))
                 if os.path.isfile(x)), "")
            if os.path.isfile(ruta):
                with open(ruta, encoding="utf-8") as f:
                    cmd += ["--append-system-prompt", f.read()]
        # En modo -p nadie aprueba permisos: lo que no esté permitido se niega. "permitidos" y "prohibidos" de
        # config.json (reglas como "Bash(cmake --build *)") van en un archivo de ajustes, sin escapes en la línea.
        reglas = {k: conf[c] for k, c in (("allow", "permitidos"), ("deny", "prohibidos")) if conf.get(c)}
        datos = {"permissions": reglas} if reglas else {}
        # Cada bloque es una conversación nueva y desechable: usa la ventana entera («ventana» de config.json, 1M
        # con «sonnet[1m]») en vez de la compactación que tenga la carpeta, y sin los hooks de una sesión
        # interactiva de esa carpeta (el estado lo lleva estado/<prefijo>-<bloque>).
        # --settings pesa más que el .claude/settings.local.json de la carpeta.
        if conf.get("ventana"):
            datos["env"] = {"CLAUDE_CODE_AUTO_COMPACT_WINDOW": str(conf["ventana"]),
                            "CLAUDE_AUTOCOMPACT_PCT_OVERRIDE": str(conf.get("porcentaje", 95))}
        if conf.get("sin_hooks"):
            datos["disableAllHooks"] = True  # también apaga el hook de imágenes: queda el corte de ejecutor.py
        elif LIMITE_IMAGENES:
            hook = rutas.archivo("harness", "hooks", "limite_lecturas.py")
            datos["hooks"] = {"PreToolUse": [{"matcher": "Read", "hooks": [
                {"type": "command", "command": f'"{sys.executable}" "{hook}"'}]}]}
        if datos:
            with open(ajustes, "w", encoding="utf-8") as f:
                json.dump(datos, f, ensure_ascii=False, indent=2)
            cmd += ["--settings", ajustes]
        return cmd

    def limpiar(self, exe, conv):
        """Claude Code no tiene comando para borrar una conversación: se borra su transcript
        (~/.claude/projects/<carpeta>/<id>.jsonl) y la carpeta <id>/ de sus subagentes, si existe."""
        if not re.fullmatch(r"[0-9a-fA-F-]{36}", conv or ""):
            return False, f"id de conversación no válido: {conv!r}; no se borra nada."
        base = os.path.join(os.path.expanduser("~"), ".claude", "projects")
        hallados = glob.glob(os.path.join(base, "*", conv + ".jsonl"))
        if not hallados:
            return True, f"{conv}: no hay transcript (ya borrado)."
        for p in hallados:
            os.remove(p)
            carpeta = p[:-len(".jsonl")]
            if os.path.isdir(carpeta):
                shutil.rmtree(carpeta)
        return True, f"{conv}: conversación borrada ({len(hallados)} transcript)."

    def traducir(self, ev):
        t = ev.get("type")
        if t == "system" and ev.get("subtype") == "init":
            return [{"t": "init", "conv": ev.get("session_id", ""), "modelo": ev.get("model", "")}]
        if t == "system" and ev.get("subtype") == "task_started":
            return [{"t": "arranca", "id": ev.get("tool_use_id")}]
        if t == "system" and ev.get("subtype") == "permission_denied":
            return [{"t": "negado", "id": ev.get("tool_use_id"), "motivo": ev.get("decision_reason") or ev.get("message", "")}]
        msg = ev.get("message")
        content = msg.get("content") if isinstance(msg, dict) else None
        if t == "assistant" and isinstance(content, list):
            out = []
            u, mid = msg.get("usage"), msg.get("id")
            if u and mid and mid not in self._vistos:  # un mensaje llega en varios eventos con el mismo usage
                self._vistos.add(mid)
                entrada = (u.get("input_tokens") or 0) + (u.get("cache_creation_input_tokens") or 0)
                sesion, total, seg, parcial = self._cuenta or (ev.get("session_id", ""), {}, 0, {})
                for k, v in (("input_tokens", entrada), ("output_tokens", u.get("output_tokens") or 0),
                             ("cache_read_tokens", u.get("cache_read_input_tokens") or 0),
                             ("total_tokens", entrada + (u.get("output_tokens") or 0))):
                    parcial[k] = parcial.get(k, 0) + v
                self._cuenta = (sesion, total, seg, parcial)
                out.append({"t": "uso_parcial", "uso": {
                    "input": entrada,
                    "output": u.get("output_tokens") or 0, "cache": {"read": u.get("cache_read_input_tokens") or 0}}})
            for c in content:
                if c.get("type") == "text" and c.get("text"):
                    out += [{"t": "texto", "delta": c["text"]}, {"t": "texto_fin"}]
                elif c.get("type") == "tool_use":
                    inp = c.get("input") or {}
                    out.append({"t": "tool", "id": c.get("id"), "nombre": c.get("name", ""), "params": inp,
                                "padre": ev.get("parent_tool_use_id"), "fondo": bool(inp.get("run_in_background"))})
            return out
        if t == "user" and isinstance(content, list):
            return [{"t": "tool_fin", "id": c.get("tool_use_id"), "padre": ev.get("parent_tool_use_id")}
                    for c in content if c.get("type") == "tool_result"]
        if t == "result":
            u = ev.get("usage") or {}
            uso = {"input_tokens": u.get("input_tokens", 0) + u.get("cache_creation_input_tokens", 0),
                   "output_tokens": u.get("output_tokens", 0), "thinking_tokens": 0,
                   "cache_read_tokens": u.get("cache_read_input_tokens", 0)}
            uso["total_tokens"] = uso["input_tokens"] + uso["output_tokens"]
            uso, segundos = self._sumar(ev.get("session_id", ""), uso, (ev.get("duration_ms") or 0) / 1000)
            ok = ev.get("subtype") == "success" and not ev.get("is_error")
            # Un error de la API (sesión vencida, cuota) llega con subtype «success» e is_error: no es un SUCCESS.
            tipo = str(ev.get("subtype") or "error")
            return [{"t": "fin", "status": "SUCCESS" if ok else ("ERROR" if tipo == "success" else tipo.upper()),
                     "error": "" if ok else str(ev.get("result") or ev.get("subtype") or ""),
                     "respuesta": ev.get("result", "") or "", "uso": uso,
                     "duracion": segundos, "conv": ev.get("session_id", "")}]
        return []


class AdaptadorOpenCode(Adaptador):
    """DeepSeek (u otro modelo) por OpenCode (opencode run --format json). Sin evento de resultado: el estado sale
    del código de salida. Los permisos van en un opencode.json propio (OPENCODE_CONFIG): «permitidos» y
    «prohibidos» de config.json son patrones de orden de shell; todo lo demás se niega.

    OpenCode 2 manda cada turno a un servicio de fondo compartido, que se queda con la configuración de quien lo
    arrancó primero: los permisos de este turno no se aplicaban. Con --standalone el turno usa su propio servidor."""
    entrar = "opencode auth login"
    _standalone = None   # ¿esta versión de OpenCode tiene --standalone? (se pregunta una vez por proceso)
    _completo = False    # el modelo ya cerró su último mensaje (step_finish con reason «stop»)
    listar_modelos = ["models"]
    clave, nombre, prefijo, banner = "opencode", "OpenCode", "opencode", "OPENCODE"
    tools = {
        "read": ("Lee", "→", "aqua"), "list": ("Lista", "→", "aqua"), "glob": ("Busca", "⌕", "aqua"),
        "grep": ("Busca", "⌕", "aqua"), "shell": ("Comando", "$", "cielo"), "bash": ("Comando", "$", "cielo"),
        "write": ("Escribe", "✎", "indigo"), "edit": ("Edita", "✎", "indigo"), "patch": ("Edita", "✎", "indigo"),
        "todowrite": ("Plan", "≡", "marca_clara"), "webfetch": ("Web", "⌕", "aqua"),
    }
    edicion = {"write", "edit", "patch"}
    prompt_por_stdin = True  # opencode.cmd pasaría por cmd.exe: comillas, % y & del prompt se alterarían

    def comando(self, exe, prompt, modelo, esfuerzo, conv, conf, ajustes):
        cmd = [exe, "run", "--format", "json", "-m", modelo]
        if self._tiene_standalone(exe):
            cmd.insert(2, "--standalone")
        if conv:
            cmd += ["--session", conv]
        return cmd

    def _tiene_standalone(self, exe):
        if self._standalone is None:
            try:
                r = subprocess.run([exe, "run", "--help"], capture_output=True, text=True, encoding="utf-8",
                                   errors="replace", timeout=30, stdin=subprocess.DEVNULL)
                self._standalone = "--standalone" in (r.stdout + r.stderr)
            except (OSError, subprocess.SubprocessError):
                self._standalone = False
        return self._standalone

    def entorno(self, conf, ajustes):
        bash = {"*": "deny"}
        for p in conf.get("permitidos", []):
            bash[p] = "allow"
        for p in conf.get("prohibidos", []):
            bash[p] = "deny"
        datos = {"$schema": "https://opencode.ai/config.json",
                 # Nadie contesta en un turno sin pantalla: lo que pregunta se niega (la herramienta devuelve un error y
                 # el turno sigue); si se deja en «ask», OpenCode cancela el turno entero.
                 "permission": {"bash": bash, "webfetch": "deny", "websearch": "deny", "question": "deny",
                                "edit": "allow",
                                "read": {"*": "allow", "*.env": "deny", "*.env.*": "deny", "*.env.example": "allow"}}}
        with open(ajustes, "w", encoding="utf-8") as f:
            json.dump(datos, f, ensure_ascii=False, indent=2)
        env = dict(os.environ)
        env["OPENCODE_CONFIG"] = ajustes
        return env

    def traducir(self, ev):
        t, part = ev.get("type"), ev.get("part") or {}
        out = []
        if t == "step_start":
            self._completo = False
        if t == "step_start" and ev.get("sessionID"):
            out.append({"t": "init", "conv": ev.get("sessionID"), "modelo": ""})
        if t == "tool_use":
            st = part.get("state") or {}
            out.append({"t": "tool", "id": part.get("id"), "nombre": part.get("tool", ""), "params": st.get("input") or {}})
            if st.get("status") == "error" and "Permission denied" in str(st.get("error", "")):
                out.append({"t": "negado", "id": part.get("id"), "motivo": str((st.get("input") or {}).get("command", ""))})
            out.append({"t": "tool_fin", "id": part.get("id")})
            # Un comando que pasa su «timeout» no se corta: OpenCode lo deja en segundo plano y lo da por «completed».
            meta = (st.get("metadata") or {}).get("metadata") or {}
            if meta.get("status") == "running" and meta.get("pid"):
                out.append({"t": "en_fondo", "id": part.get("id"), "pid": meta["pid"],
                            "inicio": ((st.get("time") or {}).get("start") or ev.get("timestamp") or 0) / 1000,
                            "desc": str((st.get("input") or {}).get("command", ""))})
        elif t == "text" and part.get("text"):
            out += [{"t": "texto", "delta": part["text"]}, {"t": "texto_fin"}]
        elif t == "step_finish":
            tk = part.get("tokens") or {}
            out.append({"t": "uso_parcial", "uso": tk})
            self._completo = part.get("reason") == "stop"
        elif t == "error" and self._completo:
            # El modelo ya había entregado: un error que llega después (una búsqueda web que nadie contestó) no tira
            # el turno. Lo que valga lo dicen las pruebas del proyecto.
            motivo = (ev.get("error") or {}).get("message") or "error"
            out.append({"t": "salida", "texto": f"aviso de OpenCode tras la entrega: {motivo}"})
        elif t == "error":
            # Error del proveedor (p. ej. provider.quota / 429): se muestra el motivo
            # en lugar de un ERROR_1 sin explicación.
            err = ev.get("error") or {}
            tipo = "CUOTA" if "quota" in str(err.get("type", "")) or err.get("status") == 429 else "ERROR"
            msg = str(err.get("message") or err.get("type") or "error del proveedor")
            if tipo == "CUOTA" and err.get("retryAfterMs"):  # la hora de vuelta, en un formato que entiende cuota.py
                msg += f" (retry after {int(err['retryAfterMs'] / 1000)} s)"
            out.append({"t": "fin", "status": tipo, "error": msg, "respuesta": msg, "uso": {}, "duracion": 0, "conv": ev.get("sessionID", "")})
        return out

    def fin_por_salida(self, codigo, acc):
        return "SUCCESS" if codigo == 0 or self._completo else f"ERROR_{codigo}"


class AdaptadorFalso(Adaptador):
    """CLI falsa (falso_cli.py) para probar el harness y la interfaz sin gastar cuota. Sus eventos ya vienen casi
    normalizados: tool, tool_fin, texto, fin; un subagente es la herramienta «Agent» y sus acciones traen «padre»."""
    clave, nombre, prefijo, banner = "falso", "Falso", "falso", "FALSO"
    tools = {"Read": ("Lee", "→", "aqua"), "Grep": ("Busca", "⌕", "aqua"), "Bash": ("Comando", "$", "cielo"),
             "Edit": ("Edita", "✎", "indigo"), "Agent": ("Agente", "◆", "ia")}
    edicion = {"Edit"}
    prompt_por_stdin = True
    comandos_en_fila = True

    def comando(self, exe, prompt, modelo, esfuerzo, conv, conf, ajustes):
        return [sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "falso_cli.py")]

    def ajustar(self, modelo, esfuerzo):
        return modelo or "falso-1", esfuerzo

    def esfuerzo_por_omision(self, modelo, conf):
        return "simulado"

    def traducir(self, ev):
        t = ev.get("tipo")
        if t == "init":
            return [{"t": "init", "conv": ev.get("conv", ""), "modelo": ev.get("modelo", "")}]
        if t == "tool":
            p = ev.get("params") or {}
            return [{"t": "tool", "id": ev.get("id"), "nombre": ev.get("nombre", ""), "params": p,
                     "padre": ev.get("padre"), "fondo": bool(p.get("run_in_background"))}]
        if t == "tool_fin":
            return [{"t": "tool_fin", "id": ev.get("id"), "padre": ev.get("padre")}]
        if t == "arranca":
            return [{"t": "arranca", "id": ev.get("id")}]
        if t == "texto":
            return [{"t": "texto", "delta": ev.get("texto", "")}, {"t": "texto_fin"}]
        if t == "uso":
            return [{"t": "uso_parcial", "uso": ev.get("uso") or {}}]
        if t == "fin":
            return [{"t": "fin", "status": ev.get("status", "SIN_RESULTADO"), "respuesta": ev.get("respuesta", ""),
                     "error": "" if ev.get("status") == "SUCCESS" else ev.get("respuesta", ""),
                     "uso": ev.get("uso") or {}, "duracion": ev.get("duracion", 0), "conv": ev.get("conv", "")}]
        return []

    def fin_por_salida(self, codigo, acc):
        return "SUCCESS" if codigo == 0 else f"ERROR_{codigo}"


class AdaptadorMecanico(AdaptadorFalso):
    """El ejecutor mecánico (harness/mecanico/mecanico_cli.py): corre comandos de la cola sin IA y sin tokens. Habla el
    mismo formato de eventos que la CLI falsa; el «prompt» es un JSON con los pasos."""
    clave, nombre, prefijo, banner = "mecanico", "Mecánico", "mecanico", "MECANICO"
    tools = {"Comando": ("Comando", "$", "cielo")}
    edicion = set()

    def comando(self, exe, prompt, modelo, esfuerzo, conv, conf, ajustes):
        return [sys.executable, rutas.archivo("harness", "mecanico", "mecanico_cli.py")]

    def ajustar(self, modelo, esfuerzo):
        return "sin IA", esfuerzo

    def esfuerzo_por_omision(self, modelo, conf):
        return "—"

    def traducir(self, ev):
        if ev.get("tipo") == "texto":  # la salida de un comando: un renglón tenue, no texto de la IA
            return [{"t": "salida", "texto": ev.get("texto", "")}]
        return super().traducir(ev)


ADAPTADORES = {a.clave: a for a in (AdaptadorGemini(), AdaptadorClaude(), AdaptadorOpenCode(), AdaptadorFalso(),
                                    AdaptadorMecanico())}


class AdaptadorGenerico(Adaptador):
    """Cualquier CLI de IA declarada en config.json, sin escribir Python (por ejemplo, ChatGPT por la CLI de Codex):

      "ejecutores": {"codex": {"nombre": "ChatGPT", "exe": "codex", "modelo": "gpt-5",
                               "comando": ["{exe}", "exec", "--model", "{modelo}", "{prompt}"],
                               "banner": "CHATGPT"}}

    En «comando» van {exe}, {modelo}, {esfuerzo} y {prompt}; sin {prompt}, el prompt va por la entrada estándar
    («prompt_por_stdin»). Un argumento con un marcador vacío se quita (y la opción que lo precede, si empieza por -).
    Lo que imprime la CLI se ve como texto de la IA; los cambios se miden con git al terminar; el resultado sale del
    código de salida y el consumo queda «no reportado». Para ver herramientas y tokens, se escribe su adaptador propio
    (ver AdaptadorGemini o AdaptadorClaude) y se registra en ADAPTADORES."""
    texto_de_salida = True

    def __init__(self, clave, conf):
        self.clave, self.prefijo = clave, clave
        self.nombre = conf.get("nombre") or clave.title()
        self.banner = conf.get("banner") or clave.upper()
        self.plantilla = list(conf.get("comando") or [])
        self.prompt_por_stdin = bool(conf.get("prompt_por_stdin", not any("{prompt}" in x for x in self.plantilla)))
        self.tools, self.edicion = {}, set()

    def comando(self, exe, prompt, modelo, esfuerzo, conv, conf, ajustes):
        valores = {"exe": exe, "modelo": modelo or "", "esfuerzo": esfuerzo or "", "prompt": prompt}
        out = []
        for arg in self.plantilla:
            marcas = re.findall(r"\{(exe|modelo|esfuerzo|prompt)\}", arg)
            if marcas and any(not valores[m] for m in marcas):
                if out and out[-1].startswith("-") and not re.search(r"\{", out[-1]):
                    out.pop()  # «--model {modelo}» sin modelo: se quitan los dos
                continue
            for m in marcas:
                arg = arg.replace("{" + m + "}", valores[m])
            out.append(arg)
        return out

    def esfuerzo_por_omision(self, modelo, conf):
        return conf.get("esfuerzo") or "—"

    def traducir(self, ev):
        # Si la CLI imprime JSON, se muestra resumido como texto (sin adaptador propio no se sabe qué significa).
        return [{"t": "texto", "delta": json.dumps(ev, ensure_ascii=False)[:300]}, {"t": "texto_fin"}]

    def fin_por_salida(self, codigo, acc):
        return "SUCCESS" if codigo == 0 else f"ERROR_{codigo}"


class AdaptadorApi(AdaptadorFalso):
    """Un modelo por la API de su proveedor o de un servidor local (harness/api/), declarado con «api»:

      "ejecutores": {"api-gemini": {"api": "gemini", "modelo": "...", "permitidos": ["git diff*", "pytest*"]}}

    La conversación y las herramientas son del harness (api_cli.py), con el formato de eventos de la CLI falsa. La clave
    no pasa por aquí ni por la línea de comando: la lee el turno de donde la guardó el usuario (claves.py)."""
    tools = {"leer": ("Lee", "→", "aqua"), "listar": ("Lista", "→", "aqua"), "buscar": ("Busca", "⌕", "aqua"),
             "comando": ("Comando", "$", "cielo"), "escribir": ("Escribe", "✎", "indigo"),
             "editar": ("Edita", "✎", "indigo")}
    edicion = {"escribir", "editar"}

    def __init__(self, clave, conf):
        self.clave = self.prefijo = clave
        self.nombre = conf.get("nombre") or clave
        self.banner = conf.get("banner") or str(conf.get("api") or clave).upper()
        self.entrar = f"flujo.cmd clave poner {conf.get('clave') or conf.get('api')}"

    def comando(self, exe, prompt, modelo, esfuerzo, conv, conf, ajustes):
        bloque = re.sub(r"\.ajustes\.json$", "", os.path.basename(ajustes))
        return [sys.executable, rutas.archivo("harness", "api", "api_cli.py"), self.clave, "--modelo", modelo or "",
                "--esfuerzo", esfuerzo or "", "--bloque", bloque]

    def ajustar(self, modelo, esfuerzo):
        return modelo, esfuerzo

    def esfuerzo_por_omision(self, modelo, conf):
        return conf.get("esfuerzo") or "por omisión"

    def traducir(self, ev):
        if ev.get("tipo") == "negado":
            return [{"t": "negado", "id": ev.get("id"), "motivo": ev.get("motivo", "")}]
        if ev.get("tipo") == "aviso":
            return [{"t": "salida", "texto": ev.get("texto", "")}]
        return super().traducir(ev)


def adaptador(clave, cfg=None):
    """El adaptador de una entrada: uno propio (ADAPTADORES), el de las API si config.json la declara con «api», o el
    genérico si la declara con «comando»."""
    if clave in ADAPTADORES:
        return ADAPTADORES[clave]
    conf = ((cfg if cfg is not None else ui.load_config()).get("ejecutores") or {}).get(clave) or {}
    if conf.get("api"):
        return AdaptadorApi(clave, conf)
    return AdaptadorGenerico(clave, conf) if conf.get("comando") else None


def clis_disponibles(cfg):
    """Las CLIs que se pueden usar: las de adaptador propio y las genéricas de config.json."""
    propias = [k for k in ADAPTADORES if k not in ("falso", "mecanico")]
    genericas = [k for k, c in (cfg.get("ejecutores") or {}).items() if (c.get("comando") or c.get("api")) and k not in ADAPTADORES]
    return propias + genericas + ["falso"]
