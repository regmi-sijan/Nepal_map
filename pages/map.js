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
const layers = [
  { id: "background", type: "background", paint: { "background-color": "#dbe3e8" } },
  { id: "land", type: "fill", source: "districts", paint: { "fill-color": "#f6f7f3" } },
  { id: "basemap", type: "raster", source: "osm", minzoom: 8, paint: { "raster-saturation": -0.35 } },
  { id: "municipality", type: "fill", source: "units", minzoom: 8, paint: { "fill-color": "#003893", "fill-opacity": 0.035, "fill-outline-color": "#728da7" } },
  { id: "district", type: "line", source: "districts", paint: { "line-color": "#405d79", "line-width": 1.2 } },
  { id: "road", type: "line", source: "roads", maxzoom: 10, paint: { "line-color": "#a23920", "line-width": 1.6 } },
  { id: "place", type: "circle", source: "places", paint: { "circle-radius": 4, "circle-color": "#003893", "circle-stroke-color": "#fff", "circle-stroke-width": 1 } },
];

async function loadData(layer) {
  const response = await fetch(relativeUrl(`./${layer}.geojson`));
  if (!response.ok) throw new Error(`Could not load ${layer} (${response.status})`);
  return response.json();
}

async function start() {
  const names = ["districts", "units", "roads", "places"];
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

  map.once("load", () => {
    status.hidden = true;
    select.disabled = false;
    reset.disabled = false;
  });
  select.addEventListener("change", () => {
    if (select.value === "") return;
    const { title, center, zoom } = destinations[Number(select.value)];
    map.easeTo({ center, zoom });
    popup.setLngLat(center).setText(title).addTo(map);
  });
  reset.addEventListener("click", () => {
    select.value = "";
    popup.remove();
    map.fitBounds(country, { padding: 24, maxZoom: 7 });
  });
  map.on("click", (event) => {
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
