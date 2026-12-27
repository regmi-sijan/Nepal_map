# Streets of Nepal

Streets of Nepal is a locally run map for exploring Nepal's roads, looking through available street photos by date and direction, and tracking reports of road damage and construction. It starts with a bundled map of provinces, districts, municipalities, places, and major roads. Street-level photos and reports vary by location and source.

## Open the map online

[Explore Streets of Nepal](https://regmi-sijan.github.io/Nepal_map/) in your browser. The public map shows district and municipality boundaries and starter highways. Choose a place to zoom in, or zoom in for OpenStreetMap street detail. Use **Find on the map** or click a colored pin to open selected street photos and historical road reports. Photos include credits and licenses. Reports include dates and source links, and pins with approximate locations are labeled. For current conditions, check the relevant authorities. The public map updates when the curated files in `pages/street-photos.json` or `pages/road-reports.json` change. Use the local app below for personal imports and automatic source monitoring.

The Pages workflow rebuilds the public map from the bundled starter data when changes reach `main`. To preview that build locally:

```sh
python3 pages/build.py _site
python3 -m http.server 8000 --directory _site
```

Open `http://localhost:8000` in your browser.

## Quick start

Install Python 3.9 or newer, then run these commands in a terminal:

```sh
git clone https://github.com/regmi-sijan/Nepal_map.git
cd Nepal_map
python3 run.py --no-watch
```

You can also download the repository as a ZIP, extract it, and run the last command from the extracted folder. On Windows, use `py -3` if `python3` is unavailable.

The map opens in your browser. If it doesn't, visit the address printed in the terminal, usually `http://127.0.0.1:8770`. Keep the terminal open and press **Ctrl+C** to stop the server. The bundled starter map needs no API keys or extra Python packages. The local Python server supplies the map's API and data. Opening `web/index.html` directly will leave features unavailable.

`--no-watch` skips background source checks while you explore. Run `python3 run.py` to enable them, or add `--no-browser` if you prefer to open the address yourself. Online features need internet access.

## Optional setup

| Command | What it does |
|---|---|
| `python3 run.py setup` | Installs optional imagery and road-import packages in the project's `.venv` |
| `python3 run.py storage` | Offers detected Google Drive or external storage locations |
| `python3 run.py storage "/path/to/folder"` | Uses a folder you choose for media, maps, and backups |
| `python3 run.py full` | Downloads and imports the full OpenStreetMap road extract for Nepal. Allow several GB of free space |
| `python3 run.py full "/path/to/nepal.osm.pbf"` | Imports a local Nepal road extract |
| `python3 run.py check` | Checks connectivity and reports which sources are configured |

Place a copy of `config.example.json` named `config.json` in the project folder to configure optional sources or change settings. Keep your keys in that local file. Git ignores it, the local database, and downloaded road extracts.

## Command reference

| Command | What it does |
|---|---|
| `python3 run.py inbox` | Imports photos and clips you put in the storage Inbox |
| `python3 run.py watch` | Checks sources periodically without opening the map |
| `python3 run.py watch --once` | Runs one source check and exits |
| `python3 run.py agent Pokhara` | Collects photos and information for one place |
| `python3 run.py agent` | Collects city by city, largest first. You can stop and resume |
| `python3 run.py train` | Updates the place matcher using examples collected so far |
| `python3 run.py test` | Runs the local test suite. Tests that need optional image packages may be skipped |

## Using it

- **Click a street** to look along it: up, down, left side, right side. Arrow keys work too: up and down walk, left and right look sideways.
- **Newest picture first.** When a newer picture of a spot arrives, it takes the front place. Older ones are kept: click a date under the picture to see how the street changed.
- **Coloured street edges** show which side has pictures and how old they are. Red, orange and yellow mark problems on that side.
- **Road problems** lists what's open, newest first.
- **To inspect** lists what the agent wasn't sure about, and why. Confirm it, correct it, move it to the right street, or remove it.
- **Watch for changes**, on any city or road, fetches new street photos of it every few hours.
- **Sources and storage** shows each source, the hashtags, and how much storage is used.

## Heavy files: Google Drive or an external drive

The code and one index file stay in this folder. Everything heavy goes to a folder called `Nepal_map_files` in the place you choose:

| Folder | What's in it |
|---|---|
| `Inbox` | Drop your own photos and clips here |
| `Photos`, `Clips` | Sorted by district, city and street |
| `Previews` | Small copies that load fast in the map |
| `Maps` | The road download |
| `Backups` | A copy of the index every week, the last three |
| `Replaced` | Everything a newer file has taken the place of. Delete what you don't need |

**Google Drive.** Install [Google Drive for desktop](https://www.google.com/drive/download/), sign in, keep "Stream files" selected, then run `python3 run.py storage`. The Drive app does the uploading, so the map needs no Google password or key.

**External drive.** Plug it in and run the same command. Better for long recordings, because an hour of video can be several gigabytes.

The limit is 10 GB on Google Drive, because a free account's 15 GB is shared with Gmail, and a full account stops receiving email. Change `storage_limit_gb` in `config.json` if you have more.

If the folder can't be reached, the map keeps working and shows pictures from the web.

**Older files.** The map never deletes a stored file. When a newer picture of the same view arrives, the older one moves to `Replaced`, named by date, street and city. The same goes for old backups and old road downloads. You can still look back at an older picture in street view until you delete its file. If you take it out of the Drive trash again, it comes back.

An older picture stays on its street when the direction it was taken in isn't known, or when it documents a problem that is still open. A video of a drive moves once every part of it has a newer view.

**What gets copied:** openly licensed pictures and clips (Mapillary, Panoramax, Wikimedia Commons), with their credits in a `credits.csv` next to them, and your own files. YouTube videos and social media posts stay as links, because their owners haven't allowed copies.

## Your own photos and clips

Drop them in the `Inbox`. While the map runs, they're read within a minute and moved to their street.

- **Photos** use their GPS, date and compass direction. Turn on location for your phone's camera.
- **Phone clips** carry one position, where recording started.
- **Drives:** record a GPX track with any tracking app at the same time and give it the clip's name (`drive.mp4` and `drive.gpx`). The clip becomes street view every 25 metres, and you can play it from any point.
- **No GPS?** Put the file in a folder named after the place, such as `Inbox/Kalanki`. Otherwise it waits under "To inspect".

## Hashtags

Social media posts are read only when they carry a hashtag on the list. It starts with tags in English and Nepali: some about roads (#NepalRoads, #KathmanduTraffic, #PrithviHighway, #खाल्डाखुल्डी, #पहिरो) and some broad ones (#Kathmandu, #Pokhara), which only count when the post also describes a road problem or shows a street.

The agent adds hashtags that keep appearing in useful posts and pauses ones that never lead anywhere. Add or switch off any of them under **Sources and storage**.

## Let an AI look at the pictures

Without this, pictures are placed but not checked for damage. Pick one:

- **On your laptop, free:** open Ollama and download a model that can see pictures. For example: `ollama pull qwen3-vl:4b-instruct` (3.3 GB). It is found automatically.
- **Claude API:** put a key in `claude_api_key`. Requests send images to Anthropic and may incur API charges.

## Turn on more sources

Copy the settings you want from `config.example.json` into `config.json`.

| Setting | Adds | What it takes |
|---|---|---|
| `mapillary_token` | Street photos along roads. The most useful one | Free, from mapillary.com/dashboard/developers |
| `youtube_api_key` | Videos with the hashtags | A key from Google Cloud with YouTube Data API enabled |
| `facebook_token`, `facebook_pages` | Posts with the hashtags on public Pages you name | A Meta developer app that Meta has approved for "Page Public Content Access" |
| `instagram_token`, `instagram_user_id`, `instagram_hashtags` | Posts with your own campaign hashtag | An Instagram business or creator account, and Meta's approval for "Instagram Public Content Access" |
| `news_feeds` | Your own list of news feeds instead of the built-in five | Nothing |

On without any key: Nepal's disaster portal (BIPAD), five news feeds, the GDELT news index, hashtags on Bluesky and Mastodon, Panoramax street photos, Wikimedia Commons, Wikipedia and OpenStreetMap.

## Use the data in your own code

While the map is running:

```
http://127.0.0.1:8770/api/region?bbox=85.30,27.69,85.34,27.72
http://127.0.0.1:8770/api/updates?days=7
```

All addresses are listed at the top of `nepalmap/server.py`. The index is one SQLite file, `data/nepal.db`. Keep it out of synced folders: syncing a file that is in use can damage it.

## Project layout

- `run.py` provides the launcher and command-line tools.
- `nepalmap/` contains the Python server, data imports, matching, and source integrations.
- `web/` contains the browser interface and bundled frontend dependencies.
- `data/starter/` contains the starter map data.
- `tests/` contains the local test suite.

## Where the data comes from

- Roads and places: © OpenStreetMap contributors, Open Database License. If you publish a database made from it, that has to be open under the same licence.
- Borders and municipalities: National Geoportal of Nepal, via github.com/manishacharya60/nepal-geojson.
- Starter highways: Natural Earth, public domain. City positions: GeoNames, CC BY 4.0.
- Pictures and articles: each shows its own author, source and licence. Keep those with it if you reuse it.
- Map display: MapLibre GL JS (BSD). Font: Mukta by Ek Type (OFL).
