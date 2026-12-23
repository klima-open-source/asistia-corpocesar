#!/usr/bin/env bash
# Apaga TODO lo del demo para detener cobros. Pide confirmación.
set -uo pipefail
PROJ=116870720698
LOC=global
COL=default_collection
H="https://discoveryengine.googleapis.com/v1/projects/$PROJ/locations/$LOC/collections/$COL"
read -p "Esto borra engine, data store, bucket, job y scheduler del demo. ¿Seguro? (escribe SI): " ok
[ "$ok" = "SI" ] || { echo "Cancelado."; exit 1; }
TOKEN=$(gcloud auth print-access-token)
auth=(-H "Authorization: Bearer $TOKEN" -H "X-Goog-User-Project: $PROJ")

echo "1/5 engine corpocesar-asistia"
curl -s -X DELETE "${auth[@]}" "$H/engines/corpocesar-asistia" -w "\n  http %{http_code}\n"
sleep 5
echo "2/5 data store corpocesar-normativa"
curl -s -X DELETE "${auth[@]}" "$H/dataStores/corpocesar-normativa" -w "\n  http %{http_code}\n"
echo "3/5 scheduler corpocesar-ingesta-diaria"
gcloud scheduler jobs delete corpocesar-ingesta-diaria --location=us-central1 -q 2>/dev/null || echo "  (no existía)"
echo "4/5 run job corpocesar-ingesta"
gcloud run jobs delete corpocesar-ingesta --region=us-central1 -q 2>/dev/null || echo "  (no existía)"
echo "5/5 bucket gs://unergy-corpocesar-demo-fuentes"
gcloud storage rm -r gs://unergy-corpocesar-demo-fuentes 2>/dev/null || echo "  (no existía)"
echo "Listo. (La API discoveryengine queda habilitada; deshabilítala manual si quieres.)"
