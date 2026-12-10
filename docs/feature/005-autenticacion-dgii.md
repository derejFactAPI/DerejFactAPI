# 005 — Autenticación DGII: Semilla → Firma → Token (F4)

## Objetivo

Cerrar el ciclo de autenticación contra la DGII (`GET semilla → firma XMLDSig en memoria → POST validarsemilla → TokenDGII cifrado`) reutilizando el mapa de rutas y candado de instancia de `004`, corrigiendo la restricción de `TokenDGII` (`UniqueConstraint` parcial para conservar historial de tokens), serializando renovaciones concurrentes con lock consultivo de PostgreSQL (`pg_advisory_xact_lock`), manejando refresh único ante HTTP `401`, y protegiendo secretos en `DGIILog`.

## Alcance

### Bloque 1 — Documentación
- `docs/feature/005-autenticacion-dgii.md` (este documento) y `docs/estado.md` (baseline corregido a **366 passed** y checklist F4).

### Bloque 2 — Infraestructura independiente de `semilla-v1.0.xsd`
- **Modelo y migración `TokenDGII` (`apps/empresas/models.py`, `apps/empresas/migrations/0005_tokendgii_unique_activo_y_simulado.py`)**:
  - Elimina `unique_together = [("empresa", "ambiente", "activo")]` primero y agrega `UniqueConstraint(fields=["empresa", "ambiente"], condition=Q(activo=True), name="uq_token_dgii_activo_empresa_ambiente")`.
  - Agrega `"simulado"` a `TokenDGII.ambiente` (`AMBIENTES_DGII_CHOICES`).
  - Migración defensiva para duplicados activos existentes y reversa simétrica.
- **`cambiar_ambiente_instancia()` (`apps/dgii/utils/ambientes.py`)**:
  - Ya no elimina registros `TokenDGII(activo=False)` al cambiar entre `testecf` y `certecf`; solo desactiva los `activo=True` del ambiente anterior, conservando todo el historial.
- **Helper compartido de certificados (`apps/dgii/utils/certificados.py` y `apps/dgii/services.py`)**:
  - Extrae `_get_certificado_activo`, `_cargar_p12_bytes` y `_get_cert_pin` para uso compartido entre `dgii/services.py` y `dgii/utils/dgii_client.py` sin duplicación.
- **Concurrencia, margen, refresh `401` y redacción en `DgiiClient` (`apps/dgii/utils/dgii_client.py`)**:
  - Lock consultivo de PostgreSQL (`pg_advisory_xact_lock`) por `(empresa_id, ambiente)` alrededor de doble verificación, autenticación y persistencia de `TokenDGII`, **sin** bloquear la fila de `Empresa`.
  - Margen configurable (`DGII_TOKEN_MARGEN_SEGUNDOS`, default `60`s) evaluado contra `token.expira_at` devuelto por DGII (sin asumir duración fija).
  - Refresh único ante HTTP `401`: compara el `id` del token usado contra el token activo actual en BD; solo invalida el token si coincide (`activo.pk == token_usado_id`). Si ya fue reemplazado por otro worker, conserva el token nuevo y no lo desactiva. Máximo 1 reintento por solicitud (sin bucles).
  - Higiene de `DGIILog`:
    - `OBTENER_SEMILLA`: `request_xml_cifrado=""`, `response_xml_cifrado=cifrar(semilla_xml)`.
    - `AUTENTICACION` (`ValidarSemilla`): respuesta guardada con el valor del `token` redactado (`[REDACTED]`), nunca en claro en `DGIILog`, `respuesta_raw`, `mensaje`, logs ni excepciones.
  - Parseo de `ValidarSemilla`: envío `multipart/form-data` en campo `xml` con `Accept: application/json` (y fallback XML para los mismos campos `token`, `expedido`, `expira`). Si `expira`/`expedido` llegan sin zona horaria, se interpretan como **UTC**.

### Bloque 3 — Semilla oficial (`semilla-v1.0.xsd`), firma y simulador
- **Vendorización verificada:** `apps/dgii/schemas/originales/semilla-v1.0.xsd` (487 bytes, XML 1.0 UTF-8 sin BOM, CRLF) y copia activa idéntica `apps/dgii/schemas/semilla-v1.0.xsd`; SHA-256 `bebef2033c930a30c8cef45b513db00403423125a7f3f48e100a73e3e355f67e` registrado en `apps/dgii/schemas/README.md` y cubierto por test de integridad.
- **Estructura REAL del XSD (citada textualmente):**
  ```xml
  <xs:element name="SemillaModel">
    <xs:complexType>
      <xs:sequence>
        <xs:element name="valor" type="xs:string" maxOccurs="1" minOccurs="1" />
        <xs:element name="fecha" type="xs:dateTime" maxOccurs="1" minOccurs="1" />
        <xs:any minOccurs="1" maxOccurs="1" processContents="skip" />
      </xs:sequence>
    </xs:complexType>
  </xs:element>
  ```
  No hay `targetNamespace`; `SemillaModel`, `valor` y `fecha` van sin namespace. El tercer hijo obligatorio (`xs:any`, `processContents="skip"`) es la firma XMLDSig. **No existe `<FechaHoraFirma>` en la semilla.**
- Función `validar_semilla()` en `apps/dgii/utils/xsd_validator.py`: compila el XSD con parser seguro y valida el XML ya firmado (sin firmar no cumple el `xs:any` obligatorio).
- Firma de semilla en `apps/dgii/utils/xml_signer.py` vía `firmar_semilla()`: reutiliza el núcleo del firmador común, preserva los espacios/bytes de la semilla recibida, agrega `<ds:Signature>` como tercer hijo, sin `<FechaHoraFirma>` y sin reconstruir `valor`/`fecha`; valida el resultado contra `semilla-v1.0.xsd`.
- Simulador HTTP local en `tests/dgii/simulador.py` (`ThreadingHTTPServer` en `127.0.0.1:0`): implementa `semilla`, `validarsemilla` (multipart `xml`, responde JSON o XML) y recepción mínima con Bearer/401 para pruebas HTTP reales contra `DGII_SIMULADO_URL`.

### Fuera de alcance
- Recepción completa de e-CF y consulta de `trackId` en el simulador (F5).
- Consumo de cuota PR #2 al enviar y `aplicar_resultado_dgii` (F5).
- Hardening de certificados autofirmados fuera de `simulado` y QR/timbre (F6).
- RFCE / `recepcionfc` (F7).
- Modificar apps prohibidas (`api_keys`, `audit`, `clientes`, `pagos`, `subscriptions`, `users`, `webhooks`).

## Reglas de negocio

1. **Concurrencia con lock consultivo PostgreSQL (`pg_advisory_xact_lock`):**
   - Clave determinística de 64 bits derivada de `(empresa_id, ambiente)`.
   - No se toma `select_for_update()` sobre `Empresa`.
   - Dentro de `transaction.atomic()`, el lock envuelve la doble verificación de `TokenDGII(activo=True)` vigente, la autenticación contra DGII (si sigue faltando o vencido) y la desactivación + creación del nuevo `TokenDGII`.
2. **Validación de vigencia sin duración fija asumida:**
   - Un token solo es reutilizable si `token.expira_at > ahora + timedelta(seconds=margen)` (default 60s).
   - Fechas `expira`/`expedido` sin `tzinfo` se interpretan como **UTC**.
3. **Refresh en `401` sin bucles ni desactivación errónea:**
   - Cada llamada autenticada captura el `(token_id, token_plano)` usado.
   - Si DGII responde `401`, reintenta **como máximo una vez**.
   - Al refrescar por `401`, bajo `pg_advisory_xact_lock`, se compara `token_usado_id` contra el `id` del `TokenDGII(activo=True)` vigente en BD:
     - Si difieren (`activo.pk != token_usado_id`), otro worker ya renovó el token; **no** se desactiva el token nuevo y se reutiliza si está vigente.
     - Si coinciden (`activo.pk == token_usado_id`), se invalida únicamente ese token y se autentica uno nuevo.
4. **Firma de semilla sin mutar estructura:**
   - La semilla devuelta por `GET /autenticacion/api/autenticacion/semilla` se firma a partir de los bytes exactos recibidos (`URI=""`, `C14N` inclusivo, `RSA-SHA256`, `SHA-256`, `ENVELOPED`, `ns="ds"`, `<ds:X509Certificate>`), **sin** insertar `<FechaHoraFirma>`, sin reconstruir nodos y sin re-serializar después de firmar.
   - **Estructura confirmada por el XSD oficial** `Semilla v.1.0.xsd` (vendoreado): `SemillaModel` → `valor` (`xs:string`), `fecha` (`xs:dateTime`) y `xs:any` obligatorio (la firma). No hay `FechaHoraFirma`. Sin firma, la semilla no valida.
   - **Perfil de firma confirmado por la documentación oficial:** `docs/referencia/dgii/Firmado de e-CF.pdf` (§“Ejemplo de la estructura de una firma”) especifica `CanonicalizationMethod` C14N inclusivo, `SignatureMethod` `rsa-sha256`, `Reference URI=""`, transform `enveloped-signature`, `DigestMethod` SHA-256 y `<X509Certificate>`.
   - **Flujo HTTP confirmado por `docs/referencia/dgii/Descripcion Tecnica Servicios DGII.pdf`:** `GET .../api/autenticacion/semilla` devuelve un XML `SemillaModel`; `POST .../api/autenticacion/validarsemilla` usa `Content-Type: multipart/form-data`, campo `xml`, `Accept: application/json`, y responde `{"token", "expira", "expedido"}` con fechas `yyyy-MM-ddTHH:mm:ssZ`. El token se usa como `Authorization: Bearer {token}` y tiene vigencia aproximada de 1 hora.
   - **Riesgo de sandbox restante:** el `filename` exacto del multipart no está fijado por la guía (el ejemplo usa `@response_<timestamp>.xml`); se usa `semilla.xml` con `type=text/xml`. Confirmar en `testecf` si el servidor exige un nombre concreto. También confirmar cualquier diferencia de zona horaria o formato de token en respuestas reales.
5. **Seguridad y redacción en `DGIILog`:**
   - `TokenDGII.token_cifrado` siempre cifrado con Fernet (`empresas.crypto`).
   - El `.p12` y el PIN solo viven en memoria durante la firma.
   - `DGIILog` de `OBTENER_SEMILLA` registra `request_xml_cifrado=""` y `response_xml_cifrado` cifrado con Fernet.
   - `DGIILog` de `AUTENTICACION` redacta cualquier valor del campo `token` antes de persistir `respuesta_raw` y `response_xml_cifrado`; nunca expone token, PIN ni material privado en logs o excepciones.
6. **Historial preservado en cambio de ambiente:**
   - `cambiar_ambiente_instancia()` conserva todos los `TokenDGII(activo=False)` previos e invalida solo los `activo=True` del ambiente anterior.
7. **Simulador local (`tests/dgii/simulador.py`):**
   - Se ubica en `tests/dgii/simulador.py` para mantener la infraestructura de test separada del código productivo en `apps/`.
   - **Limitación conocida:** el simulador verifica la firma de la semilla usando `verify_xml()` (`lxml` + `cryptography`), es decir, la misma base técnica que el firmador; por tanto, prueba **consistencia interna**, **no** aceptación real por los servidores de la DGII.

## Módulos afectados

- **Bloque 1:** `docs/feature/005-autenticacion-dgii.md`, `docs/estado.md`
- **Bloque 2:**
  - `apps/empresas/models.py`
  - `apps/empresas/migrations/0005_tokendgii_unique_activo_y_simulado.py` *(nuevo)*
  - `apps/dgii/utils/certificados.py` *(nuevo)*
  - `apps/dgii/services.py`
  - `apps/dgii/utils/ambientes.py`
  - `apps/dgii/utils/dgii_client.py`
  - `tests/dgii/test_autenticacion.py` *(nuevo)*
- **Bloque 3:**
  - `apps/dgii/schemas/originales/semilla-v1.0.xsd` *(nuevo)*
  - `apps/dgii/schemas/semilla-v1.0.xsd` *(nuevo)*
  - `apps/dgii/schemas/README.md`
  - `apps/dgii/utils/xsd_validator.py`
  - `apps/dgii/utils/xml_signer.py`
  - `apps/dgii/utils/dgii_client.py`
  - `tests/dgii/test_xsd_validator.py` (test de integridad)
  - `tests/dgii/test_semilla_validator.py` *(nuevo)*
  - `tests/dgii/test_semilla_signing.py` *(nuevo)*
  - `tests/dgii/simulador.py` *(nuevo)*
  - `tests/dgii/test_autenticacion_simulador.py` *(nuevo)*

## Cambios en Base de Datos

- **`apps/empresas/migrations/0005_tokendgii_unique_activo_y_simulado.py`:**
  1. `AlterUniqueTogether(name="tokendgii", unique_together=set())` (primero elimina la restricción antigua).
  2. `AlterField` en `TokenDGII.ambiente` para añadir `"simulado"`.
  3. `RunPython` defensivo: desactiva duplicados `activo=True` por `(empresa, ambiente)` conservando el más reciente; en reversa consolida `activo=False` para permitir restaurar `unique_together` de forma simétrica.
  4. `AddConstraint`: `UniqueConstraint(fields=["empresa", "ambiente"], condition=Q(activo=True), name="uq_token_dgii_activo_empresa_ambiente")`.

## Cambios en API

Ninguno externo. El flujo de autenticación DGII es interno a `DgiiClient`.

## Compatibilidad

- Totalmente retrocompatible con `TokenDGII` existentes: los tokens históricos `activo=False` se conservan y el único token activo por `(empresa, ambiente)` pasa a estar garantizado por índice parcial en PostgreSQL.
- `apps/dgii/services.py` conserva re-exportados `_get_certificado_activo`, `_cargar_p12_bytes` y `_get_cert_pin` para compatibilidad con callers o mocks existentes.

## Riesgos y seguimiento (Sandbox `testecf`)

- **Perfil de firma de la semilla:** la estructura ya está confirmada contra `Semilla v.1.0.xsd` oficial (sin `<FechaHoraFirma>`, firma como `xs:any`). Falta verificar en sandbox `testecf` que la semilla firmada con prefijo `ds:`, `URI=""`, `C14N` inclusivo y `RSA-SHA256` es aceptada por `ValidarSemilla`.
- **Formato de fechas `expira`/`expedido`:** confirmar en sandbox si DGII las entrega en UTC (`Z`), con offset (`-04:00`) o sin zona horaria (interpretadas como UTC por defecto).
- **Multipart y `Content-Type` en `ValidarSemilla`:** la guía confirma `multipart/form-data` con campo `xml` y `Accept: application/json`; falta verificar en sandbox el `filename` esperado (`semilla.xml`) y el `Content-Type` real de la respuesta.

## Checklist

- [x] F4.0 (Bloque 1) Documentación en `docs/feature/005-autenticacion-dgii.md` y corrección de baseline (`366 passed`) en `docs/estado.md`.
- [x] F4.1 (Bloque 2) Migración `empresas/0005` (`UniqueConstraint` parcial `activo=True` + `"simulado"`, reversa simétrica) y conservación de historial en `cambiar_ambiente_instancia()`.
- [x] F4.2 (Bloque 2) Helper compartido `apps/dgii/utils/certificados.py` sin romper `services.py`.
- [x] F4.3 (Bloque 2) `DgiiClient`: concurrencia con `pg_advisory_xact_lock`, margen contra `expira_at`, refresh único en `401` comparando `id` del token, parseo multipart/JSON+XML y redacción de token en `DGIILog` + corrección `OBTENER_SEMILLA`.
- [x] F4.4 (Bloque 2) Tests: **11 failed en rojo → 11 passed en verde** (migración, concurrencia multi-hilo, `401` con token reemplazado y redacción de logs).
- [x] F4.5 (Bloque 3) Vendorización verificada de `semilla-v1.0.xsd` (hash + test de integridad), `validar_semilla()`, `firmar_semilla()` sin `<FechaHoraFirma>`, `DgiiClient._firmar_semilla()` real, simulador `tests/dgii/simulador.py` y tests HTTP reales (**24 passed en verde**: 10 XSD semilla + 1 integridad + 7 firma + 6 simulador; rojo inicial por `ImportError`/`ModuleNotFoundError` en los tres módulos nuevos).

## Gaps

- **Resuelto — archivo oficial `Semilla v.1.0.xsd`:** vendorizado como `apps/dgii/schemas/originales/semilla-v1.0.xsd` + copia activa idéntica, con SHA-256 y test de integridad (descarga manual por WAF 403 a `curl`).
- **Sandbox `testecf`:** falta validar el perfil real de firma de semilla, `expira`/`expedido` TZ y `filename`/`Content-Type` del multipart.
- **Consistencia de simulador:** `verify_xml()` comprueba consistencia interna con la misma librería de firma; no sustituye la prueba en sandbox `testecf`.
- **Tests ajenos con `patch()`:** no existían parches a `_get_certificado_activo`, `_cargar_p12_bytes` ni `_get_cert_pin` en la suite; no fue necesario editar tests de otros bloques.

## Estado

Bloques 1, 2 y 3 completados en la rama `feat/dgii-f4-autenticacion`, creada sobre `development` en `bd5e681`. Suite completa: **401 passed** (baseline **377** + **24 nuevos**: 10 XSD semilla + 1 integridad + 7 firma + 6 simulador). `makemigrations --check --dry-run` (`No changes detected`) y `manage.py check` (`0 issues`) limpios. F4 cerrada; queda la verificación en sandbox `testecf` como riesgo externo documentado.
