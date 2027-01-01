# 🤘 Metal Up Your Ass

**Rock and metal radio from all over the world for [Music Assistant](https://music-assistant.io),
with every stream checked before it plays.**

Directories of internet radio are full of dead links, HTML pages that pretend to be streams and
stations that went silent years ago. Metal Up Your Ass opens every stream before it shows it to
you: it reads the first kilobytes, recognises the codec and keeps the station only when real audio
comes out. The stations come from [radio-browser.info](https://www.radio-browser.info), narrowed
down to rock and metal.

*In italiano: [più sotto](#italiano).*

## What it does

| | |
|---|---|
| ✔ **Checked streams** | Every station in every list is probed first (MP3, AAC, Ogg, Opus, FLAC, HLS, M3U and PLS playlists, old `ICY 200 OK` servers). Results are remembered for 6 hours, failures for 45 minutes. |
| 🤘 **Artist radios** | Stations that play one artist (Metallica, Iron Maiden, AC/DC...) are marked 🤘; those of artists in your library ⭐🤘 and come first. |
| 📻 **Networks** | Broadcasters with many channels (RADIO BOB!, ROCK ANTENNE, 181.FM, SomaFM...) are grouped in one folder each. Networks whose channels are all down are hidden. |
| 📡 **Your artists on air now** | Optional: every 10 minutes it reads the song title of the 200 most played stations, and a folder lists the stations playing your artists right now. |
| 🎵 **Heard on air** | A song you hear on a station is looked up on your other music sources (Spotify, Tidal, local files...) and saved to a playlist. |
| ♾️ **Keep the music going** | Similar verified stations are queued behind the one playing. When a station is down, its other entries are tried, then a similar station plays. |
| 🎸 **Browse** | Right now (a mood for the time of day), 20 subgenres, 7 moods, like the last one you played, world tour, near you, your country, by country, most played, top voted, trending, played right now around the world, high quality. |
| 🔎 **Search** | By name, artist or network; `#doom metal` searches a genre tag. |

Recommendation rows on the Music Assistant home page, and the radios of your library artists in
your library, are included.

## Settings

Your country, a location and radius for *Near you*, a minimum bitrate, the allowed formats, the
number of verified stations per list, and switches for the playlist of songs heard on air, the
queue that keeps going, the artist radios in your library and the on-air check.

## Install

In Music Assistant: **Settings > Marketplace**, enable the community catalog, then install
*Metal Up Your Ass* and add it under **Settings > Music sources**.

## Privacy and network use

- It talks to radio-browser.info (station lists, and a click count when you play a station, as the
  directory asks its clients to) and to the radio stations themselves.
- Requests to radio-browser.info, a free volunteer service, go through Music Assistant's throttler
  and are cached: the catalog for 12 hours, artist searches for a week.
- The on-air check is off until you turn it on in the settings. It opens up to 200 streams for a
  moment every 10 minutes; a station that does not answer is left alone for 45 minutes, then for
  longer after each failure, up to a day.
- Songs heard on air are searched with your own Music Assistant search; nothing leaves your server
  except those requests.

## Develop

Based on the [community provider template](https://github.com/music-assistant/community-provider-template):

```sh
uv sync
uv run pytest
uv run ruff check . && uv run mypy && uv run codespell
scripts/run.sh   # a Music Assistant server with this provider on http://localhost:8095
```

The stream checker also runs on its own:

```sh
uv run python -m metal_up_your_ass.streamcheck https://example.com/stream.mp3
```

## Italiano

Radio rock e metal da tutto il mondo per Music Assistant, **con ogni flusso verificato prima di
suonarlo**. Radio di artisti evidenziate (le tue per prime), network raggruppati (RADIO BOB! e i
suoi canali in una cartella), i tuoi artisti in onda in questo momento, i brani sentiti in onda
salvati in una playlist, e una coda di stazioni simili perché la musica non si fermi. L'interfaccia
è tradotta in italiano.

Installazione: **Impostazioni > Marketplace**, attiva il catalogo community e installa
*Metal Up Your Ass*.

## Credits

Station data by [radio-browser.info](https://www.radio-browser.info), a community directory.
Not affiliated with any band or broadcaster.

## Licence

Apache-2.0.
