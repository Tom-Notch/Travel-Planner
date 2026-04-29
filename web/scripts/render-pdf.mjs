import { createServer } from "node:http";
import { readFile } from "node:fs/promises";
import { pathToFileURL } from "node:url";

import { chromium } from "playwright";

function argValue(name) {
  const index = process.argv.indexOf(name);
  if (index < 0 || index + 1 >= process.argv.length) return null;
  return process.argv[index + 1];
}

function send(res, status, body, contentType = "text/html; charset=utf-8") {
  res.writeHead(status, { "content-type": contentType });
  res.end(body);
}

function mapPage(mapSpec, apiKey) {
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
      top: 16px;
      left: 16px;
      padding: 8px 10px;
      border-radius: 8px;
      background: rgba(255, 255, 255, 0.94);
      color: #0f172a;
      font-size: 14px;
      font-weight: 700;
      box-shadow: 0 2px 8px rgba(15, 23, 42, 0.18);
    }
  </style>
</head>
<body>
  <div id="map"></div>
  <div class="title"></div>
  <script>
    const spec = ${data};
    window.__tpMapReady = false;
    window.gm_authFailure = () => {
      document.body.dataset.mapError = "auth";
      window.__tpMapReady = "error";
    };

    function extendBounds(bounds, point) {
      bounds.extend(new google.maps.LatLng(point.lat, point.lng));
    }

    window.initMap = function initMap() {
      document.querySelector(".title").textContent = spec.title;
      const map = new google.maps.Map(document.getElementById("map"), {
        center: { lat: 21.3099, lng: -157.8581 },
        zoom: 11,
        mapTypeControl: false,
        streetViewControl: false,
        fullscreenControl: false,
        clickableIcons: false,
        gestureHandling: "none",
      });

      const bounds = new google.maps.LatLngBounds();
      let count = 0;

      for (const pathSpec of spec.paths || []) {
        let path = [];
        if (pathSpec.encoded_polyline) {
          path = google.maps.geometry.encoding.decodePath(pathSpec.encoded_polyline);
        } else if (pathSpec.points) {
          path = pathSpec.points.map((p) => new google.maps.LatLng(p.lat, p.lng));
        }
        if (path.length === 0) continue;
        for (const point of path) bounds.extend(point);
        count += path.length;
        new google.maps.Polyline({
          map,
          path,
          geodesic: Boolean(pathSpec.geodesic),
          strokeColor: pathSpec.color,
          strokeOpacity: pathSpec.geodesic ? 0.72 : 0.95,
          strokeWeight: pathSpec.weight || 5,
        });
      }

      for (const markerSpec of spec.markers || []) {
        const position = { lat: markerSpec.lat, lng: markerSpec.lng };
        extendBounds(bounds, position);
        count += 1;
        new google.maps.Marker({
          map,
          position,
          title: markerSpec.title,
          label: {
            text: markerSpec.label,
            color: "#ffffff",
            fontWeight: "700",
            fontSize: "11px",
          },
          icon: {
            path: google.maps.SymbolPath.CIRCLE,
            scale: markerSpec.scale || 11,
            fillColor: markerSpec.color,
            fillOpacity: 1,
            strokeColor: "#ffffff",
            strokeWeight: 2,
          },
        });
      }

      if (count > 1) {
        map.fitBounds(bounds, 72);
      } else if (count === 1) {
        map.setCenter(bounds.getCenter());
        map.setZoom(14);
      }

      google.maps.event.addListenerOnce(map, "idle", () => {
        window.setTimeout(() => {
          window.__tpMapReady = true;
        }, 1200);
      });
    };
  </script>
  <script async defer src="https://maps.googleapis.com/maps/api/js?key=${key}&libraries=geometry&callback=initMap"></script>
</body>
</html>`;
}

async function withMapServer(spec, apiKey, fn) {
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
    send(res, 200, mapPage(mapSpec, apiKey));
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
        viewport: { width: 1400, height: 900, deviceScaleFactor: 1 },
      });
      await page.goto(`${origin}/map/${encodeURIComponent(mapSpec.id)}`, {
        waitUntil: "domcontentloaded",
        timeout: 30000,
      });
      await page.waitForFunction("window.__tpMapReady === true", null, {
        timeout: 45000,
      });
      await page.locator("#map").screenshot({ path: mapSpec.output_path });
      await page.close();
    }
  });
}

async function renderPdf(browser, spec) {
  const page = await browser.newPage();
  await page.goto(pathToFileURL(spec.htmlPath).href, {
    waitUntil: "networkidle",
    timeout: 30000,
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

const specPath = argValue("--spec");
if (!specPath) {
  console.error("Usage: node web/scripts/render-pdf.mjs --spec <render-spec.json>");
  process.exit(2);
}

const spec = JSON.parse(await readFile(specPath, "utf8"));
const apiKey = process.env.GOOGLE_MAPS_API_KEY || "";
const browser = await chromium.launch({ headless: true });

try {
  await renderMaps(browser, spec, apiKey);
  await renderPdf(browser, spec);
} finally {
  await browser.close();
}
