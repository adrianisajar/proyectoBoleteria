"""Tests de la verificación de respaldos (scripts/backup.py).

Cubre: creación con conteos, verificación (CRC + conteos), detección de
corrupción/conteos distintos/ZIP inseguro, rotación y los exit codes del CLI
(0 = OK, 1 = respaldo inválido, 2 = verificación fallida tras crear).
"""

import importlib.util
import os
import sys
import zipfile
from pathlib import Path

import pytest
from bson import json_util

# Carga scripts/backup.py como módulo (scripts/ no es un paquete).
_SPEC = importlib.util.spec_from_file_location("backup_script", Path(__file__).resolve().parents[1] / "scripts" / "backup.py")
bk = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(bk)


@pytest.fixture()
def dest(tmp_path):
    d = tmp_path / "respaldos"
    d.mkdir()
    return str(d)


# ── crear_respaldo ──────────────────────────────────────────────


def test_crear_respaldo_conteos_contra_la_base(dest):
    path, total, conteos = bk.crear_respaldo(dest)

    assert os.path.isfile(path)
    assert conteos["boletas"] == 500  # siembra de conftest
    assert conteos["usuarios"] == 2
    assert total == sum(conteos.values())
    assert set(conteos) == {name for name, _ in bk.COLECCIONES}


# ── verificar_respaldo ──────────────────────────────────────────


def test_verificar_respaldo_ok(dest):
    path, _total, conteos = bk.crear_respaldo(dest)
    encontrados = bk.verificar_respaldo(path, conteos)
    assert encontrados == conteos


def test_verificar_sin_esperado_tambien_pasa(dest):
    path, _total, _conteos = bk.crear_respaldo(dest)
    assert bk.verificar_respaldo(path) is not None


def test_verificar_detecta_conteo_distinto(dest):
    path, _total, conteos = bk.crear_respaldo(dest)
    falsificado = {**conteos, "boletas": conteos["boletas"] + 7}
    with pytest.raises(ValueError, match="Conteos distintos"):
        bk.verificar_respaldo(path, falsificado)


def test_verificar_detecta_zip_corrupto(dest):
    path, _total, conteos = bk.crear_respaldo(dest)
    corrupto = os.path.join(dest, "backup_corrupto.zip")
    with open(path, "rb") as f:
        datos = bytearray(f.read())
    datos[len(datos) // 2] ^= 0xFF  # daña el stream comprimido
    with open(corrupto, "wb") as f:
        f.write(datos)

    with pytest.raises((ValueError, zipfile.BadZipFile)):
        bk.verificar_respaldo(corrupto, conteos)


def test_verificar_archivo_inexistente_falla(dest):
    with pytest.raises(ValueError, match="no encontrado"):
        bk.verificar_respaldo(os.path.join(dest, "no_existe.zip"))


def test_verificar_rechaza_zip_con_ruta_insegura(dest):
    malicioso = os.path.join(dest, "backup_traversal.zip")
    with zipfile.ZipFile(malicioso, "w") as zf:
        zf.writestr("../evil.txt", "x")
        zf.writestr("backup.json", json_util.dumps({name: [] for name, _ in bk.COLECCIONES}))

    with pytest.raises(ValueError, match="ruta insegura"):
        bk.verificar_respaldo(malicioso)


def test_verificar_rechaza_colecciones_desconocidas(dest):
    raro = os.path.join(dest, "backup_raro.zip")
    with zipfile.ZipFile(raro, "w") as zf:
        zf.writestr("backup.json", json_util.dumps({"coleccion_rara": []}))

    with pytest.raises(ValueError, match="desconocidas"):
        bk.verificar_respaldo(raro)


# ── limpiar_respaldos (rotación) ────────────────────────────────


def test_limpieza_conserva_los_mas_nuevos(dest):
    for nombre in ("backup_20200101_000000.zip", "backup_20210101_000000.zip", "backup_20220101_000000.zip"):
        Path(dest, nombre).write_bytes(b"")
    Path(dest, "otro_archivo.txt").write_text("no me toques")

    removidos = bk.limpiar_respaldos(dest, keep=2)

    quedan = sorted(os.listdir(dest))
    assert len(removidos) == 1
    assert removidos[0].endswith("backup_20200101_000000.zip")
    assert quedan == ["backup_20210101_000000.zip", "backup_20220101_000000.zip", "otro_archivo.txt"]


# ── CLI (main) ──────────────────────────────────────────────────


def test_cli_verify_zip_valido_devuelve_0(dest, monkeypatch, capsys):
    path, _t, _c = bk.crear_respaldo(dest)
    monkeypatch.setattr(sys, "argv", ["backup.py", "--verify", path])

    assert bk.main() == 0
    assert "verificado" in capsys.readouterr().out


def test_cli_verify_zip_corrupto_devuelve_1(dest, monkeypatch):
    corrupto = os.path.join(dest, "backup_corrupto.zip")
    Path(corrupto).write_bytes(b"no soy un zip")

    monkeypatch.setattr(sys, "argv", ["backup.py", "--verify", corrupto])
    assert bk.main() == 1


def test_cli_crea_y_verifica_devuelve_0(dest, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["backup.py", "--dest", dest, "--keep", "5", "--quiet"])

    assert bk.main() == 0
    assert any(f.startswith("backup_") and f.endswith(".zip") for f in os.listdir(dest))


def test_cli_falla_con_exit_2_si_verificacion_no_pasa(dest, monkeypatch):
    def _boom(path, conteos_esperados=None):
        raise ValueError("Conteos distintos (simulado)")

    monkeypatch.setattr(bk, "verificar_respaldo", _boom)
    monkeypatch.setattr(sys, "argv", ["backup.py", "--dest", dest, "--quiet"])

    assert bk.main() == 2
