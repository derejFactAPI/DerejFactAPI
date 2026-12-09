## Descripción

Implementa la unidad **F3 — Firma XMLDSig en perfil DGII** (`feat/dgii-f3-firma-xml` → `development`).

Cambios principales:
- **Modelo, migración, serializer y admin (`apps/comprobantes/`):**
  - Nuevo campo `Comprobante.fecha_hora_firma` (`DateTimeField(null=True, blank=True)`) con migración `0012_comprobante_fecha_hora_firma`.
  - Expuesto como solo lectura en `ComprobanteReadSerializer`, `ComprobanteCreateSerializer` (`read_only_fields`) y `ComprobanteAdmin`.
- **Firmador y verificación (`apps/dgii/utils/xml_signer.py`):**
  - Perfil DGII exacto: **C14N inclusivo**, `Reference URI=""` (sin `Id`), `ENVELOPED`, `RSA-SHA256`, digest `SHA-256`, `ns="ds"`.
  - Inyección de `<FechaHoraFirma>` en hora RD (`America/Santo_Domingo`, `dd-MM-AAAA HH:mm:ss`, `microsecond=0`) antes de `<ds:Signature>`, con `<ds:Signature>` como último hijo del root.
  - Parser XML seguro (`resolve_entities=False`, `no_network=True`, `load_dtd=False`), con `remove_blank_text=True` únicamente en `sign_xml` para XML compacto y sin `remove_blank_text` en `verify_xml`.
  - Carga de `.p12` y PIN **solo en memoria** (`bytes`, `cryptography` PKCS#12 + PEM en memoria para `xmlsec`), sin temporales en disco ni secretos en logs/errores.
  - Validación obligatoria de clave **RSA >= 2048 bits** y vigencia X.509 con reloj inyectable (`now`).
  - `CodigoSeguridad` = primeros 6 caracteres del base64 estándar de `<ds:SignatureValue>` sin espacios ni saltos de línea.
  - Verificación independiente `verify_xml` con `lxml` C14N + `cryptography`.
- **Servicio de emisión (`apps/dgii/services.py`):**
  - Lectura del `.p12` en memoria (`cert.archivo.open("rb")`), persistencia de `fecha_hora_firma`, `codigo_seguridad_dgii` y `certificado_usado`.
  - Validación obligatoria (sin saltos silenciosos) de `<ds:X509Certificate>` (DER == `certificado_usado`) y `<ds:SignatureValue>` antes de guardar o cambiar estados.
  - Reutilización en reintentos de los bytes del XML firmado guardado tras verificar `SHA-256 == xml_hash`, sin volver a firmar.
- **Tests y dependencias dev:**
  - Certificados autofirmados RSA 2048 de vigencia larga generados en memoria (`tests/dgii/conftest.py`), sin depender de `test_cert.p12`.
  - Reactivado `test_build_firma_real_y_valida_xsd` para **E31, E32 y E34** + tests de perfil XMLDSig, mutación, higiene de secretos (`caplog`), ausencia de `X509Certificate`/`SignatureValue` y reintentos.
  - Nuevo `requirements-dev.txt` (`-r requirements.txt` + `signxml`), sin alterar `requirements.txt` de producción.
  - Documentación actualizada en `docs/feature/003-firma-perfil-dgii.md` y `docs/estado.md`.

---

### Notas para reviewers

1. **Riesgos a validar en sandbox (TesteCF):** aceptación del prefijo `ds:` (`ns="ds"`) en `<ds:Signature>` y ausencia de BOM UTF-8.
2. **Hardening pendiente (F6):** el firmador admite certificados autofirmados para pruebas; en F6 deben restringirse únicamente al modo simulado.
3. **Condición previa para producción (F5):** el consumo de cuota del PR #2 en `ComprobantesService.create_comprobante()` sigue descontando al crear en lugar de al enviar a DGII; queda registrado en `docs/estado.md` para resolver en **F5**.
4. **Verificación independiente:** `verify_xml` valida integridad contra el certificado embebido (con `lxml` C14N + `cryptography`; `lxml` y `xmlsec` comparten `libxml2`), mientras `_preparar_envio` verifica correspondencia DER contra `certificado_usado`.
5. **Merge:** usar **merge commit** hacia `development` (sin squash; no tocar `main`).

---

### Comandos para probar localmente (WSL)

```bash
venv_linux/bin/python manage.py makemigrations --check --dry-run
venv_linux/bin/python manage.py check
venv_linux/bin/python -m pytest -q
```
