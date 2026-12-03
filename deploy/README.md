# Sabueso en el servidor

Sabueso corre una vez por día con `sabueso auto --todos`: hace las campañas del día de cada cliente,
investiga y califica. Los prospectos quedan en `clientes/<slug>/data/sabueso.db` (vista `clientes_listos`) para
el agente de mensajes (ver `docs/INTEGRACION.md`).

## 1. Copiar el proyecto al servidor

```bash
scp -r Sabueso usuario@tu-servidor:~/sabueso
```

Incluí el `.env` (tiene las claves). No hace falta copiar `.venv`.

## 2. Construir y probar

```bash
cd ~/sabueso
docker compose build
docker compose run --rm sabueso ia          # prueba la IA
docker compose run --rm sabueso auto --todos   # corrida del día de todos los clientes
docker compose run --rm sabueso listos      # ver lo que encontró (o el panel, paso 4)
```

## 3. Programar la corrida diaria (cron)

`crontab -e` y agregá (todos los días a las 8:00):

```cron
0 8 * * * cd ~/sabueso && docker compose run --rm sabueso auto --todos >> clientes/auto.log 2>&1
```

Conviene que el servidor esté en hora de Argentina: `sudo timedatectl set-timezone America/Argentina/Buenos_Aires`.
Así, cuando el agente de mensajes arranque a la mañana, ya tiene los clientes del día.

## 4. Panel web (siempre prendido)

1. En `.env` poné tu contraseña de administrador: `PANEL_CLAVE=algo-largo-y-dificil` (usuario: `PANEL_USUARIO`).
   A cada cliente le das su clave con `sabueso cliente clave <slug>`; entra con usuario `<slug>`.
2. Levantalo:
   ```bash
   docker compose up -d panel
   ```
3. Abrilo en `http://IP-DEL-SERVIDOR:8000` (si el servidor tiene firewall, abrí el puerto 8000).

Se reinicia solo si el servidor se reinicia (`restart: unless-stopped`). Las sesiones se firman con una clave
que se crea sola en `config/.panel_secreto` (o fijala con `PANEL_SECRETO` en `.env`); si la borrás, se cierran
todas las sesiones.

**Con dominio y HTTPS (HTTPS es obligatorio si entran clientes: sin HTTPS las
contraseñas viajan sin cifrar):** apuntá un subdominio (ej. `sabueso.obelisco.com`) a la IP del
servidor y poné Caddy adelante, que saca el certificado solo. Con Caddy instalado, en `/etc/caddy/Caddyfile`:

```
sabueso.obelisco.com {
    reverse_proxy localhost:8000
}
```

El `docker-compose.yml` publica el panel solo en `127.0.0.1:8000` (no se puede entrar salteando Caddy) y pone
`PANEL_PROXY=1` para que el límite de intentos de login use la IP real que manda Caddy.

`sudo systemctl reload caddy` y listo. En ese caso cerrá el puerto 8000 al exterior y cambiá en
`docker-compose.yml` `"8000:8000"` por `"127.0.0.1:8000:8000"`.

## 5. Sin Docker (alternativa)

```bash
python3.12 -m venv .venv && .venv/bin/pip install .
```
```cron
0 8 * * * cd ~/sabueso && .venv/bin/sabueso auto --todos >> clientes/auto.log 2>&1
```

## Mantenimiento

- Ver qué pasó: `tail -n 60 clientes/auto.log`.
- Cambiar campañas, zonas o productos: editá `config/` en el servidor; no hace falta reconstruir.
- El agente de mensajes lee `clientes/<slug>/data/sabueso.db` de cada cliente (mismo volumen si corre en Docker).
- Alta de un cliente en el servidor: `docker compose run --rm sabueso cliente nuevo ...` y después
  `docker compose run --rm sabueso cliente clave <slug>`.
