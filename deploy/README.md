# Despliegue en Google Cloud (Compute Engine)

Una sola VM con Docker corre todo: PostgreSQL, la API y Caddy (HTTPS automático +
la PWA compilada). Cabe de sobra en el crédito de la prueba gratuita.

| Archivo | Qué hace |
|---|---|
| `docker-compose.prod.yml` | Servicios `db`, `api` y `caddy` |
| `Caddyfile` | Dominios, proxy a la API y reglas de la PWA |
| `prod.env.example` | Plantilla de variables (copiar a `prod.env`) |
| `restaurar_backup.sh` | Carga un backup `.sql` o `.sql.gz` (solo el esquema `public`) |
| `configurar_vapid.sh` | Genera las claves de notificaciones push |
| `backup_diario.sh` / `configurar_backups.sh` | Backup diario por cron con 14 días de retención |
| `actualizar.sh` | Trae los cambios de los dos repos y reconstruye |
| `../../inventory_system_frontend/Dockerfile.prod` | Compila la PWA dentro de la imagen de Caddy |

## 1. Crear la VM (desde tu PC con `gcloud`)

```bash
gcloud compute addresses create inv-ip --region=southamerica-west1
gcloud compute instances create inventario --zone=southamerica-west1-a \
  --machine-type=e2-medium --image-family=ubuntu-2404-lts-amd64 \
  --image-project=ubuntu-os-cloud --boot-disk-size=30GB \
  --address=inv-ip --tags=http-server,https-server
gcloud compute firewall-rules create allow-web --allow=tcp:80,tcp:443,udp:443 \
  --target-tags=http-server,https-server
gcloud compute addresses describe inv-ip --region=southamerica-west1 --format='value(address)'
```

Crea una alerta en **Facturación → Presupuestos** para no tener sorpresas.

## 2. Dominios

Por defecto se usa [sslip.io](https://sslip.io): `inventario.<IP>.sslip.io` y
`api.<IP>.sslip.io` resuelven solos a la IP de la VM, sin configurar DNS. Solo hay que
poner la IP correcta en `prod.env`.

Con un dominio propio: registros **A** apuntando a la IP de la VM y esos nombres en
`FRONTEND_DOMAIN` / `API_DOMAIN`. Caddy no saca los certificados hasta que resuelvan.

## 3. Preparar la VM

```bash
gcloud compute ssh inventario --zone=southamerica-west1-a
curl -fsSL https://get.docker.com | sudo sh && sudo usermod -aG docker $USER
exit   # volver a entrar para que tome el grupo docker
```

Los repos son privados: crea en la VM una clave SSH por repo y agrégala en GitHub
(**Settings → Deploy keys**, solo lectura). GitHub no deja repetir una deploy key en
dos repos, por eso son dos claves con un alias cada una:

```bash
ssh-keygen -t ed25519 -f ~/.ssh/inv_backend  -N "" -C vm-backend
ssh-keygen -t ed25519 -f ~/.ssh/inv_frontend -N "" -C vm-frontend
cat >> ~/.ssh/config <<'EOF'
Host github-backend
  HostName github.com
  User git
  IdentityFile ~/.ssh/inv_backend
  IdentitiesOnly yes
Host github-frontend
  HostName github.com
  User git
  IdentityFile ~/.ssh/inv_frontend
  IdentitiesOnly yes
EOF
cat ~/.ssh/inv_backend.pub ~/.ssh/inv_frontend.pub   # pegar cada una en su repo
```

```bash
cd ~
git clone git@github-backend:<usuario>/inventory_system.git           inventory_system
git clone git@github-frontend:<usuario>/inventory_system_frontend.git inventory_system_frontend
```

## 4. Configurar y levantar

```bash
cd ~/inventory_system/deploy
cp prod.env.example prod.env
nano prod.env        # POSTGRES_PASSWORD, SECRET_KEY, VAPID...
docker compose -f docker-compose.prod.yml --env-file prod.env up -d --build
```

## 5. Restaurar el backup

Desde tu PC:

```bash
gcloud compute scp <ruta/al/backup>.sql \
  inventario:~/backup.sql --zone=southamerica-west1-a
```

En la VM:

```bash
cd ~/inventory_system/deploy
./restaurar_backup.sh ~/backup.sql
```

## 6. Comprobar

- `https://<API_DOMAIN>/api/v1/health`
- `https://<FRONTEND_DOMAIN>`

Logs: `docker compose -f docker-compose.prod.yml --env-file prod.env logs -f api caddy`

## 7. Notificaciones push

```bash
./configurar_vapid.sh
```

Genera las claves VAPID, las guarda en `prod.env` y recrea la API. No hace nada si ya
existen (regenerarlas invalidaría las suscripciones de todos los dispositivos).

## 8. Backups

```bash
./configurar_backups.sh
```

Programa `backup_diario.sh` en cron (03:00 hora de Lima) y saca un primer backup. Quedan
en `~/backups/inventario-AAAA-MM-DD_HHMM.sql.gz` durante 14 días; el registro está en
`~/backups/backup.log`. Para restaurar uno:

```bash
./restaurar_backup.sh ~/backups/inventario-AAAA-MM-DD_HHMM.sql.gz
```

Esos archivos viven en el mismo disco que la base. Para sobrevivir a la pérdida de la
VM, el disco además tiene snapshots diarios (7 días), creados desde Cloud Shell:

```bash
gcloud compute resource-policies create snapshot-schedule snapshot-diario \
  --region=southamerica-west1 --daily-schedule --start-time=09:00 \
  --max-retention-days=7 --on-source-disk-delete=keep-auto-snapshots
gcloud compute disks add-resource-policies inventario \
  --resource-policies=snapshot-diario --zone=southamerica-west1-a
```

## Actualizar tras un cambio

Después de hacer push a `main` de cualquiera de los dos repos:

```bash
cd ~/inventory_system/deploy && ./actualizar.sh
```
