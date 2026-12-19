import json
import re
from datetime import datetime, timezone
from pathlib import Path

ruta = Path("bitacora_compendio_utee.json")
data = json.loads(ruta.read_text(encoding="utf-8"))
eventos = data.get("eventos", [])

# Límite razonable: permite un pequeño margen de reloj, pero corta timestamps futuros corruptos
max_ts_ms = int((datetime.now(timezone.utc).timestamp() + 86400) * 1000)

def puntaje_completitud(ev: dict) -> tuple:
    coords = str(ev.get("coordenadas") or "").strip()
    mag = str(ev.get("magnitud") or "").strip()
    fuente = str(ev.get("fuente") or "").lower()
    es_generica = 0 if "monitoreo oficial" in fuente else 1
    return (
        1 if coords else 0,
        1 if mag else 0,
        es_generica,
        len(str(ev.get("ubicacion") or "")),
    )

mejores = {}
for ev in eventos:
    if not isinstance(ev, dict):
        continue
    ts = int(ev.get("timestampMs") or 0)
    if ts <= 0 or ts > max_ts_ms:
        continue

    cat = str(ev.get("categoria") or "").upper().strip()
    fecha = str(ev.get("fechaISO") or "").strip()
    hora = str(ev.get("hora") or "").strip()[:5]
    titulo = re.sub(r"\s+", " ", str(ev.get("titulo") or "").lower()).strip()

    coords = str(ev.get("coordenadas") or "").strip()
    m = re.search(r"(-?\d{1,2}\.\d+)\s*,\s*(-?\d{1,3}\.\d+)", coords)
    if m:
        lat_r = round(float(m.group(1)), 1)
        lon_r = round(float(m.group(2)), 1)
        clave = f"{cat}|{lat_r}|{lon_r}|{fecha}|{hora}"
    else:
        clave = f"{cat}|{titulo}|{fecha}|{hora}"

    if clave not in mejores or puntaje_completitud(ev) > puntaje_completitud(mejores[clave]):
        mejores[clave] = ev

limpios = sorted(mejores.values(), key=lambda x: int(x.get("timestampMs") or 0), reverse=True)
data["eventos"] = limpios
ruta.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
print(f"Antes: {len(eventos)} -> Después: {len(limpios)}")
