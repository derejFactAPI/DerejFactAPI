# 002 — Builder e-CF alineado al XSD oficial (F1)

## Objetivo

Que el XML generado por el sistema cumpla el XSD oficial de DGII para cada tipo del
alcance (E31, E32 y E34), de modo que F2 (validador) pueda usarse como gate y F3 (firma)
produzca un documento enviable.

## Alcance

- Reescritura de `apps/dgii/utils/xml_builder.py` con estructura y orden exactos por tipo.
- Totales por tasa de ITBIS con un helper compartido con el serializer.
- `validar_ecf_estructura()` para el chequeo pre-firma (placeholders de `FechaHoraFirma`
  y `Signature`).
- Gate pre-firma en `_ejecutar_envio`.
- Campos nuevos: `ComprobanteDetalle.indicador_bien_servicio` y
  `Secuencial.fecha_vencimiento_secuencia`.
- Orden de entrega: un commit por tipo — **E31**, luego E32, luego E34. Lo compartido
  (migraciones, validador estructural, gate pre-firma, helper de totales) entra con E31.

Fuera de alcance: firma (F3), autenticación (F4), recepción/consulta (F5), QR/timbre (F6).

## Reglas de negocio

1. **El root va sin namespace y sin atributos**: el XSD no declara `targetNamespace` y el
   elemento `ECF` no admite atributos.
2. **Orden exacto del XSD**. No se emiten nodos opcionales sin dato.
3. **Fechas `dd-MM-AAAA` y `dd-MM-AAAA HH:mm:ss` (hora RD, GMT-4)**. El proyecto corre en
   `TIME_ZONE='UTC'`, así que la conversión usa `ZoneInfo("America/Santo_Domingo")` explícito.
4. **Montos con 1–2 decimales**, `quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)`.
   El serializer ya usa `ROUND_HALF_UP` en sus tres cuantizaciones: el helper debe coincidir
   exactamente, y un test de caracterización lo fija.
5. **`FechaHoraFirma` no la escribe el builder**: la inyecta el firmador en F3. El chequeo
   pre-firma usa un placeholder válido solo para validar estructura.
6. **`TipoIngresos` = `"01"`** (Ingresos por operaciones, enum del XSD), constante
   documentada en el builder. No hay campo en base de datos.
7. **`TipoPago`** se deriva de `condicion_pago`: `CONTADO → 1`, `CREDITO → 2`.
8. **E31**: exige `FechaVencimientoSecuencia` (de `Secuencial`), `RNCComprador` y
   `RazonSocialComprador`. Si falta cualquiera, error claro; nunca XML inválido.
9. **E32**: no emite `FechaVencimientoSecuencia`; `Comprador` se emite aunque esté vacío
   (`<Comprador/>` es válido por XSD). **Riesgo registrado**: puede no gustar a DGII;
   verificar en sandbox.
10. **E34**: exige `comprobante_referencia` de la **misma empresa** y
    `codigo_modificacion ∈ {1..5}` (validado en el serializer). `NCFModificado` y
    `FechaNCFModificado` salen de la referencia. `IndicadorNotaCredito` se deriva de
    `fecha_emision` de la nota vs `fecha_emision` de la referencia, ambas en fecha RD
    (`America/Santo_Domingo`): `≤ 30 días → 0`, `≥ 31 días → 1`. `TipoIngresos="01"` se
    mantiene aunque en E34 sea opcional. `Comprador` se omite si no hay datos (no se emite
    `<Comprador/>` vacío).
    - `CodigoModificacion` reutiliza `Comprobante.codigo_modificacion` (sin migración).
    - **Deuda cosmética**: las etiquetas de los choices del modelo (`4` “Contingencia”,
      `5` “Referencia E32”) no coinciden literalmente con el XSD (`4` “Reemplazo NCF
      emitido en contingencia”, `5` “Referencia Factura Consumo Electrónica”). Los valores
      sí coinciden; cambiarlas genera migración y queda pendiente.
    - **Limitación conocida**: el XSD admite `NCFModificado` de 11–19 caracteres (permite
      referenciar NCF físicos), pero nuestra FK obligatoria solo permite referenciar
      comprobantes del sistema.
11. **E32 y umbral RFCE**: el builder siempre construye el e-CF completo, pero el servicio
    de envío **bloquea** cualquier E32 con `monto_total < RD$250,000.00`
    (`UMBRAL_E32_RFCE`), porque esos comprobantes van como RFCE (F7). El bloqueo ocurre
    antes de firmar, antes de tocar estados y sin instanciar `DgiiClient`.
    Excepción: `EnvioE32NoPermitidoError`.
12. **Estados de envío (commit final F1)**: `emitir_ecf()` prepara el XML (build + gate
    pre-firma + firma + gate XSD + guardado) **bajo `select_for_update` y antes** de marcar
    `estado_dgii = ENVIADO`. Si la preparación falla, el comprobante conserva su estado y
    deja `ComprobanteEvento` + `ultimo_error`. La transición a `ENVIADO` ocurre justo antes
    del HTTP; una segunda llamada sobre `ENVIADO` o `INCIERTO` retorna sin preparar ni
    enviar. Un timeout marca `INCIERTO` (nunca `CONTINGENCIA`); `INCIERTO` solo se resuelve
    por consulta (F5). El endpoint de reintento ya no adelanta `ENVIADO`.

## Módulos afectados

- `apps/dgii/utils/xml_builder.py`
- `apps/dgii/utils/xsd_validator.py` (`validar_ecf_estructura`)
- `apps/dgii/services.py` (gate pre-firma y flujo de estados)
- `apps/dgii/models.py` (fix de `DGIILog.save()` en creación)
- `apps/comprobantes/models.py` (transiciones `ENVIADO → ERROR_RED/INCIERTO`)
- `apps/comprobantes/views.py` (reintento sin adelantar `ENVIADO`)
- `apps/comprobantes/totals.py` (nuevo, helper compartido)
- `apps/comprobantes/serializers.py` (usa el helper; expone `indicador_bien_servicio`)
- `apps/comprobantes/models.py`, `apps/sequences/models.py` + migraciones
- `tests/dgii/test_xml_builder.py`, `tests/comprobantes/test_totales.py`
- `tests/dgii/test_emision_servicio.py` (estados, doble envío, timeout)
- `tests/dgii/test_xml_signing.py` (mock/namespaces al XML nuevo)

## Cambios en Base de Datos

- `comprobante_detalles.indicador_bien_servicio` — `SmallInteger` NOT NULL, valores
  `1 = Bien`, `2 = Servicio` (enum del XSD). La migración rellena las filas existentes con
  `1`; el campo **no** queda con default en el modelo.
- `secuenciales.fecha_vencimiento_secuencia` — `DateField` nullable. Obligatoria solo en
  los tipos cuyo XSD la exige (E31); el builder falla con error claro si falta.

## Cambios en API

- **Cambio incompatible**: `indicador_bien_servicio` pasa a ser **requerido** en
  `POST /api/v1/comprobantes/` (campo del detalle). Los clientes POS deben enviarlo.
  Se documenta aquí y en `docs/estado.md`.
- Sin otros cambios de contrato.

## Compatibilidad

- `FechaHoraFirma` y la firma quedan pendientes de F3. Entre F1 y F3 el pipeline **no
  puede firmar**: el firmador actual referencia `URI="#ECF"` y el XML ya no lleva
  `Id="ECF"`. Decisión aprobada (D6a): no se toca el firmador en F1. El test
  `build → firma real → validar_ecf` queda `skip` con motivo "F3".
- Los XSD no admiten `CantidadItem` con más de 2 decimales. El modelo permite 4. El builder
  lanza error claro si la cantidad no es expresable; no redondea en silencio.
- `unidad_medida` sigue con `default=1`, que en DGII significa **BARR (Barril)**. Es deuda
  registrada en `docs/estado.md`; no se toca en F1.
- **E32 bajo el umbral**: el envío de un E32 con total menor a RD$250,000.00 se rechaza con
  `EnvioE32NoPermitidoError` antes de firmar y sin cambiar estados. Esos comprobantes deben
  emitirse como RFCE (F7). No es un cambio del builder: el XML siempre se puede construir.
- **`<Comprador/>` vacío en E32**: válido por XSD, pero **riesgo a verificar en sandbox**
  porque DGII podría no aceptarlo. Se mantiene el supuesto hasta probarlo con TesteCF.
- **Fallo de preparación**: el e-NCF ya persistido no se libera y queda como hueco de
  secuencia. El reporte de rangos no usados (**ANECF**) queda fuera de alcance. Si el
  e-NCF se asigna dentro de la misma transacción que falla, la asignación se revierte.
- **Timeout**: marca `INCIERTO`; el reenvío queda prohibido hasta consultar (F5).

## Evidencia (XSD v1.0, descargados 2026-12-08)

- Obligatorios E31: `Version`, `TipoeCF`, `eNCF`, `FechaVencimientoSecuencia`,
  `TipoIngresos`, `TipoPago`, `RNCEmisor`, `RazonSocialEmisor`, `DireccionEmisor`,
  `FechaEmision` (dentro de `Emisor`), `Comprador/RNCComprador`,
  `Comprador/RazonSocialComprador`, `Totales/MontoTotal`, por ítem
  `NumeroLinea`, `IndicadorFacturacion`, `NombreItem`, `IndicadorBienoServicio`,
  `CantidadItem`, `PrecioUnitarioItem`, `MontoItem`, más `FechaHoraFirma` y la firma.
- E32: igual que E31 **sin** `FechaVencimientoSecuencia`; `Comprador` obligatorio como
  elemento, hijos opcionales.
- E34: `IndicadorNotaCredito` obligatorio; `TipoIngresos` opcional; `Comprador` opcional;
  `InformacionReferencia` obligatoria con `NCFModificado`, `FechaNCFModificado` y
  `CodigoModificacion`.

## Checklist

- [x] F1.0 Extraer `apps/comprobantes/totals.py` (commit aparte) con test de caracterización
  del serializer.
- [x] F1.1 Migraciones + modelos (`indicador_bien_servicio`, `fecha_vencimiento_secuencia`).
- [x] F1.2 `validar_ecf_estructura()` con placeholders.
- [x] F1.3 Gate pre-firma en `_ejecutar_envio`.
- [x] F1.4 Builder E31 + tests (commit E31).
- [x] F1.5 Builder E32 + tests (commit E32).
- [x] F1.6 Builder E34 + tests (commit E34).
- [x] F1.7 Ajustar `test_xml_signing.py` al XML nuevo (usa fixture propio; test build→firma→XSD en `skip` por F3).
- [x] F1.8 Suite completa en verde al cierre de cada commit.
- [x] F1.9 Estados: preparación antes de `ENVIADO`, guardas de doble envío/`INCIERTO`,
  timeout → `INCIERTO`, evento en fallo de preparación y reintento sin adelantar `ENVIADO`.

## Gaps

- **F3**: firma en perfil DGII (`C14N` inclusivo, `URI=""`, `FechaHoraFirma` antes de
  `Signature`) y verificación criptográfica. Test end-to-end marcado `skip` hasta entonces.
- **F5**: consulta tras `INCIERTO` y resto de la tabla de decisión (la transición a
  `ENVIADO` ya no se adelanta y `ENVIADO → ERROR_RED/INCIERTO` ya es válida).
- **Sandbox**: validar si `Comprador` vacío en E32 es aceptado por DGII.
- **Deuda**: `unidad_medida` default `1` = BARR; los clientes deben enviar el código real.
- **Deuda**: `cantidad` admite 4 decimales pero el XSD solo 1–2; hoy se rechaza al construir.
- **Bug preexistente (fuera de alcance)**: el trigger `trg_detalle_immutable`
  (`comprobantes/0002`) retorna `NEW` en un DELETE (`NEW` es NULL), por lo que PostgreSQL
  cancela silenciosamente cualquier borrado de `ComprobanteDetalle`. Detectado al escribir
  el test de "sin detalles"; el test pasa una lista vacía al builder.
- **Auditoría**: el test de borrado de detalles queda pendiente de un feature propio.

### Validaciones de negocio pendientes (no cubiertas por el XSD)

| Validación | Dueño | Unidad sugerida |
|:--|:--|:--|
| Monto de la nota ≤ monto del comprobante referenciado | Serializer | F7 |
| La referencia debe estar `ACEPTADO` por DGII y ser de tipo modificable (31/32/33/34) | Servicio | F5 |
| `comprobante_referencia.fecha_emision` no puede ser futura respecto a la nota | Serializer | F7 |
| `ncf_modificado` declarado, si viene, debe coincidir con `referencia.encf` | Serializer | F7 |
| Referenciar NCF físicos (11–19) sin comprobante en el sistema | Modelo/servicio | F7 |

## Estado

Commits E31, E32, E34 y commit final de estados completados. Suite completa:
`271 passed, 1 skipped` (el skip es `build → firma real → validar_ecf`, bloqueado por F3).
`makemigrations --check` sin cambios. **F1 cerrada**; F3 no inicia sin OK.
