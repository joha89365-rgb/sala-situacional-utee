(function () {
  const COLORES_RUTA = [
    "#00e5ff", "#ffab00", "#e040fb", "#ff6d00",
    "#38bdf8", "#ffd740", "#ff4081", "#7c4dff",
    "#18ffff", "#ff9100"
  ];

  let capaRepliegue = null;
  let panesCreados = false;
  let eventosAtenuados = false;
  let estadoActual = null;
  let timerRefresco = null;

  function obtenerMapa() {
    return window.mapaUTEE || window.map || window.mapa || null;
  }

  function esSesionComandante() {
    const txt = (document.body.innerText || "").toUpperCase();
    return txt.includes("SESIÓN: COMANDANTE") || txt.includes("NIVEL CENTRAL • COMANDANTE");
  }

  function colorPorNumero(num) {
    return COLORES_RUTA[(Number(num) - 1) % COLORES_RUTA.length];
  }

  function inyectarEstilos() {
    if (document.getElementById("utee-repliegue-css")) return;
    const st = document.createElement("style");
    st.id = "utee-repliegue-css";
    st.textContent = `
      .utee-eventos-atenuados .leaflet-marker-pane,
      .utee-eventos-atenuados .leaflet-shadow-pane {
        opacity: 0.22 !important;
        transition: opacity 0.25s ease;
      }
      .utee-btn-rep {
        border: 1px solid #334155; border-radius: 6px; padding: 5px 11px;
        font-size: 11px; font-weight: 700; cursor: pointer; letter-spacing: 0.4px;
        display: inline-flex; align-items: center; gap: 6px; margin-left: 6px;
        background: #0f172a; color: #f8fafc; transition: all 0.2s;
      }
      .utee-btn-rep-cmd { background: #7f1d1d; border-color: #ef4444; color: #ffffff; }
      .utee-btn-rep-cmd:hover { background: #991b1b; }
      .utee-btn-rep-fin { background: #b45309; border-color: #f59e0b; color: #ffffff; animation: uteePulso 1.6s infinite; }
      .utee-btn-rep-nom { background: #0c192c; border-color: #0284c7; color: #38bdf8; }
      @keyframes uteePulso {
        0%, 100% { box-shadow: 0 0 0 0 rgba(239, 68, 68, 0.55); }
        50% { box-shadow: 0 0 0 7px rgba(239, 68, 68, 0); }
      }
      .utee-tooltip-tactico {
        background: #05080f !important; color: #f8fafc !important;
        border: 1px solid #38bdf8 !important; border-radius: 4px !important;
        font-size: 11px !important; font-weight: 700 !important;
        padding: 2px 6px !important; box-shadow: 0 2px 8px rgba(0,0,0,0.85) !important;
      }
      .utee-tooltip-cmd {
        background: #450a0a !important; color: #fecaca !important;
        border: 1px solid #ef4444 !important; font-weight: 800 !important;
      }
      #utee-panel-lista {
        position: absolute; top: 12px; right: 12px; z-index: 800;
        width: 265px; max-height: 330px; overflow-y: auto;
        background: rgba(5, 8, 16, 0.94); border: 1px solid #1e293b;
        border-radius: 8px; padding: 10px; color: #f1f5f9; font-size: 12px;
        box-shadow: 0 8px 24px rgba(0,0,0,0.85); display: none;
      }
      .utee-fila-resc {
        display: flex; justify-content: space-between; align-items: center;
        padding: 5px 6px; border-bottom: 1px solid #111827; cursor: pointer;
      }
      .utee-fila-resc:hover { background: #111c30; border-radius: 4px; }
      .utee-modal-bg {
        position: fixed; inset: 0; background: rgba(0,0,0,0.82); z-index: 9999;
        display: none; align-items: center; justify-content: center;
      }
      .utee-modal-box {
        background: #070b14; border: 1px solid #1e3a5f; border-radius: 10px;
        width: 92%; max-width: 580px; max-height: 86vh; overflow-y: auto;
        padding: 18px; color: #f8fafc; font-family: inherit;
      }
      .utee-inp {
        background: #0f172a; border: 1px solid #334155; color: #fff;
        padding: 6px 8px; border-radius: 5px; font-size: 12px;
      }
    `;
    document.head.appendChild(st);
  }

  function asegurarCapaAislada() {
    const mapa = obtenerMapa();
    if (!mapa || !window.L) return null;

    if (!panesCreados) {
      if (!mapa.getPane("repliegueRutasPane")) {
        mapa.createPane("repliegueRutasPane");
        mapa.getPane("repliegueRutasPane").style.zIndex = 645;
      }
      if (!mapa.getPane("replieguePane")) {
        mapa.createPane("replieguePane");
        mapa.getPane("replieguePane").style.zIndex = 650;
      }
      capaRepliegue = L.layerGroup().addTo(mapa);
      panesCreados = true;

      const cont = mapa.getContainer();
      if (cont && !document.getElementById("utee-panel-lista")) {
        const panel = document.createElement("div");
        panel.id = "utee-panel-lista";
        L.DomEvent.disableClickPropagation(panel);
        L.DomEvent.disableScrollPropagation(panel);
        cont.appendChild(panel);
      }
    }
    return mapa;
  }

  function insertarBotonesBarraMapa() {
    if (document.getElementById("utee-controles-repliegue")) return;

    const botones = Array.from(document.querySelectorAll("button, a"));
    const btnCentrar = botones.find(b => (b.textContent || "").includes("Centrar Venezuela"));

    const wrap = document.createElement("span");
    wrap.id = "utee-controles-repliegue";
    wrap.style.display = "inline-flex";
    wrap.style.alignItems = "center";
    wrap.style.flexWrap = "wrap";

    const btnCmd = document.createElement("button");
    btnCmd.id = "utee-btn-orden-cmd";
    btnCmd.className = "utee-btn-rep utee-btn-rep-cmd";
    btnCmd.innerHTML = "🚨 ORDENAR REPLIEGUE";
    btnCmd.style.display = esSesionComandante() ? "inline-flex" : "none";
    btnCmd.onclick = gestionarClickComandante;

    const btnAtenuar = document.createElement("button");
    btnAtenuar.id = "utee-btn-atenuar";
    btnAtenuar.className = "utee-btn-rep";
    btnAtenuar.innerHTML = "👁️ Atenuar Eventos";
    btnAtenuar.style.display = "none";
    btnAtenuar.onclick = () => {
      const mapa = obtenerMapa();
      if (!mapa) return;
      eventosAtenuados = !eventosAtenuados;
      mapa.getContainer().classList.toggle("utee-eventos-atenuados", eventosAtenuados);
      btnAtenuar.innerHTML = eventosAtenuados ? "👁️ Mostrar Eventos 100%" : "👁️ Atenuar Eventos";
    };

    const btnNomina = document.createElement("button");
    btnNomina.id = "utee-btn-nomina";
    btnNomina.className = "utee-btn-rep utee-btn-rep-nom";
    btnNomina.innerHTML = "📋 Nómina Repliegue";
    btnNomina.onclick = abrirModalNomina;

    wrap.appendChild(btnCmd);
    wrap.appendChild(btnAtenuar);
    wrap.appendChild(btnNomina);

    if (btnCentrar && btnCentrar.parentNode) {
      btnCentrar.parentNode.insertBefore(wrap, btnCentrar.nextSibling);
    } else {
      const contMapa = document.querySelector(".leaflet-container");
      if (contMapa && contMapa.parentNode) {
        contMapa.parentNode.insertBefore(wrap, contMapa);
      }
    }
  }

  async function gestionarClickComandante() {
    if (!esSesionComandante()) {
      alert("Acción restringida únicamente a la sesión del Comandante.");
      return;
    }

    let claveCmd = sessionStorage.getItem("utee_clave_cmd") || "";
    if (!claveCmd) {
      claveCmd = prompt("Autorización del Comandante — Ingrese clave de mando:");
      if (!claveCmd) return;
    }

    const headersCmd = {
      "X-Usuario-Utee": "comandante",
      "X-Clave-Utee": claveCmd
    };

    if (estadoActual && estadoActual.activo) {
      if (!confirm("¿Confirmar FINALIZACIÓN del repliegue?")) return;
      const r = await fetch("/api/repliegue/finalizar", {
        method: "POST",
        headers: headersCmd
      });
      if (r.status === 403) {
        sessionStorage.removeItem("utee_clave_cmd");
        alert("Clave de Comandante incorrecta.");
        return;
      }
      sessionStorage.setItem("utee_clave_cmd", claveCmd);
      eventosAtenuados = false;
      const m = obtenerMapa();
      if (m) m.getContainer().classList.remove("utee-eventos-atenuados");
      await sincronizarEstado();
      return;
    }

    if (!navigator.geolocation) {
      alert("Este navegador no soporta geolocalización GPS.");
      return;
    }

    const btn = document.getElementById("utee-btn-orden-cmd");
    const txtOriginal = btn.innerHTML;
    btn.innerHTML = "📡 Fijando GPS...";
    btn.disabled = true;

    navigator.geolocation.getCurrentPosition(
      async (pos) => {
        btn.innerHTML = txtOriginal;
        btn.disabled = false;
        const lat = pos.coords.latitude;
        const lng = pos.coords.longitude;
        const acc = Math.round(pos.coords.accuracy || 20);

        const ok = confirm(
          `🚨 CONFIRMAR ORDEN DE REPLIEGUE INMEDIATO\n\n` +
          `Punto de Encuentro: ${lat.toFixed(6)}, ${lng.toFixed(6)} (±${acc} m)\n` +
          `¿Enviar alerta al personal vinculado?`
        );
        if (!ok) return;

        const r = await fetch("/api/repliegue/ordenar", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            ...headersCmd
          },
          body: JSON.stringify({ lat, lng, precision_m: acc })
        });
        if (r.status === 403) {
          sessionStorage.removeItem("utee_clave_cmd");
          alert("Clave de Comandante inválida.");
          return;
        }
        sessionStorage.setItem("utee_clave_cmd", claveCmd);
        const data = await r.json();
        const mapa = obtenerMapa();
        if (mapa) mapa.setView([lat, lng], 15);
        await sincronizarEstado();
        alert(`Repliegue activado. Unidades notificadas: ${data.notificados ?? 0}`);
      },
      (err) => {
        btn.innerHTML = txtOriginal;
        btn.disabled = false;
        alert("No se pudo obtener el GPS: " + err.message);
      },
      { enableHighAccuracy: true, timeout: 12000, maximumAge: 0 }
    );
  }
  function renderizarRepliegue(data) {
    const mapa = asegurarCapaAislada();
    const btnCmd = document.getElementById("utee-btn-orden-cmd");
    const btnAtenuar = document.getElementById("utee-btn-atenuar");
    const panelLista = document.getElementById("utee-panel-lista");

    if (btnCmd) {
      btnCmd.style.display = esSesionComandante() ? "inline-flex" : "none";
      if (data.activo) {
        btnCmd.className = "utee-btn-rep utee-btn-rep-fin";
        btnCmd.innerHTML = "⏹️ FINALIZAR REPLIEGUE";
      } else {
        btnCmd.className = "utee-btn-rep utee-btn-rep-cmd";
        btnCmd.innerHTML = "🚨 ORDENAR REPLIEGUE";
      }
    }

    if (!mapa || !capaRepliegue) return;
    capaRepliegue.clearLayers();

    if (!data.activo || !data.punto_encuentro) {
      if (btnAtenuar) btnAtenuar.style.display = "none";
      if (panelLista) panelLista.style.display = "none";
      return;
    }

    if (btnAtenuar) btnAtenuar.style.display = "inline-flex";
    const pe = data.punto_encuentro;

    L.circle([pe.lat, pe.lng], {
      pane: "repliegueRutasPane",
      radius: 25,
      color: "#00e676",
      weight: 1.5,
      fillColor: "#00e676",
      fillOpacity: 0.14
    }).addTo(capaRepliegue);

    const iconoCmd = L.divIcon({
      className: "",
      html: `<div style="width:20px;height:20px;border-radius:50%;background:#dc2626;border:2.5px solid #fff;box-shadow:0 0 12px #ef4444;"></div>`,
      iconSize: [20, 20],
      iconAnchor: [10, 10]
    });

    L.marker([pe.lat, pe.lng], { pane: "replieguePane", icon: iconoCmd })
      .bindTooltip("🎯 PUNTO DE ENCUENTRO (COMANDANTE)", {
        permanent: true,
        direction: "top",
        offset: [0, -12],
        className: "utee-tooltip-tactico utee-tooltip-cmd"
      })
      .addTo(capaRepliegue);

    let enSeguro = 0, enRuta = 0, sinSenal = 0;
    let filasHTML = "";

    (data.personal || []).forEach((item) => {
      const rep = item.reporte;
      const colorBase = colorPorNumero(item.numero);

      if (!rep) {
        sinSenal++;
        filasHTML += `
          <div class="utee-fila-resc" style="opacity:0.65;">
            <span>⚪ <b>#${item.numero}</b> · ${item.nombre}</span>
            <span style="color:#94a3b8;font-size:10px;">Sin señal</span>
          </div>`;
        return;
      }

      const seguro = rep.estado === "seguro";
      if (seguro) enSeguro++; else enRuta++;
      const colorPin = seguro ? "#00e676" : colorBase;

      if (Array.isArray(rep.ruta) && rep.ruta.length > 1) {
        L.polyline(rep.ruta, {
          pane: "repliegueRutasPane",
          color: colorBase,
          weight: 4,
          opacity: 0.92
        }).addTo(capaRepliegue);
      }

      if (!seguro) {
        L.polyline([[rep.lat, rep.lng], [pe.lat, pe.lng]], {
          pane: "repliegueRutasPane",
          color: colorBase,
          weight: 1.5,
          dashArray: "5, 6",
          opacity: 0.65
        }).addTo(capaRepliegue);
      }

      const iconoResc = L.divIcon({
        className: "",
        html: `<div style="min-width:24px;height:24px;padding:0 5px;border-radius:12px;background:${colorPin};color:#04070d;font-weight:900;font-size:11px;display:flex;align-items:center;justify-content:center;border:2px solid #fff;box-shadow:0 0 8px rgba(0,0,0,0.9);">#${item.numero}</div>`,
        iconSize: [26, 24],
        iconAnchor: [13, 12]
      });

      const textoDist = seguro ? "EN PUNTO SEGURO" : `${Math.round(rep.distancia_m)} m`;
      const haceSeg = item.segundos_sin_senal || 0;

      L.marker([rep.lat, rep.lng], { pane: "replieguePane", icon: iconoResc })
        .bindTooltip(`#${item.numero} · ${item.nombre} | ${textoDist}`, {
          permanent: true,
          direction: "top",
          offset: [0, -12],
          className: "utee-tooltip-tactico"
        })
        .bindPopup(
          `<div style="font-size:12px;line-height:1.45;">
            <b>#${item.numero} · ${item.nombre}</b><br/>
            Unidad: ${item.cuadrilla || "Operativo"}<br/>
            Distancia: <b>${textoDist}</b><br/>
            Modo GPS: ${rep.modo}<br/>
            Último pulso: hace ${haceSeg} seg
          </div>`
        )
        .addTo(capaRepliegue);

      filasHTML += `
        <div class="utee-fila-resc" data-lat="${rep.lat}" data-lng="${rep.lng}">
          <span><span style="display:inline-block;width:9px;height:9px;border-radius:50%;background:${colorPin};margin-right:5px;"></span><b>#${item.numero}</b> · ${item.nombre}</span>
          <span style="color:${seguro ? "#00e676" : "#38bdf8"};font-weight:700;font-size:11px;">${textoDist}</span>
        </div>`;
    });

    if (panelLista) {
      panelLista.style.display = "block";
      panelLista.innerHTML = `
        <div style="font-weight:800;font-size:11px;letter-spacing:0.5px;color:#f8fafc;border-bottom:1px solid #1e293b;padding-bottom:6px;margin-bottom:6px;display:flex;justify-content:space-between;">
          <span>🚨 PASE DE LISTA REPLIEGUE</span>
          <span style="color:#00e676;">${enSeguro} OK</span>
        </div>
        <div style="display:flex;gap:8px;font-size:10px;color:#94a3b8;margin-bottom:6px;">
          <span>En ruta: <b style="color:#38bdf8;">${enRuta}</b></span>
          <span>Seguros: <b style="color:#00e676;">${enSeguro}</b></span>
          <span>Pendientes: <b>${sinSenal}</b></span>
        </div>
        ${filasHTML || '<div style="color:#94a3b8;font-size:11px;">Nómina vacía.</div>'}
      `;
      panelLista.querySelectorAll(".utee-fila-resc[data-lat]").forEach((el) => {
        el.onclick = () => {
          mapa.setView([parseFloat(el.getAttribute("data-lat")), parseFloat(el.getAttribute("data-lng"))], 17);
        };
      });
    }
  }

  function asegurarModalNomina() {
    if (document.getElementById("utee-modal-nomina")) return;
    const bg = document.createElement("div");
    bg.id = "utee-modal-nomina";
    bg.className = "utee-modal-bg";
    bg.innerHTML = `
      <div class="utee-modal-box">
        <div style="display:flex;justify-content:space-between;align-items:center;border-bottom:1px solid #1e293b;padding-bottom:10px;margin-bottom:12px;">
          <b style="font-size:14px;color:#38bdf8;">🔐 NÓMINA OFICIAL DE REPLIEGUE (CONTROL CREADORA)</b>
          <button id="utee-cerrar-modal" class="utee-btn-rep">✕ Cerrar</button>
        </div>
        <div id="utee-estado-candado" style="display:flex;justify-content:space-between;align-items:center;background:#0d1526;padding:10px;border-radius:6px;margin-bottom:12px;font-size:12px;"></div>
        <div style="display:grid;grid-template-columns:65px 1fr 120px 100px auto;gap:6px;margin-bottom:12px;">
          <input id="nom-num" type="number" min="1" placeholder="N° (1..)" class="utee-inp" />
          <input id="nom-nombre" type="text" placeholder="Nombre y Apellido" class="utee-inp" />
          <input id="nom-cedula" type="text" placeholder="Cédula" class="utee-inp" />
          <input id="nom-cuad" type="text" placeholder="Unidad/Rol" value="USAR" class="utee-inp" />
          <button id="nom-guardar" class="utee-btn-rep utee-btn-rep-nom">+ Guardar</button>
        </div>
        <div id="utee-tabla-nomina" style="font-size:12px;"></div>
      </div>
    `;
    document.body.appendChild(bg);
    document.getElementById("utee-cerrar-modal").onclick = () => (bg.style.display = "none");
    document.getElementById("nom-guardar").onclick = guardarIntegranteNomina;
  }

  async function abrirModalNomina() {
    let clave = sessionStorage.getItem("utee_clave_creador") || "";
    if (!clave) {
      clave = prompt("Acceso exclusivo Creadora del Sistema — Ingrese clave maestra:");
      if (!clave) return;
    }
    const r = await fetch("/api/repliegue/nomina", { headers: { "X-Clave-Creador": clave } });
    if (r.status === 403) {
      sessionStorage.removeItem("utee_clave_creador");
      alert("Clave no autorizada.");
      return;
    }
    sessionStorage.setItem("utee_clave_creador", clave);
    const data = await r.json();
    asegurarModalNomina();
    pintarTablaNomina(data);
    document.getElementById("utee-modal-nomina").style.display = "flex";
  }

  function pintarTablaNomina(data) {
    const abierta = data.vinculacion_abierta;
    const divCandado = document.getElementById("utee-estado-candado");
    divCandado.innerHTML = `
      <span>Estado del Bot para <code>/vincular</code>: <b style="color:${abierta ? "#00e676" : "#f87171"};">${abierta ? "ABIERTO TEMPORALMENTE" : "CERRADO (MODO DORMIDO)"}</b></span>
      <button id="btn-toggle-vinc" class="utee-btn-rep">${abierta ? "🔒 Cerrar Vinculación" : "🔓 Abrir Vinculación"}</button>
    `;
    document.getElementById("btn-toggle-vinc").onclick = async () => {
      const clave = sessionStorage.getItem("utee_clave_creador");
      await fetch(`/api/repliegue/nomina/vinculacion/${abierta ? 0 : 1}`, {
        method: "POST",
        headers: { "X-Clave-Creador": clave }
      });
      await abrirModalNomina();
    };

    const personal = data.personal || [];
    const proxNum = personal.length > 0 ? Math.max(...personal.map(p => Number(p.numero))) + 1 : 1;
    const inpNum = document.getElementById("nom-num");
    if (!inpNum.value) inpNum.value = proxNum;

    const cont = document.getElementById("utee-tabla-nomina");
    if (!personal.length) {
      cont.innerHTML = `<div style="color:#94a3b8;padding:10px;">Sin personal cargado. Inicie con el número 1.</div>`;
      return;
    }

    cont.innerHTML = personal.map(p => `
      <div style="display:flex;justify-content:space-between;align-items:center;padding:7px 6px;border-bottom:1px solid #162033;">
        <div>
          <b style="color:#38bdf8;">#${p.numero}</b> · <b>${p.nombre}</b>
          <span style="color:#94a3b8;"> | CI: ${p.cedula} | ${p.cuadrilla || ""}</span>
        </div>
        <div style="display:flex;align-items:center;gap:6px;">
          <span style="font-size:11px;color:${p.chat_id ? "#00e676" : "#fbbf24"};">
            ${p.chat_id ? "● Telegram OK" : "○ Pendiente"}
          </span>
          ${p.chat_id ? `<button data-reset="${p.numero}" class="utee-btn-rep" title="Reiniciar vínculo Telegram">↺</button>` : ""}
          <button data-del="${p.numero}" class="utee-btn-rep" style="border-color:#7f1d1d;color:#fca5a5;">✕</button>
        </div>
      </div>
    `).join("");

    cont.querySelectorAll("[data-reset]").forEach(b => {
      b.onclick = async () => {
        if (!confirm("¿Reiniciar vínculo de Telegram para este número de lista?")) return;
        await fetch(`/api/repliegue/nomina/reset-vinculo/${b.getAttribute("data-reset")}`, {
          method: "POST",
          headers: { "X-Clave-Creador": sessionStorage.getItem("utee_clave_creador") }
        });
        await abrirModalNomina();
      };
    });

    cont.querySelectorAll("[data-del]").forEach(b => {
      b.onclick = async () => {
        if (!confirm("¿Eliminar registro de la nómina oficial?")) return;
        await fetch(`/api/repliegue/nomina/${b.getAttribute("data-del")}`, {
          method: "DELETE",
          headers: { "X-Clave-Creador": sessionStorage.getItem("utee_clave_creador") }
        });
        await abrirModalNomina();
      };
    });
  }

  async function guardarIntegranteNomina() {
    const numero = parseInt(document.getElementById("nom-num").value, 10);
    const nombre = document.getElementById("nom-nombre").value.trim();
    const cedula = document.getElementById("nom-cedula").value.trim();
    const cuadrilla = document.getElementById("nom-cuad").value.trim() || "Rescate";
    if (!numero || !nombre || !cedula) {
      alert("Complete Número de lista, Nombre y Cédula.");
      return;
    }
    await fetch("/api/repliegue/nomina/agregar", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Clave-Creador": sessionStorage.getItem("utee_clave_creador")
      },
      body: JSON.stringify({ numero, nombre, cedula, cuadrilla })
    });
    document.getElementById("nom-num").value = "";
    document.getElementById("nom-nombre").value = "";
    document.getElementById("nom-cedula").value = "";
    await abrirModalNomina();
  }

  async function sincronizarEstado() {
    try {
      insertarBotonesBarraMapa();
      const r = await fetch("/api/repliegue/estado");
      if (r.ok) {
        estadoActual = await r.json();
        renderizarRepliegue(estadoActual);
      }
    } catch (e) {
    } finally {
      clearTimeout(timerRefresco);
      const espera = estadoActual && estadoActual.activo ? 3000 : 15000;
      timerRefresco = setTimeout(sincronizarEstado, espera);
    }
  }

  function iniciarModuloRepliegue() {
    inyectarEstilos();
    sincronizarEstado();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", iniciarModuloRepliegue);
  } else {
    iniciarModuloRepliegue();
  }
})();
