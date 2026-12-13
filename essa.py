"""
Cliente no oficial para consultar la factura de ESSA (Grupo EPM).

Flujo real del sitio (ASP.NET WebForms):
  1. GET de la página -> trae __VIEWSTATE + URL del captcha de la pestaña "Consulta saldo".
  2. GET del captcha -> imagen JPEG de 6 caracteres.
  3. OCR local con ddddocr.
  4. POST del formulario con cuenta + captcha.
     - Si el captcha falla, la respuesta trae un captcha nuevo: se reintenta.
     - Si acierta, la respuesta trae los datos de la factura.
"""
from __future__ import annotations

import html
import logging
import re
import threading
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Any

import ddddocr
import requests

from .pdf import PDFError, extraer_texto_pdf, parse_pdf_text

LOGGER = logging.getLogger("essa")

BASE_URL = (
    "https://www.essa.com.co/site/mi-factura/"
    "consulta-y-descarga-tu-factura/consulta-tu-factura"
)
PDF_URL = "https://adminessa.cadenaportalgestion.com/PDF/Show"
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)
SALDO = "dnn$ctr12301$View$ctl00$ctl01$ctr7029$ConsultarSaldo$"

_MESES = {
    "ENE": 1, "FEB": 2, "MAR": 3, "ABR": 4, "MAY": 5, "JUN": 6,
    "JUL": 7, "AGO": 8, "SEP": 9, "OCT": 10, "NOV": 11, "DIC": 12,
}


class ESSAError(Exception):
    """Error base del cliente ESSA."""


class CuentaNoEncontrada(ESSAError):
    """La cuenta no existe o no tiene factura consultable."""


class CaptchaNoResuelto(ESSAError):
    """No se pudo superar el captcha tras varios intentos."""


class ESSAUnavailable(ESSAError):
    """El sitio de ESSA no respondió correctamente."""


@dataclass(frozen=True)
class Factura:
    cuenta: str
    referente_pago: str | None = None
    numero_factura: str | None = None
    valor_total: int | None = None
    valor_total_texto: str | None = None
    fecha_vencimiento: str | None = None
    fecha_vencimiento_iso: str | None = None
    deuda_diferir: int | None = None
    fecha_recargo: str | None = None

    # Datos del PDF oficial
    cliente: str | None = None
    documento: str | None = None
    direccion: str | None = None
    municipio: str | None = None
    departamento: str | None = None
    telefono: str | None = None
    estrato: int | None = None
    clase_usuario: str | None = None
    ciclo: str | None = None
    ruta: str | None = None
    numero_medidor: str | None = None
    marca_medidor: str | None = None
    tipo_medidor: str | None = None
    consumo_kwh: int | None = None
    consumo_promedio_kwh: int | None = None
    periodo_desde: str | None = None
    periodo_hasta: str | None = None
    periodo_texto: str | None = None
    fecha_ultimo_pago: str | None = None
    valor_ultimo_pago: int | None = None
    suspension_desde: str | None = None
    fecha_generacion: str | None = None
    fecha_expedicion: str | None = None
    saldo_anterior: int | None = None
    consumo_activa: int | None = None
    subsidio: int | None = None
    intereses_mes: int | None = None
    base_gravable_ap: int | None = None
    tarifa_iap: float | None = None
    impuesto_alumbrado_publico: int | None = None
    cude: str | None = None
    pdf_disponible: bool = False
    pdf: bytes | None = field(default=None, repr=False, compare=False)

    consultado_en: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds")
    )

    @property
    def pdf_url(self) -> str | None:
        if not self.numero_factura:
            return None
        return f"{PDF_URL}?Id={self.numero_factura}"

    def as_dict(self) -> dict[str, Any]:
        return {
            "cuenta": self.cuenta,
            "referente_pago": self.referente_pago,
            "numero_factura": self.numero_factura,
            "valor_total": self.valor_total,
            "valor_total_texto": self.valor_total_texto,
            "fecha_vencimiento": self.fecha_vencimiento,
            "fecha_vencimiento_iso": self.fecha_vencimiento_iso,
            "deuda_diferir": self.deuda_diferir,
            "fecha_recargo": self.fecha_recargo,
            "cliente": self.cliente,
            "documento": self.documento,
            "direccion": self.direccion,
            "municipio": self.municipio,
            "departamento": self.departamento,
            "telefono": self.telefono,
            "estrato": self.estrato,
            "clase_usuario": self.clase_usuario,
            "ciclo": self.ciclo,
            "ruta": self.ruta,
            "numero_medidor": self.numero_medidor,
            "marca_medidor": self.marca_medidor,
            "tipo_medidor": self.tipo_medidor,
            "consumo_kwh": self.consumo_kwh,
            "consumo_promedio_kwh": self.consumo_promedio_kwh,
            "periodo_desde": self.periodo_desde,
            "periodo_hasta": self.periodo_hasta,
            "periodo_texto": self.periodo_texto,
            "fecha_ultimo_pago": self.fecha_ultimo_pago,
            "valor_ultimo_pago": self.valor_ultimo_pago,
            "suspension_desde": self.suspension_desde,
            "fecha_generacion": self.fecha_generacion,
            "fecha_expedicion": self.fecha_expedicion,
            "saldo_anterior": self.saldo_anterior,
            "consumo_activa": self.consumo_activa,
            "subsidio": self.subsidio,
            "intereses_mes": self.intereses_mes,
            "base_gravable_ap": self.base_gravable_ap,
            "tarifa_iap": self.tarifa_iap,
            "impuesto_alumbrado_publico": self.impuesto_alumbrado_publico,
            "cude": self.cude,
            "pdf_disponible": self.pdf_disponible,
            "pdf_url": self.pdf_url,
            "consultado_en": self.consultado_en,
        }


class CaptchaSolver:
    """Envoltorio thread-safe sobre ddddocr."""

    def __init__(self) -> None:
        self._ocr: ddddocr.DdddOcr | None = None
        self._lock = threading.Lock()

    def _get_ocr(self) -> ddddocr.DdddOcr:
        if self._ocr is None:
            # show_ad=False evita que ddddocr escriba publicidad en stdout.
            self._ocr = ddddocr.DdddOcr(show_ad=False)
        return self._ocr

    def solve(self, image: bytes) -> str:
        with self._lock:
            return self._get_ocr().classification(image).strip()


_SOLVER = CaptchaSolver()


# ---------------------------------------------------------------------------
# Parsing helpers
# ---------------------------------------------------------------------------

_INPUT_RE = re.compile(r"<input\b[^>]*>", re.IGNORECASE)

# El sitio usa mensajes distintos según la pestaña/módulo.
_CAPTCHA_ERROR_MARKERS = (
    "caracteres incorrectos",
    "intentelo nuevamente",
    "código ingresado es incorrecto",
    "codigo ingresado es incorrecto",
    "código de verificación incorrecto",
    "codigo de verificacion incorrecto",
    "código es incorrecto",
    "codigo es incorrecto",
)


def _captcha_fallo(page: str) -> bool:
    # El HTML puede traer acentos como entidades (&oacute;), así que se
    # normaliza antes de buscar los mensajes.
    minusculas = html.unescape(page).lower()
    return any(marker in minusculas for marker in _CAPTCHA_ERROR_MARKERS)


def _attr(tag: str, name: str) -> str | None:
    m = re.search(rf'\b{name}\s*=\s*"([^"]*)"', tag, re.IGNORECASE)
    if not m:
        m = re.search(rf"\b{name}\s*=\s*'([^']*)'", tag, re.IGNORECASE)
    return html.unescape(m.group(1)) if m else None


def parse_form(page: str) -> dict[str, str]:
    """Extrae los campos que ASP.NET espera de vuelta en el postback."""
    fields: dict[str, str] = {}
    for tag in _INPUT_RE.findall(page):
        name = _attr(tag, "name")
        if not name:
            continue
        typ = (_attr(tag, "type") or "text").lower()
        value = _attr(tag, "value") or ""
        if typ in {"hidden", "text", "submit", "password", "search", "email"}:
            fields[name] = value
        elif typ in {"checkbox", "radio"} and "checked" in tag.lower():
            fields[name] = value or "on"
    return fields


def _captcha_urls(page: str) -> list[str]:
    urls = re.findall(
        r'src="([^"]*ImageChallenge\.captcha\.aspx\?[^"]*)"', page, re.IGNORECASE
    )
    return [html.unescape(u) for u in urls]


def find_saldo_captcha_url(page: str) -> str | None:
    urls = _captcha_urls(page)
    for url in urls:
        if "ConsultarSaldo" in url:
            return url if url.startswith("http") else "https://www.essa.com.co" + url
    if urls:
        url = urls[-1]
        return url if url.startswith("http") else "https://www.essa.com.co" + url
    return None


def _clean_text(value: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", value)).strip()


def _span(page: str, suffix: str) -> str | None:
    pattern = (
        r'<span[^>]*id="[^"]*ConsultarSaldo_' + re.escape(suffix) +
        r'"[^>]*>(.*?)</span>'
    )
    m = re.search(pattern, page, re.IGNORECASE | re.DOTALL)
    if not m:
        return None
    return _clean_text(m.group(1))


def _money_int(value: str | None) -> int | None:
    if not value:
        return None
    digits = re.sub(r"[^\d]", "", value)
    return int(digits) if digits else None


def _fecha_iso(value: str | None) -> str | None:
    if not value:
        return None
    value = value.strip().upper().replace(".", "")
    m = re.match(r"^([A-ZÁÉÍÓÚ]{3})\s*/\s*(\d{1,2})\s*/\s*(\d{4})$", value)
    if not m:
        return None
    mes = _MESES.get(m.group(1))
    if not mes:
        return None
    try:
        return datetime(int(m.group(3)), mes, int(m.group(2))).date().isoformat()
    except ValueError:
        return None


def parse_factura(page: str, cuenta: str) -> Factura | None:
    """Devuelve None si la página no contiene el panel de resultados."""
    numero_cuenta = _span(page, "lblNumeroCuenta1")
    if numero_cuenta is None:
        return None
    valor_texto = _span(page, "lblValorTotal1")
    vencimiento = _span(page, "lblFechaVencimiento1")
    return Factura(
        cuenta=numero_cuenta or cuenta,
        referente_pago=_span(page, "lblReferentePago1") or None,
        numero_factura=_span(page, "lblNumeroFactura1") or None,
        valor_total=_money_int(valor_texto),
        valor_total_texto=valor_texto or None,
        fecha_vencimiento=vencimiento or None,
        fecha_vencimiento_iso=_fecha_iso(vencimiento),
        deuda_diferir=_money_int(_span(page, "lblDeuda1")),
        fecha_recargo=_span(page, "lblFechaRecargo1") or None,
    )


# ---------------------------------------------------------------------------
# Client
# ---------------------------------------------------------------------------

class ESSAClient:
    def __init__(
        self,
        *,
        timeout: float = 30.0,
        max_captcha_intentos: int = 8,
        solver: CaptchaSolver | None = None,
    ) -> None:
        self.timeout = timeout
        self.max_captcha_intentos = max_captcha_intentos
        self.solver = solver or _SOLVER

    # -- HTTP ---------------------------------------------------------------

    def _session(self) -> requests.Session:
        session = requests.Session()
        session.headers.update(
            {
                "User-Agent": USER_AGENT,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "es-CO,es;q=0.9,en;q=0.8",
                "Referer": BASE_URL,
            }
        )
        return session

    def _get(self, session: requests.Session, url: str) -> requests.Response:
        try:
            r = session.get(url, timeout=self.timeout)
        except requests.RequestException as exc:
            raise ESSAUnavailable(f"No se pudo conectar con ESSA: {exc}") from exc
        if r.status_code >= 400:
            raise ESSAUnavailable(f"ESSA respondió HTTP {r.status_code} en GET")
        return r

    def _post(
        self, session: requests.Session, url: str, data: dict[str, str]
    ) -> requests.Response:
        try:
            r = session.post(
                url,
                data=data,
                timeout=self.timeout,
                headers={"Referer": BASE_URL, "Origin": "https://www.essa.com.co"},
                allow_redirects=True,
            )
        except requests.RequestException as exc:
            raise ESSAUnavailable(f"No se pudo enviar el formulario a ESSA: {exc}") from exc
        if r.status_code >= 400:
            raise ESSAUnavailable(f"ESSA respondió HTTP {r.status_code} en POST")
        return r

    def _saldo_fields(self, page: str, cuenta: str, captcha: str) -> dict[str, str]:
        fields = parse_form(page)
        fields.update(
            {
                "__EVENTTARGET": "",
                "__EVENTARGUMENT": "",
                "LiveTabsWrapper12301_SelectedIndex": "1",
                SALDO + "txtNumeroCuentas": cuenta,
                SALDO + "ctrCaptcha": captcha,
                SALDO + "hiddenIdentificacion": "",
                SALDO + "txtAutorizacion": "",
                SALDO + "btnConsultar1": "Consultar",
            }
        )
        return fields

    # -- Public API ---------------------------------------------------------

    def consultar(self, cuenta: str, *, session: requests.Session | None = None) -> Factura:
        """Consulta la factura/saldo de una cuenta. Lanza ESSAError en fallo."""
        cuenta = cuenta.strip()
        session = session or self._session()
        page = self._get(session, BASE_URL).text

        for intento in range(1, self.max_captcha_intentos + 1):
            captcha_url = find_saldo_captcha_url(page)
            if not captcha_url:
                raise ESSAUnavailable(
                    "No se encontró la imagen del captcha en la página de ESSA."
                )

            imagen = self._get(session, captcha_url).content
            respuesta = self.solver.solve(imagen)
            LOGGER.debug("captcha intento %s: %r", intento, respuesta)

            r = self._post(session, BASE_URL, self._saldo_fields(page, cuenta, respuesta))
            page = r.text

            if _captcha_fallo(page):
                LOGGER.debug("captcha incorrecto (intento %s)", intento)
                continue

            factura = parse_factura(page, cuenta)
            if factura is not None:
                return self._enriquecer_con_pdf(factura)

            # El captcha pasó, pero no hay panel de resultados.
            raise CuentaNoEncontrada(
                f"La cuenta {cuenta} no tiene factura consultable en ESSA."
            )

        raise CaptchaNoResuelto(
            f"No se pudo resolver el captcha tras {self.max_captcha_intentos} intentos."
        )

    def descargar_pdf(self, numero_factura: str) -> bytes:
        """Descarga el PDF oficial usando el número de factura."""
        try:
            r = requests.get(
                PDF_URL,
                params={"Id": numero_factura},
                timeout=self.timeout,
                headers={"User-Agent": USER_AGENT},
            )
        except requests.RequestException as exc:
            raise PDFError(f"No se pudo descargar el PDF: {exc}") from exc
        if r.status_code >= 400:
            raise PDFError(f"El servidor de PDF respondió HTTP {r.status_code}")
        if not r.content.startswith(b"%PDF"):
            raise PDFError("El servidor de PDF no devolvió un archivo PDF")
        return r.content

    def _enriquecer_con_pdf(self, factura: Factura) -> Factura:
        if not factura.numero_factura:
            return factura
        try:
            pdf = self.descargar_pdf(factura.numero_factura)
            datos = parse_pdf_text(extraer_texto_pdf(pdf))
            return replace(factura, **datos, pdf_disponible=True, pdf=pdf)
        except PDFError as exc:
            # La consulta básica sigue siendo válida aunque el PDF falle.
            LOGGER.warning("No se pudo enriquecer con el PDF: %s", exc)
            return replace(factura, pdf_disponible=False)


# ---------------------------------------------------------------------------
# Cache simple con TTL
# ---------------------------------------------------------------------------

class TTLCache:
    def __init__(self, ttl_segundos: float = 300.0) -> None:
        self.ttl = ttl_segundos
        self._data: dict[str, tuple[float, Factura]] = {}
        self._lock = threading.Lock()

    def get(self, key: str) -> Factura | None:
        with self._lock:
            item = self._data.get(key)
            if not item:
                return None
            expires, factura = item
            if time.monotonic() > expires:
                self._data.pop(key, None)
                return None
            return factura

    def set(self, key: str, factura: Factura) -> None:
        with self._lock:
            self._data[key] = (time.monotonic() + self.ttl, factura)
