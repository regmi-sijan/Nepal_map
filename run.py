#!/usr/bin/env python3
"""Nepal Map.

  python3 run.py                 open the map; it also checks for changes every few hours
  python3 run.py setup           add picture matching (one time, about 250 MB)
  python3 run.py storage         choose where heavy files go: Google Drive or an external drive
  python3 run.py inbox           read the photos and clips you dropped in the storage Inbox
  python3 run.py full            load every mapped road in Nepal (one 400 MB download)
  python3 run.py watch           check for changes without opening the map
  python3 run.py agent           collect photos and info city by city, biggest first
  python3 run.py agent Pokhara   collect for one place
  python3 run.py train           teach the matcher from what has been collected
  python3 run.py check           test the connection to each online source
  python3 run.py test            run the self-tests (no internet needed)
"""
import os
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

if sys.version_info < (3, 9):
    sys.exit("This needs Python 3.9 or newer.")

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))


VENV = HERE / ".venv"
VENV_PY = VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
PACKAGES = ["osmium", "numpy", "opencv-python-headless", "pillow", "pillow-heif", "certifi"]


def use_venv():
    """Once setup has made the private Python folder, every command runs in it."""
    if VENV_PY.exists() and Path(sys.prefix).resolve() != VENV.resolve():
        args = [str(VENV_PY), str(HERE / "run.py"), *sys.argv[1:]]
        if os.name == "nt":
            sys.exit(subprocess.call(args))
        os.execv(args[0], args)


def need_packages():
    """Install the extra packages into the private folder, then carry on inside it."""
    if Path(sys.prefix).resolve() == VENV.resolve():
        try:
            import cv2, numpy, osmium, PIL, pillow_heif  # noqa: E401, F401
            return
        except ImportError:
            pass
    if not VENV_PY.exists():
        print("Preparing a private Python folder (.venv)")
        subprocess.check_call([sys.executable, "-m", "venv", str(VENV)])
    print("Installing packages into it")
    subprocess.check_call([str(VENV_PY), "-m", "pip", "install", "--quiet", "--disable-pip-version-check", *PACKAGES])
    if Path(sys.prefix).resolve() != VENV.resolve():
        use_venv()


def cmd_setup(args):
    need_packages()
    from nepalmap import inbox, visual
    print("Picture matching is ready." if visual.ready() else "OpenCV didn't load. Picture matching stays off.")
    print("Your own photos and clips can be read." if inbox.ready() else "Pillow didn't load. Your own files can't be read.")


def cmd_storage(args):
    from nepalmap import db, roads, storage
    if not args:
        now = storage.sources.config("storage_folder")
        if now:
            print(f"Heavy files go to: {now}" + ("" if storage.folder() else "\nIt can't be reached right now. Start Google Drive, or plug in the drive."))
        found = storage.choices()
        if not any(kind == "drive" for kind, _, _ in found):
            print("Google Drive isn't on this computer yet. To use it: install it from https://www.google.com/drive/download/, "
                  "sign in, keep \"Stream files\" selected, and run this again.")
        if not found:
            return
        for i, (_, label, path) in enumerate(found, 1):
            print(f"  {i}. {label}")
        pick = input("Which one? Type its number, or press Return to change nothing: ").strip()
        if not pick:
            return
        if not pick.isdigit() or not 1 <= int(pick) <= len(found):
            sys.exit("That isn't one of the numbers.")
        kind, _, place = found[int(pick) - 1]
    else:
        kind, place = "folder", Path(args[0])
    old = storage.sources.config("storage_folder")
    try:
        root = storage.connect(place, 10 if kind == "drive" else 200)
    except (OSError, ValueError) as e:
        sys.exit(f"Couldn't use that place: {e}")
    con = db.connect()
    roads.seed(con)
    print(f"Done. Heavy files go to {root}, up to {storage.limit() / 1e9:.0f} GB (storage_limit_gb in config.json).")
    print(f"Drop your own photos and clips in {root / 'Inbox'}")
    if old and Path(old) != root and storage.used(con):
        print(f"Files already saved are still in {old}. Move everything inside it to the new folder to keep using them.")


def cmd_inbox(args):
    from nepalmap import agent, db, roads
    con = db.connect()
    roads.seed(con)
    r = agent.read_inbox(con)
    print(f"{r['imported']} files read, {r['reports']} road problems found, {r['unsure']} to inspect" + (f"\n{r['note']}" if r["note"] else ""))


def cmd_open(args):
    from nepalmap import db, roads, server
    if roads.seed(db.connect()):
        print("Set up the starter map: 7 provinces, 77 districts and every municipality.")

    def ready(httpd):
        url = f"http://127.0.0.1:{httpd.server_port}"
        print(f"The map is running at {url}\nKeep this window open. Press Ctrl+C to stop.")
        if "--no-browser" not in args:
            webbrowser.open(url)
    server.serve(ready=ready, watch="--no-watch" not in args)


def cmd_full(args):
    need_packages()
    from nepalmap import agent, db, osm_import, roads
    con = db.connect()
    roads.seed(con)
    from nepalmap import storage
    root = storage.folder()  # the download is heavy, so it goes to the storage folder when there is one
    path = Path(args[0]) if args else root / "Maps" / osm_import.PBF.name if root else osm_import.PBF
    if not args and path.exists() and time.time() - path.stat().st_mtime > 14 * 86400:
        storage.put_away(path)  # an old download makes way for a new one
    if not path.exists() or (not args and time.time() - path.stat().st_mtime > 14 * 86400):
        path = osm_import.download(path)
    osm_import.run(con, path)
    agent.replace_all(con)
    with con:  # news that couldn't be placed before is read again, now that the roads are known
        con.execute("DELETE FROM read_already")
        con.execute("DELETE FROM feed")
        for (rid,) in con.execute("SELECT id FROM report WHERE media_id IS NULL AND status='review' AND flag IN ('street','place')").fetchall():
            con.execute("DELETE FROM report WHERE id=?", (rid,))
            con.execute("DELETE FROM report_box WHERE id=?", (rid,))
    print(f"Every road is stored. You can delete {path} to free space, or keep it to import again.\nStart the map with: python3 run.py")


def cmd_agent(args):
    from nepalmap import agent, db, matcher, roads
    con = db.connect()
    roads.seed(con)
    a = agent.Agent(con)
    print(f"Pictures are checked by {a.eyes.model}" if a.eyes and a.eyes.can_see else "No AI that can see pictures was found. They'll be placed but not checked.")
    if args:
        hits = [h for h in matcher.gazetteer(con).search(" ".join(args)) if h["what"] in ("area", "place")]
        if not hits:
            sys.exit("I don't know that place.")
        h = hits[0]
        print("Found", h["where"])
        a.explore(h["name"], h["lon"], h["lat"], 3000, force=True)
    else:
        try:
            print(a.explore_all(), "places searched")
        except KeyboardInterrupt:
            print("\nStopped. Run this again to continue where it left off.")


def cmd_watch(args):
    from nepalmap import agent, db, roads
    con = db.connect()
    roads.seed(con)
    try:
        if "--once" in args:
            print(agent.watch_once(con))
        else:
            print("Checking for changes every few hours. Press Ctrl+C to stop.")
            agent.watch_forever(con)
    except KeyboardInterrupt:
        print("\nStopped.")


def cmd_train(args):
    from nepalmap import db, matcher, roads
    con = db.connect()
    roads.seed(con)
    r = matcher.train(con)
    if "right_after" not in r:
        print(f"{r['items']} usable examples so far; {r['need']} are needed. Run `python3 run.py agent` first.")
    else:
        print(f"Top answer right on unseen items: {r['right_before']:.0%} before, {r['right_after']:.0%} after "
              f"({r['items']} examples).")
        print("Saved the new weights." if r["trained"] else "The new weights weren't better, so the old ones stay.")


def cmd_check(args):
    from nepalmap import ai, net, roads, sources, storage, visual
    lon, lat = 85.3070, 27.7045  # Kathmandu Durbar Square
    tests = [
        ("OpenStreetMap streets", lambda: len(net.get_json(roads.OVERPASS[0], form={"data": roads.overpass_query(27.703, 85.305, 27.706, 85.309)}, timeout=60)["elements"])),
        ("Wikimedia Commons", lambda: len(sources.commons_near(lon, lat, 500))),
        ("Wikipedia", lambda: len(sources.wikipedia_near(lon, lat, 2000))),
        ("Wikipedia (Nepali)", lambda: len(sources.wikipedia_near(lon, lat, 2000, "ne"))),
        ("Panoramax street photos", lambda: len(sources.panoramax_near(lon, lat, 1000))),
        ("Government alerts", lambda: len(sources.government_alerts(sources.nepal_now(60)))),
        *[(net.urllib.parse.urlsplit(u).netloc, lambda u=u: len(sources.news_feed(u))) for u in sources.config("news_feeds") or sources.FEEDS],
        ("News index (GDELT)", lambda: len(sources.news_index(48))),
        ("Bluesky hashtags", lambda: len(sources.bluesky_tag("Nepal", sources.nepal_now(30)))),
        ("Mastodon hashtags", lambda: len(sources.mastodon_tag("Nepal", sources.nepal_now(30)))),
        ("YouTube hashtags", lambda: len(sources.youtube_tags(["NepalRoads", "NepalTraffic"])) if sources.config("youtube_api_key") else None),
        ("Mapillary", lambda: len(sources.mapillary_near(lon, lat, 300)) if sources.config("mapillary_token") else None),
        *[(f"Instagram: #{t}", lambda t=t: len(sources.instagram_tag(t, sources.nepal_now(1))) if sources.config("instagram_token") else None)
          for t in sources.config("instagram_hashtags") or []],
        *[(f"Facebook: {p}", lambda p=p: len(sources.facebook_page(p, sources.nepal_now(30))) if sources.config("facebook_token") else None)
          for p in sources.config("facebook_pages") or []],
    ]
    for name, fn in tests:
        try:
            n = fn()
            print(f"{name:24}", "off (no key in config.json)" if n is None else f"OK, {n} results" if n else "reached, but found nothing")
        except (net.NetError, KeyError, TypeError, ValueError) as e:
            print(f"{name:24} PROBLEM: {e}")
    e = ai.open_eyes()
    print(f"{'AI for pictures':24}", f"OK, using {e.model}" if e and e.can_see else f"off ({e.model} can't look at pictures)" if e else "off (see README)")
    where = sources.config("storage_folder")
    print(f"{'Storage folder':24}", f"OK, {where}" if storage.folder() else "PROBLEM: can't be reached. Start Google Drive, or plug in the drive" if where else "not set (run: python3 run.py storage)")
    print(f"{'Picture matching':24}", "OK" if visual.ready() else "off (run: python3 run.py setup)")


def cmd_test(args):
    import unittest
    ok = unittest.TextTestRunner(verbosity=1).run(unittest.defaultTestLoader.discover(str(HERE / "tests"))).wasSuccessful()
    sys.exit(0 if ok else 1)


COMMANDS = {"setup": cmd_setup, "storage": cmd_storage, "inbox": cmd_inbox, "full": cmd_full, "watch": cmd_watch, "agent": cmd_agent, "train": cmd_train, "check": cmd_check, "test": cmd_test}

if __name__ == "__main__":
    use_venv()
    args = sys.argv[1:]
    if args and args[0] in COMMANDS:
        COMMANDS[args[0]](args[1:])
    elif args and not args[0].startswith("-"):
        sys.exit(__doc__)
    else:
        cmd_open(args)
