# Instalar HiveAI

Guía corta para instalar HiveAI (el harness de flujo autónomo) en un proyecto, ya sea uno en curso o uno nuevo, y para que lo use
cualquier orquestador: otra IA con acceso a una terminal (Claude, GPT, Gemini…) o la misma en otra PC. El protocolo
completo está en `flujo-autonomo.md`, en esta misma carpeta.

## Qué es

Un orquestador escribe tareas para ejecutores de IA (Gemini por la CLI `agy`, Claude Code…) y el harness las reparte,
las lanza, las verifica y las audita. El orquestador decide sobre el resultado. El usuario solo interviene en lo que
aparece en «Para ti». El orquestador no
escribe código de producción.

## Requisitos

- Windows con PowerShell, y Python 3.10 o más nuevo (`python` o `py` en el `PATH`).
- Al menos una CLI de ejecutor, con su sesión ya iniciada por el usuario: `agy` (AntiGravity, Gemini) y/o `claude`
  (Claude Code). El orquestador no inicia sesión ni instala nada por su cuenta: eso va a «Para ti».
- Las herramientas del lenguaje del proyecto para compilar (si hace falta) y correr sus pruebas.

## Instalar desde el ZIP

1. **Extraer** `HiveAI-<versión>.zip` en la carpeta del proyecto. Queda `<proyecto>\flujo\`, con el código, el lanzador
   `flujo.cmd` y esta guía. Si el proyecto es un repo de git, la carpeta puede quedar dentro: el primer uso la agrega a
   `.git\info\exclude`, que es local y no cambia `.gitignore` ni se sube.
2. **Primer uso:**

   ```powershell
   & '<proyecto>\flujo\flujo.cmd' revisar
   ```

   La primera vez crea `config.json` con el nombre del proyecto y su repo, detectados solos: la primera carpeta con
   `.git` subiendo desde `<proyecto>`. Muestra qué falta ajustar. Si la CLI lista sus modelos (`agy models`,
   `opencode models`), avisa cuando el modelo configurado no aparece: no lo cambia, porque el modelo es de cada
   proyecto, pero evita que los intentos fallen al arrancar.

   **Entorno propio:** si el proyecto tiene `flujo\.venv` (por ejemplo, con `textual`), `flujo.cmd` lo usa solo. Así,
   extraer un ZIP nuevo encima no pierde ese ajuste.
3. **Configurar** `<proyecto>\flujo\config.json`:
   - `ejecutores`: para cada CLI, `exe` (ruta o nombre en el `PATH`), `modelo`, `nombre` y, para Claude, `esfuerzo`,
     `permitidos` y `prohibidos` (los decide el usuario). Además, `cli_por_omision`.
   - `verificacion`: viene vacía, porque depende del lenguaje. El orquestador define con los comandos del propio
     proyecto `compilar` (si el lenguaje compila), `pruebas` (obligatorio: las pruebas automáticas) e `interfaz` (si hay
     pruebas de interfaz); además, si hacen falta, `variantes`, `path_extra`, `candado` y `ocupado`. Qué es cada una y
     las reglas de pruebas para cualquier lenguaje están en «Pruebas y verificación» de `flujo-autonomo.md`. Borrar la
     `_nota`.
   - `estilo_ejecutores`: `caveman` por omisión (respuestas cortas de los ejecutores, menos tokens). Si la skill
     «caveman» no está instalada en la CLI de un ejecutor, pedir permiso al usuario para instalarla; mientras tanto, la
     instrucción resumida funciona igual. Para AGY, el ZIP la trae como plugin:
     `agy plugin install <proyecto>\flujo\config\plugins\caveman` (comprobar con `agy plugin list`).
   - `horario`: `cierre_desde` (02:45), `todo_detenido` (03:00), `red_seguridad_hasta` (06:00). Solo rige en el
     principal: un satélite no tiene horario.
   - Repetir `flujo.cmd revisar` hasta que diga «Todo listo».
4. **Comprobar el harness:** `& '<proyecto>\flujo\flujo.cmd' pruebas`. Deben salir todas en verde; no usan IA.
5. **Abrir la interfaz** en una pestaña que el usuario pueda ver: `& '<proyecto>\flujo\flujo.cmd'`.
6. **Registrar a los ejecutores:** `flujo.cmd ejecutor-agregar <nombre> --cli <cli>`, o la tecla `n` en la interfaz.
7. **Orquestador autónomo:** `flujo.cmd orquestador --instalar --carpeta <carpeta donde corre su sesión de Claude
   Code>`. Deja dos hooks: uno que lo despierta cuando una tarea queda por revisar o bloqueada, y otro que, si queda
   algo suyo al terminar su turno, no lo deja detenerse a preguntar. Con la cola vacía o mientras el supervisor
   trabaja, no se le llama. Ver «El orquestador: se le llama solo cuando hay algo suyo» en `flujo-autonomo.md`. Si
   ya estaba instalado de una versión anterior, se vuelve a correr para que quede el despertador.

Todo lo del proyecto (configuración, base, estado, logs y uso) queda dentro de esa carpeta `flujo\`. Para quitarlo,
basta con borrarla.

**Nueva versión del harness:** se arma desde una copia que funcione con `flujo.cmd empaquetar --salida <carpeta>`.
Corre las pruebas antes y no arma el ZIP si alguna falla. Para actualizar un proyecto, se extrae encima: el ZIP no
trae `config.json` ni datos, así que no los pisa.

### El comando `hiveai` (opcional)

```powershell
& '<proyecto>\flujo\flujo.cmd' instalar-cli
```

Deja `hiveai.cmd` en `%USERPROFILE%\.hiveai\bin` y agrega esa carpeta a tu PATH (el de tu usuario; no pide administrador). Rige
en las terminales que abras después. Desde la carpeta de un proyecto, o cualquiera de sus subcarpetas, `hiveai <comando>` es lo
mismo que su `flujo.cmd <comando>`, y `hiveai` solo abre su interfaz. Cada proyecto corre con su propia copia del harness.
Para otro: `hiveai --proyecto <carpeta> <comando>`. `flujo.cmd instalar-cli --quitar` lo deshace.

### Actualizaciones desde GitHub (opcional)

Con el repositorio donde se publican las versiones de HiveAI en `config.json` (o en los ajustes, tecla `c`):

```json
"harness": { "releases": "dueño/HiveAI" }
```

- La interfaz mira una vez al día si hay una versión nueva, la anuncia arriba a la derecha y la tecla `u` muestra qué trae, con un
  botón para instalarla. Desde la terminal: `flujo.cmd actualizar` (y `--instalar`).
- Instalar no toca los datos del proyecto. Antes comprueba la huella de la descarga (la que publica GitHub), que el ZIP sea el
  harness de esa versión y que arranque con tu proyecto, en una carpeta aparte. Lo que corre sigue: la actualización en caliente.
- Lo reemplazado queda en `flujo\respaldos-harness\`; `flujo.cmd actualizar --volver` repone la versión anterior.
- Una copia que es un clon de git se actualiza con git. `"prerelease": true` incluye las versiones de prueba; `"buscar": false`
  apaga el aviso diario.
- Quien publica HiveAI: `flujo.cmd empaquetar` y después `flujo.cmd publicar-version [--notas <archivo>]` (con la CLI `gh` y su sesión).

## La configuración: un archivo o varios

Todo cabe en `config.json`. Cuando crece, `flujo.cmd ordenar-config` lo reparte; guarda el original y comprueba que rija
exactamente lo mismo (si no, lo deja como estaba):

```
flujo\
  config.json                proyecto, repo, horario, publicación...
  ajustes\
    verificacion.json        cómo se compila y se prueba
    limites.json             topes generales y tiempos límite
    ejecutores\
      neon.json              un ejecutor: CLI o API, modelo, permisos, límites, tope y respaldo
      nvidia-api.json
```

- **El nombre del archivo es el identificador del ejecutor.** Sirve en las tareas (`- Ejecutor: nvidia-api`), en los comandos
  y en `respaldo`. `nombre` es lo que se muestra. Minúsculas, números y guiones.
- **Los permisos y límites son de cada ejecutor**, aunque dos usen la misma CLI o API.
- **Cualquier otra sección** puede tener su archivo: `ajustes/publicar.json` es la sección `publicar`.
- Los cambios rigen en caliente, como en `config.json`.

```json
{
  "nombre": "NVIDIA API",
  "api": "nvidia",
  "modelo": "nvidia/nemotron-3.5-super-vl-120b-a12b",
  "tope_dia": 1000000,
  "max_contexto": 80000,
  "max_min_comando": 3,
  "respaldo": ["deepseek"],
  "permitidos": ["git diff*"],
  "prohibidos": ["git push*"]
}
```

Con `cli` (`gemini`, `claude`, `opencode`...) en vez de `api`, es una CLI. Los límites propios son `max_min_comando`,
`max_min_tarea` y `max_min_respuesta_api`; sin ellos rige el general. `"activo": false` lo aparta sin borrarlo, y `orden` es
su lugar en la lista.

**Al agregar uno** (`n`, `k`, `ejecutor-agregar`, `api-agregar`) empieza con los permisos mínimos: ver el estado de git y
correr las pruebas. `--copiar-permisos-de <ejecutor>` parte de los de otro, como copia independiente.

**Si un archivo queda mal escrito,** `flujo.cmd revisar` dice cuál, en qué renglón y columna. El harness que ya corre sigue con
lo último válido, y uno nuevo no arranca: con valores por omisión se perderían tus topes. `flujo.cmd config` muestra lo que
rige y de qué archivo sale, y `flujo.cmd config <ejecutor>`, uno completo.

## Comandos del orquestador

Desde PowerShell: `& '<proyecto>\flujo\flujo.cmd' <comando>`. Desde Bash:
`FLUJO_DATOS=<proyecto>/flujo python <proyecto>/flujo/flujo.py <comando>`.

Con el supervisor, el orquestador escribe tareas y da veredictos (ver la sección siguiente). Además:

| Para | Comando |
|---|---|
| Diagnóstico | `revisar` |
| Consumo por día, ejecutor y tarea | `uso [--dias 7]` |
| Horario (solo en el principal) | `pausa`, `reanudar`, `extension`, `fin-extension`. `reanudar` y la tecla `p` quitan cualquier pausa (la del horario, la de `pausa`, la de `p` o la de intentos seguidos sin avance). Dentro del horario nocturno no dura: primero `extension`. `cola` y `pendientes` dicen arriba si hay una pausa y por qué |
| Datos de otro proyecto | `nuevo-proyecto <carpeta> --nombre "..." --repo <repo>` |
| Un turno suelto, a mano | `ejecutor --cli gemini --bloque T1 --prompt <archivo>` (con `--conv <id>` continúa la conversación) |
| Una batería suelta, a mano | `verificar T1`, con `--interfaz <pruebas>` si el proyecto las tiene |
| Borrar la conversación de una tarea aceptada | `ejecutor --cli gemini --limpiar T1` |

## Con el supervisor (desde 2026-12-10): escribir es lanzar

`flujo.cmd` abre la interfaz y el supervisor reparte, lanza, verifica y reintenta solo. El orquestador ya no lanza
ni espera turnos; solo escribe tareas y resuelve lo que llegue a «Para ti». Cada comando responde en una línea.

| Para | Comando |
|---|---|
| Crear y asignar una tarea (un solo paso) | dejar un `.md` en `<datos>\entrada\`: `# Título`, `- Ejecutor:`, `- Modelo:`, `- Esfuerzo:`, `- Archivos:` y el prompt en un bloque ```text. Sin `Ejecutor`, el primero libre. Sin `verificacion.pruebas` en el proyecto, una tarea de IA no se lanza (se bloquea con el motivo): sin pruebas no se acepta nada y el turno se gastaría |
| Agrupar tareas en una ronda | `- Ronda: R3` en cada tarea. El harness mantiene `Auditorias/ronda-<fecha>-R3.md`: una fila por tarea (estado, ejecutor, intentos, tokens, cambios y su auditoría) y cuántas faltan. `pendientes` muestra el avance; `flujo.cmd ronda R3` lo pone al día. El veredicto sigue yendo en la auditoría de cada tarea |
| Lo mismo desde la terminal | `flujo.cmd entrada <archivo.md>` o `flujo.cmd tarea "título" --desc "..." --ejecutor Gemini --archivos src/a.py` |
| Emergencia: pasar una tarea a otro ejecutor | `flujo.cmd asignar T003 Claude "motivo"`. Si corre, se detiene limpio y su avance (commit provisional en `tarea/T003`) pasa al otro; no gasta intento. `cualquiera` en lugar del nombre: el que convenga |
| Ejecutor sin cuota | automático: su avance pasa a otro (`respaldo` en config.json). Queda fuera hasta la hora que dijo la CLI («try again in 2h», «resets at 3pm», «retry-after»); si no la dijo, `espera_cuota_min`. Los ejecutores con el mismo `proveedor` (la misma cuenta) quedan fuera juntos. Si nadie más tiene cuota, la tarea no se bloquea: espera y sigue sola cuando vuelva, desde su rama con el avance (sin prompt de reanudación). `flujo.cmd cuota` muestra cada ejecutor (con cuota o hasta cuándo no, si lo dijo la CLI o es estimado, último corte, consumo de hoy contra su tope); `flujo.cmd reactivar <ejecutor>` lo regresa antes. Una **sesión vencida** se trata igual, pero sin hora de vuelta: inicia sesión en la CLI (el aviso dice el comando) y corre `reactivar`. Antes de lanzar, avisa si la tarea se ve cara para lo que le queda al ejecutor (imágenes de más, o un turno típico suyo que no cabe en su tope del día) |
| Qué necesita de mí (lo primero en cada sesión) | `flujo.cmd pendientes`: qué revisar (con su auditoría y el tamaño del diff), qué está bloqueado, si hay lecciones esperando y si la cola quedó vacía (hay que planear). Unas líneas: no hace falta leer el tablero ni los registros |
| Auditorías y diffs de lo que espera veredicto, juntos | `flujo.cmd entregas [T003...]`: completos, en `estado/entregas.md`, comparados con lo publicado (sin publicación activa, con la rama local). Si no caben en una salida, dice qué renglones leer de cada tarea. Un diff de más de `orquestador.max_diff` caracteres (200 000; 0 = sin tope) no se copia: va su lista de archivos y la orden para verlo |
| Seguir en una sesión nueva del orquestador | `flujo.cmd relevo --notas <archivo>`: escribe `RELEVO.md`. Ver «Relevo» en `flujo-autonomo.md` |
| Ver la cola | `flujo.cmd cola` (las abiertas; `--todas` incluye las cerradas): cada tarea en espera dice por qué no arranca (sus dependencias, archivos que pisa con una en curso, una tarea sin `- Archivos:`, su ejecutor ocupado o sin cuota) |
| Trabajar en paralelo | Cada tarea declara `- Archivos:` (archivos o carpetas). Las de archivos distintos corren a la vez, una por ejecutor. **Una tarea sin esa línea no corre junto a ninguna otra:** el harness lo avisa al encolarla y `pendientes` la muestra en «EN ESPERA POR ARCHIVOS» |
| Auditoría de una tarea | automática al quedar «por revisar», «bloqueada» o «aceptada»: `Auditorias/auditoria-<fecha>-<tarea>.md` en el repo del proyecto, con estado y motivo, rama y commit, cada intento (ejecutor, modelo, resultado, duración, tokens o «no reportado», verificación), `git diff --stat`, permisos negados, DECISIÓN/DUDA/PENDIENTE del ejecutor y los prompts enviados. **El orquestador no crea otra auditoría ni la reescribe a mano:** lee la existente y deja su veredicto con el comando de abajo. `flujo.cmd auditoria T003` la regenera y dice dónde está |
| Reintentar una bloqueada cuyo error fue del orquestador | `flujo.cmd reintentar T003 "motivo" [--prompt <archivo.md>] [--intentos N] [--desde-cero] [--depende T001 T002] [--ampliar-tope <tokens> --permiso "lo que dijo el usuario"]`: vuelve a la cola con intentos nuevos (por omisión, `max_intentos`). Con `--prompt`, el corregido reemplaza al anterior; con `--desde-cero`, se descarta lo que dejaron los intentos anteriores; con `--depende`, no sale hasta que estén esas tareas (se suman a las que ya esperaba). Queda en la auditoría. Si el harness estaba pausado por intentos sin avance, la pausa se levanta. Tope: `limites.reintentos_orquestador` (2 por tarea); pasado, decide el usuario con la tecla `r`. El tope de tokens por tarea sigue valiendo |
| Solo volver a probar | `flujo.cmd reintentar T003 "motivo" --solo-verificar`: corre las pruebas sobre lo que ya hay en su rama, sin llamar a la IA ni gastar su tope |
| Corregir los pasos de una tarea de comando | `flujo.cmd reintentar T003 "motivo" --prompt <archivo.md>` con los pasos nuevos en su bloque ```bash. Los muestra al terminar |
| Detener una tarea en curso | `flujo.cmd detener T003 ["motivo"]`: guarda su avance y la deja retenida en la cola; `flujo.cmd soltar T003` la deja seguir. Si solo quieres cambiarle algo y que siga, es `nota --ya` |
| Cambiar el encargo de una tarea en curso | `flujo.cmd nota T003 "texto" --ya`: guarda la nota, detiene al ejecutor, conserva su avance y la relanza con la nota al principio del prompt, mandando sobre el encargo. Vuelve cuando el intento nuevo ya arrancó y no cuenta como fallido. Sin texto, hace llegar las notas ya guardadas. Si está verificando o publicándose, no la corta: lo dice y deja la nota guardada. Si el ejecutor no para en 90 s, no lanza otro encima: queda retenida |
| Cambiar el encargo de una que no ha salido | `flujo.cmd reintentar T003 "motivo" --prompt <archivo.md>` con una pendiente o retenida: lo reemplaza sin moverla de su sitio en la cola |
| Contestar la DUDA de un ejecutor | Si las pruebas fallan (o no cambió nada) y dejó una DUDA, la tarea se para sin gastar otro intento. `flujo.cmd reintentar T003 "respuesta"`: no cuenta para `reintentos_orquestador`. Para reintentar siempre sin preguntar, `supervisor.duda_detiene: false` |
| Agregar una nota a una tarea | `flujo.cmd nota T003 "texto"`: va en su próximo intento, solo en esa tarea (con `--ya`, ahora mismo). Se acumulan; `--reemplaza` anula las anteriores |
| Un texto de varios renglones | `--archivo <ruta>` (o `--archivo -` para la entrada estándar) en `veredicto`, `nota`, `reintentar`, `asignar`, `retener` y `leccion-recomendar`. `flujo.cmd` solo recibe el primer renglón de un texto escrito en la orden: si se pierde algo, no hace nada y lo dice |
| Corregir con otro ejecutor | `flujo.cmd veredicto T003 corrige "motivo" --ejecutor <nombre>`, en una sola orden. La corrección llega completa a cada intento, también si la tarea cambia de manos, hasta que vuelva a pasar las pruebas |
| Corregir los archivos declarados | `flujo.cmd archivos T003 src/a.py docs/`: en una tarea que no esté corriendo |
| Ampliar los archivos al pedir una corrección | `flujo.cmd veredicto T003 corrige "motivo" --archivos src/a.py docs/`: la lista completa. También vale `archivos` con la tarea por revisar |
| Poner al día tu rama local | `flujo.cmd al-dia`: la avanza hasta lo publicado (`--ff-only`), sin tocar lo que tengas a medias |
| Cada cuántas entregas se llama al orquestador | `flujo.cmd tanda 3 [--espera 45] [--al-vaciarse si\|no] [--urgentes si\|no]`, o `c` en la interfaz. Sin nada, muestra cómo va. Por omisión, 1: una llamada por entrega. Ver «Entregas en tandas» en `flujo-autonomo.md` |
| Cuántas aceptadas se publican juntas | `flujo.cmd grupo 4 ["motivo"] [--aparte tests/runner.gd motor/]`, o `c` en la interfaz. Lo asigna el orquestador. Sin nada, muestra el número y la fila. Por omisión, 1. Ver «Publicar en grupos» en flujo-autonomo.md |
| Veredicto del orquestador | `flujo.cmd veredicto T003 [T004...] acepta "motivo"` (o `corrige`: vuelve a la cola con el motivo como traspaso y al menos dos intentos; o `descarta`). Se escribe en la última sección de la auditoría existente; nunca en un archivo nuevo. Desde la interfaz o la terminal: un `corrige` o un `reintentar` despierta al supervisor de la interfaz si se había detenido con la cola vacía; si no hay interfaz ni `correr`, el comando lo avisa |

El usuario hace lo mismo en la interfaz: `a` agrega, `e` reasigna (en la pestaña del ejecutor o sobre la tarea en
Cola), `d` detiene, `p` pausa, `q` sale (las tareas en curso vuelven a la cola).

La interfaz tiene cuatro pestañas fijas (1 Tablero, 2 Ejecutores, 3 Cola, 4 Auditorías), sin importar cuántos
ejecutores tenga el proyecto. En Ejecutores hay una lista con todos; se cambia de uno a otro con `[` y `]`, con la rueda
del ratón o con un clic. En ventanas angostas, la lista se vuelve un selector de una línea (◀ ▶).

### `mec`: las órdenes propias del proyecto

El motor viene con el harness; cada proyecto define las suyas en `ajustes/mec.txt` (tecla `m`, o a mano) y las llama por su nombre.
Los pasos corren en el orden en que están escritos y el primero que falla detiene los demás.

```text
godot = C:/Godot/godot_console.exe
- falla si aparece: SCRIPT ERROR | Parse Error

mec importar:
{godot} --headless --path port --import

mec captura escena formato=16:9:
- para: captura una escena
- formato: 4:3, 16:9, 16:10
- turno: pantalla
- protege: port/captura.gd
mec importar
{godot} --path port --script res://captura.gd -- {escena} {formato}
```

| Quién | Cómo |
|---|---|
| Tú o el orquestador | `flujo.cmd mec captura aiz 4:3`. Sin nombre, la lista; `--ver` muestra los pasos sin correrlos |
| El mecánico (cola) | `- Mec: captura aiz 4:3` en la tarea, `mec captura aiz` como un paso, o en `- Contexto:` |
| Un ejecutor de IA | `mec captura aiz 4:3`, si tiene permiso: `"mec": "todas"` o `"mec": "captura, importar"` en su archivo, o la tecla `c`. Sin eso, ninguno. Recibe la lista en su encargo |

**En el archivo:**
- **Variables** (`nombre = valor`, con espacios alrededor del `=`): arriba, antes del primer mec. El harness pone `{carpeta}`,
  `{proyecto}` y `{datos}`. Para escribir unas llaves tal cual, `{{x}}`.
- **Datos** que se piden al llamar: después del nombre. `dato=valor` les da un valor por omisión.
- **`?`** delante de un paso: puede fallar sin parar lo demás. El resultado dice «OK, con 1 fallo permitido: paso 3».
- **Un mec dentro de otro** es un paso más. Las recetas de `config.json` también se llaman así.

| Opción | Qué hace |
|---|---|
| `- para:` | Para qué sirve (lo lee la IA) |
| `- <dato>: a, b` | Los únicos valores que admite ese dato |
| `- turno: pantalla` | De uno en uno (abre ventana o usa el teclado) |
| `- turno: pesado` | Comparte turno con las pruebas de verificación (su `candado`) y espera a que haya memoria |
| `- protege: port/captura.gd` | Si la tarea cambió ese archivo, lo avisa al correr y en la auditoría. No impide el cambio |
| `- salida: completa` | Muestra todo. Sin esto: OK o FALLÓ, cada paso con su tiempo y, si falla, los últimos 30 renglones |
| `- falla si aparece: X \| Y` | El paso falla si su salida trae ese texto, aunque termine con código 0. `nada` la quita |
| `- límite: 3` | Minutos por paso. Sin esto, `max_min_comando` y sus patrones (en la cola, `mecanico.max_min_paso`) |
| `- consola: bash` | `cmd` (la de siempre), `bash` (Git Bash) o `powershell` |
| `- carpeta: proyecto/port` | `tarea` (la copia de quien llama), `proyecto` (la tuya) o una ruta |
| `- entorno: APPDATA={datos}/godot` | Una variable de entorno por renglón |

Las cinco últimas rigen **desde donde están hacia abajo**: antes del primer paso, para todos. Arriba del archivo, para todos los mec.

- **La salida completa** siempre queda en `logs/mec/`. `mec registro <número> [--buscar TEXTO] [--desde N --renglones M]` la lee.
- **Seguridad:** quien llama solo da datos, y uno con `&`, `|`, `$`, `%`, comillas, `..` o que empiece con `-` se rechaza. Los pasos
  pasan por `mecanico.prohibidos`. Un mec que recibe el nombre de un guion corre lo que haya en él: limita sus valores.
- **El guardián de comandos colgados** cuenta la suma de los pasos y la espera del turno.
- **Un mec con errores** no se corre; los demás sí. `flujo.cmd revisar` dice el renglón.

### El mecánico: comandos sin IA (sin tokens)

El harness suma solo un ejecutor «Mecánico» (`mecanico.activo: false` lo quita). Corre comandos de la cola en su
worktree, sin IA, y deja un **extracto** con la causa raíz primero (primer error, errores reconocidos por
herramienta y el resumen final). La salida completa queda en `logs/`.

| Para | Cómo |
|---|---|
| Que corra comandos | Una tarea con `- Tipo: comando` y los pasos en un bloque ```bash (uno por renglón). Si cambia archivos, se verifica y queda «por revisar»; si no, queda hecha, o «fallida» con el error como resultado Los corre `cmd.exe`, aunque el bloque se llame `bash`: las comillas simples no agrupan |
| Que una tarea de IA reciba el resultado | `- Depende de: T012`: espera a que termine y recibe el extracto en su prompt (no repite el comando). Si la otra cambió archivos (de IA o de comando), parte de su rama y trae también lo publicado después; con varias, trae el trabajo de todas. Cada reintento se pone al día igual. Si chocan con una sin publicar, espera a que se publique Si el comando falla, espera a que se resuelva; con `- Aunque falle: sí`, sale igual y recibe el error |
| Comparar capturas sin abrirlas todas | `flujo.cmd tira <salida.png> <imágenes...> --recorte X,Y,ANCHO,ALTO [--alto 360] [--etiquetas "antes,después"]`: una imagen chica con la misma zona de cada captura, lado a lado y con su nombre. El prompt apunta a la tira y el ejecutor abre una imagen en vez de varias (necesita Pillow) |
| Que la IA empiece con datos | `- Contexto: git log -5 --oneline; pytest --co -q` (o nombres de recetas): el mecánico lo corre antes y el resultado llega en el prompt |
| Secuencias con nombre | `recetas` en `config.json`: `{"limpiar": ["cmake --build build --target clean"]}`; `flujo.cmd receta limpiar` o `- Receta: limpiar` |
| No repetir lo que ya corrió | Caché **por receta** (desactivada por omisión): `{"pasos": [...], "cache": {"incluye": [".godot/", "env:GODOT_BIN"]}}`. La clave es pasos + árbol de la rama base + lo declarado en `incluye` |
| Formato y lint sin reintentar con IA | `verificacion.arreglos`: `["ruff format ."]`. Corre antes de compilar y probar; lo que cambie entra en el commit |
| Seguridad | Los comandos salen solo de `entrada/`, de `flujo.cmd` o de `config.json`, nunca de un ejecutor de IA, y corren en el worktree del mecánico. **No es un aislamiento:** corren con tus permisos. `mecanico.prohibidos` trae por omisión una red mínima (`git push`, `git reset --hard`, `git clean`, borrados recursivos, instalaciones, descargas, apagar). Para cerrarlo de verdad, `mecanico.permitidos`: solo pasa lo que coincida y todo lo demás se niega; `flujo.cmd revisar` avisa si el proyecto usa el mecánico sin esa lista |

El tablero muestra cuántas corridas hizo el mecánico hoy y cuánto tiempo, con 0 tokens.

### Mini harness: satélites que colaboran por GitHub

Otra máquina, con su propio agente de IA, trabaja en el proyecto con este mismo harness en rol «satélite». Tiene el
mismo ahorro, los mismos topes, la misma verificación y los mismos registros. **Solo funciona con GitHub (o
cualquier remoto de git) de por medio.** El diseño completo está en `docs/PLAN-mini-harness.md`.

| Para | Cómo |
|---|---|
| Registrar un satélite (en el principal) | `flujo.cmd satelite registrar Ana --alias ana "Claude de Ana"` |
| Unirse como satélite (en la otra máquina, con su copia del harness) | `flujo.cmd satelite unirse <url del repo> --nombre Ana`: clona el proyecto si hace falta y deja la copia con rol satélite. Luego se define la verificación del proyecto en su `config.json` |
| Asignarle una tarea | El mismo campo de siempre: `- Ejecutor: Ana` (nombre o alias). El modelo lo pone el satélite |
| Trabajo propio del satélite | En su máquina, `flujo.cmd tarea ...` (o su interfaz). Sus tareas se numeran `S-ana-001`. Se anuncian al empezar, así el principal no asigna nada que las pise. Al terminar llegan al principal como «por revisar» |

**Qué hace cada uno solo:**
- **El principal** envía la tarea por su rama de coordinación (`flujo/coord/principal`) y detecta el resultado. Baja
  la rama `tarea/<id>@ana`, **la verifica de nuevo** con su propia batería y la deja «por revisar». Después siguen el
  veredicto y la publicación de siempre. Al integrar o descartar, borra la rama remota, la local y el archivo de la
  tarea. Si el satélite no responde en el doble del tiempo máximo, la tarea pasa a «Para ti». **Si al satélite se le
  acaba la cuota**, la tarea espera allá y sigue sola cuando vuelva (como en cualquier máquina). El satélite lo avisa con
  la hora de vuelta y el principal corre el plazo hasta entonces, en vez de darla por perdida: se ve en `pendientes`
  («ESPERAN CUOTA»).
- **El satélite** toma lo suyo, lo corre con su pipeline partiendo de lo último publicado (`origin/main`) y sube su
  rama con los registros (prompt y auditoría con el sufijo `@ana`) y el resultado a su rama `flujo/coord/ana`.

**Detección:** cada `coordinacion.intervalo_s` (120 por omisión), un `git ls-remote` sin bajar nada. Solo si cambió
algo, hace `git fetch`. No gasta tokens.

**Varias personas a la vez:** cada máquina escribe solo en su propia rama de coordinación, así que nadie se pisa al
subir.

**Confianza:**
- Lo que llega de un satélite es un dato: se verifica de nuevo y lo decide el orquestador.
- El satélite solo toma tareas si en el repositorio hay un principal registrado.
- Con `coordinacion.principal_autor` (un correo), solo acepta tareas firmadas por ese autor.

**Actualización del harness:** si el código del harness es un clon de su repositorio de GitHub, cada máquina se pone
al día sola en cada revisión: avanza solo si no hay cambios locales, nunca los pisa. La actualización en caliente lo
valida y lo aplica sin detener a nadie. Si un satélite usa otra versión principal del harness, el principal lo avisa.
`harness.auto: false` lo desactiva.

### Publicar en GitHub (opcional, por proyecto)

**Viene desactivado.** Se configura en la interfaz con la tecla `g`, o con `publicar` en `config.json`:
`{"activo": true, "remoto": "origin", "rama": "main", "incluir_registros": true, "verificar_integracion": true,
"union": ["*.md", "*.txt"]}`. Con la tecla `g` se puede escribir
la dirección del repositorio si el proyecto todavía no la tiene.

**Cuándo sube algo:** solo si está activo, el proyecto tiene ese remoto en git y la tarea pasó todo: pruebas,
auditoría y el veredicto `acepta` del orquestador (o tuyo con `v`).

**Repositorio recién creado:** la primera subida la haces tú una vez (`git push -u origin main`). Con Git LFS, no pruebes
el acceso con `git push --dry-run`, que sube los archivos de verdad: usa `git ls-remote origin`.

**Tu rama local** queda detrás de lo publicado y `pendientes` lo dice. `flujo.cmd al-dia` la avanza; con
`"avanzar_local": true` en `publicar`, se hace solo después de cada publicación (cambia archivos en tu carpeta).
  `"tras_avanzar": "<comando>"` corre en tu carpeta cada vez que avanza, para dejarla lista (importar, instalar
  dependencias); su salida queda en `logs/tras-avanzar.log`.

**Registros comunes:** un archivo que cubre `union` (un `DECISIONES.md`) no impide que dos tareas corran a la vez, porque
la publicación une lo que cada una agregó. Si las dos cambian el mismo renglón, la segunda queda «sin publicar».

**Qué hace, en un worktree propio** (tu carpeta de trabajo no se toca):
1. trae lo último del remoto;
2. une la rama de la tarea (`merge --no-ff`). **Conflictos triviales:** en los archivos de `union` (`*.md` y `*.txt`
   por omisión), si en cada choque los dos lados solo agregaron renglones en el mismo punto (dos secciones nuevas al
   final de `DECISIONES.md`), se quedan ambos. Cualquier otro conflicto no se toca;
3. **si el remoto traía algo que la tarea no tenía** (otra tarea integrada mientras tanto), corre otra vez las pruebas
   del proyecto sobre la unión. Cada tarea pasó sola, pero la combinación no se había probado. Si fallan, no sube: queda
   «sin publicar» con el motivo (`verificar_integracion: false` lo apaga). Esto cuesta tiempo, no tokens;
4. agrega en otro commit su prompt y su auditoría (y el resumen de su ronda, si tiene);
5. sube. Si el remoto avanzó mientras tanto, lo intenta una vez más.

**Qué nunca hace:**
- **Forzar.** Un conflicto o un rechazo (credenciales, rama protegida) deja la tarea aceptada pero «sin publicar», con
  el motivo, en `flujo.cmd pendientes` y en la auditoría. `flujo.cmd publicar <tarea>` lo reintenta.
- **Manejar credenciales.** Usa las que ya tengas configuradas en git; no las pide ni las guarda.

Con la publicación activa, las tareas nuevas parten de lo último publicado (`origin/main`).

### Ramas viejas

Cada tarea deja su rama `tarea/<id>`. `flujo.cmd ramas` dice cuáles ya se pueden borrar y `flujo.cmd ramas --limpiar` las borra:
solo las de tareas aceptadas cuya rama está entera en lo publicado (o en la rama base, sin publicación). Con `--descartadas`, también
las de tareas descartadas, cuyo trabajo sí se pierde. Nunca una de una tarea abierta ni una con cambios sin guardar en su worktree.
Con `"limpiar_ramas": true` en `publicar`, la rama se borra sola al publicarse.

### Instrucciones y lecciones

- **Base, igual para todos los proyectos:** `config/instrucciones/base.md`. Trae las reglas del harness, el formato de
  la entrega (DECISIÓN, DUDA, PENDIENTE, LECCIÓN). Viene en el ZIP: lo propio no va aquí, porque actualizar lo pisa.
- **Del proyecto:** `<datos>/instrucciones.md`, opcional, por ejemplo con el estilo del código o los comandos propios.
- **Orden en cada prompt:** la base, las lecciones aprobadas y las del proyecto van antes de cada tarea. Se leen en cada lanzamiento, así que un
  cambio rige desde la próxima tarea.
- **Lecciones:** si un ejecutor deja `LECCIÓN: ...` en su entrega, el harness la anota en `<datos>/LECCIONES.md`. Las
  decide el usuario:
  - en la interfaz, la tecla `l` o un clic en «Para ti» las muestra como preguntas con opciones;
  - `flujo.cmd lecciones` las lista, con la recomendación del orquestador;
  - `flujo.cmd leccion-aprobar <n> [--texto "otra redacción"]` la aprueba: va en cada prompt desde la próxima tarea;
  - `flujo.cmd leccion-descartar <n>` la descarta, o retira una que ya estaba aprobada;
  - `flujo.cmd leccion-recomendar <n> aprobar|descartar "motivo"` es la opinión del orquestador; no decide.

  Todo queda en `LECCIONES.md`, que es del proyecto: actualizar el harness no lo toca. Hasta la 3.5.0 las aprobadas se
  guardaban en `base.md` y el ZIP las borraba; desde la 3.6.0 se leen de `LECCIONES.md`, así que vuelven solas.

  Los ejecutores no escriben en la base ni en el harness.

### Ejecutores y CLIs nuevas (sin tocar código)

| Para | Comando |
|---|---|
| Sumar un ejecutor de una CLI conocida | `flujo.cmd ejecutor-agregar "Gemini 2" --cli gemini [--modelo ...] [--esfuerzo ...]`, o `n` en la interfaz. Rige en segundos (actualización en caliente) y nadie se detiene |
| Quitar uno libre | `flujo.cmd ejecutor-quitar "Gemini 2"` |
| Declarar una CLI nueva (p. ej. ChatGPT por la CLI de Codex) | `flujo.cmd cli-agregar codex --comando "{exe} exec {prompt}" --nombre ChatGPT --banner CHATGPT`. Usa el adaptador genérico: la salida de la CLI se ve como texto, los cambios se miden con git al terminar, el resultado sale del código de salida y el consumo queda «no reportado» |

Para que una CLI nueva muestre sus herramientas y su consumo, se le escribe un adaptador propio en
`harness/ejecutores/adaptadores.py`
(como `AdaptadorGemini` o `AdaptadorClaude`: cómo se lanza, cómo se leen sus eventos y cómo se llaman sus
herramientas) y se registra en `ADAPTADORES`. Mientras tanto, el genérico la deja funcionando.

Los cambios de cada turno se miden con git al terminar (foto del árbol al empezar contra foto al terminar), así que
cuentan también los que el ejecutor hizo con comandos de shell, y funciona con cualquier CLI.

### MECAI: ejecutores por API, sin CLI (desde la 4.0.0)

Un ejecutor puede trabajar directo con la API de un proveedor, con tu clave, o con un servidor local. El harness lleva la
conversación y las herramientas; lo demás (worktree, verificación, topes, auditoría, reasignación) es igual que con una
CLI. No hay que instalar nada.

| Proveedor | Nombre | Clave |
|---|---|---|
| Anthropic, Gemini, OpenAI | `anthropic`, `gemini`, `openai` | Sí |
| NVIDIA, OpenRouter, DeepSeek, Groq, Mistral | `nvidia`, `openrouter`, `deepseek`, `groq`, `mistral` | Sí |
| LM Studio, Ollama | `lmstudio` (puerto 1234), `ollama` (puerto 11434) | No, salvo que la hayas activado |
| Otro compatible con OpenAI | el nombre que quieras, con `--url` | Según el servidor |

**Alta en la interfaz:** tecla `k`. Pega la clave (no se ve), elige el proveedor y después el modelo de su lista.

**Alta en la terminal:**

```powershell
flujo.cmd clave poner gemini            # te la pide sin mostrarla; la comprueba y la guarda
flujo.cmd clave probar gemini           # lista sus modelos (no gasta tokens)
flujo.cmd api-agregar gemini --modelo <modelo> --nombre "Gemini API" --tope-dia 600000
```

Con LM Studio: carga un modelo que sepa usar herramientas y con bastante contexto, enciende su servidor local y corre
`flujo.cmd api-agregar lmstudio --modelo <modelo>`.

**Dónde está la clave:** en `~/.flujo/claves.json`, cifrada con tu cuenta de Windows. No va en `config.json`, en el
proyecto, en el ZIP ni en los registros.
- Solo la escribes tú: el comando no la acepta por argumento ni por tubería.
- Solo se manda al servidor con el que la guardaste, y siempre por https (salvo a esta misma PC). Si alguien cambia la
  `url` en `config.json`, no se manda.
- También sirve la variable de entorno del proveedor (`ANTHROPIC_API_KEY`, `GEMINI_API_KEY`...), con su servidor oficial.
- El cifrado protege el archivo si se copia. No protege de un programa que corra con tu sesión.
- En otra PC se guarda de nuevo. `flujo.cmd clave lista` y `clave quitar <nombre>` las administran.

**Qué puede hacer el modelo:** leer, listar, buscar, escribir y editar dentro de su worktree (nunca `.git` ni `.env`), y
los comandos de `permitidos` que no estén en `prohibidos`, uno por llamada, sin tuberías ni redirecciones. Esos patrones
son los de OpenCode; al dar de alta se copian de ahí si el proyecto los tiene, menos las órdenes de PowerShell
(`Get-Content`...): estos comandos corren en cmd, y `revisar` avisa si hay alguna. No es un aislamiento: un comando permitido
corre con tus permisos.

**Costo:** a diferencia de una suscripción, se cobra por uso. El alta pregunta su tope diario y lo escribe en
`limites.tokens_por_dia_ejecutor` con el nombre exacto del ejecutor; `revisar` avisa si falta, y marca como problema un tope
con un nombre que no es de nadie (no se aplicaría). En estos ejecutores ese tope corta también a mitad de una tarea: el avance pasa a otro (o espera a mañana)
sin gastar intento. El corte llega después de la respuesta que lo pasa. `limites.tokens_por_tarea` también corta a mitad del turno, porque la API informa el consumo en cada respuesta.
Los tokens leídos de la caché se informan aparte y no cuentan para los topes, aunque también se cobran (más baratos).

**Contexto:** cada petición reenvía toda la conversación, casi siempre desde la caché. Una petición que no la encuentra la
paga entera; la auditoría cuenta cuántas fueron y cuánto reenviaron. Por omisión, al pasar de 80 000 tokens (`"max_contexto"`
en su entrada; `0` = no recortar nada) los resultados viejos de `leer`, `buscar`, `listar` y `comando` se cambian por un
renglón, y el modelo los vuelve a pedir si los necesita. Se conservan el encargo, sus cambios y las últimas respuestas.
También ayuda a que un modelo local con poco contexto llegue al final. Cada recorte invalida la caché una vez: no lo pongas
muy bajo.

**Imágenes:** se activan solas al dar de alta Anthropic, Gemini u OpenAI, o un modelo con «vl» o «vision» en su nombre. En
los demás, `"imagenes": true` en su entrada.

En `config.json` queda así (opcionales: `url`, `protocolo`, `esfuerzo`, `max_salida`, `max_vueltas`, `max_contexto`, `max_peticiones_dia`, `imagenes`,
`reglas_sistema` y `clave`, para usar otra guardada con ese nombre):

```json
"ejecutores": { "api-gemini": { "api": "gemini", "modelo": "...", "permitidos": ["git diff*"], "prohibidos": ["git push*"] } }
```

**Planes gratuitos:** muchos limitan las peticiones por día, no los tokens (cada respuesta del modelo es una petición).
`"max_peticiones_dia": 20` en su entrada las cuenta y no pasa de ahí; si las que quedan no alcanzan para un turno típico de ese
ejecutor, no se le da otra tarea hasta mañana. `flujo.cmd cuota` muestra cuántas lleva. Cada ejecutor lleva su propia cuenta:
no ve lo que gastes por fuera con la misma clave.

**Límite por minuto:** muchos planes limitan los tokens de entrada por minuto. Con `"max_tokens_minuto"` en su entrada (o el que el
harness aprende del primer aviso del proveedor y guarda para los turnos siguientes), espera los segundos justos antes de pedir, en
vez de chocar con el límite. Así no se pierden peticiones en reintentos ni se deja caducar la caché en esperas largas.

**Caché de una hora (Anthropic):** `"cache_1h": true` en su entrada. Por omisión la caché dura 5 minutos, y un comando más largo (una
batería de pruebas) la hace caducar: la petición siguiente reenvía toda la conversación. Escribirla cuesta el doble; conviene solo si
esos comandos son frecuentes.

**Si algo falla:** un límite diario no se reintenta: el ejecutor queda fuera hasta que su proveedor empiece otro día (Gemini,
a la medianoche del Pacífico; los demás, lo que digan o la medianoche UTC). Si el error nombra un modelo (los límites gratuitos de Gemini van por modelo), solo quedan fuera los ejecutores de ese modelo, aunque compartan la clave. Un fallo pasajero se reintenta hasta 4 veces. Sin saldo o con el límite agotado, el ejecutor queda sin
cuota y su tarea pasa a otro. Con la clave rechazada, queda fuera hasta que guardes una válida y corras
`flujo.cmd reactivar <ejecutor>`.

### Límites de cuota (config.json → `limites`)

Los aplica el código, no el prompt. Los agentes no los pueden cambiar: `config.json` está fuera de sus worktrees.

| Límite | Clave | Qué pasa al llegar |
|---|---|---|
| Tokens por tarea (suma de sus intentos) | `tokens_por_tarea` (500000 por omisión; 0 = sin tope) | Pasado el tope, `reintentar` y `asignar` se niegan: se descarta, o el usuario permite ampliar el de esa tarea (`--ampliar-tope`, o tecla `r`). No se lanza otro intento y la tarea pasa a «Para ti». A mitad del turno, se corta si la CLI informa consumo por partes |
| Tokens por día, todos juntos | `tokens_por_dia` (sin tope por omisión) | No se lanza nada nuevo hasta mañana; lo que corre termina |
| Tokens por día de un ejecutor | `tokens_por_dia_ejecutor`: `{"Gemini": 1500000}` | Ese ejecutor queda fuera hasta mañana y sus tareas pasan a otro. Con una API (MECAI) corta también a mitad de la tarea; con una CLI, lo que corre termina |
| Intentos seguidos sin avance verificado | `intentos_sin_avance` (4) | Pausa y aviso en «Para ti»; `p` reanuda. Si la causa fue un error del orquestador, `flujo.cmd reintentar` la levanta |
| Dos intentos seguidos que terminan igual | (siempre) | Detenidos por lo mismo (el límite de imágenes, el tiempo máximo…): no se lanza un tercero igual y la tarea pasa al orquestador, para que cambie el encargo. Las pruebas en rojo no cuentan: cada intento recibe qué falló |
| Reintentos del orquestador | `reintentos_orquestador` (2 por tarea) | `flujo.cmd reintentar` se niega y la decisión pasa al usuario (tecla `r`) |
| Muestra de imágenes por turno | `imagenes_por_turno` (5; 0 = sin límite) | Se corta el turno; en Claude, un hook niega la lectura de más antes de que ocurra |
| Aviso antes del tope de una tarea | `aviso_tope_pct` (70; 0 = sin aviso) | Queda en los eventos y en `pendientes`. Si el orquestador recibe tandas con `urgentes`, se le avisa al momento |
| Comandos colgados en un turno | `max_cuelgues` (2; 0 = nunca) | El turno termina y la tarea pasa a otro ejecutor con el avance y lo que se colgó. Gasta el intento. Sin otro que no se haya colgado ya con ella, cuenta como un fallo |
| Comandos con otro límite | `max_min_comando_patron`: `{"*correr_pruebas*": 10, "*godot*": 2}` | Minutos para los comandos que coinciden (`*` es cualquier texto, sin distinguir mayúsculas); rige el primero de la lista y, si ninguno coincide, `max_min_comando`. También va en el archivo de un ejecutor |
| Código que abre otros programas | `alertas`: expresiones regulares (por omisión, `OS.execute`, `subprocess.run`, `Start-Process`…; `[]` = ninguna) | Si el ejecutor escribe o lanza algo así, queda en la auditoría, en los eventos y en el aviso al orquestador. Es como se rodea una negativa de permisos. Solo avisa |
| Memoria de la PC | `supervisor.min_memoria_mb` (1024; 0 = no se mira) | Con menos memoria virtual libre no se lanza otro ejecutor ni otra verificación, y se avisa. Un fallo por falta de memoria se repite cuando haya, sin gastar intento (dos veces; después cuenta como fallo) |
| Memoria para las pruebas | `verificacion.min_memoria_mb` (0 = el mínimo de arriba) | Las pruebas no empiezan hasta que haya esa memoria libre. Si aun así se quedan sin memoria tres veces seguidas, la tarea pasa al orquestador sin gastar otro turno de IA |
| Ejecutores a la vez con la misma cuenta | `a_la_vez` (`{"gemini": 1}`, por `proveedor`; sin nada, sin límite) | El siguiente espera a que termine el otro, y un relevo busca primero uno de otra cuenta. Verificar no cuenta. También en `c` |
| Comando colgado del ejecutor | `max_min_comando` (10; 0 = sin límite) | Un comando de shell del ejecutor que pasa ese tiempo (un Godot que nunca cierra) se corta solo, sin cortar a la CLI: recibe el error y sigue su turno. Queda en la auditoría y en los eventos. Si no se puede cortar solo el comando, se detiene el turno. Incluye los que OpenCode pasa a segundo plano cuando vencen su propio plazo (los da por «completados», pero siguen corriendo); los que aún sigan al terminar el turno también se cortan. No aplica al mecánico ni a lo que Claude lanza a propósito en segundo plano |
| Tiempo y reintentos | `supervisor.max_min_tarea`, `supervisor.max_intentos` | Se detiene limpio / pasa a «Para ti» |

### Ajustes desde la interfaz (tecla `c`)

`c` abre los ajustes del proyecto: cuándo se llama al orquestador, el modelo, el esfuerzo y el tope diario de cada ejecutor,
los topes de tokens e intentos, los tiempos límite y el horario nocturno. Enter o un clic cambia el elegido.

- Se guarda al momento en el archivo donde ya está cada cosa (`config.json` o `ajustes/`) y rige al cerrar la pantalla, sin
  detener a nadie. Editar los archivos a mano sigue funcionando igual.
- Vacío quita el ajuste: vuelve a regir el de por omisión, que se ve en gris. Un valor que no sirve no se guarda.
- Para el modelo, pide la lista a su CLI o a su API (no gasta tokens). También se puede escribir.
- Con la configuración repartida, cada ejecutor tiene además sus propios tiempos límite. Con un solo `config.json`, el
  contexto de una API lo comparten los ejecutores que usan la misma entrada, y la pantalla lo avisa.
- No están ahí los permisos de cada ejecutor (se editan en su archivo), la verificación, las claves (`k`) ni la publicación (`g`).

### Tiempos límite (config.json)

Todos se cambian en `config.json`. Con la interfaz o `flujo.cmd correr` abiertos no hay que cerrar nada, y el valor
nuevo rige también para el turno, el comando o la verificación que ya corre (en la espera de cuota, desde la próxima).
`flujo.cmd revisar` muestra los que rigen y marca los que no sirven (un texto, un negativo); en ese caso rige el de por
omisión.

| Clave | Por omisión | Qué limita |
|---|---|---|
| `supervisor.max_min_tarea` | 60 min (0 = sin límite) | Un intento completo de un ejecutor, también del mecánico |
| `supervisor.espera_cuota_min` | 60 min | Cuánto queda fuera un ejecutor sin cuota, si la CLI no dijo hasta cuándo |
| `limites.max_min_comando` | 10 min (0 = sin límite) | Un comando de shell del ejecutor |
| `limites.max_min_respuesta_api` | 10 min (0 = sin límite) | El silencio de una API antes de repetir la petición (una sola vez) o darla por caída. Súbelo con un modelo local lento |
| `mecanico.max_min_paso` | 0 (sin límite propio) | Un paso del mecánico; al pasar, la tarea falla con ese motivo |
| `verificacion.max_min_paso` | 0 (sin límite) | Un paso de la verificación (compilar, pruebas o interfaz). Al pasar, se corta con todo lo que lanzó. Si ninguna prueba había fallado, se repite una vez sin gastar intento; a la segunda, lo decide el orquestador. No incluye la espera del turno ni `arreglos` |
| `verificacion.max_min_espera` | 30 min (0 = sin límite) | Cuánto se espera el turno (el `candado` y los procesos de `ocupado`) antes de verificar. Se atienden por orden de llegada, y el tiempo empieza de nuevo cada vez que la fila avanza. Al pasar, la tarea queda bloqueada, con el número, la hora y el comando de los procesos que ocupan el turno. No cuenta como fallo, y `flujo.cmd reintentar` la verifica sin otro turno de IA. Al publicar, la publicación falla con ese motivo |
| `verificacion.sin_tocar_s` | 210 s | PC sin uso antes de una prueba de `--sin-tocar` (rige desde la próxima batería) |
| `publicar.max_s_git` | 180 s | Una orden de git al publicar (súbelo con un repositorio grande o una red lenta) |
| `coordinacion.max_s_git` | 120 s | Una orden de git con los satélites |
| `coordinacion.intervalo_s` | 120 s | Cada cuánto se revisa GitHub |
| `coordinacion.max_min_respuesta` | el doble de `max_min_tarea` (0 = sin límite) | La respuesta de un satélite |

```json
"supervisor": { "max_min_tarea": 90 },
"limites": { "max_min_comando": 20 },
"verificacion": { "max_min_paso": 30 }
```

Se agregan dentro de la sección que ya exista, sin repetirla. Los tiempos internos (latidos, autoprueba) siguen fijos.

Dónde no se puede imponer en código:
- **Tokens a mitad de turno con Gemini (agy):** agy informa el consumo solo al terminar, así que el tope por tarea corta
  entre intentos, no dentro de uno. Con Claude y OpenCode, sí corta a mitad del turno.
- **Imágenes en CLIs sin hooks (agy, OpenCode):** el corte llega después de leer la imagen que sobra, no antes.
- **Archivos en general (no imágenes):** contar y revisar una muestra va como instrucción en el prompt. Cortar por
  lecturas de código frenaría trabajo legítimo.
- **Un ejecutor con `sin_hooks`:** se apaga también el hook de imágenes de Claude; queda el corte de `ejecutor.py`.
- **CLIs que no informan consumo:** el intento queda como «no reportado» y cuenta 0 para los topes. La interfaz y las
  auditorías lo muestran, para que no pase desapercibido.

El traspaso a otro intento va completo: es poco texto, y lo que falte el ejecutor lo redescubre con un turno entero. Solo
tienen tope las pruebas que fallaron (20, con 300 caracteres cada una), cada renglón de la entrega (1500) y el diff en la
auditoría (60 renglones).

### Actualización en caliente

Con la interfaz o `flujo.cmd correr` abiertos, si cambia el código del harness (sus `.py`, menos `pruebas.py`) o el
`config.json` del proyecto, el harness se actualiza solo y los ejecutores siguen trabajando:

1. Espera a que los archivos dejen de cambiar, compila todo y corre una autoprueba en otro proceso
   (`app.py --autoprueba`: importa todo y monta la interfaz con una base temporal).
2. Si algo falla, lo avisa en los eventos y sigue con la versión que corre; lo vuelve a intentar cuando el código
   cambie otra vez.
3. Si pasa, se reinicia: `flujo.py` relanza la interfaz o `correr`, y el supervisor nuevo retoma a los ejecutores que
   seguían trabajando (los sigue por su latido en `estado/`), sin relanzarlos ni gastar intentos.

Lo que no se actualiza en caliente:
- **`flujo.py` y `flujo.cmd`:** son el lanzador que hace el reinicio. Sus cambios rigen la próxima vez que se abra el
  harness.
- **Un turno o una verificación ya en curso:** sigue con el código con el que empezó; el siguiente usa el nuevo.
- **Dependencias nuevas y esquemas de base más nuevos que el código:** la autoprueba lo detecta y el cambio no se
  aplica.

## Reglas que el orquestador no puede saltarse

- **Permisos:** nunca `--dangerously-skip-permissions` ni `bypassPermissions`; nunca aprobar permisos en nombre del
  usuario. Lo que un ejecutor no pueda hacer sin permiso va a «Para ti».
- **«Para ti»:** instalaciones, descargas, repos nuevos, inicios de sesión, permisos, decisiones de producto o de
  aspecto, subir a GitHub (salvo que el proyecto tenga activa la publicación automática, ver abajo), y el mismo fallo
  dos veces seguidas.
- **Horario:** desde `cierre_desde` no se lanza nada; a `todo_detenido` todo está detenido (el harness lo hace solo).
  Se reanuda solo cuando el usuario escribe que se retoma (`flujo.cmd reanudar`). Un proyecto a la vez. Solo en el
  principal: un satélite trabaja con su propio horario.
- **Horas:** siempre del reloj, nunca estimadas (el harness ya lo hace).
- **Registros en el repo del proyecto:** cada prompt en `Prompts/` y cada auditoría en `Auditorias/`. Los escribe el
  harness, un archivo nuevo por tarea. El harness no va en el repo.
- **Pruebas:** ninguna tarea se acepta sin pruebas automáticas que pasen, corridas por el harness con la verificación
  del proyecto (si el proyecto no tiene, la primera tarea las crea). Lenguaje y herramientas los elige el orquestador según el
  proyecto. Las pruebas que se pisan entre sí van una a la vez, con el candado; las que escriben con el teclado, solo
  con la PC sin tocar (`verificar --sin-tocar`).
- **Después de cambiar el harness:** `flujo.cmd pruebas` (o en partes a la vez, `--parte 1/2` y `--parte 2/2`, si sobra memoria); si se cambió un adaptador, además una corrida real corta con
  `--repo` en una carpeta temporal.

## Claude Code como ejecutor

El harness lanza a Claude Code con `claude -p`, como a cualquier otra CLI: el usuario define antes sus `permitidos` en
`config.json`. Opciones de su entrada en `ejecutores`:
- `ventana` y `porcentaje`: la compactación automática;
- `sin_hooks`: no hereda los hooks de la carpeta;
- `reglas_sistema`: un archivo de la carpeta de datos con las formas de comando permitidas, que se añade al prompt
  del sistema.

Ejemplo de Sonic XG+ Classic: modelo `sonnet[1m]` (ventana de 1 M) y compactación al 95 %.

## Otra forma: un solo código para varios proyectos

En vez de extraer una copia por proyecto, el código puede vivir en un clon de `Surer46/HiveAI` y cada proyecto
tener solo su carpeta de datos: `flujo.cmd nuevo-proyecto <carpeta de datos> --nombre "..." --repo <repo>` la
crea con su propio `flujo.cmd`. Así un arreglo al código sirve para todos, y el clon se actualiza solo cuando se
publica en el repositorio.

## Primera sesión, en orden

1. `revisar` en «Todo listo» y `pruebas` en verde.
2. Leer `flujo-autonomo.md` (el ciclo de una tarea) y las reglas del proyecto (`AGENTS.md` o equivalente).
3. Abrir la interfaz (`flujo.cmd`) y correr `flujo.cmd pendientes`.
4. Escribir las primeras tareas en `entrada/`: el harness las lanza solo.
5. Con los hooks del orquestador instalados, nada más: se le despierta cuando hay algo suyo. Revisar, dar veredictos
   y planear lo siguiente va sin preguntar al usuario.
