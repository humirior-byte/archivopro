from __future__ import annotations

from datetime import datetime

from fastapi import FastAPI, HTTPException, Path, Query, Response
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from .essa import (
    CaptchaNoResuelto,
    CuentaNoEncontrada,
    ESSAClient,
    ESSAError,
    ESSAUnavailable,
    TTLCache,
)
from .pdf import PDFError

app = FastAPI(
    title="ESSA Factura API",
    description=(
        "API no oficial para consultar la factura de energía de ESSA "
        "(Electrificadora de Santander). Resuelve el captcha localmente con OCR."
    ),
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)

client = ESSAClient()
cache = TTLCache(ttl_segundos=300.0)


class FacturaOut(BaseModel):
    cuenta: str = Field(description="Número de cuenta consultado")
    referente_pago: str | None = Field(None, description="Referente de pago electrónico")
    numero_factura: str | None = Field(None, description="Número de factura")
    valor_total: int | None = Field(None, description="Valor total en pesos colombianos")
    valor_total_texto: str | None = Field(None, description="Valor tal como lo muestra ESSA")
    fecha_vencimiento: str | None = Field(None, description="Fecha de vencimiento (texto original)")
    fecha_vencimiento_iso: str | None = Field(None, description="Fecha de vencimiento en formato ISO")
    deuda_diferir: int | None = Field(None, description="Deuda a diferir (Dec. 517 MME)")
    fecha_recargo: str | None = Field(None, description="Fecha con recargo, si aplica")

    cliente: str | None = Field(None, description="Nombre del cliente/titular")
    documento: str | None = Field(None, description="NIT o cédula del titular")
    direccion: str | None = Field(None, description="Dirección del suministro")
    municipio: str | None = Field(None, description="Municipio")
    departamento: str | None = Field(None, description="Departamento")
    telefono: str | None = Field(None, description="Teléfono registrado")
    estrato: int | None = Field(None, description="Estrato")
    clase_usuario: str | None = Field(None, description="Clase de usuario")
    ciclo: str | None = Field(None, description="Ciclo")
    ruta: str | None = Field(None, description="Ruta de lectura")
    numero_medidor: str | None = Field(None, description="Número de medidor")
    marca_medidor: str | None = Field(None, description="Marca del medidor")
    tipo_medidor: str | None = Field(None, description="Tipo de medidor")
    consumo_kwh: int | None = Field(None, description="Consumo del periodo en kWh")
    consumo_promedio_kwh: int | None = Field(None, description="Consumo mensual promedio en kWh")
    periodo_desde: str | None = Field(None, description="Inicio del periodo facturado (ISO)")
    periodo_hasta: str | None = Field(None, description="Fin del periodo facturado (ISO)")
    periodo_texto: str | None = Field(None, description="Periodo facturado tal como aparece en el PDF")
    fecha_ultimo_pago: str | None = Field(None, description="Fecha del último pago (ISO)")
    valor_ultimo_pago: int | None = Field(None, description="Valor del último pago")
    suspension_desde: str | None = Field(None, description="Fecha de suspensión (ISO)")
    fecha_generacion: str | None = Field(None, description="Fecha y hora de generación")
    fecha_expedicion: str | None = Field(None, description="Fecha y hora de expedición")
    saldo_anterior: int | None = Field(None, description="Saldo anterior")
    consumo_activa: int | None = Field(None, description="Valor del consumo activo")
    subsidio: int | None = Field(None, description="Subsidio aplicado")
    intereses_mes: int | None = Field(None, description="Intereses del mes")
    base_gravable_ap: int | None = Field(None, description="Base gravable de alumbrado público")
    tarifa_iap: float | None = Field(None, description="Tarifa de alumbrado público (%)")
    impuesto_alumbrado_publico: int | None = Field(None, description="Impuesto de alumbrado público")
    cude: str | None = Field(None, description="CUDE del documento electrónico")
    pdf_disponible: bool = Field(False, description="Si se pudo leer el PDF oficial")
    pdf_url: str | None = Field(None, description="URL directa del PDF oficial")
    consultado_en: datetime = Field(description="Momento de la consulta (UTC)")


class ConsultaIn(BaseModel):
    cuenta: str = Field(..., min_length=5, max_length=12, pattern=r"^\d+$")


def _http_error(exc: ESSAError) -> HTTPException:
    if isinstance(exc, CuentaNoEncontrada):
        status = 404
    elif isinstance(exc, CaptchaNoResuelto):
        status = 503
    else:
        status = 502
    return HTTPException(status_code=status, detail=str(exc))


@app.get("/", tags=["meta"])
def root() -> dict[str, str]:
    return {
        "servicio": "ESSA Factura API",
        "docs": "/docs",
        "salud": "/health",
        "ejemplo": "/api/v1/factura/1056184",
    }


@app.get("/health", tags=["meta"])
def health() -> dict[str, str]:
    return {"status": "ok", "captcha": "ddddocr-local"}


@app.get(
    "/api/v1/factura/{cuenta}",
    response_model=FacturaOut,
    tags=["factura"],
    summary="Consultar factura por número de cuenta",
)
def consultar_factura(
    cuenta: str = Path(..., pattern=r"^\d{5,12}$", description="Número de cuenta sin dígito de verificación"),
    refresh: bool = Query(False, description="Ignorar caché y consultar de nuevo"),
) -> FacturaOut:
    if not refresh:
        cached = cache.get(cuenta)
        if cached is not None:
            return FacturaOut(**cached.as_dict())
    try:
        factura = client.consultar(cuenta)
    except ESSAError as exc:
        raise _http_error(exc) from exc
    cache.set(cuenta, factura)
    return FacturaOut(**factura.as_dict())


@app.post(
    "/api/v1/factura",
    response_model=FacturaOut,
    tags=["factura"],
    summary="Consultar factura enviando la cuenta en el cuerpo",
)
def consultar_factura_post(body: ConsultaIn, refresh: bool = Query(False)) -> FacturaOut:
    if not refresh:
        cached = cache.get(body.cuenta)
        if cached is not None:
            return FacturaOut(**cached.as_dict())
    try:
        factura = client.consultar(body.cuenta)
    except ESSAError as exc:
        raise _http_error(exc) from exc
    cache.set(body.cuenta, factura)
    return FacturaOut(**factura.as_dict())


@app.get(
    "/api/v1/factura/{cuenta}/pdf",
    tags=["factura"],
    summary="Descargar el PDF oficial de la factura",
    responses={200: {"content": {"application/pdf": {}}}},
)
def descargar_factura(
    cuenta: str = Path(..., pattern=r"^\d{5,12}$"),
) -> Response:
    try:
        factura = client.consultar(cuenta)
        if factura.pdf is not None:
            pdf = factura.pdf
        elif factura.numero_factura:
            pdf = client.descargar_pdf(factura.numero_factura)
        else:
            raise HTTPException(
                status_code=404,
                detail="La cuenta no tiene un número de factura para descargar.",
            )
    except ESSAError as exc:
        raise _http_error(exc) from exc
    except PDFError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="factura-{cuenta}.pdf"',
            "X-Origen": "essa.com.co",
        },
    )
