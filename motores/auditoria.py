"""Audit log: who did what, when and from where.

Design rule: **fail-silent**. An audit write never breaks the operation being
audited — a payment must succeed even if the audit insert fails (the reverse
would be unacceptable). Every write goes through :func:`registrar`, which
swallows and logs its own errors.

Events are stored in the ``auditoria`` collection and browsed at ``/auditoria``
(admin only).
"""

import logging
import re
from collections.abc import Mapping
from datetime import datetime, time
from typing import Any

from flask import Flask, Response, has_request_context, render_template, request, url_for

from database import auditoria
from motores.auth import current_user, role_required
from motores.config_service import require_collections
from motores.fechas import now_local

logger = logging.getLogger(__name__)

# Límites de tamaño para el campo detalle (evita documentos absurdos).
_MAX_STR = 500
_MAX_LIST = 50

PAGE_DEFAULT = 50
PAGE_MAX = 200

# Orden estable y legible para el selector de acciones.
ACCIONES_CONOCIDAS = [
    "pago.registrar",
    "factura.crear",
    "factura.anular",
    "egreso.registrar",
    "traslado.registrar",
    "traslado.revertir",
    "vendedor.crear",
    "vendedor.actualizar",
    "vendedor.asignar",
    "vendedor.quitar",
    "vendedor.eliminar",
    "vendedor.cambiar_nombre",
    "vendedor.registrar_fecha",
    "boleta.guardar",
    "boleta.limpiar",
    "config.guardar",
    "config.empresa",
    "config.comisiones",
    "rifa.nueva",
    "usuario.crear",
    "usuario.editar",
    "usuario.contrasena",
    "usuario.estado",
    "usuario.eliminar",
    "backup.exportar",
    "backup.importar",
]


def _recortar(valor: Any) -> Any:
    """Truncate long strings/lists so a single event stays small."""
    if isinstance(valor, str):
        return valor if len(valor) <= _MAX_STR else valor[:_MAX_STR] + "…"
    if isinstance(valor, (list, tuple)):
        recortado = [_recortar(v) for v in list(valor)[:_MAX_LIST]]
        if len(valor) > _MAX_LIST:
            recortado.append(f"…(+{len(valor) - _MAX_LIST})")
        return recortado
    if isinstance(valor, dict):
        return {k: _recortar(v) for k, v in list(valor.items())[:_MAX_LIST]}
    if isinstance(valor, (int, float, bool)) or valor is None:
        return valor
    if isinstance(valor, datetime):
        return valor
    return str(valor)


def _detalle_limpio(detalle: dict | None) -> dict:
    if not detalle:
        return {}
    return {str(k)[:100]: _recortar(v) for k, v in detalle.items()}


def _doc_id_seguro(doc_id: Any) -> Any:
    """Normalize doc_id to something MongoDB can index/query (int/str/list)."""
    if doc_id is None:
        return None
    if isinstance(doc_id, bool):
        return str(doc_id)
    if isinstance(doc_id, int):
        return doc_id
    if isinstance(doc_id, str):
        return doc_id[:100]
    if isinstance(doc_id, (list, tuple)):
        return [_doc_id_seguro(v) for v in list(doc_id)[:_MAX_LIST]]
    return str(doc_id)[:100]


def registrar(accion: str, coleccion: str | None = None, doc_id: Any = None, detalle: dict | None = None) -> None:
    """Append one audit event. Never raises (fail-silent by design).

    ``accion`` uses ``dominio.acción`` naming (e.g. ``pago.registrar``).
    ``doc_id`` is the primary affected id (int ticket/invoice id, ObjectId for
    users, or a list of ticket ids).
    """
    try:
        if auditoria is None:
            return
        if not accion:
            return
        usuario = "sistema"
        rol = ""
        ip = ""
        ruta = ""
        if has_request_context():
            user = current_user() or {}
            usuario = user.get("usuario") or user.get("username") or "sistema"
            rol = user.get("rol") or ""
            ip = request.headers.get("X-Real-IP") or request.remote_addr or ""
            ruta = (request.path or "")[:200]
        auditoria.insert_one(
            {
                "fecha": now_local(),
                "usuario": usuario,
                "rol": rol,
                "accion": accion[:100],
                "coleccion": (coleccion or "")[:100],
                "doc_id": _doc_id_seguro(doc_id),
                "detalle": _detalle_limpio(detalle),
                "ip": ip[:64],
                "ruta": ruta,
            }
        )
    except Exception as exc:
        logger.warning("No se pudo registrar auditoría (%s): %s", accion, exc)


def diff_dict(antes: Any, despues: Any, claves: list[str] | None = None) -> dict:
    """Return ``{campo: {"antes": ..., "después": ...}}`` for changed keys only.

    Accepts dicts (per-field diff) or any other values (whole-value diff,
    e.g. a list of commission tiers).
    """
    if not isinstance(antes, dict) or not isinstance(despues, dict):
        return {} if antes == despues else {"valor": {"antes": _recortar(antes), "después": _recortar(despues)}}
    campos = claves or sorted(set(antes) | set(despues))
    cambios = {}
    for campo in campos:
        a = antes.get(campo)
        d = despues.get(campo)
        if a != d:
            cambios[campo] = {"antes": _recortar(a), "después": _recortar(d)}
    return cambios


def _parse_fecha(valor: str, fin_del_dia: bool = False) -> datetime | None:
    """Parse a yyyy-mm-dd filter value into a datetime (local time)."""
    try:
        d = datetime.strptime(valor, "%Y-%m-%d").date()
    except ValueError, TypeError:
        return None
    limite = time(23, 59, 59, 999999) if fin_del_dia else time(0, 0, 0)
    return datetime.combine(d, limite)


def construir_query(args: Mapping[str, str]) -> tuple[dict, dict]:
    """Build the MongoDB query from request args. Returns (query, filtros_limpios)."""
    filtros = {
        "fecha_desde": (args.get("fecha_desde") or "").strip(),
        "fecha_hasta": (args.get("fecha_hasta") or "").strip(),
        "usuario": (args.get("usuario") or "").strip(),
        "accion": (args.get("accion") or "").strip(),
        "texto": (args.get("texto") or "").strip(),
    }
    query: dict = {}

    rango: dict = {}
    desde = _parse_fecha(filtros["fecha_desde"])
    hasta = _parse_fecha(filtros["fecha_hasta"], fin_del_dia=True)
    if desde:
        rango["$gte"] = desde
    if hasta:
        rango["$lte"] = hasta
    if rango:
        query["fecha"] = rango

    if filtros["usuario"]:
        query["usuario"] = {"$regex": f"^{re.escape(filtros['usuario'])}$", "$options": "i"}

    if filtros["accion"]:
        query["accion"] = filtros["accion"]

    if filtros["texto"]:
        texto = re.escape(filtros["texto"])
        or_clauses: list[dict] = [
            {"usuario": {"$regex": texto, "$options": "i"}},
            {"accion": {"$regex": texto, "$options": "i"}},
            {"ruta": {"$regex": texto, "$options": "i"}},
            {"coleccion": {"$regex": texto, "$options": "i"}},
        ]
        if filtros["texto"].isdigit():
            or_clauses.append({"doc_id": int(filtros["texto"])})
            or_clauses.append({"doc_id": filtros["texto"]})
        query["$or"] = or_clauses

    return query, filtros


def acciones_disponibles() -> list[str]:
    """Distinct actions present in the log, merged with the known list (stable order)."""
    vistas: set[str] = set()
    try:
        if auditoria is not None:
            vistas = {str(a) for a in auditoria.distinct("accion")}
    except Exception as exc:
        logger.warning("No se pudieron leer acciones de auditoría: %s", exc)
    conocidas = [a for a in ACCIONES_CONOCIDAS if a in vistas]
    extras = sorted(vistas - set(ACCIONES_CONOCIDAS))
    return [*conocidas, *extras]


def usuarios_disponibles() -> list[str]:
    """Distinct users present in the log (for the filter select)."""
    try:
        if auditoria is None:
            return []
        return sorted(str(u) for u in auditoria.distinct("usuario"))
    except Exception as exc:
        logger.warning("No se pudieron leer usuarios de auditoría: %s", exc)
        return []


def _page_url(page: int, filtros: dict, limite: int) -> str:
    params = {k: v for k, v in filtros.items() if v}
    params["page"] = page
    params["limite"] = limite
    return url_for("auditoria_list", **params)


def register_routes(app: Flask) -> None:
    """Register the audit log browse route (admin only)."""

    @app.route("/auditoria")
    @role_required("admin")
    def auditoria_list() -> str | Response:
        """Browse audit events with filters and pagination."""
        require_collections()
        query, filtros = construir_query(request.args)

        try:
            limite = int(request.args.get("limite") or PAGE_DEFAULT)
        except ValueError, TypeError:
            limite = PAGE_DEFAULT
        if limite <= 0 or limite > PAGE_MAX:
            limite = PAGE_DEFAULT
        try:
            page = max(1, int(request.args.get("page") or 1))
        except ValueError, TypeError:
            page = 1

        total = 0
        total_pages = 1
        eventos: list[dict] = []
        error = None
        try:
            if auditoria is None:
                raise RuntimeError("No hay conexión activa a MongoDB.")
            total = auditoria.count_documents(query)
            total_pages = max(1, (total + limite - 1) // limite)
            if page > total_pages:
                page = total_pages
            eventos = list(auditoria.find(query).sort("fecha", -1).skip((page - 1) * limite).limit(limite))
        except Exception as exc:
            logger.warning("No se pudo consultar la auditoría: %s", exc)
            error = "No se pudo consultar el registro de auditoría."
            total_pages = 1

        has_filters = any(filtros.values())

        return render_template(
            "auditoria.html",
            eventos=eventos,
            total=total,
            page=page,
            total_pages=total_pages,
            limite=limite,
            filtros=filtros,
            has_filters=has_filters,
            prev_url=_page_url(page - 1, filtros, limite) if page > 1 else None,
            next_url=_page_url(page + 1, filtros, limite) if page < total_pages else None,
            limpiar_url=url_for("auditoria_list"),
            acciones=acciones_disponibles(),
            usuarios=usuarios_disponibles(),
            error=error,
        )
