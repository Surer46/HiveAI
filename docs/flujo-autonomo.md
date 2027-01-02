# HiveAI: flujo autónomo de tareas (desde 2026-11-30; con supervisor desde 2026-12-10)

El orquestador **escribe** tareas y **decide** sobre lo que ya pasó las pruebas. Todo lo demás lo hace el código (el
supervisor): repartir, lanzar a los ejecutores, vigilarlos, verificar con las pruebas del proyecto, reintentar,
auditar, aplicar los topes de cuota y, si el proyecto lo activó, publicar en GitHub. El usuario solo interviene en lo que
aparece en «Para ti».

Para instalarlo o usarlo en otra PC: `INSTALAR.md`, en esta misma carpeta. El mapa del código está en `README.md` y
`ARQUITECTURA.md`.

## Dónde está cada cosa

- **Código del harness:** el repositorio de GitHub `Surer46/HiveAI` (rama `main`). Una copia que sea clon de ese
  repositorio se actualiza sola cuando se publican cambios: avanza solo si no hay cambios locales y la actualización en
  caliente lo valida antes de aplicarlo. También se distribuye como ZIP portátil (`flujo.cmd empaquetar`). El código
  nunca va en el repositorio de un proyecto.
- **Datos de cada proyecto:** su carpeta de datos (en una copia portátil, la misma carpeta del harness):
  - `config.json`: ejecutores, verificación, límites, satélites y publicación;
  - `flujo.db`: cola, intentos, consumo y eventos;
  - `entrada/`: donde el orquestador deja las tareas;
  - `instrucciones.md`: lo propio del proyecto;
  - `LECCIONES.md`: lecciones propuestas;
  - `estado/` y `logs/`.
- **Registros en el repo del proyecto:** cada prompt enviado en `Prompts/` y cada auditoría en `Auditorias/`. Los escribe
  el harness.

Todo se corre con el lanzador de la carpeta de datos: `& '<datos>\flujo.cmd' <comando>`. Desde Bash:
`FLUJO_DATOS=<datos> python <código>/flujo.py <comando>`. Sin comando, abre la interfaz.

## El ciclo de una tarea

1. **Escribir (un solo paso).** El orquestador deja un Markdown en `entrada/` con el título, `- Ejecutor:` (nombre o
   alias; sin esta línea, el primero libre), y si hace falta `- Modelo:`, `- Esfuerzo:`, `- Archivos:` (lo que toca;
   **sin esta línea corre sola: no deja correr nada a la vez**. Para que dos ejecutores trabajen en paralelo, cada
   tarea declara sus archivos o carpetas, y las de archivos distintos corren juntas), `- Depende de:` y `- Ronda:` (agrupa tareas: el harness mantiene un resumen conjunto en
   `Auditorias/ronda-<fecha>-<ronda>.md`), seguido del prompt en un bloque ```text. El harness lo encola para ese
   ejecutor y lo lanza cuando esté libre. Un nombre de ejecutor que no existe se rechaza con el motivo
   (`entrada/rechazadas/`). **Sin pedir visto bueno:** el orquestador elige y escribe las tareas
   (también las correcciones), revisa las auditorías y da los veredictos sin preguntar al usuario ni mostrarle el
   prompt antes. Nunca pregunta «¿quieres que revise las auditorías?» ni «¿lanzo la siguiente?»: lo hace. Solo le
   pregunta lo de «Cuándo se detiene y pasa a «Para ti»» y las dudas que los datos del proyecto no resuelven.
2. **Lo que hace el harness solo:**
   - **Prepara el prompt.** Antepone las instrucciones base (`config/instrucciones/base.md`), las lecciones
     aprobadas (`LECCIONES.md`) y las del proyecto, y archiva el prompt tal cual se envía.
   - **Lanza al ejecutor** en su worktree, en una rama `tarea/<id>`.
   - **Verifica** con las pruebas del proyecto. Si fallan, reintenta hasta 2 veces con contexto nuevo y un traspaso que
     dice qué pruebas fallaron (con su mensaje), la DECISIÓN, la DUDA y el PENDIENTE del intento anterior, el motivo
     completo del orquestador y dónde quedó el avance. Si fallan **y el ejecutor dejó una DUDA**, no reintenta a
     ciegas: la tarea pasa al orquestador (`supervisor.duda_detiene`). Si pasan, hace commit **solo con lo que cambió el ejecutor** (y lo que los arreglos de formato tocaron).
     Lo que la verificación deja sin seguimiento, como un `dist/` compilado, se borra: no entra al commit ni pasa a la
     tarea siguiente del mismo worktree.
   - **No pierde el avance.** Si el ejecutor toma otra tarea entre dos intentos, lo que quedó sin commit va a un commit
     provisional en la rama de la suya.
   - **Un fallo al arrancar** (error de la CLI sin consumo ni cambios, como un modelo que ya no existe) no gasta
     intentos ni cuenta para la pausa sin avance: se prueba una vez más y, si se repite, queda bloqueada como error de
     configuración. Se corrige y se reintenta con `flujo.cmd reintentar`.
   - **Escribe la auditoría** (`Auditorias/auditoria-<fecha>-<tarea>.md`).
3. **Revisar.** En cada sesión, lo primero es `flujo.cmd pendientes`, que en pocas líneas muestra:
   - qué está «por revisar», con su auditoría y el tamaño del diff;
   - qué está bloqueado;
   - qué no se pudo publicar;
   - qué lecciones esperan;
   - si la cola quedó vacía, que es cuando toca planear.

   El orquestador no lee el tablero ni los registros. `flujo.cmd entregas` le da las auditorías y los diffs completos de
   todo lo que espera veredicto en un solo paso (si no cabe, dice qué renglones leer de cada tarea; de un diff enorme, sus archivos y la orden para verlo).
4. **Decidir.** El orquestador lee la auditoría y el diff y da su veredicto:
   `flujo.cmd veredicto <tarea> acepta|corrige|descarta "motivo"`. **No crea otra auditoría ni la reescribe:** el
   veredicto se escribe en la última sección de la existente. `corrige` devuelve la tarea a la cola con el motivo como
   traspaso y al menos dos intentos. Una **bloqueada** cuyo error fue suyo (un prompt equivocado, una dependencia, la configuración) la
   reintenta él mismo: `flujo.cmd reintentar <tarea> "motivo" [--prompt <archivo>] [--desde-cero]`, con intentos
   nuevos. Si necesita antes el trabajo de otra, `--depende <tarea>...` en la misma orden: vuelve a la cola y la espera. Si el error fue del ejecutor, reasigna (`asignar`) o descarta. Si se paró por una **DUDA**, la contesta con
   el mismo comando (`reintentar <tarea> "respuesta"`); contestar no gasta su tope de reintentos.
   - Para decirle algo a **una** tarea abierta: `flujo.cmd nota <tarea> "texto"` (va en su próximo intento). Si está en curso y
     el cambio no puede esperar, agrega `--ya`: una sola orden la detiene, guarda su avance y la relanza con la nota.
   - Un texto de varios renglones va con `--archivo <ruta>`: escrito en la orden, `flujo.cmd` solo recibe el primero.
   - Para corregir con otro ejecutor: `veredicto <tarea> corrige "motivo" --ejecutor <nombre>`.
     `instrucciones.md` va a todas las tareas: lo que es de una sola no se pone ahí, porque se paga en todos los turnos.
   - Para corregir los archivos que declaró: `flujo.cmd archivos <tarea> <archivos...>`.
5. **Publicar (si el proyecto lo activó).** Una tarea aceptada se integra en `main` y sube sola, con sus registros (ver
   «Publicar en GitHub» en `INSTALAR.md`). Si no está activo, integrar y subir es decisión del usuario. Mientras sube,
   sus archivos siguen ocupados: ninguna tarea nace sin esos cambios. `flujo.cmd al-dia` avanza la rama local del
   usuario hasta lo publicado, sin pisar nada.

**Emergencias** (la tarea sigue con su avance y no gasta un intento):
- **Un ejecutor sin cuota a mitad:** su avance pasa a un commit provisional y la tarea pasa a otro ejecutor, sin
  intervención. Queda fuera hasta la hora que dijo la CLI (o `espera_cuota_min`), junto con los de su mismo
  `proveedor`. Si nadie más tiene cuota, la tarea espera y sigue sola cuando vuelva: no hace falta un prompt de
  reanudación. `flujo.cmd cuota` muestra cómo está cada uno.
- **Sesión vencida en una CLI:** reintentar no lo arregla. El ejecutor queda fuera, la tarea pasa a otro sin gastar
  intento, y se avisa con el comando para entrar. El usuario inicia sesión y corre `flujo.cmd reactivar <ejecutor>`.
- **A mano:** `flujo.cmd asignar <tarea> <ejecutor> "motivo"`, o la tecla `e` en la interfaz.

**A mano:** `flujo.cmd ejecutor --cli <cli> --bloque <B> --prompt <archivo>` corre un turno suelto y `flujo.cmd
verificar` una batería suelta. Sirve para probar una CLI; el trabajo del proyecto va siempre por el ciclo de arriba.

## El orquestador: se le llama solo cuando hay algo suyo

Lo suyo es una auditoría por revisar o una tarea que terminó bloqueada. Con la cola vacía o mientras el supervisor
trabaja, no se le llama. Lo instala una vez por proyecto `flujo.cmd orquestador --instalar --carpeta <carpeta de su
sesión>` (`harness/hooks/orquestador.py`, lo mismo que hacían `no_parar.py` y `avisar_fin.py` en la 1.4.2):

- **Despertador** (hook en segundo plano, sin gastar tokens): con trabajo en curso, espera. Cuando una tarea queda
  por revisar o bloqueada (o se completa la tanda, si está configurada), despierta a la sesión del orquestador con el
  aviso. Sin nada que esperar no hace nada, y hay uno a la vez.
- **Fin de turno:** si al terminar su turno queda algo suyo, no lo deja terminar y le dice qué hacer, sin preguntar
  al usuario. Si no queda nada suyo, termina. Nunca lo retiene con pausa, en el horario de cierre ni en la segunda
  vuelta (lo que queda es del usuario y ya lo dijo). Una bloqueada se le avisa una vez.
- **El aviso** trae, de cada entrega, quién la hizo, las pruebas, el tamaño del cambio, los permisos negados, la DUDA y el
  PENDIENTE: sirve para saber cuál mirar primero, no reemplaza leer la auditoría y el diff.
- **Sin los hooks** (otra herramienta), `flujo.cmd esperar` en segundo plano hace lo del despertador.
- `flujo.cmd revisar` avisa si la sesión del orquestador no tiene los dos hooks.

### Entregas en tandas (opcional)

Cada llamada vuelve a leer toda la conversación del orquestador. Para gastar menos, se le puede llamar cada varias
entregas: `flujo.cmd tanda 3`, o la tecla `c` en la interfaz. Por omisión es 1: una llamada por entrega.

```json
"orquestador": { "tanda": { "entregas": 3, "espera_max_min": 45, "al_vaciarse": true, "urgentes": true } }
```

Con `entregas` mayor que 1, se le llama con lo primero que pase:

1. Hay `entregas` tareas por revisar.
2. La más antigua lleva `espera_max_min` esperando (hasta 300).
3. `al_vaciarse`: nada corre y lo que queda en la cola espera un veredicto.
4. `urgentes`: una bloqueada, una aceptada que no se pudo publicar, una que pasó el 70 % de su tope de tokens o el supervisor caído. Con `false`, las bloqueadas y las
   que no se publicaron cuentan como una entrega más, y una caída no lo llama.
5. Faltan 15 minutos o menos para el cierre nocturno.

- Recibe todo lo que haya en ese momento. Lo ya avisado no cuenta para la tanda siguiente, pero sigue siendo suyo: si termina
  su turno sin dar el veredicto, se le recuerda.
- El hook de fin de turno sigue la misma regla: con la tanda a medias, lo deja terminar.
- El cambio rige en segundos, también para el despertador que ya está esperando. `flujo.cmd tanda` muestra cómo va («2 de 3
  por revisar»), y la interfaz también.
- `flujo.cmd veredicto T001 T002 T003 acepta "motivo"` decide varias a la vez: primero registra todos los veredictos
  y después se publican en fila. Solo si el motivo de
  verdad es el mismo: cada una se revisa por separado.
- **Lo que cuesta:** una tarea por revisar reserva sus archivos, así que las que los tocan esperan más. Si la cola tiene muchas
  que dependen entre sí, conviene una tanda corta.

### Relevo: seguir en una sesión nueva

Cada paso del orquestador vuelve a leer toda su conversación: una sesión de varios días gasta sobre todo en eso. Lo que
decide el trabajo está en la base, en las auditorías y en las reglas del repositorio, así que conviene cambiar de sesión al
cerrar una ronda, o después de una pausa larga.

1. El orquestador escribe en un archivo lo que la base no sabe: lo acordado con el usuario, lo que está a medias y por qué, y
   lo que ya se probó y no sirvió.
2. Corre `flujo.cmd relevo --notas <archivo>`. Deja `RELEVO.md` junto a `config.json`, con los pendientes, la cola abierta,
   los últimos veredictos, los ejecutores y esas notas.
3. El usuario abre una sesión nueva en la misma carpeta y le pide que lea `RELEVO.md`.

- La sesión que corrió el comando deja de ser llamada; los avisos van a la nueva. `flujo.cmd relevo --deshacer` lo revierte.
- Sin `--notas` conserva las del relevo anterior, y avisa si no hay ninguna.
- No lo hagas con una revisión a medias: primero el veredicto.

## Ordenar la cola

- `flujo.cmd detener <tarea> "motivo"` para una en curso: guarda su avance y la deja retenida, hasta `soltar`.
- `flujo.cmd veredicto <tarea> descarta "motivo"` cierra también una pendiente cuyo trabajo ya entregó otra; dice cuáles dependían de
  ella.
- `flujo.cmd retener <tarea> "motivo"` la deja sin lanzar, con el motivo a la vista (también una bloqueada, antes de reintentarla); `flujo.cmd soltar <tarea>`
  la deja salir.
- `flujo.cmd dependencias <tarea> [otras...]` cambia de qué depende una pendiente o bloqueada (sin nada, de ninguna). No acepta que dos
  se esperen entre sí; si ya pasó, `cola`, `pendientes` y `revisar` lo dicen.
- **Por revisar:** una tarea no arranca si pisa archivos con otra que espera el veredicto. Si tiene que partir de ella,
  `- Depende de:`. Solo cuenta lo que las dos declararon en `- Archivos:`.
- **Publicar:** una sola publicación a la vez; de fábrica, de una en una (en grupos, más abajo). Al aceptar una mientras otra sube, queda en fila, lo dice al instante y se publica sola en
  su turno.
  - Con el supervisor en marcha, `veredicto … acepta` registra y termina en segundos: la sube él, en otro proceso. No hay que
    esperarla ni dejarla en segundo plano; si no sube, se avisa como urgente.
  - Sin supervisor, la sube la misma orden, que tarda lo que tarden las pruebas. Si la cortan, el supervisor la retoma al abrirse,
    en el lugar que tenía.
  - Con el flujo en pausa sigue en la fila, sin contar como fallo, y se publica al reanudar.
  - Si la unión queda idéntica a lo que la tarea ya probó en su verificación, no se repiten las pruebas.
- **Publicar en grupos:** `flujo.cmd grupo 4 "motivo"` une hasta cuatro aceptadas y las prueba en una sola corrida. El número lo
  asigna el orquestador, que sabe cuáles se llevan bien; sin nada, muestra el actual y cómo va la fila.
  - Toma lo que haya en la fila al quedar libre, sin esperar a llenar el grupo, en orden de llegada y cada una después de las
    que necesita.
  - Cada tarea conserva su commit, así que se puede deshacer una sola. Se prueba el resultado del grupo, no cada paso: después
    de deshacer una, hay que volver a probar.
  - La que choca al unirse sale del grupo antes de probar y se intenta después, sin las otras.
  - Si las pruebas fallan, se parte por la mitad hasta dar con la culpable: solo esa queda sin publicar. Un corte por tiempo o
    por falta de memoria no es un fallo y no parte el grupo.
  - Van solas las que cambian el guion de las pruebas (los archivos que nombra `verificacion.pruebas`) y las que cambien algo de
    `flujo.cmd grupo --aparte <patrón...>`.
- **Un solo harness por cola:** si ya hay una ventana abierta (o un `correr`), la segunda lo avisa y no arranca.

## La interfaz

`flujo.cmd` abre cuatro pestañas fijas:
- **1 Tablero:** ejecutores, cola, Para ti y eventos;
- **2 Ejecutores:** todos los del proyecto en una lista, con la vista en vivo del elegido;
- **3 Cola;**
- **4 Auditorías:** lo que hace el harness, las tareas cerradas y el visor.

La barra de abajo muestra las teclas de la pestaña abierta, y `?` las muestra todas:

| Tecla | Qué hace |
|---|---|
| `a` | agregar una tarea |
| `n` | sumar un ejecutor |
| `e` | reasignar |
| `d` | detener la tarea |
| `r` | reintentar |
| `v` | veredicto |
| `l` | responder las lecciones propuestas |
| `k` | MECAI: sumar un ejecutor por API |
| `g` | publicar en GitHub |
| `p` | pausar |
| `[` `]` | cambiar de ejecutor |

Se actualiza en caliente cuando cambia el código del harness o `config.json`, sin detener a los ejecutores.

## Límites de cuota (en código, no en el prompt)

Están en `config.json` → `limites`. Los ejecutores no los pueden cambiar:
- **Tokens por tarea:** antes de lanzar; y a mitad del turno, con las CLIs que informan el consumo por partes.
- **Tokens por día:** el total, y por ejecutor.
- **Racha sin avance:** pausa tras varios intentos seguidos sin avance verificado.
- **Imágenes por turno:** una muestra máxima. Para comparar capturas, `flujo.cmd tira` arma una sola imagen chica con la
  misma zona de cada una, y el prompt apunta a ella.
- **Tope de tokens de una tarea:** pasado, no se lanza otro turno aunque se reasigne. Ampliarlo lo decide el usuario, para esa
  tarea y con sus palabras en `--permiso`; si no, se descarta y se abre una más corta.
- **Comandos colgados repetidos:** al segundo en un mismo turno, la tarea pasa a otro ejecutor. Si los guiones sueltos se
  cuelgan seguido, dales un límite corto con `limites.max_min_comando_patron`, y una forma de correr una sola prueba.
- **Comando colgado:** un comando de shell del ejecutor que pasa `max_min_comando` (10 min) se corta solo; la CLI sigue
  su turno.
- **Tiempo y reintentos:** tiempo máximo por intento y 2 reintentos. Todos los tiempos límite se cambian en
  `config.json` sin cerrar nada: la lista está en `INSTALAR.md`, «Tiempos límite», y en `flujo.cmd revisar`.
- **Aviso antes de lanzar:** si la tarea se ve cara para lo que le queda al ejecutor (imágenes de más, o un turno típico
  suyo que no cabe en su tope del día). Avisa, no frena.

Lo que gastó un turno que acabó en error también cuenta, si la CLI lo informa por partes (Claude, OpenCode).
Un consumo que la CLI no informa queda como «no reportado», nunca como 0 inventado. El detalle, y dónde no se puede
imponer en código, está en `INSTALAR.md`.

## Instrucciones y lecciones

- **Instrucciones base:** `config/instrucciones/base.md`, iguales para todos los proyectos, con el formato de la
  entrega (DECISIÓN, DUDA, PENDIENTE, LECCIÓN, un renglón cada una).
- **Instrucciones del proyecto:** `<datos>/instrucciones.md`.
- **Lecciones:** la línea LECCIÓN de una entrega va a `LECCIONES.md`. **Las decide el usuario**,
  y cada decisión queda ahí con su fecha. Las aprobadas van en todos los prompts del proyecto.
  - En la interfaz, la tecla `l` (o un clic en «Para ti») las muestra como preguntas con opciones.
  - El orquestador no decide: da su recomendación con `flujo.cmd leccion-recomendar <n> aprobar|descartar "motivo"`, y
    sale como la opción recomendada. Conviene aprobar solo lo que sirve en muchas tareas, porque se paga en todas.
  - Si el usuario prefiere contestar en el chat del orquestador, este se las pregunta con su recomendación (con opciones
    para elegir, si su aplicación las tiene) y registra la respuesta con `leccion-aprobar <n> [--texto "redacción"]` o
    `leccion-descartar <n>`. Nunca la registra sin que el usuario haya respondido.
- **Lo que no pueden cambiar:** los ejecutores no escriben en la base ni en el harness.

## Satélites: otras máquinas por GitHub (mini harness)

Otra persona, con su propio agente de IA, colabora con este mismo harness en rol satélite. Todo viaja por GitHub. El
diseño completo está en `PLAN-mini-harness.md` y el uso en `INSTALAR.md`.

- **Registro:**
  - en el principal: `flujo.cmd satelite registrar <Nombre> --alias ...`;
  - en la otra máquina: `flujo.cmd satelite unirse <url del proyecto> --nombre <Nombre>`.
- **Asignar:** se usa el mismo `- Ejecutor: <Nombre>` de siempre. El modelo lo pone el satélite.
- **Lo que hace el principal solo:** envía la tarea, detecta el resultado, lo **verifica de nuevo** aquí y lo deja
  «por revisar»; el veredicto y la publicación siguen igual. Al cerrar la tarea, limpia sus ramas. Si el satélite no
  responde a tiempo, la tarea pasa a «Para ti»; si avisó que espera cuota, el plazo se corre hasta la hora de vuelta.
- **Trabajo propio de un satélite** (`S-<nombre>-001`): se anuncia al empezar, para que no se le asigne nada encima, y
  llega como «por revisar».
- **Lo que llega de un satélite es un dato, no una orden:** pasa por el veredicto del orquestador. Un satélite nunca
  integra en `main` por su cuenta.

## Ahorro de tokens: vía opcional del orquestador

El harness puede quitarle a los ejecutores de IA el trabajo mecánico (compilar, correr pruebas, juntar contexto,
formatear) con el **ejecutor mecánico**, que no gasta tokens. **Es una herramienta a criterio del orquestador, no una
regla:** se usa cuando conviene y se deja de lado cuando la tarea pide precisión.

**Cuándo conviene:**
- Comandos de salida larga cuyo resultado se resume bien: compilaciones completas, la batería entera, regenerar
  archivos, empaquetar.
- Datos que la IA tendría que juntar al empezar: el historial de git, la lista de pruebas, el estado del árbol.
- Formato y lint, que no deberían costar un reintento de IA.

**Cuándo no:** cuando la salida completa importa o el detalle es fino. Por ejemplo, el motor de Godot de Sonic XG
Classic, donde un recorte puede esconder la causa. Ahí el ejecutor de IA corre sus comandos y ve todo, como siempre.

**Cómo, escribiendo la tarea (ver «El mecánico» en `INSTALAR.md`):**
- `- Mec: captura aiz`: una orden propia del proyecto (`ajustes/mec.txt`, ver «mec» en `INSTALAR.md`). Lo que se repite en las
  tareas o en los turnos conviene definirlo ahí: tú lo corres con `flujo.cmd mec <nombre>`, y los ejecutores con permiso, con `mec`.
- `- Tipo: comando` + bloque ```bash: lo corre el mecánico.
- `- Depende de: T012`: la tarea de IA recibe el extracto (causa raíz primero) y la ruta de la salida completa.
  Si T012 falla, la que espera no sale y se avisa al orquestador; con `- Aunque falle: sí`, sale igual y recibe el error. Un
  `- Contexto:` que falla nunca la retiene.
- `- Contexto: git log -5 --oneline; ...`: el mecánico lo corre antes del turno.
- `- Receta: <nombre>` o `flujo.cmd receta <nombre>`: secuencias de `config.json`. La caché va solo si la receta la
  declara.
- `verificacion.arreglos` en `config.json`: formateadores antes de verificar. Es una decisión por proyecto.

**Reglas:**
- Nada de esto se activa solo: si la tarea no lo pide, el ejecutor trabaja como siempre.
- La salida completa queda siempre en `logs/`. Si el extracto no alcanza, se le da la ruta al ejecutor o se le pide que
  corra el comando él mismo.
- El orquestador no obliga a los ejecutores a delegar comandos a mitad de su turno. Si algún día hace falta, va por
  opción en la tarea, nunca por regla general.

## Cuándo se detiene y pasa a «Para ti»

- Instalar herramientas, descargar archivos o agregar repositorios.
- Un permiso que pida un agente (incluidas las acciones que el ejecutor marque como negadas).
- Decisiones de producto o de aspecto: icono, textos para el cliente, cambios que el usuario vería distintos.
- Subir a GitHub, salvo que el proyecto tenga activa la publicación automática (tecla `g`). En ese caso, lo aceptado
  sube solo, y lo que no se pudo subir (conflicto, credenciales, rama protegida) aparece en `flujo.cmd pendientes`.
- Una tarea bloqueada por:
  - quedarse sin intentos;
  - un tope de tokens;
  - un satélite que no respondió a tiempo;
  - un proyecto sin `verificacion.pruebas` (no se lanza: sin pruebas no se acepta nada).

  La falta de cuota ya no bloquea: la tarea espera y sigue sola («ESPERAN CUOTA» en `pendientes`).
- Una publicación que no subió: conflicto no trivial, credenciales, rama protegida, o la unión con lo último del
  remoto no pasa las pruebas.
- La pausa por varios intentos seguidos sin avance verificado (se reanuda con `p`).
- Las lecciones propuestas (las decide el usuario).
- Una prueba que no se puede correr por el entorno (escritorio bloqueado, hardware real).
- Una duda de un ejecutor (en su entrega o detenido) o del orquestador que los datos del proyecto no resuelven.
- Baterías largas de noche: se pregunta antes.

## Horario

- **Es el horario del usuario del principal.** Un satélite (la máquina de otra persona) no lo aplica: ni pausa ni
  corte nocturno.
- Desde las 02:45 (`cierre_desde`) no se lanza nada nuevo. La pausa (`estado/PAUSA` de la carpeta de datos) la crea el
  supervisor; si no está corriendo, la crean `ejecutor.py` o `verificar.py` al intentar arrancar entre las 02:45 y las
  06:00. Mientras exista, no arranca nada y la interfaz muestra la pausa.
- A las 03:00 (`todo_detenido`), sin tiempo extra, `ejecutor.py` y `verificar.py` detienen solos lo que siga corriendo:
  matan la CLI o el paso con los procesos que lanzó, liberan el candado y dejan el estado como `DETENIDO` con el motivo.
  El orquestador lo anota y lo retoma cuando el usuario diga que se sigue.
- **Se reanuda solo cuando el usuario escribe que se retoma:** `flujo.cmd reanudar` (dentro del horario, antes `extension`). No hay hora automática,
  para no correr el flujo en varios proyectos a la vez; cada proyecto tiene su propia pausa.
- **Excepción, más tiempo:** si el usuario dice que hay más tiempo, `flujo.cmd extension`. Esa noche el corte no
  aplica hasta que el usuario diga que se finaliza: `fin-extension` y `pausa`, y se
  cierra igual que a las 02:45. La extensión caduca sola a las 24 horas.
- Las horas están en `config.json` (`horario`). En Cafetería, la misma regla está en `AGENTS.md` para todos los agentes.

## Usar el harness en otro proyecto

Un proyecto a la vez (decisión del usuario): el flujo no corre en dos proyectos al mismo tiempo.

1. **El código:** clonar `Surer46/HiveAI` (se actualiza solo) o extraer el ZIP dentro del proyecto. Para probar sin
   gastar cuota, `flujo.cmd demo` abre la interfaz con ejecutores falsos.
2. **Los datos del proyecto:** el primer `flujo.cmd revisar` crea `config.json` (en una copia portátil), o se
   crean con `flujo.cmd nuevo-proyecto <carpeta> --nombre "..." --repo <repo>`.
3. **Ajustar `config.json`:**
   - `verificacion`, que depende del lenguaje (ver «Pruebas y verificación»);
   - los ejecutores: `flujo.cmd ejecutor-agregar <nombre> --cli <cli>`, o la tecla `n`;
   - si hace falta, los límites, los satélites y la publicación.

   Repetir `flujo.cmd revisar` hasta que diga «Todo listo».
4. **Otra CLI de IA:** `flujo.cmd cli-agregar <clave> --comando "{exe} ... {prompt}"` la deja funcionando sin
   programar (adaptador genérico). Para ver sus herramientas y su consumo, se le escribe un adaptador propio en
   `harness/ejecutores/adaptadores.py`. Después, `flujo.cmd pruebas` y una corrida real corta.
5. **Registros:** los prompts y las auditorías van en el repo del proyecto. El harness no.

## Piezas del código

El mapa está en `README.md` y el detalle en `ARQUITECTURA.md`. Estas son las piezas que más conviene conocer:

### Un turno (`harness/ejecutores/ejecutor.py`)

- Lanza la CLI en modo de aceptar ediciones, nunca saltándose permisos, con el prompt archivado en `Prompts/`: el
  ejecutor recibe solo el bloque ```text del Markdown.
- `--cli` elige el adaptador (`harness/ejecutores/adaptadores.py`): `gemini` (Gemini por `agy -p`), `claude` (Claude
  Code, `claude -p`), `opencode`, `mecanico` (comandos sin IA), `falso` (pruebas) o una CLI declarada con
  `flujo.cmd cli-agregar` (adaptador genérico).
- Muestra cada acción en estilo árbol (icono, etiqueta y objeto; debajo el diff o el resultado) y las líneas que cambia
  cada edición (`--detalle` para verlas todas). Los cambios del turno se miden con git al terminar: cuentan también los
  hechos con comandos de shell.
- Al terminar escribe `estado/<cli>-<bloque>.json` y una fila en `uso-<cli>.csv`; el log completo queda en `logs/`.
- Otras opciones: `--conv <id>` continúa una conversación, `--limpiar <bloque>` borra la conversación de un bloque
  aceptado (Claude Code no tiene comando para eso), `--replay <log>` repite una corrida sin IA, `--repo <carpeta>`
  trabaja en otra carpeta.
- **Permisos:** en modo automático nadie aprueba nada, así que la CLI niega lo que no esté permitido. Para Claude Code,
  `permitidos` y `prohibidos` de su entrada en `config.json` (reglas como `Bash(<comando de pruebas> *)`) se pasan en un
  archivo de ajustes; hoy están vacías. Cada negación se ve en ámbar, se cuenta al final y queda en `negados` del
  estado: si falta un permiso, va a «Para ti» y lo decide el usuario.
- **Permisos en OpenCode:** `permitidos` y `prohibidos` son patrones de órdenes de shell, y lo demás se niega, igual que
  la búsqueda web, la navegación y las preguntas al usuario (nadie las contesta y cancelaban el turno). El turno va con
  `--standalone`: sin eso, OpenCode 2 lo manda a un servicio compartido que ignora estos permisos.
- **Esfuerzo de Gemini:** AGY tiene un modelo por esfuerzo (`gemini-4-neon-low`, `-medium`, `-high`, `-xhigh`; lista
  con `agy models`) y rechaza `--effort` junto con uno de ellos; `--effort low` cambia el nombre del modelo solo.
- **Estilo caveman:** antes del prompt va la instrucción de `estilo_ejecutores` de `config.json` (por omisión
  `caveman`: usar la skill «caveman» si el ejecutor la tiene y, si no, responder corto conservando todo dato técnico;
  el código, los comentarios, la documentación y los textos de la app no cambian). Cada ejecutor puede tener su propio
  `estilo` (un nombre, un texto o `""` para ninguno), y `--sin-estilo` la quita en un turno. Si la skill no está
  instalada en la CLI de un ejecutor, instalarla va a «Para ti».
- Un evento con formato inesperado se avisa y no detiene el turno. Ctrl+C o una parada dejan el estado igual.

### Verificación (`harness/verificacion/verificar.py`)

- `verificar <nombre>`: compila (si el proyecto lo define) y corre las pruebas automáticas en cada variante;
  `--interfaz <pruebas>` agrega las de interfaz, una a la vez. Otras opciones: `--variantes`, `--pruebas <variantes>`
  (sin nada, ninguna), `--sin-compilar`, `--solo-interfaz`, `--repo`.
- Espera el turno del candado (si el proyecto usa uno) y lo libera siempre, también si algo falla.
- `--sin-tocar <pruebas>`: las pruebas de interfaz que escriben con el teclado esperan solas a que la PC lleve
  `sin_tocar_s` segundos sin uso.
- Guarda los logs en `logs/verificacion-<nombre>-<fecha>/` y el resultado en `estado/verificacion-<nombre>.json`; cada
  paso muestra una línea de resumen (reconoce la de CTest, cargo, dotnet, Maven, Jest/Vitest, pytest y go test; si no,
  la última línea de la salida). Si falla, nombra primero las pruebas que fallaron, o el final de la salida si no las
  reconoce.

### Mantenimiento (`harness/nucleo/mantenimiento.py`)

- `flujo.cmd revisar`: diagnóstico. Revisa la configuración, las CLIs, la verificación, los restos de turnos, la pausa
  y el horario. Sale con 1 si hay problemas.
- `flujo.cmd uso [--dias 7]`: tokens por día, ejecutor y tarea, desde los `uso-*.csv` que escribe cada turno.
- `flujo.cmd nuevo-proyecto <carpeta> --nombre --repo`: datos de otro proyecto.
- `flujo.cmd pausa | reanudar | extension | fin-extension`: el horario (ver «Horario»).
- `flujo.cmd tablero <comando>` sigue funcionando como nombre anterior de estos comandos.

## Pruebas y verificación (cualquier lenguaje)

**Principio:** ningún bloque se acepta sin pruebas que pasen, corridas por el orquestador. No basta con que el ejecutor
diga que pasaron. El harness no impone lenguaje, framework ni arquitectura: el orquestador elige cómo se prueba según el
proyecto (Rust, C#, Java, Python, JavaScript, C++…) y lo escribe en `config.json`, sección `verificacion`.

**Reglas para cualquier proyecto:**

- **Siempre hay pruebas automáticas.** Si el proyecto no tiene, el primer bloque las crea con las herramientas habituales
  de su lenguaje, antes de cambiar funcionalidad. `flujo.cmd revisar` marca como problema un proyecto sin comando de
  pruebas.
- **Cada bloque trae sus pruebas.** Lo que agrega o cambia comportamiento viene con pruebas nuevas o ajustadas; un
  arreglo viene con la prueba que reproduce el fallo. El prompt del bloque dice qué debe quedar probado.
- **El orquestador verifica por su cuenta** con `flujo.cmd verificar`: la batería completa, no solo las pruebas del
  bloque, sobre lo que se va a integrar. El resultado va en la auditoría. Si algo falla, bloque de corrección.
- **Pruebas confiables:** que no dependan de la red ni de servicios externos reales, de la hora, del orden ni de datos
  fuera del repo; un fallo que aparece y desaparece se trata como fallo.
- **Lo que no se puede automatizar** (hardware real, cuentas reales, un escritorio bloqueado) se anota en la auditoría
  como no verificado, y va a «Para ti» si hace falta la mano del usuario.
- **Pruebas que se pisan entre sí** (las que usan la interfaz real, un puerto, una base de datos compartida) corren una
  a la vez, con el candado.

**Los tres niveles de `verificar`, en orden:**

| Nivel | Clave en `config.json` | Qué es | ¿Obligatorio? |
|---|---|---|---|
| Compilar | `compilar` | Compilar o empaquetar el proyecto. Detecta errores de tipos o de sintaxis antes de probar. | Solo si el lenguaje lo necesita; vacío si no. |
| Pruebas automáticas | `pruebas` | Unitarias y de integración, con el ejecutor de pruebas del proyecto. Debe salir con código distinto de 0 si algo falla. | Sí. |
| Interfaz | `interfaz` | Pruebas de interfaz o de extremo a extremo, lanzadas una a la vez por nombre. | Solo si el proyecto tiene interfaz que probar así. |

**El resto de la sección `verificacion`:**

- `variantes`: carpetas o configuraciones donde compilar y probar (por ejemplo Release y Debug). `{dir}` se reemplaza por
  cada una; sin variantes, cada nivel corre una sola vez en la raíz del repo.
- `{prueba}`, en `interfaz`, se reemplaza por el nombre de cada prueba pedida.
- `path_extra`: carpetas que se agregan al `PATH` (un toolchain que no está instalado en el sistema).
- `candado`: archivo de turno para que dos baterías no se pisen; vacío si no hace falta. Dice qué
  verificación y qué proceso lo tomaron: si ese proceso ya no existe, la siguiente lo retira. Uno que escribió otro programa
  se respeta siempre. `ocupado`: procesos que, si
  corren, indican que otra cosa está probando.
- `resumen` y `fallas` (opcionales): listas de expresiones regulares, si el corredor de pruebas es propio y no se
  reconoce. `resumen`, los renglones con los totales; `fallas`, los que nombran una prueba que falló.
- `sin_tocar_s`: segundos sin uso de la PC que esperan las pruebas de `--sin-tocar`.
- `ocupado_ignora_turnos` (opcional, `true`): no espera por un proceso de `ocupado` que lanzó el turno de otro ejecutor en
  su worktree. Solo si dos a la vez no se estorban (puerto, carpeta de usuario, pantalla).
- `max_min_espera`: minutos que se espera el turno (`candado` y `ocupado`); 30 por omisión, 0 = sin límite. Si
  otra verificación toma o suelta el turno, el tiempo empieza de nuevo: solo se rinde si nadie avanza. Al pasar, la
  tarea queda bloqueada diciendo quién lo ocupa, y reintentarla solo la verifica.
- `max_min_paso`: minutos máximos de cada paso; al pasar, se corta. 0 (por omisión) = sin límite.
  - Si ninguna prueba había fallado, no cuenta como fallo: se repite una vez, sin gastar intento ni IA. A la segunda, la tarea
    queda bloqueada (o sin publicar), con el límite y la última línea.
  - `pendientes` y `revisar` avisan si las últimas verificaciones pasan del 80 % de este límite.
- Los nombres anteriores (`dirs`, `ctest`, `gui`) se siguen aceptando.

Los comandos son los del propio proyecto. Por ejemplo, solo como referencia: `cargo build` y `cargo test` (Rust);
`dotnet build` y `dotnet test` (C#); `mvn -q test` o `gradle test` (Java); `npm test` (JavaScript); `pytest` (Python);
`go test ./...` (Go); `cmake --build {dir}` y `ctest --test-dir {dir}` (C++, como en Cafetería ITCH).

## Lo que no cambia

- Las reglas de `AGENTS.md` del proyecto, las de seguridad y las de cada prompt.
- El orquestador no escribe código de producción ni aprueba permisos en nombre del usuario.
- `--dangerously-skip-permissions` y `bypassPermissions` no se usan nunca.
