import hashlib
import hmac

from app import app as flask_app
from database import auditoria as auditoria_col
from database import boletas, facturas
from motores import auditoria as auditoria_mod


def _post_factura(client, boleta="0010", monto="70000", nombre="JUAN PEREZ"):
    return client.post(
        "/facturas/nueva/cliente",
        data={
            "nombre": nombre,
            "telefono": "3001234567",
            "direccion": "CRA 1",
            "fecha": "2026-07-30",
            "boleta[]": [boleta],
            "monto[]": [monto],
            "metodo[]": ["efectivo"],
            "referencia[]": [""],
            "banco[]": [""],
        },
    )


def _eventos(accion=None):
    query = {"accion": accion} if accion else {}
    return list(auditoria_col.find(query))


def test_abono_registra_evento_de_auditoria(client):
    resp = _post_factura(client)
    assert resp.status_code == 302

    pagos = _eventos("pago.registrar")
    assert len(pagos) == 1
    ev = pagos[0]
    assert ev["usuario"] == "admin"
    assert ev["rol"] == "admin"
    assert ev["coleccion"] == "boletas"
    assert ev["doc_id"] == [10]
    assert ev["detalle"]["valor_abono"] == 70000
    assert ev["detalle"]["metodo"] == "efectivo"
    assert ev["detalle"]["factura_id"] is not None
    assert ev["fecha"] is not None
    assert ev["ruta"] == "/facturas/nueva/cliente"
    assert ev["ip"]


def test_factura_cliente_registra_evento_de_creacion(client):
    _post_factura(client)
    creaciones = _eventos("factura.crear")
    assert len(creaciones) == 1
    ev = creaciones[0]
    assert ev["coleccion"] == "facturas"
    assert ev["doc_id"] == facturas.find_one({"tipo": "cliente"})["_id"]
    assert ev["detalle"]["tipo"] == "cliente"
    assert ev["detalle"]["valor_total"] == 70000
    assert ev["detalle"]["boletas"] == [10]


def test_anular_factura_registra_evento_con_motivo(client):
    _post_factura(client)
    f = facturas.find_one({"tipo": "cliente"})
    fid = f["_id"]
    h = hmac.new(flask_app.secret_key.encode(), f"{fid}:False".encode(), hashlib.sha256).hexdigest()[:16]
    resp = client.post(f"/facturas/{fid}/anular", data={"motivo": "Error de digitacion", "anulacion_hash": h})
    assert resp.status_code == 302

    anulaciones = _eventos("factura.anular")
    assert len(anulaciones) == 1
    ev = anulaciones[0]
    assert ev["doc_id"] == fid
    assert ev["detalle"]["motivo"] == "Error de digitacion"
    assert ev["detalle"]["usuario_anulacion"] == "admin"


def test_guardar_config_registra_diff(client):
    from database import rifas as rifas_col
    from motores.cache import invalidate_config_cache, invalidate_dashboard_cache

    original = dict(rifas_col.find_one({"estado": "activa"}) or {})
    resp = client.post(
        "/configuracion",
        data={
            "action": "guardar_config",
            "valor_boleta": "80000",
            "nombre_rifa": "Rifa Nueva",
            "cantidad_boletas": "5000",
            "clave_admin": "admin-test",
        },
    )
    assert resp.status_code == 302

    eventos = _eventos("config.guardar")
    assert len(eventos) == 1
    cambios = eventos[0]["detalle"]["cambios"]
    assert cambios["valor_boleta"]["antes"] == 70000
    assert cambios["valor_boleta"]["después"] == 80000
    assert cambios["nombre"]["después"] == "Rifa Nueva"

    # Restaura la rifa para no contaminar los demás tests (la siembra es por sesión).
    rifas_col.update_one(
        {"_id": original["_id"]},
        {"$set": {"nombre": original["nombre"], "valor_boleta": original["valor_boleta"], "cantidad_boletas": original["cantidad_boletas"]}},
    )
    invalidate_config_cache()
    invalidate_dashboard_cache()


def test_boleta_guardar_registra_evento(client):
    resp = client.post(
        "/boletas/0050/guardar",
        data={"nombre": "MARIA LOPEZ", "telefono": "3009998887", "direccion": "CRA 2", "vendedor_id": ""},
    )
    assert resp.status_code == 302

    eventos = _eventos("boleta.guardar")
    assert len(eventos) == 1
    assert eventos[0]["doc_id"] == 50
    assert eventos[0]["detalle"]["cliente"] == "MARIA LOPEZ"


def test_vendedor_asignar_registra_evento(client):
    from database import vendedores as vendedores_col

    client.post("/vendedores", data={"operacion": "guardar", "vendedor_id": "", "nombre": "PEDRO"})
    vendedor_id = vendedores_col.find_one({"nombre": "PEDRO"})["_id"]

    resp = client.post(
        "/vendedores",
        data={"operacion": "asignar", "vendedor_id": vendedor_id, "boletas": "0001, 0002"},
    )
    assert resp.status_code == 302

    eventos = _eventos("vendedor.asignar")
    assert len(eventos) == 1
    assert eventos[0]["detalle"]["vendedor_id"] == vendedor_id
    assert eventos[0]["detalle"]["cantidad"] == 2
    assert sorted(eventos[0]["doc_id"]) == [1, 2]


def test_cajero_no_puede_ver_auditoria(client_caja):
    resp = client_caja.get("/auditoria")
    assert resp.status_code == 403


def test_anonimo_es_redirigido_a_login(client_anon):
    resp = client_anon.get("/auditoria")
    assert resp.status_code == 302
    assert "/login" in resp.headers["Location"]


def test_pagina_auditoria_se_renderiza(client):
    _post_factura(client)
    resp = client.get("/auditoria")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "Auditoría" in html
    assert "pago.registrar" in html


def test_filtro_por_accion(client):
    _post_factura(client)
    resp = client.get("/auditoria", query_string={"accion": "factura.crear"})
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    # El filtro limita los eventos a la tabla: 1 sola coincidencia.
    assert "1 coincidencia(s)" in html
    assert 'value="factura.crear" selected' in html
    # Y no se muestra el evento de pago en la tabla.
    assert 'badge text-bg-light border ticket-number">pago.registrar</span>' not in html


def test_filtro_por_texto_numerico_encuentra_boleta(client):
    _post_factura(client, boleta="0042", monto="70000")
    resp = client.get("/auditoria", query_string={"texto": "42"})
    assert resp.status_code == 200
    assert "pago.registrar" in resp.get_data(as_text=True)


def test_falla_de_auditoria_no_rompe_el_pago(client, monkeypatch):
    """Un fallo al escribir el evento NO debe impedir registrar el pago."""

    class _Boom:
        def insert_one(self, *args, **kwargs):
            raise RuntimeError("auditoria caida")

        def distinct(self, *args, **kwargs):
            raise RuntimeError("auditoria caida")

        def count_documents(self, *args, **kwargs):
            raise RuntimeError("auditoria caida")

        def find(self, *args, **kwargs):
            raise RuntimeError("auditoria caida")

    monkeypatch.setattr(auditoria_mod, "auditoria", _Boom())

    resp = _post_factura(client)
    assert resp.status_code == 302
    # El pago SÍ quedó registrado pese al fallo de auditoría.
    b = boletas.find_one({"_id": 10})
    assert b["total_abonado"] == 70000
    assert b["estado"] == "pagada"
    assert facturas.find_one({"tipo": "cliente"}) is not None
    # Y la página no revienta tampoco.
    assert client.get("/auditoria").status_code == 200


def test_no_registra_password_de_usuario(client):
    resp = client.post(
        "/usuarios/crear",
        data={"nombre": "NUEVO USUARIO", "usuario": "nuevo1", "password": "secreta123", "rol": "cajero"},
    )
    assert resp.status_code == 302

    eventos = _eventos("usuario.crear")
    assert len(eventos) == 1
    crudo = str(eventos[0])
    assert "secreta123" not in crudo
    assert "password" not in crudo.lower()
    assert "password_hash" not in crudo
    assert eventos[0]["detalle"]["rol"] == "cajero"


def test_eventos_no_se_mezclan_entre_tests(client):
    """Valida el aislamiento: cada test empieza con la auditoría vacía."""
    assert auditoria_col.count_documents({}) == 0
    _post_factura(client)
    assert auditoria_col.count_documents({}) >= 2


def test_indice_de_auditoria_creado():
    from optimizar_db import REQUIRED_INDEXES, verificar_indices

    entradas = REQUIRED_INDEXES["auditoria"]
    nombres = {e[1] for e in entradas}
    assert "auditoria_fecha_-1" in nombres
    assert "auditoria_usuario_1_accion_1" in nombres

    # Crear los índices faltantes (idempotente) y verificar que existen.
    verificar_indices(crear=True)
    existentes = {doc["name"] for doc in auditoria_col.list_indexes()}
    assert nombres <= existentes


def test_conteo_de_eventos_consistente(client):
    _post_factura(client)
    resp = client.get("/auditoria")
    html = resp.get_data(as_text=True)
    total = auditoria_col.count_documents({})
    assert f"{total} coincidencia(s)" in html
