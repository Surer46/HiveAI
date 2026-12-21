"""Falta de cuota: reconocerla en lo que dice una CLI y leer cuándo vuelve («try again in 2h», «resets at 3pm»).

También reconoce una sesión vencida, que se trata igual (ese ejecutor queda fuera) pero sin hora de vuelta.

Lo usa el supervisor para la emergencia por cuota (supervisor.py) y «flujo.cmd cuota» (comandos.py).
"""
import datetime
import re
import time


# Señales de falta de cuota en el estado o la respuesta de una CLI (Gemini/agy, Claude Code, OpenCode...).
RE_CUOTA = re.compile(r"quota|cuota|rate.?limit|\b429\b|usage limit|resource.?exhausted|credit balance|"
                      r"limit reached|límite de uso", re.I)


# Sesión vencida o sin iniciar: reintentar no lo arregla, solo el usuario iniciando sesión.
RE_SESION = re.compile(r"authentication[_ ]failed|failed to authenticate|not logged in|not authenticated|"
                       r"please (?:run )?/login|login (?:has )?expired|session (?:has )?expired|"
                       r"token (?:has )?expired|invalid (?:api key|authentication)|sesi[oó]n vencida", re.I)

SIN_SESION_S = 10 * 365 * 86400  # «hasta que el usuario inicie sesión»: sin hora de vuelta


def es_sin_sesion(status, texto=""):
    return (status or "").upper() != "SUCCESS" and bool(RE_SESION.search(texto or ""))


def es_sin_cuota(status, texto=""):
    status = (status or "").upper()
    if status == "SUCCESS":
        return False
    return status in ("CUOTA", "QUOTA", "RATE_LIMIT") or bool(RE_CUOTA.search(texto or ""))


# «Quota exceeded for metric: ..., limit: 20, model: gemini-helium»: un límite de un modelo, no de toda la cuenta.
RE_MODELO = re.compile(r"\bmodel:\s*([\w./:-]+)", re.I)


def modelo_del_limite(texto):
    """El modelo que nombra un error de cuota, o "" si es de toda la cuenta."""
    m = RE_MODELO.search(texto or "")
    return m.group(1).strip(".,;") if m else ""


def mismo_modelo(del_error, configurado):
    """¿Es el mismo modelo? Los nombres no coinciden letra por letra («gemini-helium» en el error, «gemini-4-helium»
    configurado): basta que las palabras del error estén todas en el configurado."""
    palabras = lambda x: set(re.findall(r"[a-z]+", (x or "").lower().rsplit("/", 1)[-1]))  # noqa: E731
    return bool(palabras(del_error)) and palabras(del_error) <= palabras(configurado)


RE_IMAGEN = re.compile(r"[\w./\\:-]+\.(?:png|jpe?g|gif|webp|bmp)\b", re.I)


_UNIDADES = {"h": 3600, "m": 60, "s": 1}


RE_ESPERA = re.compile(r"(?:retry|try again|reset\w*|available|disponible|reinicia\w*|vuelve)\D{0,25}?"
                       r"(?:in|after|en|dentro de)\s+((?:\d+(?:\.\d+)?\s*(?:hours?|hrs?|h|horas?|minutes?|mins?|m|"
                       r"minutos?|seconds?|secs?|s|segundos?)\b[\s,y and]*)+)", re.I)


RE_PARTE = re.compile(r"(\d+(?:\.\d+)?)\s*(h|m|s)", re.I)


RE_HORA = re.compile(r"(?:reset\w*|available|disponible|reinicia\w*)\D{0,15}?(?:at|a las|@)?\s*"
                     r"(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?(?!\s*(?:%|tokens|requests))", re.I)


RE_RETRY_AFTER = re.compile(r"retry[-_ ]after\D{0,5}(\d+)", re.I)


def hasta_de_cuota(texto, ahora=None):
    """Hasta cuándo (epoch) dura la falta de cuota según lo que dijo la CLI: «try again in 2h 15m», «resets at
    3pm», «retry-after: 120». None si no lo dice (el supervisor usa entonces «espera_cuota_min»)."""
    ahora = ahora or time.time()
    texto = texto or ""
    m = RE_RETRY_AFTER.search(texto)
    if m:
        return ahora + int(m.group(1))
    m = RE_ESPERA.search(texto)
    if m:
        seg = sum(float(n) * _UNIDADES[u.lower()] for n, u in RE_PARTE.findall(m.group(1)))
        if seg:
            return ahora + seg
    m = RE_HORA.search(texto)
    if m and (m.group(3) or m.group(2)):  # una hora de verdad («3pm», «15:30»), no un número suelto
        h, mi = int(m.group(1)), int(m.group(2) or 0)
        suf = (m.group(3) or "").lower().replace(".", "")
        if suf == "pm" and h < 12:
            h += 12
        elif suf == "am" and h == 12:
            h = 0
        if h < 24 and mi < 60:
            base = datetime.datetime.fromtimestamp(ahora)
            cuando = base.replace(hour=h, minute=mi, second=0, microsecond=0)
            if cuando.timestamp() <= ahora:
                cuando += datetime.timedelta(days=1)
            return cuando.timestamp()
    return None
