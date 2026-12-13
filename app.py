import asyncio
import hashlib
import html as html_lib
import os
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

BASE_DIR = Path(__file__).resolve().parent

# Carga opcional desde archivo .env si existe en la carpeta del proyecto
ENV_PATH = BASE_DIR / ".env"
if ENV_PATH.exists():
    for raw_line in ENV_PATH.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))

app = FastAPI(title="UTEE Sucre - Sala Situacional")
from modulo_repliegue import router_repliegue
app.include_router(router_repliegue)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# Credenciales de Telegram y claves de acceso
TELEGRAM_TOKEN = (
    os.getenv("TELEGRAM_TOKEN")
    or os.getenv("TELEGRAM_BOT_TOKEN")
    or "9242196906:AAGzobvNPIzC6zYU9i3uaVgGtiil1I19qoA"
).strip()

TELEGRAM_CHAT_ID = (
    os.getenv("TELEGRAM_CHAT_ID")
    or "-1004378764314"
).strip()

CLAVE_COMANDANTE = os.getenv("UTEE_CLAVE_CENTRAL", "UTEE2026Central")
CLAVE_REDI = os.getenv("UTEE_CLAVE_REDI", "UTEE2026Redi")

HEADERS_NAVEGADOR = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml,application/json;q=0.9,*/*;q=0.8",
    "Accept-Language": "es-VE,es;q=0.9,en;q=0.8",
}

TELEGRAM_LOCK = asyncio.Lock()

CIUDADES_SISMICAS_VE = {
    "guiria": ("Estado Sucre", 10.58, -62.30),
    "güiria": ("Estado Sucre", 10.58, -62.30),
    "irapa": ("Estado Sucre", 10.57, -62.58),
    "cumana": ("Estado Sucre", 10.45, -64.18),
    "cumaná": ("Estado Sucre", 10.45, -64.18),
    "carupano": ("Estado Sucre", 10.67, -63.25),
    "carúpano": ("Estado Sucre", 10.67, -63.25),
    "cariaco": ("Estado Sucre", 10.50, -63.55),
    "araya": ("Estado Sucre", 10.57, -64.26),
    "macuro": ("Estado Sucre", 10.66, -61.94),
    "yaguaraparo": ("Estado Sucre", 10.57, -62.83),
    "la guaira": ("Estado La Guaira", 10.60, -66.93),
    "naiguata": ("Estado La Guaira", 10.62, -66.74),
    "naiguatá": ("Estado La Guaira", 10.62, -66.74),
    "macuto": ("Estado La Guaira", 10.61, -66.89),
    "maiquetia": ("Estado La Guaira", 10.60, -66.95),
    "maiquetía": ("Estado La Guaira", 10.60, -66.95),
    "biscucuy": ("Estado Portuguesa", 9.36, -69.98),
    "guanare": ("Estado Portuguesa", 9.04, -69.74),
    "acarigua": ("Estado Portuguesa", 9.55, -69.20),
    "la victoria": ("Estado Aragua", 10.22, -67.33),
    "maracay": ("Estado Aragua", 10.25, -67.60),
    "turmero": ("Estado Aragua", 10.23, -67.47),
    "choroni": ("Estado Aragua", 10.50, -67.61),
    "choroní": ("Estado Aragua", 10.50, -67.61),
    "ocumare de la costa": ("Estado Aragua", 10.46, -67.77),
    "valencia": ("Estado Carabobo", 10.16, -68.00),
    "puerto cabello": ("Estado Carabobo", 10.47, -68.01),
    "moron": ("Estado Carabobo", 10.49, -68.20),
    "morón": ("Estado Carabobo", 10.49, -68.20),
    "san felipe": ("Estado Yaracuy", 10.34, -68.74),
    "yumare": ("Estado Yaracuy", 10.59, -68.67),
    "chivacoa": ("Estado Yaracuy", 10.16, -68.89),
    "nirgua": ("Estado Yaracuy", 10.15, -68.56),
    "el tocuyo": ("Estado Lara", 9.78, -69.79),
    "barquisimeto": ("Estado Lara", 10.07, -69.32),
    "carora": ("Estado Lara", 10.17, -70.08),
    "quibor": ("Estado Lara", 9.93, -69.62),
    "quíbor": ("Estado Lara", 9.93, -69.62),
    "siquisique": ("Estado Lara", 10.57, -69.70),
    "merida": ("Estado Mérida", 8.59, -71.14),
    "mérida": ("Estado Mérida", 8.59, -71.14),
    "el vigia": ("Estado Mérida", 8.61, -71.65),
    "el vigía": ("Estado Mérida", 8.61, -71.65),
    "santo domingo": ("Estado Mérida", 8.86, -70.69),
    "tovar": ("Estado Mérida", 8.33, -71.75),
    "trujillo": ("Estado Trujillo", 9.36, -70.44),
    "valera": ("Estado Trujillo", 9.32, -70.60),
    "bocono": ("Estado Trujillo", 9.25, -70.25),
    "boconó": ("Estado Trujillo", 9.25, -70.25),
    "isnotu": ("Estado Trujillo", 9.36, -70.70),
    "san cristobal": ("Estado Táchira", 7.77, -72.22),
    "san cristóbal": ("Estado Táchira", 7.77, -72.22),
    "la fria": ("Estado Táchira", 8.22, -72.25),
    "la fría": ("Estado Táchira", 8.22, -72.25),
    "san antonio": ("Estado Táchira", 7.81, -72.44),
    "colon": ("Estado Táchira", 8.03, -72.26),
    "bachaquero": ("Estado Zulia", 9.96, -71.12),
    "maracaibo": ("Estado Zulia", 10.65, -71.63),
    "cabimas": ("Estado Zulia", 10.39, -71.45),
    "machiques": ("Estado Zulia", 10.06, -72.55),
    "sinamaica": ("Estado Zulia", 11.09, -71.85),
    "paraguaipoa": ("Estado Zulia", 11.34, -71.95),
    "mene grande": ("Estado Zulia", 9.81, -70.93),
    "punto fijo": ("Estado Falcón", 11.70, -70.20),
    "coro": ("Estado Falcón", 11.40, -69.67),
    "dabajuro": ("Estado Falcón", 11.02, -70.68),
    "pedregal": ("Estado Falcón", 11.02, -70.12),
    "churuguara": ("Estado Falcón", 10.81, -69.54),
    "tucacas": ("Estado Falcón", 10.80, -68.32),
    "caracas": ("Distrito Capital", 10.48, -66.90),
    "guarenas": ("Estado Miranda", 10.47, -66.61),
    "guatire": ("Estado Miranda", 10.47, -66.54),
    "los teques": ("Estado Miranda", 10.35, -67.04),
    "higuerote": ("Estado Miranda", 10.48, -66.10),
    "barcelona": ("Estado Anzoátegui", 10.13, -64.68),
    "puerto la cruz": ("Estado Anzoátegui", 10.21, -64.63),
    "maturin": ("Estado Monagas", 9.75, -63.18),
    "maturín": ("Estado Monagas", 9.75, -63.18),
    "caripe": ("Estado Monagas", 10.17, -63.50),
    "tucupita": ("Estado Delta Amacuro", 9.06, -62.05),
    "pedernales": ("Estado Delta Amacuro", 9.97, -62.25),
    "porlamar": ("Estado Nueva Esparta", 10.96, -63.85),
    "isla la tortuga": ("Dependencias Federales", 10.93, -65.31),
    "los roques": ("Dependencias Federales", 11.85, -66.75),
}

LOCALIDADES_FRONTERA_EXT = {
    "bucaramanga": "Colombia",
    "cucuta": "Colombia",
    "cúcuta": "Colombia",
    "maicao": "Colombia",
    "valledupar": "Colombia",
    "riohacha": "Colombia",
    "arauca": "Colombia",
    "puerto espana": "Trinidad y Tobago",
    "puerto españa": "Trinidad y Tobago",
    "port of spain": "Trinidad y Tobago",
    "trinidad": "Trinidad y Tobago",
    "granada": "Granada",
    "aruba": "Aruba",
    "curazao": "Curazao",
}

REGIONALES_CLIMA_VE = [
    ("capital", "REDI Capital", "Distrito Capital, Estado Miranda y La Guaira", 10.4806, -66.9036),
    ("central", "REDI Central", "Estado Aragua, Carabobo y Cojedes", 10.1750, -67.5520),
    ("llanos", "REDI Los Llanos", "Estado Guárico, Apure, Barinas y Portuguesa", 8.9242, -67.4293),
    ("occidental", "REDI Occidental", "Estado Zulia, Falcón y Lara", 10.6545, -71.6406),
    ("andes", "REDI Los Andes", "Estado Mérida, Táchira y Trujillo", 8.5897, -71.1561),
    ("oriental", "REDI Oriental", "Estado Anzoátegui, Monagas y Sucre", 10.2140, -64.6328),
    ("guayana", "REDI Guayana", "Estado Bolívar, Amazonas y Delta Amacuro", 8.3114, -62.7116),
    ("insular", "REDI Marítima e Insular", "Estado Nueva Esparta y Dep. Federales", 10.9577, -63.8491),
]

COORDENADAS_VOLCANES = {
    "kick 'em jenny": (12.30, -61.64, "Granada • Mar Caribe"),
    "kick em jenny": (12.30, -61.64, "Granada • Mar Caribe"),
    "soufriere": (13.33, -61.18, "San Vicente • Caribe"),
    "pelee": (14.81, -61.17, "Martinica • Caribe"),
    "nevado del ruiz": (4.89, -75.32, "Colombia"),
    "purace": (2.32, -76.40, "Colombia"),
    "galeras": (1.22, -77.36, "Colombia"),
    "sangay": (-2.00, -78.34, "Ecuador"),
    "reventador": (-0.08, -77.66, "Ecuador"),
    "sabancaya": (-15.79, -71.86, "Perú"),
    "ubinas": (-16.35, -70.90, "Perú"),
    "villarrica": (-39.42, -71.93, "Chile"),
    "chillan": (-36.86, -71.38, "Chile"),
    "lascar": (-23.37, -67.73, "Chile"),
    "fuego": (14.47, -90.88, "Guatemala"),
    "santiaguito": (14.74, -91.57, "Guatemala"),
    "popocatepetl": (19.02, -98.62, "México"),
    "poas": (10.20, -84.23, "Costa Rica"),
    "rincon de la vieja": (10.83, -85.32, "Costa Rica"),
    "masaya": (11.98, -86.16, "Nicaragua"),
    "telica": (12.60, -86.84, "Nicaragua"),
    "kilauea": (19.42, -155.29, "Hawái, EE. UU."),
    "great sitkin": (52.08, -176.13, "Alaska, EE. UU."),
    "spurr": (61.30, -152.25, "Alaska, EE. UU."),
    "etna": (37.75, 14.99, "Italia"),
    "stromboli": (38.79, 15.21, "Italia"),
    "reykjanes": (63.88, -22.43, "Islandia"),
    "semeru": (-8.11, 112.92, "Indonesia"),
    "merapi": (-7.54, 110.45, "Indonesia"),
    "marapi": (-0.38, 100.47, "Indonesia"),
    "karangetang": (2.78, 125.40, "Indonesia"),
    "raung": (-8.12, 114.04, "Indonesia"),
    "ibu": (1.49, 127.63, "Indonesia"),
    "dukono": (1.69, 127.89, "Indonesia"),
    "lewotobi": (-8.54, 122.77, "Indonesia"),
    "kanlaon": (10.41, 123.13, "Filipinas"),
    "taal": (14.00, 120.99, "Filipinas"),
    "sakurajima": (31.59, 130.66, "Japón"),
    "suwanosejima": (29.64, 129.71, "Japón"),
    "iwo jima": (24.75, 141.29, "Japón"),
    "shiveluch": (56.65, 161.36, "Kamchatka, Rusia"),
    "shivelyuch": (56.65, 161.36, "Kamchatka, Rusia"),
    "klyuchevskoy": (56.06, 160.64, "Kamchatka, Rusia"),
    "bezymianny": (55.98, 160.59, "Kamchatka, Rusia"),
    "ebeko": (50.69, 156.01, "Islas Kuriles"),
}


class _TablaFunvisisParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.en_celda = False
        self.celda_actual = []
        self.fila_actual = []
        self.filas = []

    def handle_starttag(self, tag, attrs):
        t = tag.lower()
        if t == "tr":
            self.fila_actual = []
        elif t in ("td", "th"):
            self.en_celda = True
            self.celda_actual = []

    def handle_data(self, data):
        if self.en_celda:
            self.celda_actual.append(data)

    def handle_endtag(self, tag):
        t = tag.lower()
        if t in ("td", "th") and self.en_celda:
            texto = re.sub(r"\s+", " ", "".join(self.celda_actual)).strip()
            self.fila_actual.append(texto)
            self.en_celda = False
        elif t == "tr" and self.fila_actual:
            self.filas.append(self.fila_actual)
            self.fila_actual = []


def _a_float_seguro(valor, defecto=None):
    if valor is None:
        return defecto
    m = re.search(r"-?\d+(?:[.,]\d+)?", str(valor))
    if not m:
        return defecto
    try:
        return float(m.group(0).replace(",", "."))
    except ValueError:
        return defecto


def _decodificar_html(resp) -> str:
    for enc in ("utf-8", "latin-1"):
        try:
            return resp.content.decode(enc)
        except Exception:
            continue
    return resp.text


def _texto_clima_codigo(code: int) -> str:
    c = int(code or 0)
    if c == 0:
        return "Cielo despejado"
    if c in (1, 2, 3):
        return "Parcialmente nublado / nublado"
    if c in (45, 48):
        return "Neblina / bruma"
    if c in (51, 53, 55, 56, 57):
        return "Llovizna"
    if c in (61, 63, 65, 66, 67, 80, 81, 82):
        return "Lluvias / chubascos"
    if c in (95, 96, 99):
        return "Actividad tormentosa / descargas"
    return "Condición atmosférica variable"


def _clasificar_epicentro_funvisis(lugar_raw: str, lat=None, lon=None):
    limpio = re.sub(r"(\d+)\.\s*km\b", r"\1 km", str(lugar_raw or ""), flags=re.I)
    limpio = (
        limpio.replace("Guiria", "Güiria")
        .replace("Puerto Espana", "Puerto España")
        .replace("Naiguata", "Naiguatá")
        .replace("Cumana", "Cumaná")
        .replace("Carupano", "Carúpano")
        .replace("El Vigia", "El Vigía")
        .strip(" .")
    )
    bajo = limpio.lower()

    for clave_ext, pais in LOCALIDADES_FRONTERA_EXT.items():
        if clave_ext in bajo:
            return f"{pais} • {limpio}", lat, lon

    for ciudad, (estado, lat_ref, lon_ref) in CIUDADES_SISMICAS_VE.items():
        if ciudad in bajo:
            lat_f = lat if lat is not None else lat_ref
            lon_f = lon if lon is not None else lon_ref
            return f"Venezuela • {estado} • {limpio}", lat_f, lon_f

    if lat is not None and lon is not None and (0.6 <= lat <= 12.5 and -73.4 <= lon <= -59.8):
        return f"Venezuela • {limpio}", lat, lon

    return f"Venezuela • {limpio}", lat, lon


def _fecha_hlv_reciente(fecha_str: str, hora_str: str, max_dias: int = 10):
    tz_ve = timezone(timedelta(hours=-4))
    texto = f"{fecha_str.replace('-', '/')} {hora_str[:5]}"
    try:
        dt = datetime.strptime(texto, "%d/%m/%Y %H:%M").replace(tzinfo=tz_ve)
        if datetime.now(tz_ve) - dt <= timedelta(days=max_dias):
            return dt
    except Exception:
        pass
    return None


def _extraer_tabla_sis_mes(html_str: str) -> list:
    parser = _TablaFunvisisParser()
    parser.feed(html_str)
    resultados = []

    for fila in parser.filas:
        for i in range(max(0, len(fila) - 6)):
            c_fecha, c_hora = fila[i], fila[i + 1]
            if re.match(r"^\d{2}[/-]\d{2}[/-]\d{4}$", c_fecha) and re.match(r"^\d{1,2}:\d{2}", c_hora):
                dt = _fecha_hlv_reciente(c_fecha, c_hora, max_dias=10)
                if not dt:
                    continue
                lat = _a_float_seguro(fila[i + 2])
                lon = _a_float_seguro(fila[i + 3])
                prof = _a_float_seguro(fila[i + 4])
                mag = _a_float_seguro(fila[i + 5])
                lugar_raw = fila[i + 6]
                if mag is None or not lugar_raw:
                    continue

                ubicacion, lat_f, lon_f = _clasificar_epicentro_funvisis(lugar_raw, lat, lon)
                clave_tiempo = dt.strftime("%Y%m%d_%H%M")
                huella = hashlib.md5(f"{clave_tiempo}_{mag:.1f}_{lugar_raw.lower()}".encode("utf-8")).hexdigest()[:8]

                resultados.append({
                    "ts": dt.timestamp(),
                    "item": {
                        "id": f"funvisis_{clave_tiempo}_{huella}",
                        "titulo": f"Sismo M {mag:.1f}",
                        "magnitud": f"M {mag:.1f}",
                        "mag_num": mag,
                        "ubicacion": ubicacion,
                        "lat": lat_f,
                        "lon": lon_f,
                        "profundidad": f"{prof:.1f} km" if prof and prof > 0 else "",
                        "hora_hlv": dt.strftime("%d/%m/%Y %H:%M HLV"),
                        "fuente": "FUNVISIS Oficial",
                    },
                })
                break

    resultados.sort(key=lambda x: x["ts"], reverse=True)
    return [r["item"] for r in resultados[:15]]


def _extraer_portada_funvisis(html_str: str) -> list:
    texto_plano = re.sub(r"<[^>]+>", " ", html_str)
    texto_plano = re.sub(r"\s+", " ", texto_plano)
    patron = re.compile(
        r"(\d+(?:[.,]\d+)?\s*\.?\s*km\s+al\s+[a-záéíóúñüA-ZÁÉÍÓÚÑÜ\s]+?)\s*\.?\s*"
        r"(\d{2}[-/]\d{2}[-/]\d{4})\s+(\d{2}:\d{2})\s*\.?\s*"
        r"Profundidad:\s*(\d+(?:[.,]\d+)?)\s*km\s*\.?\s*"
        r"Magnitud:\s*(\d+(?:[.,]\d+)?)",
        re.I,
    )
    resultados = []
    for m in patron.finditer(texto_plano):
        lugar_raw, f_str, h_str, prof_s, mag_s = m.groups()
        dt = _fecha_hlv_reciente(f_str, h_str, max_dias=10)
        mag = _a_float_seguro(mag_s)
        prof = _a_float_seguro(prof_s)
        if not dt or mag is None:
            continue

        ubicacion, lat_f, lon_f = _clasificar_epicentro_funvisis(lugar_raw, None, None)
        clave_tiempo = dt.strftime("%Y%m%d_%H%M")
        huella = hashlib.md5(f"{clave_tiempo}_{mag:.1f}_{lugar_raw.lower()}".encode("utf-8")).hexdigest()[:8]
        resultados.append({
            "ts": dt.timestamp(),
            "item": {
                "id": f"funvisis_{clave_tiempo}_{huella}",
                "titulo": f"Sismo M {mag:.1f}",
                "magnitud": f"M {mag:.1f}",
                "mag_num": mag,
                "ubicacion": ubicacion,
                "lat": lat_f,
                "lon": lon_f,
                "profundidad": f"{prof:.1f} km" if prof and prof > 0 else "",
                "hora_hlv": dt.strftime("%d/%m/%Y %H:%M HLV"),
                "fuente": "FUNVISIS Oficial",
            },
        })

    resultados.sort(key=lambda x: x["ts"], reverse=True)
    return [r["item"] for r in resultados[:15]]


async def consultar_sismos_funvisis(client: httpx.AsyncClient) -> tuple[list, bool]:
    sismos = []
    enlace_ok = False

    for url_mes in (
        "http://www.funvisis.gob.ve/old/sis_mes.php",
        "http://190.9.128.112/old/sis_mes.php",
    ):
        try:
            r = await client.get(url_mes, timeout=9.0)
            if r.status_code == 200:
                enlace_ok = True
                extraidos = _extraer_tabla_sis_mes(_decodificar_html(r))
                if extraidos:
                    return extraidos, True
        except Exception as e:
            print(f"[FUNVISIS sis_mes] {url_mes}: {e}")

    for url_home in ("http://www.funvisis.gob.ve/", "http://190.9.128.112/"):
        try:
            r = await client.get(url_home, timeout=8.0)
            if r.status_code == 200:
                enlace_ok = True
                extraidos = _extraer_portada_funvisis(_decodificar_html(r))
                if extraidos:
                    return extraidos, True
        except Exception as e:
            print(f"[FUNVISIS portada] {url_home}: {e}")

    try:
        r_ve = await client.get("https://sismosve.rafnixg.dev/api/sismos/recent?limit=15", timeout=8.0)
        if r_ve.status_code == 200 and "json" in r_ve.headers.get("content-type", "").lower():
            datos = r_ve.json()
            items = datos if isinstance(datos, list) else (datos.get("features") or datos.get("sismos") or [])
            for s in items[:15]:
                props = s.get("properties") if isinstance(s.get("properties"), dict) else s
                coords = (s.get("geometry") or {}).get("coordinates") or []
                mag = _a_float_seguro(props.get("magnitud") or props.get("mag") or props.get("magnitude"))
                lugar = str(props.get("lugar") or props.get("place") or props.get("ubicacion") or "").strip()
                if mag is None or not lugar:
                    continue
                lat = _a_float_seguro(props.get("latitud") or props.get("lat") or (coords[1] if len(coords) > 1 else None))
                lon = _a_float_seguro(props.get("longitud") or props.get("lon") or (coords[0] if len(coords) > 0 else None))
                prof = _a_float_seguro(props.get("profundidad") or props.get("depth") or (coords[2] if len(coords) > 2 else None))
                ubicacion, lat_f, lon_f = _clasificar_epicentro_funvisis(lugar, lat, lon)
                raw_id = s.get("id") or props.get("id") or hashlib.md5(f"{mag}_{lugar}".encode()).hexdigest()[:10]
                sismos.append({
                    "id": f"funvisis_mirror_{raw_id}",
                    "titulo": f"Sismo M {mag:.1f}",
                    "magnitud": f"M {mag:.1f}",
                    "mag_num": mag,
                    "ubicacion": ubicacion,
                    "lat": lat_f,
                    "lon": lon_f,
                    "profundidad": f"{prof:.1f} km" if prof and prof > 0 else "",
                    "fuente": "FUNVISIS / SismosVE",
                })
            if sismos:
                return sismos, True
    except Exception as e:
        print(f"[SismosVE espejo] {e}")

    return sismos, enlace_ok


async def verificar_socket_globalquake() -> bool:
    for host, port in (
        ("127.0.0.1", 38000),
        ("server.globalquake.net", 38000),
        ("server-backup.globalquake.net", 38000),
    ):
        try:
            _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=2.0)
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass
            return True
        except Exception:
            continue
    return False


async def consultar_globalquake_emsc(client: httpx.AsyncClient) -> tuple[list, bool]:
    gq_tcp_ok = await verificar_socket_globalquake()
    sismos_gq = []
    try:
        r = await client.get(
            "https://www.seismicportal.eu/fdsnws/event/1/query",
            params={"limit": 6, "minmag": 4.2, "format": "json"},
            timeout=8.0,
        )
        if r.status_code == 200:
            for feat in r.json().get("features", [])[:6]:
                props = feat.get("properties", {})
                coords = (feat.get("geometry") or {}).get("coordinates") or []
                mag = _a_float_seguro(props.get("mag"))
                lugar = str(props.get("flynn_region") or props.get("place") or "").strip()
                if mag is None or not lugar:
                    continue
                lat = _a_float_seguro(props.get("lat") or (coords[1] if len(coords) > 1 else None))
                lon = _a_float_seguro(props.get("lon") or (coords[0] if len(coords) > 0 else None))
                prof = _a_float_seguro(props.get("depth") or (coords[2] if len(coords) > 2 else None))
                raw_id = feat.get("id") or props.get("unid") or hashlib.md5(f"{mag}_{lugar}".encode()).hexdigest()[:10]
                sismos_gq.append({
                    "id": f"gq_emsc_{raw_id}",
                    "titulo": f"{'Terremoto' if mag >= 5.0 else 'Sismo'} M {mag:.1f}",
                    "magnitud": f"M {mag:.1f}",
                    "mag_num": mag,
                    "ubicacion": lugar,
                    "lat": lat,
                    "lon": lon,
                    "profundidad": f"{abs(prof):.1f} km" if prof is not None and abs(prof) > 0 else "",
                    "fuente": "GlobalQuake / EMSC",
                })
            return sismos_gq, True
    except Exception as e:
        print(f"[GlobalQuake/EMSC] {e}")

    return sismos_gq, gq_tcp_ok


async def consultar_volcanodiscovery(client: httpx.AsyncClient) -> tuple[list, bool]:
    volcanes = []
    enlace_ok = False

    def _ubicar_volcan(texto_busqueda: str, ubicacion_defecto: str = "Monitoreo Volcánico Global"):
        bajo = (
            texto_busqueda.lower()
            .replace("á", "a").replace("é", "e").replace("í", "i").replace("ó", "o").replace("ú", "u")
            .replace("è", "e").replace("ū", "u")
        )
        for clave, (v_lat, v_lon, v_pais) in COORDENADAS_VOLCANES.items():
            if clave in bajo:
                lugar = ubicacion_defecto if ubicacion_defecto != "Monitoreo Volcánico Global" else v_pais
                return v_lat, v_lon, lugar
        return None, None, ubicacion_defecto

    for url_vd in (
        "https://www.volcanodiscovery.com/news.rss",
        "https://www.volcanodiscovery.com/volcano-news.rss",
    ):
        try:
            r = await client.get(url_vd, timeout=8.0)
            if r.status_code == 200 and b"<item" in r.content:
                enlace_ok = True
                root = ET.fromstring(r.content.lstrip())
                for item in root.findall(".//item"):
                    datos = {c.tag.split("}")[-1].lower(): html_lib.unescape((c.text or "").strip()) for c in item}
                    titulo_raw = re.sub(r"<[^>]+>", "", datos.get("title", "")).strip()
                    desc_raw = re.sub(r"<[^>]+>", " ", datos.get("description", "")).strip()
                    link_raw = datos.get("guid") or datos.get("link") or titulo_raw
                    if not titulo_raw:
                        continue

                    tit_low = titulo_raw.lower()
                    if "volcano earthquake report" in tit_low or "volcanoes today" in tit_low:
                        continue
                    if ("earthquake" in tit_low or "quake" in tit_low) and "volcan" not in tit_low:
                        continue
                    if not re.search(r"\b(volcan\w*|eruption|erupt\w*|ash|lava|strombolian|plume|crater|lahar)\b", f"{tit_low} {desc_raw.lower()}"):
                        continue

                    ubicacion_v = "Monitoreo Volcánico Global"
                    titulo_limpio = titulo_raw
                    m_formato = re.match(r"^(.*?)\s*\(([^)]+)\)\s*:\s*(.+)$", titulo_raw)
                    if m_formato:
                        nom_v, lugar_v, act_v = m_formato.groups()
                        nom_v = re.sub(r"\bvolcano\b", "", nom_v, flags=re.I).strip()
                        titulo_limpio = f"Volcán {nom_v}: {act_v.strip()}"
                        ubicacion_v = lugar_v.strip()
                    else:
                        titulo_limpio = re.sub(r"\b([A-Z][a-zA-Z\s'-]+)\s+volcano\b", r"Volcán \1", titulo_raw)

                    lat_v = _a_float_seguro(datos.get("lat"))
                    lon_v = _a_float_seguro(datos.get("long") or datos.get("lon"))
                    if lat_v is None or lon_v is None:
                        lat_v, lon_v, ubicacion_v = _ubicar_volcan(f"{titulo_raw} {ubicacion_v}", ubicacion_v)

                    es_roja = bool(re.search(r"\b(major|large\s+explosion|red|evacuat\w*|paroxysm\w*|pyroclastic)\b", f"{tit_low} {desc_raw.lower()}"))
                    uid = hashlib.md5(link_raw.encode("utf-8")).hexdigest()[:10]
                    volcanes.append({
                        "id": f"vd_{uid}",
                        "categoria": "VOLCÁN",
                        "nivel": "ROJA" if es_roja else "NARANJA",
                        "titulo": titulo_limpio[:110],
                        "ubicacion": ubicacion_v,
                        "magnitud": "Erupción / Ceniza" if "ash" in tit_low or "erupt" in tit_low else "Actividad Volcánica",
                        "lat": lat_v,
                        "lon": lon_v,
                        "fuente": "VolcanoDiscovery",
                    })
                    if len(volcanes) >= 6:
                        break
                if volcanes:
                    return volcanes, True
        except Exception as e:
            print(f"[VolcanoDiscovery RSS] {url_vd}: {e}")

    try:
        r_hans = await client.get("https://volcanoes.usgs.gov/hans-public/api/volcano/getElevatedVolcanoes", timeout=8.0)
        if r_hans.status_code == 200 and isinstance(r_hans.json(), list):
            for v in r_hans.json()[:6]:
                color = str(v.get("color_code") or "YELLOW").upper()
                if color not in ("ORANGE", "RED", "YELLOW"):
                    continue
                nombre = str(v.get("volcano_name") or "Volcán en vigilancia").strip()
                obs = str(v.get("obs_abbr") or "EE. UU.").upper()
                lat_v = _a_float_seguro(v.get("latitude"))
                lon_v = _a_float_seguro(v.get("longitude"))
                vnum = v.get("vnum") or hashlib.md5(nombre.encode()).hexdigest()[:8]
                volcanes.append({
                    "id": f"hans_volc_{vnum}_{color}",
                    "categoria": "VOLCÁN",
                    "nivel": "ROJA" if color == "RED" else ("NARANJA" if color == "ORANGE" else "AMARILLA"),
                    "titulo": f"Volcán {nombre} ({color})",
                    "ubicacion": f"Estados Unidos • Obs. {obs}",
                    "magnitud": f"Código {color}",
                    "lat": lat_v,
                    "lon": lon_v,
                    "fuente": "VolcanoDiscovery / USGS HANS",
                })
            if volcanes:
                return volcanes, True
    except Exception as e:
        print(f"[USGS HANS Volcanes] {e}")

    return volcanes, enlace_ok


async def consultar_nasa_eonet_con_respaldo(client: httpx.AsyncClient) -> tuple[list, bool]:
    eventos = []
    mapa_cat = {
        "severe storms": "ONDAS / VAGUADAS",
        "floods": "INUNDACIÓN",
        "landslides": "DESLIZAMIENTO",
        "wildfires": "INCENDIO",
        "volcanoes": "VOLCÁN",
    }

    for url_api in (
        "https://eonet.gsfc.nasa.gov/api/v3/events?status=open&category=floods,severeStorms,volcanoes,landslides,wildfires&limit=12",
        "https://eonet.gsfc.nasa.gov/api/v3/events?status=open&limit=10",
    ):
        try:
            r = await client.get(url_api, timeout=7.0)
            if r.status_code == 200 and "json" in r.headers.get("content-type", "").lower():
                for ev in (r.json().get("events") or [])[:12]:
                    titulo_raw = str(ev.get("title") or "").strip()
                    if not titulo_raw or re.search(r"\b(prescribed\s+fire|rx-)\b", titulo_raw, re.I):
                        continue
                    cat_title = str(((ev.get("categories") or [{}])[0]).get("title") or "Severe Storms").lower()
                    cat_canon = mapa_cat.get(cat_title, "ONDAS / VAGUADAS")
                    geoms = ev.get("geometry") or ev.get("geometries") or []
                    coords = (geoms[0].get("coordinates") if geoms and isinstance(geoms[0], dict) else None) or []
                    lon = _a_float_seguro(coords[0] if len(coords) > 0 else None)
                    lat = _a_float_seguro(coords[1] if len(coords) > 1 else None)
                    partes = [p.strip() for p in titulo_raw.split(",") if p.strip()]
                    eventos.append({
                        "id": f"eonet_{ev.get('id')}",
                        "categoria": cat_canon,
                        "nivel": "NARANJA" if cat_canon == "VOLCÁN" else "AMARILLA",
                        "titulo": partes[0] if len(partes) >= 2 else titulo_raw,
                        "ubicacion": ", ".join(partes[1:]) if len(partes) >= 2 else "Monitoreo Global NASA",
                        "lat": lat,
                        "lon": lon,
                        "fuente": "NASA EONET",
                    })
                return eventos[:6], True
        except Exception:
            continue

    try:
        r_eo = await client.get("https://earthobservatory.nasa.gov/topic/natural-event", timeout=8.0)
        if r_eo.status_code == 200:
            html_eo = _decodificar_html(r_eo)
            bloques_titulos = re.findall(
                r"<h[23][^>]*>\s*(?:<a[^>]*>)?([^<]{8,110})(?:</a>)?\s*</h[23]>",
                html_eo,
                flags=re.I,
            )
            vistos_tit = set()
            for raw_t in bloques_titulos:
                tit = html_lib.unescape(re.sub(r"\s+", " ", raw_t)).strip()
                t_low = tit.lower()
                if tit in vistos_tit or any(ign in t_low for ign in ("artemis", "astronaut", "europa clipper", "hubble", "dragonfly", "skywatching", "moon", "highlights")):
                    continue
                if any(k in t_low for k in ("flood", "water surges", "rains swamp", "deluge")):
                    cat_c = "INUNDACIÓN"
                elif any(k in t_low for k in ("eruption", "volcan", "shivel", "etna", "plume", "iwo jima")):
                    cat_c = "VOLCÁN"
                elif any(k in t_low for k in ("fire", "fires", "wildfire", "burn", "smoke")):
                    cat_c = "INCENDIO"
                elif "landslide" in t_low:
                    cat_c = "DESLIZAMIENTO"
                elif any(k in t_low for k in ("cyclone", "hurricane", "typhoon", "storm", "nor'easter", "waters")):
                    cat_c = "ONDAS / VAGUADAS"
                else:
                    continue

                vistos_tit.add(tit)
                lat_v, lon_v, lugar_v = None, None, "NASA Earth Observatory"
                for clave, (clat, clon, cpais) in COORDENADAS_VOLCANES.items():
                    if clave in t_low:
                        lat_v, lon_v, lugar_v = clat, clon, cpais
                        break

                uid = hashlib.md5(tit.encode("utf-8")).hexdigest()[:10]
                eventos.append({
                    "id": f"nasa_eo_{uid}",
                    "categoria": cat_c,
                    "nivel": "NARANJA" if cat_c == "VOLCÁN" else "AMARILLA",
                    "titulo": tit,
                    "ubicacion": lugar_v,
                    "lat": lat_v,
                    "lon": lon_v,
                    "fuente": "NASA EONET / Earth Observatory",
                })
                if len(eventos) >= 5:
                    break
            return eventos, True
    except Exception as e:
        print(f"[NASA Earth Observatory] {e}")

    return eventos, False


async def consultar_gdacs_mundial(client: httpx.AsyncClient) -> tuple[list, bool]:
    eventos = []
    enlace_ok = False
    mapa_tipo = {
        "FL": "INUNDACIÓN",
        "TC": "ONDAS / VAGUADAS",
        "VO": "VOLCÁN",
        "TS": "TSUNAMI",
    }
    mapa_nivel = {"RED": "ROJA", "ORANGE": "NARANJA", "GREEN": "AMARILLA"}

    # 1. Canal ligero 7 días de GDACS ONU (respuesta rápida)
    for url_rss in (
        "https://www.gdacs.org/xml/rss_7d.xml",
        "https://www.gdacs.org/xml/rss.xml",
    ):
        try:
            r_rss = await client.get(url_rss, timeout=12.0)
            if r_rss.status_code == 200 and b"<rss" in r_rss.content[:400]:
                enlace_ok = True
                root = ET.fromstring(r_rss.content.lstrip())
                items_xml = []
                for item in root.findall(".//item"):
                    datos_item = {c.tag.split("}")[-1].lower(): (c.text or "").strip() for c in item}
                    etype = datos_item.get("eventtype", "").upper()
                    if etype not in mapa_tipo:
                        continue
                    lat = _a_float_seguro(datos_item.get("lat"))
                    lon = _a_float_seguro(datos_item.get("long"))
                    if (lat is None or lon is None) and datos_item.get("point"):
                        partes_pt = datos_item["point"].split()
                        if len(partes_pt) >= 2:
                            lat, lon = _a_float_seguro(partes_pt[0]), _a_float_seguro(partes_pt[1])
                    alerta_raw = datos_item.get("alertlevel", "Green").upper()
                    pais = datos_item.get("country") or "Monitoreo Global"
                    titulo = datos_item.get("title") or f"{mapa_tipo[etype]} en {pais}"
                    ev_id = datos_item.get("eventid") or hashlib.md5(titulo.encode("utf-8")).hexdigest()[:10]
                    ep_id = datos_item.get("episodeid", "1")
                    items_xml.append({
                        "es_inundacion": 0 if etype == "FL" else 1,
                        "ev": {
                            "id": f"gdacs_rss_{etype}_{ev_id}_{ep_id}",
                            "categoria": mapa_tipo[etype],
                            "nivel": mapa_nivel.get(alerta_raw, "AMARILLA"),
                            "titulo": titulo.split(" - ")[0].strip(),
                            "ubicacion": pais,
                            "magnitud": f"GDACS {alerta_raw.title()}",
                            "lat": lat,
                            "lon": lon,
                            "fuente": "GDACS ONU",
                        },
                    })
                items_xml.sort(key=lambda x: x["es_inundacion"])
                if items_xml:
                    return [x["ev"] for x in items_xml[:8]], True
                break
        except Exception as e:
            print(f"[GDACS RSS] {url_rss}: {e}")

    # 2. Respaldo API GeoJSON MAP activa de GDACS ONU
    try:
        r_map = await client.get(
            "https://www.gdacs.org/gdacsapi/api/events/geteventlist/MAP",
            headers={"Accept": "application/json"},
            timeout=10.0,
        )
        if r_map.status_code == 200 and "json" in r_map.headers.get("content-type", "").lower():
            enlace_ok = True
            features = r_map.json().get("features", [])
            features.sort(key=lambda f: 0 if str((f.get("properties") or {}).get("eventtype", "")).upper() == "FL" else 1)
            for feat in features[:10]:
                props = feat.get("properties") or {}
                etype = str(props.get("eventtype") or "").upper()
                if etype not in mapa_tipo:
                    continue
                coords = (feat.get("geometry") or {}).get("coordinates") or []
                lon = _a_float_seguro(coords[0] if len(coords) > 0 else None)
                lat = _a_float_seguro(coords[1] if len(coords) > 1 else None)
                pais = str(props.get("country") or "Monitoreo Global").strip()
                nombre = str(props.get("name") or props.get("eventname") or mapa_tipo[etype]).strip()
                alerta_raw = str(props.get("alertlevel") or "Green").upper()
                ev_id = f"gdacs_{etype}_{props.get('eventid', '')}_{props.get('episodeid', '')}"
                eventos.append({
                    "id": ev_id,
                    "categoria": mapa_tipo[etype],
                    "nivel": mapa_nivel.get(alerta_raw, "AMARILLA"),
                    "titulo": nombre,
                    "ubicacion": pais,
                    "magnitud": f"GDACS {alerta_raw.title()}",
                    "lat": lat,
                    "lon": lon,
                    "fuente": "GDACS ONU",
                })
            if eventos:
                return eventos[:8], True
    except Exception as e:
        print(f"[GDACS MAP] {e}")

    # 3. Respaldo adicional ReliefWeb ONU OCHA para Inundaciones Mundiales
    try:
        r_rw = await client.get(
            "https://api.reliefweb.int/v1/disasters",
            params={
                "appname": "utee-sucre",
                "profile": "list",
                "preset": "latest",
                "filter[field]": "type.code",
                "filter[value]": "FL",
                "limit": 5,
            },
            headers={"Accept": "application/json"},
            timeout=9.0,
        )
        if r_rw.status_code == 200:
            enlace_ok = True
            for item in (r_rw.json().get("data") or [])[:5]:
                fields = item.get("fields") or {}
                nombre = str(fields.get("name") or "Inundación en monitoreo").strip()
                paises = fields.get("country") or []
                pais = str(paises[0].get("name") if paises and isinstance(paises[0], dict) else "Monitoreo Global")
                eventos.append({
                    "id": f"ocha_fl_{item.get('id')}",
                    "categoria": "INUNDACIÓN",
                    "nivel": "NARANJA",
                    "titulo": nombre,
                    "ubicacion": pais,
                    "magnitud": "ONU OCHA Activo",
                    "lat": None,
                    "lon": None,
                    "fuente": "GDACS / ONU OCHA",
                })
            if eventos:
                return eventos, True
    except Exception as e:
        print(f"[ONU OCHA Floods] {e}")

    return eventos, enlace_ok


async def consultar_clima_nacional_regiones(client: httpx.AsyncClient) -> tuple[list, list, dict, bool]:
    regiones_out = []
    alertas_hidro = []
    clima_central_compat = {}

    try:
        lats = ",".join(str(r[3]) for r in REGIONALES_CLIMA_VE)
        lons = ",".join(str(r[4]) for r in REGIONALES_CLIMA_VE)
        resp = await client.get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": lats,
                "longitude": lons,
                "timezone": "America/Caracas",
                "current": "temperature_2m,precipitation,weather_code,wind_speed_10m",
                "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max",
                "forecast_days": 1,
            },
            timeout=9.0,
        )
        if resp.status_code != 200:
            return regiones_out, alertas_hidro, clima_central_compat, False

        bloques = resp.json()
        if isinstance(bloques, dict):
            bloques = [bloques]

        hora_clave = datetime.now().strftime("%Y%m%d_%H")
        for idx, meta in enumerate(REGIONALES_CLIMA_VE):
            if idx >= len(bloques):
                break
            id_reg, nom_redi, estados_str, lat_r, lon_r = meta
            item = bloques[idx] or {}
            cur = item.get("current") or {}
            daily = item.get("daily") or {}

            temp = round(float(cur.get("temperature_2m") or 0.0), 1)
            lluvia = round(float(cur.get("precipitation") or 0.0), 2)
            viento = round(float(cur.get("wind_speed_10m") or 0.0), 1)
            wcode = int(cur.get("weather_code") or 0)
            condicion = _texto_clima_codigo(wcode)

            t_max_arr = daily.get("temperature_2m_max") or [temp]
            t_min_arr = daily.get("temperature_2m_min") or [temp]
            prob_arr = daily.get("precipitation_probability_max") or [0]
            prob_val = int(prob_arr[0] if prob_arr and prob_arr[0] is not None else 0)

            reg_obj = {
                "id": id_reg,
                "codigo": f"redi_{id_reg}",
                "region": nom_redi,
                "estados": estados_str,
                "cobertura": estados_str,
                "lat": lat_r,
                "lon": lon_r,
                "temp": temp,
                "temp_min": round(float(t_min_arr[0] if t_min_arr and t_min_arr[0] is not None else temp), 1),
                "temp_max": round(float(t_max_arr[0] if t_max_arr and t_max_arr[0] is not None else temp), 1),
                "lluvia": lluvia,
                "prob_lluvia": prob_val,
                "prob_lluvia_max": prob_val,
                "viento": viento,
                "weather_code": wcode,
                "condicion": condicion,
            }
            regiones_out.append(reg_obj)

            if id_reg == "central":
                clima_central_compat = {"current": cur}

            ubicacion_redi = f"Venezuela • {nom_redi} ({estados_str})"
            if lluvia >= 10.0:
                alertas_hidro.append({
                    "id": f"hidro_inund_{id_reg}_{hora_clave}",
                    "categoria": "INUNDACIÓN",
                    "nivel": "ROJA" if lluvia >= 20.0 else "NARANJA",
                    "titulo": f"Precipitaciones intensas en {nom_redi} ({lluvia:.1f} mm)",
                    "ubicacion": ubicacion_redi,
                    "magnitud": f"{lluvia:.1f} mm • Viento {viento:.0f} km/h",
                    "lat": lat_r,
                    "lon": lon_r,
                    "fuente": "INAMEH / Monitoreo Regional VE",
                })
            elif lluvia >= 2.5 or wcode in (80, 81, 82, 95, 96, 99):
                alertas_hidro.append({
                    "id": f"hidro_vag_{id_reg}_{hora_clave}",
                    "categoria": "ONDAS / VAGUADAS",
                    "nivel": "NARANJA" if wcode >= 95 else "AMARILLA",
                    "titulo": f"{condicion} en {nom_redi} ({lluvia:.1f} mm)",
                    "ubicacion": ubicacion_redi,
                    "magnitud": f"{lluvia:.1f} mm • Viento {viento:.0f} km/h",
                    "lat": lat_r,
                    "lon": lon_r,
                    "fuente": "INAMEH / Monitoreo Regional VE",
                })

        return regiones_out, alertas_hidro, clima_central_compat, True
    except Exception as e:
        print(f"[CLIMA 8 REDI VE] {e}")
        return regiones_out, alertas_hidro, clima_central_compat, False


async def _verificar_inameh(client: httpx.AsyncClient) -> bool:
    try:
        r_ina = await client.get("http://www.inameh.gob.ve/", timeout=6.0)
        return r_ina.status_code < 400
    except Exception:
        return False


async def _consultar_usgs_respaldo_ve(client: httpx.AsyncClient) -> tuple[list, bool]:
    sismos_u = []
    try:
        hace_48h = (datetime.now(timezone.utc) - timedelta(hours=48)).strftime("%Y-%m-%dT%H:%M:%S")
        r_usgs = await client.get(
            "https://earthquake.usgs.gov/fdsnws/event/1/query",
            params={
                "format": "geojson",
                "starttime": hace_48h,
                "minlatitude": 0.5,
                "maxlatitude": 12.5,
                "minlongitude": -73.5,
                "maxlongitude": -59.5,
                "minmagnitude": 1.5,
            },
            timeout=8.0,
        )
        if r_usgs.status_code == 200:
            for feat in r_usgs.json().get("features", [])[:15]:
                props = feat.get("properties", {})
                coords = feat.get("geometry", {}).get("coordinates", [None, None, None])
                mag = _a_float_seguro(props.get("mag"))
                prof = _a_float_seguro(coords[2] if len(coords) > 2 else None)
                if mag is None:
                    continue
                sismos_u.append({
                    "id": f"usgs_ve_{feat.get('id')}",
                    "titulo": f"Sismo M {mag:.1f}",
                    "magnitud": f"M {mag:.1f}",
                    "mag_num": mag,
                    "ubicacion": f"Venezuela • {props.get('place', 'Región nacional')}",
                    "lat": coords[1] if len(coords) > 1 else None,
                    "lon": coords[0] if len(coords) > 0 else None,
                    "profundidad": f"{prof:.1f} km" if prof and prof > 0 else "",
                    "fuente": "USGS / Monitoreo Sísmico VE",
                })
            return sismos_u, True
    except Exception as e:
        print(f"[USGS VE] {e}")
    return sismos_u, False


async def despachar_mensaje_telegram(texto: str) -> dict:
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        print(f"[TELEGRAM SIN CREDENCIALES]\n{texto}\n")
        return {"telegram_ok": False, "detail": "Configure TELEGRAM_TOKEN y TELEGRAM_CHAT_ID"}

    texto_envio = texto[:4090]
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"

    async with TELEGRAM_LOCK:
        try:
            async with httpx.AsyncClient(timeout=12.0) as client:
                resp = await client.post(url, json={"chat_id": TELEGRAM_CHAT_ID, "text": texto_envio})
                data = resp.json() if resp.content else {}

                # Si Telegram pide pausa breve por ráfaga (429), esperar y reintentar
                if resp.status_code == 429:
                    espera = float(data.get("parameters", {}).get("retry_after", 2))
                    await asyncio.sleep(min(espera, 5.0))
                    resp = await client.post(url, json={"chat_id": TELEGRAM_CHAT_ID, "text": texto_envio})
                    data = resp.json() if resp.content else {}

                # Si el grupo migró a supergrupo
                nuevo_id = data.get("parameters", {}).get("migrate_to_chat_id")
                if not data.get("ok") and nuevo_id:
                    resp = await client.post(url, json={"chat_id": str(nuevo_id), "text": texto_envio})
                    data = resp.json() if resp.content else {}

                # Si es un grupo estándar sin prefijo 100
                desc_lower = str(data.get("description", "")).lower()
                if (
                    not data.get("ok")
                    and "chat not found" in desc_lower
                    and TELEGRAM_CHAT_ID.startswith("-100")
                    and len(TELEGRAM_CHAT_ID) > 4
                ):
                    chat_id_estandar = "-" + TELEGRAM_CHAT_ID[4:]
                    resp_alt = await client.post(url, json={"chat_id": chat_id_estandar, "text": texto_envio})
                    data_alt = resp_alt.json() if resp_alt.content else {}
                    if resp_alt.status_code == 200 and data_alt.get("ok"):
                        resp, data = resp_alt, data_alt

                await asyncio.sleep(0.35)

                if resp.status_code == 200 and data.get("ok", False):
                    return {"telegram_ok": True, "status": 200}

                motivo = data.get("description") or f"HTTP {resp.status_code}"
                print(f"[ERROR TELEGRAM API] {resp.status_code}: {motivo}")
                return {
                    "telegram_ok": False,
                    "status": resp.status_code,
                    "error": motivo,
                    "detail": motivo,
                }
        except Exception as exc:
            print(f"[EXCEPCIÓN TELEGRAM] {exc}")
            return {"telegram_ok": False, "error": str(exc), "detail": str(exc)}


from fastapi.responses import Response

HEADERS_NO_CACHE = {
    "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
    "Pragma": "no-cache",
    "Expires": "0",
}


def _es_solicitud_movil(request: Request) -> bool:
    ua = (request.headers.get("user-agent") or "").lower()
    claves_movil = (
        "android",
        "iphone",
        "ipad",
        "ipod",
        "mobile",
        "iemobile",
        "opera mini",
        "blackberry",
        "webos",
    )
    return any(c in ua for c in claves_movil)


@app.get("/")
async def servir_inicio(request: Request):
    forzar = (request.query_params.get("vista") or "").strip().lower()
    ruta_movil = BASE_DIR / "movil.html"
    ruta_pc = BASE_DIR / "index.html"

    if forzar == "movil" and ruta_movil.exists():
        return FileResponse(ruta_movil, headers=HEADERS_NO_CACHE)
    if forzar == "pc":
        return FileResponse(ruta_pc, headers=HEADERS_NO_CACHE)

    if _es_solicitud_movil(request) and ruta_movil.exists():
        return FileResponse(ruta_movil, headers=HEADERS_NO_CACHE)

    return FileResponse(ruta_pc, headers=HEADERS_NO_CACHE)


@app.get("/movil")
@app.get("/movil.html")
async def servir_vista_movil():
    ruta_movil = BASE_DIR / "movil.html"
    if ruta_movil.exists():
        return FileResponse(ruta_movil, headers=HEADERS_NO_CACHE)
    return FileResponse(BASE_DIR / "index.html", headers=HEADERS_NO_CACHE)


@app.get("/pc")
@app.get("/index.html")
async def servir_vista_pc():
    return FileResponse(BASE_DIR / "index.html", headers=HEADERS_NO_CACHE)


@app.get("/operador-utee.jpg")
async def servir_operador_utee_jpg():
    for archivo in ("operador-utee.jpg", "operador-utee.png", "avatar_operador.png"):
        ruta = BASE_DIR / archivo
        if ruta.exists():
            return FileResponse(ruta)
    return JSONResponse({"detail": "No encontrado"}, status_code=404)


@app.get("/sw.js")
async def servir_sw_limpio():
    js_limpio = (
        "self.addEventListener('install', () => self.skipWaiting());\n"
        "self.addEventListener('activate', (e) => {\n"
        "  e.waitUntil(\n"
        "    caches.keys().then((ks) => Promise.all(ks.map((k) => caches.delete(k))))\n"
        "      .then(() => self.clients.claim())\n"
        "  );\n"
        "});\n"
    )
    return Response(content=js_limpio, media_type="application/javascript", headers=HEADERS_NO_CACHE)


@app.get("/favicon.ico")
async def servir_favicon():
    for candidato in ("escudo.jpg", "operador-utee.png"):
        ruta = BASE_DIR / candidato
        if ruta.exists():
            return FileResponse(ruta)
    return JSONResponse({"detail": "Sin ícono"}, status_code=204)


@app.get("/escudo.jpg")
async def servir_escudo():
    ruta = BASE_DIR / "escudo.jpg"
    if ruta.exists():
        return FileResponse(ruta)
    return JSONResponse({"detail": "No encontrado"}, status_code=404)


@app.get("/operador-utee.png")
async def servir_operador_utee():
    for archivo in ("operador-utee.png", "operador-utee.jpg", "avatar_operador.png"):
        ruta = BASE_DIR / archivo
        if ruta.exists():
            return FileResponse(ruta)
    return JSONResponse({"detail": "No encontrado"}, status_code=404)


@app.get("/venezuela_geo.json")
async def servir_geo_venezuela():
    ruta = BASE_DIR / "venezuela_geo.json"
    if ruta.exists():
        return FileResponse(ruta)
    return JSONResponse([], status_code=200)


@app.post("/api/autenticar")
async def autenticar_usuario(request: Request):
    datos = await request.json()
    rol = str(datos.get("rol", "redi")).strip().lower()
    password = str(datos.get("password", "")).strip()

    if not password:
        return JSONResponse({"ok": False, "error": "Debe ingresar la contraseña."}, status_code=401)

    if rol == "comandante":
        if password != CLAVE_COMANDANTE:
            return JSONResponse(
                {"ok": False, "error": "Contraseña de Nivel Central / Comandante incorrecta."},
                status_code=401,
            )
    else:
        if password != CLAVE_REDI and password != CLAVE_COMANDANTE:
            return JSONResponse(
                {"ok": False, "error": "Contraseña de acceso REDI incorrecta."},
                status_code=401,
            )

    return {"ok": True, "rol": rol}


@app.get("/api/probar-funvisis")
async def probar_funvisis():
    async with httpx.AsyncClient(timeout=15.0, follow_redirects=True, verify=False, headers=HEADERS_NAVEGADOR) as client:
        sismos, ok = await consultar_sismos_funvisis(client)
        return {"funvisis_conectado": ok, "total_recientes": len(sismos), "sismos": sismos}


@app.get("/api/monitoreo-nacional")
async def monitoreo_nacional():
    async with httpx.AsyncClient(timeout=15.0, follow_redirects=True, verify=False, headers=HEADERS_NAVEGADOR) as client:
        (
            (sismos_ve, fun_ok),
            (sismos_globalquake, gq_ok),
            (volcanes_discovery, vd_ok),
            (eventos_gdacs, gdacs_ok),
            (eventos_eonet, eonet_ok),
            (clima_regiones, alertas_hidro_ve, clima_data, om_ok),
            (sismos_usgs_ve, usgs_ok),
            ina_ok,
        ) = await asyncio.gather(
            consultar_sismos_funvisis(client),
            consultar_globalquake_emsc(client),
            consultar_volcanodiscovery(client),
            consultar_gdacs_mundial(client),
            consultar_nasa_eonet_con_respaldo(client),
            consultar_clima_nacional_regiones(client),
            _consultar_usgs_respaldo_ve(client),
            _verificar_inameh(client),
        )

    if not sismos_ve and sismos_usgs_ve:
        sismos_ve = sismos_usgs_ve

    return {
        "sismos": sismos_ve,
        "sismos_globalquake": sismos_globalquake,
        "volcanes_discovery": volcanes_discovery,
        "eventos_volcanes": volcanes_discovery,
        "eventos_gdacs": eventos_gdacs,
        "eventos_eonet": eventos_eonet,
        "clima_regiones": clima_regiones,
        "alertas_hidro_ve": alertas_hidro_ve,
        "clima": clima_data,
        "enlaces": {
            "funvisis": fun_ok,
            "inameh": bool(ina_ok or om_ok),
            "globalquake": gq_ok,
            "volcano_discovery": vd_ok,
            "volcanodiscovery": vd_ok,
            "gdacs": gdacs_ok,
            "usgs": usgs_ok,
            "eonet": eonet_ok,
            "open_meteo": om_ok,
        },
    }


@app.post("/api/alerta-telegram")
async def enviar_alerta_telegram(request: Request):
    try:
        payload = await request.json()
    except Exception:
        return JSONResponse({"telegram_ok": False, "error": "JSON inválido"}, status_code=400)

    texto = str(payload.get("mensaje") or payload.get("mensaje_markdown") or "").strip()
    if not texto:
        return JSONResponse({"telegram_ok": False, "error": "Mensaje vacío"}, status_code=400)

    return await despachar_mensaje_telegram(texto)


@app.get("/api/probar-telegram")
async def probar_telegram():
    hora_ve = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
    mensaje = (
        f"✅ PRUEBA DE ENLACE OPERATIVO UTEE SUCRE\n"
        f"Canal de alertas Telegram conectado correctamente.\n"
        f"Hora local: {hora_ve}"
    )
    return await despachar_mensaje_telegram(mensaje)
 # ================= PARCHE DIRECTO GDACS ONU + GLOFAS INUNDACIONES =================
CUENCAS_INUNDACION_MUNDIAL = [
    ("Río Orinoco • Ciudad Bolívar", "Venezuela • Estado Bolívar", 8.1200, -63.5500),
    ("Río Apure • San Fernando", "Venezuela • Estado Apure", 7.8878, -67.4724),
    ("Río Magdalena • Barrancabermeja", "Colombia", 7.0653, -73.8547),
    ("Cuenca Amazónica • Manaos", "Brasil", -3.1190, -60.0217),
    ("Río Paraná • Corrientes", "Argentina", -27.4692, -58.8306),
    ("Río Misisipi • Nueva Orleans", "Estados Unidos", 29.9511, -90.0715),
    ("Río Danubio • Budapest", "Hungría", 47.4979, 19.0402),
    ("Río Brahmaputra • Guwahati", "India / Bangladés", 26.1445, 91.7362),
    ("Río Mekong • Nom Pen", "Camboya / Vietnam", 11.5564, 104.9282),
    ("Río Yangtsé • Wuhan", "China", 30.5928, 114.3055),
]


async def consultar_gdacs_mundial(client: httpx.AsyncClient):
    eventos = []
    enlace_ok = False
    mapa_tipo = {"FL": "INUNDACIÓN", "TC": "ONDAS / VAGUADAS", "VO": "VOLCÁN", "TS": "TSUNAMI"}
    mapa_nivel = {"RED": "ROJA", "ORANGE": "NARANJA", "GREEN": "AMARILLA"}

    # 1. Espejos RSS rápidos de GDACS ONU
    for url_rss in (
        "https://www.gdacs.org/contentdata/xml/rss.xml",
        "https://www.gdacs.org/xml/rss_7d.xml",
        "https://www.gdacs.org/xml/rss.xml",
    ):
        try:
            r_rss = await client.get(url_rss, timeout=12.0)
            if r_rss.status_code == 200 and b"<item" in r_rss.content:
                enlace_ok = True
                texto_xml = r_rss.content.decode("utf-8", errors="ignore").lstrip("\ufeff \t\r\n")
                root = ET.fromstring(texto_xml)
                items_xml = []
                for item in root.findall(".//item"):
                    datos_item = {c.tag.split("}")[-1].lower(): (c.text or "").strip() for c in item}
                    etype = datos_item.get("eventtype", "").upper()
                    if etype not in mapa_tipo:
                        continue
                    lat = _a_float_seguro(datos_item.get("lat"))
                    lon = _a_float_seguro(datos_item.get("long"))
                    if (lat is None or lon is None) and datos_item.get("point"):
                        pts = datos_item["point"].split()
                        if len(pts) >= 2:
                            lat, lon = _a_float_seguro(pts[0]), _a_float_seguro(pts[1])
                    alerta_raw = datos_item.get("alertlevel", "Green").upper()
                    pais = datos_item.get("country") or "Monitoreo Global"
                    titulo = datos_item.get("title") or f"{mapa_tipo[etype]} en {pais}"
                    ev_id = datos_item.get("eventid") or hashlib.md5(titulo.encode("utf-8")).hexdigest()[:10]
                    ep_id = datos_item.get("episodeid", "1")
                    items_xml.append({
                        "es_inundacion": 0 if etype == "FL" else 1,
                        "ev": {
                            "id": f"gdacs_rss_{etype}_{ev_id}_{ep_id}",
                            "categoria": mapa_tipo[etype],
                            "nivel": mapa_nivel.get(alerta_raw, "AMARILLA"),
                            "titulo": titulo.split(" - ")[0].strip(),
                            "ubicacion": pais,
                            "magnitud": f"GDACS {alerta_raw.title()}",
                            "lat": lat,
                            "lon": lon,
                            "fuente": "GDACS ONU",
                        },
                    })
                items_xml.sort(key=lambda x: x["es_inundacion"])
                if items_xml:
                    return [x["ev"] for x in items_xml[:8]], True
                break
        except Exception:
            continue

    # 2. Red Hidrológica Mundial GloFAS (Inundaciones y crecidas fluviales en tiempo real)
    try:
        lats = ",".join(str(c[2]) for c in CUENCAS_INUNDACION_MUNDIAL)
        lons = ",".join(str(c[3]) for c in CUENCAS_INUNDACION_MUNDIAL)
        r_fl = await client.get(
            "https://flood-api.open-meteo.com/v1/flood",
            params={
                "latitude": lats,
                "longitude": lons,
                "daily": "river_discharge,river_discharge_mean",
                "past_days": 1,
                "forecast_days": 2,
            },
            timeout=9.0,
        )
        if r_fl.status_code == 200:
            enlace_ok = True
            bloques = r_fl.json()
            if isinstance(bloques, dict):
                bloques = [bloques]
            fecha_clave = datetime.now().strftime("%Y%m%d")
            for idx, (nom_rio, pais_rio, lat_r, lon_r) in enumerate(CUENCAS_INUNDACION_MUNDIAL):
                if idx >= len(bloques):
                    break
                daily = (bloques[idx] or {}).get("daily") or {}
                actuales = [x for x in (daily.get("river_discharge") or []) if x is not None]
                medias = [x for x in (daily.get("river_discharge_mean") or []) if x is not None]
                if not actuales or not medias:
                    continue
                q_act = float(actuales[-1])
                q_med = max(float(medias[-1]), 1.0)
                ratio = q_act / q_med
                if ratio >= 1.8 and q_act >= 150.0:
                    eventos.append({
                        "id": f"glofas_fl_{idx}_{fecha_clave}",
                        "categoria": "INUNDACIÓN",
                        "nivel": "ROJA" if ratio >= 3.0 else "NARANJA",
                        "titulo": f"Crecida fluvial en {nom_rio} ({q_act:,.0f} m³/s)",
                        "ubicacion": pais_rio,
                        "magnitud": f"Caudal {ratio:.1f}x sobre media",
                        "lat": lat_r,
                        "lon": lon_r,
                        "fuente": "GDACS / GloFAS Hidrología",
                    })
            return eventos[:6], True
    except Exception:
        pass

    return eventos, enlace_ok   
if __name__ == "__main__":
    import os
    import uvicorn
    os.chdir(os.path.dirname(os.path.abspath(__file__)))
    uvicorn.run("app:app", host="127.0.0.1", port=8000, reload=True)
