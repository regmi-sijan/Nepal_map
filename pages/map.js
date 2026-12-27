import * as maplibre from "./vendor/maplibre-gl.mjs";

const country = [[80.0, 26.3], [88.25, 30.5]];
const status = document.querySelector("#status");
const select = document.querySelector("#place");
const reset = document.querySelector("#reset");
const relativeUrl = (path) => new URL(path, import.meta.url).href;
const credits = {
  districts: 'Borders: <a href="https://github.com/manishacharya60/nepal-geojson">National Geoportal of Nepal</a>',
  roads: 'Starter roads: <a href="https://www.naturalearthdata.com/">Natural Earth</a>',
  places: 'Places: <a href="https://www.geonames.org/">GeoNames</a>',
};
const publicLayers = {
  "street-photos": { label: "Street photos", color: "#006b61" },
  "road-reports": { label: "Historical road reports", color: "#ad3c20" },
};
const layers = [
  { id: "background", type: "background", paint: { "background-color": "#dbe3e8" } },
  { id: "land", type: "fill", source: "districts", paint: { "fill-color": "#f6f7f3" } },
  { id: "basemap", type: "raster", source: "osm", minzoom: 8, paint: { "raster-saturation": -0.35 } },
  { id: "municipality", type: "fill", source: "units", minzoom: 8, paint: { "fill-color": "#003893", "fill-opacity": 0.035, "fill-outline-color": "#728da7" } },
  { id: "district", type: "line", source: "districts", paint: { "line-color": "#405d79", "line-width": 1.2 } },
  { id: "road", type: "line", source: "roads", maxzoom: 10, paint: { "line-color": "#a23920", "line-width": 1.6 } },
  { id: "place", type: "circle", source: "places", paint: { "circle-radius": 4, "circle-color": "#003893", "circle-stroke-color": "#fff", "circle-stroke-width": 1 } },
  ...Object.entries(publicLayers).map(([id, { color }]) => ({
    id, type: "circle", source: id,
    paint: { "circle-radius": 7, "circle-color": color, "circle-stroke-color": "#fff", "circle-stroke-width": 2 },
  })),
];

function sourceLink(url, title) {
  const link = document.createElement("a");
  link.href = url;
  link.textContent = title;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  return link;
}

function publicDetails(feature) {
  const p = feature.properties;
  const content = document.createElement("article");
  content.className = "map-details";
  const heading = document.createElement("h2");
  heading.textContent = p.title;
  const date = document.createElement("p");
  date.textContent = `${p.thumbnail ? "Photographed" : "Reported"} ${p.date}${p.approximate ? " · Approximate pin" : ""}`;
  content.append(heading, date);
  if (p.thumbnail) {
    const image = document.createElement("img");
    image.src = p.thumbnail;
    image.alt = p.title;
    image.addEventListener("error", () => image.remove());
    const credit = document.createElement("p");
    credit.append(`Photo by ${p.author} · `, sourceLink(p.license_url, p.license), " · Resized preview");
    content.append(image, credit, sourceLink(p.url, "Open on Wikimedia Commons"));
  } else {
    const summary = document.createElement("p");
    summary.textContent = p.summary;
    const context = document.createElement("p");
    context.textContent = "Historical report. Current conditions may differ.";
    content.append(summary, context, sourceLink(p.url, p.source));
  }
  return content;
}

async function loadData(layer) {
  const response = await fetch(relativeUrl(`./${layer}.geojson`));
  if (!response.ok) throw new Error(`Could not load ${layer} (${response.status})`);
  return response.json();
}

async function start() {
  const names = ["districts", "units", "roads", "places", ...Object.keys(publicLayers)];
  const collections = await Promise.all(names.map(loadData));
  const data = Object.fromEntries(names.map((name, index) => [name, collections[index]]));
  const sources = Object.fromEntries(names.map((name) => [
    name, { type: "geojson", data: data[name], attribution: credits[name] },
  ]));
  sources.osm = {
    type: "raster",
    tiles: ["https://tile.openstreetmap.org/{z}/{x}/{y}.png"],
    tileSize: 256,
    maxzoom: 19,
    attribution: '<a href="https://www.openstreetmap.org/copyright">© OpenStreetMap contributors</a>',
  };

  const map = new maplibre.Map({
    container: "map",
    style: { version: 8, sources, layers },
    bounds: country,
    fitBoundsOptions: { padding: 24, maxZoom: 7 },
    maxZoom: 18,
    renderWorldCopies: false,
  });
  map.addControl(new maplibre.NavigationControl({ showCompass: false }));
  map.addControl(new maplibre.ScaleControl(), "bottom-left");
  const popup = new maplibre.Popup();

  const districtNames = new Map(data.districts.features.map(({ properties }) => [properties.id, properties.name]));
  const groups = [
    ["Districts", data.districts.features, (p) => p.province, 9],
    ["Municipalities", data.units.features, (p) => districtNames.get(p.district), 12],
    ["Places", data.places.features, () => "", 13],
  ];
  const destinations = [];

  for (const [label, features, detail, zoom] of groups) {
    const group = document.createElement("optgroup");
    group.label = label;
    const ordered = [...features].sort((a, b) => a.properties.name.localeCompare(b.properties.name));
    for (const { geometry, properties } of ordered) {
      const subtitle = detail(properties);
      const title = subtitle ? `${properties.name} · ${subtitle}` : properties.name;
      group.append(new Option(title, String(destinations.length)));
      destinations.push({ title, center: properties.center ?? geometry.coordinates, zoom });
    }
    select.append(group);
  }

  for (const [id, { label }] of Object.entries(publicLayers)) {
    const group = document.createElement("optgroup");
    group.label = label;
    for (const feature of data[id].features) {
      const { title, date, approximate } = feature.properties;
      group.append(new Option(`${title} · ${date}`, String(destinations.length)));
      destinations.push({ feature, center: feature.geometry.coordinates, zoom: approximate ? 11 : 14 });
    }
    select.append(group);
    map.on("mouseenter", id, () => { map.getCanvas().style.cursor = "pointer"; });
    map.on("mouseleave", id, () => { map.getCanvas().style.cursor = ""; });
  }

  map.once("load", () => {
    status.hidden = true;
    select.disabled = false;
    reset.disabled = false;
  });
  select.addEventListener("change", () => {
    if (select.value === "") return;
    const { title, center, zoom, feature } = destinations[Number(select.value)];
    map.easeTo({ center, zoom });
    if (feature) popup.setDOMContent(publicDetails(feature));
    else popup.setText(title);
    popup.setLngLat(center).addTo(map);
  });
  reset.addEventListener("click", () => {
    select.value = "";
    popup.remove();
    map.fitBounds(country, { padding: 24, maxZoom: 7 });
  });
  map.on("click", (event) => {
    const nearby = [[event.point.x - 8, event.point.y - 8], [event.point.x + 8, event.point.y + 8]];
    const entry = map.queryRenderedFeatures(nearby, { layers: Object.keys(publicLayers) })[0];
    if (entry) {
      popup.setLngLat(entry.geometry.coordinates).setDOMContent(publicDetails(entry)).addTo(map);
      return;
    }
    const feature = map.queryRenderedFeatures(event.point, {
      layers: ["place", "municipality", "land"],
    })[0];
    if (feature) popup.setLngLat(event.lngLat).setText(feature.properties.name).addTo(map);
  });
}

start().catch((error) => {
  status.textContent = "The map couldn't open. Reload the page to try again.";
  console.error(error);
});
