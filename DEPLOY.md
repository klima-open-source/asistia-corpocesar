# Despliegue — AsistIA CORPOCESAR

Publica la herramienta en `https://asistia.unergy.io` con esta cadena:

```
Internet ──▶ Cloudflare (DNS) ──▶ Nginx Proxy Manager en AWS (TLS)
          ──VPN──▶ servidor local :8137 ──▶ contenedor
```

NPM corre en un servidor de **AWS** y termina HTTPS. El backend es un **servidor
local** al que NPM llega por la **VPN**: NPM reenvía a `http://<IP-VPN-del-servidor-local>:8137`.
El contenedor publica el `8137` en el servidor local (escucha en `0.0.0.0`, incluida la
interfaz de la VPN), así que basta con que la VPN esté arriba y el `8137` no esté
bloqueado en el servidor local.

---

## 1. Requisitos

- En el **servidor local** (backend): Docker + Docker Compose v2, y la VPN conectada.
- **Nginx Proxy Manager** ya corriendo en el servidor de **AWS**, con acceso a la VPN
  para alcanzar el servidor local.
- La llave de la cuenta de servicio de GCP (ver §3).

Los pasos §2–§5 se hacen en el **servidor local**; §7 en **NPM (AWS)**; §8 en Cloudflare.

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

## 5. Levantar el contenedor en el servidor local

```bash
docker compose up -d --build
docker compose logs -f asistia     # debe arrancar en el puerto 8137
```

El contenedor publica `8137` en todas las interfaces del servidor (incluida la de la
VPN). Anota la **IP de la VPN** del servidor (la que ve NPM desde AWS):

```bash
ip -4 addr show | grep -E 'inet .*(tun|wg|tap|ppp)'   # interfaz de la VPN, p. ej. 10.8.0.12
```

## 6. Acceso desde NPM por la VPN

NPM (AWS) alcanza el servidor local por la VPN; no hay IP pública de por medio para el
backend. Asegura que:

- La **VPN esté arriba** en el servidor local (si se cae, el sitio deja de responder).
- El **`8137` no esté bloqueado** en el firewall del servidor local para la red de la VPN.
  Con `ufw`, permítelo solo desde la subred de la VPN (ajusta la subred):
  ```bash
  sudo ufw allow from 10.8.0.0/24 to any port 8137 proto tcp
  ```
- **No** abras el `8137` a Internet (no hagas port-forward en el router): el único
  camino público debe ser Cloudflare → NPM → VPN.

Prueba desde el propio servidor de NPM en AWS:

```bash
curl -I http://<IP-VPN-del-servidor-local>:8137/      # 200 OK
```

## 7. Nginx Proxy Manager (AWS) — Proxy Host

En la UI de NPM → **Hosts → Proxy Hosts → Add Proxy Host**:

| Campo | Valor |
|---|---|
| Domain Names | `asistia.unergy.io` |
| Scheme | `http` |
| Forward Hostname / IP | `<IP-VPN-del-servidor-local>`  (p. ej. `10.8.0.12`) |
| Forward Port | `8137` |
| Block Common Exploits | ✓ |
| Websockets Support | ✓ |

Pestaña **SSL** → *Request a new SSL Certificate* (Let's Encrypt) →
✓ *Force SSL*, ✓ *HTTP/2 Support* → acepta los términos → **Save**.

> El certificado lo emite NPM en AWS (validación HTTP por el puerto 80 público de NPM);
> no depende del backend, así que funciona aunque el servidor local aún no esté listo.

## 8. Cloudflare — DNS

En el panel de Cloudflare del dominio `unergy.io` → **DNS → Add record**:

| Tipo | Nombre | Contenido | Proxy |
|---|---|---|---|
| `A` | `asistia` | IP pública del servidor de NPM en AWS | 🔘 **DNS only** (gris) al emitir el cert |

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
