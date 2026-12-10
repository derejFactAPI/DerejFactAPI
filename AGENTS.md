# AGENTS.md

## Sobre el proyecto
DerejFact: API multi-tenant de facturación electrónica (e-CF) para República Dominicana, conforme a DGII y Ley 32-23. Django 5.0.6 (desarrollo y producción) con Django REST Framework y Celery.

Apps: `api_keys`, `audit`, `clientes`, `comprobantes`, `dgii`, `empresas`, `pagos`, `sequences`, `subscriptions`, `users`, `webhooks`.

## Fuente de verdad
- Estado, roadmap, baseline de tests y deuda técnica: `docs/estado.md`.
- Decisiones, reglas de negocio y riesgos de cada cambio: `docs/feature/NNN-*.md`.
- Este archivo contiene solo reglas estables. No pongas aquí estado de avance ni porcentajes.
- Al empezar una sesión: lee `docs/estado.md` y el feature doc del trabajo en curso, confirma rama y commit actual, y dime qué sigue según el estado real. No escribas código todavía.

## Entorno y pruebas
- Los tests se corren en WSL con `venv_linux/bin/python -m pytest`. No instales dependencias en el venv de Windows.
- Antes de dar algo por terminado: suite completa (conteo vs. el baseline de `docs/estado.md`), `manage.py makemigrations --check --dry-run` y `manage.py check`.
- Dependencias de desarrollo en `requirements-dev.txt`; nunca en `requirements.txt` de producción.

## Workflow obligatorio
1. Documentos primero: `docs/feature/NNN-nombre.md` (NNN autoincremental) y los items en `docs/estado.md`. El checklist vive dentro del feature doc, en una sección final `gaps`.
2. Lista de archivos y tests propuestos. Espera confirmación.
3. Tests primero: deben fallar antes del cambio y pasar después.
4. Solo entonces, el código.

Campos obligatorios del feature doc: Objetivo, Alcance, Reglas de negocio, Módulos afectados, Cambios en BD, Cambios en API, Compatibilidad, Riesgos, Estado.

## Reglas de trabajo
- Una unidad de trabajo a la vez. Al cerrarla, detente y reporta.
- Si algo es ambiguo, pregunta antes de asumir, con una recomendación.
- No inventes campos, rutas, códigos ni formatos de sistemas externos: verifica en la documentación oficial o en el código.
- No toques nada fuera del alcance. No edites tests ajenos sin avisar antes (archivo, líneas y motivo).
- Si una aserción existente debe cambiar para que un test pase, detente y avisa.
- No debilites código de producción para acomodar un mock; adapta el mock.
- Verifica las afirmaciones en el código antes de darlas por ciertas.

## Git
- Una rama por unidad de trabajo, creada desde `development` actualizado. `main` nunca se toca directamente.
- Commits pequeños, en español, con prefijo convencional: `feat:`, `fix:`, `docs:`, `test:`, `chore:`.
- PR hacia `development` con merge commit (no squash). El push y el PR los hace el dueño del repo.
- Antes de comandos de git compuestos, verifica que no exista `.git/index.lock`.

## Seguridad y multi-tenant
- Nunca en logs, errores, auditoría ni repositorio: secretos, PIN, certificados, llaves privadas, API keys ni `.env`.
- Toda referencia entre registros se valida contra la misma empresa. Ninguna consulta ni serializer debe filtrar datos entre empresas.
- Los registros de auditoría y los documentos fiscales emitidos son inmutables: no se editan ni se borran; se corrigen con un documento nuevo.
- Los permisos se verifican en el servidor (scopes de API key, rol de usuario); nunca se confía en lo que envía el cliente.

## Datos fiscales y dinero (aplica a comprobantes, secuencias, pagos y suscripciones)
- Montos con `Decimal` y `ROUND_HALF_UP` explícito. Nunca `float`.
- Fechas de negocio en hora de RD (`America/Santo_Domingo`); la base guarda datetimes con zona.
- Un consumo o cobro solo se registra cuando el hecho ocurre de verdad, y debe poder revertirse con trazabilidad.

## Datos y migraciones
- Todo cambio de modelo lleva su migración y debe pasar `makemigrations --check`.
- Un campo obligatorio nuevo sobre datos existentes se resuelve en la migración (valor para filas viejas), no con un default permanente en el modelo, salvo decisión documentada.
- Antes de mergear un cambio incompatible de API, documenta la ruptura en el feature doc.

## Reglas por área
- **Comprobantes, DGII y secuencias:** ver la sección siguiente.
- **Pagos, suscripciones, webhooks y demás módulos:** las reglas específicas de cada uno se registran en su feature doc y en `docs/estado.md`. Si descubres una regla que debería ser permanente, propón añadirla aquí en una sección propia.

## Integración DGII (apps `dgii`, `comprobantes`, `sequences`)
Detalle y decisiones: `docs/feature/001` a `003` y los que sigan. Invariantes que no se rompen:
- El XML debe validar contra el XSD oficial vendorizado en `apps/dgii/schemas/` antes y después de firmar.
- El XML firmado se guarda exacto, se trata siempre como bytes y nunca se re-serializa. Los reintentos reutilizan esos bytes (verificando `xml_hash`) y no vuelven a firmar.
- Nunca se reenvía tras un timeout sin consultar antes. El estado INCIERTO solo se resuelve consultando.
- El `.p12` y su PIN se manejan solo en memoria.
- El ambiente DGII es por instancia (variable de entorno), nunca por empresa ni hardcodeado.
- Un E32 menor a RD$250,000 no se envía como e-CF completo (va como RFCE).
- Fechas del XML en formato dd-MM-AAAA y hora de RD.

## Entrega
Reporte al cerrar una unidad:
1. Qué cambió (archivos).
2. Qué probaste: suite con conteo vs. baseline, `makemigrations --check`, `manage.py check`.
3. Qué quedó pendiente.
4. Qué asumiste y por qué.
5. Riesgos nuevos.
Registra todo en `docs/estado.md` y actualiza ahí el baseline de tests.