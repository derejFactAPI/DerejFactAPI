# 006 — Onboarding de secuencias

> Unidad de trabajo dividida en cinco fases. Cada fase se documenta, prueba e implementa
> solo tras confirmación explícita de la fase anterior.
>
> Fase actual: **Fase 2 — Conexión e idempotencia de `POST /api/v1/secuencias/`**.
> Fase 1 completada e integrada en `development` (PR #10, `f5683da`). Fase 2 autorizada
> el 2026-12-17 en rama `feature/sequences-onboarding-api`.

## Objetivo

Corregir las fallas encontradas por QA en el onboarding y uso de secuencias e-NCF:

1. **Fase 1:** que ninguna secuencia asigne un e-NCF por debajo de `minimo_asignado`,
   que preview y asignación usen la misma regla, y que el contador no pueda retroceder
   ni modificarse desde API/Admin sin control.
2. **Fase 2:** conectar `POST /api/v1/secuencias/` y hacer idempotente el onboarding.
3. **Fase 3:** gestionar el vencimiento de la secuencia E31 conforme a la regla fiscal
   que se confirme.
4. **Fase 4:** persistir y diferenciar el bloqueo por agotamiento.
5. **Fase 5:** pruebas integrales y regresión de todos los flujos.

## Alcance

### Fase 1 (completada, integrada en `development`)

Solo app `sequences`, más documentación y tests:

- `apps/sequences/exceptions.py` *(nuevo)*:
  - errores de dominio `SecuencialAgotadoError`, `TipoECFBloqueadoError` y
    `SecuencialInconsistenteError`; `services.py` los reexporta para no romper imports
    existentes.
- `apps/sequences/models.py`:
  - helper único para calcular el siguiente número disponible:
    `max(ultimo_numero + 1, minimo_asignado)`;
  - `proximo_encf()` (preview) usa ese helper, valida bloqueo/agotamiento y no consume
    números; lanza `TipoECFBloqueadoError` o `SecuencialAgotadoError` si no hay número
    disponible;
  - al crear un `Secuencial` con `minimo_asignado > 1` y `ultimo_numero` por debajo
    de `minimo_asignado - 1`, normalizar a `minimo_asignado - 1`;
  - `clean()` rechaza `ultimo_numero < minimo_asignado - 1`,
    `ultimo_numero > maximo_asignado` y `maximo_asignado > 9_999_999_999`;
  - `save()` valida con `clean()`, impide retrocesos del contador y cambios de
    `empresa`/`tipo_ecf` en una secuencia existente;
  - corregir el docstring que dice 8 dígitos: el formato real es
    `E + tipo(2) + 10 dígitos`.
- `apps/sequences/services.py`:
  - `obtener_proximo_encf()` usa la misma validación de disponibilidad del modelo y
    nunca asigna un número menor a `minimo_asignado` ni mayor a `maximo_asignado`;
  - conserva el `SELECT FOR UPDATE`;
  - antes de asignar, rechaza con `SecuencialInconsistenteError` si el número
    candidato ya existe en `MovimientoSecuencial` del mismo secuencial (evita
    reutilización si el contador fue manipulado fuera del servicio).
- `apps/sequences/serializers.py`:
  - rechaza cualquier intento de enviar `ultimo_numero` por API;
  - impide cambiar `empresa`, `tipo_ecf`, `minimo_asignado` o `maximo_asignado` en una
    actualización;
  - permite crear una secuencia nueva con rango e identidad;
  - `proximo_encf` devuelve `null` si la secuencia está bloqueada o agotada, en lugar
    de exponer un número no asignable.
- `apps/sequences/views.py`:
  - conserva el flujo de creación/actualización; no se modifica el endpoint de
    onboarding;
  - `preview` responde `409` controlado si la secuencia está bloqueada o agotada.
- `apps/sequences/admin.py`:
  - en edición, los campos operativos (`empresa`, `tipo_ecf`, `ultimo_numero`,
    `minimo_asignado`, `maximo_asignado`) quedan de solo lectura;
  - en alta siguen disponibles para configurar una secuencia nueva.
- `apps/sequences/test_fase1.py` *(nuevo)*:
  pruebas de la Fase 1.
- `docs/feature/006-onboarding-secuencias.md` y `docs/estado.md`.

### Fuera de alcance de la Fase 1

- Conectar `apps/sequences/urls.py` en `core/urls.py` (Fase 2).
- Modificar `onboarding()` o `OnboardingSerializer` (Fase 2).
- `fecha_vencimiento_secuencia` en API/onboarding y validación de vencimiento
  (Fase 3).
- Persistencia y diferenciación del bloqueo por agotamiento (Fase 4).
- Cambiar el flujo de creación de comprobantes o el vínculo movimiento-comprobante.
- Cualquier app prohibida (`api_keys`, `audit`, `clientes`, `pagos`, `subscriptions`,
  `users`, `webhooks`).
- Edición de comprobantes, movimientos o datos históricos.

## Reglas de negocio

1. El número asignado por `obtener_proximo_encf()` es siempre
   `>= minimo_asignado` y `<= maximo_asignado`.
2. El preview `Secuencial.proximo_encf()` debe devolver el mismo número que asignaría
   `obtener_proximo_encf()` en el estado actual de la fila, sin consumirlo. Si la
   secuencia está bloqueada o agotada, el preview no muestra un número asignable:
   lanza la misma condición de dominio y la API responde de forma controlada.
3. `ultimo_numero` representa el último número ya asignado. Nunca puede retroceder.
4. Un `Secuencial` nuevo con `minimo_asignado > 1` y `ultimo_numero` por debajo de
   `minimo_asignado - 1` queda persistido con `ultimo_numero = minimo_asignado - 1`.
   Para `minimo_asignado = 1` sigue siendo `0`.
5. Una secuencia existente no puede cambiar de empresa ni de tipo e-CF por una vía
   ordinaria (API/Admin/modelo). Tampoco puede reducir su `ultimo_numero`.
6. El cliente no puede fijar ni modificar `ultimo_numero`; el rango (`minimo_asignado`,
   `maximo_asignado`) tampoco puede cambiarse en una actualización ordinaria.
7. Al agotar el rango se sigue lanzando `SecuencialAgotadoError`; la persistencia y
   diferenciación del agotamiento se corrige en la Fase 4.
8. Antes de asignar, el servicio verifica que el número candidato no exista ya en
   `MovimientoSecuencial` del mismo secuencial. Si el contador fue manipulado fuera del
   servicio y el candidato ya fue asignado, se lanza `SecuencialInconsistenteError` y
   no se crea un nuevo movimiento; no se corrige el contador en silencio.
9. Aislamiento multi-tenant: toda consulta y actualización sigue filtrando por
   `(empresa, tipo_ecf)`.
10. Montos y fechas no se modifican en esta fase.
11. El formato e-NCF admite como máximo 10 dígitos para el secuencial:
    `9_999_999_999`. El modelo rechaza un `maximo_asignado` superior.

## Diagnóstico de datos (solo lectura)

Autorizado únicamente diagnóstico de solo lectura. **No se modificó, corrigió,
eliminó ni reconcilió ningún dato histórico.**

- No hay una copia de producción disponible en este entorno; no se usaron datos reales
  de producción.
- La base de desarrollo consultada está vacía para las tablas involucradas:
  - `secuenciales`: 0
  - `ultimo_numero < minimo_asignado - 1`: 0
  - `ultimo_numero > maximo_asignado`: 0
  - rangos inválidos: 0
  - duplicados `(empresa, tipo_ecf)`: 0
  - `movimientos_secuenciales`: 0
  - movimientos duplicados `(secuencial, numero_asignado)`: 0
  - movimientos sin comprobante: 0
  - `comprobantes`: 0
  - e-NCF duplicados por empresa: 0
- **Limitación:** este resultado no demuestra nada sobre producción. Cualquier
  constraint de BD queda pendiente de un diagnóstico sobre copia de producción.

## Decisiones

### Decisión 1 — Constraints en BD

**No se incorporan en la Fase 1.** La autorización las condiciona a un diagnóstico
previo de datos existentes. No hay copia de producción disponible y no se autoriza
corregir datos históricos automáticamente. Se implementan las garantías en
modelo/servicio/API/Admin y se deja la propuesta de constraints documentada para una
unidad posterior.

Propuesta pendiente, sujeta a diagnóstico:

- `ultimo_numero >= minimo_asignado - 1`
- `ultimo_numero <= maximo_asignado`
- revisar el tipo de `minimo_asignado`, `ultimo_numero` y
  `MovimientoSecuencial.numero_asignado` para soportar 10 dígitos
  (`PositiveBigIntegerField`), ya que `maximo_asignado` sí es BigInt.

### Decisión 2 — Filas existentes incoherentes

No se corrigen en esta fase. El servicio evita asignar por debajo del mínimo, pero una
fila histórica incoherente requiere diagnóstico y decisión del propietario antes de
cualquier actualización de contador.

### Decisión 3 — Números ya emitidos por debajo del mínimo

No se tocan. Los comprobantes y movimientos históricos son inmutables. Cualquier
e-NCF ya emitido fuera de rango se reporta como hallazgo operativo y no se reasigna.

## Módulos afectados

- `apps/sequences/models.py`
- `apps/sequences/services.py`
- `apps/sequences/serializers.py`
- `apps/sequences/views.py` (solo si la protección de identidad lo requiere; sin tocar
  onboarding)
- `apps/sequences/admin.py`
- `apps/sequences/tests.py` o `apps/sequences/test_*.py` *(nuevo)*
- `docs/feature/006-onboarding-secuencias.md`
- `docs/estado.md`

Sin cambios en `apps/dgii`, `apps/comprobantes` ni `apps/empresas`.

## Cambios en BD

- **Ninguno en la Fase 1.** No se crean migraciones, no se alteran tipos y no se
  corrigen datos históricos.
- La propuesta de constraints y de tipos BigInt queda registrada como gap para una
  unidad posterior, condicionada al diagnóstico de producción.

## Cambios en API

- Se mantiene el contrato general de `POST /api/v1/secuenciales/` para crear secuencias.
- **Cambio de protección:** enviar `ultimo_numero` en creación o actualización se
  rechaza con `400`; el contador solo lo modifica el servicio de asignación.
- **Cambio de protección:** en actualización no se permite cambiar `empresa`,
  `tipo_ecf`, `minimo_asignado` ni `maximo_asignado`; se responde `400`.
- Efecto observable esperado: una secuencia nueva con `minimo_asignado=500` y
  `maximo_asignado=1000` devuelve `ultimo_numero=499` y
  `proximo_encf="E310000000500"`.
- `GET .../secuenciales/{id}/preview/` y el campo `proximo_encf` usan la misma
  validación que la asignación real.
- Si la secuencia está bloqueada o agotada, `preview` responde `409` con `detail`, y el
  campo `proximo_encf` del serializer devuelve `null`.

## Compatibilidad

- Retrocompatible para secuencias con `minimo_asignado = 1` y `ultimo_numero >= 0`
  (`E310000000001` sigue siendo el primero).
- Cambio correctivo esperado para `minimo_asignado > 1`: el primer número pasa a ser
  `minimo_asignado` en lugar de `ultimo_numero + 1`.
- **Ruptura controlada de API:** clientes que enviaban `ultimo_numero` o intentaban
  cambiar el rango/identidad en una actualización recibirán `400`. Es una manipulación
  que la Fase 1 debe impedir.
- No se modifican comprobantes ni movimientos existentes.

## Riesgos

- **Datos productivos:** no se dispone de copia de producción; no se puede afirmar que
  no existan filas incoherentes. Los constraints quedan pendientes.
- **Números históricos fuera de rango:** no se reparan; pueden existir e-NCF ya
  emitidos por debajo del mínimo. Requiere seguimiento operativo.
- **Concurrencia:** el cálculo `max(ultimo_numero + 1, minimo_asignado)` debe seguir
  dentro del `SELECT FOR UPDATE`; se añade prueba con hilos sobre PostgreSQL.
- **Límite numérico:** `ultimo_numero`, `minimo_asignado` y
  `MovimientoSecuencial.numero_asignado` son `PositiveIntegerField` (máximo
  PostgreSQL 2,147,483,647), mientras `maximo_asignado` admite 10 dígitos. Queda
  documentado como incompatibilidad pendiente de migración autorizada.
- **Bypass con `.update()`:** las protecciones de modelo no cubren `QuerySet.update()`;
  hasta que exista un constraint de BD, una actualización SQL directa puede dejar el
  contador incoherente. El servicio detecta el candidato ya presente en
  `MovimientoSecuencial` y se detiene con `SecuencialInconsistenteError`, pero no
  repara el contador automáticamente. No se autoriza ese uso.

## Resultado de ejecución (Fase 1)

- **Pruebas nuevas:** `apps/sequences/test_fase1.py` (26 pruebas, 4 subtests).
- **Rojo previo a la implementación:** las pruebas de mínimo, normalización, preview,
  protección API/Admin, no reutilización y concurrencia fallaron contra el código
  original; los 3 casos de agotamiento ajustados a rango válido 500–501 también
  fallaron por devolver un número fuera de rango o no lanzar la condición.
- **Verde:** `venv_linux/bin/python -m pytest apps/sequences/test_fase1.py -q`
  → **26 passed**, 4 subtests passed.
- **Secuencias:** `venv_linux/bin/python -m pytest apps/sequences -q` → **53 passed**.
- **Suite completa:** `venv_linux/bin/python -m pytest -q` → **427 passed**, 0 failed,
  0 skipped (baseline real previo 401 + 26 nuevos). El baseline escrito inicialmente
  en `docs/estado.md` era `377 passed`, desactualizado en 24 pruebas.
- **Django check:** `manage.py check` → `System check identified no issues`.
- **Migraciones:** `manage.py makemigrations --check --dry-run` → `No changes detected`.
- **Migraciones creadas:** ninguna.
- **Datos históricos:** no se modificaron comprobantes, movimientos ni filas
  existentes; no se ejecutó migración ni reconciliación.
- **Concurrencia:** 25 hilos reales sobre PostgreSQL asignaron exactamente
  `E310000000500`–`E310000000524`, sin duplicados, con contador final 524 y 25
  movimientos.

## Estado

**Fase 1 — Completada** (pendiente de revisión y autorización del propietario para
continuar). Pruebas en verde, checks limpios y documentación actualizada.


### Fase 2 (actual, autorizada)

Solo app `sequences`, más conexión explícita de ruta en `core/urls.py` y
documentación/tests:

- `core/urls.py`:
  - conecta explícitamente `POST /api/v1/secuencias/` al handler de onboarding.
  - no incluye `apps.sequences.urls` completo para no duplicar `/api/v1/secuenciales/`
    (el router central sigue siendo la fuente de esa ruta).
- `apps/sequences/urls.py`:
  - deja de exponer el router `secuenciales` para evitar duplicidad; conserva solo la
    definición de onboarding si se usa como referencia interna.
- `apps/sequences/views.py`:
  - `onboarding()` se vuelve idempotente y atómico (`transaction.atomic()`).
  - serializa por empresa (`select_for_update()` sobre `Empresa`) y bloquea secuenciales
    existentes de los tipos solicitados.
  - la empresa sale exclusivamente del contexto autenticado (API key = `request.user`
    Empresa; JWT = `request.user.empresa`). Nunca del payload.
  - permisos JWT: solo `superadmin` y `admin_empresa` (además de API key con scope
    `empresa:onboarding`). `IsAuthenticated` no es suficiente.
  - crea secuencias nuevas respetando el modelo (`ultimo_numero = minimo_asignado - 1`,
    sin reset manual); no modifica secuencias existentes.
  - repetición exacta (misma empresa/tipo/rango) => no-op idempotente (200), sin tocar
    contador ni crear movimientos.
  - conflicto (misma empresa/tipo con rango distinto) => 409, sin mutación parcial.
  - payload inválido / tipo e-CF no permitido / certificado no soportado => 400.
  - sin suscripción activa, onboarding bloqueado, volumen excede plan o rol JWT no
    autorizado => 403.
- `apps/sequences/serializers.py`:
  - valida tipo e-CF permitido (`TIPOS_ECF`).
  - valida campos de certificado: `actualizar_certificado=true` o presencia de
    `archivo_p12`/`pin_texto_plano` => 400 controlado ("actualización de certificado no
    soportada por este endpoint en esta fase"); combinaciones contradictorias también se
    rechazan (no se aceptan silenciosamente).
- `apps/sequences/services.py` o helper interno pequeño en sequences (solo si hace falta):
  - concentra la lógica de onboarding idempotente; sin cambios a `obtener_proximo_encf()`.
- `apps/sequences/tests.py` / `apps/sequences/test_fase2.py`:
  - pruebas de Fase 2 (ver checklist).

Fuera de alcance Fase 2 (no tocar): `apps/api_keys`, `apps/audit`, `apps/clientes`,
`apps/pagos`, `apps/subscriptions`, `apps/users`, `apps/webhooks`, `apps/comprobantes`,
`apps/dgii`, modelos/servicios de certificados en `empresas`, vencimiento E31, bloqueo
persistente por agotamiento, constraints/migraciones/BigInt, datos históricos.

## Contrato HTTP Fase 2 (`POST /api/v1/secuencias/`)

- `201 Created`: se creó al menos una secuencia nueva. Operación atómica.
- `200 OK`: solicitud repetida e idempotente; todos los ítems ya existen con la misma
  empresa/tipo/rango; no hay modificaciones de contador, rangos ni movimientos.
- `409 Conflict`: conflicto con una secuencia existente (misma empresa/tipo, rango
  distinto) o solicitud contradictoria sobre secuencia existente. Sin mutación parcial.
- `400 Bad Request`: payload o parámetros inválidos (formato, tipo e-CF inválido,
  rango inválido, tipos desde/hasta distintos, certificado no soportado/contradictorio).
- `403 Forbidden`: usuario sin permisos, sin suscripción activa, onboarding bloqueado o
  volumen excede plan.
- `401 Unauthorized`: autenticación ausente o inválida.

**Atomicidad:** todo o nada. Si un elemento presenta conflicto o error, no se crea
parcialmente el resto.

## Reglas de idempotencia Fase 2

- Identidad de secuencia: `(empresa, tipo_ecf)`.
- La empresa se obtiene solo del contexto autenticado; nunca del payload.
- Repetición exacta/mismo rango => no-op idempotente (200), aunque el contador ya haya
  avanzado por asignaciones reales.
- Repetición tras consumo: no altera `ultimo_numero` ni genera `MovimientoSecuencial`.
- Solicitud contradictoria (mismo tipo, rango distinto) => 409.
- No se reasigna secuencia a otra empresa.
- No se modifica tipo ni rango de secuencia existente por onboarding.
- Nunca se confía en contador del cliente; onboarding no acepta ni usa `ultimo_numero`.
- Creación nueva usa `Secuencial(...)`/`create()` para que `save()` normalice
  `ultimo_numero = minimo_asignado - 1` (garantía Fase 1).

## Concurrencia y atomicidad Fase 2

- `transaction.atomic()` envuelve toda la solicitud.
- Se obtiene la empresa autenticada con `select_for_update()` para serializar onboarding
  por empresa.
- Se bloquean secuenciales existentes relevantes (`select_for_update()` filtrando por
  empresa y tipos solicitados).
- Antes de crear, se revalida conflicto/idempotencia bajo lock; se maneja colisión por
  unicidad como respaldo.
- Pruebas de concurrencia con PostgreSQL y conexiones/hilos independientes.

## Certificados (Fase 2)

- `actualizar_certificado=false` (default): no actualiza certificados. Si se envían
  `archivo_p12` o `pin_texto_plano` de forma contradictoria, se rechaza con 400 (no se
  aceptan silenciosamente).
- `actualizar_certificado=true`: 400 controlado con mensaje claro indicando que la
  actualización de certificados no está soportada en esta fase.
- No se almacena archivo P12, no se procesa PIN, no se modifican modelos/servicios de
  certificados.

## Cambios en BD (Fase 2)

- **Ninguno.** No se crean migraciones, no se agregan constraints, no se cambian tipos.

## Compatibilidad

- `/api/v1/secuenciales/` mantiene su comportamiento actual (router central).
- `/api/v1/secuencias/` queda conectada (antes 404 por falta de wiring).
- Los tests existentes de `SaaSGuardOnboardingTest` deben seguir verdes; si una aserción
  existente requiere cambio, se detiene y se avisa antes de modificarla.

## Riesgos Fase 2

- Cambio de permisos JWT en onboarding (antes cualquier autenticado; ahora admin/superadmin)
  puede afectar clientes que usaban JWT no-admin: se considera corrección de seguridad,
  pero se verificará contra tests existentes.
- El contrato HTTP introduce 200 para idempotencia (antes siempre 201 en éxito); clientes
  que dependan estrictamente de 201 en repetición deben ajustarse. Se documenta.
- Concurrencia: el `select_for_update()` sobre la empresa serializa solicitudes concurrentes
  de onboarding, pero hay que vigilar que **todas** las vías de creación de secuencias
  respeten las mismas garantías de unicidad en BD. Mitigación actual: existe
  `UniqueConstraint` en BD (`uq_secuencial_empresa_tipoecf`, `empresa+tipo_ecf`) y el
  onboarding maneja `IntegrityError` como conflicto/idempotencia controlada; aun así queda
  como punto de vigilancia para cualquier nueva ruta de creación.
- Tratamiento HTTP de `SecuencialInconsistenteError` (identificado en Fase 1): el servicio
  lo lanza ante contador inconsistente frente a movimientos, pero la capa API no define aún
  una respuesta HTTP controlada específica. No invalida el cierre de Fase 2; queda pendiente.
- Concurrencia en pruebas: SQLite no valida locking real; la prueba de carrera debe correr en
  PostgreSQL (entorno de pruebas del proyecto).
- No se implementa persistencia de certificados; clientes que enviaban
  `actualizar_certificado=true` recibirán 400 explícito.

## Checklist de ejecución

### Fase 1
- [x] Documento de feature actualizado con alcance autorizado.
- [x] Diagnóstico read-only de la base disponible y registro de limitación de producción.
- [x] Tests en rojo de Fase 1.
- [x] Implementación en modelo/servicio/serializer/vista preview/admin.
- [x] Tests en verde.
- [x] Suite completa y comparación con baseline real `401 passed` → `427 passed`.
- [x] `manage.py check` y `makemigrations --check --dry-run`.
- [x] Actualización de `docs/estado.md` y baseline.
- [x] Reporte de cierre y commits locales (sin push ni PR).

### Fase 2
- [x] Documentación Fase 2 actualizada (contrato HTTP, idempotencia, alcance).
- [x] Tests Fase 2 en rojo (18 pruebas: 17 fallos por 404/comportamiento previo + 1 pasada por regresión de listado existente).
- [x] Implementación Fase 2 (ruta + onboarding idempotente/atómico + validaciones).
- [x] Tests Fase 2 en verde (`apps/sequences/test_fase2.py`: 18 passed).
- [x] `pytest apps/sequences -q` en verde (71 passed, 4 subtests passed).
- [x] Suite completa en verde: **445 passed, 0 failed, 0 skipped, 6 warnings, 4 subtests passed** (baseline previo 427).
- [x] `manage.py check` y `makemigrations --check --dry-run` limpios (sin cambios de migración).
- [x] Actualización de `docs/estado.md` con resultado Fase 2.
- [ ] Commits locales autorizados (sin push/PR/merge).

## Gaps

- [x] **Fase 1 — Mínimo autorizado DGII, preview/asignación y protección del contador**
  - [x] Tests en rojo y verdes: creación 500–1000, preview 500, asignación 500,
    contador bajo mínimo, retroceso rechazado, límite máximo, 25 solicitudes
    concurrentes, API y Admin.
  - [x] Implementación en `models.py`, `services.py`, `serializers.py`,
    `views.py`, `admin.py` y `exceptions.py`.
  - [x] Suite completa en verde vs. baseline `401 passed` → `427 passed`;
    `makemigrations --check` y `manage.py check` limpios.
- [ ] **Detección de contador inconsistente frente a movimientos:** el servicio
  lanza `SecuencialInconsistenteError` y no repara el contador; definir respuesta
  controlada en API/emisión y reconciliación segura con diagnóstico productivo.
- [ ] **Constraints de BD y tipos BigInt:** requieren diagnóstico sobre copia de
  producción y autorización separada.
- [x] **Fase 2 — Conectar la ruta de onboarding `POST /api/v1/secuencias/` e
  idempotencia.** (implementada, pendiente revisión/PR)
  - [x] Ruta conectada en `core/urls.py` sin duplicar `/api/v1/secuenciales/`.
  - [x] Onboarding idempotente/atómico con lock por empresa y secuenciales.
  - [x] Permisos JWT admin/superadmin + API key scope `empresa:onboarding`.
  - [x] Validaciones: tipo e-CF permitido, certificado no soportado/contradictorio => 400.
  - [x] Tests: creación, idempotencia, contador avanzado, conflicto, empresa distinta, permisos, tipo/rango inválido, concurrencia PG, regresión rutas, compatibilidad Fase 1.
- [ ] **Fase 3 — Fecha de vencimiento de la secuencia E31 en la API y el onboarding,
  sujeta a confirmación de la regla fiscal oficial.**
- [ ] **Fase 4 — Persistencia y diferenciación del bloqueo por agotamiento.**
- [ ] **Fase 5 — Pruebas integrales y regresión.**
- [ ] **Certificado en onboarding:** confirmar soporte futuro (fuera de Fase 2).
