"""Extracción de datos desde el PDF oficial de la factura de ESSA."""
from __future__ import annotations

import io
import re
from datetime import datetime

from pypdf import PdfReader

_MESES = {
    "ENE": 1, "FEB": 2, "MAR": 3, "ABR": 4, "MAY": 5, "JUN": 6,
    "JUL": 7, "AGO": 8, "SEP": 9, "OCT": 10, "NOV": 11, "DIC": 12,
}


class PDFError(Exception):
    """No se pudo descargar o leer el PDF de la factura."""


def extraer_texto_pdf(pdf: bytes) -> str:
    try:
        reader = PdfReader(io.BytesIO(pdf))
        return "\n".join((page.extract_text() or "") for page in reader.pages)
    except Exception as exc:  # pypdf lanza varios tipos de error
        raise PDFError(f"No se pudo leer el PDF: {exc}") from exc


def _money_int(value: str | None) -> int | None:
    if not value:
        return None
    negativo = "-" in value
    digitos = re.sub(r"[^\d]", "", value)
    if not digitos:
        return None
    numero = int(digitos)
    return -numero if negativo else numero


def _fecha_ddmmyyyy(value: str | None) -> str | None:
    if not value:
        return None
    m = re.match(r"^(\d{1,2})/([A-Za-zÁÉÍÓÚ]{3})/(\d{4})$", value.strip())
    if not m:
        return None
    mes = _MESES.get(m.group(2).upper())
    if not mes:
        return None
    try:
        return datetime(int(m.group(3)), mes, int(m.group(1))).date().isoformat()
    except ValueError:
        return None


def _fecha_hora(value: str | None) -> str | None:
    if not value:
        return None
    m = re.match(r"^(\d{4}-\d{2}-\d{2})\s+(\d{2}:\d{2}:\d{2})$", value.strip())
    return f"{m.group(1)}T{m.group(2)}" if m else None


def _buscar(texto: str, patron: str, grupo: int = 1) -> str | None:
    m = re.search(patron, texto, re.IGNORECASE | re.MULTILINE)
    return m.group(grupo).strip() if m else None


def _direccion_y_ubicacion(texto: str) -> tuple[str | None, str | None, str | None]:
    lineas = [linea.strip() for linea in texto.splitlines()]
    indice = next(
        (i for i, linea in enumerate(lineas) if re.match(r"Documento N[°º]", linea, re.I)),
        None,
    )
    if indice is None:
        return None, None, None

    partes: list[str] = []
    for linea in lineas[indice + 1:]:
        if re.match(r"(Ruta:|Entidad:|Tel:)", linea, re.I):
            break
        if linea:
            partes.append(linea)

    municipio = departamento = None
    if partes and "," in partes[-1]:
        municipio, departamento = [x.strip() for x in partes[-1].split(",", 1)]
        partes = partes[:-1]
    return (" ".join(partes) or None), municipio, departamento


def parse_pdf_text(texto: str) -> dict:
    """Convierte el texto del PDF en campos estructurados (None si no aplica)."""
    direccion, municipio, departamento = _direccion_y_ubicacion(texto)
    periodo = re.search(
        r"De:\s*(\d{1,2}/[A-Za-z]{3}/\d{4})\s+a:\s*(\d{1,2}/[A-Za-z]{3}/\d{4})",
        texto,
        re.I,
    )
    tarifa_iap = _buscar(texto, r"Tarifa impuesto alumbrado público \(IAP\)\s*([\d.,]+)%")
    return {
        "cliente": _buscar(texto, r"^Cliente:\s*(.+)$"),
        "documento": _buscar(texto, r"Documento N[°º]:\s*([A-Za-z0-9.\-]+)"),
        "direccion": direccion,
        "municipio": municipio,
        "departamento": departamento,
        "telefono": _buscar(texto, r"^Tel:\s*(.+)$"),
        "estrato": _money_int(_buscar(texto, r"Estrato/Nivel:\s*(\d+)")),
        "clase_usuario": _buscar(texto, r"Clase de usuario:\s*(.+?)\s+Consumo:"),
        "ciclo": _buscar(texto, r"Ciclo:\s*(.+?)\s+Cuentas"),
        "ruta": _buscar(texto, r"Ruta:\s*(\d[\d \-]+)"),
        "numero_medidor": _buscar(texto, r"^Número:\s*(\d+)"),
        "marca_medidor": _buscar(texto, r"^Marca:\s*(\S+)"),
        "tipo_medidor": _buscar(texto, r"^Tipo:\s*(\S+)"),
        "consumo_kwh": _money_int(_buscar(texto, r"Clase de usuario:.*?Consumo:\s*(\d+)")),
        "consumo_promedio_kwh": _money_int(
            _buscar(texto, r"Consumo mensual promedio:\s*(\d+)")
        ),
        "periodo_desde": _fecha_ddmmyyyy(periodo.group(1)) if periodo else None,
        "periodo_hasta": _fecha_ddmmyyyy(periodo.group(2)) if periodo else None,
        "periodo_texto": periodo.group(0) if periodo else None,
        "fecha_ultimo_pago": _fecha_ddmmyyyy(
            _buscar(texto, r"Fecha último pago:\s*(\d{1,2}/[A-Za-z]{3}/\d{4})")
        ),
        "valor_ultimo_pago": _money_int(
            _buscar(texto, r"Valor del último pago:\s*\$?\s*([\d.,]+)")
        ),
        "suspension_desde": _fecha_ddmmyyyy(
            _buscar(texto, r"Suspensión desde:\s*(\d{1,2}/[A-Za-z]{3}/\d{4})")
        ),
        "fecha_generacion": _fecha_hora(
            _buscar(texto, r"Fecha y hora de Generación:\s*(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})")
        ),
        "fecha_expedicion": _fecha_hora(
            _buscar(texto, r"Fecha y hora de Expedición:\s*(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})")
        ),
        "saldo_anterior": _money_int(_buscar(texto, r"Saldo anterior\s*\$\s*([\d.,]+)")),
        "consumo_activa": _money_int(_buscar(texto, r"Consumo Activa\s*\$\s*([\d.,]+)")),
        "subsidio": _money_int(_buscar(texto, r"Subsidio\s*\$\s*(-?[\d.,]+)")),
        "intereses_mes": _money_int(_buscar(texto, r"Intereses Mes\s*\$\s*([\d.,]+)")),
        "base_gravable_ap": _money_int(_buscar(texto, r"Base gravable\s*\$\s*([\d.,]+)")),
        "tarifa_iap": float(tarifa_iap.replace(",", ".")) if tarifa_iap else None,
        "impuesto_alumbrado_publico": _money_int(
            _buscar(texto, r"Impuesto municipal alumbrado público\s*\$\s*([\d.,]+)")
        ),
        "cude": _buscar(texto, r"CUDE:\s*([0-9a-fA-F]+)"),
    }
