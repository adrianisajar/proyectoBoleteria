from motores.ticket_service import estado_para_total
from motores.validacion import parse_boletas_detailed, parse_int_filter, parse_money, sanitizar_texto, ticket_number_query
from motores.vendor_service import calc_comision_por_boleta


def test_sanitizar_texto_numbers():
    assert sanitizar_texto("70.000 abc", "numbers") == "70000"
    assert sanitizar_texto("", "numbers") == ""


def test_sanitizar_texto_name():
    assert sanitizar_texto("JUAN PÉREZ #1", "name") == "JUAN PÉREZ"
    assert sanitizar_texto("O'HARA-SMITH", "name") == "O'HARA-SMITH"


def test_sanitizar_texto_address():
    assert sanitizar_texto("CRA 5 #2-30, EDIF. A", "address") == "CRA 5 #2-30, EDIF. A"
    assert sanitizar_texto("Avenida<>{}", "address") == "Avenida"


def test_sanitizar_texto_titulo():
    assert sanitizar_texto("Rifa 2026 - 'Gran' (premio) & extra", "titulo") == "Rifa 2026 - 'Gran' (premio) & extra"
    assert sanitizar_texto("a/b?c*d", "titulo") == "abcd"


def test_sanitizar_texto_referencia():
    assert sanitizar_texto("TRF-2026_01.PDF", "referencia") == "TRF-2026_01.PDF"
    assert sanitizar_texto("ref@#€", "referencia") == "ref"


def test_sanitizar_texto_max_len_y_none():
    assert sanitizar_texto("123456789", "numbers", max_len=4) == "1234"
    assert sanitizar_texto(None, "numbers") == ""
    assert sanitizar_texto("  hola  ", "name") == "hola"


def test_parse_money():
    assert parse_money("1.500") == 1500
    assert parse_money("$ 70.000") == 70000
    assert parse_money("") == 0
    assert parse_money(None) == 0


def test_parse_boletas_detailed():
    nums, invalid, oor, dups = parse_boletas_detailed("0001, 0002, 0001, abc, 10000")
    assert nums == [1, 2]
    assert invalid == ["abc"]
    assert oor == ["10000"]
    assert dups == [1]


def test_ticket_number_query_exact():
    num, exact = ticket_number_query("0042", [])
    assert num == 42
    assert exact is True


def test_ticket_number_query_partial():
    query, exact = ticket_number_query("42", [])
    assert exact is False
    assert isinstance(query, dict)
    assert "$in" in query
    matches = query["$in"]
    assert 42 in matches  # 0042: termina en 42
    assert 4200 in matches  # 4200: comienza en 42
    assert 1425 in matches  # 1425: 42 en el medio
    assert 9942 in matches  # 9942: termina en 42
    assert 50 not in matches
    assert 4300 not in matches


def test_ticket_number_query_no_digits():
    errors = []
    num, exact = ticket_number_query("abc", errors)
    assert num is None
    assert exact is False
    assert errors


def test_parse_int_filter():
    errors = []
    assert parse_int_filter("", "x", errors) is None
    assert parse_int_filter("42", "x", errors, 0, 100) == 42
    parse_int_filter("150", "x", errors, 0, 100)
    assert errors


def test_estado_para_total():
    assert estado_para_total(70000, 70000) == "pagada"
    assert estado_para_total(30000, 70000) == "abonando"
    # Sin cliente y sin vendedor real = disponible
    assert estado_para_total(0, 70000, vendedor_id="LOCAL") == "disponible"
    assert estado_para_total(0, 70000) == "disponible"
    # Con vendedor real sin cliente = asignada
    assert estado_para_total(0, 70000, vendedor_id="V1") == "asignada"
    # Con cliente y sin pagos:
    #   vendedor real → asignada (comprador tiene vendedor asignado)
    assert estado_para_total(0, 70000, vendedor_id="V1", cliente_nombre="Juan") == "asignada"
    #   vendedor LOCAL o vacío → separada (reserva local)
    assert estado_para_total(0, 70000, cliente_nombre="Juan") == "separada"
    assert estado_para_total(0, 70000, vendedor_id="LOCAL", cliente_nombre="Juan") == "separada"


def test_calc_comision_por_boleta():
    tiers = [{"min": 0, "valor": 0}, {"min": 10, "valor": 10000}, {"min": 21, "valor": 15000}, {"min": 51, "valor": 20000}]
    assert calc_comision_por_boleta(5, tiers) == 0
    assert calc_comision_por_boleta(10, tiers) == 10000
    assert calc_comision_por_boleta(30, tiers) == 15000
    assert calc_comision_por_boleta(60, tiers) == 20000
