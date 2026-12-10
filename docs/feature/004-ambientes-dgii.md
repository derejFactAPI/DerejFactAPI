# 004 — Ambientes DGII, Mapa de Rutas y Candado de Instancia

## Objetivo

Desacoplar el ambiente DGII de `Empresa.ambiente` y pasarlo a una configuración única por
instancia (`DGII_AMBIENTE`), centralizar el mapa oficial de rutas y host de la DGII con
capitalización configurable en un solo punto, implementar `DGII_SIMULADO_URL` con
validación obligatoria de loopback al arranque, registrar `Comprobante.ambiente` como
columna fiscal protegida y blindar cada base de datos con un candado de ambiente por clase
y auditoría de cambios.

## Alcance

- **Variables de entorno y arranque (`core/settings/base.py`, `core/settings/development.py`, `core/settings/production.py`, `apps/dgii/apps.py`)**:
  - `DGII_AMBIENTE` con exactamente 4 valores válidos: `simulado`, `testecf`, `certecf`, `ecf`.
  - El valor por defecto `"simulado"` **solo existe en desarrollo/tests** (`core/settings/development.py`).
    En producción (`core/settings/production.py`), `DGII_AMBIENTE` es **obligatoria**: si
    falta o está vacía, el arranque falla con `ImproperlyConfigured`.
  - `DGII_SIMULADO_URL` validada al arrancar (`DgiiConfig.ready()` sin acceso a BD): debe
    ser URL HTTP/HTTPS con host loopback únicamente (`127.0.0.1` o `localhost`, sin
    credenciales embebidas); falla al arrancar si no lo es (y es obligatoria cuando
    `DGII_AMBIENTE == "simulado"`).
- **Garantía en runtime + hooks de arranque (`apps/dgii/checks.py`, `core/wsgi.py`, `core/celery.py`, `apps/dgii/utils/ambientes.py`)**:
  - `DgiiConfig.ready()` **no consulta la base de datos** (solo valida variables de entorno).
  - **Caché por proceso + garantía obligatoria antes de HTTP**: ninguna llamada a DGII
    ocurre sin validar el candado de BD (`asegurar_candado_ambiente()`), verificado en
    `DgiiClient.__init__()` y antes de `requests.request()` en `DgiiClient._request()`,
    así como al inicio de `emitir_ecf()` y `consultar_estado()`. La verificación exitosa se
    cachea por proceso (`pid` + `db_name` + `DGII_AMBIENTE`) y se invalida al modificar o
    borrar `EstadoAmbienteDGII`.
  - **Rechazo al arrancar (cuando hay BD disponible y migrada):**
    - **Django System Check** (`apps/dgii/checks.py`): valida configuración (errores `dgii.E001`/`dgii.E002`)
      y, si la tabla `dgii_estado_ambiente` existe en la BD por defecto, verifica que el
      candado coincida con `DGII_AMBIENTE` (error `dgii.E003`); si la tabla aún no existe o
      la BD no es alcanzable durante `check`/`migrate` previo, no rompe el flujo de migración.
    - **Gunicorn / WSGI (`core/wsgi.py`)**: tras `get_wsgi_application()`, ejecuta
      `verificar_candado_en_arranque()` para abortar el arranque del worker HTTP si la BD
      tiene un ambiente incompatible (cuando la tabla del candado ya existe).
    - **Celery (`core/celery.py`)**: conecta `@worker_ready.connect` y `@beat_init.connect`
      a `verificar_candado_en_arranque()` para abortar el inicio de workers/beat ante
      incompatibilidad de candado. (Ni `wsgi.py` ni `worker_ready`/`beat_init` se ejecutan
      durante `manage.py migrate` ni `pytest`.)
- **Mapa centralizado de rutas y URLs (`apps/dgii/utils/ambientes.py`)**:
  - Host base productivo/no productivo: `https://ecf.dgii.gov.do/{ambiente}/{servicio}`
    con `ambiente` en minúscula (`testecf | certecf | ecf`).
  - Host simulado: `{DGII_SIMULADO_URL}/{servicio}`.
  - Rutas confirmadas (fuentes secundarias de SDK):
    - `autenticacion/api/autenticacion/semilla` (`GET`)
    - `autenticacion/api/autenticacion/validarsemilla` (`POST`)
    - `recepcion/api/facturaselectronicas` (`POST`)
    - `consultaresultado/api/consultas/estado?trackid=` (`GET`)
  - Operaciones con solo prefijo confirmado (marcadas **PENDIENTE** en el mapa):
    - `consultaestado` — pendiente de confirmar con la especificación OpenAPI oficial de DGII.
    - `consultatrackids` — pendiente de confirmar con la especificación OpenAPI oficial de DGII.
    - Cualquier intento de resolver o invocar estas operaciones falla con error explícito
      (`OperacionDgiiPendienteError`), sin inventar rutas ni parámetros.
  - Reserva en el mapa: `recepcionfc` con host `fc.dgii.gov.do` (reservado para RFCE en F7;
    no se implementa en esta unidad).
  - Capitalización de rutas/servicios centralizada en un único módulo para poder ajustarla en
    un solo lugar si el servidor DGII distingue mayúsculas/minúsculas.
- **Candado de ambiente por clase (`apps/dgii/models.py`, `apps/dgii/utils/ambientes.py`, management command)**:
  - Modelos en `dgii`:
    - `EstadoAmbienteDGII` (registro único de instancia con el ambiente fijado en la BD).
    - `HistorialCambioAmbienteDGII` (bitácora append-only de inicialización y cambios de
      ambiente autorizados en la instancia).
  - Clasificación de ambientes:
    - `SIMULADO`: `{"simulado"}`
    - `NO_PRODUCTIVO`: `{"testecf", "certecf"}`
    - `PRODUCTIVO`: `{"ecf"}`
  - Comando explícito `python manage.py cambiar_ambiente_dgii <destino> --motivo "..." --confirmar`:
    - Permite únicamente `testecf` ↔ `certecf` (misma clase `NO_PRODUCTIVO`).
    - Exige `--confirmar` además de `--motivo` no vacío.
    - Desactiva los `TokenDGII` activos del ambiente anterior (resolviendo de forma segura
      posibles registros inactivos previos sin disparar el `unique_together` legado).
    - Registra la transición en `HistorialCambioAmbienteDGII` y log de auditoría.
    - Imprime advertencia explícita sobre verificar secuenciales e-NCF y certificados digitales
      del nuevo ambiente.
    - Nunca permite cambiar desde ni hacia `ecf` o `simulado` sobre la misma base.
- **Cliente y servicios DGII (`apps/dgii/utils/dgii_client.py`, `apps/dgii/services.py`, `apps/dgii/models.py`)**:
  - `DgiiClient` y `dgii/services.py` ignoran por completo `Empresa.ambiente` y utilizan
    `DGII_AMBIENTE` + validación de candado + mapa de rutas centralizado.
  - En `DGII_AMBIENTE=simulado`, si no hay servidor escuchando en `DGII_SIMULADO_URL`,
    `DgiiClient` falla con `DgiiClientError` claro indicando que el entorno está en modo
    `simulado` y no hay servidor simulado disponible en esa URL.
  - En `emitir_ecf()` y `consultar_estado()`, si `comprobante.ambiente != ambiente_activo`,
    rechaza explícitamente la operación antes de preparar o contactar a DGII.
  - `DGIILog.ambiente` incorpora la opción `"simulado"` en `choices` (migración `dgii/0004`).
- **Comprobante (`apps/comprobantes/models.py`, `serializers.py`, `admin.py`, migración `0013`)**:
  - Nuevo campo `Comprobante.ambiente` (choices: `simulado | testecf | certecf | ecf`,
    default dinámico desde `get_dgii_ambiente`).
  - Migración `0013_comprobante_ambiente.py`: `SeparateDatabaseAndState` + `RunSQL` con
    `ALTER TABLE comprobantes ADD COLUMN ambiente varchar(20) NOT NULL DEFAULT '<DGII_AMBIENTE>'`
    seguido de `ALTER TABLE comprobantes ALTER COLUMN ambiente DROP DEFAULT` y `reverse_sql`
    (`ALTER TABLE comprobantes DROP COLUMN IF EXISTS ambiente`), comentado para documentar
    por qué no se usa `UPDATE` ni `empresa.ambiente` (para no disparar el trigger `0009`).
    `makemigrations --check` permanece limpio.
  - `ambiente` añadido a la protección de columnas fiscales en `Comprobante.save()`.
  - Expuesto como solo lectura en `ComprobanteReadSerializer`, `ComprobanteCreateSerializer`
    y `ComprobanteAdmin`.
- **Empresa (`apps/empresas/serializers.py`, `apps/empresas/admin.py`, `apps/empresas/models.py`)**:
  - `Empresa.ambiente` queda obsoleto y de solo lectura en API (`EmpresaWriteSerializer`)
    y admin (`EmpresaAdmin`), sin eliminar la columna ni crear migración destructiva.
  - El código de `dgii` ignora `Empresa.ambiente` por completo.
- **Secuenciales (`apps/sequences`)**:
  - Se mantiene el aislamiento únicamente por base de datos, **sin** añadir campo de ambiente
    a `Secuencial`, `NumeroViciado` ni `MovimientoSecuencial`.

### Fuera de alcance

- **Servidor simulado DGII**: la implementación del servidor HTTP simulado local queda para
  **F4/F5**; en esta unidad `DGII_AMBIENTE=simulado` falla con mensaje claro cuando no hay
  servidor levantado en `DGII_SIMULADO_URL`.
- Corrección de `TokenDGII` (`UniqueConstraint` parcial donde `activo=True` y eventual soporte
  de choice `"simulado"` en `TokenDGII.ambiente`): queda diferida explícitamente a **F4**.
- Actualización del trigger SQL de PostgreSQL (`0009` — `prevent_comprobante_update()`) para
  incluir `OLD.ambiente IS DISTINCT FROM NEW.ambiente`: queda registrada como **gap**.
- Implementación de `ValidarSemilla` (F4), consulta real y consumo de cuota PR #2 (F5),
  hardening de autofirmados fuera de `simulado` (F6), y `recepcionfc` / RFCE (F7).
- Modificación de apps fuera de alcance (`api_keys`, `audit`, `clientes`, `pagos`,
  `subscriptions`, `users`, `webhooks`).

## Reglas de negocio

1. **Ambiente único por instancia (`DGII_AMBIENTE`)**:
   - Valores permitidos: `simulado`, `testecf`, `certecf`, `ecf`. Cualquier otro valor falla
     al arrancar Django (`ImproperlyConfigured`).
   - En desarrollo/tests (`core/settings/development.py`) tiene default `"simulado"`.
     En producción (`core/settings/production.py`) es **obligatoria** sin default; si falta
     o está vacía, el arranque falla inmediatamente.
   - El ambiente no es propiedad por tenant: `Empresa.ambiente` es legado/obsoleto y el
     código de `dgii` nunca debe leerlo.
2. **Validación estricta de `DGII_SIMULADO_URL` al arranque**:
   - Si `DGII_SIMULADO_URL` está configurada (no vacía) o si `DGII_AMBIENTE == "simulado"`,
     debe tener esquema `http` o `https` y `hostname` exactamente igual a `127.0.0.1` o
     `localhost` (sin credenciales embebidas).
   - Cualquier host externo, `0.0.0.0`, esquema inválido o valor vacío cuando
     `DGII_AMBIENTE == "simulado"` aborta el arranque con `ImproperlyConfigured`.
3. **Mapa oficial de rutas y centralización de capitalización**:
   - Todas las rutas DGII se resuelven desde una única tabla/mapa en
     `apps/dgii/utils/ambientes.py`.
   - Operaciones confirmadas:
     - `semilla`: `GET` → `autenticacion/api/autenticacion/semilla`
     - `validar_semilla`: `POST` → `autenticacion/api/autenticacion/validarsemilla`
     - `recepcion_ecf`: `POST` → `recepcion/api/facturaselectronicas`
     - `consulta_resultado`: `GET` → `consultaresultado/api/consultas/estado?trackid={trackid}`
   - Operaciones pendientes:
     - `consulta_estado` (`consultaestado`) y `consulta_trackids` (`consultatrackids`):
       marcadas `PENDIENTE_OPENAPI`; resolverlas o invocarlas lanza `OperacionDgiiPendienteError`
       (subclase de `DgiiClientError`).
   - Operación reservada:
     - `recepcion_fc` (`recepcionfc`): host `https://fc.dgii.gov.do`, reservada para F7;
       no implementada en esta unidad.
4. **Candado de ambiente por clase, caché por proceso y auditoría**:
   - `DgiiConfig.ready()` nunca accede a la BD.
   - Antes de cualquier llamada HTTP a DGII (`DgiiClient.__init__`, `DgiiClient._request`,
     `emitir_ecf`, `consultar_estado`), se valida el candado con caché por proceso; si falla,
     se lanza `CandadoAmbienteError` sin ejecutar **ninguna** petición HTTP.
   - Al ejecutar la primera validación sobre una base sin registro en `EstadoAmbienteDGII`,
     se fija `ambiente_actual = settings.DGII_AMBIENTE` y se registra el evento inicial en
     `HistorialCambioAmbienteDGII`.
   - Si `EstadoAmbienteDGII.ambiente_actual != settings.DGII_AMBIENTE`, toda operación DGII
     (así como el system check cuando la tabla existe, `wsgi.py` y los hooks de Celery)
     rechaza la ejecución.
   - El comando `cambiar_ambiente_dgii <destino> --motivo "<razón>" --confirmar`:
     - Exige `--confirmar` y `--motivo` no vacío.
     - Solo permite `testecf` ↔ `certecf` (`NO_PRODUCTIVO`); bloquea siempre `ecf` y `simulado`.
     - Desactiva tokens activos (`TokenDGII`) del ambiente anterior.
     - Actualiza `EstadoAmbienteDGII`, inserta registro append-only en
       `HistorialCambioAmbienteDGII`, limpia el caché del proceso e imprime advertencia sobre
       secuenciales y certificados del nuevo ambiente.
5. **Trazabilidad en `Comprobante.ambiente`**:
   - Cada `Comprobante` nuevo recibe `ambiente = get_dgii_ambiente()` al crearse.
   - `emitir_ecf()` y `consultar_estado()` rechazan comprobantes cuyo `ambiente` difiera del
     ambiente activo de la instancia.
   - En estados `EMITIDO`, `RECHAZADO`, `ACEPTADO` y `ANULADO`, `Comprobante.save()` impide
     modificar `ambiente` como parte de las columnas fiscales protegidas.
6. **Error claro en `simulado` sin servidor**:
   - Cuando `DGII_AMBIENTE == "simulado"` y `requests` lanza `ConnectionError` (u otro
     `RequestException` de conectividad), `DgiiClient` registra el fallo en `DGIILog` con el
     `tipo_operacion` real y lanza `DgiiClientError` explicando claramente que `DGII_AMBIENTE=simulado`
     no encontró un servidor simulado activo en `DGII_SIMULADO_URL`.
7. **Inmutabilidad del historial en `dgii`**:
   - `HistorialCambioAmbienteDGII` es append-only en Python (`save()` bloquea updates tras
     inserción y `delete()` bloquea borrados).
8. **Secuenciales sin campo de ambiente**:
   - `Secuencial`, `NumeroViciado` y `MovimientoSecuencial` permanecen aislados por base de
     datos; no se agrega columna `ambiente`.

## Módulos afectados

- `core/settings/base.py`, `core/settings/development.py`, `core/settings/production.py`
- `core/wsgi.py`, `core/celery.py`
- `apps/dgii/apps.py`, `apps/dgii/checks.py` *(nuevo)*
- `apps/dgii/models.py`, `apps/dgii/migrations/0004_ambientes_candado_y_dgiilog.py` *(nuevo)*
- `apps/dgii/admin.py`
- `apps/dgii/utils/ambientes.py` *(nuevo)*, `apps/dgii/utils/dgii_client.py`
- `apps/dgii/services.py`
- `apps/dgii/management/commands/cambiar_ambiente_dgii.py` *(nuevo)*
- `apps/comprobantes/models.py`, `apps/comprobantes/migrations/0013_comprobante_ambiente.py` *(nuevo)*
- `apps/comprobantes/serializers.py`, `apps/comprobantes/admin.py`
- `apps/empresas/models.py` (comentario de obsolescencia únicamente)
- `apps/empresas/serializers.py`, `apps/empresas/admin.py`
- `tests/dgii/test_ambientes.py` *(nuevo)*, `tests/dgii/test_dgii_client_rutas.py` *(nuevo)*
- `tests/comprobantes/test_comprobante_ambiente.py` *(nuevo)*
- `tests/dgii/conftest.py` (limpieza de caché de candado entre tests si aplica)

## Cambios en Base de Datos

- **`apps/dgii`**:
  - `DGIILog.ambiente`: añade opción `("simulado", "Simulado")` en `choices`.
  - Nuevo modelo `EstadoAmbienteDGII` (tabla `dgii_estado_ambiente`).
  - Nuevo modelo `HistorialCambioAmbienteDGII` (tabla `dgii_historial_ambiente`, append-only).
- **`apps/comprobantes`**:
  - `Comprobante.ambiente`: `CharField(max_length=20, choices=..., default=get_dgii_ambiente)`.
  - Migración `0013_comprobante_ambiente.py`: `SeparateDatabaseAndState` + `RunSQL` con
    `ADD COLUMN ambiente varchar(20) NOT NULL DEFAULT '<DGII_AMBIENTE>'`, seguido de
    `ALTER TABLE comprobantes ALTER COLUMN ambiente DROP DEFAULT`, y `reverse_sql` con
    `ALTER TABLE comprobantes DROP COLUMN IF EXISTS ambiente`. Comentada para documentar
    por qué no se ejecuta `UPDATE` ni se usa `empresa.ambiente` (evitar trigger `0009`).
- **`apps/empresas` y `apps/sequences`**:
  - Sin cambios de esquema ni migraciones destructivas.

## Cambios en API

- `ComprobanteReadSerializer`: expone `ambiente` (solo lectura).
- `ComprobanteCreateSerializer`: incluye `ambiente` en `read_only_fields`.
- `ComprobanteAdmin`: añade `ambiente` a `readonly_fields`, `list_display`, `list_filter`
  y fieldset `DGII`.
- `EmpresaWriteSerializer`: marca `ambiente` en `read_only_fields`.
- `EmpresaAdmin`: incluye `ambiente` en `readonly_fields`.

## Compatibilidad

- **`Empresa.ambiente` pasa a solo lectura:** tanto en el admin como en `EmpresaWriteSerializer`
  (`read_only_fields`), `Empresa.ambiente` ya no es editable. En DRF, cualquier valor de
  `ambiente` que el cliente envíe en `POST` o `PATCH` sobre empresas es **ignorado en silencio**
  sin devolver error 400, conservando compatibilidad con clientes POS/panel existentes que aún
  envíen o lean ese campo. El código de `dgii` ignora por completo su valor.
- Retrocompatible con comprobantes históricos gracias al backfill por `ADD COLUMN ... DEFAULT` +
  `DROP DEFAULT` usando `DGII_AMBIENTE`.
- **Requisito operativo de migración:** `python manage.py migrate` **debe ejecutarse con el
  mismo `.env` (y mismo `DGII_AMBIENTE`) que usará la aplicación en ejecución**, porque la
  migración `comprobantes/0013` lee `DGII_AMBIENTE` al aplicarse para asignar el ambiente a
  los comprobantes existentes.
- Desarrollo y tests siguen funcionando sin cambios en `.env` gracias al default `"simulado"`
  en `core/settings/development.py`; en producción `DGII_AMBIENTE` es obligatoria y rechaza
  `"simulado"`.

## Riesgos y seguimiento

- **Sandbox DGII (`testecf`) — Capitalización de rutas**: la capitalización queda centralizada
  en `apps/dgii/utils/ambientes.py` como riesgo a verificar contra `testecf`.
- **Operaciones pendientes de OpenAPI oficial**: `consultaestado` y `consultatrackids` quedan
  bloqueadas con error explícito hasta confirmar especificación oficial.
- **Servidor simulado (F4/F5)**: en esta unidad no existe servidor simulado levantado;
  cuando `DGII_AMBIENTE=simulado` no encuentra servidor en `DGII_SIMULADO_URL`, devuelve
  error claro (`DgiiClientError`). El servidor simulado se implementará en F4/F5.

## Checklist

- [x] 004.1 Configuración `DGII_AMBIENTE` (default `"simulado"` solo en dev/tests, obligatoria en producción) y `DGII_SIMULADO_URL` (validación loopback al arranque sin DB).
- [x] 004.2 Mapa centralizado de rutas DGII (confirmadas, pendientes bloqueadas, reserva `recepcionfc` para F7, capitalización centralizada).
- [x] 004.3 Modelos `EstadoAmbienteDGII`, `HistorialCambioAmbienteDGII` y `DGIILog.ambiente` (`+simulado`) + migración `dgii/0004`.
- [x] 004.4 Candado por clase con caché por proceso, garantía antes de cualquier HTTP, Django system check + hooks de arranque en `core/wsgi.py` y `core/celery.py`, y comando `cambiar_ambiente_dgii` (`--confirmar`, `--motivo`, desactivación de tokens, advertencia).
- [x] 004.5 `DgiiClient` y `dgii/services.py` desacoplados de `Empresa.ambiente`, validación de `Comprobante.ambiente` y error claro en `simulado` sin servidor.
- [x] 004.6 Campo `Comprobante.ambiente` + migración `0013` (`ADD COLUMN ... DEFAULT` + `DROP DEFAULT` + `reverse_sql`) + protección en `save()` + solo lectura en serializers y admin.
- [x] 004.7 `Empresa.ambiente` obsoleto y de solo lectura (`EmpresaWriteSerializer` y `EmpresaAdmin`); `Secuencial` sin cambios.
- [x] 004.8 Tests en rojo primero, implementación, suite completa en verde, `makemigrations --check` y `manage.py check` limpios.

## Gaps

- **Trigger SQL `0009` (`prevent_comprobante_update`)**: añadir `OLD.ambiente IS DISTINCT FROM NEW.ambiente` en una migración futura.
- **F4 (`TokenDGII`)**: reemplazar `unique_together = [("empresa", "ambiente", "activo")]` por `UniqueConstraint` parcial (`condition=Q(activo=True)`), y añadir `"simulado"` si aplica.
- **F4/F5 (Servidor simulado)**: implementar servidor HTTP simulado local para pruebas end-to-end en modo `simulado`.
- **OpenAPI oficial DGII**: confirmar rutas/parámetros de `consultaestado` y `consultatrackids` y verificar capitalización en `testecf`.
- **F7 (`recepcionfc`)**: implementar flujo RFCE contra `https://fc.dgii.gov.do`.

## Estado

Completada. Tests nuevos pasaron de `55 failed` en rojo a `56 passed` tras implementar;
suite completa en WSL (`venv_linux`): **366 passed** (baseline `308 passed` + 58 nuevos),
`makemigrations --check --dry-run` limpio y `manage.py check` sin incidencias.
