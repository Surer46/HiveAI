"""Cola y estado del harness en SQLite (un solo archivo: <datos>/flujo.db).

- Tareas, intentos (con su consumo), eventos y valores sueltos (pausa, versión del esquema).
- Sobrevive a un cierre o apagado: al abrir, lo que quedó «corriendo» vuelve a la cola y su intento queda como
  INTERRUMPIDO (recuperar()).
- Se puede mudar: las rutas se guardan relativas a la carpeta de la base. Para copiarla con el harness andando,
  respaldar() hace una copia consistente (VACUUM INTO). No dejarla en OneDrive/Dropbox/red mientras corre.
- Consumo: None = la CLI no lo informó («no reportado»); nunca se inventa un 0.
"""
import fnmatch
import json
import os
import re
import sqlite3
import threading
import time

VERSION = 5
ESTADOS = ("pendiente", "corriendo", "verificando", "por_revisar", "aceptada", "bloqueada", "fallida", "cancelada")
ACTIVOS = ("corriendo", "verificando")

ESQUEMA = """
CREATE TABLE IF NOT EXISTS meta (clave TEXT PRIMARY KEY, valor TEXT);
CREATE TABLE IF NOT EXISTS tareas (
    id TEXT PRIMARY KEY, titulo TEXT NOT NULL, descripcion TEXT DEFAULT '', archivos TEXT DEFAULT '[]',
    estado TEXT NOT NULL DEFAULT 'pendiente', prioridad INTEGER DEFAULT 0, intentos INTEGER DEFAULT 0,
    max_intentos INTEGER DEFAULT 3, ejecutor TEXT, asignada TEXT, rama TEXT, nota TEXT DEFAULT '',
    creada REAL, actualizada REAL, modelo TEXT, esfuerzo TEXT, tipo TEXT DEFAULT 'ia', depende TEXT DEFAULT '[]',
    pasos TEXT, cache TEXT, verificar INTEGER DEFAULT 1, ronda TEXT);
CREATE TABLE IF NOT EXISTS intentos (
    id INTEGER PRIMARY KEY AUTOINCREMENT, tarea TEXT NOT NULL, n INTEGER NOT NULL, ejecutor TEXT, cli TEXT,
    modelo TEXT, esfuerzo TEXT, inicio REAL, fin REAL, estado TEXT, log TEXT, prompt TEXT, prompt_hash TEXT,
    entrada INTEGER, salida INTEGER, razonamiento INTEGER, cache INTEGER, total INTEGER,
    duracion_s REAL, verificacion TEXT, cambios TEXT, entrega TEXT, negados TEXT, resultado TEXT);
CREATE TABLE IF NOT EXISTS eventos (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, tipo TEXT, texto TEXT, tarea TEXT, ejecutor TEXT);
CREATE INDEX IF NOT EXISTS i_tareas_estado ON tareas(estado);
CREATE INDEX IF NOT EXISTS i_intentos_tarea ON intentos(tarea);
"""

# Rutas que se guardan relativas a la carpeta de la base.
RUTAS = ("log", "prompt")


def es_compartido(ruta, patrones):
    """¿Ese archivo lo cubre «publicar.union» (dos tareas pueden agregarle renglones y se unen solos)?"""
    ruta = ruta.replace("\\", "/").lower()
    return any(fnmatch.fnmatch(ruta.rsplit("/", 1)[-1], p.lower()) or fnmatch.fnmatch(ruta, p.lower())
               for p in patrones)


def conflicto(a, b, compartidos=()):
    """¿Dos listas de archivos (rutas o patrones) se pisan? Una lista vacía = no declaró archivos: se pisa con todo.
    Los que cubre `compartidos` (un registro común, como DECISIONES.md) no cuentan."""
    if not a or not b:
        return True
    a, b = ([x for x in lista if not es_compartido(x, compartidos)] for lista in (a, b))
    norm = lambda p: p.replace("\\", "/").strip("/").lower()  # noqa: E731
    for x in map(norm, a):
        for y in map(norm, b):
            if x == y or fnmatch.fnmatch(x, y) or fnmatch.fnmatch(y, x):
                return True
            if x.startswith(y + "/") or y.startswith(x + "/"):  # una carpeta contiene a la otra
                return True
    return False


class Base:
    compartidos = ()  # patrones de «publicar.union» si la publicación está activa (los pone quien abre la base)

    def __init__(self, ruta):
        self.ruta = os.path.abspath(ruta)
        self.dir = os.path.dirname(self.ruta)
        os.makedirs(self.dir, exist_ok=True)
        self.lock = threading.RLock()
        self.cx = sqlite3.connect(self.ruta, check_same_thread=False, timeout=10, isolation_level=None)
        self.cx.row_factory = sqlite3.Row
        self.cx.execute("PRAGMA journal_mode=WAL")
        self.cx.execute("PRAGMA busy_timeout=10000")
        self.cx.executescript(ESQUEMA)
        self._migrar()

    # ------------------------------------------------------------------------------------------- básicos
    def _migrar(self):
        v = int(self.meta("version") or 0)
        if v > VERSION:
            raise RuntimeError(f"{self.ruta}: esquema versión {v}, este harness entiende hasta {VERSION}.")
        if v < 4:  # 2026-12-10: modelo y esfuerzo por tarea; entrega, negados y resultado por intento; mecánico
            for tabla, col, tipo in (("tareas", "modelo", "TEXT"), ("tareas", "esfuerzo", "TEXT"),
                                     ("intentos", "entrega", "TEXT"), ("intentos", "negados", "TEXT"),
                                     ("tareas", "tipo", "TEXT DEFAULT 'ia'"), ("tareas", "depende", "TEXT DEFAULT '[]'"),
                                     ("tareas", "pasos", "TEXT"), ("tareas", "cache", "TEXT"),
                                     ("tareas", "verificar", "INTEGER DEFAULT 1"), ("intentos", "resultado", "TEXT")):
                if col not in {r["name"] for r in self.q(f"PRAGMA table_info({tabla})")}:
                    self.x(f"ALTER TABLE {tabla} ADD COLUMN {col} {tipo}")
        if v < 5 and "ronda" not in {r["name"] for r in self.q("PRAGMA table_info(tareas)")}:
            self.x("ALTER TABLE tareas ADD COLUMN ronda TEXT")  # 2026-12-13: tareas agrupadas en rondas
        self.poner_meta("version", VERSION)

    def q(self, sql, args=()):
        with self.lock:
            return [dict(r) for r in self.cx.execute(sql, args).fetchall()]

    def x(self, sql, args=()):
        with self.lock:
            return self.cx.execute(sql, args)

    def cerrar(self):
        with self.lock:
            self.cx.close()

    def meta(self, clave, defecto=None):
        r = self.q("SELECT valor FROM meta WHERE clave=?", (clave,))
        return r[0]["valor"] if r else defecto

    def poner_meta(self, clave, valor):
        self.x("INSERT INTO meta(clave, valor) VALUES(?, ?) ON CONFLICT(clave) DO UPDATE SET valor=excluded.valor",
               (clave, None if valor is None else str(valor)))

    def metas(self, prefijo):
        """Valores sueltos cuya clave empieza por `prefijo` (pedidos que deja la línea de comandos)."""
        return self.q("SELECT clave, valor FROM meta WHERE clave LIKE ? ORDER BY clave", (prefijo + "%",))

    def borrar_meta(self, clave):
        self.x("DELETE FROM meta WHERE clave=?", (clave,))

    def rel(self, p):
        if not p:
            return p
        try:
            return os.path.relpath(os.path.abspath(p), self.dir)
        except ValueError:  # otra unidad en Windows
            return os.path.abspath(p)

    def abs(self, p):
        return p if not p or os.path.isabs(p) else os.path.normpath(os.path.join(self.dir, p))

    # ------------------------------------------------------------------------------------------- tareas
    def _tarea(self, r):
        r["archivos"] = json.loads(r.get("archivos") or "[]")
        r["depende"] = json.loads(r.get("depende") or "[]")
        r["pasos"] = json.loads(r["pasos"]) if r.get("pasos") else []
        r["cache"] = json.loads(r["cache"]) if r.get("cache") else None
        r["tipo"] = r.get("tipo") or "ia"
        return r

    def nuevo_id(self):
        """T001, T002... En un satélite, sus tareas propias llevan su prefijo (S-ana-001) para no chocar con las del
        principal."""
        n = int(self.meta("siguiente_tarea") or 1)
        self.poner_meta("siguiente_tarea", n + 1)
        return f"{self.meta('prefijo_id') or 'T'}{n:03d}"

    def agregar(self, titulo, descripcion="", archivos=(), prioridad=0, ejecutor=None, max_intentos=3, id=None,
                modelo=None, esfuerzo=None, tipo="ia", depende=(), pasos=None, cache=None, verificar=True,
                ronda=None):
        """tipo: «ia» (un ejecutor de IA) o «comando» (el mecánico corre `pasos`, sin IA). `depende`: tareas que tienen
        que terminar antes; su resultado llega al prompt de esta."""
        with self.lock:
            id = id or self.nuevo_id()
            ahora = time.time()
            self.x("INSERT INTO tareas(id, titulo, descripcion, archivos, prioridad, ejecutor, max_intentos, creada, "
                   "actualizada, modelo, esfuerzo, tipo, depende, pasos, cache, verificar, ronda) "
                   "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (id, titulo, descripcion, json.dumps(list(archivos)), prioridad, ejecutor, max_intentos, ahora, ahora,
                    modelo, esfuerzo, tipo, json.dumps(list(depende)), json.dumps(pasos) if pasos else None,
                    json.dumps(cache) if cache else None, 1 if verificar else 0, ronda or None))
            self.evento("tarea", f"Nueva tarea {id}: {titulo}" + (f" → {ejecutor}" if ejecutor else ""), tarea=id)
            return id

    def tarea(self, id):
        r = self.q("SELECT * FROM tareas WHERE id=?", (id,))
        return self._tarea(r[0]) if r else None

    def tareas(self, *estados):
        if estados:
            marcas = ",".join("?" * len(estados))
            rs = self.q(f"SELECT * FROM tareas WHERE estado IN ({marcas}) ORDER BY prioridad DESC, creada", estados)
        else:
            rs = self.q("SELECT * FROM tareas ORDER BY prioridad DESC, creada")
        return [self._tarea(r) for r in rs]

    def actualizar(self, id, **campos):
        if "estado" in campos and campos["estado"] not in ESTADOS:
            raise ValueError(f"estado no válido: {campos['estado']}")
        if "archivos" in campos:
            campos["archivos"] = json.dumps(list(campos["archivos"]))
        if "depende" in campos:
            d = campos["depende"]
            d = json.loads(d or "[]") if isinstance(d, str) or d is None else list(d)
            if id in self._alcanza(d):
                raise ValueError(f"{id} no puede depender de {', '.join(d)}: se esperarían entre sí")
            campos["depende"] = json.dumps(d)
        campos["actualizada"] = time.time()
        sets = ", ".join(f"{k}=?" for k in campos)
        self.x(f"UPDATE tareas SET {sets} WHERE id=?", (*campos.values(), id))

    def _alcanza(self, desde):
        """Todas las tareas a las que se llega siguiendo dependencias."""
        vistas, pila = set(), list(desde)
        while pila:
            x = pila.pop()
            if x not in vistas:
                vistas.add(x)
                pila += (self.tarea(x) or {}).get("depende") or []
        return vistas

    def ciclos(self):
        """Grupos de tareas pendientes que se esperan entre sí: [["T011", "T014"]]."""
        alcance = {t["id"]: self._alcanza(t.get("depende") or []) for t in self.tareas("pendiente") if t.get("depende")}
        grupos = {tuple(sorted(y for y in a if x in alcance.get(y, ()))) for x, a in alcance.items() if x in a}
        return sorted(map(list, grupos))

    def detenidas(self):
        """Las pendientes que no van a salir solas: retenidas, en un ciclo, a la espera de un veredicto, o que dependen de una de
        ellas o de una que se detuvo. Lo que haya detrás de una dependencia ya lista no cuenta, igual que en siguiente()."""
        quietas = {m["clave"].split(":", 1)[1] for m in self.metas("retenida:")} | {x for c in self.ciclos() for x in c}
        subiendo = {t["id"] for t in self.publicandose()}
        quietas |= {t["id"] for t in self.tareas("pendiente") if self.esperan_veredicto(t)
                    or (self.espera_publicacion(t) and self.espera_publicacion(t) not in subiendo)}
        esperan = {t["id"]: [d for d in t.get("depende") or [] if not self.lista_para(t, d)] for t in self.tareas("pendiente")}
        out = {x for x, faltan in esperan.items() if x in quietas or any(
            (self.tarea(d) or {}).get("estado") in (None, "bloqueada", "fallida", "cancelada") for d in faltan)}
        while True:
            mas = {x for x, faltan in esperan.items() if x not in out and out & set(faltan)}
            if not mas:
                return out
            out |= mas

    def lista_para(self, t, dep):
        """¿Ya puede salir `t` por lo que toca a esa dependencia? Cuando quedó por revisar o aceptada. Un comando que falló solo
        la libera si es su «Contexto» (el error es justo lo que necesita) o si lo pidió con «- Aunque falle: sí»."""
        d = self.tarea(dep)
        if not d:
            return False
        if d["estado"] == "fallida" and d["tipo"] == "comando":
            return bool(self.meta(f"aunque_falle:{t['id']}")) or any(x.startswith(".contexto/") for x in d["archivos"] or [])
        return d["estado"] in ("por_revisar", "aceptada")

    def dependencias_listas(self, t):
        return all(self.lista_para(t, d) for d in t.get("depende") or [])

    def publicandose(self):
        """Tareas aceptadas que todavía están subiendo (la unión corre las pruebas: minutos). Sus archivos siguen
        ocupados: una tarea nueva nacería sin esos cambios. Una marca de hace más de una hora quedó de un corte."""
        ids = [m["clave"].split(":", 1)[1] for m in self.metas("publicando:")
               if time.time() - float(m["valor"] or 0) < 3600]
        # Las que esperan su turno en la fila (o que se quite la pausa) también, sin importar cuánto lleven.
        fila = [m["clave"].split(":", 1)[1] for m in self.metas("publicar_fila:")]
        return [t for t in map(self.tarea, dict.fromkeys(ids + fila)) if t and (t["id"] in ids or t["estado"] == "aceptada")]

    def esperan_veredicto(self, t):
        """Las tareas por revisar que cambiaron archivos que esta también declara: hasta el veredicto no se sabe de dónde
        parte. Si depende de una de ellas, nace de su rama y no espera. Solo cuenta lo que las dos declararon."""
        if not t["archivos"]:
            return []
        suyas = self._alcanza(t.get("depende") or [])
        return [a for a in self.tareas("por_revisar") if a["id"] != t["id"] and a["id"] not in suyas and a["archivos"]
                and conflicto(t["archivos"], a["archivos"], self.compartidos)]

    def motivo_espera(self, t):
        """Por qué una tarea pendiente no ha arrancado (o "" si nada la frena en la cola): dependencias o archivos que
        pisa con las que corren. Lo de cada ejecutor (ocupado, sin cuota) lo agrega quien conoce los ejecutores."""
        if self.meta(f"retenida:{t['id']}"):
            return f"retenida: {self.meta(f'retenida:{t["id"]}')}"
        ciclo = next((c for c in self.ciclos() if t["id"] in c), None)
        if ciclo:
            return f"{' y '.join(ciclo)} se esperan entre sí: ninguna puede arrancar (flujo.cmd dependencias)"
        if not self.dependencias_listas(t):
            faltan = [(d, (self.tarea(d) or {}).get("estado") or "no existe") for d in t.get("depende") or []
                      if not self.lista_para(t, d)]
            return "espera a sus dependencias (" + ", ".join(
                d + (f", que está {e}" if e in ("bloqueada", "fallida") else ", que se descartó" if e == "cancelada" else
                     ", que no existe" if e == "no existe" else "") for d, e in faltan) + ")"
        if self.espera_publicacion(t):
            return f"espera a que se publique {self.espera_publicacion(t)}: su rama choca con lo ya publicado"
        for a in self.publicandose():
            if conflicto(t["archivos"], a["archivos"], self.compartidos):
                return f"pisa archivos con {a['id']}, que se está publicando; espera a que suba"
        for a in self.tareas(*ACTIVOS):
            if conflicto(t["archivos"], a["archivos"], self.compartidos):
                if not t["archivos"]:
                    return (f"no declaró «- Archivos:», así que no corre junto a ninguna otra (espera a {a['id']}); "
                            "declararlos la deja correr en paralelo")
                if not a["archivos"]:
                    return (f"{a['id']} (en curso) no declaró «- Archivos:» y no deja correr nada a la vez; espera "
                            "a que termine")
                return f"pisa archivos con {a['id']} (en curso); espera a que termine"
        revisar = self.esperan_veredicto(t)
        if revisar:
            return f"pisa archivos con {', '.join(a['id'] for a in revisar)}, que espera tu veredicto"
        return ""

    def siguiente(self, ejecutor, cli=None, externos=()):
        """La tarea pendiente de mayor prioridad que puede tomar ese ejecutor sin pisar archivos de las que corren.
        Una tarea con «ejecutor» solo la toma ese ejecutor (por nombre o por CLI). El mecánico solo toma tareas de
        comando y los ejecutores de IA solo tareas de IA; ninguna sale antes que sus dependencias."""
        with self.lock:
            activas = self.tareas(*ACTIVOS) + self.publicandose()
            for t in self.tareas("pendiente"):
                if (t["tipo"] == "comando") != (cli == "mecanico"):
                    continue
                if t["ejecutor"] and t["ejecutor"] not in (ejecutor, cli):
                    continue
                if cli == "satelite" and t["ejecutor"] != ejecutor:  # a un satélite solo va lo que se le asignó
                    continue
                if not self.dependencias_listas(t) or self.meta(f"retenida:{t['id']}"):
                    continue
                if any(conflicto(t["archivos"], a["archivos"], self.compartidos) for a in activas):
                    continue
                if self.esperan_veredicto(t) or self.espera_publicacion(t):
                    continue
                if any(conflicto(t["archivos"], x, self.compartidos) for x in externos):  # trabajo propio anunciado por un satélite
                    continue
                return t
            return None

    # ------------------------------------------------------------------------------------------- correcciones
    # Lo que pidió el orquestador va aparte de «nota»: una reasignación o un corte de cuota la reescriben, y la corrección
    # se perdía. Se acumulan hasta que la tarea vuelve a pasar las pruebas.
    def encargar(self, tid, texto, quien):
        self.poner_meta(f"encargos:{tid}", json.dumps(self.encargos(tid) + [{"quien": quien, "texto": texto.strip()}],
                                                      ensure_ascii=False))

    def encargos(self, tid):
        return json.loads(self.meta(f"encargos:{tid}") or "[]")

    def encargos_atendidos(self, tid):
        self.borrar_meta(f"encargos:{tid}")

    def espera_publicacion(self, t):
        """La tarea de la que depende y cuya rama chocó con lo publicado: hasta que se publique no puede nacer de ella."""
        dep = self.meta(f"espera_publicar:{t['id']}")
        d = self.tarea(dep) if dep else None
        return dep if d and d["estado"] in ("por_revisar", "aceptada") and not self.meta(f"publicada:{dep}") else ""

    # ------------------------------------------------------------------------------------------- cuota
    def sin_cuota(self, ejecutor, ahora=None):
        """Hasta cuándo (epoch) ese ejecutor está fuera por falta de cuota; None si está disponible."""
        v = self.meta(f"sin_cuota:{ejecutor}")
        if v and float(v) > (ahora or time.time()):
            return float(v)
        return None

    def fuera_hasta(self, ejecutor):
        """Hasta cuándo está fuera, en palabras: «15:30», «que el usuario inicie sesión» o "" si está disponible."""
        hasta = self.sin_cuota(ejecutor)
        if not hasta:
            return ""
        if hasta - time.time() > 365 * 86400:  # sesión vencida: no tiene hora de vuelta (cuota.SIN_SESION_S)
            return "que el usuario inicie sesión"
        return hora_de(hasta)

    def poner_sin_cuota(self, ejecutor, hasta):
        self.poner_meta(f"sin_cuota:{ejecutor}", hasta)

    # ------------------------------------------------------------------------------------------- intentos
    def nuevo_intento(self, tarea, ejecutor, cli, modelo="", esfuerzo="", log="", prompt="", prompt_hash=""):
        with self.lock:
            n = (self.q("SELECT COALESCE(MAX(n), 0) AS n FROM intentos WHERE tarea=?", (tarea,))[0]["n"]) + 1
            cur = self.x("INSERT INTO intentos(tarea, n, ejecutor, cli, modelo, esfuerzo, inicio, estado, log, prompt, "
                         "prompt_hash) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                         (tarea, n, ejecutor, cli, modelo, esfuerzo, time.time(), "corriendo", self.rel(log),
                          self.rel(prompt), prompt_hash))
            self.x("UPDATE tareas SET intentos=? WHERE id=?", (n, tarea))
            return cur.lastrowid

    def cerrar_intento(self, id, estado, uso=None, duracion_s=None, cambios=None, verificacion=None, negados=None):
        """uso: dict de la CLI (input_tokens...). Vacío o None = no reportado: los campos quedan NULL."""
        u = uso or {}
        val = (lambda k: int(u[k]) if k in u and u[k] is not None else None) if u else (lambda k: None)
        self.x("UPDATE intentos SET fin=?, estado=?, entrada=?, salida=?, razonamiento=?, cache=?, total=?, "
               "duracion_s=?, cambios=?, verificacion=?, negados=? WHERE id=?",
               (time.time(), estado, val("input_tokens"), val("output_tokens"), val("thinking_tokens"),
                val("cache_read_tokens"), val("total_tokens"), duracion_s,
                json.dumps(cambios, ensure_ascii=False) if cambios is not None else None, verificacion,
                json.dumps(negados, ensure_ascii=False) if negados else None, id))

    def poner_entrega(self, id, entrega):
        """DECISIÓN, DUDA y PENDIENTE que dejó el ejecutor (una línea cada una)."""
        self.x("UPDATE intentos SET entrega=? WHERE id=?", (json.dumps(entrega, ensure_ascii=False), id))

    def poner_resultado(self, id, resultado):
        """El extracto de la salida de un intento del mecánico (lo que reciben las tareas que dependen de él)."""
        self.x("UPDATE intentos SET resultado=? WHERE id=?", (resultado, id))

    def resultado(self, tarea):
        """El último resultado del mecánico para esa tarea, o None."""
        r = self.q("SELECT resultado FROM intentos WHERE tarea=? AND resultado IS NOT NULL ORDER BY id DESC LIMIT 1",
                   (tarea,))
        return r[0]["resultado"] if r else None

    def poner_verificacion(self, id, verificacion):
        self.x("UPDATE intentos SET verificacion=? WHERE id=?", (verificacion, id))

    def intentos(self, tarea=None):
        rs = self.q("SELECT * FROM intentos" + (" WHERE tarea=?" if tarea else "") + " ORDER BY id",
                    (tarea,) if tarea else ())
        for r in rs:
            for k in RUTAS:
                r[k] = self.abs(r[k])
            r["cambios"] = json.loads(r["cambios"]) if r.get("cambios") else {}
            r["entrega"] = json.loads(r["entrega"]) if r.get("entrega") else {}
            r["negados"] = json.loads(r["negados"]) if r.get("negados") else []
            r["alertas"] = json.loads(self.meta(f"alertas:{r['id']}") or "[]")
        return rs

    def consumo(self, desde=None):
        """Por ejecutor: tokens sumados de los intentos que informaron y cuántos no informaron."""
        desde = desde if desde is not None else inicio_del_dia()
        return self.q("SELECT ejecutor, COUNT(*) AS intentos, COALESCE(SUM(total), 0) AS total, "
                      "SUM(CASE WHEN total IS NULL AND fin IS NOT NULL THEN 1 ELSE 0 END) AS no_reportados "
                      "FROM intentos WHERE inicio >= ? GROUP BY ejecutor ORDER BY ejecutor", (desde,))

    # ------------------------------------------------------------------------------------------- eventos
    def evento(self, tipo, texto, tarea=None, ejecutor=None):
        self.x("INSERT INTO eventos(ts, tipo, texto, tarea, ejecutor) VALUES(?,?,?,?,?)",
               (time.time(), tipo, re.sub(r"\s*\n\s*", " · ", str(texto)), tarea, ejecutor))  # un renglón por evento

    def eventos(self, desde_id=0, limite=200):
        return self.q("SELECT * FROM (SELECT * FROM eventos WHERE id > ? ORDER BY id DESC LIMIT ?) ORDER BY id",
                      (desde_id, limite))

    # ------------------------------------------------------------------------------------------- arranque y copia
    def recuperar(self, excepto=()):
        """Tras un cierre o apagado: lo que quedó corriendo vuelve a la cola; su intento, INTERRUMPIDO.
        `excepto`: tareas que el supervisor retomó porque su ejecutor sigue trabajando (reinicio en caliente)."""
        with self.lock:
            sueltos = self.q("SELECT id, tarea FROM intentos WHERE fin IS NULL")
            for r in sueltos:
                if r["tarea"] not in excepto:
                    self.cerrar_intento(r["id"], "INTERRUMPIDO")
            tareas = [t for t in self.tareas(*ACTIVOS) if t["id"] not in excepto]
            for t in tareas:
                self.actualizar(t["id"], estado="pendiente", asignada=None)
            if tareas:
                self.evento("arranque", f"{len(tareas)} tarea(s) interrumpida(s) vuelven a la cola: "
                                        + ", ".join(t["id"] for t in tareas))
            return len(tareas)

    def respaldar(self, destino):
        """Copia consistente aunque el harness esté corriendo (no copia los -wal/-shm a mano)."""
        destino = os.path.abspath(destino)
        if os.path.exists(destino):
            raise FileExistsError(destino)
        with self.lock:
            self.cx.execute("VACUUM INTO ?", (destino,))
        return destino


def hora_de(ts):
    """«15:30», «01:00 de mañana» o «18/12 01:00»: una hora sola engaña si no es de hoy."""
    dias = round((inicio_del_dia(ts) - inicio_del_dia()) / 86400)
    t = time.localtime(ts)
    return time.strftime("%H:%M", t) + (" de mañana" if dias == 1 else "") if dias in (0, 1) else time.strftime("%d/%m %H:%M", t)


def inicio_del_dia(ahora=None):
    t = time.localtime(ahora or time.time())
    return time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1))


def abrir(datos):
    return Base(os.path.join(datos, "flujo.db"))
