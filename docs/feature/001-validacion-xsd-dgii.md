# 001 — Validación local de e-CF contra XSD oficiales (F2)

## Objetivo

Disponer de los XSD oficiales de DGII vendorizados, corregidos y verificables, con un
validador local que bloquee el envío de un e-CF que no cumpla el esquema. Es la base de
F1 (builder) y F3 (firma): sin validación local, cualquier error de estructura se
descubre recién con el rechazo de DGII.

## Alcance

- Tipos vendorizados: **E31, E32 y E34** (`e-CF 31/32/34 v.1.0.xsd`).
- Descarga cruda en `apps/dgii/schemas/originales/` (auditoría del parche).
- Copia corregida en `apps/dgii/schemas/` (parche único y documentado para E31).
- Módulo `apps/dgii/utils/xsd_validator.py`.
- Gate post-firma en `apps/dgii/services.py::_ejecutar_envio`.
- Tests: esquemas compilan, parche mínimo, integridad por hash, XML válidos por tipo y
  XML inválidos representativos, gate que bloquea envío.

Fuera de alcance: builder (F1), firma (F3), autenticación (F4), recepción/consulta (F5),
QR/timbre y hardening de certificados (F6).

## Reglas de negocio

1. **No se envía a DGII un XML que no valide contra su XSD.** El gate corre sobre el XML
   ya firmado, porque el XSD exige un elemento final por `xs:any` (`minOccurs="1"`): el
   documento oficial siempre incluye la firma.
2. **El parche es exactamente uno**: en E31, `name=" IndicadorServicioTodoIncluidoType"`
   → `name="IndicadorServicioTodoIncluidoType"` (espacio inicial inválido en el nombre de
   un `xs:simpleType`). E32 y E34 se conservan byte a byte.
3. **Integridad verificable**: el SHA-256 de cada original queda documentado en el README
   y un test lo compara contra el archivo versionado.
4. Tipos fuera del alcance (`TIPOS_SOPORTADOS = {31, 32, 34}`) fallan con error explícito,
   no con una excepción genérica.
5. Un XML mal formado produce el mismo tipo de error (`XsdValidationError`), con mensaje
   legible, sin propagar `XMLSyntaxError`.

## Módulos afectados

- `apps/dgii/schemas/` (nuevo)
- `apps/dgii/utils/xsd_validator.py` (nuevo)
- `apps/dgii/services.py` (`_ejecutar_envio`)
- `tests/dgii/test_xsd_validator.py` (nuevo)
- `tests/fixtures/ecf/` (nuevo)
- `.gitattributes` (nuevo)

## Cambios en Base de Datos

Ninguno. (Los campos `indicador_bien_servicio` y `fecha_vencimiento_secuencia`
corresponden a F1.)

## Cambios en API

Ninguno. El gate es interno al pipeline de emisión.

## Compatibilidad

- No cambia firmas públicas ni serializers.
- Efecto inmediato esperado: `emitir_ecf` no podrá enviar hasta que F1 alinee el builder,
  porque el XML actual no valida. No hay tests que cubran ese camino de éxito hoy.
- Requiere `lxml` (ya en `requirements.txt`).
- Los XSD se leen como bytes y el repositorio los marca `-text` para no alterar BOM/CRLF.

## Evidencia de los XSD (descargados 2026-12-08)

| Archivo | SHA-256 original | Particularidad |
|:--|:--|:--|
| `ecf-31-v1.0.xsd` | `6f2909a93d84919518d2ae3c77fead4b35c3e8c95996b8af67b0040c2e2be298` | Typo con espacio; sin BOM |
| `ecf-32-v1.0.xsd` | `151676df03c61335b4ac1eca97f99395488d57ea92793b49353602871e651f3c` | Con BOM, CRLF |
| `ecf-34-v1.0.xsd` | `6c62ebabdea9a6f6d62ae85d9e1c2eb788f44f3f0b61945fe116700c4eaac2da` | Con BOM, CRLF |

Diferencias obligatorias por tipo (verificadas validando documentos mínimos):

- **E31**: `IdDoc` exige `FechaVencimientoSecuencia`; `Comprador` exige `RNCComprador` y
  `RazonSocialComprador`.
- **E32**: `IdDoc` **no** admite `FechaVencimientoSecuencia`; `Comprador` es obligatorio
  como elemento, pero sus hijos son opcionales.
- **E34**: exige `IndicadorNotaCredito` e `InformacionReferencia` con `NCFModificado`,
  `FechaNCFModificado` y `CodigoModificacion` obligatorios.

## Checklist

- [x] F2.1 Vendorizar originales E31/E32/E34.
- [x] F2.2 Vendorizar copias corregidas (parche E31) + README con URLs y hashes.
- [x] F2.3 `.gitattributes` con `-text` para los XSD.
- [x] F2.4 `xsd_validator.py` con carga cacheada y errores legibles.
- [x] F2.5 Gate post-firma en `_ejecutar_envio`.
- [x] F2.6 Fixtures válidos E31/E32/E34.
- [x] F2.7 Tests de esquema, parche, hashes, válidos, inválidos y gate.
- [x] F2.8 Suite completa en verde.

## Gaps

- **F5 (deuda registrada)**: `emitir_ecf` marca `estado_dgii = ENVIADO` antes de construir,
  firmar y validar. Si el gate falla, el comprobante queda como enviado sin haber salido.
  Además `TRANSICIONES_ESTADO_DGII["ENVIADO"]` no admite `ERROR_RED`, por lo que
  `_marcar_error_red` fallaría desde ese estado. F2 **no** toca estados; debe resolverse al
  reordenar el ciclo de envío en F5.
- **F1**: chequeo pre-firma (con placeholders de `FechaHoraFirma` y `Signature`) para
  detectar errores de builder antes de firmar. No va en el flujo de F2.
- **F3**: la validación XSD no verifica criptografía; `xs:any processContents="skip"` deja
  la firma fuera del esquema. La verificación criptográfica es de F3.
- `docs/checklist.md` no existe en el repositorio; el checklist de esta unidad vive aquí y
  el avance se registra en `docs/estado.md`.

## Estado

Completada. 22 tests nuevos; suite completa `209 passed`; `manage.py check` limpio.
