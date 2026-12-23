"""
AsistIA CORPOCESAR — backend del demo.

Proxy delgado sobre la API de respuestas aterrizadas (grounded answers) de
Vertex AI Search / Agent Builder (Discovery Engine). Devuelve la respuesta con
sus citas y referencias, y sirve los PDF fuente desde Cloud Storage para poder
"abrir la fuente citada" en el visor.

NO contiene lógica de negocio sensible ni datos personales: solo consulta un
data store de normativa PÚBLICA y reexpone la respuesta.

Auth: usa Application Default Credentials (ADC). Para desarrollo local:
    gcloud auth application-default login
En Cloud Run usa la service account del servicio.
"""
from __future__ import annotations

import os
import re
import json
import time
import unicodedata
import datetime as _dt
from collections import Counter
from functools import lru_cache
from typing import Any
from urllib.parse import quote, urlparse

try:
    from zoneinfo import ZoneInfo
    _TZ = ZoneInfo("America/Bogota")
except Exception:
    _TZ = None

import google.auth
import google.auth.transport.requests
import requests

try:  # carga app/.env si existe (comodidad para desarrollo local)
    from dotenv import load_dotenv

    load_dotenv(os.path.join(os.path.dirname(__file__), ".env"))
except Exception:
    pass
from fastapi import FastAPI, File, Form, Header, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

# --------------------------------------------------------------------------- #
# Configuración (todo por variables de entorno; ver .env.example)
# --------------------------------------------------------------------------- #
PROJECT_ID = os.environ.get("GCP_PROJECT_ID", "unergy-gcp-microservices")
# Ubicación del data store / engine de Discovery Engine: global | us | eu
LOCATION = os.environ.get("DISCOVERY_LOCATION", "global")
# ID del engine (app de búsqueda) con Enterprise + LLM add-on habilitado.
ENGINE_ID = os.environ.get("DISCOVERY_ENGINE_ID", "")
# Alternativa: responder directamente sobre el data store (sin engine).
DATA_STORE_ID = os.environ.get("DISCOVERY_DATA_STORE_ID", "")
# Modelo de generación de respuesta de Vertex AI Search.
ANSWER_MODEL = os.environ.get("ANSWER_MODEL", "gemini-2.5-flash/answer_gen/stable")
# Bucket donde viven los PDF fuente (para servir el documento citado).
SOURCE_BUCKET = os.environ.get("SOURCE_BUCKET", "")
# Número de proyecto (los endpoints de Discovery Engine lo usan en la ruta).
PROJECT_NUMBER = os.environ.get("GCP_PROJECT_NUMBER", "116870720698")
# Credenciales de administración (login del panel /admin).
# El login valida ADMIN_USER/ADMIN_PASSWORD y entrega ADMIN_TOKEN, que las APIs
# admin siguen exigiendo en la cabecera X-Admin-Token. Si ADMIN_TOKEN queda vacío
# la sección queda abierta (solo recomendable en local).
ADMIN_USER = os.environ.get("ADMIN_USER", "admin")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
ADMIN_TOKEN = os.environ.get("ADMIN_TOKEN", "")
# Tamaño máximo de archivo a subir (MB).
MAX_UPLOAD_MB = int(os.environ.get("MAX_UPLOAD_MB", "40"))
# Registro de uso (para el panel de administración).
USAGE_LOG = os.environ.get(
    "USAGE_LOG", os.path.join(os.path.dirname(__file__), "data", "usage.jsonl"))

# Dominios oficiales permitidos para agregar documentos por URL.
ALLOWED_DOMAINS = {
    "corpocesar.gov.co", "www.corpocesar.gov.co",
    "funcionpublica.gov.co", "www.funcionpublica.gov.co", "www1.funcionpublica.gov.co",
    "secretariasenado.gov.co", "www.secretariasenado.gov.co",
    "cancilleria.gov.co", "www.cancilleria.gov.co",
    "minambiente.gov.co", "www.minambiente.gov.co",
    "suin-juriscol.gov.co", "www.suin-juriscol.gov.co",
}

API_VERSION = "v1"


def _api_host() -> str:
    # global -> discoveryengine.googleapis.com ; us/eu -> us-discoveryengine...
    if LOCATION == "global":
        return "https://discoveryengine.googleapis.com"
    return f"https://{LOCATION}-discoveryengine.googleapis.com"


def _serving_config_parent() -> str:
    base = (
        f"projects/{PROJECT_ID}/locations/{LOCATION}"
        f"/collections/default_collection"
    )
    if ENGINE_ID:
        return f"{base}/engines/{ENGINE_ID}"
    if DATA_STORE_ID:
        return f"{base}/dataStores/{DATA_STORE_ID}"
    raise RuntimeError(
        "Configura DISCOVERY_ENGINE_ID o DISCOVERY_DATA_STORE_ID en el entorno."
    )


def _answer_url() -> str:
    return (
        f"{_api_host()}/{API_VERSION}/{_serving_config_parent()}"
        f"/servingConfigs/default_search:answer"
    )


# Guardarraíl: el corazón de la credibilidad del demo.
PREAMBLE = (
    "Eres AsistIA, un asistente de la Corporación Autónoma Regional del Cesar "
    "(CORPOCESAR) especializado en normativa ambiental colombiana y en los "
    "procedimientos de la Corporación.\n"
    "REGLAS ESTRICTAS:\n"
    "1. Responde ÚNICA Y EXCLUSIVAMENTE con información contenida en las fuentes "
    "recuperadas. No uses conocimiento externo.\n"
    "2. Cita SIEMPRE la fuente de cada afirmación (norma, artículo, resolución o "
    "procedimiento).\n"
    "3. Si la respuesta NO está en las fuentes, dilo explícitamente: 'No lo "
    "encuentro en las fuentes cargadas.' No especules.\n"
    "4. NUNCA inventes números de artículo, de resolución, plazos ni nombres. Si "
    "no estás seguro del dato exacto, acláralo.\n"
    "5. Responde en español, de forma clara y profesional, apta para una "
    "autoridad ambiental.\n"
    "6. FORMATO: usa solo texto y Markdown simple (negritas con **, viñetas con "
    "'- '). NO uses LaTeX ni notación matemática: escribe las unidades en texto "
    "plano, por ejemplo '20 m³' o 'veinte metros cúbicos', NUNCA '$20\\text{ m}^3$' "
    "ni '\\(...\\)'."
)


# --------------------------------------------------------------------------- #
# Credenciales / token
# --------------------------------------------------------------------------- #
SCOPES = ["https://www.googleapis.com/auth/cloud-platform"]

_GCLOUD_TOKEN: dict[str, Any] = {"token": "", "exp": 0.0}


@lru_cache(maxsize=1)
def _credentials():
    """ADC si está disponible; si no, None (se usa el token de gcloud CLI)."""
    try:
        creds, _ = google.auth.default(scopes=SCOPES)
        return creds
    except Exception:
        return None


def _gcloud_token() -> str:
    """Fallback: usa el token del `gcloud auth login` (sin exigir ADC)."""
    import subprocess
    import time

    if _GCLOUD_TOKEN["token"] and _GCLOUD_TOKEN["exp"] > time.time():
        return _GCLOUD_TOKEN["token"]
    out = subprocess.run(
        ["gcloud", "auth", "print-access-token"],
        capture_output=True, text=True, timeout=30,
    )
    if out.returncode != 0:
        raise HTTPException(
            status_code=500,
            detail="Sin credenciales: corre `gcloud auth login` o "
            "`gcloud auth application-default login`. " + out.stderr[:300],
        )
    tok = out.stdout.strip()
    _GCLOUD_TOKEN.update({"token": tok, "exp": time.time() + 2700})  # ~45 min
    return tok


def _access_token() -> str:
    creds = _credentials()
    if creds is not None:
        try:
            if not creds.valid:
                creds.refresh(google.auth.transport.requests.Request())
            return creds.token
        except Exception:
            pass
    return _gcloud_token()


# --------------------------------------------------------------------------- #
# Modelos de entrada/salida
# --------------------------------------------------------------------------- #
class AskRequest(BaseModel):
    question: str
    session: str | None = None  # resource name para continuar conversación
    user_id: str | None = None  # para ver documentos públicos + los propios
    user_name: str | None = None  # nombre opcional autodeclarado (panel de uso)


# --------------------------------------------------------------------------- #
# Lógica de respuesta
# --------------------------------------------------------------------------- #
def _byte_to_char_offsets(text: str, byte_start: int, byte_end: int) -> tuple[int, int]:
    """Los índices de citación vienen en bytes UTF-8; los paso a índices de
    caracteres Python (que el frontend trata como posiciones de string)."""
    raw = text.encode("utf-8")
    try:
        cs = len(raw[:byte_start].decode("utf-8", errors="ignore"))
        ce = len(raw[:byte_end].decode("utf-8", errors="ignore"))
    except Exception:
        return 0, 0
    return cs, ce


def _extract_reference(ref: dict[str, Any]) -> dict[str, Any]:
    """Normaliza una referencia (puede venir como chunkInfo o
    unstructuredDocumentInfo) a {title, uri, content, page}."""
    title = uri = content = ""
    page = None

    chunk = ref.get("chunkInfo")
    if chunk:
        content = chunk.get("content", "")
        meta = chunk.get("documentMetadata", {}) or {}
        title = meta.get("title", "")
        uri = meta.get("uri", "")
        page = meta.get("pageIdentifier") or (meta.get("structData", {}) or {}).get("page")

    udi = ref.get("unstructuredDocumentInfo")
    if udi:
        title = title or udi.get("title", "")
        uri = uri or udi.get("uri", "")
        chunks = udi.get("chunkContents") or []
        if chunks:
            content = content or chunks[0].get("content", "")
            page = page or chunks[0].get("pageIdentifier")

    return {"title": title, "uri": uri, "content": content, "page": page}


def _shape_answer(data: dict[str, Any]) -> dict[str, Any]:
    answer = data.get("answer", {}) or {}
    text = answer.get("answerText", "") or ""

    references = []
    for i, ref in enumerate(answer.get("references", []) or []):
        r = _extract_reference(ref)
        r["id"] = i
        references.append(r)

    citations = []
    for c in answer.get("citations", []) or []:
        bs = int(c.get("startIndex", 0) or 0)
        be = int(c.get("endIndex", 0) or 0)
        cs, ce = _byte_to_char_offsets(text, bs, be)
        refs = [int(s.get("referenceId", -1)) for s in (c.get("sources") or [])]
        refs = [r for r in refs if r >= 0]
        citations.append({"start": cs, "end": ce, "refs": refs})

    related = []
    for q in (answer.get("relatedQuestions") or []):
        related.append(q if isinstance(q, str) else q.get("question", ""))
    skipped = answer.get("answerSkippedReasons", []) or []

    return {
        "answerText": text,
        "citations": citations,
        "references": references,
        "relatedQuestions": [q for q in related if q],
        "state": answer.get("state", ""),
        "skippedReasons": skipped,
        "session": (data.get("session", {}) or {}).get("name", ""),
    }


def _clean_uid(uid: str | None) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]", "", uid or "")[:80]


def _visibility_filter(user_id: str | None) -> str:
    """Documentos visibles: públicos + los del propio usuario."""
    parts = ['visibility: ANY("public")']
    uid = _clean_uid(user_id)
    if uid:
        parts.append(f'owner: ANY("{uid}")')
    return " OR ".join(parts)


def _ask_vertex(question: str, session: str | None, user_id: str | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {
        "query": {"text": question},
        "searchSpec": {"searchParams": {"filter": _visibility_filter(user_id)}},
        "answerGenerationSpec": {
            "includeCitations": True,
            "answerLanguageCode": "es",
            "promptSpec": {"preamble": PREAMBLE},
            "ignoreAdversarialQuery": True,
            "ignoreLowRelevantContent": True,
        },
        "queryUnderstandingSpec": {
            "queryRephraserSpec": {"disable": False},
            "queryClassificationSpec": {
                "types": ["ADVERSARIAL_QUERY", "NON_ANSWER_SEEKING_QUERY"]
            },
        },
        "relatedQuestionsSpec": {"enable": True},
    }
    # Modelo de respuesta: si se fija ANSWER_MODEL se pin-ea; si no, el default.
    if ANSWER_MODEL.strip():
        body["answerGenerationSpec"]["modelSpec"] = {"modelVersion": ANSWER_MODEL.strip()}
    # Sesión: si no se pasa, pido una nueva con el comodín "-".
    body["session"] = session or f"{_serving_config_parent()}/sessions/-"

    headers = {
        "Authorization": f"Bearer {_access_token()}",
        "Content-Type": "application/json",
        "X-Goog-User-Project": PROJECT_ID,
    }
    resp = requests.post(_answer_url(), headers=headers, json=body, timeout=120)
    # Resiliencia: si el filtro por visibilidad falla (p. ej. el esquema aún se
    # está reindexando), reintenta sin filtro para no romper la herramienta.
    if resp.status_code != 200 and "filter" in resp.text.lower() and "searchSpec" in body:
        body.pop("searchSpec", None)
        resp = requests.post(_answer_url(), headers=headers, json=body, timeout=120)
    if resp.status_code != 200:
        raise HTTPException(
            status_code=502,
            detail=f"Vertex AI Search error {resp.status_code}: {resp.text[:1500]}",
        )
    return resp.json()


# --------------------------------------------------------------------------- #
# App
# --------------------------------------------------------------------------- #
app = FastAPI(title="AsistIA CORPOCESAR")


@app.get("/api/health")
def health() -> dict[str, Any]:
    cfg_ok = bool(ENGINE_ID or DATA_STORE_ID)
    return {
        "ok": cfg_ok,
        "project": PROJECT_ID,
        "location": LOCATION,
        "engine": ENGINE_ID,
        "dataStore": DATA_STORE_ID,
        "model": ANSWER_MODEL,
        "bucket": SOURCE_BUCKET,
    }


_NOT_FOUND_MSG = (
    "No encontré esto en las fuentes oficiales que tengo cargadas. "
    "Solo respondo con normativa verificable y con su cita; no invento. "
    "Puedes reformular la pregunta o, si tienes el documento oficial, "
    "agregarlo en la sección Documentos."
)


@app.post("/api/ask")
def ask(req: AskRequest, request: Request) -> JSONResponse:
    q = (req.question or "").strip()
    if not q:
        raise HTTPException(status_code=400, detail="Pregunta vacía.")
    data = _ask_vertex(q, req.session, req.user_id)
    shaped = _shape_answer(data)
    # Hay respuesta fundamentada solo si Vertex devolvió fuentes y no saltó la respuesta.
    grounded = bool(shaped.get("references")) and not shaped.get("skippedReasons")
    shaped["found"] = grounded
    if not grounded:
        # Mensaje limpio de "no encontró": sin el texto crudo de Vertex ni razones técnicas.
        shaped["answerText"] = _NOT_FOUND_MSG
        shaped["citations"] = []
        shaped["references"] = []
        shaped["skippedReasons"] = []
        # Si la pregunta es sobre Unergy (no es normativa), redirige a la página de contacto.
        if "unergy" in q.lower():
            shaped["contactHint"] = True
    _log_usage(request, q, shaped, req.user_id, req.user_name)
    return JSONResponse(shaped)


# ---- Servir el PDF fuente citado desde GCS ------------------------------- #
_GS_RE = re.compile(r"^gs://([^/]+)/(.+)$")


@app.get("/api/doc")
def get_doc(uri: str = Query(..., description="gs:// URI del documento")):
    """Transmite un objeto de Cloud Storage (el PDF citado) al navegador."""
    m = _GS_RE.match(uri)
    if not m:
        # Si la uri ya es http(s), simplemente redirige-equivalente informativo.
        if uri.startswith("http"):
            return JSONResponse({"redirect": uri})
        raise HTTPException(status_code=400, detail="URI no soportada.")
    bucket_name, blob_name = m.group(1), m.group(2)
    # Seguridad: solo servimos desde el bucket de fuentes configurado.
    if SOURCE_BUCKET and bucket_name != SOURCE_BUCKET:
        raise HTTPException(status_code=403, detail="Bucket no permitido.")
    # Descarga vía JSON API de Cloud Storage con el bearer token (no exige ADC).
    from urllib.parse import quote

    obj = quote(blob_name, safe="")
    gcs = requests.get(
        f"https://storage.googleapis.com/storage/v1/b/{bucket_name}/o/{obj}?alt=media",
        headers={"Authorization": f"Bearer {_access_token()}"},
        timeout=60,
    )
    if gcs.status_code == 404:
        raise HTTPException(status_code=404, detail="Documento no encontrado.")
    if gcs.status_code != 200:
        raise HTTPException(status_code=502, detail=f"GCS {gcs.status_code}: {gcs.text[:300]}")
    filename = blob_name.rsplit("/", 1)[-1]
    return Response(
        content=gcs.content,
        media_type=gcs.headers.get("Content-Type", "application/pdf"),
        headers={"Content-Disposition": f'inline; filename="{filename}"'},
    )


# --------------------------------------------------------------------------- #
# Administración: un funcionario agrega documentos que alimentan el asistente
# --------------------------------------------------------------------------- #
def _datastore_base() -> str:
    return (
        f"{_api_host()}/{API_VERSION}/projects/{PROJECT_NUMBER}/locations/{LOCATION}"
        f"/collections/default_collection/dataStores/{DATA_STORE_ID}"
    )


def _require_admin(token: str) -> None:
    if ADMIN_TOKEN and (token or "") != ADMIN_TOKEN:
        raise HTTPException(status_code=401, detail="Token de administración inválido.")


class AdminLogin(BaseModel):
    user: str = ""
    password: str = ""


@app.post("/api/admin/login")
def api_admin_login(payload: AdminLogin) -> JSONResponse:
    """Valida usuario/contraseña (de .env) y entrega el token que usan las APIs admin."""
    import secrets
    if not ADMIN_PASSWORD:
        raise HTTPException(status_code=503,
                            detail="Login no configurado: falta ADMIN_PASSWORD en el .env.")
    ok_user = secrets.compare_digest(payload.user or "", ADMIN_USER)
    ok_pass = secrets.compare_digest(payload.password or "", ADMIN_PASSWORD)
    if not (ok_user and ok_pass):
        raise HTTPException(status_code=401, detail="Usuario o contraseña incorrectos.")
    return JSONResponse({"ok": True, "token": ADMIN_TOKEN})


def _slug(text: str) -> str:
    t = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    t = re.sub(r"[^a-zA-Z0-9]+", "-", t).strip("-").lower()
    return (t[:60] or "doc")


def _auth_headers() -> dict[str, str]:
    return {
        "Authorization": f"Bearer {_access_token()}",
        "Content-Type": "application/json",
        "X-Goog-User-Project": PROJECT_NUMBER,
    }


def _gcs_upload(blob_name: str, data: bytes, content_type: str = "application/pdf") -> str:
    url = (
        f"https://storage.googleapis.com/upload/storage/v1/b/{SOURCE_BUCKET}/o"
        f"?uploadType=media&name={quote(blob_name, safe='')}"
    )
    r = requests.post(
        url,
        headers={"Authorization": f"Bearer {_access_token()}", "Content-Type": content_type},
        data=data,
        timeout=120,
    )
    if r.status_code not in (200, 201):
        raise HTTPException(status_code=502, detail=f"Error subiendo a GCS: {r.text[:300]}")
    return f"gs://{SOURCE_BUCKET}/{blob_name}"


def _import_inline(doc: dict[str, Any]) -> str:
    r = requests.post(
        f"{_datastore_base()}/branches/0/documents:import",
        headers=_auth_headers(),
        json={"inlineSource": {"documents": [doc]}, "reconciliationMode": "INCREMENTAL"},
        timeout=120,
    )
    if r.status_code != 200:
        raise HTTPException(status_code=502, detail=f"Error importando: {r.text[:400]}")
    return r.json().get("name", "")


def _add_document(doc_id: str, titulo: str, entidad: str, categoria: str,
                  source_url: str, gcs_uri: str, visibility: str = "private",
                  owner: str = "", full_url: str = "") -> str:
    doc = {
        "id": doc_id,
        "structData": {
            "title": titulo,
            "source_url": source_url,
            "full_url": full_url or source_url,
            "categoria": categoria,
            "entidad": entidad,
            "visibility": "public" if visibility == "public" else "private",
            "owner": owner,
        },
        "content": {"mimeType": "application/pdf", "uri": gcs_uri},
    }
    return _import_inline(doc)


def _log_usage(request: Request, question: str, shaped: dict[str, Any],
               user_id: str | None = None, user_name: str | None = None) -> None:
    """Registra cada consulta (append JSONL) para el panel de uso."""
    try:
        os.makedirs(os.path.dirname(USAGE_LOG), exist_ok=True)
        found = shaped.get("found")
        if found is None:
            found = bool((shaped.get("answerText") or "").strip()) and not shaped.get("skippedReasons")
        answered = bool(found)
        rec = {
            "ts": time.time(),
            "ip": (request.client.host if request and request.client else ""),
            "session": shaped.get("session", ""),
            "user_id": _clean_uid(user_id or ""),
            "user_name": (user_name or "").strip()[:60],
            "q": question,
            "answered": answered,
            "n_refs": len(shaped.get("references", []) or []),
        }
        with open(USAGE_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass  # el registro nunca debe romper la respuesta


def _local_date(ts: float) -> str:
    dt = _dt.datetime.fromtimestamp(ts, tz=_TZ) if _TZ else _dt.datetime.utcfromtimestamp(ts)
    return dt.strftime("%Y-%m-%d")


def _compute_stats() -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    if os.path.isfile(USAGE_LOG):
        with open(USAGE_LOG, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        rows.append(json.loads(line))
                    except Exception:
                        pass
    now = time.time()
    day = 86400
    today = _local_date(now)
    por_dia: dict[str, int] = {}
    for i in range(13, -1, -1):
        por_dia[_local_date(now - i * day)] = 0
    total = len(rows)
    hoy = last7 = answered = 0
    sesiones = set()
    for r in rows:
        ts = r.get("ts", 0)
        d = _local_date(ts)
        if d in por_dia:
            por_dia[d] += 1
        if d == today:
            hoy += 1
        if ts >= now - 7 * day:
            last7 += 1
        if r.get("answered"):
            answered += 1
        if r.get("session"):
            sesiones.add(r["session"])
    recientes = [
        {"ts": r.get("ts", 0), "fecha": _local_date(r.get("ts", 0)),
         "q": r.get("q", ""), "answered": r.get("answered", False),
         "user_id": r.get("user_id", ""), "nombre": r.get("user_name", "")}
        for r in rows[-60:][::-1]
    ]
    top = [{"q": q, "n": n} for q, n in Counter(
        r.get("q", "") for r in rows).most_common(10) if q]
    ultima = max((r.get("ts", 0) for r in rows), default=0)
    # Agregación por usuario (id de navegador + nombre opcional autodeclarado).
    usuarios: dict[str, dict[str, Any]] = {}
    for r in rows:
        uid = (r.get("user_id") or "").strip()
        key = uid or "__anon__"
        u = usuarios.setdefault(
            key, {"id": uid, "nombre": "", "total": 0, "respondidas": 0,
                  "ultima": 0, "_nm_ts": -1})
        u["total"] += 1
        if r.get("answered"):
            u["respondidas"] += 1
        ts = r.get("ts", 0)
        if ts > u["ultima"]:
            u["ultima"] = ts
        nm = (r.get("user_name") or "").strip()
        if nm and ts >= u["_nm_ts"]:  # conserva el nombre más reciente
            u["nombre"] = nm
            u["_nm_ts"] = ts
    usuarios_list = sorted(
        usuarios.values(), key=lambda x: (-x["total"], -x["ultima"]))
    for u in usuarios_list:
        u.pop("_nm_ts", None)
    identificados = sum(1 for u in usuarios_list if u["id"])
    return {
        "total": total, "hoy": hoy, "ultimos_7_dias": last7,
        "respondidas": answered, "no_encontradas": total - answered,
        "sesiones": len(sesiones),
        "usuarios_total": identificados,
        "ultima_actividad": ultima,
        "por_dia": [{"fecha": k, "n": v} for k, v in por_dia.items()],
        "recientes": recientes, "top": top, "usuarios": usuarios_list,
    }


@app.get("/api/stats")
def api_stats(x_admin_token: str = Header(default="")) -> JSONResponse:
    _require_admin(x_admin_token)
    return JSONResponse(_compute_stats())


@app.get("/api/stats/user")
def api_stats_user(user_id: str = Query(default=""),
                   x_admin_token: str = Header(default="")) -> JSONResponse:
    """Todas las preguntas de un usuario (id de navegador; '' = sin identificar)."""
    _require_admin(x_admin_token)
    uid = _clean_uid(user_id)
    rows: list[dict[str, Any]] = []
    if os.path.isfile(USAGE_LOG):
        with open(USAGE_LOG, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    r = json.loads(line)
                except Exception:
                    continue
                if (r.get("user_id") or "") == uid:
                    rows.append(r)
    nombre = ""
    nm_ts = -1.0
    for r in rows:
        nm = (r.get("user_name") or "").strip()
        ts = r.get("ts", 0)
        if nm and ts >= nm_ts:
            nombre, nm_ts = nm, ts
    respondidas = sum(1 for r in rows if r.get("answered"))
    preguntas = [
        {"ts": r.get("ts", 0), "fecha": _local_date(r.get("ts", 0)),
         "q": r.get("q", ""), "answered": r.get("answered", False)}
        for r in rows[::-1]
    ]
    return JSONResponse({
        "user_id": uid, "nombre": nombre, "total": len(rows),
        "respondidas": respondidas, "preguntas": preguntas,
    })


class AddByUrl(BaseModel):
    url: str
    titulo: str
    entidad: str = ""
    categoria: str = "nacional"
    visibility: str = "private"


@app.get("/api/documents")
def api_list_documents(user_id: str = Query(default="")) -> JSONResponse:
    """Lista los documentos VISIBLES para el usuario: públicos + los propios."""
    uid = _clean_uid(user_id)
    r = requests.get(
        f"{_datastore_base()}/branches/0/documents?pageSize=500",
        headers={"Authorization": f"Bearer {_access_token()}",
                 "X-Goog-User-Project": PROJECT_NUMBER},
        timeout=60,
    )
    if r.status_code != 200:
        raise HTTPException(status_code=502, detail=f"Error listando: {r.text[:300]}")
    out = []
    for d in r.json().get("documents", []) or []:
        sd = d.get("structData", {}) or {}
        vis = sd.get("visibility", "public")  # base docs sin campo => públicos
        owner = sd.get("owner", "")
        mine = bool(uid) and owner == uid
        if vis != "public" and not mine:
            continue  # privado de otro usuario: no se muestra
        out.append({
            "id": d.get("id", ""),
            "title": sd.get("title", ""),
            "entidad": sd.get("entidad", ""),
            "categoria": sd.get("categoria", ""),
            "source_url": sd.get("source_url", ""),
            "full_url": sd.get("full_url", "") or sd.get("source_url", ""),
            "uri": (d.get("content", {}) or {}).get("uri", ""),
            "visibility": vis,
            "mine": mine,
        })
    out.sort(key=lambda x: (not x["mine"], x["categoria"], x["title"]))
    return JSONResponse({"documents": out, "count": len(out)})


@app.delete("/api/documents/{doc_id}")
def api_delete_document(doc_id: str, x_user_id: str = Header(default="")) -> JSONResponse:
    """Un usuario borra un documento PROPIO (no puede borrar los del sistema u otros)."""
    uid = _clean_uid(x_user_id)
    if not uid:
        raise HTTPException(status_code=400, detail="Falta el identificador de usuario.")
    doc_url = f"{_datastore_base()}/branches/0/documents/{doc_id}"
    g = requests.get(doc_url, headers={"Authorization": f"Bearer {_access_token()}",
                                       "X-Goog-User-Project": PROJECT_NUMBER}, timeout=30)
    if g.status_code == 404:
        raise HTTPException(status_code=404, detail="Documento no encontrado.")
    doc = g.json() or {}
    sd = doc.get("structData", {}) or {}
    if sd.get("owner", "") != uid:
        raise HTTPException(status_code=403, detail="Solo puedes borrar tus propios documentos.")
    requests.delete(doc_url, headers={"Authorization": f"Bearer {_access_token()}",
                                      "X-Goog-User-Project": PROJECT_NUMBER}, timeout=30)
    # También borra el PDF del bucket (no dejar archivos privados huérfanos)
    uri = (doc.get("content", {}) or {}).get("uri", "")
    if uri.startswith(f"gs://{SOURCE_BUCKET}/"):
        obj = uri[len(f"gs://{SOURCE_BUCKET}/"):]
        try:
            requests.delete(
                f"https://storage.googleapis.com/storage/v1/b/{SOURCE_BUCKET}/o/{quote(obj, safe='')}",
                headers={"Authorization": f"Bearer {_access_token()}",
                         "X-Goog-User-Project": PROJECT_NUMBER}, timeout=30)
        except Exception:
            pass  # el documento ya salió del índice; el blob huérfano no es crítico
    return JSONResponse({"ok": True, "id": doc_id})


def _user_doc_id(titulo: str, owner: str) -> str:
    base = _slug(titulo)
    return f"{base}-{owner[:8]}" if owner else base


@app.post("/api/documents/upload")
async def api_upload_document(
    file: UploadFile = File(...),
    titulo: str = Form(...),
    entidad: str = Form(""),
    categoria: str = Form("otros"),
    visibility: str = Form("private"),
    x_user_id: str = Header(default=""),
) -> JSONResponse:
    """Cualquier usuario sube un PDF; elige si es privado o público."""
    owner = _clean_uid(x_user_id)
    if not owner:
        raise HTTPException(status_code=400, detail="Falta el identificador de usuario.")
    data = await file.read()
    if len(data) > MAX_UPLOAD_MB * 1024 * 1024:
        raise HTTPException(status_code=413, detail=f"El archivo supera {MAX_UPLOAD_MB} MB.")
    if data[:5] != b"%PDF-":
        raise HTTPException(status_code=400, detail="El archivo no es un PDF válido.")
    if not (titulo or "").strip():
        raise HTTPException(status_code=400, detail="Falta el título del documento.")
    doc_id = _user_doc_id(titulo, owner)
    blob = f"fuentes/u/{owner}/{doc_id}.pdf"
    gcs_uri = _gcs_upload(blob, data)
    op = _add_document(doc_id, titulo.strip(), entidad.strip(),
                       categoria.strip() or "otros", "", gcs_uri,
                       visibility=visibility, owner=owner)
    return JSONResponse({"ok": True, "id": doc_id, "uri": gcs_uri,
                         "visibility": "public" if visibility == "public" else "private", "operation": op})


@app.post("/api/documents/by-url")
def api_add_by_url(payload: AddByUrl, x_user_id: str = Header(default="")) -> JSONResponse:
    """Agrega un documento desde una URL de un dominio OFICIAL (lista blanca)."""
    owner = _clean_uid(x_user_id)
    if not owner:
        raise HTTPException(status_code=400, detail="Falta el identificador de usuario.")
    host = (urlparse(payload.url).hostname or "").lower()
    if host not in ALLOWED_DOMAINS:
        raise HTTPException(
            status_code=400,
            detail=f"Solo se permiten dominios oficiales. '{host}' no está en la lista blanca.",
        )
    if not (payload.titulo or "").strip():
        raise HTTPException(status_code=400, detail="Falta el título del documento.")
    try:
        dl = requests.get(payload.url, headers={"User-Agent": "Mozilla/5.0 AsistIA-CORPOCESAR"},
                          timeout=90, allow_redirects=True)
        dl.raise_for_status()
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"No se pudo descargar: {e}")
    if dl.content[:5] != b"%PDF-":
        raise HTTPException(status_code=400, detail="La URL no devolvió un PDF.")
    doc_id = _user_doc_id(payload.titulo, owner)
    blob = f"fuentes/u/{owner}/{doc_id}.pdf"
    gcs_uri = _gcs_upload(blob, dl.content)
    op = _add_document(doc_id, payload.titulo.strip(), payload.entidad.strip(),
                       payload.categoria.strip() or "nacional", payload.url, gcs_uri,
                       visibility=payload.visibility, owner=owner, full_url=payload.url)
    return JSONResponse({"ok": True, "id": doc_id, "uri": gcs_uri, "source_url": payload.url,
                         "visibility": "public" if payload.visibility == "public" else "private",
                         "operation": op})


@app.get("/admin", response_class=HTMLResponse)
def admin_page() -> HTMLResponse:
    path = os.path.join(_STATIC_DIR, "admin.html")
    if os.path.isfile(path):
        return HTMLResponse(open(path, encoding="utf-8").read())
    return HTMLResponse("<h1>Admin</h1><p>Falta static/admin.html</p>")


@app.get("/documentos", response_class=HTMLResponse)
def documentos_page() -> HTMLResponse:
    path = os.path.join(_STATIC_DIR, "documentos.html")
    if os.path.isfile(path):
        return HTMLResponse(open(path, encoding="utf-8").read())
    return HTMLResponse("<h1>Documentos</h1><p>Falta static/documentos.html</p>")


@app.get("/contacto", response_class=HTMLResponse)
def contacto_page() -> HTMLResponse:
    path = os.path.join(_STATIC_DIR, "contacto.html")
    if os.path.isfile(path):
        return HTMLResponse(open(path, encoding="utf-8").read())
    return HTMLResponse("<h1>Contacto</h1><p>Falta static/contacto.html</p>")


@app.get("/api/contacto")
def api_contacto() -> JSONResponse:
    """Datos de contacto/legales de Unergy para que puedan enviarnos información sin errores."""
    cfg_path = _contacto_read_path()
    data: dict[str, Any] = {}
    if os.path.isfile(cfg_path):
        try:
            with open(cfg_path, encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            data = {}
    # Marca qué documentos oficiales están realmente cargados en /static/docs
    docs = data.get("docs", {}) or {}
    avail: dict[str, bool] = {}
    for key, url in docs.items():
        ok = False
        if isinstance(url, str) and url.startswith("/static/"):
            fp = os.path.join(_STATIC_DIR, url[len("/static/"):])
            ok = os.path.isfile(fp)
        avail[key] = ok
    data["docs_available"] = avail
    return JSONResponse(data)


def _contacto_path() -> str:
    """Archivo vivo, editable desde /admin. No se versiona (puede tener datos personales)."""
    return os.path.join(os.path.dirname(__file__), "data", "unergy_contacto.json")


def _contacto_read_path() -> str:
    """Lee el archivo vivo; en el primer arranque cae al ejemplo versionado."""
    live = _contacto_path()
    if os.path.isfile(live):
        return live
    seed = os.path.join(os.path.dirname(__file__), "data", "unergy_contacto.example.json")
    return seed if os.path.isfile(seed) else live


class IngenieroIn(BaseModel):
    nombre: str = ""
    correo: str = ""
    telefono: str = ""


class ContactoIn(BaseModel):
    razon_social: str = ""
    nit: str = ""
    direccion: str = ""
    ciudad: str = ""
    telefono_general: str = ""
    correo_licencias: str = ""
    correo_facturacion: str = ""
    ingeniero_a_cargo: IngenieroIn = IngenieroIn()


@app.post("/api/contacto")
def api_save_contacto(payload: ContactoIn, x_admin_token: str = Header(default="")) -> JSONResponse:
    """Guarda los datos de contacto de Unergy (solo administración)."""
    _require_admin(x_admin_token)
    cfg_path = _contacto_path()          # se escribe siempre en el archivo vivo
    read_path = _contacto_read_path()    # pero se parte del ejemplo si aún no existe
    existing: dict[str, Any] = {}
    if os.path.isfile(read_path):
        try:
            with open(read_path, encoding="utf-8") as f:
                existing = json.load(f)
        except Exception:
            existing = {}
    out = payload.model_dump()
    # Los documentos (RUT/cámara) se gestionan por archivo, no por este formulario.
    out["docs"] = existing.get("docs") or {
        "rut": "/static/docs/rut.pdf",
        "camara_comercio": "/static/docs/camara_comercio.pdf",
    }
    os.makedirs(os.path.dirname(cfg_path), exist_ok=True)
    with open(cfg_path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    return JSONResponse({"ok": True})


@app.post("/api/contacto/doc")
async def api_upload_contacto_doc(
    tipo: str = Form(...),
    file: UploadFile = File(...),
    x_admin_token: str = Header(default=""),
) -> JSONResponse:
    """Sube el PDF de RUT o cámara de comercio (solo administración)."""
    _require_admin(x_admin_token)
    if tipo not in ("rut", "camara_comercio"):
        raise HTTPException(status_code=400, detail="Tipo inválido (rut | camara_comercio).")
    data = await file.read()
    if len(data) > MAX_UPLOAD_MB * 1024 * 1024:
        raise HTTPException(status_code=413, detail=f"El archivo supera {MAX_UPLOAD_MB} MB.")
    if data[:5] != b"%PDF-":
        raise HTTPException(status_code=400, detail="El archivo no es un PDF válido.")
    docs_dir = os.path.join(_STATIC_DIR, "docs")
    os.makedirs(docs_dir, exist_ok=True)
    fname = "rut.pdf" if tipo == "rut" else "camara_comercio.pdf"
    with open(os.path.join(docs_dir, fname), "wb") as f:
        f.write(data)
    return JSONResponse({"ok": True, "tipo": tipo})


# ---- Frontend estático ---------------------------------------------------- #
_STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")
if os.path.isdir(_STATIC_DIR):
    app.mount("/static", StaticFiles(directory=_STATIC_DIR), name="static")


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    index_path = os.path.join(_STATIC_DIR, "index.html")
    if os.path.isfile(index_path):
        return HTMLResponse(open(index_path, encoding="utf-8").read())
    return HTMLResponse("<h1>AsistIA CORPOCESAR</h1><p>Falta static/index.html</p>")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "8080")))
