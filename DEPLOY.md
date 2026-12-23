# Despliegue — AsistIA CORPOCESAR

Publica la herramienta en `https://asistia.unergy.io` con esta cadena:

```
Internet ──▶ Cloudflare (DNS) ──▶ Nginx Proxy Manager (TLS) ──▶ contenedor asistia-corpocesar:8137
```

El contenedor **no** expone puertos a Internet: solo es accesible dentro de la red
de Docker de NPM. Todo el tráfico entra por NPM, que termina HTTPS.

---

## 1. Requisitos en el servidor

- Docker + Docker Compose v2.
- Nginx Proxy Manager corriendo en Docker (ya lo tienes).
- La llave de la cuenta de servicio de GCP (ver §3).

## 2. Clonar

```bash
git clone https://github.com/klima-open-source/asistia-corpocesar.git
cd asistia-corpocesar
```

## 3. Credencial de Google Cloud (ya creada)

La app habla con Vertex AI Search usando una **cuenta de servicio dedicada**
(no tu `gcloud` personal, que no existe en el servidor):

- Cuenta: `asistia-corpocesar@unergy-gcp-microservices.iam.gserviceaccount.com`
- Roles (mínimos): `roles/discoveryengine.editor` (proyecto) y
  `roles/storage.objectAdmin` **solo** sobre `gs://unergy-corpocesar-demo-fuentes`.

Copia la llave JSON al servidor (sin pasar por el repo) y déjala en:

```
app/secrets/asistia-sa-key.json      # chmod 600 ; está en .gitignore
```

> Rotar o revocar al terminar el demo:
> ```bash
> gcloud iam service-accounts keys list \
>   --iam-account=asistia-corpocesar@unergy-gcp-microservices.iam.gserviceaccount.com
> gcloud iam service-accounts keys delete <KEY_ID> \
>   --iam-account=asistia-corpocesar@unergy-gcp-microservices.iam.gserviceaccount.com
> ```

## 4. Configuración

```bash
cp app/.env.example app/.env
```

Edita `app/.env` y define **credenciales propias** (no dejes las de ejemplo):

```ini
ADMIN_USER=admin
ADMIN_PASSWORD=<elige una contraseña fuerte>
ADMIN_TOKEN=<openssl rand -hex 24>
```

`GOOGLE_APPLICATION_CREDENTIALS` lo fija el `docker-compose.yml` hacia la llave montada;
no hace falta tocarlo.

## 5. Levantar el contenedor en la red de NPM

Averigua el nombre de la red donde corre Nginx Proxy Manager:

```bash
docker network ls          # busca la red de NPM, p. ej. npm_default o nginxproxymanager_default
export NPM_NETWORK=npm_default
docker compose up -d --build
docker compose logs -f asistia     # debe arrancar en el puerto 8137
```

El contenedor queda en la red de NPM como `asistia-corpocesar`.

## 6. Nginx Proxy Manager — Proxy Host

En la UI de NPM → **Hosts → Proxy Hosts → Add Proxy Host**:

| Campo | Valor |
|---|---|
| Domain Names | `asistia.unergy.io` |
| Scheme | `http` |
| Forward Hostname / IP | `asistia-corpocesar` |
| Forward Port | `8137` |
| Block Common Exploits | ✓ |
| Websockets Support | ✓ |

Pestaña **SSL** → *Request a new SSL Certificate* (Let's Encrypt) →
✓ *Force SSL*, ✓ *HTTP/2 Support* → acepta los términos → **Save**.

> NPM y el contenedor deben compartir la red de Docker (§5). Si NPM corre en otra
> máquina, publica el puerto en el `docker-compose.yml` (`ports: ["127.0.0.1:8137:8137"]`)
> y en NPM usa `Forward Hostname = <IP del servidor>`.

## 7. Cloudflare — DNS

En el panel de Cloudflare del dominio `unergy.io` → **DNS → Add record**:

| Tipo | Nombre | Contenido | Proxy |
|---|---|---|---|
| `A` | `asistia` | IP pública del servidor de NPM | 🔘 **DNS only** (gris) al emitir el cert |

1. Crea el registro en **DNS only** (nube gris) para que Let's Encrypt (§6) valide por HTTP.
2. Una vez emitido el certificado y funcionando `https://asistia.unergy.io`, puedes
   activar el proxy de Cloudflare (nube naranja) y poner **SSL/TLS → Full (strict)**.

## 8. Verificar

```bash
curl -I https://asistia.unergy.io          # 200 OK
```

- Chat: `https://asistia.unergy.io/`
- Agregar documentos (usuarios): `https://asistia.unergy.io/documentos`
- Enviar datos a Unergy: `https://asistia.unergy.io/contacto`
- Administración (métricas + datos de contacto): `https://asistia.unergy.io/admin`

## 9. Actualizar

```bash
git pull
docker compose up -d --build
```

Los datos en vivo (métricas de uso, datos de contacto, PDFs de RUT/cámara) viven en
volúmenes de Docker (`asistia-data`, `asistia-docs`) y sobreviven a los `rebuild`.

## 10. Costos / apagar

El motor de Vertex AI Search (Enterprise + LLM) es facturable mientras esté activo.
Al terminar el demo, usa `scripts/teardown.sh` para desmontar los recursos de GCP y
`docker compose down` para apagar el contenedor.
