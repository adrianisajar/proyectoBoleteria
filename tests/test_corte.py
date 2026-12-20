"""Tests del corte de caja (motores/corte.py).

Cubre: agregación del día (ingresos/egresos/traslados), saldo teórico y en
efectivo, comisiones devengado vs pagado, fallback de fecha y la ruta
/ corte-caja (admin, cajero, anónimo).
"""

from database import boletas, facturas, traslados, vendedores
from motores.cache import invalidate_vendor_panel_cache
from motores.constants import (
    METODO_EFECTIVO,
    METODO_TRANSFERENCIA,
    MOV_EGRESO,
    MOV_PAGO,
    MOV_TRASLADO_ENTRADA,
    MOV_TRASLADO_SALIDA,
    TIPO_EGRESO_COMISION,
)
from motores.corte import _parse_fecha, construir_corte
from motores.fechas import now_local

HOY = now_local().date().isoformat()


def _mov(tipo, valor, metodo=METODO_EFECTIVO, fecha=HOY, **extra):
    """Build a movement doc shaped like the ones written by the app."""
    mov = {
        "tipo": tipo,
        "fecha": fecha,
        "valor": valor,
        "metodo": metodo,
        "registrado_en": now_local(),
        "usuario": "admin",
    }
    mov.update(extra)
    return mov


def _sembrar_dia():
    """Seed one day of movements on ticket 1 (plus one from another day)."""
    invalidate_vendor_panel_cache()
    movs = [
        _mov(MOV_PAGO, 50000, METODO_EFECTIVO),
        _mov(MOV_PAGO, 20000, METODO_TRANSFERENCIA, referencia="REF-1"),
        _mov(MOV_PAGO, 99999, METODO_EFECTIVO, fecha="2020-01-01"),  # otro día: no cuenta
        _mov(None, 7000, METODO_EFECTIVO),  # legacy sin tipo: cuenta como pago
        _mov(MOV_EGRESO, 5000, METODO_EFECTIVO, egreso_tipo=TIPO_EGRESO_COMISION),
        _mov(MOV_TRASLADO_ENTRADA, 10000),
        _mov(MOV_TRASLADO_SALIDA, 3000),
    ]
    boletas.update_one({"_id": 1}, {"$set": {"historial_movimientos": movs}})
    traslados.insert_one({"_id": 1, "fecha": HOY, "origen": "VEND_0001", "destino": "LOCAL", "valor": 10000})


# ── construir_corte ─────────────────────────────────────────────


def test_corte_agrupa_ingresos_por_metodo_del_dia():
    _sembrar_dia()
    ctx = construir_corte(HOY)

    assert ctx["fecha"] == HOY
    por_metodo = {r["metodo"]: r for r in ctx["ingresos"]}
    assert por_metodo[METODO_EFECTIVO]["total"] == 57000  # 50000 + 7000 legacy
    assert por_metodo[METODO_EFECTIVO]["cantidad"] == 2
    assert por_metodo[METODO_TRANSFERENCIA]["total"] == 20000
    assert ctx["ingresos_total"] == 77000
    assert ctx["ingresos_cantidad"] == 3  # el pago de 2020 no cuenta


def test_corte_egresos_saldo_teorico_y_efectivo():
    _sembrar_dia()
    ctx = construir_corte(HOY)

    assert ctx["egresos_total"] == 5000
    assert ctx["comision_pagada_hoy"] == 5000
    por_tipo = {r["tipo"]: r["total"] for r in ctx["egresos_por_tipo"]}
    assert por_tipo[TIPO_EGRESO_COMISION] == 5000
    assert ctx["saldo_teorico"] == 77000 - 5000
    assert ctx["saldo_efectivo"] == 57000 - 5000


def test_corte_traslados_del_dia():
    _sembrar_dia()
    ctx = construir_corte(HOY)

    assert ctx["traslado_entrada"] == 10000
    assert ctx["traslado_salida"] == 3000
    assert len(ctx["traslados_lista"]) == 1
    assert ctx["traslados_lista"][0]["_id"] == 1


def test_corte_egresos_generales_desde_facturas():
    _sembrar_dia()
    facturas.insert_one(
        {
            "tipo": "egreso",
            "es_general": True,
            "fecha": now_local(),
            "valor_total": 15000,
            "anulada": False,
            "concepto": "Alquiler",
        }
    )
    ctx = construir_corte(HOY)

    assert ctx["egresos_generales"] == {"total": 15000, "cantidad": 1}
    assert ctx["egresos_total"] == 5000 + 15000
    assert ctx["saldo_teorico"] == 77000 - 20000


def test_corte_fecha_sin_datos_va_en_cero():
    invalidate_vendor_panel_cache()
    ctx = construir_corte("2001-02-03")

    assert ctx["ingresos_total"] == 0
    assert ctx["egresos_total"] == 0
    assert ctx["saldo_teorico"] == 0
    assert ctx["saldo_efectivo"] == 0
    assert ctx["traslados_lista"] == []
    assert ctx["comisiones"]["filas"] == []


def test_corte_comisiones_devengado_vs_pagado():
    invalidate_vendor_panel_cache()
    ids = list(range(1, 11))  # 10 boletas vendidas → tier min 10 = 10.000
    vendedores.insert_one({"_id": "VEND_0001", "nombre": "Vendedor Test", "telefono": "", "boletas_asignadas": ids})
    boletas.update_many({"_id": {"$in": ids}}, {"$set": {"vendedor_id": "VEND_0001", "total_abonado": 70000, "estado": "pagada"}})
    facturas.insert_one({"tipo": "egreso", "vendedor_id": "VEND_0001", "valor_total": 40000, "fecha": now_local(), "anulada": False})
    invalidate_vendor_panel_cache()

    ctx = construir_corte(HOY)
    filas = {f["vendedor_id"]: f for f in ctx["comisiones"]["filas"]}
    fila = filas["VEND_0001"]

    assert fila["vendidas"] == 10
    assert fila["comision_por_boleta"] == 10000
    assert fila["devengado"] == 100000
    assert fila["pagado"] == 40000
    assert fila["saldo"] == 60000
    assert ctx["comisiones"]["total_devengado"] == 100000
    assert ctx["comisiones"]["total_pagado"] == 40000
    assert ctx["comisiones"]["total_saldo"] == 60000


# ── _parse_fecha ────────────────────────────────────────────────


def test_parse_fecha_invalida_cae_a_hoy():
    assert _parse_fecha("basura") == HOY
    assert _parse_fecha("2026-13-45") == HOY
    assert _parse_fecha("") == HOY


def test_parse_fecha_valida_se_conserva():
    assert _parse_fecha("2020-06-15") == "2020-06-15"


# ── Ruta /corte-caja ────────────────────────────────────────────


def test_ruta_corte_admin(client):
    resp = client.get("/corte-caja")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "Corte de caja" in html
    assert f"Resumen del {HOY}" in html


def test_ruta_corte_cajero(client_caja):
    resp = client_caja.get("/corte-caja")
    assert resp.status_code == 200
    assert "Corte de caja" in resp.get_data(as_text=True)


def test_ruta_corte_anonimo_redirige_login(client_anon):
    resp = client_anon.get("/corte-caja")
    assert resp.status_code == 302
    assert "login" in resp.headers["Location"].lower()


def test_ruta_corte_fecha_invalida_marca_advertencia(client):
    resp = client.get("/corte-caja?fecha=basura")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "Fecha inválida" in html
    assert f"Resumen del {HOY}" in html  # se mostró hoy


def test_ruta_corte_fecha_valida(client):
    resp = client.get("/corte-caja?fecha=2001-02-03")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "Resumen del 2001-02-03" in html
    assert "Fecha inválida" not in html
