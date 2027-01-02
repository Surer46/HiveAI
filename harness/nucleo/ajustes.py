"""Los ajustes que se cambian desde la interfaz (tecla c): qué hay, qué vale cada uno y cómo se guarda.

Escribe en el archivo donde ya está cada cosa (config.json, ajustes/<sección>.json o ajustes/ejecutores/<id>.json) y solo lo
que cambió. Dejar un ajuste vacío lo quita: vuelve a regir el de por omisión. Aquí no están los permisos de cada ejecutor
(listas largas: se editan en su archivo), las claves de API (tecla k) ni la publicación (tecla g).
"""
import math
import re
import shutil
import subprocess

from harness.comun import configuracion, memoria, tiempos, ui
from harness.nucleo import relevo, tanda

RE_HORA = re.compile(r"([01]\d|2[0-3]):[0-5]\d")


class Ajuste:
    """tipo: entero, numero, si_no, hora, modelo o texto. `cero`: qué significa 0 ("" = no se admite)."""

    def __init__(self, clave, nombre, tipo, omision=None, ayuda="", unidad="", cero="", minimo=1, maximo=None, ejecutor=None):
        self.clave, self.nombre, self.tipo, self.omision, self.ayuda = clave, nombre, tipo, omision, ayuda
        self.unidad, self.cero, self.minimo, self.maximo, self.ejecutor = unidad, cero, minimo, maximo, ejecutor

    def leer(self, texto):
        """Lo que escribió el usuario, ya comprobado; None = quitarlo. ValueError si no sirve."""
        texto = str(texto).strip()
        if not texto:
            return None
        if self.tipo in ("modelo", "texto"):
            return texto
        if self.tipo == "hora":
            texto = texto.zfill(5)
            if not RE_HORA.fullmatch(texto):
                raise ValueError("escribe la hora como 02:45")
            return texto
        crudo = re.sub(r"[\s_]", "", texto)
        try:
            v = int(crudo) if self.tipo == "entero" else float(crudo.replace(",", "."))
        except ValueError:
            raise ValueError("escribe un número entero, sin puntos ni comas" if self.tipo == "entero" else "escribe un número")
        self.comprobar(v)
        return int(v) if v == int(v) else v

    def comprobar(self, v):
        if self.tipo == "si_no":
            bien = isinstance(v, bool)
        elif self.tipo in ("entero", "numero"):
            bien = (not isinstance(v, bool) and isinstance(v, (int, float)) and math.isfinite(v)
                    and (self.tipo == "numero" or v == int(v)))
            if bien and not (v == 0 and self.cero):
                if v < self.minimo or v <= 0:
                    raise ValueError(f"el mínimo es {self.minimo:g}" if self.minimo >= 1 else "tiene que ser mayor que 0")
                if self.maximo and v > self.maximo:
                    raise ValueError(f"el máximo es {self.maximo:g}")
        else:
            bien = isinstance(v, str)
        if not bien:
            raise ValueError(f"{self.nombre}: {v!r} no sirve")

    def mostrar(self, v):
        if v is None:
            return "—"
        if self.tipo == "si_no":
            return "sí" if v else "no"
        if self.tipo in ("entero", "numero") and isinstance(v, (int, float)):
            if v == 0 and self.cero:
                return self.cero
            return f"{v:,}".replace(",", " ") + (f" {self.unidad}" if self.unidad else "")
        return str(v)


def cuentas(cfg):
    """Las cuentas («proveedor») que comparten varios ejecutores."""
    todas = [(e.get("proveedor") or "").lower() for e in ejecutores(cfg)]
    return sorted({c for c in todas if c and "." not in c and todas.count(c) > 1})


def _generales(cfg):
    A = Ajuste
    tope = "sin tope"
    grupos = [
        ("Orquestador: cuándo se le llama", [
            A("orquestador.tanda.entregas", "Entregas por llamada", "entero", 1, "Cuántas tareas por revisar se juntan antes de "
              "llamarlo. 1: en cuanto termina cada una. Más gasta menos, pero las que tocan los mismos archivos esperan más.",
              maximo=tanda.MAX_ENTREGAS),
            A("orquestador.tanda.espera_max_min", "Espera máxima de una entrega", "numero", 45, "Si la tanda no se completa, se "
              "le llama con lo que haya cuando la más antigua lleva este tiempo.", "min", minimo=0.1, maximo=tanda.MAX_ESPERA),
            A("orquestador.tanda.al_vaciarse", "Entregar si nada puede seguir", "si_no", True),
            A("orquestador.tanda.urgentes", "Lo urgente, al momento", "si_no", True),
            A("orquestador.max_diff", "Diff más largo que se le entrega", "entero", relevo.MAX_DIFF, "De cada tarea, en «entregas». "
              "Uno más largo no se copia: va su lista de archivos y la orden para verlo.", "caracteres", "sin tope")]),
        ("Topes de gasto y de intentos", [
            A("limites.tokens_por_tarea", "Tokens por tarea", "entero", 500000, "La suma de todos sus intentos. Al llegar, pasa a "
              "«Para ti».", "tokens", tope),
            A("limites.tokens_por_dia", "Tokens por día, todos juntos", "entero", 0, "Al llegar no se lanza nada nuevo hasta "
              "mañana; lo que corre termina.", "tokens", tope),
            A("limites.aviso_tope_pct", "Avisar al pasar este % del tope de la tarea", "entero", 70, "", "%", "sin aviso", maximo=99),
            A("limites.max_cuelgues", "Comandos colgados que terminan un turno", "entero", 2, "Al llegar, la tarea pasa a otro "
              "ejecutor.", "", "nunca"),
            A("limites.imagenes_por_turno", "Imágenes por turno", "entero", 5, "Al pasarlas, se corta el turno.", "", "sin límite"),
            A("supervisor.max_intentos", "Intentos por tarea", "entero", 3, "Rige para las tareas nuevas."),
            A("limites.intentos_sin_avance", "Intentos seguidos sin avance", "entero", 4, "Al llegar, el harness se pausa y te "
              "avisa.", "", "no se pausa"),
            A("limites.reintentos_orquestador", "Reintentos que decide el orquestador", "entero", 2, "Por tarea. Pasado esto, "
              "reintentarla lo decides tú.", "", "sin límite"),
            A("supervisor.min_memoria_mb", "Memoria libre mínima para lanzar", "entero", memoria.MINIMO_MB, "Memoria virtual. Por "
              "debajo no se lanza nada nuevo hasta que se libere.", "MB", "no se mira"),
            A("verificacion.min_memoria_mb", "Memoria libre mínima para las pruebas", "entero", 0, "Lo que ocupa tu suite en su peor "
              "momento. Sin esto, la espera el mínimo de arriba.", "MB", "el de arriba"),
            *[A(f"limites.a_la_vez.{c}", f"A la vez con la cuenta «{c}»", "entero", 0, "Cuántos de sus ejecutores pueden trabajar al "
                "mismo tiempo. Verificar no cuenta.", "", "sin límite") for c in cuentas(cfg)],
            A("supervisor.duda_detiene", "Parar si el ejecutor dejó una duda", "si_no", True)]),
        ("Publicación (tecla g para el remoto)", [
            A("publicar.grupo", "Tareas que se publican juntas", "entero", 1, "Hasta cuántas aceptadas se unen y se prueban en una "
              "sola corrida. Lo asigna el orquestador («flujo.cmd grupo N»). 1: de una en una.", maximo=20),
            A("publicar.avanzar_local", "Avanzar tu rama local al publicar", "si_no", False),
            A("publicar.limpiar_ramas", "Borrar la rama de la tarea al publicarla", "si_no", False, "Solo si quedó entera en lo "
              "publicado. Las viejas: «flujo.cmd ramas --limpiar».")]),
        ("Actualizaciones (tecla u)", [
            A("harness.releases", "Repositorio de versiones", "texto", None, "Donde se publican las versiones de HiveAI, como "
              "dueño/HiveAI. Vacío: no se busca."),
            A("harness.buscar", "Avisar una vez al día si hay una nueva", "si_no", True),
            A("harness.prerelease", "Incluir versiones de prueba", "si_no", False)]),
        ("Tiempos límite", [
            A(k, para[0].upper() + para[1:], "numero", tiempos.plazo_satelite({**cfg, "coordinacion": {}})
              if k == "coordinacion.max_min_respuesta" else valor, f"En la configuración: {k}", unidad,
              "sin límite" if cero else "", minimo=0.01)
            for k, (valor, unidad, cero, para) in tiempos.TIEMPOS.items()]),
    ]
    if ui.horario_aplica(cfg):
        grupos.append(("Horario nocturno", [
            A("horario.cierre_desde", "No se empieza nada nuevo desde", "hora", None, "Vacío: sin cierre nocturno."),
            A("horario.todo_detenido", "Se detiene lo que siga corriendo a", "hora"),
            A("horario.red_seguridad_hasta", "El cierre termina a", "hora")]))
    return grupos


def _de_ejecutor(datos, cfg, e):
    """Los de un ejecutor. Con la configuración repartida, sus límites son suyos; en un solo config.json, lo que es de la
    CLI lo comparten todos los que la usan, y se dice."""
    A, suyo = Ajuste, bool(e.get("id"))
    conf = configuracion.conf_de(cfg, e["cli"], e["nombre"])
    out = [A("modelo", "Modelo", "modelo", None, "Vacío: el general de su CLI o su API.", ejecutor=e),
           A("esfuerzo", "Esfuerzo", "texto", None, "low, medium, high… según el modelo. Vacío: el suyo por omisión.", ejecutor=e),
           A("tope_dia", "Tope de tokens por día", "entero", 0, "Al llegar, queda fuera hasta mañana y sus tareas pasan a otro.",
             "tokens", "sin tope", ejecutor=e),
           A("mec", "Órdenes mec que puede usar", "texto", None, "«todas», o sus nombres separados por comas. Vacío: ninguna. Se "
             "definen con la tecla m." + ("" if suyo else f" Vale para todos los que usan «{e['cli']}»."), ejecutor=e)]
    if conf.get("api"):
        from harness.api.proveedores import MAX_CONTEXTO
        juntos = "" if suyo else f" Vale para todos los que usan «{e['cli']}»."
        out.append(A("max_contexto", "Contexto antes de recortar", "entero", MAX_CONTEXTO, "Al pasarlo, los resultados viejos se "
                     "cambian por un renglón." + juntos, "tokens", "no se recorta", ejecutor=e))
        out.append(A("max_tokens_minuto", "Tokens de entrada por minuto", "entero", 0, "El límite por minuto del proveedor: se "
                     "espera lo justo antes de pedir, en vez de chocar con él. Vacío: el que se aprenda del primer aviso." + juntos,
                     "tokens", "sin límite", ejecutor=e))
        if str(conf.get("api")).lower() == "anthropic":
            out.append(A("cache_1h", "Caché de una hora", "si_no", False, "Para turnos con comandos de más de 5 minutos. Escribirla "
                         "cuesta el doble; leerla, lo mismo." + juntos, ejecutor=e))
        out.append(A("max_peticiones_dia", "Peticiones por día", "entero", 0, "Para un plan gratuito que limita peticiones y no "
                     "tokens. Si las que quedan no alcanzan para una tarea típica, no se le da otra hasta mañana." + juntos, "",
                     "sin tope", ejecutor=e))
    if suyo:
        for campo, clave in configuracion.LIMITES_PROPIOS.items():
            if campo == "max_min_respuesta_api" and not conf.get("api"):
                continue
            _, unidad, cero, para = tiempos.TIEMPOS[clave]
            out.append(A(campo, para[0].upper() + para[1:], "numero", tiempos.tiempo(cfg, clave), "Solo para este ejecutor. "
                         "Vacío: el general.", unidad, "sin límite" if cero else "", minimo=0.01, ejecutor=e))
    return out


def ejecutores(cfg):
    """Los que se pueden ajustar, con la forma de «supervisor.ejecutores»."""
    sup = cfg.get("supervisor") or {}
    lista = sup.get("ejecutores") or [{"nombre": c.get("nombre", k), "cli": k} for k, c in (cfg.get("ejecutores") or {}).items()]
    return [e for e in lista if e.get("cli") != "mecanico"]


def grupos(datos, cfg):
    """[(título, [Ajuste])]: el orquestador, un grupo por ejecutor y lo demás."""
    g = _generales(cfg)
    return g[:1] + [(f"Ejecutor: {e['nombre']}", _de_ejecutor(datos, cfg, e)) for e in ejecutores(cfg)] + g[1:]


def valor(cfg, a):
    """(lo que rige, ¿está escrito?)."""
    if a.ejecutor:
        e, conf = a.ejecutor, configuracion.conf_de(cfg, a.ejecutor["cli"], a.ejecutor["nombre"])
        if a.clave == "tope_dia":
            v = ((cfg.get("limites") or {}).get("tokens_por_dia_ejecutor") or {}).get(e["nombre"])
        else:
            v = (e.get(a.clave) if a.clave in ("modelo", "esfuerzo") else None) or conf.get(a.clave)
    else:
        v = cfg
        for k in a.clave.split("."):
            v = v.get(k) if isinstance(v, dict) else None
    if a.clave == "mec":
        from harness.mecanico import mec
        xs = mec.lista_de({"mec": v})
        return ("todas" if xs is True else ", ".join(sorted(xs)), True) if xs else (None, False)
    if v is None or v == "":
        return a.omision, False
    try:
        if a.tipo in ("entero", "numero", "si_no"):
            a.comprobar(v)
    except ValueError:
        return a.omision, False  # escrito, pero no sirve: rige el de por omisión («revisar» lo marca)
    return v, True


# ----------------------------------------------------------------------------------------------- guardar
def _poner_en(d, ruta, v):
    """Pone (o quita, con None) una clave «a.b.c», sin dejar secciones vacías que no estaban."""
    k, _, resto = ruta.partition(".")
    if resto:
        hijo = d.get(k)
        if hijo is None:
            if v is None:
                return
            hijo = d[k] = {}
        if not isinstance(hijo, dict):
            raise ValueError(f"«{k}» no es una sección en la configuración: corrígela a mano")
        _poner_en(hijo, resto, v)
    elif v is None:
        d.pop(k, None)
    else:
        d[k] = v


def _secciones(datos):
    cfg = configuracion.secciones(datos)
    if cfg["_errores"]:
        raise ValueError(ui.errores_de_config(cfg))
    return cfg


def poner(datos, cambios):
    """Guarda {"seccion.clave": valor} (None = quitar). Comprueba todo antes de escribir."""
    completa = configuracion.cargar(datos)
    conocidos = {a.clave: a for _, xs in _generales(completa) for a in xs}
    cfg = _secciones(datos)
    for clave, v in cambios.items():
        if clave not in conocidos:
            raise ValueError(f"no conozco el ajuste «{clave}»")
        if v is not None:
            try:
                conocidos[clave].comprobar(v)
            except ValueError as e:
                raise ValueError(f"{clave}: {e}")
            if isinstance(v, float) and v == int(v):
                v = int(v)
        _poner_en(cfg, clave, v)
    configuracion.guardar_secciones(datos, cfg)


def poner_lista(datos, clave, valores):
    """Guarda una lista de textos (vacía = quitarla)."""
    cfg = _secciones(datos)
    _poner_en(cfg, clave, list(valores) or None)
    configuracion.guardar_secciones(datos, cfg)


def poner_ejecutor(datos, e, campo, v):
    """Cambia algo de un ejecutor (None = quitar), en su archivo o en su lugar de config.json."""
    if e.get("id"):
        ruta = configuracion.ruta_ejecutor(datos, e["id"])
        d, mal = configuracion.leer_json(ruta)
        if mal:
            raise ValueError(f"ajustes/ejecutores/{e['id']}.json: {mal}")
        _poner_en(d, campo, v)
        configuracion.escribir(ruta, d)
        return
    cfg = _secciones(datos)
    if campo == "tope_dia":
        topes = dict((cfg.get("limites") or {}).get("tokens_por_dia_ejecutor") or {})
        topes.pop(e["nombre"], None)
        if v:
            topes[e["nombre"]] = v
        _poner_en(cfg, "limites.tokens_por_dia_ejecutor", topes or None)
    else:
        propio = next((x for x in (cfg.get("supervisor") or {}).get("ejecutores") or [] if x.get("nombre") == e["nombre"]), None)
        de_la_cli = cfg.setdefault("ejecutores", {}).setdefault(e["cli"], {})
        # Modelo y esfuerzo son de cada uno si está en «supervisor.ejecutores»; lo demás, de su CLI.
        _poner_en(propio if propio is not None and campo in ("modelo", "esfuerzo") else de_la_cli, campo, v)
    configuracion.guardar_secciones(datos, cfg)


def guardar(datos, a, v):
    poner_ejecutor(datos, a.ejecutor, a.clave, v) if a.ejecutor else poner(datos, {a.clave: v})


# ----------------------------------------------------------------------------------------------- modelos
def modelos(cfg, e):
    """Los que ofrece esa CLI o esa API (no gasta tokens). [] si no los lista."""
    conf = configuracion.conf_de(cfg, e["cli"], e["nombre"])
    if conf.get("api"):
        from harness.api import alta, proveedores
        return sorted(alta.modelos(proveedores.resolver(conf)))
    from harness.ejecutores import ejecutor
    ad = ejecutor.adaptador(e["cli"], cfg)
    exe = shutil.which(conf.get("exe") or e["cli"])
    if ad is None or not ad.listar_modelos or not exe:
        return []
    try:
        r = subprocess.run([exe, *ad.listar_modelos], capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=40, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return []
    # Un modelo por renglón; el nombre es lo primero («gemini-4-neon-high   Gemini 4 Neon (High)»).
    primeras = [x.split()[0] for x in re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", r.stdout or "").splitlines() if x.strip()]
    return list(dict.fromkeys(x for x in primeras if re.search(r"[-/]", x) and re.fullmatch(r"[\w./:@\[\]-]+", x)))
