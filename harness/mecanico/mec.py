r"""«mec»: las órdenes propias de cada proyecto. El harness pone el motor; cada proyecto define las suyas en
<datos>/ajustes/mec.txt, y las llaman el orquestador, el mecánico y los ejecutores de IA que tengan permiso.

  godot = C:/Godot/godot_console.exe             variables: van arriba, antes del primer mec
  - falla si aparece: SCRIPT ERROR | Parse Error  opciones para todos (cada mec puede cambiarlas)

  mec importar:
  {godot} --headless --path port --import

  mec captura escena formato=16:9:               pide «escena»; «formato» tiene un valor por omisión
  - para: capturas de una escena
  - escena: aiz, cnz                              solo admite esos valores
  - turno: pantalla
  mec importar                                    otro mec, como un paso más
  - límite: 3                                     rige de aquí hacia abajo
  {godot} --path port --script captura.gd -- {escena} {formato}
  ? {godot} --version                             con «?», puede fallar sin parar lo demás

Opciones de todo el mec: para, turno (pantalla, pesado), protege, salida (corta, completa) y los valores admitidos de un dato.
Opciones de los pasos que siguen: carpeta (tarea, proyecto o una ruta), consola (cmd, bash, powershell), entorno (NOMBRE=valor),
límite (minutos) y falla si aparece (textos separados por « | »; «nada» la quita).

  mec                                la lista            mec captura aiz 4:3 [--completa]     lo corre
  mec captura aiz --ver              los pasos, sin correr nada
  mec registro <número> [--buscar TEXTO] [--desde N] [--renglones M]     la salida completa de una corrida

Quien llama solo da datos: nunca escribe el comando. Un dato con caracteres que la consola interpreta se rechaza.
"""
import argparse
import datetime
import io
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
import zipfile

from harness.comun import configuracion, memoria, rutas, tiempos, ui

ARCHIVO = os.path.join("ajustes", "mec.txt")
NOMBRE = r"[a-z0-9áéíóúñü_][\wáéíóúñü-]*"
RESERVADOS = {"registro", "lista", "ayuda"}
RE_CABECERA = re.compile(rf"mec\s+({NOMBRE})((?:\s+\S+)*?)\s*:\s*", re.I)
RE_VARIABLE = re.compile(rf"({NOMBRE}) = (.+)", re.I)
RE_HUECO = re.compile(rf"\{{\{{.*?\}}\}}|\{{({NOMBRE})\}}", re.I)
RE_LLAMADA = re.compile(r'(?:"?[^\s"&|<>;]*[\\/])?mec(?:\.exe)?"?(?:\s+([^&|<>;\r\n]*))?', re.I)
RE_DATO = re.compile(r"[\w ./\\:,+=-]{1,300}")  # nada de comillas, $, %, &, |, <, >, ^, ;, paréntesis ni saltos de renglón
CONSOLAS = ("cmd", "bash", "powershell")
TURNOS = ("pantalla", "pesado")
FINAL = 30  # renglones que se ven de un paso que falló
MAX_RENGLON = 300
CODIGO_SIN_TURNO = 3


class ErrorMec(ValueError):
    pass


# ----------------------------------------------------------------------------------------------- leer mec.txt
class Mec:
    def __init__(self, nombre, renglon, params=()):
        self.nombre, self.renglon, self.params = nombre, renglon, list(params)  # [(nombre, por omisión o None)]
        self.para, self.turnos, self.protege, self.completa, self.valores, self.pasos = "", [], [], False, {}, []

    def firma(self):
        return " ".join([self.nombre] + [p if d is None else f"[{p}={d}]" for p, d in self.params])


class Libro:
    """Las órdenes de un proyecto. `errores`: [(renglón, mec o "", texto)]; un mec con errores no se corre, los demás sí."""

    def __init__(self):
        self.mecs, self.variables, self.errores = {}, {}, []

    def error(self, renglon, texto, nombre=""):
        self.errores.append((renglon, nombre, texto))

    def de(self, nombre):
        """Errores que impiden correr ese mec: los suyos, los de los que llama y los generales."""
        vistos, pila = set(), [nombre]
        while pila:
            x = pila.pop()
            if x in vistos or x not in self.mecs:
                continue
            vistos.add(x)
            pila += [_llamada(p["texto"])[0] for p in self.mecs[x].pasos if _llamada(p["texto"])]
        return [(r, t) for r, n, t in self.errores if not n or n in vistos]


def _clave(k):
    k = " ".join(k.lower().split())
    return {"limite": "límite", "para qué": "para", "para que": "para", "turnos": "turno"}.get(k, k)


def _partir(texto):
    """Los datos de una llamada, respetando las comillas dobles (sin otra interpretación: \\ es una letra más)."""
    return [a if a is not None and x.startswith('"') else x
            for x, a in ((m.group(0), m.group(1)) for m in re.finditer(r'"([^"]*)"|[^\s"]+', texto))]


def _llamada(paso):
    """[nombre, dato...] si ese paso es solo una llamada a otro mec; si no, None."""
    m = re.fullmatch(r"mec\s+(.+)", paso.strip(), re.I)
    partes = _partir(m.group(1)) if m and not re.search(r"[&|<>;]", m.group(1)) else None
    return [partes[0].lower()] + partes[1:] if partes else None


def leer(datos, recetas=None):
    try:
        with open(os.path.join(datos, ARCHIVO), encoding="utf-8-sig") as f:
            texto = f.read()
    except FileNotFoundError:
        texto = ""
    except (OSError, UnicodeDecodeError) as e:
        libro = Libro()
        libro.error(0, f"no se puede leer ({e}); guárdalo como UTF-8")
        return libro
    return interpretar(texto, recetas)


def interpretar(texto, recetas=None):
    libro, actual = Libro(), None
    base = {"carpeta": "tarea", "consola": "cmd", "entorno": {}, "limite": None, "fallas": []}
    comunes = {"turnos": [], "protege": [], "completa": False}
    ajustes = dict(base)
    for n, crudo in enumerate(texto.splitlines(), 1):
        x = crudo.strip()
        if not x or x.startswith("#"):
            continue
        cab = RE_CABECERA.fullmatch(x)
        if cab:
            nombre = cab.group(1).lower()
            actual = Mec(nombre, n)
            actual.turnos, actual.protege, actual.completa = list(comunes["turnos"]), list(comunes["protege"]), comunes["completa"]
            ajustes = dict(base, entorno=dict(base["entorno"]))
            if nombre in RESERVADOS:
                libro.error(n, f"«{nombre}» es una palabra de mec: usa otro nombre", nombre)
            if nombre in libro.mecs:
                libro.error(n, f"«mec {nombre}» ya está en el renglón {libro.mecs[nombre].renglon}", nombre)
            for p in cab.group(2).split():
                k, igual, v = p.partition("=")
                if not re.fullmatch(NOMBRE, k, re.I):
                    libro.error(n, f"«{k}» no sirve como nombre de un dato", nombre)
                elif k.lower() in dict(actual.params):
                    libro.error(n, f"el dato «{k}» está dos veces", nombre)
                elif not igual and any(d is not None for _, d in actual.params):
                    libro.error(n, f"«{k}» no tiene valor por omisión: va antes de los que sí", nombre)
                else:
                    actual.params.append((k.lower(), v if igual else None))
            libro.mecs[nombre] = actual
            continue
        quien = actual.nombre if actual else ""
        if x.startswith("- "):
            k, dos, v = x[2:].partition(":")
            k, v = _clave(k), v.strip()
            try:
                if not dos:
                    raise ErrorMec("una opción se escribe «- nombre: valor»")
                _opcion(k, v, ajustes if actual else base, comunes, actual)
            except ErrorMec as e:
                libro.error(n, str(e), quien)
            continue
        var = RE_VARIABLE.fullmatch(x)
        if var:
            k = var.group(1).lower()
            if actual:
                libro.error(n, f"las variables («{k} = …») van arriba, antes del primer mec", quien)
            elif k in ("carpeta", "proyecto", "datos"):
                libro.error(n, f"«{k}» ya la pone el harness: usa otro nombre")
            else:
                faltan = [h for h in _huecos(var.group(2)) if h not in libro.variables]
                if faltan:
                    libro.error(n, f"«{{{faltan[0]}}}» no está definida antes de este renglón")
                libro.variables[k] = _poner(var.group(2), libro.variables)
            continue
        if re.match(r"mec\s", x, re.I) and x.endswith(":"):
            libro.error(n, f"no entiendo «{x[:60]}»: es «mec nombre dato otro=valor:»", quien)
            continue
        if not actual:
            libro.error(n, f"«{x[:60]}» no está dentro de ningún mec")
            continue
        puede = x.startswith("?")
        paso = x[1:].strip() if puede else x
        if paso:
            actual.pasos.append({**ajustes, "entorno": dict(ajustes["entorno"]), "texto": paso, "puede": puede, "renglon": n})
    for nombre, r in (recetas or {}).items():  # las recetas de config.json también se llaman así
        pasos = r if isinstance(r, list) else (r or {}).get("pasos") or []
        if nombre.lower() not in libro.mecs and re.fullmatch(NOMBRE, nombre, re.I):
            m = libro.mecs[nombre.lower()] = Mec(nombre.lower(), 0)
            m.para, m.receta = "receta de config.json", True
            m.pasos = [{**base, "texto": str(p), "puede": False, "renglon": 0} for p in pasos]
    _comprobar(libro)
    return libro


def _lista(v, sep):
    return [x.strip() for x in v.split(sep) if x.strip()]


def _opcion(k, v, ajustes, comunes, actual):
    destino = actual if actual else None
    if k in ("turno", "protege", "salida"):
        if k == "turno":
            xs = [] if v.lower() == "nada" else [t.lower() for t in _lista(v, ",")]
            raro = next((t for t in xs if t not in TURNOS), None)
            if raro:
                raise ErrorMec(f"no conozco el turno «{raro}» (hay: {', '.join(TURNOS)})")
            campo, valor = "turnos", sorted(set(xs))
        elif k == "protege":
            campo, valor = "protege", [] if v.lower() == "nada" else _lista(v, ",")
        else:
            if v.lower() not in ("corta", "completa"):
                raise ErrorMec("«salida» es corta o completa")
            campo, valor = "completa", v.lower() == "completa"
        if destino is None:
            comunes[campo] = valor
        else:
            setattr(destino, campo, valor)
    elif k == "carpeta":
        if not v:
            raise ErrorMec("«carpeta» es tarea, proyecto o una ruta")
        ajustes["carpeta"] = v
    elif k == "consola":
        if v.lower() not in CONSOLAS:
            raise ErrorMec(f"no conozco la consola «{v}» (hay: {', '.join(CONSOLAS)})")
        ajustes["consola"] = v.lower()
    elif k == "entorno":
        nombre, igual, valor = v.partition("=")
        if not igual or not re.fullmatch(r"[A-Za-z_]\w*", nombre.strip()):
            raise ErrorMec("«entorno» se escribe NOMBRE=valor, una por renglón")
        ajustes["entorno"] = {**ajustes["entorno"], nombre.strip(): valor.strip()}
    elif k == "límite":
        try:
            minutos = float(v.lower().removesuffix("min").strip().replace(",", "."))
        except ValueError:
            minutos = -1
        if not 0 <= minutos < 100000:
            raise ErrorMec("«límite» son minutos (0 = sin límite)")
        ajustes["limite"] = minutos
    elif k == "falla si aparece":
        ajustes["fallas"] = [] if v.lower() in ("", "nada") else _lista(v, "|")
    elif actual and k == "para":
        actual.para = v
    elif actual and k in dict(actual.params):
        actual.valores[k] = _lista(v, ",")
    else:
        raise ErrorMec(f"no conozco la opción «{k}»")


def _huecos(texto):
    return [m.group(1).lower() for m in RE_HUECO.finditer(texto) if m.group(1)]


def _poner(texto, valores, revisar=None):
    """Cambia cada {nombre} por su valor; {{x}} queda como {x}. `revisar(nombre, valor, posición)` puede negarse."""
    def cambio(m):
        if not m.group(1):
            return m.group(0)[1:-1]
        k = m.group(1).lower()
        if k not in valores:
            return m.group(0)
        if revisar:
            revisar(k, valores[k], m.start())
        return valores[k]
    return RE_HUECO.sub(cambio, texto)


def _comprobar(libro):
    fijas = {*libro.variables, "carpeta", "proyecto", "datos"}
    for m in list(libro.mecs.values()):
        datos = dict(m.params)
        for p in datos:
            if p in fijas:
                libro.error(m.renglon, f"el dato «{p}» se llama igual que una variable", m.nombre)
        for p, v in datos.items():
            if v is not None and p in m.valores and v not in m.valores[p]:
                libro.error(m.renglon, f"«{v}» no está entre los valores admitidos de «{p}»", m.nombre)
        if not m.pasos:
            libro.error(m.renglon, "no tiene ningún paso", m.nombre)
        for p in m.pasos:
            if not getattr(m, "receta", False):
                for h in _huecos(p["texto"]):
                    if h not in fijas and h not in datos:
                        libro.error(p["renglon"], f"«{{{h}}}» no es una variable ni un dato de este mec (si es texto, escribe "
                                                  f"{{{{{h}}}}})", m.nombre)
            for h in [h for x in (p["carpeta"], *p["entorno"].values()) for h in _huecos(x)]:
                if h not in fijas:
                    libro.error(p["renglon"], f"«{{{h}}}» no es una variable (en carpeta y entorno no van datos)", m.nombre)
            otra = _llamada(p["texto"])
            if otra:
                if otra[0] not in libro.mecs:
                    libro.error(p["renglon"], f"no existe «mec {otra[0]}»", m.nombre)
                else:
                    try:
                        _emparejar(libro.mecs[otra[0]], otra[1:])
                    except ErrorMec as e:
                        libro.error(p["renglon"], str(e), m.nombre)

    def circulo(nombre, camino):
        for p in libro.mecs[nombre].pasos:
            otra = _llamada(p["texto"])
            if not otra or otra[0] not in libro.mecs:
                continue
            if otra[0] == camino[0]:
                return camino + [otra[0]]
            if otra[0] not in camino:
                r = circulo(otra[0], camino + [otra[0]])
                if r:
                    return r
        return None
    for nombre, m in libro.mecs.items():
        r = circulo(nombre, [nombre])
        if r:
            libro.error(m.renglon, "se llama a sí mismo: " + " → ".join(r), nombre)


# ----------------------------------------------------------------------------------------------- datos y pasos
def _emparejar(m, datos):
    """{dato: valor}. Acepta por orden o «nombre=valor»."""
    out, sueltos, nombres = {}, [], [p for p, _ in m.params]
    for x in datos:
        k, igual, v = x.partition("=")
        if igual and k.lower() in nombres:
            if k.lower() in out:
                raise ErrorMec(f"«{k}» está dos veces")
            out[k.lower()] = v
        else:
            sueltos.append(x)
    libres = [p for p in nombres if p not in out]
    if len(sueltos) > len(libres):
        raise ErrorMec(f"sobra «{sueltos[len(libres)]}»: es «mec {m.firma()}»")
    out.update(zip(libres, sueltos))
    for p, omision in m.params:
        if p not in out:
            if omision is None:
                raise ErrorMec(f"falta «{p}»: es «mec {m.firma()}»" + (f" ({p}: {', '.join(m.valores[p])})" if m.valores.get(p) else ""))
            out[p] = omision
    return out


def _dato(m, p, v, raiz):
    """Un dato de quien llama: que no pueda ser otra cosa que un dato."""
    if m.valores.get(p):
        if v not in m.valores[p]:
            raise ErrorMec(f"«{p}» no admite «{v}» (admite: {', '.join(m.valores[p])})")
        return
    if not RE_DATO.fullmatch(v):
        raro = next((c for c in v if not RE_DATO.fullmatch(c)), "")
        raise ErrorMec(f"«{p}» no admite {f'«{raro}»' if raro.strip() else 'ese texto'}: solo letras, números, espacios y . / \\ : , + = _ -"
                       if v else f"«{p}» está vacío")
    if v.endswith("\\") or v != v.strip():
        raise ErrorMec(f"«{p}» no puede empezar o terminar con un espacio, ni terminar en \\")
    if v.startswith("-") and not re.fullmatch(r"-\d+([.,]\d+)?", v):
        raise ErrorMec(f"«{p}» no puede empezar con «-»: parecería una opción del programa")
    if ".." in re.split(r"[\\/ =:,]+", v):
        raise ErrorMec(f"«{p}» no puede salir de la carpeta con «..»")
    if re.match(r"[A-Za-z]:|[\\/]", v):
        try:
            dentro = os.path.normcase(os.path.commonpath([os.path.realpath(v), os.path.realpath(raiz)])) \
                == os.path.normcase(os.path.realpath(raiz))
        except ValueError:
            dentro = False
        if not dentro:
            raise ErrorMec(f"«{p}» es una ruta de fuera de {raiz}: usa una relativa")


def _entre_comillas(texto, hasta, consola):
    abierta = ""
    for c in texto[:hasta]:
        if abierta:
            abierta = "" if c == abierta else abierta
        elif c == '"' or (c == "'" and consola != "cmd"):
            abierta = c
    return bool(abierta)


def armar(libro, nombre, datos, sitio, confiable=False):
    """(Mec, pasos listos) con todo en su lugar. `sitio`: {"carpeta", "proyecto", "datos"}. ErrorMec si algo no sirve."""
    m = libro.mecs.get(nombre.lower())
    if not m:
        raise ErrorMec(f"no hay «mec {nombre}» (hay: {', '.join(sorted(libro.mecs)) or 'ninguno; se definen en ' + ARCHIVO})")
    malos = libro.de(m.nombre)
    if malos and not confiable:
        raise ErrorMec(f"{ARCHIVO.replace(os.sep, '/')} tiene errores: " + "; ".join(f"renglón {r}: {t}" for r, t in malos[:3]))
    valores = _emparejar(m, datos)
    if not confiable:
        for (p, omision), v in zip(m.params, (valores[p] for p, _ in m.params)):
            if v != omision:
                _dato(m, p, v, sitio["carpeta"])
    todos = {**libro.variables, **sitio, **valores}
    pasos, turnos, protege = [], set(m.turnos), list(m.protege)
    for p in m.pasos:
        if getattr(m, "receta", False):
            texto = p["texto"]
        else:
            def revisar(k, v, donde, p=p):
                if k not in libro.variables and " " in v and not _entre_comillas(p["texto"], donde, p["consola"]):
                    raise ErrorMec(f"«{k}» tiene espacios («{v}») y en el renglón {p['renglon']} no está entre comillas")
            texto = _poner(p["texto"], todos, revisar)
        otra = _llamada(texto)
        if otra:
            sub, suyos = armar(libro, otra[0], otra[1:], sitio, confiable=True)
            for x in suyos:
                x["puede"] = x["puede"] or p["puede"]
                x["de"] = sub.nombre if not x["de"] else x["de"]
            pasos += suyos
            turnos |= set(sub.turnos_todos)
            protege += sub.protege_todos
            continue
        carpeta = _poner(p["carpeta"], todos).replace("\\", "/")
        raiz, _, resto = carpeta.partition("/")
        if raiz.lower() in ("tarea", "proyecto"):
            carpeta = os.path.join(sitio["carpeta" if raiz.lower() == "tarea" else "proyecto"], resto)
        elif not os.path.isabs(carpeta):
            carpeta = os.path.join(sitio["carpeta"], carpeta)
        pasos.append({"texto": texto, "puede": p["puede"], "consola": p["consola"], "carpeta": os.path.normpath(carpeta), "de": "",
                      "entorno": {k: _poner(v, todos) for k, v in p["entorno"].items()}, "limite": p["limite"], "fallas": p["fallas"]})
    copia = Mec(m.nombre, m.renglon, m.params)
    copia.para, copia.completa, copia.turnos_todos, copia.protege_todos = m.para, m.completa, sorted(turnos), list(dict.fromkeys(protege))
    return copia, pasos


def comprobar_pasos(cfg, pasos):
    """Las llamadas a mec de una tarea de comando, revisadas al encolarla: un nombre o un dato que falta se dice ahí."""
    suyos = [x for x in (_llamada(p) for p in pasos) if x]
    if suyos:
        repo = os.path.abspath(cfg.get("repo") or ".")
        libro = leer(ui.DATOS, cfg.get("recetas"))
        for x in suyos:
            armar(libro, x[0], [y for y in x[1:] if y != "--completa"], {"carpeta": repo, "proyecto": repo, "datos": ui.DATOS})


def es_mec(cfg, nombre):
    return bool(nombre.split()) and nombre.split()[0].lower() in leer(ui.DATOS).mecs


# ----------------------------------------------------------------------------------------------- quién puede
def _del_ejecutor(cfg, quien):
    return next((e for e in (cfg.get("supervisor") or {}).get("ejecutores") or [] if e.get("nombre") == quien), None)


def lista_de(conf):
    """Los que puede usar ese ejecutor («mec» de su archivo): True = todos; si no, un conjunto de nombres."""
    v = (conf or {}).get("mec")
    if v is True:
        return True
    xs = re.split(r"[,\s]+", v) if isinstance(v, str) else v if isinstance(v, list) else []
    xs = {str(x).strip().lower() for x in xs if str(x).strip()}
    return True if xs & {"todas", "todos", "*"} else xs


def permitidos(cfg, libro, quien):
    """Los nombres que puede correr `quien` ("" = el orquestador o tú; el mecánico, también todos)."""
    if not quien:
        return set(libro.mecs)
    e = _del_ejecutor(cfg, quien)
    if (e or {}).get("cli") == "mecanico" or (not e and quien == "Mecánico"):
        return set(libro.mecs)
    xs = lista_de(configuracion.conf_de(cfg, (e or {}).get("cli", ""), quien))
    return set(libro.mecs) if xs is True else xs & set(libro.mecs)


def con_permisos(conf, cli):
    """La configuración de ese ejecutor con sus mec entre los comandos permitidos, en la forma de su CLI. No toca los demás."""
    xs = lista_de(conf)
    if not xs:
        return conf
    formas = ["mec", "mec *"] if xs is True else ["mec", "mec registro *"] + [y for x in sorted(xs) for y in (f"mec {x}", f"mec {x} *")]
    if cli == "claude":
        formas = [f"{h}({x})" for h in ("Bash", "PowerShell") for x in formas]
    return {**conf, "permitidos": list(conf.get("permitidos") or []) + formas}


def para_encargo(cfg, datos, quien):
    """Lo que se le dice a un ejecutor de IA sobre los mec que puede usar, o ""."""
    libro = leer(datos, cfg.get("recetas"))
    out = []
    for n in sorted(permitidos(cfg, libro, quien)):
        m = libro.mecs[n]
        if libro.de(n):
            continue
        t = tope(cfg, quien, f"mec {n} " + " ".join("x" for p, d in m.params if d is None), datos)
        out.append(f"- mec {m.firma()}" + (f": {m.para}" if m.para else "")
                   + "".join(f" · {p}: {', '.join(v)}" for p, v in m.valores.items())
                   + (f" · hasta {t:.0f} min contando la espera de su turno: dale ese tiempo a tu herramienta" if t and t > 2 else ""))
    return ("Órdenes de este proyecto: córrelas tal cual en tu consola, una por llamada, en vez de escribir a mano esos comandos. Dicen "
            "OK o FALLÓ; la salida completa se lee con «mec registro <número>» («--buscar TEXTO»).\n" + "\n".join(out)) if out else ""


# ----------------------------------------------------------------------------------------------- límites
def es_llamada(comando):
    """¿Ese comando de consola es solo una llamada a mec? (con otra cosa al lado, no: lo otro también puede colgarse)."""
    return bool(RE_LLAMADA.fullmatch(str(comando).strip()))


def limite_de(cfg, quien, paso):
    if paso["limite"] is not None:
        return paso["limite"]
    e = _del_ejecutor(cfg, quien) or {}
    if quien and (e.get("cli") == "mecanico" or (not e and quien == "Mecánico")):
        return tiempos.tiempo(cfg, "mecanico.max_min_paso")
    return tiempos.limite_comando(cfg, quien, paso["texto"])


def tope(cfg, quien, comando, datos=None):
    """Minutos que puede durar esa llamada entera (sus pasos y la espera del turno), para el guardián de comandos colgados: cada
    paso ya lo corta mec. 0 = sin límite; None = no es una llamada a un mec que se pueda correr."""
    m = RE_LLAMADA.fullmatch(str(comando).strip())
    partes = _partir(m.group(1) or "") if m else []
    if not partes:
        return None
    libro = leer(datos or ui.DATOS, cfg.get("recetas"))
    if partes[0].lower() not in libro.mecs:
        return None
    sueltos = [x for x in partes[1:] if x not in ("--completa", "--ver")]
    sitio = {"carpeta": ui.DATOS, "proyecto": ui.DATOS, "datos": ui.DATOS}
    try:
        mec, pasos = armar(libro, partes[0], sueltos, sitio, confiable=True)
    except (ErrorMec, RecursionError):
        return None
    xs = [limite_de(cfg, quien, p) for p in pasos]
    espera = tiempos.tiempo(cfg, "verificacion.max_min_espera") if mec.turnos_todos else 0
    if not all(xs) or (mec.turnos_todos and not espera):
        return 0
    return sum(xs) + espera * len(mec.turnos_todos) + 1


# ----------------------------------------------------------------------------------------------- correr
def _git(carpeta, *args):
    try:
        r = subprocess.run(["git", "-C", carpeta, *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 else None


def sitio_de(cfg):
    """Dónde corre: la copia de la tarea si lo llama un ejecutor; si no, la carpeta de git donde estás, si es del proyecto."""
    repo = os.path.abspath(cfg.get("repo") or os.getcwd())
    carpeta = os.environ.get("FLUJO_CARPETA") or ""
    if not carpeta:
        comun = lambda c: os.path.normcase(os.path.realpath(os.path.join(c, (_git(c, "rev-parse", "--git-common-dir") or "?").strip())))  # noqa: E731
        aqui = (_git(os.getcwd(), "rev-parse", "--show-toplevel") or "").strip()
        carpeta = aqui if aqui and comun(aqui) == comun(repo) else repo
    return {"carpeta": os.path.abspath(carpeta), "proyecto": repo, "datos": ui.DATOS}


def cambiados(sitio, protege):
    """De los guiones protegidos, los que esa copia de trabajo cambió desde que salió de la rama del proyecto."""
    if not protege or os.path.normcase(os.path.realpath(sitio["carpeta"])) == os.path.normcase(os.path.realpath(sitio["proyecto"])):
        return []
    from harness.nucleo.publicar import config_publicar
    c, pub = sitio["carpeta"], config_publicar(ui.load_config())
    # Lo publicado y tu rama local pueden ir a distinto paso: solo cuenta lo que cambió respecto de las dos.
    bases = {(_git(c, "merge-base", "HEAD", r) or "").strip() for r in
             ((_git(sitio["proyecto"], "rev-parse", "HEAD") or "HEAD").strip(), pub["rama"], f"{pub['remoto']}/{pub['rama']}")} - {""}
    xs = None
    for b in bases or {"HEAD"}:
        suyos = set((_git(c, "-c", "core.quotepath=off", "diff", "--name-only", b, "--", *protege) or "").splitlines())
        xs = suyos if xs is None else xs & suyos
    return sorted(xs | set((_git(c, "-c", "core.quotepath=off", "ls-files", "--others", "--", *protege) or "").splitlines()))


def _bash():
    propio = (ui.load_config().get("mecanico") or {}).get("bash")
    if propio:
        return propio
    if os.name != "nt":
        return shutil.which("bash")
    git = shutil.which("git")  # el bash de Windows (System32) es el de WSL: no ve estas carpetas igual
    d = os.path.dirname(os.path.abspath(git)) if git else ""
    for _ in range(3):
        d = os.path.dirname(d) if d else ""
        if d and os.path.isfile(os.path.join(d, "bin", "bash.exe")):
            return os.path.join(d, "bin", "bash.exe")
    return None


def _orden(paso):
    """(argumentos de Popen, ¿por la consola del sistema?)."""
    if paso["consola"] == "bash":
        exe = _bash()
        if not exe:
            raise OSError("no se encontró Git Bash («mecanico.bash» en la configuración dice dónde está)")
        return [exe, "-c", paso["texto"]], False
    if paso["consola"] == "powershell":
        return ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
                "[Console]::OutputEncoding=[Text.Encoding]::UTF8; $ErrorActionPreference='Stop'\n" + paso["texto"]
                + "\nif (-not $?) { if ($LASTEXITCODE) { exit $LASTEXITCODE }; exit 1 }"], False
    return paso["texto"], True


def _esperar_turnos(cfg, turnos, nombre, decir):
    """Toma los turnos en orden fijo. Devuelve (lo tomado, por qué no se pudo)."""
    from harness.verificacion import verificar
    from harness.verificacion.fila import Fila
    tomados = []
    try:
        for t in turnos:
            candado = (cfg.get("verificacion") or {}).get("candado") if t == "pesado" else ""  # el mismo de la suite
            candado = candado or os.path.join(ui.DATOS, "estado", f"mec-{t}.lock")
            os.makedirs(os.path.dirname(candado), exist_ok=True)
            fila, t0, limite, avisado = Fila(candado, f"mec {nombre}"), time.time(), 0, False
            tomados.append(fila)
            while True:
                motivo = fila.antes() or verificar.ocupado({"candado": candado}) \
                    or (memoria.falta(ui.load_config(), para_pruebas=True) if t == "pesado" else "")
                if not motivo and fila.tomar():
                    break
                if not avisado:
                    decir(f"Esperando turno ({t}): {motivo or 'candado'}")
                    avisado = True
                limite = tiempos.vivo("verificacion.max_min_espera", limite)
                if limite and time.time() - t0 > limite * 60:
                    raise ErrorMec(f"no hubo turno en {limite:g} min ({t}): {motivo or 'candado'}")
                time.sleep(2)
    except ErrorMec as e:
        for f in tomados:
            f.soltar()
        return [], str(e)
    except BaseException:
        for f in tomados:
            f.soltar()
        raise
    return tomados, ""


def _correr_paso(cfg, quien, paso, sal, env):
    """(código, motivo del corte o "", segundos, salida)."""
    t0, limite, corte, desde = time.time(), limite_de(cfg, quien, paso), "", sal.tell()
    try:
        orden, consola = _orden(paso)
        proc = subprocess.Popen(orden, shell=consola, cwd=paso["carpeta"], env={**env, **paso["entorno"]}, stdin=subprocess.DEVNULL,
                                stdout=sal, stderr=subprocess.STDOUT)
    except OSError as e:
        return 127, f"no se pudo abrir: {e}", 0.0, ""
    try:
        while True:
            try:
                proc.wait(1 if time.time() - t0 > 2 else 0.1)
                break
            except subprocess.TimeoutExpired:
                if limite and time.time() - t0 > limite * 60:
                    corte = f"cortado: pasó de {limite:g} min"
                    ui.matar_arbol(proc)
                    proc.wait()
                    break
    except BaseException:
        ui.matar_arbol(proc)
        raise
    sal.seek(0, os.SEEK_END)
    with open(sal.name, "rb") as f:
        f.seek(desde)
        texto = f.read().decode("utf-8", "replace").replace("\r\n", "\n")
    return proc.returncode or (1 if corte else 0), corte, time.time() - t0, texto


def _corto(x, n=MAX_RENGLON):
    return x if len(x) <= n else x[:n - 1] + "…"


def correr(cfg, mec, pasos, sitio, quien="", completa=False, decir=None):
    """Corre los pasos en orden y dice cómo fue. Devuelve el código de salida."""
    decir = decir or (lambda x: print(x, flush=True))
    completa = completa or mec.completa
    from harness.nucleo.tareas import revisar_pasos
    malo = revisar_pasos(cfg, [p["texto"] for p in pasos])
    if malo:
        raise ErrorMec(f"un paso no está permitido para el mecánico («mecanico.prohibidos»): «{malo}»")
    ya = {x for x in os.environ.get("FLUJO_MEC_TURNOS", "").split(",") if x}  # lo llamó quien ya tiene ese turno
    cambio = cambiados(sitio, mec.protege_todos)
    if cambio:
        aviso = f"mec {mec.nombre}: esta tarea cambió guiones protegidos que usa ({', '.join(cambio[:5])}): su resultado hay que revisarlo"
        decir(f"⚠ {aviso}")
        if os.environ.get("FLUJO_MEC_AVISOS"):
            with open(os.environ["FLUJO_MEC_AVISOS"], "a", encoding="utf-8") as f:
                f.write(json.dumps(aviso, ensure_ascii=False) + "\n")
    tomados, no = _esperar_turnos(cfg, [t for t in mec.turnos_todos if t not in ya], mec.nombre, decir)
    if no:
        decir(f"SIN TURNO · mec {mec.nombre} · no se corrió nada: {no}")
        return CODIGO_SIN_TURNO
    carpeta = os.path.join(ui.DATOS, "logs", "mec")
    os.makedirs(carpeta, exist_ok=True)
    numero = f"{datetime.datetime.now():%m%d-%H%M%S}-{os.getpid()}"
    ruta = os.path.join(carpeta, f"{numero}.txt")
    env = dict(os.environ, FLUJO_MEC_TURNOS=",".join(sorted(ya | set(mec.turnos_todos))))
    extra = [os.path.expandvars(p) for p in (cfg.get("verificacion") or {}).get("path_extra") or []]
    env["PATH"] = os.pathsep.join(extra + [env.get("PATH", "")])
    t0, permitidos_, fallo = time.time(), [], None
    try:
        with open(ruta, "w+b") as sal:
            def anotar(x):
                sal.write((x + "\n").encode("utf-8"))
                sal.flush()
            anotar(f"mec {mec.nombre} · {datetime.datetime.now():%Y-%m-%d %H:%M:%S}" + (f" · {quien}" if quien else ""))
            for i, p in enumerate(pasos, 1):
                anotar(f"\n$ [{i}/{len(pasos)}] {p['texto']}   ({p['consola']} · {p['carpeta']})")
                codigo, corte, seg, texto = _correr_paso(cfg, quien, p, sal, env)
                hallado = next((x for x in p["fallas"] if x in texto), "")
                sin_memoria = memoria.fue_por_memoria(codigo, texto)
                anotar(f"\n[código {codigo} · {seg:.1f} s{' · ' + corte if corte else ''}{f' · apareció «{hallado}»' if hallado else ''}]")
                mal = bool(codigo or hallado)
                motivo = corte or ("la PC se quedó sin memoria (out of memory)" if sin_memoria else f"código {codigo}" if codigo else
                                   f"terminó bien, pero apareció «{hallado}»" if hallado else "")
                decir(f"  {'✔' if not mal else '○' if p['puede'] else '✖'} {i}/{len(pasos)} {f'({p['de']}) ' if p['de'] else ''}"
                      f"{_corto(p['texto'], 110)} · {seg:.1f} s{' · ' + motivo if mal else ''}")
                if completa and texto.strip():
                    decir(texto.rstrip())
                if mal and p["puede"]:
                    permitidos_.append(i)
                elif mal:
                    fallo = (i, motivo, texto, hallado)
                    break
    finally:
        for f in tomados:
            f.soltar()
    total = f"{time.time() - t0:.1f} s"
    if fallo:
        i, motivo, texto, hallado = fallo
        renglones = [_corto(x) for x in texto.splitlines() if x.strip()]
        if not completa and renglones:
            if hallado:
                decir(f"--- donde apareció «{hallado}»:")
                for x in [x for x in renglones if hallado in x][:5]:
                    decir(x)
            decir(f"--- últimos {min(FINAL, len(renglones))} de {len(renglones)} renglones del paso {i}:")
            decir("\n".join(renglones[-FINAL:]))
        decir(f"FALLÓ · mec {mec.nombre} · paso {i} de {len(pasos)}: {motivo} · {total}"
              + (f" · {len(pasos) - i} paso(s) sin correr" if i < len(pasos) else ""))
    elif permitidos_:
        n = len(permitidos_)
        decir(f"OK, con {n} fallo{'s' if n > 1 else ''} permitido{'s' if n > 1 else ''}: paso{'s' if n > 1 else ''} "
              f"{', '.join(map(str, permitidos_))} · mec {mec.nombre} · {len(pasos)} pasos · {total}")
    else:
        decir(f"OK · mec {mec.nombre} · {len(pasos)} paso{'s' if len(pasos) > 1 else ''} · {total}")
    decir(f"Salida completa: mec registro {numero} · {ruta}")
    return 1 if fallo else 0


# ----------------------------------------------------------------------------------------------- «mec» como comando
def lanzador(datos=None):
    """La carpeta con el programa «mec» para el PATH de un turno. Es un .exe pequeño y no un .cmd: cmd.exe volvería a interpretar
    los datos («a&otra-cosa») antes de que mec pudiera rechazarlos."""
    carpeta = os.path.join(datos or ui.DATOS, "estado", "bin")
    os.makedirs(carpeta, exist_ok=True)
    codigo = (f"import sys\nsys.path.insert(0, {rutas.RAIZ!r})\nfrom harness.mecanico.mec import main\nsys.exit(main(sys.argv[1:]))\n")
    exe = b""
    if os.name == "nt":
        try:
            import pip._vendor.distlib as distlib
            arq = "t64-arm.exe" if platform.machine().upper() == "ARM64" else "t64.exe" if sys.maxsize > 2**32 else "t32.exe"
            with open(os.path.join(os.path.dirname(distlib.__file__), arq), "rb") as f:
                exe = f.read()
        except (ImportError, OSError):
            pass
    if exe:
        zona = io.BytesIO()
        with zipfile.ZipFile(zona, "w") as z:
            z.writestr(zipfile.ZipInfo("__main__.py", (2026, 1, 1, 0, 0, 0)), codigo)
        archivos = {"mec.exe": exe + f'#!"{sys.executable}"\n'.encode("utf-8") + zona.getvalue()}
    else:  # sin pip: para bash y para PowerShell
        with open(os.path.join(carpeta, "mec_main.py"), "w", encoding="utf-8") as f:
            f.write(codigo)
        archivos = {"mec": f'#!/bin/sh\nexec "{sys.executable.replace(os.sep, "/")}" "$(dirname "$0")/mec_main.py" "$@"\n'.encode("utf-8"),
                    "mec.ps1": f'& "{sys.executable}" "$PSScriptRoot\\mec_main.py" @args\nexit $LASTEXITCODE\n'.encode("utf-8-sig")}
    for nombre, contenido in archivos.items():
        ruta = os.path.join(carpeta, nombre)
        try:
            with open(ruta, "rb") as f:
                if f.read() == contenido:
                    continue
        except OSError:
            pass
        try:
            with open(f"{ruta}.{os.getpid()}", "wb") as f:
                f.write(contenido)
            if os.name != "nt":
                os.chmod(f.name, 0o755)
            os.replace(f.name, ruta)
        except OSError:  # otro turno lo está usando: el que hay sirve
            try:
                os.remove(f"{ruta}.{os.getpid()}")
            except OSError:
                pass
    return carpeta


def con_lanzador(env, datos=None):
    env["PATH"] = lanzador(datos) + os.pathsep + env.get("PATH", "")
    return env


def registro(args):
    ap = argparse.ArgumentParser(prog="mec registro")
    ap.add_argument("numero")
    ap.add_argument("--buscar", default="")
    ap.add_argument("--desde", type=int, default=1)
    ap.add_argument("--renglones", type=int, default=0)
    a = ap.parse_args(args)
    if not re.fullmatch(r"[\d-]+", a.numero):
        raise ErrorMec("el número es el que dice «mec registro …» al terminar una corrida")
    try:
        with open(os.path.join(ui.DATOS, "logs", "mec", a.numero + ".txt"), encoding="utf-8", errors="replace") as f:
            xs = f.read().splitlines()
    except OSError:
        raise ErrorMec(f"no hay un registro {a.numero}")
    if a.buscar:
        ver = [(i, x) for i, x in enumerate(xs, 1) if a.buscar.lower() in x.lower()]
    else:
        desde = max(1, a.desde)
        ver = list(enumerate(xs, 1))[desde - 1:desde - 1 + a.renglones if a.renglones > 0 else None]
    print("\n".join(f"{i}\t{x}" for i, x in ver) or f"(nada; el registro tiene {len(xs)} renglones)")
    return 0


def listar(cfg, libro, quien):
    suyos = permitidos(cfg, libro, quien)
    for n in sorted(suyos):
        m = libro.mecs[n]
        print(f"mec {m.firma()}" + (f" · {m.para}" if m.para else "") + f" · {len(m.pasos)} paso{'s' if len(m.pasos) != 1 else ''}"
              + (f" · turno: {', '.join(m.turnos)}" if m.turnos else "") + (" · CON ERRORES" if libro.de(n) else ""))
    if not suyos:
        print(f"{quien} no tiene permiso para usar ningún mec" if quien and libro.mecs else
              f"Este proyecto no define ninguno todavía: van en {os.path.join(ui.DATOS, ARCHIVO)} (ver «mec» en INSTALAR.md)")
    if not quien:
        for r, n, t in libro.errores:
            print(f"✖ renglón {r}{f' (mec {n})' if n else ''}: {t}")
    return 1 if libro.errores and not quien else 0


def main(args=None):
    args = list(sys.argv[1:] if args is None else args)
    for f in (sys.stdout, sys.stderr):
        try:
            f.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    cfg, quien = ui.load_config(), os.environ.get("FLUJO_EJECUTOR", "")
    try:
        if args[:1] == ["registro"]:
            return registro(args[1:])
        if args[:1] in (["ayuda"], ["--help"], ["-h"]):
            print(__doc__)
            return 0
        libro = leer(ui.DATOS, cfg.get("recetas"))
        if not args or args == ["lista"]:
            return listar(cfg, libro, quien)
        completa, ver = "--completa" in args, "--ver" in args
        nombre, *datos = [x for x in args if x not in ("--completa", "--ver")]
        if nombre.lower() in libro.mecs and nombre.lower() not in permitidos(cfg, libro, quien):
            raise ErrorMec(f"{quien} no tiene permiso para «mec {nombre}» («mec» en su archivo de ajustes)")
        sitio = sitio_de(cfg)
        m, pasos = armar(libro, nombre, datos, sitio)
        if ver:
            for i, p in enumerate(pasos, 1):
                lim = limite_de(cfg, quien, p)
                print(f"{i}. {'? ' if p['puede'] else ''}{p['texto']}\n   {p['consola']} · {p['carpeta']} · "
                      f"{f'{lim:g} min' if lim else 'sin límite'}" + "".join(f" · {k}={v}" for k, v in p["entorno"].items())
                      + (f" · falla si aparece: {' | '.join(p['fallas'])}" if p["fallas"] else ""))
            if m.turnos_todos:
                print(f"Turno: {', '.join(m.turnos_todos)}")
            return 0
        return correr(cfg, m, pasos, sitio, quien, completa)
    except ErrorMec as e:
        print(f"NO SE CORRIÓ · {e}")
        return 2
    except KeyboardInterrupt:
        print("Interrumpido.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
