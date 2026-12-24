import asyncio
import hashlib as _hashlib_ses
import json
import math
import os
import re
import time
import unicodedata
import urllib.parse
import urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import List, Dict, Any, Optional
from fastapi import APIRouter, HTTPException, Header, Request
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
GIST_TOKEN_NOMINA = (os.getenv("GITHUB_GIST_TOKEN") or os.getenv("GITHUB_TOKEN") or "").strip()
GIST_FILENAME_NOMINA = "utee_repliegue_nomina_backup.json"
GIST_DESC_NOMINA = "UTEE_REPLIEGUE_NOMINA_PERSISTENTE"
_GIST_ID_CACHE: Optional[str] = os.getenv("GITHUB_GIST_ID", "").strip() or None
_NOMINA_HIDRATADA_DESDE_NUBE = False


def _buscar_o_crear_gist_nomina_sync(contenido_inicial: Optional[str] = None) -> Optional[str]:
    global _GIST_ID_CACHE
    if not GIST_TOKEN_NOMINA:
        return None
    if _GIST_ID_CACHE:
        return _GIST_ID_CACHE

    headers = {
        "Authorization": f"Bearer {GIST_TOKEN_NOMINA}",
        "Accept": "application/vnd.github+json",
        "User-Agent": "UTEE-SalaSituacional/1.0",
        "Content-Type": "application/json",
    }
    try:
        req = urllib.request.Request("https://api.github.com/gists?per_page=50", headers=headers, method="GET")
        with urllib.request.urlopen(req, timeout=12) as resp:
            gists = json.loads(resp.read().decode("utf-8"))
            for g in gists:
                if GIST_FILENAME_NOMINA in (g.get("files") or {}) or g.get("description") == GIST_DESC_NOMINA:
                    _GIST_ID_CACHE = g.get("id")
                    return _GIST_ID_CACHE
    except Exception as e:
        print(f"[Gist Buscar Nómina] {e}")

    if contenido_inicial is not None:
        try:
            body = json.dumps({
                "description": GIST_DESC_NOMINA,
                "public": False,
                "files": {GIST_FILENAME_NOMINA: {"content": contenido_inicial}},
            }).encode("utf-8")
            req_post = urllib.request.Request("https://api.github.com/gists", data=body, headers=headers, method="POST")
            with urllib.request.urlopen(req_post, timeout=12) as resp:
                creado = json.loads(resp.read().decode("utf-8"))
                _GIST_ID_CACHE = creado.get("id")
                print(f"[Gist Nómina Creado] ID: {_GIST_ID_CACHE}")
                return _GIST_ID_CACHE
        except Exception as e:
            print(f"[Gist Crear Nómina] {e}")

    return None


def _leer_nomina_desde_gist_sync() -> Optional[Dict[str, Any]]:
    gist_id = _buscar_o_crear_gist_nomina_sync(None)
    if not gist_id:
        return None
    headers = {
        "Authorization": f"Bearer {GIST_TOKEN_NOMINA}",
        "Accept": "application/vnd.github+json",
        "User-Agent": "UTEE-SalaSituacional/1.0",
    }
    try:
        req = urllib.request.Request(f"https://api.github.com/gists/{gist_id}", headers=headers, method="GET")
        with urllib.request.urlopen(req, timeout=12) as resp:
            info = json.loads(resp.read().decode("utf-8"))
            archivo = (info.get("files") or {}).get(GIST_FILENAME_NOMINA) or {}
            raw = archivo.get("content")
            if raw:
                datos = json.loads(raw)
                if isinstance(datos, dict) and isinstance(datos.get("personal"), list):
                    return datos
    except Exception as e:
        print(f"[Gist Leer Nómina] {e}")
    return None


def _subir_nomina_a_gist_sync(texto_json: str) -> None:
    if not GIST_TOKEN_NOMINA:
        return
    gist_id = _buscar_o_crear_gist_nomina_sync(texto_json)
    if not gist_id:
        return
    headers = {
        "Authorization": f"Bearer {GIST_TOKEN_NOMINA}",
        "Accept": "application/vnd.github+json",
        "User-Agent": "UTEE-SalaSituacional/1.0",
        "Content-Type": "application/json",
    }
    try:
        body = json.dumps({
            "description": GIST_DESC_NOMINA,
            "files": {GIST_FILENAME_NOMINA: {"content": texto_json}},
        }).encode("utf-8")
        req = urllib.request.Request(f"https://api.github.com/gists/{gist_id}", data=body, headers=headers, method="PATCH")
        with urllib.request.urlopen(req, timeout=12) as resp:
            resp.read()
    except Exception as e:
        print(f"[Gist Guardar Nómina] {e}")


def cargar_nomina() -> Dict[str, Any]:
    global _NOMINA_HIDRATADA_DESDE_NUBE
    local_data = {"vinculacion_abierta": False, "last_update_id": 0, "personal": []}
    if ARCHIVO_NOMINA.exists():
        try:
            local_data = json.loads(ARCHIVO_NOMINA.read_text(encoding="utf-8"))
        except Exception:
            pass

    # Al arrancar Render, fusiona automáticamente los chat_id respaldados en el Gist secreto
    if not _NOMINA_HIDRATADA_DESDE_NUBE and GIST_TOKEN_NOMINA:
        _NOMINA_HIDRATADA_DESDE_NUBE = True
        remota = _leer_nomina_desde_gist_sync()
        if remota and isinstance(remota.get("personal"), list):
            # Si la nube tiene más registros o vínculos, combinamos sin perder ningún chat_id
            rem_por_ced = {
                "".join(c for c in str(p.get("cedula", "")) if c.isdigit()): p
                for p in remota["personal"] if isinstance(p, dict)
            }
            rem_por_num = {str(p.get("numero")): p for p in remota["personal"] if isinstance(p, dict)}

            base_lista = local_data.get("personal") if local_data.get("personal") else remota["personal"]
            fusion = []
            vistos_num = set()
            for item in base_lista:
                if not isinstance(item, dict):
                    continue
                ced_k = "".join(c for c in str(item.get("cedula", "")) if c.isdigit())
                num_k = str(item.get("numero", ""))
                r_item = rem_por_ced.get(ced_k) or rem_por_num.get(num_k) or {}
                copia = {**r_item, **item}
                if not copia.get("chat_id") and r_item.get("chat_id"):
                    copia["chat_id"] = r_item["chat_id"]
                fusion.append(copia)
                vistos_num.add(str(copia.get("numero")))

            for r_item in remota["personal"]:
                if isinstance(r_item, dict) and str(r_item.get("numero")) not in vistos_num:
                    fusion.append(r_item)

            local_data["personal"] = sorted(fusion, key=lambda x: int(x.get("numero", 9999)))
            local_data["vinculacion_abierta"] = bool(
                remota.get("vinculacion_abierta", local_data.get("vinculacion_abierta", False))
            )
            local_data["last_update_id"] = max(
                int(local_data.get("last_update_id") or 0),
                int(remota.get("last_update_id") or 0),
            )
            ARCHIVO_NOMINA.write_text(json.dumps(local_data, ensure_ascii=False, indent=2), encoding="utf-8")

    return local_data


def guardar_nomina(data: Dict[str, Any]) -> None:
    personal = [p for p in data.get("personal", []) if isinstance(p, dict)]
    for i, p in enumerate(personal, start=1):
        try:
            p["numero"] = int(p.get("numero") or i)
        except Exception:
            p["numero"] = i
    data["personal"] = sorted(personal, key=lambda x: int(x["numero"]))

    texto_json = json.dumps(data, ensure_ascii=False, indent=2)
    tmp_path = ARCHIVO_NOMINA.with_suffix(".json.tmp")
    tmp_path.write_text(texto_json, encoding="utf-8")
    os.replace(tmp_path, ARCHIVO_NOMINA)

    # Respaldo automático en segundo plano hacia el Gist secreto (sin bloquear ni reiniciar Render)
    if GIST_TOKEN_NOMINA:
        try:
            loop = asyncio.get_running_loop()
            loop.run_in_executor(None, _subir_nomina_a_gist_sync, texto_json)
        except RuntimeError:
            _subir_nomina_a_gist_sync(texto_json)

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
    "usar_terreno": {
        "clave": os.getenv("UTEE_CLAVE_USAR", "UTEE-USAR-2026"),
        "rol": "usar_terreno",
        "redi": "OPERACIONES USAR",
        "etiqueta": "USAR Terreno • Búsqueda y Rescate"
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


ARCHIVO_USUARIOS_APP = BASE_DIR / "usuarios_utee.json"


def _hash_clave_compat(clave: str) -> str:
    import hashlib
    return hashlib.pbkdf2_hmac("sha256", clave.encode("utf-8"), b"UTEE_SUCRE_SALT_2026", 120_000).hex()


def _claves_aceptadas_por_usuario(usr_key: str, cuenta: Dict[str, str]) -> set:
    claves = {cuenta["clave"]}
    rol = cuenta["rol"]
    if rol == "creador":
        claves.update({
            os.getenv("UTEE_CLAVE_CENTRAL", "UTEE2026Central"),
            os.getenv("UTEE_CLAVE_CREADORA", "UTEE-CREADOR-2026"),
            "UTEE-CREADOR-2026", "UTEE2026Disenador", "UTEE2026Dev", "UTEE2026Central",
        })
    elif rol == "comandante":
        claves.update({
            os.getenv("UTEE_CLAVE_CENTRAL", "UTEE2026Central"),
            "UTEE-CMDTE-2026", "UTEE2026Central", CLAVE_CREADOR,
        })
    elif rol == "segundo_comandante":
        claves.update({
            os.getenv("UTEE_CLAVE_2DO", "UTEE2026Segundo"),
            "UTEE-2CMDTE-2026", "UTEE2026Segundo",
        })
    elif rol == "sala_situacional":
        claves.update({
            os.getenv("UTEE_CLAVE_SALA", "UTEE2026Sala"),
            "UTEE-SALA-2026", "UTEE2026Sala",
        })
    elif rol == "usar_terreno":
        claves.update({
            os.getenv("UTEE_CLAVE_USAR", "UTEE-USAR-2026"),
            "UTEE-USAR-2026", "UTEE2026Usar",
        })
    elif rol == "redi":
        claves.update({
            os.getenv("UTEE_CLAVE_REDI", "UTEE2026Redi"),
            "UTEE2026Redi",
        })
    return {c for c in claves if c}


def _validar_credencial_unificada(usr_key: str, password: str, cedula: str = "") -> Optional[Dict[str, str]]:
    import hmac
    cuenta = USUARIOS_SISTEMA.get(usr_key)
    ced_limpia = limpiar_cedula(cedula)

    if ARCHIVO_USUARIOS_APP.exists():
        try:
            lista_u = json.loads(ARCHIVO_USUARIOS_APP.read_text(encoding="utf-8"))
            if isinstance(lista_u, list):
                h_in = _hash_clave_compat(password)
                for u in lista_u:
                    ced_u = limpiar_cedula(u.get("cedula", ""))
                    if ced_limpia and ced_u == ced_limpia:
                        if not u.get("activo", True):
                            raise HTTPException(status_code=403, detail="Este usuario se encuentra suspendido por Mando UTEE.")
                        if hmac.compare_digest(str(u.get("clave_hash", "")), h_in):
                            if cuenta:
                                return {"usuario": usr_key, **cuenta}
                            rol_u = str(u.get("rol") or "redi").lower()
                            if rol_u == "creadora":
                                rol_u = "creador"
                            elif rol_u == "segundo_cmdte":
                                rol_u = "segundo_comandante"
                            return {
                                "usuario": usr_key or rol_u,
                                "clave": password,
                                "rol": rol_u,
                                "redi": str(u.get("redi") or "NIVEL CENTRAL"),
                                "etiqueta": f"{u.get('rol', 'Operador').upper()} • {u.get('redi', 'UTEE')}",
                            }
        except HTTPException:
            raise
        except Exception:
            pass

    if cuenta and password in _claves_aceptadas_por_usuario(usr_key, cuenta):
        return {"usuario": usr_key, **cuenta}
    return None


def _autenticar_headers(usr: Optional[str], clv: Optional[str]) -> Optional[Dict[str, str]]:
    if not usr or not clv:
        return None
    k = _normalizar_usuario(usr)
    try:
        return _validar_credencial_unificada(k, clv)
    except HTTPException:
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
# MODELOS Y ENDPOINTS DEL MÓDULO (AUDITORÍA CIBERDEFENSA MULTIDISPOSITIVO)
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


SESIONES_VIVAS_MEM: Dict[str, Dict[str, Any]] = {}
TTL_SESION_ACTIVA_SEG = 180


def _generar_sid_dispositivo(usr_key: str, cedula: str, disp_tag: str, ip_cliente: str) -> str:
    semilla = f"{usr_key}|{limpiar_cedula(cedula)}|{disp_tag}|{ip_cliente}"
    return "SID-" + _hashlib_ses.sha256(semilla.encode("utf-8")).hexdigest()[:14].upper()


def _registrar_o_actualizar_sesion_bitacora(
    *,
    sid: str,
    usr_key: str,
    rol: str,
    rol_etiqueta: str,
    redi: str,
    jerarquia: str,
    nombres: str,
    apellidos: str,
    cedula: str,
    equipo: str,
    ip_cliente: str,
    disp_tag: str,
    coord_txt: str = "",
    es_pulso: bool = False,
) -> Dict[str, Any]:
    tz_ve = timezone(timedelta(hours=-4))
    ahora_ts = int(time.time())
    fecha_hora_ve = datetime.now(tz_ve).strftime("%d/%m/%Y %H:%M:%S")

    bitacora = cargar_bitacora_sesiones()
    existente = next((x for x in bitacora if str(x.get("sid") or "") == sid), None)

    if existente and bool(existente.get("revocada")):
        SESIONES_VIVAS_MEM[sid] = {**existente, "revocada": True, "ultimo_pulso_ts": ahora_ts}
        return existente

    dispositivo_str = f"{equipo} • [{disp_tag}]{coord_txt}"
    if existente and es_pulso:
        existente["ultimoAccesoHLV"] = fecha_hora_ve
        existente["ultimo_pulso_ts"] = ahora_ts
        existente["ip"] = ip_cliente
        existente["dispositivo"] = dispositivo_str
        registro = existente
    else:
        registro = {
            "sid": sid,
            "usuario": usr_key,
            "rol": rol,
            "rol_etiqueta": rol_etiqueta,
            "redi": redi,
            "jerarquia": jerarquia,
            "nombres": nombres,
            "apellidos": apellidos,
            "cedula": cedula,
            "fechaHora": existente["fechaHora"] if (existente and es_pulso) else fecha_hora_ve,
            "ultimoAccesoHLV": fecha_hora_ve,
            "ultimo_pulso_ts": ahora_ts,
            "ip": ip_cliente,
            "dispositivo": dispositivo_str,
            "revocada": False,
        }
        bitacora = [x for x in bitacora if str(x.get("sid") or "") != sid]
        bitacora.insert(0, registro)

    guardar_bitacora_sesiones(bitacora)
    SESIONES_VIVAS_MEM[sid] = registro
    return registro


@router_repliegue.post("/sesiones/login")
async def iniciar_sesion_utee(datos: SolicitudLoginUTEE, request: Request):
    usr_key = _normalizar_usuario(datos.usuario)
    tz_ve = timezone(timedelta(hours=-4))
    fecha_hora_ve = datetime.now(tz_ve).strftime("%d/%m/%Y %H:%M:%S")
    xff = request.headers.get("x-forwarded-for", "")
    ip_cliente = xff.split(",")[0].strip() if xff else (request.client.host if request.client else "Local")
    equipo = describir_dispositivo_ua(request.headers.get("user-agent", ""))
    disp_tag = datos.dispositivo_id.strip()[:18] or "DISP"
    cedula = limpiar_cedula(datos.cedula)

    cuenta = _validar_credencial_unificada(usr_key, datos.password.strip(), cedula)
    if not cuenta:
        bitacora = cargar_bitacora_sesiones()
        bitacora.insert(0, {
            "sid": "",
            "usuario": usr_key,
            "rol": usr_key,
            "rol_etiqueta": f"⛔ CLAVE FALLIDA • {usr_key.upper()}",
            "redi": "ALERTA SEGURIDAD",
            "jerarquia": datos.jerarquia.strip(),
            "nombres": datos.nombres.strip() or "Intento",
            "apellidos": datos.apellidos.strip() or "Fallido",
            "cedula": cedula or "N/D",
            "fechaHora": fecha_hora_ve,
            "ip": ip_cliente,
            "dispositivo": f"{equipo} • [{disp_tag}]",
            "bloqueo": True,
        })
        guardar_bitacora_sesiones(bitacora)
        raise HTTPException(status_code=401, detail="Usuario o contraseña incorrectos.")

    nombres = datos.nombres.strip()
    apellidos = datos.apellidos.strip()
    jerarquia = datos.jerarquia.strip()
    if not nombres or not apellidos or not jerarquia or not cedula:
        raise HTTPException(
            status_code=400,
            detail="Complete grado/jerarquía, nombres, apellidos y cédula del responsable."
        )

    if cuenta["rol"] == "redi":
        if datos.lat is None or datos.lng is None:
            bitacora = cargar_bitacora_sesiones()
            bitacora.insert(0, {
                "sid": "",
                "usuario": usr_key,
                "rol": cuenta["rol"],
                "rol_etiqueta": f"⛔ BLOQUEADO SIN GPS • {cuenta['redi']}",
                "redi": cuenta["redi"],
                "jerarquia": jerarquia,
                "nombres": nombres,
                "apellidos": apellidos,
                "cedula": cedula,
                "fechaHora": fecha_hora_ve,
                "ip": ip_cliente,
                "dispositivo": f"{equipo} • [{disp_tag}]",
                "bloqueo": True,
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
                "sid": "",
                "usuario": usr_key,
                "rol": cuenta["rol"],
                "rol_etiqueta": f"⛔ BLOQUEADO FUERA DE TERRITORIO • {cuenta['redi']}",
                "redi": cuenta["redi"],
                "jerarquia": jerarquia,
                "nombres": nombres,
                "apellidos": apellidos,
                "cedula": cedula,
                "fechaHora": fecha_hora_ve,
                "ip": ip_cliente,
                "dispositivo": f"{equipo} • GPS ({datos.lat:.4f}, {datos.lng:.4f}) • [{disp_tag}]",
                "bloqueo": True,
            })
            guardar_bitacora_sesiones(bitacora)
            raise HTTPException(
                status_code=403,
                detail=f"Acceso bloqueado para evitar fuga de información: Su ubicación física actual no pertenece a {cuenta['redi']}. Intento registrado en bitácora."
            )

    coord_txt = f" • GPS ({datos.lat:.4f}, {datos.lng:.4f})" if (datos.lat is not None and datos.lng is not None) else ""
    sid = _generar_sid_dispositivo(usr_key, cedula, disp_tag, ip_cliente)

    bit_prev = cargar_bitacora_sesiones()
    for b_item in bit_prev:
        if str(b_item.get("sid") or "") == sid:
            b_item["revocada"] = False
    guardar_bitacora_sesiones(bit_prev)

    _registrar_o_actualizar_sesion_bitacora(
        sid=sid,
        usr_key=usr_key,
        rol=cuenta["rol"],
        rol_etiqueta=cuenta["etiqueta"],
        redi=cuenta["redi"],
        jerarquia=jerarquia,
        nombres=nombres,
        apellidos=apellidos,
        cedula=cedula,
        equipo=equipo,
        ip_cliente=ip_cliente,
        disp_tag=disp_tag,
        coord_txt=coord_txt,
        es_pulso=False,
    )

    return {
        "ok": True,
        "sid": sid,
        "perfil": {
            "sid": sid,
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

@router_repliegue.post("/sesiones/pulso")
async def pulso_sesion_activa_utee(request: Request):
    """Mantiene registrados y visibles en tiempo real a todas las PC y teléfonos conectados."""
    body = await request.json()
    usr_key = _normalizar_usuario(body.get("usuario") or request.headers.get("x-usuario-utee"))
    clave = str(body.get("clave") or request.headers.get("x-clave-utee") or "").strip()
    cedula = limpiar_cedula(body.get("cedula") or "")
    xff = request.headers.get("x-forwarded-for", "")
    ip_cliente = xff.split(",")[0].strip() if xff else (request.client.host if request.client else "Local")
    equipo = describir_dispositivo_ua(request.headers.get("user-agent", ""))
    disp_tag = str(body.get("dispositivo_id") or "DISP").strip()[:18]

    sid = str(body.get("sid") or "").strip() or _generar_sid_dispositivo(usr_key or "operador", cedula, disp_tag, ip_cliente)

    bitacora = cargar_bitacora_sesiones()
    for s in bitacora:
        if str(s.get("sid") or "") == sid and bool(s.get("revocada")):
            return {"ok": False, "revocada": True, "detail": "Sesión revocada por Mando UTEE."}

    cuenta = None
    if usr_key and clave:
        try:
            cuenta = _validar_credencial_unificada(usr_key, clave, cedula)
        except HTTPException:
            return {"ok": False, "revocada": True, "detail": "Usuario suspendido."}

    rol = cuenta["rol"] if cuenta else str(body.get("rol") or usr_key or "operador")
    etiqueta = cuenta["etiqueta"] if cuenta else str(body.get("etiqueta") or rol.upper())
    redi = cuenta["redi"] if cuenta else str(body.get("redi") or "NIVEL CENTRAL")

    reg = _registrar_o_actualizar_sesion_bitacora(
        sid=sid,
        usr_key=usr_key or rol,
        rol=rol,
        rol_etiqueta=etiqueta,
        redi=redi,
        jerarquia=str(body.get("jerarquia") or "Operador").strip(),
        nombres=str(body.get("nombres") or "Efectivo").strip(),
        apellidos=str(body.get("apellidos") or "").strip(),
        cedula=cedula or "N/D",
        equipo=equipo,
        ip_cliente=ip_cliente,
        disp_tag=disp_tag,
        es_pulso=True,
    )
    return {"ok": True, "sid": sid, "revocada": bool(reg.get("revocada"))}


@router_repliegue.get("/sesiones/guardia-actual")
async def obtener_guardia_sala_actual():
    for s in cargar_bitacora_sesiones():
        rol_s = str(s.get("rol") or "").strip().lower()
        usu_s = str(s.get("usuario") or "").strip().lower()
        etq_s = str(s.get("rol_etiqueta") or "").strip().lower()
        if "⛔" in etq_s or "bloqueado" in etq_s or "fallida" in etq_s or bool(s.get("revocada")):
            continue
        if rol_s == "sala_situacional" or usu_s == "sala_situacional":
            return {
                "ok": True,
                "guardia": {
                    "jerarquia": s.get("jerarquia", ""),
                    "nombres": s.get("nombres", ""),
                    "apellidos": s.get("apellidos", ""),
                    "cedula": s.get("cedula", ""),
                    "fechaHora": s.get("fechaHora", ""),
                },
            }
    return {"ok": True, "guardia": None}


@router_repliegue.get("/sesiones/bitacora")
async def obtener_bitacora_sesiones(
    x_usuario_utee: Optional[str] = Header(default=None),
    x_clave_utee: Optional[str] = Header(default=None)
):
    sesion = _autenticar_headers(x_usuario_utee, x_clave_utee)
    if not sesion or sesion["rol"] not in ("creador", "comandante"):
        raise HTTPException(status_code=403, detail="Bitácora reservada únicamente para Comandante y Creadora.")

    registros = cargar_bitacora_sesiones()
    ahora_ts = int(time.time())
    activas = [
        {"sid": r.get("sid"), "usuario": r.get("usuario"), "revocada": bool(r.get("revocada"))}
        for r in registros
        if r.get("sid")
        and not bool(r.get("revocada"))
        and (ahora_ts - int(r.get("ultimo_pulso_ts") or 0)) <= TTL_SESION_ACTIVA_SEG
    ]
    bloqueos = sum(
        1 for r in registros
        if bool(r.get("bloqueo")) or "⛔" in str(r.get("rol_etiqueta") or "")
    )
    return {
        "ok": True,
        "registros": registros,
        "sesiones_activas": activas,
        "bloqueos_activos": bloqueos,
    }


@router_repliegue.post("/sesiones/revocar")
async def revocar_sesion_por_sid(
    request: Request,
    x_usuario_utee: Optional[str] = Header(default=None),
    x_clave_utee: Optional[str] = Header(default=None)
):
    sesion = _autenticar_headers(x_usuario_utee, x_clave_utee)
    if not sesion or sesion["rol"] not in ("creador", "comandante"):
        raise HTTPException(status_code=403, detail="Solo Creadora y Comandante pueden revocar sesiones.")
    body = await request.json()
    sid = str(body.get("sid") or "").strip()
    if not sid:
        raise HTTPException(status_code=400, detail="Falta SID de sesión.")
    bitacora = cargar_bitacora_sesiones()
    encontrada = False
    for r in bitacora:
        if str(r.get("sid") or "") == sid:
            r["revocada"] = True
            encontrada = True
    guardar_bitacora_sesiones(bitacora)
    if sid in SESIONES_VIVAS_MEM:
        SESIONES_VIVAS_MEM[sid]["revocada"] = True
    return {"ok": True, "revocada": encontrada}


@router_repliegue.get("/nomina")
async def obtener_nomina_repliegue(
    x_usuario_utee: Optional[str] = Header(default=None),
    x_clave_utee: Optional[str] = Header(default=None)
):
    sesion = _autenticar_headers(x_usuario_utee, x_clave_utee)
    if not sesion or sesion["rol"] != "creador":
        raise HTTPException(status_code=403, detail="La Nómina de Repliegue está reservada exclusivamente a la Creadora.")
    data = cargar_nomina()
    personal = data.get("personal", [])
    return {
        "ok": True,
        "vinculacion_abierta": bool(data.get("vinculacion_abierta", False)),
        "nomina": personal,
        "registros": personal,
    }


@router_repliegue.post("/nomina")
async def actualizar_nomina_repliegue(
    request: Request,
    x_usuario_utee: Optional[str] = Header(default=None),
    x_clave_utee: Optional[str] = Header(default=None)
):
    sesion = _autenticar_headers(x_usuario_utee, x_clave_utee)
    if not sesion or sesion["rol"] != "creador":
        raise HTTPException(status_code=403, detail="La Nómina de Repliegue está reservada exclusivamente a la Creadora.")

    body = await request.json()
    lista_entrante = (
        body.get("nomina")
        if isinstance(body.get("nomina"), list)
        else (body.get("registros") or body.get("personal") or [])
    )

    actual = cargar_nomina()
    personal_actual = actual.get("personal", []) if isinstance(actual.get("personal"), list) else []

    if not lista_entrante and personal_actual and not bool(body.get("confirmar_vaciar")):
        return {
            "ok": True,
            "nomina": personal_actual,
            "registros": personal_actual,
            "aviso": "Se conservó la nómina existente para evitar borrado accidental."
        }

    prev_por_ced = {
        limpiar_cedula(p.get("cedula", "")): p
        for p in personal_actual
        if isinstance(p, dict) and limpiar_cedula(p.get("cedula", ""))
    }
    prev_por_num = {
        str(p.get("numero")): p
        for p in personal_actual
        if isinstance(p, dict) and p.get("numero") is not None
    }

    nueva_lista = []
    for idx, item in enumerate(lista_entrante, start=1):
        if not isinstance(item, dict):
            continue
        ced = limpiar_cedula(item.get("cedula", ""))
        try:
            num = int(item.get("numero") or idx)
            if num < 1:
                num = idx
        except Exception:
            num = idx

        prev = prev_por_ced.get(ced) or prev_por_num.get(str(num)) or {}
        chat_id_val = item.get("chat_id") if item.get("chat_id") not in (None, "") else prev.get("chat_id")
        try:
            if chat_id_val not in (None, ""):
                chat_id_val = int(str(chat_id_val).strip())
        except ValueError:
            pass

        nueva_lista.append({
            "numero": num,
            "cedula": ced or limpiar_cedula(prev.get("cedula", "")),
            "nombre": str(item.get("nombre") or prev.get("nombre") or "").strip(),
            "grado": str(item.get("grado") or prev.get("grado") or "").strip(),
            "redi": str(item.get("redi") or item.get("unidad") or prev.get("redi") or "NIVEL CENTRAL").strip(),
            "cuadrilla": str(item.get("cuadrilla") or item.get("redi") or prev.get("cuadrilla") or "Operativo").strip(),
            "chat_id": chat_id_val,
            "activo": bool(item.get("activo", True)),
        })

    if "vinculacion_abierta" in body:
        actual["vinculacion_abierta"] = bool(body["vinculacion_abierta"])

    actual["personal"] = nueva_lista
    guardar_nomina(actual)
    despertar_bot_si_requerido()
    return {"ok": True, "nomina": actual["personal"], "registros": actual["personal"]}

@router_repliegue.get("/estado")
async def obtener_estado_repliegue():
    est = cargar_estado()
    return {"ok": True, **est, "repliegue_activo_reserva": bool(est.get("activo"))}

@router_repliegue.post("/ordenar")
async def ordenar_repliegue_comandante(
    orden: OrdenRepliegue,
    x_usuario_utee: Optional[str] = Header(default=None),
    x_clave_utee: Optional[str] = Header(default=None),
):
    sesion = _autenticar_headers(x_usuario_utee, x_clave_utee)
    if not sesion or sesion["rol"] not in ("comandante", "creador"):
        raise HTTPException(
            status_code=403,
            detail="Orden de repliegue reservada exclusivamente al Comandante y Creadora."
        )

    estado = cargar_estado()
    estado["activo"] = True
    estado["inicio_ts"] = int(time.time())
    estado["punto_encuentro"] = {
        "lat": float(orden.lat),
        "lng": float(orden.lng),
        "precision_m": float(orden.precision_m or 15.0),
    }
    estado["posiciones"] = {}
    guardar_estado(estado)
    despertar_bot_si_requerido()

    nomina = cargar_nomina()
    enviados = 0
    reply_markup_repliegue = {
        "keyboard": [
            [{"text": "✅ CONFIRMAR REPLIEGUE", "request_location": True}]
        ],
        "resize_keyboard": True,
        "one_time_keyboard": False,
        "is_persistent": True,
    }
    for p in nomina.get("personal", []):
        cid = p.get("chat_id")
        if not cid:
            continue
        texto_orden = (
            "🚨 ORDEN DE REPLIEGUE INMEDIATO — UTEE SUCRE\n"
            f"Unidad: #{p.get('numero')} · {p.get('nombre')}\n\n"
            f"Diríjase al Punto de Encuentro ({orden.lat:.5f}, {orden.lng:.5f}).\n"
            f"🗺️ Mapa: https://maps.google.com/?q={orden.lat:.6f},{orden.lng:.6f}\n\n"
            "1️⃣ Pulse abajo '✅ CONFIRMAR REPLIEGUE' para enviar su ubicación inmediata.\n"
            "2️⃣ En desplazamiento: clip (📎) → Ubicación → Tiempo real (1 h) y guarde el teléfono."
        )
        res = await tg_api(
            "sendMessage",
            {
                "chat_id": cid,
                "text": texto_orden,
                "reply_markup": reply_markup_repliegue,
            },
        )
        if res.get("ok"):
            enviados += 1

    return {
        "ok": True,
        "activo": True,
        "punto_encuentro": estado["punto_encuentro"],
        "notificados": enviados,
    }


@router_repliegue.post("/finalizar")
async def finalizar_repliegue_comandante(
    x_usuario_utee: Optional[str] = Header(default=None),
    x_clave_utee: Optional[str] = Header(default=None),
):
    sesion = _autenticar_headers(x_usuario_utee, x_clave_utee)
    if not sesion or sesion["rol"] not in ("comandante", "creador"):
        raise HTTPException(
            status_code=403,
            detail="Finalización reservada exclusivamente al Comandante y Creadora."
        )

    estado = cargar_estado()
    estado["activo"] = False
    guardar_estado(estado)
    return {"ok": True, "activo": False}


# ==============================================================================
# COMPENDIO HISTÓRICO PERMANENTE DE EVENTOS POR DÍA (DESDE INICIO DEL PROYECTO)
# ==============================================================================
FECHA_INICIO_PROYECTO = "2026-11-01"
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

    url_ve = (
        f"https://earthquake.usgs.gov/fdsnws/event/1/query?format=geojson"
        f"&starttime={FECHA_INICIO_PROYECTO}&minlatitude=0.6&maxlatitude=15.8"
        f"&minlongitude=-73.8&maxlongitude=-58.8&minmagnitude=2.5&limit=550"
    )
    url_glob = (
        f"https://earthquake.usgs.gov/fdsnws/event/1/query?format=geojson"
        f"&starttime={FECHA_INICIO_PROYECTO}&minmagnitude=4.9&limit=900"
    )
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


@router_repliegue.post("/compendio-eventos/eliminar")
async def eliminar_evento_de_compendio_disco(
    request: Request,
    x_usuario_utee: Optional[str] = Header(default=None),
    x_clave_utee: Optional[str] = Header(default=None)
):
    sesion = _autenticar_headers(x_usuario_utee, x_clave_utee)
    if not sesion or sesion["rol"] != "creador":
        raise HTTPException(status_code=403, detail="Solo la Creadora puede depurar el compendio en disco.")
    body = await request.json()
    id_b = str(body.get("id") or "").strip().lower()
    tit_b = _norm_txt(body.get("titulo") or "")
    ubi_b = _norm_txt(body.get("ubicacion") or "")
    modo_b = str(body.get("modo") or "").upper()

    actual = _cargar_compendio_disco().get("eventos", [])
    restantes = []
    for ev in actual:
        ev_id = str(ev.get("id") or "").strip().lower()
        ev_tit = _norm_txt(ev.get("titulo") or "")
        ev_ubi = _norm_txt(ev.get("ubicacion") or "")
        ev_cat = str(ev.get("categoria") or "").upper()
        if modo_b == "NO_VERIFICABLES" and (_PRUEBA_RE.search(f"{ev_tit} {ev_ubi}") or not ev.get("coordenadas")):
            continue
        if modo_b.startswith("CAT:") and modo_b[4:] in f"{ev_cat} {ev_tit.upper()}":
            continue
        if id_b and ev_id == id_b:
            continue
        if tit_b and (ev_tit == tit_b or tit_b in ev_tit) and (not ubi_b or ubi_b[:16] in ev_ubi or ev_ubi[:16] in ubi_b):
            continue
        restantes.append(ev)

    guardados = await asyncio.to_thread(_guardar_compendio_disco, restantes, None)
    return {"ok": True, "total": len(guardados)}


# === INICIO MOTOR PWA APP INSTALABLE UTEE ===
import base64 as _b64_pwa
import io as _io_pwa
import json as _json_pwa
import struct as _struct_pwa
import zlib as _zlib_pwa
from pathlib import Path as _PathPwa
from fastapi import Response as _ResponsePwa
from pydantic import BaseModel as _BaseModelPwa

_RUTA_ESCUDO_UTEE = _PathPwa(__file__).resolve().parent / "escudo.jpg"
_CACHE_ICONOS_PWA = {}


def _generar_icono_escudo_pil(tam: int, maskable: bool = False):
    try:
        from PIL import Image
        if not _RUTA_ESCUDO_UTEE.exists():
            return None
        with Image.open(_RUTA_ESCUDO_UTEE) as im:
            im_rgba = im.convert("RGBA")
            lienzo = Image.new("RGBA", (tam, tam), (7, 11, 20, 255))
            escala = int(tam * (0.76 if maskable else 0.90))
            resample = Image.Resampling.LANCZOS if hasattr(Image, "Resampling") else Image.LANCZOS
            im_rgba.thumbnail((escala, escala), resample)
            ox = (tam - im_rgba.width) // 2
            oy = (tam - im_rgba.height) // 2
            lienzo.paste(im_rgba, (ox, oy), im_rgba)
            buf = _io_pwa.BytesIO()
            lienzo.save(buf, format="PNG", optimize=True)
            return buf.getvalue()
    except Exception:
        return None


def _precargar_iconos_pil():
    for clave, tam, msk in (("192.png", 192, False), ("512.png", 512, False), ("512-maskable.png", 512, True)):
        if clave not in _CACHE_ICONOS_PWA:
            datos = _generar_icono_escudo_pil(tam, msk)
            if datos:
                _CACHE_ICONOS_PWA[clave] = datos


def _png_respaldo_utee(tam: int) -> bytes:
    def _chunk(tipo: bytes, datos: bytes) -> bytes:
        crc = _zlib_pwa.crc32(tipo + datos) & 0xFFFFFFFF
        return _struct_pwa.pack(">I", len(datos)) + tipo + datos + _struct_pwa.pack(">I", crc)

    ihdr = _struct_pwa.pack(">IIBBBBB", tam, tam, 8, 2, 0, 0, 0)
    borde = max(4, tam // 32)
    fila_borde = b"\x00" + (b"\xd4\xaf\x37" * tam)
    fila_centro = (
        b"\x00"
        + (b"\xd4\xaf\x37" * borde)
        + (b"\x07\x0b\x14" * (tam - 2 * borde))
        + (b"\xd4\xaf\x37" * borde)
    )
    filas = [fila_borde if (y < borde or y >= tam - borde) else fila_centro for y in range(tam)]
    idat = _zlib_pwa.compress(b"".join(filas), 6)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


_precargar_iconos_pil()


class _IconosCanvasPwa(_BaseModelPwa):
    png192: str
    png512: str
    png512m: str


@router_repliegue.get("/pwa-escudo-base.jpg")
async def servir_escudo_base_pwa():
    if _RUTA_ESCUDO_UTEE.exists():
        return _ResponsePwa(
            _RUTA_ESCUDO_UTEE.read_bytes(),
            media_type="image/jpeg",
            headers={"Cache-Control": "public, max-age=86400"},
        )
    return _ResponsePwa(status_code=404)


@router_repliegue.get("/pwa-estado-icono")
async def estado_icono_pwa():
    _precargar_iconos_pil()
    listo = all(k in _CACHE_ICONOS_PWA for k in ("192.png", "512.png", "512-maskable.png"))
    return {"escudo_listo": listo}


@router_repliegue.post("/pwa-cache-icono")
async def guardar_icono_canvas_pwa(datos: _IconosCanvasPwa):
    pares = (
        ("192.png", datos.png192),
        ("512.png", datos.png512),
        ("512-maskable.png", datos.png512m),
    )
    for clave, b64_str in pares:
        limpio = (b64_str or "").split(",")[-1].strip()
        if not limpio:
            continue
        raw = _b64_pwa.b64decode(limpio)
        if raw.startswith(b"\x89PNG\r\n\x1a\n") and len(raw) < 2_500_000:
            _CACHE_ICONOS_PWA[clave] = raw
    return {"ok": True}


@router_repliegue.get("/pwa-icon/{nombre_icono}")
async def servir_icono_pwa_utee(nombre_icono: str):
    _precargar_iconos_pil()
    if nombre_icono in _CACHE_ICONOS_PWA:
        return _ResponsePwa(
            _CACHE_ICONOS_PWA[nombre_icono],
            media_type="image/png",
            headers={"Cache-Control": "public, max-age=86400"},
        )
    tam = 192 if "192" in nombre_icono else 512
    return _ResponsePwa(
        _png_respaldo_utee(tam),
        media_type="image/png",
        headers={"Cache-Control": "no-store"},
    )


@router_repliegue.get("/manifest.json")
async def servir_manifest_pwa_utee():
    manifest = {
        "id": "/",
        "name": "UTEE | Centro de Comando y Sala Situacional",
        "short_name": "Sala UTEE",
        "description": "Plataforma de Monitoreo Situacional, Alertas y Repliegue Táctico UTEE",
        "lang": "es-VE",
        "start_url": "/",
        "scope": "/",
        "display": "standalone",
        "display_override": ["standalone", "fullscreen"],
        "orientation": "any",
        "background_color": "#070b14",
        "theme_color": "#070b14",
        "icons": [
            {
                "src": "/api/repliegue/pwa-icon/192.png",
                "sizes": "192x192",
                "type": "image/png",
                "purpose": "any",
            },
            {
                "src": "/api/repliegue/pwa-icon/512.png",
                "sizes": "512x512",
                "type": "image/png",
                "purpose": "any",
            },
            {
                "src": "/api/repliegue/pwa-icon/512-maskable.png",
                "sizes": "512x512",
                "type": "image/png",
                "purpose": "maskable",
            },
        ],
    }
    return _ResponsePwa(
        _json_pwa.dumps(manifest, ensure_ascii=False),
        media_type="application/manifest+json",
        headers={"Cache-Control": "no-cache"},
    )


CODIGO_SW_UTEE_JS = r"""
const CACHE_UTEE_PWA = "utee-sala-app-v1";
const ICONOS_BASE = [
  "/api/repliegue/pwa-icon/192.png",
  "/api/repliegue/pwa-icon/512.png"
];

self.addEventListener("install", (event) => {
  self.skipWaiting();
  event.waitUntil(
    caches.open(CACHE_UTEE_PWA).then((c) => c.addAll(ICONOS_BASE)).catch(() => {})
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE_UTEE_PWA).map((k) => caches.delete(k)))
    ).then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);

  if (url.pathname.startsWith("/api/") && !url.pathname.includes("/pwa-icon/")) {
    return;
  }

  event.respondWith(
    fetch(req)
      .then((res) => {
        if (res && res.status === 200 && url.origin === self.location.origin) {
          const copia = res.clone();
          caches.open(CACHE_UTEE_PWA).then((c) => c.put(req, copia)).catch(() => {});
        }
        return res;
      })
      .catch(() => caches.match(req))
  );
});
"""


@router_repliegue.get("/sw.js")
async def servir_service_worker_utee():
    return _ResponsePwa(
        CODIGO_SW_UTEE_JS,
        media_type="application/javascript",
        headers={
            "Service-Worker-Allowed": "/",
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
        },
    )


PARCHE_PWA_INSTALABLE_UTEE_JS = r"""
(function activarAppInstalableUTEE() {
    if (window._uteePwaInstalableActiva) return;
    window._uteePwaInstalableActiva = true;

    let eventoInstalacionDiferido = null;

    function esAppYaInstalada() {
        return Boolean(
            window.matchMedia?.("(display-mode: standalone)").matches ||
            window.matchMedia?.("(display-mode: fullscreen)").matches ||
            window.navigator?.standalone === true
        );
    }

    function esDispositivoIOS() {
        const ua = window.navigator.userAgent || "";
        return /iPhone|iPad|iPod/i.test(ua) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
    }

    window.addEventListener("beforeinstallprompt", (e) => {
        e.preventDefault();
        eventoInstalacionDiferido = e;
        actualizarVisibilidadBannerInstalacion();
    });

    window.addEventListener("appinstalled", () => {
        eventoInstalacionDiferido = null;
        document.getElementById("uteeBannerInstalarPwa")?.remove();
        document.getElementById("btnUteeHeaderInstalarApp")?.remove();
    });

    function asegurarMetaTagsPantallaCompleta() {
        const head = document.head || document.documentElement;
        const metas = [
            ["meta", "name", "theme-color", "#070b14"],
            ["meta", "name", "mobile-web-app-capable", "yes"],
            ["meta", "name", "apple-mobile-web-app-capable", "yes"],
            ["meta", "name", "apple-mobile-web-app-status-bar-style", "black-translucent"],
            ["meta", "name", "apple-mobile-web-app-title", "Sala UTEE"]
        ];
        metas.forEach(([tag, attr, nombre, contenido]) => {
            let el = head.querySelector(`${tag}[${attr}="${nombre}"]`);
            if (!el) {
                el = document.createElement(tag);
                el.setAttribute(attr, nombre);
                head.appendChild(el);
            }
            el.setAttribute("content", contenido);
        });

        let touchIcon = head.querySelector('link[rel="apple-touch-icon"]');
        if (!touchIcon) {
            touchIcon = document.createElement("link");
            touchIcon.rel = "apple-touch-icon";
            touchIcon.sizes = "192x192";
            head.appendChild(touchIcon);
        }
        touchIcon.href = "/api/repliegue/pwa-icon/192.png";
    }

    function dibujarEscudoEnCanvas(img, tam, maskable) {
        const cv = document.createElement("canvas");
        cv.width = tam;
        cv.height = tam;
        const ctx = cv.getContext("2d");
        ctx.fillStyle = "#070b14";
        ctx.fillRect(0, 0, tam, tam);

        const maxLado = Math.round(tam * (maskable ? 0.76 : 0.90));
        const ratio = Math.min(maxLado / img.naturalWidth, maxLado / img.naturalHeight);
        const w = Math.round(img.naturalWidth * ratio);
        const h = Math.round(img.naturalHeight * ratio);
        const x = Math.round((tam - w) / 2);
        const y = Math.round((tam - h) / 2);
        ctx.drawImage(img, x, y, w, h);
        return cv.toDataURL("image/png");
    }

    async function sincronizarIconosEscudoConServidor() {
        try {
            const r = await fetch("/api/repliegue/pwa-estado-icono");
            if (r.ok) {
                const d = await r.json();
                if (d.escudo_listo) return;
            }
        } catch (_) {}

        await new Promise((resolve) => {
            const img = new Image();
            img.crossOrigin = "anonymous";
            img.onload = async () => {
                try {
                    const payload = {
                        png192: dibujarEscudoEnCanvas(img, 192, false),
                        png512: dibujarEscudoEnCanvas(img, 512, false),
                        png512m: dibujarEscudoEnCanvas(img, 512, true)
                    };
                    await fetch("/api/repliegue/pwa-cache-icono", {
                        method: "POST",
                        headers: { "Content-Type": "application/json" },
                        body: JSON.stringify(payload)
                    });
                } catch (_) {}
                resolve();
            };
            img.onerror = () => resolve();
            img.src = "/api/repliegue/pwa-escudo-base.jpg";
        });
    }

    function conectarManifestYServiceWorker() {
        const head = document.head || document.documentElement;
        let linkM = head.querySelector('link[rel="manifest"]');
        if (!linkM) {
            linkM = document.createElement("link");
            linkM.rel = "manifest";
            linkM.href = "/api/repliegue/manifest.json";
            head.appendChild(linkM);
        }
        if ("serviceWorker" in navigator) {
            navigator.serviceWorker.register("/api/repliegue/sw.js", { scope: "/" }).catch(() => {});
        }
    }

    function inyectarEstilosPwa() {
        if (document.getElementById("uteeEstilosPwaInstalable")) return;
        const st = document.createElement("style");
        st.id = "uteeEstilosPwaInstalable";
        st.textContent = `
            @media all and (display-mode: standalone), all and (display-mode: fullscreen) {
                body {
                    overscroll-behavior-y: contain;
                    padding-bottom: env(safe-area-inset-bottom, 0px);
                }
                #uteeBannerInstalarPwa,
                #btnUteeHeaderInstalarApp {
                    display: none !important;
                }
            }
            #uteeBannerInstalarPwa {
                position: fixed;
                top: 10px;
                left: 10px;
                right: 10px;
                max-width: 460px;
                margin: 0 auto;
                z-index: 2147483640;
                background: linear-gradient(135deg, #0b1324, #132342);
                border: 1px solid #38bdf8;
                border-radius: 12px;
                padding: 10px 12px;
                box-shadow: 0 10px 28px rgba(0, 0, 0, 0.65);
                display: none;
                align-items: center;
                gap: 10px;
                color: #f8fafc;
                font-family: system-ui, -apple-system, sans-serif;
            }
            #uteeBannerInstalarPwa.visible {
                display: flex;
            }
            #btnUteeHeaderInstalarApp {
                background: linear-gradient(135deg, #0284c7, #0ea5e9);
                color: #ffffff;
                border: 1px solid #7dd3fc;
                border-radius: 7px;
                padding: 5px 10px;
                font-size: 0.74rem;
                font-weight: 800;
                cursor: pointer;
                display: inline-flex;
                align-items: center;
                gap: 5px;
                white-space: nowrap;
            }
            #uteeModalGuiaPwa {
                position: fixed;
                inset: 0;
                z-index: 2147483646;
                background: rgba(4, 8, 16, 0.82);
                display: flex;
                align-items: center;
                justify-content: center;
                padding: 18px;
            }
        `;
        (document.head || document.documentElement).appendChild(st);
    }

    function mostrarModalGuiaManual() {
        document.getElementById("uteeModalGuiaPwa")?.remove();
        const ios = esDispositivoIOS();
        const pasosHtml = ios
            ? '1. Toque el ícono <b>Compartir (⬆️)</b> en la barra de Safari.<br>2. Seleccione <b>"Agregar a pantalla de inicio"</b> y pulse <b>Agregar</b>.'
            : '1. Toque el menú <b>⋮</b> (esquina superior derecha de Chrome).<br>2. Seleccione <b>"Instalar aplicación"</b> o <b>"Agregar a la pantalla principal"</b>.';

        const modal = document.createElement("div");
        modal.id = "uteeModalGuiaPwa";
        modal.innerHTML =
            '<div style="background:#0f172a;border:1px solid #38bdf8;border-radius:14px;padding:18px;max-width:340px;width:100%;color:#f1f5f9;font-family:system-ui,sans-serif;text-align:center;box-shadow:0 12px 32px rgba(0,0,0,0.7);">' +
                '<img src="/api/repliegue/pwa-escudo-base.jpg" alt="UTEE" style="width:58px;height:58px;object-fit:contain;border-radius:12px;border:1px solid #334155;background:#070b14;padding:4px;margin-bottom:8px;">' +
                '<div style="font-size:0.92rem;font-weight:800;color:#7dd3fc;margin-bottom:8px;">INSTALAR APP OFICIAL UTEE</div>' +
                '<div style="font-size:0.8rem;color:#cbd5e1;line-height:1.5;text-align:left;background:#070b14;padding:12px;border-radius:9px;border:1px solid #1e293b;margin-bottom:12px;">' +
                    pasosHtml +
                '</div>' +
                '<button type="button" id="btnCerrarGuiaPwaUtee" style="width:100%;min-height:40px;border-radius:8px;border:1px solid #38bdf8;background:#0284c7;color:#fff;font-weight:800;cursor:pointer;">ENTENDIDO</button>' +
            '</div>';
        document.body.appendChild(modal);
        document.getElementById("btnCerrarGuiaPwaUtee")?.addEventListener("click", () => modal.remove());
        modal.addEventListener("click", (ev) => { if (ev.target === modal) modal.remove(); });
    }

    async function ejecutarInstalacionApp() {
        if (!eventoInstalacionDiferido && !esDispositivoIOS()) {
            for (let i = 0; i < 7; i++) {
                await new Promise((r) => setTimeout(r, 200));
                if (eventoInstalacionDiferido) break;
            }
        }
        if (eventoInstalacionDiferido) {
            try {
                eventoInstalacionDiferido.prompt();
                const res = await eventoInstalacionDiferido.userChoice;
                if (res && res.outcome === "accepted") {
                    eventoInstalacionDiferido = null;
                    document.getElementById("uteeBannerInstalarPwa")?.remove();
                }
                return;
            } catch (_) {}
        }
        mostrarModalGuiaManual();
    }

    function actualizarVisibilidadBannerInstalacion() {
        if (esAppYaInstalada() || !document.body) return;
        inyectarEstilosPwa();

        const barraAuth = document.querySelector(".auth-bar");
        if (barraAuth && !document.getElementById("btnUteeHeaderInstalarApp")) {
            const btnH = document.createElement("button");
            btnH.type = "button";
            btnH.id = "btnUteeHeaderInstalarApp";
            btnH.textContent = "📲 Instalar App";
            btnH.addEventListener("click", ejecutarInstalacionApp);
            barraAuth.appendChild(btnH);
        }

        const esMovil = window.innerWidth <= 950;
        if (!esMovil || window.sessionStorage?.getItem("utee_banner_pwa_cerrado") === "1") return;

        let banner = document.getElementById("uteeBannerInstalarPwa");
        if (!banner) {
            banner = document.createElement("div");
            banner.id = "uteeBannerInstalarPwa";
            banner.innerHTML =
                '<img src="/api/repliegue/pwa-escudo-base.jpg" alt="Escudo UTEE" style="width:42px;height:42px;border-radius:9px;object-fit:contain;background:#070b14;border:1px solid #334155;padding:2px;flex-shrink:0;">' +
                '<div style="flex:1;min-width:0;line-height:1.25;">' +
                    '<div style="font-size:0.8rem;font-weight:800;color:#f8fafc;">App Sala Situacional UTEE</div>' +
                    '<div style="font-size:0.71rem;color:#94a3b8;">Instalar con escudo oficial a pantalla completa</div>' +
                '</div>' +
                '<button type="button" id="btnAccionInstalarBannerUtee" style="background:linear-gradient(135deg,#059669,#10b981);color:#fff;border:1px solid #6ee7b7;border-radius:8px;padding:8px 12px;font-size:0.76rem;font-weight:800;cursor:pointer;flex-shrink:0;">📲 INSTALAR</button>' +
                '<button type="button" id="btnCerrarBannerPwaUtee" aria-label="Cerrar" style="background:transparent;border:none;color:#94a3b8;font-size:1rem;font-weight:800;padding:4px 6px;cursor:pointer;flex-shrink:0;">✕</button>';
            document.body.appendChild(banner);

            document.getElementById("btnAccionInstalarBannerUtee")?.addEventListener("click", ejecutarInstalacionApp);
            document.getElementById("btnCerrarBannerPwaUtee")?.addEventListener("click", () => {
                try { window.sessionStorage?.setItem("utee_banner_pwa_cerrado", "1"); } catch (_) {}
                banner.classList.remove("visible");
            });
        }
        banner.classList.add("visible");
    }

    async function iniciarMotorPwa() {
        asegurarMetaTagsPantallaCompleta();
        inyectarEstilosPwa();
        await sincronizarIconosEscudoConServidor();
        conectarManifestYServiceWorker();
        actualizarVisibilidadBannerInstalacion();
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", iniciarMotorPwa);
    } else {
        iniciarMotorPwa();
    }
    window.addEventListener("resize", actualizarVisibilidadBannerInstalacion);
})();
"""

@router_repliegue.post("/nomina/vinculacion/{estado}")
async def cambiar_estado_vinculacion_nomina(estado: int, request: Request):
    abierta = estado == 1
    base_dir = Path(__file__).resolve().parent

    # 1. Guardar estado en vinculacion_estado.json
    ruta_estado = base_dir / "vinculacion_estado.json"
    ruta_estado.write_text(
        json.dumps({"vinculacion_abierta": abierta}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    # 2. Actualizar también repliegue_nomina.json si existe (o si existen los helpers)
    ruta_nomina = base_dir / "repliegue_nomina.json"
    if "cargar_nomina" in globals() and "guardar_nomina" in globals():
        try:
            nom = cargar_nomina()
            if isinstance(nom, dict):
                nom["vinculacion_abierta"] = abierta
                guardar_nomina(nom)
        except Exception as e:
            print(f"[Vinculación Nomina helper] {e}")
    elif ruta_nomina.exists():
        try:
            nom = json.loads(ruta_nomina.read_text(encoding="utf-8"))
            if isinstance(nom, dict):
                nom["vinculacion_abierta"] = abierta
                ruta_nomina.write_text(
                    json.dumps(nom, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
        except Exception as e:
            print(f"[Vinculación Nomina JSON] {e}")

    # 3. Despertar el bot de Telegram si la función existe en modulo_repliegue.py
    if abierta and "despertar_bot_si_requerido" in globals():
        try:
            despertar_bot_si_requerido()
        except Exception as e:
            print(f"[Despertar Bot] {e}")

    return {"ok": True, "vinculacion_abierta": abierta}


@router_repliegue.get("/nomina/vinculacion")
async def obtener_estado_vinculacion_nomina():
    base_dir = Path(__file__).resolve().parent
    ruta_estado = base_dir / "vinculacion_estado.json"
    if ruta_estado.exists():
        try:
            data = json.loads(ruta_estado.read_text(encoding="utf-8"))
            return {"ok": True, "vinculacion_abierta": bool(data.get("vinculacion_abierta"))}
        except Exception:
            pass
    return {"ok": True, "vinculacion_abierta": False}

if "PARCHE_UI_MAPA_REPLIEGUE_JS" in globals():
    PARCHE_UI_MAPA_REPLIEGUE_JS = PARCHE_UI_MAPA_REPLIEGUE_JS + "\n;\n" + PARCHE_PWA_INSTALABLE_UTEE_JS
# === FIN MOTOR PWA APP INSTALABLE UTEE ===

# ==============================================================================
# BLINDAJE CREADORA + PERSISTENCIA GIST INALTERABLE DE BITÁCORA DE SESIONES
# ==============================================================================
GIST_FILENAME_SESIONES = "utee_bitacora_sesiones_backup.json"
_SESIONES_HIDRATADAS_GIST = False
_CACHE_BORRADOS_SESIONES: set[str] = set()


def _es_solo_creadora_headers(usr: Optional[str], clv: Optional[str]) -> bool:
    sesion = _autenticar_headers(usr, clv)
    return bool(sesion and sesion.get("rol") == "creador")


def _leer_sesiones_desde_gist_sync() -> List[Dict[str, Any]]:
    if not GIST_TOKEN_NOMINA:
        return []
    gist_id = _buscar_o_crear_gist_nomina_sync(None)
    if not gist_id:
        return []
    headers = {
        "Authorization": f"Bearer {GIST_TOKEN_NOMINA}",
        "Accept": "application/vnd.github+json",
        "User-Agent": "UTEE-SalaSituacional/1.0",
    }
    try:
        req = urllib.request.Request(f"https://api.github.com/gists/{gist_id}", headers=headers, method="GET")
        with urllib.request.urlopen(req, timeout=12) as resp:
            info = json.loads(resp.read().decode("utf-8"))
            archivo = (info.get("files") or {}).get(GIST_FILENAME_SESIONES) or {}
            raw = archivo.get("content")
            if raw:
                datos = json.loads(raw)
                if isinstance(datos, list):
                    return datos
                if isinstance(datos, dict) and isinstance(datos.get("registros"), list):
                    for k_b in datos.get("eliminados_creadora", []):
                        _CACHE_BORRADOS_SESIONES.add(str(k_b))
                    return datos["registros"]
    except Exception as e:
        print(f"[Gist Leer Sesiones] {e}")
    return []


def _subir_sesiones_a_gist_sync(registros: List[Dict[str, Any]]) -> None:
    if not GIST_TOKEN_NOMINA:
        return
    gist_id = _buscar_o_crear_gist_nomina_sync("{}")
    if not gist_id:
        return
    headers = {
        "Authorization": f"Bearer {GIST_TOKEN_NOMINA}",
        "Accept": "application/vnd.github+json",
        "User-Agent": "UTEE-SalaSituacional/1.0",
        "Content-Type": "application/json",
    }
    try:
        payload_txt = json.dumps(
            {
                "registros": registros,
                "eliminados_creadora": sorted(_CACHE_BORRADOS_SESIONES),
            },
            ensure_ascii=False,
            indent=2,
        )
        body = json.dumps(
            {
                "description": GIST_DESC_NOMINA,
                "files": {GIST_FILENAME_SESIONES: {"content": payload_txt}},
            }
        ).encode("utf-8")
        req = urllib.request.Request(f"https://api.github.com/gists/{gist_id}", data=body, headers=headers, method="PATCH")
        with urllib.request.urlopen(req, timeout=12) as resp:
            resp.read()
    except Exception as e:
        print(f"[Gist Guardar Sesiones] {e}")


def _id_historico_sesion(r: Dict[str, Any]) -> str:
    if r.get("id_registro"):
        return str(r["id_registro"])
    semilla = f"{r.get('sid','')}|{r.get('usuario','')}|{r.get('cedula','')}|{r.get('fechaHora') or r.get('hora_inicio') or ''}"
    return "REG-" + _hashlib_ses.sha256(semilla.encode("utf-8")).hexdigest()[:16].upper()


def cargar_bitacora_sesiones() -> List[Dict[str, Any]]:
    global _SESIONES_HIDRATADAS_GIST
    locales: List[Dict[str, Any]] = []
    if ARCHIVO_BITACORA_SESIONES.exists():
        try:
            d = json.loads(ARCHIVO_BITACORA_SESIONES.read_text(encoding="utf-8"))
            if isinstance(d, list):
                locales = d
        except Exception:
            pass

    if not _SESIONES_HIDRATADAS_GIST and GIST_TOKEN_NOMINA:
        _SESIONES_HIDRATADAS_GIST = True
        remotas = _leer_sesiones_desde_gist_sync()
        if remotas:
            mapa = {}
            orden = []
            for item in locales + remotas:
                if not isinstance(item, dict):
                    continue
                rid = _id_historico_sesion(item)
                if rid in _CACHE_BORRADOS_SESIONES:
                    continue
                item["id_registro"] = rid
                if rid not in mapa:
                    mapa[rid] = item
                    orden.append(rid)
                else:
                    if item.get("revocada"):
                        mapa[rid]["revocada"] = True
            locales = [mapa[k] for k in orden]
            ARCHIVO_BITACORA_SESIONES.write_text(json.dumps(locales, ensure_ascii=False, indent=2), encoding="utf-8")

    salida = []
    for item in locales:
        if not isinstance(item, dict):
            continue
        rid = _id_historico_sesion(item)
        if rid in _CACHE_BORRADOS_SESIONES:
            continue
        item["id_registro"] = rid
        salida.append(item)
    return salida


def guardar_bitacora_sesiones(lista: List[Dict[str, Any]]) -> None:
    limpia = []
    vistos = set()
    for item in lista:
        if not isinstance(item, dict):
            continue
        rid = _id_historico_sesion(item)
        if rid in _CACHE_BORRADOS_SESIONES or rid in vistos:
            continue
        vistos.add(rid)
        item["id_registro"] = rid
        limpia.append(item)

    # Sin recorte [:600]: se conserva el 100% del historial desde la apertura
    ARCHIVO_BITACORA_SESIONES.write_text(json.dumps(limpia, ensure_ascii=False, indent=2), encoding="utf-8")
    if GIST_TOKEN_NOMINA:
        try:
            loop = asyncio.get_running_loop()
            loop.run_in_executor(None, _subir_sesiones_a_gist_sync, limpia)
        except RuntimeError:
            _subir_sesiones_a_gist_sync(limpia)


# Sobrescribir registro para que cada nuevo login cree una entrada histórica propia sin pisar inicios anteriores
def _registrar_o_actualizar_sesion_bitacora(
    *,
    sid: str,
    usr_key: str,
    rol: str,
    rol_etiqueta: str,
    redi: str,
    jerarquia: str,
    nombres: str,
    apellidos: str,
    cedula: str,
    equipo: str,
    ip_cliente: str,
    disp_tag: str,
    coord_txt: str = "",
    es_pulso: bool = False,
) -> Dict[str, Any]:
    tz_ve = timezone(timedelta(hours=-4))
    ahora_ts = int(time.time())
    fecha_hora_ve = datetime.now(tz_ve).strftime("%d/%m/%Y %H:%M:%S")
    bitacora = cargar_bitacora_sesiones()

    existente = next((x for x in bitacora if str(x.get("sid") or "") == sid), None)
    if existente and bool(existente.get("revocada")) and es_pulso:
        SESIONES_VIVAS_MEM[sid] = {**existente, "revocada": True, "ultimo_pulso_ts": ahora_ts}
        return existente

    dispositivo_str = f"{equipo} • [{disp_tag}]{coord_txt}"

    if es_pulso and existente:
        # El pulso solo actualiza latido en vivo sobre el último inicio activo, sin borrar anteriores
        existente["ultimoAccesoHLV"] = fecha_hora_ve
        existente["ultimo_pulso_ts"] = ahora_ts
        existente["ip"] = ip_cliente
        existente["dispositivo"] = dispositivo_str
        guardar_bitacora_sesiones(bitacora)
        SESIONES_VIVAS_MEM[sid] = existente
        return existente

    # Si es un login nuevo (es_pulso=False), insertar SIEMPRE una fila nueva conservando todas las anteriores
    id_reg = "REG-" + _hashlib_ses.sha256(f"{sid}|{fecha_hora_ve}|{ahora_ts}".encode("utf-8")).hexdigest()[:16].upper()
    registro = {
        "id_registro": id_reg,
        "sid": sid,
        "usuario": usr_key,
        "rol": rol,
        "rol_etiqueta": rol_etiqueta,
        "redi": redi,
        "jerarquia": jerarquia,
        "nombres": nombres,
        "apellidos": apellidos,
        "cedula": cedula,
        "fechaHora": fecha_hora_ve,
        "ultimoAccesoHLV": fecha_hora_ve,
        "ultimo_pulso_ts": ahora_ts,
        "ip": ip_cliente,
        "dispositivo": dispositivo_str,
        "revocada": False,
    }
    bitacora.insert(0, registro)
    guardar_bitacora_sesiones(bitacora)
    SESIONES_VIVAS_MEM[sid] = registro
    return registro


# Bloquear revocación y eliminación de sesiones exclusivamente para la CREADORA
router_repliegue.routes = [
    r for r in router_repliegue.routes
    if getattr(r, "path", "") not in {"/api/repliegue/sesiones/revocar", "/sesiones/revocar"}
]


@router_repliegue.post("/sesiones/revocar")
async def revocar_sesion_solo_creadora(
    request: Request,
    x_usuario_utee: Optional[str] = Header(default=None),
    x_clave_utee: Optional[str] = Header(default=None),
):
    if not _es_solo_creadora_headers(x_usuario_utee, x_clave_utee):
        raise HTTPException(status_code=403, detail="Acción reservada exclusivamente a la Creadora del sistema.")
    body = await request.json()
    sid = str(body.get("sid") or "").strip()
    if not sid:
        raise HTTPException(status_code=400, detail="Falta SID de sesión.")
    bitacora = cargar_bitacora_sesiones()
    encontrada = False
    for r in bitacora:
        if str(r.get("sid") or "") == sid:
            r["revocada"] = True
            encontrada = True
    guardar_bitacora_sesiones(bitacora)
    if sid in SESIONES_VIVAS_MEM:
        SESIONES_VIVAS_MEM[sid]["revocada"] = True
    return {"ok": True, "revocada": encontrada}


@router_repliegue.post("/sesiones/eliminar")
async def eliminar_registro_sesion_solo_creadora(
    request: Request,
    x_usuario_utee: Optional[str] = Header(default=None),
    x_clave_utee: Optional[str] = Header(default=None),
):
    if not _es_solo_creadora_headers(x_usuario_utee, x_clave_utee):
        raise HTTPException(status_code=403, detail="Solo la Creadora del sistema puede eliminar registros de la bitácora.")
    body = await request.json()
    id_reg = str(body.get("id_registro") or "").strip()
    sid_b = str(body.get("sid") or "").strip()
    fh_b = str(body.get("fechaHora") or "").strip()

    bitacora = cargar_bitacora_sesiones()
    restantes = []
    eliminados = 0
    for r in bitacora:
        rid = _id_historico_sesion(r)
        coincide = (id_reg and rid == id_reg) or (
            not id_reg and fh_b and str(r.get("fechaHora") or "") == fh_b and (not sid_b or str(r.get("sid") or "") == sid_b)
        )
        if coincide:
            _CACHE_BORRADOS_SESIONES.add(rid)
            eliminados += 1
        else:
            restantes.append(r)

    guardar_bitacora_sesiones(restantes)
    return {"ok": True, "eliminados": eliminados, "total": len(restantes)}

# ==============================================================================
# PUENTE ADITIVO SINCRONÍA TOTAL PC <-> MÓVIL + ALIAS OPERADOR USAR + ANTI-DUP TG
# ==============================================================================
USUARIOS_SISTEMA["operador_usar"] = {
    "clave": os.getenv("UTEE_CLAVE_USAR", "UTEE-USAR-2026"),
    "rol": "usar_terreno",
    "redi": "OPERACIONES USAR",
    "etiqueta": "Operador USAR • Búsqueda y Rescate",
}

_normalizar_usuario_base_orig = _normalizar_usuario


def _normalizar_usuario(u: Optional[str]) -> str:
    base = _normalizar_usuario_base_orig(u)
    if base in ("operador_usar", "usar", "operador_usar_terreno"):
        return "usar_terreno"
    return base


GIST_FILENAME_COMPENDIO_SYNC = "utee_compendio_pc_movil_backup.json"
ARCHIVO_IMPACTO_SALA = BASE_DIR / "impacto_incidentes_utee.json"
ARCHIVO_HUELLAS_TG_SYNC = BASE_DIR / "telegram_huellas_sync_utee.json"
_COMPENDIO_HIDRATADO_GIST = False


def _cargar_json_seguro(ruta: Path, defecto: Any) -> Any:
    if ruta.exists():
        try:
            return json.loads(ruta.read_text(encoding="utf-8"))
        except Exception:
            pass
    return defecto


def _guardar_json_seguro(ruta: Path, data: Any) -> None:
    try:
        ruta.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def _hidratar_compendio_desde_gist_una_vez() -> None:
    global _COMPENDIO_HIDRATADO_GIST
    if _COMPENDIO_HIDRATADO_GIST or not GIST_TOKEN_NOMINA:
        return
    _COMPENDIO_HIDRATADO_GIST = True
    gist_id = _buscar_o_crear_gist_nomina_sync(None)
    if not gist_id:
        return
    headers = {
        "Authorization": f"Bearer {GIST_TOKEN_NOMINA}",
        "Accept": "application/vnd.github+json",
        "User-Agent": "UTEE-SalaSituacional/1.0",
    }
    try:
        req = urllib.request.Request(f"https://api.github.com/gists/{gist_id}", headers=headers, method="GET")
        with urllib.request.urlopen(req, timeout=12) as resp:
            info = json.loads(resp.read().decode("utf-8"))
            arch = (info.get("files") or {}).get(GIST_FILENAME_COMPENDIO_SYNC) or {}
            raw = arch.get("content")
            if not raw:
                return
            remoto = json.loads(raw)
            if isinstance(remoto.get("incidentes_impacto"), list):
                loc_imp = _cargar_json_seguro(ARCHIVO_IMPACTO_SALA, [])
                ids_v = {str(x.get("id")) for x in loc_imp if isinstance(x, dict)}
                for inc in remoto["incidentes_impacto"]:
                    if isinstance(inc, dict) and str(inc.get("id")) not in ids_v:
                        loc_imp.append(inc)
                _guardar_json_seguro(ARCHIVO_IMPACTO_SALA, loc_imp[:500])
            if isinstance(remoto.get("huellas_telegram"), list):
                loc_h = set(_cargar_json_seguro(ARCHIVO_HUELLAS_TG_SYNC, []))
                loc_h.update(str(x) for x in remoto["huellas_telegram"])
                _guardar_json_seguro(ARCHIVO_HUELLAS_TG_SYNC, sorted(loc_h)[-1500:])
            if isinstance(remoto.get("eventos_manuales"), list) and remoto["eventos_manuales"]:
                act = _cargar_compendio_disco().get("eventos", [])
                _guardar_compendio_disco(act + remoto["eventos_manuales"], None)
    except Exception as e:
        print(f"[Gist Hidratar Compendio PC/Móvil] {e}")


def _respaldar_compendio_en_gist_sync() -> None:
    if not GIST_TOKEN_NOMINA:
        return
    gist_id = _buscar_o_crear_gist_nomina_sync("{}")
    if not gist_id:
        return
    eventos = _cargar_compendio_disco().get("eventos", [])
    manuales = [
        e for e in eventos
        if not str(e.get("id", "")).startswith(("usgs_", "eonet_"))
    ][:400]
    payload_txt = json.dumps(
        {
            "eventos_manuales": manuales,
            "incidentes_impacto": _cargar_json_seguro(ARCHIVO_IMPACTO_SALA, [])[:400],
            "huellas_telegram": _cargar_json_seguro(ARCHIVO_HUELLAS_TG_SYNC, [])[-1200:],
        },
        ensure_ascii=False,
    )
    headers = {
        "Authorization": f"Bearer {GIST_TOKEN_NOMINA}",
        "Accept": "application/vnd.github+json",
        "User-Agent": "UTEE-SalaSituacional/1.0",
        "Content-Type": "application/json",
    }
    try:
        body = json.dumps({
            "description": GIST_DESC_NOMINA,
            "files": {GIST_FILENAME_COMPENDIO_SYNC: {"content": payload_txt}},
        }).encode("utf-8")
        req = urllib.request.Request(f"https://api.github.com/gists/{gist_id}", data=body, headers=headers, method="PATCH")
        with urllib.request.urlopen(req, timeout=12) as resp:
            resp.read()
    except Exception as e:
        print(f"[Gist Guardar Compendio PC/Móvil] {e}")


# Conservar campos extendidos (impacto, profundidad, descripción, operador) al guardar en disco
_guardar_compendio_disco_orig = _guardar_compendio_disco


def _guardar_compendio_disco(eventos: List[Dict[str, Any]], sync_ts: Optional[int] = None) -> List[Dict[str, Any]]:
    mapa_extras: Dict[str, Dict[str, Any]] = {}
    for ev in eventos or []:
        if not isinstance(ev, dict):
            continue
        eid = str(ev.get("id") or ev.get("idUnico") or "").strip()
        if eid:
            mapa_extras[eid] = {
                k: ev[k]
                for k in ("profundidad", "descripcion", "operador", "estado", "municipio",
                          "localidad", "lesionados", "fallecidos", "damnificados", "infraestructuras")
                if k in ev and ev[k] not in (None, "")
            }

    guardados = _guardar_compendio_disco_orig(eventos, sync_ts)
    modificado = False
    for item in guardados:
        ext = mapa_extras.get(str(item.get("id") or ""))
        if ext:
            item.update(ext)
            modificado = True

    if modificado:
        actual = _cargar_compendio_disco()
        actual["eventos"] = guardados
        ARCHIVO_COMPENDIO_EVENTOS.write_text(json.dumps(actual, ensure_ascii=False, indent=2), encoding="utf-8")
    return guardados


@router_repliegue.post("/compendio-eventos")
async def guardar_evento_directo_pc_o_movil(request: Request):
    """Acepta tanto {'evento': {...}} (Móvil) como {'eventos': [...]} (PC) y sincroniza impactos + huellas TG."""
    _hidratar_compendio_desde_gist_una_vez()
    body = await request.json()
    entrantes: List[Dict[str, Any]] = []
    if isinstance(body.get("evento"), dict):
        entrantes.append(body["evento"])
    if isinstance(body.get("eventos"), list):
        entrantes.extend(x for x in body["eventos"] if isinstance(x, dict))

    actual = _cargar_compendio_disco().get("eventos", [])
    guardados = await asyncio.to_thread(_guardar_compendio_disco, entrantes + actual, None)

    # Sincronizar contadores de impacto (Lesionados / Fallecidos / Damnificados / Infraestructuras)
    impactos = _cargar_json_seguro(ARCHIVO_IMPACTO_SALA, [])
    ids_imp = {str(x.get("id")) for x in impactos if isinstance(x, dict)}
    cambio_imp = False
    for ev in entrantes:
        les = int(ev.get("lesionados") or 0)
        fal = int(ev.get("fallecidos") or 0)
        dam = int(ev.get("damnificados") or 0)
        inf = int(ev.get("infraestructuras") or 0)
        inc_id = f"inc_{ev.get('id') or int(time.time()*1000)}"
        if (les > 0 or fal > 0 or dam > 0 or inf > 0) and inc_id not in ids_imp:
            impactos.insert(0, {
                "id": inc_id,
                "tipo": ev.get("categoria") or "REPORTE",
                "ubicacion": ev.get("ubicacion") or "Venezuela",
                "lesionados": les,
                "fallecidos": fal,
                "damnificados": dam,
                "infraestructuras": inf,
                "descripcion": ev.get("descripcion") or "",
                "fecha_hora": ev.get("fechaHoraStr") or ev.get("hora") or "",
            })
            ids_imp.add(inc_id)
            cambio_imp = True
    if cambio_imp:
        _guardar_json_seguro(ARCHIVO_IMPACTO_SALA, impactos[:500])

    # Registrar huella de evento ya emitido para que ningún otro móvil o PC lo reenvíe a Telegram
    huellas = set(_cargar_json_seguro(ARCHIVO_HUELLAS_TG_SYNC, []))
    for ev in entrantes:
        eid = str(ev.get("id") or ev.get("idUnico") or "").strip()
        if eid:
            huellas.add(f"id|{eid}")
    _guardar_json_seguro(ARCHIVO_HUELLAS_TG_SYNC, sorted(huellas)[-1500:])

    if GIST_TOKEN_NOMINA:
        try:
            asyncio.get_running_loop().run_in_executor(None, _respaldar_compendio_en_gist_sync)
        except Exception:
            pass

    return {
        "ok": True,
        "total": len(guardados),
        "eventos": guardados,
        "incidentes_impacto": impactos,
    }


@router_repliegue.get("/estado-sincronia-global")
async def obtener_estado_sincronia_pc_movil():
    """Entrega en una sola llamada al abrir sesión: compendio completo, KPIs de impacto y huellas TG ya enviadas."""
    _hidratar_compendio_desde_gist_una_vez()
    comp = await obtener_compendio_eventos_por_dia(forzar=0)
    return {
        "ok": True,
        "eventos": comp.get("eventos", []),
        "incidentes_impacto": _cargar_json_seguro(ARCHIVO_IMPACTO_SALA, []),
        "huellas_telegram": _cargar_json_seguro(ARCHIVO_HUELLAS_TG_SYNC, []),
    }
# ==============================================================================
# AUDITORÍA EXACTA DE ENTREGA DE ORDEN DE REPLIEGUE vs RESPUESTA DE UBICACIÓN GPS
# ==============================================================================
router_repliegue.routes = [
    r for r in router_repliegue.routes
    if getattr(r, "path", "") not in {"/api/repliegue/ordenar", "/ordenar"}
]


@router_repliegue.post("/ordenar")
async def ordenar_repliegue_con_auditoria_entrega(
    orden: OrdenRepliegue,
    x_usuario_utee: Optional[str] = Header(default=None),
    x_clave_utee: Optional[str] = Header(default=None),
):
    sesion = _autenticar_headers(x_usuario_utee, x_clave_utee)
    if not sesion or sesion["rol"] not in ("comandante", "creador"):
        raise HTTPException(
            status_code=403,
            detail="Orden de repliegue reservada exclusivamente al Comandante y Creadora."
        )

    tz_ve = timezone(timedelta(hours=-4))
    hora_orden_hlv = datetime.now(tz_ve).strftime("%d/%m/%Y %H:%M:%S HLV")
    ahora_ts = int(time.time())

    estado = cargar_estado()
    estado["activo"] = True
    estado["inicio_ts"] = ahora_ts
    estado["hora_orden_hlv"] = hora_orden_hlv
    estado["punto_encuentro"] = {
        "lat": float(orden.lat),
        "lng": float(orden.lng),
        "precision_m": float(orden.precision_m or 15.0),
    }
    estado["posiciones"] = {}
    estado["entregas_orden"] = {}

    nomina = cargar_nomina()
    enviados = 0
    fallidos = 0
    sin_vincular = 0

    reply_markup_repliegue = {
        "keyboard": [
            [{"text": "✅ CONFIRMAR REPLIEGUE", "request_location": True}]
        ],
        "resize_keyboard": True,
        "one_time_keyboard": False,
        "is_persistent": True,
    }

    for p in nomina.get("personal", []):
        num_str = str(p.get("numero"))
        cid = p.get("chat_id")
        if not cid:
            sin_vincular += 1
            estado["entregas_orden"][num_str] = {
                "entregado": False,
                "estado_entrega": "SIN_VINCULAR",
                "detalle": "No se ha vinculado al bot",
                "hora_hlv": hora_orden_hlv,
                "ts": ahora_ts,
            }
            continue

        texto_orden = (
            "🚨 ORDEN DE REPLIEGUE INMEDIATO — UTEE SUCRE\n"
            f"Unidad: #{p.get('numero')} · {p.get('nombre')}\n\n"
            f"Diríjase al Punto de Encuentro ({orden.lat:.5f}, {orden.lng:.5f}).\n"
            f"🗺️ Mapa: https://maps.google.com/?q={orden.lat:.6f},{orden.lng:.6f}\n\n"
            "1️⃣ Pulse abajo '✅ CONFIRMAR REPLIEGUE' para enviar su ubicación inmediata.\n"
            "2️⃣ En desplazamiento: clip (📎) → Ubicación → Tiempo real (1 h) y guarde el teléfono."
        )
        res = await tg_api(
            "sendMessage",
            {
                "chat_id": cid,
                "text": texto_orden,
                "reply_markup": reply_markup_repliegue,
            },
        )
        if res.get("ok"):
            enviados += 1
            msg_id = (res.get("result") or {}).get("message_id")
            estado["entregas_orden"][num_str] = {
                "entregado": True,
                "estado_entrega": "ENTREGADO_TELEGRAM",
                "message_id": msg_id,
                "hora_hlv": hora_orden_hlv,
                "ts": ahora_ts,
            }
        else:
            fallidos += 1
            err_tg = str(res.get("error") or res.get("description") or "No entregado")
            bloqueo_bot = "forbidden" in err_tg.lower() or "blocked" in err_tg.lower()
            estado["entregas_orden"][num_str] = {
                "entregado": False,
                "estado_entrega": "BOT_BLOQUEADO" if bloqueo_bot else "ERROR_ENVIO",
                "detalle": "Efectivo bloqueó/detuvo el bot" if bloqueo_bot else err_tg[:80],
                "hora_hlv": hora_orden_hlv,
                "ts": ahora_ts,
            }

    guardar_estado(estado)
    despertar_bot_si_requerido()

    return {
        "ok": True,
        "activo": True,
        "punto_encuentro": estado["punto_encuentro"],
        "notificados": enviados,
        "fallidos_o_bloqueados": fallidos,
        "sin_vincular": sin_vincular,
    }

# ==============================================================================
# ACELERADOR RAM DE NÓMINA, AUTH Y GIST (REFRESH INSTANTÁNEO < 0.02s Y AHORRO RED)
# ==============================================================================
_CACHE_NOMINA_RAM: Optional[Dict[str, Any]] = None
_CACHE_NOMINA_SYNC_TS: float = 0.0
_LOCK_GIST_NOMINA_BG = False
_ULTIMO_HASH_PERSONAL_GIST: str = ""
_CACHE_AUTH_RAPIDA: Dict[str, tuple] = {}  # {llave_hash: (ts_expira, dict_sesion)}
_ULTIMO_PUSH_SESIONES_GIST_TS: float = 0.0


def _firma_personal_nomina(data: Dict[str, Any]) -> str:
    """Detecta si cambió algún dato real de personal o vinculación (ignorando last_update_id)."""
    resumen = {
        "v": bool(data.get("vinculacion_abierta", False)),
        "p": [
            (
                p.get("numero"),
                p.get("cedula"),
                p.get("nombre"),
                p.get("grado"),
                p.get("redi"),
                p.get("cuadrilla"),
                p.get("chat_id"),
                p.get("activo", True),
            )
            for p in (data.get("personal") or [])
            if isinstance(p, dict)
        ],
    }
    return _hashlib_ses.md5(json.dumps(resumen, ensure_ascii=False).encode("utf-8")).hexdigest()


# 1) Cachear validación de credenciales en RAM (evita 120,000 rondas PBKDF2 en cada clic de Refresh)
_validar_credencial_orig_lenta = _validar_credencial_unificada


def _validar_credencial_unificada_rapida(usr_key: str, password: str, cedula: str = "") -> Optional[Dict[str, str]]:
    ahora = time.time()
    k_cache = _hashlib_ses.sha256(f"{usr_key}|{password}|{cedula}".encode("utf-8")).hexdigest()
    item = _CACHE_AUTH_RAPIDA.get(k_cache)
    if item and item[0] > ahora:
        return item[1]
    res = _validar_credencial_orig_lenta(usr_key, password, cedula)
    if res:
        _CACHE_AUTH_RAPIDA[k_cache] = (ahora + 300.0, res)
    return res


_validar_credencial_unificada = _validar_credencial_unificada_rapida


# 2) Nómina 100% en RAM + Hidratación no bloqueante en segundo plano
def _refrescar_nomina_desde_gist_bg() -> None:
    global _CACHE_NOMINA_RAM, _CACHE_NOMINA_SYNC_TS, _LOCK_GIST_NOMINA_BG, _ULTIMO_HASH_PERSONAL_GIST
    if _LOCK_GIST_NOMINA_BG or not GIST_TOKEN_NOMINA:
        return
    _LOCK_GIST_NOMINA_BG = True
    try:
        remota = _leer_nomina_desde_gist_sync()
        _CACHE_NOMINA_SYNC_TS = time.time()
        if remota and isinstance(remota.get("personal"), list):
            actual = _CACHE_NOMINA_RAM or {"vinculacion_abierta": False, "last_update_id": 0, "personal": []}
            rem_por_ced = {
                limpiar_cedula(p.get("cedula", "")): p
                for p in remota["personal"]
                if isinstance(p, dict) and limpiar_cedula(p.get("cedula", ""))
            }
            rem_por_num = {str(p.get("numero")): p for p in remota["personal"] if isinstance(p, dict)}
            base_lista = actual.get("personal") if actual.get("personal") else remota["personal"]

            fusion = []
            vistos_num = set()
            for item in base_lista:
                if not isinstance(item, dict):
                    continue
                ced_k = limpiar_cedula(item.get("cedula", ""))
                num_k = str(item.get("numero", ""))
                r_item = rem_por_ced.get(ced_k) or rem_por_num.get(num_k) or {}
                copia = {**r_item, **item}
                if not copia.get("chat_id") and r_item.get("chat_id"):
                    copia["chat_id"] = r_item["chat_id"]
                fusion.append(copia)
                vistos_num.add(str(copia.get("numero")))

            for r_item in remota["personal"]:
                if isinstance(r_item, dict) and str(r_item.get("numero")) not in vistos_num:
                    fusion.append(r_item)

            nuevo_estado = {
                "vinculacion_abierta": bool(actual.get("vinculacion_abierta", remota.get("vinculacion_abierta", False))),
                "last_update_id": max(int(actual.get("last_update_id") or 0), int(remota.get("last_update_id") or 0)),
                "personal": sorted(fusion, key=lambda x: int(x.get("numero", 9999))),
            }
            _CACHE_NOMINA_RAM = nuevo_estado
            _ULTIMO_HASH_PERSONAL_GIST = _firma_personal_nomina(nuevo_estado)
            ARCHIVO_NOMINA.write_text(json.dumps(nuevo_estado, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as e:
        print(f"[Sync Nómina BG] {e}")
    finally:
        _LOCK_GIST_NOMINA_BG = False


def cargar_nomina() -> Dict[str, Any]:
    global _CACHE_NOMINA_RAM, _NOMINA_HIDRATADA_DESDE_NUBE, _ULTIMO_HASH_PERSONAL_GIST
    if _CACHE_NOMINA_RAM is not None:
        # Si pasaron más de 45s, verificar Gist en segundo plano SIN hacer esperar al usuario
        if GIST_TOKEN_NOMINA and (time.time() - _CACHE_NOMINA_SYNC_TS) > 45.0 and not _LOCK_GIST_NOMINA_BG:
            try:
                asyncio.get_running_loop().run_in_executor(None, _refrescar_nomina_desde_gist_bg)
            except RuntimeError:
                pass
        return _CACHE_NOMINA_RAM

    local_data = {"vinculacion_abierta": False, "last_update_id": 0, "personal": []}
    if ARCHIVO_NOMINA.exists():
        try:
            leido = json.loads(ARCHIVO_NOMINA.read_text(encoding="utf-8"))
            if isinstance(leido, dict):
                local_data = leido
        except Exception:
            pass

    _CACHE_NOMINA_RAM = local_data
    _ULTIMO_HASH_PERSONAL_GIST = _firma_personal_nomina(local_data)

    if not _NOMINA_HIDRATADA_DESDE_NUBE and GIST_TOKEN_NOMINA:
        _NOMINA_HIDRATADA_DESDE_NUBE = True
        try:
            asyncio.get_running_loop().run_in_executor(None, _refrescar_nomina_desde_gist_bg)
        except RuntimeError:
            _refrescar_nomina_desde_gist_bg()

    return _CACHE_NOMINA_RAM


def guardar_nomina(data: Dict[str, Any]) -> None:
    global _CACHE_NOMINA_RAM, _ULTIMO_HASH_PERSONAL_GIST
    personal = [p for p in data.get("personal", []) if isinstance(p, dict)]
    for i, p in enumerate(personal, start=1):
        try:
            p["numero"] = int(p.get("numero") or i)
        except Exception:
            p["numero"] = i
    data["personal"] = sorted(personal, key=lambda x: int(x["numero"]))
    _CACHE_NOMINA_RAM = data

    texto_json = json.dumps(data, ensure_ascii=False, indent=2)
    tmp_path = ARCHIVO_NOMINA.with_suffix(".json.tmp")
    tmp_path.write_text(texto_json, encoding="utf-8")
    os.replace(tmp_path, ARCHIVO_NOMINA)

    # Solo subir al Gist si realmente cambió el personal o el estado de vinculación (NO cada 4s por last_update_id)
    firma_nueva = _firma_personal_nomina(data)
    if GIST_TOKEN_NOMINA and firma_nueva != _ULTIMO_HASH_PERSONAL_GIST:
        _ULTIMO_HASH_PERSONAL_GIST = firma_nueva
        try:
            asyncio.get_running_loop().run_in_executor(None, _subir_nomina_a_gist_sync, texto_json)
        except RuntimeError:
            _subir_nomina_a_gist_sync(texto_json)


# 3) Evitar que los pulsos de sesión suban al Gist cada pocos segundos saturando la red
_guardar_bitacora_orig_frecuente = guardar_bitacora_sesiones


def guardar_bitacora_sesiones(lista: List[Dict[str, Any]]) -> None:
    global _ULTIMO_PUSH_SESIONES_GIST_TS
    limpia = []
    vistos = set()
    for item in lista:
        if not isinstance(item, dict):
            continue
        rid = _id_historico_sesion(item)
        if rid in _CACHE_BORRADOS_SESIONES or rid in vistos:
            continue
        vistos.add(rid)
        item["id_registro"] = rid
        limpia.append(item)

    ARCHIVO_BITACORA_SESIONES.write_text(json.dumps(limpia, ensure_ascii=False, indent=2), encoding="utf-8")

    ahora = time.time()
    if GIST_TOKEN_NOMINA and (ahora - _ULTIMO_PUSH_SESIONES_GIST_TS) >= 60.0:
        _ULTIMO_PUSH_SESIONES_GIST_TS = ahora
        try:
            asyncio.get_running_loop().run_in_executor(None, _subir_sesiones_a_gist_sync, limpia)
        except RuntimeError:
            pass
