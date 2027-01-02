"""Candados entre procesos: un solo supervisor por cola y una sola publicación a la vez.

Son candados del sistema sobre un archivo: duran lo que dure el proceso, y Windows los suelta solo si muere, así que
nunca queda uno viejo estorbando. El del supervisor se toma antes de crearlo: al crearse ya devuelve tareas a la cola, y
eso pisaría al que está trabajando.
"""
import os

_tomados = {}  # carpeta de datos -> archivo abierto: cerrarlo soltaría el candado
LEJOS = 4096   # el byte que se bloquea: lejos del texto, para que otro pueda leerlo


def candado(ruta, texto=""):
    """(archivo, ""): es nuestro hasta cerrarlo. (None, texto): lo tiene otro, con lo que dejó escrito."""
    os.makedirs(os.path.dirname(ruta), exist_ok=True)
    # Sin búfer: con él, leer el texto leería de más y tropezaría con el byte bloqueado.
    f = open(ruta, "a+b", buffering=0)
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(LEJOS)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.seek(0)
        dice = f.read(200).decode("utf-8", "replace").strip()
        f.close()
        return None, dice or "?"
    f.truncate(0)
    f.write(str(texto).encode("utf-8")[:200])
    return f, ""


def tomar(datos):
    """None si esta cola queda a cargo de este proceso; si ya la lleva otro, su número de proceso («?» si no se sabe)."""
    datos = os.path.abspath(datos)
    if datos in _tomados:
        return None
    f, otro = candado(os.path.join(datos, "estado", "supervisor.lock"), os.getpid())
    if f is None:
        return otro
    _tomados[datos] = f
    return None


def abierto(datos):
    """¿Vive el proceso que lleva esta cola, aunque esté ocupado? Se mira su número y no se prueba el candado: probarlo lo tomaría un
    instante, y un harness que abriera justo entonces creería que ya hay otro."""
    ruta = os.path.join(datos, "estado", "supervisor.lock")
    try:
        with open(ruta, "rb", buffering=0) as f:
            return vive(f.read(200).decode("utf-8", "replace").strip(), os.path.getmtime(ruta))
    except OSError:
        return False


def soy(pid):
    """¿Ese número es el de este proceso? En un entorno virtual de Windows, el python.exe del .venv es un lanzador que abre al
    verdadero: quien lo lanzó anotó el número del lanzador, que es el padre de este."""
    return str(pid) in (str(os.getpid()), str(os.getppid()))


def vive(pid, desde=None):
    """¿Sigue corriendo ese proceso? Con `desde` (una hora en la que ya existía), uno nacido después no es él: Windows
    reutiliza los números."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid == os.getpid():
        return True
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except PermissionError:
            return True
        except OSError:
            return False
    import ctypes
    from ctypes import wintypes
    k = ctypes.windll.kernel32
    k.OpenProcess.restype = wintypes.HANDLE
    k.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    k.CloseHandle.argtypes = (wintypes.HANDLE,)
    k.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(wintypes.FILETIME),) * 4
    h = k.OpenProcess(0x1000, False, pid)  # solo consultar
    if not h:
        return ctypes.GetLastError() == 5  # existe, pero es de otro usuario
    codigo = wintypes.DWORD()
    try:
        if not k.GetExitCodeProcess(h, ctypes.byref(codigo)) or codigo.value != 259:  # 259: todavía corre
            return False
        t = [wintypes.FILETIME() for _ in range(4)]
        if desde and k.GetProcessTimes(h, *map(ctypes.byref, t)):
            nacio = ((t[0].dwHighDateTime << 32) + t[0].dwLowDateTime) / 1e7 - 11644473600  # de 1601 a 1970
            return nacio <= desde + 2
        return True
    finally:
        k.CloseHandle(h)


def aviso(pid):
    return (f"Ya hay un harness abierto con esta cola (proceso {pid}). Dos a la vez lanzarían la misma tarea dos veces: "
            "usa la ventana que ya está abierta, o ciérrala antes de abrir esta. Los demás comandos (cola, pendientes, "
            "cuota...) funcionan igual.")
