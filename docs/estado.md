# Estado de Ejecución — DerejFactAPI
> Actualizado: 17 de diciembre de 2026
> Referencia: `docs/ejecucion.md` v2.6.0

---

## Alcance de trabajo actual

> Restricción operativa vigente para el desarrollo actual en DGII:

- **Apps permitidas:** `dgii`, `comprobantes`, `sequences` y, de `empresas`, únicamente lo relacionado con DGII (`ambiente`, certificados digitales, `TokenDGII`).
- **Apps prohibidas (no leer ni modificar):** `api_keys`, `audit`, `clientes`, `pagos`, `subscriptions`, `users` y `webhooks`.
- **Regla de escalamiento:** si una tarea exige leer o modificar cualquiera de las apps prohibidas, detenerse y consultar antes de continuar.

---

## Dashboard

| Fase | Completado | Total |
|:-----|:----------:|:-----:|
| Fase 0 — Seguridad y Estabilidad | 6 | 6 |
| Fase 1a — Infraestructura (Scopes + Onboarding) | 2 | 2 |
| Fase 1b — Comprobantes CRUD | 4 | 4 |
| Fase 1c — Parches de Validación + Blindaje | 4 | 4 |
| Fase 2 — Webhooks y Notificaciones | 9 | 9 |
| Fase 3 — Deuda Técnica | 6 | 6 |
| Fase 4 — Correcciones de Integración | 2 | 3 |
| Fase DGII — Monitoreo y Operaciones DGII | 10 | 10 |
| Tests de Firmado XML | 5 | 5 |
| Documentación — Estudio Técnico | 1 | 1 |
| **Total** | **49** | **50** |
| Corrección Fiscal — CF.0 (Seguridad) | 4 | 4 |
| Corrección Fiscal — CF.1 (Estados) | 0 | 4 |
| Corrección Fiscal — CF.2 (Firma/XML) | 0 | 4 |
| Corrección Fiscal — CF.3 (Operación) | 0 | 4 |
| Corrección Fiscal — CF.4 (Secundarias) | 0 | 7 |
| DGII e-CF — F2 Validación XSD local | 8 | 8 |

---

## ✅ Resuelto

### Fase 0 — Seguridad y Estabilidad
- ✅ 0.1 Permisos de Pagos (`is_superuser` → `rol`)
- ✅ 0.2 ClienteViewSet con JWT (`_get_empresa()`)
- ✅ 0.3 RecoverPasswordView (eliminar `temp_password`)
- ✅ 0.4 `ValueError` → `ValidationError` en audit/dgii
- ✅ 0.5 Activar middleware de auditoría + fix `Api-Key`
- ✅ 0.6 Rotar credenciales expuestas del `.env`

### Fase 1a — Infraestructura
- ✅ 1.1 Validación de Scopes en `ApiKeyAuthentication`
- ✅ 1.2 Endpoint Onboarding `POST /api/v1/secuencias/`

### Fase 1b — Comprobantes CRUD
- ✅ 1.3 Serializers (motor matemático ROUND_HALF_UP)
- ✅ 1.4 Service + ViewSet (flujo POS atómico)
- ✅ 1.5 Conectar consumo de balance al flujo síncrono
- ✅ 1.6 Migraciones de base de datos

### Fase 1c — Parches de Validación + Blindaje
- ✅ 1.7 Control de e-NCF viciados (`NumeroViciado`)
- ✅ 1.8 Corregir lógica E32 (umbral + cédula)
- ✅ 1.10 Validación MontoTotal para E34
- ✅ 1.11 Implementar `validate_transition()`

### Fase 2 — Webhooks y Notificaciones
- ✅ 2.1 Webhook Serializers
- ✅ 2.2 Webhook Views (CRUD + entregas)
- ✅ 2.3 Webhook Services + Tasks (reintentos HMAC)
- ✅ 2.4 Disparar webhooks desde dgii/services.py
- ✅ 2.5 App notificaciones (models + services)
- ✅ 2.6 Tasks de notificaciones + templates
- ✅ 2.7 Completar `notificar_pagos_proximos`
- ✅ 2.8 Celery Beat nocturno (`CONTINGENCIA`)
- ✅ 2.9 Backoff con jitter en reintentos

---

## 🔄 En Progreso

### Onboarding de secuencias (`docs/feature/006-onboarding-secuencias.md`)
- [x] **Fase 1 — Respetar el rango autorizado por la DGII (mínimo del rango)**
  - [x] Documento de feature `006`, diagnóstico read-only y alcance autorizado
  - [x] Tests en rojo y verdes: `apps/sequences/test_fase1.py` (26 pruebas, 4 subtests)
  - [x] ORM/API 500–1000 → `E310000000500`, preview coherente sin consumo, rango 1–10 sin regresión, 25 solicitudes concurrentes reales en PostgreSQL, agotado/máximo, bloqueo, protección API/Admin y aislamiento por empresa
  - [x] Implementación (`apps/sequences/models.py`, `services.py`, `serializers.py`, `views.py`, `admin.py`, `exceptions.py`); **sin migraciones**
  - [x] Suite completa en verde: **427 passed** (baseline real previo 401 + 26 nuevos; se corrige la referencia obsoleta `377`), `makemigrations --check --dry-run` y `manage.py check` limpios
  - [x] Gaps documentados: constraints/BD y BigInt pendientes de diagnóstico productivo
- [x] **Fase 2 — Conectar la ruta de onboarding `POST /api/v1/secuencias/` e idempotencia** (pendiente revisión/PR)
  - [x] Ruta conectada en `core/urls.py` (`POST /api/v1/secuencias/`) sin incluir router de `sequences.urls` (evita duplicar `/api/v1/secuenciales/`)
  - [x] `onboarding()` idempotente/atómico: lock por empresa (`select_for_update`), lock de secuenciales existentes, creación segura, sin reset de contador, sin reasignar empresa ni cambiar tipo/rango existente
  - [x] Contrato HTTP: `201` creación, `200` repetición idempotente, `409` conflicto de rango, `400` payload/certificado no soportado, `403` permisos/suscripción/bloqueo/volumen, `401` auth
  - [x] Permisos JWT: solo `superadmin` y `admin_empresa` (API key mantiene scope `empresa:onboarding` existente)
  - [x] Validaciones: tipo e-CF permitido (`TIPOS_ECF`), certificado (`actualizar_certificado=true` o campos P12/PIN) => `400` controlado; no se guarda P12/PIN
  - [x] Tests en rojo primero (ruta 404 / comportamiento previo) y verdes: `apps/sequences/test_fase2.py` (18 pruebas, incluye concurrencia PG 5 hilos)
  - [x] Regresión secuencias: `pytest apps/sequences -q` => **71 passed**, 4 subtests passed
  - [x] Suite completa: **445 passed, 0 failed, 0 skipped, 6 warnings, 4 subtests passed** (baseline previo 427)
  - [x] `manage.py check` sin issues; `makemigrations --check --dry-run` => `No changes detected`
  - [ ] **Riesgo a vigilar (no bloqueante):** verificar que toda vía de creación de secuencias respete unicidad BD (`uq_secuencial_empresa_tipoecf` ya existe; onboarding maneja `IntegrityError`); definir tratamiento HTTP controlado para `SecuencialInconsistenteError` (deuda Fase 1).
- [ ] **Fase 3 — Fecha de vencimiento de la secuencia (E31) en la API y el onboarding** (no autorizada)
- [ ] **Fase 4 — Que el bloqueo por rango agotado quede guardado**

### Fase 4 — Correcciones de Integración
- [x] 4.1 Disparar `enviar_recibo_pago` desde `_confirmar_pago_internamente`
- [x] 4.2 Endpoint `POST /api/v1/tasks/run/` para ejecutar tareas Celery manualmente
- [ ] 4.3 Endpoints PDF (`pdf/a4/` y `pdf/80mm/`) — documentación de endpoints existentes

### Fase DGII — Monitoreo y Operaciones DGII
- [x] DGII.1 Agregar campos a `DGIILog`
- [x] DGII.2 Agregar campos a `Comprobante` + `EMITIDO`
- [x] DGII.3 Actualizar `DgiiClient._log()`
- [x] DGII.4 Refactor `emitir_ecf()` y `consultar_estado()`
- [x] DGII.5 Actualizar `reintentar_envio_ecf` en tasks
- [x] DGII.6 Crear `DGIILogSerializer`
- [x] DGII.7 Actualizar `ComprobanteCreateSerializer`
- [x] DGII.8 Crear `DGIILogViewSet`
- [x] DGII.9 Agregar 3 `@action` a `ComprobanteViewSet`
- [x] DGII.10 Registrar rutas + admin

### DGII e-CF — Corrección de integración (F1–F6)
- [x] F2.1 Vendorizar originales E31/E32/E34 en `apps/dgii/schemas/originales/`
- [x] F2.2 Vendorizar copias corregidas + `README.md` con URLs y SHA-256
- [x] F2.3 `.gitattributes` con `apps/dgii/schemas/** -text`
- [x] F2.4 `xsd_validator.py` con caché por hilo y errores legibles
- [x] F2.5 Gate post-firma en `_ejecutar_envio` (antes de guardar y de enviar)
- [x] F2.6 Fixtures estructurales válidos E31/E32/E34
- [x] F2.7 22 tests: esquemas, parche, hashes, válidos, inválidos y gate
- [x] F2.8 Suite completa en verde (209 passed)
- [x] F1 Builder alineado al XSD
  - [x] F1.0 Helper compartido de totales (`apps/comprobantes/totals.py`)
  - [x] F1.1 Migraciones + modelos (`indicador_bien_servicio`, `fecha_vencimiento_secuencia`)
  - [x] F1.2 `validar_ecf_estructura()` con placeholders pre-firma
  - [x] F1.3 Gate pre-firma en `_ejecutar_envio`
  - [x] F1.4 Builder E31 + tests (commit E31)
  - [x] F1.5 Builder E32 + tests (commit E32)
  - [x] F1.6 Builder E34 + tests (commit E34)
  - [x] F1.7 Desacoplar `test_xml_signing.py` del builder
  - [x] F1.8 Suite verde al cierre del commit E34 (261 passed, 1 skipped)
  - [x] F1.9 Estados de envío: preparar antes de `ENVIADO`, guardas de doble envío e
        `INCIERTO`, timeout → `INCIERTO` (commit final F1)
- [x] F3 Firma en perfil DGII (`docs/feature/003-firma-perfil-dgii.md`)
- [x] **004 Ambientes DGII, rutas y candado de instancia** (`docs/feature/004-ambientes-dgii.md`)
  - [x] 004.1 `DGII_AMBIENTE` (default `"simulado"` solo dev/tests, obligatoria en producción) + `DGII_SIMULADO_URL` loopback (`127.0.0.1` o `localhost`) validada sin BD en `ready()`
  - [x] 004.2 Mapa centralizado de rutas DGII (confirmadas, `consultaestado`/`consultatrackids` bloqueadas como pendientes OpenAPI, reserva `recepcionfc` para F7, capitalización centralizada)
  - [x] 004.3 Modelos `EstadoAmbienteDGII`, `HistorialCambioAmbienteDGII` y `DGIILog.ambiente` (`+simulado`) con migración `dgii/0004`
  - [x] 004.4 Candado por clase con caché por proceso, garantía antes de cualquier HTTP, system check + hooks `wsgi`/`celery`, y comando `cambiar_ambiente_dgii` (`--confirmar`, `--motivo`, desactivación de tokens, advertencia)
  - [x] 004.5 `DgiiClient` y `dgii/services.py` desacoplados de `Empresa.ambiente`, validación de `Comprobante.ambiente` y error claro en `simulado` sin servidor
  - [x] 004.6 `Comprobante.ambiente` + migración `0013` (`ADD COLUMN ... DEFAULT` + `DROP DEFAULT` + `reverse_sql`) + protección fiscal en `save()` + read-only API/Admin
  - [x] 004.7 `Empresa.ambiente` solo lectura (DRF ignora en silencio) y obsoleto; `Secuencial` aislado solo por BD
  - [x] 004.8 Tests en rojo primero, implementación, suite completa, `makemigrations --check` y `manage.py check` en verde
- [x] **F4 Autenticación (`Semilla → Firma → ValidarSemilla → TokenDGII`)** (`docs/feature/005-autenticacion-dgii.md`)
  - [x] F4.0 (Bloque 1) Documentación y corrección de baseline (`366 passed`)
  - [x] F4.1 (Bloque 2) Migración `empresas/0005` (`UniqueConstraint` parcial `activo=True` + `"simulado"`) y conservación de historial en `cambiar_ambiente_instancia()`
  - [x] F4.2 (Bloque 2) Helper compartido `apps/dgii/utils/certificados.py`
  - [x] F4.3 (Bloque 2) `DgiiClient`: `pg_advisory_xact_lock`, margen contra `expira_at`, refresh `401` por `id` de token y redacción de `DGIILog`
  - [x] F4.4 (Bloque 2) Tests en rojo (`11 failed`) y verde (`11 passed`) de migración, concurrencia multi-hilo, `401` y redacción
  - [x] F4.5 (Bloque 3) XSD semilla vendorizado con hash, `validar_semilla()`, firma sin `FechaHoraFirma`, `DgiiClient._firmar_semilla` real y simulador local `tests/dgii/simulador.py`
- [ ] F5 Recepción y consulta
- [ ] F6 Cierre (QR/timbre, hardening de certificados)

> **Deuda de estados — RESUELTA en el commit final de F1:** `emitir_ecf()` ya no marca
> `estado_dgii = ENVIADO` antes de construir/validar el XML. La preparación (build, gate
> pre-firma, firma, gate XSD y guardado) ocurre **dentro del lock y antes** de la
> transición; si falla, el comprobante conserva su estado y se registra
> `ComprobanteEvento` + `ultimo_error`. `ENVIADO → ERROR_RED` y `ENVIADO → INCIERTO` ahora
> son transiciones válidas. Una segunda llamada sobre `ENVIADO` o `INCIERTO` retorna sin
> preparar ni enviar. Queda para **F5** la consulta tras `INCIERTO` y el resto de la tabla
> de decisión.
>
> **INCIERTO:** ya existía. Sus salidas (`→ ENVIADO`, `→ ERROR_RED`) se usan únicamente
> como resultado de `aplicar_resultado_dgii()` (consulta). `emitir_ecf()` **nunca**
> reenvía desde `INCIERTO`; un test fija esa regla.
>
> **Timeout:** un timeout de red marca `INCIERTO` (nunca `CONTINGENCIA`). Así se evita el
> reenvío automático de `reintentar_contingencia` sin consultar antes.
>
> **Reintento:** `POST .../reintentar/` ya no adelanta `ENVIADO`; solo encola la tarea.
> La transición la hace `emitir_ecf()` después de preparar el XML, de modo que un fallo de
> preparación deja el comprobante en `ERROR_RED`/`CONTINGENCIA` y sigue siendo reintentable.
>
> **Secuencia:** si la preparación falla, el e-NCF ya persistido no se libera y queda como
> hueco de secuencia. Con el nuevo orden, la asignación hecha dentro de la misma transacción
> se revierte; el hueco aplica a números ya reservados (alta por API o intento previo). El
> reporte de rangos no usados (**ANECF**) queda **fuera de alcance**.
>
> **Bug preexistente corregido:** `DGIILog.save()` usaba `if self.pk` para detectar
> modificaciones, pero `id` es un `UUIDField` con `default=uuid.uuid4`, así que **toda
> creación** lanzaba "Los registros de auditoría no pueden modificarse". El camino de envío
> exitoso nunca había estado cubierto por pruebas. Ahora usa `if not self._state.adding`.
>
> **Cambio incompatible F1:** `indicador_bien_servicio` es ahora requerido en
> `POST /api/v1/comprobantes/` (campo de cada detalle). Los clientes POS deben enviarlo.
>
> **Regla E32 activa (F1):** el servicio de envío bloquea con
> `EnvioE32NoPermitidoError` cualquier E32 con `monto_total < RD$250,000.00` antes de
> firmar, sin cambiar estados y sin llamar a DGII. Esos comprobantes van como RFCE (F7).
>
> **Deuda F1:** `ComprobanteDetalle.unidad_medida` tiene `default=1`, que en DGII significa
> **BARR (Barril)**. No se cambia; el POS debe enviar el código real.
>
> **Deuda cosmética F1/E34:** las etiquetas de `Comprobante.codigo_modificacion`
> (`4` “Contingencia”, `5` “Referencia E32”) no coinciden literalmente con el XSD
> (`4` “Reemplazo NCF emitido en contingencia”, `5` “Referencia Factura Consumo
> Electrónica”). Los valores 1–5 sí coinciden; cambiarlas genera migración, así que queda
> pendiente.
>
> **Limitación E34:** el XSD acepta `NCFModificado` de 11–19 caracteres (NCF físicos), pero
> la FK obligatoria solo permite referenciar comprobantes del sistema.
>
> **Validaciones de negocio pendientes (fuera del XSD):**
> - Monto de la nota ≤ monto de la referencia — dueño **serializer**, unidad sugerida **F7**.
> - Referencia `ACEPTADO` por DGII y de tipo modificable — dueño **servicio**, unidad **F5**.
> - `fecha_emision` de la referencia no futura — dueño **serializer**, unidad **F7**.
> - Coherencia `ncf_modificado` ↔ `referencia.encf` — dueño **serializer**, unidad **F7**.
> - Referenciar NCF físicos sin comprobante en el sistema — dueño **modelo/servicio**, **F7**.
>
> **Tarea separada — trigger `trg_detalle_immutable`:** el trigger actual
> (`comprobantes/0002`) es `BEFORE UPDATE OR DELETE` y retorna `NEW`; en un DELETE `NEW` es
> NULL, así que PostgreSQL cancela el borrado en silencio. Debe levantarse una excepción en
> UPDATE y DELETE en vez de cancelar el borrado en silencio; requiere migración propia,
> test, y revisar si algún código depende del comportamiento actual. **No se toca en esta
> rama.** Búsqueda hecha el 2026-12-08: ningún código ni test del repo hace `.delete()`
> directo sobre `ComprobanteDetalle` (los `.delete()` existentes son de `Comprobante`,
> `AuditLog` y un endpoint de clientes).
>
> **⚠️ CONDICIÓN PREVIA PARA PRODUCCIÓN — Consumo de cuota del PR #2 (deuda para F5):**
> `ComprobantesService.create_comprobante()` (`apps/comprobantes/services.py`) descuenta
> el `PaqueteComprobantes` **al crear** el comprobante en BD (y sin usar `consumir_cuota()`),
> en lugar de descontar al enviar a la DGII. **Ningún cliente real debe emitir** hasta
> resolver esta deuda en **F5**: `consumir_cuota()` debe ejecutarse únicamente cuando el
> e-CF realmente se envió a la DGII (coherente con el flujo `preparar → ENVIADO → HTTP`),
> y los rechazos ocasionados por error nuestro deben revertirse/devolverse con
> `revertir_consumo_cuota()`.
>
> **Riesgos y notas F3 (firma en perfil DGII):**
> - **Sandbox TesteCF:** verificar aceptación real del prefijo `ds:` (`ns="ds"`) y de XML
>   UTF-8 sin BOM.
> - **Hardening F6:** el firmador admite certificados autofirmados para pruebas; en F6 deben
>   permitirse solo en modo simulado.
> - **Verificación independiente:** `lxml` C14N y `xmlsec` comparten `libxml2` (mientras
>   `cryptography` verifica RSA-SHA256/SHA-256 con OpenSSL). `signxml` queda en
>   `requirements-dev.txt` como dependencia opcional de desarrollo (no en producción).
>
> **Gaps y riesgos 004 (Ambientes DGII y candado):**
> - **Trigger SQL `0009` (`prevent_comprobante_update`):** queda pendiente como gap añadir
>   `OLD.ambiente IS DISTINCT FROM NEW.ambiente` al trigger de PostgreSQL en una migración
>   futura; en 004 la protección de `ambiente` se implementa en `Comprobante.save()`.
> - **F4 (`TokenDGII`):** la corrección de `unique_together = [("empresa", "ambiente", "activo")]`
>   por un `UniqueConstraint` parcial (`activo=True`) NO va en 004: queda asignada a **F4**.
> - **Sandbox TesteCF (capitalización y rutas):** la capitalización de rutas DGII queda
>   centralizada en un solo módulo y registrada como riesgo a verificar en sandbox `testecf`.
>   Las operaciones `consultaestado` y `consultatrackids` quedan registradas como pendientes
>   de confirmar con el OpenAPI oficial de DGII y fallan explícitamente si se invocan.

### Fase 3 — Deuda Técnica
- ✅ 3.1 `CleanModelSerializer` con `partial=True`
- ✅ 3.2 HMAC con `id` y `creado_at`
- ✅ 3.3 Idempotency Key (header del POS)
- ✅ 3.4 Tests: sequences, subscriptions, webhooks
- ✅ 3.5 Documentar `certecf` + `USUARIO_EMPRESA`
- ✅ 3.6 Catálogos DGII como modelos editables vía admin

### Tests de Firmado XML
- ✅ TXML.1 Script generación .p12 autofirmado + PIN cifrado
- ✅ TXML.2 Fixtures pytest (conftest.py): certificado, empresa, PIN Fernet
- ✅ TXML.3 Casos de prueba: carga, firma, código seguridad, certificado usado, XML mal formado, PIN incorrecto
- ✅ TXML.4 Fix `xmlsec.KeyFormat.PKCS12` → `PKCS12_PEM` (compatibilidad xmlsec 1.3.15 ↔ 1.3.17)

### Documentación — Estudio Técnico
- ✅ DOC.1 `docs/studio.md` creado: radiografía completa del sistema real, inventario de endpoints con ejemplos, capítulo profundo de la app DGII, máquinas de estado, Celery, pruebas/CI y 18 hallazgos críticos consolidados

---

## ⚠️ Discrepancias detectadas en la auditoría (2026-11-19)

> Detectadas al redactar `docs/studio.md`. Se conservan las marcas históricas, pero **no se sostienen contra el código actual**.

| Task | Marca histórica | Realidad en código |
|:-----|:----------------|:-------------------|
| 1.2 Onboarding | ✅ Hecho | La vista `onboarding()` existe, pero `apps/sequences/urls.py` **no está incluido** en `core/urls.py` → ruta inalcanzable por HTTP |
| 4.2 `POST /api/v1/tasks/run/` | ✅ Hecho | No existe `apps/tasks/`, ni vista, ni ruta. Solo aparece en la documentación |
| 4.3 Documentación PDF | ⬜ Pendiente | Los endpoints `pdf/a4/` y `pdf/80mm/` ya existen y están documentados |
| Fase DGII (emisión) | ✅ 10/10 | Modelos/rutas/acciones existen, pero el pipeline no cierra: `ValidarSemilla` sin implementar, XML con campos legacy vacíos, reintentos incompatibles con la máquina de estados |
| `docs/arqui.md` | Estados y scopes | `EN_COLA`, `FALLO_CONEXION`, `ERROR_CERTIFICADO` y `comprobantes:emision` **no existen** en el código |

Estas discrepancias quedan documentadas en `docs/studio.md` (§13 y §14) como deuda técnica a resolver en una fase de corrección.

---

## Historial de Avance

| Fecha | Fase | Task | Cambio |
|:-----|:-----|:----|:-------|
| 2026-06-02 | — | — | Plan creado con 31 tasks en 6 fases |
| 2026-06-02 | Fase 0 | 0.1–0.6 | Fase 0 completada: 6 bugs de seguridad corregidos |
| 2026-06-02 | Fase 1a | 1.1–1.2 | Scopes con regex en ApiKeyAuthentication + endpoint onboarding POST /api/v1/secuencias/ |
| 2026-06-02 | Fase 1b | 1.3–1.6 | Serializers con ROUND_HALF_UP, service POS atómico, consumo balance, migraciones DB |
| 2026-06-02 | Fase 1c | 1.7–1.11 | NumeroViciado, fix E32 cédula, MontoTotal E34, validate_transition máquina estados |
| 2026-06-02 | Fase 2 | 2.1–2.9 | Webhooks CRUD + HMAC + servicios, disparo desde DGII, notificaciones (4 templates + tasks), backoff con jitter, Celery Beat nocturno CONTINGENCIA |
| 2026-06-02 | Fase 3 | 3.1–3.3 | CleanModelSerializer partial=True, HMAC audit con id+creado_at, Idempotency Key desde header del POS |
| 2026-06-02 | Fase 3 | 3.4–3.6 | Tests (sequences, subscriptions, webhooks), docs certecf+USUARIO_EMPRESA, Catálogos DGII (6 modelos + admin + seed command) |
| 2026-06-06 | Fase 4 | 4.1 | Plan y corrección: `enviar_recibo_pago.delay(pago.id)` desde `_confirmar_pago_internamente` |
| 2026-06-06 | Fase 4 | 4.2 | Plan: endpoint `POST /api/v1/tasks/run/` para disparar tareas Celery manualmente |
| 2026-06-06 | Fase 4 | 4.3 | Documentación de endpoints PDF `pdf/a4/` y `pdf/80mm/` en `docs/ejecucion.md` |
| 2026-06-07 | Fase DGII | — | Fase DGII creada con 10 tareas: monitoreo, consulta, reintento y emisión directa contra DGII. Separación `estado`/`estado_dgii` |
| 2026-06-07 | Fase DGII | 1–10 | Implementación completa: modelos + migraciones + cliente DGII + servicios + tasks + serializers + views + rutas + admin |
| 2026-06-07 | Fase 0.7 | Fixes | Arreglo de 7 fallos + 1 error en tests de secuencias e-NCF: `maximo_asignado` → `PositiveBigIntegerField`, `services.py` persiste `bloqueado=True` al agotar rango, tests actualizados a formato 13-char DGII |
| 2026-06-07 | Tests XML | TXML.1–4 | Tests de firmado XML con .p12 autofirmado: fixtures pytest, 10 tests pasan (2 DB-dependientes), fix `xmlsec.KeyFormat.PKCS12` → `PKCS12_PEM` (compatibilidad 1.3.15 ↔ 1.3.17) |
| 2026-06-07 | Tests XML | TXML.5 | Alineación de `build_ecf_xml()` al XSD oficial DGII: `Id="ECF"`, namespace `http://dgii.gov.do/ecf`, nombres de nodos corregidos, `sign_xml()` con `add_ids()` + `URI="#ECF"`, 13/13 tests no-DB pasan. |
| 2026-11-19 | Documentación | DOC.1 | Creación de `docs/studio.md`: estudio técnico completo (arquitectura, endpoints con ejemplos, app DGII en profundidad, estados, Celery, tests/CI, hallazgos). Se registran 5 discrepancias entre docs y código |
| 2026-11-19 | Corrección Fiscal | CF.0.1 | Scopes fail-closed con mapa (método, ruta) -> scope en ApiKeyAuthentication. Tests pasando |
| 2026-11-19 | Corrección Fiscal | CF.0.2 | Inmutabilidad real: 409 en API (PUT/PATCH/DELETE) para EMITIDO/ACEPTADO/RECHAZADO, trigger Postgres por columnas fiscales y save() blindado. Tests pasando |
| 2026-11-19 | Corrección Fiscal | CF.0.3 | recover-password no altera contraseñas, usa token de reseteo y respuesta uniforme anti-enumeración. Tests pasando |
| 2026-11-19 | Corrección Fiscal | CF.0.4 | AuditLog firma HMAC antes del INSERT sin violar trigger append-only de Postgres. Tests pasando |
| 2026-11-21 | Verificación Fase 0 | CF.0.0 | Reparado el entorno de verificación: `pytest.ini` (faltaba), `pytest-django`, `lxml==6.1.1`+`xmlsec==1.3.17` (libxml2 2.14.6), PIN cifrado al vuelo, clamp de backoff, test de webhooks con códigos. Línea base: **181 passed**, `check` limpio con Django 5.0.6 |
| 2026-11-21 | Verificación Fase 0 | CF.0.1 | Añadidos patrones de scope para `clientes` (reusa scopes de comprobantes). Tests de `clientes` y `api_keys` en verde |
| 2026-11-21 | Verificación Fase 0 | CF.0.2 | Guards 409 ahora cubren `ANULADO` vía `ESTADOS_INMUTABLES` |
| 2026-11-21 | Verificación Fase 0 | CF.0.3 | Flujo de recuperación completo: correo real con enlace + `POST /auth/reset-password/` (token de un solo uso). 7 tests nuevos |
| 2026-11-21 | Verificación Fase 0 | CF.0.4 | `api_key_prefix` 8→11 + migración `audit/0002`; el middleware de auditoría ya puede insertar sin `DataError` |
| 2026-12-08 | DGII e-CF | F2 | XSD oficiales vendorizados (E31/E32/E34) con originales + parche E31 documentado por SHA-256; validador lxml con caché por hilo y gate post-firma en `_ejecutar_envio`. 22 tests nuevos, suite 209 passed. Deuda F5: `emitir_ecf` marca ENVIADO antes del gate |
| 2026-12-08 | DGII e-CF | F1 (commit E31) | Helper de totales, migraciones (`indicador_bien_servicio`, `fecha_vencimiento_secuencia`), `validar_ecf_estructura()`, gate pre-firma y builder E31 alineado al XSD. 18 tests nuevos; suite 240 passed, 1 skipped (F3). API: `indicador_bien_servicio` requerido |
| 2026-12-08 | DGII e-CF | F1 (commit E32) | Builder E32 (sin `FechaVencimientoSecuencia`, `Comprador` opcional) + bloqueo de envío E32 bajo RD$250,000 antes de firmar/estados/DGII. 8 tests nuevos; suite 248 passed, 1 skipped. Riesgo `<Comprador/>` vacío a verificar en sandbox |
| 2026-12-08 | DGII e-CF | F1 (commit E34) | Builder E34 con `IndicadorNotaCredito` (≤30 días = 0, ≥31 = 1, fecha RD) e `InformacionReferencia` desde la FK; serializer exige referencia de la misma empresa y `codigo_modificacion` 1–5. 13 tests nuevos; suite 261 passed, 1 skipped |
| 2026-12-08 | DGII e-CF | F1 (commit final) | Preparación antes de `ENVIADO` bajo lock; guardas de doble envío y `INCIERTO`; `ENVIADO→ERROR_RED/INCIERTO`; timeout→`INCIERTO`; fallo de preparación deja evento y `ultimo_error`; reintento ya no adelanta `ENVIADO`; fix `DGIILog.save()` en creación. 10 tests nuevos; suite 271 passed, 1 skipped |
| 2026-12-08 | DGII e-CF | PR #2 + #3 en `development` | Integrado PR #2 (seguridad API Keys y suscripciones) y PR #3 (F1+F2 completas) en `development` (`e525730`). Nuevo baseline en WSL (`venv_linux`): **292 passed, 1 skipped**, `makemigrations --check` limpio. Se registra deuda de consumo del PR #2 para F5 |
| 2026-12-08 | DGII e-CF | F3 (docs) | Creado `docs/feature/003-firma-perfil-dgii.md` en rama `feat/dgii-f3-firma-xml` |
| 2026-12-08 | DGII e-CF | F3 (cierre) | Firma XMLDSig en perfil DGII (`C14N` inclusivo, `URI=""`, `RSA-SHA256`, `ns="ds"`, XML compacto), `Comprobante.fecha_hora_firma` + migración `0012`, `.p12` y PIN solo en memoria, validación RSA >= 2048 y vigencia X.509, correspondencia X.509 embebido vs `certificado_usado`, `CodigoSeguridad` base64 estándar, reutilización en reintentos verificando `xml_hash`, verificación independiente (`lxml` C14N + `cryptography`), tests con autofirmados en memoria y reactivación E31/E32/E34. Suite: **306 passed** (0 skipped); `makemigrations --check` limpio |
| 2026-12-09 | DGII e-CF | F3 (ajuste) | Validación obligatoria (sin saltos silenciosos) de `<ds:X509Certificate>` y `<ds:SignatureValue>` en `_preparar_envio`, adaptación de 5 mocks con fixture E31 firmado en `conftest.py`, 2 tests nuevos de ausencia de X.509/`SignatureValue`, y creación de `requirements-dev.txt` (`signxml`). Suite: **308 passed** (0 skipped); `makemigrations --check` limpio |
| 2026-12-09 | DGII e-CF | 004 (docs) | Creado `docs/feature/004-ambientes-dgii.md` y actualizado `docs/estado.md` con la sección "Alcance de trabajo actual", reglas de `DGII_AMBIENTE`/`DGII_SIMULADO_URL`, mapa de rutas, candado por clase, `Comprobante.ambiente`, `Empresa.ambiente` obsoleto y gaps (`0009`, `TokenDGII` en F4, OpenAPI/capitalización) |
| 2026-12-10 | DGII e-CF | 004 (cierre) | Implementados `DGII_AMBIENTE` (default `"simulado"` solo dev/tests, obligatoria en producción), validación loopback de `DGII_SIMULADO_URL`, mapa centralizado de rutas, candado `EstadoAmbienteDGII` + `HistorialCambioAmbienteDGII` (append-only en `dgii`), caché por proceso, system check + hooks `wsgi`/`celery`, comando `cambiar_ambiente_dgii`, `Comprobante.ambiente` + migración `0013` (`ADD COLUMN ... DEFAULT` + `DROP DEFAULT` + `reverse_sql`), y `Empresa.ambiente` obsoleto/solo lectura. Suite final tras commit de cierre `78530f3`: **366 passed** (baseline 308 + 58 nuevos), `makemigrations --check` y `manage.py check` limpios |
| 2026-12-10 | DGII e-CF | F4 (Bloque 1) | Creado `docs/feature/005-autenticacion-dgii.md` y actualizado `docs/estado.md` con el plan de F4 y baseline corregido (**366 passed**) |
| 2026-12-10 | DGII e-CF | F4 (Bloque 2) | Migración `empresas/0005` (`UniqueConstraint` parcial `activo=True` + `"simulado"`, defensiva y reversa simétrica), historial de tokens conservado en `cambiar_ambiente_instancia`, helper `dgii/utils/certificados.py`, `DgiiClient` con `pg_advisory_xact_lock` por `(empresa, ambiente)` sin bloquear `Empresa`, refresh único en `401` comparando el `id` del token usado, `expira`/`expedido` naive → UTC, `DGIILog` de semilla con request vacío y respuesta cifrada, y token redactado en `ValidarSemilla`. Tests: **11 failed → 11 passed**. Suite: **377 passed** (baseline 366 + 11 nuevos); `makemigrations --check` y `manage.py check` limpios |
| 2026-12-16 | Onboarding de secuencias | F1 (docs) | Creado `docs/feature/006-onboarding-secuencias.md` (4 fases) y checklist en `docs/estado.md`; pendiente de confirmación de decisiones y lista de archivos/tests |
| 2026-12-17 | Onboarding de secuencias | F1 (cierre) | Implementados mínimo autorizado (`max(ultimo_numero + 1, minimo_asignado)`), normalización de alta, preview/asignación unificados con 409/null en bloqueo/agotamiento, `save()` sin retrocesos ni cambios de empresa/tipo, protección API/Admin y detección de reutilización con `SecuencialInconsistenteError`. Sin migraciones ni cambios de datos históricos. Tests: 26 nuevos + 4 subtests; suite completa **427 passed** (baseline real previo 401, referencia documental previa 377 desactualizada); `makemigrations --check --dry-run` y `manage.py check` limpios |
