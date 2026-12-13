# ESSA Factura API

API **no oficial** para consultar la factura de energía de ESSA (Electrificadora de Santander, Grupo EPM) a partir del número de cuenta.

El sitio de ESSA es ASP.NET WebForms y protege la consulta con un captcha de 6 caracteres. Esta API:

- descarga el captcha desde el sitio,
- lo resuelve **localmente** con OCR (`ddddocr`, sin servicios externos),
- envía el formulario con el número de cuenta,
- si el captcha falla, pide uno nuevo y reintenta automáticamente,
- descarga el PDF oficial con el número de factura y extrae datos adicionales (cliente, documento, dirección, medidor, periodo, consumos, impuestos, CUDE, etc.),
- devuelve todo en JSON.

> ⚠️ Proyecto no afiliado a ESSA. Úsalo para consultar tus propias cuentas, con moderación y respetando los términos del sitio. El HTML de ESSA puede cambiar y romper el scraping.

## Resultado de ejemplo

Consulta real con la cuenta `1056184` (resumido):

```json
{
  "cuenta": "1056184",
  "referente_pago": "105618480",
  "numero_factura": "256211992",
  "valor_total": 402492,
  "fecha_vencimiento_iso": "2026-12-21",
  "cliente": "RIBERO ARDILA EMILSE",
  "documento": "37945936",
  "direccion": "CRA 14 29-19",
  "municipio": "Socorro",
  "departamento": "Santander",
  "telefono": "6077275012",
  "estrato": 2,
  "numero_medidor": "1864206",
  "consumo_kwh": 222,
  "consumo_promedio_kwh": 219,
  "periodo_desde": "2026-10-31",
  "periodo_hasta": "2026-11-30",
  "fecha_ultimo_pago": "2026-11-23",
  "valor_ultimo_pago": 203810,
  "suspension_desde": "2026-12-22",
  "saldo_anterior": 34507,
  "consumo_activa": 221856,
  "subsidio": -57365,
  "intereses_mes": 913,
  "base_gravable_ap": 221856,
  "tarifa_iap": 15.0,
  "impuesto_alumbrado_publico": 33278,
  "cude": "f44f0e13e128f756f68a0df11665d2a487dd03d79d3db5c50375b29afbe4b7fbdb9beac3bc88d73654917e187da97300",
  "pdf_disponible": true,
  "pdf_url": "https://adminessa.cadenaportalgestion.com/PDF/Show?Id=256211992",
  "consultado_en": "2026-12-12T20:30:00+00:00"
}
```

## Instalación

Requiere Python 3.11+ (probado con 3.14).

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

`ddddocr` instala `onnxruntime`, `numpy`, `opencv` y `Pillow`. `pypdf` y `fonttools` se usan para leer el PDF oficial. En Linux puede requerir:

```bash
sudo apt-get install -y libgl1 libglib2.0-0 libgomp1
```

## Ejecutar

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Documentación interactiva: <http://localhost:8000/docs>

## Endpoints

### `GET /api/v1/factura/{cuenta}`

Consulta la factura. Parámetro opcional `refresh=true` para ignorar la caché (5 min).

```bash
curl "http://localhost:8000/api/v1/factura/1056184"
```

### `POST /api/v1/factura`

Igual que el anterior, con la cuenta en el cuerpo:

```bash
curl -X POST "http://localhost:8000/api/v1/factura" \
  -H "Content-Type: application/json" \
  -d '{"cuenta":"1056184"}'
```

### `GET /api/v1/factura/{cuenta}/pdf`

Descarga directa del PDF oficial. No requiere NIT: el PDF se obtiene con el número de factura desde `https://adminessa.cadenaportalgestion.com/PDF/Show?Id=<numero_factura>`.

```bash
curl -L "http://localhost:8000/api/v1/factura/1056184/pdf" \
  -o factura.pdf
```

### `GET /health`

```json
{"status": "ok", "captcha": "ddddocr-local"}
```

## Códigos de error

| Código | Significado |
|--------|-------------|
| `404`  | La cuenta no existe o no tiene factura consultable |
| `422`  | Número de cuenta inválido |
| `502`  | ESSA o el servidor de PDF no respondieron / cambiaron su HTML |
| `503`  | No se pudo resolver el captcha tras los reintentos |

## Cómo funciona el captcha

`app/essa.py` hace un ciclo de hasta 8 intentos:

1. Descarga la imagen `ImageChallenge.captcha.aspx` de la pestaña *Consulta saldo*.
2. La pasa por `ddddocr` (modelo local incluido en el paquete).
3. Envía el formulario con `txtNumeroCuentas` y `ctrCaptcha`.
4. Si ESSA responde `Caracteres incorrectos` o `EL código ingresado es incorrecto`, la misma respuesta trae un captcha nuevo y se repite.
5. Si acierta, se parsean los `span` del panel de resultados y luego se enriquece con los datos del PDF oficial.

La tasa de acierto del OCR ronda el 60–75 % por intento; con 8 reintentos la probabilidad de éxito es superior al 99,9 %.

## Tests

```bash
pip install -r requirements-dev.txt
pytest -q
```

Los tests no hacen peticiones reales a ESSA; usan HTML de muestra y mocks.

## Docker

```bash
docker build -t essa-factura-api .
docker run --rm -p 8000:8000 essa-factura-api
```

## Estructura

```
app/
  essa.py    # cliente HTTP, solver de captcha y parser del HTML
  pdf.py     # descarga/parseo del PDF oficial
  main.py    # API FastAPI
tests/
  fixtures/factura_texto.txt
  test_essa.py
  test_api.py
```
