---
name: weltsuche-downloads
description: use when a task needs a file on this machine rather than its text - a big file, an iso, a dataset, a video or audio file, a whole archive, a torrent or magnet link, several files of a torrent, or a download to follow, pause, resume or remove. tools - download (its action add, list, pause, resume, select, remove), search with engines torrents (knaben, apibay, torrentscsv, bitsearch) once torrents are switched on.
---

# weltsuche: downloads

the general method is in the `weltsuche` skill; this one is for files that
should land on disk. to read a page, a pdf or an office file, `fetch` is
enough and keeps nothing.

| need | call |
|---|---|
| a file by its http(s) address | `download` with `url` and `folder` |
| a torrent | `search` with `engines: ["torrents"]`, then `download` on the hit's url or magnet link |
| only some files of a torrent | `download` (its file list comes first), then `download` action `select` with `id` and `files` |
| where it stands, free space per drive | `download` action `list`, with `id` and `wait_s` to wait for one |
| stop, go on, drop | `download` action `pause`, `resume`, `remove` with `id` (`delete_files: true` deletes the download's own files; its folder only when weltsuche made it and nothing else is left in it) |

## pick the folder

- pass `folder`, an absolute path on this machine picked for the task, on
  a drive with room: `download` action `list` shows each drive's free space. the folder
  is made when missing. a network share (`\\host\share`, `//host/share`)
  is refused.
- without `folder` a download gets a folder of its own under
  `DOWNLOAD_DIR` (`~/Downloads/weltsuche`).
- a download that would pass `DOWNLOAD_MAX_MB`, or leave less than
  `DOWNLOAD_KEEP_FREE_MB` on its drive (what the other downloads there
  still await counts as taken), is held before it fills the disk: a
  torrent paused with its files kept, an http file stopped. the room is
  checked again on every refresh, so a file whose server sent no length is
  stopped once it passes. the reply says so.

## torrents

torrents and the torrent engines are off until the user switches them on
(the plugin's setting "torrents and onion" in `/config`, or
`TORRENTS_AND_ONION = True` in config.py). while off, `download` refuses a
magnet link or a .torrent address and the engines answer "off": tell the
user how to switch it on, and leave that choice to them.

1. search the torrent engines with the release's own name, in the words
   its uploaders use (title, year, version, resolution):

```json
{"tool": "search", "queries": [{"query": "debian 13 netinst amd64", "engines": ["torrents"], "max_results": 20}]}
```

2. pick by seeders, size and the name (all in the snippet), then
   `download` the hit's `url` (its .torrent) or the magnet link at the end
   of its snippet. a magnet's tracker on this machine or the local network
   is left out, and a note says so. `download` waits up to `wait_s` (20 s
   by default) for the file list, so the reply lists the torrent's files,
   numbered from 1, before any content arrives.
3. want only some of them? `files` on `download`, or action `select` with
   `id` and the numbers afterwards.
4. follow with action `list` and `id`; `wait_s` waits up to 90 s for it to
   finish. a torrent with no byte coming for `DOWNLOAD_STALL_S` (10 minutes)
   is stopped as a dead swarm: take another hit with more seeders.

the peers see this machine's ip address: torrents never go through tor. a
torrent uploads while it downloads (`DOWNLOAD_UPLOAD_KBPS`) and seeds
nothing once complete (`DOWNLOAD_SEED_RATIO` 0).

## what comes back

- `status`, progress, and each file with its size; once complete, its
  sha256. compare it with the checksum the publisher lists where one
  exists (an iso's `SHA256SUMS`).
- nothing downloaded is opened or run. a program among the files (`.exe`,
  `.msi`, `.ps1`, also one behind a second extension like `film.mp4.exe`)
  carries a `flag`: say so to the user and never run it. on windows every
  finished file carries the mark of the web (zone 3), as a browser's
  download does, so smartscreen asks before a program runs.
- a download runs in the weltsuche process that started it. when that
  session ends, the download stops, and `resume` goes on from its partial
  files in a later session.

## when it fails

- an http file that a wall refuses: find the publisher's own download
  link or a mirror with `search` or `links`, never a guessed address.
- `error` says why (held for size or space, a dead swarm, aria2c's own
  message); action `resume` retries a stopped or failed one.
