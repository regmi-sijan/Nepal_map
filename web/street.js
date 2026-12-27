/** Street view: look up, down, left and right from one spot, and walk along the street. */
import * as maplibregl from "./vendor/maplibre-gl.mjs";
import { $, ago, api, embed, h, longDate, metres } from "./ui.js";

const TURN = { up: 0, right: 90, down: 180, left: -90 };
const NAMES = { up: "Up the street", down: "Down the street", left: "Left side", right: "Right side", any: "Other pictures here" };

export function createStreet(map, { refresh, onmove, onclose }) {
  const box = $("street");
  let v = null; // the spot being shown
  let look = "up";
  let shown = 0; // which of the pictures for this look
  let ticket = 0;
  let marker = null;

  const cone = h("div", { class: "cone" });
  const spot = h("div", { class: "spot" }, cone);

  async function load(url, move) {
    const mine = ++ticket;
    const next = await api(url);
    if (mine !== ticket) return;
    if (next.none) throw new Error(next.why);
    const first = !v;
    v = next;
    shown = 0;
    if (first || !v.looks[look].length) look = ["up", "down", "left", "right", "any"].find((k) => v.looks[k].length) || (first ? "up" : look);
    box.hidden = false;
    document.body.classList.add("looking");
    if (first) map.resize();
    marker ||= new maplibregl.Marker({ element: spot });
    marker.setLngLat([v.lon, v.lat]).addTo(map);
    if (first || move) map.jumpTo({ center: [v.lon, v.lat], zoom: Math.max(map.getZoom(), 16.5) });
    else if (!map.getBounds().contains([v.lon, v.lat])) map.panTo([v.lon, v.lat]);
    draw();
    onmove(v);
    if (next.end) endNote();
  }

  const open = (p) => load("way" in p ? `/api/street?way=${p.way}&pos=${p.pos ?? 0}&sense=${p.sense ?? 1}` : `/api/street?lat=${p.lat}&lon=${p.lon}`, p.move);
  const step = (by) => load(`/api/step?way=${v.way}&pos=${v.pos}&sense=${v.sense}&by=${by}`).catch(fail);
  const fail = (e) => box.querySelector(".status")?.replaceChildren(e.message);
  const endNote = () => box.querySelector(".status")?.replaceChildren("The stored street ends here.");

  function close(quiet) {
    if (box.hidden) return;
    ticket++;
    v = null;
    box.hidden = true;
    marker?.remove();
    document.body.classList.remove("looking");
    map.resize();
    if (!quiet) onclose();
  }

  function frame() {
    const list = v.looks[look];
    const m = list[shown];
    if (!m) {
      const n = v.nearest;
      const google = `https://www.google.com/maps/@?api=1&map_action=pano&viewpoint=${v.lat.toFixed(6)},${v.lon.toFixed(6)}&heading=${Math.round((v.facing + (TURN[look] ?? 0) + 360) % 360)}`;
      return h("div", { class: "none" }, h("p", {}, h("b", {}, "No picture looking this way yet.")),
        h("div", { class: "acts" },
          n && h("button", { class: "btn", onclick: () => open({ way: n.way, pos: n.pos, sense: v.sense, move: true }).catch(fail) }, `Go to the nearest picture, ${metres(n.dist_m)} away`),
          finder(), h("a", { class: "btn", href: google, target: "_blank", rel: "noopener noreferrer" }, "Try Google Street View")));
    }
    const link = { href: m.url, target: "_blank", rel: "noopener noreferrer" };
    const frameUrl = m.kind !== "photo" && m.url.startsWith("https:") && embed(m.url);
    let pic;
    if (m.pano && m.turn != null) {
      // A full-circle photo: show the quarter that faces this way.
      pic = h("div", { class: "pano", role: "img", "aria-label": `${NAMES[look]}, ${longDate(m.taken_at) || "no date"}` });
      pic.style.backgroundImage = `url("${m.thumb.replace(/["\\\n]/g, encodeURIComponent)}")`;
      pic.style.backgroundPosition = `${((4 * m.turn - 0.5) / 3) * 100}% 50%`;
    } else if (m.thumb) pic = h("img", { src: m.thumb, alt: `${NAMES[look]}: ${m.title}`, onerror: (e) => e.target.replaceWith(h("p", { class: "none" }, "This picture couldn't be loaded.")) });
    else pic = h("div", { class: "none" }, h("p", {}, m.descr || m.title));
    const holder = h("div", { class: "frame" }, pic);
    if (frameUrl) holder.append(h("button", { class: "btn play", onclick: () => holder.replaceChildren(h("iframe", { src: frameUrl, title: m.title, allowFullscreen: true, referrerPolicy: "strict-origin-when-cross-origin" })) }, m.kind === "video" ? "Play video" : "Show post"));
    if (m.clip) holder.append(h("button", { class: "btn play", onclick: () => holder.replaceChildren(h("video", { src: m.clip, controls: true, autoplay: true, onerror: () => fail({ message: "This clip can't be played. Is the storage folder reachable?" }) })) }, m.kind === "video" ? "Play clip" : "Play the clip from here"));
    holder.append(h("p", { class: "when" }, m.taken_at ? `${longDate(m.taken_at)}, ${ago(m.taken_at)}` : "Date unknown"),
      h("p", { class: "credit" }, h("a", link, m.source), [m.author, m.license].filter(Boolean).map((t) => `, ${t}`)));
    return holder;
  }

  function finder() {
    const b = h("button", { class: "btn", onclick: async () => {
      b.disabled = true;
      b.textContent = "Searching…";
      try {
        const r = await api("/api/explore", { lat: v.lat, lon: v.lon, force: true });
        await refresh();
        await open({ way: v.way, pos: v.pos, sense: v.sense });
        if (!r.added) fail({ message: r.problems?.length ? r.problems.join(" ") : "No new pictures found near here." });
      } catch (e) { fail(e); b.disabled = false; b.textContent = "Search for pictures"; }
    } }, "Search for pictures");
    return b;
  }

  function draw() {
    const facing = (v.facing + (TURN[look] ?? 0) + 360) % 360;
    cone.style.transform = `rotate(${facing}deg)`;
    cone.hidden = look === "any";
    const trouble = (k) => v.problems.some((p) => p.precision === "spot" && (p.side === k || p.side === "both" || (!p.side && (k === "up" || k === "down"))));
    const pad = (k, extra) => h("button", { class: `look ${k}${trouble(k) ? " bad" : ""}`, "aria-pressed": String(look === k), onclick: () => { look = k; shown = 0; draw(); } },
      h("b", {}, NAMES[k]), h("small", {}, extra), h("small", {}, v.looks[k].length ? ago(v.looks[k][0].taken_at) : "no picture"));
    const list = v.looks[look];
    box.replaceChildren(
      h("div", { class: "stage" }, frame(),
        list.length > 1 && h("div", { class: "strip", role: "group", "aria-label": "Other dates" }, list.map((m, i) => h("button", { "aria-pressed": String(i === shown), onclick: () => { shown = i; draw(); } }, longDate(m.taken_at) || "No date")))),
      h("div", { class: "pad" },
        h("div", { class: "looks" }, pad("up", `towards ${v.towards.up}`), pad("left", `facing ${v.sides.left}`), pad("right", `facing ${v.sides.right}`), pad("down", `towards ${v.towards.down}`)),
        v.looks.any.length > 0 && pad("any", "direction unknown"),
        h("div", { class: "walk" }, h("button", { class: "btn", onclick: () => step(25) }, "Go up 25 m"), h("button", { class: "btn", onclick: () => step(-25) }, "Go down 25 m")),
        v.turns.length > 0 && h("div", { class: "walk" }, v.turns.slice(0, 4).map((t) => h("button", { class: "btn", onclick: () => open(t).catch(fail) }, `Turn ${t.turn}${t.name ? ` into ${t.name}` : ""}`))),
        h("p", { class: "status", role: "status" })),
      h("button", { class: "btn shut", onclick: () => close() }, "Close"));
  }

  document.addEventListener("keydown", (e) => {
    if (box.hidden || !v || e.target.closest("input, select, textarea, #map") || e.metaKey || e.ctrlKey || e.altKey) return;
    const act = { ArrowUp: () => step(25), ArrowDown: () => step(-25), ArrowLeft: () => { look = "left"; shown = 0; draw(); }, ArrowRight: () => { look = "right"; shown = 0; draw(); }, Escape: () => close() }[e.key];
    if (act) { e.preventDefault(); act(); }
  });

  return { open, close, isOpen: () => !box.hidden };
}
