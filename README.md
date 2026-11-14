# Sistema de Gestión de Inventarios — Backend

API del sistema de gestión de inventarios con predicción de demanda mediante machine
learning, para una fábrica de conservas en Chancay.

La aplicación web (PWA) vive en un **repositorio aparte**: consume esta API y se despliega
por su cuenta.

| Capa | Tecnología |
|---|---|
| API | FastAPI + Python 3.12 |
| Base de datos | PostgreSQL 16 |
| Machine learning | LightGBM · XGBoost |
| Migraciones | Alembic |

---

## Arranque rápido con Docker

```powershell
copy .env.example .env        # Linux/macOS:  cp .env.example .env
docker compose up -d
```

La API aplica `alembic upgrade head` al arrancar, así que **las tablas se crean solas**.
La base queda vacía: los datos se cargan aparte (ver [Cargar datos](#cargar-datos)).

| Servicio | URL |
|---|---|
| API | http://localhost:8000 |
| Documentación interactiva | http://localhost:8000/docs |
| Estado del sistema | http://localhost:8000/api/v1/health |

Para detener: `docker compose down` (con `-v` además borra la base de datos).

---

## Ejecución en local (sin Docker para la API)

```powershell
docker compose up -d db          # solo PostgreSQL

cd backend
python -m venv .venv
.venv\Scripts\activate           # Linux/macOS:  source .venv/bin/activate
pip install -r requirements-dev.txt

alembic upgrade head             # crea las tablas
uvicorn app.main:app --reload
```

En `.env`, si la API corre fuera de Docker, el host de la base es `localhost` (dentro de
Docker es `db`):

```
DATABASE_URL=postgresql+psycopg://inv:inv_dev@localhost:5432/inventario
```

### Para que el frontend te alcance desde el celular

Levanta la API escuchando en toda la red y añade la IP de tu equipo a `CORS_ORIGINS`:

```powershell
uvicorn app.main:app --reload --host 0.0.0.0
```

---

## Cargar datos

El proyecto **no incluye scripts de carga de datos**: Alembic crea la estructura y los
datos se insertan por SQL o desde la propia aplicación. Orden recomendado en una base
recién creada:

| # | Qué | Cómo |
|---|---|---|
| 1 | Tablas | `alembic upgrade head` |
| 2 | Roles y usuarios | SQL directo (la contraseña va como hash bcrypt, no en texto plano) |
| 3 | Catálogos base | SQL directo: `familias`, `especies`, `unidades_medida`, `tipos_movimiento` |
| 4 | Almacenes y ubicaciones | Pantalla **Almacenes** de la PWA, o SQL |
| 5 | Productos | Pantalla **Productos**, o SQL |
| 6 | Existencias | Pantalla **Lotes** (registrar producción) |

Puntos que conviene no olvidar al insertar a mano:

- **El stock no se escribe.** Lo mantiene el trigger `fn_actualizar_stock()` cuando se
  inserta en `movimientos_inventario`. Un `INSERT` en `lotes` sin su movimiento
  `ENT_PRODUCCION` da existencia cero.
- **El kardex es inmutable.** Los triggers `trg_kardex_no_update` y `trg_kardex_no_delete`
  bloquean `UPDATE` y `DELETE` sobre `movimientos_inventario`; toda corrección es un
  movimiento de ajuste. `TRUNCATE` sí funciona (no dispara esos triggers), que es la vía
  para vaciar la base en desarrollo.
- **`usuarios.password_hash` es bcrypt.** Un usuario insertado con la contraseña en texto
  plano no podrá iniciar sesión.

---

## Probar la API en Swagger

FastAPI genera la documentación interactiva sola: entra a **http://localhost:8000/docs**.
Cada endpoint aparece agrupado por módulo — el auto-descubrimiento de `main.py` los monta
solos.

Para probar un endpoint protegido:

1. **`POST /api/v1/auth/login`** → `Try it out` → `username` y `password` → `Execute`.
   Copia el `access_token`.
2. Botón **`Authorize`** (arriba a la derecha) → pega el token (sin la palabra `Bearer`,
   Swagger la agrega) → `Authorize` → `Close`.
3. A partir de ahí las peticiones ya van firmadas. `GET /api/v1/auth/me` devuelve el
   perfil, y `GET /api/v1/auth/usuarios` responde 200 solo con rol administrador — con
   otro rol da 403, que es el criterio de aceptación del control de acceso (RF01).

---

## Módulos de la API

| Prefijo | Qué cubre |
|---|---|
| `/auth` | Login, refresh y perfil. Tres roles: administrador, almacén, gerencia (RF01) |
| `/productos` · `/catalogos` | Catálogo, familias, especies, unidades, almacenes y ubicaciones (RF02) |
| `/lotes` | Lotes de producción y su existencia viva |
| `/movimientos` · `/stock` | Kardex inmutable y existencias, con salida FEFO (RF03, RF04) |
| `/documentos-venta` | Venta de mostrador, comprobantes y reportes mensuales |
| `/importaciones` | Carga del Excel de ventas del facturador, con conciliación y FEFO |
| `/alertas` · `/push` | Stock mínimo, punto de reorden y vencimiento (RF05) |
| `/sync` | Sincronización de movimientos capturados sin conexión (RF07) |
| `/predicciones` · `/reabastecimiento` | Pronóstico de demanda, ROP y sugerencias (RF08–RF10) |
| `/despachos` · `/conteos` | Pedidos con plazo y conteo físico (RF11, RF15) |
| `/indicadores` | Exactitud de inventario y cumplimiento de despachos (RF12–RF14) |
| `/activos` | Equipos, maquinaria y vehículos |

### Dos reglas transversales

- **FEFO**: toda salida descuenta primero del lote que vence antes. La lógica está
  centralizada en `app/services/lotes.py` y la reutilizan la venta manual y la
  importación del Excel.
- **Una sola tabla de ventas**: vender en el mostrador y cargar el Excel escriben ambas en
  `documentos_venta`, así que los reportes salen iguales venga por donde venga la venta.

---

## Comandos frecuentes

### Base de datos

```powershell
alembic upgrade head                              # aplicar migraciones
alembic downgrade -1                              # deshacer la última
alembic revision --autogenerate -m "descripcion"  # nueva migración
alembic check                                     # ¿hay modelos sin migrar?
alembic history                                   # historial
```

### Calidad

```powershell
pytest                       # toda la suite
pytest -k lotes              # solo lo que coincida
ruff check .                 # lint
ruff check . --fix           # lint con autocorrección
```

Pruebas que se saltan: las de `test_kardex_postgres.py` necesitan un PostgreSQL real con
datos cargados, porque validan los triggers (SQLite no los tiene). Sin eso se marcan como
`skipped`, no como fallo.

### Con Docker

```powershell
docker compose up -d          # levantar
docker compose logs -f api    # ver logs
docker compose exec api bash  # entrar al contenedor
docker compose down -v        # detener y borrar la base
```

---

## Variables de entorno

Se declaran en `.env` (plantilla en `.env.example`). Las que importan:

| Variable | Para qué |
|---|---|
| `DATABASE_URL` | Conexión a PostgreSQL. Con Docker el host es `db`; fuera, `localhost` |
| `SECRET_KEY` | Firma de los JWT. Generar con `python -c "import secrets; print(secrets.token_urlsafe(48))"` |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | Vida del token de acceso |
| `CORS_ORIGINS` | Orígenes autorizados del frontend, separados por coma. En producción lo arma `deploy/docker-compose.prod.yml` a partir de `FRONTEND_DOMAIN` |
| `CORS_ORIGIN_REGEX` | Opcional. Patrón para autorizar dominios que cambian en cada publicación (vistas previas). Ej.: `^https://mi-app[a-z0-9-]*\.example\.com$` |
| `ENVIRONMENT` | `development` o `production` |
| `VAPID_PUBLIC_KEY` · `VAPID_PRIVATE_KEY` | Notificaciones push. Generar con `python scripts/generar_claves_vapid.py` |

---

## Estructura del proyecto

```
backend/
├── alembic/versions/     Migraciones — la ÚNICA fuente de la estructura de la base
├── app/
│   ├── api/v1/           Routers (se auto-descubren; no hay que registrarlos)
│   ├── core/             Configuración, seguridad, errores de dominio, paginación
│   ├── ml/               ETL, features, entrenamiento y predicción
│   ├── models/           Modelos SQLAlchemy
│   └── services/         Reglas de negocio (los routers quedan delgados)
├── scripts/
│   ├── generar_claves_vapid.py    Claves para las notificaciones push
│   └── indicadores_semanales.py   Cálculo manual de los KPI semanales
└── tests/
```

Dos convenciones del código que conviene conocer antes de tocarlo:

- **Los errores de negocio no devuelven `HTTPException`.** Los servicios lanzan las clases
  de `app/core/errores.py` (`NoEncontrado`, `StockInsuficiente`, `CodigoDuplicado`…) y un
  manejador registrado en `app.main` las traduce al código HTTP. Así los servicios no
  dependen de FastAPI y los routers quedan sin lógica.
- **Los routers se montan solos.** `main.py` recorre `app/api/v1/` e importa cada módulo
  con un `router`; añadir un archivo ahí basta para que aparezca en Swagger.

---

## Despliegue

Producción corre en una sola VM de Google Cloud (PostgreSQL, la API y Caddy con HTTPS).
Todo está en [`deploy/`](deploy/README.md): creación de la VM, variables, restauración de
backups, backups diarios y `actualizar.sh` para publicar cambios. El CI de GitHub solo
prueba; no despliega.

---

## Problemas frecuentes

| Síntoma | Causa y salida |
|---|---|
| `ModuleNotFoundError` al arrancar | Falta instalar dependencias: `pip install -r requirements-dev.txt` |
| `/health` responde 503 | La API no alcanza la base. Revisa `DATABASE_URL` y que el contenedor `db` esté arriba |
| `current transaction is aborted` en el cliente SQL | Una sentencia falló antes: `ROLLBACK;` en **esa misma** sesión |
| Un producto queda con existencia cero tras insertar su lote | Falta el movimiento `ENT_PRODUCCION`: el stock lo escribe el trigger, no el `INSERT` en `lotes` |
| `El producto id N exige lote_id` | El producto tiene `requiere_lote = true` y el movimiento llegó sin lote |
| `alembic check` falla en CI | Se tocó un modelo sin crear su migración: `alembic revision --autogenerate` |
