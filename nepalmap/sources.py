"""Where public photos, videos and articles come from.

Every source here is an official, documented API, used without anyone's login.
Each function returns plain items; deciding where an item belongs is matcher.py's job.
Photos stay on the site that hosts them: we keep the link, the author and the licence.
"""
from __future__ import annotations

import datetime
import email.utils
import html
import html.parser
import json
import os
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET

from . import db, geo, hashtags, net
from .net import get_json

COMMONS = "https://commons.wikimedia.org/w/api.php"
CONFIG = db.ROOT / "config.json"


def set_config(**values):
    """Change settings in config.json and keep the rest."""
    try:
        now = json.loads(CONFIG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        now = {}
    now.update(values)
    CONFIG.write_text(json.dumps(now, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def config(key, default=None):
    """A setting from config.json, or an environment variable of the same name."""
    try:
        v = json.loads(CONFIG.read_text(encoding="utf-8")).get(key)
    except (OSError, ValueError):
        v = None
    return v or os.environ.get(key.upper()) or default


def plain(s, limit=600):
    """HTML from the web to plain text."""
    s = html.unescape(re.sub(r"<[^>]*>", " ", s or ""))
    s = " ".join(s.split())
    return s if len(s) <= limit else s[:limit].rsplit(" ", 1)[0] + "…"


def https(url):
    if url and url.startswith("//"):
        url = "https:" + url
    if url and url.startswith("http://"):
        url = "https://" + url[7:]
    return url if url and url.startswith("https://") else None


def item(source, source_id, kind, title, url, **more):
    base = dict(source=source, source_id=str(source_id), kind=kind, title=title, url=https(url), descr=None,
                thumb=None, author=None, license=None, license_url=None, taken_at=None, lon=None, lat=None,
                heading=None, pano=None, seen_at=None, tags=None, hashtags=None, file_url=None)
    base.update(more)
    base["seen_at"] = base["seen_at"] or base["taken_at"]
    return base


# ---- Wikimedia Commons: photos and videos, free licences ----------------

def _commons(params):
    data = get_json(COMMONS, {
        "action": "query", "format": "json", "formatversion": "2",
        "prop": "imageinfo|coordinates", "colimit": "50",
        "iiprop": "url|mime|size|extmetadata", "iiurlwidth": "960",
        "iiextmetadatafilter": "ImageDescription|Artist|LicenseShortName|LicenseUrl|DateTimeOriginal|Categories",
        "iiextmetadatalanguage": "en", **params})
    out = []
    for p in data.get("query", {}).get("pages", []):
        info = (p.get("imageinfo") or [{}])[0]
        mime = info.get("mime", "")
        kind = "photo" if mime.startswith("image/") else "video" if mime.startswith("video/") else None
        if not kind or not info.get("descriptionurl"):
            continue
        m = {k: v.get("value") for k, v in (info.get("extmetadata") or {}).items() if isinstance(v, dict)}
        at = (p.get("coordinates") or [{}])[0]
        title = re.sub(r"\.\w{2,5}$", "", p.get("title", "").split(":", 1)[-1]).replace("_", " ")
        descr = plain(m.get("ImageDescription"))
        cats = plain((m.get("Categories") or "").replace("|", ", "), 300)
        out.append(item(
            "Wikimedia Commons", p["pageid"], kind, title, info["descriptionurl"],
            descr=descr or None, tags=cats, thumb=https(info.get("thumburl")),
            file_url=https(info.get("url") if kind == "video" else info.get("thumburl")),
            author=plain(m.get("Artist"), 80) or "Unknown author", license=plain(m.get("LicenseShortName"), 40) or None,
            license_url=https(m.get("LicenseUrl")), taken_at=plain(m.get("DateTimeOriginal"), 20)[:10] or None,
            lon=at.get("lon"), lat=at.get("lat")))
    return out


def commons_near(lon, lat, radius):
    return _commons({"generator": "geosearch", "ggscoord": f"{lat:.6f}|{lon:.6f}", "ggsnamespace": "6",
                     "ggsprimary": "all", "ggsradius": str(int(max(10, min(10_000, radius)))), "ggslimit": "50"})


def commons_named(text):
    return _commons({"generator": "search", "gsrsearch": f"{text} Nepal", "gsrnamespace": "6", "gsrlimit": "30"})


# ---- Wikipedia: short articles, English and Nepali ----------------------

def wikipedia_near(lon, lat, radius, lang="en"):
    data = get_json(f"https://{lang}.wikipedia.org/w/api.php", {
        "action": "query", "format": "json", "formatversion": "2", "generator": "geosearch",
        "ggscoord": f"{lat:.6f}|{lon:.6f}", "ggsradius": str(int(max(10, min(10_000, radius)))), "ggslimit": "20",
        "prop": "extracts|coordinates|info", "exintro": "1", "explaintext": "1", "exsentences": "3", "exlimit": "20",
        "colimit": "20", "inprop": "url"})
    out = []
    for p in data.get("query", {}).get("pages", []):
        at = (p.get("coordinates") or [{}])[0]
        out.append(item("Wikipedia", f"{lang}:{p['pageid']}", "article", p.get("title"), p.get("fullurl"),
                        descr=plain(p.get("extract")) or None, author="Wikipedia contributors",
                        license="CC BY-SA 4.0", license_url="https://creativecommons.org/licenses/by-sa/4.0/",
                        lon=at.get("lon"), lat=at.get("lat")))
    return out


# ---- YouTube: needs a free API key --------------------------------------

def youtube_tags(tags, since=None, near=None):
    """Videos with any of these hashtags, newest first when `since` is given. near: (lon, lat, radius in metres)."""
    key = config("youtube_api_key")
    if not key:
        return []
    params = {"part": "snippet", "type": "video", "q": "|".join(f"#{t}" for t in tags), "maxResults": "50", "safeSearch": "moderate", "key": key}
    if since:
        params.update(order="date", publishedAfter=since[:10] + "T00:00:00Z")
    if near:
        params.update(location=f"{near[1]:.5f},{near[0]:.5f}", locationRadius=f"{max(1, round(near[2] / 1000))}km")
    return _videos(params)


def _videos(params):
    data = get_json("https://www.googleapis.com/youtube/v3/search", params)
    out = []
    for v in data.get("items", []):
        vid, s = v.get("id", {}).get("videoId"), v.get("snippet", {})
        if vid:
            out.append(item("YouTube", vid, "video", plain(s.get("title"), 200), f"https://www.youtube.com/watch?v={vid}",
                            descr=plain(s.get("description")) or None, author=s.get("channelTitle"),
                            license="YouTube, shown in its own player", hashtags=hashtags.find(f"{s.get('title')} {s.get('description')}"), taken_at=(s.get("publishedAt") or "")[:10] or None,
                            thumb=https(s.get("thumbnails", {}).get("medium", {}).get("url")),
                            # Stills YouTube takes from inside the video say more than its title card.
                            frames=[f"https://i.ytimg.com/vi/{vid}/hq{n}.jpg" for n in (1, 2, 3)]))
    return out


# ---- Mapillary: street-level photos along roads, needs a free token -----

def mapillary_near(lon, lat, radius, since=None):
    token = config("mapillary_token")
    if not token:
        return []
    box = geo.around(lon, lat, min(radius, 450))  # the API only accepts small boxes
    params = {"fields": "id,geometry,computed_geometry,captured_at,thumb_1024_url,compass_angle,computed_compass_angle,is_pano",
              "limit": "200", "bbox": ",".join(f"{v:.6f}" for v in box)}
    if since:
        params["start_captured_at"] = since[:10] + "T00:00:00Z"
    data = get_json("https://graph.mapillary.com/images", params, headers={"Authorization": f"OAuth {token}"})
    out = []
    for p in data.get("data", []):
        at = (p.get("computed_geometry") or p.get("geometry") or {}).get("coordinates")
        if at:
            heading = p.get("computed_compass_angle", p.get("compass_angle"))
            out.append(item("Mapillary", p["id"], "photo", "Street view", f"https://www.mapillary.com/app/?pKey={p['id']}",
                            thumb=https(p.get("thumb_1024_url")), author="Mapillary contributor", license="CC BY-SA 4.0",
                            license_url="https://creativecommons.org/licenses/by-sa/4.0/", lon=at[0], lat=at[1],
                            taken_at=_day(p.get("captured_at")), heading=heading, pano=int(bool(p.get("is_pano")))))
    return out


def mapillary_picture(image_id):
    """Mapillary's picture links expire, so a fresh one is asked for when a picture is shown."""
    d = get_json(f"https://graph.mapillary.com/{int(image_id)}", {"fields": "thumb_1024_url"},
                 headers={"Authorization": f"OAuth {config('mapillary_token', '')}"})
    return https(d.get("thumb_1024_url"))


def _day(ms):
    return time.strftime("%Y-%m-%d", time.gmtime(ms / 1000)) if isinstance(ms, (int, float)) else None


# ---- Panoramax: open street-level photos, no key needed -----------------

def panoramax_near(lon, lat, radius, since=None):
    box = geo.around(lon, lat, min(radius, 1000))
    params = {"bbox": ",".join(f"{v:.6f}" for v in box), "limit": "200"}
    if since:
        params["datetime"] = since[:10] + "T00:00:00Z/.."
    data = get_json("https://api.panoramax.xyz/api/search", params)
    out = []
    for f in data.get("features", []):
        at, p = (f.get("geometry") or {}).get("coordinates"), f.get("properties", {})
        sd = f.get("assets", {}).get("sd", {}).get("href")
        if not at or not sd:
            continue
        lic = p.get("license")
        who = next((x.get("name") for x in f.get("providers", []) if x.get("name")), None)
        out.append(item("Panoramax", f["id"], "photo", "Street view", f"https://api.panoramax.xyz/#focus=pic&pic={f['id']}",
                        thumb=https(sd), file_url=https(sd), author=who or "Panoramax contributor", license=lic if isinstance(lic, str) else None,
                        lon=at[0], lat=at[1], taken_at=(p.get("datetime") or "")[:10] or None, heading=p.get("view:azimuth"),
                        pano=int((p.get("pers:interior_orientation") or {}).get("field_of_view") == 360)))
    return out


# ---- News: the sites' own feeds, plus a worldwide index -----------------

FEEDS = ["https://english.onlinekhabar.com/feed", "https://www.onlinekhabar.com/feed", "https://www.setopati.com/feed",
         "https://kathmandupost.com/rss", "https://nepalitimes.com/feed"]


NEPAL_TIME = datetime.timezone(datetime.timedelta(hours=5, minutes=45))


def nepal_now(days_ago=0.0):
    return (datetime.datetime.now(NEPAL_TIME) - datetime.timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%S")


def _utc(when):
    """Nepal time to the UTC form that most services want."""
    t = datetime.datetime.fromisoformat(when).replace(tzinfo=NEPAL_TIME)
    return t.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_date(s):
    """Any feed date as Nepal time."""
    s = (s or "").strip()
    try:
        t = email.utils.parsedate_to_datetime(s)
        t = t if t.tzinfo else t.replace(tzinfo=datetime.timezone.utc)  # "-0000" means UTC
    except (TypeError, ValueError):
        try:
            t = datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            return None
    return (t.astimezone(NEPAL_TIME) if t.tzinfo else t).strftime("%Y-%m-%dT%H:%M:%S")


def news_feed(url):
    """Articles in an RSS or Atom feed: title, link, date and whatever text the site includes."""
    _, raw = net.get_bytes(url, 5_000_000, 30, ("application/", "text/"))
    if b"<!ENTITY" in raw or raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        raise net.NetError("That feed isn't safe to read")
    try:
        root = ET.fromstring(raw.strip())
    except ET.ParseError as e:
        raise net.NetError(f"{url} isn't a readable feed") from e
    out = []
    for el in root.iter():
        if el.tag.rsplit("}", 1)[-1] not in ("item", "entry"):
            continue
        d = {}
        for c in el:
            name = c.tag.rsplit("}", 1)[-1]
            d.setdefault(name, c.get("href") if name == "link" and c.get("href") else "".join(c.itertext()))
        link = https((d.get("link") or "").strip())
        if link:
            out.append(dict(title=plain(d.get("title"), 300), url=link,
                            at=_parse_date(d.get("pubDate") or d.get("published") or d.get("updated") or d.get("date")),
                            text=plain(d.get("encoded") or d.get("content") or d.get("description") or d.get("summary"), 20000)))
    return out


def news_index(hours):
    """Recent articles from Nepal about roads, from the free GDELT news index."""
    data = get_json("https://api.gdeltproject.org/api/v2/doc/doc", {
        "query": "(road OR highway OR landslide OR bridge OR potholes) sourcecountry:nepal", "mode": "ArtList",
        "format": "json", "maxrecords": "100", "sort": "DateDesc", "timespan": f"{max(1, min(72, int(hours)))}h"})
    out = []
    for a in data.get("articles", []):
        t = a.get("seendate", "")
        out.append(dict(title=plain(a.get("title"), 300), url=https(a.get("url")), text="",
                        at=_parse_date(f"{t[:4]}-{t[4:6]}-{t[6:8]}T{t[9:11]}:{t[11:13]}:{t[13:15]}+00:00") if len(t) > 14 else None))
    return [a for a in out if a["url"]]


class _Paragraphs(html.parser.HTMLParser):
    def __init__(self):
        super().__init__()
        self.depth, self.skip, self.out = 0, 0, []

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "nav", "footer", "aside", "form"):
            self.skip += 1
        elif tag == "p":
            self.depth = 1
            self.out.append("")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "nav", "footer", "aside", "form"):
            self.skip = max(0, self.skip - 1)
        elif tag == "p":
            self.depth = 0

    def handle_data(self, data):
        if self.depth and not self.skip:
            self.out[-1] += data


def article_text(url):
    """The paragraphs of a news page, if the site lets programs read it. Used to find places, never stored."""
    if not net.allowed(url):
        return ""
    _, raw = net.get_bytes(url, 3_000_000, 30, ("text/html",))
    p = _Paragraphs()
    p.feed(raw.decode("utf-8", "replace"))
    return " ".join(" ".join(t.split()) for t in p.out if len(t.split()) > 6)[:20000]


# ---- Government alerts: Nepal's disaster portal (BIPAD) -----------------

HAZARDS = {17: "landslide", 11: "flooding", 28: "flooding", 5: "bridge", 29: "broken", 26: "flooding"}


def government_alerts(since):
    data = get_json("https://bipadportal.gov.np/api/v1/incident/", {
        "format": "json", "limit": "200", "ordering": "-incident_on", "incident_on__gt": since[:10] + "T00:00:00+05:45"})
    out = []
    for r in data.get("results", []):
        at = (r.get("point") or {}).get("coordinates")
        when = _parse_date(r.get("incidentOn"))
        if r.get("hazard") in HAZARDS and at and when and when[:10] >= since[:10]:
            place = " ".join(filter(None, [r.get("title"), r.get("streetAddress"), plain(r.get("description"), 300)]))
            out.append(dict(id=r["id"], kind=HAZARDS[r["hazard"]], title=r.get("title") or "Incident", text=place,
                            lon=at[0], lat=at[1], at=when, verified=bool(r.get("verified"))))
    return out


# ---- Social media, only through each company's own access ---------------

def facebook_page(page, since):
    """Public posts of one Page. Needs a Meta app approved for "Page Public Content Access"."""
    token = config("facebook_token")
    if not token:
        return []
    data = get_json(f"https://graph.facebook.com/v25.0/{urllib.parse.quote(page)}/published_posts", {
        "fields": "id,message,created_time,permalink_url,full_picture", "limit": "50", "since": since[:10]},
        headers={"Authorization": f"Bearer {token}"})
    return [_post("Facebook", p["id"], p.get("message"), p.get("permalink_url"), p.get("created_time"), page, p.get("full_picture"))
            for p in data.get("data", []) if p.get("permalink_url")]


def bluesky_tag(tag, since):
    """Public posts with a hashtag. Works without an account, but the company may limit it."""
    data = get_json("https://api.bsky.app/xrpc/app.bsky.feed.searchPosts",
                    {"q": f"#{tag}", "tag": tag, "sort": "latest", "limit": "50", "since": _utc(since)})
    out = []
    for p in data.get("posts", []):
        rec, handle = p.get("record", {}), p.get("author", {}).get("handle", "")
        pics = (p.get("embed") or {}).get("images") or [{}]
        out.append(_post("Bluesky", p["uri"], rec.get("text"), f"https://bsky.app/profile/{handle}/post/{p['uri'].rsplit('/', 1)[-1]}",
                         rec.get("createdAt"), None, pics[0].get("thumb"), rec.get("tags")))
    return out


def mastodon_tag(tag, since):
    """Public posts with a hashtag, as seen by one Mastodon server (posts from others reach it too)."""
    host = config("mastodon_server", "mastodon.social")
    try:
        data = get_json(f"https://{host}/api/v1/timelines/tag/{urllib.parse.quote(tag)}", {"limit": "40"})
    except net.NetError as e:
        if "answered 404" in str(e):
            return []  # nobody has used this hashtag there
        raise
    out = []
    for p in data:
        if p.get("sensitive") or p.get("visibility") not in (None, "public"):
            continue
        pics = [m.get("preview_url") or m.get("url") for m in p.get("media_attachments", []) if m.get("type") in ("image", "video", "gifv")]
        post = _post("Mastodon", p["uri"], p.get("content"), p.get("url") or p["uri"], p.get("created_at"), None, next(iter(pics), None),
                     [t.get("name") for t in p.get("tags", [])])
        if (post["seen_at"] or "") >= since:
            out.append(post)
    return out


def instagram_tag(tag, since):
    """Public posts from the last day with your own campaign hashtag. Meta allows this only for approved apps."""
    token, user = config("instagram_token"), config("instagram_user_id")
    if not token or not user:
        return []
    auth = {"Authorization": f"Bearer {token}"}
    found = get_json("https://graph.facebook.com/v25.0/ig_hashtag_search", {"user_id": user, "q": tag}, headers=auth).get("data", [])
    if not found:
        return []
    data = get_json(f"https://graph.facebook.com/v25.0/{found[0]['id']}/recent_media", {
        "user_id": user, "fields": "id,caption,media_type,media_url,permalink,timestamp", "limit": "50"}, headers=auth)
    out = []
    for p in data.get("data", []):
        post = _post("Instagram", p["id"], p.get("caption"), p.get("permalink"), p.get("timestamp"), None,
                     p.get("media_url") if p.get("media_type") == "IMAGE" else None, [tag])
        if post["url"] and (post["seen_at"] or "") >= since:
            out.append(post)
    return out


def _post(source, pid, text, url, at, author, picture, tags=None):
    """A social media post. Only what's needed to place it is kept, and nothing about the person."""
    text, when = plain(text, 1500), _parse_date(at)
    return item(source, pid, "link", plain(text, 140) or f"{source} post", url, descr=text or None, author=author,
                license=f"Shown from {source}", seen_at=when, hashtags=hashtags.find(text, tags), taken_at=(when or "")[:10] or None, picture=https(picture))
