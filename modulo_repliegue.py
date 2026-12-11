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


INTERVALO_POLLING_SEG = 2

PRE_HOOK_MAPA_UTEE_JS = r"""
(function preCapturarLeafletUTEE() {
    try {
        if (typeof map !== "undefined" && map && typeof map.addLayer === "function") {
            window._uteeLeafletReal = window.mapaUTEE = map;
            Object.defineProperty(window, "map", { value: map, writable: true, configurable: true });
        }
    } catch (_) {}
    if (window.L && L.Map && L.Map.prototype && !L.Map.prototype._uteePreHookV9) {
        L.Map.prototype._uteePreHookV9 = true;
        const fijar = function(inst) {
            if (!inst || typeof inst.addLayer !== "function") return;
            window._uteeLeafletReal = window.mapaUTEE = inst;
            try {
                Object.defineProperty(window, "map", { value: inst, writable: true, configurable: true });
            } catch (_) {
                try { window.map = inst; } catch (__) {}
            }
        };
        if (typeof L.Map.addInitHook === "function") {
            L.Map.addInitHook(function() { fijar(this); });
        }
        ["invalidateSize", "setView", "eachLayer", "addLayer", "getCenter"].forEach(function(m) {
            const orig = L.Map.prototype[m];
            if (typeof orig === "function") {
                L.Map.prototype[m] = function() {
                    fijar(this);
                    return orig.apply(this, arguments);
                };
            }
        });
        try { window.dispatchEvent(new Event("resize")); } catch (_) {}
    }
})();
"""

PARCHE_UI_MAPA_REPLIEGUE_JS = r"""
(function configurarRepliegueDirectoYSoloRepliegueV9() {
    if (window._uteeMapaSoloRepliegueV9) return;
    window._uteeMapaSoloRepliegueV9 = true;

    window._uteeRepliegueMovilV3Listo = true;
    window._uteeRepliegueWebV4Listo = true;
    window._uteeRepliegueWebV5Listo = true;
    window._uteeRepliegueWebV6Listo = true;
    window._uteeMapaSoloRepliegueV7 = true;
    window._uteeMapaSoloRepliegueV8 = true;

    const ROLES_ORDENAR_MOVIL = ["comandante"];
    const ROLES_ORDENAR_PC = ["comandante", "creador"];
    const ROLES_MAPA_MOVIL = ["comandante", "creador", "sala_situacional"];
    const ROLES_VER_REPLIEGUE = ["comandante", "creador", "segundo_comandante", "sala_situacional"];

    let soloRepliegueActivo = false;
    let esperandoToqueMapa = false;
    let ultimoDisparoMs = 0;
    let headersCapturados = {};
    let estadoCache = {
        activo: false,
        pe: null,
        unidades: [],
        enRuta: 0,
        seguros: 0,
        pendientes: 0,
        alertados: null
    };

    let marcadorPEPropio = null;
    let circuloPEPropio = null;
    let capasUnidadesPropias = [];
    let observadorMapa = null;
    let clickMapaEnganchado = false;
    let rafPendiente = false;
    let resizeInicialDisparado = false;

    function inyectarEstilosTacticos() {
        document.getElementById("uteeControlRepliegueYMapaMovilEstilos")?.remove();
        document.getElementById("uteeEstilosSoloRepliegueV7")?.remove();
        document.getElementById("uteeEstilosSoloRepliegueV8")?.remove();
        document.getElementById("barraTacticaRepliegueUtee")?.remove();

        if (document.getElementById("uteeEstilosSoloRepliegueV9")) return;
        const st = document.createElement("style");
        st.id = "uteeEstilosSoloRepliegueV9";
        st.textContent = `
            [data-utee-pase-oculto="1"],
            [data-utee-atenuar-oculto="1"],
            #barraTacticaRepliegueUtee {
                display: none !important;
                visibility: hidden !important;
                pointer-events: none !important;
            }
            html body.utee-modo-solo-repliegue #map .leaflet-marker-pane > *:not([data-utee-es-repliegue="1"]),
            html body.utee-modo-solo-repliegue .leaflet-container .leaflet-marker-pane > *:not([data-utee-es-repliegue="1"]),
            html body.utee-modo-solo-repliegue #map .leaflet-tooltip-pane > *:not([data-utee-es-repliegue="1"]),
            html body.utee-modo-solo-repliegue .leaflet-container .leaflet-tooltip-pane > *:not([data-utee-es-repliegue="1"]),
            html body.utee-modo-solo-repliegue #map .leaflet-popup-pane > *:not([data-utee-es-repliegue="1"]),
            html body.utee-modo-solo-repliegue #map .leaflet-shadow-pane > *,
            html body.utee-modo-solo-repliegue #map .leaflet-overlay-pane canvas,
            html body.utee-modo-solo-repliegue .leaflet-container .leaflet-overlay-pane canvas,
            html body.utee-modo-solo-repliegue #map .leaflet-overlay-pane svg path:not([data-utee-es-repliegue="1"]),
            html body.utee-modo-solo-repliegue .leaflet-container .leaflet-overlay-pane svg path:not([data-utee-es-repliegue="1"]) {
                display: none !important;
                visibility: hidden !important;
                opacity: 0 !important;
                pointer-events: none !important;
            }
            body.utee-seleccionando-pe .leaflet-container {
                cursor: crosshair !important;
                outline: 2px dashed #ffab00 !important;
            }
            body.utee-seleccionando-pe .leaflet-marker-pane > *,
            body.utee-seleccionando-pe .leaflet-overlay-pane svg path {
                pointer-events: none !important;
            }
            #btnUteeOrdenarRepliegueRespaldo {
                appearance: none;
                -webkit-appearance: none;
                background: linear-gradient(135deg, #b71c1c, #e53935);
                color: #ffffff;
                border: 1px solid #ff8a80;
                border-radius: 7px;
                padding: 6px 12px;
                font-size: 0.76rem;
                font-weight: 800;
                letter-spacing: 0.25px;
                cursor: pointer;
                display: inline-flex;
                align-items: center;
                justify-content: center;
                gap: 6px;
                white-space: nowrap;
            }
            .utee-btn-ordenar-seleccionando {
                background: linear-gradient(135deg, #ff6f00, #ffab00) !important;
                color: #070b14 !important;
                border-color: #ffe57f !important;
            }
            .utee-btn-ordenar-activo {
                background: linear-gradient(135deg, #b71c1c, #ff6d00) !important;
                color: #ffffff !important;
                border-color: #ffd180 !important;
            }
            #btnUteeVistaSoloRepliegue {
                appearance: none;
                -webkit-appearance: none;
                background: linear-gradient(135deg, #0f172a, #1e3a5f);
                color: #7dd3fc;
                border: 1px solid #38bdf8;
                border-radius: 7px;
                padding: 6px 12px;
                font-size: 0.76rem;
                font-weight: 800;
                letter-spacing: 0.25px;
                cursor: pointer;
                display: inline-flex;
                align-items: center;
                justify-content: center;
                gap: 6px;
                white-space: nowrap;
                transition: all 0.18s ease;
            }
            #btnUteeVistaSoloRepliegue.con-repliegue-activo:not(.activo-aislado) {
                border-color: #ffd600;
                color: #ffe57f;
                box-shadow: 0 0 10px rgba(255, 214, 0, 0.28);
            }
            #btnUteeVistaSoloRepliegue.activo-aislado {
                background: linear-gradient(135deg, #065f46, #059669) !important;
                color: #ffffff !important;
                border-color: #6ee7b7 !important;
                box-shadow: 0 0 14px rgba(16, 185, 129, 0.45) !important;
            }
            #uteePanelSeleccionPE {
                display: none;
                margin-bottom: 8px;
                padding: 10px 12px;
                background: rgba(255, 171, 0, 0.16);
                border: 1px solid #ffab00;
                border-radius: 8px;
                color: #ffe57f;
                font-size: 0.78rem;
                flex-direction: column;
                gap: 8px;
            }
            #uteePanelSeleccionPE.visible {
                display: flex;
            }
            #uteeResumenRepliegueBajoMapa {
                display: none;
                margin-top: 8px;
                padding: 8px 12px;
                background: rgba(15, 23, 42, 0.92);
                border: 1px solid #1e3a5f;
                border-left: 3px solid #ff9100;
                border-radius: 8px;
                font-size: 0.76rem;
                color: #e2e8f0;
                align-items: center;
                justify-content: space-between;
                flex-wrap: wrap;
                gap: 10px;
            }
            #uteeResumenRepliegueBajoMapa.visible {
                display: flex;
            }
            @media (max-width: 950px) {
                .map-centered-section .panel-header,
                .panel-box .panel-header {
                    flex-wrap: wrap !important;
                    overflow: visible !important;
                    height: auto !important;
                    gap: 6px !important;
                }
                body.utee-movil-sin-ordenar [data-utee-btn-ordenar="1"],
                body.utee-movil-sin-ordenar #uteePanelSeleccionPE {
                    display: none !important;
                }
                body.utee-movil-sin-mapa .leaflet-container,
                body.utee-movil-sin-mapa #uteePanelSeleccionPE,
                body.utee-movil-sin-mapa #uteeResumenRepliegueBajoMapa,
                body.utee-movil-sin-mapa #btnUteeVistaSoloRepliegue,
                body.utee-movil-sin-mapa #btnNavInfMapa {
                    display: none !important;
                }
                body:not(.utee-login-abierto).utee-movil-sin-mapa #uteeBarraInferiorMovil {
                    grid-template-columns: repeat(3, minmax(0, 1fr)) !important;
                }
            }
        `;
        document.body ? document.body.appendChild(st) : document.head.appendChild(st);
    }

    function registrarMapaReal(inst) {
        if (!inst || typeof inst.addLayer !== "function" || typeof inst.eachLayer !== "function") return null;
        const eraNuevo = window._uteeLeafletReal !== inst;
        window._uteeLeafletReal = inst;
        window.mapaUTEE = inst;
        try {
            Object.defineProperty(window, "map", { value: inst, writable: true, configurable: true });
        } catch (_) {
            try { window.map = inst; } catch (__) {}
        }
        engancharClickSeleccionMapa();
        conectarObservadorPanesMapa();
        if (eraNuevo) programarActualizacionUI();
        return inst;
    }

    function obtenerMapaLeaflet() {
        if (window._uteeLeafletReal && typeof window._uteeLeafletReal.eachLayer === "function") {
            return window._uteeLeafletReal;
        }
        try {
            if (typeof map !== "undefined" && map && typeof map.eachLayer === "function") {
                return registrarMapaReal(map);
            }
        } catch (_) {}
        try {
            if (typeof mapaUTEE !== "undefined" && mapaUTEE && typeof mapaUTEE.eachLayer === "function") {
                return registrarMapaReal(mapaUTEE);
            }
        } catch (_) {}

        if (window.L && L.Map && L.Map.prototype && !L.Map.prototype._uteeHookV9) {
            L.Map.prototype._uteeHookV9 = true;
            if (typeof L.Map.addInitHook === "function") {
                L.Map.addInitHook(function() { registrarMapaReal(this); });
            }
            ["invalidateSize", "setView", "eachLayer", "addLayer", "getCenter", "mouseEventToLatLng"].forEach(m => {
                const orig = L.Map.prototype[m];
                if (typeof orig === "function") {
                    L.Map.prototype[m] = function() {
                        registrarMapaReal(this);
                        return orig.apply(this, arguments);
                    };
                }
            });
            if (L.Layer && L.Layer.prototype && typeof L.Layer.prototype.addTo === "function") {
                const origAdd = L.Layer.prototype.addTo;
                L.Layer.prototype.addTo = function(dest) {
                    registrarMapaReal(dest);
                    return origAdd.apply(this, arguments);
                };
            }
        }
        if (!window._uteeLeafletReal && !resizeInicialDisparado) {
            resizeInicialDisparado = true;
            try { window.dispatchEvent(new Event("resize")); } catch (_) {}
        }
        return window._uteeLeafletReal || null;
    }

    function normalizarRol(valor) {
        const t = String(valor || "").trim().toLowerCase()
            .normalize("NFD").replace(/[\u0300-\u036f]/g, "");
        if (!t) return "invitado";
        if (t.includes("creador") || t.includes("disenador") || t.includes("master")) return "creador";
        if (t.includes("segundo") || t.includes("2do") || t.includes("2cmdte") || t.includes("lectura")) return "segundo_comandante";
        if (t.includes("comandante") || t.includes("cmdte")) return "comandante";
        if (t.includes("sala_situacional") || t.includes("sala situacional") || t === "sala") return "sala_situacional";
        if (t.startsWith("redi") || t.includes("redi ") || t.includes("redi_")) return "redi";
        return "invitado";
    }

    function buscarClavePorRol(rolBuscado) {
        for (const st of [window.sessionStorage, window.localStorage]) {
            try {
                for (let i = 0; i < st.length; i++) {
                    const raw = st.getItem(st.key(i) || "");
                    if (!raw || raw[0] !== "{") continue;
                    const obj = JSON.parse(raw);
                    const ori = obj?.perfil || obj;
                    const r = normalizarRol(ori?.rol || ori?.rolReal || ori?.usuario || ori?.etiqueta || "");
                    const clv = obj?.clave || obj?.password || ori?.clave || ori?.password || "";
                    if (rolBuscado && r === rolBuscado && clv) return String(clv).trim();
                    if (!rolBuscado && r !== "invitado") return { rol: r, clave: String(clv || "").trim() };
                }
            } catch (_) {}
        }
        return rolBuscado ? "" : null;
    }

    function obtenerSesionActual() {
        const textoCabecera = document.body?.innerText?.slice(0, 1500) || "";
        const mSes = textoCabecera.match(/SESI[ÓO]N:\s*[^\n(]*\(([^)]+)\)/i);
        if (mSes) {
            const r = normalizarRol(mSes[1]);
            if (r !== "invitado") {
                return { rol: r, clave: buscarClavePorRol(r) };
            }
        }
        const guardada = buscarClavePorRol("");
        if (guardada) return guardada;
        return { rol: "invitado", clave: "" };
    }

    function construirHeadersRepliegue() {
        const ses = obtenerSesionActual();
        const defecto = {
            creador: ["creadora", "UTEE-CREADOR-2026"],
            comandante: ["comandante", "UTEE-CMDTE-2026"],
            segundo_comandante: ["segundo_comandante", "UTEE-2CMDTE-2026"],
            sala_situacional: ["sala_situacional", "UTEE-SALA-2026"]
        };
        const par = defecto[ses.rol] || ["comandante", "UTEE-CMDTE-2026"];
        const usr = headersCapturados["x-usuario-utee"] || par[0];
        const clv = ses.clave || headersCapturados["x-clave-utee"] || par[1];
        const clvCmd = ses.rol === "creador"
            ? (ses.clave || headersCapturados["x-clave-utee"] || "UTEE-CREADOR-2026")
            : (ses.clave || "UTEE-CMDTE-2026");

        return {
            "Content-Type": "application/json",
            "x-usuario-utee": usr,
            "x-clave-utee": clv,
            "x-clave-comandante": clvCmd
        };
    }

    function procesarDatosEstado(d) {
        if (!d || typeof d !== "object") return;
        const antesActivo = estadoCache.activo;
        const nuevoActivo = Boolean(d.activo);
        const pe = d.punto_encuentro || null;
        const lista = Array.isArray(d.personal) ? d.personal : [];
        const unidades = [];
        let enRuta = 0, seguros = 0, pendientes = 0;

        lista.forEach(p => {
            const rep = p?.reporte;
            if (rep && rep.lat != null && (rep.lng != null || rep.lon != null)) {
                unidades.push({
                    numero: p.numero,
                    nombre: p.nombre || "",
                    estado: rep.estado || "en_ruta",
                    distancia_m: rep.distancia_m || 0,
                    lat: Number(rep.lat),
                    lng: Number(rep.lng != null ? rep.lng : rep.lon),
                    ruta: Array.isArray(rep.ruta) ? rep.ruta : []
                });
                if (rep.estado === "seguro") seguros++;
                else enRuta++;
            } else {
                pendientes++;
            }
        });

        estadoCache = {
            activo: nuevoActivo,
            pe: (pe && pe.lat != null && (pe.lng != null || pe.lon != null))
                ? { lat: Number(pe.lat), lng: Number(pe.lng != null ? pe.lng : pe.lon) }
                : (nuevoActivo ? estadoCache.pe : null),
            unidades: unidades,
            enRuta: enRuta,
            seguros: seguros,
            pendientes: pendientes,
            alertados: nuevoActivo ? estadoCache.alertados : null
        };

        if (antesActivo && !nuevoActivo && soloRepliegueActivo) {
            soloRepliegueActivo = false;
        }
        programarActualizacionUI();
    }

    if (!window._uteeFetchV9Interceptado && typeof window.fetch === "function") {
        window._uteeFetchV9Interceptado = true;
        const origFetch = window.fetch;
        window.fetch = async function(...args) {
            try {
                const urlIn = typeof args[0] === "string" ? args[0] : (args[0]?.url || "");
                const hdrs = args[1]?.headers;
                if (urlIn.includes("/api/repliegue/") && hdrs && typeof hdrs === "object") {
                    const uH = hdrs["x-usuario-utee"] || hdrs["X-Usuario-Utee"];
                    const cH = hdrs["x-clave-utee"] || hdrs["X-Clave-Utee"];
                    if (uH) headersCapturados["x-usuario-utee"] = uH;
                    if (cH) headersCapturados["x-clave-utee"] = cH;
                }
            } catch (_) {}

            const resp = await origFetch.apply(this, args);
            try {
                const url = typeof args[0] === "string" ? args[0] : (args[0]?.url || "");
                if (url.includes("/api/repliegue/estado") && resp.ok) {
                    resp.clone().json().then(procesarDatosEstado).catch(() => {});
                }
            } catch (_) {}
            return resp;
        };
    }

    async function refrescarEstadoServidor() {
        const rol = obtenerSesionActual().rol;
        if (!ROLES_VER_REPLIEGUE.includes(rol)) return;
        try {
            const r = await fetch("/api/repliegue/estado", { headers: construirHeadersRepliegue() });
            if (r.ok) {
                const d = await r.json();
                procesarDatosEstado(d);
            }
        } catch (_) {}
    }

    function cambiarModoSeleccionPE(activo) {
        esperandoToqueMapa = Boolean(activo);
        document.body.classList.toggle("utee-seleccionando-pe", esperandoToqueMapa);
        const panel = asegurarPanelSeleccionPE();
        if (panel) {
            panel.classList.toggle("visible", esperandoToqueMapa);
            if (esperandoToqueMapa) {
                try { panel.scrollIntoView({ behavior: "smooth", block: "nearest" }); } catch (_) {}
            }
        }
        sincronizarBotonesEncabezadoMapa();
    }

    async function emitirOrdenRepliegue(lat, lng, precisionM) {
        const ahora = Date.now();
        if (ahora - ultimoDisparoMs < 600) return;
        ultimoDisparoMs = ahora;

        cambiarModoSeleccionPE(false);

        const latF = Number(Number(lat).toFixed(6));
        const lngF = Number(Number(lng).toFixed(6));
        const precF = Number(precisionM || 15.0);

        if (!window.confirm("¿Confirmar ORDEN DE REPLIEGUE INMEDIATO hacia el Punto de Encuentro (" + latF.toFixed(5) + ", " + lngF.toFixed(5) + ")?")) {
            return;
        }

        estadoCache.activo = true;
        estadoCache.pe = { lat: latF, lng: lngF };
        soloRepliegueActivo = true;
        programarActualizacionUI();

        const m = obtenerMapaLeaflet();
        if (m && typeof m.setView === "function") {
            try { m.setView([latF, lngF], Math.max(m.getZoom?.() || 14, 14)); } catch (_) {}
        }

        try {
            const r = await fetch("/api/repliegue/activar", {
                method: "POST",
                headers: construirHeadersRepliegue(),
                body: JSON.stringify({ lat: latF, lng: lngF, precision_m: precF })
            });
            const res = await r.json().catch(() => ({}));
            if (!r.ok) {
                estadoCache.activo = false;
                estadoCache.pe = null;
                soloRepliegueActivo = false;
                programarActualizacionUI();
                window.alert("⛔ No se pudo activar el repliegue: " + (res.detail || ("Error HTTP " + r.status)));
                return;
            }
            const env = typeof res.alertados_telegram === "number" ? res.alertados_telegram : 0;
            estadoCache.alertados = env;
            await refrescarEstadoServidor();
            if (env > 0) {
                window.alert("✅ Orden de Repliegue enviada por Telegram a " + env + " efectivo(s). Modo 'Solo Repliegue' activado en el mapa.");
            } else {
                window.alert("⚠️ Punto de Encuentro activo en el mapa, pero hay 0 efectivos vinculados en la nómina actual de Render. Vincule con /vincular NUMERO CEDULA en '📋 Nómina Repliegue'.");
            }
        } catch (err) {
            window.alert("⚠️ Error de red al activar repliegue: " + err);
        }
    }

    async function finalizarOrdenRepliegue() {
        if (!window.confirm("¿Finalizar la orden de repliegue táctico activa?")) return;
        cambiarModoSeleccionPE(false);
        try {
            const r = await fetch("/api/repliegue/finalizar", {
                method: "POST",
                headers: construirHeadersRepliegue(),
                body: JSON.stringify({})
            });
            if (!r.ok) {
                const res = await r.json().catch(() => ({}));
                window.alert("⛔ No se pudo finalizar: " + (res.detail || ("HTTP " + r.status)));
                return;
            }
        } catch (err) {
            window.alert("⚠️ Error de red al finalizar repliegue: " + err);
            return;
        }

        estadoCache = { activo: false, pe: null, unidades: [], enRuta: 0, seguros: 0, pendientes: 0, alertados: null };
        soloRepliegueActivo = false;
        limpiarCapasPropias();
        await refrescarEstadoServidor();
        ejecutarCicloUI();
    }

    function accionBotonOrdenarRepliegue() {
        obtenerMapaLeaflet();
        engancharClickSeleccionMapa();
        if (estadoCache.activo) {
            finalizarOrdenRepliegue();
            return;
        }
        cambiarModoSeleccionPE(!esperandoToqueMapa);
    }

    window.addEventListener("click", function(ev) {
        const btn = ev.target && ev.target.closest ? ev.target.closest("button") : null;
        if (!btn) return;
        if (btn.id === "btnUteeVistaSoloRepliegue" || btn.dataset.uteeAccionPanel === "1") return;
        const txt = (btn.textContent || "").trim();
        const esBtnOrdenar =
            btn.id === "btnUteeOrdenarRepliegueRespaldo" ||
            btn.getAttribute("data-utee-btn-ordenar") === "1" ||
            (txt.length <= 75 && /ordenar\s+repliegue|finalizar\s+repliegue|toque\s+el\s+mapa/i.test(txt));

        if (esBtnOrdenar) {
            ev.preventDefault();
            ev.stopImmediatePropagation();
            accionBotonOrdenarRepliegue();
        }
    }, true);

    function engancharClickSeleccionMapa() {
        const mapDiv = document.querySelector(".leaflet-container");
        if (!mapDiv || clickMapaEnganchado) return;
        clickMapaEnganchado = true;

        mapDiv.addEventListener("click", function(ev) {
            if (!esperandoToqueMapa) return;
            if (ev.target && ev.target.closest && ev.target.closest(".leaflet-control")) return;

            const m = obtenerMapaLeaflet();
            if (!m) {
                window.alert("Mapa inicializando; use el botón '📍 Usar mi GPS' o '✍️ Coordenadas'.");
                return;
            }

            let ll = null;
            if (typeof m.mouseEventToLatLng === "function") {
                ll = m.mouseEventToLatLng(ev);
            } else if (typeof m.containerPointToLatLng === "function") {
                const rect = mapDiv.getBoundingClientRect();
                ll = m.containerPointToLatLng([ev.clientX - rect.left, ev.clientY - rect.top]);
            }

            if (ll && Number.isFinite(ll.lat) && Number.isFinite(ll.lng)) {
                ev.preventDefault();
                ev.stopPropagation();
                emitirOrdenRepliegue(ll.lat, ll.lng, 15.0);
            }
        }, true);
    }

    function asegurarPanelSeleccionPE() {
        const mapDiv = document.querySelector(".leaflet-container");
        if (!mapDiv || !mapDiv.parentElement) return null;

        let panel = document.getElementById("uteePanelSeleccionPE");
        if (!panel) {
            panel = document.createElement("div");
            panel.id = "uteePanelSeleccionPE";
            panel.innerHTML =
                '<div>📍 <b>Toque cualquier punto sobre el mapa</b> para fijar el Punto de Encuentro, o elija:</div>' +
                '<div style="display:flex;flex-wrap:wrap;gap:8px;">' +
                    '<button type="button" id="btnUteePeGps" data-utee-accion-panel="1" style="flex:1;min-width:130px;min-height:36px;border-radius:6px;border:1px solid #38bdf8;background:#0284c7;color:#fff;font-weight:700;font-size:0.75rem;cursor:pointer;">📍 Usar mi GPS</button>' +
                    '<button type="button" id="btnUteePeCoords" data-utee-accion-panel="1" style="flex:1;min-width:130px;min-height:36px;border-radius:6px;border:1px solid #a78bfa;background:#4c1d95;color:#fff;font-weight:700;font-size:0.75rem;cursor:pointer;">✍️ Coordenadas</button>' +
                    '<button type="button" id="btnUteePeCancelar" data-utee-accion-panel="1" style="min-height:36px;padding:0 12px;border-radius:6px;border:1px solid #475569;background:#1e293b;color:#cbd5e1;font-weight:700;font-size:0.75rem;cursor:pointer;">✖ Cancelar</button>' +
                '</div>';
            mapDiv.parentElement.insertBefore(panel, mapDiv);

            document.getElementById("btnUteePeCancelar").addEventListener("click", () => cambiarModoSeleccionPE(false));

            document.getElementById("btnUteePeGps").addEventListener("click", () => {
                if (!navigator.geolocation) {
                    window.alert("GPS no disponible en este navegador; toque un punto en el mapa.");
                    return;
                }
                navigator.geolocation.getCurrentPosition(
                    pos => emitirOrdenRepliegue(pos.coords.latitude, pos.coords.longitude, pos.coords.accuracy || 15.0),
                    () => window.alert("No se pudo obtener el GPS; toque directamente el punto en el mapa."),
                    { enableHighAccuracy: true, timeout: 9000 }
                );
            });

            document.getElementById("btnUteePeCoords").addEventListener("click", () => {
                const m = obtenerMapaLeaflet();
                let sug = "10.2500, -67.6000";
                if (m && typeof m.getCenter === "function") {
                    const c = m.getCenter();
                    sug = c.lat.toFixed(5) + ", " + c.lng.toFixed(5);
                }
                const txt = window.prompt("Ingrese Latitud, Longitud del Punto de Encuentro:", sug);
                if (!txt) return;
                const nums = txt.split(/[,\s]+/).map(Number).filter(Number.isFinite);
                if (nums.length < 2) {
                    window.alert("Formato inválido. Ejemplo: 10.2500, -67.6000");
                    return;
                }
                emitirOrdenRepliegue(nums[0], nums[1], 15.0);
            });
        }
        return panel;
    }

    function limpiarCapasPropias() {
        const m = obtenerMapaLeaflet();
        if (!m) return;
        capasUnidadesPropias.forEach(c => { try { m.removeLayer(c); } catch (_) {} });
        capasUnidadesPropias = [];
        if (marcadorPEPropio) { try { m.removeLayer(marcadorPEPropio); } catch (_) {} marcadorPEPropio = null; }
        if (circuloPEPropio) { try { m.removeLayer(circuloPEPropio); } catch (_) {} circuloPEPropio = null; }
    }

    function actualizarDibujoRespaldoMapa() {
        const m = obtenerMapaLeaflet();
        if (!m || typeof L === "undefined") return;

        if (!estadoCache.activo || !estadoCache.pe) {
            limpiarCapasPropias();
            return;
        }

        let hayPENativo = false;
        m.eachLayer(layer => {
            if (layer === marcadorPEPropio || layer === circuloPEPropio || capasUnidadesPropias.includes(layer)) return;
            const tipTxt = String(layer?.getTooltip?.()?.getContent?.() || "");
            if (/PUNTO DE ENCUENTRO/i.test(tipTxt)) {
                hayPENativo = true;
                return;
            }
            if (layer && layer._icon && typeof layer.getLatLng === "function") {
                const ll = layer.getLatLng();
                const txt = (layer._icon.textContent || "").trim();
                if (!/^[STICVDFWO▲⚡]$/.test(txt) && ll &&
                    Math.abs(ll.lat - estadoCache.pe.lat) < 0.0003 &&
                    Math.abs(ll.lng - estadoCache.pe.lng) < 0.0003) {
                    hayPENativo = true;
                }
            }
        });

        if (hayPENativo) {
            limpiarCapasPropias();
            return;
        }

        limpiarCapasPropias();
        const { lat, lng } = estadoCache.pe;

        const icPE = L.divIcon({
            className: "utee-pe-repliegue-icon",
            html: '<div style="width:30px;height:30px;border-radius:50%;background:#d50000;border:3px solid #ffd600;color:#fff;font-weight:900;font-size:12px;display:flex;align-items:center;justify-content:center;box-shadow:0 0 16px rgba(255,23,68,0.95);">PE</div>',
            iconSize: [30, 30],
            iconAnchor: [15, 15]
        });
        marcadorPEPropio = L.marker([lat, lng], { icon: icPE }).addTo(m);
        marcadorPEPropio.bindPopup(
            '<div style="font-size:0.78rem;"><b>🚨 PUNTO DE ENCUENTRO UTEE</b><br>' +
            lat.toFixed(5) + ', ' + lng.toFixed(5) + ' (Radio seguro 25 m)</div>'
        );
        circuloPEPropio = L.circle([lat, lng], {
            radius: 25,
            color: "#00e676",
            fillColor: "#00e676",
            fillOpacity: 0.24,
            weight: 2
        }).addTo(m);

        estadoCache.unidades.forEach(u => {
            const seg = u.estado === "seguro";
            const col = seg ? "#00e676" : "#ff9100";
            const icU = L.divIcon({
                className: "utee-unidad-repliegue-pin",
                html: '<div style="padding:2px 6px;border-radius:10px;background:' + col + ';color:#070b14;font-weight:900;font-size:11px;border:2px solid #fff;white-space:nowrap;">#' + u.numero + '</div>',
                iconSize: [34, 20],
                iconAnchor: [17, 10]
            });
            const mk = L.marker([u.lat, u.lng], { icon: icU }).addTo(m);
            mk.bindPopup('<div style="font-size:0.76rem;"><b>#' + u.numero + ' · ' + u.nombre + '</b><br>' +
                (seg ? "🟢 En Punto Seguro" : "🟠 En ruta (" + Math.round(u.distancia_m) + " m)") + '</div>');
            capasUnidadesPropias.push(mk);

            if (u.ruta && u.ruta.length > 1) {
                capasUnidadesPropias.push(L.polyline(u.ruta, { color: col, weight: 2, dashArray: "4,4" }).addTo(m));
            }
        });
    }

    function quitarListaEncimaDelMapa() {
        const mapDiv = document.querySelector(".leaflet-container");
        if (!mapDiv) return;
        const seccionMapa = mapDiv.closest(".panel-box, .map-centered-section") || mapDiv.parentElement;
        if (!seccionMapa) return;

        seccionMapa.querySelectorAll("div, aside, section").forEach(el => {
            if (el.id === "uteeResumenRepliegueBajoMapa" || el.id === "uteePanelSeleccionPE") return;
            if (el.classList.contains("leaflet-container") || el.classList.contains("leaflet-pane")) return;
            if (el.classList.contains("leaflet-control-container") || el.classList.contains("leaflet-top") || el.classList.contains("leaflet-right")) return;
            if (el.querySelector(".leaflet-container") || el.querySelector(".leaflet-map-pane") || el.querySelector("input")) return;

            const txt = el.textContent || "";
            if (!txt.includes("PASE DE LISTA REPLIEGUE")) return;

            let raizLista = el;
            while (
                raizLista.parentElement &&
                raizLista.parentElement !== seccionMapa &&
                raizLista.parentElement !== mapDiv &&
                !raizLista.parentElement.classList.contains("leaflet-container") &&
                !raizLista.parentElement.classList.contains("leaflet-control-container") &&
                !raizLista.parentElement.classList.contains("leaflet-top") &&
                !raizLista.parentElement.classList.contains("leaflet-right") &&
                !raizLista.parentElement.querySelector(".leaflet-container") &&
                !raizLista.parentElement.querySelector(".leaflet-map-pane")
            ) {
                raizLista = raizLista.parentElement;
            }
            raizLista.setAttribute("data-utee-pase-oculto", "1");
        });

        let barraResumen = document.getElementById("uteeResumenRepliegueBajoMapa");
        if (!barraResumen && mapDiv.parentElement) {
            barraResumen = document.createElement("div");
            barraResumen.id = "uteeResumenRepliegueBajoMapa";
            mapDiv.insertAdjacentElement("afterend", barraResumen);
        }
        if (barraResumen) {
            barraResumen.classList.toggle("visible", estadoCache.activo);
            if (estadoCache.activo) {
                const extraTg = typeof estadoCache.alertados === "number"
                    ? ' • <span style="color:#38bdf8;">📲 TG: ' + estadoCache.alertados + '</span>'
                    : '';
                barraResumen.innerHTML =
                    '<span>🚨 <b>REPLIEGUE ACTIVO</b>' + extraTg + '</span>' +
                    '<span style="display:flex;gap:12px;flex-wrap:wrap;">' +
                        '<b style="color:#ffab00;">🟠 En ruta: ' + estadoCache.enRuta + '</b>' +
                        '<b style="color:#00e676;">🟢 Seguros: ' + estadoCache.seguros + '</b>' +
                        '<span style="color:#94a3b8;">⚪ Sin señal: ' + estadoCache.pendientes + '</span>' +
                    '</span>';
            }
        }
    }

    function coordCercanaRepliegue(ll) {
        if (!estadoCache.activo || !ll || !Number.isFinite(ll.lat) || !Number.isFinite(ll.lng)) return false;
        if (estadoCache.pe && Math.abs(ll.lat - estadoCache.pe.lat) < 0.00045 && Math.abs(ll.lng - estadoCache.pe.lng) < 0.00045) {
            return true;
        }
        for (const u of estadoCache.unidades) {
            if (Math.abs(ll.lat - u.lat) < 0.00045 && Math.abs(ll.lng - u.lng) < 0.00045) {
                return true;
            }
        }
        return false;
    }

    function textoEsRepliegue(txt) {
        const t = String(txt || "").trim();
        if (!t) return false;
        if (/^(#\d+|PE|🎯)$/i.test(t)) return true;
        if (/PUNTO DE ENCUENTRO|REPLIEGUE|#\d+\s*[·•|-]/i.test(t)) return true;
        return false;
    }

    function extraerTranslateXY(el) {
        const tr = el?.style?.transform || "";
        const m = tr.match(/translate3d\(\s*(-?\d+(?:\.\d+)?)px\s*,\s*(-?\d+(?:\.\d+)?)px/i)
               || tr.match(/translate\(\s*(-?\d+(?:\.\d+)?)px\s*,\s*(-?\d+(?:\.\d+)?)px/i);
        return m ? { x: Number(m[1]), y: Number(m[2]) } : null;
    }

    function aplicarOcultamientoFuerte(el, ocultar) {
        if (!el || !el.style) return;
        if (ocultar) {
            if (el.dataset.uteeOcultado !== "1") {
                el.dataset.uteePrevDisplay = el.style.getPropertyValue("display") || "";
                el.dataset.uteePrevDisplayPrio = el.style.getPropertyPriority("display") || "";
                el.dataset.uteeOcultado = "1";
            }
            el.style.setProperty("display", "none", "important");
            el.style.setProperty("visibility", "hidden", "important");
            el.style.setProperty("opacity", "0", "important");
            el.style.setProperty("pointer-events", "none", "important");
        } else if (el.dataset.uteeOcultado === "1") {
            if (el.dataset.uteePrevDisplay) {
                el.style.setProperty("display", el.dataset.uteePrevDisplay, el.dataset.uteePrevDisplayPrio || "");
            } else {
                el.style.removeProperty("display");
            }
            el.style.removeProperty("visibility");
            el.style.removeProperty("opacity");
            el.style.removeProperty("pointer-events");
            delete el.dataset.uteeOcultado;
            delete el.dataset.uteePrevDisplay;
            delete el.dataset.uteePrevDisplayPrio;
        }
    }

    function aplicarFiltroSoloRepliegueEnMapa() {
        document.body?.classList.toggle("utee-modo-solo-repliegue", soloRepliegueActivo);
        const mapDiv = document.querySelector(".leaflet-container");
        if (!mapDiv) return;

        // Limpiar marca temporal de capa antes de recalcular
        mapDiv.querySelectorAll("[data-utee-layer-rep]").forEach(n => n.removeAttribute("data-utee-layer-rep"));

        const puntosPixelRepliegue = [];
        const m = obtenerMapaLeaflet();
        let mTieneCapas = false;

        if (m && typeof m.latLngToLayerPoint === "function" && estadoCache.activo) {
            if (estadoCache.pe) {
                try { puntosPixelRepliegue.push(m.latLngToLayerPoint([estadoCache.pe.lat, estadoCache.pe.lng])); } catch (_) {}
            }
            estadoCache.unidades.forEach(u => {
                try { puntosPixelRepliegue.push(m.latLngToLayerPoint([u.lat, u.lng])); } catch (_) {}
            });
        }

        if (m && typeof m.eachLayer === "function") {
            m.eachLayer(function(layer) {
                if (!layer) return;
                mTieneCapas = true;

                const esPropio = (layer === marcadorPEPropio || layer === circuloPEPropio || capasUnidadesPropias.includes(layer));
                const tipContent = String(layer.getTooltip?.()?.getContent?.() || "");
                const popContent = String(layer.getPopup?.()?.getContent?.() || "");
                const metaRepliegue = esPropio || textoEsRepliegue(tipContent) || textoEsRepliegue(popContent);

                if (layer._icon) {
                    const txtIcon = (layer._icon.textContent || "").trim();
                    const clsIcon = String(layer._icon.className || "");
                    const esSimboloEvento = /^([STICVDFWO▲⚡🌊🔥🌪️🌋]|\d+)$/i.test(txtIcon);
                    const esRep = !esSimboloEvento && (
                        metaRepliegue ||
                        textoEsRepliegue(txtIcon) ||
                        /repliegue|utee-pe|punto[-_]?encuentro/i.test(clsIcon) ||
                        (typeof layer.getLatLng === "function" && coordCercanaRepliegue(layer.getLatLng()))
                    );

                    layer._icon.setAttribute("data-utee-layer-rep", esRep ? "1" : "0");
                    const tipEl = layer.getTooltip?.()?._container;
                    if (tipEl) tipEl.setAttribute("data-utee-layer-rep", esRep ? "1" : "0");
                    return;
                }

                if (layer._path) {
                    const esFronteraGeoJson = Boolean(
                        layer.feature && layer.feature.geometry && /Polygon/i.test(layer.feature.geometry.type || "")
                    );
                    const esCirculoGeo = Boolean(
                        typeof L !== "undefined" && L.Circle && (layer instanceof L.Circle) &&
                        !(L.CircleMarker && (layer instanceof L.CircleMarker))
                    );
                    const esCirculoSeguroPE = esCirculoGeo && (
                        typeof layer.getRadius === "function" && layer.getRadius() <= 150 &&
                        typeof layer.getLatLng === "function" && coordCercanaRepliegue(layer.getLatLng())
                    );
                    const esPuntoRepliegueVector = Boolean(
                        metaRepliegue ||
                        (!esCirculoGeo && typeof layer.getLatLng === "function" && coordCercanaRepliegue(layer.getLatLng()))
                    );
                    const esRutaPolilinea = Boolean(
                        typeof L !== "undefined" && L.Polyline && (layer instanceof L.Polyline) &&
                        !(L.Polygon && (layer instanceof L.Polygon)) &&
                        !(L.Circle && (layer instanceof L.Circle)) &&
                        !(L.CircleMarker && (layer instanceof L.CircleMarker)) &&
                        !layer.feature
                    );

                    const conservar = esPropio || esFronteraGeoJson || esCirculoSeguroPE || esPuntoRepliegueVector || esRutaPolilinea;
                    layer._path.setAttribute("data-utee-layer-rep", conservar ? "1" : "0");
                    const tipEl = layer.getTooltip?.()?._container;
                    if (tipEl) tipEl.setAttribute("data-utee-layer-rep", (esPropio || metaRepliegue || esPuntoRepliegueVector) ? "1" : "0");
                }
            });
        }

        // Recolectar coordenadas en píxeles de etiquetas de repliegue visibles en el DOM
        mapDiv.querySelectorAll(".leaflet-map-pane > .leaflet-pane:not(.leaflet-tile-pane) > *:not(svg):not(canvas)").forEach(el => {
            if (textoEsRepliegue(el.textContent) || /repliegue|utee-pe/i.test(el.className || "")) {
                const pt = extraerTranslateXY(el);
                if (pt) puntosPixelRepliegue.push(pt);
            }
        });

        // Recorrer TODOS los paneles del mapa (excepto el mapa base de imágenes satelitales/calles)
        const panes = mapDiv.querySelectorAll(".leaflet-map-pane > .leaflet-pane:not(.leaflet-tile-pane)");
        panes.forEach(pane => {
            const esShadowPane = pane.classList.contains("leaflet-shadow-pane");

            Array.from(pane.children).forEach(el => {
                const tag = (el.tagName || "").toLowerCase();
                if (tag === "svg" || tag === "canvas") return;

                const txt = (el.textContent || "").trim();
                const esSimboloEvento = /^([STICVDFWO▲⚡🌊🔥🌪️🌋]|\d+)$/i.test(txt);
                let esRep = false;

                if (!esShadowPane && !esSimboloEvento) {
                    if (el.getAttribute("data-utee-layer-rep") === "1") {
                        esRep = true;
                    } else if (textoEsRepliegue(txt) || /repliegue|utee-pe/i.test(el.className || "")) {
                        esRep = true;
                    } else if (txt === "" && estadoCache.activo && puntosPixelRepliegue.length > 0) {
                        const pt = extraerTranslateXY(el);
                        if (pt && puntosPixelRepliegue.some(p => Math.hypot(p.x - pt.x, p.y - pt.y) <= 32)) {
                            esRep = true;
                        }
                    }
                }

                el.setAttribute("data-utee-es-repliegue", esRep ? "1" : "0");
                aplicarOcultamientoFuerte(el, soloRepliegueActivo && !esRep);
            });

            pane.querySelectorAll("canvas").forEach(cv => {
                aplicarOcultamientoFuerte(cv, soloRepliegueActivo);
            });

            pane.querySelectorAll("svg path, svg circle").forEach(path => {
                let conservarPath = false;
                const marcaLayer = path.getAttribute("data-utee-layer-rep");

                if (marcaLayer !== null) {
                    conservarPath = (marcaLayer === "1");
                } else if (!mTieneCapas) {
                    const d = path.getAttribute("d") || "";
                    const mArc = d.match(/M\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*a\s*(\d+(?:\.\d+)?)\s*,/i);
                    const esCirculoSvg = (path.tagName.toLowerCase() === "circle") || Boolean(mArc) || /0\s+1,0/.test(d);

                    if (!esCirculoSvg) {
                        conservarPath = true; // Fronteras de Venezuela y polilíneas de ruta GPS
                    } else if (mArc && estadoCache.activo && puntosPixelRepliegue.length > 0) {
                        const rPx = Number(mArc[3]);
                        const cx = Number(mArc[1]) + rPx;
                        const cy = Number(mArc[2]);
                        if (rPx <= 80 && puntosPixelRepliegue.some(p => Math.hypot(p.x - cx, p.y - cy) <= 35)) {
                            conservarPath = true;
                        }
                    }
                }

                path.setAttribute("data-utee-es-repliegue", conservarPath ? "1" : "0");
                aplicarOcultamientoFuerte(path, soloRepliegueActivo && !conservarPath);
            });
        });
    }

    function centrarEnRepliegueSiActivo() {
        const m = obtenerMapaLeaflet();
        if (!m || !estadoCache.activo || !estadoCache.pe) return;
        try {
            if (estadoCache.unidades.length > 0 && typeof L !== "undefined" && L.latLngBounds) {
                const pts = [[estadoCache.pe.lat, estadoCache.pe.lng]];
                estadoCache.unidades.forEach(u => pts.push([u.lat, u.lng]));
                m.fitBounds(L.latLngBounds(pts), { padding: [55, 55], maxZoom: 16 });
            } else if (typeof m.setView === "function") {
                m.setView([estadoCache.pe.lat, estadoCache.pe.lng], Math.max(m.getZoom?.() || 13, 13));
            }
        } catch (_) {}
    }

    function sincronizarBotonesEncabezadoMapa() {
        let contenedorControles = null;
        let btnReferencia = null;
        let btnOrdenarNativo = null;

        document.querySelectorAll("button").forEach(b => {
            if (b.id === "btnUteeVistaSoloRepliegue" || b.id === "btnUteeOrdenarRepliegueRespaldo" || b.dataset.uteeAccionPanel === "1") return;
            b.classList.remove("utee-btn-nativo-oculto");

            const txt = (b.textContent || "").trim();
            if (/atenuar\s+eventos|mostrar\s+eventos|eventos\s+atenuados/i.test(txt)) {
                b.setAttribute("data-utee-atenuar-oculto", "1");
                if (!contenedorControles) {
                    contenedorControles = b.parentElement;
                    btnReferencia = b;
                }
            } else if (b.getAttribute("data-utee-btn-ordenar") === "1" || /ordenar\s+repliegue|finalizar\s+repliegue|toque\s+el\s+mapa/i.test(txt)) {
                b.setAttribute("data-utee-btn-ordenar", "1");
                btnOrdenarNativo = b;
                if (!contenedorControles) {
                    contenedorControles = b.parentElement;
                    btnReferencia = b.nextSibling;
                }
            } else if (/centrar\s+venezuela/i.test(txt) && !contenedorControles) {
                contenedorControles = b.parentElement;
            }
        });

        if (!contenedorControles) return;

        const rol = obtenerSesionActual().rol;
        const esMovil = window.innerWidth <= 950;
        const puedeOrdenar = esMovil
            ? ROLES_ORDENAR_MOVIL.includes(rol)
            : ROLES_ORDENAR_PC.includes(rol);

        let btnOrdenar = btnOrdenarNativo || document.getElementById("btnUteeOrdenarRepliegueRespaldo");
        if (!btnOrdenar && puedeOrdenar) {
            btnOrdenar = document.createElement("button");
            btnOrdenar.type = "button";
            btnOrdenar.id = "btnUteeOrdenarRepliegueRespaldo";
            btnOrdenar.setAttribute("data-utee-btn-ordenar", "1");
            contenedorControles.appendChild(btnOrdenar);
        }

        if (btnOrdenar) {
            btnOrdenar.style.display = puedeOrdenar ? "inline-flex" : "none";
            if (estadoCache.activo) {
                btnOrdenar.classList.remove("utee-btn-ordenar-seleccionando");
                btnOrdenar.classList.add("utee-btn-ordenar-activo");
                btnOrdenar.textContent = "🛑 FINALIZAR REPLIEGUE";
            } else if (esperandoToqueMapa) {
                btnOrdenar.classList.remove("utee-btn-ordenar-activo");
                btnOrdenar.classList.add("utee-btn-ordenar-seleccionando");
                btnOrdenar.textContent = "👆 TOQUE EL MAPA (O CANCELE)";
            } else {
                btnOrdenar.classList.remove("utee-btn-ordenar-activo", "utee-btn-ordenar-seleccionando");
                btnOrdenar.textContent = "🚨 ORDENAR REPLIEGUE";
            }
        }

        let btnSolo = document.getElementById("btnUteeVistaSoloRepliegue");
        if (!btnSolo) {
            btnSolo = document.createElement("button");
            btnSolo.type = "button";
            btnSolo.id = "btnUteeVistaSoloRepliegue";
            btnSolo.addEventListener("click", () => {
                soloRepliegueActivo = !soloRepliegueActivo;
                if (soloRepliegueActivo) {
                    const m = obtenerMapaLeaflet();
                    if (m && typeof m.closePopup === "function") {
                        try { m.closePopup(); } catch (_) {}
                    }
                    centrarEnRepliegueSiActivo();
                }
                aplicarFiltroSoloRepliegueEnMapa();
                sincronizarBotonesEncabezadoMapa();
            });
            if (btnReferencia && btnReferencia.parentElement === contenedorControles) {
                contenedorControles.insertBefore(btnSolo, btnReferencia);
            } else {
                contenedorControles.appendChild(btnSolo);
            }
        }

        const autorizadoVer = estadoCache.activo || ROLES_VER_REPLIEGUE.includes(rol);
        btnSolo.style.display = autorizadoVer ? "inline-flex" : "none";
        btnSolo.classList.toggle("con-repliegue-activo", estadoCache.activo);
        btnSolo.classList.toggle("activo-aislado", soloRepliegueActivo);
        btnSolo.textContent = soloRepliegueActivo
            ? "🌐 Volver a Eventos (Solo Repliegue)"
            : "🎯 Solo Repliegue";

        document.body.classList.toggle("utee-movil-sin-ordenar", !ROLES_ORDENAR_MOVIL.includes(rol));
        document.body.classList.toggle("utee-movil-sin-mapa", !ROLES_MAPA_MOVIL.includes(rol));
    }

    function conectarObservadorPanesMapa() {
        if (observadorMapa) return;
        const mapPane = document.querySelector(".leaflet-container .leaflet-map-pane");
        if (!mapPane || typeof MutationObserver === "undefined") return;
        observadorMapa = new MutationObserver(() => {
            if (soloRepliegueActivo) programarActualizacionUI();
        });
        observadorMapa.observe(mapPane, { childList: true, subtree: true });
    }

    function ejecutarCicloUI() {
        rafPendiente = false;
        inyectarEstilosTacticos();
        obtenerMapaLeaflet();
        asegurarPanelSeleccionPE();
        engancharClickSeleccionMapa();
        actualizarDibujoRespaldoMapa();
        quitarListaEncimaDelMapa();
        sincronizarBotonesEncabezadoMapa();
        aplicarFiltroSoloRepliegueEnMapa();
        conectarObservadorPanesMapa();
    }

    function programarActualizacionUI() {
        if (rafPendiente) return;
        rafPendiente = true;
        window.requestAnimationFrame(ejecutarCicloUI);
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", () => {
            ejecutarCicloUI();
            refrescarEstadoServidor();
        });
    } else {
        ejecutarCicloUI();
        refrescarEstadoServidor();
    }
    window.addEventListener("resize", programarActualizacionUI);
    setInterval(ejecutarCicloUI, 900);
    setInterval(refrescarEstadoServidor, 4000);
})();
"""


@router_repliegue.get("/script.js")
async def servir_script_frontend():
    base_js = (
        ARCHIVO_JS.read_text(encoding="utf-8")
        if ARCHIVO_JS.exists()
        else "console.warn('repliegue_tactico.js no encontrado');"
    )
    return Response(
        PRE_HOOK_MAPA_UTEE_JS + "\n;\n" + base_js + "\n;\n" + PARCHE_UI_MAPA_REPLIEGUE_JS,
        media_type="application/javascript",
        headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"},
    )


@router_repliegue.get("/estado")
async def obtener_estado_mapa(
    x_usuario_utee: Optional[str] = Header(default=None),
    x_clave_utee: Optional[str] = Header(default=None)
):
    despertar_bot_si_requerido()
    nomina = cargar_nomina()
    estado = cargar_estado()
    sesion = _autenticar_headers(x_usuario_utee, x_clave_utee)

    autorizado_ver_repliegue = bool(
        sesion and sesion["rol"] in ("creador", "comandante", "segundo_comandante", "sala_situacional")
    )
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
                "text": "📋 Para corroborar su registro oficial envíe:\n/vincular NUMERO_LISTA CEDULA\n\nEjemplo:\n/vincular 4 17754879"
            })
            return

        try:
            num_buscado = int(partes[1].lstrip("#"))
        except ValueError:
            await tg_api("sendMessage", {"chat_id": chat_id, "text": "⚠️ El número de lista debe ser numérico."})
            return

        ced_buscada = limpiar_cedula("".join(partes[2:]))
        encontrado = next(
            (p for p in nomina["personal"] if int(p["numero"]) == num_buscado and limpiar_cedula(p["cedula"]) == ced_buscada),
            None
        )

        if not encontrado:
            await tg_api("sendMessage", {
                "chat_id": chat_id,
                "text": "⛔ Datos no coinciden con la nómina oficial autorizada."
            })
            return

        if encontrado.get("chat_id") and encontrado["chat_id"] != chat_id:
            await tg_api("sendMessage", {
                "chat_id": chat_id,
                "text": "⚠️ Este número de lista ya fue vinculado. Solo la Creadora del sistema puede reiniciarlo."
            })
            return

        encontrado["chat_id"] = chat_id
        guardar_nomina(nomina)
        await tg_api("sendMessage", {
            "chat_id": chat_id,
            "text": (
                f"✅ VINCULACIÓN CONFIRMADA\n"
                f"Unidad: #{encontrado['numero']} · {encontrado['nombre']}\n"
                f"Grupo: {encontrado.get('cuadrilla', 'Operativo')}\n\n"
                f"Este canal permanecerá en reposo hasta recibir una orden de repliegue."
            )
        })
        return

    if "location" in msg and estado.get("activo") and estado.get("punto_encuentro"):
        rescatista = next((p for p in nomina["personal"] if p.get("chat_id") == chat_id), None)
        if not rescatista:
            return

        loc = msg["location"]
        lat, lng = float(loc["latitude"]), float(loc["longitude"])
        pe = estado["punto_encuentro"]
        dist = round(calcular_distancia_m(lat, lng, float(pe["lat"]), float(pe["lng"])), 1)

        clave = str(rescatista["numero"])
        actual = estado["posiciones"].get(clave, {"ruta": []})
        ya_estaba_seguro = actual.get("estado") == "seguro"
        ruta = actual.get("ruta", [])

        if not ruta or calcular_distancia_m(ruta[-1][0], ruta[-1][1], lat, lng) >= 2.5:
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
            "modo": "Tiempo real" if es_tiempo_real else "Confirmado GPS",
            "ts": int(time.time()),
            "ruta": ruta[-250:]
        }
        guardar_estado(estado)

        if not es_edicion:
            if "live_period" in loc:
                texto_inicio_vivo = (
                    "🟢 LLEGADA CONFIRMADA AL PUNTO DE ENCUENTRO."
                    if en_seguro
                    else (
                        f"✅ RUTA CONTINUA CONFIRMADA EN SALA (Distancia al PE: {int(dist)} m).\n"
                        f"🔒 Ya puede bloquear y guardar su teléfono; el mapa actualizará su movimiento automáticamente sin volver a entrar a Telegram."
                    )
                )
                await tg_api("sendMessage", {"chat_id": chat_id, "text": texto_inicio_vivo})
            else:
                texto_pulso = (
                    "🟢 LLEGADA CONFIRMADA AL PUNTO DE ENCUENTRO."
                    if en_seguro
                    else (
                        f"✅ REPLIEGUE CONFIRMADO EN MAPA (Distancia al PE: {int(dist)} m).\n\n"
                        f"🛰️ Para que el mapa actualice sus pasos solo con el teléfono bloqueado: toque el clip (📎) → Ubicación → Ubicación en tiempo real (1 hora)."
                    )
                )
                await tg_api("sendMessage", {"chat_id": chat_id, "text": texto_pulso})
        elif en_seguro and not ya_estaba_seguro:
            await tg_api("sendMessage", {
                "chat_id": chat_id,
                "text": "🟢 LLEGADA CONFIRMADA AL PUNTO DE ENCUENTRO SEGURO."
            })


@router_repliegue.post("/activar")
async def activar_orden_repliegue(
    orden: OrdenRepliegue,
    x_clave_comandante: Optional[str] = Header(default=None),
):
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
        teclado_confirmar = {
            "keyboard": [[{"text": "✅ CONFIRMAR REPLIEGUE (ENVIAR UBICACIÓN)", "request_location": True}]],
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
                f"📍 Coordenadas PE: {orden.lat:.5f}, {orden.lng:.5f}\n\n"
                f"1️⃣ Pulse abajo '✅ CONFIRMAR REPLIEGUE' para fijar su posición inmediata en el mapa.\n"
                f"2️⃣ Si va en desplazamiento continuo: toque el clip (📎) → Ubicación → Ubicación en tiempo real (1 h) y guarde el teléfono."
            )

            payload_msg: Dict[str, Any] = {"chat_id": cid, "text": texto_alerta}
            if es_privado:
                payload_msg["reply_markup"] = teclado_confirmar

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
