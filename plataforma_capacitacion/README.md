# Alerion Academy — plataforma de capacitación

> La interfaz, los correos y los certificados están en inglés. Esta guía técnica
> está en español para el equipo que administra el servidor.

Aplicación web completa (frontend + backend + base de datos) para asignar capacitaciones,
controlar que la gente vea el contenido, evaluarla y emitir el certificado por correo.

Hecha con Flask y SQLite: no necesita servidor de base de datos ni servicios externos.

---

## 1. Instalación

```bash
cd plataforma_capacitacion
python3 -m venv .venv && source .venv/bin/activate      # en Windows: .venv\Scripts\activate
pip install -r requirements.txt
python seed.py            # datos de demostración (opcional pero recomendado la primera vez)
python app.py
```

Abre <http://127.0.0.1:5000>.

Requisitos del sistema:

| Herramienta | Para qué | Obligatoria |
|---|---|---|
| Python 3.10+ | la aplicación | sí |
| LibreOffice (`soffice`) | convertir `.pptx` a PDF al subir el curso | solo si subes presentaciones |
| ffmpeg / ffprobe | medir la duración de los videos | solo si subes videos |

Si no instalas LibreOffice puedes subir el material ya convertido a PDF.

### Usuarios de la demostración

| Rol | Usuario | Contraseña |
|---|---|---|
| Admin | admin@flyalerion.com | Admin123* |
| Instructor | elena@flyalerion.com | Course123* |
| Learner | james@flyalerion.com | Course123* |
| Learner | diana@flyalerion.com | Course123* |
| Learner | marcus@flyalerion.com | Course123* |

`python seed.py --reiniciar` borra todo y vuelve a generar la demo.

### Empezar de cero con los cursos

Si la parte de cursos quedó inconsistente por una migración, `reiniciar.py` la reconstruye:

```bash
python reiniciar.py --cursos    # borra cursos, módulos, exámenes, asignaciones,
                                # intentos, certificados y el material subido.
                                # CONSERVA usuarios y configuración.
python reiniciar.py --todo      # borra además usuarios: queda como recién instalada.
```

En el servidor: `docker compose exec app python reiniciar.py --cursos`.
Las tablas no se vacían, se eliminan y se recrean desde el esquema actual, así que
no queda ningún resto de versiones anteriores. Al final revisa la integridad y lo informa.
Para arrancar con la base vacía: borra la carpeta `data/` y ejecuta `python app.py`; luego crea
el primer administrador con `python crear_admin.py`.

---

## 2. Cómo funciona

### Fechas y horas

**Todas las fechas se escriben `Mmm/dd/yyyy`, con el mes en inglés: `Nov/30/2026`.** En pantalla,
en los correos y dentro del PDF del certificado.

El mes en letras no es una preferencia estética. En números, `03/04/2026` dice *3 de abril* para
media Europa y *4 de marzo* para Estados Unidos, y aquí una fecha decide si alguien llegó tarde a
una capacitación obligatoria o si un certificado seguía vigente el día de una auditoría. El mes
escrito no se puede leer mal.

Los nombres de los meses están escritos a mano en `database.MESES`, no salen de `strftime("%b")`.
Esa función toma el idioma del sistema operativo, así que el mismo código daría `nov` en un
servidor y `Nov` en otro, o `nov.` con punto según la versión. Un documento de cumplimiento no
puede cambiar de texto porque alguien reconstruyó la imagen.

La excepción son los **campos de formulario**: un `<input type="date">` sigue llevando la fecha en
ISO, que es lo único que el navegador entiende, y él la muestra en el formato del usuario.

La base de datos guarda **siempre** en UTC. Eso no se toca: es lo que hace que un registro de
cumplimiento sea comparable y que el cambio de hora no mueva nada hacia atrás.

Lo que sí se elige es **cómo se lee**. En *Settings → Dates and times* hay una zona horaria de la
organización (por defecto `America/Bogota`). Las fechas de vencimiento, los certificados, los
correos y las marcas de "Last updated" se convierten a esa zona y se muestran **rotulados**
(`19:41 -05`), para que nadie tenga que adivinar qué hora está leyendo.

**El Activity log es la excepción: siempre va en UTC**, pase lo que pase con esa configuración, y
cada hora lleva el rótulo `UTC` al lado. Un registro de auditoría tiene que decir lo mismo a quien
lo lea desde Bogotá, desde Miami o desde una autoridad aeronáutica un año después; si dependiera de
una preferencia de pantalla, dos personas podrían leer horas distintas del mismo hecho.

Dos consecuencias prácticas:

- Un vencimiento se compara contra *hoy donde está la organización*, no contra la fecha UTC. Antes,
  a partir de las 7 de la noche en Colombia el sistema ya estaba en el día siguiente y marcaba
  cursos como vencidos cinco horas antes de tiempo.
- Cambiar la zona cambia lo que se lee, nunca lo que se guardó. Es reversible.

Una fecha sin hora (la fecha límite de una asignación, por ejemplo) es un día del calendario, no un
instante, y no se convierte: el 7 de noviembre es el 7 de noviembre en cualquier zona.

### El Activity log y su descarga
Además del buscador, del filtro por tipo y del de persona, hay un **rango de fechas** (*From* /
*To*, en días UTC, igual que las horas que se muestran). Dejar uno de los dos vacío deja ese
extremo abierto, y si se ponen al revés se enderezan solos en vez de devolver una lista vacía que
parecería "no pasó nada".

La pantalla sigue mostrando las **400 entradas más recientes** —es un timeline, no un archivo— pero
ahora dice cuántas hay en total con ese filtro, y **Download CSV** se lleva *todas*, sin tope.

El punto importante: la descarga **usa exactamente el mismo filtro que la pantalla**, porque ambos
salen de la misma función (`_filtros_bitacora`). Tener dos juegos de filtros sería la forma segura
de que un día dejen de coincidir y el archivo de auditoría no diga lo mismo que la pantalla desde
la que se pidió. Las frases ("completed the course", "voided the certificate of") viven también en
un solo sitio, en Python, por la misma razón.

El CSV trae `Timestamp (UTC)`, `Date (UTC)`, `Time (UTC)`, `Who`, `Action`, `What happened`,
`Object` y `Detail`, empieza con BOM para que Excel no parta los acentos, y se genera por trozos
para no armarlo entero en memoria. **Cada descarga queda registrada** en el propio log, con quién
la pidió y cuántas entradas se llevó.

### Ingreso
Usuario y contraseña contra la tabla `usuarios`. Las contraseñas se guardan con hash PBKDF2-SHA256
(nunca en texto plano). Hay bloqueo temporal tras 8 intentos fallidos y protección CSRF en todos
los formularios.

### Roles
La plataforma tiene tres roles:

| Rol | Qué puede hacer |
|---|---|
| **Learner** | Ve y realiza los cursos que le asignaron, y descarga sus certificados. |
| **Instructor** | Todo lo del learner, **más** crear cursos y exámenes. Edita y asigna **solo los cursos que él creó**: los ajenos no le aparecen en la lista y el servidor responde 403 si intenta abrirlos por URL. |
| **Admin** | Todo lo anterior sobre **cualquier** curso, más usuarios, importación de registros, certificados y configuración. |

El dueño de un curso queda guardado en `cursos.creado_por` cuando se crea. Al actualizar una base
que venía de la versión anterior, los cursos existentes quedan a nombre del primer administrador y
el rol `estudiante` pasa a llamarse `learner`.

### Grupos
En **Groups** se juntan personas para asignarles capacitación de una sola vez. Una persona puede
estar en varios grupos (un piloto puede ser *Flight Ops* y *Dangerous Goods*), así que la
pertenencia vive en su propia tabla y no en una columna de `usuarios`.

Lo importante de cómo funciona: al asignar un curso a un grupo, **el grupo se resuelve a su gente
en ese momento** y lo que queda guardado son asignaciones a personas. No se guarda "este curso es
del grupo X". La diferencia se nota después:

- Quien **entra** al grupo mañana no recibe el curso que se asignó ayer. Si se guardara la regla,
  el curso le aparecería como asignado desde una fecha en la que ni estaba, y con su vencimiento
  ya corriendo.
- A quien **sale** del grupo no se le borra nada. Su avance, su nota y su certificado son suyos,
  no del grupo.
- **Borrar un grupo** no quita a nadie ni desasigna ningún curso. El grupo es un atajo para
  asignar, no el dueño de nada.

Un grupo no otorga permisos. Para eso está el rol.

**Al asignar**, la columna *Who* se divide en dos: *By group* arriba y *By person* abajo. Los
grupos son pastillas con el número de personas al lado, dentro de una zona con alto fijo que se
desplaza por dentro, así que tener cincuenta grupos no empuja la lista de personas fuera de la
pantalla; a partir de ocho aparece su propio buscador. Los grupos marcados se escriben en una
línea fija encima de esa zona: si están abajo del todo y uno ha hecho scroll, se seguiría viendo
qué se eligió en lugar de asignar a ciegas.

El contador de arriba dice **personas únicas**, no la suma de los grupos. Si dos grupos comparten
gente, "4 + 4" no son 8, y marcar a alguien que ya venía en un grupo no lo cuenta dos veces. El
número que se ve es el de gente que va a recibir el curso.

### Corregir la dirección de alguien

La dirección de correo se puede editar desde **Users → Edit**. Hace falta porque en la práctica
llegan mal: a alguien le pasan el correo equivocado al dar de alta y los avisos caen en un buzón
que no existe. Antes el único arreglo era borrar la cuenta y volver a crearla, lo que se llevaba
por delante su historial, sus asignaciones y sus certificados.

Tres cosas que el formulario sí vigila:

- **No puede chocar con otra cuenta.** Es con lo que se entra, así que dos personas no pueden
  compartirla; si ya existe, el mensaje dice de quién es.
- **Se guarda en minúsculas**, escríbase como se escriba. `James.Carter@FlyAlerion.com` y
  `james.carter@flyalerion.com` son el mismo buzón, y guardarlas distinto haría que el ingreso
  fallara según cómo lo tecleara la persona.
- **Queda en la bitácora con el valor anterior** (`changed the sign-in email of`). Es un cambio
  de identidad, no un dato más: sin el valor viejo nadie puede reconstruir qué pasó si alguien
  pregunta dentro de seis meses.

Si en el mismo guardado se pone una contraseña nueva, el correo con la clave va a la dirección
**nueva**. Mandarla a la vieja sería mandarla a nadie, que es justo el caso que motivó el cambio.

### Personal externo y proveedores
Al crear o editar a alguien se puede marcar **External — works for a provider** y escribir el
nombre del proveedor. El campo del proveedor solo aparece si la casilla está marcada, y al
desmarcarla el proveedor **se borra**: si se quedara guardado, reaparecería al volver a marcar la
casilla y un filtro por proveedor mostraría gente que ya no es de ese proveedor.

El proveedor sale en la lista de usuarios, en la ficha de la persona y en el selector de
asignaciones, se puede buscar por él, y la lista se puede filtrar por *Internal only* /
*External only*. El campo ofrece los proveedores que ya existen, para que nadie escriba "SkyTech"
y "Sky Tech" y acaben siendo dos.

### Importar usuarios en bloque
*Users → Import users from a file* acepta **CSV o Excel (.xlsx)**. Las columnas son `Name`,
`Email`, `Job title`, `Role`, `Provider` y `Password`; solo las dos primeras son obligatorias.
Los encabezados se reconocen en inglés y en español, y en CSV se detecta solo si el separador es
coma o punto y coma (lo que produce Excel en configuración española). Hay un botón para descargar
una plantilla con las columnas exactas.

Antes de subir se elige si esa gente es **personal interno** o **de un proveedor**:

- **Interno:** la columna `Provider` se ignora por completo y nadie queda marcado como externo.
- **De un proveedor:** se usa el proveedor de cada fila; si una fila lo trae vacío, se usa el que
  se escriba en el formulario. Si no hay ninguno de los dos, esa fila se rechaza.

La casilla **Dry run** viene marcada: valida el archivo entero **sin crear a nadie** y abre una
pantalla de revisión con el archivo completo, fila por fila, diciendo cuáles se crearían y cuáles
se saltarían y por qué. Vale la pena dejarla la primera vez — crear cincuenta cuentas y descubrir
después que la columna del rol venía mal no tiene vuelta atrás cómoda.

Esa revisión es una pantalla y no un aviso flotante a propósito. Antes el resultado salía como
avisos encima de la lista de usuarios, y era fácil no verlos: el panel de importación se cierra al
recargar y desde ahí parecía que no había pasado nada. El resultado de un envío real se muestra en
esa misma pantalla, con cada fila marcada como creada o saltada.

Se rechaza, con el número de fila, lo que no se puede arreglar solo: falta el nombre, el correo no
es un correo, el correo está repetido dentro del archivo, ya existe una cuenta con él, el rol no
es uno de los tres, o la contraseña tiene menos de 8 caracteres. Las demás filas sí se crean: un
archivo con un error no bloquea las noventa y nueve filas buenas. **A nadie que ya exista se le
pisa nada.**

Una fila sin contraseña recibe una aleatoria. Si además se desactiva el correo de bienvenida,
nadie la conoce y esa gente necesitará un restablecimiento — el aviso al terminar lo dice.

También se puede meter a todos los importados en uno o varios grupos de una vez, que es la forma
rápida de pasar de un Excel de recursos humanos a gente con cursos asignados.

### Vista de estudiante
1. **Mis cursos** lista solo lo asignado a ese usuario, con su avance y fecha límite.
2. **Los módulos se toman en orden.** El módulo 2 no se abre hasta terminar el 1, el 3 hasta
   terminar el 2, y así. Los cerrados se ven en la lista con un candado y el botón *Locked*, para
   que se sepa qué viene, pero no son enlaces. Un módulo ya aprobado se puede volver a abrir
   cuantas veces se quiera, para repasar.

   El bloqueo **no es solo de pantalla**. El servidor rechaza entrar al módulo por su URL, presentar
   su examen, y servir su video o sus páginas; y `/api/authorize`, por donde Caddy pregunta antes de
   entregar un video en producción, aplica la misma regla. Si se quitara únicamente el botón,
   bastaría conocer la URL.
3. **Contenido.** Si es video, se reproduce sin permitir adelantar: al saltar, la barra vuelve al
   punto ya alcanzado. Si es documento, el PDF o PPTX se muestra **página por página como imagen**,
   con un tiempo mínimo de lectura por página.
4. **Examen bloqueado.** El botón solo se habilita cuando el material está completo (95 % del video
   o la última página del documento). El bloqueo también se valida en el servidor: entrar a la URL
   del examen a mano no funciona.
5. **Certificado.** Al aprobar se genera el PDF y se envía al correo del usuario **con copia al
   correo del administrador**. También queda disponible para descarga.

### Cómo están ordenadas las pantallas
Las pantallas crecieron hasta tener demasiadas opciones a la vista al mismo tiempo. El criterio
ahora es: **abierto lo que se mira a diario, plegado lo que se usa de vez en cuando.**

- Los formularios de alta (*Add user*, *Create course*, *Create exam*, *Assign training*, *Add
  module*) son paneles plegados. La lista, que es a lo que uno entra, queda arriba.
- *Settings* es un índice de siete paneles; cada uno guarda su propio botón de *Save settings*.
- En la pantalla de un curso quedan abiertos los módulos; instructores, opiniones y los datos del
  certificado se abren solo si se necesitan.
- Las acciones de cada material y de cada módulo (renombrar, reemplazar, eliminar) viven en un menú
  **Options ▾**. Lo que se usa todos los días —*Edit exam*, *Add material*— sigue a la vista.
- **Reordenar se quedó con las flechas ↑ ↓**, no entró al menú. Mover algo de sitio es una acción
  repetitiva y visual: dentro de un desplegable cuesta dos clics por cada movimiento y se pierde de
  vista el orden que se está armando. La primera flecha hacia arriba y la última hacia abajo salen
  deshabilitadas.

La **barra lateral se queda quieta** mientras se baja por el contenido, con el nombre de la persona
y *Sign out* siempre abajo a la vista. Es `position: sticky`, no `fixed`, para que siga ocupando su
ancho en el layout y el contenido no necesite un margen de compensación. Si la pantalla es tan baja
que el menú no cabe, se desplaza **solo el menú**: la marca arriba y la sesión abajo no se mueven,
porque cortar el botón de salir por falta de alto sería peor que el problema que se quiso resolver.
En pantalla angosta la barra pasa a ser una franja arriba, también pegada.

Todo esto son elementos `<details>` del navegador: funcionan sin JavaScript, se pueden buscar con
Ctrl+F y el teclado los abre con Enter. El JavaScript solo agrega dos comodidades: cerrar un menú
al hacer clic fuera, y abrir el panel que contenga un campo inválido para que *Save* nunca falle en
silencio.

### Cursos y módulos
Un curso es un contenedor: se crea primero y luego se le agregan los módulos que haga falta. Cada
módulo tiene su propio material (video, PDF o PPTX) y su propio examen. El curso se aprueba, y el
certificado se emite, solo cuando **todos** los módulos están aprobados. La nota del certificado es
el promedio de la mejor nota de cada módulo.

### Varios materiales en un módulo
Un módulo puede llevar **los materiales que haga falta**: una presentación y un video, por ejemplo.
Se recorren en el orden definido, y el examen no se desbloquea hasta que la persona terminó
**todos**. El avance se guarda por material (`avance_contenidos`) y el del módulo es el promedio.

Desde el curso, cada material se reordena con ↑↓, se renombra, se **reemplaza** por otro archivo
y se quita. Reemplazar conserva su posición y su nombre, y reinicia el avance de quien ya lo había
recorrido, porque lo que vio ya no es lo que hay. Si el archivo nuevo no se puede procesar, el
material se queda como estaba. Un módulo no puede quedarse sin ninguno.

Del lado del aprendiz, al terminar un material aparece el botón para pasar al siguiente —el próximo
material, el próximo módulo o el cierre del curso, según corresponda— sin tener que recargar. El
examen, en cambio, solo se abre cuando están **todos** los materiales del módulo. Al agregar material nuevo a un módulo que alguien ya había terminado, ese
módulo vuelve a quedar incompleto para esa persona: el contenido que vio ya no es todo el contenido.

### Preview del curso
El botón **Preview as a learner**, en el curso, lo muestra tal como lo verá el aprendiz: los
módulos en orden, cada material con su visor y el banco de preguntas de cada examen. No registra
avance, no cuenta intentos y no emite certificados, así que revisar un curso no ensucia los
reportes. En el preview se puede saltar entre páginas libremente; el aprendiz no.

Un módulo puede llevar examen o no (ver más abajo). Dentro del curso, los módulos se reordenan con
las flechas ↑↓ y cada examen viaja con su módulo: al mover el módulo se mueve también su examen. El botón **Edit module** cambia el título, la
descripción y, si hace falta, reemplaza el material; al reemplazarlo se reinicia el avance de quienes
ya lo habían recorrido, porque el contenido que vieron ya no es el mismo.

### Cómo se cuenta el avance
Un video se da por visto al 95% y un documento en su última página. En cuanto un material queda
dado por visto, su avance marca **100%**, no el porcentaje crudo: si no, quien terminaba un video
se quedaba con el curso en 99% para siempre. Lo mismo con el módulo y con el curso: terminado es
100. Al actualizar, los registros que arrastraban ese decimal se corrigen solos.

«Content progress» mide el material, no los exámenes: un curso puede estar al 100% de contenido y
seguir sin aprobarse porque falta presentar un examen.

### Vigencia y cursos de una sola vez
Al crear o editar un curso se indica cada cuántos meses vence el certificado. La casilla
**One-time course** bloquea ese campo: el curso se hace una vez, el certificado no lleva fecha de
vencimiento y nunca aparece en el control de vencimientos de **Certificates**, que marca en rojo lo
que ya caducó y tiene un filtro **Expired only**.

### Cuándo se pinta de rojo un curso en la lista
En **Courses** una fila se marca en rojo solo cuando el curso **no se puede tomar**:

- no tiene módulos,
- algún módulo no tiene material cargado,
- o algún módulo tiene un examen asignado que todavía no tiene preguntas.

**Un módulo sin examen no es un problema** y no pinta nada: el examen es opcional por diseño, y
marcar el curso en rojo por eso convertía la lista en un semáforo que nadie podía apagar. La
columna *Exams* ahora informa, en neutro, cuántos módulos llevan examen.

### Reiniciar a alguien anula su certificado
Cuando se reinicia el progreso de una persona que ya había terminado el curso (**Options → Reset
their progress**), el certificado que tenía **se anula**: deja de valer desde ese momento.

- La persona deja de verlo en su panel, en la página del curso y en *My account*, y tampoco lo
  puede bajar con el enlace que hubiera guardado (el servidor responde 410).
- La fila **no se borra**. Sigue en la ficha de la persona, rotulada *Voided* con la fecha y el
  nombre de quien la anuló, y en **Certificates** bajo el filtro **Voided only**. Un certificado
  anulado no se puede reenviar por correo.
- Queda una entrada en el *Activity log*: "voided the certificate of …".
- Cuando la persona vuelve a terminar el curso se emite **uno nuevo, con código nuevo**. El anulado
  se queda como estaba.

El razonamiento: dejar el certificado viejo a la vista mientras la persona repite la capacitación
le dice que ya cumplió, que es justo lo contrario de reiniciarla. Y borrarlo perdería el hecho de
que se emitió. Anularlo conserva las dos cosas: el registro y la verdad sobre su validez.

### Descargar el material de un curso
En el detalle del curso, cada material tiene **Options → Download file**. Entrega el archivo tal
como se subió, con su nombre original. Solo quien puede editar el curso: el material es de la
empresa, pero no es público. Cada descarga queda en el *Activity log*.

**Ojo con el material anterior a noviembre de 2026.** Hasta entonces, al subir un documento se
renderizaban sus páginas y **el archivo fuente se borraba**: para mostrarlo no hacía falta, pero
con él se iba la única copia de lo que alguien había subido. Ahora se conserva. Para los
documentos viejos no hay fuente que entregar, así que la descarga arma un PDF con las páginas
guardadas y lo dice al bajarlo: es el material completo y legible, pero no es el archivo original,
que se perdió. Los videos nunca tuvieron ese problema — su archivo siempre se guardó entero.

### Cómo se llama el archivo del certificado
En disco el PDF se llama por su código —`ALR-2026-A1B2C3.pdf`— porque el código es el
identificador: lo usan el buscador de certificados y el script de recuperación, y no puede
cambiar. Pero lo que la persona descarga, y lo que llega adjunto al correo, se llama
`Certificate-James-Carter-ALR-2026-A1B2C3.pdf`: el nombre delante, el código detrás.

El nombre se pasa a ASCII (José → Jose, Peñaranda → Penaranda) a propósito. Las tildes y las eñes
sobreviven mal a algunos clientes de correo y a algunos sistemas de archivos, y un certificado que
llega con el nombre roto parece un documento adulterado.

### Rehacer un certificado con la plantilla actual
Un certificado se dibuja cuando se emite, y el PDF se queda tal cual. Si después cambias la
plantilla, la firma o el logo, **los ya emitidos no se enteran**. Es lo correcto por defecto: un
certificado de hace dos años no debería cambiar solo porque la empresa rediseñó el papel.

Cuando lo que hubo fue un **error de configuración**, se rehacen:

- **Uno:** entra a su vista previa (**Preview**) y pulsa *Rebuild with current template*.
- **Todos los que están mal:** en **Certificates**, filtra por curso o por persona hasta que la
  lista sea exactamente lo que quieres rehacer, y abre *Rebuild these with the current template*.
  Rehace lo que está en pantalla y nada más. Unos 30 ms por certificado: doscientos tardan seis
  segundos.

**Lo que el certificado dice no cambia.** La persona, el curso, la nota, el código y las fechas
salen de la fila guardada, no de lo que haya hoy. Lo único que se renueva es la presentación:
plantilla, firma, nombre y logo de la organización. Y el PDF conserva su nombre de archivo, así
que los enlaces que alguien tuviera guardados siguen sirviendo.

No se rehacen **los anulados** —no tiene sentido redibujar algo que ya no vale— ni los de un
**curso borrado**: sin curso no hay firma, y devolverlo sin firmar sería peor que dejar el PDF que
la persona ya tiene. En los dos casos la pantalla lo dice en vez de fallar en silencio.

Cada regenerado queda en el *Activity log*.

### Ver qué contestó alguien en un examen
Cuando alguien pierde, lo primero que se pregunta es qué contestó. La nota sale enlazada en tres
sitios —**People assigned** dentro del curso, la ficha de la persona, y *Options → See exam
answers* en Assignments— y lleva a la revisión completa: cada intento, con su enunciado, todas las
opciones, cuál eligió y cuál era la correcta, incluidas las que dejó en blanco.

**Sirve también para exámenes presentados antes de que existiera esta pantalla.** La plataforma
guarda las respuestas desde el principio, en `intentos.respuestas`.

Dos cosas que conviene entender al leerla:

- Solo se listan **las preguntas que a esa persona le tocaron**. Cada intento saca sus preguntas
  del banco del examen, así que dos intentos del mismo examen no son las mismas preguntas.
- Lo que se guardó el día del examen es `{pregunta: opción elegida}`, nada más. El enunciado y
  cuál es la correcta se leen **hoy**. Por eso, si alguien editó el examen después, la pantalla
  recalcula y **avisa**: lo que la persona eligió es un hecho registrado, pero el veredicto de
  cada pregunta se juzga contra el examen actual, y la nota que vale sigue siendo la del día.
  Una pregunta borrada se marca como tal en vez de desaparecer.

Leer las respuestas de alguien es mirar un dato personal suyo, así que **queda registrado quién lo
hizo** en el *Activity log*. Solo el administrador y el instructor que puede editar ese curso.

### Reiniciar un curso guarda la vuelta anterior
Cuando alguien presenta el examen y lo pierde, lo normal es reiniciarle el curso para que lo vuelva
a hacer. **Eso no puede significar que lo anterior no ocurrió.** Antes sí lo significaba: el
reinicio borraba los intentos del examen, la asignación volvía a *Not started* y de alguien que
presentó tres veces y perdió no quedaba rastro en ninguna parte.

Ahora cada asignación lleva un número de **vuelta** (`ciclo`). Al reiniciar:

- La vuelta que se cierra se guarda en `historial_asignaciones` con **cómo terminó**, el avance que
  llevaba, su **mejor nota**, cuántas veces presentó, las fechas y **quién la reinició**.
- Los intentos del examen **no se borran**: se quedan marcados con el número de vuelta viejo. La
  persona empieza limpia —su nota, sus reintentos y su avance son los de la vuelta nueva— pero el
  examen que perdió sigue escrito.
- El certificado vigente se anula, como antes.

Eso se ve en dos sitios, debajo del nombre del curso o de la persona:

> *Round 1: Not passed · best 58/100 · 2 exam attempts · reset Nov/30/2026 by Training Administrator*

En la **ficha de la persona** y en **People assigned**, dentro del curso. Y sobrevive al borrado del
curso, igual que los certificados: la fila conserva el título que tenía ese día.

### Ver quién tiene un curso, desde el curso
**En la lista de cursos**, el título es un enlace: se pulsa y se entra. La columna *Training
status* resume la capacitación de la gente sin necesidad de entrar — una barra de avance, el
reparto (`4 assigned · 1 done · 1 started · 1 pending`) y, cuando los hay, los avisos de
`1 not passed` y `⚠ 1 overdue`, que es lo que hay que atender.

**Dentro del curso**, la sección **People assigned** es lo segundo que se ve, abierta de entrada:
quién lo tiene, su estado, su avance, su nota, la fecha límite, su certificado y el botón de
reiniciar. Es la misma información que hay en *Assignments* filtrando por curso, pero puesta donde
el instructor ya está.

### Quién terminó y no pasó se ve en rojo
Un *Not passed* se resalta en rojo claro en **Assignments** y en la ficha de la persona, y la
cabecera de cada curso lleva la cuenta (`2 not passed`) para que se vea **sin abrir el grupo**.

Es rojo igual que un vencido, pero con la barra entera del lado izquierdo, porque no son lo mismo:
al que va tarde todavía le queda hacerlo; este ya lo hizo y perdió, y necesita una decisión.

### Anular y borrar: no son lo mismo
Son dos cosas distintas y conviene no confundirlas.

**Anular** dice *«esto ya no vale»* y conserva la fila. Pasa solo al reiniciarle el progreso a
alguien. El certificado se queda, rotulado *Voided*, con fecha y con el nombre de quien lo anuló.

**Borrar** (**Certificates → Delete**, o el mismo botón en la ficha de la persona) es para lo
otro: la fila que nunca debió existir. Se va la fila **y el PDF**. Solo el administrador puede;
el instructor ve la ficha pero no el botón.

De dónde sale la "basura": cada vez que reinicias el progreso de alguien que ya había terminado,
su certificado se anula y al volver a aprobar se emite **uno nuevo**. Tres vueltas dejan dos
anulados y un vigente apilados en su ficha. Para dejar uno solo, filtra **Voided only** en
**Certificates** y borra los anulados.

Lo que no se pierde: cada borrado deja un renglón en el *Activity log* con el código, el curso,
la nota, la fecha de emisión y si estaba anulado o vigente. La fila desaparece; lo que decía, no.

Y el script de recuperación **no deshace un borrado deliberado**: si encuentra un PDF suyo en
disco, lo reconoce por ese renglón y lo deja en paz.

### Borrar un curso NO borra sus certificados
Borrar un curso elimina sus módulos, su material y sus asignaciones. **Los certificados ya
emitidos se quedan.** Un certificado no es parte del material: es la constancia de que alguien
aprobó esa capacitación, y que un instructor retire el curso dos años después no deshace el hecho.

- El certificado sigue en **Certificates**, en la ficha de la persona y en su *My account*,
  rotulado *course deleted*, y se sigue pudiendo descargar y previsualizar.
- Al emitirlo se guarda una **copia del título del curso y de su vigencia** dentro de la propia
  fila. Por eso el certificado sigue diciendo lo que decía el día que se emitió aunque después el
  curso se borre **o se renombre**.
- La búsqueda por nombre de curso en **Certificates** también mira ese título guardado.
- Si el PDF llegara a faltar, se regenera con los datos guardados. Sale sin firma: la firma
  pertenece al curso, y un curso que ya no existe no puede seguir firmando. El PDF original que la
  persona descargó el día que aprobó conserva la suya.
- Antes de borrar, la lista de cursos dice cuántos certificados hay emitidos, y el borrado queda
  registrado en el *Activity log* con esa cuenta.

Los certificados sí desaparecen al **borrar a la persona** (*Users → Delete*), y ahí es
deliberado: esa opción existe para eliminar a alguien del sistema, y lo avisa.

### Recuperar certificados de una versión anterior
Las versiones anteriores a noviembre de 2026 **sí** borraban los certificados junto con el curso.
El PDF nunca se tocó —vive en `data/certificados/`, no en la carpeta del curso—, así que lo que se
perdió fue la fila, y se puede reconstruir desde la bitácora:

```bash
docker compose exec -T app python recuperar_certificados.py            # solo informa
docker compose exec -T app python recuperar_certificados.py --aplicar  # crea las filas
```

Busca los PDF que no tienen fila, los cruza con el registro `curso.terminar` del *Activity log*
—que guarda quién, qué curso, qué nota y con qué código— y los devuelve al historial. Si el curso
sigue existiendo los vuelve a enlazar; si no, quedan con el título que la bitácora guardó.
Ejecutarlo dos veces no duplica nada.

### Exámenes: opcionales y reutilizables
Un examen **existe por su cuenta**, con su propio banco de preguntas, y se gestiona en la pantalla
**Exams**. Desde ahí se crea, se carga el banco y se ve en qué módulos se está usando.

Al crear o editar un módulo, el campo **Exam** ofrece tres caminos:

- **Sin examen**: recorrer el contenido completo basta para aprobar el módulo. Si ningún módulo del
  curso tiene examen, al terminar el material el curso queda aprobado y el certificado se emite con
  nota 100.
- **Crear uno nuevo** para ese módulo.
- **Reutilizar uno existente**: el mismo examen puede usarse en varios módulos, incluso de cursos
  distintos. Comparten el banco de preguntas, así que editarlo los actualiza a todos; la pantalla
  avisa cuando un examen está compartido.

#### Editar una pregunta
*Edit* abre el enunciado **y las cuatro casillas de opciones**, con un botón redondo para marcar
cuál es la correcta. Se puede reescribir cualquier opción, cambiar la respuesta correcta, añadir
una en una casilla libre, o **vaciar el texto de una para eliminarla** (tienen que quedar al menos
dos, y la marcada como correcta no puede estar vacía).

Lo que ocurre por debajo importa: las opciones que se quedan **se modifican en su sitio,
conservando su id**. Borrarlas todas y recrearlas sería más corto de programar, pero cada intento
ya presentado guarda en `intentos.respuestas` el id de la opción que marcó la persona; con ids
nuevos, ese registro apuntaría a filas que ya no existen y se perdería la prueba de qué contestó
cada quien.

Cambiar la respuesta correcta **no recalcula las notas ya puestas** —la pantalla lo advierte— y
queda anotado en el *Activity log* con la nueva respuesta, porque alterar el criterio de un examen
ya presentado es justo lo que una auditoría necesita poder rastrear.

Borrar un módulo ya **no** borra su examen, y un examen que esté en uso no se puede borrar: primero
hay que desengancharlo de los módulos que lo usan.

En la configuración de cada examen se define cuántas preguntas ve la persona en cada intento
(0 = todas) y si se mezclan. Con la mezcla activa, cada intento saca preguntas distintas y en
distinto orden, y las opciones también se barajan sin perder cuál es la correcta. Las preguntas del
banco se reordenan con ↑↓ y su enunciado se puede corregir sin volver a crearlas.

### Certificado firmado o sin firma
Cada curso define qué tipo de certificado emite, y de ahí salen las dos plantillas base:

- **Sin firma**: no lleva bloque de firma. El sello queda centrado y el pie aclara que se emitió
  electrónicamente y no requiere firma.
- **Firmado**: se pide el nombre, el cargo y la imagen de la firma de quien firma. La imagen se
  recorta y se optimiza al subirla (PNG con fondo transparente es lo que mejor queda) y se imprime
  sobre la línea de firma.

El firmante configurado en **Settings** quedó como respaldo: solo se usa si un curso firmado dejó
esos campos en blanco.

El certificado ya **no imprime el número de documento ni la duración del curso**. El campo `horas`
se sigue guardando en la base por si más adelante lo exige la regulación.

Al pie, los dos diseños llevan una sola línea fija (`certificados.PIE_CERTIFICADO`):

> Official Electronic Certificate | Issued by Alerion Academy. Authenticity and completion records
> are maintained digitally within the Alerion LMS.

No se imprimen ni la fecha de emisión, ni la vigencia, ni la leyenda de verificación: el código
único ya va dentro del sello, y la fecha de ejecución aparece en el cuerpo del certificado.

### Plantilla del certificado
En **Settings → Certificate design** se puede seguir usando el diseño incluido o subir la plantilla
aprobada por la empresa en Word, PowerPoint u ODF. La plataforma reemplaza los marcadores
(`{{NAME}}`, `{{COURSE}}`, `{{DATE}}`, `{{SCORE}}`, `{{CODE}}` y demás; `{{DATE}}` es la
fecha de ejecución del curso en formato mm/dd/yyyy, y `{{SIGNER}}` queda en blanco si el curso
emite certificado sin firma) y la convierte a PDF con
LibreOffice. El botón **Download a sample** genera un certificado de prueba para revisar el resultado
antes de usarlo. Si la plantilla falla, el sistema vuelve solo al diseño incluido para no dejar a
nadie sin certificado.

### Importación de registros anteriores
**Import records** carga capacitaciones hechas antes de la plataforma. Se puede importar de a uno,
adjuntando el PDF del certificado original, o en bloque con un CSV (`email,course,date,score,code`).
Los registros importados cuentan en el training summary igual que los ejecutados en la plataforma.

### Identidad visual
Los archivos de marca están en `static/img/`: `logo.png` (barra lateral y pantalla de ingreso),
`mark.png` (marca de agua), `certificate_logo.png` y `certificate_mark.png` (certificado) y
`favicon.png`. Los colores viven en el bloque de variables al inicio de `static/css/app.css` y se
repiten como `NAVY` y `GOLD` en `certificados.py`.

### Quién puede editar un curso
Además de quien lo creó, se pueden agregar **otros instructores** desde el propio curso, en *Who
can edit this course*. Quedan guardados en `curso_instructores` y pueden editarlo y asignarlo igual
que el dueño. El dueño no se puede quitar.

Cada curso guarda **cuándo se modificó por última vez y quién lo hizo**, y eso se ve en la lista de
cursos y en el encabezado del curso.

### Encuesta de satisfacción
Al terminar un curso, la persona ve una encuesta de una a cinco estrellas con un comentario
opcional. Cada respuesta se le manda por correo al instructor del curso (y a los instructores
adicionales, y al administrador), y se acumula en el propio curso, con el promedio.

### Bitácora
**Activity log**, solo para el administrador, registra **todo lo que hacen los tres roles**: quién,
qué y cuándo. Se agrupa por día y se filtra por texto, por persona o por tipo de actividad.

**No guarda la dirección de red de nadie.** Para auditar basta con saber quién hizo qué; rastrear
desde dónde se conecta cada empleado es otra cosa. La columna `bitacora.ip` existió en una versión
anterior: al actualizar se vacía sola y no se vuelve a escribir.

Qué queda registrado:

- **Aprendices**: entrar y salir, empezar un curso, terminar cada material, presentar un examen
  (con la nota y si pasó), terminar el curso, responder la encuesta y cambiar su contraseña.
- **Instructores y administradores**: crear y editar cursos, módulos y materiales, reordenarlos,
  crear y editar exámenes y preguntas, asignar y desmatricular, reiniciar la capacitación de
  alguien, dar o quitar acceso a un curso, crear y editar usuarios, importar registros, cambiar la
  configuración y reenviar certificados.
- **Intentos fallidos de ingreso**, con el correo que se usó. Es lo primero que se mira si alguien
  reporta que no puede entrar o si hay algo raro.

Para que no se escape nada, `app.py` tiene una red de seguridad: cualquier petición que cambie
datos y no haya dejado su propia entrada, deja una genérica con el nombre de la ruta. Los avisos de
avance del visor (que llegan cada pocos segundos mientras alguien ve un video) están excluidos a
propósito: inundarían el registro y ya quedan resumidos en *empezó el curso* y *terminó el
material*.

El nombre de quien actuó se guarda como copia, para que el registro siga siendo legible aunque
después se borre esa cuenta. Los intentos fallidos de ingreso guardan el correo que se escribió,
que es el dato que sirve para resolver el problema.

### Ficha de una persona
Al hacer clic en un nombre, en **Users** o en **Assignments**, se abre su ficha: estadísticas
(cursos asignados, completados, pendientes, vencidos, cumplimiento, nota promedio, horas y
certificados), la lista de lo que tiene asignado con su estado, y sus certificados. Desde ahí, y
desde Assignments, se puede **previsualizar el certificado** (con descargar y cancelar),
**reiniciar** el curso de esa persona para que empiece de cero, y **desmatricularla**.

### Vista de administrador
Un instructor ve estas mismas pantallas, pero limitadas a sus cursos, y sin Usuarios, Importación,
Certificados, Bitácora ni Configuración.

- **Panel**: indicadores, sus propios cursos pendientes, vencidos y últimos certificados.
- **Usuarios**: crear, editar, cambiar contraseña, activar/desactivar y eliminar. Se elige el rol
  entre Learner, Instructor y Admin.
- **Cursos**: crear subiendo el material (video, PDF, PPTX, ODP), editar, ocultar y eliminar,
  con el tipo de certificado y la vigencia del curso.
- **Asignar cursos**: varios cursos a varias personas de una vez, eligiendo con casillas y buscador
  (sin Ctrl+clic), con fecha límite y aviso por correo. Lo asignado se agrupa por curso, con las
  fechas de asignación, vencimiento y ejecución de cada persona, y lo vencido marcado en rojo.
- **Exámenes**: biblioteca de exámenes reutilizables, con puntaje mínimo, intentos, preguntas por
  intento y banco de preguntas de selección única.
- **Resumen de capacitaciones**: todo lo asignado con filtros; lo pendiente aparece en rojo pastel
  y lo aprobado en blanco.
- **Certificados**: buscador por persona (nombre o correo) y por curso, con la fecha de vencimiento
  de cada uno, descarga del PDF y reenvío por correo.
- **Configuración**: datos que salen en el certificado y servidor SMTP.

---

## 3. Correo

### Los cuatro correos que salen solos

| Correo | Cuándo sale | Qué lleva |
|---|---|---|
| **Bienvenida** | Al crear la cuenta en **Users** | Usuario, contraseña temporal y los pasos para cambiarla |
| **Curso asignado** | Al asignar en **Assignments** | Qué cursos, la fecha límite y el enlace directo a la plataforma |
| **Vencidos** | Una vez al día, por cron | Todo lo que la persona tiene pasado de fecha, en un solo correo |
| **Certificado** | Al aprobar un curso | El PDF adjunto, con copia al administrador |

Los tres primeros se encienden y apagan en **Settings → Automatic emails**. Los dos primeros además
traen una casilla en su propio formulario, por si en un caso puntual no quieres avisar.

Todos los enlaces salen de **Settings → Platform address**. Si ese campo está mal, los correos
llegan con enlaces rotos: tiene que ser la dirección pública, con `https://`. De ahí sale también
el logo de la cabecera, que se sirve de `/static/img/email-logo.png`.

### Cómo se ven

Cada correo va en dos versiones dentro del mismo envío: HTML con la identidad de Alerion
—cabecera azul con el logo, botón dorado hacia la plataforma— y texto plano. El cliente de correo
muestra la que sepa dibujar. Las dos importan: quien lea en texto plano no se queda sin el
contenido, y los filtros de spam penalizan los correos que solo traen HTML.

El HTML está escrito con tablas y con el estilo en el atributo `style` de cada etiqueta. Es feo de
leer y es a propósito: Outlook de escritorio dibuja con el motor de Word, que no entiende hojas de
estilo externas ni nada moderno. Lo único fuera de línea es una consulta de medios que, en
pantallas angostas, pone la etiqueta de cada dato encima del valor en lugar de al lado.

Para cambiar los colores, están arriba de la sección de presentación en `mailer.py` (`TINTA`,
`ORO`). Para cambiar el logo, reemplaza `static/img/email-logo.png` por uno de unos 460 px de
ancho, blanco sobre fondo transparente, porque va sobre la cabecera azul.

### La contraseña que pone un administrador es prestada

Cada vez que un administrador crea una cuenta, reinicia una contraseña o corre el envío de
lanzamiento, la clave queda marcada (`usuarios.debe_cambiar_clave`). Quien entra con ella no ve
la plataforma: ve una sola pantalla pidiéndole que ponga la suya, y hasta que lo haga cualquier
otra dirección lo devuelve ahí.

Una clave temporal que nadie cambia deja de ser temporal. Y mientras siga viva, cualquiera con
ese correo delante —reenviado, impreso, abierto en una pantalla compartida— puede entrar como
su dueño, hacerle el curso y presentarle el examen. En una plataforma cuyo producto es un
certificado emitido a nombre de alguien, eso vacía la evidencia: el papel diría que esa persona
hizo la capacitación cuando la hizo otra.

Tres detalles que hacen que la regla aguante:

- **El guardia es global** (`auth.exigir_clave_propia`, montado como `before_request`), no una
  comprobación pegada en cada vista. Una pantalla nueva que alguien añada el año que viene
  queda protegida sin que haya que acordarse de esto, que es la única forma de que una regla
  así sobreviva al paso del tiempo.
- **No vale poner la misma de nuevo.** Sin esa comprobación, «cambiar» la temporal por sí misma
  limpiaría la marca sin cambiar nada, que es la forma más fácil de saltarse la pantalla.
- **Es una pantalla aparte**, con el marco del ingreso y no el de la plataforma: aquí no hay
  nada más que hacer, y enseñar el menú completo invita a intentarlo y chocar una y otra vez.

A quien ya tiene su propia contraseña no se le exige nada: la marca solo la pone un
administrador, y cambiarla la limpia.

### El día del lanzamiento: escribirle a todo el mundo

`lanzamiento.py` manda el correo de bienvenida a todo el personal.

```bash
docker compose exec -T app python lanzamiento.py --probar     # a quién le escribiría
docker compose exec    app python lanzamiento.py --enviar     # de verdad (pide confirmar)
```

**Lo primero, porque cambia lo que el script puede hacer: las contraseñas no se pueden leer.**
La plataforma guarda un hash, no la clave — por eso ni un administrador ni quien tenga el
servidor pueden ver la contraseña de nadie. Así que «mandarle a cada quien su usuario y su
contraseña» no es consultar un dato: es **poner una contraseña nueva** y mandar esa.

De ahí la regla principal:

> Por defecto **no se le toca la contraseña a quien ya entró alguna vez.**

Quien ya entró puso su propia clave. Reiniciársela el día del lanzamiento echaría de su cuenta
justo a la gente que más ha ayudado a montar esto, empezando por los administradores. A esas
personas les llega una bienvenida **sin contraseña**, que les dice que la suya sigue sirviendo.
Con `--reiniciar-a-todos` se fuerza lo contrario, y el script lo avisa en grande antes.

Lo demás que hace y por qué:

- **Pausa de un segundo entre correos.** Doscientos mensajes idénticos saliendo del mismo
  dominio en diez segundos es el patrón que los filtros leen como spam, y el precio de
  equivocarse es que el dominio quede marcado el día del estreno. Doscientas personas son unos
  tres minutos y medio.
- **Se puede correr dos veces.** Lleva registro en la bitácora de a quién ya le escribió y lo
  salta. Si se cae la red a mitad, se relanza y sigue donde iba. Los que fallaron no quedan
  marcados, así que se reintentan solos.
- **Pide escribir `ENVIAR` a mano.** Cambia contraseñas reales y le escribe a toda la empresa;
  un Enter de más no puede bastar. Sin terminal donde confirmar, se cancela.
- **Contraseñas que se pueden dictar por teléfono:** diez caracteres, sin `O`/`0` ni `l`/`1`/`I`.
  La mitad de las llamadas a soporte el día de un lanzamiento son por una clave mal leída.
- `--solo correo@...` para ensayar con uno mismo antes, y `--incluir-admins` para que también
  entren instructores y administradores (por defecto solo va el personal).

Para que esto funcione hizo falta un dato que no existía: `usuarios.ultimo_ingreso`, que se
escribe en cada ingreso y se rellenó de la bitácora al migrar. La bitácora ya anotaba los
ingresos, pero preguntarle «¿esta persona ha entrado alguna vez?» obliga a recorrerla entera por
cada usuario, y es justo la pregunta que hay que hacer antes de reiniciarle la clave a nadie.

### Recorrer el registro de correos

**Settings → Recent emails** enseña 100 por página, y el selector **Per page** ofrece 25, 50, 100
o 250. Enseñaba los últimos 25 y punto: con doscientas personas asignadas, un solo lunes de
recordatorios se come esa ventana entera y el correo de la semana pasada deja de existir para la
pantalla, justo cuando alguien pregunta por él.

El tamaño sale de una lista cerrada y no del parámetro tal cual, para que nadie pida cien mil
filas de un tirón. Pedir una página que no existe devuelve la última, no una pantalla en blanco:
una tabla vacía sin explicación parece un error del sistema.

Los pasos de página son enlaces y el selector un formulario GET, sin JavaScript, así que la
dirección se puede recargar o compartir y sigue enseñando lo mismo. Al reenviar un correo se
vuelve a la misma página, no a la primera.

### Avisarle a un tercero de que ya se le escribió a alguien

En **Settings → Recent emails**, cada fila tiene **Forward**. El caso real es el jefe: quiere
saber que el recordatorio ya salió, para que quede claro que la pelota está en la cancha de su
gente y no en la de la plataforma.

**No reenvía el original tal cual, y es deliberado.** El aviso de curso vencido está escrito en
segunda persona —«tienes capacitación vencida», con un botón a *tu* plataforma—. Reenviado tal
cual, el jefe cree que el atrasado es él, y el mensaje consigue lo contrario de lo que busca.

Así que va dentro de un sobre: arriba, quién recibió qué, cuándo y con qué resultado; una nota
opcional de quien reenvía; y debajo el texto original citado, con barra lateral y en
monoespaciado, para que se lea como algo que se le escribió a otra persona. El asunto empieza por
`FYI ·` y termina en «sent to <dirección>», de modo que se entiende sin abrirlo.

Debajo va **«Where X stands today»**: la capacitación que esa persona tiene ahora mismo, con su
estado y su fecha. Se calcula al reenviar, no se copia del correo viejo, y es lo que al jefe de
verdad le sirve: las palabras exactas del aviso le importan menos que saber qué le debe su
gente. Por eso un aviso de hace un mes —o uno anterior a que se guardara el texto— sigue
llegando útil. Se corta en doce cursos; un correo con cuarenta renglones no lo lee nadie, y
Gmail recorta lo que pase de 102 KB.

**Los reenvíos no son filas del registro**, se anotan sobre el correo del que hablan y se ven
colgando de él. Como filas tenían dos defectos: un reenvío a tres personas metía tres líneas en
un registro que ya crece solo —doscientas personas asignadas son doscientos correos cada lunes—,
y como el reenvío era a su vez una fila, se podía reenviar otra vez, apilando `FYI · FYI · …` en
el asunto hasta volverlo ilegible. Anotados, el registro sigue siendo lo que dice ser: lo que se
le mandó a cada persona, con quién más se enteró colgando de ahí. Si un reenvío falla, la
anotación lo dice en rojo con el motivo.

Se puede poner más de un destinatario, separados por comas, punto y coma o espacios —la gente
copia las listas de donde sea y rechazarlas por el separador es pedirle al administrador que
adivine el formato—. Las direcciones se revisan **antes** de mandar nada: si una está mal, no
sale ninguna. El reenvío queda en la bitácora (`forwarded a notification sent to`) con la lista
de a quiénes fue.

#### El registro ahora guarda qué decía el correo

Para poder citar el original hizo falta guardarlo: `correos` tiene una columna `cuerpo_texto` con
la versión en texto de cada envío. Cuesta unos kilobytes por correo y resuelve dos preguntas que
antes no tenían respuesta: «¿qué decía exactamente el aviso que le llegó?» —en una auditoría eso
es prueba, no anécdota— y poder reenviar lo que alguien recibió sin reconstruirlo de memoria.

Se guarda el texto y no el HTML a propósito: es la versión que se puede citar dentro de otro
mensaje sin arrastrar estilos ajenos, y el HTML sería el triple de peso para enseñar lo mismo.

Los correos **anteriores** a este cambio no tienen cuerpo. Se pueden reenviar igual, y tanto la
pantalla como el mensaje lo dicen en vez de disimularlo: van solo los datos del envío.

### El curso: Overview y Settings

El detalle del curso son dos pestañas, porque son dos trabajos distintos. Antes era una sola
pantalla con módulos, gente, permisos, vigencia, certificado y opiniones apilados, y había que
bajar por media pantalla de formularios para llegar a una lista de personas, o al revés.

**Overview** responde «¿cómo va este curso?»: la tasa de terminación y el reparto de los cuatro
estados, el anillo de progreso, la actividad de las últimas doce semanas, la lista de quién lo
tiene con su avance y su certificado, y las opiniones de quienes lo terminaron.

**Settings** responde «¿cómo está armado?»: módulos y material, exámenes, quién puede editarlo,
vigencia y certificado.

El anillo y las barras son SVG escrito a mano, sin librería de gráficos: son dos figuras, y
traer 300 KB de JavaScript para dibujarlas costaría más en carga que lo que aportan. Los tramos
del anillo se calculan en Python y no en la plantilla porque es aritmética sobre la longitud de
un arco, y un número mal redondeado deja una rayita blanca entre dos tramos sin que se sepa por
qué.

#### Filtrar la lista de personas

Dentro de **People assigned** hay un filtro: texto libre (nombre, correo, cargo o código de
certificado), estado, certificado —tiene, no tiene, caduca en 30 días, ya caducado— y un rango
de fechas límite.

Va **por la dirección y no por JavaScript**, así que el resultado se puede recargar, guardar en
favoritos o pasarle a alguien: «mira, estos cinco» es un enlace y no una lista de nombres
copiada a mano en un chat.

Se filtra sobre las filas ya cargadas, no con otra consulta: un curso son decenas o cientos de
personas, no millones, y repetir el SQL con cinco condiciones opcionales duplicaría la lógica
de estados que ya existe, con el riesgo de que las dos dejen de coincidir.

**El panel de arriba no se filtra.** Sigue contando el curso entero, y cuando hay un filtro
puesto la pantalla lo dice. Si el anillo cambiara con el filtro dejaría de responder «¿cómo va
el curso?» para responder «¿cómo va lo que estoy mirando?», que es otra pregunta y se presta a
leer un 100% donde hay un 25%.

### Sacar los datos de la plataforma

Dos descargas, las dos en Overview, y la general también en Training summary.

**Los certificados en un ZIP**, por dos caminos: todos los de un curso (en su Overview) y el
expediente completo de una persona (en su ficha). Son la misma entrega mirada desde dos lados
—por curso sirve para una migración, por persona para lo que de verdad pasa en una auditoría,
que es que pregunten por alguien y haya que entregar lo suyo ese mismo día—, así que las dos
pasan por la misma función: escritas dos veces acabarían divergiendo, una dejando fuera los
anulados y la otra no, y esa es la clase de diferencia que nadie nota hasta que la nota un
auditor.

Bajarlos de a uno con cien personas es una tarde entera y un error humano garantizado. Dentro
va un `index.csv` con persona, curso, código, fecha y nombre de archivo: sin él, quien reciba
el paquete tiene cien PDF y ninguna forma de cruzarlos con nada sin abrirlos uno a uno. Los
certificados **anulados no entran** — un anulado no es evidencia de nada, y colarlo en el
paquete de una auditoría es peor que no entregarlo. Si un certificado de un curso ya borrado
entra en el expediente, el índice lleva el título que quedó copiado en él.

**La hoja de cálculo**, en Excel o CSV, con una fila por persona y curso: correo, cargo, externo
y proveedor, grupos, estado, cumplimiento, avance, mejor nota, fechas de asignación, límite y
terminación, certificado, emisión, vencimiento y días que faltan.

Existe porque hay una pregunta que la plataforma **no puede** contestar sola: *¿a quién le falta
asignarle este curso?* La plataforma sabe quién SÍ lo tiene; quién no lo tiene se averigua
restando esa lista de la plantilla de personal, y restar listas es lo que una hoja de cálculo
hace bien. El Excel sale con la cabecera congelada y filtros puestos; el CSV lleva BOM, porque
sin él Excel en Windows parte los acentos de los nombres.

Las dos descargas quedan en la bitácora: una descarga que saca de la plataforma los nombres y
los correos de todo el personal no puede ser invisible.

### Cumplimiento (el panel)

El panel contaba asignaciones aprobadas, y por eso mentía. En un operador aéreo una
capacitación aprobada hace catorce meses, con vigencia de doce, **no cumple**: la persona está
tan fuera de norma como quien nunca la hizo, y de las dos la segunda al menos salía en rojo en
alguna pantalla. La primera no salía en ninguna, y el panel la sumaba a la columna verde.

`cumplimiento.py` responde otra pregunta: no «¿pasó el examen?» sino «¿está vigente hoy?». Son
seis estados, ordenados por urgencia:

| Estado | Qué significa |
|---|---|
| `vencido_recurrente` | Aprobó, pero el certificado ya caducó. **Fuera de norma hoy.** |
| `atrasado` | No aprobó y la fecha límite ya pasó |
| `por_vencer` | Vigente, pero caduca dentro de 30 días: hay que reprogramar |
| `en_curso` | Empezó y va a tiempo |
| `sin_iniciar` | Asignado, a tiempo, sin tocar |
| `vigente` | Aprobado y al día |

**Cumplir es estar en `vigente` o en `por_vencer`.** Por vencer todavía cumple, solo que con
fecha de caducidad a la vista; es la cifra que se puede llevar a una auditoría.

El cálculo se hace en Python y no en SQL a propósito: la vigencia se suma en meses
(`sumar_meses`), y los meses no son un intervalo fijo que SQLite pueda sumar con `date(...)`
—doce meses desde el 31 de enero no son 365 días—. Esa regla ya existía y estaba probada;
duplicarla en SQL con otra aritmética sería tener dos respuestas a la misma pregunta.

La vigencia se cuenta desde la **emisión del certificado**, que es la fecha que el certificado
lleva impresa. Si no hay certificado —un registro importado, o uno que se borró— se cae a la
fecha en que la persona terminó.

El panel muestra, en este orden: la tasa de cumplimiento con el reparto de los seis estados;
**Needs action now**, que son los vencidos primero y los atrasados después; **Expiring in the
next 30 days**, que es la lista que evita el problema —cuando alguien aparece ahí todavía se le
puede convocar, cuando pasa a vencido ya es tarde—; y el reparto por curso y por grupo, ordenado
por lo que peor está. Quien pertenece a dos grupos cuenta en los dos: si está fuera de norma,
las dos áreas tienen a alguien fuera de norma.

El instructor ve solo los cursos que diseñó; el administrador, todos.

### Recordatorio de vencidos

`recordatorios.py` busca las asignaciones cuya fecha límite ya pasó y que la persona todavía no
aprueba, y manda **un correo por persona** con todo lo que debe, nunca uno por curso. No le escribe
a cuentas inactivas ni sobre cursos ocultos.

**El trabajo corre todos los días hábiles; a cada persona se le escribe una vez por semana, y la
semana empieza el lunes.** Si el lunes tienes algo vencido, el lunes te llega. Las dos cosas son
necesarias y distintas: corre a diario porque tiene que detectar a quien venció ayer, pero antes de
escribirle a alguien revisa en la tabla `correos` si ya recibió el recordatorio **de esta semana**.
Un correo diario repitiendo lo mismo enseña a la gente a ignorarlo, y entonces el recordatorio deja
de servir justo cuando hace falta.

Anclarlo al lunes, en vez de contar siete días desde el último correo, da dos cosas:

- **Es predecible.** Se le puede decir a la gente «los lunes recibes tu lista de pendientes», y se
  cumple. Contando desde el último envío, el día iba cambiando según cuándo se escribió por
  primera vez y nadie sabía cuándo le tocaba.
- **Se recupera solo.** Si el lunes el servidor estaba caído o se estaba desplegando, el martes la
  persona sigue sin su recordatorio de la semana y lo recibe entonces, sin esperar siete días más.
  Y a quien vence un miércoles se le avisa el miércoles, no el lunes siguiente.

Probar sin enviar nada:

```bash
docker compose exec -T app python recordatorios.py --probar
```

#### Quién lo hace correr

`planificador.py`, que corre en su propio contenedor —el servicio `recordatorios` de
docker-compose— y **no hay que instalarlo**: sube con `docker compose up -d` como los demás y
`restart: unless-stopped` lo levanta otra vez si el servidor se reinicia.

Esto vivió en el `crontab` del droplet y falló dos veces por la misma razón: **el cron es
invisible**. No está en el repositorio, no se despliega con el código, no sube con el stack, y
cuando no se dispara no avisa a nadie. La segunda vez la línea estaba correctamente instalada y
aun así pasaron siete días sin una sola ejecución. Un mecanismo que hay que acordarse de instalar
a mano, en un sitio que nadie mira, se rompe tarde o temprano; lo único sostenible es que viaje
con el código.

No duerme hasta la hora exacta: **se despierta cada cinco minutos y pregunta si ya le tocaba hoy.**
Esa diferencia es lo que lo hace tolerante a fallos. Dormir ocho horas seguidas es apostar a que
nadie va a reiniciar el contenedor en ese rato, y si la apuesta se pierde el despertador se cae
con él y el día se salta en silencio. Preguntando seguido, un contenedor que vuelve a la vida a
las 3 de la tarde ve que hoy todavía no se ha corrido y corre en ese momento.

La decisión es deliberadamente mínima —día hábil, pasadas las 8 de la mañana de la organización, y
hoy todavía no ha corrido—, porque el guardia de verdad (a quién escribirle y cada cuánto) ya vive
en `recordatorios.py`. Dos relojes con reglas propias se contradicen; aquí solo se decide *cuándo
arrancar* y se deja que el otro decida *a quién*.

Se ajusta desde `.env`, sin tocar el servidor:

```bash
RECORDATORIOS_HORA=8        # hora local de la organización
RECORDATORIOS_CHEQUEO=300   # segundos entre revisiones
```

Para ver qué está decidiendo:

```bash
docker compose logs --tail 20 recordatorios
```

Las horas del registro están en la zona de la organización, no en UTC: un log que dijera 22:30
mientras el reloj de la pared dice 17:30 obliga a restar cinco horas de cabeza cada vez que se
compara con la pantalla, y a la tercera alguien se equivoca.

Su chequeo de salud **no puede ser el de la aplicación** —pedirle el login a gunicorn—, porque
este contenedor no sirve páginas y quedaría en rojo permanente aunque estuviera perfecto. Un
semáforo que siempre está en rojo no avisa de nada: es el mismo problema del cron en otro sitio.
En su lugar, el planificador toca un archivo en cada vuelta y `despliegue/vivo.py` comprueba que
esa marca no se haya enfriado. Si el bucle se tranca, Docker reinicia el contenedor solo.

Cada ejecución queda anotada en la base, incluso cuando no había nada vencido —hay que poder
distinguir «corrió y no había nadie atrasado» de «no corrió»—. Si el recordatorio está encendido y
el reloj no ha dado señales, **Settings → Automatic emails** lo dice. El margen aguanta un fin de
semana largo, porque de viernes a lunes no corre. Una prueba con `--probar` no cuenta como
ejecución: no envía nada, así que no debe apagar la alarma.

Si quedaron líneas viejas en el crontab del servidor, se quitan una vez y ya:

```bash
crontab -l | grep -v recordatorios.sh | crontab -
```

No hacen daño —nadie recibe dos correos, el guardia lo impide— pero levantan dos procesos sobre la
misma base.

### Por dónde sale el correo

En **Settings → How mail is sent** se elige entre tres caminos. Los dos primeros van por HTTPS
(puerto 443), que ningún proveedor bloquea; el tercero depende de puertos que casi siempre están
cerrados.

**Email service API (HTTPS, puerto 443).** Un servicio de correo transaccional —Brevo o Resend—
que envía por su API. Es el camino que **no depende de nadie más**: se crea la cuenta, se verifica
`alerionacademy.com` agregando los registros DNS que el proveedor indique, y se pega la clave. Sin
buzón, sin contraseñas, sin puertos y sin pedirle nada al administrador de Microsoft 365. Los
planes gratuitos (Brevo 300 correos diarios, Resend 3.000 al mes) cubren de sobra el volumen de
esta plataforma.

Se soportan dos proveedores a propósito, y cambiar entre ellos es el desplegable más una clave
nueva. Quedarse amarrado a uno es un riesgo que no hace falta correr: si mañana cambian el plan
gratuito o suspenden la cuenta, no hay que tocar código. Agregar un tercero son unas diez líneas
en `PROVEEDORES_API` y `_cuerpo_api`, dentro de `mailer.py`.

**Microsoft Graph (HTTPS, puerto 443).** El indicado si los correos tienen que salir desde un
buzón corporativo de Microsoft 365. No guarda contraseñas y no le afecta el retiro de la
autenticación básica. La contrapartida es que **no se puede configurar sin el administrador de
Microsoft 365**: hace falta que registre una aplicación en Entra ID y le conceda permiso de envío
acotado al buzón, y de ahí salen el *Directory (tenant) ID*, el *Application (client) ID* y un
*client secret*.

**SMTP.** El de toda la vida: servidor, puerto, usuario y contraseña. Funciona con cualquier
proveedor, pero **muchos servidores bloquean los puertos de salida 25, 465 y 587**; DigitalOcean
entre ellos. Para comprobar qué puertos tienes abiertos:

```bash
for p in 2525 465 587 25; do
  timeout 5 bash -c "echo > /dev/tcp/smtp.brevo.com/$p" 2>/dev/null \
    && echo "puerto $p abierto" || echo "puerto $p bloqueado"
done
```

El **2525** es el que más vale la pena probar: los servicios transaccionales lo ofrecen
precisamente porque los otros suelen estar cerrados. Si alguno está abierto, SMTP funciona con el
mismo proveedor de la primera opción y sin tocar código.

Mientras no haya ninguno de los tres configurado, cada mensaje se guarda como archivo `.eml` en
`data/correos_salida/`. Sirve para probar el flujo completo sin servidor de correo: nadie recibe
nada, pero puedes abrir los archivos y ver exactamente qué se habría enviado.

Todos los envíos, con su resultado y el error exacto si falló, quedan listados al final de la
página de configuración. El botón **Send test** verifica la configuración antes de depender de ella.

---

## 4. Estructura

```
app.py              arranque, CSRF, filtros y manejo de errores
auth.py             ingreso, sesión, roles
estudiante.py       cursos asignados, visor, control de avance, examen, certificado
administrador.py    usuarios, cursos, asignaciones, exámenes, reportes, configuración
media.py            procesa el material: pptx→pdf→imágenes, duración de video
certificados.py     genera el PDF del certificado
mailer.py           envío SMTP o bandeja local
database.py         esquema SQLite y utilidades
seed.py             datos de demostración
templates/          páginas HTML
static/             CSS y JavaScript del visor
pruebas/            batería de pruebas (ver abajo)
data/               base de datos, material, certificados y correos (se crea sola)
```

Tablas: `usuarios`, `grupos`, `usuario_grupos`, `cursos`, `modulos`, `contenidos`,
`asignaciones`, `historial_asignaciones`, `quices`, `preguntas`, `opciones`, `intentos`,
`certificados`, `encuestas`, `bitacora`, `configuracion`, `correos`.

Estados de una asignación: `pendiente` → `en_progreso` → `aprobado` o `reprobado`.

### Pruebas

```bash
./pruebas/correr.sh            # todas
./pruebas/correr.sh fechas     # una sola
```

**Borra la base de datos** y la vuelve a sembrar antes de cada prueba, así que nunca se corre
contra producción. Siembra antes de *cada* una y no una vez al principio: varias desactivan
usuarios o reinician cursos, y corridas seguidas sobre la misma base se estorban entre sí y
producen fallas que no existen.

- `humo` — que todas las pantallas respondan, que el aprendiz pueda recorrer un curso, que los
  permisos y el CSRF corten el paso, y que las acciones queden en la bitácora.
- `fechas` — que ninguna fecha quede en números, en ninguna pantalla, correo ni PDF.
- `historial` — que reiniciar un curso conserve la vuelta anterior y resalte a quien no pasó.
- `revision` — que se puedan leer las respuestas de un examen, incluidas las de intentos viejos,
  y que se avise cuando el examen cambió después.
- `vencidos` — que el recordatorio salga el lunes y una sola vez por semana, que un lunes perdido
  se recupere al día siguiente, que el reloj decida bien cuándo arrancar y se recupere de una
  caída, y que cada corrida quede anotada para que Settings pueda avisar si no da señales.
- `cumple` — que cada situación caiga en su estado de cumplimiento, y sobre todo que un curso
  aprobado cuya vigencia ya caducó cuente como incumplido y no como aprobado.
- `curso` — que Overview y Settings enseñen cada uno lo suyo, que el anillo no deje huecos, y
  que el ZIP de certificados deje fuera los anulados y traiga su índice.
- `estreno` — que el envío de lanzamiento no le toque la contraseña a quien ya entró, que la
  clave que manda sea la que de verdad abre, y que no se dispare sin confirmación.
- `correo` — que se pueda corregir la dirección de una persona sin perder su historial, que no
  choque con otra cuenta, que el reenvío a un tercero vaya dentro de un sobre en vez de como
  copia del original, y que el registro se recorra por páginas sin aceptar tamaños absurdos.

Viven dentro del repositorio a propósito. Antes estaban fuera, en el espacio de trabajo de quien
las escribió, y eso las hacía invisibles para cualquier otro y fáciles de perder.

---

## 5. Puesta en producción

Para publicarla en tu dominio (`https://capacitacion.tuempresa.com`) sigue
**[despliegue/GUIA_DESPLIEGUE.md](despliegue/GUIA_DESPLIEGUE.md)**. Trae tres caminos: un servicio
que la ejecuta por ti, un servidor propio con Docker y HTTPS automático, o un servidor propio con
Nginx instalado por script. Los archivos ya vienen listos: `Dockerfile`, `docker-compose.yml`,
`render.yaml` y la carpeta `despliegue/`.

`python app.py` levanta el servidor de desarrollo de Flask, suficiente para probar en tu
computador. Para uso real siempre va detrás de gunicorn y de Nginx o Caddy, como indica la guía.
Tres cosas por hacer antes de exponerlo:

1. **HTTPS obligatorio.** Con TLS activo, define la variable de entorno `HTTPS=1` para que la
   cookie de sesión solo viaje cifrada.
2. **Llave de sesión.** Se genera sola en `data/secret.key`; si prefieres, define la variable de
   entorno `SECRET_KEY`.
3. **Respaldos.** Copia la carpeta `data/` completa: ahí están la base, el material y los
   certificados emitidos.

Ajustes de reglas en `config.py`: `PORCENTAJE_MIN_VIDEO`, `SEGUNDOS_MIN_POR_PAGINA`,
`SALTO_MAX_SEGUNDOS` y el tamaño máximo de archivo.

### Capacidad y rendimiento

El material pesado (video) lo entrega **Caddy**, no la aplicación. Antes de servir un archivo,
Caddy consulta `/api/authorize`, donde la aplicación confirma en milisegundos si esa persona tiene
el curso asignado. Así el número de personas viendo video a la vez depende del ancho de banda y no
de los procesos de la aplicación.

- `MEDIA_DIRECT=1` activa ese reparto (ya viene puesto en `docker-compose.yml`).
- Sin esa variable, la aplicación sirve el video como antes: útil al desarrollar en local.
- `WORKERS` y `THREADS` en `.env` ajustan la concurrencia. Con 2 GB de RAM, 4 × 4 va cómodo;
  con 4 GB puedes subir a 6 × 4.

Referencias de tamaño: un documento de 30 páginas ocupa unos 15 MB ya convertido a imágenes, y un
video de 10 minutos en 720p unos 100 MB. En 50 GB caben del orden de 400 videos de esa duración.
La base de datos es despreciable: 1 KB por usuario.

### Optimización del almacenamiento

El disco es lo que marca el precio del servidor, así que todo lo que entra se comprime:

| | Antes | Ahora |
|---|---|---|
| Página de documento | ~63 KB (PNG) | ~15 KB (WebP) |
| Video subido | tal cual | recomprimido a 720p H.264 |
| Archivo fuente (PDF/PPTX) | se guardaba | se borra tras renderizar |

La recompresión del video **no ocurre durante la subida**: el módulo queda listo de inmediato con
el archivo original y un proceso en segundo plano lo comprime unos minutos después, actualizando
solo el nombre del archivo. Así una subida grande no bloquea la plataforma ni expira. ffmpeg corre
con un hilo y prioridad baja, para no acaparar la CPU en servidores de un solo núcleo.

> Si el dominio pasa por el proxy de Cloudflare (nube naranja), las subidas fallan con error 524:
> Cloudflare corta a los 100 segundos y limita el archivo a 100 MB en el plan gratuito. Deja los
> registros A en **DNS only** (nube gris).

En material real esto libera alrededor de la mitad del espacio. Los parámetros están al
inicio de `media.py`: `RESOLUCION_VIDEO`, `CRF_VIDEO`, `ESCALA_PAGINA` y `CALIDAD_WEBP`.
Subir `CRF_VIDEO` a 30 o bajar `ESCALA_PAGINA` a 1.4 reduce más, con algo menos de nitidez.

Para el material que ya estaba subido:

```bash
docker compose exec app python optimizar.py --revisar    # cuánto se ahorraría
docker compose exec app python optimizar.py --aplicar    # aplicarlo
```

Ese script también borra las carpetas de material que quedaron sin curso asociado.

### Despliegue automático desde GitHub

`.github/workflows/deploy.yml` actualiza el servidor en cada push a `main`: respalda,
hace `git reset --hard`, reconstruye y comprueba que la aplicación responda. En GitHub,
**Settings → Secrets and variables → Actions**, define `SSH_HOST`, `SSH_USER`, `SSH_KEY`
(clave privada) y `APP_PATH`. En el servidor:

```bash
ssh-keygen -t ed25519 -C "github-deploy" -f ~/.ssh/github_deploy -N ""
cat ~/.ssh/github_deploy.pub >> ~/.ssh/authorized_keys
cat ~/.ssh/github_deploy      # el contenido va en el secreto SSH_KEY
```

### Respaldos

`despliegue/respaldo.sh` copia base, material y certificados, y conserva los últimos 14 días:

```bash
chmod +x despliegue/respaldo.sh
(crontab -l 2>/dev/null; echo "15 3 * * * /root/AlerionAcademy/plataforma_capacitacion/despliegue/respaldo.sh") | crontab -
```

### Sobre la protección del material
Las presentaciones y PDF se entregan como imágenes página por página, así que no se pueden editar
ni descargar el archivo original desde el visor. El video se sirve en streaming con el menú de
descarga desactivado. Ninguna plataforma web puede impedir del todo que alguien grabe la pantalla:
para material altamente confidencial se necesita DRM, que no está incluido aquí.


---

## 6. Identidad visual

Todos los colores corporativos están en un solo bloque, al inicio de
`static/css/app.css`:

```css
--brand-ink:  #0e1a28;   /* azul marino: barra lateral, títulos, certificado */
--brand-gold: #c6a15b;   /* dorado: estado activo, sellos, botones destacados */
```

Cambia esos valores y toda la plataforma se actualiza. Los mismos dos colores están
declarados como `NAVY` y `GOLD` al inicio de `certificados.py`, para que el PDF quede igual.

### Logos

| Archivo | Dónde aparece | Recomendación |
|---|---|---|
| `static/img/logo.png` | barra lateral y pantalla de ingreso | PNG con fondo transparente, versión clara, alto ≥ 60 px |
| `static/img/certificate_logo.png` | encabezado del certificado PDF | PNG con fondo transparente, versión oscura, alto ≥ 300 px |
| `static/img/favicon.png` | pestaña del navegador | PNG cuadrado de 64×64 px |

Si un archivo no existe, la plataforma no se rompe: muestra el nombre en texto.
Para subirlos al servidor basta con dejarlos en esas rutas y reconstruir con
`docker compose up -d --build`.

El nombre que aparece en la barra lateral, en los certificados y en los correos se
edita desde **Settings**, sin tocar el código.
