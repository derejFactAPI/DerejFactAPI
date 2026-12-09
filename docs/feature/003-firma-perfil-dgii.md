# 003 — Firma XML en perfil DGII (F3)

## Objetivo

Implementar la firma XMLDSig en el perfil exacto exigido por DGII (`C14N` inclusivo,
`URI=""`, `ENVELOPED`, `RSA-SHA256`, `ns="ds"`, XML compacto), inyectando `FechaHoraFirma`
en hora de República Dominicana (`America/Santo_Domingo`), validando el certificado y la
clave en memoria, persistiendo `fecha_hora_firma`, `codigo_seguridad_dgii` y
`certificado_usado` en `Comprobante`, y reutilizando el XML firmado guardado en reintentos
sin volver a firmar.

## Alcance

- Nuevo campo `Comprobante.fecha_hora_firma` (`DateTimeField(null=True, blank=True)`) y
  migración `apps/comprobantes/migrations/0012_comprobante_fecha_hora_firma.py`.
- Helper de formato de fecha/hora de firma en hora RD (`America/Santo_Domingo`,
  `dd-MM-AAAA HH:mm:ss`) a partir de un `datetime` con `microsecond=0`.
- Exposición de `fecha_hora_firma` como solo lectura en `ComprobanteReadSerializer`,
  `ComprobanteCreateSerializer` y `ComprobanteAdmin`.
- Reescritura de `apps/dgii/utils/xml_signer.py` al perfil DGII con carga `.p12` en
  memoria (`cryptography.hazmat.primitives.serialization.pkcs12`), validación de algoritmo
  RSA (`>= 2048` bits) y vigencia X.509 con reloj inyectable, y verificación independiente
  (`lxml` C14N + `cryptography`).
- Extracción de `CodigoSeguridad` = primeros 6 caracteres del base64 estándar de
  `SignatureValue` (sin espacios ni saltos de línea).
- Actualización de `apps/dgii/services.py::_preparar_envio` para:
  - Leer `.p12` en memoria (`cert.archivo.open("rb")`), sin rutas en disco ni secretos en
    logs o excepciones.
  - Generar `fecha_hora_firma` una sola vez por firma (`microsecond=0`) y guardarla junto
    con `codigo_seguridad_dgii`, `certificado_usado`, `xml_path`, `xml_hash` y
    `xml_version`.
  - Reutilizar el XML firmado guardado en reintentos verificando `xml_hash` (sin volver a
    firmar ni regenerar `fecha_hora_firma` / `codigo_seguridad_dgii`).
- Actualización de fixtures y tests de firma (certificados autofirmados en memoria, sin
  depender de `tests/fixtures/test_cert.p12`), corrección del helper `extraer_codigo_seguridad`,
  tests de perfil XMLDSig, mutaciones, reintentos y reactivación del test end-to-end
  `build → firma real → validar_ecf` para **E31, E32 y E34**.

Fuera de alcance: ambientes/candado, autenticación (F4), recepción/consulta y consumo de
cuota PR #2 (F5), QR/timbre y hardening de autofirmados fuera de modo simulado (F6), RFCE (F7).

## Reglas de negocio

1. **Perfil XMLDSig DGII:**
   - Canonicalización: **C14N inclusivo** (`xmlsec.Transform.C14N`), no exclusivo.
   - Algoritmo de firma: **RSA-SHA256** (`xmlsec.Transform.RSA_SHA256`).
   - Digest: **SHA-256** (`xmlsec.Transform.SHA256`).
   - Transformación: **Enveloped** (`xmlsec.Transform.ENVELOPED`).
   - Referencia: `URI=""` (documento completo, sin atributo `Id="ECF"` en el root).
   - Prefijo de firma: `ns="ds"` (`http://www.w3.org/2000/09/xmldsig#`).
   - Parser XML seguro: `resolve_entities=False`, `no_network=True`, `load_dtd=False`,
     `remove_blank_text=True` **únicamente en el firmador** (`sign_xml`) para generar XML
     compacto sin nodos de texto en blanco. El verificador (`verify_xml`) usa parser seguro
     **sin** `remove_blank_text`, para detectar cualquier mutación de espacios/indentación
     que la DGII rechazaría.
   - No se permite re-firmar un documento que ya contenga `<FechaHoraFirma>` o `<Signature>`:
     `sign_xml` falla con error explícito sin duplicar nodos.
2. **Orden e integridad del documento firmado:**
   - `<FechaHoraFirma>` se inserta antes de `<Signature>`; `<Signature>` es siempre el
     último hijo del nodo raíz `<ECF>`.
   - El XML firmado se serializa **una sola vez** al final (`etree.tostring(root, xml_declaration=True, encoding="UTF-8")`)
     y se trata siempre como `bytes`, sin re-serializarlo ni re-formatearlo.
3. **`fecha_hora_firma` consistente entre XML y BD:**
   - El `datetime` se genera una única vez por firma con `microsecond=0` (en hora RD o
     convertido a `America/Santo_Domingo` al formatear como `dd-MM-AAAA HH:mm:ss`).
   - `fecha_hora_firma` y `now` son argumentos **keyword-only** con default `None` (reloj
     real); nunca provienen de la API ni de datos del usuario.
   - El XML (`<FechaHoraFirma>`) y la base de datos (`Comprobante.fecha_hora_firma`)
     almacenan exactamente el mismo instante.
4. **Certificado y PIN solo en memoria, sin fugas:**
   - `sign_xml` recibe **únicamente `bytes`** del `.p12` (no rutas en disco). En servicio,
     el archivo `.p12` se lee en memoria con `cert.archivo.open("rb")` y se decodifica con
     `pkcs12.load_key_and_certificates`.
   - Clave privada y certificado se pasan a `xmlsec` en memoria (`PEM` / `CERT_PEM`);
     nunca se escriben archivos temporales `.p12`/`.pem` en disco ni se registran PINs,
     claves o material PEM en logs, `DGIILog`, `ultimo_error` o mensajes de error.
5. **Validación criptográfica del certificado al firmar:**
   - Debe contener clave privada y certificado X.509.
   - La clave debe ser **RSA** (`RSAPrivateKey`) con tamaño **>= 2048 bits**. Claves no
     RSA (ej. EC/DSA) o menores de 2048 bits se rechazan explícitamente.
   - Vigencia del certificado (`not_valid_before_utc <= ahora <= not_valid_after_utc`)
     evaluada contra un reloj inyectable (`now`) para pruebas determinísticas.
   - En `_preparar_envio`, se persiste `certificado_usado = cert` y es **obligatorio**
     (sin saltos silenciosos) que el XML firmado contenga `<ds:X509Certificate>` (DER
     idéntico al `CertificadoDigital` elegido) y `<ds:SignatureValue>` válido para extraer
     `CodigoSeguridad`; si falta cualquiera, falla antes de guardar o cambiar estados.
6. **Código de seguridad (`CodigoSeguridad`):**
   - Son los **primeros 6 caracteres del base64 estándar** del texto de `<ds:SignatureValue>`
     (eliminando espacios y saltos de línea). Se guarda en `Comprobante.codigo_seguridad_dgii`.
   - Se corrige el helper `extraer_codigo_seguridad` en `tests/dgii/test_xml_signing.py`,
     que erróneamente recodificaba a `base64url`.
7. **Reintentos sin re-firmar:**
   - Si el comprobante ya tiene `xml_path` y `xml_hash` y el archivo existe en disco,
     `_preparar_envio` lee los bytes guardados, verifica que su `SHA-256` coincida con
     `xml_hash` y los reutiliza **sin volver a firmar** (conservando `fecha_hora_firma`,
     `codigo_seguridad_dgii`, `certificado_usado` y `xml_hash`), incluso si el
     `CertificadoDigital` venció después de la firma original.
   - Si los bytes en disco faltan o su `SHA-256` no coincide con `xml_hash`, falla de forma
     explícita antes de enviar (integridad comprometida).
   - Si falla la firma en la emisión inicial, no se crea archivo en disco, no queda
     `xml_path` apuntando a un archivo inexistente y no cambian `estado` ni `estado_dgii`.
8. **Verificación independiente:**
   - Se implementa `verify_xml` usando `lxml` C14N inclusivo (parser seguro **sin**
     `remove_blank_text`) + `cryptography` (PKCS1v15 + SHA256) sobre el certificado
     embebido en `<ds:X509Certificate>` y verificación del digest SHA-256 del documento sin
     `<Signature>`.
   - **Alcance de `verify_xml`**: verifica **integridad criptográfica** de la firma con el
     certificado embebido en el propio XML, **no identidad** (la pertenencia del certificado
     al emisor/`CertificadoDigital` activo la verifica `_preparar_envio` al comparar el
     X.509 embebido contra `certificado_usado`; la confianza contra CA autorizada queda
     para F6).
   - Nota técnica: tanto `xmlsec` como `lxml` C14N utilizan `libxml2` internamente para
     canonicalización; `cryptography` verifica las operaciones OpenSSL (RSA-SHA256 /
     SHA-256). `signxml` se registra en `requirements-dev.txt` como dependencia opcional
     de desarrollo (no en `requirements.txt` de producción).

## Módulos afectados

- `apps/comprobantes/models.py`
- `apps/comprobantes/migrations/0012_comprobante_fecha_hora_firma.py` (nuevo)
- `apps/comprobantes/serializers.py`
- `apps/comprobantes/admin.py`
- `apps/dgii/utils/xml_signer.py`
- `apps/dgii/services.py`
- `tests/dgii/conftest.py`
- `tests/dgii/test_xml_signing.py`
- `tests/dgii/test_emision_servicio.py`
- `tests/dgii/test_xsd_validator.py` (ajuste de firma de mock en 2 lambdas y fixture firmado)
- `requirements-dev.txt` (nuevo, añade `signxml` solo para desarrollo)

## Cambios en Base de Datos

- `comprobantes.fecha_hora_firma` — `DateTimeField(null=True, blank=True)` con
  migración `apps/comprobantes/migrations/0012_comprobante_fecha_hora_firma.py`
  (verificado tras el merge de PR #2 y PR #3 que `0011_comprobantedetalle_indicador_bien_servicio.py`
  es la última migración en `apps/comprobantes/migrations/`, sin conflicto de numeración).
- No altera triggers de inmutabilidad existentes (`0009`), ya que la firma ocurre antes de
  marcar `EMITIDO`, y en reintentos sobre XML ya guardado no se re-firma ni se muta.

## Cambios en API

- `ComprobanteReadSerializer`: expone `fecha_hora_firma` (solo lectura).
- `ComprobanteCreateSerializer`: incluye `fecha_hora_firma` en `read_only_fields` para que
  no pueda ser inyectado por el cliente POS.
- `ComprobanteAdmin`: expone `fecha_hora_firma` en `readonly_fields` y fieldset `DGII`.

## Compatibilidad

- Retrocompatible con comprobantes ya existentes (`fecha_hora_firma` nullable).
- Elimina la dependencia de `tests/fixtures/test_cert.p12` en la suite de tests (los
  certificados de prueba pasan a generarse autofirmados en memoria con RSA 2048 y vigencia
  larga).
- Los mocks existentes en `tests/dgii/test_xsd_validator.py` deben aceptar los argumentos
  actualizados de `sign_xml`.

## Riesgos y seguimiento

- **Sandbox DGII (riesgo a verificar en TesteCF):**
  - Uso de prefijo `ds:` (`ns="ds"`) en `<ds:Signature>`.
  - Ausencia de BOM UTF-8 en la salida de `etree.tostring(..., xml_declaration=True, encoding="UTF-8")`.
- **Verificación independiente:** `lxml` C14N y `xmlsec` comparten `libxml2`; `signxml`
  no está instalado en `venv_linux` (se anota como dependencia de desarrollo opcional).
- **Hardening pendiente (F6):** el firmador actual acepta certificados autofirmados
  (necesario para pruebas/simulación); en **F6** debe restringirse el uso de autofirmados
  únicamente al modo simulado.

## Checklist

- [x] F3.1 Campo `Comprobante.fecha_hora_firma` + migración `0012` + read-only en serializer y admin.
- [x] F3.2 Helper de formato RD (`America/Santo_Domingo`, `dd-MM-AAAA HH:mm:ss`) con `microsecond=0`.
- [x] F3.3 Firmador en perfil DGII (`C14N` inclusivo, `URI=""`, `ENVELOPED`, `RSA-SHA256`, `ns="ds"`, XML compacto, parser seguro, sin re-serializar).
- [x] F3.4 Carga `.p12` y PIN solo en memoria, validación RSA >= 2048 y vigencia X.509 con reloj inyectable, errores sin secretos.
- [x] F3.5 Verificación independiente (`lxml` C14N + `cryptography`) y extracción de `CodigoSeguridad` en base64 estándar.
- [x] F3.6 Integración en `dgii/services.py::_preparar_envio`: persistir `fecha_hora_firma`, `codigo_seguridad_dgii`, `certificado_usado`, correspondencia X.509 embebido y reutilización del XML firmado en reintentos verificando `xml_hash`.
- [x] F3.7 Certificados de test autofirmados en memoria en `tests/dgii/conftest.py`, tests de perfil XMLDSig, mutación, higiene de secretos, reintentos y reactivación de `test_build_firma_real_y_valida_xsd` para E31, E32 y E34.
- [x] F3.8 Suite completa en verde y `makemigrations --check` limpio.

## Gaps

- **F6**: Restringir certificados autofirmados exclusivamente al modo simulado.
- **Sandbox (TesteCF)**: Validar aceptación real de `<ds:Signature>` con prefijo `ds:` y sin BOM UTF-8.
- **Dev tooling**: `signxml` no está instalado en `venv_linux`; si se requiere segunda librería independiente pura Python para XMLDSig, agregarlo a dependencias de desarrollo.

## Estado

Completada en rama `feat/dgii-f3-firma-xml`. Suite completa en WSL (`venv_linux`):
`308 passed` (0 skipped; vs. baseline `292 passed, 1 skipped`). `makemigrations --check`
y `manage.py check` limpios. Pendiente PR hacia `development` (sin avanzar a ambientes/F4
sin confirmación).
