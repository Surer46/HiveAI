"""Lo que puede hacer en el proyecto un modelo que trabaja por API: leer, listar, buscar, escribir, editar y correr los
comandos permitidos. Los archivos, solo dentro de su worktree; un comando, solo si coincide con «permitidos» de su
entrada en config.json y no con «prohibidos» (patrones con *, como los de OpenCode). Nadie aprueba nada a mitad de un
turno: lo que no está permitido se niega y el modelo recibe el motivo.
"""
import base64
import fnmatch
import os
import re
import subprocess
import time

from harness.api import claves
from harness.comun import tiempos, ui

MAX_SALIDA = 30000    # caracteres de un comando que recibe el modelo; completa, queda en un archivo que puede leer
MAX_LECTURA = 60000   # caracteres por lectura; lo demás se pide con «desde»
MAX_LISTA = 500
MAX_IMAGEN = 5 * 1024 * 1024
IMAGENES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp"}
# Juntar o redirigir órdenes permitiría colar una que no está permitida detrás de una que sí.
RE_UNION = re.compile(r"[&|<>;`\r\n]|\$\(")
# Opciones con las que un git de solo lectura lee o escribe en cualquier lado, o corre otro programa.
RE_GIT_FUERA = re.compile(r"^git\b.*\s(?:--no-index|--output|--ext-diff|--textconv|-c|-C|--git-dir|--work-tree|--exec-path)"
                          r"(?=[\s=]|$)", re.S)


class Negado(Exception):
    """Lo impide una regla: queda en la lista de órdenes negadas del intento."""


class Fallo(Exception):
    """La herramienta no pudo: el modelo lee el motivo y sigue."""


def _h(nombre, descripcion, requeridos, **props):
    return {"name": nombre, "description": descripcion, "parameters": {
        "type": "object", "required": requeridos,
        "properties": {k: {"type": t, "description": d} for k, (t, d) in props.items()}}}


HERRAMIENTAS = [
    _h("leer", "Lee un archivo de texto del proyecto (con número de renglón) o una imagen.", ["file_path"],
       file_path=("string", "Ruta relativa a la raíz del proyecto"),
       desde=("integer", "Primer renglón, desde 1"), renglones=("integer", "Cuántos renglones; por omisión, todos")),
    _h("listar", "Lista los archivos del proyecto que coinciden con un patrón.", [],
       pattern=("string", "Patrón de ruta, por ejemplo src/**/*.py; por omisión, todos")),
    _h("buscar", "Busca una expresión regular en los archivos de texto del proyecto.", ["pattern"],
       pattern=("string", "Expresión regular (sintaxis de Python)"),
       archivos=("string", "Solo en las rutas que coincidan, por ejemplo *.py")),
    _h("escribir", "Crea un archivo o reemplaza todo su contenido. Para un cambio parcial usa editar.",
       ["file_path", "contenido"], file_path=("string", "Ruta relativa"), contenido=("string", "El archivo completo")),
    _h("editar", "Cambia un fragmento exacto de un archivo. El fragmento debe aparecer una sola vez, o usa «todas».",
       ["file_path", "antes", "despues"], file_path=("string", "Ruta relativa"),
       antes=("string", "Texto exacto, con su sangría y sin números de renglón"), despues=("string", "Texto nuevo"),
       todas=("boolean", "Cambia todas las apariciones")),
    _h("comando", "Corre un solo comando permitido en la raíz del proyecto y devuelve su salida. Sin tuberías, "
       "redirecciones ni comandos unidos.", ["command"], command=("string", "El comando completo")),
]
ESQUEMAS = {h["name"]: h["parameters"] for h in HERRAMIENTAS}
TIPOS = {"string": str, "integer": int, "boolean": bool}


def _patron(p):
    return re.compile("".join(".*" if c == "*" else re.escape(c) for c in p), re.I | re.S)


class Taller:
    def __init__(self, raiz, conf, bloque, carpeta_logs, limite_imagenes=0, imagenes=False):
        self.raiz = os.path.realpath(raiz)
        self.permitidos, self.prohibidos = list(conf.get("permitidos") or []), list(conf.get("prohibidos") or [])
        self.bloque, self.logs = bloque, carpeta_logs
        self.limite_imagenes, self.ve_imagenes, self.vistas = limite_imagenes, imagenes, 0
        self.salidas = set()  # salidas completas de este turno: lo único que puede leer fuera del proyecto

    # --------------------------------------------------------------------------------------- permisos
    def _ruta(self, p, escribir=False):
        if not p.strip() or "\0" in p:
            raise Fallo("falta la ruta")
        ruta = os.path.realpath(os.path.join(self.raiz, p))
        if not escribir and ruta in self.salidas:
            return ruta
        try:
            dentro = os.path.normcase(os.path.commonpath([ruta, self.raiz])) == os.path.normcase(self.raiz)
        except ValueError:  # otra unidad
            dentro = False
        if not dentro:
            raise Negado(f"{p} está fuera del proyecto")
        rel = os.path.relpath(ruta, self.raiz).replace("\\", "/")
        partes = [x.lower().rstrip(". ") for x in rel.split("/")]
        if ".git" in partes or ":" in rel:
            raise Negado(f"{p} es de git o no es un archivo normal")
        if partes[-1] == ".env" or (partes[-1].startswith(".env.") and partes[-1] != ".env.example"):
            raise Negado(f"{p} puede tener secretos")
        return ruta

    def revisar_comando(self, cmd):
        cmd = re.sub(r"\s+2>&1$", "", cmd.strip())  # la salida de error ya viene junta
        if not cmd:
            raise Fallo("falta el comando")
        if RE_UNION.search(cmd):
            raise Negado("un solo comando por llamada, sin & | < > ; ` ni saltos de renglón. Su salida te llega "
                         "aquí, sin redirigirla")
        if RE_GIT_FUERA.search(cmd):
            raise Negado("esa opción de git sale del proyecto o escribe fuera de él")
        if any(_patron(p).fullmatch(cmd) for p in self.prohibidos):
            raise Negado("ese comando está en «prohibidos»")
        if not any(_patron(p).fullmatch(cmd) for p in self.permitidos):
            raise Negado("no está permitido. Permitidos: " + (" · ".join(self.permitidos) or "ninguno"))
        return cmd

    def revisar(self, nombre, d):
        """Lanza Negado o Fallo antes de empezar. Se llama antes de anunciar la herramienta."""
        esquema = ESQUEMAS.get(nombre)
        if esquema is None:
            raise Fallo(f"no existe la herramienta «{nombre}» (hay: {', '.join(ESQUEMAS)})")
        if d is None:
            raise Fallo("los argumentos llegaron incompletos o no son JSON válido: repite la llamada, más corta si hace falta")
        for k in esquema["required"]:
            if d.get(k) is None:
                raise Fallo(f"falta «{k}»")
        for k, v in d.items():
            t = (esquema["properties"].get(k) or {}).get("type")
            if t and v is not None and (not isinstance(v, TIPOS[t]) or (t == "integer" and isinstance(v, bool))):
                raise Fallo(f"«{k}» debe ser {t}")
        if nombre == "comando":
            self.revisar_comando(d["command"])
        elif "file_path" in d:
            ruta = self._ruta(d["file_path"], escribir=nombre != "leer")
            if nombre == "leer" and os.path.splitext(ruta)[1].lower() in IMAGENES:
                if not self.ve_imagenes:
                    raise Fallo("este ejecutor no recibe imágenes («imagenes»: true en su entrada de config.json si su "
                                "modelo las ve)")
                if self.limite_imagenes and self.vistas >= self.limite_imagenes:
                    raise Negado(f"ya leíste {self.vistas} imágenes, la muestra máxima del turno")
                self.vistas += 1

    # --------------------------------------------------------------------------------------- herramientas
    def usar(self, nombre, d):
        """(texto, imagen o None). La imagen es (tipo, base64)."""
        r = getattr(self, "_" + nombre)(**{k: v for k, v in d.items()
                                           if v is not None and k in ESQUEMAS[nombre]["properties"]})
        return r if isinstance(r, tuple) else (r, None)

    def _crudo(self, ruta, nombre):
        try:
            with open(ruta, "rb") as f:
                crudo = f.read()
        except FileNotFoundError:
            raise Fallo(f"no existe {nombre}")
        except OSError as e:
            raise Fallo(f"no se puede leer {nombre}: {e.strerror or e}")
        if b"\0" in crudo[:8000]:
            raise Fallo(f"{nombre} no es un archivo de texto")
        return crudo

    def _leer(self, file_path, desde=1, renglones=0):
        ruta = self._ruta(file_path)
        tipo = IMAGENES.get(os.path.splitext(ruta)[1].lower())
        if tipo:
            if not os.path.isfile(ruta):
                raise Fallo(f"no existe {file_path}")
            if os.path.getsize(ruta) > MAX_IMAGEN:
                raise Fallo(f"{file_path} pesa más de {MAX_IMAGEN // 1048576} MB")
            with open(ruta, "rb") as f:
                return f"Imagen {file_path}", (tipo, base64.b64encode(f.read()).decode())
        lineas = self._crudo(ruta, file_path).decode("utf-8", "replace").splitlines()
        desde, out, largo = max(1, desde), [], 0
        fin = min(len(lineas), desde - 1 + renglones) if renglones > 0 else len(lineas)
        for i in range(desde - 1, fin):
            x = f"{i + 1}\t{lineas[i]}"
            if len(x) > MAX_LECTURA:
                x = x[:MAX_LECTURA // 2] + " [… renglón recortado]"
            if out and largo + len(x) > MAX_LECTURA:
                return "\n".join(out) + f"\n[… sigue: pide desde={i + 1}; el archivo tiene {len(lineas)} renglones]"
            out.append(x)
            largo += len(x) + 1
        return "\n".join(out) or f"(nada que mostrar: {file_path} tiene {len(lineas)} renglones)"

    def _archivos(self):
        r = subprocess.run(["git", "-C", self.raiz, "ls-files", "-co", "--exclude-standard", "-z"], capture_output=True)
        if r.returncode:
            raise Fallo("git no pudo listar los archivos del proyecto")
        out = []
        for x in sorted(set(r.stdout.decode("utf-8", "replace").split("\0"))):
            try:
                if x and os.path.isfile(self._ruta(x)):
                    out.append(x)
            except (Negado, Fallo):
                continue
        return out

    @staticmethod
    def _coincide(ruta, patron):
        patron = patron.replace("\\", "/").removeprefix("./")
        return any(fnmatch.fnmatch(ruta, p) for p in (patron, patron.replace("**/", ""))) \
            or ("/" not in patron and fnmatch.fnmatch(ruta.rsplit("/", 1)[-1], patron))

    def _listar(self, pattern="*"):
        xs = [x for x in self._archivos() if self._coincide(x, pattern)]
        if not xs:
            return "Ningún archivo coincide."
        mas = len(xs) - MAX_LISTA
        return "\n".join(xs[:MAX_LISTA]) + (f"\n[… y {mas} más: usa un patrón más preciso]" if mas > 0 else "")

    def _buscar(self, pattern, archivos="*"):
        try:
            exp = re.compile(pattern)
        except re.error as e:
            raise Fallo(f"expresión no válida: {e}")
        out, total = [], 0
        for x in self._archivos():
            if not self._coincide(x, archivos):
                continue
            try:
                texto = self._crudo(os.path.join(self.raiz, x), x).decode("utf-8", "replace")
            except Fallo:
                continue
            for i, linea in enumerate(texto.splitlines(), 1):
                if exp.search(linea):
                    total += 1
                    if len(out) < 200:
                        out.append(f"{x}:{i}: {linea.strip()[:300]}")
        if not out:
            return "Sin coincidencias."
        return "\n".join(out) + (f"\n[… {total - len(out)} más: afina la búsqueda]" if total > len(out) else "")

    @staticmethod
    def _grabar(ruta, nombre, texto):
        try:
            os.makedirs(os.path.dirname(ruta), exist_ok=True)
            with open(ruta, "w", encoding="utf-8", newline="") as f:
                f.write(texto)
        except OSError as e:
            raise Fallo(f"no se pudo escribir {nombre}: {e.strerror or e}")

    def _escribir(self, file_path, contenido):
        ruta = self._ruta(file_path, escribir=True)
        if os.path.isfile(ruta):  # conserva el fin de renglón que ya usaba
            with open(ruta, "rb") as f:
                if b"\r\n" in f.read():
                    contenido = contenido.replace("\r\n", "\n").replace("\n", "\r\n")
        self._grabar(ruta, file_path, contenido)
        return f"Escrito {file_path} ({len(contenido.splitlines())} renglones)"

    def _editar(self, file_path, antes, despues, todas=False):
        ruta = self._ruta(file_path, escribir=True)
        try:
            texto = self._crudo(ruta, file_path).decode("utf-8")
        except UnicodeDecodeError:
            raise Fallo(f"{file_path} no está en UTF-8: editarlo lo dañaría")
        if not antes or antes == despues:
            raise Fallo("«antes» está vacío o es igual a «despues»")
        if "\r\n" in texto:
            antes, despues = (x.replace("\r\n", "\n").replace("\n", "\r\n") for x in (antes, despues))
        n = texto.count(antes)
        if not n:
            raise Fallo("no se encontró «antes»: léelo de nuevo y copia el texto exacto, con su sangría")
        if n > 1 and not todas:
            raise Fallo(f"«antes» aparece {n} veces: agrega contexto para que sea único, o usa «todas»")
        self._grabar(ruta, file_path, texto.replace(antes, despues))
        return f"Editado {file_path} ({n} cambio{'s' if n > 1 else ''})"

    def _comando(self, command):
        t0 = time.time()
        from harness.mecanico import mec
        env = claves.limpiar_entorno(os.environ)
        if mec.es_llamada(command):  # cmd.exe busca antes en la carpeta: un «mec.bat» del ejecutor no puede tomar su lugar
            env = dict(env, NoDefaultCurrentDirectoryInExePath="1")
        r = subprocess.run(self.revisar_comando(command), shell=True, cwd=self.raiz, stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env)
        salida = r.stdout.decode("utf-8", "replace").replace("\r\n", "\n").strip()
        if len(salida) > MAX_SALIDA:
            os.makedirs(self.logs, exist_ok=True)
            ruta = os.path.realpath(os.path.join(
                self.logs, f"salida-{self.bloque}-{os.getpid()}-{len(self.salidas) + 1}.txt"))
            with open(ruta, "w", encoding="utf-8") as f:
                f.write(salida)
            self.salidas.add(ruta)
            medio = MAX_SALIDA // 2
            salida = (f"{salida[:medio]}\n[… {len(salida) - 2 * medio} caracteres omitidos; completa, en {ruta} "
                      f"(se puede leer)]\n{salida[-medio:]}")
        # Lo corta ejecutor.py desde fuera: sin decirlo, el modelo solo vería un código de error y lo repetiría.
        limite = tiempos.limite_comando(ui.load_config(), os.environ.get("FLUJO_EJECUTOR", ""), command)
        if r.returncode and limite and time.time() - t0 >= limite * 60 - 1:
            salida += (f"\n[El harness cortó este comando: pasó de {limite:g} min sin terminar. No lances otro parecido: si vuelve a "
                       "pasar, termina tu turno. Haz que se cierre solo, o comprueba de otra forma.]")
        return f"Código {r.returncode}\n{salida}".strip()
