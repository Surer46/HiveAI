"""El límite de tokens por minuto de cada ejecutor por API: el que diga su entrada («max_tokens_minuto») o el que se aprendió
del proveedor (estado/ritmo-<ejecutor>.json), para que el turno siguiente empiece ya a ese ritmo."""
import json
import os

from harness.comun import configuracion, ui


def _ruta(quien):
    return os.path.join(ui.DATOS, "estado", f"ritmo-{configuracion.slug(quien or 'api')}.json")


def leer(conf, modelo, quien):
    propio = conf.get("max_tokens_minuto")
    if isinstance(propio, int) and not isinstance(propio, bool) and propio > 0:
        return propio
    try:
        with open(_ruta(quien), encoding="utf-8") as f:
            d = json.load(f)
        return int(d["tokens_minuto"]) if d.get("modelo") == modelo else 0
    except (OSError, ValueError, KeyError, TypeError):
        return 0


def guardar(quien, modelo, n):
    ruta = _ruta(quien)
    os.makedirs(os.path.dirname(ruta), exist_ok=True)
    with open(ruta + ".tmp", "w", encoding="utf-8") as f:
        json.dump({"modelo": modelo, "tokens_minuto": n}, f)
    ui.reemplazar(ruta + ".tmp", ruta, obligatorio=False)
