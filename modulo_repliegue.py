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
import re as _re

PRE_HOOK_MAPA_UTEE_JS = r"""
(function preAislarCapasRepliegueUTEE() {
    // 1. Inyectar reglas CSS antes de que repliegue_tactico.js dibuje cualquier pin
    if (!document.getElementById("uteeEstilosSeparacionEstrictaV10")) {
        const st = document.createElement("style");
        st.id = "uteeEstilosSeparacionEstrictaV10";
        st.textContent = `
            [data-utee-pase-oculto="1"],
            [data-utee-atenuar-oculto="1"],
            #barraTacticaRepliegueUtee {
                display: none !important;
                visibility: hidden !important;
                pointer-events: none !important;
            }
            /* MAPA DE EVENTOS (por defecto): CERO elementos de repliegue visibles */
            html body:not(.utee-vista-repliegue) [data-utee-es-repliegue="1"],
            html body:not(.utee-vista-repliegue) .utee-icono-repliegue-origen,
            html body:not(.utee-vista-repliegue) .utee-tooltip-repliegue-origen,
            html body:not(.utee-vista-repliegue) #uteeResumenRepliegueBajoMapa {
                display: none !important;
                visibility: hidden !important;
                opacity: 0 !important;
                pointer-events: none !important;
            }
            /* REPLIEGUE INACTIVO O FINALIZADO: CERO elementos de repliegue en cualquier vista */
            html body.utee-repliegue-inactivo [data-utee-es-repliegue="1"],
            html body.utee-repliegue-inactivo .utee-icono-repliegue-origen,
            html body.utee-repliegue-inactivo .utee-tooltip-repliegue-origen,
            html body.utee-repliegue-inactivo #uteeResumenRepliegueBajoMapa {
                display: none !important;
                visibility: hidden !important;
                opacity: 0 !important;
                pointer-events: none !important;
            }
            /* VISTA EXCLUSIVA REPLIEGUE: CERO eventos visibles */
            html body.utee-vista-repliegue [data-utee-es-evento="1"],
            html body.utee-vista-repliegue #map .leaflet-marker-pane > *:not([data-utee-es-repliegue="1"]):not(.utee-icono-repliegue-origen),
            html body.utee-vista-repliegue .leaflet-container .leaflet-marker-pane > *:not([data-utee-es-repliegue="1"]):not(.utee-icono-repliegue-origen),
            html body.utee-vista-repliegue #map .leaflet-tooltip-pane > *:not([data-utee-es-repliegue="1"]):not(.utee-tooltip-repliegue-origen),
            html body.utee-vista-repliegue .leaflet-container .leaflet-tooltip-pane > *:not([data-utee-es-repliegue="1"]):not(.utee-tooltip-repliegue-origen),
            html body.utee-vista-repliegue #map .leaflet-popup-pane > *:not([data-utee-es-repliegue="1"]),
            html body.utee-vista-repliegue #map .leaflet-shadow-pane > *,
            html body.utee-vista-repliegue #map .leaflet-overlay-pane canvas,
            html body.utee-vista-repliegue .leaflet-container .leaflet-overlay-pane canvas,
            html body.utee-vista-repliegue #map .leaflet-overlay-pane svg path:not([data-utee-es-repliegue="1"]):not([data-utee-es-frontera="1"]),
            html body.utee-vista-repliegue .leaflet-container .leaflet-overlay-pane svg path:not([data-utee-es-repliegue="1"]):not([data-utee-es-frontera="1"]) {
                display: none !important;
                visibility: hidden !important;
                opacity: 0 !important;
                pointer-events: none !important;
            }
        `;
        (document.head || document.documentElement).appendChild(st);
    }

    function textoEsDeRepliegue(txt) {
        const t = String(txt || "").trim();
        if (!t) return false;
        if (/^(#\d+|PE|🎯)$/i.test(t)) return true;
        return /PUNTO DE ENCUENTRO|REPLIEGUE|#\d+\s*[·•|-]/i.test(t);
    }

    window._uteeClasificarCapaMapa = function clasificarCapa(layer) {
        if (!layer) return;
        const tipTxt = String(layer.getTooltip?.()?.getContent?.() || "");
        const popTxt = String(layer.getPopup?.()?.getContent?.() || "");
        const iconEl = layer._icon;
        const iconCls = String(iconEl?.className || "");
        const iconTxt = String(iconEl?.textContent || "").trim();
        const esSimboloEvento = /^([STICVDFWO▲⚡🌊🔥🌪️🌋]|\d+)$/i.test(iconTxt);

        const esRep = Boolean(
            layer._uteeOrigenRepliegue ||
            (!esSimboloEvento && (
                /utee-icono-repliegue-origen|utee-pe-repliegue|utee-unidad-repliegue|repliegue/i.test(iconCls) ||
                textoEsDeRepliegue(iconTxt) ||
                textoEsDeRepliegue(tipTxt) ||
                textoEsDeRepliegue(popTxt)
            ))
        );

        if (esRep) {
            layer._uteeOrigenRepliegue = true;
            if (layer._icon) {
                layer._icon.setAttribute("data-utee-es-repliegue", "1");
                layer._icon.removeAttribute("data-utee-es-evento");
            }
            if (layer._path) {
                layer._path.setAttribute("data-utee-es-repliegue", "1");
                layer._path.removeAttribute("data-utee-es-evento");
            }
            const tEl = layer.getTooltip?.()?._container;
            if (tEl) {
                tEl.setAttribute("data-utee-es-repliegue", "1");
                tEl.removeAttribute("data-utee-es-evento");
            }
            const pEl = layer.getPopup?.()?._container;
            if (pEl) {
                pEl.setAttribute("data-utee-es-repliegue", "1");
                pEl.removeAttribute("data-utee-es-evento");
            }
            return;
        }

        const esFrontera = Boolean(
            layer.feature && layer.feature.geometry && /Polygon/i.test(layer.feature.geometry.type || "")
        );
        if (esFrontera) {
            if (layer._path) {
                layer._path.setAttribute("data-utee-es-frontera", "1");
                layer._path.removeAttribute("data-utee-es-evento");
            }
            return;
        }

        if (layer._icon) layer._icon.setAttribute("data-utee-es-evento", "1");
        if (layer._path) layer._path.setAttribute("data-utee-es-evento", "1");
        const tEv = layer.getTooltip?.()?._container;
        if (tEv) tEv.setAttribute("data-utee-es-evento", "1");
        const pEv = layer.getPopup?.()?._container;
        if (pEv) pEv.setAttribute("data-utee-es-evento", "1");
    };

    window._uteeMarcarOrigenRepliegue = function marcarOrigenRepliegue(obj) {
        if (!obj || (typeof obj !== "object" && typeof obj !== "function")) return obj;
        obj._uteeOrigenRepliegue = true;

        if (typeof obj.on === "function" && !obj._uteeHooksOrigenRep) {
            obj._uteeHooksOrigenRep = true;
            obj.on("add", function() { window._uteeClasificarCapaMapa(this); });
            obj.on("tooltipopen", function(e) {
                if (e?.tooltip?._container) {
                    e.tooltip._container.setAttribute("data-utee-es-repliegue", "1");
                    e.tooltip._container.removeAttribute("data-utee-es-evento");
                }
            });
            obj.on("popupopen", function(e) {
                if (e?.popup?._container) {
                    e.popup._container.setAttribute("data-utee-es-repliegue", "1");
                    e.popup._container.removeAttribute("data-utee-es-evento");
                }
            });
        }

        if (typeof obj.bindTooltip === "function" && !obj._uteeBindTipHook) {
            obj._uteeBindTipHook = true;
            const origBindTip = obj.bindTooltip;
            obj.bindTooltip = function(content, options) {
                const opts = Object.assign({}, options || {});
                opts.className = ((opts.className || "") + " utee-tooltip-repliegue-origen").trim();
                const res = origBindTip.call(this, content, opts);
                window._uteeClasificarCapaMapa(this);
                return res;
            };
        }

        if (typeof obj.addLayer === "function" && !obj._uteeGrupoRepHook) {
            obj._uteeGrupoRepHook = true;
            if (typeof obj.eachLayer === "function") {
                obj.eachLayer(function(ch) { marcarOrigenRepliegue(ch); });
            }
            const origAdd = obj.addLayer;
            obj.addLayer = function(ch) {
                marcarOrigenRepliegue(ch);
                const r = origAdd.apply(this, arguments);
                window._uteeClasificarCapaMapa(ch);
                return r;
            };
        }

        if (typeof obj.onAdd === "function" && typeof obj.getPosition === "function" && !obj._uteeCtrlRepHook) {
            obj._uteeCtrlRepHook = true;
            const origCtrlAdd = obj.onAdd;
            obj.onAdd = function() {
                const div = origCtrlAdd.apply(this, arguments);
                if (div && div.setAttribute) {
                    div.setAttribute("data-utee-pase-oculto", "1");
                    div.setAttribute("data-utee-es-repliegue", "1");
                }
                return div;
            };
        }

        window._uteeClasificarCapaMapa(obj);
        return obj;
    };

    // Fábrica exclusiva para repliegue_tactico.js
    window._L_REP = new Proxy({}, {
        get: function(_, prop) {
            const Lref = window.L;
            if (!Lref) return undefined;
            const orig = Lref[prop];
            if (typeof orig !== "function") return orig;
            return function(...args) {
                if (prop === "divIcon") {
                    const opts = Object.assign({}, args[0] || {});
                    opts.className = ((opts.className || "") + " utee-icono-repliegue-origen").trim();
                    args[0] = opts;
                }
                const res = orig.apply(Lref, args);
                return window._uteeMarcarOrigenRepliegue(res);
            };
        }
    });

    function fijarInstanciaMapa(inst) {
        if (!inst || typeof inst.addLayer !== "function" || typeof inst.eachLayer !== "function") return;
        const eraNuevo = window._uteeLeafletReal !== inst;
        window._uteeLeafletReal = window.mapaUTEE = inst;
        try {
            Object.defineProperty(window, "map", { value: inst, writable: true, configurable: true });
        } catch (_) {
            try { window.map = inst; } catch (__) {}
        }
        if (eraNuevo) {
            inst.eachLayer(function(ly) { window._uteeClasificarCapaMapa(ly); });
        }
    }

    try {
        if (typeof map !== "undefined" && map && typeof map.addLayer === "function") {
            fijarInstanciaMapa(map);
        }
    } catch (_) {}

    if (window.L && L.Map && L.Map.prototype && !L.Map.prototype._uteePreHookV10) {
        L.Map.prototype._uteePreHookV10 = true;

        if (typeof L.Map.addInitHook === "function") {
            L.Map.addInitHook(function() { fijarInstanciaMapa(this); });
        }

        if (typeof L.Map.prototype._layerAdd === "function") {
            const origLayerAdd = L.Map.prototype._layerAdd;
            L.Map.prototype._layerAdd = function(e) {
                fijarInstanciaMapa(this);
                const r = origLayerAdd.apply(this, arguments);
                if (e && e.layer) window._uteeClasificarCapaMapa(e.layer);
                return r;
            };
        }

        if (L.Tooltip && L.Tooltip.prototype && typeof L.Tooltip.prototype.onAdd === "function") {
            const origTipAdd = L.Tooltip.prototype.onAdd;
            L.Tooltip.prototype.onAdd = function(mp) {
                const r = origTipAdd.apply(this, arguments);
                if (this._container) {
                    const esRep = Boolean(this._source?._uteeOrigenRepliegue || textoEsDeRepliegue(this._content));
                    this._container.setAttribute(esRep ? "data-utee-es-repliegue" : "data-utee-es-evento", "1");
                    this._container.removeAttribute(esRep ? "data-utee-es-evento" : "data-utee-es-repliegue");
                }
                return r;
            };
        }

        if (L.Popup && L.Popup.prototype && typeof L.Popup.prototype.onAdd === "function") {
            const origPopAdd = L.Popup.prototype.onAdd;
            L.Popup.prototype.onAdd = function(mp) {
                const r = origPopAdd.apply(this, arguments);
                if (this._container) {
                    const esRep = Boolean(this._source?._uteeOrigenRepliegue || textoEsDeRepliegue(this._content));
                    this._container.setAttribute(esRep ? "data-utee-es-repliegue" : "data-utee-es-evento", "1");
                    this._container.removeAttribute(esRep ? "data-utee-es-evento" : "data-utee-es-repliegue");
                }
                return r;
            };
        }

        ["_onResize", "_handleDOMEvent", "invalidateSize", "setView", "eachLayer", "addLayer", "getCenter"].forEach(function(m) {
            const orig = L.Map.prototype[m];
            if (typeof orig === "function") {
                L.Map.prototype[m] = function() {
                    fijarInstanciaMapa(this);
                    return orig.apply(this, arguments);
                };
            }
        });

        try { window.dispatchEvent(new Event("resize")); } catch (_) {}
        const mapDiv = document.querySelector(".leaflet-container");
        if (mapDiv) {
            try { mapDiv.dispatchEvent(new MouseEvent("mousemove")); } catch (_) {}
        }
    }
})();
"""

PARCHE_UI_MAPA_REPLIEGUE_JS = r"""
(function configurarSeparacionTotalEventosYRepliegueV10() {
    if (window._uteeMapaSoloRepliegueV10) return;
    window._uteeMapaSoloRepliegueV10 = true;

    window._uteeRepliegueMovilV3Listo = true;
    window._uteeRepliegueWebV4Listo = true;
    window._uteeRepliegueWebV5Listo = true;
    window._uteeRepliegueWebV6Listo = true;
    window._uteeMapaSoloRepliegueV7 = true;
    window._uteeMapaSoloRepliegueV8 = true;
    window._uteeMapaSoloRepliegueV9 = true;

    const ROLES_ORDENAR_MOVIL = ["comandante"];
    const ROLES_ORDENAR_PC = ["comandante", "creador"];
    const ROLES_MAPA_MOVIL = ["comandante", "creador", "sala_situacional"];
    const ROLES_VER_REPLIEGUE = ["comandante", "creador", "segundo_comandante", "sala_situacional"];

    // Por defecto SIEMPRE arranca en Mapa de Eventos (false = 0% repliegue visible)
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
    let clickMapaEnganchado = false;
    let rafPendiente = false;

    function inyectarEstilosUI() {
        ["uteeControlRepliegueYMapaMovilEstilos", "uteeEstilosSoloRepliegueV7", "uteeEstilosSoloRepliegueV8", "uteeEstilosSoloRepliegueV9"].forEach(id => {
            document.getElementById(id)?.remove();
        });
        document.getElementById("barraTacticaRepliegueUtee")?.remove();

        if (document.getElementById("uteeEstilosControlesRepliegueV10")) return;
        const st = document.createElement("style");
        st.id = "uteeEstilosControlesRepliegueV10";
        st.textContent = `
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
                box-shadow: 0 0 10px rgba(255, 214, 0, 0.3);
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
            html body.utee-vista-repliegue:not(.utee-repliegue-inactivo) #uteeResumenRepliegueBajoMapa.visible {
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
        (document.head || document.documentElement).appendChild(st);
    }

    function obtenerMapaLeaflet() {
        if (window._uteeLeafletReal && typeof window._uteeLeafletReal.eachLayer === "function") {
            return window._uteeLeafletReal;
        }
        const mapDiv = document.querySelector(".leaflet-container");
        if (mapDiv) {
            try { mapDiv.dispatchEvent(new MouseEvent("mousemove")); } catch (_) {}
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
            if (r !== "invitado") return { rol: r, clave: buscarClavePorRol(r) };
        }
        const guardada = buscarClavePorRol("");
        return guardada || { rol: "invitado", clave: "" };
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

    function limpiarCapasRepliegueInactivas() {
        const m = obtenerMapaLeaflet();
        if (!m) return;

        capasUnidadesPropias.forEach(c => { try { m.removeLayer(c); } catch (_) {} });
        capasUnidadesPropias = [];
        if (marcadorPEPropio) { try { m.removeLayer(marcadorPEPropio); } catch (_) {} marcadorPEPropio = null; }
        if (circuloPEPropio) { try { m.removeLayer(circuloPEPropio); } catch (_) {} circuloPEPropio = null; }

        if (!estadoCache.activo) {
            const capasBorrar = [];
            m.eachLayer(function(ly) {
                if (!ly || !ly._uteeOrigenRepliegue) return;
                if (typeof ly.clearLayers === "function") {
                    try { ly.clearLayers(); } catch (_) {}
                } else {
                    capasBorrar.push(ly);
                }
            });
            capasBorrar.forEach(ly => { try { m.removeLayer(ly); } catch (_) {} });
        }
    }

    function procesarDatosEstado(d) {
        if (!d || typeof d !== "object") return;
        const antesActivo = estadoCache.activo;
        const nuevoActivo = Boolean(d.activo);
        const pe = nuevoActivo ? (d.punto_encuentro || null) : null;
        const lista = Array.isArray(d.personal) ? d.personal : [];
        const unidades = [];
        let enRuta = 0, seguros = 0, pendientes = 0;

        if (nuevoActivo) {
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
        }

        estadoCache = {
            activo: nuevoActivo,
            pe: (pe && pe.lat != null && (pe.lng != null || pe.lon != null))
                ? { lat: Number(pe.lat), lng: Number(pe.lng != null ? pe.lng : pe.lon) }
                : null,
            unidades: unidades,
            enRuta: enRuta,
            seguros: seguros,
            pendientes: pendientes,
            alertados: nuevoActivo ? estadoCache.alertados : null
        };

        if (!nuevoActivo) {
            if (antesActivo) soloRepliegueActivo = false;
            limpiarCapasRepliegueInactivas();
        }
        programarActualizacionUI();
    }

    if (!window._uteeFetchV10Interceptado && typeof window.fetch === "function") {
        window._uteeFetchV10Interceptado = true;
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
            if (r.ok) procesarDatosEstado(await r.json());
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
        ejecutarCicloUI();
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
            ejecutarCicloUI();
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
                limpiarCapasRepliegueInactivas();
                programarActualizacionUI();
                window.alert("⛔ No se pudo activar el repliegue: " + (res.detail || ("Error HTTP " + r.status)));
                return;
            }
            const env = typeof res.alertados_telegram === "number" ? res.alertados_telegram : 0;
            estadoCache.alertados = env;
            await refrescarEstadoServidor();
            if (env > 0) {
                window.alert("✅ Orden enviada por Telegram a " + env + " efectivo(s). Está en 'Mapa Repliegue'; pulse '🌐 Volver a Mapa de Eventos' cuando desee ver solo los eventos.");
            } else {
                window.alert("⚠️ Punto de Encuentro activo en 'Mapa Repliegue', pero hay 0 efectivos vinculados en Nómina Repliegue.");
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
        limpiarCapasRepliegueInactivas();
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
                '<div>📍 <b>Toque cualquier punto sobre el mapa limpio</b> para fijar el Punto de Encuentro, o elija:</div>' +
                '<div style="display:flex;flex-wrap:wrap;gap:8px;">' +
                    '<button type="button" id="btnUteePeGps" data-utee-accion-panel="1" style="flex:1;min-width:130px;min-height:36px;border-radius:6px;border:1px solid #38bdf8;background:#0284c7;color:#fff;font-weight:700;font-size:0.75rem;cursor:pointer;">📍 Usar mi GPS</button>' +
                    '<button type="button" id="btnUteePeCoords" data-utee-accion-panel="1" style="flex:1;min-width:130px;min-height:36px;border-radius:6px;border:1px solid #a78bfa;background:#4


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
