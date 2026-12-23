# AsistIA CORPOCESAR — demo

Asistente conversacional que responde preguntas sobre **normativa ambiental
colombiana y procedimientos de CORPOCESAR**, **citando la fuente** (norma,
artículo, resolución, página) de forma verificable. Réplica de la experiencia
tipo NotebookLM con **UI propia y marca Unergy**, montada sobre **Vertex AI
Search (Agent Builder / Discovery Engine)** en Google Cloud.

Colaboración tecnológica **gratuita e independiente** de Unergy para CORPOCESAR.
Responsable: Camilo Rivera, Líder de Tecnología, Unergy.

> **Alcance:** solo normativa y procedimientos **públicos**. Sin expedientes ni
> datos personales (Ley 1581/2012). El guardarraíl obliga a citar y a decir
> "No lo encuentro en las fuentes cargadas" cuando algo no está — no inventa.

---

## 1. Arquitectura y servicios usados

| Componente | Valor |
|---|---|
| Proyecto GCP | `unergy-gcp-microservices` (nº 116870720698) |
| Motor | Vertex AI Search / Discovery Engine (`discoveryengine.googleapis.com`) |
| Ubicación data store/engine | `global` |
| Data store | `corpocesar-normativa` (unstructured, GENERIC, search) |
| Engine / app | `corpocesar-asistia` — **Enterprise tier + LLM add-on** (necesario para respuestas aterrizadas con citas) |
| Bucket de fuentes | `gs://unergy-corpocesar-demo-fuentes` (us-central1) |
| Modelo de respuesta | por defecto de Vertex AI Search (`ANSWER_MODEL` vacío = default) |
| Backend | FastAPI (`app/server.py`) — proxy a la API `:answer` + sirve los PDF citados |
| UI | `app/static/index.html` — chat con citas inline y visor de la fuente |
| Ingesta automática | `scripts/ingest.py` + Cloud Run Job + Cloud Scheduler |

El endpoint central es la **Search "answer" API** (respuestas aterrizadas):
`…/engines/corpocesar-asistia/servingConfigs/default_search:answer` con
`answerGenerationSpec.includeCitations=true` y `answerLanguageCode="es"`. La
respuesta trae `answer.answerText`, `answer.citations[]` (offsets en bytes →
`referenceId`) y `answer.references[]` (cada una con el título y la URI del PDF).

---

## 2. Fuentes cargadas (todas públicas, texto oficial)

| Documento | Entidad | Fuente oficial |
|---|---|---|
| Decreto 1076 de 2015 — aprovechamiento forestal (arts. 2.2.1.1.1.1 → 2.2.1.1.15.1, en 3 partes) | Presidencia de la República | Normograma Cancillería (`cancilleria.gov.co`) |
| Ley 99 de 1993 — SINA y funciones de las CAR | Congreso | Gestor Normativo Función Pública (`i=297`) |
| Ley 1755 de 2015 — derecho de petición | Congreso | Gestor Normativo (`i=65334`) |
| Ley 1712 de 2014 — transparencia y acceso a la información | Congreso | Gestor Normativo (`i=56882`) |
| CORPOCESAR — Formulario Único Nacional de solicitud de aprovechamiento forestal (documentos a anexar) | CORPOCESAR | `corpocesar.gov.co/documentos/4895/archivo` |

Detalle y URLs exactas: `scripts/sources.json`. Copias verificadas: `corpus/`
(los PDF originales sin portada quedan en `corpus/_originales/`).

### Fragmentos con portada + enlace al documento completo
El Decreto 1076 se carga como **fragmentos** de la sección forestal (no las ~2.000
páginas completas). Para que cada fragmento se identifique bien:
- A cada fragmento se le **antepone una portada** (generada con la marca Unergy)
  que dice qué norma es, el rango de artículos y el enlace al texto completo. Se
  arma con `wkhtmltopdf` + `pdfunite` (ver cómo se generó en el historial; los
  originales intactos están en `corpus/_originales/`).
- En el visor, al abrir una fuente aparece el botón **"Ver documento completo ↗"**,
  que usa el campo `full_url` de cada documento (para el Decreto → el texto
  consolidado oficial en el Normograma de Cancillería; para las leyes y el
  formulario → su propio PDF completo). El backend lo expone en `/api/documents`
  y la UI lo resuelve por la URI del documento.

> Nota de pipeline: la importación `INCREMENTAL` solo reprocesa documentos cuyo
> **contenido** cambió; para refrescar solo metadatos (p. ej. `full_url`) de un
> documento sin cambios, hay que volver a subir el archivo o usar `documents.patch`.

### No se pudieron cargar (no publicados en el sitio público)
- **Procedimiento PCM-01-P-10** (aprovechamiento forestal único/persistente):
  CORPOCESAR lista los 26 procedimientos `PCM-01-P-xx` por nombre en su página
  del SIG, pero **solo 2 tienen archivo enlazado** (ninguno forestal). Se
  enumeró el repositorio de documentos del sitio (~3.700 archivos) sin encontrar
  el PDF. Habría que pedirlo a CORPOCESAR directamente.
- **Resolución 0401 de 2018**: no aparece publicada (sí otras resoluciones DG de
  2018). Puede no estar en línea o tener número/año algo distinto.

No se sustituyó ningún documento por el de otra corporación: las fuentes son las
auténticas o se marcan como no disponibles.

---

## 3. Cómo correr el demo (local)

**Requisito único (una vez):** credenciales de aplicación (ADC) para que el
backend llame a la API:

```bash
gcloud auth application-default login     # inicia sesión con tu cuenta de GCP
```

Luego:

```bash
cd app
./run.sh          # crea el venv, instala deps y levanta el servidor
# abre http://localhost:8080
```

El `run.sh` usa `uv`. Variables en `app/.env` (ya configuradas). Para apuntar a
otro proyecto/engine, edítalas.

---

## 4. Ingesta automática (el corpus se mantiene solo, sin subir nada a mano)

`scripts/ingest.py` descarga **solo desde una lista blanca de dominios
oficiales** (`corpocesar.gov.co`, `funcionpublica.gov.co`,
`secretariasenado.gov.co`, `cancilleria.gov.co`, `minambiente.gov.co`,
`suin-juriscol.gov.co`), sube a Cloud Storage y reimporta con reconciliación
`INCREMENTAL`. La lista blanca es lo que mantiene la credibilidad: nunca aterriza
en una copia no oficial.

```bash
# correr ingesta contra las URLs oficiales (lo que hará el job programado)
python scripts/ingest.py

# poblado inicial a partir de los PDF ya verificados en corpus/
python scripts/ingest.py --from-local corpus

# validar fuentes sin subir ni importar
python scripts/ingest.py --dry-run
```

**Programarla en la nube** (Cloud Run Job + Cloud Scheduler, corre cada día):

```bash
./scripts/deploy_ingest_job.sh
# ejecución manual:
gcloud run jobs execute corpocesar-ingesta --region=us-central1
```

> Nota: el endpoint PDF de Función Pública envía una cadena TLS incompleta. Para
> el poblado inicial se usaron los PDF ya verificados (`--from-local`). Para el
> job programado conviene (a) preferir Cancillería/SUIN para esas normas, o
> (b) empaquetar el intermedio de Let's Encrypt en el contenedor del job.

---

## 4.1 Agregar documentos (página de usuarios) — privados o públicos

En `http://<host>:8137/documentos` (enlace "➕ Documentos" en el encabezado del
chat) **cualquier usuario** puede **alimentar el asistente** sin tocar código y
sin clave de administración:

- **Subir un PDF**: para un documento oficial que tenga como archivo (p. ej. un
  procedimiento o resolución que no esté publicado en línea).
- **Agregar desde URL oficial**: descarga desde un dominio de la **lista blanca**
  (corpocesar, funcionpublica, secretariasenado, cancilleria, minambiente,
  suin-juriscol) — así la cita sigue siendo confiable.
- Lista los documentos **disponibles para ese usuario** (los suyos + los públicos)
  y permite abrirlos; cada usuario puede **borrar los propios**.

**Privado vs. público.** Al agregar, el usuario elige la **visibilidad**:

- 🔒 **Privado**: el documento solo aparece en **sus** consultas (útil para un
  borrador o un documento de trabajo propio).
- 🌐 **Público**: queda disponible para **todos** los usuarios del asistente.

Técnicamente, cada documento lleva en su metadata `visibility` (`public`/`private`)
y `owner` (id del usuario). En cada pregunta se aplica un **filtro** en Vertex AI
Search (`visibility: ANY("public") OR owner: ANY("<usuario>")`), de modo que los
privados de otros nunca se recuperan ni se citan. El corpus base y la ingesta
automática son `public`.

**Identidad (demo):** no hay inicio de sesión. La identidad del usuario es un
id generado y guardado **en su navegador** (más un nombre opcional). Es suficiente
para la demo; "privado" equivale a *privado para ese navegador/dispositivo*. Para
producción debe reemplazarse por el **login institucional** (el `owner` pasa a ser
el usuario autenticado).

Cada documento se sube al bucket (`fuentes/u/<owner>/…`) y se indexa (upsert
`INCREMENTAL`); la indexación tarda **unos minutos** en reflejarse.

Endpoints: `GET /api/documents?user_id=…` (lista públicos + propios),
`POST /api/documents/upload` (multipart) y `POST /api/documents/by-url` (JSON),
ambos con la cabecera `X-User-Id`; `DELETE /api/documents/<id>` (solo el dueño,
cabecera `X-User-Id`).

### 4.2 Panel de uso — SOLO administración (`/admin`)
La página `http://<host>:8137/admin` es **solo para administración de la
herramienta**: los usuarios no la ven (no hay enlace a ella desde el chat) y entra
con **usuario y contraseña** (`POST /api/admin/login`). Las credenciales se definen en
`app/.env` (`ADMIN_USER`, `ADMIN_PASSWORD`); no hay contraseña por defecto, debes
asignarla tú. El login entrega el `ADMIN_TOKEN` que las APIs de
administración exigen en la cabecera `X-Admin-Token` (se guarda en el navegador;
botón **Salir** para cerrar sesión).
Muestra un **panel de uso**: preguntas totales, de hoy y de los últimos 7 días,
número de sesiones, % de preguntas respondidas con fuente vs. "no encontradas",
última actividad, un gráfico de **preguntas por día (14 días)**, las **preguntas
recientes** (con si se respondieron o no) y las **más frecuentes**.

Cada consulta se registra en `app/data/usage.jsonl` (append). El endpoint
`GET /api/stats` (requiere `X-Admin-Token`) devuelve los agregados. Las preguntas
"no encontradas" son una buena señal de **qué documentos agregar** al corpus.
(Vertex AI Search también trae analítica propia en la consola, por si se quiere
el dato del lado de Google.)

### 4.3 Enviar información a Unergy (`/contacto`)
Página `http://<host>:8137/contacto` (enlace **📇 Enviar a Unergy** en el
encabezado del chat y de `/documentos`) pensada para que CORPOCESAR nos haga
llegar las cosas **sin equivocarse** de destinatario (evita `licencia@` vs
`licencias@`, `.oi` vs `.io`, o facturar con un RUT desactualizado):

- Cada correo se muestra con botón **Copiar** y un enlace **✉ Escribir correo**
  (`mailto:` con asunto prellenado) — así **no se escribe la dirección a mano**.
- Teléfonos con **Copiar** y **Llamar** (`tel:`); razón social, NIT y dirección
  copiables; **RUT** y **cámara de comercio** descargables.

Es **data-driven** (`app/data/unergy_contacto.json`). Se edita **desde `/admin`**
(sección "🏢 Datos de contacto de Unergy", protegida con `ADMIN_TOKEN`): un
formulario guarda los datos (`POST /api/contacto`) y botones suben el RUT y la
cámara de comercio (`POST /api/contacto/doc` → `app/static/docs/`). `GET
/api/contacto` es público (lo usa la página). El correo de **licencias
(`licencias@unergy.io`) ya está cargado**; **antes de la reunión hay que llenar
el resto** desde `/admin` y subir los dos PDF. Los campos vacíos se muestran como
"pendiente" y nunca como un dato usable.

---

## 5. Costos y apagado (teardown)

Es un demo: el costo principal es **Vertex AI Search Enterprise** (indexación +
consultas). El corpus es diminuto (~0,9 MB), así que el costo es bajo. Para
**detener cobros** al terminar, borrar en este orden:

```bash
# 1) engine (app)
curl -X DELETE -H "Authorization: Bearer $(gcloud auth print-access-token)" \
 "https://discoveryengine.googleapis.com/v1/projects/116870720698/locations/global/collections/default_collection/engines/corpocesar-asistia"
# 2) data store
curl -X DELETE -H "Authorization: Bearer $(gcloud auth print-access-token)" \
 "https://discoveryengine.googleapis.com/v1/projects/116870720698/locations/global/collections/default_collection/dataStores/corpocesar-normativa"
# 3) scheduler + job (si se desplegaron)
gcloud scheduler jobs delete corpocesar-ingesta-diaria --location=us-central1
gcloud run jobs delete corpocesar-ingesta --region=us-central1
# 4) bucket
gcloud storage rm -r gs://unergy-corpocesar-demo-fuentes
```

El script `scripts/teardown.sh` hace todo lo anterior.

---

## 6. Guion de preguntas de prueba

1. ¿Qué **procedimiento** sigue la Corporación para resolver una solicitud de
   aprovechamiento forestal **único**? → Decreto 1076 (arts. 2.2.1.1.7.6 y ss.),
   con cita. *(Nota: la norma forestal pública describe el procedimiento
   —evaluar, visita, concepto, resolución— pero NO fija un plazo numérico de
   decisión; por eso el guion pregunta por el procedimiento y no por el plazo.)*
2. ¿Qué documentos debe anexar un solicitante de aprovechamiento forestal
   **persistente**? → FUN de CORPOCESAR + Decreto 1076.
3. ¿En qué se diferencia una **autorización de árbol aislado** de un
   **aprovechamiento forestal único**? → síntesis de varias partes del Decreto 1076.
4. ¿Quién es **competente para firmar** cada tipo de acto forestal en la
   Corporación? → Ley 99 / Decreto 1076 dan la competencia de la autoridad
   ambiental; la **delegación interna de firma** de CORPOCESAR no está en las
   fuentes públicas cargadas, así que el asistente lo dirá — buena muestra en
   vivo del guardarraíl anti-alucinación.
