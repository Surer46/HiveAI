"""Cuándo se llama al orquestador: por cada entrega, o en tandas (config.json -> "orquestador" -> "tanda").

Cada llamada vuelve a leer toda su conversación, así que juntar varias entregas en una gasta menos. La regla es una sola y
la usan los dos hooks, «esperar», «pendientes» y la interfaz.

  "entregas": 1          tareas por revisar que hacen falta para llamarlo. 1 = en cuanto termina cada una.
  "espera_max_min": 45   o lo que haya, si la más antigua ya esperó esto.
  "al_vaciarse": true    o lo que haya, si nada puede seguir sin un veredicto.
  "urgentes": true       una bloqueada, una publicación fallida, una que pasó el 70 % de su tope de tokens o el supervisor caído lo llaman al momento. Con false, las
                         bloqueadas y las publicaciones fallidas cuentan como una entrega más.

- Antes del cierre nocturno se entrega lo que haya.
- Cuando se le llama, recibe todo lo pendiente, y lo ya avisado no cuenta para la tanda siguiente.
- Con «entregas» en 1, solo lo llaman las auditorías por revisar y las bloqueadas.
"""
import datetime
import glob
import math
import os
import time

from harness.comun import ui
from harness.nucleo import auditoria
from harness.nucleo.tareas import duda_de, gasto_de_tarea, tope_de_tarea

POR_OMISION = {"entregas": 1, "espera_max_min": 45, "al_vaciarse": True, "urgentes": True}
MAX_ENTREGAS, MAX_ESPERA = 50, 300  # el despertador vive 6 horas: una espera más larga no llegaría a cumplirse
ANTES_DEL_CIERRE_MIN = 15
MAX_TEXTO = 600  # de cada DUDA o PENDIENTE en el aviso; completa, en la auditoría


def valido(clave, v):
    if isinstance(POR_OMISION[clave], bool):
        return isinstance(v, bool)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        return False
    return (v == int(v) and 1 <= v <= MAX_ENTREGAS) if clave == "entregas" else 0 < v <= MAX_ESPERA


def _cruda(cfg):
    orq = cfg.get("orquestador")
    t = orq.get("tanda") if isinstance(orq, dict) else None
    return t if isinstance(t, dict) else {}


def leer(cfg):
    """Las cuatro opciones; en las que faltan o no sirven, la de por omisión."""
    t = _cruda(cfg)
    return {k: t[k] if k in t and valido(k, t[k]) else v for k, v in POR_OMISION.items()}


def malos(cfg):
    """[(clave, valor)] de lo escrito que no sirve o no se conoce."""
    orq = cfg.get("orquestador")
    t = orq.get("tanda") if isinstance(orq, dict) else None
    if t is not None and not isinstance(t, dict):
        return [("orquestador.tanda", t)]
    return [(f"orquestador.tanda.{k}", v) for k, v in (t or {}).items()
            if not k.startswith("_") and (k not in POR_OMISION or not valido(k, v))]


def describir(cfg):
    o = leer(cfg)
    if o["entregas"] == 1:
        return "una llamada por cada entrega"
    return (f"cada {o['entregas']:g} entregas, o a los {o['espera_max_min']:g} min"
            + (", o si nada puede seguir" if o["al_vaciarse"] else "")
            + ("; lo urgente, al momento" if o["urgentes"] else "; lo urgente espera con la tanda"))


# ----------------------------------------------------------------------------------------------- qué hay
def _marca(t):
    return repr(t.get("actualizada"))


def por_revisar(base):
    """(nuevas, ya avisadas), de la más antigua a la más reciente."""
    ts = sorted(base.tareas("por_revisar"), key=lambda t: t.get("actualizada") or 0)
    vistas = {m["clave"].split(":", 1)[1]: m["valor"] for m in base.metas("visto_entrega:")}
    nuevas = [t for t in ts if vistas.get(t["id"]) != _marca(t)]
    return nuevas, [t for t in ts if vistas.get(t["id"]) == _marca(t)]


def bloqueadas(base):
    """Las que todavía no se le avisaron (una vez por cada cambio: si la decisión es del usuario, no se insiste)."""
    return [t for t in base.tareas("bloqueada", "fallida") if base.meta(f"visto_bloqueo:{t['id']}") != _marca(t)]


def sin_publicar(base):
    """[(tarea, motivo)] de las aceptadas que no subieron y todavía no se le avisaron."""
    out = []
    for m in base.metas("publicar_pendiente:"):
        tid = m["clave"].split(":", 1)[1]
        t = base.tarea(tid)
        if t and t["estado"] == "aceptada" and base.meta(f"visto_publicar:{tid}") != m["valor"]:
            out.append((t, m["valor"] or ""))
    return out


def cerca_del_tope(base, cfg, nuevas=False):
    """[(tarea, gasto de los turnos cerrados, tope)] de las que corren y pasaron el aviso de su tope. `nuevas`: solo las que
    no se le avisaron."""
    out = []
    for m in base.metas("aviso_tope:"):
        tid = m["clave"].split(":", 1)[1]
        t = base.tarea(tid)
        if t and t["estado"] in ("corriendo", "verificando", "pendiente") and str(tope_de_tarea(base, cfg, tid)) == m["valor"] \
                and not (nuevas and base.meta(f"visto_tope:{tid}") == m["valor"]):
            out.append((t, gasto_de_tarea(base, tid), int(m["valor"])))
    return out


def marcar(base, revisar=(), bloq=(), publicar=(), topes=()):
    for t, _, tope in topes:
        base.poner_meta(f"visto_tope:{t['id']}", tope)
    for t in revisar:
        base.poner_meta(f"visto_entrega:{t['id']}", _marca(t))
    for t in bloq:
        base.poner_meta(f"visto_bloqueo:{t['id']}", _marca(t))
    for t, motivo in publicar:
        base.poner_meta(f"visto_publicar:{t['id']}", motivo)


# ----------------------------------------------------------------------------------------------- ¿ya toca?
def _nada_puede_seguir(base):
    """Nada corre y lo que queda en la cola espera un veredicto (o no va a salir solo)."""
    if base.tareas("corriendo", "verificando") or glob.glob(os.path.join(base.dir, "entrada", "*.md")):
        return False
    return len(base.detenidas()) == len(base.tareas("pendiente"))


def _cerca_del_cierre(cfg):
    if ui.extension_activa():
        return False
    ahora = datetime.datetime.now()
    return ui.en_cierre(cfg, ahora) or ui.en_cierre(cfg, ahora + datetime.timedelta(minutes=ANTES_DEL_CIERRE_MIN))


def motivo(base, cfg, ahora=None, ignorar=()):
    """Por qué toca llamarlo ya, o "" si la tanda sigue juntándose. `ignorar`: {(tarea, marca)} que ya sabe por otra vía."""
    o, ahora = leer(cfg), ahora or time.time()
    fuera = lambda t: (t["id"], _marca(t)) in ignorar  # noqa: E731
    juntas = [t for t in por_revisar(base)[0] if not fuera(t)]
    bloq = [t for t in bloqueadas(base) if not fuera(t)]
    pub = [t for t, _ in sin_publicar(base) if not fuera(t)] if o["entregas"] > 1 else []
    if o["entregas"] == 1:
        return "terminó trabajo en cola" if juntas or bloq else ""
    if o["urgentes"]:
        if bloq:
            return f"urgente: {', '.join(t['id'] for t in bloq)} bloqueada"
        if pub:
            return f"urgente: {', '.join(t['id'] for t in pub)} aceptada, pero sin publicar"
        topes = [t["id"] for t, _, _ in cerca_del_tope(base, cfg, nuevas=True)]
        if topes:
            return f"urgente: {', '.join(topes)} está cerca de su tope de tokens"
    else:
        juntas += bloq + pub
    if not juntas:
        return ""
    if len(juntas) >= o["entregas"]:
        return f"tanda completa ({len(juntas)} de {o['entregas']:g})"
    espera = (ahora - min(t.get("actualizada") or ahora for t in juntas)) / 60
    if espera >= o["espera_max_min"]:
        return f"{len(juntas)} de {o['entregas']:g}, y la más antigua ya esperó {espera:.0f} min"
    if o["al_vaciarse"] and _nada_puede_seguir(base):
        return f"{len(juntas)} de {o['entregas']:g}, y nada puede seguir sin tu veredicto"
    if _cerca_del_cierre(cfg):
        return f"{len(juntas)} de {o['entregas']:g}, antes del cierre nocturno"
    return ""


def conocidas(base):
    """Lo que hay ahora mismo, para «ignorar»."""
    ts = por_revisar(base)[0] + bloqueadas(base) + [t for t, _ in sin_publicar(base)]
    return {(t["id"], _marca(t)) for t in ts}


def avance(base, cfg):
    """«2 de 3 por revisar · la más antigua, hace 12 min», o "" sin tandas o sin nada juntándose."""
    o = leer(cfg)
    if o["entregas"] == 1:
        return ""
    nuevas = por_revisar(base)[0]
    if not nuevas:
        return ""
    minutos = (time.time() - (nuevas[0].get("actualizada") or time.time())) / 60
    return f"{len(nuevas)} de {o['entregas']:g} por revisar · la más antigua, hace {minutos:.0f} min"


# ----------------------------------------------------------------------------------------------- el aviso
def resumen(base, cfg, t):
    """Lo que hace falta para saber cuál mirar primero, sin abrir cada auditoría: [renglones]."""
    repo = os.path.abspath(cfg.get("repo") or ".")
    rama_base = (cfg.get("supervisor") or {}).get("rama_base") or cfg.get("rama_principal") or "main"
    intentos = base.intentos(t["id"])
    ult = intentos[-1] if intentos else {}
    verif = next((i["verificacion"] for i in reversed(intentos) if i.get("verificacion")), "") or ""
    partes = [x.strip().lstrip("- ") for x in verif.splitlines()[1:] if x.startswith("- ")]
    cambio = auditoria._git(repo, "diff", "--shortstat", f"{rama_base}...{t.get('rama') or 'tarea/' + t['id']}").strip()
    negados = [x.get("accion") or "?" for i in intentos for x in i.get("negados") or []]
    out = [f"{t['id']}  {t['titulo']}  ·  {os.path.relpath(auditoria.ruta(repo, t['id']), repo)}",
           f"  {ult.get('ejecutor') or 'sin ejecutor'} · {len(intentos)} intento(s) · "
           f"pruebas: {(verif.splitlines() or ['no se corrieron'])[0]}"
           + (f" ({_corto(' | '.join(partes), 200)})" if partes else ""),
           f"  cambio: {cambio or 'sin cambios'}"]
    alertas = [x for i in intentos for x in i.get("alertas") or []]
    guiones = [x for x in alertas if x.startswith("mec ")]
    alertas = [x for x in alertas if x not in guiones]
    if guiones:
        out.append(f"  ⚑ CAMBIÓ GUIONES PROTEGIDOS: {_corto(' · '.join(dict.fromkeys(guiones)), 400)}")
    if alertas:
        out.append(f"  ⚑ ABRE OTROS PROGRAMAS ({len(alertas)}): {_corto(' · '.join(dict.fromkeys(alertas)), 400)}")
    if negados:
        out.append(f"  permisos negados ({len(negados)}): {_corto(' · '.join(dict.fromkeys(negados)), 300)}")
    entrega = next((i["entrega"] for i in reversed(intentos) if i.get("entrega")), {})
    for clave, nombre in (("duda", "DUDA"), ("pendiente", "PENDIENTE")):
        texto = duda_de({"duda": entrega.get(clave)})  # vacío si dice «ninguna», «nada»...
        if texto:
            out.append(f"  {nombre}: {_corto(texto, MAX_TEXTO)}")
    return out


def _corto(texto, n):
    texto = " ".join(str(texto).split())
    return texto if len(texto) <= n else texto[:n].rstrip() + "… (completo en la auditoría)"
