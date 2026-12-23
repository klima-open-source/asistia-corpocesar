# Despliegue — AsistIA CORPOCESAR

Publica la herramienta en `https://asistia.unergy.io` con esta cadena:

```
Internet ──▶ Cloudflare (DNS) ──▶ instancia Nginx Proxy Manager (TLS)
          ──▶ (IP interna de la intranet) ──▶ instancia de la app :8137 ──▶ contenedor
```

NPM corre en **otra instancia** de la intranet; reenvía el tráfico a las instancias
backend por su **IP interna**. Esta app vive en una de esas instancias backend: el
contenedor publica el puerto `8137` en la instancia y NPM apunta a
`http://<IP-interna-de-la-instancia-de-la-app>:8137`. HTTPS lo termina NPM; el puerto
`8137` se protege con firewall de la VPC para que **solo** la instancia de NPM lo alcance.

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

## 5. Levantar el contenedor en la instancia de la app

```bash
docker compose up -d --build
docker compose logs -f asistia     # debe arrancar en el puerto 8137
```

El contenedor publica `8137` en la instancia. Anota la **IP interna** de esta instancia
(la que ve NPM en la intranet):

```bash
hostname -I            # o, en GCP:  curl -H "Metadata-Flavor: Google" \
                       #   http://metadata.google.internal/computeMetadata/v1/instance/network-interfaces/0/ip
```

## 6. Firewall de la VPC

**No hace falta crear reglas.** La VPC ya tiene `default-allow-internal`
(y `dev-default-allow-custom`) que permiten todo el tráfico interno dentro de
`10.128.0.0/9`, así que la instancia de NPM alcanza el `8137` de la instancia de la
app por IP interna sin regla nueva. Además `8137` no aparece en ninguna regla pública
(`0.0.0.0/0`), de modo que aunque la instancia tenga IP pública, Internet no llega al
`8137`: solo se entra por NPM/HTTPS.

> Nota: por `default-allow-internal`, cualquier instancia de la intranet puede
> alcanzar el `8137` (no solo NPM). Para un demo en intranet de confianza es aceptable.

## 7. Nginx Proxy Manager — Proxy Host

En la UI de NPM → **Hosts → Proxy Hosts → Add Proxy Host**:

| Campo | Valor |
|---|---|
| Domain Names | `asistia.unergy.io` |
| Scheme | `http` |
| Forward Hostname / IP | `<IP-interna-de-la-instancia-de-la-app>` |
| Forward Port | `8137` |
| Block Common Exploits | ✓ |
| Websockets Support | ✓ |

Pestaña **SSL** → *Request a new SSL Certificate* (Let's Encrypt) →
✓ *Force SSL*, ✓ *HTTP/2 Support* → acepta los términos → **Save**.

## 8. Cloudflare — DNS

En el panel de Cloudflare del dominio `unergy.io` → **DNS → Add record**:

| Tipo | Nombre | Contenido | Proxy |
|---|---|---|---|
| `A` | `asistia` | IP pública de la instancia de NPM | 🔘 **DNS only** (gris) al emitir el cert |

1. Crea el registro en **DNS only** (nube gris) para que Let's Encrypt (§7) valide por HTTP.
2. Una vez emitido el certificado y funcionando `https://asistia.unergy.io`, puedes
   activar el proxy de Cloudflare (nube naranja) y poner **SSL/TLS → Full (strict)**.

## 9. Verificar

```bash
curl -I https://asistia.unergy.io          # 200 OK
```

- Chat: `https://asistia.unergy.io/`
- Agregar documentos (usuarios): `https://asistia.unergy.io/documentos`
- Enviar datos a Unergy: `https://asistia.unergy.io/contacto`
- Administración (métricas + datos de contacto): `https://asistia.unergy.io/admin`

## 10. Actualizar

```bash
git pull
docker compose up -d --build
```

Los datos en vivo (métricas de uso, datos de contacto, PDFs de RUT/cámara) viven en
volúmenes de Docker (`asistia-data`, `asistia-docs`) y sobreviven a los `rebuild`.

## 11. Costos / apagar

El motor de Vertex AI Search (Enterprise + LLM) es facturable mientras esté activo.
Al terminar el demo, usa `scripts/teardown.sh` para desmontar los recursos de GCP y
`docker compose down` para apagar el contenedor.
