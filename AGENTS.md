# Developer Notes

## Django Version

**Production y Development:** Django 5.0.6

---

## Roadmap por Fase

| Fase | Objetivo |
|:-----|:---------|
| **0 — Seguridad y Estabilidad** (✅ 6/6) | Dejar el sistema existente sin bugs que rompan acceso, expongan datos o bloqueen operaciones. Nada nuevo se construye aquí. |
| **1a — Infraestructura** (✅ 2/2) | Establecer las guardas de seguridad y el onboarding antes de construir comprobantes. Sin scopes, cualquier API Key accessa todo. Sin onboarding, no hay secuencias asignadas. |
| **1b — Comprobantes CRUD** (✅ 4/4) | Construir la app `comprobantes` completa. Al finalizar, el POS puede emitir su primer e-CF real. |
| **1c — Parches de Validación + Blindaje** (✅ 4/4) | Cerrar agujeros de validación y blindar la máquina de estados del e-CF. |
| **2 — Webhooks y Notificaciones** (✅ 9/9) | Cerrar el ciclo de vida del comprobante. El POS se entera del veredicto fiscal. El humano recibe correos relevantes. |
| **3 — Deuda Técnica** (✅ 6/6) | Pulir la calidad del código antes de abrir a más clientes. No es bloqueante para producción. |
| **DGII — Monitoreo y Operaciones DGII** (✅ 10/10) | Construir la capa de monitoreo, consulta y operación manual sobre la comunicación con DGII. |

Progreso: **✅ 41/44 — FASE DGII COMPLETA** — Docs de referencia: `docs/ejecucion.md`, `docs/estado.md`.


## Workflow obligatorio

Antes de codificar cualquier cambio:

```
docs/feature/<NNN>-<nombre>.md → docs/checklist.md → implementación
```

1. Crear el archivo de feature en `docs/feature/` con formato `<NNN>-<nombre>.md` (autoincremental único).
2. Agregar los items concretos al `docs/estado.md`.
3. Solo entonces escribir código contra ese checklist.

### Campos obligatorios del feature doc

- Objetivo
- Alcance
- Reglas de negocio
- Módulos afectados
- Cambios en Base de Datos
- Cambios en API
- Compatibilidad
- Estado

El checklist mantiene una sección final `gaps` con items pendientes.


## Entrega

- Commits pequeños por objetivo, en español, con prefijo convencional (`feat:`, `fix:`, `docs:`, `chore:`).
- Resumen final con: archivos modificados, resultado de cada escenario de aceptación y cualquier decisión que se haya tomado por ambigüedad.
- Si algo del alcance es ambiguo, preguntar antes de asumir.