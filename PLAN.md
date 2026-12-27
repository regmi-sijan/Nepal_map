# Plan: the streets of Nepal, and what state they're in

## Goal

Every road in Nepal as a connected network. For each street, recent views up, down and to both sides, so bad roads and construction can be checked. New pictures and reports are found and attached to the right street automatically. Anything uncertain goes to a person.

## How it fits together

```
 OpenStreetMap ─► importer ─► storage (SQLite) ─► region API ─► map + street view
                                ▲
 street photos, videos  ─┐      │
 news, government alerts ├► agent ─► which street? ─► what's wrong? ─► sure: on the map
 social media, by hashtag┤                                         └► unsure: To inspect
 your own photos, clips ─┘
```

## What lives where

| On the laptop (light) | In Google Drive or on an external drive (heavy) |
|---|---|
| Code and settings | Photos and clips, sorted by street |
| `data/nepal.db`: roads, places, reports, links | The road download |
| | Weekly backups of the index |
| | Inbox for your own recordings |
| | Replaced files, for you to delete |

They are connected by an ordinary folder. The Google Drive app uploads what is put there, and the map serves pictures from it. This beats using Google's API directly: no keys to manage, no sign-in that expires every week, and the same code works with an external drive.

**Which one?** Google Drive for photos and short clips. An external drive for hours of dashcam video, which would fill a free 15 GB account quickly. You can switch later by moving the folder and running `storage` again.

| Part | How it works | File |
|---|---|---|
| Street geometry | Position, side and direction on a street; walking and turning at junctions | `street.py` |
| Which street? | GPS, then a match with known street photos, then names in the text | `locator.py`, `visual.py`, `matcher.py` |
| What's wrong? | An AI model looks at the picture; English and Nepali words are read in posts and news | `ai.py`, `problems.py` |
| Agent and watcher | Searches, checks every few hours, keeps one current state per problem | `agent.py`, `sources.py` |
| Hashtags | The list the agent follows, and how it learns which are worth it | `hashtags.py` |
| Heavy files | The storage folder, copying, backups, and your own photos and clips | `storage.py`, `inbox.py` |
| Map and API | Sends only the squares on screen | `mvt.py`, `server.py`, `web/` |
| Roads and storage | Imports roads, splits them at junctions, stores everything in one file | `roads.py`, `osm_import.py`, `db.py` |

## How a picture gets its street

1. **It has GPS and a compass heading.** It goes to the nearest street, and the heading tells whether it looks up, down, left or right.
2. **It has no GPS.** The names in its caption and on signs in the picture narrow it down to an area. Then it is compared with street photos already known there. Two photos of the same place share many distinctive points in the same arrangement; photos of different places rarely do.
3. **Only names.** A road name plus a place name gives the right part of the right road, but not the exact spot, so it's flagged.

## What gets flagged for inspection

- Not sure which place it is, or which street
- The road is right, but not the exact spot
- Not sure what's wrong with the road
- A newer picture looks fine: is it fixed?
- Two sources disagree
- A government alert nearby: is this road affected?

## How changes are handled

The newest picture of a view is shown first. The older one's file moves to the `Replaced` folder in storage, and only a person deletes it.

The newest report about a spot replaces the older one, and the old one is kept as history. News that a road has reopened closes the problem. Old news that arrives late never reopens it. Streets you look at again after two weeks are fetched again from OpenStreetMap.

## Social media: by hashtag only

A post is read only when it carries a hashtag on the list. The list has two kinds. **Sure** ones already say "roads in Nepal" (#NepalRoads, #PrithviHighway, #खाल्डाखुल्डी), so a post without a place name still goes to inspection. **Broad** ones (#Kathmandu, #सडक) only count when the post also describes a road problem or shows a street. The agent adds hashtags that lead to useful posts and pauses useless ones.

| Source | Read automatically? |
|---|---|
| Bluesky, Mastodon | Yes |
| YouTube | Yes, with a free key |
| Facebook Pages | Pages you name, once Meta approves your app |
| Instagram | Only your own campaign hashtag, once Meta approves your app ([rules](https://developers.facebook.com/docs/features-reference/instagram-public-content-access)) |
| Facebook profiles and groups, TikTok | No. There is no official access for this |
| X | No, by your choice |

**An idea worth trying:** pick one hashtag of your own, such as #NepalRoadWatch, and ask people to use it with the street name. It is the one hashtag Instagram can allow, and it works everywhere else too.

For anything else, paste a public post's link onto the street and it shows there.

Pictures that are mainly of a person are dropped, and no one is identified. Only the caption, picture link, credit and date are kept.

## Next steps

- [x] **1. Road map** with cities, streets, search and routes
- [x] **2. Street view, problems, watcher and inspection list**
- [x] **3. Hashtags, storage folder, your own photos and clips**
- [ ] **4. First real run.** `setup`, `storage`, `check`, `full`, then watch two or three streets you know
- [ ] **5. Measure.** Hand-check 200 placements and 200 damage judgements. Raise the limits in `matcher.py` until at least 9 in 10 automatic ones are right
- [ ] **6. More street photos.** Coverage decides how useful this is. Drop your own drives in the Inbox. Recording a drive with the free Mapillary app on a phone is the quickest way to fill a street
- [ ] **7. Better place recognition.** Add an image-search model, so a photo can be found among all streets and not only near a guess
- [ ] **8. Several people.** Move to Google Cloud: a database server for the index, a storage bucket for the files, and logins, so others can inspect and report

## Limits to know about

- Many streets in Nepal have no public photos. They stay grey until someone takes some.
- AI models misjudge shadows, puddles and old patches. Treat an unconfirmed problem as a hint.
- Files in Google Drive open only after they're downloaded, so the first view of an old clip can be slow.
- GPS is off by several metres, so on narrow streets the side comes from the camera's direction, not its position.
- Government alerts are placed by ward, not by road.
- Don't use this to decide whether a road is safe to travel. Check with the police or the Department of Roads.
