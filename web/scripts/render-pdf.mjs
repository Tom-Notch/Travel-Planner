import { createServer } from "node:http";
import { readFile } from "node:fs/promises";
import { pathToFileURL } from "node:url";

import { chromium } from "playwright";

// Map screenshots are embedded in the guide at the A4 content width (~174 mm),
// so ~1000 px is ~146 dpi. JPEG keeps a Google map near 200 KB instead of the
// 0.9-1.5 MB a lossless PNG costs, which keeps whole guides small enough to
// send as chat attachments.
const MAP_VIEWPORT = { width: 1000, height: 643, deviceScaleFactor: 1 };
const MAP_JPEG_QUALITY = 72;

function argValue(name) {
  const index = process.argv.indexOf(name);
  if (index < 0 || index + 1 >= process.argv.length) return null;
  return process.argv[index + 1];
}

function send(res, status, body, contentType = "text/html; charset=utf-8") {
  res.writeHead(status, { "content-type": contentType });
  res.end(body);
}

/* ------------------------------------------------------------------ */
/*  Google Maps page (WGS-84)                                          */
/* ------------------------------------------------------------------ */
function googleMapPage(mapSpec, apiKey) {
  const data = JSON.stringify(mapSpec).replaceAll("<", "\\u003c");
  const key = encodeURIComponent(apiKey);
  return `<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <style>
    html, body, #map {
      margin: 0;
      width: 100%;
      height: 100%;
      overflow: hidden;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    }
    .title {
      position: absolute;
      z-index: 1;
      top: 16px; left: 16px;
      padding: 8px 10px; border-radius: 8px;
      background: rgba(255,255,255,0.94);
      color: #0f172a; font-size: 14px; font-weight: 700;
      box-shadow: 0 2px 8px rgba(15,23,42,0.18);
    }
  </style>
</head>
<body>
<div id="map"></div>
<div class="title"></div>
<script>
const spec = ${data};
window.__tpMapReady = false;
window.gm_authFailure = () => { window.__tpMapReady = "error"; };

function formatDuration(m) {
  if (m == null || m <= 0) return null;
  const r = Math.round(m);
  if (spec.locale === "zh") {
    const h = Math.floor(r / 60), rem = r % 60;
    return (h ? h + "小时" : "") + (rem ? rem + "分钟" : "");
  }
  if (r < 60) return r + "m";
  const h = Math.floor(r / 60), rem = r % 60;
  return rem > 0 ? h + "h " + rem + "m" : h + "h";
}
function midpoint(path) {
  return path && path.length ? path[Math.floor(path.length / 2)] : null;
}

function addLabelOverlay(map, pos, text, opts) {
  opts = opts || {};
  const ov = new google.maps.OverlayView();
  ov.onAdd = function() {
    const d = document.createElement("div");
    d.textContent = text;
    Object.assign(d.style, {
      position: "absolute", whiteSpace: "nowrap", pointerEvents: "none",
      transform: "translate(-50%,-50%)",
      display: "inline-flex", alignItems: "center", justifyContent: "center",
      gap: "4px",
      padding: opts.padding || "3px 8px",
      borderRadius: opts.rounded === false ? "4px" : "999px",
      background: opts.background || "rgba(255,255,255,0.95)",
      color: opts.color || "#0f172a",
      border: "1px solid " + (opts.borderColor || "#cbd5e1"),
      boxShadow: "0 1px 4px rgba(15,23,42,0.18)",
      fontSize: opts.fontSize || "10px", fontWeight: "700", lineHeight: "1",
      fontFamily: '-apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif',
    });
    this.div = d;
    this.getPanes().overlayMouseTarget.appendChild(d);
  };
  ov.draw = function() {
    if (!this.div) return;
    const p = this.getProjection();
    const pt = p && p.fromLatLngToDivPixel(new google.maps.LatLng(pos.lat, pos.lng));
    if (!pt) return;
    this.div.style.left = (pt.x + (opts.offsetX || 0)) + "px";
    this.div.style.top = (pt.y + (opts.offsetY || 0)) + "px";
  };
  ov.onRemove = function() { if (this.div) this.div.remove(); this.div = null; };
  ov.setMap(map);
  return ov;
}

window.initMap = function() {
  document.querySelector(".title").textContent = spec.title;
  const map = new google.maps.Map(document.getElementById("map"), {
    center: { lat: 21.3099, lng: -157.8581 },
    zoom: 11,
    mapTypeControl: false, streetViewControl: false,
    fullscreenControl: false, clickableIcons: false, gestureHandling: "none",
  });
  const bounds = new google.maps.LatLngBounds();
  let count = 0;
  const overlays = [];

  for (const ps of spec.paths || []) {
    let path = [];
    if (ps.encoded_polyline) {
      path = google.maps.geometry.encoding.decodePath(ps.encoded_polyline);
    } else if (ps.points) {
      path = ps.points.map(p => new google.maps.LatLng(p.lat, p.lng));
    }
    if (!path.length) continue;
    path.forEach(p => bounds.extend(p));
    count += path.length;
    const line = new google.maps.Polyline({
      map, path, geodesic: Boolean(ps.geodesic),
      strokeColor: ps.color,
      strokeOpacity: ps.geodesic ? 0.72 : 0.95,
      strokeWeight: ps.weight || 5,
    });
    line.setOptions({
      icons: [{
        icon: { path: "M -2,1.5 L 0,-2 L 2,1.5",
          strokeColor: "#ffffff", strokeOpacity: 1, strokeWeight: 1.6, scale: 1 },
        offset: "0px", repeat: ps.geodesic ? "30px" : "16px",
      }],
    });
    if (ps.duration_minutes > 0) {
      const lp = midpoint(path);
      const t = formatDuration(ps.duration_minutes);
      if (lp && t) overlays.push(addLabelOverlay(map,
        { lat: lp.lat(), lng: lp.lng() },
        (ps.geodesic ? "✈ " : "🚗 ") + t,
        { color: ps.color, borderColor: ps.color, offsetY: -16 }));
    }
  }

  for (const ms of spec.markers || []) {
    const pos = { lat: ms.lat, lng: ms.lng };
    bounds.extend(new google.maps.LatLng(pos.lat, pos.lng));
    count++;
    new google.maps.Marker({ map, position: pos, title: ms.title,
      label: { text: ms.label, color: "#ffffff", fontWeight: "700", fontSize: "11px" },
      icon: { path: google.maps.SymbolPath.CIRCLE, scale: ms.scale || 11,
        fillColor: ms.color, fillOpacity: 1, strokeColor: "#ffffff", strokeWeight: 2 },
    });
    if (ms.duration_minutes >= 20) {
      const t = formatDuration(ms.duration_minutes);
      if (t) overlays.push(addLabelOverlay(map, pos, t,
        { color: "#1f2937", borderColor: ms.color, offsetY: 18, rounded: false }));
    }
  }

  if (count > 1) map.fitBounds(bounds, 72);
  else if (count === 1) { map.setCenter(bounds.getCenter()); map.setZoom(14); }

  google.maps.event.addListenerOnce(map, "tilesloaded", () => {
    setTimeout(() => { window.__tpMapReady = true; }, 1500);
  });
};
</script>
<script async defer src="https://maps.googleapis.com/maps/api/js?key=${key}&language=${mapSpec.locale === "zh" ? "zh-CN" : "en"}&libraries=geometry&callback=initMap"></script>
</body>
</html>`;
}

/* ------------------------------------------------------------------ */
/*  Amap (高德) page — GCJ-02, uses Amap JS API v2.0                  */
/* ------------------------------------------------------------------ */
function amapMapPage(mapSpec, apiKey) {
  const data = JSON.stringify(mapSpec).replaceAll("<", "\\u003c");
  // Amap key used in query param (loaded via script), no encoding needed.
  return `<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <style>
    html, body, #map {
      margin: 0; width: 100%; height: 100%; overflow: hidden;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    }
    .title {
      position: absolute; z-index: 1;
      top: 16px; left: 16px;
      padding: 8px 10px; border-radius: 8px;
      background: rgba(255,255,255,0.94);
      color: #0f172a; font-size: 14px; font-weight: 700;
      box-shadow: 0 2px 8px rgba(15,23,42,0.18);
    }
  </style>
</head>
<body>
<div id="map"></div>
<div class="title"></div>
<script>
const spec = ${data};
window.__tpMapReady = false;
window._AMapSecurityConfig = ${JSON.stringify({securityJsCode: ""})};

function formatDuration(m) {
  if (m == null || m <= 0) return null;
  const r = Math.round(m);
  if (spec.locale === "zh") {
    const h = Math.floor(r / 60), rem = r % 60;
    return (h ? h + "小时" : "") + (rem ? rem + "分钟" : "");
  }
  if (r < 60) return r + "m";
  const h = Math.floor(r / 60), rem = r % 60;
  return rem > 0 ? h + "h " + rem + "m" : h + "h";
}
function midpoint(path) {
  return path && path.length ? path[Math.floor(path.length / 2)] : null;
}

const A = 6378245.0;
const EE = 0.00669342162296594323;
function outOfChina(lat, lng) {
  return !(lng >= 72.004 && lng <= 137.8347 && lat >= 0.8293 && lat <= 55.8271);
}
function transformLat(x, y) {
  let ret = -100.0 + 2.0 * x + 3.0 * y + 0.2 * y * y + 0.1 * x * y + 0.2 * Math.sqrt(Math.abs(x));
  ret += ((20.0 * Math.sin(6.0 * x * Math.PI) + 20.0 * Math.sin(2.0 * x * Math.PI)) * 2.0) / 3.0;
  ret += ((20.0 * Math.sin(y * Math.PI) + 40.0 * Math.sin((y / 3.0) * Math.PI)) * 2.0) / 3.0;
  ret += ((160.0 * Math.sin((y / 12.0) * Math.PI) + 320.0 * Math.sin((y * Math.PI) / 30.0)) * 2.0) / 3.0;
  return ret;
}
function transformLng(x, y) {
  let ret = 300.0 + x + 2.0 * y + 0.1 * x * x + 0.1 * x * y + 0.1 * Math.sqrt(Math.abs(x));
  ret += ((20.0 * Math.sin(6.0 * x * Math.PI) + 20.0 * Math.sin(2.0 * x * Math.PI)) * 2.0) / 3.0;
  ret += ((20.0 * Math.sin(x * Math.PI) + 40.0 * Math.sin((x / 3.0) * Math.PI)) * 2.0) / 3.0;
  ret += ((150.0 * Math.sin((x / 12.0) * Math.PI) + 300.0 * Math.sin((x / 30.0) * Math.PI)) * 2.0) / 3.0;
  return ret;
}
function wgs84ToGcj02(lat, lng) {
  if (outOfChina(lat, lng)) return { lat, lng };
  let dLat = transformLat(lng - 105.0, lat - 35.0);
  let dLng = transformLng(lng - 105.0, lat - 35.0);
  const radLat = (lat / 180.0) * Math.PI;
  let magic = Math.sin(radLat);
  magic = 1.0 - EE * magic * magic;
  const sqrtMagic = Math.sqrt(magic);
  dLat = (dLat * 180.0) / (((A * (1.0 - EE)) / (magic * sqrtMagic)) * Math.PI);
  dLng = (dLng * 180.0) / ((A / sqrtMagic) * Math.cos(radLat) * Math.PI);
  return { lat: lat + dLat, lng: lng + dLng };
}
function decodePolyline(poly) {
  let index = 0, lat = 0, lng = 0;
  const coords = [];
  while (index < poly.length) {
    let b, shift = 0, result = 0;
    do { b = poly.charCodeAt(index++) - 63; result |= (b & 0x1f) << shift; shift += 5; } while (b >= 0x20);
    lat += ((result & 1) ? ~(result >> 1) : (result >> 1));
    shift = 0; result = 0;
    do { b = poly.charCodeAt(index++) - 63; result |= (b & 0x1f) << shift; shift += 5; } while (b >= 0x20);
    lng += ((result & 1) ? ~(result >> 1) : (result >> 1));
    coords.push({ lat: lat * 1e-5, lng: lng * 1e-5 });
  }
  return coords;
}
function toAmapPoint(pt) {
  const g = wgs84ToGcj02(pt.lat, pt.lng);
  return [g.lng, g.lat];
}

window.initAmap = function() {
  const AMap = window.AMap;
  document.querySelector(".title").textContent = spec.title;
  const map = new AMap.Map("map", {
    lang: spec.locale === "en" ? "en" : "zh_cn",
    center: [116.397, 39.908],
    zoom: 11, viewMode: "2D", mapStyle: "amap://styles/normal",
    mapTypeControl: false,  // 高德没有严格的mapTypeControl概念
    showIndoorMap: false,
    features: ["bg", "road", "building", "point"],
  });

  const allObjects = [];

  // Polylines are stored as WGS-84; shift to GCJ-02 at render time.
  for (const ps of spec.paths || []) {
    let path = [];
    if (ps.encoded_polyline) {
      path = decodePolyline(ps.encoded_polyline).map(toAmapPoint);
    } else if (ps.points) {
      path = ps.points.map(toAmapPoint);
    }
    if (!path || !path.length) continue;
    allObjects.push(path);

    const line = new AMap.Polyline({
      path: path,
      strokeColor: ps.color,
      strokeOpacity: ps.geodesic ? 0.72 : 0.95,
      strokeWeight: ps.weight || 5,
      lineJoin: "round",
      showDir: true,
      geodesic: Boolean(ps.geodesic),
    });
    map.add(line);

    if (ps.duration_minutes > 0) {
      const lp = midpoint(path);
      const t = formatDuration(ps.duration_minutes);
      if (lp && t) {
        const label = new AMap.Text({
          text: (ps.geodesic ? "✈ " : "🚗 ") + t,
          anchor: "center",
          offset: [0, -16],
          style: {
            "padding": "3px 8px",
            "borderRadius": "999px",
            "background": "rgba(255,255,255,0.95)",
            "border": "1px solid " + ps.color,
            "color": ps.color,
            "fontSize": "10px",
            "fontWeight": "700",
            "whiteSpace": "nowrap",
            "boxShadow": "0 1px 4px rgba(15,23,42,0.18)",
          },
          position: lp,
        });
        map.add(label);
      }
    }
  }

  // Markers are stored as WGS-84; shift to GCJ-02 at render time.
  for (const ms of spec.markers || []) {
    const shifted = wgs84ToGcj02(ms.lat, ms.lng);
    const pos = new AMap.LngLat(shifted.lng, shifted.lat);
    const marker = new AMap.Marker({
      position: pos,
      title: ms.title,
      label: {
        content: '<div style="background:' + ms.color +
                 ';color:#fff;font-weight:700;font-size:11px;' +
                 'width:22px;height:22px;border-radius:50%;' +
                 'display:flex;align-items:center;justify-content:center;' +
                 'border:2px solid #fff;box-shadow:0 1px 3px rgba(0,0,0,0.35)">' +
                 ms.label + '</div>',
        direction: "center",
        offset: new AMap.Pixel(0, 0),
      },
    });
    map.add(marker);
    allObjects.push(pos);

    if (ms.duration_minutes >= 20) {
      const t = formatDuration(ms.duration_minutes);
      if (t) {
        const label = new AMap.Text({
          text: t,
          position: pos,
          anchor: "top-center",
          offset: new AMap.Pixel(0, 28),
          style: {
            "padding": "2px 6px",
            "borderRadius": "4px",
            "background": "rgba(255,255,255,0.95)",
            "border": "1px solid " + ms.color,
            "color": "#1f2937",
            "fontSize": "10px",
            "fontWeight": "700",
            "whiteSpace": "nowrap",
          },
        });
        map.add(label);
      }
    }
  }

  // Auto-fit
  if (allObjects.length > 1) {
    map.setFitView(allObjects, false, [60, 60, 60, 60]);
  } else if (allObjects.length === 1) {
    map.setZoom(14);
    map.setCenter(allObjects[0]);
  }

  // Wait for tiles
  map.on("complete", function() {
    setTimeout(function() { window.__tpMapReady = true; }, 1500);
  });
};
</script>
<script src="https://webapi.amap.com/maps?v=2.0&key=${apiKey}&callback=initAmap"></script>
</body>
</html>`;
}

/* ------------------------------------------------------------------ */
/*  HTTP server that serves either Google or Amap map pages            */
/* ------------------------------------------------------------------ */
async function withMapServer(spec, apiKey, fn) {
  const provider = spec.provider || "google";
  const pageFn = provider === "amap" ? amapMapPage : googleMapPage;
  const mapsById = new Map((spec.maps || []).map((m) => [m.id, m]));

  const server = createServer((req, res) => {
    const url = new URL(req.url || "/", "http://127.0.0.1");
    if (!url.pathname.startsWith("/map/")) {
      send(res, 404, "not found", "text/plain; charset=utf-8");
      return;
    }
    const id = decodeURIComponent(url.pathname.slice("/map/".length));
    const mapSpec = mapsById.get(id);
    if (!mapSpec) {
      send(res, 404, "map not found", "text/plain; charset=utf-8");
      return;
    }
    send(res, 200, pageFn(mapSpec, apiKey));
  });

  await new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(0, "127.0.0.1", resolve);
  });
  const address = server.address();
  const origin = `http://127.0.0.1:${address.port}`;
  try {
    return await fn(origin);
  } finally {
    await new Promise((resolve) => server.close(resolve));
  }
}

async function renderMaps(browser, spec, apiKey) {
  if (!apiKey || !spec.maps || spec.maps.length === 0) return;
  await withMapServer(spec, apiKey, async (origin) => {
    for (const mapSpec of spec.maps) {
      const page = await browser.newPage({
        viewport: MAP_VIEWPORT,
      });
      // A single flaky/slow map (e.g. free AMAP key) must not abort the whole
      // PDF. Skip that map's screenshot and continue; the itinerary content
      // still renders in the final PDF.
      try {
        await page.goto(`${origin}/map/${encodeURIComponent(mapSpec.id)}`, {
          waitUntil: "domcontentloaded",
          timeout: 30000,
        });
        // Wait for the map to be fully rendered. Amap uses `complete` event.
        // Timeout is env-tunable so a machine where the map JS can't load
        // headlessly (e.g. domain-locked key) can fail fast and still emit the
        // itinerary PDF instead of hanging 45s per map.
        const mapTimeout = Number(process.env.MAP_READY_TIMEOUT_MS) || 45000;
        await page.waitForFunction(
          `window.__tpMapReady === true`,
          null,
          { timeout: mapTimeout },
        );
        const jpeg = /\.jpe?g$/i.test(mapSpec.output_path);
        await page.locator("#map").screenshot({
          path: mapSpec.output_path,
          ...(jpeg ? { type: "jpeg", quality: MAP_JPEG_QUALITY } : {}),
        });
      } catch (err) {
        console.warn(
          `[render-pdf] skipping map "${mapSpec.id}": ${err?.message || err}`,
        );
      } finally {
        await page.close();
      }
    }
  });
}

async function renderPdf(browser, spec) {
  const page = await browser.newPage();
  await page.goto(pathToFileURL(spec.htmlPath).href, {
    waitUntil: "networkidle",
    timeout: 30000,
  });
  await page.evaluate(async () => {
    await Promise.all(
      [...document.querySelectorAll("img[data-route-fallback]")].map(async (image) => {
        if (image.naturalWidth || !image.dataset.routeFallback) return;
        image.src = image.dataset.routeFallback;
        await image.decode();
      }),
    );
  });
  await page.emulateMedia({ media: "print" });
  await page.pdf({
    path: spec.pdfPath,
    format: spec.paperSize || "A4",
    printBackground: true,
    margin: {
      top: "0.35in",
      right: "0.35in",
      bottom: "0.35in",
      left: "0.35in",
    },
  });
  await page.close();
}

/* ------------------------------------------------------------------ */
/*  Main entry point                                                   */
/* ------------------------------------------------------------------ */
const specPath = argValue("--spec");
if (!specPath) {
  console.error("Usage: node web/scripts/render-pdf.mjs --spec <render-spec.json>");
  process.exit(2);
}

const spec = JSON.parse(await readFile(specPath, "utf8"));
const provider = spec.provider || "google";
const apiKey = provider === "amap"
  ? (process.env.AMAP_JS_KEY || "")
  : (process.env.GOOGLE_MAPS_API_KEY || "");

// Let Playwright resolve its own bundled Chromium (cross-platform).
// An explicit executablePath here would hardcode one machine's browser path.
const browser = await chromium.launch({
  headless: true,
  executablePath: process.env.PLAYWRIGHT_CHROMIUM_PATH || undefined,
});

try {
  await renderMaps(browser, spec, apiKey);
  await renderPdf(browser, spec);
} finally {
  await browser.close();
}
