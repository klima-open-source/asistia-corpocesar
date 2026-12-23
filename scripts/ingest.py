#!/usr/bin/env python3
"""
Ingesta automática del corpus de AsistIA CORPOCESAR.

Lee una LISTA BLANCA de fuentes oficiales (sources.json), descarga cada
documento directamente desde su URL oficial, lo sube a Cloud Storage, arma el
metadata.jsonl (título + URL oficial) e importa todo al data store de Vertex AI
Search con reconciliación INCREMENTAL. Nadie sube archivos a mano.

Pensado para correr:
  - localmente ahora (poblar el demo), y
  - como Cloud Run Job disparado por Cloud Scheduler (mantener el corpus al día).

Solo descarga de dominios oficiales (allowlist) -> así nunca aterriza la
respuesta en una copia no oficial de la norma.

Uso:
  python ingest.py            # descarga faltantes/cambios, sube e importa
  python ingest.py --dry-run  # solo valida fuentes, no sube ni importa
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from urllib.parse import urlparse

import google.auth
import google.auth.transport.requests
import requests
from google.cloud import storage

HERE = os.path.dirname(os.path.abspath(__file__))

PROJECT_ID = os.environ.get("GCP_PROJECT_ID", "unergy-gcp-microservices")
PROJECT_NUMBER = os.environ.get("GCP_PROJECT_NUMBER", "116870720698")
LOCATION = os.environ.get("DISCOVERY_LOCATION", "global")
DATA_STORE_ID = os.environ.get("DISCOVERY_DATA_STORE_ID", "corpocesar-normativa")
BUCKET = os.environ.get("SOURCE_BUCKET", "unergy-corpocesar-demo-fuentes")

# Dominios oficiales permitidos. Cualquier fuente fuera de aquí se rechaza.
ALLOWED_DOMAINS = {
    "corpocesar.gov.co", "www.corpocesar.gov.co",
    "funcionpublica.gov.co", "www.funcionpublica.gov.co", "www1.funcionpublica.gov.co",
    "secretariasenado.gov.co", "www.secretariasenado.gov.co",
    "cancilleria.gov.co", "www.cancilleria.gov.co",
    "minambiente.gov.co", "www.minambiente.gov.co",
    "suin-juriscol.gov.co", "www.suin-juriscol.gov.co",
    "ramajudicial.gov.co", "sidn.ramajudicial.gov.co",
}

UA = "Mozilla/5.0 (X11; Linux x86_64) AppStore AsistIA-CORPOCESAR-demo/1.0"


def _host() -> str:
    return (
        "https://discoveryengine.googleapis.com"
        if LOCATION == "global"
        else f"https://{LOCATION}-discoveryengine.googleapis.com"
    )


def _token() -> str:
    creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    creds.refresh(google.auth.transport.requests.Request())
    return creds.token


def load_sources() -> list[dict]:
    with open(os.path.join(HERE, "sources.json"), encoding="utf-8") as f:
        data = json.load(f)
    for s in data:
        host = urlparse(s["url"]).hostname or ""
        if host not in ALLOWED_DOMAINS:
            raise SystemExit(f"Fuente NO oficial rechazada: {s['url']} (host {host})")
    return data


def download(url: str) -> bytes:
    r = requests.get(url, headers={"User-Agent": UA}, timeout=60, allow_redirects=True)
    r.raise_for_status()
    return r.content


def is_pdf(data: bytes) -> bool:
    return data[:5] == b"%PDF-"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--from-local", metavar="DIR", default=None,
                    help="Usa PDFs ya descargados en DIR/<localpath> en vez de bajarlos de la URL (poblado inicial).")
    args = ap.parse_args()

    sources = load_sources()
    print(f"[ingest] {len(sources)} fuentes en la lista blanca")

    client = None if args.dry_run else storage.Client(project=PROJECT_ID)
    bucket = None if args.dry_run else client.bucket(BUCKET)

    manifest_lines: list[str] = []
    ok = 0
    for s in sources:
        sid, url, fname = s["id"], s["url"], s["filename"]
        try:
            if args.from_local:
                local = os.path.join(args.from_local, s.get("localpath", fname))
                with open(local, "rb") as fh:
                    data = fh.read()
            else:
                data = download(url)
        except Exception as e:
            print(f"  ✗ {sid}: no se pudo obtener ({e})")
            continue
        if not is_pdf(data):
            print(f"  ✗ {sid}: la URL no devolvió un PDF ({len(data)} bytes)")
            continue
        digest = hashlib.sha256(data).hexdigest()[:12]
        blob_path = f"fuentes/{fname}"
        gcs_uri = f"gs://{BUCKET}/{blob_path}"
        print(f"  ✓ {sid}: {len(data)//1024} KB sha={digest} -> {gcs_uri}")
        if not args.dry_run:
            bucket.blob(blob_path).upload_from_string(data, content_type="application/pdf")
        manifest_lines.append(json.dumps({
            "id": sid,
            "structData": {
                "title": s["titulo"],
                "source_url": url,
                "full_url": s.get("full_url", url),
                "categoria": s.get("categoria", ""),
                "entidad": s.get("entidad", ""),
                "visibility": "public",  # normativa ingerida automáticamente: visible para todos
                "owner": "",
            },
            "content": {"mimeType": "application/pdf", "uri": gcs_uri},
        }, ensure_ascii=False))
        ok += 1

    print(f"[ingest] {ok}/{len(sources)} documentos listos")
    if args.dry_run:
        print("[ingest] --dry-run: no se sube ni se importa.")
        return 0
    if ok == 0:
        print("[ingest] nada que importar.")
        return 1

    # Sube el manifest y dispara la importación.
    manifest_blob = "meta/metadata.jsonl"
    bucket.blob(manifest_blob).upload_from_string(
        "\n".join(manifest_lines), content_type="application/json")
    manifest_uri = f"gs://{BUCKET}/{manifest_blob}"
    print(f"[ingest] manifest -> {manifest_uri}")

    import_url = (
        f"{_host()}/v1/projects/{PROJECT_NUMBER}/locations/{LOCATION}"
        f"/collections/default_collection/dataStores/{DATA_STORE_ID}"
        f"/branches/0/documents:import"
    )
    body = {
        "gcsSource": {"inputUris": [manifest_uri], "dataSchema": "document"},
        "reconciliationMode": "INCREMENTAL",
    }
    r = requests.post(
        import_url,
        headers={
            "Authorization": f"Bearer {_token()}",
            "Content-Type": "application/json",
            "X-Goog-User-Project": PROJECT_NUMBER,
        },
        json=body,
        timeout=120,
    )
    if r.status_code != 200:
        print(f"[ingest] ERROR import {r.status_code}: {r.text[:1000]}")
        return 1
    op = r.json().get("name", "")
    print(f"[ingest] importación lanzada (LRO): {op}")
    print("[ingest] la indexación puede tardar varios minutos en reflejarse.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
