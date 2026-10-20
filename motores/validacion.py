import re
from collections import Counter

from motores.constants import BOLETA_MAX, BOLETA_MIN

TEXT_SANITIZERS: dict[str, str] = {
    "numbers": r"[^0-9]",
    "name": r"[^A-Za-z\u00c1\u00c9\u00cd\u00d3\u00da\u00dc\u00d1\u00e1\u00e9\u00ed\u00f3\u00fa\u00fc\u00f1 .'\-]",
    "address": r"[^A-Za-z\u00c1\u00c9\u00cd\u00d3\u00da\u00dc\u00d1\u00e1\u00e9\u00ed\u00f3\u00fa\u00fc\u00f10-9 .,#/\-]",
    "titulo": r"[^A-Za-z\u00c1\u00c9\u00cd\u00d3\u00da\u00dc\u00d1\u00e1\u00e9\u00ed\u00f3\u00fa\u00fc\u00f10-9 .,'&\-()]",
    "referencia": r"[^A-Za-z0-9_\-./]",
}


def sanitizar_texto(value: str | None, modo: str = "numbers", max_len: int | None = None) -> str:
    """Strip characters not allowed by the given mode (mirrors frontend data-validation)."""
    pattern = TEXT_SANITIZERS.get(modo)
    if pattern is not None:
        value = re.sub(pattern, "", value or "")
    if max_len is not None:
        value = (value or "")[:max_len]
    return (value or "").strip()


def es_boleta_completa(token: str) -> bool:
    """True if token is a complete boleta number (exactly 4 digits within 0000-9999)."""
    return len(token) == 4 and token.isdecimal() and BOLETA_MIN <= int(token) <= BOLETA_MAX


def boletas_incompletas(raw_numbers: str) -> list[str]:
    """Return digit tokens shorter than 4 chars (incomplete boleta numbers)."""
    parts = [part for part in re.split(r"[\s,;]+", (raw_numbers or "").strip()) if part]
    return [part for part in parts if part.isdecimal() and len(part) < 4]


def parse_int_filter(value: str, field_name: str, errors: list, min_value: int | None = None, max_value: int | None = None) -> int | None:
    """Parse an integer filter value, appending validation errors as needed."""
    if value == "":
        return None

    if not value.isdecimal():
        errors.append(f"{field_name} debe ser num\u00e9rico.")
        return None

    number = int(value)
    if min_value is not None and number < min_value:
        errors.append(f"{field_name} debe ser mayor o igual a {min_value}.")
    if max_value is not None and number > max_value:
        errors.append(f"{field_name} debe ser menor o igual a {max_value}.")
    return number


def ticket_number_query(value: str, errors: list) -> tuple[int | dict, bool]:
    """Build a ticket query from a 1-4 digit input: exact id, or $in of any position.

    Partial input (1-3 digits) matches the digits anywhere in the zero-padded
    4-digit number (starts, middle or ends): "42" → 0042, 0420, 1425, 4200, 9942...
    """
    raw_value = (value or "").strip()
    if raw_value == "":
        return None, False

    if not raw_value.isdecimal():
        errors.append("El n\u00famero de boleta debe contener solo d\u00edgitos.")
        return None, False

    if len(raw_value) > 4:
        errors.append("El n\u00famero de boleta debe tener m\u00e1ximo 4 d\u00edgitos.")
        return None, False

    if len(raw_value) == 4:
        number = int(raw_value)
        if number < BOLETA_MIN or number > BOLETA_MAX:
            errors.append("El n\u00famero debe estar entre 0000 y 9999.")
            return None, False
        return number, True

    matches = [number for number in range(BOLETA_MIN, BOLETA_MAX + 1) if raw_value in f"{number:04d}"]
    if not matches:
        errors.append("No hay boletas que contengan esos d\u00edgitos.")
        return None, False

    return {"$in": matches}, False


def parse_money(value: str | int | None) -> int:
    """Extract integer amount from text, ignoring currency symbols and separators.

    Preserves the sign so negative input arrives as a negative number (callers
    reject ``<= 0``); previously "-5000" parsed as 5000 and was accepted.
    """
    if isinstance(value, int):
        return value
    if value is None:
        return 0
    text = str(value).strip()
    negative = text.startswith(("-", "\u2212"))
    cleaned = re.sub(r"[^\d]", "", text)
    if not cleaned:
        return 0
    amount = int(cleaned)
    return -amount if negative else amount


def parse_boletas_detailed(raw_numbers: str) -> tuple[list[int], list[str], list[str], list[int]]:
    """Parse a raw ticket list into (unique_ids, invalid, out_of_range, duplicates)."""
    parts = [part for part in re.split(r"[\s,;]+", (raw_numbers or "").strip()) if part]
    invalid = [part for part in parts if not part.isdecimal()]
    numbers = []
    out_of_range = []

    for part in parts:
        if not part.isdecimal():
            continue
        number = int(part)
        if number < BOLETA_MIN or number > BOLETA_MAX:
            out_of_range.append(part)
            continue
        numbers.append(number)

    counts = Counter(numbers)
    duplicates = sorted(number for number, count in counts.items() if count > 1)
    unique_numbers = list(dict.fromkeys(numbers))

    return unique_numbers, invalid, out_of_range, duplicates


def parse_boletas(raw_numbers: str) -> tuple[list[int], list[str], list[str]]:
    """Parse a raw ticket list into (unique_ids, invalid, out_of_range)."""
    boleta_ids, invalid, out_of_range, _duplicates = parse_boletas_detailed(raw_numbers)
    return boleta_ids, invalid, out_of_range


def safe_error_message(exc: Exception) -> str:
    """Return a user-safe error message from an exception, hiding DB internals."""
    type_name = type(exc).__name__
    if type_name in ("ConnectionFailure", "ServerSelectionTimeoutError"):
        return "Error de conexión a la base de datos. Intente de nuevo."
    if type_name == "DuplicateKeyError":
        return "Ya existe un registro con esos datos."
    if type_name == "TimeoutError":
        return "La operación tardó demasiado. Intente de nuevo."
    return "Ocurrió un error inesperado. Intente de nuevo."
