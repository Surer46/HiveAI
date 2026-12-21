"""La conversación con una API: pedir un turno, leer lo que contestó y devolverle los resultados de sus herramientas.

Solo biblioteca estándar, para que la copia portátil no necesite instalar nada. La historia únicamente crece: cada
mensaje del modelo se devuelve tal como llegó (sus bloques de razonamiento y firmas valen solo así, y la caché también).
La excepción es «max_contexto» (80 000 tokens por omisión; 0 la apaga): al pasarlo, los resultados viejos de herramientas se cambian por un renglón.
Se hace de una vez y pocas veces, porque cada recorte obliga a reenviar todo sin caché.
"""
import collections
import http.client
import json
import re
import time
import urllib.error
import urllib.request

from harness.api import dia, proveedores

VERSION_ANTHROPIC = "2026-10-21"
ESPERAS = (2, 6, 15, 30)      # segundos entre reintentos de un fallo pasajero
CONSERVA = 4                  # respuestas recientes cuyos resultados no se recortan
ESPERA_MAXIMA = 60            # si el proveedor pide más que esto, se suelta el turno como falta de cuota
PASAJEROS = (408, 409, 429, 500, 502, 503, 504, 529)


class ErrorApi(Exception):
    """tipo: «sesion» (la clave no sirve), «cuota» (no hay saldo o límite agotado) o «error»."""

    def __init__(self, tipo, texto, pasajero=False):
        super().__init__(texto)
        self.tipo, self.pasajero = tipo, pasajero


class _SinRedirecciones(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):  # seguirla mandaría la clave a otro servidor
        return None


class Turno:
    """Lo que contestó el modelo. fin: «listo», «herramientas», «cortado», «rechazo» o «sin_contexto»."""

    def __init__(self):
        self.textos, self.llamadas, self.uso, self.fin = [], [], {}, "listo"  # llamadas: (id, nombre, params o None)


class Cliente:
    ruta_modelos = "/models"
    VENTANA = 60  # segundos del límite «por minuto»

    def __init__(self, p, clave, modelo, sistema, herramientas, esfuerzo="", max_salida=0, espera=600, avisar=None,
                 max_contexto=0, tokens_minuto=0, cache_1h=False):
        self.p, self.clave, self.modelo, self.sistema = p, clave, modelo, sistema
        self.herramientas, self.esfuerzo, self.max_salida = herramientas, esfuerzo, int(max_salida or 0)
        self.espera, self.avisar = espera or None, avisar or (lambda t: None)
        self.mensajes = []
        self.antes_de_pedir = lambda: None  # quien lleva la cuenta de peticiones del día
        # Ritmo: tokens de entrada por minuto que admite el proveedor (los planes gratuitos tienen un tope). Se aprende del
        # primer error que lo dice. Esperar unos segundos antes de pedir evita el error, su reintento (que también cuenta) y
        # las pausas largas que hacen caducar la caché.
        self.tokens_minuto, self.al_aprender = int(tokens_minuto or 0), (lambda n: None)
        self._ventana, self._largo_previo = collections.deque(), 0
        self.cache_1h = bool(cache_1h)
        self.max_contexto, self.contexto, self._no_antes = int(max_contexto or 0), 0, 0  # en tokens
        manejadores = [_SinRedirecciones()]
        if proveedores.es_local(p["url"]):
            manejadores.append(urllib.request.ProxyHandler({}))
        self.abridor = urllib.request.build_opener(*manejadores)

    def _cabeceras(self):
        raise NotImplementedError

    def _tapar(self, texto):
        return texto.replace(self.clave, "[clave]") if self.clave else texto

    def _abrir(self, ruta, cuerpo=None, espera=None):
        datos = None if cuerpo is None else json.dumps(cuerpo, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(self.p["url"] + ruta, data=datos, method="GET" if datos is None else "POST",
                                     headers={"Content-Type": "application/json", "User-Agent": "flujo-harness",
                                              **self._cabeceras()})
        return self.abridor.open(req, timeout=espera or self.espera)

    def _error_http(self, e):
        """(ErrorApi, segundos que pide esperar)."""
        try:
            crudo = e.read(20000).decode("utf-8", "replace")
        except Exception:
            crudo = ""
        try:
            d = json.loads(crudo)
            d = d[0] if isinstance(d, list) and d else d
            err = d.get("error") if isinstance(d, dict) else None
        except ValueError:
            err = None
        det = err if isinstance(err, dict) else {}
        msg = str(det.get("message") or (err if isinstance(err, str) else "") or crudo or e.reason)
        msg = self._tapar(" ".join(msg.split()))[:500]
        mas = det.get("details") if isinstance(det.get("details"), dict) else {}
        codigo = " ".join(str(x) for x in (det.get("code"), det.get("type"), mas.get("error_code")) if x)
        texto = f"{self.p['nombre']} respondió {e.code}: {msg}"
        if 300 <= e.code < 400:
            return ErrorApi("error", f"{self.p['nombre']} redirige a otra dirección: revisa su «url» en config.json"), 0
        if e.code in (401, 403) or (e.code == 400 and re.search(r"api[ _]key", msg, re.I)):
            return ErrorApi("sesion", f"invalid api key: {texto}"), 0
        if e.code == 402 or re.search(r"insufficient_quota|enforced_spend_limit_reached|billing", codigo):
            return ErrorApi("cuota", f"sin saldo o tope de gasto alcanzado. {texto}"), 0
        try:
            pide = float(e.headers.get("retry-after") or 0)
        except ValueError:
            pide = 0
        if not pide:
            m = re.search(r"retry in (\d+(?:\.\d+)?)\s*s", msg, re.I)
            pide = float(m.group(1)) if m else 0
        if e.code == 429 and re.search(r"per[ _-]?minute|por minuto|\bTPM\b", crudo, re.I) and re.search(r"token", crudo, re.I):
            m = re.search(r"\blimit:?\s*(\d+)", crudo, re.I)
            if m and int(m.group(1)) > 0 and (not self.tokens_minuto or int(m.group(1)) < self.tokens_minuto):
                self.tokens_minuto = int(m.group(1))
                self.al_aprender(self.tokens_minuto)
        if e.code == 429 and dia.RE_POR_DIA.search(crudo):
            # Un límite diario no vuelve en unos minutos. Gemini dice «reintenta en 33 s» también en este caso: manda su día.
            # A los demás se les cree si piden una espera larga.
            seg = pide if pide > ESPERA_MAXIMA and self.p["proveedor"] != "gemini" else \
                dia.segundos_hasta_reinicio(self.p["proveedor"])
            return ErrorApi("cuota", f"límite diario agotado; retry after {int(seg)} s. {texto}"), 0
        pasajero = e.code in PASAJEROS and pide <= ESPERA_MAXIMA
        if e.code == 429:
            return ErrorApi("cuota", f"retry after {int(max(pide, 300))} s. {texto}", pasajero), pide
        return ErrorApi("error", texto, pasajero), pide

    def _sin_conexion(self, e):
        pista = " ¿Está abierto el servidor y con un modelo cargado?" if proveedores.es_local(self.p["url"]) else ""
        return (f"no se pudo conectar con {self.p['nombre']} en {self.p['url']}: "
                f"{self._tapar(str(getattr(e, 'reason', None) or e))}.{pista}")

    def _estimar(self):
        """Tokens de entrada de la próxima petición: los de la anterior más lo agregado desde entonces (unos 3,5 caracteres
        por token)."""
        largo = len(json.dumps(self.mensajes, ensure_ascii=False))
        nuevo = max(0, largo - self._largo_previo) if self.contexto else largo
        return self.contexto + int(nuevo / 3.5)

    def _a_ritmo(self):
        """Si la próxima petición pasaría el límite por minuto, espera lo justo para que no."""
        if not self.tokens_minuto:
            return
        ahora, est = time.time(), self._estimar()
        while self._ventana and ahora - self._ventana[0][0] >= self.VENTANA:
            self._ventana.popleft()
        usados, hasta = sum(n for _, n in self._ventana), None
        for t, n in self._ventana:
            if usados + est <= self.tokens_minuto * 0.95:
                break
            usados, hasta = usados - n, t + self.VENTANA
        if hasta and est <= self.tokens_minuto:
            espera = max(0.0, hasta - ahora)
            self.avisar(f"espera {espera:.0f} s para no pasar el límite de {self.tokens_minuto:,} tokens por minuto"
                        .replace(",", " "))
            time.sleep(espera)

    def _anotar(self, entrada):
        """Lo que entró en esta petición (también lo leído de la caché: el límite por minuto lo cuenta)."""
        self._ventana.append((time.time(), entrada))
        self._largo_previo = len(json.dumps(self.mensajes, ensure_ascii=False))

    def _pedir(self, ruta, cuerpo, leer):
        """Con reintentos de lo pasajero. Un silencio más largo que el límite se repite una sola vez: pudo cobrarse."""
        mudos = 0
        for i in range(len(ESPERAS) + 1):
            pide = 0
            self._a_ritmo()
            self.antes_de_pedir()
            try:
                with self._abrir(ruta, cuerpo) as r:
                    return leer(r)
            except urllib.error.HTTPError as e:
                err, pide = self._error_http(e)
            except ErrorApi as e:  # un error dentro de la respuesta, con el turno a medias
                err = e
            except (http.client.HTTPException, OSError) as e:  # URLError y TimeoutError son OSError
                if isinstance(getattr(e, "reason", e), TimeoutError):
                    mudos += 1
                    err = ErrorApi("error", f"{self.p['nombre']} no respondió en {(self.espera or 0) / 60:g} min "
                                            "(limites.max_min_respuesta_api)", mudos < 2)
                else:
                    err = ErrorApi("error", self._sin_conexion(e), True)
            if not err.pasajero or i == len(ESPERAS):
                raise err
            seg = max(pide, ESPERAS[i])
            self.avisar(f"{err} · reintento en {seg:.0f} s")
            time.sleep(seg)

    def modelos(self):
        """Los modelos que ofrece (no gasta tokens). Sirve también para comprobar la clave."""
        try:
            with self._abrir(self.ruta_modelos, espera=15) as r:
                d = json.load(r)
            return [str(x["id"]).removeprefix("models/") for x in d.get("data") or [] if x.get("id")]
        except urllib.error.HTTPError as e:
            raise self._error_http(e)[0]
        except (OSError, ValueError, http.client.HTTPException, AttributeError) as e:
            raise ErrorApi("error", self._sin_conexion(e))


class ClienteAnthropic(Cliente):
    ruta_modelos = "/models?limit=1000"

    def _cabeceras(self):
        beta = {"anthropic-beta": "context-management-2025-06-27"} if self.max_contexto else {}
        return {"anthropic-version": VERSION_ANTHROPIC, **beta, **({"x-api-key": self.clave} if self.clave else {})}

    def usuario(self, texto):
        self.mensajes.append({"role": "user", "content": texto})

    def resultados(self, lista):
        """lista: [(id, texto, ¿error?, imagen o None)]. Todos en un solo mensaje."""
        bloques = []
        for cid, texto, error, imagen in lista:
            cont = [{"type": "text", "text": texto or "(sin salida)"}]
            if imagen:
                cont.append({"type": "image", "source": {"type": "base64", "media_type": imagen[0], "data": imagen[1]}})
            bloques.append({"type": "tool_result", "tool_use_id": cid, "content": cont,
                            **({"is_error": True} if error else {})})
        self.mensajes.append({"role": "user", "content": bloques})

    def turno(self):
        cuerpo = {"model": self.modelo, "max_tokens": self.max_salida or 64000, "stream": True,
                  "system": self.sistema, "messages": self.mensajes,
                  # Una hora (escribirla cuesta el doble) si los comandos del turno suelen pasar de los 5 minutos de siempre.
                  "cache_control": {"type": "ephemeral", **({"ttl": "1h"} if self.cache_1h else {})},
                  "tools": [{"name": h["name"], "description": h["description"], "input_schema": h["parameters"]}
                            for h in self.herramientas]}
        if self.esfuerzo:
            cuerpo["output_config"] = {"effort": self.esfuerzo}
        if re.search(r"claude-(?:opus|sonnet)-4-[678]", self.modelo):  # los más nuevos ya piensan sin pedirlo
            cuerpo["thinking"] = {"type": "adaptive"}
        if self.max_contexto:  # lo recorta el servidor: hacerlo aquí invalidaría el razonamiento firmado
            cuerpo["context_management"] = {"edits": [{
                "type": "clear_tool_uses_20250919", "trigger": {"type": "input_tokens", "value": self.max_contexto},
                "keep": {"type": "tool_uses", "value": 8},
                "clear_at_least": {"type": "input_tokens", "value": self.max_contexto // 4}}]}
        bloques, motivo, uso = self._pedir("/messages", cuerpo, self._leer_flujo)
        t, limpios = Turno(), []
        for b in bloques:
            crudo = b.pop("_json", None)
            if b.get("type") == "tool_use":
                params = b.get("input") or {}
                if crudo:
                    try:
                        params = json.loads(crudo)
                    except ValueError:
                        params = None
                valido = isinstance(params, dict)
                b["input"] = params if valido else {}
                t.llamadas.append((b["id"], b["name"], params if valido else None))
            elif b.get("type") == "text":
                if not b.get("text"):
                    continue  # un texto vacío no se puede devolver
                t.textos.append(b["text"])
            limpios.append(b)
        if limpios:
            self.mensajes.append({"role": "assistant", "content": limpios})
        self.contexto = ((uso.get("input_tokens") or 0) + (uso.get("cache_creation_input_tokens") or 0)
                         + (uso.get("cache_read_input_tokens") or 0))
        self._anotar(self.contexto)
        t.uso = {"input": (uso.get("input_tokens") or 0) + (uso.get("cache_creation_input_tokens") or 0),
                 "output": uso.get("output_tokens") or 0, "cache": {"read": uso.get("cache_read_input_tokens") or 0}}
        t.fin = {"refusal": "rechazo", "max_tokens": "cortado", "pause_turn": "cortado",
                 "model_context_window_exceeded": "sin_contexto"}.get(motivo, "herramientas" if t.llamadas else "listo")
        return t

    def _leer_flujo(self, r):
        bloques, motivo, uso, cerrado = {}, "", {}, False
        for linea in r:
            if not linea.startswith(b"data:"):
                continue
            ev = json.loads(linea[5:])
            k = ev.get("type")
            if k == "message_start":
                uso.update((ev.get("message") or {}).get("usage") or {})
            elif k == "content_block_start":
                bloques[ev["index"]] = dict(ev["content_block"])
            elif k == "content_block_delta":
                b, d = bloques[ev["index"]], ev.get("delta") or {}
                if d.get("type") == "input_json_delta":
                    b["_json"] = b.get("_json", "") + (d.get("partial_json") or "")
                else:  # text_delta, thinking_delta, signature_delta: cada uno trae su campo
                    for campo, v in d.items():
                        if campo != "type" and isinstance(v, str):
                            b[campo] = (b.get(campo) or "") + v
            elif k == "message_delta":
                motivo = (ev.get("delta") or {}).get("stop_reason") or motivo
                uso.update({a: b for a, b in (ev.get("usage") or {}).items() if b is not None})
            elif k == "message_stop":
                cerrado = True
            elif k == "error":
                d = ev.get("error") or {}
                tipo = d.get("type") or ""
                raise ErrorApi("cuota" if tipo in ("rate_limit_error", "billing_error") else "error",
                               f"{self.p['nombre']}: {self._tapar(str(d.get('message') or tipo))}",
                               tipo in ("overloaded_error", "api_error", "timeout_error", "rate_limit_error"))
        if not cerrado:
            raise ConnectionError("la respuesta se cortó a la mitad")
        return [bloques[i] for i in sorted(bloques)], motivo, uso


class ClienteOpenAI(Cliente):
    """chat/completions: OpenAI, Gemini, LM Studio, Ollama, OpenRouter, DeepSeek, Groq, Mistral y otros compatibles."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.mensajes.append({"role": "system", "content": self.sistema})

    def _cabeceras(self):
        return {"Authorization": f"Bearer {self.clave}"} if self.clave else {}

    def usuario(self, texto):
        self.mensajes.append({"role": "user", "content": texto})

    def resultados(self, lista):
        imagenes = []
        for cid, texto, error, imagen in lista:
            self.mensajes.append({"role": "tool", "tool_call_id": cid,
                                  "content": ("ERROR: " if error else "") + (texto or "(sin salida)")})
            if imagen:
                imagenes.append({"type": "image_url", "image_url": {"url": f"data:{imagen[0]};base64,{imagen[1]}"}})
        if imagenes:  # un resultado de herramienta solo lleva texto: las imágenes van aparte, después de todos
            self.mensajes.append({"role": "user", "content": [
                {"type": "text", "text": "Las imágenes que pediste, en orden:"}] + imagenes})

    def _compactar(self):
        """Cambia por un renglón los resultados largos de herramientas, salvo los de las últimas respuestas. Solo si
        libera al menos la quinta parte: por menos, no compensa perder la caché."""
        if not self.max_contexto or self.contexto <= max(self.max_contexto, self._no_antes):
            return
        respuestas = [i for i, m in enumerate(self.mensajes) if m["role"] == "assistant"]
        limite = respuestas[-CONSERVA] if len(respuestas) > CONSERVA else 0
        llamadas = {c["id"]: c["function"] for m in self.mensajes for c in m.get("tool_calls") or []}
        cambios, libres = [], 0
        for i, m in enumerate(self.mensajes[:limite]):
            c = m.get("content")
            if m["role"] == "tool" and len(c) > 600:
                f = llamadas.get(m["tool_call_id"]) or {}
                nuevo = (f"[Resultado recortado para ahorrar contexto: {f.get('name')} {(f.get('arguments') or '')[:300]}. "
                         "Repite la llamada si lo necesitas.]"
                         + (f"\n{c[:40].splitlines()[0]}\n[…]\n{c[-300:]}" if f.get("name") == "comando" else ""))
            elif m["role"] == "user" and isinstance(c, list):
                nuevo = "[Aquí había imágenes; léelas de nuevo si las necesitas.]"
            else:
                continue
            cambios.append((i, nuevo))
            libres += len(json.dumps(c, ensure_ascii=False)) - len(nuevo)
        todo = len(json.dumps(self.mensajes, ensure_ascii=False)) or 1
        if libres < todo / 5:
            self._no_antes = self.contexto * 1.25
            return
        for i, nuevo in cambios:
            self.mensajes[i] = {**self.mensajes[i], "content": nuevo}
        queda = int(self.contexto * (1 - libres / todo))
        self.avisar(f"contexto recortado: {len(cambios)} resultados viejos, de {self.contexto:,} a unos {queda:,} tokens"
                    .replace(",", " "))
        self._no_antes = queda * 1.25

    def turno(self):
        self._compactar()
        cuerpo = {"model": self.modelo, "messages": self.mensajes,
                  "tools": [{"type": "function", "function": h} for h in self.herramientas]}
        if self.esfuerzo:
            cuerpo["reasoning_effort"] = self.esfuerzo
        if self.max_salida:
            cuerpo["max_completion_tokens" if self.p["proveedor"] == "openai" else "max_tokens"] = self.max_salida
        d = self._pedir("/chat/completions", cuerpo, self._leer)
        op = d["choices"][0]
        # Tal como llegó, salvo los campos vacíos: ahí vienen las firmas de razonamiento (Gemini, OpenRouter, DeepSeek).
        msg = {k: v for k, v in op["message"].items() if v is not None or k == "content"}
        t = Turno()
        if isinstance(msg.get("content"), str) and msg["content"].strip():
            t.textos.append(msg["content"])
        if not msg.get("tool_calls"):
            msg.pop("tool_calls", None)
        for i, c in enumerate(msg.get("tool_calls") or []):
            f = c.setdefault("function", {})
            if not c.get("id"):
                c["id"] = f"llamada_{len(self.mensajes)}_{i}"
            params = f.get("arguments")
            try:
                params = json.loads(params) if isinstance(params, str) and params.strip() else params or {}
            except ValueError:
                params = None
            if not isinstance(params, dict):
                params, f["arguments"] = None, "{}"
            t.llamadas.append((c["id"], f.get("name") or "", params))
        msg["role"] = "assistant"
        if t.textos or t.llamadas:
            self.mensajes.append(msg)
        u = d.get("usage") or {}
        entrada, total = u.get("prompt_tokens") or 0, u.get("total_tokens") or 0
        cache = min(entrada, (u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
        self.contexto = entrada
        self._anotar(entrada)
        # Gemini cuenta lo que pensó solo en el total.
        t.uso = {"input": entrada - cache, "output": max(u.get("completion_tokens") or 0, total - entrada),
                 "cache": {"read": cache}} if u else {}
        t.fin = {"length": "cortado", "content_filter": "rechazo"}.get(op.get("finish_reason"),
                                                                      "herramientas" if t.llamadas else "listo")
        return t

    def _leer(self, r):
        try:
            d = json.load(r)
        except ValueError:
            raise ErrorApi("error", f"{self.p['nombre']} no contestó JSON: revisa su «url» ({self.p['url']})")
        if not isinstance(d, dict) or not d.get("choices") or not d["choices"][0].get("message"):
            err = d.get("error") if isinstance(d, dict) else None
            msg = err.get("message") if isinstance(err, dict) else err
            raise ErrorApi("error", f"{self.p['nombre']}: {self._tapar(str(msg or 'respuesta vacía'))[:400]}")
        return d


def cliente(p, clave, modelo="", sistema="", herramientas=(), **k):
    return (ClienteAnthropic if p["protocolo"] == "anthropic" else ClienteOpenAI)(
        p, clave, modelo, sistema, list(herramientas), **k)
