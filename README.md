# 🚀 Asistente Didáctico de Matemáticas - Backend (FastAPI + Ollama RAG)

Este repositorio contiene el backend asincrónico desarrollado en FastAPI para el asistente pedagógico virtual (Faro). Implementa una arquitectura RAG local corriendo en **RunPod** utilizando **Ollama** con el modelo `qwen2.5:14b` (RTX 3090, 24 GB de VRAM), permitiendo adaptar las respuestas en tiempo real según tres niveles de confianza pedagógica: Principiante, Intermedio y Avanzado.

---

## 🛠️ Arquitectura General del Sistema

El flujo de datos e inferencia se ejecuta al 100% dentro del hardware dedicado de la GPU de RunPod:

```text
[Cliente Frontend (Lovable)]
           │ (Streaming de Tokens)
           ▼
   [FastAPI (Puerto 8000)]
           │
           ├──► [Búsqueda RAG Local] ──► Consulta la base de conocimiento del PDF
           │
           └──► [Ollama Local (Puerto 11434)] ──► Inferencia de texto con 'qwen2.5:14b'
```

---

# 🟩 PARTE 1: Configuración y Despliegue del Backend (RunPod)

## Requisito previo: exponer el puerto 8000 en el Pod

En el dashboard de RunPod, en la configuración del Pod (o del template), agregar `8000` en **Expose HTTP Ports**. Sin esto la URL `https://<POD_ID>-8000.proxy.runpod.net` nunca responde, aunque el backend esté funcionando. Cambiar este ajuste reinicia el Pod.

## Primera instalación

Para optimizar el almacenamiento y el uso de red en el Pod, se utiliza `sparse-checkout` de Git para descargar exclusivamente la carpeta del backend.

Todos los comandos se ejecutan en la terminal de JupyterLab de RunPod (dentro de `/workspace`):

```bash
cd /workspace

# 1. Inicializar un repositorio vacío de Git
git init asistente-backend
cd asistente-backend

# 2. Vincular el repositorio remoto de GitHub
git remote add -f origin https://github.com/RodoE98/FARO-Unraf.git

# 3. Habilitar Sparse Checkout
git config core.sparseCheckout true

# 4. Indicar la carpeta a descargar !!SI SE UTILIZA CMD QUITAR COMILLAS DE "backend/"
echo "backend/" > .git/info/sparse-checkout

# 5. Descargar únicamente la carpeta backend
git pull origin main

# 6. Entrar a la carpeta y dar permisos de ejecución a los scripts
cd backend/
chmod +x iniciar_backend.sh instalar_ollama.sh

# 7. Levantar todo (instala dependencias y Ollama, descarga el modelo, levanta el backend)
./iniciar_backend.sh
```

La primera vez descarga ~9 GB (modelo `qwen2.5:14b`), por lo que puede demorar varios minutos. Al terminar imprime `BACKEND LISTO` junto con la URL del backend.

## Cada vez que se reinicia el Pod (Stop/Start)

En RunPod solo `/workspace` persiste entre reinicios: Ollama y los paquetes de Python se pierden. El modelo **no**, porque `iniciar_backend.sh` lo guarda en `/workspace/ollama-models`. Para volver a levantar todo:

```bash
cd /workspace/asistente-backend/backend
git pull origin main        # opcional: trae cambios nuevos del repositorio
./iniciar_backend.sh
```

## Qué hace `iniciar_backend.sh`

1. Verifica/instala las dependencias de Python (`requirements.txt`).
2. Verifica/instala Ollama y lo inicia en segundo plano.
3. Descarga el modelo si no está disponible.
4. Genera `private.key` / `public.key` si no existen (el backend los necesita al arrancar por `lti_config.json`).
5. Inicia uvicorn en segundo plano (puerto 8000), sin depender de la pestaña de JupyterLab.
6. Verifica `/api/health` y muestra el log si algo falla.

Logs: `/workspace/logs/backend.log` y `/workspace/logs/ollama.log` (`tail -f /workspace/logs/backend.log`).

## Configuración por variables de entorno (opcional)

Se pueden cambiar sin tocar el código, por ejemplo `LLM_MODEL=qwen2.5:7b ./iniciar_backend.sh`.

| Variable | Valor por defecto | Descripción |
|---|---|---|
| `LLM_MODEL` | `qwen2.5:14b` | Modelo de Ollama a usar |
| `NUM_CTX` | `8192` | Ventana de contexto (tokens) |
| `RAG_CHUNKS` | `4` | Fragmentos del PDF enviados al modelo |
| `MAX_CONTEXT_CHARS` | `12000` | Tope de caracteres del contexto del PDF |
| `MAX_TOKENS` | `1200` | Tope de tokens por respuesta. Si una respuesta lo alcanza, se le avisa al alumno («La respuesta se cortó… escribí «seguí»») y queda marcado en `backend.log` |
| `LIBRO_POR_DEFECTO` | `calculo3` | Tomo de OpenStax que se usa salvo que la consulta apunte claramente al tomo 2 (series, sucesiones, ecuaciones diferenciales, técnicas de integración). Valores: `calculo1`, `calculo2`, `calculo3` o `auto` (comportamiento anterior: tomo 1 salvo palabras clave del tomo 3 o 2). Cada fragmento guardado en el log indica de qué libro salió |
| `HISTORIAL_MAX_MENSAJES` | `6` | Mensajes previos de la conversación que se le pasan al modelo (6 = las últimas 3 vueltas) |
| `MIN_SCORE_LIBRO` | `0.15` | Puntaje TF-IDF mínimo para entregar un fragmento de OpenStax (descarta coincidencias casuales) |
| `ABS_FICHA_CORTA` | `6.0` | Mensaje breve con historial: una ficha debe llegar a este puntaje bruto, si no se considera ruido |
| `HISTORIAL_MSG_MAX_CHARS` | `2500` | Largo máximo de cada mensaje del historial |
| `HISTORIAL_MAX_CHARS` | `6000` | Largo total máximo del historial (se descartan los más viejos) |
| `RENDER_LATEX` | `1` con `iniciar_backend.sh` (`0` si se corre `uvicorn` a mano) | El modelo escribe las fórmulas en LaTeX (`$...$`). El frontend ya lo renderiza con KaTeX |
| `CLASSIFY_TOPIC` | `0` | Poner `1` para completar la columna `subtema` del panel docente |
| `OLLAMA_HOST` | `http://localhost:11434` | Dirección de Ollama |
| `OLLAMA_NUM_PARALLEL` | `4` | Consultas que Ollama atiende a la vez (cada una reserva ~1.5 GB de VRAM); con GPU de 24 GB o menos, usar 2 |
| `USE_FICHAS` | `1` | `0` ignora las fichas docentes (sirve para comparar respuestas con y sin fichas) |
| `FICHAS_MAX` | `3` | Máximo de fichas que se envían al modelo por consulta |
| `RAG_CHUNKS_CON_FICHAS` | `2` | Fragmentos del libro que se agregan cuando sí hay fichas |

## Registro de fuentes (piloto)

Cada fila de `chat_logs` guarda de dónde salió el material que se le entregó al modelo, para comprobar la prioridad acordada: **fichas docentes → OpenStax → conocimiento general del modelo**.

| Columna | Contenido |
|---|---|
| `fuente` | `FICHA`, `FICHA+OPENSTAX`, `OPENSTAX` o `NINGUNA` (el modelo respondió sin documentación) |
| `fichas_ids` | Ids de las fichas entregadas, ej. `DIR-02,DIR-01` |
| `sin_documentacion` | `1` si no se entregó ninguna ficha ni fragmento del libro |
| `fragmentos` | JSON con el texto exacto de cada ficha (y la versión del corpus) y de cada fragmento de OpenStax (libro, id del chunk, sección, páginas, puntaje y si entró al prompt) |

Lo que se registra es el material **entregado** al modelo; no puede saberse si el modelo lo usó. Si el contexto del libro se recorta por `MAX_CONTEXT_CHARS`, los fragmentos que quedaron afuera figuran con `enviado: false` y no cuentan como fuente.

- **Panel docente ("Ver Feedbacks"):** cada consulta muestra la fuente, los ids y un desplegable "Ver el material que recibió el modelo".
- **Backend log:** cada consulta imprime una línea `[FUENTE] ...`.
- **Exportar a Excel y resumen de la prioridad** (desde `backend/`): `python scripts/exportar_logs.py` genera `exports/logs_<fecha>.csv` e imprime cuántas consultas respondió cada fuente. Opciones: `--desde 2026-10-29`, `--sesion 4821`.
- Las bases anteriores se actualizan solas al arrancar; sus filas viejas quedan con la fuente vacía.

## ID de usuario / conversación (piloto)

Cada conversación tiene un ID numérico propio (entre 100 y 25535, ej. `4821`) que se muestra en el encabezado (`#4821`) y en el chat, con un botón para copiarlo. El alumno lo anota en las actividades y encuestas para que se puedan vincular con sus consultas.

- Se genera al abrir la página y cada vez que se pulsa **Nuevo usuario** (que además vacía el chat, así el modelo no mezcla conversaciones). Antes de usarlo se consulta al backend que no esté ya en uso.
- Es a la vez el usuario anónimo y la conversación: el `user_id` que recibe el backend es `alumno-<ID>` (ej. `alumno-4821`) y el ID se guarda en la columna `session_id` de `chat_logs` (aparece como "Sesión" en el panel docente).
- **Retomar desde otro dispositivo:** el botón "Ya tengo una ID" (dentro del chat) pide el ID (`4821` o `#4821`), carga la conversación guardada y sigue con el mismo ID. Usa `GET /api/sesion/<ID>`, que devuelve sólo preguntas y respuestas. Cualquiera que conozca el ID puede leer esa conversación; para el piloto alcanza, pero no es autenticación.
- En la pantalla de inicio hay un botón "Ya tengo una ID" que todavía no hace nada (más adelante pedirá ID y contraseña).
- Las bases creadas antes de este cambio se actualizan solas al arrancar el backend (se agregan las columnas; los datos no se tocan).
- Para sacar todas las consultas de una conversación: `sqlite3 backend/logs_pedagogicos.db "select timestamp, pregunta, respuesta from chat_logs where session_id='4821' order by id"`.

## Fichas docentes (corpus de derivadas)

El asistente responde en primer lugar con las **fichas curadas por la cátedra** (`backend/fichas/fichas_derivadas.json`: 63 fichas, versión 0.4) y usa el libro de OpenStax sólo como complemento.

**Qué pasa con cada consulta:**

1. Se buscan fichas relevantes (en memoria, en milisegundos; ver `busqueda_fichas.py`).
2. Si hay, el modelo recibe hasta 3 fichas (fuente principal) más 2 fragmentos del libro (complemento).
3. Si no hay ninguna ficha confiable, se responde como antes, sólo con el libro. Esto ocurre con preguntas fuera de tema y con los temas que el propio documento declara **sin cobertura** (derivación implícita, concavidad e inflexión, regla de L'Hôpital, Rolle, optimización, derivadas trigonométricas, estudio completo de funciones).
   Las preguntas largas y naturales ("Tengo que calcular… ¿me podés ayudar a resolverlo y explicarme…?") también encuentran su ficha: si el puntaje bruto es alto, se acepta aunque las palabras de relleno bajen el puntaje normalizado.
4. **Repreguntas:** el frontend envía los últimos mensajes de la charla y el backend se los pasa al modelo. Si una repregunta sola no encuentra ficha ("no entendí por qué dividiste por 5"), se reintenta con la pregunta anterior + la actual, y sólo se aceptan fichas que también coincidan con la pregunta actual (así un cambio de tema no arrastra fichas viejas).
5. La columna "Eje temático" del panel docente muestra las fichas usadas, por ejemplo `DER-08 Regla de la cadena (+ PAR-10, PAR-11)`. Ante una respuesta incorrecta permite distinguir si falló la ficha, la búsqueda o el modelo.

**Actualizar el corpus** cuando la cátedra entregue una versión nueva del documento (desde `backend/`):

```bash
pip install python-docx              # sólo para este script; el servidor no lo necesita
# 1. Reemplazar el .docx dentro de backend/fichas/ (o pasar su ruta como argumento)
python scripts/build_fichas.py       # regenera fichas/fichas_derivadas.json
python scripts/check_fichas.py       # mide la calidad de la búsqueda
git add fichas && git commit -m "Actualizar fichas" && git push
```

`build_fichas.py` valida el documento y falla, en lugar de generar un JSON incompleto, si el índice no coincide con las fichas, falta un campo obligatorio, cambia la cantidad de fichas declarada por sección o aparece una etiqueta desconocida. `check_fichas.py` además avisa si el apéndice del documento declara un tema sin cobertura que no tiene regla en `busqueda_fichas.TEMAS_SIN_COBERTURA`.

**Calidad de la búsqueda.** Sobre 83 preguntas de prueba (`scripts/preguntas_eval_fichas.json`), la ficha correcta queda en primer lugar en el 84 % de los casos y entre las 3 primeras en el 90-94 %; las preguntas fuera de tema o sin cobertura se rechazan correctamente en el 100 %. Son preguntas escritas por el equipo de desarrollo, no de alumnos reales: conviene agregar ahí preguntas reales (con la ficha esperada) a medida que aparezcan en los logs. Limitación conocida: la búsqueda es por palabras, así que formulaciones muy alejadas del texto de las fichas (por ejemplo "e a la x" en lugar de "exponencial") pueden no encontrar la ficha.

## Solución de problemas

Desde la terminal del Pod:

```bash
curl -s localhost:8000/api/health
```

- **`Connection refused`**: el backend no está corriendo. Ejecutar `./iniciar_backend.sh` y leer el error que imprime (o `tail -n 50 /workspace/logs/backend.log`).
- **Responde JSON o `{"detail":"Not Found"}`, pero la URL del proxy no abre**: falta exponer el puerto 8000 (ver requisito previo).
- **`"model_available": false`**: el modelo no está instalado. Ejecutar `ollama pull qwen2.5:14b` y reiniciar con `./iniciar_backend.sh`.
- **Las respuestas no usan las fichas**: revisar `curl -s localhost:8000/api/health`. Si `fichas` es `null`, está `USE_FICHAS=0`; si el log dice `No se pudo cargar ... fichas_derivadas.json`, falta el archivo (`git pull`).
- **`{"detail":"Not Found"}` en `/api/health`**: el Pod tiene un `main.py` viejo. Ejecutar `git pull origin main` y `./iniciar_backend.sh`.

---

# 🟦 PARTE 2: Configuración y Despliegue del Frontend (Local)

El frontend se deberá desplegar en el entorno local de la máquina del usuario.

## Opción rápida (Windows)

Hacer doble clic en `run_runpod.bat`. Pide el Pod ID, verifica que el backend y el modelo estén listos en RunPod, configura `.env.local`, instala dependencias y levanta el frontend en `http://localhost:8080`. **El backend debe estar levantado antes** (Parte 1).

## Opción manual

A partir de esta instancia todos los comandos se deberán ejecutar dentro de la terminal de VSCode o Git Bash (Windows).

### Requisitos previos

Antes de ejecutar estos comandos, verificar que la computadora tenga instalado:

- Git
- Node.js
- npm
- VSCode

```bash
# 1. Crear una carpeta de trabajo
mkdir faro
cd faro

# 2. Generar un repositorio vacio de Git
git init asistente-frontend
cd asistente-frontend

# 3. Vincular con el respositorio
git remote add -f origin https://github.com/RodoE98/FARO-Unraf.git
git config core.sparseCheckout true

# 4. Indicar la carpeta del cliente y realizar el Pull
# !!SI SE UTILIZA CMD Seguir estos comandos

# USO con CMD
echo frontend/ > .git/info/sparse-checkout
git checkout main
git pull origin main
cd frontend/

# USO con git
echo "frontend/" > .git/info/sparse-checkout
git pull origin main
cd frontend/


# 5. Configurar la URL del backend
# Dentro de la carpeta frontend/, crear un archivo llamado .env.local con el siguiente contenido:
VITE_API_URL=https://<TU_POD_ID>-8000.proxy.runpod.net
# Reemplazar <TU_POD_ID> por el identificador real del pod de RunPod.

# Instalar dependencias del proyecto
# Dentro de la terminal
npm install

# Levantar el entorno de desarrollo local (Vite)
npm run dev
```


## Continuidad de la conversación y salvaguardas (prueba del 9/11)

- **Repreguntas que no se entienden solas** («ahora poneme los pasos en orden de guía», “y cómo sería respecto de x?”): el backend hereda las fichas y la búsqueda en el libro de la última pregunta que tuvo material (hasta 3 vueltas atrás). Un mensaje sin referencias al ejercicio anterior (p. ej. «receta de keke») no hereda nada. En el log, `consulta_de_busqueda` muestra con qué texto se buscó.
- **Erratas**: se corrigen contra el vocabulario de las fichas (palabras largas por parecido; las de 5–7 letras sólo con un cambio simple y candidata única). También en la búsqueda del libro y en los mensajes de cortesía («endendí»).
- **Salvaguardas** (`SALVAGUARDAS` en `busqueda_fichas.py`): notas docentes que se agregan al prompt cuando la consulta toca propiedades con hipótesis (gradiente ⟂ curva de nivel sólo si ∇f≠0; ∇f=0 no implica extremo). Se registran en `fragmentos` → `salvaguardas`. Para agregar otra, sumar un elemento a la lista.
- **Objeciones** («pero si…», «cómo puede ser…»): el prompt pide revisar la respuesta anterior contra el material y reconocer el error si lo hubo.
- **Libro**: se quitan encabezados de página y las fórmulas que la extracción del PDF perdió se marcan como `[fórmula omitida en la extracción]`.
- **LaTeX en el chat**: nuevo `frontend/src/lib/latex.ts`; antes `\[ \]` se convertía en `$` simple (JavaScript interpreta `$$` como un solo `$` en un reemplazo).


## Dependencias del frontend (auditoría del 12/11)

- `npm audit` pasó de 38 vulnerabilidades (6 críticas, 12 altas) a 11 (0 críticas, 0 altas); en producción (`--omit=dev`) quedan 4, todas de severidad baja.
- Cambios, sin `--force` y sin pasar a Vite 8: `@tanstack/react-start` se fija en `~1.168.61` (la rama 1.168 corrige el XSS de `start-server-core` y sigue aceptando Vite 7; desde la 1.169 exige Vite 8); `npm audit fix` actualizó `seroval`, `vite` (7.3.8), `postcss`, `nanoid`, `brace-expansion`, etc. dentro de sus rangos; se quitó `zod` (no se importaba en ningún archivo); y `overrides` en `package.json` para `sharp`, `undici` y `ws`, que `nitro` trae anidados en versiones viejas.
- Quedan sin corregir, a propósito: 4 de severidad baja en `katex`/`remark-math`/`rehype-katex` (el arreglo es un salto de versión mayor y el defecto afecta a la opción `trust`, que no se usa) y 7 moderadas en `typescript-eslint`/`minimatch` (sólo se usan al correr `npm run lint`, no llegan a la aplicación).
- `vite.config.ts`: el proxy de `/api` (sólo del servidor de desarrollo) ahora toma el destino de `VITE_API_URL` (variable de entorno o `.env.local`, que ya escriben `run_local.ps1` y `run_runpod.ps1`); sin variable usa `http://localhost:8000`.
- Instalar con `npm ci` (usa el `package-lock.json`). `bun.lock` quedó sin actualizar: si no se usa Bun, se puede borrar.

## Cambios del piloto del 13/11 (diferenciación de niveles, errores conceptuales, contexto)

- **Niveles**: cada nivel tiene una estructura propia (Principiante: «Idea en palabras», pasos con QUÉ/POR QUÉ, «Ojo con»; Intermedio: fórmula general con hipótesis, cálculos clave, conexión con otro concepto; Avanzado: definición formal, hipótesis exactas, justificación, casos borde). El largo ya no es lo que los distingue.
- **Contexto**: el frontend envía hasta 80 mensajes; el backend manda completos los últimos 6 y resume el resto (variables `RESUMEN_*`, `HISTORIAL_ENVIADOS_MAX`). `NUM_CTX` por defecto = 12288 (también en `iniciar_backend.sh`). Regla «EJERCICIO DEL ESTUDIANTE»: no reemplazar su función por la de un ejemplo.
- **Errores conceptuales**: salvaguarda `VECTOR-NULO` (la derivada direccional en (0,0) NO está definida), reglas COHERENCIA y OBJECIÓN (nombrar contradicciones, no ceder por insistencia). Es por prompt: no es una garantía. Recomendado: agregar una nota sobre el vector nulo a la ficha DIR-02.
- **Fichas**: las repreguntas heredan el ejercicio vigente (incluyendo "volvamos al primer ejercicio" y repreguntas encadenadas); una ficha propia extra solo entra con puntaje ≥ `ABS_FICHA_EXTRA` (10).
- **Logs**: nueva columna `nivel` (también en el CSV de `exportar_logs.py`).
- **Pruebas**: `python3 scripts/test_sesiones_offline.py` (sin modelo) reproduce la sesión del piloto (`scripts/guion_piloto_13_11.json`) en los 3 niveles y verifica fichas, resumen, notas docentes y reglas. No evalúa la calidad de las respuestas del modelo: eso requiere probarlo en el pod.

## Modo maqueta (trabajar la interfaz sin modelo)

`run_ui.bat` (Windows, doble clic) o `./run_ui.sh` (Linux/macOS) levantan backend + frontend con `MOCK_LLM=1`: no hace falta Ollama, GPU ni modelo.
El chatbot responde con lorem ipsum en streaming; el resto (sesiones, códigos, logs, feedback, LTI) funciona igual y las conversaciones se guardan en la base.
Escribir en el chat **corta**, **media**, **larga**, **formato** (títulos, lista, LaTeX, código) o **error** fuerza ese tipo de respuesta; si no, el largo varía según la pregunta. `MOCK_DELAY` (segundos, por defecto 0.025) regula la velocidad del streaming.
Para volver al chatbot real se usa `run_local` / `run_runpod` como siempre (sin `MOCK_LLM`).

## Barra de chats anteriores (diciembre)

- El **usuario** (ID numérico, `alumno-<ID>`) ahora es independiente de la **conversación** (código de chat): la primera de un usuario usa su mismo ID, las siguientes `<ID>-XXXXX`.
- Barra lateral izquierda con los chats guardados del usuario (`GET /api/usuario/<ID>/sesiones`); en celular es un cajón («Mis chats»).
- «Nuevo chat» abre otra conversación del mismo usuario. «Nuevo usuario (dev)» sigue generando un ID nuevo (herramienta de desarrollo).
- «Ya tengo una ID» acepta un ID de usuario (abre su chat más reciente) o el código de un chat.
- Se quitó el botón «Guardar configuración»: el nivel ya se aplicaba al hacer clic.

## Cambios tras las pruebas del 29/11

- **Niveles**: Intermedio y Avanzado ahora tienen encabezados obligatorios (Intermedio: *Fórmula y condiciones / Resolución / Interpretación y conexión / Verificación*; Avanzado: *Definición e hipótesis / Justificación / Resolución / Casos límite y generalización*, con las implicaciones escritas como A ⇒ B y la distinción necesaria/suficiente). Además, justo antes de la pregunta se agrega un recordatorio del formato del nivel (el modelo sigue mejor lo que está cerca de la pregunta).
- **Salvaguarda `DIFERENCIABILIDAD`** (en `busqueda_fichas.py`): C¹ ⇒ diferenciable (suficiente, no necesaria); diferenciable ⇒ continua y existen las direccionales; parciales o direccionales existentes no alcanzan (contraejemplo x²y/(x²+y²)). Prohíbe decir que la continuidad de las parciales es «necesaria».
- **Fichas**: «dirección/direccional» ya no se confunde con «directa» (antes entraba MV-10 por sustitución directa); alias para «diferenciable» → PAR-07 y para «en qué dirección crece más rápido» → DIR-04; un mensaje que define una función nueva («g(x,y) = …») ya no hereda fichas del ejercicio anterior; «volvamos al primer ejercicio» se ancla al primer ejercicio y suma la ficha del concepto que se pregunta; el corrector de erratas no convierte plurales («diferenciales») en otra palabra.
- **Pruebas**: `scripts/guion_piloto_29_11.json` (sesiones del 29/11) se suma al del 13/11 en `test_sesiones_offline.py`. Nuevo `scripts/regresion_modelo.py`: repite los guiones contra un backend con el modelo real y revisa estructura por nivel, vector nulo, necesaria/suficiente y similitud entre niveles (guarda las respuestas en `scripts/regresion_modelo_salida.json`).
