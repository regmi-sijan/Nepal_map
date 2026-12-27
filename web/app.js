import * as maplibregl from "./vendor/maplibre-gl.mjs";
import { $, CLASS_NAMES, COLORS, KINDS, LEVELS, ago, api, choice, count, embed, h, metres, minutes, note } from "./ui.js";
import { createStreet } from "./street.js";

const view = $("view");
const PLACE_NAMES = { neighbourhood: "neighbourhood", attraction: "attraction", viewpoint: "viewpoint", temple: "temple or shrine", historic: "historic site" };
let stats = {};
let areas = [];
const byId = new Map();
const trip = { from: null, to: null };

// ---- Map ------------------------------------------------------------------

const tileUrl = (kind) => `${location.origin}/tiles/${kind}/{z}/{x}/{y}?v=${stats[kind === "base" ? "version" : "media_version"] || 0}`;
const byRank = (list) => ["match", ["get", "rank"], ...list.flatMap((v, i) => (i < 7 ? [i, v] : [])), list[7]];
const width = (scale) => ["interpolate", ["exponential", 1.5], ["zoom"],
  5, byRank([1.6, 1, 0.6, 0.4, 0.3, 0.3, 0.2, 0.2].map((v) => v * scale)),
  10, byRank([3, 2.4, 1.8, 1.3, 0.8, 0.7, 0.5, 0.4].map((v) => v * scale)),
  14, byRank([6.5, 5.5, 4.8, 4, 3, 2.8, 1.7, 1.1].map((v) => v * scale)),
  18, byRank([26, 23, 21, 18, 15, 14, 8, 3].map((v) => v * scale))];
// Offsets that put a line on the left or right edge of its street.
const edge = (sign) => ["interpolate", ["exponential", 1.5], ["zoom"], 12, sign * 2, 14, byRank([4, 4, 3.5, 3, 2.5, 2.5, 2, 2].map((v) => v * sign)), 18, byRank([15, 13, 12, 11, 9, 8, 5, 3].map((v) => v * sign))];
const SEEN = ["match", ["get", "age"], 0, "#00806b", 1, "#6bb5a8", "#a9b4bd"];
const BAD = ["match", ["get", "level"], 3, "#8f0019", 2, "#d95f02", "#a88400"];
const side = (id, layer, which, paint) => ({ id, type: "line", source: "media", "source-layer": layer, minzoom: layer === "bad" ? 12 : 14, filter: ["==", ["get", "side"], which],
  layout: { "line-cap": "butt", "line-join": "round" }, paint: { ...paint, "line-offset": which === "middle" ? 0 : edge(which === "left" ? -1 : 1) } });
const FONT = ["Mukta"];
const BOLD = ["Mukta Bold"];
const empty = { type: "FeatureCollection", features: [] };

function style() {
  const line = (id, extra) => ({ id, type: "line", source: "base", "source-layer": "roads", layout: { "line-join": "round", "line-cap": "round" }, ...extra });
  const file = (part, weight) => `${location.origin}/vendor/mukta-${part}-${weight}-normal.woff2`;
  const face = (weight) => [
    { url: file("latin", weight), "unicode-range": ["U+0020-007E", "U+00A0-00FF", "U+2013-2026"] },
    { url: file("latin-ext", weight), "unicode-range": ["U+0100-024F", "U+1E00-1EFF"] },
    { url: file("devanagari", weight), "unicode-range": ["U+0900-097F", "U+200C-200D"] }];
  return {
    version: 8,
    "font-faces": { Mukta: face(400), "Mukta Bold": face(700) },
    sources: {
      osm: { type: "raster", tiles: ["https://tile.openstreetmap.org/{z}/{x}/{y}.png"], tileSize: 256, maxzoom: 19 },
      base: { type: "vector", tiles: [tileUrl("base")], minzoom: 4, maxzoom: 16, attribution: '<a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">© OpenStreetMap contributors</a>, borders: National Geoportal of Nepal, starter roads: Natural Earth' },
      media: { type: "vector", tiles: [tileUrl("media")], minzoom: 4, maxzoom: 17 },
      picked: { type: "geojson", data: empty },
      trip: { type: "geojson", data: empty },
    },
    layers: [
      { id: "bg", type: "background", paint: { "background-color": "#dbe3e8" } },
      { id: "land", type: "fill", source: "base", "source-layer": "areas", paint: { "fill-color": ["match", ["get", "type"], "Protected area", "#dbe8d3", "#f6f7f3"], "fill-antialias": false } },
      { id: "osm", type: "raster", source: "osm", minzoom: 8, paint: { "raster-saturation": -0.55, "raster-opacity": 0.6 } },
      { id: "border", type: "line", source: "base", "source-layer": "areas", paint: { "line-color": "#7d8ca0", "line-width": ["interpolate", ["linear"], ["zoom"], 5, 0.5, 9, 0.8, 14, 1.6], "line-dasharray": [3, 2], "line-opacity": 0.75 } },
      line("casing", { minzoom: 8, filter: ["all", ["<", ["get", "rank"], 7], ["!", ["has", "approx"]]], paint: { "line-color": ["match", ["get", "rank"], 0, "#8e0b20", 1, "#a3451a", 2, "#a87312", "#8e98a3"], "line-width": width(1.45) } }),
      line("road", { filter: ["<", ["get", "rank"], 7], layout: { "line-join": "round", "line-cap": "round", "line-sort-key": ["-", 9, ["get", "rank"]] }, paint: { "line-color": byRank(COLORS), "line-width": width(1), "line-opacity": ["interpolate", ["linear"], ["zoom"], 9, ["case", ["has", "approx"], 0.75, 1], 14, ["case", ["has", "approx"], 0.3, 1]] } }),
      { id: "building", type: "line", source: "base", "source-layer": "roads", filter: ["has", "building"], paint: { "line-color": "#17202b", "line-width": width(0.45), "line-dasharray": [1.5, 1.5] } },
      line("trail", { filter: ["==", ["get", "rank"], 7], layout: {}, paint: { "line-color": COLORS[7], "line-width": width(1), "line-dasharray": [2, 1.5] } }),
      { id: "picked", type: "line", source: "picked", layout: { "line-join": "round", "line-cap": "round" }, paint: { "line-color": "#003893", "line-width": ["interpolate", ["linear"], ["zoom"], 6, 4, 14, 9, 18, 26], "line-opacity": 0.55 } },
      side("seen-left", "seen", "left", { "line-color": SEEN, "line-width": 3 }), side("seen-right", "seen", "right", { "line-color": SEEN, "line-width": 3 }),
      side("seen-middle", "seen", "middle", { "line-color": SEEN, "line-width": 2 }),
      side("bad-left", "bad", "left", { "line-color": BAD, "line-width": 6 }), side("bad-right", "bad", "right", { "line-color": BAD, "line-width": 6 }),
      { id: "trip", type: "line", source: "trip", layout: { "line-join": "round", "line-cap": "round" }, paint: { "line-color": "#003893", "line-width": ["interpolate", ["linear"], ["zoom"], 6, 4, 14, 8] } },
      { id: "road-name", type: "symbol", source: "base", "source-layer": "roads", minzoom: 12, filter: ["has", "name"], layout: { "symbol-placement": "line", "text-field": ["get", "name"], "text-font": FONT, "text-size": 13, "symbol-spacing": 320 }, paint: { "text-color": "#17202b", "text-halo-color": "#fff", "text-halo-width": 1.6 } },
      { id: "road-ref", type: "symbol", source: "base", "source-layer": "roads", minzoom: 9, filter: ["all", ["has", "ref"], ["<", ["get", "rank"], 3]], layout: { "symbol-placement": "line", "text-field": ["get", "ref"], "text-font": BOLD, "text-size": 12, "symbol-spacing": 420, "text-rotation-alignment": "viewport" }, paint: { "text-color": "#fff", "text-halo-color": "#0b6b3a", "text-halo-width": 3 } },
      { id: "arrows", type: "symbol", source: "base", "source-layer": "roads", minzoom: 15.5, filter: ["has", "oneway"], layout: { "symbol-placement": "line", "symbol-spacing": 200, "icon-image": "arrow", "icon-size": 0.38, "icon-rotate": ["case", ["<", ["get", "oneway"], 0], 180, 0], "icon-allow-overlap": true, "icon-ignore-placement": true } },
      { id: "place", type: "symbol", source: "base", "source-layer": "places", layout: { "text-field": ["get", "name"], "text-font": ["case", ["<", ["get", "ord"], 9], ["literal", BOLD], ["literal", FONT]], "text-size": ["interpolate", ["linear"], ["zoom"], 5, ["match", ["get", "ord"], 4, 17, 5, 15, 6, 13, 12], 12, ["match", ["get", "ord"], 4, 26, 5, 24, 6, 20, 8, 17, 13]], "symbol-sort-key": ["get", "ord"], "text-padding": 6, "text-max-width": 8 }, paint: { "text-color": "#17202b", "text-halo-color": "rgba(255,255,255,.95)", "text-halo-width": 1.8 } },
      { id: "media", type: "circle", source: "media", "source-layer": "media", paint: { "circle-color": "#003893", "circle-stroke-color": "#fff", "circle-stroke-width": 2, "circle-radius": ["interpolate", ["linear"], ["get", "n"], 1, 7, 10, 12, 100, 18] } },
      { id: "media-n", type: "symbol", source: "media", "source-layer": "media", filter: [">", ["get", "n"], 1], layout: { "text-field": ["to-string", ["get", "n"]], "text-font": BOLD, "text-size": 12, "text-allow-overlap": true, "text-ignore-placement": true }, paint: { "text-color": "#fff" } },
      { id: "problems", type: "symbol", source: "media", "source-layer": "problems", layout: { "icon-image": ["concat", ["case", ["==", ["get", "kind"], "construction"], "works", "bad"], ["to-string", ["get", "level"]], ["case", ["==", ["get", "rough"], 1], "r", ""]], "icon-size": 0.5, "icon-allow-overlap": true, "icon-ignore-placement": true, "symbol-sort-key": ["get", "level"] } },
    ],
  };
}

/** Map symbols, drawn here so no image files are needed. Hollow means the exact spot isn't known. */
function drawIcons() {
  const make = (draw) => {
    const c = Object.assign(document.createElement("canvas"), { width: 52, height: 52 }).getContext("2d");
    c.translate(26, 26);
    draw(c);
    return c.getImageData(0, 0, 52, 52);
  };
  map.addImage("arrow", make((c) => {
    c.strokeStyle = "#17202b"; c.lineWidth = 5; c.lineCap = c.lineJoin = "round";
    c.beginPath(); c.moveTo(-14, 0); c.lineTo(14, 0); c.moveTo(4, -10); c.lineTo(14, 0); c.lineTo(4, 10); c.stroke();
  }));
  const colors = { 1: "#a88400", 2: "#d95f02", 3: "#8f0019" };
  for (const [level, color] of Object.entries(colors)) for (const rough of ["", "r"]) for (const shape of ["bad", "works"]) {
    map.addImage(shape + level + rough, make((c) => {
      if (shape === "bad") c.rotate(Math.PI / 4);
      const s = shape === "bad" ? 15 : 17;
      c.fillStyle = "#fff"; c.fillRect(-s - 3, -s - 3, 2 * s + 6, 2 * s + 6);
      c.fillStyle = color; c.fillRect(-s, -s, 2 * s, 2 * s);
      if (rough) { c.fillStyle = "#fff"; c.fillRect(-s + 5, -s + 5, 2 * s - 10, 2 * s - 10); }
      if (shape === "bad") c.rotate(-Math.PI / 4);
      c.fillStyle = rough ? color : "#fff";
      if (shape === "bad") { c.fillRect(-2.5, -11, 5, 13); c.fillRect(-2.5, 5, 5, 5); } // an exclamation mark
      else for (const y of [-8, 3]) { c.fillRect(-10, y, 20, 5); } // a road barrier
    }));
  }
}

let map;
let street;
let picking = null; // set while someone picks the right street for an uncertain item
const pin = new maplibregl.Marker({ color: "#c8102e" });

function startMap() {
  map = new maplibregl.Map({
    container: "map", style: style(), hash: true, minZoom: 5, maxZoom: 18,
    bounds: [[80.0, 26.3], [88.25, 30.5]], fitBoundsOptions: { padding: { top: 20, bottom: 20, left: 20, right: 40 } }, maxBounds: [[74, 22], [94, 35]],
    attributionControl: { compact: false }, dragRotate: false, pitchWithRotate: false,
  });
  map.touchZoomRotate.disableRotation();
  map.addControl(new maplibregl.NavigationControl({ showCompass: false }), "top-right");
  map.addControl(new maplibregl.ScaleControl(), "bottom-right");
  street = createStreet(map, { refresh, onmove: showStreet, onclose: showHome });
  map.on("click", (e) => {
    const [x, y] = [e.point.x, e.point.y];
    if (picking) return picking(e.lngLat);
    const trouble = map.queryRenderedFeatures([[x - 8, y - 8], [x + 8, y + 8]], { layers: ["problems"] })[0];
    if (trouble) return openProblem(trouble.properties.rid);
    const onStreet = map.getZoom() >= 13.5 && map.queryRenderedFeatures([[x - 4, y - 4], [x + 4, y + 4]], { layers: ["road", "trail"] }).some((f) => !f.properties.approx);
    const onPhoto = map.queryRenderedFeatures([x, y], { layers: ["media"] }).length > 0;
    if (street.isOpen() || (onStreet && !onPhoto)) return openStreet({ lat: e.lngLat.lat, lon: e.lngLat.lng });
    const near = [[e.point.x - 6, e.point.y - 6], [e.point.x + 6, e.point.y + 6]];
    const bubble = map.queryRenderedFeatures(near, { layers: ["media"] })[0];
    const [lon, lat] = bubble ? bubble.geometry.coordinates : e.lngLat.toArray();
    showPoint(lon, lat);
  });
  for (const id of ["media", "road", "trail", "problems"]) {
    map.on("mouseenter", id, () => (map.getCanvas().style.cursor = "pointer"));
    map.on("mouseleave", id, () => (map.getCanvas().style.cursor = ""));
  }
  map.on("moveend", loadStreets);
  map.on("load", () => { drawIcons(); setBackdrop(stats.roads !== "full"); loadStreets(); });
  let worked = false; // no internet: fall back to our own map and labels
  map.on("data", (e) => { if (e.sourceId === "osm" && e.tile?.state === "loaded") worked = true; });
  map.on("error", (e) => { if (e.sourceId === "osm") { if (!worked) setBackdrop(false); } else console.error(e.error); });
  window.nepalMap = map; // handy in the browser console
}

/** OpenStreetMap's picture tiles bring their own labels, so ours step aside while they show. */
function setBackdrop(on) {
  $("backdrop").firstChild.checked = on;
  map.setLayoutProperty("osm", "visibility", on ? "visible" : "none");
  map.setLayerZoomRange("place", 0, on ? 8 : 24);
  map.setLayerZoomRange("road-name", on ? 14 : 12, 24); // up close our streets cover the picture's street names
}

const pick = (geometry) => map.getSource("picked").setData(geometry ? { type: "Feature", properties: {}, geometry } : empty);
const fit = (b) => map.fitBounds([[b[0], b[1]], [b[2], b[3]]], { padding: 60, maxZoom: 15 });

async function refresh() {
  const old = stats;
  stats = await api("/api/stats");
  if (map && old.version !== stats.version) map.getSource("base").setTiles([tileUrl("base")]);
  if (map && old.media_version !== stats.media_version) map.getSource("media").setTiles([tileUrl("media")]);
}

// ---- Streets for the area on screen, fetched once and kept ----------------

let streetTimer;
let streetsBusy = false;
let retryAfter = 0;
function loadStreets() {
  clearTimeout(streetTimer);
  if (stats.roads === "full" || map.getZoom() < 14) return;
  streetTimer = setTimeout(async () => {
    if (streetsBusy || Date.now() < retryAfter) return;
    streetsBusy = true;
    const b = map.getBounds();
    const busy = setTimeout(() => note("Loading streets for this area…", 0), 500);
    try {
      const r = await api("/api/load", { bbox: [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()] });
      clearTimeout(busy);
      if (r.ways) {
        await refresh();
        note(`${count(r.ways, "street or path", "streets and paths")} added to your map`);
        again?.();
      } else note("");
    } catch (e) {
      clearTimeout(busy);
      retryAfter = Date.now() + 20000;
      note(`Couldn't load streets here. ${e.message}`, 9000);
    }
    streetsBusy = false;
  }, 600);
}

// ---- Side panel -----------------------------------------------------------

let ticket = 0; // the newest request wins when someone clicks quickly
let again = null; // redraws the current view after new streets arrive
function stopPicking() {
  if (picking) { picking = null; note(""); map.getCanvas().style.cursor = ""; }
}
async function show(load, draw, redraw) {
  stopPicking();
  const mine = ++ticket;
  again = redraw;
  try {
    const data = await load();
    if (mine !== ticket) return;
    view.replaceChildren(...draw(data).flat(3).filter(Boolean));
    view.scrollTop = 0;
  } catch (e) {
    if (mine === ticket) view.replaceChildren(h("p", { class: "box warn" }, e.message));
  }
}

const crumbs = (list) => h("div", { class: "crumbs" }, list.map((a, i) => [
  i ? ", " : "", a.type === "Province" || a.type === "District" ? a.name : h("button", { onclick: () => showUnit(a.id) }, a.name)]));
const shield = (ref) => ref && h("span", { class: "shield" }, ref);
const swatch = (rank) => h("span", { class: "swatch", style: { background: COLORS[rank] } });

function roadRow(r) {
  return h("li", {}, h("button", { onclick: () => showRoad(r.id) }, swatch(r.rank), shield(r.ref),
    h("span", { class: "grow" }, r.name || (r.ref ? "" : "Unnamed road")), h("small", {}, metres(r.length_m))));
}

function showHome() {
  ticket++;
  again = showHome;
  stopPicking();
  street?.close(true);
  pin.remove();
  if (map?.isStyleLoaded()) pick(null);
  const full = stats.roads === "full";
  const tree = areas.filter((a) => a.level === "province").map((p) => {
    const districts = areas.filter((a) => a.parent === p.id);
    return h("details", {}, h("summary", {}, p.name, " ", h("small", {}, `${districts.length} districts`)),
      districts.map((d) => h("details", {}, h("summary", {}, d.name), h("ul", { class: "rows" },
        areas.filter((a) => a.parent === d.id).map((u) => h("li", {}, h("button", { onclick: () => showUnit(u.id, true) },
          h("span", { class: "grow" }, u.name), h("small", {}, u.media ? count(u.media, "item", "items") : u.type))))))));
  });
  view.replaceChildren(...[
    h("h1", {}, "Streets of Nepal"),
    h("p", { class: "sub" }, "Click a street to look along it, or pick a place below."),
    h("div", { class: "acts" },
      h("button", { class: "btn main", onclick: () => showUpdates() }, stats.open_problems ? `Road problems (${stats.open_problems})` : "Road problems"),
      h("button", { class: "btn", onclick: showInspect }, `To inspect (${stats.to_check})`)),
    h("p", { class: "sub" }, stats.watched_at ? `Sources last checked ${ago(stats.watched_at)}. ` : "Sources are being checked for the first time. ",
      h("button", { class: "text", onclick: showSources }, "Sources and storage")),
    full
      ? h("p", { class: "box" }, `Every mapped road is stored: ${stats.km.toLocaleString()} km in ${stats.road_pieces.toLocaleString()} pieces, as of ${stats.roads_date}.`)
      : h("div", { class: "box warn" },
        stats.roads === "starter" ? "You're seeing approximate main highways. " : "Streets are stored for the areas you've visited. ",
        "Zoom in close to load the streets of an area. News can only be matched to stored roads, so store them all once. Stop the map and run:", h("code", {}, "python3 run.py full")),
    h("h2", {}, "Provinces"), tree].flat().filter(Boolean));
  view.scrollTop = 0;
}

function showUnit(id, move) {
  street.close(true);
  pin.remove();
  pick(null);
  return show(() => api(`/api/area/${id}`), (a) => {
    if (move) fit(a.bbox);
    const partly = a.loaded < 1;
    return [
      crumbs(a.chain), h("h1", {}, a.name), h("p", { class: "sub" }, a.type),
      finder({ unit: a.id }, () => showUnit(id)),
      watcher("unit", a.id, a.name),
      problemList(a.problems),
      mediaBlock(a.media, "No photos or articles collected here yet."),
      h("h2", {}, a.roads.length ? `Roads (${a.roads.length})` : "Roads"),
      partly && h("p", { class: "box warn" }, a.loaded > 0 ? `Streets are stored for about ${Math.round(a.loaded * 100)}% of this area. Zoom in on the rest to load it.` : "Streets for this area aren't stored yet. Zoom in to load them."),
      a.roads.length ? h("ul", { class: "rows" }, a.roads.slice(0, 200).map(roadRow)) : !partly && h("p", { class: "sub" }, "No named roads are mapped here."),
      a.roads.length > 200 && h("p", { class: "sub" }, `The 200 biggest are listed. Search by name for the other ${a.roads.length - 200}.`),
      a.unnamed.pieces > 0 && h("p", { class: "sub" }, `Plus ${metres(a.unnamed.length_m)} of roads and paths without a name.`),
    ];
  }, () => showUnit(id));
}

function showRoad(id) {
  street.close(true);
  pin.remove();
  return show(() => api(`/api/road/${id}`), (r) => {
    pick(r.geometry);
    fit(r.bbox);
    const known = Object.entries(r.surface).filter(([k]) => k !== "not recorded");
    return [
      h("h1", {}, shield(r.ref), r.name || (r.ref ? "" : "Unnamed road")),
      r.name_ne && h("p", { class: "sub", lang: "ne" }, r.name_ne),
      h("p", {}, `${metres(r.length_m)} mapped`, known.length ? `, mostly ${known[0][0].replaceAll("_", " ")}` : ""),
      finder({ road: r.id }, () => showRoad(id)),
      watcher("road", r.id, r.name || r.ref),
      problemList(r.problems),
      mediaBlock(r.media, "No photos collected along this road yet."),
      h("h2", {}, `Passes through (${r.cities.length})`),
      h("ul", { class: "rows" }, r.cities.map((c) => h("li", {}, h("button", { onclick: () => showUnit(c.id, true) },
        h("span", { class: "grow" }, c.name), h("small", {}, metres(c.length_m)))))),
    ];
  });
}

function showPoint(lon, lat) {
  pin.setLngLat([lon, lat]).addTo(map);
  pick(null);
  return show(() => api(`/api/at?lat=${lat}&lon=${lon}`), (p) => {
    if (p.outside) return [h("h1", {}, "Outside Nepal"), h("p", { class: "sub" }, "This map stops at the border.")];
    const r = p.road;
    const spot = p.places[0]?.dist_m < 150 ? p.places[0] : null;
    const on = r && r.dist_m < 40;
    const roadTitle = r && (r.name || (r.ref ? "" : CLASS_NAMES[r.class]));
    const kind = r && [CLASS_NAMES[r.class], r.surface?.replaceAll("_", " "), r.oneway ? "one-way" : ""].filter(Boolean);
    if (on && !spot && !r.name && !r.ref) kind?.shift(); // the title already says it
    const about = r && (r.approx ? `${metres(r.dist_m)} from an approximate highway line. Zoom in for the real roads.`
      : (on ? "" : `${metres(r.dist_m)} from ${r.name || r.ref || "an unnamed road"}. `) + kind.join(", "));
    const here = { lon, lat, name: spot?.name || (on && (r.name || r.ref)) || p.area[0].name };
    return [
      crumbs(p.area),
      h("h1", {}, spot ? spot.name : on ? [shield(r.ref), roadTitle] : p.area[0].name),
      spot && h("p", { class: "sub" }, PLACE_NAMES[spot.kind] || spot.kind),
      about && h("p", {}, about),
      r && !r.approx && r.dist_m < 150 && h("div", { class: "acts" }, h("button", { class: "btn main", onclick: () => openStreet({ way: r.way_id, pos: r.pos }) }, "Look along this street"),
        r.road_id && h("button", { class: "btn", onclick: () => showRoad(r.road_id) }, "See the whole road")),
      finder({ lon, lat }, () => showPoint(lon, lat)),
      h("div", { class: "acts" },
        h("button", { class: "btn", onclick: () => setTrip("from", here) }, "Route from here"),
        h("button", { class: "btn", onclick: () => setTrip("to", here) }, "Route to here")),
      mediaBlock(p.media, "Nothing collected near this point yet.", p.media.length ? `Within ${metres(p.reach_m)}` : null),
      linkForm(lon, lat),
      p.places.length > 0 && [h("h2", {}, "Nearby"), h("ul", { class: "rows" }, p.places.map((s) => h("li", {},
        h("button", { onclick: () => { map.flyTo({ center: [s.lon, s.lat], zoom: Math.max(map.getZoom(), 15) }); showPoint(s.lon, s.lat); } },
          h("span", { class: "grow" }, s.name), h("small", {}, metres(s.dist_m))))))],
    ];
  }, () => showPoint(lon, lat));
}

/** The button that sends the agent out. */
function finder(target, redraw) {
  const out = h("p", { class: "sub" });
  const btn = h("button", { class: "btn", onclick: async () => {
    btn.disabled = true;
    btn.textContent = "Searching…";
    out.textContent = "This takes up to a minute.";
    const mine = ticket;
    try {
      const r = await api("/api/explore", { ...target, force: true });
      await refresh();
      const msg = r.problems?.length ? r.problems.join(" ") : r.added ? `${count(r.added, "new item", "new items")} added` : "Nothing new found";
      note(msg + (r.reports ? `, ${count(r.reports, "road problem", "road problems")} found` : "") + (r.unsure ? `. ${count(r.unsure, "item needs", "items need")} inspecting` : ""), 8000);
      if (mine === ticket) await redraw();
    } catch (e) {
      out.textContent = e.message;
    }
    btn.disabled = false;
    btn.textContent = "Find photos and info";
  } }, "Find photos and info");
  return [h("div", { class: "acts" }, btn), out];
}

function mediaBlock(items, none, title) {
  return [h("h2", {}, title ? `Photos and info (${title.toLowerCase()})` : "Photos and info"),
    items.length ? h("ul", { class: "media" }, items.map((m) => card(m))) : h("p", { class: "sub" }, none)];
}

function card(m) {
  const open = { href: m.url, target: "_blank", rel: "noopener noreferrer" };
  const by = h("div", { class: "by" }, [m.author, m.source].filter(Boolean).join(", "),
    m.license && [", ", m.license_url ? h("a", { href: m.license_url, target: "_blank", rel: "noopener noreferrer" }, m.license) : m.license]);
  if (m.kind === "article" || m.kind === "link" || !m.thumb) {
    const frame = m.kind === "link" && m.url.startsWith("https:") && embed(m.url);
    const li = h("li", { class: "wide" },
      h("a", { class: "t", ...open }, m.title), m.descr && h("p", {}, m.descr), by,
      frame && h("div", { class: "acts" }, h("button", { class: "btn", onclick: (e) => {
        e.target.replaceWith(h("iframe", { src: frame, title: m.title, loading: "lazy", allowFullscreen: true, referrerPolicy: "strict-origin-when-cross-origin" }));
      } }, "Show here")));
    return li;
  }
  return h("li", {}, h("a", { class: "pic", ...open }, picture(m), m.kind === "video" && h("span", { class: "play" }, "Video")),
    h("a", { class: "t", ...open }, m.title), by);
}

const picture = (m) => h("img", { src: m.thumb, alt: m.title, loading: "lazy", onerror: (e) => e.target.remove() });

function linkForm(lon, lat, after = () => showPoint(lon, lat)) {
  const url = h("input", { type: "url", required: true, placeholder: "https://www.instagram.com/p/…", "aria-label": "Link to a public post" });
  const text = h("input", { type: "text", maxLength: 200, placeholder: "What does it show? (optional)", "aria-label": "Description" });
  return h("details", {}, h("summary", {}, "Attach a public post or video"),
    h("form", { class: "link-form", onsubmit: async (e) => {
      e.preventDefault();
      try {
        await api("/api/link", { url: url.value, note: text.value, lon, lat });
        await refresh();
        note("Attached to this spot");
        after();
      } catch (err) { note(err.message); }
    } }, h("p", { class: "sub" }, "Facebook, Instagram, TikTok, YouTube or any public page."), url, text, h("button", { class: "btn" }, "Attach")));
}

// ---- Street view, problems, inspection -----------------------------------

function openStreet(where) {
  pin.remove();
  pick(null);
  return street.open(where).catch((e) => note(e.message));
}

/** What the side panel shows while you look along a street. */
function showStreet(v) {
  ticket++;
  again = null;
  pin.remove();
  const facts = [CLASS_NAMES[v.class], v.surface?.replaceAll("_", " "), v.smoothness && `${v.smoothness.replaceAll("_", " ")} surface`, v.lanes && count(+v.lanes || v.lanes, "lane", "lanes"),
    v.width && `${v.width.replace(/ ?m$/, "")} m wide`, v.oneway ? "one-way" : null, v.bridge && "bridge",
    v.sidewalk && { none: "no sidewalk", both: "sidewalk on both sides", left: "sidewalk on your left", right: "sidewalk on your right" }[v.sidewalk]].filter(Boolean);
  view.replaceChildren(...[
    crumbs(v.area), h("h1", {}, shield(v.ref), v.name || (v.ref ? "" : CLASS_NAMES[v.class])), v.name_ne && v.name_ne !== v.name && h("p", { class: "sub", lang: "ne" }, v.name_ne),
    h("p", {}, facts.join(", ")),
    v.building && h("p", { class: "box warn" }, "The map says this street is still being built."),
    h("h2", {}, "Problems here"),
    v.problems.length ? h("ul", { class: "cards" }, v.problems.map((p) => problemCard(p, v))) : h("p", { class: "sub" }, "None known at this spot."),
    problemForm(v),
    h("div", { class: "acts" }, v.road && h("button", { class: "btn", onclick: () => showRoad(v.road) }, "See the whole road"),
      h("button", { class: "btn", onclick: () => setTrip("from", { lon: v.lon, lat: v.lat, name: v.name || v.ref || "here" }) }, "Route from here"),
      h("button", { class: "btn", onclick: () => setTrip("to", { lon: v.lon, lat: v.lat, name: v.name || v.ref || "here" }) }, "Route to here")),
    linkForm(v.lon, v.lat, () => openStreet({ way: v.way, pos: v.pos, sense: v.sense }))].flat(3).filter(Boolean));
  view.scrollTop = 0;
}

const levelTag = (p) => h("span", { class: `level l${p.level}` }, p.state === "fixed" ? "Fixed" : LEVELS[p.level]);
const sourceLink = (p) => (p.url ? h("a", { href: p.url, target: "_blank", rel: "noopener noreferrer" }, p.source) : p.source);
const sideText = (p) => ({ left: "on the left side", right: "on the right side", both: "on both sides" })[p.side];

function problemCard(p, v) {
  const where = [sideText(p), p.precision !== "spot" ? "somewhere on this road" : Math.abs(p.ahead_m) > 12 ? `${metres(Math.abs(p.ahead_m))} ${p.ahead_m > 0 ? "up" : "down"} the street` : null].filter(Boolean).join(", ");
  const act = (body, done) => async () => {
    try {
      await api(`/api/report/${p.id}`, body);
      await refresh();
      note(done);
      openStreet({ way: v.way, pos: v.pos, sense: v.sense });
    } catch (e) { note(e.message); }
  };
  return h("li", {}, h("div", {}, levelTag(p), " ", h("b", {}, p.label), where && `, ${where}`), p.note && h("p", {}, p.note),
    h("p", { class: "sub" }, `Seen ${ago(p.seen_at)}. `, sourceLink(p)), p.flag_text && h("p", { class: "flag" }, p.flag_text),
    h("div", { class: "acts" }, h("button", { class: "btn", onclick: act({ state: "fixed" }, "Marked as fixed") }, "It's fixed"),
      h("button", { class: "btn", onclick: act({ status: "rejected" }, "Removed") }, "Not true")));
}

function problemForm(v) {
  let kind = "potholes", level = "2", at = "left";
  const text = h("input", { type: "text", maxLength: 240, placeholder: "Details (optional)", "aria-label": "Details" });
  const turned = { left: "right", right: "left", both: "both" };
  return h("details", {}, h("summary", {}, "Report a problem at this spot"), h("form", { class: "link-form", onsubmit: async (e) => {
    e.preventDefault();
    try {
      await api("/api/problem", { way: v.way, pos: v.pos, side: v.sense > 0 ? at : turned[at], kind, level: +level, note: text.value });
      await refresh();
      note("Problem saved");
      openStreet({ way: v.way, pos: v.pos, sense: v.sense });
    } catch (err) { note(err.message); }
  } }, choice("Problem", KINDS, kind, (x) => (kind = x)), choice("How bad", LEVELS, level, (x) => (level = x)),
    choice("Side", { left: "Left side", right: "Right side", both: "Both sides" }, at, (x) => (at = x)), text, h("button", { class: "btn" }, "Save")));
}

/** Go to a problem: along its street when the street is known, otherwise to its area. */
function goTo(p) {
  if (p.way > 0 && p.pos != null) return openStreet({ way: p.way, pos: p.pos, move: true });
  street.close(true);
  pin.setLngLat([p.lon, p.lat]).addTo(map);
  map.flyTo({ center: [p.lon, p.lat], zoom: Math.max(map.getZoom(), 12) });
}

async function openProblem(id) {
  try { goTo(await api(`/api/report/${id}`)); } catch (e) { note(e.message); }
}

const problemRow = (p) => h("li", {}, h("button", { onclick: () => goTo(p) }, levelTag(p),
  h("span", { class: "grow" }, h("b", {}, p.label), h("br"), [p.street, p.city, p.district !== p.city && p.district].filter(Boolean).join(", "), p.precision !== "spot" && h("em", {}, p.way ? " (exact spot unknown)" : " (street unknown)")),
  h("small", {}, ago(p.seen_at))));

const problemList = (list) => list.length > 0 && [h("h2", {}, `Road problems (${list.length})`), h("ul", { class: "rows tall" }, list.map(problemRow))];

function showUpdates(days = 30) {
  street.close(true);
  return show(() => api(`/api/updates?days=${days}`), (list) => [
    h("h1", {}, "Road problems"),
    h("div", { class: "tabs", role: "group", "aria-label": "Period" }, [[1, "Today"], [7, "7 days"], [30, "30 days"], [365, "1 year"]].map(([d, t]) =>
      h("button", { "aria-pressed": String(d === days), onclick: () => showUpdates(d) }, t))),
    list.length ? h("ul", { class: "rows tall" }, list.map(problemRow)) : h("p", { class: "sub" }, "Nothing reported in this period."),
  ], () => showUpdates(days));
}

const size = (b) => (b >= 1e9 ? `${(b / 1e9).toFixed(1)} GB` : `${Math.round(b / 1e6)} MB`);

function storageBlock(s) {
  const f = s.storage;
  if (!f.set) return [h("p", {}, "Heavy files aren't set up yet, so pictures stay on the web and nothing is copied. Choose Google Drive or an external drive with:"), h("p", { class: "box" }, h("code", {}, "python3 run.py storage"))];
  if (!f.reachable) return h("p", { class: "box warn" }, `${f.path} can't be reached. Start Google Drive, or plug in the drive. Until then, pictures are shown from the web.`);
  const btn = h("button", { class: "btn", onclick: async () => {
    btn.disabled = true;
    btn.textContent = "Reading…";
    try {
      const r = await api("/api/inbox", {});
      await refresh();
      note(r.note || (r.imported ? `${count(r.imported, "file", "files")} read, ${count(r.reports, "road problem", "road problems")} found, ${r.unsure} to inspect` : "The Inbox is empty"), 9000);
      showSources();
    } catch (e) { note(e.message); btn.disabled = false; btn.textContent = "Read the Inbox now"; }
  } }, "Read the Inbox now");
  return [h("p", {}, `${count(f.files, "file", "files")}, ${size(f.used)} of ${size(f.limit)} used.`), h("p", { class: "sub path" }, f.path),
    f.note && h("p", { class: "flag" }, f.note),
    h("p", {}, f.inbox ? `${count(f.inbox, "file is", "files are")} waiting in the Inbox.` : "Drop your own photos and clips in its Inbox folder. They find their street by themselves."),
    h("p", {}, f.replaced ? `${count(f.replaced, "older file", "older files")} (${size(f.replaced_size)}) in the Replaced folder. Delete any you don't need.` : "When a newer picture replaces an older one, the older file moves to the Replaced folder. Nothing is deleted unless you do it."),
    !s.reads_files && h("p", { class: "flag" }, "Reading your own files needs one more step: python3 run.py setup"), h("div", { class: "acts" }, btn)];
}

function hashtagBlock(list) {
  const input = h("input", { type: "text", placeholder: "#YourHashtag", "aria-label": "New hashtag", maxLength: 60 });
  const set = async (tag, on) => {
    try { await api("/api/hashtag", { tag, on }); showSources(); } catch (e) { note(e.message); }
  };
  const on = list.filter((t) => t.state === "on"), off = list.filter((t) => t.state !== "on");
  const chip = (t) => h("button", { class: "chip", "aria-pressed": String(t.state === "on"), title: t.state === "on" ? "Click to stop following" : "Click to follow", onclick: () => set(t.shown, t.state !== "on") },
    `#${t.shown}`, t.useful > 0 && h("small", {}, ` ${t.useful} useful`), t.origin === "agent" && t.state === "on" && h("small", {}, " found by the agent"), t.state === "paused" && h("small", {}, " paused, never useful"));
  return [h("p", {}, `Social media posts are read only when they carry one of these ${on.length} hashtags. Click one to stop following it.`), h("div", { class: "chips" }, on.map(chip)),
    h("form", { class: "inline", onsubmit: (e) => { e.preventDefault(); if (input.value.trim()) set(input.value, true); } }, input, h("button", { class: "btn" }, "Follow")),
    off.length > 0 && h("details", {}, h("summary", {}, `Not followed (${off.length})`), h("div", { class: "chips" }, off.map(chip)))];
}

function showSources() {
  return show(() => Promise.all([api("/api/sources"), api("/api/watch"), api("/api/hashtags")]), ([s, watched, tags]) => [
    h("h1", {}, "Sources and storage"),
    h("p", {}, `Checked every ${s.every_hours} hours while the map is running. `, s.watched_at ? `Last time: ${ago(s.watched_at)}.` : "The first check is still running."),
    checkNow(),
    h("ul", { class: "rows plain" }, s.feeds.map((f) => h("li", {}, h("span", { class: "grow" }, f.name, f.note && h("p", { class: "flag" }, f.note)),
      h("small", {}, f.note ? "problem" : `${f.found} new, ${ago(f.worked)}`)))),
    s.off.length > 0 && h("p", { class: "sub" }, `Off, because they need a key in config.json: ${s.off.join(", ")}.`),
    h("h2", {}, "Hashtags"), hashtagBlock(tags),
    h("h2", {}, "Heavy files"), storageBlock(s),
    h("h2", {}, "Looking at pictures"),
    h("p", {}, s.eyes ? `Pictures are checked by ${s.eyes}.` : "No AI that can see pictures is set up, so pictures are placed but not checked for damage. The README explains how to add one."),
    h("p", {}, s.compares ? "New pictures are compared with known street photos to find the exact spot." : "Picture comparison is off. Turn it on with: python3 run.py setup"),
    h("h2", {}, "Streets and cities you watch"),
    watched.length ? h("ul", { class: "rows" }, watched.map((w) => h("li", {}, h("button", { onclick: () => (w.kind === "unit" ? showUnit(w.ref, true) : showRoad(w.ref)) }, h("span", { class: "grow" }, w.name)))))
      : h("p", { class: "sub" }, "None yet. Open a city or road and choose “Watch for changes” to get new street photos of it."),
  ], showSources);
}

function checkNow() {
  const btn = h("button", { class: "btn", onclick: async () => {
    btn.disabled = true;
    btn.textContent = "Checking…";
    try {
      const r = await api("/api/check", {});
      await refresh();
      note(`${count(r.reports, "road report", "road reports")} and ${count(r.added, "picture or post", "pictures and posts")} added, ${r.unsure} to inspect`, 8000);
      showSources();
    } catch (e) { note(e.message); btn.disabled = false; btn.textContent = "Check now"; }
  } }, "Check now");
  return h("div", { class: "acts" }, btn);
}

function watcher(kind, id, name) {
  const btn = h("button", { class: "btn", hidden: true });
  const draw = (on) => {
    btn.hidden = false;
    btn.textContent = on ? "Stop watching" : "Watch for changes";
    btn.onclick = async () => {
      try {
        await api("/api/watch", { [kind]: id, on: !on });
        note(on ? `No longer watching ${name}` : `Watching ${name}. New pictures are added every few hours.`);
        draw(!on);
      } catch (e) { note(e.message); }
    };
  };
  api("/api/watch").then((l) => draw(l.some((w) => w.key === `${kind}:${id}`))).catch(() => {});
  return h("div", { class: "acts" }, btn);
}

function showInspect() {
  street.close(true);
  return show(() => api("/api/inspect"), ({ items, more }) => [
    h("h1", {}, "To inspect"),
    h("p", { class: "sub" }, items.length ? "The agent wasn't sure about these. Your answers also teach it." : "Nothing left to inspect."),
    h("ul", { class: "cards" }, items.map(inspectCard)),
    more > 0 && h("p", { class: "sub" }, `${count(more, "more item", "more items")} after these.`)], showInspect);
}

function inspectCard(x) {
  const m = x.what === "report" ? x.media : x;
  const report = x.what === "report";
  const li = h("li", {});
  let at = null, kind = report ? x.kind : x.guess?.kind || "none", level = String((report ? x.level : x.guess?.level) || 2), where = x.side || "both";
  const save = async (body, done) => {
    try {
      await api(`/api/${x.what}/${x.id}`, body);
      li.remove();
      await refresh();
      note(done);
      if (!view.querySelector(".cards > li")) showInspect();
    } catch (e) { note(e.message); }
  };
  const chosen = h("p", { class: "ok", hidden: true });
  const choose = (p, name) => {
    at = p;
    chosen.textContent = `Place chosen: ${name}`;
    chosen.hidden = false;
    pin.setLngLat([p.lon, p.lat]).addTo(map);
    map.flyTo({ center: [p.lon, p.lat], zoom: Math.max(map.getZoom(), 15) });
  };
  const onMap = () => {
    note("Click the right street on the map", 0);
    map.getCanvas().style.cursor = "crosshair";
    picking = (p) => { picking = null; note(""); map.getCanvas().style.cursor = ""; choose({ lon: p.lng, lat: p.lat }, "the spot you clicked"); };
  };
  const accept = () => {
    const body = { status: "accepted" };
    if (at) Object.assign(body, { lat: at.lat, lon: at.lon });
    if (report) Object.assign(body, { kind, level: +level, side: where });
    else if (kind !== "none") Object.assign(body, { kind, level: +level, side: where });
    if (["street", "alert", "nowhere"].includes(x.flag) && !at) return note("First choose the street");
    return save(body, "Saved");
  };
  const guess = [x.street, x.city, x.district !== x.city && x.district].filter(Boolean).join(", ");
  li.append(...[
    h("p", { class: "flag" }, x.flag_text),
    m?.thumb && h("a", { class: "pic", href: m.url, target: "_blank", rel: "noopener noreferrer" }, picture(m)),
    h("p", {}, h("a", { href: x.url || m?.url, target: "_blank", rel: "noopener noreferrer" }, (m && m.title !== "Street view" && m.title) || x.note || x.source), ` (${x.source}, ${ago(x.seen_at || x.taken_at)})`),
    x.note && m && h("p", {}, x.note),
    x.lon != null && x.flag !== "alert" && h("p", { class: "sub" }, guess && `Placed at: ${guess}. `, !report && x.why && `${x.why}. `, h("button", { class: "text", onclick: () => { pin.setLngLat([x.lon, x.lat]).addTo(map); map.flyTo({ center: [x.lon, x.lat], zoom: Math.max(map.getZoom(), 15) }); } }, "Show on the map")),
    x.flag === "fixed" ? h("div", { class: "acts" },
      h("button", { class: "btn main", onclick: () => save({ status: "accepted" }, "Marked as fixed") }, "Yes, it's fixed"),
      h("button", { class: "btn", onclick: () => save({ status: "rejected" }, "Kept as a problem") }, `No, still ${x.label.toLowerCase()}`)) : [
      ["place", "street", "alert", "spot", "nowhere"].includes(x.flag) && h("div", { class: "where" }, h("b", {}, x.flag === "alert" ? "Which road is affected?" : "Where is it?"),
        x.options.slice(0, 5).map((o) => h("button", { class: "opt", onclick: () => choose(o, o.name) }, o.name)),
        h("button", { class: "opt", onclick: onMap }, "Pick it on the map"), chosen),
      h("div", { class: "picks" }, choice("Problem", report ? KINDS : { none: "Nothing wrong", ...KINDS }, kind, (v) => (kind = v)), choice("How bad", LEVELS, level, (v) => (level = v)),
        choice("Side", { left: "Left", right: "Right", both: "Both or unknown" }, where, (v) => (where = v))),
      h("div", { class: "acts" }, h("button", { class: "btn main", onclick: accept }, "Save"),
        h("button", { class: "btn", onclick: () => save({ status: "rejected" }, "Removed") }, x.flag === "alert" ? "No road affected" : "Remove"))],
  ].flat(3).filter(Boolean));
  return li;
}

// ---- Routes ---------------------------------------------------------------

async function setTrip(end, p) {
  trip[end] = p;
  const box = $("route");
  box.hidden = false;
  const clear = h("button", { class: "btn", onclick: () => { trip.from = trip.to = null; box.hidden = true; map.getSource("trip").setData(empty); } }, "Clear");
  const lines = [h("div", {}, "From: ", trip.from?.name || h("span", { class: "sub" }, "click the map")), h("div", {}, "To: ", trip.to?.name || h("span", { class: "sub" }, "click the map"))];
  box.replaceChildren(...lines, h("div", { class: "acts" }, clear));
  if (!trip.from || !trip.to) return;
  try {
    const r = await api(`/api/route?from=${trip.from.lat},${trip.from.lon}&to=${trip.to.lat},${trip.to.lon}`);
    if (!r.found) return box.replaceChildren(...lines, h("p", { class: "sub" }, r.why), clear);
    map.getSource("trip").setData({ type: "Feature", properties: {}, geometry: r.geometry });
    const xs = r.geometry.coordinates.map((c) => c[0]), ys = r.geometry.coordinates.map((c) => c[1]);
    fit([Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)]);
    box.replaceChildren(...lines, h("p", {}, h("b", {}, metres(r.length_m)), ` about ${minutes(r.seconds)}`),
      h("p", { class: "sub" }, r.approx ? "Rough: uses the approximate starter highways." : "Time is a rough estimate. It ignores traffic and road closures."), clear);
  } catch (e) { note(e.message); }
}

// ---- Search ---------------------------------------------------------------

let searchTimer;
$("q").addEventListener("input", () => {
  clearTimeout(searchTimer);
  const q = $("q").value.trim();
  if (q.length < 2) return ($("hits").hidden = true);
  searchTimer = setTimeout(async () => {
    try {
      const hits = await api(`/api/search?q=${encodeURIComponent(q)}`);
      if ($("q").value.trim() !== q) return;
      $("hits").replaceChildren(...(hits.length ? hits.map((x) => h("li", {}, h("button", { type: "button", onclick: () => go(x) }, x.name,
        h("small", {}, `${x.kind[0].toUpperCase()}${x.kind.slice(1)}, ${x.where.split(", ").slice(1).join(", ") || "Nepal"}`)))) : [h("li", { class: "none" }, "No match. Streets appear here once their area is loaded.")]));
      $("hits").hidden = false;
    } catch (e) { note(e.message); }
  }, 180);
});
$("find").addEventListener("submit", (e) => { e.preventDefault(); $("hits").querySelector("button")?.click(); });
document.addEventListener("click", (e) => { if (!$("find").contains(e.target)) $("hits").hidden = true; });
document.addEventListener("keydown", (e) => { if (e.key === "Escape") $("hits").hidden = true; });

function go(x) {
  $("hits").hidden = true;
  $("q").value = "";
  if (x.what === "road") return showRoad(x.id);
  if (x.what === "area" && byId.get(x.id)?.level === "unit") return showUnit(x.id, true);
  if (x.what === "area") return api(`/api/area/${x.id}`).then((a) => { fit(a.bbox); showHome(); openDistrict(x.id); });
  map.flyTo({ center: [x.lon, x.lat], zoom: 15 });
  showPoint(x.lon, x.lat);
}

function openDistrict(id) {
  const d = byId.get(id), p = byId.get(d.parent);
  const outer = [...view.querySelectorAll(":scope > details")].find((el) => el.firstChild.firstChild.data === p.name);
  const inner = [...(outer?.querySelectorAll("details") || [])].find((el) => el.firstChild.textContent === d.name);
  if (inner) { outer.open = inner.open = true; inner.scrollIntoView({ block: "center" }); }
}

$("backdrop").firstChild.addEventListener("change", (e) => setBackdrop(e.target.checked));
$("home").addEventListener("click", () => { showHome(); fit([80.0, 26.3, 88.25, 30.5]); });

// The agent checks sources in the background; pick up what it finds.
setInterval(async () => {
  if (document.hidden) return;
  const before = stats.media_version;
  try { await refresh(); } catch { return; }
  if (before !== stats.media_version && again === showHome) showHome();
}, 60000);

// ---- Start ----------------------------------------------------------------

try {
  [stats, areas] = await Promise.all([api("/api/stats"), api("/api/areas"), document.fonts.load("400 14px Mukta"), document.fonts.load("700 14px Mukta")]);
  areas.forEach((a) => byId.set(a.id, a));
  startMap();
  showHome();
} catch (e) {
  view.replaceChildren(h("p", { class: "box warn" }, e.message));
}
