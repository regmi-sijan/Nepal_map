/** Helpers shared by the map page and street view. */
export const $ = (id) => document.getElementById(id);

export const COLORS = ["#c8102e", "#e0662b", "#eaa93c", "#f7dc7a", "#ffffff", "#ffffff", "#eef0f2", "#9a7b5a"];
export const CLASS_NAMES = {
  motorway: "Motorway", trunk: "National highway", primary: "Main road", secondary: "Secondary road",
  tertiary: "Local connecting road", unclassified: "Minor road", residential: "Residential street",
  living_street: "Residential street", road: "Road", service: "Service lane", track: "Track", pedestrian: "Pedestrian street",
  path: "Trail", footway: "Footpath", steps: "Steps", cycleway: "Cycle path", bridleway: "Trail",
};
export const KINDS = {
  potholes: "Potholes", broken: "Broken or caved-in surface", landslide: "Landslide", flooding: "Flooding", blocked: "Blocked",
  construction: "Construction", debris: "Debris or mud", drain: "Open drain or manhole", bridge: "Damaged bridge",
  encroachment: "Street taken up by building or goods", other: "Other problem",
};
export const LEVELS = { 1: "Minor", 2: "Bad", 3: "Can't pass" };

/** Build an element. Text always goes in as text, never as HTML. */
export function h(tag, props = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v == null || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "class" || k === "for" || k.includes("-")) el.setAttribute(k, v);
    else if (k === "style") Object.assign(el.style, v);
    else el[k] = v;
  }
  el.append(...kids.flat(3).filter((k) => k != null && k !== false));
  return el;
}

export async function api(path, body) {
  let r;
  try {
    r = await fetch(path, body && { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  } catch {
    throw new Error("The map server isn't running. Start it again with: python3 run.py");
  }
  const data = await r.json();
  if (!r.ok) throw new Error(data.error || "That didn't work.");
  return data;
}

let noteTimer;
export function note(text, ms = 5000) {
  clearTimeout(noteTimer);
  $("note").textContent = text || "";
  $("note").hidden = !text;
  if (text && ms) noteTimer = setTimeout(() => note(""), ms);
}

export const metres = (m) => (m < 950 ? `${Math.round(m / 10) * 10} m` : m < 9950 ? `${(m / 1000).toFixed(1)} km` : `${Math.round(m / 1000).toLocaleString()} km`);
export const count = (n, one, many) => `${n.toLocaleString()} ${n === 1 ? one : many}`;
export const minutes = (s) => (s < 3600 ? `${Math.max(1, Math.round(s / 60))} min` : `${Math.floor(s / 3600)} h ${Math.round((s % 3600) / 60)} min`);


/** "3 weeks ago", for a date like 2026-12-01 or 2026-12-01T09:30:00 (Nepal time). */
export function ago(date) {
  if (!date) return "no date";
  const t = new Date(date.length > 10 ? `${date}+05:45` : `${date}T12:00:00+05:45`);
  const hours = Math.max(0, (Date.now() - t) / 36e5);
  const say = (n, unit) => `${n} ${unit}${n === 1 ? "" : "s"} ago`;
  if (hours < 1) return "just now";
  if (hours < 24 && date.length > 10) return say(Math.floor(hours), "hour");
  const days = Math.round(hours / 24);
  if (days < 1) return "today";
  if (days < 14) return say(days, "day");
  if (days < 60) return say(Math.round(days / 7), "week");
  if (days < 730) return say(Math.round(days / 30.4), "month");
  return say(Math.floor(days / 365), "year");
}

export const longDate = (d) => d && new Date(`${d.slice(0, 10)}T12:00:00`).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });

export function choice(label, options, value, onchange) {
  const el = h("select", { onchange: () => onchange?.(el.value) }, Object.entries(options).map(([k, v]) => h("option", { value: k, selected: String(value) === k }, v)));
  return h("label", { class: "pick" }, label, el);
}

/** The site's own embed page, so its privacy and removal choices keep working. */
export function embed(url) {
  const u = new URL(url);
  const host = u.hostname.replace(/^(www|m|web)\./, "");
  let m;
  if (host === "youtu.be" && (m = u.pathname.match(/^\/([\w-]{11})/))) return `https://www.youtube-nocookie.com/embed/${m[1]}`;
  if (host === "youtube.com" && (m = (u.searchParams.get("v") || u.pathname.split("/").pop() || "").match(/^[\w-]{11}$/))) return `https://www.youtube-nocookie.com/embed/${m[0]}`;
  if (host === "instagram.com" && (m = u.pathname.match(/\/(p|reel|tv)\/([\w-]+)/))) return `https://www.instagram.com/${m[1]}/${m[2]}/embed`;
  if (host === "tiktok.com" && (m = u.pathname.match(/\/video\/(\d+)/))) return `https://www.tiktok.com/embed/v2/${m[1]}`;
  if (host === "facebook.com") return `https://www.facebook.com/plugins/${/\/(videos|watch|reel)\b/.test(u.pathname) ? "video" : "post"}.php?href=${encodeURIComponent(url)}`;
  return null;
}
