# Informe de mejoras implementadas

> Sistema de Facturación — Flask + MongoDB · Noviembre 2026

## Resumen

Se implementaron las 4 mejoras acordadas, más dos ejercicios previos de aprendizaje (Retos 1 y 2 de rastreo de código). El sistema mantuvo su estilo arquitectónico original (sin blueprints, `register_routes(app)` por módulo, hub de re-exports en `shared.py`).

| # | Mejora | Estado |
|---|---|---|
| 1 | Log de Auditoría | ✅ Completa |
| 2 | Corte de caja + reporte de comisiones | ✅ Completa |
| 3 | Respaldo programado con verificación | ✅ Completa |
| 4 | Calidad de ingeniería (mypy, cobertura, CI) | ✅ Completa |

---

## 1. Log de Auditoría

**Archivos nuevos:** `motores/auditoria.py`, `templates/auditoria.html`, `tests/test_auditoria.py`

- Colección `auditoria` en `database.py` con índices en `optimizar_db.py` (`fecha:-1`, `usuario+accion`, `accion+fecha`) y entrada en `_COLLECTIONS` de `/health`.
- **`registrar(accion, coleccion, doc_id, detalle)`** — fail-silently por diseño: un fallo al auditar **nunca** rompe la operación auditada (un pago debe exitir aunque la auditoría falle). Toma usuario/rol/IP/ruta del contexto Flask.
- Documento: `{fecha, usuario, rol, accion, coleccion, doc_id, detalle, ip, ruta}` con `accion` en formato `dominio.accion` (p.ej. `pago.registrar`).
- Helper `diff_dict(antes, después)` para cambios de config/usuarios (solo campos modificados).
- **27 hooks** insertados en 11 módulos:
  - Dinero: `payment_service` (abono), `facturacion` (anular), `facturacion_cliente` / `facturacion_vendedor` (crear), `egreso_service`, `traslado_service` (registrar/revertir).
  - Vendedores: `pagos` (crear/actualizar/asignar/quitar/eliminar/cambiar_nombre/registrar_fecha).
  - Datos: `boletas` (guardar/limpiar cliente), `rifas` (config/empresa/comisiones/rifa nueva).
  - Usuarios: `usuarios` (crear/editar/contraseña/estado/eliminar) — **nunca se registra la contraseña ni su hash**.
  - Respaldo: `reportes` (exportar/importar).
- Página `/auditoria` (solo admin) con filtros por fecha/usuario/acción/texto y paginación; enlace en el dropdown Config de `base.html`.
- `conftest.py` limpia `auditoria` en siembra y reset (aislamiento entre tests).
- **16 tests** en `tests/test_auditoria.py`, incluidos: fallo de auditoría no rompe el pago, y no se registra password.

## 2. Corte de caja + reporte de comisiones

**Archivos nuevos:** `motores/corte.py`, `templates/corte_caja.html`

- Página **`/corte-caja`** (admin + cajero) con selector de fecha y botón **Imprimir** (`window.print()`).
- Agregaciones sobre `historial_movimientos` del día:
  - **Ingresos** por método (efectivo / transferencia / pago a Delío) con conteo y total.
  - **Egresos** por tipo (comisión de vendedor / general) y por método; incluye egresos generales desde `facturas`.
  - **Traslados** del día (entrada/salida) + tabla detallada de comprobantes.
  - **Saldo teórico** = ingresos − egresos; **saldo en efectivo** desglosado.
- **Comisiones por vendedor**: devengado (ventas × tarifa tier) vs pagado (egresos registrados) con saldo por pagar; reutiliza `safe_vendedores_snapshot()`.
- Smoke test manual: admin y cajero 200, anónimo 302 a login, cifras correctas ($105.000 ingresos / $15.000 egresos / $90.000 saldo).

## 3. Respaldo programado con verificación

**Archivo modificado:** `scripts/backup.py`

- **Verificación automática tras cada respaldo**: reabre el ZIP, corre `ZipFile.testzip()` (CRC de todas las entradas), reparsea `backup.json` y **compara los conteos por colección** contra la base. Si algo no cuadra → **exit code 2** (el Programador de tareas de Windows marca el run como fallido).
- Nuevo flag **`--verify ZIP`**: verifica un respaldo existente sin crear uno nuevo (exit 1 si es inválido).
- `--no-verify` para omitir la verificación si se desea.
- `crear_respaldo()` ahora retorna `(ruta, total, conteos)`.
- Protecciones existentes mantenidas: ZIP bomb (>500 MB), path traversal, contraseña admin en importación.
- Smoke test: creación+verificación OK, conteo distinto detectado, corrupción CRC detectada, rotación OK, CLI `--verify` exit 0/1 según corresponda.

## 4. Calidad de ingeniería

- **mypy gradual** (`pyproject.toml`): estricto (`disallow_untyped_defs` etc.) solo en módulos nuevos — `auditoria`, `corte`, `db_tx`; el resto con `ignore_errors` para limpieza incremental. **Resultado: 0 errores en 44 archivos.**
- **`pytest-cov`** en `requirements-dev.txt` + configuración `[tool.coverage]` en `pyproject.toml`; comando: `pytest --cov=motores --cov-report=term-missing`.
- **`target-version` py311 → py314**: activa PEP 758 (`except` sin paréntesis) y PEP 695 (type params); 7 archivos reformateados y `con_transaccion` migrado a `def con_transaccion[T](...)`.
- **CI sin Atlas** (`.github/workflows/test.yml`): servicio `mongo:7` local en el workflow — **ya no se necesitan secrets `MONGO_URI`/`SECRET_KEY` de Atlas**. Pipeline: Ruff check → Ruff format → mypy → pytest con cobertura + resumen en GitHub Step Summary.
- `requirements-dev.txt`: + `pytest-cov`, + `mypy`.

---

## Archivos tocados (completo)

**Nuevos (5):**
- `motores/auditoria.py`, `motores/corte.py`
- `templates/auditoria.html`, `templates/corte_caja.html`
- `tests/test_auditoria.py`

**Modificados:**
- `app.py` (registrar rutas), `database.py` (colección auditoria)
- `motores/shared.py` (re-export `auditar`/`auditar_diff`), `motores/health.py`, `optimizar_db.py` (índices)
- Hooks: `payment_service.py`, `facturacion.py`, `facturacion_cliente.py`, `facturacion_vendedor.py`, `egreso_service.py`, `traslado_service.py`, `pagos.py`, `boletas.py`, `rifas.py`, `usuarios.py`, `reportes.py`
- `motores/db_tx.py` (PEP 695), `templates/base.html` (enlaces menú)
- `scripts/backup.py` (verificación)
- `pyproject.toml` (py314, mypy, coverage), `requirements-dev.txt`
- `.github/workflows/test.yml` (CI sin Atlas), `AGENTS.md`, `tests/conftest.py`

## Ronda 2 — Tests de las mejoras + mantenimiento (25/11/2026)

- **`tests/test_corte.py` (13 tests)**: agregación del día (ingresos por método incl. movimientos legacy sin `tipo`, egresos por tipo, traslados), egresos generales desde facturas, saldo teórico/efectivo, fecha sin datos en cero, comisiones devengado vs pagado (tier `min 10` → 10.000), `_parse_fecha` fallback y la ruta `/corte-caja` (admin/cajero 200, anónimo 302→login, `fecha=basura` muestra aviso).
- **`tests/test_backup_script.py` (13 tests)**: `crear_respaldo` con conteos contra la base, `verificar_respaldo` OK/detecta conteo distinto/ZIP corrupto/archivo inexistente/ruta insegura/colecciones desconocidas, rotación `limpiar_respaldos` y exit codes del CLI (0 OK, 1 inválido, **2 verificación fallida**). Carga `scripts/backup.py` vía `importlib` (no es paquete).
- **`pytest.ini`**: `filterwarnings` que ignora el `DeprecationWarning` de `datetime.utcnow()` de Flask-Session 0.8.0 (última versión disponible; el warning es de la librería).
- **`AGENTS.md`**: corregida la sección PyInstaller — `boleteria.spec` genera los 3 exes (`BoleteriaServidor`, `BoleteriaBackup`, `BoleteriaIntegridad`), no "specs separados".

---

## Verificación

| Check | Resultado |
|---|---|
| `ruff check motores tests scripts *.py` | ✅ All checks passed |
| `ruff format --check` | ✅ 69 files formatted |
| `mypy` (44 archivos) | ✅ Success: no issues found |
| `pytest` (suite completa) | ✅ 322 tests, 0 fallos (solo warnings de deprecación de flask_session) |
| Smoke corte de caja | ✅ PASS |
| Smoke respaldo + verificación | ✅ PASS |

## Pendiente / siguientes pasos

- ~~Ejecutar la suite completa de pytest~~ — ✅ **322 tests, 0 fallos** (200+ existentes + 16 de auditoría, sin regresiones).
- Considerar tests para `corte.py` (la mejora 2 no incluyó tests propios).
- Limpieza opcional: los scripts de smoke viven en `.agents/` (excluido de Ruff).
