import asyncio
import base64
import hashlib
import hmac
import html as html_lib
import io
import json
import os
import re
import secrets
import time
import feedparser
from fastapi import APIRouter
from urllib.parse import urljoin
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

BASE_DIR = Path(__file__).resolve().parent

# Carga opcional desde archivo .env si existe en la carpeta del proyecto
ENV_PATH = BASE_DIR / ".env"
if ENV_PATH.exists():
    for raw_line in ENV_PATH.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))

# ==================== CIBERSEGURIDAD Y CONTROL DE SESIÓN ====================
SECRET_KEY_UTEE = (os.getenv("UTEE_SECRET_KEY") or secrets.token_hex(32)).encode("utf-8")
GITHUB_TOKEN_SYNC = os.getenv("GITHUB_TOKEN", "").strip()
GITHUB_REPO_SYNC = os.getenv("GITHUB_REPO", "joha89365-rgb/sala-situacional-utee").strip()

ARCHIVO_COMPENDIO = BASE_DIR / "bitacora_compendio_utee.json"
ARCHIVO_SESIONES = BASE_DIR / "bitacora_sesiones.json"
ARCHIVO_USUARIOS = BASE_DIR / "usuarios_utee.json"
ARCHIVO_VICTIMAS = BASE_DIR / "registro_victimas_insarag.json"
ARCHIVO_WORKSITES = BASE_DIR / "worksites_insarag.json"

INTENTOS_LOGIN_IP = {}  # {ip: [timestamps]}
SESIONES_ACTIVAS = {}   # {token_id: dict_sesion}

ROLES_LECTURA_COMPENDIO = {"creadora", "creador", "comandante", "segundo_cmdte", "segundo_comandante", "sala_situacional"}
ROLES_ADMIN_SEGURIDAD = {"creadora", "creador", "comandante"}
ROLES_OPERACION_CAMPO = {"creadora", "creador", "comandante", "segundo_cmdte", "segundo_comandante", "sala_situacional", "usar_terreno", "redi"}
MESES_ES = [
    "Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio",
    "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre",
]


def _hash_clave(clave: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", clave.encode("utf-8"), b"UTEE_SUCRE_SALT_2026", 120_000).hex()


def _cargar_json_seguro(ruta: Path, defecto):
    try:
        if ruta.exists():
            return json.loads(ruta.read_text(encoding="utf-8"))
    except Exception as e:
        print(f"[JSON Leer {ruta.name}] {e}")
    return defecto


_ULTIMO_PUSH_GH_POR_ARCHIVO: dict[str, float] = {}

async def _sincronizar_archivo_github(nombre_archivo: str, contenido_str: str, mensaje_commit: str):
    """Respalda JSON en GitHub con enfriamiento de 30 min para evitar reinicios 502 en Render."""
    if not GITHUB_TOKEN_SYNC:
        return
    ahora_m = time.time()
    # Evitar disparos continuos de Auto-Deploy en Render (máximo 1 respaldo cada 30 min por archivo)
    if (ahora_m - _ULTIMO_PUSH_GH_POR_ARCHIVO.get(nombre_archivo, 0.0)) < 1800:
        return
    _ULTIMO_PUSH_GH_POR_ARCHIVO[nombre_archivo] = ahora_m

    msg_final = mensaje_commit if "[skip ci]" in mensaje_commit else f"{mensaje_commit} [skip ci]"
    url = f"https://api.github.com/repos/{GITHUB_REPO_SYNC}/contents/{nombre_archivo}"
    headers = {
        "Authorization": f"Bearer {GITHUB_TOKEN_SYNC}",
        "Accept": "application/vnd.github+json",
    }
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            r_get = await client.get(url, headers=headers)
            sha = r_get.json().get("sha") if r_get.status_code == 200 else None
            payload = {
                "message": msg_final,
                "content": base64.b64encode(contenido_str.encode("utf-8")).decode("utf-8"),
            }
            if sha:
                payload["sha"] = sha
            await client.put(url, headers=headers, json=payload)
    except Exception as e:
        print(f"[GitHub Sync {nombre_archivo}] {e}")


def _guardar_json_persistente(ruta: Path, datos, sync_gh: bool = False, msg: str = "Actualización UTEE"):
    texto = json.dumps(datos, ensure_ascii=False, indent=2)
    ruta.write_text(texto, encoding="utf-8")
    if sync_gh and GITHUB_TOKEN_SYNC:
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(_sincronizar_archivo_github(ruta.name, texto, msg))
        except RuntimeError:
            pass


def _inicializar_usuarios_base():
    if ARCHIVO_USUARIOS.exists():
        return
    usuarios_iniciales = [
        {
            "cedula": "17754879",
            "nombre": "HILDA MANRIQUE RUIZ",
            "grado": "TCNEL",
            "rol": "creadora",
            "redi": "NIVEL CENTRAL",
            "clave_hash": _hash_clave(os.getenv("UTEE_CLAVE_CENTRAL", "UTEE2026Central")),
            "activo": True,
        },
        {
            "cedula": "10000001",
            "nombre": "COMANDANTE UTEE SUCRE",
            "grado": "CMDTE",
            "rol": "comandante",
            "redi": "NIVEL CENTRAL",
            "clave_hash": _hash_clave(os.getenv("UTEE_CLAVE_CENTRAL", "UTEE2026Central")),
            "activo": True,
        },
        {
            "cedula": "10000002",
            "nombre": "SEGUNDO COMANDANTE UTEE",
            "grado": "2DO CMDTE",
            "rol": "segundo_cmdte",
            "redi": "NIVEL CENTRAL",
            "clave_hash": _hash_clave(os.getenv("UTEE_CLAVE_2DO", "UTEE2026Segundo")),
            "activo": True,
        },
        {
            "cedula": "18302367",
            "nombre": "WILMER FERRER",
            "grado": "CC",
            "rol": "sala_situacional",
            "redi": "SALA SITUACIONAL",
            "clave_hash": _hash_clave(os.getenv("UTEE_CLAVE_SALA", "UTEE2026Sala")),
            "activo": True,
        },
        {
            "cedula": "20000001",
            "nombre": "OPERADOR USAR TERRENO",
            "grado": "USAR-01",
            "rol": "usar_terreno",
            "redi": "BRIGADA USAR CAMPO",
            "clave_hash": _hash_clave(os.getenv("UTEE_CLAVE_USAR", "UTEE2026Usar")),
            "activo": True,
        },
    ]
    _guardar_json_persistente(ARCHIVO_USUARIOS, usuarios_iniciales)


_inicializar_usuarios_base()


def _firmar_token_sesion(payload: dict) -> str:
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    b64 = base64.urlsafe_b64encode(raw).decode("utf-8")
    sig = hmac.new(SECRET_KEY_UTEE, b64.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{b64}.{sig}"


def _verificar_token_sesion(request: Request) -> dict | None:
    # 1. Validación por Token firmado X-UTEE-Token / Bearer
    auth = request.headers.get("X-UTEE-Token") or request.headers.get("Authorization", "").replace("Bearer ", "").strip()
    if auth and "." in auth:
        b64, sig = auth.rsplit(".", 1)
        esperado = hmac.new(SECRET_KEY_UTEE, b64.encode("utf-8"), hashlib.sha256).hexdigest()
        if hmac.compare_digest(sig, esperado):
            try:
                data = json.loads(base64.urlsafe_b64decode(b64.encode("utf-8")).decode("utf-8"))
                sid = data.get("sid")
                if not sid or (sid in SESIONES_ACTIVAS and not SESIONES_ACTIVAS[sid].get("revocada")):
                    return data
            except Exception:
                pass

    # 2. Respaldo directo con cabeceras X-Usuario-Utee y X-Clave-Utee del panel de Sala
    usu_hdr = (request.headers.get("X-Usuario-Utee") or "").strip().lower()
    clv_hdr = (request.headers.get("X-Clave-Utee") or "").strip()
    if not usu_hdr or not clv_hdr:
        return None

    clave_central = os.getenv("UTEE_CLAVE_CENTRAL", "UTEE2026Central")
    clave_creadora = os.getenv("UTEE_CLAVE_CREADORA") or os.getenv("UTEE_CLAVE_DISENADOR") or clave_central
    claves_validas_creadora = {clave_creadora, clave_central, "UTEE2026Disenador", "UTEE2026Dev"}
    clave_2do = os.getenv("UTEE_CLAVE_2DO", "UTEE2026Segundo")
    clave_sala = os.getenv("UTEE_CLAVE_SALA", "UTEE2026Sala")
    clave_redi = os.getenv("UTEE_CLAVE_REDI", "UTEE2026Redi")

    if usu_hdr in ("creadora", "creador") and clv_hdr in claves_validas_creadora:
        return {"cedula": "17754879", "nombre": "HILDA MANRIQUE RUIZ", "grado": "TCNEL", "rol": "creadora", "redi": "NIVEL CENTRAL"}
    if usu_hdr == "comandante" and clv_hdr in (clave_central, clave_creadora):
        return {"cedula": "10000001", "nombre": "COMANDANTE UTEE SUCRE", "grado": "CMDTE", "rol": "comandante", "redi": "NIVEL CENTRAL"}
    if usu_hdr in ("segundo_comandante", "segundo_cmdte") and clv_hdr in (clave_2do, clave_central):
        return {"cedula": "10000002", "nombre": "SEGUNDO COMANDANTE UTEE", "grado": "2DO CMDTE", "rol": "segundo_comandante", "redi": "NIVEL CENTRAL"}
    if usu_hdr == "sala_situacional" and clv_hdr in (clave_sala, clave_central):
        return {"cedula": "18302367", "nombre": "SALA SITUACIONAL", "grado": "GUARDIA", "rol": "sala_situacional", "redi": "SALA SITUACIONAL"}
    if usu_hdr == "usar_terreno" and clv_hdr in (os.getenv("UTEE_CLAVE_USAR", "UTEE-USAR-2026"), "UTEE-USAR-2026", clave_central):
        return {"cedula": "20000001", "nombre": "OPERADOR USAR TERRENO", "grado": "USAR", "rol": "usar_terreno", "redi": "OPERACIONES USAR"}    
    if usu_hdr.startswith("redi_") and clv_hdr in (clave_redi, clave_central):
        return {"cedula": "30000000", "nombre": usu_hdr.upper(), "grado": "OPERADOR", "rol": "redi", "redi": usu_hdr.upper()}

    # 3. Verificación contra usuarios registrados en usuarios_utee.json (por cédula o rol)
    clave_hash_in = _hash_clave(clv_hdr)
    for u in _cargar_json_seguro(ARCHIVO_USUARIOS, []):
        if not u.get("activo", True):
            continue
        rol_u = str(u.get("rol") or "").strip().lower()
        ced_u = str(u.get("cedula") or "").strip()
        coincide_usu = (
            usu_hdr == ced_u
            or usu_hdr == rol_u
            or (usu_hdr in ("creadora", "creador") and rol_u in ("creadora", "creador"))
            or (usu_hdr in ("segundo_comandante", "segundo_cmdte") and rol_u in ("segundo_comandante", "segundo_cmdte"))
        )
        if coincide_usu and hmac.compare_digest(str(u.get("clave_hash", "")), clave_hash_in):
            rol_norm = "creadora" if rol_u in ("creadora", "creador") else ("segundo_comandante" if rol_u in ("segundo_comandante", "segundo_cmdte") else rol_u)
            return {
                "cedula": ced_u,
                "nombre": u.get("nombre", "OPERADOR"),
                "grado": u.get("grado", ""),
                "rol": rol_norm,
                "redi": u.get("redi", "NIVEL CENTRAL"),
            }

    return None


app = FastAPI(title="UTEE Sucre - Sala Situacional")
from modulo_repliegue import router_repliegue
app.include_router(router_repliegue)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)
from fastapi.middleware.gzip import GZipMiddleware
app.add_middleware(GZipMiddleware, minimum_size=800)

@app.middleware("http")
async def middleware_seguridad_http(request: Request, call_next):
    ruta_low = request.url.path.lower()
    if any(ext in ruta_low for ext in (".env", "usuarios_utee.json", "bitacora_", "registro_victimas", "worksites_insarag")):
        return JSONResponse({"detail": "Acceso denegado por política de seguridad UTEE"}, status_code=403)
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Cache-Control"] = "no-store"
    return response


# ==================== GEOCERCA ESTRICTA NACIONAL VS INTERNACIONAL ====================
def _determinar_ambito_estricto(ubicacion: str, fuente: str, lat=None, lon=None) -> str:
    f_low = (fuente or "").lower()
    u_low = (ubicacion or "").lower()

    fuentes_ext = ("globalquake", "emsc", "gdacs", "volcanodiscovery", "usgs h", "oms", "ops", "paho", "nhc", "noaa", "eonet")
    paises_ext = (
        "colombia", "trinidad", "tobago", "brasil", "brazil", "guyana", "aruba", "curazao", "curacao",
        "granada", "ecuador", "peru", "perú", "chile", "argentina", "mexico", "méxico", "estados unidos",
        "united states", "indonesia", "malasia", "malaysia", "japon", "japón", "china", "rusia", "russia",
        "filipinas", "philippines", "italia", "islandia", "guatemala", "costa rica", "nicaragua", "india",
    )

    if any(p in u_low for p in paises_ext):
        return "internacional"

    if "venezuela" in u_low or "redi " in u_low or "funvisis" in f_low or "inameh" in f_low:
        if any(f in f_low for f in fuentes_ext) and "venezuela" not in u_low:
            return "internacional"
        return "nacional"

    if any(f in f_low for f in fuentes_ext):
        return "internacional"

    if lat is not None and lon is not None:
        if 0.65 <= float(lat) <= 12.20 and -73.38 <= float(lon) <= -59.80:
            return "nacional"
        return "internacional"

    return "internacional"


def _obtener_semana_mes_hlv(dt_ve: datetime) -> tuple[int, str, str]:
    semana_num = min(5, ((dt_ve.day - 1) // 7) + 1)
    nombre_mes = MESES_ES[dt_ve.month - 1]
    return dt_ve.year, nombre_mes, f"Semana {semana_num}"


# Credenciales de Telegram
TELEGRAM_TOKEN = (
    os.getenv("TELEGRAM_TOKEN")
    or os.getenv("TELEGRAM_BOT_TOKEN")
    or "9242196906:AAGzobvNPIzC6zYU9i3uaVgGtiil1I19qoA"
).strip()

TELEGRAM_CHAT_ID = (
    os.getenv("TELEGRAM_CHAT_ID")
    or "-1004378764314"
).strip()

HEADERS_NAVEGADOR = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml,application/json;q=0.9,*/*;q=0.8",
    "Accept-Language": "es-VE,es;q=0.9,en;q=0.8",
}

TELEGRAM_LOCK = asyncio.Lock()
ARCHIVO_MAPA_INAMEH_STATE = BASE_DIR / "inameh_mapa_riesgo_state.json"
ARCHIVO_MAPA_INAMEH_IMG = BASE_DIR / "inameh_mapa_riesgo_ultimo.jpg"
INAMEH_MAPA_RIESGO_URL = "http://inameh.gob.ve/web/mapariesgo.php"
_lock_mapa_inameh = asyncio.Lock()


def _cargar_estado_mapa_inameh() -> dict:
    estado = _cargar_json_seguro(ARCHIVO_MAPA_INAMEH_STATE, {})
    return estado if isinstance(estado, dict) else {}


def _guardar_estado_mapa_inameh(estado: dict) -> None:
    _guardar_json_persistente(ARCHIVO_MAPA_INAMEH_STATE, estado)


async def obtener_imagen_mapa_riesgo_inameh() -> tuple[bytes, str, str] | None:
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) UTEE-Sala-Situacional/1.0",
        "Referer": "http://inameh.gob.ve/web/",
    }
    try:
        async with httpx.AsyncClient(timeout=20.0, follow_redirects=True, verify=False) as client:
            resp = await client.get(INAMEH_MAPA_RIESGO_URL, headers=headers)
            resp.raise_for_status()
            html_txt = _decodificar_html(resp)

            m_validez = re.search(r"V[aá]lido para:\s*([^<\n|]+)", html_txt, flags=re.I)
            validez = html_lib.unescape(m_validez.group(1)).strip() if m_validez else ""

            candidatos = re.findall(r'<img[^>]+src=["\']([^"\']+)["\'][^>]*>', html_txt, flags=re.I)
            img_url = None
            for src in candidatos:
                low = src.lower()
                if any(k in low for k in ("riesgo", "incendio", "foco", "viirs", "mapariesgo")):
                    img_url = urljoin(INAMEH_MAPA_RIESGO_URL, src)
                    break
            if not img_url:
                for src in candidatos:
                    low = src.lower()
                    if not any(k in low for k in ("logo", "escudo", "banner", "facebook", "instagram", "youtube", "icon")):
                        img_url = urljoin(INAMEH_MAPA_RIESGO_URL, src)
                        break
            if not img_url:
                return None

            img_resp = await client.get(img_url, headers=headers)
            img_resp.raise_for_status()
            if "image" not in (img_resp.headers.get("content-type") or "").lower():
                return None

            return img_resp.content, img_url, validez
    except Exception as e:
        print(f"[INAMEH Mapa Riesgo] {e}")
        return None

async def _enviar_foto_mapa_inameh_telegram(img_bytes: bytes, caption: str) -> tuple[bool, str]:
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        return False, "Falta TELEGRAM_TOKEN o TELEGRAM_CHAT_ID"

    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendPhoto"

    async with TELEGRAM_LOCK:
        async with httpx.AsyncClient(timeout=25.0) as client:
            r = await client.post(
                url,
                data={"chat_id": TELEGRAM_CHAT_ID, "caption": caption[:1020]},
                files={"photo": ("inameh_riesgo_incendios.jpg", img_bytes, "image/jpeg")},
            )
            payload = r.json() if r.content else {}
            if r.status_code == 200 and payload.get("ok"):
                return True, "ok"
            return False, payload.get("description") or f"HTTP {r.status_code}"


HEADERS_NO_CACHE = {
    "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
    "Pragma": "no-cache",
    "Expires": "0",
}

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

PAISES_EPIDEMIOLOGIA = {
    "venezuela": (10.48, -66.90, "Venezuela"),
    "colombia": (4.71, -74.07, "Colombia"),
    "brasil": (-15.79, -47.88, "Brasil"),
    "brazil": (-15.79, -47.88, "Brasil"),
    "peru": (-12.04, -77.04, "Perú"),
    "perú": (-12.04, -77.04, "Perú"),
    "ecuador": (-0.18, -78.47, "Ecuador"),
    "argentina": (-34.60, -58.38, "Argentina"),
    "bolivia": (-16.50, -68.15, "Bolivia"),
    "mexico": (19.43, -99.13, "México"),
    "méxico": (19.43, -99.13, "México"),
    "united states": (38.90, -77.03, "Estados Unidos"),
    "estados unidos": (38.90, -77.03, "Estados Unidos"),
    "congo": (-4.44, 15.26, "Rep. Dem. del Congo"),
    "uganda": (0.34, 32.58, "Uganda"),
    "kenya": (-1.29, 36.82, "Kenia"),
    "nigeria": (9.07, 7.39, "Nigeria"),
    "ethiopia": (9.03, 38.74, "Etiopía"),
    "sudan": (15.50, 32.55, "Sudán"),
    "india": (28.61, 77.20, "India"),
    "bangladesh": (23.81, 90.41, "Bangladés"),
    "indonesia": (-6.20, 106.84, "Indonesia"),
    "philippines": (14.59, 120.98, "Filipinas"),
    "china": (39.90, 116.40, "China"),
    "japan": (35.67, 139.65, "Japón"),
    "spain": (40.41, -3.70, "España"),
    "france": (48.85, 2.35, "Francia"),
    "united kingdom": (51.50, -0.12, "Reino Unido"),
    "australia": (-35.28, 149.13, "Australia"),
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

    if lat is not None and lon is not None and (0.65 <= lat <= 12.20 and -73.38 <= lon <= -59.80):
        return f"Venezuela • {limpio}", lat, lon

    return f"Monitoreo Sísmico • {limpio}", lat, lon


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


def _parsear_items_xml_gdacs(contenido_bytes: bytes, solo_inundacion: bool = False) -> list:
    mapa_tipo = {"FL": "INUNDACIÓN", "TC": "ONDAS / VAGUADAS", "VO": "VOLCÁN"}
    mapa_nivel = {"RED": "ROJA", "ORANGE": "NARANJA", "GREEN": "AMARILLA"}
    texto_xml = contenido_bytes.decode("utf-8", errors="ignore").lstrip("\ufeff \t\r\n")
    root = ET.fromstring(texto_xml)
    salida = []

    for item in root.findall(".//item"):
        datos = {}
        for elem in item.iter():
            tag_limpio = elem.tag.split("}")[-1].lower()
            if elem.text and elem.text.strip():
                datos[tag_limpio] = html_lib.unescape(elem.text.strip())

        etype = datos.get("eventtype", "").upper()
        titulo_raw = datos.get("title", "")
        if not etype and "flood" in titulo_raw.lower():
            etype = "FL"
        if solo_inundacion and etype != "FL":
            continue
        if etype not in mapa_tipo:
            continue

        lat = _a_float_seguro(datos.get("lat"))
        lon = _a_float_seguro(datos.get("long") or datos.get("lon"))
        if (lat is None or lon is None) and datos.get("point"):
            pts = datos["point"].split()
            if len(pts) >= 2:
                lat, lon = _a_float_seguro(pts[0]), _a_float_seguro(pts[1])

        alerta_raw = datos.get("alertlevel", "Green").upper()
        pais = datos.get("country") or "Monitoreo Global"
        titulo = (titulo_raw or f"{mapa_tipo[etype]} en {pais}").split(" - ")[0].strip()
        ev_id = datos.get("eventid") or hashlib.md5(titulo.encode("utf-8")).hexdigest()[:10]
        ep_id = datos.get("episodeid", "1")
        ambito = _determinar_ambito_estricto(pais, "GDACS ONU", lat, lon)

        salida.append({
            "es_inundacion": 0 if etype == "FL" else 1,
            "ev": {
                "id": f"gdacs_{etype}_{ev_id}_{ep_id}",
                "categoria": mapa_tipo[etype],
                "nivel": mapa_nivel.get(alerta_raw, "AMARILLA"),
                "titulo": titulo,
                "ubicacion": pais,
                "ambito": ambito,
                "magnitud": f"GDACS {alerta_raw.title()}",
                "lat": lat,
                "lon": lon,
                "fuente": "GDACS ONU",
            },
        })
    return salida


def _parsear_xml_inundaciones_gdacs(contenido_bytes: bytes) -> list:
    mapa_nivel = {"RED": "ROJA", "ORANGE": "NARANJA", "GREEN": "AMARILLA"}
    texto_xml = contenido_bytes.decode("utf-8", errors="ignore").lstrip("\ufeff \t\r\n")
    root = ET.fromstring(texto_xml)
    salida = []

    for item in root.findall(".//item"):
        datos = {}
        for elem in item.iter():
            tag = elem.tag.split("}")[-1].lower()
            if elem.text and elem.text.strip():
                datos[tag] = html_lib.unescape(elem.text.strip())

        etype = datos.get("eventtype", "").upper()
        titulo_raw = datos.get("title", "")
        if etype != "FL" and "flood" not in titulo_raw.lower():
            continue

        lat = _a_float_seguro(datos.get("lat"))
        lon = _a_float_seguro(datos.get("long") or datos.get("lon"))
        if (lat is None or lon is None) and datos.get("point"):
            pts = datos["point"].split()
            if len(pts) >= 2:
                lat, lon = _a_float_seguro(pts[0]), _a_float_seguro(pts[1])

        alerta_raw = datos.get("alertlevel", "Green").upper()
        pais = datos.get("country") or "Monitoreo Global"
        titulo = (titulo_raw or f"Inundación en {pais}").split(" - ")[0].strip()
        ev_id = datos.get("eventid") or hashlib.md5(titulo.encode("utf-8")).hexdigest()[:10]
        ep_id = datos.get("episodeid", "1")

        salida.append({
            "id": f"gdacs_FL_{ev_id}_{ep_id}",
            "categoria": "INUNDACIÓN",
            "nivel": mapa_nivel.get(alerta_raw, "AMARILLA"),
            "titulo": titulo[:120],
            "ubicacion": pais,
            "magnitud": f"GDACS {alerta_raw.title()}",
            "lat": lat,
            "lon": lon,
            "fuente": "GDACS ONU",
        })
    return salida


async def consultar_gdacs_mundial(client: httpx.AsyncClient) -> tuple[list, bool]:
    eventos = []
    enlace_ok = False
    ids_vistos = set()

    for url_rss in (
        "https://www.gdacs.org/xml/rss_fl.xml",
        "https://www.gdacs.org/xml/rss_7d.xml",
    ):
        try:
            r_rss = await client.get(url_rss, timeout=10.0)
            if r_rss.status_code == 200 and b"<item" in r_rss.content:
                enlace_ok = True
                for ev in _parsear_xml_inundaciones_gdacs(r_rss.content):
                    if ev["id"] not in ids_vistos:
                        ids_vistos.add(ev["id"])
                        eventos.append(ev)
        except Exception as e:
            print(f"[GDACS XML FL] {url_rss}: {e}")

    if len(eventos) < 4:
        try:
            r_api = await client.get(
                "https://www.gdacs.org/gdacsapi/api/events/geteventlist/SEARCH",
                params={"eventlist": "FL", "alertlevel": "Green;Orange;Red", "limit": 8},
                headers={"Accept": "application/json"},
                timeout=10.0,
            )
            if r_api.status_code == 200 and "json" in r_api.headers.get("content-type", "").lower():
                enlace_ok = True
                mapa_nivel = {"RED": "ROJA", "ORANGE": "NARANJA", "GREEN": "AMARILLA"}
                for feat in (r_api.json().get("features") or [])[:8]:
                    props = feat.get("properties") or {}
                    coords = (feat.get("geometry") or {}).get("coordinates") or []
                    lon = _a_float_seguro(coords[0] if len(coords) > 0 else None)
                    lat = _a_float_seguro(coords[1] if len(coords) > 1 else None)
                    pais = str(props.get("country") or "Monitoreo Global").strip()
                    nombre = str(props.get("name") or props.get("eventname") or f"Inundación en {pais}").strip()
                    alerta_raw = str(props.get("alertlevel") or "Green").upper()
                    ev_id = f"gdacs_FL_{props.get('eventid', '')}_{props.get('episodeid', '')}"
                    if ev_id not in ids_vistos:
                        ids_vistos.add(ev_id)
                        eventos.append({
                            "id": ev_id,
                            "categoria": "INUNDACIÓN",
                            "nivel": mapa_nivel.get(alerta_raw, "AMARILLA"),
                            "titulo": nombre[:120],
                            "ubicacion": pais,
                            "magnitud": f"GDACS {alerta_raw.title()}",
                            "lat": lat,
                            "lon": lon,
                            "fuente": "GDACS ONU",
                        })
        except Exception as e:
            print(f"[GDACS API FL] {e}")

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
                if ratio >= 1.5 and q_act >= 120.0:
                    ev_id = f"glofas_fl_{idx}_{fecha_clave}"
                    if ev_id not in ids_vistos:
                        ids_vistos.add(ev_id)
                        eventos.append({
                            "id": ev_id,
                            "categoria": "INUNDACIÓN",
                            "nivel": "ROJA" if ratio >= 3.0 else ("NARANJA" if ratio >= 2.0 else "AMARILLA"),
                            "titulo": f"Crecida fluvial en {nom_rio} ({q_act:,.0f} m³/s)",
                            "ubicacion": pais_rio,
                            "magnitud": f"Caudal {ratio:.1f}x sobre media",
                            "lat": lat_r,
                            "lon": lon_r,
                            "fuente": "GDACS / GloFAS Hidrología",
                        })
    except Exception as e:
        print(f"[GloFAS] {e}")

    return eventos[:10], enlace_ok


async def consultar_alertas_epidemiologicas(client: httpx.AsyncClient) -> tuple[list, bool]:
    alertas = []
    enlace_ok = False
    ids_vistos = set()

    def _ubicar_pais_epi(texto: str):
        bajo = texto.lower()
        for clave, (lat_p, lon_p, nombre_p) in PAISES_EPIDEMIOLOGIA.items():
            if clave in bajo:
                return lat_p, lon_p, nombre_p
        return None, None, "Vigilancia Epidemiológica Global"

    def _clasificar_severidad_epi(texto: str) -> str:
        bajo = texto.lower()
        if any(k in bajo for k in ("ebola", "marburg", "cholera", "cólera", "mpox", "h5n1", "avian influenza", "plague", "yellow fever", "fiebre amarilla", "mers")):
            return "ROJA"
        if any(k in bajo for k in ("dengue", "measles", "sarampión", "oropouche", "zika", "chikungunya", "meningitis", "diphtheria", "outbreak", "brote")):
            return "NARANJA"
        return "AMARILLA"

    try:
        r_who = await client.get(
            "https://www.who.int/api/news/diseaseoutbreaknews",
            params={"$top": 8, "$orderby": "PublicationDate desc"},
            headers={"Accept": "application/json"},
            timeout=10.0,
        )
        if r_who.status_code == 200 and "json" in r_who.headers.get("content-type", "").lower():
            enlace_ok = True
            for item in (r_who.json().get("value") or [])[:8]:
                titulo = html_lib.unescape(str(item.get("Title") or "").strip())
                if not titulo:
                    continue
                resumen = html_lib.unescape(re.sub(r"<[^>]+>", " ", str(item.get("Overview") or item.get("Summary") or ""))).strip()
                lat_p, lon_p, pais_p = _ubicar_pais_epi(f"{titulo} {resumen[:200]}")
                raw_id = item.get("Id") or hashlib.md5(titulo.encode("utf-8")).hexdigest()[:10]
                ev_id = f"who_don_{raw_id}"
                if ev_id not in ids_vistos:
                    ids_vistos.add(ev_id)
                    alertas.append({
                        "id": ev_id,
                        "categoria": "EPIDEMIOLOGÍA",
                        "nivel": _clasificar_severidad_epi(titulo),
                        "titulo": titulo[:120],
                        "ubicacion": pais_p,
                        "ambito": _determinar_ambito_estricto(pais_p, "OMS", lat_p, lon_p),
                        "magnitud": "OMS • Brote Epidémico",
                        "lat": lat_p,
                        "lon": lon_p,
                        "fuente": "OMS (WHO DONs)",
                    })
    except Exception as e:
        print(f"[OMS Epidemiología] {e}")

    for url_paho in (
        "https://www.paho.org/es/rss/alertas-actualizaciones-epidemiologicas",
        "https://www.paho.org/en/rss/epidemiological-alerts-and-updates",
    ):
        try:
            r_paho = await client.get(url_paho, timeout=9.0)
            if r_paho.status_code == 200 and b"<item" in r_paho.content:
                enlace_ok = True
                texto_xml = r_paho.content.decode("utf-8", errors="ignore").lstrip("\ufeff \t\r\n")
                root = ET.fromstring(texto_xml)
                for item in root.findall(".//item")[:5]:
                    tit_el = item.find("title")
                    titulo = html_lib.unescape((tit_el.text or "").strip()) if tit_el is not None else ""
                    if not titulo:
                        continue
                    lat_p, lon_p, pais_p = _ubicar_pais_epi(titulo)
                    if pais_p == "Vigilancia Epidemiológica Global":
                        pais_p = "Región de las Américas (OPS)"
                    uid = hashlib.md5(titulo.encode("utf-8")).hexdigest()[:10]
                    ev_id = f"paho_epi_{uid}"
                    if ev_id not in ids_vistos:
                        ids_vistos.add(ev_id)
                        alertas.append({
                            "id": ev_id,
                            "categoria": "EPIDEMIOLOGÍA",
                            "nivel": _clasificar_severidad_epi(titulo),
                            "titulo": titulo[:120],
                            "ubicacion": pais_p,
                            "ambito": _determinar_ambito_estricto(pais_p, "OPS", lat_p, lon_p),
                            "magnitud": "OPS / PAHO Alerta",
                            "lat": lat_p,
                            "lon": lon_p,
                            "fuente": "OPS / OMS Américas",
                        })
                break
        except Exception as e:
            print(f"[OPS/PAHO Epidemiología] {e}")

    return alertas[:8], enlace_ok


async def consultar_nhc_huracanes(client: httpx.AsyncClient) -> tuple[list, bool]:
    eventos = []
    enlace_ok = False
    ids_vistos = set()

    for url_nhc, cuenca in (
        ("https://www.nhc.noaa.gov/index-at.xml", "Atlántico / Mar Caribe"),
        ("https://www.nhc.noaa.gov/index-ep.xml", "Pacífico Oriental"),
    ):
        try:
            r = await client.get(url_nhc, timeout=10.0)
            if r.status_code == 200 and b"<item" in r.content:
                enlace_ok = True
                texto_xml = r.content.decode("utf-8", errors="ignore").lstrip("\ufeff \t\r\n")
                root = ET.fromstring(texto_xml)

                for item in root.findall(".//item"):
                    datos = {}
                    for elem in item.iter():
                        tag_limpio = elem.tag.split("}")[-1].lower()
                        if elem.text and elem.text.strip():
                            datos[tag_limpio] = html_lib.unescape(elem.text.strip())

                    titulo_raw = datos.get("title", "").strip()
                    if not titulo_raw:
                        continue
                    tit_low = titulo_raw.lower()
                    if "no active" in tit_low and any(x["fuente"] == "NHC / NOAA" for x in eventos):
                        continue

                    lat = _a_float_seguro(datos.get("lat"))
                    lon = _a_float_seguro(datos.get("long") or datos.get("lon"))
                    if (lat is None or lon is None) and datos.get("point"):
                        pts = datos["point"].split()
                        if len(pts) >= 2:
                            lat, lon = _a_float_seguro(pts[0]), _a_float_seguro(pts[1])

                    if any(k in tit_low for k in ("hurricane", "huracán", "major hurricane")):
                        nivel, mag = "ROJA", "Huracán • NHC"
                    elif any(k in tit_low for k in ("tropical storm", "tormenta tropical", "subtropical storm")):
                        nivel, mag = "NARANJA", "Tormenta Tropical • NHC"
                    else:
                        nivel, mag = "AMARILLA", "Vigilancia / Onda Tropical • NHC"

                    uid = hashlib.md5(titulo_raw.encode("utf-8")).hexdigest()[:10]
                    ev_id = f"nhc_{uid}"
                    if ev_id not in ids_vistos:
                        ids_vistos.add(ev_id)
                        eventos.append({
                            "id": ev_id,
                            "categoria": "ONDAS / VAGUADAS",
                            "nivel": nivel,
                            "titulo": titulo_raw[:120],
                            "ubicacion": f"NHC • {cuenca}",
                            "ambito": "internacional",
                            "magnitud": mag,
                            "lat": lat,
                            "lon": lon,
                            "fuente": "NHC / NOAA",
                        })
        except Exception as e:
            print(f"[NHC Huracanes] {url_nhc}: {e}")

    return eventos[:6], enlace_ok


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
                    "ambito": "nacional",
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
                    "ambito": "nacional",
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
                    "ambito": "nacional",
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

                if resp.status_code == 429:
                    espera = float(data.get("parameters", {}).get("retry_after", 2))
                    await asyncio.sleep(min(espera, 5.0))
                    resp = await client.post(url, json={"chat_id": TELEGRAM_CHAT_ID, "text": texto_envio})
                    data = resp.json() if resp.content else {}

                nuevo_id = data.get("parameters", {}).get("migrate_to_chat_id")
                if not data.get("ok") and nuevo_id:
                    resp = await client.post(url, json={"chat_id": str(nuevo_id), "text": texto_envio})
                    data = resp.json() if resp.content else {}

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


# ==================== PERSISTENCIA COMPENDIO INSARAG + ESTADÍSTICAS + EXCEL ====================
def _registrar_eventos_compendio_insarag(lista_eventos: list, operador_firma: str = "Sistema Automático UTEE"):
    if not lista_eventos:
        return
    tz_ve = timezone(timedelta(hours=-4))
    ahora_ve = datetime.now(tz_ve)
    ahora_utc = datetime.now(timezone.utc)
    anio, mes_nombre, semana_lbl = _obtener_semana_mes_hlv(ahora_ve)

    base = _cargar_json_seguro(ARCHIVO_COMPENDIO, {"eventos": [], "meses_cerrados": []})
    if isinstance(base, list):
        base = {"eventos": base, "meses_cerrados": []}

    existentes = {str(e.get("id")): e for e in base.get("eventos", []) if e.get("id")}
    hubo_cambios = False

    for ev in lista_eventos:
        ev_id = str(ev.get("id") or "")
        if not ev_id or ev_id in existentes:
            continue
        lat = ev.get("lat")
        lon = ev.get("lon")
        ubic = str(ev.get("ubicacion") or "").strip()
        fuente = str(ev.get("fuente") or "").strip()
        titulo_ev = str(ev.get("titulo") or "").strip()

        if not fuente or not titulo_ev or len(ubic) < 3 or ubic.lower() in {"n/a", "sin ubicación", "sin ubicacion", "desconocida", "no especificada"}:
            continue
        if lat is not None and lon is not None:
            try:
                lat_f, lon_f = float(lat), float(lon)
                if not (-90.0 <= lat_f <= 90.0 and -180.0 <= lon_f <= 180.0) or (lat_f == 0.0 and lon_f == 0.0):
                    continue
            except (TypeError, ValueError):
                continue

        ambito = ev.get("ambito") or _determinar_ambito_estricto(ubic, fuente, lat, lon)
        ev["ambito"] = ambito

        registro_insarag = {
            "id": ev_id,
            "ref_osocc": f"UTEE-{anio}-S{semana_lbl.split()[-1]}-{len(existentes) + 1:04d}",
            "fecha_hlv": ev.get("hora_hlv") or ahora_ve.strftime("%d/%m/%Y %H:%M HLV"),
            "fecha_utc": ahora_utc.strftime("%Y-%m-%d %H:%M UTC"),
            "timestamp": ahora_utc.timestamp(),
            "anio": anio,
            "mes": mes_nombre,
            "semana": semana_lbl,
            "ambito": "NACIONAL (VE)" if ambito == "nacional" else "INTERNACIONAL",
            "categoria": str(ev.get("categoria") or "SISMO").upper(),
            "nivel": str(ev.get("nivel") or "AMARILLA").upper(),
            "titulo": titulo_ev,
            "ubicacion": ubic,
            "lat": lat,
            "lon": lon,
            "magnitud": str(ev.get("magnitud") or ev.get("profundidad") or ""),
            "fuente": fuente,
            "worksite_id": str(ev.get("worksite_id") or "N/A"),
            "asr_nivel": str(ev.get("asr_nivel") or "ASR-1"),
            "lesionados": int(ev.get("lesionados") or 0),
            "fallecidos_id": int(ev.get("fallecidos_id") or 0),
            "fallecidos_nn": int(ev.get("fallecidos_nn") or 0),
            "damnificados": int(ev.get("damnificados") or 0),
            "infraestructura_afectada": int(ev.get("infraestructura_afectada") or 0),
            "operador": operador_firma,
        }
        existentes[ev_id] = registro_insarag
        hubo_cambios = True

    if hubo_cambios:
        lista_ordenada = sorted(existentes.values(), key=lambda x: x.get("timestamp", 0), reverse=True)
        base["eventos"] = lista_ordenada[:5000]
        _guardar_json_persistente(ARCHIVO_COMPENDIO, base, sync_gh=True, msg=f"Compendio INSARAG {mes_nombre} {semana_lbl}")


def _generar_excel_insarag(eventos: list, titulo_periodo: str, modo: str = "mensual") -> bytes:
    from openpyxl.chart import BarChart, Reference
    from openpyxl.chart.label import DataLabelList
    from openpyxl.chart.marker import DataPoint
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws_res = wb.active
    ws_res.title = "Resumen Estadístico INSARAG"

    fill_azul = PatternFill("solid", fgColor="0F294A")
    fill_sub = PatternFill("solid", fgColor="1E3A5F")
    fill_zebra = PatternFill("solid", fgColor="F1F5F9")
    fill_meta = PatternFill("solid", fgColor="E2E8F0")
    font_blanco = Font(color="FFFFFF", bold=True, size=10)
    font_titulo = Font(color="FFFFFF", bold=True, size=12)
    font_meta = Font(color="0F172A", bold=True, size=10)
    font_dato = Font(color="0F172A", size=10)
    borde = Border(
        left=Side(style="thin", color="94A3B8"),
        right=Side(style="thin", color="94A3B8"),
        top=Side(style="thin", color="94A3B8"),
        bottom=Side(style="thin", color="94A3B8"),
    )

    ws_res.merge_cells("A1:G1")
    ws_res["A1"] = f"UNIDAD DE TAREA ESPECIAL DE EMERGENCIAS (UTEE SUCRE) • COMPENDIO INSARAG ({titulo_periodo.upper()})"
    ws_res["A1"].fill = fill_azul
    ws_res["A1"].font = font_titulo
    ws_res["A1"].alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    ws_res.row_dimensions[1].height = 34

    ws_res.merge_cells("A2:B2")
    ws_res["A2"] = f"Generado (UTC): {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}"
    ws_res.merge_cells("C2:E2")
    ws_res["C2"] = f"Hora Local (HLV): {datetime.now(timezone(timedelta(hours=-4))).strftime('%d/%m/%Y %H:%M HLV')}"
    ws_res.merge_cells("F2:G2")
    ws_res["F2"] = f"Total Eventos Auditados: {len(eventos)}"
    ws_res.row_dimensions[2].height = 24
    for col_i in range(1, 8):
        cel_m = ws_res.cell(row=2, column=col_i)
        cel_m.fill = fill_meta
        cel_m.font = font_meta
        cel_m.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cel_m.border = borde

    headers_est = [
        "Categoría / Amenaza INSARAG",
        "Total",
        "Nacional (VE)",
        "Internacional",
        "% Incidencia",
        "Alerta Roja",
        "Alerta Naranja",
        "Alerta Amarilla",
    ]
    ws_res.append([])
    ws_res.append(headers_est)
    ws_res.row_dimensions[4].height = 28
    for col_idx in range(1, 9):
        c = ws_res.cell(row=4, column=col_idx)
        c.fill = fill_sub
        c.font = font_blanco
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        c.border = borde

    cats = {}
    niveles_tot = {"ALERTA ROJA": 0, "ALERTA NARANJA": 0, "ALERTA AMARILLA": 0}
    semanas_tot = {}
    nac_tot = 0
    int_tot = 0

    for ev in eventos:
        cat = str(ev.get("categoria") or "OTRO").upper()
        d = cats.setdefault(cat, {"tot": 0, "R": 0, "N": 0, "A": 0, "nac": 0, "int": 0})
        d["tot"] += 1

        niv = str(ev.get("nivel") or "AMARILLA").upper()
        if "ROJ" in niv:
            d["R"] += 1
            niveles_tot["ALERTA ROJA"] += 1
        elif "NARAN" in niv:
            d["N"] += 1
            niveles_tot["ALERTA NARANJA"] += 1
        else:
            d["A"] += 1
            niveles_tot["ALERTA AMARILLA"] += 1

        amb_raw = str(ev.get("ambito") or "").upper().strip()
        ubi_raw = str(ev.get("ubicacion") or "").lower().strip()

        if "INTERNACIONAL" in amb_raw or ubi_raw.startswith("internacional"):
            es_nac_ev = False
        elif "NACIONAL" in amb_raw or "venezuela" in ubi_raw:
            es_nac_ev = True
        else:
            es_nac_ev = _determinar_ambito_estricto(
                ev.get("ubicacion", ""), ev.get("fuente", ""), ev.get("lat"), ev.get("lon")
            ) == "nacional"

        if es_nac_ev:
            d["nac"] += 1
            nac_tot += 1
        else:
            d["int"] += 1
            int_tot += 1

        sem_lbl = str(ev.get("semana") or "Semana 1")
        semanas_tot[sem_lbl] = semanas_tot.get(sem_lbl, 0) + 1

    total_global = max(len(eventos), 1)
    cats_ordenadas = sorted(cats.items(), key=lambda x: x[1]["tot"], reverse=True)
    if not cats_ordenadas:
        cats_ordenadas = [("SIN REGISTROS", {"tot": 0, "R": 0, "N": 0, "A": 0, "nac": 0, "int": 0})]

    fila_cat_inicio = 5
    for idx_r, (cat, d) in enumerate(cats_ordenadas):
        r_num = fila_cat_inicio + idx_r
        pct = round((d["tot"] / total_global) * 100, 1) if eventos else 0.0
        ws_res.append([cat, d["tot"], d["nac"], d["int"], f"{pct}%", d["R"], d["N"], d["A"]])
        ws_res.row_dimensions[r_num].height = 22
        for c_i in range(1, 9):
            cel = ws_res.cell(row=r_num, column=c_i)
            cel.font = font_dato
            cel.border = borde
            if idx_r % 2 == 1:
                cel.fill = fill_zebra
            cel.alignment = Alignment(horizontal="left" if c_i == 1 else "center", vertical="center", wrap_text=True)

    fila_cat_fin = fila_cat_inicio + len(cats_ordenadas) - 1

    fila_c2_hdr = fila_cat_fin + 2
    ws_res.cell(row=fila_c2_hdr, column=1, value="Clasificación por Nivel de Alerta")
    ws_res.cell(row=fila_c2_hdr, column=2, value="Cantidad")
    ws_res.cell(row=fila_c2_hdr, column=3, value="% Incidencia")
    ws_res.cell(row=fila_c2_hdr, column=5, value="Clasificación por Ámbito")
    ws_res.cell(row=fila_c2_hdr, column=6, value="Cantidad")
    ws_res.cell(row=fila_c2_hdr, column=7, value="% Incidencia")
    ws_res.cell(row=fila_c2_hdr, column=8, value="Detalle")
    ws_res.row_dimensions[fila_c2_hdr].height = 26
    for c_i in (1, 2, 3, 5, 6, 7, 8):
        cel = ws_res.cell(row=fila_c2_hdr, column=c_i)
        cel.fill = fill_sub
        cel.font = font_blanco
        cel.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cel.border = borde

    filas_niv = list(niveles_tot.items())
    filas_amb = [
        ("NACIONAL (VE)", nac_tot, "Venezuela / REDI"),
        ("INTERNACIONAL", int_tot, "Global / Exterior"),
    ]
    max_filas_c2 = max(len(filas_niv), len(filas_amb))

    for i in range(max_filas_c2):
        r_num = fila_c2_hdr + 1 + i
        ws_res.row_dimensions[r_num].height = 21
        if i < len(filas_niv):
            etq_n, val_n = filas_niv[i]
            pct_n = round((val_n / total_global) * 100, 1) if eventos else 0.0
            for col_c, val_c in ((1, etq_n), (2, val_n), (3, f"{pct_n}%")):
                cel = ws_res.cell(row=r_num, column=col_c, value=val_c)
                cel.font = font_dato
                cel.border = borde
                cel.alignment = Alignment(horizontal="left" if col_c == 1 else "center", vertical="center")
        if i < len(filas_amb):
            etq_a, val_a, det_a = filas_amb[i]
            pct_a = round((val_a / total_global) * 100, 1) if eventos else 0.0
            for col_c, val_c in ((5, etq_a), (6, val_a), (7, f"{pct_a}%"), (8, det_a)):
                cel = ws_res.cell(row=r_num, column=col_c, value=val_c)
                cel.font = font_dato
                cel.border = borde
                cel.alignment = Alignment(horizontal="left" if col_c in (5, 8) else "center", vertical="center")

    colores_alerta_hex = {
        "ALERTA ROJA": "DC2626",
        "ALERTA NARANJA": "EA580C",
        "ALERTA AMARILLA": "EAB308",
    }

    fila_graf = fila_c2_hdr + max_filas_c2 + 2

    chart_cat = BarChart()
    chart_cat.type = "col"
    chart_cat.grouping = "clustered"
    chart_cat.overlap = 0
    chart_cat.style = 10
    chart_cat.title = "Por Categoría"
    chart_cat.y_axis.title = None
    chart_cat.x_axis.title = None
    chart_cat.x_axis.delete = False
    chart_cat.y_axis.delete = False
    chart_cat.legend = None
    chart_cat.dataLabels = DataLabelList()
    chart_cat.dataLabels.showVal = True
    chart_cat.dataLabels.showCatName = False
    chart_cat.dataLabels.showSerName = False
    chart_cat.dataLabels.showPercent = False
    chart_cat.dataLabels.showLegendKey = False

    data_ref_cat = Reference(ws_res, min_col=2, min_row=4, max_row=fila_cat_fin)
    cats_ref_cat = Reference(ws_res, min_col=1, min_row=fila_cat_inicio, max_row=fila_cat_fin)
    chart_cat.add_data(data_ref_cat, titles_from_data=True)
    chart_cat.set_categories(cats_ref_cat)
    if chart_cat.series:
        s_cat = chart_cat.series[0]
        s_cat.graphicalProperties.solidFill = "0284C7"
        s_cat.graphicalProperties.line.solidFill = "0F294A"
    chart_cat.width = 9.0
    chart_cat.height = 6.2
    ws_res.add_chart(chart_cat, f"A{fila_graf}")

    chart_niv = BarChart()
    chart_niv.type = "col"
    chart_niv.grouping = "clustered"
    chart_niv.overlap = 0
    chart_niv.style = 2
    chart_niv.title = "Nivel de Alerta"
    chart_niv.y_axis.title = None
    chart_niv.x_axis.title = None
    chart_niv.x_axis.delete = False
    chart_niv.y_axis.delete = False
    chart_niv.varyColors = True
    chart_niv.legend = None
    chart_niv.dataLabels = DataLabelList()
    chart_niv.dataLabels.showVal = True
    chart_niv.dataLabels.showCatName = False
    chart_niv.dataLabels.showSerName = False
    chart_niv.dataLabels.showPercent = False
    chart_niv.dataLabels.showLegendKey = False

    data_ref_niv = Reference(ws_res, min_col=2, min_row=fila_c2_hdr, max_row=fila_c2_hdr + len(filas_niv))
    cats_ref_niv = Reference(ws_res, min_col=1, min_row=fila_c2_hdr + 1, max_row=fila_c2_hdr + len(filas_niv))
    chart_niv.add_data(data_ref_niv, titles_from_data=True)
    chart_niv.set_categories(cats_ref_niv)

    if chart_niv.series:
        s_niv = chart_niv.series[0]
        for idx_n, (etq_n, _) in enumerate(filas_niv):
            hex_alerta = colores_alerta_hex.get(str(etq_n).upper(), "0284C7")
            pt = s_niv.dPt[idx_n] if idx_n < len(s_niv.dPt) else None
            if pt is None:
                pt = DataPoint(idx=idx_n)
                s_niv.dPt.append(pt)
            pt.graphicalProperties.solidFill = hex_alerta
            pt.graphicalProperties.line.solidFill = "1E293B"

    chart_niv.width = 8.5
    chart_niv.height = 6.2
    ws_res.add_chart(chart_niv, f"D{fila_graf}")

    chart_amb = BarChart()
    chart_amb.type = "col"
    chart_amb.grouping = "clustered"
    chart_amb.overlap = 0
    chart_amb.style = 3
    chart_amb.title = "Nacional vs Internacional"
    chart_amb.y_axis.title = None
    chart_amb.x_axis.title = None
    chart_amb.x_axis.delete = False
    chart_amb.y_axis.delete = False
    chart_amb.varyColors = True
    chart_amb.legend = None
    chart_amb.dataLabels = DataLabelList()
    chart_amb.dataLabels.showVal = True
    chart_amb.dataLabels.showCatName = False
    chart_amb.dataLabels.showSerName = False
    chart_amb.dataLabels.showPercent = False
    chart_amb.dataLabels.showLegendKey = False

    data_ref_amb = Reference(ws_res, min_col=6, min_row=fila_c2_hdr, max_row=fila_c2_hdr + len(filas_amb))
    cats_ref_amb = Reference(ws_res, min_col=5, min_row=fila_c2_hdr + 1, max_row=fila_c2_hdr + len(filas_amb))
    chart_amb.add_data(data_ref_amb, titles_from_data=True)
    chart_amb.set_categories(cats_ref_amb)

    if chart_amb.series:
        s_amb = chart_amb.series[0]
        colores_amb = ["16A34A", "2563EB"]
        for idx_a, col_hex in enumerate(colores_amb):
            pt_a = s_amb.dPt[idx_a] if idx_a < len(s_amb.dPt) else None
            if pt_a is None:
                pt_a = DataPoint(idx=idx_a)
                s_amb.dPt.append(pt_a)
            pt_a.graphicalProperties.solidFill = col_hex
            pt_a.graphicalProperties.line.solidFill = "0F172A"

    chart_amb.width = 8.5
    chart_amb.height = 6.2
    ws_res.add_chart(chart_amb, f"G{fila_graf}")

    anchos_resumen = {1: 32, 2: 12, 3: 15, 4: 15, 5: 24, 6: 14, 7: 15, 8: 22}
    for col_idx, ancho in anchos_resumen.items():
        ws_res.column_dimensions[get_column_letter(col_idx)].width = ancho

    grupos = {}
    clave_agrup = "mes" if modo == "anual" else "semana"
    for ev in eventos:
        k = str(ev.get(clave_agrup) or "Semana 1")
        grupos.setdefault(k, []).append(ev)

    if not grupos:
        grupos["Semana 1"] = []

    columnas_insarag = [
        "Ref. OSOCC-UTEE", "Fecha/Hora HLV", "Fecha/Hora UTC", "Período", "Ámbito",
        "Amenaza (Hazard)", "Nivel Alerta", "Evento / Título", "Ubicación / REDI / País",
        "Latitud (WGS84)", "Longitud (WGS84)", "Parámetros / Magnitud", "Worksite / ASR",
        "Lesionados", "Fallecidos ID", "Fallecidos NN", "Damnificados", "Infraestructura",
        "Fuente Verificada", "Operador Responsable",
    ]

    anchos_detalle = [20, 20, 20, 20, 18, 22, 15, 38, 36, 15, 15, 22, 18, 13, 14, 14, 14, 15, 24, 26]

    for nombre_hoja, lista_h in grupos.items():
        ws = wb.create_sheet(title=nombre_hoja[:30])
        ws.append(columnas_insarag)
        ws.row_dimensions[1].height = 28
        for col_idx in range(1, len(columnas_insarag) + 1):
            cel = ws.cell(row=1, column=col_idx)
            cel.fill = fill_azul
            cel.font = font_blanco
            cel.border = borde
            cel.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            ws.column_dimensions[get_column_letter(col_idx)].width = anchos_detalle[col_idx - 1]

        for r_idx, ev in enumerate(lista_h, start=2):
            ws.append([
                ev.get("ref_osocc", ""),
                ev.get("fecha_hlv", ""),
                ev.get("fecha_utc", ""),
                f"{ev.get('mes', '')} • {ev.get('semana', '')}",
                ev.get("ambito", ""),
                ev.get("categoria", ""),
                ev.get("nivel", ""),
                ev.get("titulo", ""),
                ev.get("ubicacion", ""),
                ev.get("lat", ""),
                ev.get("lon", ""),
                ev.get("magnitud", ""),
                f"{ev.get('worksite_id', 'N/A')} ({ev.get('asr_nivel', 'ASR-1')})",
                ev.get("lesionados", 0),
                ev.get("fallecidos_id", 0),
                ev.get("fallecidos_nn", 0),
                ev.get("damnificados", 0),
                ev.get("infraestructura_afectada", 0),
                ev.get("fuente", ""),
                ev.get("operador", ""),
            ])
            ws.row_dimensions[r_idx].height = 24
            for c_i in range(1, len(columnas_insarag) + 1):
                cel = ws.cell(row=r_idx, column=c_i)
                cel.font = font_dato
                cel.border = borde
                if r_idx % 2 == 1:
                    cel.fill = fill_zebra
                cel.alignment = Alignment(horizontal="left" if c_i in (8, 9, 19, 20) else "center", vertical="center", wrap_text=True)

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ==================== RUTAS ESTÁTICAS Y VISTAS ====================
def _es_solicitud_movil(request: Request) -> bool:
    ua = (request.headers.get("user-agent") or "").lower()
    claves_movil = (
        "android", "iphone", "ipad", "ipod", "mobile",
        "iemobile", "opera mini", "blackberry", "webos",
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


def _servir_imagen_candidata(candidatos: tuple[str, ...], codigo_vacio: int = 404):
    for nombre in candidatos:
        ruta = BASE_DIR / nombre
        if ruta.exists():
            return FileResponse(ruta)
    return JSONResponse({"detail": "No encontrado"}, status_code=codigo_vacio)


@app.get("/operador-utee.jpg")
@app.get("/operador-utee.png")
async def servir_operador_utee():
    return _servir_imagen_candidata(("operador-utee.png", "operador-utee.jpg", "avatar_operador.png"), 404)


@app.get("/escudo.jpg")
async def servir_escudo():
    return _servir_imagen_candidata(("escudo.jpg",), 404)


@app.get("/favicon.ico")
async def servir_favicon():
    return _servir_imagen_candidata(("escudo.jpg", "operador-utee.png"), 204)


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
        "self.addEventListener('fetch', (e) => {\n"
        "  if (e.request.method !== 'GET') return;\n"
        "  e.respondWith(fetch(e.request));\n"
        "});\n"
    )
    return Response(content=js_limpio, media_type="application/javascript", headers=HEADERS_NO_CACHE)


@app.get("/venezuela_geo.json")
async def servir_geo_venezuela():
    ruta = BASE_DIR / "venezuela_geo.json"
    if ruta.exists():
        return FileResponse(ruta)
    return JSONResponse([], status_code=200)


# ==================== ENDPOINTS DE SEGURIDAD, MONITOREO Y COMPENDIOS ====================
@app.post("/api/autenticar")
async def autenticar_usuario(request: Request):
    ip_cliente = request.client.host if request.client else "desconocida"
    ahora_ts = datetime.now(timezone.utc).timestamp()

    fallos = [t for t in INTENTOS_LOGIN_IP.get(ip_cliente, []) if ahora_ts - t < 600]
    INTENTOS_LOGIN_IP[ip_cliente] = fallos
    if len(fallos) >= 5:
        return JSONResponse(
            {"ok": False, "error": "IP bloqueada temporalmente (10 min) por múltiples intentos fallidos."},
            status_code=429,
        )

    datos = await request.json()
    cedula = re.sub(r"\D", "", str(datos.get("cedula") or datos.get("usuario") or ""))
    password = str(datos.get("password") or "").strip()

    if not cedula or not password:
        return JSONResponse({"ok": False, "error": "Ingrese su cédula y contraseña individual."}, status_code=401)

    usuarios = _cargar_json_seguro(ARCHIVO_USUARIOS, [])
    usuario_ok = None
    clave_hash_in = _hash_clave(password)

    for u in usuarios:
        if str(u.get("cedula")) == cedula and u.get("activo", True):
            if hmac.compare_digest(str(u.get("clave_hash", "")), clave_hash_in):
                usuario_ok = u
                break

    if not usuario_ok:
        fallos.append(ahora_ts)
        INTENTOS_LOGIN_IP[ip_cliente] = fallos
        return JSONResponse({"ok": False, "error": "Credenciales inválidas o usuario suspendido."}, status_code=401)

    INTENTOS_LOGIN_IP[ip_cliente] = []
    sid = secrets.token_hex(16)
    tz_ve = timezone(timedelta(hours=-4))
    hora_ve = datetime.now(tz_ve).strftime("%d/%m/%Y %H:%M:%S")
    ua = (request.headers.get("user-agent") or "Navegador")[:90]

    sesion_info = {
        "sid": sid,
        "cedula": usuario_ok["cedula"],
        "nombre": usuario_ok["nombre"],
        "grado": usuario_ok["grado"],
        "rol": usuario_ok["rol"],
        "redi": usuario_ok["redi"],
        "ip": ip_cliente,
        "dispositivo": ua,
        "hora_inicio": hora_ve,
        "revocada": False,
    }
    SESIONES_ACTIVAS[sid] = sesion_info

    bitacora_ses = _cargar_json_seguro(ARCHIVO_SESIONES, [])
    bitacora_ses.insert(0, sesion_info)
    _guardar_json_persistente(ARCHIVO_SESIONES, bitacora_ses[:500])

    token = _firmar_token_sesion({
        "sid": sid,
        "cedula": usuario_ok["cedula"],
        "nombre": usuario_ok["nombre"],
        "grado": usuario_ok["grado"],
        "rol": usuario_ok["rol"],
        "redi": usuario_ok["redi"],
    })

    return {
        "ok": True,
        "token": token,
        "usuario": {
            "cedula": usuario_ok["cedula"],
            "nombre": usuario_ok["nombre"],
            "grado": usuario_ok["grado"],
            "rol": usuario_ok["rol"],
            "redi": usuario_ok["redi"],
            "puede_ver_compendios": usuario_ok["rol"] in ROLES_LECTURA_COMPENDIO,
            "solo_lectura_compendios": usuario_ok["rol"] == "sala_situacional",
            "puede_administrar_seguridad": usuario_ok["rol"] in ROLES_ADMIN_SEGURIDAD,
        },
    }


@app.get("/api/auditoria-seguridad")
async def obtener_auditoria_seguridad(request: Request):
    user = _verificar_token_sesion(request)
    if not user or user.get("rol") not in ROLES_ADMIN_SEGURIDAD:
        return JSONResponse({"ok": False, "error": "Acceso exclusivo para Creadora y Comandante."}, status_code=403)

    usuarios = _cargar_json_seguro(ARCHIVO_USUARIOS, [])
    usuarios_limpios = [{k: v for k, v in u.items() if k != "clave_hash"} for u in usuarios]
    bitacora = _cargar_json_seguro(ARCHIVO_SESIONES, [])
    activas = [s for s in SESIONES_ACTIVAS.values() if not s.get("revocada")]
    bloqueos = sum(1 for v in INTENTOS_LOGIN_IP.values() if len(v) >= 5)

    return {
        "ok": True,
        "sesiones_activas": activas,
        "bitacora": bitacora[:100],
        "usuarios": usuarios_limpios,
        "bloqueos_activos": bloqueos,
    }


@app.post("/api/auditoria-seguridad/usuario")
async def gestionar_usuario_seguridad(request: Request):
    user = _verificar_token_sesion(request)
    if not user or user.get("rol") not in ROLES_ADMIN_SEGURIDAD:
        return JSONResponse({"ok": False, "error": "No autorizado."}, status_code=403)

    body = await request.json()
    accion = body.get("accion", "crear")

    if accion == "revocar_sesion":
        sid = str(body.get("sid") or "")
        if sid in SESIONES_ACTIVAS:
            SESIONES_ACTIVAS[sid]["revocada"] = True
        bitacora_ses = _cargar_json_seguro(ARCHIVO_SESIONES, [])
        for s in bitacora_ses:
            if str(s.get("sid") or "") == sid:
                s["revocada"] = True
        _guardar_json_persistente(ARCHIVO_SESIONES, bitacora_ses[:500])
        return {"ok": True}

    cedula = re.sub(r"\D", "", str(body.get("cedula") or ""))
    if not cedula:
        return JSONResponse({"ok": False, "error": "Cédula requerida."}, status_code=400)

    usuarios = _cargar_json_seguro(ARCHIVO_USUARIOS, [])

    if accion == "suspender":
        for u in usuarios:
            if str(u.get("cedula")) == cedula and str(u.get("rol") or "").lower() not in ("creadora", "creador"):
                u["activo"] = bool(body.get("activo", False))
        _guardar_json_persistente(ARCHIVO_USUARIOS, usuarios)
        return {"ok": True}

    nombre = str(body.get("nombre") or "").strip().upper()
    grado = str(body.get("grado") or "ANALISTA").strip().upper()
    rol = str(body.get("rol") or "redi").strip().lower()
    redi = str(body.get("redi") or "REDI ORIENTAL").strip().upper()
    password = str(body.get("password") or "").strip()

    encontrado = False
    for u in usuarios:
        if str(u.get("cedula")) == cedula:
            if nombre:
                u["nombre"] = nombre
            if grado:
                u["grado"] = grado
            if rol and u.get("rol") != "creadora":
                u["rol"] = rol
            if redi:
                u["redi"] = redi
            if password:
                u["clave_hash"] = _hash_clave(password)
            u["activo"] = True
            encontrado = True
            break

    if not encontrado:
        if not nombre or not password:
            return JSONResponse({"ok": False, "error": "Nombre y contraseña requeridos para nuevo usuario."}, status_code=400)
        usuarios.append({
            "cedula": cedula,
            "nombre": nombre,
            "grado": grado,
            "rol": rol,
            "redi": redi,
            "clave_hash": _hash_clave(password),
            "activo": True,
        })

    _guardar_json_persistente(ARCHIVO_USUARIOS, usuarios)
    return {"ok": True}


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
            (eventos_epidemiologicos, epi_ok),
            (eventos_nhc, nhc_ok),
            (clima_regiones, alertas_hidro_ve, clima_data, om_ok),
            (sismos_usgs_ve, usgs_ok),
            ina_ok,
        ) = await asyncio.gather(
            consultar_sismos_funvisis(client),
            consultar_globalquake_emsc(client),
            consultar_volcanodiscovery(client),
            consultar_gdacs_mundial(client),
            consultar_nasa_eonet_con_respaldo(client),
            consultar_alertas_epidemiologicas(client),
            consultar_nhc_huracanes(client),
            consultar_clima_nacional_regiones(client),
            _consultar_usgs_respaldo_ve(client),
            _verificar_inameh(client),
        )

    if not sismos_ve and sismos_usgs_ve:
        sismos_ve = sismos_usgs_ve

    for s in sismos_ve:
        s["categoria"] = "SISMO"
        s["nivel"] = "ROJA" if float(s.get("mag_num") or 0) >= 4.5 else ("NARANJA" if float(s.get("mag_num") or 0) >= 3.2 else "AMARILLA")
        s["ambito"] = _determinar_ambito_estricto(s.get("ubicacion", ""), s.get("fuente", ""), s.get("lat"), s.get("lon"))

    for s in sismos_globalquake:
        s["categoria"] = "SISMO"
        s["nivel"] = "ROJA" if float(s.get("mag_num") or 0) >= 5.5 else "NARANJA"
        s["ambito"] = _determinar_ambito_estricto(s.get("ubicacion", ""), s.get("fuente", ""), s.get("lat"), s.get("lon"))

    for lista_cat in (volcanes_discovery, eventos_gdacs, eventos_eonet, eventos_epidemiologicos, eventos_nhc, alertas_hidro_ve):
        for item in lista_cat:
            item["ambito"] = _determinar_ambito_estricto(item.get("ubicacion", ""), item.get("fuente", ""), item.get("lat"), item.get("lon"))

    todos_detectados = (
        sismos_ve + sismos_globalquake + volcanes_discovery +
        eventos_gdacs + eventos_eonet + eventos_epidemiologicos +
        eventos_nhc + alertas_hidro_ve
    )
    _registrar_eventos_compendio_insarag(todos_detectados)

    victimas = _cargar_json_seguro(ARCHIVO_VICTIMAS, [])
    worksites = _cargar_json_seguro(ARCHIVO_WORKSITES, [])
    impacto_real = {
        "lesionados": sum(1 for v in victimas if v.get("condicion") == "VIVO_HERIDO"),
        "fallecidos_id": sum(1 for v in victimas if v.get("condicion") == "FALLECIDO_ID"),
        "fallecidos_nn": sum(1 for v in victimas if v.get("condicion") == "FALLECIDO_NN"),
        "damnificados": sum(1 for v in victimas if v.get("tipo_destino") == "REFUGIO"),
        "infraestructura": len([w for w in worksites if w.get("estado") != "COMPLETADO"]),
    }

    return {
        "sismos": sismos_ve,
        "sismos_globalquake": sismos_globalquake,
        "volcanes_discovery": volcanes_discovery,
        "eventos_volcanes": volcanes_discovery,
        "eventos_gdacs": eventos_gdacs,
        "eventos_eonet": eventos_eonet,
        "eventos_epidemiologicos": eventos_epidemiologicos,
        "eventos_nhc": eventos_nhc,
        "clima_regiones": clima_regiones,
        "alertas_hidro_ve": alertas_hidro_ve,
        "clima": clima_data,
        "impacto_insarag": impacto_real,
        "worksites": worksites[:30],
        "enlaces": {
            "funvisis": fun_ok,
            "inameh": bool(ina_ok or om_ok),
            "globalquake": gq_ok,
            "volcano_discovery": vd_ok,
            "volcanodiscovery": vd_ok,
            "gdacs": gdacs_ok,
            "epidemiologia": epi_ok,
            "oms_ops": epi_ok,
            "nhc": nhc_ok,
            "huracanes": nhc_ok,
            "usgs": usgs_ok,
            "eonet": eonet_ok,
            "open_meteo": om_ok,
        },
    }


@app.get("/api/compendio-estadisticas")
async def obtener_compendio_y_estadisticas(request: Request, mes: str = "", semana: str = ""):
    user = _verificar_token_sesion(request)
    if not user or user.get("rol") not in ROLES_LECTURA_COMPENDIO:
        return JSONResponse({"ok": False, "error": "Acceso restringido a Mando y Sala Situacional."}, status_code=403)

    tz_ve = timezone(timedelta(hours=-4))
    ahora_ve = datetime.now(tz_ve)
    anio_actual, mes_actual, semana_actual = _obtener_semana_mes_hlv(ahora_ve)

    mes_filtro = mes or mes_actual
    base = _cargar_json_seguro(ARCHIVO_COMPENDIO, {"eventos": []})
    todos = base.get("eventos", []) if isinstance(base, dict) else base

    del_mes = [e for e in todos if e.get("mes") == mes_filtro and int(e.get("anio", anio_actual)) == anio_actual]
    filtrados = [e for e in del_mes if (not semana or e.get("semana") == semana)]

    por_categoria = {}
    por_nivel = {"ROJA": 0, "NARANJA": 0, "AMARILLA": 0}
    por_ambito = {"NACIONAL (VE)": 0, "INTERNACIONAL": 0}
    por_semana = {"Semana 1": 0, "Semana 2": 0, "Semana 3": 0, "Semana 4": 0, "Semana 5": 0}

    for e in del_mes:
        cat = e.get("categoria", "OTRO")
        por_categoria[cat] = por_categoria.get(cat, 0) + 1
        niv = e.get("nivel", "AMARILLA")
        por_nivel[niv] = por_nivel.get(niv, 0) + 1
        amb = e.get("ambito", "INTERNACIONAL")
        por_ambito[amb] = por_ambito.get(amb, 0) + 1
        sem = e.get("semana", "Semana 1")
        por_semana[sem] = por_semana.get(sem, 0) + 1

    return {
        "ok": True,
        "solo_lectura": True,
        "anio_actual": anio_actual,
        "mes_actual": mes_actual,
        "semana_actual": semana_actual,
        "mes_consultado": mes_filtro,
        "total_mes": len(del_mes),
        "total_anual": len([e for e in todos if int(e.get("anio", anio_actual)) == anio_actual]),
        "estadisticas": {
            "por_categoria": por_categoria,
            "por_nivel": por_nivel,
            "por_ambito": por_ambito,
            "por_semana": por_semana,
        },
        "eventos": filtrados[:300],
    }


@app.get("/api/compendio-excel")
async def descargar_excel_compendio(
    request: Request,
    modo: str = "mensual",
    mes: str = "",
    enviar_telegram: bool = False,
):
    user = _verificar_token_sesion(request)
    if not user or user.get("rol") not in ROLES_LECTURA_COMPENDIO:
        return JSONResponse({"ok": False, "error": "No autorizado."}, status_code=403)

    tz_ve = timezone(timedelta(hours=-4))
    ahora_ve = datetime.now(tz_ve)
    anio_actual, mes_actual, _ = _obtener_semana_mes_hlv(ahora_ve)
    mes_obj = (mes or mes_actual).strip()

    base = _cargar_json_seguro(ARCHIVO_COMPENDIO, {"eventos": []})
    todos = base.get("eventos", []) if isinstance(base, dict) else (base if isinstance(base, list) else [])

    def _anio_seguro(ev: dict) -> int:
        try:
            return int(ev.get("anio", anio_actual))
        except (TypeError, ValueError):
            return anio_actual

    modo_norm = (modo or "mensual").strip().lower()
    if modo_norm == "anual":
        seleccion = [e for e in todos if _anio_seguro(e) == anio_actual]
        titulo = f"Compendio Anual {anio_actual}"
        nombre_archivo = f"Compendio_Anual_INSARAG_UTEE_{anio_actual}.xlsx"
    elif modo_norm == "semanal":
        hace_7d = datetime.now(timezone.utc).timestamp() - (7 * 86400)
        seleccion = [e for e in todos if float(e.get("timestamp", 0) or 0) >= hace_7d]
        titulo = f"Compendio Semanal {ahora_ve.strftime('%d/%m/%Y')}"
        nombre_archivo = f"Compendio_Semanal_INSARAG_UTEE_{ahora_ve.strftime('%Y-%m-%d')}.xlsx"
    else:
        seleccion = [
            e for e in todos
            if str(e.get("mes", "")).strip() == mes_obj and _anio_seguro(e) == anio_actual
        ]
        titulo = f"Compendio Mensual {mes_obj} {anio_actual}"
        nombre_archivo = f"Compendio_Mensual_INSARAG_UTEE_{mes_obj}_{anio_actual}.xlsx"

    generado = _generar_excel_insarag(seleccion, titulo, modo=modo_norm)
    excel_bytes = generado.getvalue() if hasattr(generado, "getvalue") else generado
    if not isinstance(excel_bytes, (bytes, bytearray)) or len(excel_bytes) < 100:
        return JSONResponse({"ok": False, "error": "No se pudo generar el archivo XLSX."}, status_code=500)

    if enviar_telegram and TELEGRAM_TOKEN and TELEGRAM_CHAT_ID:
        url_doc = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendDocument"
        try:
            async with httpx.AsyncClient(timeout=25.0) as client:
                await client.post(
                    url_doc,
                    data={
                        "chat_id": TELEGRAM_CHAT_ID,
                        "caption": (
                            f"📊 {titulo.upper()} • Formato Estándar INSARAG\n"
                            f"Total registros: {len(seleccion)}\n"
                            f"Emitido por: {user.get('grado', '')} {user.get('nombre', '')}".strip()
                        ),
                    },
                    files={
                        "document": (
                            nombre_archivo,
                            bytes(excel_bytes),
                            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        )
                    },
                )
        except Exception as exc:
            print(f"[TELEGRAM COMPENDIO XLSX] {exc}")

    return Response(
        content=bytes(excel_bytes),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f'attachment; filename="{nombre_archivo}"',
            "Cache-Control": "no-store",
        },
    )

@app.post("/api/compendio-telegram-archivo")
@app.get("/api/compendio-telegram-archivo")
async def enviar_compendio_telegram_archivo(request: Request):
    user = _verificar_token_sesion(request)
    if not user or user.get("rol") not in ROLES_LECTURA_COMPENDIO:
        return JSONResponse({"ok": False, "telegram_ok": False, "error": "No autorizado."}, status_code=403)

    payload = {}
    if request.method == "POST":
        try:
            payload = await request.json()
        except Exception:
            payload = {}

    periodo = str(payload.get("periodo") or request.query_params.get("modo") or "semanal").lower().strip()
    ambito = str(payload.get("ambito") or request.query_params.get("ambito") or "TODOS").upper().strip()
    filas_front = payload.get("filas") if isinstance(payload.get("filas"), list) else []

    tz_ve = timezone(timedelta(hours=-4))
    ahora_ve = datetime.now(tz_ve)
    anio_actual, mes_actual, semana_actual = _obtener_semana_mes_hlv(ahora_ve)

    base = _cargar_json_seguro(ARCHIVO_COMPENDIO, {"eventos": []})
    todos = base.get("eventos", []) if isinstance(base, dict) else (base if isinstance(base, list) else [])

    def _anio_seguro(ev: dict) -> int:
        try:
            return int(ev.get("anio", anio_actual))
        except (TypeError, ValueError):
            return anio_actual

    if periodo == "anual":
        seleccion = [e for e in todos if _anio_seguro(e) == anio_actual]
        titulo = f"Compendio Anual {anio_actual} ({ambito})"
        nombre_archivo = f"Compendio_y_Cuadros_INSARAG_Anual_{anio_actual}_{ambito}.xlsx"
    elif periodo == "semanal":
        hace_7d = datetime.now(timezone.utc).timestamp() - (7 * 86400)
        seleccion = [e for e in todos if float(e.get("timestamp", 0) or 0) >= hace_7d]
        titulo = f"Compendio Semanal 7d ({ambito})"
        nombre_archivo = f"Compendio_y_Cuadros_INSARAG_Semanal_7d_{ambito}.xlsx"
    else:
        seleccion = [
            e for e in todos
            if str(e.get("mes", "")).strip() == mes_actual and _anio_seguro(e) == anio_actual
        ]
        titulo = f"Compendio Mensual {mes_actual} {anio_actual} ({ambito})"
        nombre_archivo = f"Compendio_y_Cuadros_INSARAG_Mensual_{mes_actual}_{anio_actual}_{ambito}.xlsx"

    if filas_front:
        huellas_existentes = {
            f"{str(e.get('titulo', '')).strip().lower()}|{str(e.get('ubicacion', '')).strip().lower()}"
            for e in seleccion
        }
        for f in filas_front:
            tit_f = str(f.get("Evento / Título") or "").strip()
            ubi_f = str(f.get("Ubicación") or "").strip()
            huella_f = f"{tit_f.lower()}|{ubi_f.lower()}"
            if huella_f in huellas_existentes:
                continue
            huellas_existentes.add(huella_f)
            seleccion.append({
                "ref_osocc": f"UTEE-{anio_actual}-{len(seleccion) + 1:04d}",
                "fecha_hlv": str(f.get("Hora Local (HLV)") or ahora_ve.strftime("%d/%m/%Y %H:%M HLV")),
                "fecha_utc": str(f.get("Hora Universal (UTC)") or ""),
                "mes": mes_actual,
                "semana": semana_actual,
                "ambito": str(f.get("Ámbito") or "INTERNACIONAL").upper(),
                "categoria": str(f.get("Categoría") or "EVENTO").upper(),
                "nivel": str(f.get("Nivel Alerta") or "AMARILLA").upper(),
                "titulo": tit_f,
                "ubicacion": ubi_f,
                "lat": "",
                "lon": "",
                "magnitud": "",
                "worksite_id": "N/A",
                "asr_nivel": "ASR-1",
                "lesionados": int(f.get("Lesionados / Vivos") or 0),
                "fallecidos_id": int(f.get("Fallecidos") or 0),
                "fallecidos_nn": 0,
                "damnificados": int(f.get("Damnificados") or 0),
                "infraestructura_afectada": int(f.get("Infraestructuras") or 0),
                "fuente": str(f.get("Fuente") or "Sala Situacional UTEE"),
                "operador": "Sala Situacional UTEE",
            })

    if ambito == "NACIONAL":
        seleccion = [e for e in seleccion if "NACIONAL" in str(e.get("ambito", "")).upper()]
    elif ambito == "INTERNACIONAL":
        seleccion = [e for e in seleccion if "INTERNACIONAL" in str(e.get("ambito", "")).upper()]

    generado = _generar_excel_insarag(seleccion, titulo, modo=periodo)
    excel_bytes = generado.getvalue() if hasattr(generado, "getvalue") else generado
    caption = (
        f"📊 {titulo.upper()} • Estándar INSARAG\n"
        f"Incluye: Hoja de Cuadros Estadísticos + Detalle Completo ({len(seleccion)} registro(s))\n"
        f"Emitido: {ahora_ve.strftime('%d/%m/%Y %H:%M HLV')}"
    )
    res = await _enviar_documento_telegram(nombre_archivo, bytes(excel_bytes), caption)
    return JSONResponse({"ok": bool(res.get("telegram_ok")), **res}, status_code=200 if res.get("telegram_ok") else 502)

@app.post("/api/reporte-manual-insarag")
async def guardar_reporte_manual_insarag(request: Request):
    user = _verificar_token_sesion(request)
    if not user or user.get("rol") not in ROLES_OPERACION_CAMPO:
        return JSONResponse({"ok": False, "error": "Sesión inválida."}, status_code=401)

    body = await request.json()
    lat = _a_float_seguro(body.get("lat"))
    lon = _a_float_seguro(body.get("lon"))
    ubic = str(body.get("ubicacion") or "Venezuela • Reporte de Campo").strip()
    ambito = _determinar_ambito_estricto(ubic, "Reporte Manual UTEE", lat, lon)

    evento_nuevo = {
        "id": f"manual_{secrets.token_hex(6)}",
        "categoria": str(body.get("categoria") or "ANTRÓPICO / INFRAESTRUCTURA").upper(),
        "nivel": str(body.get("nivel") or "NARANJA").upper(),
        "titulo": str(body.get("titulo") or "Novedad Operativa").strip(),
        "ubicacion": ubic,
        "ambito": ambito,
        "lat": lat,
        "lon": lon,
        "magnitud": str(body.get("magnitud") or "Reporte Validado"),
        "worksite_id": str(body.get("worksite_id") or "N/A"),
        "asr_nivel": str(body.get("asr_nivel") or "ASR-1"),
        "lesionados": int(body.get("lesionados") or 0),
        "fallecidos_id": int(body.get("fallecidos_id") or 0),
        "fallecidos_nn": int(body.get("fallecidos_nn") or 0),
        "damnificados": int(body.get("damnificados") or 0),
        "infraestructura_afectada": int(body.get("infraestructura_afectada") or 0),
        "fuente": "Reporte Operativo UTEE",
    }
    firma = f"{user.get('grado')} {user.get('nombre')} (C.I. {user.get('cedula')})"
    _registrar_eventos_compendio_insarag([evento_nuevo], operador_firma=firma)

    if body.get("worksite_id"):
        worksites = _cargar_json_seguro(ARCHIVO_WORKSITES, [])
        worksites.insert(0, {
            "worksite_id": evento_nuevo["worksite_id"],
            "asr_nivel": evento_nuevo["asr_nivel"],
            "ubicacion": ubic,
            "lat": lat,
            "lon": lon,
            "estado": str(body.get("estado_worksite") or "ACTIVO"),
            "operador": firma,
            "fecha_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        })
        _guardar_json_persistente(ARCHIVO_WORKSITES, worksites[:200], sync_gh=True)

    return {"ok": True, "evento": evento_nuevo}


@app.get("/api/victimas-insarag")
async def listar_victimas_insarag(request: Request):
    user = _verificar_token_sesion(request)
    if not user or user.get("rol") not in ROLES_OPERACION_CAMPO:
        return JSONResponse({"ok": False, "error": "No autorizado."}, status_code=401)
    return {"ok": True, "victimas": _cargar_json_seguro(ARCHIVO_VICTIMAS, [])}


@app.post("/api/victimas-insarag")
async def registrar_victima_insarag(request: Request):
    user = _verificar_token_sesion(request)
    if not user or user.get("rol") not in ROLES_OPERACION_CAMPO:
        return JSONResponse({"ok": False, "error": "No autorizado."}, status_code=401)

    body = await request.json()
    victimas = _cargar_json_seguro(ARCHIVO_VICTIMAS, [])
    condicion = str(body.get("condicion") or "VIVO_ILESO").upper()
    sector = str(body.get("worksite_id") or "SEC-A1").upper()
    codigo_insarag = body.get("codigo_insarag") or f"{sector}-{'DEC' if 'FALLECIDO' in condicion else 'VIC'}-{len(victimas) + 1:03d}"

    ficha = {
        "id": f"vic_{secrets.token_hex(5)}",
        "codigo_insarag": codigo_insarag,
        "worksite_id": sector,
        "condicion": condicion,
        "nombres": str(body.get("nombres") or ("NO IDENTIFICADO (NN)" if condicion == "FALLECIDO_NN" else "")).strip().upper(),
        "apellidos": str(body.get("apellidos") or "").strip().upper(),
        "cedula": str(body.get("cedula") or "SIN DOCUMENTO").strip().upper(),
        "edad_estimada": str(body.get("edad_estimada") or "").strip(),
        "sexo": str(body.get("sexo") or "INDETERMINADO").upper(),
        "diagnostico_rasgos": str(body.get("diagnostico_rasgos") or "").strip(),
        "vestimenta_pertenencias": str(body.get("vestimenta_pertenencias") or "").strip(),
        "tipo_destino": str(body.get("tipo_destino") or ("CUSTODIA_FORENSE" if "FALLECIDO" in condicion else "REFUGIO")).upper(),
        "sitio_destino": str(body.get("sitio_destino") or "").strip(),
        "contacto_emergencia": str(body.get("contacto_emergencia") or "").strip(),
        "telefono_emergencia": str(body.get("telefono_emergencia") or "").strip(),
        "fecha_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "fecha_hlv": datetime.now(timezone(timedelta(hours=-4))).strftime("%d/%m/%Y %H:%M HLV"),
        "operador": f"{user.get('grado')} {user.get('nombre')}",
    }
    victimas.insert(0, ficha)
    _guardar_json_persistente(ARCHIVO_VICTIMAS, victimas[:1000], sync_gh=True)
    return {"ok": True, "ficha": ficha}

import time

_TG_DEDUP_LOCK = asyncio.Lock()
_TG_DEDUP_CACHE: dict[str, float] = {}
_TG_DEDUP_TTL_SEG = 900  # 15 minutos


def _huella_telegram_texto(texto: str) -> str:
    limpio = re.sub(r"hora\s*(hlv|utc|local)?\s*:?\s*[^\n]*", "", texto.lower())
    limpio = re.sub(r"\[parte\s+\d+/\d+\]", "", limpio)
    limpio = " ".join(limpio.split())
    return hashlib.sha256(limpio.encode("utf-8")).hexdigest()


def _es_duplicado_telegram(clave: str, ttl_seg: int = _TG_DEDUP_TTL_SEG) -> bool:
    ahora = time.monotonic()
    expiradas = [k for k, exp in _TG_DEDUP_CACHE.items() if exp <= ahora]
    for k in expiradas:
        del _TG_DEDUP_CACHE[k]
    if clave in _TG_DEDUP_CACHE:
        return True
    _TG_DEDUP_CACHE[clave] = ahora + ttl_seg
    return False


@app.post("/api/alerta-telegram")
async def enviar_alerta_telegram(request: Request):
    try:
        payload = await request.json()
    except Exception:
        return JSONResponse({"telegram_ok": False, "error": "JSON inválido"}, status_code=400)

    texto = str(payload.get("mensaje") or payload.get("mensaje_markdown") or payload.get("texto") or "").strip()
    if not texto:
        return JSONResponse({"telegram_ok": False, "error": "Mensaje vacío"}, status_code=400)

    huella = _huella_telegram_texto(texto)
    async with _TG_DEDUP_LOCK:
        if _es_duplicado_telegram(f"msg:{huella}"):
            return {"telegram_ok": True, "deduplicado": True}

    return await despachar_mensaje_telegram(texto)

@app.get("/api/probar-telegram")
async def probar_telegram(request: Request):
    user = _verificar_token_sesion(request)
    if not user or user.get("rol") not in ROLES_ADMIN_SEGURIDAD:
        return JSONResponse({"telegram_ok": False, "error": "No autorizado."}, status_code=403)
    hora_ve = datetime.now(timezone(timedelta(hours=-4))).strftime("%d/%m/%Y %H:%M:%S HLV")
    hora_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    mensaje = (
        f"✅ PRUEBA DE ENLACE OPERATIVO UTEE SUCRE (ESTÁNDAR INSARAG)\n"
        f"Canal de alertas Telegram conectado correctamente.\n"
        f"Hora Local: {hora_ve} | Hora UTC: {hora_utc}"
    )
    return await despachar_mensaje_telegram(mensaje)


async def _enviar_documento_telegram(nombre_archivo: str, contenido_bytes: bytes, caption: str) -> dict:
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        return {"telegram_ok": False, "error": "Configure TELEGRAM_TOKEN y TELEGRAM_CHAT_ID"}

    url_doc = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendDocument"
    files = {
        "document": (
            nombre_archivo,
            contenido_bytes,
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
    }

    async with TELEGRAM_LOCK:
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.post(
                    url_doc,
                    data={"chat_id": TELEGRAM_CHAT_ID, "caption": caption[:1020]},
                    files=files,
                )
                data = resp.json() if resp.content else {}

                if resp.status_code == 429:
                    espera = float(data.get("parameters", {}).get("retry_after", 3))
                    await asyncio.sleep(min(espera, 6.0))
                    resp = await client.post(
                        url_doc,
                        data={"chat_id": TELEGRAM_CHAT_ID, "caption": caption[:1020]},
                        files=files,
                    )
                    data = resp.json() if resp.content else {}

                if resp.status_code == 200 and data.get("ok", False):
                    return {"telegram_ok": True, "status": 200}

                motivo = data.get("description") or f"HTTP {resp.status_code}"
                print(f"[ERROR TELEGRAM DOCUMENTO] {resp.status_code}: {motivo}")
                return {"telegram_ok": False, "status": resp.status_code, "error": motivo, "detail": motivo}
        except Exception as exc:
            print(f"[EXCEPCIÓN TELEGRAM DOCUMENTO] {exc}")
            return {"telegram_ok": False, "error": str(exc), "detail": str(exc)}
        
def _es_ultimo_dia_mes_hlv(dt_ve: datetime) -> bool:
    manana = dt_ve + timedelta(days=1)
    return manana.day == 1


def _reiniciar_sistema_inicio_anio_hlv(ahora_ve: datetime) -> None:
    fecha_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    _guardar_json_persistente(
        ARCHIVO_COMPENDIO,
        {"eventos": [], "meses_cerrados": [], "reinicio_anual_hlv": ahora_ve.isoformat()},
        sync_gh=True,
        msg=f"Reinicio anual automático {ahora_ve.year} ({fecha_utc})",
    )
    _guardar_json_persistente(ARCHIVO_VICTIMAS, [], sync_gh=True, msg=f"Reinicio víctimas {ahora_ve.year}")
    _guardar_json_persistente(ARCHIVO_WORKSITES, [], sync_gh=True, msg=f"Reinicio worksites {ahora_ve.year}")


async def _bucle_cortes_diarios_telegram():
    tz_ve = timezone(timedelta(hours=-4))
    enviados_hoy = set()
    reinicios_anio = set()

    while True:
        try:
            ahora = datetime.now(tz_ve)
            clave_dia = ahora.strftime("%Y-%m-%d")
            hora_min = ahora.strftime("%H:%M")

            if ahora.hour == 0 and ahora.minute == 1:
                enviados_hoy = {k for k in enviados_hoy if k.startswith(clave_dia)}

            for corte_hm, etiqueta in (("06:00", "MATUTINO (06:00 HLV)"), ("21:00", "NOCTURNO (21:00 HLV)")):
                marca = f"{clave_dia}_{corte_hm}"
                if hora_min == corte_hm and marca not in enviados_hoy:
                    enviados_hoy.add(marca)
                    base = _cargar_json_seguro(ARCHIVO_COMPENDIO, {"eventos": []})
                    todos = base.get("eventos", []) if isinstance(base, dict) else base
                    hace_24h = datetime.now(timezone.utc).timestamp() - 86400
                    recientes = [e for e in todos if float(e.get("timestamp", 0)) >= hace_24h]

                    por_cat = {}
                    for ev in recientes:
                        c = ev.get("categoria", "OTRO")
                        por_cat[c] = por_cat.get(c, 0) + 1
                    lineas_cat = (
                        "\n".join(f"- {k}: {v}" for k, v in sorted(por_cat.items(), key=lambda x: x[1], reverse=True))
                        or "- Sin eventos recientes"
                    )

                    mensaje_corte = (
                        f"🕒 REPORTE DIARIO {etiqueta} — UTEE SUCRE\n"
                        f"Fecha/Hora: {ahora.strftime('%d/%m/%Y %H:%M HLV')}\n"
                        f"Eventos últimas 24h: {len(recientes)}\n"
                        f"Cuadro por categoría:\n{lineas_cat}"
                    )
                    await despachar_mensaje_telegram(mensaje_corte)

            marca_sem = f"{clave_dia}_CIERRE_SEMANAL"
            if ahora.weekday() == 6 and hora_min == "21:00" and marca_sem not in enviados_hoy:
                enviados_hoy.add(marca_sem)
                base = _cargar_json_seguro(ARCHIVO_COMPENDIO, {"eventos": []})
                todos = base.get("eventos", []) if isinstance(base, dict) else base
                hace_7d = datetime.now(timezone.utc).timestamp() - (7 * 86400)
                sel_sem = [e for e in todos if float(e.get("timestamp", 0)) >= hace_7d]
                titulo_sem = f"Cierre Semanal {ahora.strftime('%d/%m/%Y')}"
                nombre_sem = f"Compendio_y_Cuadros_INSARAG_Semanal_{clave_dia}.xlsx"
                xlsx_sem = _generar_excel_insarag(sel_sem, titulo_sem, modo="semanal")
                cap_sem = (
                    f"📊 CIERRE SEMANAL AUTOMÁTICO • Estándar INSARAG\n"
                    f"Registros auditados (7d): {len(sel_sem)}\n"
                    f"Fecha/Hora: {ahora.strftime('%d/%m/%Y %H:%M HLV')}"
                )
                await _enviar_documento_telegram(nombre_sem, xlsx_sem, cap_sem)

            marca_mes = f"{clave_dia}_CIERRE_MENSUAL"
            if _es_ultimo_dia_mes_hlv(ahora) and hora_min == "21:00" and marca_mes not in enviados_hoy:
                enviados_hoy.add(marca_mes)
                anio_act, mes_act, _ = _obtener_semana_mes_hlv(ahora)
                base = _cargar_json_seguro(ARCHIVO_COMPENDIO, {"eventos": []})
                todos = base.get("eventos", []) if isinstance(base, dict) else base
                sel_mes = [e for e in todos if e.get("mes") == mes_act and int(e.get("anio", anio_act)) == anio_act]
                titulo_mes = f"Cierre Mensual {mes_act} {anio_act}"
                nombre_mes = f"Compendio_y_Cuadros_INSARAG_Mensual_{mes_act}_{anio_act}.xlsx"
                xlsx_mes = _generar_excel_insarag(sel_mes, titulo_mes, modo="mensual")
                cap_mes = (
                    f"📊 CIERRE MENSUAL AUTOMÁTICO • Estándar INSARAG\n"
                    f"Período: {mes_act} {anio_act} | Registros: {len(sel_mes)}\n"
                    f"Fecha/Hora: {ahora.strftime('%d/%m/%Y %H:%M HLV')}"
                )
                await _enviar_documento_telegram(nombre_mes, xlsx_mes, cap_mes)

            marca_anio = f"{clave_dia}_CIERRE_ANUAL"
            if ahora.month == 12 and ahora.day == 31 and hora_min == "23:55" and marca_anio not in enviados_hoy:
                enviados_hoy.add(marca_anio)
                anio_cierre = ahora.year
                base = _cargar_json_seguro(ARCHIVO_COMPENDIO, {"eventos": []})
                todos = base.get("eventos", []) if isinstance(base, dict) else base
                sel_anio = [e for e in todos if int(e.get("anio", anio_cierre)) == anio_cierre]
                titulo_anio = f"Cierre Anual {anio_cierre}"
                nombre_anio = f"Compendio_y_Cuadros_INSARAG_Anual_{anio_cierre}.xlsx"
                xlsx_anio = _generar_excel_insarag(sel_anio, titulo_anio, modo="anual")
                cap_anio = (
                    f"📊 CIERRE ANUAL AUTOMÁTICO • Estándar INSARAG\n"
                    f"Año: {anio_cierre} | Registros totales: {len(sel_anio)}\n"
                    f"Fecha/Hora: {ahora.strftime('%d/%m/%Y %H:%M HLV')}"
                )
                await _enviar_documento_telegram(nombre_anio, xlsx_anio, cap_anio)

            clave_reset_anio = f"RESET_{ahora.year}"
            if ahora.month == 1 and ahora.day == 1 and ahora.hour == 0 and ahora.minute == 0 and clave_reset_anio not in reinicios_anio:
                reinicios_anio.add(clave_reset_anio)
                _reiniciar_sistema_inicio_anio_hlv(ahora)
                await despachar_mensaje_telegram(
                    f"🔄 REINICIO GENERAL DE INICIO DE AÑO ({ahora.year})\n"
                    f"Contadores y registros reiniciados en cero para el {ahora.strftime('%d/%m/%Y %H:%M HLV')}."
                )
        except Exception as e:
            print(f"[Cron Diario Telegram] {e}")
        await asyncio.sleep(30)


async def verificar_y_enviar_mapa_inameh(forzar: bool = False) -> dict:
    async with _lock_mapa_inameh:
        estado = _cargar_estado_mapa_inameh()
        hallazgo = await obtener_imagen_mapa_riesgo_inameh()
        if not hallazgo:
            return {"ok": False, "enviado": False, "motivo": "No se pudo localizar la imagen del mapa en INAMEH"}

        img_bytes, img_url, validez = hallazgo
        huella = hashlib.sha256(img_bytes).hexdigest()
        cambio_detectado = huella != estado.get("sha256", "")

        tz_ve = timezone(timedelta(hours=-4))
        ahora_ve = datetime.now(tz_ve).strftime("%d/%m/%Y %H:%M HLV")
        ahora_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        ARCHIVO_MAPA_INAMEH_IMG.write_bytes(img_bytes)

        ahora_ts = datetime.now(timezone.utc).timestamp()
        ultimo_envio_ts = float(estado.get("ultimo_envio_ts") or 0)
        ultimo_sha_enviado = str(estado.get("ultimo_sha_enviado") or estado.get("sha256") or "")

        cooldown_seg = 7200 if not cambio_detectado else 1800
        en_cooldown = (ahora_ts - ultimo_envio_ts) < cooldown_seg

        if huella == ultimo_sha_enviado and (ahora_ts - ultimo_envio_ts) < 3600:
            return {
                "ok": True,
                "enviado": False,
                "motivo": "Mapa idéntico ya enviado recientemente (deduplicado)",
                "sha256": huella,
            }

        if not cambio_detectado and (not forzar or en_cooldown):
            estado["ultima_revision_utc"] = ahora_utc
            _guardar_estado_mapa_inameh(estado)
            return {
                "ok": True,
                "enviado": False,
                "motivo": "Cooldown activo / sin cambios",
                "sha256": huella,
            }

        caption = (
            "🔥 UTEE SUCRE — MAPA DE RIESGO DE INCENDIOS (INAMEH)\n"
            + (f"📅 Validez: {validez}\n" if validez else "")
            + f"🛰️ Fuente: {INAMEH_MAPA_RIESGO_URL}\n"
            + f"🕒 Hora HLV: {ahora_ve}"
        )
        ok_tg, detalle_tg = await _enviar_foto_mapa_inameh_telegram(img_bytes, caption)
        if not ok_tg:
            return {"ok": False, "enviado": False, "motivo": detalle_tg, "sha256": huella}

        estado.update({
            "sha256": huella,
            "ultimo_sha_enviado": huella,
            "img_url": img_url,
            "validez": validez,
            "ultima_revision_utc": ahora_utc,
            "ultimo_envio_utc": ahora_utc,
            "ultimo_envio_ts": ahora_ts,
        })
        _guardar_estado_mapa_inameh(estado)
        return {"ok": True, "enviado": True, "cambio_detectado": cambio_detectado, "sha256": huella, "img_url": img_url}


async def _bucle_vigilancia_mapa_inameh(intervalo_segundos: int = 1800):
    await asyncio.sleep(60)
    while True:
        try:
            await verificar_y_enviar_mapa_inameh(forzar=False)
        except Exception as e:
            print(f"[Vigilancia Mapa INAMEH] {e}")
        await asyncio.sleep(intervalo_segundos)


# --- PUENTE AUTOMÁTICO SAM-AT (TELETHON EN LA NUBE) ---
async def _iniciar_puente_sam_at_en_nube():
    tg_api_id = os.getenv("TG_API_ID", "").strip()
    tg_api_hash = os.getenv("TG_API_HASH", "").strip()
    tg_session = os.getenv("TG_STRING_SESSION", "").strip()
    canal_destino = int(os.getenv("TELEGRAM_CHAT_ID", "-1004378764314"))

    if not (tg_api_id and tg_api_hash and tg_session):
        print("[SAM-AT] Faltan variables TG_API_ID / TG_API_HASH / TG_STRING_SESSION. Puente desactivado.")
        return

    try:
        from telethon import TelegramClient, events
        from telethon.sessions import StringSession

        client = TelegramClient(StringSession(tg_session), int(tg_api_id), tg_api_hash)
        await client.connect()

        if not await client.is_user_authorized():
            print("[SAM-AT] La sesión StringSession no está autorizada.")
            return

        canal_origen = None
        async for dialog in client.iter_dialogs():
            if "sam-at" in (dialog.name or "").lower():
                canal_origen = dialog.entity
                print(f"[SAM-AT] Conectado en la nube a: {dialog.name} | ID: {dialog.id}")
                break

        if not canal_origen:
            print("[SAM-AT] No se encontró el canal SAM-AT en los diálogos.")
            return

        sam_at_vistos = set()

        @client.on(events.NewMessage(chats=canal_origen))
        async def _reenviar_mapa_sam_at(event):
            if event.id in sam_at_vistos:
                return
            if event.photo or event.document:
                sam_at_vistos.add(event.id)
                if len(sam_at_vistos) > 500:
                    sam_at_vistos.clear()
                caption = event.raw_text or "🔥 Mapa actualizado desde SAM-AT (INAMEH)"
                await client.send_file(
                    canal_destino,
                    event.media,
                    caption=f"{caption}\n\n📡 Fuente: SAM-AT • UTEE Sucre",
                )
                print(f"[SAM-AT] Mapa {event.id} reenviado al canal UTEE.")

        await client.run_until_disconnected()
    except Exception as e:
        print(f"[SAM-AT] Error en puente nube: {e}")


@app.on_event("startup")
async def iniciar_tareas_programadas_utee():
    asyncio.create_task(_bucle_cortes_diarios_telegram())
    asyncio.create_task(_bucle_vigilancia_mapa_inameh(1800))
    asyncio.create_task(_iniciar_puente_sam_at_en_nube())

rss_router = APIRouter()

RSS_SOURCES = [
    {
        "nombre": "Prensa ES (Emergencias 24h)",
        "categoria": "emergencia",
        "url": "https://news.google.com/rss/search?q=(inundaci%C3%B3n+OR+inundaciones+OR+temporal+OR+desborde+OR+derrumbe+OR+evacuados)+when:1d&hl=es-419&gl=US&ceid=US:es-419",
    },
    {
        "nombre": "Prensa EN (Global 24h)",
        "categoria": "emergencia",
        "url": "https://news.google.com/rss/search?q=(flood+OR+flooding+OR+landslide+OR+storm+OR+emergency)+when:1d&hl=en-US&gl=US&ceid=US:en",
    },
    {
        "nombre": "ReliefWeb (ONU Desastres)",
        "categoria": "emergencia",
        "url": "https://reliefweb.int/disasters/rss.xml",
    },
    {
        "nombre": "OMS / WHO Disease Outbreak News",
        "categoria": "sanitario",
        "url": "https://www.who.int/feeds/entity/csr/don/en/rss.xml",
    },
    {
        "nombre": "Prensa ES (Brotes y Salud 24h)",
        "categoria": "sanitario",
        "url": "https://news.google.com/rss/search?q=(brote+OR+epidemia+OR+dengue+OR+leptospirosis+OR+c%C3%B3lera+OR+%22viruela+s%C3%ADmica%22+OR+mpox)+when:1d&hl=es-419&gl=US&ceid=US:es-419",
    },
    {
        "nombre": "Prensa EN (Outbreaks 24h)",
        "categoria": "sanitario",
        "url": "https://news.google.com/rss/search?q=(outbreak+OR+epidemic+OR+WHO+OR+PAHO+OR+cholera+OR+mpox)+when:1d&hl=en-US&gl=US&ceid=US:en",
    },
]

_rss_cache = {"timestamp": 0, "items": []}
RSS_CACHE_TTL = 600


@rss_router.get("/api/alertas-rss")
def obtener_alertas_rss(pais: str = "", categoria: str = ""):
    ahora = time.time()
    if ahora - _rss_cache["timestamp"] > RSS_CACHE_TTL or not _rss_cache["items"]:
        vistos = set()
        items = []
        for src in RSS_SOURCES:
            try:
                feed = feedparser.parse(src["url"])
                for entry in feed.entries[:25]:
                    titulo = getattr(entry, "title", "").strip()
                    enlace = getattr(entry, "link", "").strip()
                    if not titulo or enlace in vistos:
                        continue
                    vistos.add(enlace)
                    items.append({
                        "fuente": src["nombre"],
                        "categoria": src.get("categoria", "emergencia"),
                        "titulo": titulo,
                        "enlace": enlace,
                        "fecha": getattr(entry, "published", ""),
                        "ambito": "internacional",
                    })
            except Exception as e:
                print(f"Error leyendo RSS {src['nombre']}: {e}")
        _rss_cache["items"] = items
        _rss_cache["timestamp"] = ahora

    resultados = _rss_cache["items"]
    if categoria:
        cat = categoria.strip().lower()
        resultados = [i for i in resultados if i.get("categoria", "").lower() == cat]
    if pais:
        p = pais.strip().lower()
        resultados = [i for i in resultados if p in i["titulo"].lower()]
    return {"total": len(resultados), "items": resultados}

# ================= TRAMO FINAL CONSOLIDADO UTEE (CERO FUNCIONES DUPLICADAS NI CHOQUES) =================
from email.utils import parsedate_to_datetime
from modulo_repliegue import _autenticar_headers as _auth_repliegue_oficial

ARCHIVO_ESTADO_CIERRES_TG = BASE_DIR / "estado_cierres_excel_tg.json"
ARCHIVO_TG_DEDUP_PERSIST = BASE_DIR / "telegram_alertas_dedup.json"
ROLES_SOLO_CREADORA = {"creadora", "creador"}
_LOCK_SYNC_GLOBAL_UTEE = asyncio.Lock()
_CACHE_SESIONES_GLOBAL: list[dict] = []
_SET_SESIONES_ELIMINADAS_GLOBAL: set[str] = set()
_SET_EVENTOS_ELIMINADOS_GLOBAL: set[str] = set()
GIST_FILE_ESTADO_GLOBAL = "utee_estado_sincronizado_global.json"

# 1. UNIFICAR AUTENTICACIÓN DE APP.PY CON MODULO_REPLIEGUE.PY (ELIMINA HTTP 403)
_verificar_token_sesion_base = _verificar_token_sesion


def _verificar_sesion_unificada_utee(request: Request) -> dict | None:
    u = _verificar_token_sesion_base(request)
    if u:
        return u
    usr_h = (request.headers.get("X-Usuario-Utee") or "").strip()
    clv_h = (request.headers.get("X-Clave-Utee") or "").strip()
    if usr_h and clv_h:
        ses_rep = _auth_repliegue_oficial(usr_h, clv_h)
        if ses_rep:
            rol_r = str(ses_rep.get("rol") or "").lower().strip()
            rol_norm = "creadora" if rol_r in ("creador", "creadora") else rol_r
            return {
                "cedula": "17754879" if rol_norm == "creadora" else "10000001",
                "nombre": ses_rep.get("etiqueta") or usr_h.upper(),
                "grado": "TCNEL" if rol_norm == "creadora" else "MANDO",
                "rol": rol_norm,
                "redi": ses_rep.get("redi") or "NIVEL CENTRAL",
            }
    return None


_verificar_token_sesion = _verificar_sesion_unificada_utee


def _verificar_solo_creadora_utee(request: Request) -> dict | None:
    u = _verificar_sesion_unificada_utee(request)
    if u and str(u.get("rol") or "").lower().strip() in ROLES_SOLO_CREADORA:
        return u
    return None


@app.middleware("http")
async def _middleware_candado_unico_creadora(request: Request, call_next):
    ruta = request.url.path.lower()
    metodo = request.method.upper()
    rutas_exclusivas_creadora = (
        "/api/compendio-eliminar-evento",
        "/api/repliegue/compendio-eventos/eliminar",
        "/api/repliegue/sesiones/eliminar",
        "/api/repliegue/sesiones/revocar",
        "/api/sesiones-eliminar-registro",
        "/api/auditoria-seguridad/usuario",
        "/api/repliegue/nomina",
    )
    if metodo in ("POST", "PUT", "DELETE", "PATCH") and any(ruta.startswith(p) for p in rutas_exclusivas_creadora):
        if not _verificar_solo_creadora_utee(request):
            return JSONResponse(
                {
                    "ok": False,
                    "detail": "⛔ Acción reservada exclusivamente a la Creadora del sistema.",
                    "error": "⛔ Acción reservada exclusivamente a la Creadora del sistema.",
                },
                status_code=403,
            )
    return await call_next(request)


async def _recuperar_json_github_si_falta(ruta_local: Path, defecto):
    if ruta_local.exists():
        return _cargar_json_seguro(ruta_local, defecto)
    if not GITHUB_TOKEN_SYNC:
        return defecto
    url = f"https://api.github.com/repos/{GITHUB_REPO_SYNC}/contents/{ruta_local.name}"
    headers = {
        "Authorization": f"Bearer {GITHUB_TOKEN_SYNC}",
        "Accept": "application/vnd.github+json",
    }
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            r = await client.get(url, headers=headers)
            if r.status_code == 200:
                b64_txt = (r.json().get("content") or "").replace("\n", "")
                if b64_txt:
                    dec = base64.b64decode(b64_txt).decode("utf-8")
                    datos = json.loads(dec)
                    ruta_local.write_text(json.dumps(datos, ensure_ascii=False, indent=2), encoding="utf-8")
                    return datos
    except Exception as e:
        print(f"[GitHub Restore {ruta_local.name}] {e}")
    return defecto


# 2. MAPA INAMEH: SOLO ENVIAR CUANDO LA PÁGINA OFICIAL DE INAMEH REALMENTE ACTUALICE LA IMAGEN O VALIDEZ
async def verificar_y_enviar_mapa_inameh(forzar: bool = False) -> dict:
    async with _lock_mapa_inameh:
        estado = await _recuperar_json_github_si_falta(ARCHIVO_MAPA_INAMEH_STATE, {})
        if not isinstance(estado, dict):
            estado = {}

        hallazgo = await obtener_imagen_mapa_riesgo_inameh()
        if not hallazgo:
            return {"ok": False, "enviado": False, "motivo": "No se pudo localizar la imagen en INAMEH"}

        img_bytes, img_url, validez = hallazgo
        huella = hashlib.sha256(img_bytes).hexdigest()
        validez_norm = re.sub(r"\s+", " ", (validez or "")).strip().lower()

        ultimo_sha = str(estado.get("ultimo_sha_enviado") or estado.get("sha256") or "")
        ultima_validez = str(estado.get("validez_norm") or "")
        ultima_url = str(estado.get("img_url") or "")

        misma_imagen = bool(ultimo_sha and huella == ultimo_sha)
        misma_edicion = bool(validez_norm and ultima_validez and validez_norm == ultima_validez and img_url == ultima_url)
        cambio_real_en_fuente = not (misma_imagen or misma_edicion)

        tz_ve = timezone(timedelta(hours=-4))
        ahora_ve = datetime.now(tz_ve).strftime("%d/%m/%Y %H:%M HLV")
        ahora_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        ahora_ts = datetime.now(timezone.utc).timestamp()
        ARCHIVO_MAPA_INAMEH_IMG.write_bytes(img_bytes)

        if not cambio_real_en_fuente and not forzar:
            return {
                "ok": True,
                "enviado": False,
                "motivo": "Sin actualización nueva en la página de INAMEH",
                "sha256": huella,
            }

        if misma_imagen and (ahora_ts - float(estado.get("ultimo_envio_ts") or 0)) < 21600:
            return {
                "ok": True,
                "enviado": False,
                "motivo": "Esta edición del mapa INAMEH ya fue enviada al grupo",
                "sha256": huella,
            }

        caption = (
            "🔥 UTEE SUCRE — MAPA DE RIESGO DE INCENDIOS (INAMEH)\n"
            + (f"📅 Validez: {validez}\n" if validez else "")
            + f"🛰️ Fuente: {INAMEH_MAPA_RIESGO_URL}\n"
            + f"🕒 Hora HLV: {ahora_ve}"
        )
        ok_tg, detalle_tg = await _enviar_foto_mapa_inameh_telegram(img_bytes, caption)
        if not ok_tg:
            return {"ok": False, "enviado": False, "motivo": detalle_tg, "sha256": huella}

        estado.update({
            "sha256": huella,
            "ultimo_sha_enviado": huella,
            "validez": validez,
            "validez_norm": validez_norm,
            "img_url": img_url,
            "ultima_revision_utc": ahora_utc,
            "ultimo_envio_utc": ahora_utc,
            "ultimo_envio_ts": ahora_ts,
        })
        _guardar_json_persistente(ARCHIVO_MAPA_INAMEH_STATE, estado, sync_gh=True, msg="Estado Mapa INAMEH [skip ci]")
        return {"ok": True, "enviado": True, "cambio_detectado": cambio_real_en_fuente, "sha256": huella}


# Limpiar rutas previas una sola vez para evitar cualquier duplicidad en FastAPI
app.router.routes = [
    r for r in app.router.routes
    if getattr(r, "path", "") not in {
        "/api/alerta-telegram",
        "/api/alertas-rss",
        "/api/compendio-telegram-archivo",
        "/api/compendio-descargar-xlsx",
        "/api/compendio-eliminar-evento",
        "/api/sesiones-bitacora-permanente",
        "/api/sesiones-eliminar-registro",
        "/api/sesiones-exportar-xlsx",
        "/api/estado-sincronizado-utee",
    }
]


# 3. DEDUPLICACIÓN PERSISTENTE DE ALERTAS AUTOMÁTICAS EN TELEGRAM
_LOCK_DEDUP_PERSIST = asyncio.Lock()
_CACHE_DEDUP_MEM: dict[str, float] = {}


def _huella_alerta_estable(texto: str) -> tuple[str, int]:
    t_low = texto.lower()
    es_manual_o_corte = any(k in t_low for k in ("reporte en sala", "reporte matutino", "reporte nocturno", "reporte situacional", "prueba de enlace"))
    sin_hora = re.sub(r"🕒?\s*hora\s*(hlv|utc|local)?\s*:?\s*[^\n]*", "", t_low)
    sin_hora = re.sub(r"📊\s*magnitud/reg\.\s*:\s*-?\d+(?:\.\d+)?°c[^\n]*", "", sin_hora)
    sin_hora = " ".join(sin_hora.split())
    ttl = 90 if es_manual_o_corte else 43200
    return hashlib.sha256(sin_hora.encode("utf-8")).hexdigest()[:24], ttl


@app.post("/api/alerta-telegram")
async def enviar_alerta_telegram_persistente(request: Request):
    try:
        payload = await request.json()
    except Exception:
        return JSONResponse({"telegram_ok": False, "error": "JSON inválido"}, status_code=400)

    texto = str(payload.get("mensaje") or payload.get("mensaje_markdown") or payload.get("texto") or "").strip()
    if not texto:
        return JSONResponse({"telegram_ok": False, "error": "Mensaje vacío"}, status_code=400)

    huella, ttl = _huella_alerta_estable(texto)
    ahora_ts = datetime.now(timezone.utc).timestamp()

    async with _LOCK_DEDUP_PERSIST:
        if not _CACHE_DEDUP_MEM:
            guardado = await _recuperar_json_github_si_falta(ARCHIVO_TG_DEDUP_PERSIST, {})
            if isinstance(guardado, dict):
                _CACHE_DEDUP_MEM.update({k: float(v) for k, v in guardado.items() if float(v) > ahora_ts})

        for k in [k for k, exp in _CACHE_DEDUP_MEM.items() if exp <= ahora_ts]:
            del _CACHE_DEDUP_MEM[k]

        if huella in _CACHE_DEDUP_MEM:
            return {"telegram_ok": True, "deduplicado": True}

        _CACHE_DEDUP_MEM[huella] = ahora_ts + ttl
        _guardar_json_persistente(ARCHIVO_TG_DEDUP_PERSIST, _CACHE_DEDUP_MEM, sync_gh=False)

    return await despachar_mensaje_telegram(texto)


# 4. COMPENDIO EXCEL (.XLSX) + ENVÍO MANUAL Y CIERRES AUTOMÁTICOS A TELEGRAM (UNA SOLA INSTANCIA)
async def _enviar_xlsx_compendio_telegram_utee(nombre_archivo: str, contenido_bytes: bytes, caption: str) -> dict:
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        return {"telegram_ok": False, "error": "Configure TELEGRAM_TOKEN y TELEGRAM_CHAT_ID"}

    url_doc = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendDocument"
    mime_xlsx = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

    async with TELEGRAM_LOCK:
        try:
            async with httpx.AsyncClient(timeout=35.0) as client:
                resp = await client.post(
                    url_doc,
                    data={"chat_id": TELEGRAM_CHAT_ID, "caption": caption[:1020]},
                    files={"document": (nombre_archivo, contenido_bytes, mime_xlsx)},
                )
                data = resp.json() if resp.content else {}

                if resp.status_code == 429:
                    espera = float(data.get("parameters", {}).get("retry_after", 3))
                    await asyncio.sleep(min(espera, 6.0))
                    resp = await client.post(
                        url_doc,
                        data={"chat_id": TELEGRAM_CHAT_ID, "caption": caption[:1020]},
                        files={"document": (nombre_archivo, contenido_bytes, mime_xlsx)},
                    )
                    data = resp.json() if resp.content else {}

                if (
                    not data.get("ok")
                    and "chat not found" in str(data.get("description", "")).lower()
                    and TELEGRAM_CHAT_ID.startswith("-100")
                    and len(TELEGRAM_CHAT_ID) > 4
                ):
                    chat_alt = "-" + TELEGRAM_CHAT_ID[4:]
                    resp_alt = await client.post(
                        url_doc,
                        data={"chat_id": chat_alt, "caption": caption[:1020]},
                        files={"document": (nombre_archivo, contenido_bytes, mime_xlsx)},
                    )
                    data_alt = resp_alt.json() if resp_alt.content else {}
                    if resp_alt.status_code == 200 and data_alt.get("ok"):
                        resp, data = resp_alt, data_alt

                if resp.status_code == 200 and data.get("ok", False):
                    return {"telegram_ok": True, "ok": True, "status": 200}

                motivo = data.get("description") or f"HTTP {resp.status_code}"
                return {"telegram_ok": False, "ok": False, "status": resp.status_code, "error": motivo, "detail": motivo}
        except Exception as exc:
            return {"telegram_ok": False, "ok": False, "error": str(exc), "detail": str(exc)}


def _armar_datos_excel_compendio_utee(periodo_raw: str, ambito_raw: str, filas_front: list | None = None):
    periodo = str(periodo_raw or "mensual").lower().strip()
    if periodo not in ("semanal", "mensual", "anual"):
        periodo = "mensual"
    ambito = str(ambito_raw or "TODOS").upper().strip()

    tz_ve = timezone(timedelta(hours=-4))
    ahora_ve = datetime.now(tz_ve)
    ahora_ts = datetime.now(timezone.utc).timestamp()
    anio_actual, mes_actual, semana_actual = _obtener_semana_mes_hlv(ahora_ve)

    base = _cargar_json_seguro(ARCHIVO_COMPENDIO, {"eventos": []})
    todos = list(base.get("eventos", []) if isinstance(base, dict) else base)

    def _ts_seg(ev_obj):
        raw = float(ev_obj.get("timestamp") or ev_obj.get("timestampMs") or 0)
        return raw / 1000.0 if raw > 1e11 else raw

    if periodo == "anual":
        corte = ahora_ts - (365 * 86400)
        seleccion = [e for e in todos if int(e.get("anio", anio_actual)) == anio_actual or _ts_seg(e) >= corte]
        titulo = f"Compendio Anual {anio_actual} ({ambito})"
        nombre_archivo = f"Compendio_INSARAG_Anual_{anio_actual}_{ambito}.xlsx"
    elif periodo == "semanal":
        corte = ahora_ts - (7 * 86400)
        seleccion = [e for e in todos if _ts_seg(e) >= corte]
        titulo = f"Compendio Semanal 7d ({ambito})"
        nombre_archivo = f"Compendio_INSARAG_Semanal_7d_{ambito}.xlsx"
    else:
        corte = ahora_ts - (30 * 86400)
        seleccion = [
            e for e in todos
            if (e.get("mes") == mes_actual and int(e.get("anio", anio_actual)) == anio_actual) or _ts_seg(e) >= corte
        ]
        titulo = f"Compendio Mensual {mes_actual} {anio_actual} ({ambito})"
        nombre_archivo = f"Compendio_INSARAG_Mensual_{mes_actual}_{anio_actual}_{ambito}.xlsx"

    if isinstance(filas_front, list) and filas_front:
        huellas = {
            f"{str(e.get('titulo', '')).strip().lower()}|{str(e.get('ubicacion', '')).strip().lower()}"
            for e in seleccion
        }
        for f in filas_front:
            if not isinstance(f, dict):
                continue
            tit_f = str(f.get("Evento / Título") or f.get("titulo") or "").strip()
            ubi_f = str(f.get("Ubicación") or f.get("ubicacion") or "").strip()
            if not tit_f and not ubi_f:
                continue
            huella_f = f"{tit_f.lower()}|{ubi_f.lower()}"
            if huella_f in huellas:
                continue
            huellas.add(huella_f)

            amb_f_raw = str(f.get("Ámbito") or f.get("ambito") or "").upper()
            if "INTERNACIONAL" in amb_f_raw or ubi_f.lower().startswith("internacional"):
                amb_f = "INTERNACIONAL"
            elif "NACIONAL" in amb_f_raw or "venezuela" in ubi_f.lower():
                amb_f = "NACIONAL (VE)"
            else:
                es_nac = _determinar_ambito_estricto(ubi_f, str(f.get("Fuente") or "")) == "nacional"
                amb_f = "NACIONAL (VE)" if es_nac else "INTERNACIONAL"

            seleccion.append({
                "ref_osocc": f"UTEE-{anio_actual}-{len(seleccion) + 1:04d}",
                "fecha_hlv": str(f.get("Hora Local (HLV)") or ahora_ve.strftime("%d/%m/%Y %H:%M HLV")),
                "fecha_utc": str(f.get("Hora Universal (UTC)") or ""),
                "anio": anio_actual,
                "mes": mes_actual,
                "semana": semana_actual,
                "ambito": amb_f,
                "categoria": str(f.get("Categoría") or "EVENTO").upper(),
                "nivel": str(f.get("Nivel Alerta") or "AMARILLA").upper(),
                "titulo": tit_f,
                "ubicacion": ubi_f,
                "lat": "",
                "lon": "",
                "magnitud": "",
                "worksite_id": "N/A",
                "asr_nivel": "ASR-1",
                "lesionados": int(f.get("Lesionados / Vivos") or 0),
                "fallecidos_id": int(f.get("Fallecidos") or 0),
                "fallecidos_nn": 0,
                "damnificados": int(f.get("Damnificados") or 0),
                "infraestructura_afectada": int(f.get("Infraestructuras") or 0),
                "fuente": str(f.get("Fuente") or "Sala Situacional UTEE"),
                "operador": "Sala Situacional UTEE",
            })

    limpios = []
    for e in seleccion:
        copia = dict(e)
        amb_act = str(copia.get("ambito") or "").upper().strip()
        ubi_act = str(copia.get("ubicacion") or "").lower().strip()
        if "INTERNACIONAL" in amb_act or ubi_act.startswith("internacional"):
            copia["ambito"] = "INTERNACIONAL"
        elif "NACIONAL" in amb_act or "venezuela" in ubi_act:
            copia["ambito"] = "NACIONAL (VE)"
        else:
            es_nac = _determinar_ambito_estricto(
                copia.get("ubicacion", ""), copia.get("fuente", ""), copia.get("lat"), copia.get("lon")
            ) == "nacional"
            copia["ambito"] = "NACIONAL (VE)" if es_nac else "INTERNACIONAL"
        copia["semana"] = re.sub(r"[:\\/?*\[\]]", "-", str(copia.get("semana") or semana_actual))[:28]
        copia["mes"] = re.sub(r"[:\\/?*\[\]]", "-", str(copia.get("mes") or mes_actual))[:28]
        limpios.append(copia)

    if ambito.startswith("NAC"):
        limpios = [e for e in limpios if "NACIONAL" in str(e.get("ambito", "")).upper()]
    elif ambito.startswith("INT"):
        limpios = [e for e in limpios if "INTERNACIONAL" in str(e.get("ambito", "")).upper()]

    excel_bytes = _generar_excel_insarag(limpios, titulo, modo=periodo)
    return excel_bytes, nombre_archivo, titulo, len(limpios), ahora_ve


@app.api_route("/api/compendio-descargar-xlsx", methods=["GET", "POST"])
async def descargar_compendio_xlsx_unificado(request: Request, periodo: str = "semanal", ambito: str = "TODOS"):
    filas = []
    if request.method == "POST":
        try:
            payload = await request.json()
            periodo = payload.get("periodo") or periodo
            ambito = payload.get("ambito") or ambito
            filas = payload.get("filas") if isinstance(payload.get("filas"), list) else []
        except Exception:
            pass

    excel_bytes, nombre_archivo, _, _, _ = await asyncio.to_thread(_armar_datos_excel_compendio_utee, periodo, ambito, filas)
    return Response(
        content=excel_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{nombre_archivo}"'},
    )


@app.api_route("/api/compendio-telegram-archivo", methods=["GET", "POST"])
async def enviar_compendio_telegram_archivo_unificado(request: Request, periodo: str = "semanal", ambito: str = "TODOS"):
    filas = []
    if request.method == "POST":
        try:
            payload = await request.json()
            periodo = payload.get("periodo") or periodo
            ambito = payload.get("ambito") or ambito
            filas = payload.get("filas") if isinstance(payload.get("filas"), list) else []
        except Exception:
            return JSONResponse({"telegram_ok": False, "error": "JSON inválido"}, status_code=400)

    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        return JSONResponse({"telegram_ok": False, "error": "Faltan credenciales de Telegram"}, status_code=400)

    excel_bytes, nombre_archivo, titulo, total_reg, ahora_ve = await asyncio.to_thread(
        _armar_datos_excel_compendio_utee, periodo, ambito, filas
    )
    caption = (
        f"📊 {titulo.upper()} • Estándar INSARAG\n"
        f"Incluye: Resumen Estadístico + Gráficas + Detalle ({total_reg} registro(s))\n"
        f"Emitido: {ahora_ve.strftime('%d/%m/%Y %H:%M HLV')}"
    )
    asyncio.create_task(_enviar_xlsx_compendio_telegram_utee(nombre_archivo, excel_bytes, caption))
    return {
        "ok": True,
        "telegram_ok": True,
        "archivo": nombre_archivo,
        "registros": total_reg,
        "mensaje": f"Documento {nombre_archivo} ({total_reg} registros) enviado a Telegram.",
    }


async def _bucle_cierres_excel_telegram_utee():
    tz_ve = timezone(timedelta(hours=-4))
    await asyncio.sleep(25)
    while True:
        try:
            ahora = datetime.now(tz_ve)
            clave_dia = ahora.strftime("%Y-%m-%d")
            estado = await _recuperar_json_github_si_falta(ARCHIVO_ESTADO_CIERRES_TG, {})
            if not isinstance(estado, dict):
                estado = {}

            m_sem = f"{clave_dia}_CIERRE_SEMANAL"
            if ahora.weekday() == 6 and ahora.hour == 21 and 0 <= ahora.minute <= 9 and not estado.get(m_sem):
                xlsx_b, nom_f, _, tot, _ = await asyncio.to_thread(_armar_datos_excel_compendio_utee, "semanal", "TODOS", [])
                res = await _enviar_xlsx_compendio_telegram_utee(
                    nom_f,
                    xlsx_b,
                    f"📊 CIERRE SEMANAL AUTOMÁTICO (7D) • Estándar INSARAG\nRegistros auditados: {tot}\nFecha/Hora: {ahora.strftime('%d/%m/%Y %H:%M HLV')}",
                )
                if res.get("telegram_ok"):
                    estado[m_sem] = ahora.isoformat()
                    _guardar_json_persistente(ARCHIVO_ESTADO_CIERRES_TG, estado, sync_gh=True, msg="Cierre Semanal TG [skip ci]")

            es_fin_mes = (ahora + timedelta(days=1)).day == 1
            m_mes = f"{clave_dia}_CIERRE_MENSUAL"
            if es_fin_mes and ahora.hour == 21 and 0 <= ahora.minute <= 9 and not estado.get(m_mes):
                xlsx_b, nom_f, tit_m, tot, _ = await asyncio.to_thread(_armar_datos_excel_compendio_utee, "mensual", "TODOS", [])
                res = await _enviar_xlsx_compendio_telegram_utee(
                    nom_f,
                    xlsx_b,
                    f"📊 CIERRE MENSUAL AUTOMÁTICO • Estándar INSARAG\n{tit_m} | Registros: {tot}\nFecha/Hora: {ahora.strftime('%d/%m/%Y %H:%M HLV')}",
                )
                if res.get("telegram_ok"):
                    estado[m_mes] = ahora.isoformat()
                    _guardar_json_persistente(ARCHIVO_ESTADO_CIERRES_TG, estado, sync_gh=True, msg="Cierre Mensual TG [skip ci]")

            m_anio = f"{ahora.year}_CIERRE_ANUAL"
            if ahora.month == 12 and ahora.day == 31 and ahora.hour == 23 and 50 <= ahora.minute <= 59 and not estado.get(m_anio):
                xlsx_b, nom_f, _, tot, _ = await asyncio.to_thread(_armar_datos_excel_compendio_utee, "anual", "TODOS", [])
                res = await _enviar_xlsx_compendio_telegram_utee(
                    nom_f,
                    xlsx_b,
                    f"📊 CIERRE ANUAL AUTOMÁTICO {ahora.year} • Estándar INSARAG\nRegistros totales: {tot}\nFecha/Hora: {ahora.strftime('%d/%m/%Y %H:%M HLV')}",
                )
                if res.get("telegram_ok"):
                    estado[m_anio] = ahora.isoformat()
                    _guardar_json_persistente(ARCHIVO_ESTADO_CIERRES_TG, estado, sync_gh=True, msg="Cierre Anual TG [skip ci]")
        except Exception as e:
            print(f"[Cierres Excel TG] {e}")
        await asyncio.sleep(30)


# 5. MONITOREO RSS MULTICANAL (GOOGLE NEWS + PRENSA + 11 CANALES TÉCNICOS — 24H)
CANALES_RSS_MULTIAMENAZA_UTEE = [
    ("Prensa Nacional VE", "Nacional", "ONDAS / VAGUADAS", 36, "https://news.google.com/rss/search?q=(sismo+OR+terremoto+OR+inundacion+OR+lluvias+OR+desborde+OR+deslizamiento+OR+derrumbe+OR+incendio+OR+emergencia+OR+%22Proteccion+Civil%22+OR+bomberos)+Venezuela+when:1d&hl=es-419&gl=VE&ceid=VE:es-419"),
    ("Prensa Nacional VE", "Nacional", "EPIDEMIOLOGÍA", 36, "https://news.google.com/rss/search?q=(alerta+sanitaria+OR+brote+OR+dengue+OR+epidemia+OR+hospital+emergencia+OR+salud)+Venezuela+when:1d&hl=es-419&gl=VE&ceid=VE:es-419"),
    ("Prensa Internacional", "Internacional", "INUNDACIÓN", 24, "https://news.google.com/rss/search?q=(terremoto+OR+tsunami+OR+inundaciones+OR+alud+OR+derrumbe+OR+huracan+OR+%22incendio+forestal%22+OR+erupcion+OR+evacuados)+when:1d&hl=es-419&gl=VE&ceid=VE:es-419"),
    ("Prensa Global (EN)", "Internacional", "INUNDACIÓN", 24, "https://news.google.com/rss/search?q=(earthquake+OR+tsunami+OR+%22flash+flood%22+OR+landslide+OR+wildfire+OR+volcanic+eruption+OR+hurricane+evacuation)+when:1d&hl=en-US&gl=US&ceid=US:en"),
    ("ReliefWeb ONU", "Internacional", "INUNDACIÓN", 48, "https://reliefweb.int/disasters/rss.xml"),
    ("Prensa Sanitaria 24h", "Internacional", "EPIDEMIOLOGÍA", 36, "https://news.google.com/rss/search?q=(brote+OR+epidemia+OR+%22alerta+sanitaria%22+OR+dengue+OR+H5N1+OR+H1N1+OR+influenza+OR+mpox+OR+colera+OR+leptospirosis+OR+sarampion)+when:1d&hl=es-419&gl=VE&ceid=VE:es-419"),
    ("FUNVISIS", "Nacional", "SISMO", 36, "https://news.google.com/rss/search?q=(FUNVISIS+OR+%22sismo+en+Venezuela%22+OR+%22temblor+en+Venezuela%22+OR+terremoto+Venezuela)+when:1d&hl=es-419&gl=VE&ceid=VE:es-419"),
    ("INAMEH", "Nacional", "ONDAS / VAGUADAS", 36, "https://news.google.com/rss/search?q=(INAMEH+OR+%22onda+tropical%22+OR+vaguada+OR+aguacero+OR+lluvias+OR+%22riesgo+de+incendios%22)+Venezuela+when:1d&hl=es-419&gl=VE&ceid=VE:es-419"),
    ("GDACS ONU", "Internacional", "INUNDACIÓN", 36, "https://www.gdacs.org/xml/rss_7d.xml"),
    ("VolcanoDiscovery", "Internacional", "VOLCÁN", 36, "https://www.volcanodiscovery.com/news.rss"),
    ("VolcanoDiscovery", "Internacional", "VOLCÁN", 36, "https://news.google.com/rss/search?q=(%22erupcion+volcanica%22+OR+%22volcan%22+ceniza+OR+%22volcanic+eruption%22)+when:1d&hl=es-419&gl=VE&ceid=VE:es-419"),
    ("USGS", "Internacional", "TERREMOTO", 24, "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/4.5_day.atom"),
    ("GlobalQuake / EMSC", "Internacional", "SISMO", 24, "https://news.google.com/rss/search?q=(terremoto+OR+sismo+magnitud+OR+earthquake+EMSC+OR+USGS)+when:1d&hl=es-419&gl=VE&ceid=VE:es-419"),
    ("NOAA Tsunamis", "Internacional", "TSUNAMI", 36, "https://www.tsunami.gov/events/xml/PAAQAtom.xml"),
    ("NOAA Tsunamis", "Internacional", "TSUNAMI", 36, "https://news.google.com/rss/search?q=(%22alerta+de+tsunami%22+OR+%22tsunami+warning%22+OR+maremoto+NOAA)+when:1d&hl=es-419&gl=VE&ceid=VE:es-419"),
    ("NHC / NOAA", "Internacional", "ONDAS / VAGUADAS", 36, "https://www.nhc.noaa.gov/index-at.xml"),
    ("NHC / NOAA", "Internacional", "ONDAS / VAGUADAS", 36, "https://news.google.com/rss/search?q=(huracan+OR+%22tormenta+tropical%22+OR+ciclon+OR+%22National+Hurricane+Center%22)+when:1d&hl=es-419&gl=VE&ceid=VE:es-419"),
    ("OMS / OPS", "Internacional", "EPIDEMIOLOGÍA", 48, "https://www.paho.org/es/rss/alertas-actualizaciones-epidemiologicas"),
    ("OMS / OPS", "Internacional", "EPIDEMIOLOGÍA", 48, "https://www.who.int/feeds/entity/csr/don/en/rss.xml"),
    ("OMS / OPS", "Internacional", "EPIDEMIOLOGÍA", 36, "https://news.google.com/rss/search?q=(OMS+OR+OPS+OR+%22alerta+epidemiologica%22+OR+WHO+OR+PAHO)+when:1d&hl=es-419&gl=VE&ceid=VE:es-419"),
    ("NASA EONET", "Internacional", "INCENDIO", 36, "https://news.google.com/rss/search?q=(%22incendio+forestal%22+OR+wildfire+OR+%22deslizamiento+de+tierra%22+OR+NASA+EONET)+when:1d&hl=es-419&gl=VE&ceid=VE:es-419"),
    ("Open-Meteo", "Nacional", "CLIMA / EL NIÑO", 36, "https://news.google.com/rss/search?q=(%22El+Ni%C3%B1o%22+clima+OR+%22ola+de+calor%22+OR+%22anomalia+termica%22+OR+sequia+OR+temporal+lluvias)+when:1d&hl=es-419&gl=VE&ceid=VE:es-419"),
]

_CACHE_RSS_MULTICANAL = {"ts": 0.0, "items": []}


def _parsear_fecha_utc_rss(texto: str) -> datetime | None:
    s = (texto or "").strip()
    if not s:
        return None
    try:
        dt = parsedate_to_datetime(s)
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    except Exception:
        pass
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    except Exception:
        return None


def _clasificar_categoria_rss_utee(texto: str, cat_defecto: str) -> str:
    t = (texto or "").lower()
    if any(k in t for k in ("tsunami", "maremoto")):
        return "TSUNAMI"
    if any(k in t for k in ("volcán", "volcan", "volcano", "eruption", "erupción", "erupcion", "ceniza", "ash", "lahar")):
        return "VOLCÁN"
    if any(k in t for k in ("brote", "epidemia", "epidemiol", "oms", "ops", "who", "paho", "dengue", "mpox", "h5n1", "h1n1", "influenza", "cólera", "colera", "sarampión", "ebola", "virus")):
        return "EPIDEMIOLOGÍA"
    if any(k in t for k in ("incendio", "wildfire", "forest fire", "quema", "foco térmico")):
        return "INCENDIO"
    if any(k in t for k in ("deslizamiento", "derrumbe", "alud", "landslide", "mudslide", "deslave")):
        return "DESLIZAMIENTO"
    if any(k in t for k in ("inundac", "desborde", "flood", "crecida", "anegac")):
        return "INUNDACIÓN"
    if any(k in t for k in ("huracán", "huracan", "hurricane", "tormenta tropical", "tropical storm", "ciclón", "ciclon", "onda tropical", "vaguada", "aguacero", "lluvias")):
        return "ONDAS / VAGUADAS"
    if any(k in t for k in ("el niño", "la niña", "ola de calor", "sequía", "sequia", "anomalía térmica", "clima extremo")):
        return "CLIMA / EL NIÑO"
    m_mag = re.search(r"\b(?:m|mag|magnitud)\s*(\d+(?:[.,]\d+)?)", t)
    if m_mag and float(m_mag.group(1).replace(",", ".")) >= 5.0:
        return "TERREMOTO"
    if "terremoto" in t:
        return "TERREMOTO"
    if any(k in t for k in ("sismo", "temblor", "earthquake", "quake", "funvisis", "usgs", "emsc")):
        return "SISMO"
    return cat_defecto


def _es_venezuela_rss(texto: str) -> bool:
    t = (texto or "").lower()
    return any(p in t for p in (
        "venezuela", "caracas", "aragua", "maracay", "miranda", "carabobo", "valencia",
        "zulia", "maracaibo", "sucre", "cumaná", "cumana", "irapa", "güiria", "carúpano",
        "mérida", "merida", "táchira", "tachira", "trujillo", "bolívar", "guayana",
        "inameh", "funvisis", "la guaira", "anzoátegui", "monagas", "falcón", "lara",
        "portuguesa", "barinas", "apure", "guárico", "yaracuy", "nueva esparta", "delta amacuro",
    ))


async def _leer_un_canal_rss(client: httpx.AsyncClient, canal: str, ambito_base: str, cat_base: str, max_h: int, url: str) -> list:
    ahora_utc = datetime.now(timezone.utc)
    tz_ve = timezone(timedelta(hours=-4))
    max_edad = timedelta(hours=max_h)
    hallados = []
    try:
        r = await client.get(url, timeout=6.5)
        if r.status_code != 200 or not r.content:
            return hallados
        xml_txt = r.content.decode("utf-8", errors="ignore").lstrip("\ufeff \t\r\n")
        root = ET.fromstring(xml_txt)

        nodos = root.findall(".//item")
        es_atom = False
        if not nodos:
            nodos = root.findall(".//{http://www.w3.org/2005/Atom}entry") or root.findall(".//entry")
            es_atom = True

        for it in nodos[:16]:
            if es_atom:
                tit_el = it.find("{http://www.w3.org/2005/Atom}title") or it.find("title")
                pub_el = (
                    it.find("{http://www.w3.org/2005/Atom}updated")
                    or it.find("{http://www.w3.org/2005/Atom}published")
                    or it.find("updated")
                    or it.find("published")
                )
                link_el = it.find("{http://www.w3.org/2005/Atom}link") or it.find("link")
                titulo_raw = html_lib.unescape((tit_el.text or "").strip()) if tit_el is not None else ""
                pub_raw = (pub_el.text or "").strip() if pub_el is not None else ""
                link = (link_el.attrib.get("href") or (link_el.text or "")).strip() if link_el is not None else ""
            else:
                titulo_raw = html_lib.unescape((it.findtext("title") or "").strip())
                pub_raw = (it.findtext("pubDate") or it.findtext("{http://purl.org/dc/elements/1.1/}date") or "").strip()
                link = (it.findtext("link") or "").strip()

            titulo_raw = re.sub(r"<[^>]+>", "", titulo_raw).strip()
            if not titulo_raw:
                continue

            t_low = titulo_raw.lower()
            if any(ign in t_low for ign in (
                "no active tropical", "test message", "tsunami information statement",
                "volcano earthquake report", "volcanoes today",
            )):
                continue

            dt_utc = _parsear_fecha_utc_rss(pub_raw)
            if not dt_utc:
                continue
            edad = ahora_utc - dt_utc
            if edad > max_edad or edad < timedelta(minutes=-15):
                continue

            partes = titulo_raw.rsplit(" - ", 1)
            titulo = partes[0].strip()
            medio = partes[1].strip() if len(partes) > 1 and "news.google.com" in url else canal
            fuente_mostrar = f"{canal} • {medio}" if medio != canal else canal

            dt_hlv = dt_utc.astimezone(tz_ve)
            mins = max(1, int(edad.total_seconds() // 60))
            hace_txt = f"Hace {mins} min" if mins < 60 else f"Hace {mins // 60}h"

            hallados.append((
                dt_utc.timestamp(),
                {
                    "titulo": titulo[:155],
                    "canal": canal,
                    "fuente": fuente_mostrar,
                    "categoria": _clasificar_categoria_rss_utee(f"{titulo} {canal}", cat_base),
                    "link": link,
                    "fecha": f"{hace_txt} ({dt_hlv.strftime('%d/%m %H:%M')} HLV)",
                    "ambito": "Nacional" if _es_venezuela_rss(f"{titulo} {fuente_mostrar}") else ambito_base,
                },
            ))
    except Exception:
        pass
    return hallados


@app.get("/api/alertas-rss")
async def obtener_alertas_rss_multicanal_utee():
    ahora_m = time.time()
    if (ahora_m - _CACHE_RSS_MULTICANAL["ts"]) < 150 and _CACHE_RSS_MULTICANAL["items"]:
        return {"ok": True, "total": len(_CACHE_RSS_MULTICANAL["items"]), "items": _CACHE_RSS_MULTICANAL["items"]}

    recolectados = []
    ahora_utc = datetime.now(timezone.utc)
    tz_ve = timezone(timedelta(hours=-4))

    async with httpx.AsyncClient(timeout=7.0, follow_redirects=True, verify=False, headers=HEADERS_NAVEGADOR) as client:
        lotes = await asyncio.gather(
            *[_leer_un_canal_rss(client, canal, amb, cat, max_h, url) for canal, amb, cat, max_h, url in CANALES_RSS_MULTIAMENAZA_UTEE],
            return_exceptions=True,
        )
        for lote in lotes:
            if isinstance(lote, list):
                recolectados.extend(lote)

        try:
            r_eo = await client.get("https://eonet.gsfc.nasa.gov/api/v3/events?status=open&limit=14", timeout=6.0)
            if r_eo.status_code == 200:
                mapa_eo = {"severe storms": "ONDAS / VAGUADAS", "floods": "INUNDACIÓN", "landslides": "DESLIZAMIENTO", "wildfires": "INCENDIO", "volcanoes": "VOLCÁN"}
                for ev in (r_eo.json().get("events") or []):
                    tit = str(ev.get("title") or "").strip()
                    geoms = ev.get("geometry") or []
                    dt_u = _parsear_fecha_utc_rss(geoms[-1].get("date") if geoms else "")
                    if not tit or not dt_u or (ahora_utc - dt_u) > timedelta(hours=36) or re.search(r"\b(prescribed\s+fire|rx-)\b", tit, re.I):
                        continue
                    cat_t = str(((ev.get("categories") or [{}])[0]).get("title") or "").lower()
                    mins = max(1, int((ahora_utc - dt_u).total_seconds() // 60))
                    hace = f"Hace {mins} min" if mins < 60 else f"Hace {mins // 60}h"
                    src_url = ((ev.get("sources") or [{}])[0]).get("url") or "https://eonet.gsfc.nasa.gov/"
                    recolectados.append((
                        dt_u.timestamp(),
                        {
                            "titulo": tit[:150],
                            "canal": "NASA EONET",
                            "fuente": "NASA EONET Oficial",
                            "categoria": mapa_eo.get(cat_t, _clasificar_categoria_rss_utee(tit, "INCENDIO")),
                            "link": src_url,
                            "fecha": f"{hace} ({dt_u.astimezone(tz_ve).strftime('%d/%m %H:%M')} HLV)",
                            "ambito": "Nacional" if _es_venezuela_rss(tit) else "Internacional",
                        },
                    ))
        except Exception:
            pass

    recolectados.sort(key=lambda x: x[0], reverse=True)
    vistos = set()
    unicos = []
    for _, item in recolectados:
        clave = re.sub(r"\W+", "", item["titulo"].lower())[:62]
        if not clave or clave in vistos:
            continue
        vistos.add(clave)
        unicos.append(item)
        if len(unicos) >= 75:
            break

    _CACHE_RSS_MULTICANAL["ts"] = ahora_m
    _CACHE_RSS_MULTICANAL["items"] = unicos
    return {"ok": True, "total": len(unicos), "items": unicos}


# 6. SINCRONIZACIÓN GLOBAL MULTI-EQUIPO EN GIST PRIVADO + BITÁCORA HISTÓRICA DE SESIONES (.XLSX)
def _leer_estado_gist_global_sync() -> dict:
    try:
        from modulo_repliegue import GIST_TOKEN_NOMINA, _buscar_o_crear_gist_nomina_sync
        import urllib.request
        if not GIST_TOKEN_NOMINA:
            return {}
        gid = _buscar_o_crear_gist_nomina_sync(None)
        if not gid:
            return {}
        hdrs = {
            "Authorization": f"Bearer {GIST_TOKEN_NOMINA}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "UTEE-SalaSituacional/1.0",
        }
        req = urllib.request.Request(f"https://api.github.com/gists/{gid}", headers=hdrs, method="GET")
        with urllib.request.urlopen(req, timeout=12) as resp:
            info = json.loads(resp.read().decode("utf-8"))
            raw = ((info.get("files") or {}).get(GIST_FILE_ESTADO_GLOBAL) or {}).get("content")
            return json.loads(raw) if raw else {}
    except Exception as e:
        print(f"[Gist Sync Global Leer] {e}")
        return {}


import threading
_LOCK_GIST_PATCH_SYNC = threading.Lock()


def _guardar_estado_gist_global_sync(payload_dict: dict) -> None:
    with _LOCK_GIST_PATCH_SYNC:
        for intento in range(2):
            try:
                from modulo_repliegue import GIST_DESC_NOMINA, GIST_TOKEN_NOMINA, _buscar_o_crear_gist_nomina_sync
                import urllib.request
                if not GIST_TOKEN_NOMINA:
                    return
                gid = _buscar_o_crear_gist_nomina_sync("{}")
                if not gid:
                    return
                hdrs = {
                    "Authorization": f"Bearer {GIST_TOKEN_NOMINA}",
                    "Accept": "application/vnd.github+json",
                    "User-Agent": "UTEE-SalaSituacional/1.0",
                    "Content-Type": "application/json",
                }
                cuerpo = json.dumps(
                    {
                        "description": GIST_DESC_NOMINA,
                        "files": {GIST_FILE_ESTADO_GLOBAL: {"content": json.dumps(payload_dict, ensure_ascii=False, indent=2)}},
                    }
                ).encode("utf-8")
                req = urllib.request.Request(f"https://api.github.com/gists/{gid}", data=cuerpo, headers=hdrs, method="PATCH")
                with urllib.request.urlopen(req, timeout=12) as resp:
                    resp.read()
                return
            except Exception as e:
                if "409" in str(e) and intento == 0:
                    time.sleep(1.2)
                    continue
                print(f"[Gist Sync Global Guardar] {e}")


def _id_unico_sesion_global(reg: dict) -> str:
    if reg.get("id_registro"):
        return str(reg["id_registro"])
    sem = f"{reg.get('sid','')}|{reg.get('usuario','')}|{reg.get('cedula','')}|{reg.get('fechaHora') or reg.get('hora_inicio') or ''}"
    return "REG-" + hashlib.sha256(sem.encode("utf-8")).hexdigest()[:16].upper()


def _normalizar_sesion_global(reg: dict) -> dict:
    fh = str(reg.get("fechaHora") or reg.get("hora_inicio") or "").strip()
    norm = {
        **reg,
        "sid": str(reg.get("sid") or "").strip(),
        "nombres": str(reg.get("nombres") or reg.get("nombre") or "").strip(),
        "apellidos": str(reg.get("apellidos") or "").strip(),
        "jerarquia": str(reg.get("jerarquia") or reg.get("grado") or "").strip(),
        "cedula": str(reg.get("cedula") or "N/D").strip(),
        "usuario": str(reg.get("usuario") or reg.get("rol") or "").strip(),
        "rol": str(reg.get("rol") or "").strip(),
        "rol_etiqueta": str(reg.get("rol_etiqueta") or reg.get("etiqueta") or reg.get("rol") or "Operador").strip(),
        "redi": str(reg.get("redi") or "NIVEL CENTRAL").strip(),
        "fechaHora": fh,
        "hora_inicio": fh,
        "dispositivo": str(reg.get("dispositivo") or "Navegador").strip(),
        "ip": str(reg.get("ip") or "").strip(),
        "revocada": bool(reg.get("revocada", False)),
        "bloqueo": bool(reg.get("bloqueo", False)),
        "es_apertura": bool(reg.get("es_apertura") or reg.get("apertura")),
    }
    norm["id_registro"] = _id_unico_sesion_global(norm)
    return norm


def _parse_fecha_orden_hlv(reg: dict) -> float:
    fh = str(reg.get("fechaHora") or reg.get("hora_inicio") or "").strip()
    for fmt in ("%d/%m/%Y %H:%M:%S", "%d/%m/%Y, %H:%M:%S", "%d/%m/%Y %H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(fh, fmt).timestamp()
        except Exception:
            continue
    return float(reg.get("ultimo_pulso_ts") or 0)


async def _hidratar_y_consolidar_sesiones_multi_equipo(entrantes: list | None = None, persistir: bool = False) -> list[dict]:
    global _CACHE_SESIONES_GLOBAL
    from modulo_repliegue import cargar_bitacora_sesiones as _cargar_ses_mod, guardar_bitacora_sesiones as _guardar_ses_mod

    async with _LOCK_SYNC_GLOBAL_UTEE:
        remoto_gist = {}
        if not _CACHE_SESIONES_GLOBAL:
            remoto_gist = await asyncio.to_thread(_leer_estado_gist_global_sync)
            for k_s in remoto_gist.get("sesiones_eliminadas", []):
                _SET_SESIONES_ELIMINADAS_GLOBAL.add(str(k_s))
            for k_e in remoto_gist.get("eventos_eliminados", []):
                _SET_EVENTOS_ELIMINADOS_GLOBAL.add(str(k_e))

        ses_gist_global = remoto_gist.get("sesiones", []) if isinstance(remoto_gist, dict) else []
        ses_modulo = await asyncio.to_thread(_cargar_ses_mod)
        ses_disco = _cargar_json_seguro(ARCHIVO_SESIONES, [])
        if isinstance(ses_disco, dict):
            ses_disco = ses_disco.get("registros", [])

        mapa: dict[str, dict] = {}
        for lote in (ses_modulo, entrantes or [], _CACHE_SESIONES_GLOBAL, ses_gist_global, ses_disco if isinstance(ses_disco, list) else []):
            for it in lote:
                if not isinstance(it, dict):
                    continue
                n = _normalizar_sesion_global(it)
                rid = n["id_registro"]
                if rid in _SET_SESIONES_ELIMINADAS_GLOBAL:
                    continue
                if not n["fechaHora"] and not n["sid"]:
                    continue
                if rid not in mapa:
                    mapa[rid] = n
                else:
                    if n.get("revocada"):
                        mapa[rid]["revocada"] = True
                    if n.get("es_apertura"):
                        mapa[rid]["es_apertura"] = True

        consolidada = sorted(mapa.values(), key=_parse_fecha_orden_hlv, reverse=True)
        for x in consolidada:
            x["es_apertura"] = False
        if consolidada:
            consolidada[-1]["es_apertura"] = True

        cambio = len(consolidada) != len(_CACHE_SESIONES_GLOBAL) or persistir
        _CACHE_SESIONES_GLOBAL = consolidada

        if cambio:
            await asyncio.to_thread(_guardar_ses_mod, consolidada)
            ARCHIVO_SESIONES.write_text(json.dumps(consolidada, ensure_ascii=False, indent=2), encoding="utf-8")
            estado_nube = {
                "sesiones": consolidada,
                "sesiones_eliminadas": sorted(_SET_SESIONES_ELIMINADAS_GLOBAL),
                "eventos_eliminados": sorted(_SET_EVENTOS_ELIMINADOS_GLOBAL)[-2000:],
            }
            asyncio.create_task(asyncio.to_thread(_guardar_estado_gist_global_sync, estado_nube))

        return consolidada


@app.get("/api/estado-sincronizado-utee")
async def api_obtener_estado_sincronizado_multi_equipo():
    if not _CACHE_SESIONES_GLOBAL and not _SET_EVENTOS_ELIMINADOS_GLOBAL:
        await _hidratar_y_consolidar_sesiones_multi_equipo([], persistir=False)
    base = _cargar_json_seguro(ARCHIVO_COMPENDIO, {"eventos": []})
    eventos_srv = base.get("eventos", []) if isinstance(base, dict) else base
    return {
        "ok": True,
        "eventos_eliminados": sorted(_SET_EVENTOS_ELIMINADOS_GLOBAL),
        "eventos_compendio": eventos_srv[:600],
    }


@app.post("/api/compendio-eliminar-evento")
async def eliminar_evento_compendio_sincronizado_creadora(request: Request):
    if not _verificar_solo_creadora_utee(request):
        return JSONResponse({"ok": False, "error": "⛔ Solo la Creadora puede eliminar registros."}, status_code=403)
    body = await request.json()
    ev_id = str(body.get("id") or body.get("idUnico") or "").strip()
    titulo_b = str(body.get("titulo") or "").strip().lower()
    ubic_b = str(body.get("ubicacion") or "").strip().lower()
    huella_par = str(body.get("huella_par") or f"{titulo_b}|{ubic_b}").strip().lower()

    if ev_id:
        _SET_EVENTOS_ELIMINADOS_GLOBAL.add(f"id:{ev_id.lower()}")
    if titulo_b:
        _SET_EVENTOS_ELIMINADOS_GLOBAL.add(f"par:{huella_par}")

    base = _cargar_json_seguro(ARCHIVO_COMPENDIO, {"eventos": [], "meses_cerrados": []})
    es_dict = isinstance(base, dict)
    lista = list(base.get("eventos", []) if es_dict else base)
    filtrada = [
        e for e in lista
        if not (
            (ev_id and str(e.get("id") or "") == ev_id)
            or (
                titulo_b
                and str(e.get("titulo") or "").strip().lower() == titulo_b
                and (not ubic_b or str(e.get("ubicacion") or "").strip().lower() == ubic_b)
            )
        )
    ]
    if es_dict:
        base["eventos"] = filtrada
        _guardar_json_persistente(ARCHIVO_COMPENDIO, base, sync_gh=False)
    else:
        _guardar_json_persistente(ARCHIVO_COMPENDIO, filtrada, sync_gh=False)

    await _hidratar_y_consolidar_sesiones_multi_equipo([], persistir=True)
    return {"ok": True, "eliminados": len(lista) - len(filtrada)}


@app.post("/api/sesiones-bitacora-permanente")
async def api_sesiones_bitacora_permanente_unica(request: Request):
    user = _verificar_sesion_unificada_utee(request)
    if not user or user.get("rol") not in ROLES_ADMIN_SEGURIDAD:
        return JSONResponse({"ok": False, "error": "Reservado a Creadora y Comandante."}, status_code=403)
    try:
        body = await request.json()
    except Exception:
        body = {}
    locales = body.get("registros_locales") if isinstance(body.get("registros_locales"), list) else []
    registros = await _hidratar_y_consolidar_sesiones_multi_equipo(locales, persistir=False)
    return {
        "ok": True,
        "es_creadora": str(user.get("rol") or "").lower() in ROLES_SOLO_CREADORA,
        "total_historico": len(registros),
        "sesiones_eliminadas": sorted(_SET_SESIONES_ELIMINADAS_GLOBAL),
        "registros": registros,
    }


@app.post("/api/sesiones-eliminar-registro")
async def api_eliminar_registro_sesion_unica(request: Request):
    if not _verificar_solo_creadora_utee(request):
        return JSONResponse({"ok": False, "error": "⛔ Solo la Creadora puede eliminar registros."}, status_code=403)
    from modulo_repliegue import _CACHE_BORRADOS_SESIONES

    body = await request.json()
    id_reg = str(body.get("id_registro") or "").strip()
    fh = str(body.get("fechaHora") or "").strip()
    sid = str(body.get("sid") or "").strip()

    actuales = await _hidratar_y_consolidar_sesiones_multi_equipo([], persistir=False)
    restantes = []
    borrados = 0
    for r in actuales:
        rid = _id_unico_sesion_global(r)
        coincide = (id_reg and rid == id_reg) or (not id_reg and fh and r.get("fechaHora") == fh and (not sid or r.get("sid") == sid))
        if coincide:
            _SET_SESIONES_ELIMINADAS_GLOBAL.add(rid)
            _CACHE_BORRADOS_SESIONES.add(rid)
            borrados += 1
        else:
            restantes.append(r)

    _CACHE_SESIONES_GLOBAL.clear()
    _CACHE_SESIONES_GLOBAL.extend(restantes)
    await _hidratar_y_consolidar_sesiones_multi_equipo([], persistir=True)
    return {"ok": True, "eliminados": borrados, "total": len(restantes)}


def _construir_xlsx_bitacora_sesiones_utee(registros: list[dict], sids_activos: set[str]) -> bytes:
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = "Bitácora de Sesiones UTEE"

    fill_azul = PatternFill("solid", fgColor="0F294A")
    fill_sub = PatternFill("solid", fgColor="1E3A5F")
    fill_meta = PatternFill("solid", fgColor="E2E8F0")
    fill_zebra = PatternFill("solid", fgColor="F8FAFC")
    fill_activa = PatternFill("solid", fgColor="DCFCE7")
    fill_roja = PatternFill("solid", fgColor="FEE2E2")
    fill_apertura = PatternFill("solid", fgColor="DBEAFE")
    fill_hist = PatternFill("solid", fgColor="F1F5F9")

    borde = Border(
        left=Side(style="thin", color="94A3B8"),
        right=Side(style="thin", color="94A3B8"),
        top=Side(style="thin", color="94A3B8"),
        bottom=Side(style="thin", color="94A3B8"),
    )

    tz_ve = timezone(timedelta(hours=-4))
    ahora_hlv = datetime.now(tz_ve).strftime("%d/%m/%Y %H:%M:%S HLV")
    ahora_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

    ws.merge_cells("A1:K1")
    ws["A1"] = "UNIDAD DE TAREA ESPECIAL DE EMERGENCIAS (UTEE SUCRE) • BITÁCORA HISTÓRICA DE INICIOS DE SESIÓN"
    ws["A1"].fill = fill_azul
    ws["A1"].font = Font(name="Calibri", color="FFFFFF", bold=True, size=12)
    ws["A1"].alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    ws.row_dimensions[1].height = 32

    ws.merge_cells("A2:D2")
    ws["A2"] = f"Emitido (HLV): {ahora_hlv}"
    ws.merge_cells("E2:H2")
    ws["E2"] = f"Hora Universal (UTC): {ahora_utc}"
    ws.merge_cells("I2:K2")
    ws["I2"] = f"Total Histórico Sincronizado: {len(registros)} sesión(es)"
    ws.row_dimensions[2].height = 24
    for c_i in range(1, 12):
        cel = ws.cell(row=2, column=c_i)
        cel.fill = fill_meta
        cel.font = Font(name="Calibri", color="0F172A", bold=True, size=10)
        cel.border = borde
        cel.alignment = Alignment(horizontal="center", vertical="center")

    columnas = [
        "N°", "Grado / Jerarquía", "Efectivo Responsable", "Cédula de Identidad",
        "Perfil / Rol Operativo", "Jurisdicción / REDI", "Fecha y Hora Inicio (HLV)",
        "Dispositivo / Navegador", "Dirección IP", "Hito Apertura", "Estado",
    ]
    ws.append([])
    ws.append(columnas)
    ws.row_dimensions[4].height = 28
    for idx_c in range(1, len(columnas) + 1):
        cel = ws.cell(row=4, column=idx_c)
        cel.fill = fill_sub
        cel.font = Font(name="Calibri", color="FFFFFF", bold=True, size=10)
        cel.border = borde
        cel.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    idx_ap = next((i for i, r in enumerate(registros) if r.get("es_apertura")), len(registros) - 1 if registros else -1)

    for idx_r, s in enumerate(registros, start=1):
        fila_n = idx_r + 4
        grado = str(s.get("jerarquia") or "N/D").strip().upper()
        efectivo = f"{s.get('nombres', '')} {s.get('apellidos', '')}".strip().upper() or "OPERADOR UTEE"
        rol_txt = str(s.get("rol_etiqueta") or s.get("rol") or "OPERADOR").strip().upper()
        redi_txt = str(s.get("redi") or "NIVEL CENTRAL").strip().upper()
        es_bloq = bool(s.get("bloqueo")) or bool(re.search(r"⛔|bloquead|fallida", f"{rol_txt} {redi_txt}", re.I))
        es_act = bool(s.get("sid") and s.get("sid") in sids_activos and not s.get("revocada"))
        es_ap = (idx_r - 1) == idx_ap

        if es_bloq:
            est_txt, f_est, col_est = "BLOQUEADO", fill_roja, "991B1B"
        elif s.get("revocada"):
            est_txt, f_est, col_est = "REVOCADA", fill_roja, "991B1B"
        elif es_act:
            est_txt, f_est, col_est = "ACTIVA", fill_activa, "166534"
        else:
            est_txt, f_est, col_est = "HISTÓRICA", fill_hist, "334155"

        ws.append([
            idx_r, grado, efectivo, str(s.get("cedula") or "N/D"), rol_txt, redi_txt,
            str(s.get("fechaHora") or "N/D"), str(s.get("dispositivo") or "Equipo"),
            str(s.get("ip") or "N/D"), "APERTURA INICIAL" if es_ap else "—", est_txt,
        ])
        ws.row_dimensions[fila_n].height = 23
        for c_i in range(1, 12):
            cel = ws.cell(row=fila_n, column=c_i)
            cel.border = borde
            cel.font = Font(name="Calibri", color="0F172A", bold=c_i in (1, 3, 10, 11), size=10)
            if idx_r % 2 == 0:
                cel.fill = fill_zebra
            if c_i == 10 and es_ap:
                cel.fill = fill_apertura
                cel.font = Font(name="Calibri", color="1D4ED8", bold=True, size=10)
            elif c_i == 11:
                cel.fill = f_est
                cel.font = Font(name="Calibri", color=col_est, bold=True, size=10)
            cel.alignment = Alignment(horizontal="left" if c_i in (3, 5, 6, 8) else "center", vertical="center", wrap_text=True)

    ws.freeze_panes = "A5"
    ws.auto_filter.ref = f"A4:K{max(5, len(registros) + 4)}"
    for i, w in enumerate([8, 18, 30, 17, 26, 23, 22, 34, 17, 19, 16], start=1):
        ws.column_dimensions[get_column_letter(i)].width = w

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@app.post("/api/sesiones-exportar-xlsx")
async def api_exportar_bitacora_sesiones_xlsx_unica(request: Request):
    user = _verificar_sesion_unificada_utee(request)
    if not user or user.get("rol") not in ROLES_ADMIN_SEGURIDAD:
        return JSONResponse({"ok": False, "error": "No autorizado."}, status_code=403)
    try:
        body = await request.json()
    except Exception:
        body = {}
    locales = body.get("registros_locales") if isinstance(body.get("registros_locales"), list) else []
    sids_cli = set(body.get("sids_activos") or [])
    registros = await _hidratar_y_consolidar_sesiones_multi_equipo(locales, persistir=False)
    xlsx_bytes = await asyncio.to_thread(_construir_xlsx_bitacora_sesiones_utee, registros, sids_cli)
    fecha_hoy = datetime.now(timezone(timedelta(hours=-4))).strftime("%Y-%m-%d_%H%M")
    return Response(
        content=xlsx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="Bitacora_Historica_Sesiones_UTEE_{fecha_hoy}.xlsx"'},
    )


@app.on_event("startup")
async def _arrancar_servicios_unificados_finales_utee():
    asyncio.create_task(_bucle_cierres_excel_telegram_utee())
    await _hidratar_y_consolidar_sesiones_multi_equipo([], persistir=False)

# ================= CIERRE FORZOSO DE SALA A LAS 09:00 HLV EN SERVIDOR + FIRMA DE GUARDIA EN TELEGRAM =================
_GUARDIA_SALA_OFICIAL_MEM: dict = {"texto": "Pendiente de recepción de guardia (Relevo 09:00 HLV)", "desde_ts": 0.0}


def _obtener_guardia_sala_vigente_servidor() -> str:
    from modulo_repliegue import cargar_bitacora_sesiones as _leer_ses_rep
    tz_ve = timezone(timedelta(hours=-4))
    ahora_ve = datetime.now(tz_ve)
    corte_0900_hoy = ahora_ve.replace(hour=9, minute=0, second=0, microsecond=0)
    # Si ya pasaron las 09:00 HLV de hoy, el turno válido es el que inició desde las 09:00 HLV de hoy; si es antes de las 09:00, desde las 09:00 de ayer
    inicio_turno_actual = corte_0900_hoy if ahora_ve >= corte_0900_hoy else (corte_0900_hoy - timedelta(days=1))
    ts_inicio_turno = inicio_turno_actual.timestamp()

    try:
        for s in _leer_ses_rep():
            if not isinstance(s, dict) or s.get("revocada") or s.get("bloqueo"):
                continue
            rol_s = f"{s.get('usuario','')} {s.get('rol','')} {s.get('rol_etiqueta','')}".lower()
            if "sala" not in rol_s:
                continue
            fh = str(s.get("fechaHora") or s.get("hora_inicio") or "").strip()
            ts_s = 0.0
            for fmt in ("%d/%m/%Y %H:%M:%S", "%d/%m/%Y, %H:%M:%S", "%d/%m/%Y %H:%M"):
                try:
                    ts_s = datetime.strptime(fh, fmt).replace(tzinfo=tz_ve).timestamp()
                    break
                except Exception:
                    continue
            if ts_s >= ts_inicio_turno and (s.get("nombres") or s.get("apellidos")):
                grado = str(s.get("jerarquia") or "Guardia").strip()
                nom = f"{s.get('nombres','')} {s.get('apellidos','')}".strip()
                ci = f" (C.I. {s.get('cedula')})" if s.get("cedula") else ""
                return f"{grado} • {nom}{ci}"
    except Exception:
        pass
    return _GUARDIA_SALA_OFICIAL_MEM.get("texto") or "Sala Situacional UTEE (En espera de registro de guardia entrante)"


@app.post("/api/guardia-sala-registrar")
async def api_registrar_guardia_sala_entrante(request: Request):
    try:
        body = await request.json()
    except Exception:
        body = {}
    grado = str(body.get("jerarquia") or "Guardia").strip()
    nombres = str(body.get("nombres") or "").strip()
    apellidos = str(body.get("apellidos") or "").strip()
    cedula = str(body.get("cedula") or "").strip()
    if nombres:
        ci_txt = f" (C.I. {cedula})" if cedula else ""
        _GUARDIA_SALA_OFICIAL_MEM["texto"] = f"{grado} • {nombres} {apellidos}".strip() + ci_txt
        _GUARDIA_SALA_OFICIAL_MEM["desde_ts"] = datetime.now(timezone.utc).timestamp()
    return {"ok": True, "guardia": _GUARDIA_SALA_OFICIAL_MEM["texto"]}


@app.get("/api/guardia-sala-actual")
async def api_obtener_guardia_sala_actual():
    return {"ok": True, "guardia": _obtener_guardia_sala_vigente_servidor()}


# Inyectar automáticamente el nombre del efectivo de guardia entrante en los reportes diarios del servidor a Telegram
_despachar_tg_original_guardia = despachar_mensaje_telegram


async def _despachar_telegram_con_firma_guardia(texto: str) -> dict:
    txt_final = str(texto or "")
    if "REPORTE DIARIO" in txt_final and "Guardia:" not in txt_final:
        guardia_viva = _obtener_guardia_sala_vigente_servidor()
        txt_final = txt_final.replace(
            "\nEventos últimas 24h:",
            f"\n👮 Guardia en Sala: {guardia_viva}\nEventos últimas 24h:",
        )
    elif "Sin guardia registrada en turno" in txt_final or "Pendiente de recepción" in txt_final:
        guardia_viva = _obtener_guardia_sala_vigente_servidor()
        txt_final = re.sub(r"Guardia:\s*[^\n]+", f"Guardia: {guardia_viva}", txt_final)
    return await _despachar_tg_original_guardia(txt_final)


despachar_mensaje_telegram = _despachar_telegram_con_firma_guardia


async def _bucle_cierre_forzoso_0900_sala_servidor():
    from modulo_repliegue import SESIONES_VIVAS_MEM, cargar_bitacora_sesiones as _cargar_b, guardar_bitacora_sesiones as _guardar_b
    tz_ve = timezone(timedelta(hours=-4))
    cortes_aplicados = set()
    await asyncio.sleep(10)
    while True:
        try:
            ahora = datetime.now(tz_ve)
            fecha_clave = ahora.strftime("%Y-%m-%d")
            corte_hoy = ahora.replace(hour=9, minute=0, second=0, microsecond=0)

            # A partir de las 09:00:00 HLV se revoca en el servidor toda sesión activa de Sala Situacional iniciada antes de las 09:00 HLV
            if ahora >= corte_hoy and fecha_clave not in cortes_aplicados:
                bitacora = await asyncio.to_thread(_cargar_b)
                modificado = False
                for r in bitacora:
                    if not isinstance(r, dict) or r.get("revocada"):
                        continue
                    es_sala = "sala_situacional" in f"{r.get('usuario','')} {r.get('rol','')}".lower()
                    if not es_sala:
                        continue
                    fh = str(r.get("fechaHora") or "").strip()
                    ts_r = None
                    for fmt in ("%d/%m/%Y %H:%M:%S", "%d/%m/%Y, %H:%M:%S", "%d/%m/%Y %H:%M"):
                        try:
                            ts_r = datetime.strptime(fh, fmt).replace(tzinfo=tz_ve)
                            break
                        except Exception:
                            continue
                    if ts_r and ts_r < corte_hoy:
                        r["revocada"] = True
                        sid_r = str(r.get("sid") or "")
                        if sid_r and sid_r in SESIONES_VIVAS_MEM:
                            SESIONES_VIVAS_MEM[sid_r]["revocada"] = True
                        modificado = True

                if modificado:
                    _GUARDIA_SALA_OFICIAL_MEM["texto"] = "En relevo 09:00 HLV (Pendiente ingreso de guardia entrante)"
                    await asyncio.to_thread(_guardar_b, bitacora)

                if ahora.hour == 9 and ahora.minute >= 1 or ahora.hour > 9:
                    cortes_aplicados.add(fecha_clave)
        except Exception as e:
            print(f"[Relevo 09:00 Servidor] {e}")
        await asyncio.sleep(15)


@app.on_event("startup")
async def _iniciar_vigilancia_cierre_0900_servidor():
    asyncio.create_task(_bucle_cierre_forzoso_0900_sala_servidor())

# ================= PERSISTENCIA EN NUBE DEL ESTADO DE VINCULACIÓN DEL BOT (SIN DEPENDER DE PC) =================
_ESTADO_VINCULACION_BOT_CACHE = {"abierta": False, "hidratado": False}


def _set_flag_vinculacion_en_modulo(abierta: bool) -> None:
    import modulo_repliegue as mr
    # Sincronizar cualquier variable interna que use modulo_repliegue para permitir vinculación en el bot
    for attr in ("VINCULACION_NOMINA_ABIERTA", "VINCULACION_ABIERTA", "_VINCULACION_ABIERTA", "MODO_VINCULACION_ABIERTO"):
        if hasattr(mr, attr):
            setattr(mr, attr, bool(abierta))
    for dict_attr in ("ESTADO_REPLIEGUE", "CONFIG_REPLIEGUE", "_ESTADO_NOMINA"):
        obj = getattr(mr, dict_attr, None)
        if isinstance(obj, dict):
            for k in ("vinculacion_abierta", "vinculacion_nomina_abierta", "permitir_vinculacion"):
                if k in obj:
                    obj[k] = bool(abierta)


async def _sincronizar_vinculacion_bot_gist(abierta: bool | None = None) -> bool:
    remoto = await asyncio.to_thread(_leer_estado_gist_global_sync)
    if not isinstance(remoto, dict):
        remoto = {}

    if abierta is None:
        valor = bool(remoto.get("vinculacion_bot_abierta", False))
        _ESTADO_VINCULACION_BOT_CACHE["abierta"] = valor
        _ESTADO_VINCULACION_BOT_CACHE["hidratado"] = True
        _set_flag_vinculacion_en_modulo(valor)
        return valor

    valor = bool(abierta)
    _ESTADO_VINCULACION_BOT_CACHE["abierta"] = valor
    _ESTADO_VINCULACION_BOT_CACHE["hidratado"] = True
    _set_flag_vinculacion_en_modulo(valor)
    remoto["vinculacion_bot_abierta"] = valor
    asyncio.create_task(asyncio.to_thread(_guardar_estado_gist_global_sync, remoto))
    return valor


@app.get("/api/repliegue/nomina/vinculacion-estado")
async def api_obtener_estado_vinculacion_bot():
    if not _ESTADO_VINCULACION_BOT_CACHE["hidratado"]:
        await _sincronizar_vinculacion_bot_gist(None)
    return {"ok": True, "abierta": _ESTADO_VINCULACION_BOT_CACHE["abierta"]}


@app.middleware("http")
async def _middleware_persistir_cambio_vinculacion_bot(request: Request, call_next):
    ruta = request.url.path.lower()
    resp = await call_next(request)
    if request.method.upper() == "POST" and ruta.startswith("/api/repliegue/nomina/vinculacion/") and resp.status_code == 200:
        nuevo_val = ruta.rstrip("/").endswith("/1")
        await _sincronizar_vinculacion_bot_gist(nuevo_val)
    return resp


async def _bucle_mantener_bot_activo_en_nube():
    await asyncio.sleep(12)
    await _sincronizar_vinculacion_bot_gist(None)
    url_propia = (os.getenv("RENDER_EXTERNAL_URL") or "https://sala-situacional-utee.onrender.com").rstrip("/") + "/favicon.ico"
    while True:
        try:
            # Mantiene vivo el contenedor en la nube sin depender de ninguna PC abierta
            async with httpx.AsyncClient(timeout=10.0) as client:
                await client.get(url_propia)
        except Exception:
            pass
        await asyncio.sleep(600)  # Cada 10 min (antes del umbral de 15 min de Render Free)


@app.on_event("startup")
async def _iniciar_persistencia_vinculacion_nube():
    asyncio.create_task(_bucle_mantener_bot_activo_en_nube())
    
    # ================= SINCRONIZACIÓN MULTI-EQUIPO DE MODELO CENTRAL (INVENTARIO, REDSALUD, SEN, FAMILIA Y KPIs) =================
_CACHE_MODELO_CENTRAL_GLOBAL: dict = {"version_ts": 0.0, "modelo": None, "hidratado": False}


async def _cargar_modelo_central_desde_nube() -> dict:
    if not _CACHE_MODELO_CENTRAL_GLOBAL["hidratado"]:
        remoto = await asyncio.to_thread(_leer_estado_gist_global_sync)
        if isinstance(remoto, dict) and isinstance(remoto.get("modelo_central"), dict):
            _CACHE_MODELO_CENTRAL_GLOBAL["modelo"] = remoto["modelo_central"]
            _CACHE_MODELO_CENTRAL_GLOBAL["version_ts"] = float(remoto.get("modelo_central_ts") or time.time())
        _CACHE_MODELO_CENTRAL_GLOBAL["hidratado"] = True
    return _CACHE_MODELO_CENTRAL_GLOBAL


@app.get("/api/modelo-central-utee")
async def api_obtener_modelo_central_utee():
    estado = await _cargar_modelo_central_desde_nube()
    return {
        "ok": True,
        "version_ts": estado["version_ts"],
        "modelo": estado["modelo"],
    }


@app.post("/api/modelo-central-utee")
async def api_guardar_modelo_central_utee(request: Request):
    user = _verificar_sesion_unificada_utee(request)
    if not user:
        return JSONResponse({"ok": False, "error": "Sesión requerida para sincronizar cambios."}, status_code=401)

    rol_u = str(user.get("rol") or "").lower().strip()
    if rol_u in ("segundo_comandante", "segundo_cmdte", "invitado"):
        return JSONResponse({"ok": False, "error": "Perfil en modo solo lectura."}, status_code=403)

    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "JSON inválido."}, status_code=400)

    nuevo_modelo = body.get("modelo")
    accion = str(body.get("accion") or "actualizar").lower()
    if not isinstance(nuevo_modelo, dict):
        return JSONResponse({"ok": False, "error": "Modelo inválido."}, status_code=400)

    # Borrados, ediciones maestras o reinicio de contadores a 0: exclusivo de la Creadora
    if accion in ("eliminar", "editar_maestro", "reiniciar_kpis") and rol_u not in ROLES_SOLO_CREADORA:
        return JSONResponse({"ok": False, "error": "⛔ Solo la Creadora puede eliminar, editar o reiniciar registros."}, status_code=403)

    ahora_ts = time.time()
    _CACHE_MODELO_CENTRAL_GLOBAL["modelo"] = nuevo_modelo
    _CACHE_MODELO_CENTRAL_GLOBAL["version_ts"] = ahora_ts
    _CACHE_MODELO_CENTRAL_GLOBAL["hidratado"] = True

    async def _persistir_en_gist():
        remoto = await asyncio.to_thread(_leer_estado_gist_global_sync)
        if not isinstance(remoto, dict):
            remoto = {}
        remoto["modelo_central"] = nuevo_modelo
        remoto["modelo_central_ts"] = ahora_ts
        await asyncio.to_thread(_guardar_estado_gist_global_sync, remoto)

    asyncio.create_task(_persistir_en_gist())

    # Si se emitió un reporte manual nuevo con ubicación, sumarlo también al compendio central
    inc_lista = nuevo_modelo.get("incidentes")
    if isinstance(inc_lista, list) and inc_lista:
        ult = inc_lista[0]
        if isinstance(ult, dict) and ult.get("id"):
            coords_txt = str(ult.get("coordenadas") or "")
            lat_i, lon_i = None, None
            if "," in coords_txt:
                partes = coords_txt.split(",")
                lat_i = _a_float_seguro(partes[0])
                lon_i = _a_float_seguro(partes[1])
            _registrar_eventos_compendio_insarag([{
                "id": str(ult.get("id")),
                "categoria": str(ult.get("tipo") or "REPORTE").upper(),
                "nivel": "NARANJA",
                "titulo": str(ult.get("tipo") or "Reporte en Sala"),
                "ubicacion": str(ult.get("ubicacion") or "Venezuela"),
                "ambito": "nacional",
                "lat": lat_i,
                "lon": lon_i,
                "lesionados": int(ult.get("lesionados") or 0),
                "fallecidos_id": int(ult.get("fallecidos") or 0),
                "damnificados": int(ult.get("damnificados") or 0),
                "infraestructura_afectada": int(ult.get("infraestructuras") or 0),
                "fuente": "Sala Situacional UTEE",
            }], operador_firma=f"{user.get('grado','')} {user.get('nombre','')}".strip())

    return {"ok": True, "version_ts": ahora_ts}

# ================= PUENTE ADITIVO FINAL MÓVIL <-> PC (TOKEN UNIFICADO, MANIFEST MÓVIL Y ANTI-DUP SEMÁNTICO TG) =================

# 1. Permitir alias 'operador_usar' en verificación de cabeceras y lectura operativa
ROLES_OPERACION_CAMPO.add("operador_usar")
ROLES_LECTURA_COMPENDIO.add("usar_terreno")
ROLES_LECTURA_COMPENDIO.add("operador_usar")

_verificar_sesion_unificada_prev = _verificar_sesion_unificada_utee


def _verificar_sesion_unificada_con_usar(request: Request) -> dict | None:
    u = _verificar_sesion_unificada_prev(request)
    if u:
        return u
    usu_h = (request.headers.get("X-Usuario-Utee") or "").strip().lower()
    clv_h = (request.headers.get("X-Clave-Utee") or "").strip()
    if usu_h in ("operador_usar", "usar_terreno") and clv_h in (
        os.getenv("UTEE_CLAVE_USAR", "UTEE-USAR-2026"),
        "UTEE-USAR-2026",
        "UTEE2026Usar",
        os.getenv("UTEE_CLAVE_CENTRAL", "UTEE2026Central"),
    ):
        return {
            "cedula": "20000001",
            "nombre": "OPERADOR USAR TERRENO",
            "grado": "USAR",
            "rol": "usar_terreno",
            "redi": "OPERACIONES USAR",
        }
    return None


_verificar_sesion_unificada_utee = _verificar_sesion_unificada_con_usar
_verificar_token_sesion = _verificar_sesion_unificada_con_usar


# 2. Manifest PWA dedicado para la versión Móvil (/api/repliegue/manifest-movil.json)
@app.get("/api/repliegue/manifest-movil.json")
async def servir_manifest_pwa_movil_utee():
    manifest_movil = {
        "id": "/movil",
        "name": "UTEE Móvil | Sala Situacional",
        "short_name": "UTEE Móvil",
        "description": "Centro de Comando, Alertas y Sala Situacional Móvil UTEE Sucre",
        "lang": "es-VE",
        "start_url": "/movil",
        "scope": "/",
        "display": "standalone",
        "display_override": ["standalone", "fullscreen"],
        "orientation": "portrait-primary",
        "background_color": "#070b14",
        "theme_color": "#070b14",
        "icons": [
            {"src": "/api/repliegue/pwa-icon/192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
            {"src": "/api/repliegue/pwa-icon/512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
            {"src": "/api/repliegue/pwa-icon/512-maskable.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
        ],
    }
    return Response(
        content=json.dumps(manifest_movil, ensure_ascii=False),
        media_type="application/manifest+json",
        headers=HEADERS_NO_CACHE,
    )


# 3. Middleware aditivo:
#    a) Cuando Móvil o PC hacen login en /api/repliegue/sesiones/login, inyecta automáticamente el token firmado X-UTEE-Token
#    b) Cuando Móvil guarda un reporte en /api/repliegue/compendio-eventos, lo refleja en ARCHIVO_COMPENDIO (INSARAG/Excel PC) y en modelo_central (KPIs PC)
@app.middleware("http")
async def _middleware_puente_login_y_compendio_movil_pc(request: Request, call_next):
    ruta = request.url.path.lower().rstrip("/")
    metodo = request.method.upper()

    # Si es POST a /api/repliegue/compendio-eventos, capturar copia del body para sincronizar con Compendio INSARAG y Modelo Central de PC
    body_bytes = None
    if metodo == "POST" and ruta in ("/api/repliegue/compendio-eventos", "/api/repliegue/compendio-eventos/sincronizar"):
        try:
            body_bytes = await request.body()
            async def _receive():
                return {"type": "http.request", "body": body_bytes, "more_body": False}
            request = Request(request.scope, _receive)
        except Exception:
            body_bytes = None

    resp = await call_next(request)

    # A) Inyectar token firmado compatible con app.py en /api/repliegue/sesiones/login
    if metodo == "POST" and ruta == "/api/repliegue/sesiones/login" and resp.status_code == 200:
        try:
            chunks = [chunk async for chunk in resp.body_iterator]
            raw_resp = b"".join(chunks)
            data = json.loads(raw_resp.decode("utf-8"))
            if isinstance(data, dict) and data.get("ok") and isinstance(data.get("perfil"), dict):
                p = data["perfil"]
                sid = str(data.get("sid") or p.get("sid") or secrets.token_hex(12))
                rol_p = str(p.get("rol") or "redi").lower()
                if rol_p == "creador":
                    rol_p = "creadora"
                SESIONES_ACTIVAS[sid] = {
                    "sid": sid,
                    "cedula": str(p.get("cedula") or ""),
                    "nombre": f"{p.get('nombres','')} {p.get('apellidos','')}".strip(),
                    "grado": str(p.get("jerarquia") or ""),
                    "rol": rol_p,
                    "redi": str(p.get("redi") or "NIVEL CENTRAL"),
                    "revocada": False,
                }
                if not data.get("token"):
                    data["token"] = _firmar_token_sesion({
                        "sid": sid,
                        "cedula": SESIONES_ACTIVAS[sid]["cedula"],
                        "nombre": SESIONES_ACTIVAS[sid]["nombre"],
                        "grado": SESIONES_ACTIVAS[sid]["grado"],
                        "rol": rol_p,
                        "redi": SESIONES_ACTIVAS[sid]["redi"],
                    })
                nuevo_raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
                hdrs = dict(resp.headers)
                hdrs.pop("content-length", None)
                return Response(content=nuevo_raw, status_code=200, media_type="application/json", headers=hdrs)
        except Exception as e:
            print(f"[Puente Token Login Móvil] {e}")

    # B) Reflejar eventos reportados desde Móvil en el Compendio INSARAG (.xlsx) y en el Modelo Central de KPIs de PC
    if body_bytes and resp.status_code == 200:
        try:
            payload_ev = json.loads(body_bytes.decode("utf-8"))
            lote_ev = []
            if isinstance(payload_ev.get("evento"), dict):
                lote_ev.append(payload_ev["evento"])
            if isinstance(payload_ev.get("eventos"), list):
                lote_ev.extend(x for x in payload_ev["eventos"] if isinstance(x, dict))

            if lote_ev:
                para_insarag = []
                for ev in lote_ev[:25]:
                    lat_e = _a_float_seguro(ev.get("lat"))
                    lon_e = _a_float_seguro(ev.get("lon"))
                    if (lat_e is None or lon_e is None) and ev.get("coordenadas"):
                        m_c = re.search(r"(-?\d{1,2}\.\d+)\s*,\s*(-?\d{1,3}\.\d+)", str(ev.get("coordenadas")))
                        if m_c:
                            lat_e, lon_e = float(m_c.group(1)), float(m_c.group(2))
                    para_insarag.append({
                        "id": str(ev.get("id") or ev.get("idUnico") or f"ev_{int(time.time()*1000)}"),
                        "categoria": str(ev.get("categoria") or "SISMO").upper(),
                        "nivel": str(ev.get("nivel") or "AMARILLA").upper(),
                        "titulo": str(ev.get("titulo") or "Evento UTEE"),
                        "ubicacion": str(ev.get("ubicacion") or "Venezuela"),
                        "ambito": "nacional" if str(ev.get("ambito") or "").lower().startswith("nac") else "internacional",
                        "lat": lat_e,
                        "lon": lon_e,
                        "magnitud": str(ev.get("magnitud") or ""),
                        "hora_hlv": str(ev.get("fechaHoraStr") or ""),
                        "fuente": str(ev.get("fuente") or "Sala Situacional UTEE"),
                        "lesionados": int(ev.get("lesionados") or 0),
                        "fallecidos_id": int(ev.get("fallecidos") or 0),
                        "damnificados": int(ev.get("damnificados") or 0),
                        "infraestructura_afectada": int(ev.get("infraestructuras") or 0),
                    })
                firma_op = str(lote_ev[0].get("operador") or "Sala Situacional Móvil")
                _registrar_eventos_compendio_insarag(para_insarag, operador_firma=firma_op)

                # Sincronizar KPIs de impacto en /api/modelo-central-utee si trae lesionados/fallecidos/damnificados/infraestructuras
                estado_mc = await _cargar_modelo_central_desde_nube()
                mod_actual = estado_mc.get("modelo") if isinstance(estado_mc.get("modelo"), dict) else {
                    "incidentes": [], "red_salud_sen": [], "familia_segura": [], "inventario": []
                }
                inc_actuales = mod_actual.setdefault("incidentes", [])
                ids_inc = {str(x.get("id")) for x in inc_actuales if isinstance(x, dict)}
                hubo_imp = False
                for ev in lote_ev:
                    les = int(ev.get("lesionados") or 0)
                    fal = int(ev.get("fallecidos") or 0)
                    dam = int(ev.get("damnificados") or 0)
                    inf = int(ev.get("infraestructuras") or 0)
                    iid = f"inc_{ev.get('id') or ev.get('idUnico') or ''}"
                    if (les > 0 or fal > 0 or dam > 0 or inf > 0) and iid not in ids_inc:
                        inc_actuales.insert(0, {
                            "id": iid,
                            "tipo": ev.get("categoria") or "REPORTE",
                            "ubicacion": ev.get("ubicacion") or "Venezuela",
                            "coordenadas": ev.get("coordenadas") or "",
                            "lesionados": les,
                            "fallecidos": fal,
                            "damnificados": dam,
                            "infraestructuras": inf,
                            "descripcion": ev.get("descripcion") or "",
                            "fecha_hora": ev.get("fechaHoraStr") or "",
                        })
                        ids_inc.add(iid)
                        hubo_imp = True
                if hubo_imp:
                    ahora_m_ts = time.time()
                    _CACHE_MODELO_CENTRAL_GLOBAL["modelo"] = mod_actual
                    _CACHE_MODELO_CENTRAL_GLOBAL["version_ts"] = ahora_m_ts

                    async def _guardar_mc_bg(m_copy, ts_copy):
                        rem = await asyncio.to_thread(_leer_estado_gist_global_sync)
                        if not isinstance(rem, dict):
                            rem = {}
                        rem["modelo_central"] = m_copy
                        rem["modelo_central_ts"] = ts_copy
                        await asyncio.to_thread(_guardar_estado_gist_global_sync, rem)

                    asyncio.create_task(_guardar_mc_bg(mod_actual, ahora_m_ts))
        except Exception as e:
            print(f"[Puente Sync Compendio Móvil->PC] {e}")

    return resp

# 4. DEDUPLICACIÓN SEMÁNTICA UNIFICADA (TELEGRAM + COMPENDIO + ESPEJO PC <-> MÓVIL)
import unicodedata


def _quitar_acentos_utee(txt: str) -> str:
    nfkd = unicodedata.normalize("NFKD", str(txt or ""))
    return "".join(c for c in nfkd if not unicodedata.combining(c))


def _huella_semantica_evento_utee(ev: dict) -> str:
    """Firma única del evento físico real aunque venga con 'id' (Python) o 'idUnico' (JS PC/Móvil)."""
    if not isinstance(ev, dict):
        return ""

    cat_raw = _quitar_acentos_utee(ev.get("categoria") or ev.get("tipo") or "EVENTO").upper().strip()
    if "TERREMOTO" in cat_raw or "SISMO" in cat_raw:
        cat = "SISMO"
    elif "INUND" in cat_raw:
        cat = "INUNDACION"
    elif any(k in cat_raw for k in ("ONDA", "VAGUADA", "HURACAN", "TORMENTA")):
        cat = "ONDAS_VAGUADAS"
    elif "VOLC" in cat_raw:
        cat = "VOLCAN"
    elif "EPIDEM" in cat_raw or "SANIT" in cat_raw:
        cat = "EPIDEMIOLOGIA"
    elif "INCEND" in cat_raw:
        cat = "INCENDIO"
    elif "DESLIZ" in cat_raw or "DERRUMB" in cat_raw:
        cat = "DESLIZAMIENTO"
    else:
        cat = re.sub(r"\W+", "_", cat_raw)[:20]

    tit = _quitar_acentos_utee(ev.get("titulo") or "").lower()
    ubi = _quitar_acentos_utee(ev.get("ubicacion") or "").lower()

    lat_f = _a_float_seguro(ev.get("lat"))
    lon_f = _a_float_seguro(ev.get("lon"))
    if (lat_f is None or lon_f is None) and ev.get("coordenadas"):
        m_c = re.search(r"(-?\d{1,2}\.\d+)\s*,\s*(-?\d{1,3}\.\d+)", str(ev.get("coordenadas")))
        if m_c:
            lat_f, lon_f = float(m_c.group(1)), float(m_c.group(2))

    # A) Sismos: misma fecha + magnitud redondeada + coordenadas (~22 km) = mismo sismo aunque venga de 2 fuentes
    if cat == "SISMO":
        mag_f = _a_float_seguro(ev.get("mag_num") or ev.get("magnitud") or tit)
        mag_k = f"{round(mag_f, 1):.1f}" if mag_f is not None else ""
        if lat_f is not None and lon_f is not None:
            lat_g = round(lat_f * 5) / 5.0
            lon_g = round(lon_f * 5) / 5.0
            fh_s = str(ev.get("hora_hlv") or ev.get("fecha_hlv") or ev.get("fechaHoraStr") or "")
            m_dia = re.search(r"(\d{2}/\d{2}/\d{4}|\d{4}-\d{2}-\d{2})", fh_s)
            dia_k = m_dia.group(1).replace("-", "/") if m_dia else datetime.now(timezone(timedelta(hours=-4))).strftime("%d/%m/%Y")
            return f"sem|SISMO|{dia_k}|{mag_k}|{lat_g:.1f},{lon_g:.1f}"

    # B) Lluvias / Vaguadas regionales VE: 1 registro por REDI cada bloque de 6h (evita duplicar al cambiar de hora)
    ev_id_raw = str(ev.get("id") or "")
    for id_reg, nom_redi, _, _, _ in REGIONALES_CLIMA_VE:
        nom_clean = _quitar_acentos_utee(nom_redi).lower()
        if nom_clean in ubi or nom_clean in tit or f"hidro_vag_{id_reg}" in ev_id_raw or f"hidro_inund_{id_reg}" in ev_id_raw:
            ahora_ve = datetime.now(timezone(timedelta(hours=-4)))
            return f"sem|{cat}|REDI_{id_reg}|{ahora_ve.strftime('%Y%m%d')}_B{ahora_ve.hour // 6}"

    # C) Resto de eventos (GDACS, Volcanes, OMS/OPS, NHC, EONET, Manuales)
    tit_base = re.sub(r"\([^)]*\d+[^)]*\)", "", tit)
    tit_base = re.sub(r"[^a-z0-9]+", " ", tit_base).strip()
    ubi_base = re.sub(r"^(venezuela|internacional|monitoreo\s+\w+)\s*", "", ubi)
    ubi_base = re.sub(r"[^a-z0-9]+", " ", ubi_base).strip()

    if lat_f is not None and lon_f is not None and not tit_base:
        return f"sem|{cat}|{round(lat_f, 1)},{round(lon_f, 1)}"

    return f"sem|{cat}|{tit_base[:55]}|{ubi_base[:35]}"


def _deduplicar_eventos_unificado_utee(lista: list) -> list:
    """Elimina duplicados por ID exacto, por idUnico y por huella semántica física."""
    vistos_id: set[str] = set()
    vistos_sem: dict[str, int] = {}
    salida: list[dict] = []

    for ev in lista:
        if not isinstance(ev, dict):
            continue
        eid = str(ev.get("id") or "").strip().lower()
        eunico = str(ev.get("idUnico") or "").strip().lower()
        tit_l = str(ev.get("titulo") or "").strip().lower()
        ubi_l = str(ev.get("ubicacion") or "").strip().lower()

        if (eid and f"id:{eid}" in _SET_EVENTOS_ELIMINADOS_GLOBAL) or (eunico and f"id:{eunico}" in _SET_EVENTOS_ELIMINADOS_GLOBAL):
            continue
        if f"par:{tit_l}|{ubi_l}" in _SET_EVENTOS_ELIMINADOS_GLOBAL:
            continue
        if (eid and eid in vistos_id) or (eunico and eunico in vistos_id):
            continue

        h_sem = _huella_semantica_evento_utee(ev)
        if h_sem and h_sem in vistos_sem:
            idx_prev = vistos_sem[h_sem]
            prev = salida[idx_prev]
            if ev.get("idUnico") and not prev.get("idUnico"):
                salida[idx_prev] = {**prev, **ev}
            if eid:
                vistos_id.add(eid)
            if eunico:
                vistos_id.add(eunico)
            continue

        if eid:
            vistos_id.add(eid)
        if eunico:
            vistos_id.add(eunico)
        if h_sem:
            vistos_sem[h_sem] = len(salida)
        salida.append(ev)

    return salida


# Aplicar filtro semántico directo al guardar en Compendio INSARAG
_registrar_eventos_compendio_base = _registrar_eventos_compendio_insarag


def _registrar_eventos_compendio_sin_duplicados(lista_eventos: list, operador_firma: str = "Sistema Automático UTEE"):
    if not lista_eventos:
        return
    base = _cargar_json_seguro(ARCHIVO_COMPENDIO, {"eventos": [], "meses_cerrados": []})
    existentes_lista = base.get("eventos", []) if isinstance(base, dict) else (base if isinstance(base, list) else [])
    huellas_existentes = {_huella_semantica_evento_utee(e) for e in existentes_lista if isinstance(e, dict)}
    huellas_existentes.discard("")

    nuevos_reales = []
    for ev in _deduplicar_eventos_unificado_utee(lista_eventos):
        h = _huella_semantica_evento_utee(ev)
        if h and h in huellas_existentes:
            continue
        if h:
            huellas_existentes.add(h)
        nuevos_reales.append(ev)

    if nuevos_reales:
        _registrar_eventos_compendio_base(nuevos_reales, operador_firma=operador_firma)


_registrar_eventos_compendio_insarag = _registrar_eventos_compendio_sin_duplicados


# Huella única de Telegram (con y sin coordenadas) para que al iniciar sesión en PC o Móvil nunca reenvíe el mismo evento
_huella_alerta_estable_prev = _huella_alerta_estable


def _huella_alerta_estable_cruzada_pc_movil(texto: str) -> tuple[str, int]:
    t_low = _quitar_acentos_utee(texto or "").lower()
    es_corte_o_prueba = any(k in t_low for k in (
        "reporte matutino", "reporte nocturno", "reporte diario", "monitoreo situacional utee", "prueba de enlace"
    ))
    es_manual = "reporte operativo" in t_low or "reporte en sala" in t_low

    if not es_corte_o_prueba and not es_manual:
        m_coord = re.search(r"(-?\d{1,2}\.\d+)\s*,\s*(-?\d{1,3}\.\d+)", t_low)
        if m_coord:
            lat_r = round(float(m_coord.group(1)), 1)
            lon_r = round(float(m_coord.group(2)), 1)
            cat_m = "evento"
            for c_k in ("terremoto", "sismo", "tsunami", "inund", "desliz", "incend", "volc", "epidemiol", "onda", "vaguada", "clima"):
                if c_k in t_low:
                    cat_m = c_k
                    break
            m_mag = re.search(r"\bm\s*(\d+(?:\.\d+)?)", t_low)
            mag_r = m_mag.group(1) if m_mag else ""
            semilla_fisica = f"ev_fisico|{cat_m}|{lat_r},{lon_r}|{mag_r}"
            return hashlib.sha256(semilla_fisica.encode("utf-8")).hexdigest()[:24], 43200

        limpio = re.sub(r"(hora|emitido|fecha|guardia|responsable|fuente|enlace|link)\s*[^:\n]*:\s*[^\n]*", "", t_low)
        limpio = re.sub(r"\b\d{1,2}/\d{1,2}/\d{2,4}\b|\b\d{1,2}:\d{2}(:\d{2})?\b", "", limpio)
        limpio = re.sub(r"[^a-z0-9]+", " ", limpio).strip()
        if len(limpio) >= 18:
            return hashlib.sha256(f"tg_sem|{limpio[:140]}".encode("utf-8")).hexdigest()[:24], 43200

    sin_guardia = re.sub(r"(guardia[^:\n]*:|responsable\s*:)\s*[^\n]*", "", t_low)
    return _huella_alerta_estable_prev(sin_guardia)


_huella_alerta_estable = _huella_alerta_estable_cruzada_pc_movil


# ================= ESPEJO MAESTRO EN TIEMPO REAL PC <-> MÓVIL (CONTEOS Y EVENTOS 100% IDÉNTICOS SIN DUPLICADOS) =================
_CACHE_ESPEJO_EVENTOS_VIVOS: dict = {
    "version_ts": 0.0,
    "eventos": [],
    "contadores_pc": {},
    "hidratado": False,
}
_LOCK_ESPEJO_VIVO = asyncio.Lock()


async def _hidratar_espejo_vivo_desde_disco_y_gist() -> list[dict]:
    if _CACHE_ESPEJO_EVENTOS_VIVOS["hidratado"] and _CACHE_ESPEJO_EVENTOS_VIVOS["eventos"]:
        return _CACHE_ESPEJO_EVENTOS_VIVOS["eventos"]

    remoto = await asyncio.to_thread(_leer_estado_gist_global_sync)
    if isinstance(remoto, dict):
        evs_gist = remoto.get("espejo_eventos_pc", [])
        if isinstance(remoto.get("contadores_etiquetas_pc"), dict):
            _CACHE_ESPEJO_EVENTOS_VIVOS["contadores_pc"] = remoto["contadores_etiquetas_pc"]
    else:
        evs_gist = []

    base_comp = _cargar_json_seguro(ARCHIVO_COMPENDIO, {"eventos": []})
    evs_comp = base_comp.get("eventos", []) if isinstance(base_comp, dict) else base_comp

    combinados = (evs_gist if isinstance(evs_gist, list) else []) + (evs_comp if isinstance(evs_comp, list) else [])
    lista = sorted(
        _deduplicar_eventos_unificado_utee(combinados),
        key=lambda x: float(x.get("timestampMs") or (float(x.get("timestamp") or 0) * 1000)),
        reverse=True,
    )[:1500]

    _CACHE_ESPEJO_EVENTOS_VIVOS["eventos"] = lista
    _CACHE_ESPEJO_EVENTOS_VIVOS["version_ts"] = time.time()
    _CACHE_ESPEJO_EVENTOS_VIVOS["hidratado"] = True
    return lista


@app.get("/api/espejo-vivo-pc-movil")
async def api_obtener_espejo_vivo_pc_movil(desde_ts: float = 0.0):
    await _hidratar_espejo_vivo_desde_disco_y_gist()
    v_actual = float(_CACHE_ESPEJO_EVENTOS_VIVOS["version_ts"] or 0.0)
    if desde_ts > 0 and abs(v_actual - desde_ts) < 0.001:
        return {
            "ok": True,
            "sin_cambios": True,
            "version_ts": v_actual,
            "total": len(_CACHE_ESPEJO_EVENTOS_VIVOS["eventos"]),
            "contadores_pc": _CACHE_ESPEJO_EVENTOS_VIVOS["contadores_pc"],
        }
    return {
        "ok": True,
        "version_ts": v_actual,
        "total": len(_CACHE_ESPEJO_EVENTOS_VIVOS["eventos"]),
        "contadores_pc": _CACHE_ESPEJO_EVENTOS_VIVOS["contadores_pc"],
        "eventos_eliminados": sorted(_SET_EVENTOS_ELIMINADOS_GLOBAL),
        "eventos": _CACHE_ESPEJO_EVENTOS_VIVOS["eventos"][:400],
    }


@app.post("/api/espejo-vivo-pc-movil")
async def api_publicar_espejo_vivo_desde_pc(request: Request):
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "JSON inválido"}, status_code=400)

    entrantes = body.get("eventos")
    contadores_in = body.get("contadores_pc")
    es_autoridad_pc = bool(body.get("es_autoridad_pc"))

    async with _LOCK_ESPEJO_VIVO:
        await _hidratar_espejo_vivo_desde_disco_y_gist()

        if isinstance(contadores_in, dict) and contadores_in:
            _CACHE_ESPEJO_EVENTOS_VIVOS["contadores_pc"] = contadores_in

        if isinstance(entrantes, list):
            if es_autoridad_pc and len(entrantes) > 0:
                _CACHE_ESPEJO_EVENTOS_VIVOS["eventos"] = _deduplicar_eventos_unificado_utee(entrantes)[:1500]
            else:
                # Primero los entrantes y luego los previos, deduplicando por huella física (sin chocar idUnico vs id)
                fusionados = _deduplicar_eventos_unificado_utee(entrantes + _CACHE_ESPEJO_EVENTOS_VIVOS["eventos"])
                _CACHE_ESPEJO_EVENTOS_VIVOS["eventos"] = sorted(
                    fusionados,
                    key=lambda x: float(x.get("timestampMs") or (float(x.get("timestamp") or 0) * 1000)),
                    reverse=True,
                )[:1500]

        _CACHE_ESPEJO_EVENTOS_VIVOS["version_ts"] = time.time()

        ultimo_save = float(_CACHE_ESPEJO_EVENTOS_VIVOS.get("ultimo_gist_ts") or 0)
        if (time.time() - ultimo_save) > 60:
            _CACHE_ESPEJO_EVENTOS_VIVOS["ultimo_gist_ts"] = time.time()
            evs_copy = list(_CACHE_ESPEJO_EVENTOS_VIVOS["eventos"][:900])
            cnt_copy = dict(_CACHE_ESPEJO_EVENTOS_VIVOS["contadores_pc"])

            async def _persistir():
                rem = await asyncio.to_thread(_leer_estado_gist_global_sync)
                if not isinstance(rem, dict):
                    rem = {}
                rem["espejo_eventos_pc"] = evs_copy
                rem["contadores_etiquetas_pc"] = cnt_copy
                await asyncio.to_thread(_guardar_estado_gist_global_sync, rem)

            asyncio.create_task(_persistir())

    return {"ok": True, "total": len(_CACHE_ESPEJO_EVENTOS_VIVOS["eventos"])}
# ================= PARCHE ADITIVO UNIFICADO: MAPA RIESGO INAMEH + PUENTE MAPAS SAM-AT TELEGRAM =================
SAM_AT_CHANNEL_ENV = (os.getenv("SAM_AT_CHANNEL") or os.getenv("SAM_AT_USERNAME") or "").strip()
_LOCK_SAM_AT_STATE = asyncio.Lock()
ARCHIVO_SAM_AT_STATE = BASE_DIR / "sam_at_mapas_state.json"


async def _cargar_hashes_mapas_enviados_global() -> dict:
    """Comparte historial de hashes SHA-256 entre INAMEH web y SAM-AT para cero duplicados."""
    estado_ina = await _recuperar_json_github_si_falta(ARCHIVO_MAPA_INAMEH_STATE, {})
    estado_sam = await _recuperar_json_github_si_falta(ARCHIVO_SAM_AT_STATE, {})
    if not isinstance(estado_ina, dict):
        estado_ina = {}
    if not isinstance(estado_sam, dict):
        estado_sam = {}

    if not estado_ina.get("ultimo_sha_enviado") or not estado_sam.get("hashes_recientes"):
        rem = await asyncio.to_thread(_leer_estado_gist_global_sync)
        if isinstance(rem, dict):
            if isinstance(rem.get("inameh_mapa_riesgo_state"), dict) and not estado_ina.get("ultimo_sha_enviado"):
                estado_ina.update(rem["inameh_mapa_riesgo_state"])
            if isinstance(rem.get("sam_at_mapas_state"), dict) and not estado_sam.get("hashes_recientes"):
                estado_sam.update(rem["sam_at_mapas_state"])

    hashes = list(estado_sam.get("hashes_recientes") or [])
    if estado_ina.get("ultimo_sha_enviado") and estado_ina["ultimo_sha_enviado"] not in hashes:
        hashes.append(str(estado_ina["ultimo_sha_enviado"]))

    return {"ina": estado_ina, "sam": estado_sam, "hashes": hashes[-120:]}


async def _registrar_hash_mapa_enviado_global(sha_img: str, origen: str, meta_extra: dict | None = None):
    datos = await _cargar_hashes_mapas_enviados_global()
    estado_sam = datos["sam"]
    hashes = datos["hashes"]
    if sha_img not in hashes:
        hashes.append(sha_img)
    estado_sam["hashes_recientes"] = hashes[-120:]
    estado_sam["ultimo_origen"] = origen
    estado_sam["ultimo_envio_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    if isinstance(meta_extra, dict):
        estado_sam.update(meta_extra)

    _guardar_json_persistente(ARCHIVO_SAM_AT_STATE, estado_sam, sync_gh=False)

    async def _sync_gist_mapas(sam_copy: dict):
        rem = await asyncio.to_thread(_leer_estado_gist_global_sync)
        if not isinstance(rem, dict):
            rem = {}
        rem["sam_at_mapas_state"] = sam_copy
        await asyncio.to_thread(_guardar_estado_gist_global_sync, rem)

    asyncio.create_task(_sync_gist_mapas(dict(estado_sam)))


# 1. CAPTURA PRECISA DEL MAPA EN PÁGINA WEB INAMEH (mapariesgo.php)
async def obtener_imagen_mapa_riesgo_inameh() -> tuple[bytes, str, str] | None:
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Referer": "http://inameh.gob.ve/web/",
        "Cache-Control": "no-cache, no-store, must-revalidate",
        "Pragma": "no-cache",
    }
    try:
        async with httpx.AsyncClient(timeout=25.0, follow_redirects=True, verify=False) as client:
            resp = await client.get(INAMEH_MAPA_RIESGO_URL, headers=headers)
            resp.raise_for_status()
            html_txt = _decodificar_html(resp)

            m_validez = re.search(r"V[aá]lido para:\s*([^<\n|]+)", html_txt, flags=re.I)
            validez = html_lib.unescape(m_validez.group(1)).strip() if m_validez else ""

            etiquetas_img = re.findall(r"<img\b[^>]*>", html_txt, flags=re.I)
            candidatas_priorizadas = []
            candidatas_secundarias = []

            for tag in etiquetas_img:
                m_src = re.search(r'\bsrc=["\']([^"\']+)["\']', tag, flags=re.I)
                if not m_src:
                    continue
                src_raw = html_lib.unescape(m_src.group(1)).strip()
                if not src_raw or src_raw.startswith("data:"):
                    continue

                m_alt = re.search(r'\balt=["\']([^"\']*)["\']', tag, flags=re.I)
                alt_txt = html_lib.unescape(m_alt.group(1)).strip().lower() if m_alt else ""
                src_low = src_raw.lower()

                if "no se cargo" in alt_txt or any(
                    ign in src_low for ign in ("facebook", "instagram", "youtube", "logo", "escudo", "icon", "menu", "banner")
                ):
                    continue

                url_abs = urljoin(INAMEH_MAPA_RIESGO_URL, src_raw)
                if (
                    "riesgo de incendio" in alt_txt
                    or "mapa de riesgo" in alt_txt
                    or any(k in src_low for k in ("riesgo", "incendio", "foco", "viirs", "angstrom", "mapariesgo"))
                ):
                    candidatas_priorizadas.append(url_abs)
                else:
                    candidatas_secundarias.append(url_abs)

            for img_url in (candidatas_priorizadas + candidatas_secundarias):
                try:
                    sep = "&" if "?" in img_url else "?"
                    url_nocache = f"{img_url}{sep}_t={int(time.time() // 300)}"
                    img_resp = await client.get(url_nocache, headers=headers)
                    if img_resp.status_code != 200:
                        img_resp = await client.get(img_url, headers=headers)
                    if img_resp.status_code != 200:
                        continue

                    ctype = (img_resp.headers.get("content-type") or "").lower()
                    img_bytes = img_resp.content
                    if ("image" in ctype or img_bytes[:3] == b"\xff\xd8\xff" or img_bytes[:4] == b"\x89PNG") and len(img_bytes) > 15_000:
                        if not validez:
                            last_mod = img_resp.headers.get("last-modified")
                            if last_mod:
                                try:
                                    dt_mod = parsedate_to_datetime(last_mod).astimezone(timezone(timedelta(hours=-4)))
                                    validez = f"Actualizado en INAMEH: {dt_mod.strftime('%d/%m/%Y %H:%M HLV')}"
                                except Exception:
                                    pass
                        return img_bytes, img_url, validez
                except Exception:
                    continue
            return None
    except Exception as e:
        print(f"[INAMEH Mapa Riesgo] {e}")
        return None


async def verificar_y_enviar_mapa_inameh(forzar: bool = False) -> dict:
    async with _lock_mapa_inameh:
        datos_glob = await _cargar_hashes_mapas_enviados_global()
        estado = datos_glob["ina"]
        hashes_previos = set(datos_glob["hashes"])

        hallazgo = await obtener_imagen_mapa_riesgo_inameh()
        if not hallazgo:
            return {"ok": False, "enviado": False, "motivo": "No se pudo localizar la imagen válida del mapa en INAMEH"}

        img_bytes, img_url, validez = hallazgo
        img_url_limpia = img_url.split("?_t=")[0].split("&_t=")[0]
        huella = hashlib.sha256(img_bytes).hexdigest()
        ya_enviado = (huella == estado.get("ultimo_sha_enviado")) or (huella in hashes_previos)

        tz_ve = timezone(timedelta(hours=-4))
        ahora_ve = datetime.now(tz_ve).strftime("%d/%m/%Y %H:%M HLV")
        ahora_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        ARCHIVO_MAPA_INAMEH_IMG.write_bytes(img_bytes)

        if ya_enviado and not forzar:
            estado["ultima_revision_utc"] = ahora_utc
            _guardar_json_persistente(ARCHIVO_MAPA_INAMEH_STATE, estado, sync_gh=False)
            return {
                "ok": True,
                "enviado": False,
                "motivo": "El mapa actual de INAMEH ya fue enviado previamente",
                "sha256": huella,
                "img_url": img_url_limpia,
            }

        caption = (
            "🔥 UTEE SUCRE — MAPA DE RIESGO DE INCENDIOS (INAMEH)\n"
            "Pronóstico de Riesgo para la Propagación de Incendios Forestales y de Vegetación "
            "(Índice B de Angstrom / Focos VIIRS)\n"
            + (f"📅 {validez}\n" if validez else "")
            + f"🛰️ Fuente: {INAMEH_MAPA_RIESGO_URL}\n"
            + f"🕒 Hora HLV: {ahora_ve}"
        )
        ok_tg, detalle_tg = await _enviar_foto_mapa_inameh_telegram(img_bytes, caption)
        if not ok_tg:
            return {"ok": False, "enviado": False, "motivo": detalle_tg, "sha256": huella}

        estado.update({
            "sha256": huella,
            "ultimo_sha_enviado": huella,
            "validez": validez,
            "img_url": img_url_limpia,
            "ultima_revision_utc": ahora_utc,
            "ultimo_envio_utc": ahora_utc,
            "ultimo_envio_ts": time.time(),
        })
        _guardar_json_persistente(ARCHIVO_MAPA_INAMEH_STATE, estado, sync_gh=True, msg="Estado Mapa INAMEH [skip ci]")
        await _registrar_hash_mapa_enviado_global(huella, "INAMEH_WEB")

        async def _sync_ina_gist(est_c: dict):
            rem = await asyncio.to_thread(_leer_estado_gist_global_sync)
            if not isinstance(rem, dict):
                rem = {}
            rem["inameh_mapa_riesgo_state"] = est_c
            await asyncio.to_thread(_guardar_estado_gist_global_sync, rem)

        asyncio.create_task(_sync_ina_gist(dict(estado)))
        return {"ok": True, "enviado": True, "sha256": huella, "img_url": img_url_limpia}


# 2. DESPACHO UNIFICADO DE CUALQUIER MAPA NUEVO DE SAM-AT HACIA EL GRUPO UTEE VÍA BOT API
async def _procesar_y_despachar_mapa_sam_at(img_bytes: bytes, texto_original: str, msg_id_ref: str = "") -> bool:
    if not img_bytes or len(img_bytes) < 12_000:
        return False

    async with _LOCK_SAM_AT_STATE:
        huella = hashlib.sha256(img_bytes).hexdigest()
        datos_glob = await _cargar_hashes_mapas_enviados_global()
        if huella in set(datos_glob["hashes"]):
            return False

        ids_vistos = list(datos_glob["sam"].get("msg_ids_enviados") or [])
        if msg_id_ref and msg_id_ref in ids_vistos:
            return False

        tz_ve = timezone(timedelta(hours=-4))
        ahora_ve = datetime.now(tz_ve).strftime("%d/%m/%Y %H:%M HLV")
        limpio_txt = (texto_original or "").strip()
        encabezado = limpio_txt if limpio_txt else "🗺️ ACTUALIZACIÓN DE MAPA METEOROLÓGICO / HIDROMETEOROLÓGICO (SAM-AT • INAMEH)"

        caption = (
            f"{encabezado[:820]}\n\n"
            f"📡 Fuente: SAM-AT / INAMEH • Sala Situacional UTEE Sucre\n"
            f"🕒 Recepción: {ahora_ve}"
        )
        ok_tg, motivo = await _enviar_foto_mapa_inameh_telegram(img_bytes, caption)
        if ok_tg:
            if msg_id_ref:
                ids_vistos.append(msg_id_ref)
            await _registrar_hash_mapa_enviado_global(
                huella,
                "SAM_AT_TELEGRAM",
                {"msg_ids_enviados": ids_vistos[-150:], "ultimo_msg_id": msg_id_ref},
            )
            print(f"[SAM-AT] Mapa nuevo despachado al grupo UTEE ({msg_id_ref or huella[:10]}).")
            return True

        print(f"[SAM-AT] Error al enviar foto a Telegram: {motivo}")
        return False


# 3A. LECTOR WEB PÚBLICO DE TELEGRAM (https://t.me/s/...) PARA SAM-AT (FUNCIONA SIN TELETHON SI EL CANAL ES PÚBLICO)
def _normalizar_slug_canal_telegram(valor: str) -> str:
    s = (valor or "").strip()
    if not s or s.lstrip("-").isdigit():
        return ""
    s = re.sub(r"^https?://(?:www\.)?(?:t\.me|telegram\.me)/(?:s/)?", "", s, flags=re.I)
    s = s.lstrip("@").split("/")[0].split("?")[0].strip()
    return s if re.match(r"^[A-Za-z0-9_]{4,64}$", s) else ""


async def _verificar_sam_at_por_web_publica(slug_canal: str) -> int:
    slug = _normalizar_slug_canal_telegram(slug_canal)
    if not slug:
        return 0

    url_web = f"https://t.me/s/{slug}"
    enviados = 0
    try:
        async with httpx.AsyncClient(timeout=20.0, follow_redirects=True, headers=HEADERS_NAVEGADOR) as client:
            r = await client.get(url_web)
            if r.status_code != 200 or "tgme_widget_message" not in r.text:
                return 0

            bloques = r.text.split('data-post="')[1:]
            # Revisar únicamente los últimos 4 mensajes publicados en la página de Telegram
            for b in bloques[-4:]:
                post_id = b.split('"', 1)[0].strip()
                m_foto = re.search(
                    r'tgme_widget_message_photo_wrap[^>]+style=["\'][^"\']*background-image:url\(["\']?(https://[^"\')\s]+)',
                    b,
                    flags=re.I,
                )
                if not m_foto:
                    continue
                foto_url = html_lib.unescape(m_foto.group(1))

                m_txt = re.search(r'<div class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', b, flags=re.I | re.S)
                texto_msg = ""
                if m_txt:
                    br_nl = re.sub(r"<br\s*/?>", "\n", m_txt.group(1), flags=re.I)
                    texto_msg = html_lib.unescape(re.sub(r"<[^>]+>", "", br_nl)).strip()

                rf = await client.get(foto_url)
                if rf.status_code == 200 and len(rf.content) > 12_000:
                    if await _procesar_y_despachar_mapa_sam_at(rf.content, texto_msg, msg_id_ref=f"web:{post_id}"):
                        enviados += 1
    except Exception as e:
        print(f"[SAM-AT Web t.me/s/{slug}] {e}")
    return enviados


# 3B. PUENTE TELETHON RECONECTABLE 24/7 + RECUPERACIÓN DE MENSAJES RECIENTES AL INICIAR
def _coincide_dialogo_sam_at(dialog, objetivo_env: str) -> bool:
    nombre = (getattr(dialog, "name", "") or "").lower()
    ent = getattr(dialog, "entity", None)
    username = (getattr(ent, "username", "") or "").lower()
    did = str(getattr(dialog, "id", ""))

    if objetivo_env:
        obj_low = objetivo_env.lower().lstrip("@")
        if objetivo_env == did or obj_low == username or obj_low in nombre:
            return True

    variantes = ("sam-at", "sam at", "sam_at", "samat", "sistema de alerta meteorol")
    return any(v in nombre or v in username for v in variantes)


async def _iniciar_puente_sam_at_en_nube():
    tg_api_id = os.getenv("TG_API_ID", "").strip()
    tg_api_hash = os.getenv("TG_API_HASH", "").strip()
    tg_session = os.getenv("TG_STRING_SESSION", "").strip()

    if not (tg_api_id and tg_api_hash and tg_session):
        print("[SAM-AT Telethon] Variables TG_API_ID/TG_API_HASH/TG_STRING_SESSION no definidas; activo modo Web/INAMEH.")
        return

    while True:
        client = None
        try:
            from telethon import TelegramClient, events
            from telethon.sessions import StringSession

            client = TelegramClient(StringSession(tg_session), int(tg_api_id), tg_api_hash)
            await client.connect()

            if not await client.is_user_authorized():
                print("[SAM-AT Telethon] TG_STRING_SESSION no autorizada o vencida.")
                return

            canal_origen = None
            slug_detectado = ""

            if SAM_AT_CHANNEL_ENV:
                try:
                    ref = int(SAM_AT_CHANNEL_ENV) if SAM_AT_CHANNEL_ENV.lstrip("-").isdigit() else SAM_AT_CHANNEL_ENV
                    canal_origen = await client.get_entity(ref)
                except Exception:
                    canal_origen = None

            if not canal_origen:
                async for dialog in client.iter_dialogs():
                    if _coincide_dialogo_sam_at(dialog, SAM_AT_CHANNEL_ENV):
                        canal_origen = dialog.entity
                        slug_detectado = getattr(canal_origen, "username", "") or ""
                        print(f"[SAM-AT Telethon] Escuchando mapas de: {dialog.name} (ID: {dialog.id} | @{slug_detectado})")
                        break

            if not canal_origen:
                print("[SAM-AT Telethon] No se halló el canal SAM-AT en los diálogos de la cuenta. Reintentando en 5 min...")
                await client.disconnect()
                await asyncio.sleep(300)
                continue

            async def _extraer_y_enviar_msg_telethon(msg):
                if not (getattr(msg, "photo", None) or getattr(msg, "document", None)):
                    return
                if getattr(msg, "document", None):
                    mime = (getattr(msg.document, "mime_type", "") or "").lower()
                    if not mime.startswith("image/"):
                        return
                img_bytes = await client.download_media(msg, file=bytes)
                if img_bytes:
                    await _procesar_y_despachar_mapa_sam_at(
                        img_bytes,
                        getattr(msg, "raw_text", "") or "",
                        msg_id_ref=f"tg:{getattr(canal_origen, 'id', 'sam')}:{msg.id}",
                    )

            # Al conectar, revisar los últimos 3 mensajes de las últimas 12 horas por si salió un mapa mientras reiniciaba
            ahora_utc = datetime.now(timezone.utc)
            ultimos = await client.get_messages(canal_origen, limit=3)
            for m in reversed(ultimos or []):
                dt_m = getattr(m, "date", None)
                if dt_m and (ahora_utc - dt_m.astimezone(timezone.utc)) <= timedelta(hours=12):
                    await _extraer_y_enviar_msg_telethon(m)

            @client.on(events.NewMessage(chats=canal_origen))
            async def _handler_nuevo_mapa_sam_at(event):
                try:
                    await _extraer_y_enviar_msg_telethon(event.message)
                except Exception as ex_ev:
                    print(f"[SAM-AT Evento] {ex_ev}")

            await client.run_until_disconnected()
        except Exception as e:
            print(f"[SAM-AT Telethon] Reconectando en 60s tras desconexión: {e}")
        finally:
            if client:
                try:
                    await client.disconnect()
                except Exception:
                    pass
        await asyncio.sleep(60)


async def _bucle_respaldo_web_sam_at():
    await asyncio.sleep(45)
    while True:
        try:
            if SAM_AT_CHANNEL_ENV:
                await _verificar_sam_at_por_web_publica(SAM_AT_CHANNEL_ENV)
        except Exception as e:
            print(f"[Bucle Web SAM-AT] {e}")
        await asyncio.sleep(600)  # Cada 10 minutos


@app.on_event("startup")
async def _arrancar_respaldo_web_sam_at():
    asyncio.create_task(_bucle_respaldo_web_sam_at())


@app.get("/api/inameh-mapa-riesgo/ultimo.jpg")
async def servir_ultimo_mapa_riesgo_inameh():
    if not ARCHIVO_MAPA_INAMEH_IMG.exists():
        hallazgo = await obtener_imagen_mapa_riesgo_inameh()
        if hallazgo:
            ARCHIVO_MAPA_INAMEH_IMG.write_bytes(hallazgo[0])
    if ARCHIVO_MAPA_INAMEH_IMG.exists():
        return FileResponse(ARCHIVO_MAPA_INAMEH_IMG, media_type="image/jpeg", headers=HEADERS_NO_CACHE)
    return JSONResponse({"ok": False, "error": "Mapa INAMEH aún no disponible"}, status_code=404)


@app.api_route("/api/inameh-mapa-riesgo/verificar", methods=["GET", "POST"])
async def api_verificar_mapas_inameh_y_sam_at(request: Request, forzar: bool = False, canal_sam_at: str = ""):
    if forzar:
        user = _verificar_sesion_unificada_utee(request)
        if not user or user.get("rol") not in ROLES_ADMIN_SEGURIDAD:
            return JSONResponse({"ok": False, "error": "Solo Creadora o Comandante pueden forzar reenvío."}, status_code=403)

    res_inameh = await verificar_y_enviar_mapa_inameh(forzar=forzar)
    slug = canal_sam_at or SAM_AT_CHANNEL_ENV
    enviados_sam_web = await _verificar_sam_at_por_web_publica(slug) if slug else 0
    datos_glob = await _cargar_hashes_mapas_enviados_global()

    return {
        "ok": True,
        "inameh_web": res_inameh,
        "sam_at_web_enviados": enviados_sam_web,
        "sam_at_channel_configurado": slug or "(usando búsqueda automática en diálogos Telethon)",
        "telethon_configurado": bool(os.getenv("TG_API_ID") and os.getenv("TG_API_HASH") and os.getenv("TG_STRING_SESSION")),
        "ultimo_origen_registrado": datos_glob["sam"].get("ultimo_origen", "N/D"),
        "ultimo_envio_utc": datos_glob["sam"].get("ultimo_envio_utc", "N/D"),
    }

if __name__ == "__main__":
    import uvicorn
    os.chdir(os.path.dirname(os.path.abspath(__file__)))
    uvicorn.run("app:app", host="127.0.0.1", port=8000, reload=True)
