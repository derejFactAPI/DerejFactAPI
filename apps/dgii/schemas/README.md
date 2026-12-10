# XSD oficiales de e-CF (DGII) — vendorizados

Copia de los esquemas oficiales usados para validar localmente los e-CF antes de firmarlos
y enviarlos. Se versionan **los originales y los corregidos** para poder auditar el parche
por hash: el test `tests/dgii/test_xsd_validator.py::test_parche_e31_es_la_unica_diferencia`
falla si alguien altera cualquier otro byte.

## Origen

- Página de documentación: `https://dgii.gov.do/cicloContribuyente/facturacion/comprobantesFiscalesElectronicosE-CF/Paginas/documentacionSobreE-CF.aspx`
- Carpeta de descarga: `.../Documentacin sobre eCF/Documentación Técnica (XSD)/`
- Archivos oficiales: `e-CF <tipo> v.1.0.xsd` y `Semilla v.1.0.xsd`
- Fecha de descarga: **2026-12-08** (e-CF) y **2026-12-10** (Semilla)
- Los archivos se leen como bytes. `.gitattributes` marca `apps/dgii/schemas/**` como
  `-text` para que Git no normalice BOM ni CRLF.

## Hashes y particularidades

```
6f2909a93d84919518d2ae3c77fead4b35c3e8c95996b8af67b0040c2e2be298  ecf-31-v1.0.xsd
151676df03c61335b4ac1eca97f99395488d57ea92793b49353602871e651f3c  ecf-32-v1.0.xsd
6c62ebabdea9a6f6d62ae85d9e1c2eb788f44f3f0b61945fe116700c4eaac2da  ecf-34-v1.0.xsd
bebef2033c930a30c8cef45b513db00403423125a7f3f48e100a73e3e355f67e  semilla-v1.0.xsd
```

| Archivo | SHA-256 del original | Particularidad |
|:--|:--|:--|
| `ecf-31-v1.0.xsd` | `6f2909a93d84919518d2ae3c77fead4b35c3e8c95996b8af67b0040c2e2be298` | Typo con espacio inicial; UTF-8 sin BOM, CRLF |
| `ecf-32-v1.0.xsd` | `151676df03c61335b4ac1eca97f99395488d57ea92793b49353602871e651f3c` | UTF-8 **con BOM**, CRLF |
| `ecf-34-v1.0.xsd` | `6c62ebabdea9a6f6d62ae85d9e1c2eb788f44f3f0b61945fe116700c4eaac2da` | UTF-8 **con BOM**, CRLF |
| `semilla-v1.0.xsd` | `bebef2033c930a30c8cef45b513db00403423125a7f3f48e100a73e3e355f67e` | XML 1.0, UTF-8 sin BOM, CRLF; sin `targetNamespace`; se conserva byte a byte |

`originales/` contiene la descarga cruda. La copia en este directorio es la que se usa en
runtime.

## Semilla v.1.0.xsd (autenticación)

El XSD oficial declara una raíz sin namespace `SemillaModel` con una secuencia de tres
elementos obligatorios:

```xml
<xs:element name="valor" type="xs:string" minOccurs="1" maxOccurs="1" />
<xs:element name="fecha" type="xs:dateTime" minOccurs="1" maxOccurs="1" />
<xs:any minOccurs="1" maxOccurs="1" processContents="skip" />
```

- `valor` y `fecha` son los datos que entrega `GET .../semilla`.
- El tercer elemento obligatorio (`xs:any`) es donde va la firma XMLDSig; el XSD no
  valida su contenido (`processContents="skip"`).
- **No existe un elemento `FechaHoraFirma` en la semilla.** El firmador de e-CF no se
  reutiliza tal cual: la firma de semilla se añade como tercer hijo, sin insertar
  `FechaHoraFirma`.
- La semilla sin firmar **no valida** contra el XSD (falta el `xs:any`). El validador se
  usa sobre el XML ya firmado, igual que en los e-CF.

## Parche aplicado (solo E31)

El XSD de E31 publicado por DGII declara un tipo con un espacio inicial, lo que es un
nombre QName inválido y hace que libxml2 no pueda compilar el esquema:

```
original : <xs:simpleType name=" IndicadorServicioTodoIncluidoType">
corregido: <xs:simpleType name="IndicadorServicioTodoIncluidoType">
```

- Motivo: el resto del esquema referencia el tipo como `IndicadorServicioTodoIncluidoType`
  (sin espacio) en `<xs:element name="IndicadorServicioTodoIncluido" type="IndicadorServicioTodoIncluidoType" />`.
- Alcance: **una única ocurrencia**, **solo en E31**. E32 y E34 no tienen el typo y se
  conservan byte a byte.
- Efecto semántico: ninguno; solo se corrige el nombre del tipo para que el esquema compile.

## Diferencias relevantes entre tipos

Verificadas validando documentos mínimos contra cada esquema:

- **E31**: `IdDoc` exige `FechaVencimientoSecuencia`; `Comprador` exige `RNCComprador` y
  `RazonSocialComprador`.
- **E32**: `IdDoc` **no** admite `FechaVencimientoSecuencia`; `Comprador` es obligatorio
  como elemento, pero todos sus hijos son opcionales.
- **E34**: exige `IndicadorNotaCredito` en `IdDoc` e `InformacionReferencia` con
  `NCFModificado`, `FechaNCFModificado` y `CodigoModificacion`.

## La firma es obligatoria para el XSD

Cada esquema termina el elemento raíz con:

```xml
<xs:element name="FechaHoraFirma" type="DateTimeValidationType" minOccurs="1" maxOccurs="1"/>
<xs:any processContents="skip" minOccurs="1" maxOccurs="1"/>
```

Por eso un e-CF **sin firmar no valida**: la validación corre sobre el XML ya firmado.
El `xs:any` no valida el contenido de la firma (la criptografía se verifica en F3).
