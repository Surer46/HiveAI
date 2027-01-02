r"""Supervisor: el código coordina, el modelo no. Reparte tareas de la cola (SQLite) entre los ejecutores, cada uno en
su git worktree; lanza cada turno con ejecutor.py, lo vigila (tiempo máximo, parada limpia), corre la verificación del
proyecto en el worktree, reintenta con un traspaso breve y, si no queda trabajo, se detiene.

Lo usa la interfaz (app.py) dentro de su proceso; también corre sin interfaz:
  flujo.cmd correr --sin-interfaz        imprime los eventos y termina cuando la cola queda vacía

Escribir la tarea es asignarla: el orquestador deja un Markdown en <datos>/entrada/ (mismo formato que los prompts
archivados) y el supervisor lo toma, lo encola para ese ejecutor y lo lanza cuando esté libre. Un solo paso:

  # Redondeo del total
  - Ejecutor: Gemini            (nombre o CLI de un ejecutor; sin esta línea, el primero libre)
  - Modelo: gemini-4-neon-high  (opcional; si no, el del ejecutor)
  - Esfuerzo: high              (opcional)
  - Archivos: src/caja.py, src/ticket/   (lo que toca; sin esta línea la tarea corre sola)
  - Prioridad: 1                (opcional)
  ```text
  <el prompt para el ejecutor>
  ```

Emergencia por cuota: si un ejecutor se queda sin cuota a mitad de una tarea, su avance se guarda en la rama de la
tarea (commit provisional), el ejecutor queda fuera hasta la hora que dijo la CLI (si no la dijo, «espera_cuota_min»;
cuota.py) junto con los de su mismo «proveedor», y la tarea pasa a otro ejecutor («respaldo» de config.json, o
cualquier otro), sin contar como intento fallido. Si nadie más tiene cuota, la tarea espera y sigue sola cuando vuelva.
Es la única reasignación que hace el harness solo.

Una sesión vencida («Failed to authenticate») se trata igual, pero sin hora de vuelta: el ejecutor queda fuera hasta
que el usuario inicie sesión y corra «flujo.cmd reactivar <ejecutor>».

Emergencia a mano (mismo mecanismo, el ejecutor anterior sigue disponible):
  flujo.cmd asignar T003 Claude ["motivo"]    el orquestador: un comando, una línea de respuesta
  tecla e en la interfaz                      el usuario: sobre la pestaña del ejecutor o la tarea en Cola
Si la tarea corre, se detiene limpio, su avance va a un commit provisional y la sigue el otro ejecutor; si no corre,
solo cambia de ejecutor. Desde la línea de comandos queda como pedido en la base y el supervisor lo atiende en segundos.

config.json -> "supervisor" (todo opcional):
  "ejecutores": [{"nombre": "Gemini", "cli": "gemini", "modelo": "...", "esfuerzo": "...", "proveedor": "..."}, ...]
                (por omisión, uno por cada CLI de "ejecutores"; los del mismo «proveedor» comparten la cuota)
  "max_intentos": 3          1 intento + 2 reintentos
  "max_min_tarea": 60        tiempo máximo de un intento; al vencer, se detiene limpio (0 = sin límite)
  "rama_base": "main"        de dónde sale la rama de cada tarea (tarea/<id>)
  "worktrees": "<carpeta>"   dónde van los worktrees (por omisión, <repo>-wt junto al repo)
  "detener_si_vacio": true   sin tareas pendientes ni en curso, el supervisor termina
  "espera_cuota_min": 60     cuánto queda fuera un ejecutor sin cuota (flujo.cmd reactivar <ejecutor> lo adelanta)
  "duda_detiene": true       si las pruebas fallan (o no cambió nada) y el ejecutor dejó una DUDA, la tarea pasa al
                             orquestador en vez de reintentar a ciegas
  "respaldo": {"Gemini": ["Claude"], ...}   a quién pasa la tarea en una emergencia (por omisión, a cualquier otro)

config.json -> "limites" (topes en código; los agentes no los pueden cambiar: config.json está fuera de sus worktrees):
  "tokens_por_tarea": 500000      suma de todos los intentos de una tarea. Antes de lanzar: si ya llegó, la tarea pasa
                                  a «Para ti». Durante el turno: con las CLIs que informan consumo por partes (Claude,
                                  OpenCode) se corta al llegar; con las que solo lo informan al final (Gemini/agy) el
                                  corte es al terminar el turno.
  "tokens_por_dia": null          tope del día para todos los ejecutores juntos: al llegar no se lanza nada nuevo hasta
                                  mañana (lo que corre termina). null = sin tope.
  "tokens_por_dia_ejecutor": {"Gemini": 1500000}   al llegar, ese ejecutor queda fuera hasta mañana y sus tareas pasan
                                  a otro (como sin cuota). Con una API (MECAI) corta también a mitad del turno, porque
                                  se paga: el avance pasa a otro sin gastar intento.
  "intentos_sin_avance": 4        tantos intentos seguidos sin avance verificado (fallan, no cambian nada o no pasan las
                                  pruebas) pausan el harness y lo pasan a «Para ti». Las emergencias no cuentan.
  "imagenes_por_turno": 5         muestra máxima de imágenes por turno (ejecutor.py corta el turno al pasarla; en Claude
                                  un hook la niega antes). 0 = sin límite.
  "aviso_tope_pct": 70            aviso al pasar ese porcentaje del tope de una tarea (0 = sin aviso).
  "max_cuelgues": 2               tantos comandos colgados en un mismo turno lo terminan y la tarea pasa a otro (0 = nunca).
  "max_min_comando_patron": {}    {"*godot*": 2}: otro límite para los comandos que coinciden; rige el primero.
  "max_min_comando": 10           un comando de shell del ejecutor que pasa este tiempo se corta solo (la CLI sigue su
                                  turno); 0 = sin límite.
Todos los tiempos límite, con su valor por omisión: harness/comun/tiempos.py.
Un intento sin consumo informado cuenta como 0 para los topes: el harness lo marca «no reportado» y no lo inventa.
"""
import datetime
import glob
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time

from harness.api import dia, medidas
from harness.comun import configuracion, memoria, rutas, tiempos, ui
from harness.ejecutores.adaptadores import adaptador
from harness.ejecutores.ejecutor import resultado_del_registro
from harness.mecanico import mec
from harness.nucleo import auditoria, publicar, turno_unico
from harness.nucleo import db as dbmod
from harness.nucleo import satelites as sat
from harness.nucleo.cuota import (RE_IMAGEN, SIN_SESION_S, es_sin_cuota, es_sin_sesion, hasta_de_cuota, mismo_modelo,
                                  modelo_del_limite)
from harness.nucleo.lecciones import anotar_leccion, aprobadas
from harness.nucleo.tareas import (INSTRUCCION_ENTREGA, NADA, bloque_cambios, duda_de, encolar, entrega_de, entrega_del_registro,
                                   leer_tarea_md, pasada_de_tope, recortar_texto, resolver_ejecutor, satelites_de,
                                   slug, tope_de_tarea, aviso_de_tope)

PREFIJOS = {"gemini": "gemini", "claude": "claude", "opencode": "opencode", "falso": "falso"}


def _vineta(texto):
    return "- " + str(texto).strip().replace("\n", "\n  ")


FALLAN_PRUEBAS = "las pruebas del proyecto fallaron"
SIN_TURNO = "sin turno para verificar: "  # así empieza la nota de una tarea hecha que no se pudo probar
SIN_MEMORIA = "las pruebas se quedaron sin memoria: "  # varias veces seguidas: no se sabe si es la PC o la tarea
SIN_TIEMPO = "las pruebas no terminaron a tiempo: "  # se cortaron dos veces sin que ninguna fallara
DUDA = "DUDA del ejecutor: "  # así empieza la nota de una tarea que se paró por una duda
PLAZO_CAMBIO_S = 90  # lo que se espera a que pare un turno para darle un cambio (medir lo que cambió puede tardar medio minuto)
ARRANQUE_FALLIDO_S = 20  # un fallo sin consumo ni cambios en menos de esto es de configuración


class EsperaPublicacion(Exception):
    """La rama de la que nace la tarea choca con lo publicado: hay que esperar a que esa otra se publique."""


class Seguimiento:
    """Un proceso que lanzó otro supervisor (antes de un reinicio en caliente) y que se sigue por sus archivos, sin
    handle: vivo mientras su latido (estado/*.vivo.json, se reescribe cada segundo) esté fresco; terminado cuando
    aparece su resultado (estado/*.json). Responde como subprocess.Popen: poll() y returncode."""
    GRACIA = 15  # segundos para el primer latido o entre latidos

    def __init__(self, vivo, final, inicio, verificacion=False):
        self.vivo, self.final, self.inicio, self.verificacion = vivo, final, inicio, verificacion
        self.returncode = None
        self.visto = time.time()  # último momento con señal de vida (al retomarlo cuenta como una)

    def poll(self):
        if self.returncode is not None:
            return self.returncode
        ahora = time.time()
        if os.path.exists(self.final) and os.path.getmtime(self.final) >= self.inicio - 1 \
                and not os.path.exists(self.vivo):
            if self.verificacion:
                try:
                    with open(self.final, encoding="utf-8") as f:
                        self.returncode = 0 if json.load(f).get("ok") else 1
                except (OSError, ValueError):
                    self.returncode = 1
            else:
                self.returncode = 0
            return self.returncode
        if os.path.exists(self.vivo):
            self.visto = max(self.visto, os.path.getmtime(self.vivo))
        if ahora - self.visto >= self.GRACIA and turno_unico.vive(self._pid(), self.visto):
            return None  # ocupado (midiendo los cambios de un repo grande), pero su proceso sigue: no está muerto
        if ahora - self.visto < self.GRACIA:  # desde el último latido visto, no desde que empezó el turno
            return None
        self.returncode = -1  # sin latido ni resultado: el proceso murió
        return self.returncode

    def _pid(self):
        try:
            with open(self.vivo, encoding="utf-8") as f:
                return json.load(f).get("pid")
        except (OSError, ValueError):
            return None


class Slot:
    """Un ejecutor del supervisor: su CLI, su worktree y lo que está haciendo."""

    def __init__(self, conf):
        self.nombre = conf["nombre"]
        self.cli = conf["cli"]
        self.modelo = conf.get("modelo", "")
        self.esfuerzo = conf.get("esfuerzo", "")
        # Los ejecutores con el mismo «proveedor» comparten la cuota (dos instancias de la misma cuenta): si uno se
        # queda sin cuota, los demás también. Por omisión cada ejecutor es su propio proveedor.
        self.proveedor = (conf.get("proveedor") or conf["nombre"]).lower()
        self.prefijo = PREFIJOS.get(self.cli, self.cli)
        self.proc = None
        self.tarea = None        # dict de la tarea en curso
        self.intento = None      # id del intento en la base
        self.log = ""            # jsonl del turno (la interfaz lo sigue en vivo)
        self.inicio = 0.0
        self.fase = "libre"      # libre | trabajando | verificando | deteniendo
        self.detalle = ""
        self.worktree = ""
        self.verif = None        # proceso de verificación
        self.verif_nombre = ""
        self.parada = None       # None | ("usuario"|"tiempo"|"salida"|"reasignar", motivo)
        self.reasignar_a = None  # ejecutor que sigue la tarea tras una reasignación de emergencia

    @property
    def ocupado(self):
        return self.fase != "libre"


class Supervisor:
    def __init__(self, datos=None, cfg=None, base=None):
        self.datos = os.path.abspath(datos or ui.DATOS)
        self.cfg = cfg if cfg is not None else ui.load_config()
        self.db = base or dbmod.abrir(self.datos)
        self.repo = os.path.abspath(self.cfg.get("repo") or ".")
        sup = self.cfg.get("supervisor") or {}
        self.max_intentos = int(sup.get("max_intentos", 3))
        self.rama_base = sup.get("rama_base") or self.cfg.get("rama_principal") or "main"
        self.wt_dir = os.path.abspath(sup.get("worktrees") or (self.repo.rstrip("\\/") + "-wt"))
        self.detener_si_vacio = sup.get("detener_si_vacio", True)
        self.espera_cuota = tiempos.tiempo(self.cfg, "supervisor.espera_cuota_min") * 60
        self.respaldo = sup.get("respaldo") or {}
        self.duda_detiene = sup.get("duda_detiene", True)
        self.db.compartidos = publicar.compartidos(self.cfg)
        self._ult_latido = 0.0
        self._medidas, self._ult_memoria, self.falta_memoria = {}, 0.0, ""
        self.entrada = os.path.join(self.datos, "entrada")
        lim = self.cfg.get("limites") or {}
        self.tope_dia = lim.get("tokens_por_dia") or None
        pct = lim.get("aviso_tope_pct", 70)
        self.aviso_tope_pct = pct if isinstance(pct, (int, float)) and not isinstance(pct, bool) and 0 <= pct < 100 else 70
        self.tope_dia_ejecutor = lim.get("tokens_por_dia_ejecutor") or {}
        self.racha_max = int(lim.get("intentos_sin_avance", 4) or 0)
        confs = sup.get("ejecutores") or [{"nombre": c.get("nombre", k), "cli": k}
                                          for k, c in (self.cfg.get("ejecutores") or {}).items()]
        if (self.cfg.get("mecanico") or {}).get("activo", True) and not any(c["cli"] == "mecanico" for c in confs):
            confs = list(confs) + [{"nombre": "Mecánico", "cli": "mecanico"}]  # corre comandos sin IA ni tokens
        # Mini harness (docs/PLAN-mini-harness.md): el principal ve a cada satélite como un ejecutor remoto.
        self.rol = (self.cfg.get("rol") or "principal").lower()
        coord = self.cfg.get("coordinacion") or {}
        self.remoto = coord.get("remoto") or "origin"
        self.intervalo = tiempos.tiempo(self.cfg, "coordinacion.intervalo_s")
        self.plazo_satelite = tiempos.plazo_satelite(self.cfg) * 60  # 0 = sin límite
        self.esperar_tareas = bool(coord.get("esperar", self.rol == "satelite"))
        self.mi_nombre = (self.cfg.get("satelite") or {}).get("nombre", "") if self.rol == "satelite" else "principal"
        confs = list(confs) + [{"nombre": x["nombre"], "cli": "satelite"} for x in satelites_de(self.cfg)]
        self._canal_obj, self._ult_sync, self._revisado_en = None, 0.0, -1.0
        self.externos = []            # ranuras temporales: trabajo propio de un satélite que se verifica aquí
        self._archivos_externos = []  # archivos que un satélite anunció que está tocando (no se asignan)
        if self.rol == "satelite":  # sus tareas propias no chocan con los números del principal
            self.db.poner_meta("prefijo_id", f"S-{sat.slug(self.mi_nombre)}-")
        self.slots = [Slot(c) for c in confs]
        self.lock = threading.RLock()
        self.terminado = False
        self.motivo_fin = ""
        self._ult_publicar, self._proc_publicar, self._cortes_publicar = 0.0, None, {}
        self._hilo = None
        self._parar = threading.Event()
        self.estado_dir = os.path.join(self.datos, "estado")
        self.logs_dir = os.path.join(self.datos, "logs")
        os.makedirs(self.estado_dir, exist_ok=True)
        os.makedirs(self.logs_dir, exist_ok=True)
        retomadas = self._retomar()
        n = self.db.recuperar(excepto=retomadas)
        if n:
            self._ev("arranque", f"{n} tarea(s) interrumpida(s) volvieron a la cola")

    # ------------------------------------------------------------------------------------------- reinicio en caliente
    def _guardar_slot(self, s):
        if s in getattr(self, "externos", ()):  # ranura temporal de trabajo externo: no se retoma tras un reinicio
            return
        self._guardar_slot_real(s)

    def _guardar_slot_real(self, s):
        """Lo necesario para que otro supervisor (tras un reinicio en caliente) siga lo que hace este ejecutor."""
        if not s.tarea:
            self.db.borrar_meta(f"slot:{s.nombre}")
            return
        self.db.poner_meta(f"slot:{s.nombre}", json.dumps({
            "tarea": s.tarea["id"], "intento": s.intento, "log": s.log, "inicio": s.inicio, "worktree": s.worktree,
            "fase": s.fase, "detalle": s.detalle, "verif_nombre": s.verif_nombre, "parada": s.parada,
            "reasignar_a": s.reasignar_a}, ensure_ascii=False))

    def _retomar(self):
        """Ejecutores que seguían trabajando cuando el supervisor anterior se reinició: se siguen por sus archivos."""
        retomadas = set()
        for s in self.slots:
            crudo = self.db.meta(f"slot:{s.nombre}")
            if not crudo:
                continue
            try:
                d = json.loads(crudo)
            except ValueError:
                continue
            t = self.db.tarea(d.get("tarea"))
            if not t or t["estado"] not in dbmod.ACTIVOS:
                self.db.borrar_meta(f"slot:{s.nombre}")
                continue
            s.tarea, s.intento, s.log, s.inicio = t, d["intento"], d["log"], d["inicio"]
            s.worktree, s.fase, s.detalle = d["worktree"], d["fase"], d.get("detalle", "")
            s.verif_nombre, s.reasignar_a = d.get("verif_nombre", ""), d.get("reasignar_a")
            s.parada = tuple(d["parada"]) if d.get("parada") else None
            base = os.path.join(self.estado_dir, f"{s.prefijo}-{t['id']}")
            s.proc = None if s.fase == "remoto" else Seguimiento(base + ".vivo.json", base + ".json", s.inicio)
            if s.fase == "verificando":
                v = os.path.join(self.estado_dir, f"verificacion-{s.verif_nombre}")
                s.verif = Seguimiento(v + ".vivo.json", v + ".json", s.inicio, verificacion=True)
            retomadas.add(t["id"])
            self._ev("arranque", f"{s.nombre}: retoma {t['id']} ({s.fase}); el ejecutor siguió trabajando", t["id"],
                     s.nombre)
        return retomadas

    # ------------------------------------------------------------------------------------------- control
    @property
    def pausado(self):
        return self.db.meta("pausa") == "1" or ui.pausado(self.cfg)

    def pausar(self, motivo="pedido por el usuario"):
        self.db.poner_meta("pausa", "1")
        self.db.poner_meta("pausa_motivo", motivo)
        self._ev("pausa", f"En pausa: {motivo}. Lo que está en curso termina; no se lanza nada nuevo.")

    def _publicaciones_por_subir(self):
        """Las aceptadas que esperan en la fila sin un proceso que las suba. En pausa no: sus pruebas no arrancarían."""
        from harness.nucleo import comandos
        return [] if ui.pausado(self.cfg) else comandos.publicaciones_cortadas(self.db)

    def _publicar_fila(self):
        """Sube la primera de la fila en su propio proceso (corre pruebas: minutos). Aparte, no la corta ni el plazo de la
        terminal que dio el veredicto ni un reinicio en caliente."""
        if time.time() - self._ult_publicar < 2 or (self._proc_publicar and self._proc_publicar.poll() is None):
            return
        self._ult_publicar = time.time()
        por_subir = self._publicaciones_por_subir()
        if not por_subir:
            return
        from harness.nucleo import comandos
        tid = por_subir[0]
        cortada = next((x[2] for x in comandos.fila_de_publicacion(self.db) if x[0] == tid), "")
        veces = self._cortes_publicar[tid] = self._cortes_publicar.get(tid, 0) + bool(cortada)
        if veces > 3:
            texto = "su publicación se cortó varias veces sin terminar"
            self.db.poner_meta(f"publicar_pendiente:{tid}", texto)
            self.db.borrar_meta(f"publicar_fila:{tid}")
            self.db.borrar_meta(f"publicando:{tid}")
            self._cortes_publicar.pop(tid)
            self._ev("bloqueo", f"{tid}: aceptada pero sin publicar ({texto}); «flujo.cmd publicar {tid}» la reintenta", tid)
            return
        self._ev("publicando", f"{tid}: " + ("su publicación se había cortado; se retoma" if cortada else "publicando"), tid)
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        self._proc_publicar = subprocess.Popen(
            rutas.comando("supervisor", "publicar", tid, "--del-supervisor"), cwd=self.datos,
            env=rutas.entorno(FLUJO_DATOS=self.datos, PYTHONIOENCODING="utf-8"), stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags)
        # Desde ya a nombre de ese proceso: si no llega ni a arrancar, cuenta como un corte.
        self.db.x("UPDATE meta SET valor=json_set(valor, '$.pid', ?) WHERE clave=?",
                  (self._proc_publicar.pid, f"publicar_fila:{tid}"))

    def _publicando(self):
        """¿Hay una subiendo, o por subir? Hasta entonces «correr» no termina."""
        return bool(self._proc_publicar and self._proc_publicar.poll() is None) or bool(self._publicaciones_por_subir())

    def hay_trabajo_nuevo(self):
        """Con el supervisor detenido (cola vacía o pausa): ¿apareció algo que lanzar? Una tarea en cola (un veredicto
        «corrige» o un «reintentar» desde la terminal), un .md en entrada/, y sin pausa ni tope del día."""
        if self._publicaciones_por_subir():
            return True
        if self.pausado or self.tope_dia_alcanzado():
            return False
        quietas = self.db.detenidas()
        return bool([t for t in self.db.tareas("pendiente") if t["id"] not in quietas] or glob.glob(os.path.join(self.entrada, "*.md")))

    def reanudar(self):
        """Quita cualquiera de las pausas. Devuelve por qué no va a seguir (el horario nocturno), o ""."""
        ui.quitar_pausa(self.db)
        aviso = ui.aviso_de_cierre(self.cfg)
        if aviso:
            return aviso
        self._ev("pausa", "Reanudado")
        if self.terminado:  # se había detenido por la pausa: vuelve a andar
            self.terminado = False
            self.iniciar()
        return ""

    # ------------------------------------------------------------------------------------------- topes
    def consumo_tarea(self, tid):
        return sum(i["total"] or 0 for i in self.db.intentos(tid))

    def consumo_hoy(self):
        return {c["ejecutor"]: c["total"] or 0 for c in self.db.consumo()}

    def tope_dia_alcanzado(self):
        return bool(self.tope_dia) and sum(self.consumo_hoy().values()) >= self.tope_dia

    def _revisar_topes_del_dia(self):
        hoy = self.consumo_hoy()
        manana = dbmod.inicio_del_dia() + 86400 + 60
        for nombre, tope in self.tope_dia_ejecutor.items():
            if tope and hoy.get(nombre, 0) >= tope and not self.db.sin_cuota(nombre):
                self.db.poner_sin_cuota(nombre, manana)
                self._ev("limite", f"{nombre} llegó a su tope diario ({hoy[nombre]:,} de {tope:,} tokens): queda "
                                   f"fuera hasta mañana y sus tareas pasan a otro".replace(",", " "), ejecutor=nombre)
        self._revisar_peticiones()
        if self.tope_dia_alcanzado() and self.db.meta("tope_dia_avisado") != str(int(manana)):
            self.db.poner_meta("tope_dia_avisado", int(manana))
            self._ev("limite", f"Tope diario alcanzado ({sum(hoy.values()):,} de {self.tope_dia:,} tokens): no se lanza "
                               "nada nuevo hasta mañana; lo que corre termina".replace(",", " "))

    # ------------------------------------------------------------------------------------------- mecánico
    def _revisar_peticiones(self):
        """«max_peticiones_dia»: un ejecutor por API al que no le alcanzan las de hoy para una tarea suya típica queda fuera
        hasta que su proveedor empiece otro día. Empezarla solo dejaría un turno a medias."""
        for s in self.slots:
            conf = configuracion.conf_de(self.cfg, s.cli, s.nombre) if not s.ocupado else {}
            tope = dia.tope(conf) if conf.get("api") else 0
            if not tope or self.db.sin_cuota(s.nombre):
                continue
            prov = str(conf["api"]).lower()
            n = dia.peticiones(self.datos, s.nombre, prov)
            if n and tope - n < min(tope, self._peticiones_tipicas(s.nombre)):
                hasta = dia.hoy(prov)[1] + 60
                self.db.poner_sin_cuota(s.nombre, hasta)
                self._ev("limite", f"{s.nombre}: lleva {n} de {tope} peticiones hoy y no le alcanzan para otra tarea; queda "
                                   f"fuera hasta las {dbmod.hora_de(hasta)}", ejecutor=s.nombre)

    def _peticiones_tipicas(self, nombre):
        """La mediana de sus últimos cinco turnos; 1 si todavía no hay con qué medir."""
        ult = self.db.q("SELECT id, log FROM intentos WHERE ejecutor=? AND fin IS NOT NULL AND log<>'' ORDER BY id DESC LIMIT 5",
                        (nombre,))
        for x in ult:
            if x["id"] not in self._medidas:
                self._medidas[x["id"]] = (medidas.medir(self.db.abs(x["log"])) or {}).get("peticiones", 0)
        xs = sorted(self._medidas[x["id"]] for x in ult if self._medidas[x["id"]])
        return xs[len(xs) // 2] if xs else 1

    def _repetir_por_memoria(self, s, que, verificar=False):
        """Falló porque la PC se quedó sin memoria: no es de la tarea. Vuelve a la cola sin gastar intento, y sale cuando
        haya memoria. Tras un par de veces deja de suponerse: False, y cuenta como cualquier fallo."""
        t = self.db.tarea(s.tarea["id"])
        n = int(self.db.meta(f"sin_memoria:{t['id']}") or 0) + 1
        if n > memoria.VECES or s.cli == "satelite":
            self.db.borrar_meta(f"sin_memoria:{t['id']}")
            return False
        self.db.poner_meta(f"sin_memoria:{t['id']}", n)
        if verificar:  # el trabajo está hecho: solo se vuelve a probar
            self.db.poner_meta(f"solo_verificar:{t['id']}", "1")
        self.db.actualizar(t["id"], estado="pendiente", asignada=None,
                           max_intentos=(t.get("max_intentos") or self.max_intentos) + 1)
        self._ev("reintento", f"{t['id']}: {que} falló porque la PC se quedó sin memoria; se repite cuando haya, sin gastar "
                              f"intento ({n} de {memoria.VECES})", t["id"], s.nombre)
        self._liberar(s)
        return True

    def _cortada_por_tiempo(self, s, limite):
        """Las pruebas pasaron de su límite sin que ninguna fallara: puede ser la PC cargada, no la tarea. Se repiten una vez
        sin gastar intento ni IA; si vuelve a pasar, lo decide el orquestador."""
        tid, clave = s.tarea["id"], f"sin_tiempo:{s.tarea['id']}"
        if s.cli == "satelite":
            return False
        segunda = bool(self.db.meta(clave))
        self.db.poner_meta(f"solo_verificar:{tid}", "1")
        cambio = {"asignada": None, "max_intentos": (self.db.tarea(tid).get("max_intentos") or self.max_intentos) + 1}
        if segunda:
            self.db.borrar_meta(clave)
            self.db.actualizar(tid, estado="bloqueada", nota=SIN_TIEMPO + limite, **cambio)
            self._ev("bloqueo", f"{tid}: {SIN_TIEMPO}{limite}. Pasó dos veces y ninguna prueba falló. Si es lentitud, sube el "
                                f"límite y «flujo.cmd reintentar {tid}» solo la verifica; si la tarea las dejó colgadas, "
                                "«veredicto … corrige»", tid, s.nombre)
        else:
            self.db.poner_meta(clave, "1")
            self.db.actualizar(tid, estado="pendiente", **cambio)
            self._ev("reintento", f"{tid}: las pruebas se cortaron a los {limite}. Ninguna falló: se repiten una vez, sin gastar "
                                  "intento", tid, s.nombre)
        self._liberar(s)
        return True

    def _pruebas_sin_memoria(self, s):
        """Otra vez sin memoria tras las repeticiones. El trabajo está hecho: llamar a la IA gastaría un turno buscando un fallo
        que quizá no existe (SXGPC T171). Lo decide el orquestador."""
        tid = s.tarea["id"]
        self.db.poner_meta(f"solo_verificar:{tid}", "1")
        self.db.actualizar(tid, estado="bloqueada", asignada=None, nota=f"{SIN_MEMORIA}{memoria.VECES + 1} veces seguidas",
                           max_intentos=(self.db.tarea(tid).get("max_intentos") or self.max_intentos) + 1)
        self._ev("bloqueo", f"{tid}: {SIN_MEMORIA}{memoria.VECES + 1} veces seguidas. Con memoria libre, «flujo.cmd reintentar {tid}» "
                            "solo la verifica; si es la tarea la que gasta de más, «veredicto … corrige»", tid, s.nombre)
        self._liberar(s)

    def _cuenta_llena(self, s, sin=None):
        """¿Ya trabajan a la vez los que admite su cuenta? («limites.a_la_vez»: {"gemini": 1}, por «proveedor»). Verificar no
        gasta de la cuenta y no cuenta. `sin`: uno que está por soltar su turno."""
        tope = ((self.cfg.get("limites") or {}).get("a_la_vez") or {}).get(s.proveedor)
        if not isinstance(tope, int) or isinstance(tope, bool) or tope < 1:
            return False
        return sum(x is not s and x is not sin and x.proveedor == s.proveedor and x.fase in ("trabajando", "deteniendo")
                   for x in self.slots) >= tope

    def _sin_memoria(self):
        """Por qué no se lanza nada ahora mismo, o "". Avisa una vez por episodio."""
        if time.time() - self._ult_memoria >= 2:
            self._ult_memoria, antes, self.falta_memoria = time.time(), self.falta_memoria, memoria.falta(self.cfg)
            if self.falta_memoria and not antes:
                self._ev("limite", f"{self.falta_memoria}: no se lanza nada nuevo hasta que se libere")
            elif antes and not self.falta_memoria:
                self._ev("supervisor", "Ya hay memoria: se sigue lanzando")
        return self.falta_memoria

    def _fin_mecanico(self, s, est, status):
        """El mecánico terminó: su extracto queda como resultado (lo reciben las tareas que dependen de esta). Si
        cambió archivos y la tarea lo pide, se verifica como cualquier otra; si no, queda hecha (o fallida, con el
        error como resultado). No reintenta ni cuenta para la pausa sin avance: correrlo igual daría lo mismo."""
        tid = s.tarea["id"]
        resultado = self._leer(est.get("respuesta")).strip() or f"sin salida ({status})"
        self.db.poner_resultado(s.intento, resultado)
        primera = resultado.splitlines()[0]
        # También lo que ya traía su rama: al reintentar un comando que reprobó, correrlo otra vez no cambia nada, y sin esto
        # quedaba aceptada con el cambio malo.
        if status == "SUCCESS" and s.tarea.get("verificar", 1) and (est.get("cambios") or any(self._avance(s.worktree, tid))):
            self._verificar(s)
            return
        if status == "SIN_MEMORIA" and self._repetir_por_memoria(s, "el comando"):
            return
        ok = status == "SUCCESS"
        self.db.actualizar(tid, estado="aceptada" if ok else "fallida", asignada=None, nota=primera)
        if getattr(s, "clave_cache", None) and not est.get("cambios"):
            self.db.poner_meta(f"cache:{s.clave_cache}", json.dumps({"ok": ok, "resultado": resultado},
                                                                    ensure_ascii=False))
        esperan = [] if ok else [t["id"] for t in self.db.tareas("pendiente") if tid in (t.get("depende") or [])
                                 and not self.db.lista_para(t, tid)]
        self._ev("mecanico", f"{tid}: el mecánico terminó · {primera}"
                 + (f" · {', '.join(esperan)} espera(n) a que se resuelva" if esperan else ""), tid, s.nombre)
        self._liberar(s)

    def _clave_cache(self, s, t):
        """Clave de la caché: pasos + árbol de la rama base + lo que la receta declare fuera de git («incluye»:
        carpetas por tamaño y fecha de sus archivos, aunque git las ignore; «env:VAR» por su valor). None si la tarea
        no pidió caché (va desactivada por omisión: un «pasó» falso es peor que correr dos veces)."""
        cache = t.get("cache")
        if not cache or t.get("rama"):  # con rama ya corrió: su árbol puede traer cambios que la clave no ve
            return None
        arbol = self._git(self.repo, "rev-parse", f"{self.rama_base}^{{tree}}", check=False).stdout.strip()
        partes = [json.dumps(t["pasos"]), arbol]
        # Nace de las ramas de sus dependencias: lo que traen también cambia el resultado.
        partes += [self._git(self.repo, "rev-parse", "-q", "--verify", f"refs/heads/tarea/{d}", check=False).stdout.strip()
                   for d in t.get("depende") or []]
        if any(mec.es_llamada(p) for p in t["pasos"]):  # cambiar mec.txt también cambia lo que corre
            partes.append(self._leer(os.path.join(self.datos, mec.ARCHIVO)))
        wt = os.path.join(self.wt_dir, slug(s.nombre))
        for x in (cache.get("incluye") if isinstance(cache, dict) else None) or []:
            if x.startswith("env:"):
                partes.append(f"{x}={os.environ.get(x[4:], '')}")
                continue
            for raiz, _, archivos in os.walk(os.path.join(wt, x)):
                for f in sorted(archivos):
                    p = os.path.join(raiz, f)
                    try:
                        st = os.stat(p)
                    except OSError:
                        continue
                    partes.append(f"{os.path.relpath(p, wt)}:{st.st_size}:{st.st_mtime_ns}")
        return hashlib.sha256("\n".join(partes).encode("utf-8")).hexdigest()[:24]

    def _desde_cache(self, s, t):
        clave = self._clave_cache(s, t)
        s.clave_cache = clave
        guardado = self.db.meta(f"cache:{clave}") if clave else None
        if not guardado:
            return False
        d = json.loads(guardado)
        intento = self.db.nuevo_intento(t["id"], s.nombre, "mecanico", "sin IA", "—")
        self.db.cerrar_intento(intento, "CACHE", {"input_tokens": 0, "output_tokens": 0, "thinking_tokens": 0,
                                                  "cache_read_tokens": 0, "total_tokens": 0}, 0, {})
        self.db.poner_resultado(intento, d["resultado"])
        self.db.actualizar(t["id"], estado="aceptada" if d["ok"] else "fallida", asignada=None,
                           nota="resultado de la caché · " + d["resultado"].splitlines()[0])
        self._ev("mecanico", f"{t['id']}: resultado de la caché (mismo comando sobre el mismo árbol)", t["id"], s.nombre)
        return True

    def _sin_avance(self, ok):
        """Cuenta intentos seguidos sin avance verificado; al llegar al máximo, pausa y pasa a «Para ti»."""
        if ok:
            self.db.poner_meta("racha_sin_avance", 0)
            return
        n = int(self.db.meta("racha_sin_avance") or 0) + 1
        self.db.poner_meta("racha_sin_avance", n)
        if self.racha_max and n >= self.racha_max and self.db.meta("pausa") != "1":
            self.pausar(f"{n} intentos seguidos sin avance verificado")
            self._ev("bloqueo", f"{n} intentos seguidos sin avance verificado: el harness se pausa para que lo "
                                "revises (Para ti). Reanuda con p en la interfaz.")

    def detener(self, slot, motivo="pedido por el usuario", tipo="usuario"):
        """Parada limpia del turno de ese ejecutor (ejecutor.py mata la CLI con sus procesos hijos).
        tipo: «usuario» (la tarea queda bloqueada para que decidas), «tiempo» (cuenta como intento fallido) o
        «salida» (cierre del harness: la tarea vuelve a la cola tal cual)."""
        with self.lock:
            if not slot.tarea:
                return
            if slot.parada and slot.parada[0] == "cambio" and tipo != "cambio":  # manda la última orden: ya no se relanza
                self.db.borrar_meta(f"cambio_ya:{slot.tarea['id']}")
                self.db.poner_meta(f"respuesta_ya:{slot.tarea['id']}", f"pidieron otra cosa mientras se detenía ({motivo}): no se relanza")
            slot.parada = (tipo, motivo)
            if slot.proc and slot.proc.poll() is None:
                with open(self._ruta_detener(slot), "w", encoding="utf-8") as f:
                    f.write(motivo)
                slot.fase, slot.detalle = "deteniendo", motivo
            if slot.verif and slot.verif.poll() is None:
                if isinstance(slot.verif, Seguimiento):  # de antes de un reinicio: se le pide por archivo
                    with open(os.path.join(self.estado_dir, f"verificacion-{slot.verif_nombre}.detener"), "w",
                              encoding="utf-8") as f:
                        f.write(motivo)
                else:
                    ui.matar_arbol(slot.verif)
            self._guardar_slot(slot)

    def detener_todo(self, motivo="pedido por el usuario", tipo="usuario"):
        self.pausar(motivo)
        for s in self.slots:
            self.detener(s, motivo, tipo)

    def ocupados(self):
        return [s for s in self.slots + self.externos if s.ocupado]

    # ------------------------------------------------------------------------------------------- bucle
    def iniciar(self, cada=0.3):
        self._hilo = threading.Thread(target=self._bucle, args=(cada,), daemon=True)
        self._hilo.start()
        return self._hilo

    def parar(self, esperar=False):
        """Detiene el bucle del supervisor (no a los ejecutores). Con esperar, hasta que termine su vuelta en curso:
        así un reinicio en caliente no corta un lanzamiento a la mitad."""
        self._parar.set()
        if esperar and self._hilo and self._hilo is not threading.current_thread():
            self._hilo.join(timeout=60)

    def _bucle(self, cada):
        self._ev("supervisor", f"Supervisor en marcha con {len(self.slots)} ejecutor(es): "
                               + ", ".join(f"{s.nombre} ({s.cli})" for s in self.slots))
        for m in self.db.metas("publicar_pendiente:"):  # descartada o corregida después: ya no hay nada que publicar
            if (self.db.tarea(m["clave"].split(":", 1)[1]) or {}).get("estado") != "aceptada":
                self.db.borrar_meta(m["clave"])
        fin = threading.Event()
        corazon = threading.Thread(target=self._latir_aparte, args=(fin,), daemon=True)
        corazon.start()
        try:
            while not self._parar.is_set() and not self.terminado:
                try:
                    self.paso()
                except Exception as e:  # el supervisor no se cae por un error de una tarea
                    self._ev("error", f"Error del supervisor: {type(e).__name__}: {e}")
                self._parar.wait(cada)
        finally:
            fin.set()
            corazon.join(timeout=15)

    def _latir(self):
        self._ult_latido = time.time()
        self.db.poner_meta("supervisor_latido", self._ult_latido)  # para el orquestador: «el supervisor está corriendo»
        self.db.poner_meta("supervisor_atiende", self._ult_latido)  # sube lo que un veredicto deje en la fila

    def _latir_aparte(self, fin):
        """Una vuelta larga (auditorías, git) no es una caída: el latido va por su lado mientras el bucle viva (SXGPC 050)."""
        while not fin.wait(5):
            try:
                self._latir()
            except Exception:  # la base ocupada: en la próxima
                pass

    def paso(self):
        """Una vuelta: revisa lo que corre y reparte lo pendiente. Se puede llamar a mano (pruebas)."""
        with self.lock:
            if time.time() - self._ult_latido >= 5:
                self._latir()
            self._importar_entrada()
            self._atender_pedidos()
            self._auditar()
            self._sincronizar()
            revisar_remotos = self._revisado_en != self._ult_sync  # solo tras sincronizar (no en cada vuelta)
            self._revisado_en = self._ult_sync
            for s in self.slots + self.externos:
                if s.fase == "remoto":
                    if revisar_remotos:
                        self._revisar_remoto(s)
                elif s.fase in ("trabajando", "deteniendo"):
                    self._vigilar_turno(s)
                elif s.fase == "verificando":
                    self._vigilar_verificacion(s)
            self._revisar_topes_del_dia()
            self._tareas_de_ejecutores_sin_cuota()
            self._publicar_fila()
            if not self.pausado and not self.tope_dia_alcanzado():
                for s in self.slots:
                    if not s.ocupado and not self.db.sin_cuota(s.nombre) and not self._sin_memoria():
                        t = self.db.siguiente(s.nombre, s.cli, self._archivos_externos)
                        if t and t["tipo"] == "ia" and self._cuenta_llena(s) and not self.db.meta(f"solo_verificar:{t['id']}"):
                            continue  # espera a que termine el otro de su misma cuenta
                        if t and t["tipo"] == "ia" and pasada_de_tope(self.db, self.cfg, t["id"]):
                            gasto, tope = self.consumo_tarea(t["id"]), tope_de_tarea(self.db, self.cfg, t["id"])
                            self.db.actualizar(t["id"], estado="bloqueada",
                                               nota=f"tope de tokens por tarea ({gasto:,} de {tope:,})".replace(",", " "))
                            self._ev("limite", f"{t['id']}: llegó al tope de tokens por tarea; pasa a «Para ti»",
                                     t["id"])
                        elif t and t["tipo"] == "comando" and self._desde_cache(s, t):
                            pass  # mismo comando sobre el mismo árbol: el resultado guardado basta
                        elif t and t["tipo"] == "ia" and not ui.verificacion(self.cfg).get("pruebas"):
                            # Sin pruebas no se acepta nada: lanzar a la IA solo gastaría el turno (2026-12-13).
                            self.db.actualizar(t["id"], estado="bloqueada", asignada=None,
                                               nota="el proyecto no define verificacion.pruebas: sin pruebas no se "
                                                    "acepta nada, así que no se lanza (flujo.cmd revisar)")
                            self._ev("bloqueo", f"{t['id']}: el proyecto no define pruebas; no se lanza para no "
                                                "gastar el turno", t["id"])
                        elif t:
                            self._lanzar(s, t)
            if self.detener_si_vacio and not self.ocupados() and not self.esperar_tareas \
                    and not self._publicando():
                pendientes = self.db.tareas("pendiente")
                if not pendientes and self.rol == "satelite":
                    self._reportar_satelite()  # lo último que terminó, antes de detenerse
                if not pendientes:
                    self._auditar()  # la última tarea pudo cerrarse en esta misma vuelta
                    self.terminado = True
                    self.motivo_fin = "No queda trabajo: cola vacía y ningún ejecutor ocupado."
                    self._ev("supervisor", self.motivo_fin)
                elif len(self.db.detenidas()) == len(pendientes):
                    self._auditar()
                    self.terminado = True
                    self.motivo_fin = (f"No queda trabajo que pueda salir: {len(pendientes)} tarea(s) retenidas, a la espera "
                                       "de un veredicto, de una que se detuvo o que se esperan entre sí (flujo.cmd cola)")
                    self._ev("supervisor", self.motivo_fin)
                elif self.pausado or self.tope_dia_alcanzado():
                    # Queda trabajo pero no se puede lanzar: el supervisor se detiene con el motivo (la interfaz lo
                    # muestra y «p» lo reanuda; «correr» termina y avisa).
                    self._auditar()
                    self.terminado = True
                    self.motivo_fin = (f"En pausa ({ui.motivo_de_pausa(self.cfg, self.db)}): "
                                       f"{len(pendientes)} tarea(s) esperan" if self.pausado else
                                       f"Tope diario alcanzado: {len(pendientes)} tarea(s) esperan a mañana")
                    self._ev("supervisor", self.motivo_fin)

    # ------------------------------------------------------------------------------------------- lanzar
    def _git(self, cwd, *args, check=True):
        r = subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, encoding="utf-8",
                           errors="replace")
        if check and r.returncode != 0:
            raise RuntimeError(f"git {' '.join(args)}: {(r.stderr or r.stdout).strip()[:300]}")
        return r

    def _preparar_worktree(self, s, tarea, reintento):
        wt = os.path.join(self.wt_dir, slug(s.nombre))
        if not os.path.isdir(os.path.join(wt, ".git")) and not os.path.isfile(os.path.join(wt, ".git")):
            os.makedirs(self.wt_dir, exist_ok=True)
            self._git(self.repo, "worktree", "prune", check=False)
            self._git(self.repo, "worktree", "add", "-f", "--detach", wt, self.rama_base)
        rama = f"tarea/{tarea['id']}"
        actual = self._git(wt, "rev-parse", "--abbrev-ref", "HEAD", check=False).stdout.strip()
        desde = self.rama_base
        pub = publicar.config_publicar(self.cfg)
        remota = f"{pub['remoto']}/{pub['rama']}"
        if self.rol == "satelite":
            pub, remota = dict(pub, activo=True), f"{self.remoto}/{self.rama_base}"
        if pub["activo"] and self._git(wt, "rev-parse", "--verify", "-q", f"refs/remotes/{remota}",
                                       check=False).returncode == 0:
            desde = remota  # con publicación activa, lo último publicado (el checkout del usuario no se toca)
        # Las dependencias cuyo trabajo todavía no está en lo publicado: hay que traerlo de su rama. También las de comando: un
        # guion que cambia archivos deja su rama igual que una IA, y la que esperaba salía sin ellos (SXGPC 046).
        faltan = [(d["id"], d["rama"]) for d in (self.db.tarea(x) for x in tarea.get("depende") or [])
                  if d and d.get("rama") and d["estado"] in ("por_revisar", "aceptada")
                  and self._git(wt, "rev-parse", "--verify", "-q", f"refs/heads/{d['rama']}", check=False).returncode == 0
                  and not publicar.contiene(wt, d["rama"], desde)]
        if reintento and actual == rama:  # reintento en el mismo worktree: se conserva lo que dejó el intento anterior
            self._al_dia(wt, tarea, rama, desde, faltan, pub, reintento=True)
            return wt, rama
        # tarea nueva, o una que llega de otro ejecutor (emergencia): worktree limpio y la rama de la tarea
        self._guardar_lo_de_otra(wt, actual)
        self._git(wt, "reset", "-q", "--hard")
        self._git(wt, "clean", "-qfd")
        existe = self._git(wt, "rev-parse", "--verify", "-q", f"refs/heads/{rama}", check=False).returncode == 0
        for _, r in faltan:
            self._soltar_rama(r, wt)
        if reintento and existe:
            self._soltar_rama(rama, wt)
            self._git(wt, "checkout", "-q", rama)
        else:  # nace de la rama de la primera dependencia sin publicar (con sus cambios), o de lo publicado
            self._git(wt, "checkout", "-q", "-B", rama, faltan[0][1] if faltan else desde)
            nacio_de, faltan = (faltan[0][0] if faltan else None), faltan[1:]
            self._al_dia(wt, tarea, rama, desde, faltan, pub, nacio_de=nacio_de)
            return wt, rama
        self._al_dia(wt, tarea, rama, desde, faltan, pub, reintento=True)
        return wt, rama

    def _al_dia(self, wt, tarea, rama, desde, faltan, pub, reintento=False, nacio_de=None):
        """Antes de cada intento, también de un reintento: la rama de la tarea trae lo publicado después de que naciera y el
        trabajo de sus dependencias que aún no se publicó (SXGPC T084: tres reintentos sobre una rama vieja, sin el guion que
        ya estaba publicado). Un choque con una dependencia sin publicar se espera: al publicarse, queda resuelto. Uno con lo
        publicado, en un reintento, no: es el propio trabajo de la tarea, y se avisa."""
        otras = [(None, desde)] + [(dep, r) for dep, r in faltan]
        otras = [(dep, r) for dep, r in otras if self._git(wt, "rev-parse", "--verify", "-q", r, check=False).returncode == 0
                 and not publicar.contiene(wt, r, "HEAD")]
        if not otras:
            return
        if self._estado_arbol(wt)[0]:  # lo que dejó el intento anterior sin commit, primero a salvo
            error = self._commit_provisional(wt, f"WIP {tarea['id']}: avance antes de traer lo nuevo")
            if error:
                self._ev("error", f"{tarea['id']}: no se pudo poner al día ({error}); sigue con su rama como estaba", tarea["id"])
                return
        for dep, r in otras:
            if self._unir(wt, rama, r, pub):
                continue
            chocan = self._git(wt, "diff", "--name-only", "--diff-filter=U", check=False).stdout.split()
            self._git(wt, "merge", "--abort", check=False)
            dep = dep or nacio_de or next((d for d, _ in faltan), None)
            detalle = (f"la rama de {tarea['id']} choca con {r}" if reintento and not faltan else
                       f"la rama de {dep or tarea['id']} choca con {r}") + (f" en {', '.join(chocan[:5])}" if chocan else "")
            if dep and pub["activo"] and not self.db.meta(f"publicada:{dep}"):
                self._git(wt, "checkout", "-q", "--detach", check=False)  # la rama vuelve a tomarse cuando le toque
                raise EsperaPublicacion(dep, detalle)
            self._ev("bloqueo", f"{tarea['id']}: {detalle}; sigue sin eso", tarea["id"])

    def _unir(self, wt, rama, otra, pub):
        """Une `otra` a la rama del worktree. Un choque trivial (los dos agregaron renglones) se resuelve solo. ¿Quedó unida?"""
        r = self._git(wt, *self._identidad(wt), "merge", "-q", "--no-verify", "-m", f"Unión de {otra} en {rama}", otra, check=False)
        return r.returncode == 0 or (publicar.resolver_triviales(wt, pub.get("union") or []) is not None and self._git(
            wt, *self._identidad(wt), "commit", "-q", "--no-verify", "--no-edit", check=False).returncode == 0)

    def _preparar_commit(self, wt, del_ejecutor):
        """Prepara (git add) lo que va en el commit de la tarea: lo seguido y lo que creó el ejecutor. Devuelve qué quedaría
        fuera, o "". Sin `del_ejecutor` (el supervisor se reinició a mitad), todo.
        «git add -A -- <rutas>» no agrega ninguna si una sola ya no existe: los borrados van con «add -u» y aquí solo lo que
        está en el disco. Antes se le pasaba todo y se ignoraba su error: una tarea que borraba y creaba archivos quedaba en
        verde sin los nuevos (SXGPC T065, 2026-12-16)."""
        r = self._git(wt, "add", "-A" if del_ejecutor is None else "-u", check=False)
        error = r.stderr.strip() if r.returncode else ""
        lista = sorted(x for x in del_ejecutor or () if os.path.lexists(os.path.join(wt, x)))
        for i in range(0, len(lista), 100):
            r = self._git(wt, "--literal-pathspecs", "add", "-A", "--", *lista[i:i + 100], check=False)
            error = error or (r.stderr.strip() if r.returncode else "")
        # La comprobación no depende de que git haya avisado: nada de la tarea puede seguir fuera.
        fuera = {x for x in self._git(wt, "ls-files", "--others", "--exclude-standard", "-z", check=False).stdout.split("\0") if x}
        if del_ejecutor is not None:
            fuera &= del_ejecutor
        fuera |= {x for x in self._git(wt, "diff", "--name-only", "--ignore-submodules=dirty", "-z", check=False).stdout.split("\0")
                  if x}
        if not fuera and not error:
            return ""
        nombres = ", ".join(sorted(fuera)[:8]) + (f" y {len(fuera) - 8} más" if len(fuera) > 8 else "")
        return " · ".join(x for x in (f"fuera: {nombres}" if fuera else "", " ".join(error.split())[:200]) if x)

    def _commit_provisional(self, wt, mensaje):
        """Todo lo que haya en el worktree, a un commit de su rama. Devuelve el error, o "": quien lo llama no puede limpiar ni
        soltar el worktree si algo no se guardó."""
        r = self._git(wt, "add", "-A", check=False)
        if not r.returncode:
            if self._git(wt, "diff", "--cached", "--quiet", check=False).returncode == 0:
                return ""  # no había nada
            r = self._git(wt, *self._identidad(wt), "commit", "-q", "--no-verify", "-m", mensaje, check=False)
        return " ".join((r.stderr or r.stdout).split())[:200] or "git falló" if r.returncode else ""

    def _guardar_lo_de_otra(self, wt, rama):
        """Antes de limpiar el worktree para otra tarea: si la anterior sigue abierta (falló y espera su reintento) y
        dejó cambios sin commit, van a un commit provisional en su rama. Sin esto, el reintento empezaba de cero."""
        if not rama.startswith("tarea/"):
            return
        t = self.db.tarea(rama.split("/", 1)[1])
        if not t or t["estado"] not in ("pendiente", "bloqueada", "fallida") or not self._estado_arbol(wt)[0]:
            return
        error = self._commit_provisional(wt, f"WIP {t['id']}: avance sin terminar, guardado antes de cambiar de tarea")
        if error:
            raise RuntimeError(f"no se pudo guardar el avance de {t['id']}: {error}")
        self._ev("avance", f"{t['id']}: su avance sin terminar queda en {rama} (commit provisional)", t["id"])

    def _avance(self, wt, tid):
        """(archivos sin commit, commits de la tarea) que dejaron los intentos anteriores en ese worktree."""
        sucios = sorted(self._estado_arbol(wt)[0])
        pub = publicar.config_publicar(self.cfg)
        bases = [x for x in (self.rama_base, f"{pub['remoto']}/{pub['rama']}", f"{self.remoto}/{self.rama_base}")
                 if self._git(wt, "rev-parse", "--verify", "-q", x, check=False).returncode == 0]
        log = self._git(wt, "log", "--format=%h %s", "-20", "HEAD", "--not", *bases, check=False).stdout
        return sucios, [x for x in log.splitlines() if re.match(rf"\S+ (?:WIP )?{re.escape(tid)}:", x)]

    def _avance_sin_verificar(self, s):
        """El turno no cambió nada, pero ¿queda trabajo de un intento anterior que nunca se probó (se cortó por cuota,
        por tiempo)? Entonces lo que falta es verificarlo, no otro turno de IA. Lo dice la rama, no lo que se anotó: un turno
        que se cae no llega a anotar qué cambió (SXGPC T186)."""
        for i in reversed(self.db.intentos(s.tarea["id"])[:-1]):
            if (i.get("verificacion") or "").startswith(("OK", "FALLÓ")):
                return False
        return any(self._avance(s.worktree, s.tarea["id"]))

    def _soltar_rama(self, rama, wt_nuevo):
        """Si la rama de la tarea sigue abierta en otro worktree (la tuvo otro ejecutor), lo que quedó sin guardar va a
        un commit provisional y ese worktree la suelta, para que el nuevo la abra con todo el avance."""
        lista = self._git(self.repo, "worktree", "list", "--porcelain", check=False).stdout
        actual = None
        for linea in lista.splitlines():
            if linea.startswith("worktree "):
                actual = linea[len("worktree "):].strip()
            elif linea.strip() == f"branch refs/heads/{rama}" and actual:
                if os.path.normcase(os.path.abspath(actual)) == os.path.normcase(os.path.abspath(wt_nuevo)):
                    continue
                error = self._commit_provisional(
                    actual, f"WIP {rama.split('/')[-1]}: avance que quedó en {os.path.basename(actual)}")
                if error:
                    raise RuntimeError(f"no se pudo guardar el avance de {rama} que está en {actual}: {error}")
                self._git(actual, "checkout", "-q", "--detach", check=False)

    def _componer_prompt(self, s, tarea, n, wt=""):
        if tarea["tipo"] == "comando":  # el mecánico no lee instrucciones: recibe los pasos
            return json.dumps({"tarea": tarea["id"], "pasos": tarea["pasos"]}, ensure_ascii=False)
        partes = [f"TAREA: {tarea['id']}", f"# {tarea['titulo']}"]
        for dep in tarea.get("depende") or []:  # lo que ya corrió el mecánico, resumido: la IA no repite comandos
            d = self.db.tarea(dep) or {"titulo": "?", "estado": "?"}
            r = self.db.resultado(dep)
            partes.append(f"Resultado de {dep} ({d['titulo']}), ya ejecutado por el harness; no lo repitas:\n{r}"
                          if r else f"{dep} ({d['titulo']}) terminó: {d['estado'].replace('_', ' ')}"
                          + (f", rama {d.get('rama')}" if d.get("rama") else ""))
        if tarea.get("descripcion"):
            partes.append(tarea["descripcion"].strip())
        if tarea.get("archivos"):
            partes.append("Archivos de esta tarea (no toques otros): " + ", ".join(tarea["archivos"]))
        ordenes = mec.para_encargo(self.cfg, self.datos, s.nombre)
        if ordenes:
            partes.append(ordenes)
        partes += self._notas(tarea["id"])
        if n > 1:
            partes.append(self._traspaso(tarea, n, wt))
        partes += self._encargos(tarea["id"])
        cambios = bloque_cambios(self.db, tarea["id"])
        texto = "\n\n".join(([cambios] if cambios else []) + self._instrucciones() + partes)
        conf = configuracion.conf_de(self.cfg, s.cli, s.nombre)
        estilo = ui.texto_estilo(self.cfg, conf) if s.cli != "falso" else ""
        return f"{estilo}\n\n{texto}".strip() if estilo else texto

    def _notas(self, tid):
        """Lo que el orquestador agregó a esta tarea con «flujo.cmd nota» (va en cada intento que falte)."""
        notas = json.loads(self.db.meta(f"notas:{tid}") or "[]")
        return ["Notas del orquestador para esta tarea (mandan sobre lo anterior):\n"
                + "\n".join(_vineta(x) for x in notas)] if notas else []

    def _encargos(self, tid):
        """Las correcciones pedidas que nadie terminó todavía: van en cada intento, sea quien sea el ejecutor."""
        xs = self.db.encargos(tid)
        return ["LO QUE HAY QUE CORREGIR O TENER EN CUENTA AHORA (pedido al revisar; en orden: si algo se contradice, vale lo "
                "último):\n" + "\n".join(_vineta(x["texto"]) for x in xs)] if xs else []

    def _traspaso(self, tarea, n, wt=""):
        """Lo que recibe un reintento del anterior: qué falló (las pruebas en rojo, con su mensaje), lo que dejó dicho
        el ejecutor, el motivo del orquestador completo y dónde quedó el avance. Va entero: es poco texto, y volver a
        descubrirlo cuesta un turno."""
        previos = self.db.intentos(tarea["id"])
        ult = previos[-1] if previos else {}
        out = [f"Traspaso del intento {n - 1} (contexto nuevo; esto es lo único que se conserva):",
               f"- Resultado del turno: {ult.get('estado', '?')}"]
        verif = next((i for i in reversed(previos) if i.get("verificacion")), None)
        if verif:
            out.append(f"- Verificación del intento {verif['n']}:\n{verif['verificacion'].strip()}")
        entrega = next((i["entrega"] for i in reversed(previos) if i.get("entrega")), {})
        for clave, nombre in (("decision", "DECISIÓN"), ("duda", "DUDA"), ("pendiente", "PENDIENTE")):
            if (entrega.get(clave) or "").lower().strip(" .«»\"") not in NADA | {""}:
                out.append(f"- {nombre} del ejecutor anterior: {entrega[clave]}")
        # La corrección va completa en su propio bloque (_encargos): aquí solo se repetiría.
        if tarea.get("nota") and not (self.db.encargos(tarea["id"])
                                      and tarea["nota"].startswith(("corrección pedida por", "reintento (orquestador)"))):
            out.append(f"- Nota: {tarea['nota']}")
        if wt:
            sucios, commits = self._avance(wt, tarea["id"])
            if commits:
                out.append("- Avance anterior en commits de tu rama: " + "; ".join(commits[:5]))
            if sucios:
                out.append("- Avance anterior sin commit en tu worktree: " + ", ".join(sucios[:20])
                           + (f" y {len(sucios) - 20} más" if len(sucios) > 20 else ""))
            out.append("- Revísalo antes de seguir; no rehagas lo que ya sirve." if commits or sucios else
                       "- No quedó ningún cambio de los intentos anteriores: partes de la rama base.")
        return "\n".join(out)

    def _instrucciones(self):
        """Lo que va antes de cada tarea: la base del harness (config/instrucciones/base.md, igual para todos los
        proyectos), las lecciones que aprobaste (<datos>/LECCIONES.md) y lo propio del proyecto (<datos>/instrucciones.md, si existe).
        Se leen en cada lanzamiento: un cambio rige desde la próxima tarea."""
        titulo = "## Lecciones aprobadas"
        base = self._leer(rutas.archivo("config", "instrucciones", "base.md")).strip()
        lecciones = aprobadas(self.datos, ya=base)
        if base.endswith(titulo):  # sin lecciones en ella: el título solo no aporta
            base = base[: -len(titulo)].strip()
        if lecciones:  # una base anterior a la 3.6.0 puede traer algunas: van seguidas, bajo el mismo título
            base += ("\n" if titulo in base else f"\n\n{titulo}\n") + "\n".join(lecciones)
        out = [x for x in (base.strip(), self._leer(os.path.join(self.datos, "instrucciones.md")).strip()) if x]
        return out or [INSTRUCCION_ENTREGA]

    def _anotar_leccion(self, s, entrega):
        """La LECCIÓN que propuso el ejecutor va a <datos>/LECCIONES.md; el usuario decide si va en los prompts."""
        texto = (entrega.get("leccion") or "").strip()
        if not texto or texto.lower().strip(" .«»\"") in NADA:
            return
        anotar_leccion(self.datos, texto, s.tarea["id"], s.nombre)
        self._ev("leccion", f"{s.tarea['id']}: {s.nombre} propone una lección (tecla l o flujo.cmd lecciones)", s.tarea["id"],
                 s.nombre)

    def _archivar_prompt(self, s, tarea, n, texto):
        """Prompts/prompts-<fecha>-<tarea>[-<n>].md en el repo del proyecto: lo que se envió, tal cual."""
        carpeta = os.path.join(self.repo, "Prompts")
        os.makedirs(carpeta, exist_ok=True)
        fecha = datetime.date.today().isoformat()
        ruta = os.path.join(carpeta, f"prompts-{fecha}-{tarea['id']}" + (f"-{n}" if n > 1 else "") + ".md")
        modelo, esfuerzo = tarea.get("modelo") or s.modelo, tarea.get("esfuerzo") or s.esfuerzo
        por = (f"asignada por el orquestador a {tarea['ejecutor']}" if tarea.get("ejecutor") == s.nombre
               else "primer ejecutor libre")
        cab = (f"# Prompt {tarea['id']}" + (f" (intento {n})" if n > 1 else "") + f": {tarea['titulo']}\n\n"
               f"- Ejecutor: {s.nombre} ({s.cli}) · {por}\n- Modelo: {modelo or 'el de config.json'}\n"
               f"- Esfuerzo: {esfuerzo or 'el de config.json'}\n- Enviado por: supervisor del harness\n\n")
        with open(ruta, "w", encoding="utf-8") as f:
            f.write(cab + "```text\n" + texto + "\n```\n")
        return ruta, hashlib.sha256(texto.encode("utf-8")).hexdigest()[:16]

    def _ruta_detener(self, s):
        return os.path.join(self.estado_dir, f"{s.prefijo}-{s.tarea['id']}.detener")

    # ------------------------------------------------------------------------------------------- satélites
    def _canal(self):
        if self._canal_obj is None:
            self._canal_obj = sat.Canal(self.repo, self.wt_dir, self.mi_nombre, self.remoto,
                                        publicar.identidad(self.repo))
            self._canal_obj.preparar()
            if self.rol == "principal":
                self._canal_obj.escribir("principal.json", {"principal": True, "proyecto": self.cfg.get("proyecto", "")})
            else:
                self._canal_obj.escribir("satelite.json", {"nombre": self.mi_nombre, "clis": [x.cli for x in self.slots],
                                                           "version": ui.VERSION})
            self._canal_obj.subir("coordinación: presentación")
        return self._canal_obj

    def _sincronizar(self, forzar=False):
        """Cada «coordinacion.intervalo_s» (120 por omisión): ¿cambió algo en GitHub? (ls-remote, sin bajar nada).
        Solo si cambió, trae las ramas de coordinación y actúa. Sin satélites ni rol satélite, no hace nada."""
        if self.rol != "satelite" and not satelites_de(self.cfg):
            return
        if not forzar and time.time() - self._ult_sync < self.intervalo:
            return
        self._ult_sync = time.time()
        canal = self._canal()
        if canal.hay_cambios() or forzar:
            canal.traer()
            if self.rol == "satelite":
                self._git(self.repo, "fetch", "-q", self.remoto, self.rama_base, check=False)
                self._tomar_tareas_satelite()
            else:
                self._recibir_externos()
        if self.rol == "satelite":
            self._reportar_satelite()
        if (self.cfg.get("harness") or {}).get("auto", True):
            estado, texto = sat.actualizar_harness(rutas.RAIZ, (self.cfg.get("harness") or {}).get("remoto", "origin"))
            if estado == "actualizado":
                self._ev("actualizacion", f"Código del harness al día con su repositorio ({texto}); se aplica en "
                                          "caliente tras la autoprueba")
            elif estado == "no" and self.db.meta("aviso_harness") != texto:
                self.db.poner_meta("aviso_harness", texto)
                self._ev("bloqueo", f"El harness no se actualizó solo: {texto}")

    def _texto_para_satelite(self, tarea, n):
        """Lo que viaja al satélite: la tarea, los resultados de sus dependencias y el traspaso. Las instrucciones
        base las pone el satélite (las suyas), igual que su modelo."""
        partes = [bloque_cambios(self.db, tarea["id"]), tarea.get("descripcion") or ""]
        for dep in tarea.get("depende") or []:
            r = self.db.resultado(dep)
            if r:
                partes.append(f"Resultado de {dep}, ya ejecutado por el harness; no lo repitas:\n{r}")
        partes += self._notas(tarea["id"])
        if n > 1:
            partes.append(self._traspaso(tarea, n))
        partes += self._encargos(tarea["id"])
        return "\n\n".join(x for x in partes if x)

    def _lanzar_remoto(self, s, tarea):
        n = (tarea.get("intentos") or 0) + 1
        texto = self._texto_para_satelite(tarea, n)
        prompt, h = self._archivar_prompt(s, tarea, n, texto)  # la regla de registros vale también aquí
        md = (f"# {tarea['titulo']}\n" + (f"- Archivos: {' '.join(tarea['archivos'])}\n" if tarea.get("archivos") else "")
              + (f"- Modelo: {tarea['modelo']}\n" if tarea.get("modelo") else "") + f"- Intento: {n}\n"
              + f"```text\n{texto}\n```\n")
        canal = self._canal()
        canal.escribir(f"tareas/{sat.slug(s.nombre)}/{tarea['id']}.md", md)
        ok, out = canal.subir(f"{tarea['id']} → {s.nombre} (intento {n})")
        if not ok:
            self._ev("error", f"{tarea['id']}: no se pudo enviar a {s.nombre} ({out[-160:]}); se reintenta", tarea["id"])
            return
        s.intento = self.db.nuevo_intento(tarea["id"], s.nombre, "satelite", tarea.get("modelo") or "", "", "", prompt, h)
        self.db.actualizar(tarea["id"], estado="corriendo", asignada=s.nombre, rama=f"tarea/{tarea['id']}")
        s.tarea, s.inicio, s.log, s.worktree = self.db.tarea(tarea["id"]), time.time(), "", ""
        s.fase, s.detalle, s.parada = "remoto", f"{tarea['id']} · enviada a {s.nombre}", None
        self._guardar_slot(s)
        self._ult_sync = 0  # que la próxima vuelta revise GitHub
        self._ev("lanzado", f"{tarea['id']} enviada a {s.nombre} por GitHub (intento {n}): {tarea['titulo']}",
                 tarea["id"], s.nombre)

    def _revisar_remoto(self, s):
        """¿Llegó el resultado del satélite? (de lo ya traído en la última sincronización)."""
        tid, canal = s.tarea["id"], self._canal()
        est = canal.leer_json(s.nombre, f"estado/{tid}.json") or {}
        if est.get("estado") == "tomada" and "tomada" not in s.detalle:
            s.detalle = f"{tid} · tomada por {s.nombre}"
            self._ev("remoto", f"{tid}: {s.nombre} la tomó", tid, s.nombre)
        if est.get("estado") == "espera_cuota" and est.get("hasta") \
                and self.db.meta(f"espera_remota:{tid}") != repr(est["hasta"]):
            # El satélite se quedó sin cuota y la tarea sigue sola allá cuando vuelva: el plazo se corre hasta entonces.
            self.db.poner_meta(f"espera_remota:{tid}", repr(est["hasta"]))
            hora = time.strftime("%H:%M", time.localtime(est["hasta"]))
            s.detalle = f"{tid} · {s.nombre} espera cuota hasta {hora}"
            self.db.actualizar(tid, nota=f"espera cuota en {s.nombre}: sigue sola allá a las {hora}")
            self._ev("remoto", f"{tid}: {s.nombre} se quedó sin cuota; la tarea sigue sola allá a las {hora} "
                               "(el plazo se corre hasta entonces)", tid, s.nombre)
        res = canal.leer_json(s.nombre, f"resultados/{tid}.json")
        if not res or res.get("intento", 0) < (s.tarea.get("intentos") or 1):
            espera = float(self.db.meta(f"espera_remota:{tid}") or 0)
            # El plazo se mide con el reloj del principal.
            if self.plazo_satelite and time.time() > max(s.inicio, espera) + self.plazo_satelite:
                self.db.cerrar_intento(s.intento, "SIN_RESPUESTA")
                self.db.actualizar(tid, estado="bloqueada", asignada=None,
                                   nota=f"sin respuesta de {s.nombre} en {self.plazo_satelite / 60:g} min")
                self._ev("bloqueo", f"{tid}: {s.nombre} no respondió a tiempo; pasa a «Para ti» (se puede reasignar)",
                         tid, s.nombre)
                self._liberar(s)
            return
        self._recibir_resultado(s, res)

    def _recibir_resultado(self, s, res):
        """El resultado de un satélite (asignado o propio): se registra y, si quedó por revisar, se verifica aquí."""
        tid = s.tarea["id"]
        if self.db.meta(f"espera_remota:{tid}"):  # ya no espera cuota: el aviso no sigue en pendientes
            self.db.borrar_meta(f"espera_remota:{tid}")
            if (self.db.tarea(tid).get("nota") or "").startswith("espera cuota"):
                self.db.actualizar(tid, nota="")
        self.db.cerrar_intento(s.intento, res.get("status") or "SUCCESS", res.get("uso"), res.get("duracion_s"),
                               res.get("cambios"))
        if res.get("entrega"):
            self.db.poner_entrega(s.intento, res["entrega"])
        if res.get("estado") != "por_revisar":
            self.db.actualizar(tid, estado="bloqueada", asignada=None, nota=f"de {s.nombre}: {res.get('nota', '')}"[:2000])
            self._ev("bloqueo", f"{tid}: {s.nombre} no pudo terminarla; pasa a «Para ti»", tid, s.nombre)
            self._liberar(s)
            return
        # Verificación cruzada: la rama del satélite se prueba de nuevo aquí antes de quedar por revisar.
        rama_rem, local = res["rama"], f"tarea/{tid}"
        cod = self._git(self.repo, "fetch", "-q", self.remoto, f"+refs/heads/{rama_rem}:refs/remotes/{self.remoto}/{rama_rem}",
                        check=False).returncode
        if cod:
            return  # se reintenta en la próxima sincronización
        wt = os.path.join(self.wt_dir, "verif-" + sat.slug(s.nombre))
        if not os.path.exists(os.path.join(wt, ".git")):
            self._git(self.repo, "worktree", "prune", check=False)
            self._git(self.repo, "worktree", "add", "-f", "--detach", wt, f"{self.remoto}/{rama_rem}")
        self._soltar_rama(local, wt)
        self._git(wt, "reset", "-q", "--hard", check=False)
        self._git(wt, "checkout", "-q", "-B", local, f"{self.remoto}/{rama_rem}")
        self.db.poner_meta(f"remota:{tid}", json.dumps({"satelite": s.nombre, "rama": rama_rem, "worktree": wt}))
        s.worktree = wt
        self._ev("remoto", f"{tid}: llegó el resultado de {s.nombre}; se verifica de nuevo aquí", tid, s.nombre)
        self._verificar(s)

    def _recibir_externos(self):
        """Principal: el trabajo propio de cada satélite (ids S-<nombre>-...) que terminó entra como «por revisar»
        después de verificarlo aquí, igual que una tarea asignada. Y lo que anunciaron que están tocando no se asigna."""
        canal, externos = self._canal(), []
        for x in satelites_de(self.cfg):
            for rel in canal.listar(x["nombre"], "propio/"):
                d = canal.leer_json(x["nombre"], rel) or {}
                if d.get("estado") == "en curso":
                    externos.append(d.get("archivos") or [f".satelite/{x['nombre']}"])  # sin archivos: todo
            for rel in canal.listar(x["nombre"], "resultados/"):
                tid = os.path.basename(rel)[:-5]
                if not tid.startswith("S-") or self.db.tarea(tid) or self.db.meta(f"externo:{tid}"):
                    continue
                res = canal.leer_json(x["nombre"], rel) or {}
                self.db.poner_meta(f"externo:{tid}", "1")
                if res.get("estado") != "por_revisar":
                    continue  # lo que el satélite no terminó es asunto suyo
                self.db.agregar(res.get("titulo") or f"Trabajo de {x['nombre']}", res.get("descripcion", ""),
                                res.get("archivos") or [], ejecutor=x["nombre"], max_intentos=1, id=tid)
                self.db.actualizar(tid, estado="corriendo", asignada=x["nombre"], rama=f"tarea/{tid}")
                s = Slot({"nombre": x["nombre"], "cli": "satelite"})
                s.tarea, s.inicio, s.fase = self.db.tarea(tid), time.time(), "remoto"
                s.intento = self.db.nuevo_intento(tid, x["nombre"], "satelite")
                self.externos.append(s)
                self._ev("remoto", f"{tid}: trabajo propio de {x['nombre']} ({res.get('titulo', '')}); se verifica aquí",
                         tid, x["nombre"])
                self._recibir_resultado(s, res)
            v = (canal.leer_json(x["nombre"], "satelite.json") or {}).get("version", "")
            if v and v.split(".")[0] != ui.VERSION.split(".")[0] and not self.db.meta(f"aviso_version:{x['nombre']}"):
                self.db.poner_meta(f"aviso_version:{x['nombre']}", v)
                self._ev("bloqueo", f"{x['nombre']} usa el harness {v} y este es {ui.VERSION}: conviene igualar versiones")
        self._archivos_externos = externos

    def _anunciar_propio(self, tarea, estado):
        """Satélite: avisa al principal qué archivos toca su trabajo propio, para que no le asigne nada encima."""
        canal = self._canal()
        canal.escribir(f"propio/{tarea['id']}.json", {"estado": estado, "titulo": tarea["titulo"],
                                                      "archivos": tarea.get("archivos") or [], "hora": time.time()})
        canal.subir(f"{tarea['id']}: {estado}")

    def _tomar_tareas_satelite(self):
        """Satélite: las tareas que el principal le asignó (tareas/<yo>/) entran a su cola local con el mismo id. Si el
        principal la reenvía (corrección o reintento), se actualiza y vuelve a la cola."""
        canal, yo = self._canal(), sat.slug(self.mi_nombre)
        if not canal.leer_json("principal", "principal.json"):
            return  # sin principal registrado en el repositorio no se toma nada
        autor = (self.cfg.get("coordinacion") or {}).get("principal_autor")
        if autor:
            real = self._git(self.repo, "log", "-1", "--format=%ae", f"{self.remoto}/{sat.PREFIJO}principal",
                             check=False).stdout.strip()
            if real.lower() != autor.lower():
                if self.db.meta("aviso_autor") != real:
                    self.db.poner_meta("aviso_autor", real)
                    self._ev("bloqueo", f"Las tareas del principal las firmó «{real}», no «{autor}»: no se toman")
                return
        for rel in canal.listar("principal", f"tareas/{yo}/"):
            tid = os.path.basename(rel)[:-3]
            md = canal.leer("principal", rel) or ""
            huella = hashlib.sha256(md.encode("utf-8")).hexdigest()[:16]
            if self.db.meta(f"importada:{tid}") == huella:
                continue
            try:
                t = leer_tarea_md(md)
            except ValueError as e:
                self._ev("error", f"{tid}: tarea del principal ilegible ({e})", tid)
                continue
            t["ejecutor"] = None  # aquí la hace cualquiera de mis ejecutores
            previa = self.db.tarea(tid)
            if previa is None:
                encolar(self.db, self.cfg, t, self.max_intentos, id=tid)
            elif previa["estado"] not in dbmod.ACTIVOS:
                self.db.actualizar(tid, descripcion=t["descripcion"], estado="pendiente",
                                   max_intentos=(previa.get("intentos") or 0) + self.max_intentos)
            self.db.poner_meta(f"importada:{tid}", huella)
            n = re.search(r"^- Intento:\s*(\d+)", md, re.M)
            self.db.poner_meta(f"intento_principal:{tid}", n.group(1) if n else "1")
            self.db.borrar_meta(f"reportada:{tid}")
            canal.escribir(f"estado/{tid}.json", {"estado": "tomada", "hora": time.time()})
            self._ev("remoto", f"{tid}: llegó del principal y entra a la cola", tid)
        # limpieza: lo que el principal ya cerró (su archivo desapareció) se borra de mi rama
        vigentes = {os.path.basename(x)[:-3] for x in canal.listar("principal", f"tareas/{yo}/")}
        for rel in canal.listar(yo, "resultados/") + canal.listar(yo, "estado/"):
            if os.path.basename(rel)[:-5] not in vigentes:
                canal.borrar(rel)
        canal.subir(f"coordinación de {self.mi_nombre}")

    def _reportar_satelite(self):
        """Satélite: lo que terminó (por revisar o bloqueado) sube a GitHub: su rama con los registros y el resultado.
        Una tarea del principal que espera cuota aquí también se avisa (estado «espera_cuota» con la hora de vuelta),
        para que el principal no la dé por perdida mientras sigue sola."""
        canal, cambios = self._canal(), False
        for t in self.db.tareas("pendiente"):
            if not self.db.meta(f"importada:{t['id']}") or not (t.get("nota") or "").startswith("espera cuota"):
                continue
            hasta = self.db.sin_cuota(t["ejecutor"] or "") or 0
            if hasta and self.db.meta(f"espera_avisada:{t['id']}") != repr(hasta):
                canal.escribir(f"estado/{t['id']}.json", {"estado": "espera_cuota", "hasta": hasta,
                                                          "hora": time.time()})
                self.db.poner_meta(f"espera_avisada:{t['id']}", repr(hasta))
                self._ev("remoto", f"{t['id']}: aviso al principal: espera cuota hasta "
                                   f"{time.strftime('%H:%M', time.localtime(hasta))}", t["id"])
                cambios = True
        for t in self.db.tareas("por_revisar", "bloqueada", "fallida"):
            propia = t["id"].startswith(self.db.meta("prefijo_id") or "\0")
            if (not self.db.meta(f"importada:{t['id']}") and not propia) \
                    or self.db.meta(f"reportada:{t['id']}") == repr(t["actualizada"]):
                continue
            if propia:
                canal.borrar(f"propio/{t['id']}.json")  # ya no está «en curso»
            its = self.db.intentos(t["id"])
            ult = its[-1] if its else {}
            totales = [i["total"] for i in its if i["total"] is not None]
            uso = {"total_tokens": sum(totales),
                   "input_tokens": sum(i["entrada"] or 0 for i in its), "output_tokens": sum(i["salida"] or 0 for i in its),
                   "thinking_tokens": sum(i["razonamiento"] or 0 for i in its),
                   "cache_read_tokens": sum(i["cache"] or 0 for i in its)} if totales else {}
            res = {"estado": t["estado"] if t["estado"] == "por_revisar" else "bloqueada", "nota": t.get("nota") or "",
                   "intento": int(self.db.meta(f"intento_principal:{t['id']}") or 1), "uso": uso,
                   "duracion_s": sum(i["duracion_s"] or 0 for i in its), "cambios": ult.get("cambios") or {},
                   "entrega": ult.get("entrega") or {}, "verificacion": ult.get("verificacion") or "",
                   "status": ult.get("estado") or "", "hora": time.time(), "titulo": t["titulo"],
                   "descripcion": t.get("descripcion") or "", "archivos": t.get("archivos") or []}
            if t["estado"] == "por_revisar":
                rama_rem = sat.rama_trabajo(t["id"], self.mi_nombre)
                ok, sha = sat.subir_rama_con_registros(self.repo, self.wt_dir, t["rama"], rama_rem, t["id"],
                                                        self.remoto, publicar.identidad(self.repo),
                                                        sufijo=sat.slug(self.mi_nombre))
                if not ok:
                    self._ev("error", f"{t['id']}: no se pudo subir la rama ({sha}); se reintenta", t["id"])
                    continue
                res.update(rama=rama_rem, commit=sha)
            canal.escribir(f"resultados/{t['id']}.json", res)
            canal.escribir(f"estado/{t['id']}.json", {"estado": "terminada", "hora": time.time()})
            self.db.poner_meta(f"reportada:{t['id']}", repr(t["actualizada"]))
            self._ev("remoto", f"{t['id']}: resultado subido para el principal ({res['estado']})", t["id"])
            cambios = True
        if cambios:
            canal.subir(f"resultados de {self.mi_nombre}")

    def _lanzar(self, s, tarea):
        if s.cli == "satelite":
            self._lanzar_remoto(s, tarea)
            return
        if self.rol == "satelite" and tarea["id"].startswith(self.db.meta("prefijo_id") or "\0") \
                and not (tarea.get("intentos") or 0):
            self._anunciar_propio(tarea, "en curso")
        n = (tarea.get("intentos") or 0) + 1
        try:
            wt, rama = self._preparar_worktree(s, tarea, reintento=n > 1)
        except EsperaPublicacion as e:
            dep, detalle = e.args
            self.db.poner_meta(f"espera_publicar:{tarea['id']}", dep)
            self._ev("espera", f"{tarea['id']}: {detalle}; espera a que se publique {dep}", tarea["id"])
            return
        except Exception as e:
            self.db.actualizar(tarea["id"], estado="bloqueada", nota=f"No se pudo preparar el worktree: {e}")
            self._ev("bloqueo", f"{tarea['id']}: no se pudo preparar el worktree ({e})", tarea["id"], s.nombre)
            return
        pedido = self.db.meta(f"solo_verificar:{tarea['id']}")
        if pedido:
            self.db.borrar_meta(f"solo_verificar:{tarea['id']}")
            if n > 1 and any(self._avance(wt, tarea["id"])):
                self._lanzar_verificacion(s, tarea, wt, rama)
                return
            if pedido == "pedido":  # se pidió no llamar a la IA
                self.db.actualizar(tarea["id"], estado="bloqueada", asignada=None, nota="se pidió solo verificarla, pero su rama no "
                                                                                        "tiene trabajo propio")
                self._ev("bloqueo", f"{tarea['id']}: se pidió solo verificarla, pero su rama no tiene trabajo propio; no se lanza",
                         tarea["id"], s.nombre)
                return
        fresca = self.db.tarea(tarea["id"])  # preparar la carpeta tarda: pudieron corregirle el encargo mientras tanto
        tarea = {**tarea, "descripcion": fresca["descripcion"], "pasos": fresca["pasos"]}
        texto = self._componer_prompt(s, tarea, n, wt)
        self._aviso_costo(s, tarea, texto)
        prompt, h = self._archivar_prompt(s, tarea, n, texto)
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        log = os.path.join(self.logs_dir, f"{s.prefijo}-{tarea['id']}-{n}-{stamp}.jsonl")
        for viejo in (os.path.join(self.estado_dir, f"{s.prefijo}-{tarea['id']}.json"),):
            if os.path.exists(viejo):
                os.remove(viejo)
        cmd = rutas.comando("ejecutor", "--cli", s.cli, "--repo", wt, "--bloque", tarea["id"], "--prompt", prompt,
                            "--log", log, "--sin-estilo")
        modelo, esfuerzo = tarea.get("modelo") or s.modelo, tarea.get("esfuerzo") or s.esfuerzo
        if modelo:
            cmd += ["--model", modelo]
        if esfuerzo:
            cmd += ["--effort", esfuerzo]
        env = rutas.entorno(FLUJO_DATOS=self.datos, PYTHONIOENCODING="utf-8", COLUMNS="120", FLUJO_EJECUTOR=s.nombre)
        flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
        s.intento = self.db.nuevo_intento(tarea["id"], s.nombre, s.cli, modelo, esfuerzo, log, prompt, h)
        self.db.actualizar(tarea["id"], estado="corriendo", asignada=s.nombre, rama=rama)
        s.proc = subprocess.Popen(cmd, cwd=self.datos, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, creationflags=flags)
        s.tarea, s.log, s.inicio, s.worktree = self.db.tarea(tarea["id"]), log, time.time(), wt
        s.fase, s.detalle, s.parada = "trabajando", f"{tarea['id']} · intento {n}", None
        self._guardar_slot(s)
        self._ev("lanzado", f"{s.nombre} toma {tarea['id']} (intento {n}/{tarea.get('max_intentos') or self.max_intentos}): "
                             f"{tarea['titulo']}", tarea["id"], s.nombre)

    def _lanzar_verificacion(self, s, tarea, wt, rama):
        """La tarea ya está hecha y solo le faltaban las pruebas (no hubo turno): se verifica, sin llamar a la IA."""
        previo = next((i for i in reversed(self.db.intentos(tarea["id"])) if i.get("cambios")), {})
        cero = dict.fromkeys(("input_tokens", "output_tokens", "thinking_tokens", "cache_read_tokens", "total_tokens"), 0)
        s.intento = self.db.nuevo_intento(tarea["id"], s.nombre, s.cli, "", "", "", previo.get("prompt") or "", "")
        self.db.cerrar_intento(s.intento, "SUCCESS", cero, 0, previo.get("cambios"))
        if previo.get("entrega"):
            self.db.poner_entrega(s.intento, previo["entrega"])
        self.db.actualizar(tarea["id"], asignada=s.nombre, rama=rama)
        s.tarea, s.log, s.inicio, s.worktree, s.parada = self.db.tarea(tarea["id"]), "", time.time(), wt, None
        self._ev("lanzado", f"{tarea['id']}: ya estaba hecha; solo se verifica, sin llamar a la IA", tarea["id"], s.nombre)
        self._verificar(s)

    def _aviso_costo(self, s, tarea, texto):
        """Avisa (no frena) si la tarea se ve cara para lo que le queda al ejecutor: imágenes de más para la muestra
        máxima, o un turno típico suyo que no cabe en lo que le queda de su tope del día."""
        imgs = len(set(RE_IMAGEN.findall(tarea.get("descripcion") or texto)))
        lim = int((self.cfg.get("limites") or {}).get("imagenes_por_turno", 5) or 0)
        avisos = []
        if lim and imgs > lim:
            avisos.append(f"el prompt cita {imgs} imágenes y la muestra máxima es {lim}: el turno se cortará al pasarla")
        tope = self.tope_dia_ejecutor.get(s.nombre)
        if tope:
            previos = [i["total"] for i in self.db.intentos() if i["ejecutor"] == s.nombre and i.get("total")][-10:]
            if previos:
                prom = sum(previos) / len(previos)
                queda = tope - self.consumo_hoy().get(s.nombre, 0)
                if queda < prom * (1.5 if imgs else 1):
                    avisos.append(f"un turno de {s.nombre} gasta unos {prom:,.0f} tokens"
                                  f"{' (más con imágenes)' if imgs else ''} y le quedan {max(queda, 0):,} de su tope "
                                  "de hoy: puede cortarse a mitad".replace(",", " "))
        for a in avisos:
            self._ev("aviso", f"{tarea['id']}: {a}", tarea["id"], s.nombre)

    # ------------------------------------------------------------------------------------------- vigilar
    def _avisar_tope(self, s, gasto, tope):
        """Al pasar «limites.aviso_tope_pct» (70 %) del tope de una tarea, una vez por tope: todavía hay margen para decidir."""
        pct, tid = self.aviso_tope_pct, s.tarea["id"]
        if not pct or gasto < tope * pct / 100 or self.db.meta(f"aviso_tope:{tid}") == str(tope):
            return
        self.db.poner_meta(f"aviso_tope:{tid}", tope)
        self._ev("limite", f"{tid}: lleva {gasto:,} de {tope:,} tokens de su tope ({gasto * 100 // tope} %) con {s.nombre}"
                 .replace(",", " "), tid, s.nombre)

    def _fin_por_cuelgues(self, s, motivo, cortados):
        """Repitió un comando que no termina: otro turno suyo haría lo mismo. Sigue otro ejecutor, sabiendo qué se colgó.
        Gasta el intento; sin otro a quien pasarla, es un fallo como cualquiera."""
        t = self.db.tarea(s.tarea["id"])
        ya = set(json.loads(self.db.meta(f"cuelgues:{t['id']}") or "[]")) | {s.nombre}
        self.db.poner_meta(f"cuelgues:{t['id']}", json.dumps(sorted(ya), ensure_ascii=False))
        nuevo = self._elegir_respaldo(s, ya)
        if not nuevo or (t.get("intentos") or 0) >= (t.get("max_intentos") or self.max_intentos):
            self._fallo(s, motivo)
            return
        self._sin_avance(False)
        self._guardar_avance(s, "antes de pasarla (comandos colgados)")
        que = "; ".join(dict.fromkeys(c["accion"] for c in cortados))[:1500]
        self.db.actualizar(t["id"], estado="pendiente", ejecutor=nuevo.nombre, asignada=None,
                           nota=f"{s.nombre} se detuvo: {motivo}. Se colgó esto, no lo repitas ({que}). Todo lo que lances tiene "
                                f"que cerrarse solo. Su avance está en la rama {t.get('rama')} (commit provisional)")
        self._ev("emergencia", f"{t['id']}: {motivo} con {s.nombre}; pasa a {nuevo.nombre} con su avance", t["id"], s.nombre)
        self._liberar(s)

    def _vigilar_turno(self, s):
        if s.proc.poll() is None:
            if s.parada and s.parada[0] == "cambio":
                self._vencer_cambio(s)
                return
            tope = tope_de_tarea(self.db, self.cfg, s.tarea["id"])
            if tope and s.fase != "deteniendo":
                vivo = self._json(os.path.join(self.estado_dir, f"{s.prefijo}-{s.tarea['id']}.vivo.json"))
                gasto = self.consumo_tarea(s.tarea["id"]) + (vivo.get("tokens") or 0)
                if gasto < tope:
                    self._avisar_tope(s, gasto, tope)
                if vivo.get("tokens") and gasto >= tope:
                    motivo = f"tope de tokens por tarea ({gasto:,} de {tope:,})".replace(",", " ")
                    self.detener(s, motivo, "tope")
                    self._ev("limite", f"{s.nombre}: {s.tarea['id']} llegó al {motivo}; se detiene", s.tarea["id"],
                             s.nombre)
                    return
            tope = self.tope_dia_ejecutor.get(s.nombre)
            if tope and s.fase != "deteniendo" and self._por_api(s):
                vivo = self._json(os.path.join(self.estado_dir, f"{s.prefijo}-{s.tarea['id']}.vivo.json"))
                gasto = self.consumo_hoy().get(s.nombre, 0) + (vivo.get("tokens") or 0)
                if vivo.get("tokens") and gasto >= tope:
                    motivo = f"tope diario de {s.nombre} ({gasto:,} de {tope:,} tokens)".replace(",", " ")
                    self.detener(s, motivo, "tope_dia")
                    self._ev("limite", f"{s.nombre}: llegó a su tope diario a mitad de {s.tarea['id']}; se detiene y "
                                       "queda fuera hasta mañana", s.tarea["id"], s.nombre)
                    return
            tope_min = tiempos.tiempo(self.cfg, "supervisor.max_min_tarea", s.nombre)
            if tope_min and time.time() - s.inicio > tope_min * 60 and s.fase != "deteniendo":
                self.detener(s, f"tiempo máximo de {tope_min:g} min", "tiempo")
                self._ev("limite", f"{s.nombre}: {s.tarea['id']} superó el tiempo máximo; se detiene", s.tarea["id"],
                         s.nombre)
            return
        try:  # el encargo que no cupo en la línea de comandos: si al ejecutor lo mataron, no llegó a quitarlo
            os.remove(os.path.join(s.worktree, rutas.ENCARGO))
        except (OSError, TypeError):
            pass
        # Sin resultado escrito (su proceso murió), lo que alcanzó a decir está en el registro: si terminó, terminó.
        est = self._leer_estado(s) or resultado_del_registro(s.cli, s.log)
        murio = not est.get("status")
        status = est.get("status") or f"SALIDA_{s.proc.returncode}"
        cortados = [{"accion": c, "motivo": "cortado por el guardián de comandos colgados"}
                    for c in est.get("comandos_cortados") or []]
        self.db.cerrar_intento(s.intento, status, est.get("uso"), est.get("duracion_s"), est.get("cambios"),
                               negados=(est.get("negados") or []) + cortados)
        tid = s.tarea["id"]
        for c in cortados:
            self._ev("limite", f"{tid}: {c['accion']}", tid, s.nombre)
        if est.get("alertas"):
            self.db.poner_meta(f"alertas:{s.intento}", json.dumps(est["alertas"], ensure_ascii=False))
            for x in est["alertas"]:
                self._ev("aviso", f"{tid}: {s.nombre} · {x}", tid, s.nombre)
        if s.tarea.get("tipo") == "comando" and not s.parada:
            self._fin_mecanico(s, est, status)
            return
        entrega = entrega_de(self._leer(est.get("respuesta"))) or entrega_del_registro(s.log)
        if entrega:
            self.db.poner_entrega(s.intento, entrega)
            self._anotar_leccion(s, entrega)
        if s.parada and s.parada[0] == "tope_dia" and status == "SUCCESS":
            s.parada = None  # entregó justo antes del corte: el trabajo está hecho y se verifica
        if s.parada:
            tipo, motivo = s.parada
            if tipo == "tope_dia":
                self._fin_tope_dia(s, motivo)
                return
            if tipo == "tiempo":
                self._fallo(s, f"detenido por {motivo}")
                return
            if tipo == "reasignar":
                self._pasar_a(s, s.reasignar_a, motivo)
                return
            if tipo == "devolver":
                self._devolver(s, motivo)
                return
            if tipo == "cambio":
                self._relanzar(s)
                return
            if tipo == "tope":
                self.db.actualizar(tid, estado="bloqueada", asignada=None, nota=motivo)
                self._ev("bloqueo", f"{tid}: {motivo}; pasa a «Para ti»", tid, s.nombre)
                self._sin_avance(False)
                self._liberar(s)
                return
            self.db.actualizar(tid, estado="pendiente" if tipo == "salida" else "bloqueada", asignada=None,
                               nota=f"detenido: {motivo}")
            self._ev("detenido", f"{s.nombre}: {tid} detenido ({motivo})"
                     + ("; vuelve a la cola" if tipo == "salida" else "; queda para que decidas"), tid, s.nombre)
            self._liberar(s)
            return
        if est.get("por_cuelgues"):
            self._fin_por_cuelgues(s, est["por_cuelgues"], cortados)
            return
        texto_fin = " ".join(str(x) for x in (est.get("error"), self._leer(est.get("respuesta"))) if x)
        uso_total = (est.get("uso") or {}).get("total_tokens") or 0
        if not uso_total and es_sin_sesion(status, texto_fin):
            self._emergencia_cuota(s, status, texto_fin, sesion=True)
            return
        if es_sin_cuota(status, texto_fin):
            self._emergencia_cuota(s, status, texto_fin)
            return
        if status != "SUCCESS" and memoria.RE_FALTA.search(texto_fin) and self._repetir_por_memoria(s, "su turno"):
            return
        duro = float(est.get("duracion_s") or time.time() - s.inicio)
        que = "su proceso murió sin dejar resultado" if murio and duro >= ARRANQUE_FALLIDO_S else "falló al arrancar sin consumo"
        if murio or (status not in ("SUCCESS", "DETENIDO", "INTERRUMPIDO") and not uso_total and not est.get("cambios")
                     and duro < ARRANQUE_FALLIDO_S):
            # Falló al arrancar, sin consumo ni cambios (un modelo que ya no existe, una CLI mal configurada): es
            # configuración, no trabajo. No gasta intento ni cuenta para la pausa sin avance, y no se repite igual:
            # queda bloqueada con el error para que se corrija y se reintente («flujo.cmd reintentar»).
            t = self.db.tarea(s.tarea["id"])
            detalle = " ".join(texto_fin.split())[:200] or status
            veces = int(self.db.meta(f"arranque:{t['id']}") or 0) + 1
            self.db.poner_meta(f"arranque:{t['id']}", veces)
            if veces == 1:  # puede ser un tropiezo de la red: una vez más, sin gastar intento
                self.db.actualizar(t["id"], estado="pendiente", asignada=None,
                                   max_intentos=(t.get("max_intentos") or self.max_intentos) + 1)
                self._ev("reintento", f"{t['id']}: {s.nombre}: {que} ({detalle[:120]}); se "
                                      "prueba una vez más sin gastar intento", t["id"], s.nombre)
                self._liberar(s)
                return
            self.db.borrar_meta(f"arranque:{t['id']}")
            self.db.actualizar(t["id"], estado="bloqueada", asignada=None,
                               max_intentos=(t.get("max_intentos") or self.max_intentos) + 1,
                               nota=f"falló al arrancar (configuración, no gastó intento): {detalle}" if "arrancar" in que else
                               f"{que} dos veces (no gastó intento): {detalle}. Su avance está en la rama")
            self._ev("bloqueo", f"{t['id']}: {s.nombre}: {que} ({detalle[:120]}); " + (
                "es configuración: corrígela y " if "arrancar" in que else "su avance sigue en la rama: revísalo y ")
                + "«flujo.cmd reintentar» (no gastó intento)", t["id"], s.nombre)
            self._liberar(s)
            return
        if status != "SUCCESS":
            detalle = (self._leer(est.get("respuesta")).strip().splitlines() or [""])[-1]
            self._fallo(s, f"el ejecutor terminó con {status}"
                        + (f" ({detalle[:160]})" if status == "DETENIDO" and detalle else ""))
            return
        self.db.borrar_meta(f"arranque:{s.tarea['id']}")
        if not est.get("cambios"):
            if self._avance_sin_verificar(s):
                self._verificar(s)
                return
            self._fallo(s, "el ejecutor no cambió ningún archivo", con_duda=True)
            return
        self._verificar(s)

    def _estado_arbol(self, wt):
        """(rutas cambiadas, rutas sin seguimiento) del worktree, según git (no cuenta lo ignorado)."""
        out = self._git(wt, "status", "--porcelain", "-z", "-uall", check=False).stdout
        partes, todas, nuevas, i = out.split("\0"), set(), set(), 0
        while i < len(partes):
            e = partes[i]
            i += 1
            if len(e) < 4:
                continue
            xy, ruta = e[:2], e[3:]
            todas.add(ruta)
            if xy == "??":
                nuevas.add(ruta)
            if "R" in xy or "C" in xy:  # renombrado: el siguiente campo es la ruta de antes
                todas.add(partes[i])
                i += 1
        return todas, nuevas

    def _verificar(self, s):
        # Lo que cambió el ejecutor, antes de que la verificación compile o genere archivos: el commit lleva solo esto
        # (y lo que los arreglos toquen en archivos seguidos), nunca lo que dejó la compilación (un dist/, por ejemplo).
        todas, _ = self._estado_arbol(s.worktree)
        self.db.poner_meta(f"cambios_ej:{s.intento}", json.dumps(sorted(todas), ensure_ascii=False))
        conf = ui.verificacion(self.cfg)
        if not conf.get("pruebas"):
            self.db.poner_verificacion(s.intento, "SIN PRUEBAS: el proyecto no define verificacion.pruebas")
            self.db.actualizar(s.tarea["id"], estado="bloqueada", asignada=None)
            self._ev("bloqueo", f"{s.tarea['id']}: el proyecto no define pruebas; no se acepta sin verificar",
                     s.tarea["id"], s.nombre)
            self._liberar(s)
            return
        nombre = f"{s.tarea['id']}-{s.tarea.get('intentos') or 1}".lower()
        cmd = rutas.comando("verificar", nombre, "--repo", s.worktree)
        env = rutas.entorno(FLUJO_DATOS=self.datos, PYTHONIOENCODING="utf-8")
        s.verif = subprocess.Popen(cmd, cwd=self.datos, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL)
        s.verif_nombre = nombre
        s.fase, s.detalle = "verificando", f"{s.tarea['id']} · pruebas del proyecto"
        self._guardar_slot(s)
        self.db.actualizar(s.tarea["id"], estado="verificando")
        self._ev("verificando", f"{s.tarea['id']}: verificando en el worktree de {s.nombre}", s.tarea["id"], s.nombre)

    def _vigilar_verificacion(self, s):
        if s.verif.poll() is None:
            return
        if s.parada and s.parada[0] == "reasignar":
            self.db.poner_verificacion(s.intento, f"verificación detenida: reasignada ({s.parada[1]})")
            self._pasar_a(s, s.reasignar_a, s.parada[1])
            return
        if s.parada and s.parada[0] == "devolver":
            self.db.poner_verificacion(s.intento, f"verificación detenida: {s.parada[1]}")
            self.db.poner_meta(f"solo_verificar:{s.tarea['id']}", "1")
            self._devolver(s, s.parada[1])
            return
        if s.parada:
            tipo, motivo = s.parada
            self.db.poner_verificacion(s.intento, f"verificación detenida: {motivo}")
            self.db.actualizar(s.tarea["id"], estado="pendiente" if tipo == "salida" else "bloqueada", asignada=None)
            self._ev("detenido", f"{s.tarea['id']}: verificación detenida ({motivo})", s.tarea["id"], s.nombre)
            self._liberar(s)
            return
        est = self._json(os.path.join(self.estado_dir, f"verificacion-{s.verif_nombre}.json"))
        if est.get("sin_turno"):
            # Las pruebas no llegaron a correr: no es un fallo del ejecutor. El trabajo queda guardado y, al reintentar,
            # solo se verifica (sin otro turno de IA).
            tid, t = s.tarea["id"], self.db.tarea(s.tarea["id"])
            self.db.poner_verificacion(s.intento, f"SIN TURNO: {est['sin_turno']}")
            if s.cli != "satelite":
                self.db.poner_meta(f"solo_verificar:{tid}", "1")
            self.db.actualizar(tid, estado="bloqueada", asignada=None, nota=SIN_TURNO + est["sin_turno"],
                               max_intentos=(t.get("max_intentos") or self.max_intentos) + 1)
            self._ev("bloqueo", f"{tid}: {SIN_TURNO}{est['sin_turno']}. El trabajo está hecho: cierra lo que ocupa el "
                                f"turno y «flujo.cmd reintentar {tid}» la verifica sin gastar IA", tid, s.nombre)
            self._liberar(s)
            return
        resumen = self._resumen_verificacion(est, s.verif.returncode)
        self.db.poner_verificacion(s.intento, resumen)
        if not est.get("sin_tiempo"):
            self.db.borrar_meta(f"sin_tiempo:{s.tarea['id']}")
        previas = self.db.meta(f"cambios_ej:{s.intento}")
        del_ejecutor = set(json.loads(previas)) if previas else None
        if del_ejecutor is not None:
            del_ejecutor |= set(est.get("sin_seguimiento_tras_arreglos") or [])  # lo que crearon los arreglos
            # Lo que la verificación dejó sin seguimiento (compilados, informes) no es del ejecutor: se borra, para
            # que no entre en este commit ni pase a la tarea siguiente en este mismo worktree.
            _, nuevas = self._estado_arbol(s.worktree)
            sobrantes = sorted(nuevas - del_ejecutor)
            for i in range(0, len(sobrantes), 100):
                self._git(s.worktree, "--literal-pathspecs", "clean", "-qfd", "--", *sobrantes[i:i + 100], check=False)
            for x in sobrantes:  # git borra el archivo y deja sus carpetas vacías
                carpeta = os.path.dirname(x)
                while carpeta:
                    try:
                        os.rmdir(os.path.join(s.worktree, carpeta))
                    except OSError:
                        break  # no quedó vacía, o ya no está
                    carpeta = os.path.dirname(carpeta)
        if s.verif.returncode == 0 and est.get("ok", True):
            tid = s.tarea["id"]
            falta = self._preparar_commit(s.worktree, del_ejecutor)
            if falta:
                # Las pruebas pasaron con archivos que no entrarían en la rama: darla por buena sería aceptar otra cosa.
                t = self.db.tarea(tid)
                self.db.poner_meta(f"solo_verificar:{tid}", "1")
                self.db.actualizar(tid, estado="bloqueada", asignada=None, nota=f"commit incompleto, no se hizo: {falta}",
                                   max_intentos=(t.get("max_intentos") or self.max_intentos) + 1)
                self._ev("bloqueo", f"{tid}: las pruebas pasaron, pero el commit quedaría incompleto ({falta}). El trabajo sigue en "
                                    f"{s.worktree}; «flujo.cmd reintentar {tid}» lo vuelve a intentar sin gastar IA", tid, s.nombre)
                self._liberar(s)
                return
            nada = not self._git(s.worktree, "status", "--porcelain", check=False).stdout.strip()
            r = subprocess.CompletedProcess([], 0, "", "") if nada else self._git(
                s.worktree, *self._identidad(s.worktree), "commit", "-q", "-m",
                          f"{tid}: {s.tarea['titulo']}\n\nHecho por {s.nombre} ({s.cli}) con el harness; "
                          f"verificado: {resumen.splitlines()[0] if resumen else 'ok'}", check=False)
            if r.returncode != 0:
                self._fallo(s, "no se pudo hacer commit en el worktree: " + (r.stderr or r.stdout).strip()[:200])
                return
            self.db.encargos_atendidos(tid)
            self.db.borrar_meta(f"ultimo_fallo:{tid}")
            self.db.actualizar(tid, estado="por_revisar", asignada=None)
            self._sin_avance(True)
            self._ev("verificado", f"{tid}: pruebas en verde; queda en la rama {s.tarea.get('rama')} para revisión",
                     tid, s.nombre)
            self._liberar(s)
        elif est.get("sin_tiempo") and not est.get("sin_memoria") and self._cortada_por_tiempo(s, est["sin_tiempo"]):
            pass
        elif est.get("sin_memoria") and self._repetir_por_memoria(s, "la verificación", verificar=True):
            pass
        elif est.get("sin_memoria") and s.cli != "satelite":
            self._pruebas_sin_memoria(s)
        else:
            self._fallo(s, FALLAN_PRUEBAS, con_duda=True)

    # ------------------------------------------------------------------------------------------- entrada y cuota
    def _importar_entrada(self):
        """Tareas que escribió el orquestador en entrada/*.md: se encolan ya asignadas y el archivo se archiva."""
        for ruta in sorted(glob.glob(os.path.join(self.entrada, "*.md")), key=os.path.getmtime):
            nombre = os.path.basename(ruta)
            try:
                with open(ruta, encoding="utf-8") as f:
                    t = leer_tarea_md(f.read())
                t["ejecutor"] = resolver_ejecutor(self.cfg, t.get("ejecutor"))
                tid = encolar(self.db, self.cfg, t, self.max_intentos)
                destino = os.path.join(self.entrada, "procesadas", f"{tid}-{nombre}")
                if not t.get("archivos") and t.get("tipo", "ia") == "ia" \
                        and sum(1 for x in self.slots if x.cli not in ("mecanico", "satelite")) > 1:
                    self._ev("aviso", f"{tid} no declaró «- Archivos:»: no correrá junto a ninguna otra tarea (para "
                                      "trabajar en paralelo, cada tarea declara lo que toca)", tid)
            except (OSError, ValueError) as e:
                destino = os.path.join(self.entrada, "rechazadas", nombre)
                os.makedirs(os.path.dirname(destino), exist_ok=True)
                with open(destino + ".error.txt", "w", encoding="utf-8") as f:
                    f.write(str(e) + "\n")
                self._ev("bloqueo", f"entrada/{nombre} rechazada: {e}")
            os.makedirs(os.path.dirname(destino), exist_ok=True)
            try:
                os.replace(ruta, destino)
            except OSError:
                pass  # se está escribiendo todavía: se intenta en la siguiente vuelta

    def _elegir_respaldo(self, s, fuera=()):
        """Otro ejecutor con cuota: primero los de «respaldo» de config.json, después cualquiera (libre primero)."""
        orden = [n for n in self.respaldo.get(s.nombre, []) if n != s.nombre]
        candidatos = [x for x in self.slots if x is not s and x.nombre not in fuera and not self.db.sin_cuota(x.nombre)
                      and (x.cli == "mecanico") == (s.cli == "mecanico")]  # IA con IA; el mecánico no toma tareas de IA
        por_nombre = {x.nombre: x for x in candidatos}
        # Uno cuya cuenta ya tiene a otro trabajando solo si no hay más: la tarea tendría que esperarlo.
        libres = [x for x in candidatos if not self._cuenta_llena(x, sin=s)]
        for n in orden:
            if n in por_nombre and (por_nombre[n] in libres or not libres):
                return por_nombre[n]
        candidatos = libres or candidatos
        candidatos.sort(key=lambda x: x.ocupado)
        return candidatos[0] if candidatos else None

    def _emergencia_cuota(self, s, status, texto="", sesion=False):
        """Sin cuota, o con la sesión de la CLI vencida (`sesion`): ese ejecutor queda fuera y la tarea pasa a otro sin
        gastar intento. Una sesión no vuelve sola: queda fuera hasta «flujo.cmd reactivar»."""
        t = self.db.tarea(s.tarea["id"])
        informado = None if sesion else hasta_de_cuota(texto)
        hasta = time.time() + SIN_SESION_S if sesion else informado or time.time() + self.espera_cuota
        afectados = self._afectados(s, texto)
        for x in afectados:  # el mismo proveedor (la misma cuenta) se queda sin cuota para todos sus ejecutores
            self.db.poner_sin_cuota(x.nombre, hasta)
            self.db.poner_meta(f"corte:{x.nombre}", json.dumps(
                {"cuando": time.time(), "hasta": hasta, "informado": bool(informado), "status": status, "texto": texto[:600],
                 "tarea": t["id"], "por": s.nombre, "sesion": sesion}, ensure_ascii=False))
        self._guardar_avance(s, "antes de quedarse sin " + ("sesión" if sesion else "cuota"))
        nuevo = self._elegir_respaldo(s)
        if sesion:
            self._sin_sesion(s, t, nuevo)
            return
        aviso = (f"{s.nombre} se quedó sin cuota ({status}) a mitad de {t['id']}; queda fuera hasta "
                 f"{dbmod.hora_de(hasta)}"
                 f" ({'lo dijo la CLI' if informado else 'estimado: espera_cuota_min'})"
                 + (f"; también {', '.join(x.nombre for x in afectados if x is not s)} (mismo proveedor)"
                    if len(afectados) > 1 else ""))
        if nuevo:
            self.db.actualizar(t["id"], estado="pendiente", ejecutor=nuevo.nombre, asignada=None,
                               max_intentos=(t.get("max_intentos") or self.max_intentos) + 1,  # no cuenta como fallo
                               nota=f"{s.nombre} se quedó sin cuota a mitad de la tarea; su avance está en la rama "
                                    f"{t.get('rama')} (commit provisional)")
            self._ev("emergencia", f"{aviso}. La tarea pasa a {nuevo.nombre} con su avance.", t["id"], s.nombre)
        else:
            # Nadie más tiene cuota: la tarea espera a este ejecutor y sigue sola cuando vuelva (sin prompt de
            # reanudación: parte de su rama, con el avance guardado).
            self.db.actualizar(t["id"], estado="pendiente", ejecutor=s.nombre, asignada=None,
                               max_intentos=(t.get("max_intentos") or self.max_intentos) + 1,
                               nota=f"espera cuota: sigue sola a las {dbmod.hora_de(hasta)} "
                                    f"con {s.nombre}; el avance está en la rama {t.get('rama')}")
            self._ev("emergencia", f"{aviso}. No hay otro ejecutor con cuota: la tarea espera y sigue sola a las "
                                   f"{dbmod.hora_de(hasta)}.", t["id"], s.nombre)
        self._liberar(s)

    def _afectados(self, s, texto=""):
        """Quiénes se quedan sin cuota con él: los de su proveedor (la misma cuenta). Si el error nombra un modelo (los límites
        gratuitos de Gemini van por modelo), solo los de ese modelo: los otros siguen teniendo la suya."""
        juntos = [x for x in self.slots if x.proveedor == s.proveedor] or [s]
        modelo = modelo_del_limite(texto)
        if modelo and mismo_modelo(modelo, s.modelo):
            juntos = [x for x in juntos if x is s or mismo_modelo(modelo, x.modelo)]
        return juntos

    def _sin_sesion(self, s, t, nuevo):
        """Cierra la emergencia de una sesión vencida: qué tiene que hacer el usuario y a quién pasa la tarea."""
        entrar = getattr(adaptador(s.cli, self.cfg), "entrar", "")
        por_api = self._por_api(s)
        que = "guarda una clave válida" if por_api else "inicia sesión"
        pasos = (f"{que} ({'«' + entrar + '»' if entrar else 'en su CLI'}) y corre "
                 f"«flujo.cmd reactivar {s.nombre}»")
        self.db.actualizar(t["id"], estado="pendiente", ejecutor=nuevo.nombre if nuevo else s.nombre, asignada=None,
                           max_intentos=(t.get("max_intentos") or self.max_intentos) + 1,  # no cuenta como fallo
                           nota=f"{s.nombre} no tiene sesión iniciada; la tarea pasó a {nuevo.nombre}" if nuevo else
                                f"espera sesión: {s.nombre} no puede seguir hasta que el usuario la inicie")
        self._ev("bloqueo", f"{s.nombre}: {'su clave falta o fue rechazada' if por_api else 'la sesión de su CLI venció'}; {pasos}. "
                 + (f"{t['id']} pasa a {nuevo.nombre}" if nuevo else f"{t['id']} lo espera") + ", sin gastar intento",
                 t["id"], s.nombre)
        self._liberar(s)

    def _por_api(self, s):
        return bool(configuracion.conf_de(self.cfg, s.cli, s.nombre).get("api"))

    def _fin_tope_dia(self, s, motivo):
        """Un ejecutor por API llegó a su tope del día a mitad de la tarea: queda fuera hasta mañana y el avance pasa a
        otro, o lo espera a él, sin gastar intento."""
        manana = dbmod.inicio_del_dia() + 86400 + 60
        self.db.poner_sin_cuota(s.nombre, manana)
        nuevo, t = self._elegir_respaldo(s), self.db.tarea(s.tarea["id"])
        if nuevo:
            self._pasar_a(s, nuevo.nombre, motivo)
            return
        self._guardar_avance(s, "antes de llegar a su tope diario")
        hora = time.strftime("%H:%M", time.localtime(manana))
        self.db.actualizar(t["id"], estado="pendiente", ejecutor=s.nombre, asignada=None,
                           max_intentos=(t.get("max_intentos") or self.max_intentos) + 1,
                           nota=f"espera cuota: {motivo}; sigue sola mañana a las {hora} con su avance")
        self._ev("emergencia", f"{t['id']}: {motivo} y no hay otro ejecutor; sigue sola mañana a las {hora}", t["id"],
                 s.nombre)
        self._liberar(s)

    def _guardar_avance(self, s, por):
        """El avance queda en la rama de la tarea (commit provisional) y la rama se suelta de este worktree, para
        que otro ejecutor la tome desde ahí."""
        error = self._commit_provisional(s.worktree, f"WIP {s.tarea['id']}: avance de {s.nombre} {por}")
        if error:  # la rama se queda en este worktree, con los archivos: quien la tome lo intenta de nuevo o lo dice
            self._ev("error", f"{s.tarea['id']}: no se pudo guardar el avance de {s.nombre} ({error}); sigue en {s.worktree}",
                     s.tarea["id"], s.nombre)
            return
        self._git(s.worktree, "checkout", "-q", "--detach", check=False)

    def reasignar(self, tid, ejecutor=None, motivo="emergencia"):
        """Reasignación de emergencia (orquestador o usuario). `ejecutor`: nombre o CLI; None = el que convenga.
        Devuelve un texto corto con lo que pasó. Si la tarea corre, se detiene limpio y su avance pasa al otro."""
        with self.lock:
            t = self.db.tarea(tid)
            if not t:
                raise ValueError(f"no existe la tarea {tid}")
            if t["estado"] in ("por_revisar", "aceptada", "cancelada"):
                raise ValueError(f"{tid} ya está {t['estado'].replace('_', ' ')}: no hay nada que reasignar")
            nombre = resolver_ejecutor(self.cfg, ejecutor) if ejecutor else None
            if nombre and t.get("tipo", "ia") == "ia" and any(x.nombre == nombre and x.cli == "mecanico"
                                                               for x in self.slots):
                raise ValueError("el mecánico no hace tareas de IA: elige un ejecutor de IA")
            s = next((x for x in self.slots if x.tarea and x.tarea["id"] == tid), None)
            if s is None:  # no corre: solo cambia de ejecutor
                if t.get("tipo", "ia") == "ia" and pasada_de_tope(self.db, self.cfg, tid):
                    raise ValueError(aviso_de_tope(self.db, self.cfg, tid))
                destino = nombre  # sin nombre: la toma el primer ejecutor libre
                self.db.actualizar(tid, ejecutor=destino,
                                   **({"estado": "pendiente"} if t["estado"] in ("bloqueada", "fallida") else {}))
                self._ev("emergencia", f"{tid} reasignada a {destino or 'cualquier ejecutor'} ({motivo})", tid)
                return f"{tid} → {destino or 'cualquier ejecutor'}"
            if nombre == s.nombre:
                raise ValueError(f"{tid} ya la tiene {s.nombre}")
            destino = next((x for x in self.slots if x.nombre == nombre), None) if nombre else self._elegir_respaldo(s)
            if destino is None:
                raise ValueError("no hay otro ejecutor disponible")
            s.reasignar_a = destino.nombre
            self.detener(s, motivo, "reasignar")
            self._ev("emergencia", f"{tid}: {s.nombre} se detiene para pasarla a {destino.nombre} ({motivo})", tid,
                     s.nombre)
            return f"{tid}: {s.nombre} → {destino.nombre} (se guarda su avance)"

    def devolver(self, tid, motivo):
        """Detiene una tarea en curso y la deja en la cola, retenida, con su avance («flujo.cmd detener»)."""
        with self.lock:
            s = next((x for x in self.slots if x.tarea and x.tarea["id"] == tid), None)
            if s is None:
                raise ValueError("ya no está en curso")
            if s.cli == "satelite":
                raise ValueError("la tiene un satélite: se detiene en su máquina")
            self.detener(s, motivo, "devolver")
            self._ev("detenido", f"{tid}: {s.nombre} se detiene ({motivo})", tid, s.nombre)

    def cambiar_encargo(self, tid):
        """«flujo.cmd nota --ya»: detiene el turno para relanzarlo con las notas nuevas. Devuelve por qué no, o "" si se hace (o
        si ya se estaba haciendo, o el turno en curso ya las tiene)."""
        with self.lock:
            s = next((x for x in self.slots + self.externos if x.tarea and x.tarea["id"] == tid), None)
            if s is None:
                return "ya no está en curso"
            if s.cli == "satelite" or s.fase == "remoto":
                return "la tiene un satélite: desde aquí no se corta"
            if s.fase == "verificando":
                return "está verificando: no se corta"
            if s.parada:
                return "" if s.parada[0] == "cambio" else f"ya se estaba deteniendo ({s.parada[1]}): no se relanza sola"
            if self._tiene_los_cambios(s):
                return ""
            self.db.poner_meta(f"cambio_ya:{tid}", time.time())
            self.detener(s, "cambio pedido a mitad de trabajo", "cambio")
            self._ev("detenido", f"{tid}: {s.nombre} se detiene para seguir con el cambio pedido", tid, s.nombre)
            return ""

    def _tiene_los_cambios(self, s):
        prompt = next((i["prompt"] for i in reversed(self.db.intentos(s.tarea["id"])) if i["id"] == s.intento), "")
        return bloque_cambios(self.db, s.tarea["id"]) + "\n\n" in self._leer(prompt)

    def _vencer_cambio(self, s):
        """No paró a tiempo: no se lanza otro encima. Cuando por fin pare, queda retenida con su avance."""
        tid = s.tarea["id"]
        if time.time() - float(self.db.meta(f"cambio_ya:{tid}") or 0) < PLAZO_CAMBIO_S:
            return
        motivo = f"{s.nombre} no se detuvo en {PLAZO_CAMBIO_S} s para recibir el cambio pedido"
        s.parada = ("devolver", motivo)
        self._guardar_slot(s)
        self.db.poner_meta(f"retenida:{tid}", motivo)
        self.db.borrar_meta(f"cambio_ya:{tid}")
        self.db.poner_meta(f"respuesta_ya:{tid}", f"{motivo}: no se lanza otro encima. Cuando pare, queda retenida con su avance y la "
                                                  f"nota; entonces, «flujo.cmd soltar {tid}»")
        self._ev("aviso", f"{tid}: {motivo}; queda retenida", tid, s.nombre)

    def _relanzar(self, s):
        """Se detuvo para recibir un cambio: su avance queda guardado y sigue el mismo ejecutor, en el acto. No cuenta como fallo."""
        tid, wt = s.tarea["id"], s.worktree
        t = self.db.tarea(tid)
        self._guardar_avance(s, "antes de darle el cambio pedido")
        self.db.poner_meta(f"conserva_ya:{tid}", len(self._archivos_propios(wt, t)))
        self.db.actualizar(tid, estado="pendiente", asignada=None, max_intentos=(t.get("max_intentos") or self.max_intentos) + 1,
                           nota=f"detenida para darle un cambio pedido a mitad de trabajo; su avance está en la rama {t.get('rama')}")
        self._liberar(s)
        try:
            if not (self.pausado or self.tope_dia_alcanzado() or self.db.sin_cuota(s.nombre) or self._sin_memoria()
                    or pasada_de_tope(self.db, self.cfg, tid)):
                self._lanzar(s, self.db.tarea(tid))  # ya: si pasara por la cola, otra podría tomar el ejecutor o sus archivos
        finally:
            self.db.borrar_meta(f"cambio_ya:{tid}")

    def _archivos_propios(self, wt, t):
        """Los archivos que cambió la tarea en su rama (los de sus dependencias no cuentan) o que no se pudieron guardar."""
        rama = f"refs/heads/{t.get('rama')}"
        pub = publicar.config_publicar(self.cfg)
        bases = [x for x in (self.rama_base, f"{pub['remoto']}/{pub['rama']}")
                 if self._git(wt, "rev-parse", "--verify", "-q", x, check=False).returncode == 0]
        out = set(self._estado_arbol(wt)[0])
        log = self._git(wt, "-c", "core.quotepath=false", "log", "--format=%x00%s", "--name-only", rama, "--not", *bases, check=False).stdout
        for bloque in log.split("\0"):
            asunto, *archivos = bloque.splitlines() or [""]
            if re.match(rf"(?:WIP )?{re.escape(t['id'])}:", asunto):
                out |= {x for x in archivos if x}
        return out

    def _devolver(self, s, motivo):
        t = self.db.tarea(s.tarea["id"])
        self._guardar_avance(s, f"antes de detenerla ({motivo})")
        self.db.poner_meta(f"retenida:{t['id']}", motivo)
        self.db.actualizar(t["id"], estado="pendiente", asignada=None, nota=f"detenida: {motivo}; su avance está en la rama {t.get('rama')}",
                           max_intentos=(t.get("max_intentos") or self.max_intentos) + 1)  # no cuenta como fallo
        self._ev("detenido", f"{t['id']}: detenida y retenida en la cola con su avance; «flujo.cmd soltar {t['id']}» la deja seguir",
                 t["id"], s.nombre)
        self._liberar(s)

    def _pasar_a(self, s, nombre, motivo):
        """Cierra la reasignación de una tarea que estaba corriendo: guarda el avance y la deja al otro ejecutor."""
        t = self.db.tarea(s.tarea["id"])
        self._guardar_avance(s, f"antes de reasignarla ({motivo})")
        self.db.actualizar(t["id"], estado="pendiente", ejecutor=nombre, asignada=None,
                           max_intentos=(t.get("max_intentos") or self.max_intentos) + 1,  # no cuenta como fallo
                           nota=f"reasignada de {s.nombre} a {nombre} por emergencia ({motivo}); el avance de "
                                f"{s.nombre} está en la rama {t.get('rama')} (commit provisional)")
        self._ev("emergencia", f"{t['id']} pasa a {nombre} con el avance de {s.nombre}", t["id"], s.nombre)
        self._liberar(s)

    def _atender_pedidos(self):
        """Pedidos que dejó «flujo.cmd asignar» mientras la interfaz o «correr» tienen el supervisor."""
        for p in self.db.metas("pedido_reasignar:"):
            self.db.borrar_meta(p["clave"])
            tid = p["clave"].split(":", 1)[1]
            try:
                d = json.loads(p["valor"] or "{}")
                self.reasignar(tid, d.get("ejecutor"), d.get("motivo") or "pedido del orquestador")
            except (ValueError, RuntimeError) as e:
                self._ev("bloqueo", f"{tid}: no se pudo reasignar ({e})", tid)
        for p in self.db.metas("pedido_detener:"):
            self.db.borrar_meta(p["clave"])
            tid = p["clave"].split(":", 1)[1]
            try:
                self.devolver(tid, p["valor"] or "pedido del orquestador")
            except ValueError as e:
                self._ev("aviso", f"{tid}: no se detuvo ({e})", tid)
        for p in self.db.metas("pedido_ya:"):
            self.db.borrar_meta(p["clave"])
            tid = p["clave"].split(":", 1)[1]
            respuesta = self.cambiar_encargo(tid)
            if respuesta:
                self.db.poner_meta(f"respuesta_ya:{tid}", respuesta)

    def _auditar(self):
        """Auditoría de cada tarea que se cerró (por revisar, bloqueada, aceptada) y cambió desde la última vez."""
        for t in self.db.tareas("por_revisar", "bloqueada", "aceptada", "fallida"):
            marca = repr(t["actualizada"])
            if self.db.meta(f"auditada:{t['id']}") == marca:
                continue
            self.db.poner_meta(f"auditada:{t['id']}", marca)
            try:
                path = auditoria.escribir(self.db, t, self.repo, publicar.base_del_cambio(self.cfg, self.repo))
            except Exception as e:  # una auditoría fallida no detiene el trabajo
                self._ev("error", f"{t['id']}: no se pudo escribir la auditoría ({type(e).__name__}: {e})", t["id"])
                continue
            self._ev("auditoria", f"{t['id']}: auditoría en {os.path.relpath(path, self.repo)}", t["id"])
            dup = auditoria.duplicadas(self.repo, t["id"])
            if len(dup) > 1:
                self._ev("bloqueo", f"{t['id']}: hay {len(dup)} auditorías; debe haber una sola (se edita la que creó "
                                    f"el harness): " + ", ".join(os.path.basename(x) for x in dup), t["id"])

    def _tareas_de_ejecutores_sin_cuota(self):
        """Una tarea pendiente asignada a un ejecutor sin cuota no espera: pasa a otro (misma regla de emergencia)."""
        for t in self.db.tareas("pendiente"):
            if not t["ejecutor"] or not self.db.sin_cuota(t["ejecutor"]):
                continue
            dueño = next((x for x in self.slots if x.nombre == t["ejecutor"]), None)
            nuevo = self._elegir_respaldo(dueño) if dueño else None
            if nuevo:
                self.db.actualizar(t["id"], ejecutor=nuevo.nombre)
                self._ev("emergencia", f"{t['id']}: {t['ejecutor']} está sin cuota; la tarea pasa a {nuevo.nombre}",
                         t["id"])

    def _fallo(self, s, motivo, con_duda=False):
        """Un intento que no sirvió: otro, o «Para ti» si ya no quedan. Con `con_duda`, si el ejecutor dejó una DUDA
        no se reintenta a ciegas: suele pedir un permiso o una decisión que otro turno igual no va a tener."""
        t = self.db.tarea(s.tarea["id"])
        ultimo = (self.db.intentos(t["id"]) or [{}])[-1]
        duda = duda_de(ultimo.get("entrega")) if con_duda and self.duda_detiene else ""
        if duda:
            self.db.actualizar(t["id"], estado="bloqueada", asignada=None, nota=f"{DUDA}{duda} · {motivo}")
            self._ev("bloqueo", f"{t['id']}: {motivo} y {s.nombre} dejó una duda; la contesta el orquestador antes de "
                                "gastar otro intento", t["id"], s.nombre)
            self._liberar(s)
            return
        self._sin_avance(False)
        # Dos intentos seguidos detenidos por lo mismo (el límite de imágenes, el tiempo máximo): el tercero haría igual. Las
        # pruebas en rojo no cuentan: cada intento recibe qué falló y suele avanzar. El error al arrancar tiene su propio freno.
        igual = re.sub(r"\d+", "#", motivo)[:300]
        previo = self.db.meta(f"ultimo_fallo:{t['id']}")
        self.db.poner_meta(f"ultimo_fallo:{t['id']}", igual)
        # Solo paradas con una causa concreta (el límite de imágenes, el tiempo máximo): un error sin detalle puede ser pasajero.
        if previo == igual and (motivo.startswith("detenido por ") or "(Detenido:" in motivo) \
                and (t.get("intentos") or 0) < (t.get("max_intentos") or self.max_intentos):
            self.db.borrar_meta(f"ultimo_fallo:{t['id']}")
            self.db.actualizar(t["id"], estado="bloqueada", asignada=None,
                               nota=f"dos intentos seguidos terminaron igual: {motivo}. Otro igual gastaría lo mismo: cambia el "
                                    "encargo («reintentar --prompt») o lo que lo frena")
            self._ev("bloqueo", f"{t['id']}: dos intentos seguidos terminaron igual ({motivo[:160]}); no se lanza un tercero "
                                "igual, pasa al orquestador", t["id"], s.nombre)
            self._liberar(s)
            return
        if (t.get("intentos") or 0) < (t.get("max_intentos") or self.max_intentos):
            self.db.actualizar(t["id"], estado="pendiente", asignada=None)
            self._ev("reintento", f"{t['id']}: {motivo}; vuelve a la cola para otro intento", t["id"], s.nombre)
        else:
            ult = (self.db.intentos(t["id"]) or [{}])[-1]
            detalle = (ult.get("verificacion") or "").splitlines()
            nota = motivo + (f" · {detalle[1].lstrip('- ')}" if len(detalle) > 1 else "")
            self.db.actualizar(t["id"], estado="bloqueada", asignada=None, nota=nota)
            self._ev("bloqueo", f"{t['id']}: {motivo} y ya no quedan intentos ({t.get('intentos')}); pasa a «Para ti»",
                     t["id"], s.nombre)
        self._liberar(s)

    def _liberar(self, s):
        try:
            os.remove(self._ruta_detener(s))
        except (OSError, TypeError):
            pass
        s.proc = s.verif = None
        s.tarea, s.intento, s.fase, s.detalle, s.parada, s.reasignar_a = None, None, "libre", "", None, None
        if s in self.externos:
            self.externos.remove(s)
            return
        self._guardar_slot(s)

    # ------------------------------------------------------------------------------------------- auxiliares
    def _identidad(self, wt):
        if self._git(wt, "config", "user.email", check=False).stdout.strip():
            return []
        return ["-c", "user.name=flujo", "-c", "user.email=flujo@localhost"]

    def _resumen_verificacion(self, est, codigo):
        if not est:
            return f"verificación sin estado (código {codigo})"
        lineas = [("OK" if est.get("ok") else "FALLÓ") + (f": {est['error']}" if est.get("error") else "")]
        for p in est.get("pasos") or []:
            lineas.append(f"- {p.get('clave', p.get('paso', '?'))}: código {p.get('codigo', '?')} · "
                          f"{p.get('resumen', '')}".rstrip(" ·"))
            if p.get("fallas"):
                n, total = len(p["fallas"]), p.get("n_fallas") or 0
                lineas.append(f"  Pruebas que fallaron ({total}):" if total else "  Final de la salida:")
                lineas += [f"  · {x}" for x in p["fallas"]]
                if total > n:
                    lineas.append(f"  … y {total - n} más")
        return recortar_texto("\n".join(lineas), 8000)

    def _leer_estado(self, s):
        return self._json(os.path.join(self.estado_dir, f"{s.prefijo}-{s.tarea['id']}.json"))

    @staticmethod
    def _json(path):
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    @staticmethod
    def _leer(path):
        try:
            with open(path, encoding="utf-8") as f:
                return f.read()
        except (OSError, TypeError):
            return ""

    def _ev(self, tipo, texto, tarea=None, ejecutor=None):
        self.db.evento(tipo, texto, tarea, ejecutor)


# ----------------------------------------------------------------------------------------------- comandos
def main(argv=None):
    """Los comandos de la cola viven en comandos.py; «python -m harness.nucleo.supervisor <comando>» sigue igual."""
    from harness.nucleo import comandos
    return comandos.main(argv)


if __name__ == "__main__":
    sys.exit(main())
