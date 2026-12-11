from fastapi import FastAPI, HTTPException, Request, Form
from fastapi.responses import RedirectResponse, StreamingResponse
from fastapi.middleware.cors import CORSMiddleware
import hashlib
import json
import re
from pydantic import BaseModel, Field
from typing import Optional, List
import os
import time
from ollama import AsyncClient, Client
import asyncio
from concurrent.futures import ThreadPoolExecutor

# Los únicos componentes reales de la raíz que necesitamos
from pylti1p3.tool_config import ToolConfJsonFile
from pylti1p3.request import Request as LTIRequest
from pylti1p3.message_launch import MessageLaunch
from pylti1p3.oidc_login import OIDCLogin

# Importaciones de tus módulos locales
from database import init_db, registrar_log, inicializar_tabla_profesores, registrar_feedback_profesor, es_profesor_autorizado, get_connection
from subtemas import SUBTEMAS_VALIDOS
from models import ChatResponse # Mantenemos ChatResponse de models
from busqueda_local import buscar_en_pdf
from busqueda_fichas import buscar_fichas, buscar_fichas_repregunta, puntuar as puntuar_fichas, formatear_fichas, etiqueta_log, salvaguardas, palabras_de_ficha, estado as estado_fichas

class CustomFastAPIOIDCLogin(OIDCLogin):
    def __init__(self, request: Request, tool_config):
        self._request = request
        lti_request = LTIRequest({
            'get': dict(request.query_params),
            'post': {}
        })
        super().__init__(lti_request, tool_config)

    def redirect(self, url):
        return RedirectResponse(url=url, status_code=302)


class CustomFastAPIMessageLaunch(MessageLaunch):
    def __init__(self, request: Request, tool_config, form_data: dict):
        self._request = request
        lti_request = LTIRequest({
            'get': {},
            'post': form_data
        })
        super().__init__(lti_request, tool_config)

app = FastAPI(title="Faro Chatbot UNRaf")

# Permitimos que Lovable se conecte (podés dejar "*" para desarrollo)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # En desarrollo, el asterisco te salva la vida con las urls de Lovable
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# --- CONFIGURACIÓN DE CONCURRENCIA ---
executor = ThreadPoolExecutor(max_workers=3)

# --- [FIX] CONFIGURACIÓN DEL MODELO ---
# Todo se puede cambiar con variables de entorno, sin tocar el código.
# Ej:  LLM_MODEL=qwen2.5:7b uvicorn main:app --host 0.0.0.0 --port 8000
OLLAMA_HOST = os.getenv("OLLAMA_HOST", "http://localhost:11434")  # el backend corre en el mismo pod que Ollama
LLM_MODEL = os.getenv("LLM_MODEL", "qwen2.5:14b")                 # antes: 'phi3:mini' hardcodeado en 2 lugares
NUM_CTX = int(os.getenv("NUM_CTX", "12288"))                       # ventana de contexto (tokens). Usar SIEMPRE el mismo valor
                                                                  # en todas las llamadas: si cambia, Ollama recarga el modelo.
RAG_CHUNKS = int(os.getenv("RAG_CHUNKS", "4"))                    # fragmentos del PDF que se envían al modelo
MAX_CONTEXT_CHARS = int(os.getenv("MAX_CONTEXT_CHARS", "12000"))  # tope de seguridad (~3000 tokens) para el contexto del PDF
_PALABRAS_CORTESIA = set("si ok oka okey listo dale gracias muchas mil perfecto genial excelente entendido entendi bien bueno buenisimo claro chau hola buenas muy es el la procedimiento todo gracias ahi eso exacto joya barbaro".split())


class _Cortesia:
    """Mensajes de cortesia ("listo", "si gracias", "endendi") que no necesitan buscar material. Tolera erratas."""
    @staticmethod
    def match(texto):
        import difflib
        import unicodedata
        t = "".join(c for c in unicodedata.normalize("NFKD", texto.lower()) if not unicodedata.combining(c))
        palabras = re.findall(r"[a-z]+", t)
        if not palabras or len(palabras) > 6 or re.search(r"\d", t):
            return False
        lista = sorted(_PALABRAS_CORTESIA)
        return all(p in _PALABRAS_CORTESIA or difflib.get_close_matches(p, lista, n=1, cutoff=0.8) for p in palabras)


CORTESIA_RE = _Cortesia()


_SEGUIMIENTO_RE = re.compile(
    r"\b(ahora|recien|anterior|de nuevo|otra vez|lo mismo|eso|esto|esa|ese|dividiste|hiciste|hicimos|dijiste|escribiste|pusiste|"
    r"mas facil|mas simple|mas claro|no entend\w*|no entiendo|no me quedo claro|seguime|segui|continua\w*|poneme|ponelo|"
    r"pasos?|orden|guia|respecto|resultado|vos|podes|podrias|puedes|decime|mostrame|resumi\w*|ejemplo|tambien|entonces|pero)\b"
    r"|^\s*(y|o|si|no|bueno|ok)\b")
_OBJECION_RE = re.compile(
    r"\b(pero|seguro|segura|no me cierra|contradic\w*|como puede|no tiene sentido|incorrect\w*|equivoc\w*|error|esta mal|estas mal)\b")
ABS_CORTA = float(os.getenv("ABS_FICHA_CORTA", "6.0"))
ABS_EXTRA = float(os.getenv("ABS_FICHA_EXTRA", "10.0"))   # en una repregunta, una ficha de la pregunta actual que no sea del ejercicio en curso debe llegar a este puntaje   # mensaje breve con historial: una ficha debe llegar a este puntaje bruto


def _norm_simple(texto):
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFKD", texto.lower()) if not unicodedata.combining(c))


_FUERTE_RE = re.compile(
    r"\b(ahora|recien|anterior|de nuevo|otra vez|lo mismo|dividiste|hiciste|hicimos|dijiste|escribiste|pusiste|usaste|calculamos|"
    r"calculaste|volvamos|volve|primer[oa]?|y si|en vez de|en lugar de|no entend\w*|no entiendo|me perdi|poneme|ponelo|equivocaste|contradic\w*|antes)\b")


def _es_seguimiento(texto):
    """Repregunta que no se entiende sola ("ahora poneme los pasos en orden de guia", "y como seria respecto de x?"):
    se refiere al ejercicio anterior (o arranca con un conector) y trae pocos terminos matematicos propios.
    Con una referencia explicita a lo ya dicho ("dividiste", "te equivocaste", "volvamos al primero") se toleran mas terminos
    propios. Un mensaje breve SIN esas referencias ("receta de keke") no hereda el tema anterior."""
    norm = _norm_simple(texto)
    fuerte = bool(_FUERTE_RE.search(norm))
    if not (fuerte or _SEGUIMIENTO_RE.search(norm)) or len(texto.split()) > (45 if fuerte else 25):
        return False
    sin_cues = _SEGUIMIENTO_RE.sub(" ", _FUERTE_RE.sub(" ", norm))
    return palabras_de_ficha(sin_cues) <= (4 if fuerte else 1)


def _referencia_fuerte(texto):
    return bool(_FUERTE_RE.search(_norm_simple(texto)))


_FUNCION_PROPIA_RE = re.compile(r"\b[a-z]\s*\(\s*[xyzt]\s*(?:,\s*[xyzt]\s*)*\)\s*=")


def _trae_funcion_propia(texto):
    """El mensaje define una función nueva ("g(x,y) = x³y + 2y²"): es un ejercicio nuevo, no una repregunta del anterior."""
    return bool(_FUNCION_PROPIA_RE.search(_norm_simple(texto)))


def _es_objecion(texto):
    return bool(_OBJECION_RE.search(_norm_simple(texto)))


def _consulta_libro(texto):
    """Consulta para el libro con las erratas corregidas ("dirreccional" -> "direccional"), igual que en las fichas."""
    try:
        from busqueda_fichas import corregir_erratas
        return corregir_erratas(texto)
    except Exception:
        return texto
MAX_TOKENS = int(os.getenv("MAX_TOKENS", "1200"))                 # tope de respuesta (red de seguridad, no el control de largo).
                                                                  # Con 600 se cortaban los ejercicios resueltos con LaTeX a mitad de fórmula.
RENDER_LATEX = os.getenv("RENDER_LATEX", "0") == "1"              # poner 1 SOLO si el frontend renderiza LaTeX (KaTeX/MathJax)
CLASSIFY_TOPIC = os.getenv("CLASSIFY_TOPIC", "0") == "1"          # poner 1 para llenar la columna 'subtema' que ven los profesores

# --- HISTORIAL DE LA CONVERSACIÓN (repreguntas) ---
# El frontend manda los últimos mensajes y el backend se los pasa a Qwen para que entienda "no entendí por qué dividiste por 5".
HISTORIAL_MAX_MENSAJES = int(os.getenv("HISTORIAL_MAX_MENSAJES", "6"))       # 6 = las últimas 3 vueltas (pregunta + respuesta)
HISTORIAL_MSG_MAX_CHARS = int(os.getenv("HISTORIAL_MSG_MAX_CHARS", "2500"))  # tope por mensaje (se conserva el principio)
HISTORIAL_MAX_CHARS = int(os.getenv("HISTORIAL_MAX_CHARS", "6000"))
HISTORIAL_ENVIADOS_MAX = int(os.getenv("HISTORIAL_ENVIADOS_MAX", "80"))        # mensajes que se aceptan del frontend (toda la sesión)
RESUMEN_MAX_CHARS = int(os.getenv("RESUMEN_MAX_CHARS", "3500"))                # tope del resumen de lo dicho ANTES de los últimos mensajes
RESUMEN_PREGUNTA_CHARS = int(os.getenv("RESUMEN_PREGUNTA_CHARS", "320"))       # por pregunta del alumno en el resumen
RESUMEN_RESPUESTA_CHARS = int(os.getenv("RESUMEN_RESPUESTA_CHARS", "260"))     # por conclusión del tutor en el resumen          # tope total (~2000 tokens): se descartan los más viejos

# --- FICHAS DOCENTES (corpus de derivadas curado por la cátedra) ---
USE_FICHAS = os.getenv("USE_FICHAS", "1") == "1"                  # 0 = ignorar las fichas (sirve para comparar con/sin fichas)
FICHAS_MAX = int(os.getenv("FICHAS_MAX", "3"))                    # máximo de fichas que se envían al modelo por consulta
RAG_CHUNKS_CON_FICHAS = int(os.getenv("RAG_CHUNKS_CON_FICHAS", "2"))  # fragmentos del libro cuando SÍ hay fichas (las fichas son la fuente principal)

GEN_OPTIONS = {
    "temperature": 0.1,
    "seed": 42,                 # respuestas reproducibles para comparar cambios
    "num_ctx": NUM_CTX,
    "num_predict": MAX_TOKENS,
}

# Clientes únicos (antes se creaba un AsyncClient nuevo en cada request)
ollama_async = AsyncClient(host=OLLAMA_HOST)
ollama_sync = Client(host=OLLAMA_HOST)

# --- MODELOS DE DATOS ---
# Definimos ChatRequest aquí mismo para evitar confusiones de importación
class MensajeHistorial(BaseModel):
    role: str   # "user" | "ai" | "assistant"
    text: str

class ChatRequest(BaseModel):
    user_id: str
    course_id: str
    role: str
    pregunta: str
    confidence: int = Field(..., ge=1, le=3)
    # Mensajes previos de esta conversación (los más viejos primero). Opcional: sin él, todo funciona como antes.
    historial: List[MensajeHistorial] = Field(default_factory=list)
    # ID de la conversación / usuario del piloto (lo genera el frontend al abrir la página y con "Nuevo usuario"). Opcional.
    session_id: Optional[str] = None

def limpiar_session_id(valor) -> Optional[str]:
    """Sólo letras, números y guiones (3-40 caracteres; los ID del piloto son números de 3 a 5 cifras): cualquier otra cosa
    se descarta en vez de guardarse en la base."""
    v = (valor or "").strip().upper()
    return v if re.fullmatch(r"[A-Z0-9-]{3,40}", v) else None

def preparar_historial(historial) -> list:
    """Mensajes recientes (completos) para Ollama. Ver preparar_conversacion para la sesión entera."""
    return preparar_conversacion(historial)[0]


def _conclusion(texto: str) -> str:
    """Cierre de una respuesta del tutor (donde suele estar el resultado), sin la pregunta final de control."""
    partes = [p for p in re.split(r"\n\s*\n", (texto or "").strip()) if p.strip()]
    while len(partes) > 1 and partes[-1].lstrip().startswith("¿"):
        partes.pop()
    t = " ".join(partes[-1].split()) if partes else ""
    return t if len(t) <= RESUMEN_RESPUESTA_CHARS else "…" + t[-RESUMEN_RESPUESTA_CHARS:]


def preparar_conversacion(historial):
    """Toda la sesión, en dos partes:
      - mensajes recientes completos (los últimos HISTORIAL_MAX_MENSAJES), como antes;
      - un resumen de todo lo anterior (pregunta del alumno + conclusión del tutor de cada vuelta), para que el modelo
        no pierda el ejercicio original ni los resultados ya calculados cuando la charla se alarga.
    Devuelve (mensajes_recientes, resumen_texto, preguntas_del_alumno_de_toda_la_sesion)."""
    todos = [m for m in (historial or [])[-HISTORIAL_ENVIADOS_MAX:] if (m.text or "").strip()]
    previas = [m.text.strip()[:1500] for m in todos if m.role == "user"]
    msgs = []
    for m in todos[-HISTORIAL_MAX_MENSAJES:]:
        texto = m.text.strip()
        if len(texto) > HISTORIAL_MSG_MAX_CHARS:
            texto = texto[:HISTORIAL_MSG_MAX_CHARS] + " […]"
        msgs.append({"role": "user" if m.role == "user" else "assistant", "content": texto})
    while msgs and sum(len(x["content"]) for x in msgs) > HISTORIAL_MAX_CHARS:
        msgs.pop(0)
    while msgs and msgs[0]["role"] != "user":
        msgs.pop(0)
    # lo que quedó fuera de los mensajes recientes pasa al resumen
    anteriores = todos[:len(todos) - len(msgs)]
    vueltas = []
    for m in anteriores:
        if m.role == "user":
            q = " ".join(m.text.split())
            vueltas.append([q if len(q) <= RESUMEN_PREGUNTA_CHARS else q[:RESUMEN_PREGUNTA_CHARS] + "…", None])
        elif vueltas:
            vueltas[-1][1] = _conclusion(m.text)
    lineas = [f"{i}. Alumno: {q}" + (f"\n   Tutor (conclusión): {a}" if a else "") for i, (q, a) in enumerate(vueltas, 1)]
    while len(lineas) > 2 and sum(len(x) + 1 for x in lineas) > RESUMEN_MAX_CHARS:
        del lineas[1]   # se conserva siempre el primer ejercicio y lo más reciente
    omitidas = len(vueltas) - len(lineas)
    if omitidas > 0:
        lineas.insert(1, f"   […{omitidas} intercambios intermedios omitidos…]")
    return msgs, "\n".join(lineas), previas

NOMBRES_NIVEL = {1: "Principiante", 2: "Intermedio", 3: "Avanzado"}


class FeedbackProfesorRequest(BaseModel):
    email: str = Field(..., example="elias.profesor@unraf.edu.ar", description="Email del profesor autenticado")
    pregunta_original: str = Field(..., example="¿Qué es una dirección IP?", description="La pregunta que se le hizo al bot")
    respuesta_bot: str = Field(..., example="Es un número único...", description="La respuesta que arrojó el bot")
    calificacion: str = Field(..., example="negativo", description="Debe ser 'positivo' o 'negativo'")
    correccion_sugerida: Optional[str] = Field(None, example="Faltó explicar IPv4 e IPv6", description="Comentario o respuesta corregida por el docente (opcional)")

def hashear_usuario(username: str):
    return hashlib.sha256(username.encode()).hexdigest()

def _nombres_modelos(resp) -> list:
    """Extrae los nombres de modelos de ollama.list() (funciona con versiones nuevas y viejas del paquete)."""
    modelos = resp.get("models", []) if isinstance(resp, dict) else getattr(resp, "models", [])
    nombres = []
    for m in modelos:
        if isinstance(m, dict):
            n = m.get("model") or m.get("name")
        else:
            n = getattr(m, "model", None) or getattr(m, "name", None)
        if n:
            nombres.append(n)
    return nombres


def _modelo_disponible(nombres: list) -> bool:
    return LLM_MODEL in nombres or f"{LLM_MODEL}:latest" in nombres


async def _precalentar_modelo():
    """[FIX] Verifica que el modelo esté instalado y lo carga en VRAM al arrancar,
    así el primer alumno no espera la carga del modelo."""
    try:
        nombres = _nombres_modelos(await ollama_async.list())
        if not _modelo_disponible(nombres):
            print(f"!!! El modelo '{LLM_MODEL}' NO está instalado en Ollama. Ejecutá:  ollama pull {LLM_MODEL}")
            return
        await ollama_async.generate(model=LLM_MODEL, prompt="", keep_alive=-1, options={"num_ctx": NUM_CTX})
        print(f"--> Modelo '{LLM_MODEL}' cargado en memoria (num_ctx={NUM_CTX}).")
    except Exception as e:
        print(f"!!! No se pudo contactar a Ollama en {OLLAMA_HOST}: {e}")


# --- MODO MAQUETA (solo para trabajar la interfaz) ---
# MOCK_LLM=1: no se usa Ollama, ni fichas, ni libro. /api/chat responde con lorem ipsum de distintos largos (en streaming)
# para probar la UI como si fuera una respuesta normal. Las conversaciones igual se guardan en la base de datos.
MOCK_LLM = os.getenv("MOCK_LLM", "0") == "1"
MOCK_DELAY = float(os.getenv("MOCK_DELAY", "0.025"))   # segundos entre fragmentos (simula el streaming)

_LOREM = ("Lorem ipsum dolor sit amet, consectetur adipiscing elit, sed do eiusmod tempor incididunt ut labore et dolore magna "
          "aliqua. Ut enim ad minim veniam, quis nostrud exercitation ullamco laboris nisi ut aliquip ex ea commodo consequat. "
          "Duis aute irure dolor in reprehenderit in voluptate velit esse cillum dolore eu fugiat nulla pariatur. Excepteur sint "
          "occaecat cupidatat non proident, sunt in culpa qui officia deserunt mollit anim id est laborum.").split(" ")


def _lorem(n_palabras, desde=0):
    t = " ".join(_LOREM[(desde + i) % len(_LOREM)] for i in range(n_palabras)).rstrip(".,")
    return t[0].upper() + t[1:] + "."


def respuesta_maqueta(pregunta: str, nivel: int) -> str:
    """Devuelve un lorem ipsum de largo variable. El largo sale de la pregunta (siempre el mismo para la misma pregunta);
    palabras clave fuerzan un tipo: «corta», «media», «larga», «formato» (titulos, lista, LaTeX y codigo), «error»."""
    q = pregunta.lower()
    if "error" in q:
        raise RuntimeError("Error de prueba simulado (maqueta)")
    if "formato" in q:
        tipo = "formato"
    elif "larga" in q:
        tipo = "larga"
    elif "media" in q:
        tipo = "media"
    elif "corta" in q:
        tipo = "corta"
    else:
        tipo = ("corta", "media", "larga", "formato")[sum(map(ord, pregunta)) % 4]
    nombre = NOMBRES_NIVEL.get(nivel, "")
    if tipo == "corta":
        return _lorem(25) + "\n\n¿Querés que lo veamos con un ejemplo?"
    if tipo == "media":
        return _lorem(60) + "\n\n" + _lorem(45, 20) + "\n\n¿Se entiende hasta acá?"
    if tipo == "larga":
        return "\n\n".join(_lorem(55 + 7 * i, 11 * i) for i in range(6)) + "\n\n¿Querés que lo repasemos paso a paso?"
    return (f"**Idea en palabras** (modo maqueta, nivel {nombre})\n\n{_lorem(35)}\n\n"
            "1. **Primer paso:** " + _lorem(18, 5) + "\n2. **Segundo paso:** calculamos $\\nabla f(x,y) = (2x + 3y,\\; 3x)$.\n"
            "3. **Tercer paso:** evaluamos en $(1,2)$ y obtenemos $\\nabla f(1,2) = (8, 3)$.\n\n"
            "$$D_{\\mathbf{u}} f = \\nabla f \\cdot \\mathbf{u} = \\frac{8\\cdot 3 + 3\\cdot 4}{5} = \\frac{36}{5}$$\n\n"
            "> **Ojo con:** " + _lorem(20, 30) + "\n\n```python\nimport math\nprint(math.sqrt(3**2 + 4**2))\n```\n\n¿Lo repasamos?")


@app.on_event("startup")
async def startup_event():
    init_db()
    inicializar_tabla_profesores()
    os.makedirs("uploads", exist_ok=True)
    # En segundo plano para no demorar el arranque del servidor
    if MOCK_LLM:
        print("\n*** MODO MAQUETA (MOCK_LLM=1): el chatbot responde con lorem ipsum, no se usa Ollama ni fichas. ***\n")
        return
    app.state.warmup_task = asyncio.create_task(_precalentar_modelo())


@app.get("/api/health")
async def health():
    """[FIX] Lo usa run_runpod.ps1 para avisar si el backend o el modelo no están listos."""
    if MOCK_LLM:
        return {"status": "ok", "ollama_reachable": True, "model": "maqueta", "model_available": True, "fichas": None, "mock": True}
    try:
        nombres = _nombres_modelos(await ollama_async.list())
        return {
            "status": "ok",
            "ollama_reachable": True,
            "model": LLM_MODEL,
            "model_available": _modelo_disponible(nombres),
            "fichas": estado_fichas() if USE_FICHAS else None,
        }
    except Exception as e:
        print(f"--> [HEALTH] Ollama no responde en {OLLAMA_HOST}: {e}")
        return {"status": "degraded", "ollama_reachable": False, "model": LLM_MODEL, "model_available": False}


# --- [FIX] SYSTEM PROMPT ---
# Reescrito para ser corto, 100% en español, sin reglas contradictorias y sin instrucciones
# específicas de un solo tema (antes los niveles hablaban sólo de derivadas parciales).
# El largo se controla con límites de palabras concretos, no con "sé extremadamente conciso".

_BASE_PROMPT = """Sos un profesor universitario argentino de matemática: riguroso, claro y preciso. Respondés siempre en español.

REGLAS:
1. Sé conciso: respondé sólo lo que se pregunta, sin introducciones enciclopédicas ni repetir la pregunta.
2. Mostrá los pasos clave del razonamiento y destacá el resultado final.
3. Si hay un cálculo, verificá cada paso antes de escribir el resultado. No inventes pasos ni resultados.
4. Si no estás seguro de algo, decilo en lugar de adivinar.
5. Terminá siempre con una idea completa, sin dejar oraciones a medias."""

# Con material del libro: respuesta anclada al contexto (igual que el diseño original).
_CON_CONTEXTO = """MATERIAL: recibirás fragmentos de un libro de texto (en inglés) como CONTEXTO. Basá tu respuesta en ese contexto y no agregues resultados que no se desprendan de él. Si el contexto no permite responder la pregunta, respondé exactamente esta frase y nada más: No puedo responder a esto basándome en el material proporcionado."""

# Sin material: antes el prompt seguía diciendo "usá EXCLUSIVAMENTE el contexto" aunque no hubiera ninguno.
# Con fichas de la cátedra: son la fuente principal y el libro (si llega) solo complementa.
_CON_FICHAS = """MATERIAL: recibirás FICHAS DE LA CÁTEDRA (material docente curado, en español) y, a veces, FRAGMENTOS DE UN LIBRO DE TEXTO (en inglés). Las fichas son tu fuente principal: usá sus definiciones, fórmulas y notas de precisión tal como figuran y respetá las condiciones e hipótesis que indican. Usá el libro sólo para complementar y, si algo lo contradice, seguí la ficha. No agregues resultados que no se desprendan de este material. Si el material no permite responder la pregunta, respondé exactamente esta frase y nada más: No puedo responder a esto basándome en el material proporcionado."""

_SIN_CONTEXTO = """MATERIAL: no se encontró material del libro para esta consulta. Respondé con tu conocimiento matemático estándar de nivel universitario, con especial cuidado en la exactitud. Si la pregunta no es de matemática, respondé brevemente que sólo podés ayudar con matemática."""

_NIVELES = {
    1: """NIVEL PRINCIPIANTE (el estudiante recién se acerca al tema): tu objetivo es que ENTIENDA la idea, no sólo que obtenga el número.
Tono cálido y cercano, en español rioplatense (voseo), sin elogios vacíos. Estructura obligatoria:
1) «Idea en palabras»: 2-3 oraciones, sin símbolos, que digan qué se busca y qué mide o significa (por ejemplo, «qué tan rápido cambia la función si me muevo hacia ese lado»).
2) Resolución en pasos numerados: en cada paso decí QUÉ hacés y POR QUÉ, y mostrá todas las cuentas intermedias (incluida la aritmética). Definí cada término técnico la primera vez que aparece y no uses notación que no hayas explicado.
3) «Qué significa el resultado»: 1-2 oraciones en lenguaje cotidiano (si es positivo/negativo, sube/baja, etc.).
4) «Ojo con»: el error más típico de este tema, en una oración.
5) Cerrá con UNA pregunta corta de control.
Podés usar una analogía cotidiana sólo en el punto 1 y sólo si aclara de verdad. En una repregunta, respondé esa duda con otras palabras o un ejemplo numérico más simple, sin rehacer todo.""",

    2: """NIVEL INTERMEDIO (el estudiante ya maneja derivadas parciales y vectores): tu objetivo es que aplique el método con criterio.
Tono profesional y académico. Estructura obligatoria, con estos encabezados en negrita y en este orden:
**Fórmula y condiciones**: enunciá la definición, regla o teorema que se aplica, con sus hipótesis, en 1-2 líneas y con la fórmula general ANTES de reemplazar valores.
**Resolución**: pasos secuenciales con las cuentas clave; omití la aritmética elemental (no expliques cómo se multiplica o se suma). Si la pregunta es conceptual y no hay cuentas, omití este encabezado.
**Interpretación y conexión**: interpretá el resultado (signo, magnitud, significado geométrico o analítico) y conectalo con otro concepto del tema (por ejemplo, el gradiente o las derivadas parciales).
**Verificación**: una comprobación rápida del resultado o el error frecuente de este método.
No uses analogías cotidianas ni expliques conceptos de prerrequisito (qué es una derivada parcial, qué es un producto escalar).""",

    3: """NIVEL AVANZADO (el estudiante busca rigor y comprensión profunda): tu objetivo es que entienda POR QUÉ vale el resultado y hasta dónde.
Tono estrictamente formal; sin analogías ni ejemplos cotidianos. Estructura obligatoria, con estos encabezados en negrita y en este orden:
**Definición e hipótesis**: la definición formal (por ejemplo, la derivada direccional como límite, la diferenciabilidad como límite del error) y las hipótesis EXACTAS bajo las que vale cada fórmula o teorema que uses (por ejemplo, por qué se necesita diferenciabilidad y no alcanza con que existan las derivadas parciales). Escribí las implicaciones con su sentido (A ⇒ B) y decí si cada condición es necesaria, suficiente o ambas.
**Justificación**: por qué vale el resultado (idea de la demostración o del argumento), sin repetir definiciones básicas.
**Resolución**: el cálculo condensado, sin aritmética elemental ni pasos triviales (omitilo si la pregunta es conceptual).
**Casos límite y generalización**: condiciones de validez, un contraejemplo o caso degenerado (por ejemplo, vector nulo, ∇f=0, función no diferenciable) y, cuando corresponda, una generalización (n variables, valores extremos ±||∇f||).
No expliques conceptos básicos. Un ejercicio de cálculo NO es sólo la cuenta: el valor agregado de este nivel es la fundamentación.""",
}

_RECORDATORIO_NIVEL = {
    1: "FORMATO DE LA RESPUESTA (nivel Principiante): encabezados «Idea en palabras», «Resolución en pasos numerados» (o «Explicación»), «Qué significa el resultado», «Ojo con», y una pregunta corta de control al final.",
    2: "FORMATO DE LA RESPUESTA (nivel Intermedio): encabezados en negrita **Fórmula y condiciones**, **Resolución**, **Interpretación y conexión**, **Verificación**. Primero la fórmula o teorema general con sus hipótesis y recién después los valores.",
    3: "FORMATO DE LA RESPUESTA (nivel Avanzado): encabezados en negrita **Definición e hipótesis**, **Justificación**, **Resolución**, **Casos límite y generalización**. Incluí las hipótesis exactas, por qué valen y un caso límite o contraejemplo; las implicaciones con su sentido (A ⇒ B).",
}


_LONGITUD = """LONGITUD Y DIFERENCIACIÓN: los tres niveles NO se distinguen por la cantidad de palabras sino por el enfoque y la profundidad conceptual. Seguí la estructura del nivel aunque la respuesta resulte parecida en extensión; no copies el desarrollo de otro nivel. Una pregunta conceptual se responde en unas 150-200 palabras y un ejercicio en lo necesario para resolverlo completo (hasta unas 350 palabras)."""

_FORMATO_TEXTO_PLANO = r"""FORMATO MATEMÁTICO: escribí las fórmulas en texto plano legible (por ejemplo f(x), x^2, sqrt(x), lim_{h->0}, integral de 0 a 1 de ...). No uses LaTeX ni los delimitadores \( \) o \[ \]."""

_FORMATO_LATEX = r"""FORMATO MATEMÁTICO: escribí las fórmulas en LaTeX, entre $...$ si van dentro de una oración o entre $$...$$ si van en su propia línea."""

_CONVERSACION = """CONVERSACIÓN: los mensajes anteriores son esta misma charla con el estudiante. Si la pregunta es una repregunta («no entendí por qué...», «¿y si...?», «seguí»), interpretala a partir de lo que ya se dijo: respondé puntualmente esa duda, sin repetir toda la resolución anterior y sin cambiar de tema. Si la respuesta anterior quedó cortada, retomala desde donde terminó.
EJERCICIO DEL ESTUDIANTE: la función, el punto y el vector del ejercicio los puso el estudiante en su enunciado. Los ejemplos que das vos para explicar otro concepto («curvas de nivel», «gradiente»...) NO son su ejercicio: no reemplaces sus datos por los de un ejemplo ni inventes datos. Si te pide volver a un ejercicio anterior, usá exactamente sus datos (están en el resumen o en los mensajes); si no los encontrás, pedíselos en una frase en lugar de suponerlos."""

_VERIFICACION = """VERIFICACIÓN: antes de afirmar una propiedad o teorema, comprobá que se cumplen sus hipótesis en el caso concreto (por ejemplo, «el gradiente es perpendicular a la curva de nivel» exige ∇f ≠ 0; la derivada direccional exige un vector unitario, o sea una dirección). Si la hipótesis NO se cumple, decí claramente que la propiedad no aplica o que el objeto no está definido. Si el material incluye una nota de precisión o una NOTA DOCENTE, tiene prioridad sobre tu conocimiento previo. Nunca justifiques una afirmación dudosa con definiciones inventadas.
COHERENCIA: no afirmes dos cosas incompatibles en la misma respuesta (por ejemplo, que algo «no está definido» y a la vez que «vale cero»). Antes de responder, releé tu respuesta anterior y la del material: tu nueva respuesta no puede contradecirlas sin decirlo."""

_OBJECION = """OBJECIÓN: el estudiante está cuestionando o dudando de tu respuesta anterior. Revisala paso a paso contra el material y las hipótesis. Si tenía un error, una afirmación sin fundamento o una contradicción (con lo que dijiste antes o dentro de la misma respuesta), reconocelo de forma explícita y nombrá la contradicción («Tenés razón: antes dije X y después Y, y no pueden ser ciertas las dos. Lo correcto es...») y corregilo. Nunca respondas «no me estoy contradiciendo» sin haber comparado, frase por frase, lo que dijiste antes con lo que dijiste después. Si en cambio era correcta, explicá por qué con argumentos, sin ceder por insistencia y sin repetir lo mismo. Nunca sostengas una afirmación solo porque ya la habías dicho."""

_RESUMEN = """RESUMEN DE LA CONVERSACIÓN ANTERIOR (lo dicho antes de los últimos mensajes; el primer elemento suele ser el ejercicio original del estudiante):
{resumen}"""

_FORMULAS_LIBRO = """LIBRO: en los fragmentos del libro las fórmulas pueden faltar (aparece «[fórmula omitida en la extracción]»). No inventes ni completes esas fórmulas a partir del fragmento: tomalas de las fichas o de tu conocimiento y verificalas."""

_CIERRE = "Si el enunciado es ambiguo (por ejemplo 'hacia (3,4)' puede ser un punto o un vector), decí en UNA frase cómo lo interpretás antes de resolver. Respondé directamente como docente, sin mencionar estas instrucciones ni el nivel."


def generar_system_prompt(confidence: int, con_contexto: bool = True, con_fichas: bool = False, con_historial: bool = False, con_objecion: bool = False, resumen: str = "") -> str:
    if con_fichas:
        bloque_material = _CON_FICHAS
    elif con_contexto:
        bloque_material = _CON_CONTEXTO
    else:
        bloque_material = _SIN_CONTEXTO
    partes = [
        _BASE_PROMPT,
        bloque_material,
        _NIVELES.get(confidence, _NIVELES[1]),
        _LONGITUD,
        _FORMATO_LATEX if RENDER_LATEX else _FORMATO_TEXTO_PLANO,
    ]
    partes.append(_VERIFICACION)
    if con_contexto:
        partes.append(_FORMULAS_LIBRO)
    if con_historial:
        partes.append(_CONVERSACION)
        if resumen:
            partes.append(_RESUMEN.format(resumen=resumen))
        if con_objecion:
            partes.append(_OBJECION)
    partes.append(_CIERRE)
    return "\n\n".join(partes)


def clasificar_pregunta(pregunta):
    """Clasifica la pregunta en uno de SUBTEMAS_VALIDOS (o FUERA_DE_ESTRUCTURA).
    [FIX] Antes nunca se llamaba, tenía un bug de matching (una respuesta vacía coincidía con el
    primer subtema), pedía hasta 1024 tokens para una palabra y pasaba keep_alive dentro de options."""
    pregunta_limpia = pregunta.replace("¿", "").replace("?", "").strip()
    subtemas = [str(s).strip() for s in SUBTEMAS_VALIDOS if str(s).strip()]
    lista_temas = "\n".join(f"- {s}" for s in subtemas)

    prompt = f"""Te voy a dar una pregunta de un alumno de matemática. Tu única tarea es clasificarla seleccionando EXCLUSIVAMENTE uno de los temas de la lista o devolver 'FUERA_DE_ESTRUCTURA'.

Lista de temas válidos:
{lista_temas}

Regla de oro: Responde ÚNICAMENTE con el nombre del tema, sin introducciones, sin puntos ni texto extra.

Ejemplos:
Pregunta: "Qué es una derivada" -> Derivadas
Pregunta: "Explicame el vector normal a la superficie" -> Plano Tangente
Pregunta: "Quiero cocinar un keke" -> FUERA_DE_ESTRUCTURA

Pregunta a clasificar: "{pregunta_limpia}"
Respuesta:"""

    try:
        response = ollama_sync.generate(
            model=LLM_MODEL,
            prompt=prompt,
            # mismo num_ctx que el chat: si difiere, Ollama recarga el modelo en cada llamada
            options={"temperature": 0, "num_ctx": NUM_CTX, "num_predict": 32},
            keep_alive=-1,
        )

        bruta = response["response"].strip().replace("Respuesta:", "").strip()
        print(f"--> [DEBUG OLLAMA OUT] El modelo respondió textualmente: '{bruta}'")

        linea = bruta.split("\n")[0].strip().strip("\"'`. ").lower()
        if not linea or "fuera_de_estructura" in linea:
            return "FUERA_DE_ESTRUCTURA"

        # 1) coincidencia exacta (sin distinguir mayúsculas)
        for s in subtemas:
            if s.lower() == linea:
                print(f"--> [DEBUG MATCH] Mapeado a: '{s}'")
                return s

        # 2) el modelo agregó texto extra: elegimos el subtema más largo que aparezca mencionado
        candidatos = [s for s in subtemas if s.lower() in bruta.lower()]
        if candidatos:
            elegido = max(candidatos, key=len)
            print(f"--> [DEBUG MATCH] Mapeado a: '{elegido}'")
            return elegido

        return "FUERA_DE_ESTRUCTURA"

    except Exception as e:
        print(f"Error en clasificación: {e}")
        return "FUERA_DE_ESTRUCTURA"


# --- ENDPOINT PRINCIPAL MODIFICADO ---
@app.post("/api/chat")
async def chat_endpoint(chat_data: ChatRequest, request: Request):
    loop = asyncio.get_event_loop()
    user_hash = hashear_usuario(chat_data.user_id)

    print("\n================ DATO RECIBIDO DEL FRONT ================")
    print(f"Pregunta de: {chat_data.user_id} (sesión {limpiar_session_id(chat_data.session_id) or '-'}) -> '{chat_data.pregunta}'")
    print("=========================================================\n")

    # --- FICHAS DOCENTES (fuente principal) ---
    # Búsqueda en memoria sobre 63 fichas: tarda milisegundos, no hace falta un hilo aparte.
    session_id = limpiar_session_id(chat_data.session_id)
    if MOCK_LLM:
        async def generador_maqueta():
            try:
                texto = respuesta_maqueta(chat_data.pregunta, chat_data.confidence)
            except Exception as e:
                yield f"\n[Error en el servidor: {e}]"
                return
            await asyncio.sleep(0.4)   # "pensando" antes del primer token
            partes = re.findall(r"\S+\s*", texto)
            for i in range(0, len(partes), 3):
                if await request.is_disconnected():
                    return
                yield "".join(partes[i:i + 3])
                await asyncio.sleep(MOCK_DELAY)
            try:
                await loop.run_in_executor(
                    executor, registrar_log, user_hash, chat_data.course_id, chat_data.role, "maqueta",
                    chat_data.pregunta, texto, session_id, "maqueta", "", 0, None,
                    NOMBRES_NIVEL.get(chat_data.confidence, str(chat_data.confidence)))
            except Exception as e:
                print(f"ERROR AL REGISTRAR LOG: {e}")
        return StreamingResponse(generador_maqueta(), media_type="text/plain")
    historial, resumen_conv, previas = preparar_conversacion(chat_data.historial)
    print(f"--> [HISTORIAL] {len(historial)} mensajes recientes ({sum(len(m['content']) for m in historial)} caracteres)"
          + (f" + resumen de la sesión ({len(resumen_conv)} caracteres)" if resumen_conv else ""))

    # Normalmente se busca con la pregunta tal cual. Si no aparece ninguna ficha y hay una pregunta previa, puede ser una
    # repregunta ("no entendí por qué dividiste por 5"): se reintenta con la pregunta anterior + la actual.
    consulta = chat_data.pregunta
    fichas = []
    ancla = None   # pregunta anterior cuyo ejercicio sigue vigente (de ahi se heredan fichas y busqueda en el libro)
    es_cortesia = CORTESIA_RE.match(chat_data.pregunta.strip())
    es_corta = bool(previas) and len(chat_data.pregunta.split()) <= 8 and not es_cortesia
    seguimiento = bool(previas) and not es_cortesia and _es_seguimiento(chat_data.pregunta)
    dice_primero = bool(re.search(r"\bprimer[oa]?\b", _norm_simple(chat_data.pregunta)))   # "volvamos al primer ejercicio": no se ancla a la pregunta inmediata
    if USE_FICHAS and not es_cortesia:
        try:
            if es_corta and not dice_primero:   # repregunta corta ("y con respecto a x?"): primero con el contexto de la pregunta anterior
                fichas = buscar_fichas_repregunta(consulta, previas[-1], limite=FICHAS_MAX)
                if fichas:
                    ancla = previas[-1]
            if not fichas:
                fichas = buscar_fichas(consulta, limite=FICHAS_MAX)
                if fichas and es_corta and fichas[0]["score"] < ABS_CORTA:
                    fichas = []   # coincidencia floja en un mensaje breve con historial: casi seguro ruido
            if not fichas and previas and not es_corta and not dice_primero:
                fichas = buscar_fichas_repregunta(consulta, previas[-1], limite=FICHAS_MAX)
                if fichas:
                    ancla = previas[-1]
            if not fichas and seguimiento:   # no se entiende sola: se hereda el ejercicio de las ultimas preguntas
                candidatas = list(reversed(previas[-3:]))
                if re.search(r"\bprimer[oa]?\b", _norm_simple(chat_data.pregunta)):
                    candidatas = [previas[0]] + candidatas   # "volvamos al primer ejercicio": el ejercicio original
                for q in candidatas:
                    f_prev = buscar_fichas(q, limite=FICHAS_MAX)
                    if f_prev:
                        fichas, ancla = f_prev, q
                        # además del ejercicio heredado, la ficha del concepto que se pregunta ahora, si coincide con claridad
                        ids_prev = {f["id"] for f in f_prev[:2]}
                        extra = [dict(f, score=round(sc, 2), score_norm=round(nn, 2)) for sc, nn, f in puntuar_fichas(chat_data.pregunta)[:3]
                                 if f["id"] not in ids_prev and sc >= ABS_CORTA][:1]
                        fichas = (f_prev[:2] + extra)[:FICHAS_MAX]
                        break
            # Objecion o referencia explicita a lo ya dicho ("te equivocaste", "volvamos al primero"): el tema vigente es el del
            # ejercicio en curso. Se priorizan sus fichas y de la pregunta actual se agrega, como mucho, una con puntaje alto.
            propia_fuerte = bool(fichas) and fichas[0]["score"] >= 12 and not ancla and not _es_objecion(chat_data.pregunta) \
                and not re.search(r"\bprimer[oa]?\b", _norm_simple(chat_data.pregunta))   # pregunta nueva y bien identificada
            if _trae_funcion_propia(chat_data.pregunta) and not _es_objecion(chat_data.pregunta) and not ancla:
                propia_fuerte = True   # trae su propia función: ejercicio nuevo, no se heredan fichas del anterior
            if previas and fichas and not propia_fuerte and (not ancla or _referencia_fuerte(ancla) or _es_objecion(ancla)) \
                    and (_referencia_fuerte(chat_data.pregunta) or _es_objecion(chat_data.pregunta)):
                memo = {}

                def _tema(i):
                    """Fichas del ejercicio vigente en la pregunta previas[i]: si esa pregunta era a su vez una repregunta
                    ("volvamos al primer ejercicio"), se resuelve con las anteriores, no con su propio texto."""
                    if i in memo:
                        return memo[i]
                    q = previas[i]
                    f = buscar_fichas(q, limite=FICHAS_MAX)
                    if i > 0 and (_referencia_fuerte(q) or _es_objecion(q)):
                        base = _tema(i - 1)
                        if re.search(r"\bprimer[oa]?\b", _norm_simple(q)):
                            base = _tema(0) or base
                        if base:
                            ids_b = {x["id"] for x in base[:2]}
                            extra = [x for x in f if x["id"] not in ids_b and x["score"] >= ABS_EXTRA][:1]
                            f = (base[:2] + extra)[:FICHAS_MAX]
                    memo[i] = f
                    return f

                n_prev = len(previas)
                if re.search(r"\bprimer[oa]?\b", _norm_simple(chat_data.pregunta)):
                    orden = [0] + list(range(n_prev - 1, 0, -1))
                else:
                    orden = list(range(n_prev - 1, max(n_prev - 7, -1), -1))
                for i in orden:
                    f_prev = _tema(i)
                    if f_prev:
                        ids_prev = {f["id"] for f in f_prev[:2]}
                        extra = [f for f in fichas if f["id"] not in ids_prev and f["score"] >= ABS_EXTRA][:1]
                        fichas = (f_prev[:2] + extra)[:FICHAS_MAX]
                        ancla = previas[i]
                        break
            if ancla:
                print("--> [FICHAS] Repregunta: se heredó el contexto de la pregunta anterior.")
        except Exception as e:
            print(f"--> [FICHAS] Error en la búsqueda, se continúa sin fichas: {e}")
    if seguimiento and consulta == chat_data.pregunta:   # el libro tambien se busca con el tema del ejercicio
        consulta = (ancla or previas[-1]) + "\n" + chat_data.pregunta
    elif ancla:
        consulta = ancla + "\n" + chat_data.pregunta
    if fichas:
        print("--> [FICHAS] " + ", ".join(f"{f['id']} (puntaje {f['score']}, norm {f['score_norm']})" for f in fichas))
    else:
        print("--> [FICHAS] Ninguna ficha relevante: se responde con el libro (OpenStax).")

    # --- BÚSQUEDA LOCAL DIRECTA EN PDF (RAG) ---
    print("3. Consultando biblioteca de PDFs con la pregunta directa...")
    inicio_rag = time.perf_counter()

    # [FIX] Antes: limite_chunks=5 fijo (el comentario decía 2) y sin tope de tamaño,
    # lo que desbordaba la ventana de contexto de phi3 y truncaba el prompt en silencio.
    detalle_libro = []   # fragmentos de OpenStax recuperados (para el registro de fuentes)
    contexto_pdf = "" if es_cortesia else await loop.run_in_executor(
        executor, lambda: buscar_en_pdf(_consulta_libro(consulta), limite_chunks=RAG_CHUNKS_CON_FICHAS if fichas else RAG_CHUNKS, detalle=detalle_libro)
    )
    if isinstance(contexto_pdf, (list, tuple)):
        contexto_pdf = "\n\n---\n\n".join(str(c) for c in contexto_pdf)
    contexto_pdf = str(contexto_pdf).strip() if contexto_pdf else ""
    if len(contexto_pdf) > MAX_CONTEXT_CHARS:
        print(f"--> [AVISO] Contexto PDF recortado de {len(contexto_pdf)} a {MAX_CONTEXT_CHARS} caracteres.")
        contexto_pdf = contexto_pdf[:MAX_CONTEXT_CHARS]

    print(f"⏱️ [TIEMPO] Búsqueda local en PDF: {time.perf_counter() - inicio_rag:.4f} segundos")

    # --- REGISTRO DE FUENTES: qué material se le entregó realmente al modelo en esta consulta ---
    # Prioridad acordada: fichas docentes -> OpenStax -> conocimiento general del modelo.
    for frag in detalle_libro:
        # un fragmento recortado por MAX_CONTEXT_CHARS no llegó (completo) al modelo
        frag["enviado"] = frag["texto"][:120] in contexto_pdf
    libro_enviado = [f for f in detalle_libro if f["enviado"]] if contexto_pdf else []
    if fichas and libro_enviado:
        fuente_log = "FICHA+OPENSTAX"
    elif fichas:
        fuente_log = "FICHA"
    elif libro_enviado:
        fuente_log = "OPENSTAX"
    else:
        fuente_log = "CORTESIA" if es_cortesia else "NINGUNA"
    fichas_ids_log = ",".join(f["id"] for f in fichas)
    sin_doc_log = 0 if (fichas or libro_enviado or es_cortesia) else 1
    fragmentos_log = json.dumps({
        "fichas": [{"id": f["id"], "titulo": f["titulo"], "score": f.get("score"), "score_norm": f.get("score_norm"),
                    "texto": formatear_fichas([f])} for f in fichas],
        "openstax": detalle_libro,
        "consulta_de_busqueda": consulta if consulta != chat_data.pregunta else None,
        "salvaguardas": [n["id"] for n in salvaguardas(chat_data.pregunta, *previas[-3:])],
        "fichas_version": (estado_fichas() or {}).get("version") if USE_FICHAS else None,
    }, ensure_ascii=False)
    print(f"--> [FUENTE] {fuente_log} | fichas: {fichas_ids_log or '-'} | fragmentos del libro: {len(libro_enviado)} | sin documentación: {bool(sin_doc_log)}")

    # La columna 'subtema' del log (la que ve el profesor) pasa a indicar qué fichas se usaron:
    # así, ante una respuesta incorrecta, se sabe si falló la ficha, la búsqueda o el modelo.
    tema_log = etiqueta_log(fichas) if fichas else "Consulta General / RAG"
    if fichas and contexto_pdf:
        fuente_info = "FICHAS + PDF LOCAL"
    elif fichas:
        fuente_info = "FICHAS"
    elif contexto_pdf:
        fuente_info = "PDF LOCAL (Inglés)"
    else:
        fuente_info = "CONOCIMIENTO GENERAL"

    # [FIX] El prompt del sistema depende de qué material hay (fichas / libro / ninguno)
    system_content = generar_system_prompt(chat_data.confidence, con_contexto=bool(contexto_pdf), con_fichas=bool(fichas), con_historial=bool(historial), con_objecion=bool(historial) and _es_objecion(chat_data.pregunta), resumen=resumen_conv)

    if fichas:
        bloque_libro = f"""FRAGMENTOS DEL LIBRO DE TEXTO (en inglés):
{contexto_pdf}

""" if contexto_pdf else ""
        full_prompt = f"""FICHAS DE LA CÁTEDRA:
{formatear_fichas(fichas)}

{bloque_libro}PREGUNTA DEL ESTUDIANTE:
{chat_data.pregunta}"""
    elif contexto_pdf:
        full_prompt = f"""CONTEXTO (fragmentos de un libro de texto en inglés):
{contexto_pdf}

PREGUNTA DEL ESTUDIANTE:
{chat_data.pregunta}"""
    else:
        full_prompt = chat_data.pregunta

    # Notas docentes de salvaguarda (hipotesis que el modelo suele olvidar), segun la pregunta y las previas del alumno
    notas = salvaguardas(chat_data.pregunta, *previas[-3:])
    bloque_notas = ""
    if notas:
        bloque_notas = "NOTA DOCENTE (obligatoria, tiene prioridad sobre tu conocimiento previo):\n" + "\n".join("- " + n["nota"] for n in notas) + "\n\n"
        print("--> [SALVAGUARDAS] " + ", ".join(n["id"] for n in notas))
    # Recordatorio del formato del nivel justo antes de la pregunta (el modelo sigue mejor lo que está cerca de la pregunta)
    bloque_notas += _RECORDATORIO_NIVEL.get(chat_data.confidence, _RECORDATORIO_NIVEL[1]) + "\n\n"
    if "PREGUNTA DEL ESTUDIANTE:" in full_prompt:
        full_prompt = full_prompt.replace("PREGUNTA DEL ESTUDIANTE:", bloque_notas + "PREGUNTA DEL ESTUDIANTE:", 1)
    else:
        full_prompt = bloque_notas + "PREGUNTA DEL ESTUDIANTE:\n" + full_prompt

    print(f"4. Iniciando flujo Ollama Nativo Asincrónico (Modo: {fuente_info}, modelo: {LLM_MODEL})...")

    async def generador_de_respuesta():
        respuesta_completa = ""
        tokens_generados = 0
        inicio_gen = time.perf_counter()
        primer_token = False
        cortada = False

        try:
            # 🚀 LLAMADA ASINCRÓNICA NATIVA: No bloquea el loop de FastAPI durante el prefill
            # [FIX] keep_alive va como argumento de nivel superior (dentro de options Ollama lo ignora).
            response_stream = await ollama_async.chat(
                model=LLM_MODEL,
                messages=[{'role': 'system', 'content': system_content}] + historial + [
                    {'role': 'user', 'content': full_prompt},
                ],
                options=GEN_OPTIONS,
                keep_alive=-1,
                stream=True
            )

            # 🌟 Iteramos usando 'async for' para liberar recursos mientras llega cada token
            async for chunk in response_stream:
                if await request.is_disconnected():
                    print("!!! CLIENTE DESCONECTADO: Cancelando Ollama en la GPU/CPU.")
                    # [FIX] Cerramos el stream explícitamente para que Ollama deje de generar
                    try:
                        await response_stream.aclose()
                    except Exception:
                        pass
                    return

                if chunk.get('done') and chunk.get('done_reason') == 'length':
                    cortada = True
                token = chunk['message']['content']
                respuesta_completa += token
                tokens_generados += 1

                if not primer_token:
                    print(f"⏱️ [TIEMPO] TTFT (Primer token real): {time.perf_counter() - inicio_gen:.4f} segundos")
                    primer_token = True

                yield token

            print(f"⏱️ [TIEMPO] Generación completa: {time.perf_counter() - inicio_gen:.4f} segundos ({tokens_generados} tokens)")
            if cortada:
                # La respuesta llegó al tope de MAX_TOKENS: se avisa (en vez de dejarla cortada sin explicación) y queda en el log.
                print(f"!!! [AVISO] Respuesta CORTADA por llegar al tope de {MAX_TOKENS} tokens. Subí MAX_TOKENS si pasa seguido.")
                aviso = "\n\n*(La respuesta se cortó por su largo. Escribí «seguí» y la continúo.)*"
                respuesta_completa += aviso
                yield aviso

        except Exception as e:
            print(f"ERROR EN STREAM: {e}")
            yield f"\n[Error en el servidor: {str(e)}]"
            return

        # Registro en BD (la respuesta ya fue entregada completa al alumno)
        # [FIX] Antes estaba dentro del mismo try: si fallaba el log, se le mostraba el error al alumno
        # pegado al final de una respuesta correcta. Ahora un fallo de log sólo se imprime en consola.
        try:
            tema = tema_log
            if CLASSIFY_TOPIC:
                tema = await loop.run_in_executor(executor, clasificar_pregunta, chat_data.pregunta)
            await loop.run_in_executor(
                executor,
                registrar_log,
                user_hash,
                chat_data.course_id,
                chat_data.role,
                tema,
                chat_data.pregunta,
                respuesta_completa,
                session_id,
                fuente_log,
                fichas_ids_log,
                sin_doc_log,
                fragmentos_log,
                NOMBRES_NIVEL.get(chat_data.confidence, str(chat_data.confidence))
            )
        except Exception as e:
            print(f"ERROR AL REGISTRAR LOG: {e}")

    return StreamingResponse(generador_de_respuesta(), media_type="text/plain")

@app.on_event("shutdown")
def shutdown_event():
    print("Cerrando servidor... Matando procesos colgados de Ollama.")
    executor.shutdown(wait=False)
    # OPCIONAL: Si estás en Windows y querés matar a Ollama al cerrar todo
    # os.system("taskkill /IM ollama_llama_server.exe /F")

# Inicializamos la lectura del archivo de configuración que creaste recién
CONFIG_LTI_PATH = os.path.join(os.path.dirname(__file__), 'lti_config.json')
tool_conf = ToolConfJsonFile(CONFIG_LTI_PATH)

# ENDPOINT 1: Inicio del flujo OIDC
@app.api_route("/lti/login", methods=["GET", "POST"])
async def lti_login(request: Request):
    try:
        oidc_login = CustomFastAPIOIDCLogin(request, tool_conf)
        target_link_uri = "http://127.0.0.1:8000/lti/launch"
        return oidc_login.redirect(target_link_uri)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Error en Login OIDC: {str(e)}")


# ENDPOINT 2: Lanzamiento definitivo
@app.post("/lti/launch")
async def lti_launch(request: Request, state: str = Form(...), id_token: str = Form(...)):
    try:
        form_data = {"state": state, "id_token": id_token}
        message_launch = CustomFastAPIMessageLaunch(request, tool_conf, form_data)
        launch_data = message_launch.get_launch_data()
        
        user_name = launch_data.get('name', 'Usuario_LTI')
        user_email = launch_data.get('email', '')  # Email que manda Moodle
        
        # --- VALIDACIÓN CON TU DATABASE.PY ---
        if not user_email or not es_profesor_autorizado(user_email):
            print(f"\n[ACCESO DENEGADO] {user_name} ({user_email}) intentó entrar pero no es profesor autorizado.")
            raise HTTPException(
                status_code=403, 
                detail="Acceso denegado: Tu cuenta no está registrada como profesor autorizado."
            )
        # --------------------------------------

        context = launch_data.get('https://purl.imsglobal.org/spec/lti/claim/context', {})
        course_title = context.get('title', 'Curso_Test')
        
        print(f"\n[LTI ACCESO PROFESOR] {user_name} ({user_email}) validado correctamente.")
        
        # Redirección al frontend pasándole el rol para que la interfaz sepa que es un profe
        frontend_url = f"http://localhost:5173/chat?user={user_name}&course={course_title}&role=professor"
        return RedirectResponse(url=frontend_url, status_code=303)
        
    except HTTPException as http_ex:
        raise http_ex
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Fallo en validación de Token Moodle: {str(e)}")


# ENDPOINT 3: JWKS
@app.get("/lti/jwks")
async def lti_jwks():
    return tool_conf.get_jwks()

@app.post("/api/feedback", status_code=201)
async def guardar_feedback_profesor(data: FeedbackProfesorRequest):
    """
    Endpoint para que los profesores validen o corrijan las respuestas del bot.
    Almacena los datos de auditoría de forma relacional en la base de datos.
    """
    # Validación rápida de la calificación
    if data.calificacion not in ["positivo", "negativo"]:
        raise HTTPException(
            status_code=400, 
            detail="La calificación es inválida. Debe ser exactamente 'positivo' o 'negativo'."
        )
        
    try:
        # 🌟 EL MAPEO CLAVE:
        # Pasamos las variables del Front (pregunta_original) a los parámetros de la DB (pregunta)
        registrar_feedback_profesor(
            email=data.email,
            pregunta=data.pregunta_original,       # Mapeado a 'pregunta' que sí existe en la DB
            respuesta=data.respuesta_bot,          # Mapeado a 'respuesta' que sí existe en la DB
            calificacion=data.calificacion,
            correccion=data.correccion_sugerida    # Mapeado a 'correccion'
        )
        return {
            "status": "success", 
            "message": "Feedback de auditoría pedagógica registrado correctamente."
        }
        
    except Exception as e:
        print(f"--> [ERROR CRÍTICO DB]: {str(e)}")
        if "FOREIGN KEY" in str(e) or "constraint failed" in str(e):
            raise HTTPException(
                status_code=400,
                detail=f"Error de integridad: El email '{data.email}' no corresponde a un profesor autorizado."
            )
        raise HTTPException(
            status_code=500, 
            detail=f"Error interno al procesar el guardado en la base de datos: {str(e)}"
        )

@app.get("/api/sesion/{codigo}")
async def obtener_sesion(codigo: str):
    """Devuelve la conversación guardada bajo un código de sesión, para retomarla desde otro dispositivo.
    Sólo devuelve preguntas y respuestas (nunca el identificador del alumno)."""
    sid = limpiar_session_id(codigo)
    if not sid:
        raise HTTPException(status_code=400, detail="Código inválido.")
    try:
        conn = get_connection()
        filas = conn.execute(
            "SELECT pregunta, respuesta FROM chat_logs WHERE session_id = ? ORDER BY id ASC", (sid,)
        ).fetchall()
        conn.close()
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error al leer la conversación: {str(e)}")
    if not filas:
        raise HTTPException(status_code=404, detail="No encontré ninguna conversación con ese código.")
    mensajes = []
    for pregunta, respuesta in filas:
        mensajes.append({"role": "user", "text": pregunta})
        mensajes.append({"role": "ai", "text": respuesta})
    return {"session_id": sid, "mensajes": mensajes}

@app.get("/api/usuario/{usuario_id}/sesiones")
async def sesiones_de_usuario(usuario_id: str):
    """Lista las conversaciones guardadas de un usuario (para la barra lateral del chat), la más reciente primero.
    El usuario se identifica con el mismo ID numérico que usa el frontend (ej. 4821 -> user_id «alumno-4821»)."""
    uid = re.sub(r"[^A-Za-z0-9]", "", usuario_id or "")[:20]
    if not uid:
        raise HTTPException(status_code=400, detail="ID inválido.")
    user_hash = hashear_usuario(f"alumno-{uid}")
    try:
        conn = get_connection()
        filas = conn.execute(
            """SELECT c.session_id, MIN(c.timestamp), MAX(c.timestamp), COUNT(*),
                      (SELECT pregunta FROM chat_logs c2 WHERE c2.user_id = c.user_id AND c2.session_id = c.session_id
                       ORDER BY c2.id ASC LIMIT 1)
               FROM chat_logs c WHERE c.user_id = ? AND c.session_id IS NOT NULL AND c.session_id != ''
               GROUP BY c.session_id ORDER BY MAX(c.id) DESC LIMIT 100""", (user_hash,)).fetchall()
        conn.close()
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error al leer las conversaciones: {str(e)}")
    return {"usuario": uid, "sesiones": [
        {"session_id": r[0], "inicio": r[1], "ultimo": r[2], "mensajes": r[3], "titulo": (r[4] or "").strip()[:80]} for r in filas]}


@app.get("/api/logs-maestros")
async def obtener_logs_para_profesores(email_profesor: str):
    # Validamos primero con tu función local si es un profesor activo
    if not es_profesor_autorizado(email_profesor):
        raise HTTPException(status_code=403, detail="Acceso denegado: No eres un profesor autorizado.")
        
    try:
        conn = get_connection()
        cursor = conn.cursor()
        # Traemos el historial de lo que preguntaron los alumnos
        cursor.execute("SELECT id, user_id, course_id, role, subtema, pregunta, respuesta, timestamp, session_id, fuente, fichas_ids, sin_documentacion, fragmentos, nivel FROM chat_logs ORDER BY id DESC")
        rows = cursor.fetchall()
        conn.close()
        
        logs = []
        for row in rows:
            logs.append({
                "id": row[0],
                "user_id": row[1],
                "course_id": row[2],
                "role": row[3],
                "subtema": row[4],
                "pregunta_original": row[5], # Mapeado para que Lovable lo lea directo
                "respuesta_bot": row[6],      # Mapeado para que Lovable lo lea directo
                "timestamp": row[7],
                "session_id": row[8],
                "fuente": row[9],
                "fichas_ids": row[10],
                "sin_documentacion": row[11],
                "fragmentos": json.loads(row[12]) if row[12] else None,
                "nivel": row[13]
            })
        return logs
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error al leer los logs: {str(e)}")