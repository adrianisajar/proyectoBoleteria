"""Daily cash register close (corte de caja) + commission report.

Read-only report: aggregates the day's movements per payment method,
egresos per type, transfers and the theoretical cash balance, plus a
per-vendor commission summary (earned vs paid out).
"""

import logging
import re
from datetime import datetime, time

from flask import Flask, flash, redirect, render_template, request, url_for
from werkzeug.wrappers import Response as WerkzeugResponse

from database import boletas, facturas, traslados
from motores.auth import role_required
from motores.config_service import require_collections
from motores.constants import (
    METODO_EFECTIVO,
    METODO_PAGO_DELIO,
    METODO_TRANSFERENCIA,
    MOV_EGRESO,
    MOV_PAGO,
    MOV_TRASLADO_ENTRADA,
    MOV_TRASLADO_SALIDA,
    MOVIMIENTOS_FIELD,
    TIPO_EGRESO_COMISION,
    VENDEDOR_LOCAL,
    VENDEDOR_LOCAL_LABEL,
)
from motores.errores import safe_error_message
from motores.fechas import now_local
from motores.vendor_service import safe_vendedores_snapshot

logger = logging.getLogger(__name__)

METODO_LABELS = {
    METODO_EFECTIVO: "Efectivo",
    METODO_TRANSFERENCIA: "Transferencia",
    METODO_PAGO_DELIO: "Pago a Delío",
}


def _parse_fecha(valor: str) -> str:
    """Validate a yyyy-mm-dd string; fall back to today (local time)."""
    hoy = now_local().date().isoformat()
    try:
        datetime.strptime(valor, "%Y-%m-%d")
        return valor
    except ValueError, TypeError:
        return hoy


def _agregar_movimientos(fecha: str) -> dict:
    """Aggregate the day's movements (pago/egreso/traslado) across all tickets."""
    pipeline = [
        {"$unwind": {"path": "$" + MOVIMIENTOS_FIELD, "preserveNullAndEmptyArrays": False}},
        {
            "$facet": {
                "ingresos": [
                    {"$match": {MOVIMIENTOS_FIELD + ".tipo": {"$in": [None, MOV_PAGO]}, MOVIMIENTOS_FIELD + ".fecha": fecha}},
                    {
                        "$group": {
                            "_id": "$" + MOVIMIENTOS_FIELD + ".metodo",
                            "total": {"$sum": "$" + MOVIMIENTOS_FIELD + ".valor"},
                            "cantidad": {"$sum": 1},
                        }
                    },
                ],
                "egresos": [
                    {"$match": {MOVIMIENTOS_FIELD + ".tipo": MOV_EGRESO, MOVIMIENTOS_FIELD + ".fecha": fecha}},
                    {
                        "$group": {
                            "_id": {
                                "metodo": "$" + MOVIMIENTOS_FIELD + ".metodo",
                                "tipo": {"$ifNull": ["$" + MOVIMIENTOS_FIELD + ".egreso_tipo", "general"]},
                            },
                            "total": {"$sum": "$" + MOVIMIENTOS_FIELD + ".valor"},
                            "cantidad": {"$sum": 1},
                        }
                    },
                ],
                "traslados": [
                    {
                        "$match": {
                            MOVIMIENTOS_FIELD + ".tipo": {"$in": [MOV_TRASLADO_ENTRADA, MOV_TRASLADO_SALIDA]},
                            MOVIMIENTOS_FIELD + ".fecha": fecha,
                        }
                    },
                    {
                        "$group": {
                            "_id": "$" + MOVIMIENTOS_FIELD + ".tipo",
                            "total": {"$sum": "$" + MOVIMIENTOS_FIELD + ".valor"},
                            "cantidad": {"$sum": 1},
                        }
                    },
                ],
            }
        },
    ]
    try:
        if boletas is None:
            raise RuntimeError("No hay conexión activa a MongoDB.")
        docs = list(boletas.aggregate(pipeline))
        return docs[0] if docs else {}
    except Exception as exc:
        logger.warning("No se pudieron agregar movimientos del corte: %s", exc)
        return {}


def _egresos_generales(fecha: str) -> dict:
    """Sum of general egreso facturas (no ticket rows) recorded on the date."""
    try:
        if facturas is None:
            raise RuntimeError("No hay conexión activa a MongoDB.")
        desde = datetime.combine(datetime.strptime(fecha, "%Y-%m-%d").date(), time.min)
        hasta = datetime.combine(desde.date(), time.max)
        docs = list(
            facturas.aggregate(
                [
                    {"$match": {"tipo": "egreso", "es_general": True, "anulada": {"$ne": True}, "fecha": {"$gte": desde, "$lte": hasta}}},
                    {"$group": {"_id": None, "total": {"$sum": {"$ifNull": ["$valor_total", 0]}}, "cantidad": {"$sum": 1}}},
                ]
            )
        )
        doc = docs[0] if docs else None
        return {"total": int((doc or {}).get("total") or 0), "cantidad": int((doc or {}).get("cantidad") or 0)}
    except Exception as exc:
        logger.warning("No se pudieron leer egresos generales del corte: %s", exc)
        return {"total": 0, "cantidad": 0}


def _traslados_del_dia(fecha: str) -> list[dict]:
    """Transfer receipts issued on the date (for the detail table)."""
    try:
        if traslados is None:
            raise RuntimeError("No hay conexión activa a MongoDB.")
        return list(traslados.find({"fecha": fecha}).sort("_id", 1).limit(100))
    except Exception as exc:
        logger.warning("No se pudieron leer traslados del corte: %s", exc)
        return []


def _resumen_comisiones() -> dict:
    """Per-vendor commission summary: earned (devengado) vs paid (pagado)."""
    lista, _stats = safe_vendedores_snapshot()
    filas = []
    for v in lista:
        devengado = int(v.get("comision") or 0)
        pagado = int(v.get("total_egresos") or 0)
        if devengado <= 0 and pagado <= 0:
            continue
        filas.append(
            {
                "vendedor_id": v["_id"],
                "nombre": v.get("nombre") or (VENDEDOR_LOCAL_LABEL if v["_id"] == VENDEDOR_LOCAL else v["_id"]),
                "vendidas": int(v.get("vendidas") or 0),
                "comision_por_boleta": int(v.get("comision_por_boleta") or 0),
                "devengado": devengado,
                "pagado": pagado,
                "saldo": devengado - pagado,
            }
        )
    filas.sort(key=lambda f: f["saldo"], reverse=True)
    return {
        "filas": filas,
        "total_devengado": sum(f["devengado"] for f in filas),
        "total_pagado": sum(f["pagado"] for f in filas),
        "total_saldo": sum(f["saldo"] for f in filas),
    }


def construir_corte(fecha: str) -> dict:
    """Build the full cash-close report context for the given date."""
    require_collections()
    fecha = _parse_fecha(fecha)
    mov = _agregar_movimientos(fecha)

    ingresos_rows = mov.get("ingresos", []) or []
    egresos_rows = mov.get("egresos", []) or []
    traslado_rows = mov.get("traslados", []) or []

    ingresos = {r["_id"] or "": int(r.get("total") or 0) for r in ingresos_rows}
    ingresos_cant = {r["_id"] or "": int(r.get("cantidad") or 0) for r in ingresos_rows}
    ingresos_total = sum(ingresos.values())
    ingresos_cantidad = sum(ingresos_cant.values())

    egresos_por_metodo: dict[str, int] = {}
    egresos_por_tipo: dict[str, int] = {}
    egresos_cantidad = 0
    comision_pagada_hoy = 0
    for r in egresos_rows:
        metodo = (r["_id"] or {}).get("metodo") or ""
        tipo = (r["_id"] or {}).get("tipo") or "general"
        total = int(r.get("total") or 0)
        egresos_por_metodo[metodo] = egresos_por_metodo.get(metodo, 0) + total
        egresos_por_tipo[tipo] = egresos_por_tipo.get(tipo, 0) + total
        egresos_cantidad += int(r.get("cantidad") or 0)
        if tipo == TIPO_EGRESO_COMISION:
            comision_pagada_hoy += total

    generales = _egresos_generales(fecha)
    if generales["total"]:
        egresos_por_tipo["general"] = egresos_por_tipo.get("general", 0) + generales["total"]
        egresos_cantidad += generales["cantidad"]

    egresos_total = sum(egresos_por_tipo.values())

    traslados = {r["_id"]: int(r.get("total") or 0) for r in traslado_rows}
    traslado_entrada = traslados.get(MOV_TRASLADO_ENTRADA, 0)
    traslado_salida = traslados.get(MOV_TRASLADO_SALIDA, 0)
    traslados_lista = _traslados_del_dia(fecha)

    efectivo = ingresos.get(METODO_EFECTIVO, 0)
    efectivo_egresos = egresos_por_metodo.get(METODO_EFECTIVO, 0)

    return {
        "fecha": fecha,
        "ingresos": [
            {"metodo": m, "label": METODO_LABELS.get(m, m or "Sin método"), "total": t, "cantidad": ingresos_cant.get(m, 0)}
            for m, t in sorted(ingresos.items(), key=lambda kv: kv[1], reverse=True)
        ],
        "ingresos_total": ingresos_total,
        "ingresos_cantidad": ingresos_cantidad,
        "egresos_por_metodo": [
            {"metodo": m, "label": METODO_LABELS.get(m, m or "Sin método"), "total": t}
            for m, t in sorted(egresos_por_metodo.items(), key=lambda kv: kv[1], reverse=True)
        ],
        "egresos_por_tipo": [{"tipo": t, "total": v} for t, v in sorted(egresos_por_tipo.items(), key=lambda kv: kv[1], reverse=True)],
        "egresos_total": egresos_total,
        "egresos_cantidad": egresos_cantidad,
        "egresos_generales": generales,
        "comision_pagada_hoy": comision_pagada_hoy,
        "traslado_entrada": traslado_entrada,
        "traslado_salida": traslado_salida,
        "traslados_lista": traslados_lista,
        "saldo_teorico": ingresos_total - egresos_total,
        "saldo_efectivo": efectivo - efectivo_egresos,
        "comisiones": _resumen_comisiones(),
    }


def register_routes(app: Flask) -> None:
    """Register the cash close route (admin + cajero)."""

    @app.route("/corte-caja")
    @role_required("admin", "cajero")
    def corte_caja() -> str | WerkzeugResponse:
        """Daily cash register close with print support."""
        fecha_raw = (request.args.get("fecha") or "").strip()
        try:
            ctx = construir_corte(fecha_raw)
        except Exception as exc:
            flash(safe_error_message(exc), "danger")
            return redirect(url_for("corte_caja"))
        ctx["fecha_invalida"] = bool(fecha_raw) and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", fecha_raw)
        return render_template("corte_caja.html", **ctx)
