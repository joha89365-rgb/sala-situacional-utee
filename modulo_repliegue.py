import asyncio
import json
import math
import os
import time
import urllib.request
from pathlib import Path
from typing import List, Dict, Any, Optional
from fastapi import APIRouter, HTTPException, Header
from fastapi.responses import Response
from pydantic import BaseModel

router_repliegue = APIRouter(prefix="/api/repliegue", tags=["Repliegue Táctico UTEE"])

# ==============================================================================
# CONFIGURACIÓN DE SEGURIDAD Y BOT DEDICADO (MODIFICAR CON TUS CREDENCIALES)
# ==============================================================================
REPLIEGUE_BOT_TOKEN = os.getenv("REPLIEGUE_BOT_TOKEN", "9088658719:AAEQ85po7FY2pbw226VB2u5c4-xpeReFS_4")
CLAVE_CREADOR = os.getenv("UTEE_CLAVE_CREADOR", "UTEE-CREADOR-2026")
CLAVE_COMANDANTE = os.getenv("UTEE_CLAVE_COMANDANTE", "UTEE-CMDTE-2026")

RADIO_PUNTO_SEGURO_M = 25.0
INTERVALO_POLLING_SEG = 4

BASE_DIR = Path(__file__).resolve().parent
ARCHIVO_NOMINA = BASE_DIR / "repliegue_nomina.json"
ARCHIVO_ESTADO = BASE_DIR / "repliegue_estado.json"
ARCHIVO_JS = BASE_DIR / "repliegue_tactico.js"

_tarea_bot: Optional[asyncio.Task] = None


# ==============================================================================
# PERSISTENCIA AISLADA (NÓMINA DESDE EL N° 1 Y ESTADO TÁCTICO)
# ==============================================================================
import unicodedata
from datetime import datetime, timezone, timedelta
from fastapi import Request


def cargar_nomina() -> Dict[str, Any]:
    if ARCHIVO_NOMINA.exists():
        try:
            return json.loads(ARCHIVO_NOMINA.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"vinculacion_abierta": False, "last_update_id": 0, "personal": []}


def guardar_nomina(data: Dict[str, Any]) -> None:
    data["personal"] = sorted(data.get("personal", []), key=lambda x: int(x["numero"]))
    ARCHIVO_NOMINA.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def cargar_estado() -> Dict[str, Any]:
    if ARCHIVO_ESTADO.exists():
        try:
            return json.loads(ARCHIVO_ESTADO.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {
        "activo": False,
        "inicio_ts": None,
        "punto_encuentro": None,
        "posiciones": {}
    }


def guardar_estado(data: Dict[str, Any]) -> None:
    ARCHIVO_ESTADO.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def limpiar_cedula(valor: str) -> str:
    return "".join(c for c in str(valor) if c.isdigit())


def calcular_distancia_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return r * (2 * math.atan2(math.sqrt(a), math.sqrt(1 - a)))


# ==============================================================================
# COMUNICACIÓN CON TELEGRAM EN "MODO DORMIDO" (CERO CONSUMO EN REPOSO)
# ==============================================================================
def _bot_configurado() -> bool:
    return bool(REPLIEGUE_BOT_TOKEN and not REPLIEGUE_BOT_TOKEN.startswith("PEGAR_AQUI"))


def _tg_request_sync(metodo: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    if not _bot_configurado():
        return {"ok": False, "error": "Token pendiente"}
    url = f"https://api.telegram.org/bot{REPLIEGUE_BOT_TOKEN}/{metodo}"
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        return {"ok": False, "error": str(e)}


async def tg_api(metodo: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    return await asyncio.to_thread(_tg_request_sync, metodo, payload)


async def procesar_update_telegram(upd: Dict[str, Any]) -> None:
    nomina = cargar_nomina()
    estado = cargar_estado()

    es_edicion = "edited_message" in upd
    msg = upd.get("edited_message") or upd.get("message")
    if not msg:
        return

    chat_id = msg.get("chat", {}).get("id")
    if not chat_id:
        return

    texto = (msg.get("text") or "").strip()

    if texto.startswith("/start") or texto.startswith("/vincular"):
        if not nomina.get("vinculacion_abierta"):
            await tg_api("sendMessage", {
                "chat_id": chat_id,
                "text": "🔒 Canal hermético UTEE. El registro de vinculación se encuentra cerrado."
            })
            return

        partes = texto.split()
        if len(partes) < 3:
            await tg_api("sendMessage", {
                "chat_id": chat_id,
                "text": "📋 Para corroborar su registro oficial envíe:\n/vincular NUMERO_LISTA CEDULA\n\nEjemplo:\n/vincular 1 18456789"
            })
            return

        try:
            num_buscado = int(partes[1].lstrip("#"))
        except ValueError:
            await tg_api("sendMessage", {"chat_id": chat_id, "text": "⚠️ El número de lista debe ser numérico."})
            return

        ced_buscada = limpiar_cedula("".join(partes[2:]))
        encontrado = None
        for p in nomina["personal"]:
            if int(p["numero"]) == num_buscado and limpiar_cedula(p["cedula"]) == ced_buscada:
                encontrado = p
                break

        if not encontrado:
            await tg_api("sendMessage", {
                "chat_id": chat_id,
                "text": "⛔ Datos no coinciden con la nómina oficial autorizada."
            })
            return

        if encontrado.get("chat_id") and encontrado["chat_id"] != chat_id:
            await tg_api("sendMessage", {
                "chat_id": chat_id,
                "text": "⚠️ Este número de lista ya fue vinculado. Solo la creadora del sistema puede reiniciarlo."
            })
            return

        encontrado["chat_id"] = chat_id
        guardar_nomina(nomina)
        await tg_api("sendMessage", {
            "chat_id": chat_id,
            "text": f"✅ VINCULACIÓN CONFIRMADA\nUnidad: #{encontrado['numero']} · {encontrado['nombre']}\nGrupo: {encontrado.get('cuadrilla', 'Operativo')}\n\nEste canal permanecerá en reposo hasta una orden de repliegue."
        })
        return

    if "location" in msg and estado.get("activo") and estado.get("punto_encuentro"):
        rescatista = next((p for p in nomina["personal"] if p.get("chat_id") == chat_id), None)
        if not rescatista:
            return

        loc = msg["location"]
        lat, lng = float(loc["latitude"]), float(loc["longitude"])
        pe = estado["punto_encuentro"]
        dist = round(calcular_distancia_m(lat, lng, pe["lat"], pe["lng"]), 1)

        clave = str(rescatista["numero"])
        actual = estado["posiciones"].get(clave, {"ruta": []})
        ruta = actual.get("ruta", [])

        if not ruta or calcular_distancia_m(ruta[-1][0], ruta[-1][1], lat, lng) >= 3.0:
            ruta.append([lat, lng])

        es_tiempo_real = es_edicion or ("live_period" in loc)
        en_seguro = dist <= RADIO_PUNTO_SEGURO_M

        estado["posiciones"][clave] = {
            "numero": rescatista["numero"],
            "nombre": rescatista["nombre"],
            "cuadrilla": rescatista.get("cuadrilla", ""),
            "lat": lat,
            "lng": lng,
            "distancia_m": dist,
            "estado": "seguro" if en_seguro else "en_ruta",
            "modo": "Tiempo real" if es_tiempo_real else "Pulso ahorro",
            "ts": int(time.time()),
            "ruta": ruta[-250:]
        }
        guardar_estado(estado)

        if not es_edicion and not ("live_period" in loc):
            texto_acuse = (
                "🟢 LLEGADA CONFIRMADA AL PUNTO DE ENCUENTRO."
                if en_seguro
                else f"📡 Posición registrada en Sala. Distancia al Punto de Encuentro: {int(dist)} m."
            )
            await tg_api("sendMessage", {"chat_id": chat_id, "text": texto_acuse})


async def _ciclo_escucha_telegram() -> None:
    if _bot_configurado():
        await tg_api("deleteWebhook", {"drop_pending_updates": False})

    while True:
        nomina = cargar_nomina()
        estado = cargar_estado()
        if not nomina.get("vinculacion_abierta") and not estado.get("activo"):
            break

        if _bot_configurado():
            offset = int(nomina.get("last_update_id", 0)) + 1
            res = await tg_api("getUpdates", {
                "offset": offset,
                "timeout": 2,
                "allowed_updates": ["message", "edited_message"]
            })
            if res.get("ok") and res.get("result"):
                max_id = nomina.get("last_update_id", 0)
                for upd in res["result"]:
                    uid = upd.get("update_id", 0)
                    if uid > max_id:
                        max_id = uid
                    await procesar_update_telegram(upd)
                nomina_act = cargar_nomina()
                nomina_act["last_update_id"] = max_id
                guardar_nomina(nomina_act)

        await asyncio.sleep(INTERVALO_POLLING_SEG)


def despertar_bot_si_requerido() -> None:
    global _tarea_bot
    nomina = cargar_nomina()
    estado = cargar_estado()
    if nomina.get("vinculacion_abierta") or estado.get("activo"):
        if _tarea_bot is None or _tarea_bot.done():
            _tarea_bot = asyncio.create_task(_ciclo_escucha_telegram())


# ==============================================================================
# USUARIOS, ROLES, GEOVALLA TERRITORIAL REDI Y BITÁCORA MULTIDISPOSITIVO
# ==============================================================================
ARCHIVO_BITACORA_SESIONES = BASE_DIR / "bitacora_sesiones.json"
ARCHIVO_GEO_VE = BASE_DIR / "venezuela_geo.json"
_CACHE_GEO_VE: Optional[Dict[str, Any]] = None

USUARIOS_SISTEMA: Dict[str, Dict[str, str]] = {
    "creadora": {
        "clave": CLAVE_CREADOR,
        "rol": "creador",
        "redi": "NIVEL CENTRAL",
        "etiqueta": "Creadora del Sistema • Control Total"
    },
    "comandante": {
        "clave": CLAVE_COMANDANTE,
        "rol": "comandante",
        "redi": "NIVEL CENTRAL",
        "etiqueta": "Nivel Central • Comandante"
    },
    "segundo_comandante": {
        "clave": os.getenv("UTEE_CLAVE_2CMDTE", "UTEE-2CMDTE-2026"),
        "rol": "segundo_comandante",
        "redi": "NIVEL CENTRAL",
        "etiqueta": "Nivel Central • Segundo Comandante (Solo Lectura)"
    },
    "sala_situacional": {
        "clave": os.getenv("UTEE_CLAVE_SALA", "UTEE-SALA-2026"),
        "rol": "sala_situacional",
        "redi": "NIVEL CENTRAL",
        "etiqueta": "Sala Situacional • Guardia"
    },
    "redi_capital": {
        "clave": os.getenv("UTEE_CLAVE_REDI_CAPITAL", "UTEE-CAPITAL-2026"),
        "rol": "redi",
        "redi": "REDI Capital",
        "etiqueta": "Operador • REDI Capital"
    },
    "redi_central": {
        "clave": os.getenv("UTEE_CLAVE_REDI_CENTRAL", "UTEE-CENTRAL-2026"),
        "rol": "redi",
        "redi": "REDI Central",
        "etiqueta": "Operador • REDI Central"
    },
    "redi_llanos": {
        "clave": os.getenv("UTEE_CLAVE_REDI_LLANOS", "UTEE-LLANOS-2026"),
        "rol": "redi",
        "redi": "REDI Los Llanos",
        "etiqueta": "Operador • REDI Los Llanos"
    },
    "redi_occidental": {
        "clave": os.getenv("UTEE_CLAVE_REDI_OCCIDENTAL", "UTEE-OCCIDENTAL-2026"),
        "rol": "redi",
        "redi": "REDI Occidental",
        "etiqueta": "Operador • REDI Occidental"
    },
    "redi_andes": {
        "clave": os.getenv("UTEE_CLAVE_REDI_ANDES", "UTEE-ANDES-2026"),
        "rol": "redi",
        "redi": "REDI Los Andes",
        "etiqueta": "Operador • REDI Los Andes"
    },
    "redi_oriental": {
        "clave": os.getenv("UTEE_CLAVE_REDI_ORIENTAL", "UTEE-ORIENTAL-2026"),
        "rol": "redi",
        "redi": "REDI Oriental",
        "etiqueta": "Operador • REDI Oriental"
    },
    "redi_guayana": {
        "clave": os.getenv("UTEE_CLAVE_REDI_GUAYANA", "UTEE-GUAYANA-2026"),
        "rol": "redi",
        "redi": "REDI Guayana",
        "etiqueta": "Operador • REDI Guayana"
    },
    "redi_maritima": {
        "clave": os.getenv("UTEE_CLAVE_REDI_MARITIMA", "UTEE-MARITIMA-2026"),
        "rol": "redi",
        "redi": "REDI Marítima e Insular",
        "etiqueta": "Operador • REDI Marítima e Insular"
    }
}

ESTADOS_POR_REDI_NORM: Dict[str, List[str]] = {
    "REDI Capital": ["distrito capital", "capital", "miranda", "la guaira", "vargas"],
    "REDI Central": ["aragua", "carabobo", "yaracuy"],
    "REDI Los Llanos": ["apure", "barinas", "cojedes", "guarico", "portuguesa"],
    "REDI Occidental": ["falcon", "lara", "zulia"],
    "REDI Los Andes": ["merida", "tachira", "trujillo"],
    "REDI Oriental": ["anzoategui", "monagas", "sucre"],
    "REDI Guayana": ["amazonas", "bolivar", "delta amacuro", "esequiba", "esequibo"],
    "REDI Marítima e Insular": ["nueva esparta", "dependencias federales"]
}

CAJAS_TERRITORIO_REDI: Dict[str, List[tuple]] = {
    "REDI Capital": [(9.88, 10.72, -67.22, -65.40)],
    "REDI Central": [(9.75, 10.68, -69.25, -66.95)],
    "REDI Los Llanos": [(6.05, 10.15, -71.25, -65.10)],
    "REDI Occidental": [(8.35, 12.28, -73.40, -68.20)],
    "REDI Los Andes": [(7.30, 9.85, -72.55, -70.00)],
    "REDI Oriental": [(8.15, 10.85, -65.75, -61.80)],
    "REDI Guayana": [(0.60, 10.05, -68.00, -58.10)],
    "REDI Marítima e Insular": [
        (10.70, 11.25, -64.50, -63.65),
        (11.65, 12.10, -67.05, -66.00),
        (10.85, 11.05, -65.45, -65.15),
        (11.75, 11.95, -64.75, -64.50),
        (11.30, 11.45, -63.20, -63.00),
        (15.60, 15.75, -63.70, -63.55)
    ]
}


def _norm_txt(s: str) -> str:
    nfkd = unicodedata.normalize("NFD", str(s or ""))
    return "".join(c for c in nfkd if not unicodedata.combining(c)).lower().strip()


def _normalizar_usuario(u: Optional[str]) -> str:
    base = (u or "").strip().lower().replace(" ", "_")
    if base == "sala_central":
        return "sala_situacional"
    return base


def _autenticar_headers(usr: Optional[str], clv: Optional[str]) -> Optional[Dict[str, str]]:
    k = _normalizar_usuario(usr)
    cuenta = USUARIOS_SISTEMA.get(k)
    if cuenta and clv == cuenta["clave"]:
        return {"usuario": k, **cuenta}
    return None


def _cargar_geojson_ve() -> Optional[Dict[str, Any]]:
    global _CACHE_GEO_VE
    if _CACHE_GEO_VE is not None:
        return _CACHE_GEO_VE
    if ARCHIVO_GEO_VE.exists():
        try:
            _CACHE_GEO_VE = json.loads(ARCHIVO_GEO_VE.read_text(encoding="utf-8"))
            return _CACHE_GEO_VE
        except Exception:
            return None
    return None


def _punto_en_anillo_o_borde(lng: float, lat: float, anillo: List[Any], margen_grados: float = 0.20) -> bool:
    dentro = False
    n = len(anillo)
    if n < 3:
        return False
    m2 = margen_grados * margen_grados
    j = n - 1
    for i in range(n):
        xi, yi = float(anillo[i][0]), float(anillo[i][1])
        xj, yj = float(anillo[j][0]), float(anillo[j][1])
        if ((xi - lng) ** 2 + (yi - lat) ** 2) <= m2:
            return True
        if ((yi > lat) != (yj > lat)) and (lng < (xj - xi) * (lat - yi) / ((yj - yi) or 1e-12) + xi):
            dentro = not dentro
        j = i
    return dentro


def verificar_ubicacion_en_redi(redi_objetivo: str, lat: float, lng: float) -> bool:
    for (lat_min, lat_max, lon_min, lon_max) in CAJAS_TERRITORIO_REDI.get(redi_objetivo, []):
        if redi_objetivo == "REDI Marítima e Insular":
            if lat_min <= lat <= lat_max and lon_min <= lng <= lon_max:
                return True

    claves_est = ESTADOS_POR_REDI_NORM.get(redi_objetivo, [])
    geo = _cargar_geojson_ve()
    if geo and isinstance(geo.get("features"), list):
        reviso_poligonos = False
        for feat in geo["features"]:
            props = feat.get("properties") or {}
            candidatos = [
                props.get("NAME_1"), props.get("estado"), props.get("ESTADO"),
                props.get("name"), props.get("nombre"), props.get("NOMBRE"), props.get("shapeName")
            ]
            nombre_est = _norm_txt(" ".join(str(x) for x in candidatos if x))
            if not nombre_est:
                nombre_est = _norm_txt(" ".join(str(v) for v in props.values() if isinstance(v, str)))
            if not any(est in nombre_est for est in claves_est):
                continue

            geom = feat.get("geometry") or {}
            gtype = geom.get("type")
            coords = geom.get("coordinates") or []
            poligonos = [coords] if gtype == "Polygon" else (coords if gtype == "MultiPolygon" else [])
            for poly in poligonos:
                if poly and len(poly[0]) >= 3:
                    reviso_poligonos = True
                    if _punto_en_anillo_o_borde(lng, lat, poly[0], margen_grados=0.20):
                        return True
        if reviso_poligonos:
            return False

    for (lat_min, lat_max, lon_min, lon_max) in CAJAS_TERRITORIO_REDI.get(redi_objetivo, []):
        if lat_min <= lat <= lat_max and lon_min <= lng <= lon_max:
            return True
    return False


# ==============================================================================
# MODELOS Y ENDPOINTS DEL MÓDULO
# ==============================================================================
class ItemPersonal(BaseModel):
    numero: int
    nombre: str
    cedula: str
    cuadrilla: str = "Rescate"


class OrdenRepliegue(BaseModel):
    lat: float
    lng: float
    precision_m: float = 15.0


class SolicitudLoginUTEE(BaseModel):
    usuario: str
    password: str
    jerarquia: str
    nombres: str
    apellidos: str
    cedula: str
    dispositivo_id: str = ""
    lat: Optional[float] = None
    lng: Optional[float] = None
    precision_gps_m: Optional[float] = None


def verificar_creador(clave: Optional[str]) -> None:
    if clave != CLAVE_CREADOR:
        raise HTTPException(status_code=403, detail="Acceso reservado exclusivamente a la Creadora del sistema.")


def verificar_comandante(clave: Optional[str]) -> None:
    if clave not in (CLAVE_COMANDANTE, CLAVE_CREADOR):
        raise HTTPException(status_code=403, detail="Orden reservada exclusivamente al Comandante.")


@router_repliegue.get("/script.js")
async def servir_script_frontend():
    if not ARCHIVO_JS.exists():
        return Response("console.warn('repliegue_tactico.js no encontrado');", media_type="application/javascript")
    return Response(ARCHIVO_JS.read_text(encoding="utf-8"), media_type="application/javascript")


@router_repliegue.get("/estado")
async def obtener_estado_mapa(
    x_usuario_utee: Optional[str] = Header(default=None),
    x_clave_utee: Optional[str] = Header(default=None)
):
    despertar_bot_si_requerido()
    nomina = cargar_nomina()
    estado = cargar_estado()
    sesion = _autenticar_headers(x_usuario_utee, x_clave_utee)

    # Reserva operacional estricta: solo Creadora, Comandante y Segundo Comandante reciben telemetría de repliegue
    autorizado_ver_repliegue = bool(sesion and sesion["rol"] in ("creador", "comandante", "segundo_comandante"))
    if not autorizado_ver_repliegue:
        return {
            "activo": False,
            "repliegue_activo_reserva": bool(estado["activo"]),
            "inicio_ts": None,
            "punto_encuentro": None,
            "vinculacion_abierta": False,
            "bot_listo": _bot_configurado(),
            "personal": []
        }

    ahora = int(time.time())
    pase_lista = []
    for p in nomina["personal"]:
        clave = str(p["numero"])
        pos = estado["posiciones"].get(clave)
        pase_lista.append({
            "numero": p["numero"],
            "nombre": p["nombre"],
            "cuadrilla": p.get("cuadrilla", ""),
            "vinculado": bool(p.get("chat_id")),
            "reporte": pos,
            "segundos_sin_senal": (ahora - pos["ts"]) if pos else None
        })

    return {
        "activo": estado["activo"],
        "repliegue_activo_reserva": bool(estado["activo"]),
        "inicio_ts": estado["inicio_ts"],
        "punto_encuentro": estado["punto_encuentro"],
        "vinculacion_abierta": nomina["vinculacion_abierta"],
        "bot_listo": _bot_configurado(),
        "personal": pase_lista
    }


@router_repliegue.get("/nomina")
async def ver_nomina_completa(x_clave_creador: Optional[str] = Header(default=None)):
    verificar_creador(x_clave_creador)
    return cargar_nomina()


@router_repliegue.post("/nomina/agregar")
async def agregar_o_actualizar_personal(item: ItemPersonal, x_clave_creador: Optional[str] = Header(default=None)):
    verificar_creador(x_clave_creador)
    if item.numero < 1:
        raise HTTPException(status_code=400, detail="La numeración debe iniciar desde 1.")
    nomina = cargar_nomina()
    existente = next((p for p in nomina["personal"] if int(p["numero"]) == item.numero), None)
    if existente:
        existente["nombre"] = item.nombre.strip()
        existente["cedula"] = limpiar_cedula(item.cedula)
        existente["cuadrilla"] = item.cuadrilla.strip()
    else:
        nomina["personal"].append({
            "numero": item.numero,
            "nombre": item.nombre.strip(),
            "cedula": limpiar_cedula(item.cedula),
            "cuadrilla": item.cuadrilla.strip(),
            "chat_id": None
        })
    guardar_nomina(nomina)
    return {"ok": True, "total": len(nomina["personal"])}


@router_repliegue.post("/nomina/reset-vinculo/{numero}")
async def reiniciar_vinculo_telegram(numero: int, x_clave_creador: Optional[str] = Header(default=None)):
    verificar_creador(x_clave_creador)
    nomina = cargar_nomina()
    for p in nomina["personal"]:
        if int(p["numero"]) == numero:
            p["chat_id"] = None
    guardar_nomina(nomina)
    return {"ok": True}


@router_repliegue.delete("/nomina/{numero}")
async def eliminar_de_nomina(numero: int, x_clave_creador: Optional[str] = Header(default=None)):
    verificar_creador(x_clave_creador)
    nomina = cargar_nomina()
    nomina["personal"] = [p for p in nomina["personal"] if int(p["numero"]) != numero]
    guardar_nomina(nomina)
    return {"ok": True}


@router_repliegue.post("/nomina/vinculacion/{abrir}")
async def cambiar_candado_vinculacion(abrir: int, x_clave_creador: Optional[str] = Header(default=None)):
    verificar_creador(x_clave_creador)
    nomina = cargar_nomina()
    nomina["vinculacion_abierta"] = bool(abrir == 1)
    guardar_nomina(nomina)
    despertar_bot_si_requerido()
    return {"ok": True, "vinculacion_abierta": nomina["vinculacion_abierta"]}


import urllib.error

REPLIEGUE_BOT_TOKEN = (REPLIEGUE_BOT_TOKEN or "").strip().strip('"').strip("'")


def _tg_request_sync(metodo: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    if not _bot_configurado():
        return {"ok": False, "error": "Token REPLIEGUE_BOT_TOKEN pendiente"}
    url = f"https://api.telegram.org/bot{REPLIEGUE_BOT_TOKEN}/{metodo}"
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detalle = str(e)
        try:
            raw_err = e.read().decode("utf-8", errors="ignore")
            data_err = json.loads(raw_err)
            detalle = data_err.get("description") or raw_err or str(e)
        except Exception:
            pass
        print(f"[REPLIEGUE TG ERROR {metodo}] HTTP {e.code}: {detalle}")
        return {"ok": False, "error_code": e.code, "error": detalle}
    except Exception as e:
        print(f"[REPLIEGUE TG EXCEPCION {metodo}] {e}")
        return {"ok": False, "error": str(e)}


@router_repliegue.get("/diagnostico-bot")
async def diagnostico_bot_repliegue():
    info_me = await tg_api("getMe", {}) if _bot_configurado() else {"ok": False, "error": "Sin token"}
    bot_data = info_me.get("result") or {}
    nomina = cargar_nomina()
    vinculados = [
        {
            "numero": p.get("numero"),
            "nombre": p.get("nombre"),
            "chat_id": p.get("chat_id"),
            "tipo_chat": (
                "GRUPO (no soporta botón GPS; re-vincular en chat privado)"
                if str(p.get("chat_id", "")).startswith("-")
                else "PRIVADO OK"
            ),
        }
        for p in nomina.get("personal", [])
        if p.get("chat_id")
    ]
    return {
        "bot_conectado": bool(info_me.get("ok")),
        "bot_username": f"@{bot_data.get('username')}" if bot_data.get("username") else None,
        "bot_nombre": bot_data.get("first_name"),
        "error_telegram": None if info_me.get("ok") else info_me.get("error"),
        "vinculacion_abierta": bool(nomina.get("vinculacion_abierta")),
        "total_vinculados": len(vinculados),
        "efectivos_vinculados": vinculados,
    }


@router_repliegue.post("/activar")
async def activar_orden_repliegue(orden: OrdenRepliegue, x_clave_comandante: Optional[str] = Header(default=None)):
    verificar_comandante(x_clave_comandante)
    estado = {
        "activo": True,
        "inicio_ts": int(time.time()),
        "punto_encuentro": {
            "lat": orden.lat,
            "lng": orden.lng,
            "precision_m": round(orden.precision_m, 1)
        },
        "posiciones": {}
    }
    guardar_estado(estado)
    despertar_bot_si_requerido()

    nomina = cargar_nomina()
    con_cid = [p for p in nomina.get("personal", []) if p.get("chat_id")]
    enviados = 0
    errores = []

    if _bot_configurado():
        teclado_gps = {
            "keyboard": [[{"text": "📍 REPORTAR POSICIÓN (PULSO GPS)", "request_location": True}]],
            "resize_keyboard": True,
            "is_persistent": True,
            "one_time_keyboard": False
        }
        for p in con_cid:
            cid = p.get("chat_id")
            es_privado = str(cid).lstrip("-").isdigit() and not str(cid).startswith("-")
            texto_alerta = (
                f"🚨 ORDEN DE REPLIEGUE INMEDIATO — UTEE\n"
                f"Unidad: #{p['numero']} · {p['nombre']}\n\n"
                f"Diríjase de inmediato al Punto de Encuentro fijado por el Comandante.\n"
                f"📍 Coordenadas PE: {orden.lat:.5f}, {orden.lng:.5f}\n"
                f"🗺️ Google Maps: https://www.google.com/maps?q={orden.lat},{orden.lng}\n\n"
                f"• Batería baja: pulse el botón '📍 REPORTAR POSICIÓN (PULSO GPS)' abajo.\n"
                f"• Ruta continua: toque el clip (📎) → Ubicación → Tiempo real."
            )
            payload_msg: Dict[str, Any] = {"chat_id": cid, "text": texto_alerta}
            if es_privado:
                payload_msg["reply_markup"] = teclado_gps

            r_msg = await tg_api("sendMessage", payload_msg)
            if not r_msg.get("ok") and "reply_markup" in payload_msg:
                r_msg = await tg_api("sendMessage", {"chat_id": cid, "text": texto_alerta})

            if r_msg.get("ok"):
                await tg_api("sendLocation", {
                    "chat_id": cid,
                    "latitude": orden.lat,
                    "longitude": orden.lng
                })
                enviados += 1
            else:
                errores.append(f"#{p['numero']}: {r_msg.get('error', 'Error desconocido')}")

    if con_cid and enviados == 0 and errores:
        estado["activo"] = False
        guardar_estado(estado)
        raise HTTPException(
            status_code=502,
            detail=f"Telegram rechazó la alerta ({'; '.join(errores[:2])}). Revise /api/repliegue/diagnostico-bot."
        )

    return {"ok": True, "alertados_telegram": enviados, "errores": errores}


@router_repliegue.post("/finalizar")
async def finalizar_orden_repliegue(x_clave_comandante: Optional[str] = Header(default=None)):
    verificar_comandante(x_clave_comandante)
    estado = cargar_estado()
    estado["activo"] = False
    guardar_estado(estado)

    nomina = cargar_nomina()
    if _bot_configurado():
        for p in nomina["personal"]:
            cid = p.get("chat_id")
            if cid:
                await tg_api("sendMessage", {
                    "chat_id": cid,
                    "text": "✅ REPLIEGUE FINALIZADO POR EL COMANDANTE — Puede detener el envío de ubicación.",
                    "reply_markup": {"remove_keyboard": True}
                })

    return {"ok": True}


def cargar_bitacora_sesiones() -> List[Dict[str, Any]]:
    if ARCHIVO_BITACORA_SESIONES.exists():
        try:
            datos = json.loads(ARCHIVO_BITACORA_SESIONES.read_text(encoding="utf-8"))
            if isinstance(datos, list):
                return datos
        except Exception:
            pass
    return []


def guardar_bitacora_sesiones(lista: List[Dict[str, Any]]) -> None:
    ARCHIVO_BITACORA_SESIONES.write_text(
        json.dumps(lista[:600], ensure_ascii=False, indent=2),
        encoding="utf-8"
    )


def describir_dispositivo_ua(ua: str) -> str:
    u = (ua or "").lower()
    if "android" in u:
        so = "Móvil Android"
    elif "iphone" in u:
        so = "iPhone (iOS)"
    elif "ipad" in u:
        so = "iPad"
    elif "windows" in u:
        so = "PC Windows"
    elif "macintosh" in u or "mac os" in u:
        so = "Mac"
    elif "linux" in u:
        so = "Linux"
    else:
        so = "Equipo"

    if "edg/" in u:
        nav = "Edge"
    elif "opr/" in u or "opera" in u:
        nav = "Opera"
    elif "chrome/" in u:
        nav = "Chrome"
    elif "firefox/" in u:
        nav = "Firefox"
    elif "safari/" in u:
        nav = "Safari"
    else:
        nav = "Navegador"
    return f"{so} • {nav}"


@router_repliegue.post("/sesiones/login")
async def iniciar_sesion_utee(datos: SolicitudLoginUTEE, request: Request):
    usr_key = _normalizar_usuario(datos.usuario)
    cuenta = USUARIOS_SISTEMA.get(usr_key)
    if not cuenta or datos.password != cuenta["clave"]:
        raise HTTPException(status_code=401, detail="Usuario o contraseña incorrectos.")

    nombres = datos.nombres.strip()
    apellidos = datos.apellidos.strip()
    jerarquia = datos.jerarquia.strip()
    cedula = limpiar_cedula(datos.cedula)
    if not nombres or not apellidos or not jerarquia or not cedula:
        raise HTTPException(
            status_code=400,
            detail="Complete grado/jerarquía, nombres, apellidos y cédula del responsable."
        )

    tz_ve = timezone(timedelta(hours=-4))
    fecha_hora_ve = datetime.now(tz_ve).strftime("%d/%m/%Y %H:%M:%S")
    xff = request.headers.get("x-forwarded-for", "")
    ip_cliente = xff.split(",")[0].strip() if xff else (request.client.host if request.client else "Local")
    equipo = describir_dispositivo_ua(request.headers.get("user-agent", ""))
    disp_tag = datos.dispositivo_id.strip()[:18] or "DISP"

    # Validación territorial estricta para cuentas REDI (evita acceso cruzado y fuga de información)
    if cuenta["rol"] == "redi":
        if datos.lat is None or datos.lng is None:
            bitacora = cargar_bitacora_sesiones()
            bitacora.insert(0, {
                "usuario": usr_key,
                "rol": cuenta["rol"],
                "rol_etiqueta": f"⛔ BLOQUEADO SIN GPS • {cuenta['redi']}",
                "redi": cuenta["redi"],
                "jerarquia": jerarquia,
                "nombres": nombres,
                "apellidos": apellidos,
                "cedula": cedula,
                "fechaHora": fecha_hora_ve,
                "dispositivo": f"{equipo} • IP {ip_cliente} • [{disp_tag}]"
            })
            guardar_bitacora_sesiones(bitacora)
            raise HTTPException(
                status_code=403,
                detail=f"Seguridad territorial: Active y permita la ubicación GPS para comprobar que se encuentra en {cuenta['redi']}."
            )

        en_territorio = verificar_ubicacion_en_redi(cuenta["redi"], float(datos.lat), float(datos.lng))
        if not en_territorio:
            bitacora = cargar_bitacora_sesiones()
            bitacora.insert(0, {
                "usuario": usr_key,
                "rol": cuenta["rol"],
                "rol_etiqueta": f"⛔ BLOQUEADO FUERA DE TERRITORIO • {cuenta['redi']}",
                "redi": cuenta["redi"],
                "jerarquia": jerarquia,
                "nombres": nombres,
                "apellidos": apellidos,
                "cedula": cedula,
                "fechaHora": fecha_hora_ve,
                "dispositivo": f"{equipo} • IP {ip_cliente} • GPS ({datos.lat:.4f}, {datos.lng:.4f}) • [{disp_tag}]"
            })
            guardar_bitacora_sesiones(bitacora)
            raise HTTPException(
                status_code=403,
                detail=f"Acceso bloqueado para evitar fuga de información: Su ubicación física actual no pertenece a {cuenta['redi']}. Intento registrado en bitácora."
            )

    coord_txt = f" • GPS ({datos.lat:.4f}, {datos.lng:.4f})" if (datos.lat is not None and datos.lng is not None) else ""
    registro = {
        "usuario": usr_key,
        "rol": cuenta["rol"],
        "rol_etiqueta": cuenta["etiqueta"],
        "redi": cuenta["redi"],
        "jerarquia": jerarquia,
        "nombres": nombres,
        "apellidos": apellidos,
        "cedula": cedula,
        "fechaHora": fecha_hora_ve,
        "dispositivo": f"{equipo} • IP {ip_cliente}{coord_txt} • [{disp_tag}]"
    }

    bitacora = cargar_bitacora_sesiones()
    bitacora.insert(0, registro)
    guardar_bitacora_sesiones(bitacora)

    return {
        "ok": True,
        "perfil": {
            "usuario": usr_key,
            "rol": cuenta["rol"],
            "redi": cuenta["redi"],
            "etiqueta": cuenta["etiqueta"],
            "jerarquia": jerarquia,
            "nombres": nombres,
            "apellidos": apellidos,
            "cedula": cedula,
            "esDisenador": cuenta["rol"] == "creador"
        }
    }


@router_repliegue.get("/sesiones/bitacora")
async def obtener_bitacora_sesiones(
    x_usuario_utee: Optional[str] = Header(default=None),
    x_clave_utee: Optional[str] = Header(default=None)
):
    sesion = _autenticar_headers(x_usuario_utee, x_clave_utee)
    if not sesion or sesion["rol"] not in ("creador", "comandante"):
        raise HTTPException(status_code=403, detail="Bitácora reservada únicamente para Comandante y Creadora.")
    return {"ok": True, "registros": cargar_bitacora_sesiones()}
    # ==============================================================================
# COMPENDIO HISTÓRICO PERMANENTE DE EVENTOS POR DÍA (DESDE INICIO DEL PROYECTO)
# ==============================================================================
import re
import urllib.parse

FECHA_INICIO_PROYECTO = "2026-11-01"  # Puedes ajustar esta fecha si iniciaste otro día
ARCHIVO_COMPENDIO_EVENTOS = BASE_DIR / "bitacora_compendio_utee.json"

_PAISES_EXTERIOR_RE = re.compile(
    r"\b(colombia|trinidad|tobago|brazil|brasil|guyana|aruba|curacao|curaçao|bonaire|"
    r"grenada|puerto\s+rico|dominican|haiti|jamaica|cuba|panama|panamá|costa\s+rica|"
    r"nicaragua|honduras|salvador|guatemala|mexico|méxico|ecuador|peru|perú|chile|"
    r"argentina|bolivia|alaska|california|texas|hawaii|japan|japón|russia|rusia|"
    r"indonesia|philippines|filipinas|taiwan|taiwán|tonga|fiji|vanuatu|zealand|"
    r"iceland|greece|turkey|iran|china|india|italy|italia)\b",
    re.IGNORECASE
)
_PRUEBA_RE = re.compile(
    r"\b(evento\s+de\s+prueba|simulacro\s+de\s+prueba|test\s+manual|ficticio|borrador\s+prueba|asdf)\b",
    re.IGNORECASE
)
_DIRS_CARDINALES = {
    "NNE": "NNE", "ENE": "ENE", "ESE": "ESE", "SSE": "SSE",
    "SSW": "SSO", "WSW": "OSO", "WNW": "ONO", "NNW": "NNO",
    "NE": "NE", "SE": "SE", "SW": "SO", "NW": "NO",
    "N": "Norte", "S": "Sur", "E": "Este", "W": "Oeste"
}


def _traducir_ubicacion_evento(texto: str) -> str:
    s = str(texto or "Ubicación registrada").strip()

    def _reemp(m: re.Match) -> str:
        km = round(float(m.group(1)))
        d = m.group(2).upper()
        return f"{km} km al {_DIRS_CARDINALES.get(d, d)} de "

    s = re.sub(r"\b(\d+(?:\.\d+)?)\s*km\s+([NSEW]{1,3})\s+of\s+", _reemp, s, flags=re.IGNORECASE)
    s = re.sub(r"^Near the coast of\s+", "Cerca de la costa de ", s, flags=re.IGNORECASE)
    s = re.sub(r"^Off the coast of\s+", "Frente a la costa de ", s, flags=re.IGNORECASE)
    s = re.sub(r"\bregion\b", "región", s, flags=re.IGNORECASE)
    s = re.sub(r"\bIslands\b", "Islas", s, flags=re.IGNORECASE)
    return s


def _fecha_hora_ve_desde_ms(ts_ms: int) -> tuple:
    tz_ve = timezone(timedelta(hours=-4))
    dt = datetime.fromtimestamp(max(int(ts_ms), 0) / 1000.0, tz=tz_ve)
    return dt.strftime("%Y-%m-%d"), dt.strftime("%H:%M")


def _es_territorio_venezuela(lat: Optional[float], lon: Optional[float], texto: str) -> bool:
    t = str(texto or "")
    if re.search(r"\bvenezuela\b", t, re.IGNORECASE):
        return True
    if _PAISES_EXTERIOR_RE.search(t):
        return False
    if lat is not None and lon is not None and (0.6 <= lat <= 12.4) and (-73.4 <= lon <= -59.7):
        geo = _cargar_geojson_ve()
        if geo and isinstance(geo.get("features"), list):
            for feat in geo["features"]:
                geom = feat.get("geometry") or {}
                gtype = geom.get("type")
                coords = geom.get("coordinates") or []
                polys = [coords] if gtype == "Polygon" else (coords if gtype == "MultiPolygon" else [])
                for poly in polys:
                    if poly and len(poly[0]) >= 3 and _punto_en_anillo_o_borde(lon, lat, poly[0], margen_grados=0.08):
                        return True
    return False


def _cargar_compendio_disco() -> Dict[str, Any]:
    if ARCHIVO_COMPENDIO_EVENTOS.exists():
        try:
            d = json.loads(ARCHIVO_COMPENDIO_EVENTOS.read_text(encoding="utf-8"))
            if isinstance(d, dict) and isinstance(d.get("eventos"), list):
                return d
        except Exception:
            pass
    return {"fecha_inicio": FECHA_INICIO_PROYECTO, "ultima_sync_ts": 0, "eventos": []}


def _guardar_compendio_disco(eventos: List[Dict[str, Any]], sync_ts: Optional[int] = None) -> List[Dict[str, Any]]:
    limpios = []
    firmas = set()
    ordenados = sorted(eventos, key=lambda x: int(x.get("timestampMs") or 0), reverse=True)

    for ev in ordenados:
        tit = str(ev.get("titulo") or "").strip()
        ubi = str(ev.get("ubicacion") or "").strip()
        fnt = str(ev.get("fuente") or "Monitoreo Oficial").strip()
        if not tit or _PRUEBA_RE.search(f"{tit} {ubi} {fnt}"):
            continue
        if re.search(r"corte\s+(matutino|nocturno|programado)", tit, re.IGNORECASE):
            continue

        ts = int(ev.get("timestampMs") or int(time.time() * 1000))
        f_iso, h_ve = _fecha_hora_ve_desde_ms(ts)
        if f_iso < FECHA_INICIO_PROYECTO:
            continue

        coords_str = str(ev.get("coordenadas") or "").strip()
        m_c = re.search(r"(-?\d{1,2}\.\d+)\s*,\s*(-?\d{1,3}\.\d+)", coords_str)
        if m_c:
            lat_f, lon_f = float(m_c.group(1)), float(m_c.group(2))
            firma = f"{ev.get('categoria','')}|{round(lat_f*2)}|{round(lon_f*2)}|{ts // 600000}"
        else:
            firma = f"{_norm_txt(tit)[:36]}|{_norm_txt(ubi)[:24]}|{ts // 600000}"

        if firma in firmas:
            continue
        firmas.add(firma)

        limpios.append({
            "id": str(ev.get("id") or f"ev_{ts}_{len(limpios)}"),
            "nivel": str(ev.get("nivel") or "AMARILLA").upper(),
            "categoria": str(ev.get("categoria") or "SISMO").upper(),
            "magnitud": str(ev.get("magnitud") or "").strip(),
            "titulo": tit,
            "ubicacion": ubi,
            "ambito": "Nacional" if str(ev.get("ambito") or "").lower().startswith("nac") else "Internacional",
            "fuente": fnt,
            "coordenadas": coords_str,
            "timestampMs": ts,
            "fechaISO": f_iso,
            "hora": h_ve
        })

    actual = _cargar_compendio_disco()
    payload = {
        "fecha_inicio": FECHA_INICIO_PROYECTO,
        "ultima_sync_ts": sync_ts if sync_ts is not None else int(actual.get("ultima_sync_ts") or 0),
        "eventos": limpios[:3500]
    }
    ARCHIVO_COMPENDIO_EVENTOS.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload["eventos"]


def _http_get_json(url: str, timeout_s: int = 14) -> Optional[Dict[str, Any]]:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) UTEE-SalaSituacional/1.0"}
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None


def _reconstruir_catalogo_desde_inicio_sync() -> List[Dict[str, Any]]:
    recopilados: List[Dict[str, Any]] = []

    # 1. USGS Regional (Venezuela y Cuenca del Caribe desde FECHA_INICIO_PROYECTO)
    url_ve = (
        f"https://earthquake.usgs.gov/fdsnws/event/1/query?format=geojson"
        f"&starttime={FECHA_INICIO_PROYECTO}&minlatitude=0.6&maxlatitude=15.8"
        f"&minlongitude=-73.8&maxlongitude=-58.8&minmagnitude=2.5&limit=550"
    )
    # 2. USGS Global significativo desde FECHA_INICIO_PROYECTO (cubre todos los días sin huecos)
    url_glob = (
        f"https://earthquake.usgs.gov/fdsnws/event/1/query?format=geojson"
        f"&starttime={FECHA_INICIO_PROYECTO}&minmagnitude=4.9&limit=900"
    )
    # 3. Respaldo rápido USGS último mes M4.5+
    url_mes = "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/4.5_month.geojson"

    for fuente_url in (url_ve, url_glob, url_mes):
        data = _http_get_json(fuente_url, 14)
        for f in (data or {}).get("features", []):
            p = f.get("properties") or {}
            coords = (f.get("geometry") or {}).get("coordinates") or []
            if len(coords) < 2:
                continue
            lon, lat = float(coords[0]), float(coords[1])
            prof = round(float(coords[2])) if len(coords) > 2 and coords[2] is not None else 10
            mag = float(p.get("mag") or 0)
            ts = int(p.get("time") or 0)
            if mag <= 0 or ts <= 0:
                continue

            lugar = _traducir_ubicacion_evento(p.get("place") or "Zona epicentral")
            es_ve = _es_territorio_venezuela(lat, lon, lugar)
            cat = "TERREMOTO" if mag >= 6.0 else "SISMO"
            nivel = "ROJA" if mag >= 6.0 else ("NARANJA" if mag >= 4.8 else "AMARILLA")
            f_iso, h_ve = _fecha_hora_ve_desde_ms(ts)

            recopilados.append({
                "id": f"usgs_{f.get('id') or ts}",
                "nivel": nivel,
                "categoria": cat,
                "magnitud": f"M {mag:.1f} • Prof. {prof} km",
                "titulo": f"{'Terremoto' if cat == 'TERREMOTO' else 'Sismo'} M {mag:.1f} ({prof} km prof.)",
                "ubicacion": f"{'Venezuela' if es_ve else 'Internacional'} • {lugar}",
                "ambito": "Nacional" if es_ve else "Internacional",
                "fuente": "USGS",
                "coordenadas": f"{lat:.4f}, {lon:.4f}",
                "timestampMs": ts,
                "fechaISO": f_iso,
                "hora": h_ve
            })

    # 4. NASA EONET Multiamenaza (abiertos y cerrados desde FECHA_INICIO_PROYECTO)
    url_eonet = f"https://eonet.gsfc.nasa.gov/api/v3/events?start={FECHA_INICIO_PROYECTO}&status=all&limit=350"
    eonet = _http_get_json(url_eonet, 14)
    for ev in (eonet or {}).get("events", []):
        cat_id = str((ev.get("categories") or [{}])[0].get("id") or "").lower()
        geoms = ev.get("geometry") or []
        if not geoms:
            continue
        g = geoms[-1]
        c = g.get("coordinates") or []
        if not isinstance(c, list) or len(c) < 2 or isinstance(c[0], list):
            continue
        lon, lat = float(c[0]), float(c[1])
        fecha_str = str(g.get("date") or "")
        try:
            ts = int(datetime.fromisoformat(fecha_str.replace("Z", "+00:00")).timestamp() * 1000)
        except Exception:
            continue

        cat, pref, fuente, nivel = "INCENDIO", "Foco térmico / incendio", "NASA EONET", "AMARILLA"
        if "volcano" in cat_id:
            cat, pref, fuente, nivel = "VOLCÁN", "Actividad volcánica", "Smithsonian / NASA EONET", "NARANJA"
        elif "storm" in cat_id:
            cat, pref, fuente, nivel = "ONDAS / VAGUADAS", "Sistema meteorológico", "NOAA / NASA EONET", "NARANJA"
        elif "flood" in cat_id:
            cat, pref, fuente, nivel = "INUNDACIÓN", "Evento de inundación", "GDACS / NASA EONET", "NARANJA"
        elif "landslide" in cat_id:
            cat, pref, fuente, nivel = "DESLIZAMIENTO", "Deslizamiento reportado", "NASA EONET", "NARANJA"

        tit_limpio = _traducir_ubicacion_evento(ev.get("title") or pref)
        es_ve = _es_territorio_venezuela(lat, lon, tit_limpio)
        f_iso, h_ve = _fecha_hora_ve_desde_ms(ts)

        recopilados.append({
            "id": f"eonet_{ev.get('id') or ts}",
            "nivel": nivel,
            "categoria": cat,
            "magnitud": "Monitoreo satelital oficial",
            "titulo": f"{pref}: {tit_limpio}",
            "ubicacion": f"{'Venezuela' if es_ve else 'Internacional'} • {tit_limpio}",
            "ambito": "Nacional" if es_ve else "Internacional",
            "fuente": fuente,
            "coordenadas": f"{lat:.4f}, {lon:.4f}",
            "timestampMs": ts,
            "fechaISO": f_iso,
            "hora": h_ve
        })

    existente = _cargar_compendio_disco().get("eventos", [])
    return _guardar_compendio_disco(existente + recopilados, sync_ts=int(time.time()))


class LoteEventosSincronizar(BaseModel):
    eventos: List[Dict[str, Any]] = []


@router_repliegue.get("/compendio-eventos")
async def obtener_compendio_eventos_por_dia(forzar: int = 0):
    actual = _cargar_compendio_disco()
    ahora_s = int(time.time())
    necesita_sync = (
        forzar == 1
        or len(actual.get("eventos", [])) < 40
        or (ahora_s - int(actual.get("ultima_sync_ts") or 0)) > 900
    )
    if necesita_sync:
        eventos = await asyncio.to_thread(_reconstruir_catalogo_desde_inicio_sync)
    else:
        eventos = actual.get("eventos", [])

    return {
        "ok": True,
        "fecha_inicio": FECHA_INICIO_PROYECTO,
        "total": len(eventos),
        "eventos": eventos
    }


@router_repliegue.post("/compendio-eventos/sincronizar")
async def sincronizar_eventos_locales_a_compendio(lote: LoteEventosSincronizar):
    actual = _cargar_compendio_disco().get("eventos", [])
    combinados = actual + (lote.eventos or [])
    guardados = await asyncio.to_thread(_guardar_compendio_disco, combinados, None)
    return {"ok": True, "total": len(guardados)}
