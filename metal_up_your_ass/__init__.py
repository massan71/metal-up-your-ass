"""
Metal Up Your Ass: the rock and metal radio of the whole world, for Music Assistant.

Every station is checked before it is shown or played: the plugin opens the stream,
reads its first kilobytes and keeps it only when real audio comes out (see
streamcheck.py). The catalog comes from radio-browser.info, narrowed to rock and metal
(see catalog.py), and grows features no other radio provider has:

- radio of single artists (Metallica, Iron Maiden...) highlighted, yours first
- broadcaster networks (RADIO BOB!, ROCK ANTENNE, 181.fm...) grouped in one folder
- "your artists on air now": the song each station plays, read from its ICY titles
- songs heard on air found on your other providers and saved to a playlist
- a queue that never stops: similar verified stations are queued behind the one playing
- world tour, near you, mood and time-of-day mixes, similar stations, high quality
"""

from __future__ import annotations

import asyncio
import math
import random
import time
from collections import deque
from collections.abc import AsyncGenerator, Sequence
from datetime import datetime
from typing import TYPE_CHECKING, Any, Final, cast
from urllib.parse import quote, unquote

import aiohttp
from music_assistant_models.config_entries import ConfigEntry, ConfigValueOption
from music_assistant_models.enums import (
    ConfigEntryType,
    ContentType,
    ImageType,
    LinkType,
    MediaType,
    ProviderFeature,
    QueueOption,
    StreamType,
)
from music_assistant_models.errors import (
    MediaNotFoundError,
    MusicAssistantError,
    ProviderUnavailableError,
    RateLimited,
    ResourceTemporarilyUnavailable,
)
from music_assistant_models.media_items import (
    AudioFormat,
    BrowseFolder,
    ItemMapping,
    MediaItemImage,
    MediaItemLink,
    MediaItemType,
    ProviderMapping,
    Radio,
    RecommendationFolder,
    SearchResults,
    Track,
    UniqueList,
)
from music_assistant_models.streamdetails import StreamDetails

from music_assistant.constants import MASS_USER_AGENT
from music_assistant.helpers.throttle_retry import (
    RequestPriority,
    ThrottlerManager,
    parse_retry_after,
    request_priority,
    throttle_with_retries,
)
from music_assistant.models.music_provider import MusicProvider

from .catalog import (
    BASE_TAGS,
    MOODS,
    SUBGENRES,
    ArtistMatcher,
    group_networks,
    is_rock_metal,
    mood_for_hour,
    normalize,
    split_tags,
    subgenres_of,
)
from .streamcheck import ProbeResult, probe_stream

if TYPE_CHECKING:
    from music_assistant_models.config_entries import ProviderConfig
    from music_assistant_models.provider import ProviderManifest

    from music_assistant.mass import MusicAssistant
    from music_assistant.models import ProviderInstanceType

SUPPORTED_FEATURES = {
    ProviderFeature.SEARCH,
    ProviderFeature.BROWSE,
    ProviderFeature.RECOMMENDATIONS,
    ProviderFeature.LIBRARY_RADIOS,
}

# ------------------------------------------------------------------ settings
CONF_COUNTRY: Final = "home_country"
CONF_LAT: Final = "latitude"
CONF_LON: Final = "longitude"
CONF_RADIUS: Final = "radius_km"
CONF_MIN_BITRATE: Final = "min_bitrate"
CONF_CODECS: Final = "codecs"
CONF_LIST_SIZE: Final = "list_size"
CONF_SAVE_DISCOVERIES: Final = "save_discoveries"
CONF_PLAYLIST_NAME: Final = "discoveries_playlist"
CONF_KEEP_GOING: Final = "keep_music_going"
CONF_SYNC_ARTIST_RADIOS: Final = "sync_artist_radios"
CONF_ON_AIR_SCAN: Final = "on_air_scan"

DEFAULT_PLAYLIST: Final = "Heard on Metal Up Your Ass"
CODECS: Final = ("mp3", "aac", "ogg", "opus", "flac")

# ------------------------------------------------------------------ tuning
DISCOVERY_URL: Final = "https://all.api.radio-browser.info/json/servers"
FALLBACK_SERVERS: Final = (
    "de1.api.radio-browser.info",
    "de2.api.radio-browser.info",
    "fi1.api.radio-browser.info",
)
API_TIMEOUT: Final = aiohttp.ClientTimeout(total=15)
API_RATE: Final = 5  # requests per second to radio-browser.info, a free volunteer service
PROBE_PARALLEL: Final = 12  # each probe resolves a new host; more at once holds the loop in DNS
PROBE_OK_TTL: Final = 6 * 3600  # a working stream is trusted for 6 hours
PROBE_FAIL_TTL: Final = 45 * 60  # a dead one is tried again after 45 minutes
SCAN_FAIL_MAX: Final = 24 * 3600  # the on-air scan waits longer after each failure, up to a day
POOL_TTL: Final = 12 * 3600
POOL_PER_TAG: Final = 1500
ON_AIR_INTERVAL: Final = 10 * 60
ON_AIR_STATIONS: Final = 200
ON_AIR_FRESH: Final = 15 * 60  # a title older than this is no longer "on air now"
ARTIST_SEARCHES: Final = 30  # library artists looked up by name, once a week
QUEUE_AHEAD: Final = 3  # similar stations kept queued behind the one playing

# root folders: id, English name (translated in strings.json as media.folder.<id>)
ROOT: Final = (
    ("now", "🕒 Right now"),
    ("on_air", "📡 Your artists on air now"),
    ("artists", "🤘 Artist radios"),
    ("networks", "📻 Networks"),
    ("world_tour", "🌍 World tour"),
    ("subgenres", "🎸 Subgenres"),
    ("moods", "🔥 Moods"),
    ("similar", "🧬 Like the last one you played"),
    ("near_me", "📍 Near you"),
    ("my_country", "🏠 My country ({0})"),
    ("countries", "🗺️ By country"),
    ("most_played", "🏆 Most played"),
    ("top_voted", "⭐ Top voted"),
    ("trending", "📈 Trending"),
    ("played_now", "👂 Played right now around the world"),
    ("high_quality", "💎 High quality"),
    ("heard", "🎵 Heard on air"),
)

MOOD_NAMES: Final = {
    "fired_up": "Fired up",
    "rage": "Rage",
    "epic": "Epic",
    "dark": "Dark",
    "nostalgia": "Nostalgia",
    "chill": "Chill",
    "workout": "Workout",
}


async def setup(
    mass: MusicAssistant, manifest: ProviderManifest, config: ProviderConfig
) -> ProviderInstanceType:
    """Initialize provider(instance) with given configuration."""
    return MetalUpYourAssProvider(mass, manifest, config, SUPPORTED_FEATURES)


def _enc(value: str) -> str:
    return quote(value, safe="")


def _codec(value: str | None) -> str | None:
    """Normalize a codec name: 'AAC+' -> 'aac', 'UNKNOWN' -> None."""
    if not value:
        return None
    low = value.lower().replace("+", "").split(",")[0].strip()
    if low in ("unknown", ""):
        return None
    return {"mpeg": "mp3", "vorbis": "ogg", "he-aac": "aac", "aacp": "aac"}.get(low, low)


def _content_type(codec: str | None) -> ContentType:
    return ContentType.try_parse(codec) if codec else ContentType.UNKNOWN


class MetalUpYourAssProvider(MusicProvider):
    """Rock and metal radio from all over the world, every stream checked."""

    _servers: list[str]
    throttler: ThrottlerManager
    _probe_slots: asyncio.Semaphore
    _probes: dict[str, ProbeResult]
    _stations: dict[str, dict[str, Any]]
    _pool: list[dict[str, Any]] | None
    _pool_time: float
    _pool_lock: asyncio.Lock
    _networks: dict[str, tuple[str, list[dict[str, Any]]]]
    _matcher: ArtistMatcher | None
    _matcher_time: float
    _heard: deque[dict[str, Any]]
    _last_titles: dict[str, str]
    _playlist_id: str | None
    _saved_uris: set[str]
    _background: asyncio.Task[None] | None
    _artist_search: asyncio.Task[None] | None

    @property
    def max_concurrent_streams(self) -> None:
        """Every station is its own server: no limit on parallel streams."""
        return None

    # ================================================================== config

    async def get_config_entries(self) -> tuple[ConfigEntry, ...]:
        """Return the options of this provider."""
        return (
            ConfigEntry(
                key=CONF_COUNTRY,
                type=ConfigEntryType.STRING,
                default_value="IT",
                required=False,
                label="Your country (ISO code: IT, US, DE...)",
            ),
            ConfigEntry(
                key=CONF_LAT,
                type=ConfigEntryType.FLOAT,
                default_value=None,
                required=False,
                label="Latitude (for 'Near you')",
                description="For example 45.46 for Milan. Empty: the folder is hidden.",
            ),
            ConfigEntry(
                key=CONF_LON,
                type=ConfigEntryType.FLOAT,
                default_value=None,
                required=False,
                label="Longitude (for 'Near you')",
            ),
            ConfigEntry(
                key=CONF_RADIUS,
                type=ConfigEntryType.INTEGER,
                default_value=100,
                range=(10, 1000),
                required=False,
                label="Radius of 'Near you' (km)",
            ),
            ConfigEntry(
                key=CONF_MIN_BITRATE,
                type=ConfigEntryType.INTEGER,
                default_value=0,
                range=(0, 320),
                required=False,
                label="Minimum bitrate (kbps, 0 = no limit)",
            ),
            ConfigEntry(
                key=CONF_CODECS,
                type=ConfigEntryType.STRING,
                multi_value=True,
                options=[ConfigValueOption(title=c.upper(), value=c) for c in CODECS],
                default_value=list(CODECS),
                required=False,
                label="Allowed audio formats",
            ),
            ConfigEntry(
                key=CONF_LIST_SIZE,
                type=ConfigEntryType.INTEGER,
                default_value=60,
                range=(20, 300),
                required=False,
                label="Verified stations per list",
                description="The more, the longer a list takes to open the first time.",
            ),
            ConfigEntry(
                key=CONF_SAVE_DISCOVERIES,
                type=ConfigEntryType.BOOLEAN,
                default_value=True,
                required=False,
                label="Save the songs heard on air to a playlist",
                description="The song is looked up on your other music sources (Spotify, "
                "Tidal, local files...) and added to the playlist.",
            ),
            ConfigEntry(
                key=CONF_PLAYLIST_NAME,
                type=ConfigEntryType.STRING,
                default_value=DEFAULT_PLAYLIST,
                required=False,
                label="Name of the playlist of songs heard on air",
                depends_on=CONF_SAVE_DISCOVERIES,
            ),
            ConfigEntry(
                key=CONF_KEEP_GOING,
                type=ConfigEntryType.BOOLEAN,
                default_value=True,
                required=False,
                label="Keep the music going",
                description="Queues similar verified stations: when the one playing "
                "drops, or you skip, the next one starts.",
            ),
            ConfigEntry(
                key=CONF_SYNC_ARTIST_RADIOS,
                type=ConfigEntryType.BOOLEAN,
                default_value=True,
                required=False,
                label="Add the radios of your artists to the library",
                description="Stations dedicated to the artists in your Music Assistant "
                "library appear among your radios.",
            ),
            ConfigEntry(
                key=CONF_ON_AIR_SCAN,
                type=ConfigEntryType.BOOLEAN,
                default_value=False,
                required=False,
                label="Check what is on air every 10 minutes",
                description="For 'Your artists on air now': opens the streams of the "
                f"{ON_AIR_STATIONS} most played stations for a moment to read their song title.",
            ),
        )

    def _cfg(self, key: str, default: Any = None) -> Any:
        value = self.get_config_value(key)
        return default if value is None else value

    @property
    def _country(self) -> str:
        return str(self._cfg(CONF_COUNTRY, "IT")).strip().upper()[:2]

    @property
    def _list_size(self) -> int:
        return int(self._cfg(CONF_LIST_SIZE, 60))

    @property
    def _location(self) -> tuple[float, float] | None:
        lat, lon = self._cfg(CONF_LAT), self._cfg(CONF_LON)
        if lat in (None, "") or lon in (None, ""):
            return None
        return float(lat), float(lon)

    # ================================================================== lifecycle

    async def handle_async_init(self) -> None:
        """Find the API mirrors and restore what was heard before a restart."""
        self.throttler = ThrottlerManager(
            rate_limit=API_RATE, period=1, retry_attempts=3, initial_backoff=2
        )
        self._probe_slots = asyncio.Semaphore(PROBE_PARALLEL)
        self._probes = {}
        self._stations = {}
        self._pool = None
        self._pool_time = 0.0
        self._pool_lock = asyncio.Lock()
        self._networks = {}
        self._matcher = None
        self._matcher_time = 0.0
        self._last_titles = {}
        self._playlist_id = None
        self._background = None
        self._artist_search = None
        self._servers = await self._discover_servers()
        await self._get("/json/stats")  # raises ProviderUnavailableError when all are down
        heard = await self._cache_get("heard") or []
        self._heard = deque(heard, maxlen=200)
        self._saved_uris = set(await self._cache_get("saved_uris") or [])

    async def loaded_in_mass(self) -> None:
        """Start the on-air scanner."""
        if self._cfg(CONF_ON_AIR_SCAN, False):
            self._background = asyncio.create_task(self._on_air_loop())

    async def unload(self, is_removed: bool = False) -> None:
        """Stop the on-air scanner."""
        for task in (self._background, self._artist_search):
            if task:
                task.cancel()
        await super().unload(is_removed)

    # ================================================================== search

    async def search(
        self, search_query: str, media_types: list[MediaType], limit: int = 10
    ) -> SearchResults:
        """Search rock and metal stations by name, artist or genre ('#thrash')."""
        result = SearchResults()
        query = search_query.strip()
        if MediaType.RADIO not in media_types or not query:
            return result
        if query.startswith("#"):
            raw = await self._api_stations(tag=query[1:].strip(), limit=200)
        else:
            raw = await self._api_stations(name=query, limit=200)
            # the pool also knows stations whose artist or network matches
            key = normalize(query)
            pool = await self._get_pool()
            raw += [s for s in pool if key in normalize(s.get("name") or "")]
        matcher = await self._get_matcher()
        candidates = [
            s
            for s in self._dedupe(raw)
            if is_rock_metal(s.get("tags")) or matcher.match(s["name"], s.get("tags"))
        ]
        result.radio = await self._verified(self._rank(candidates, matcher), max(limit, 10))
        return result

    # ================================================================== browse

    async def browse(self, path: str) -> Sequence[MediaItemType | ItemMapping | BrowseFolder]:
        """Browse the catalog."""
        base, _, sub = path.partition("://")
        base += "://"
        parts = [unquote(p) for p in sub.split("/") if p]
        size = self._list_size

        if not parts:
            return [
                self._root_folder(base, fid, name) for fid, name in ROOT if self._root_visible(fid)
            ]
        section, value = parts[0], (parts[1] if len(parts) > 1 else "")
        here = base + section

        match section:
            case "now":
                return await self._mood_stations(mood_for_hour(datetime.now().hour), size)
            case "on_air":
                return await self._on_air_now()
            case "artists":
                return await self._artist_radios(size * 2)
            case "networks":
                if value:
                    return await self._network_channels(value)
                return await self._network_folders(here)
            case "world_tour":
                return await self._world_tour(30)
            case "subgenres":
                if value:
                    return await self._subgenre_stations(value, size)
                return [
                    self._folder(f"{here}/{sid}", sid, name)
                    for sid, (name, _) in sorted(SUBGENRES.items(), key=lambda kv: kv[1][0])
                ]
            case "moods":
                if value:
                    return await self._mood_stations(value, size)
                return [
                    self._folder(f"{here}/{mid}", mid, MOOD_NAMES[mid], f"mood_{mid}")
                    for mid in MOODS
                ]
            case "similar":
                last = await self._cache_get("last_played")
                return await self._similar(last, size) if last else []
            case "near_me":
                return await self._near_me(size)
            case "my_country":
                return await self._country_stations(self._country, size)
            case "countries":
                if value:
                    return await self._country_stations(value, size)
                return await self._country_folders(here)
            case "most_played":
                return await self._ranked("clickcount", size)
            case "top_voted":
                return await self._ranked("votes", size)
            case "trending":
                return await self._ranked("clicktrend", size)
            case "played_now":
                raw = await self._get("/json/stations/lastclick/1000")
                rock = [s for s in raw if is_rock_metal(s.get("tags"))]
                return await self._verified(self._dedupe(rock), size)
            case "high_quality":
                pool = await self._get_pool()
                hq = [
                    s
                    for s in pool
                    if (s.get("bitrate") or 0) >= 256 or _codec(s.get("codec")) == "flac"
                ]
                return await self._verified(self._rank(hq, await self._get_matcher()), size)
            case "heard":
                return await self._discoveries()
        return []

    def _root_visible(self, fid: str) -> bool:
        if fid == "near_me":
            return self._location is not None
        if fid == "my_country":
            return bool(self._country)
        if fid == "on_air":
            return bool(self._cfg(CONF_ON_AIR_SCAN, False))
        return True

    def _root_folder(self, base: str, fid: str, name: str) -> BrowseFolder:
        if fid == "now":
            mood = mood_for_hour(datetime.now().hour)
            return self._folder(
                base + fid, fid, f"{name}: {MOOD_NAMES[mood].lower()}", f"now_{mood}"
            )
        if fid == "my_country":
            return self._folder(base + fid, fid, name.format(self._country), fid, [self._country])
        return self._folder(base + fid, fid, name, fid)

    def _folder(
        self,
        path: str,
        item_id: str,
        name: str,
        translation_key: str | None = None,
        translation_params: list[str] | None = None,
    ) -> BrowseFolder:
        return BrowseFolder(
            item_id=item_id,
            provider=self.instance_id,
            path=path,
            name=name,
            translation_key=translation_key,
            translation_params=translation_params,
        )

    # ================================================================== recommendations

    async def get_recommendations(self) -> list[RecommendationFolder]:
        """Return the recommendation rows (without items: those come separately)."""
        mood = mood_for_hour(datetime.now().hour)
        rows = [
            ("now", f"Right now: {MOOD_NAMES[mood].lower()}", f"now_{mood}", "mdi-clock-outline"),
            ("on_air", "Your artists on air now", "on_air", "mdi-access-point"),
            ("similar", "Like the last one you played", "similar", "mdi-dna"),
            ("artists", "Artist radios", "artists", "mdi-guitar-electric"),
            ("world_tour", "Rock & metal world tour", "world_tour", "mdi-earth"),
            ("trending", "Trending", "trending", "mdi-trending-up"),
        ]
        return [
            RecommendationFolder(
                item_id=rid, provider=self.instance_id, name=name, translation_key=key, icon=icon
            )
            for rid, name, key, icon in rows
        ]

    async def get_recommendation_items(
        self, item_id: str
    ) -> UniqueList[MediaItemType | ItemMapping | BrowseFolder]:
        """Return the stations of one recommendation row."""
        items: Sequence[MediaItemType | ItemMapping | BrowseFolder]
        if item_id == "similar":
            last = await self._cache_get("last_played")
            items = await self._similar(last, 20) if last else []
        elif item_id == "world_tour":
            items = await self._world_tour(20)
        elif item_id == "trending":
            items = await self._ranked("clicktrend", 20)
        elif item_id == "artists":
            items = await self._artist_radios(20)
        elif item_id == "on_air":
            items = await self._on_air_now()
        else:
            items = await self._mood_stations(mood_for_hour(datetime.now().hour), 20)
        return UniqueList(list(items)[:20])

    # ================================================================== library

    async def get_library_radios(self) -> AsyncGenerator[Radio]:
        """Offer the verified radios of the artists in the user's library."""
        if not self._cfg(CONF_SYNC_ARTIST_RADIOS, True):
            return
        matcher = await self._get_matcher(force=True)
        if not matcher.library:
            return
        stations = [
            s
            for s in await self._artist_pool()
            if matcher.in_library(matcher.match(s["name"], s.get("tags")))
        ]
        for radio in await self._verified(self._rank(stations, matcher), 100):
            yield radio

    # ================================================================== items & playback

    async def get_radio(self, prov_radio_id: str) -> Radio:
        """Return one station."""
        station = await self._station(prov_radio_id)
        return self._parse_radio(station, await self._get_matcher())

    async def get_stream_details(self, item_id: str, media_type: MediaType) -> StreamDetails:
        """
        Return the stream of a station, checked right now.

        When its own URL is dead, the same station listed under another entry (a mirror,
        another bitrate) is tried; when everything fails a similar verified station plays
        instead, if 'Keep the music going' is on.
        """
        station = await self._station(item_id)
        probe = await self._working_stream(station)
        playing = station
        if probe is None and self._cfg(CONF_KEEP_GOING, True):
            for alt in await self._similar_raw(station, 8):
                if (alt_probe := await self._probe(alt, fresh=True)).ok:
                    self.logger.info(
                        "%s does not answer, playing the similar %s instead",
                        station["name"],
                        alt["name"],
                    )
                    playing, probe = alt, alt_probe
                    break
        if probe is None:
            raise MediaNotFoundError(f"No working stream for {station['name']}")

        details = StreamDetails(
            provider=self.instance_id,
            item_id=item_id,
            audio_format=AudioFormat(
                content_type=_content_type(probe.codec or _codec(playing.get("codec"))),
                bit_rate=probe.bitrate or playing.get("bitrate") or None,
            ),
            media_type=MediaType.RADIO,
            stream_type=StreamType.HLS if probe.is_hls else StreamType.HTTP,
            path=probe.url,
            can_seek=False,
            allow_seek=False,
            data={"station_uuid": playing["stationuuid"], "station_name": playing["name"]},
        )
        if not probe.is_hls:
            # Music Assistant fills stream_metadata from the ICY titles; this callback
            # watches it for songs to find and save. HLS keeps Music Assistant's own one.
            details.stream_metadata_update_callback = self._on_stream_metadata
            details.stream_metadata_update_interval = 10
        return details

    async def on_stream_started(self, streamdetails: StreamDetails) -> None:
        """Count the listen, remember the station, keep similar ones queued."""
        uuid = (streamdetails.data or {}).get("station_uuid") or streamdetails.item_id
        try:
            await self._get(f"/json/url/{_enc(uuid)}")  # radio-browser ranks by clicks
        except MusicAssistantError as err:
            self.logger.debug("Click not reported for %s: %s", uuid, err)
        await self._cache_set("last_played", uuid, 30 * 86400)
        if self._cfg(CONF_KEEP_GOING, True) and streamdetails.queue_id:
            self.mass.create_task(self._keep_queue_going(streamdetails.queue_id, uuid))

    async def _keep_queue_going(self, queue_id: str, uuid: str) -> None:
        queue = self.mass.player_queues.get(queue_id)
        if not queue or queue.current_index is None:
            return
        ahead = queue.items - queue.current_index - 1
        if ahead >= QUEUE_AHEAD:
            return
        similar = await self._similar(uuid, QUEUE_AHEAD - ahead)
        if similar:
            await self.mass.player_queues.play_media(
                queue_id, list(similar), option=QueueOption.ADD
            )

    async def _working_stream(self, station: dict[str, Any]) -> ProbeResult | None:
        """Probe the station, then its other entries in the directory."""
        probe = await self._probe(station, fresh=True)
        if probe.ok:
            return probe
        if station.get("url") and station.get("url") != station.get("url_resolved"):
            alt = await probe_stream(
                self.mass.http_session,
                station["url"],
                MASS_USER_AGENT,
                hls=bool(station.get("hls")),
            )
            if alt.ok:
                return alt
        try:
            twins = await self._get(f"/json/stations/byname/{_enc(station['name'])}")
        except MusicAssistantError:
            twins = []
        twins = [t for t in twins if t["stationuuid"] != station["stationuuid"]]
        twins.sort(key=lambda t: t.get("bitrate") or 0, reverse=True)
        for twin in twins[:4]:
            if (twin_probe := await self._probe(twin, fresh=True)).ok:
                return twin_probe
        return None

    # ================================================================== on air & discoveries

    async def _on_stream_metadata(self, streamdetails: StreamDetails, elapsed: int) -> None:
        """Pick up a new song in the ICY titles of the station playing."""
        title = streamdetails.stream_title
        key = streamdetails.queue_id or streamdetails.item_id
        if not title or self._last_titles.get(key) == title:
            return
        self._last_titles[key] = title
        station = (streamdetails.data or {}).get("station_name") or ""
        self.mass.create_task(self._handle_heard(title, station))

    async def _handle_heard(self, title: str, station: str) -> None:
        """Find a song heard on air on the user's providers and save it."""
        parsed = self._split_title(title, station)
        if not parsed:
            return
        artist, song = parsed
        entry: dict[str, Any] = {
            "artist": artist,
            "title": song,
            "station": station,
            "ts": time.time(),
            "uri": None,
        }
        try:
            track = await self._find_track(artist, song)
        except MusicAssistantError as err:
            self.logger.debug("Search for %s - %s failed: %s", artist, song, err)
            track = None
        if track:
            entry["uri"] = track.uri
            if self._cfg(CONF_SAVE_DISCOVERIES, True) and track.uri not in self._saved_uris:
                await self._save_discovery(track)
        self._heard.appendleft(entry)
        await self._cache_set("heard", list(self._heard), 90 * 86400)

    @staticmethod
    def _split_title(title: str, station: str) -> tuple[str, str] | None:
        if " - " not in title:
            return None
        artist, song = (p.strip() for p in title.split(" - ", 1))
        song = song.split(" - ")[0].strip()  # 'Fade To Black - Ride the Lightning'
        if len(artist) < 2 or len(song) < 2:
            return None
        station_key = normalize(station)
        if station_key and (normalize(artist) in station_key or station_key in normalize(title)):
            return None  # the station announcing itself
        return artist, song

    async def _find_track(self, artist: str, song: str) -> Track | None:
        results = await self.mass.music.search(f"{artist} {song}", [MediaType.TRACK], limit=8)
        want_song, want_artist = normalize(song), normalize(artist)
        for track in results.tracks:
            if not isinstance(track, Track) or track.provider == self.instance_id:
                continue
            name = normalize(track.name)
            if not (want_song in name or name in want_song):
                continue
            artists = {normalize(a.name) for a in track.artists}
            if any(want_artist in a or a in want_artist for a in artists):
                return track
        return None

    async def _save_discovery(self, track: Track) -> None:
        playlist_id = await self._discoveries_playlist()
        if not playlist_id or not track.uri:
            return
        await self.mass.music.playlists.add_playlist_tracks(playlist_id, [track.uri])
        self._saved_uris.add(track.uri)
        await self._cache_set("saved_uris", list(self._saved_uris), 365 * 86400)
        self.logger.info("Saved %s - %s to the discoveries", track.artist_str, track.name)

    async def _discoveries_playlist(self) -> str | None:
        if self._playlist_id:
            return self._playlist_id
        name = str(self._cfg(CONF_PLAYLIST_NAME, DEFAULT_PLAYLIST)).strip() or DEFAULT_PLAYLIST
        try:
            found = await self.mass.music.playlists.search(name, "library", limit=20)
            playlist = next((p for p in found if p.name == name), None)
            if playlist is None:
                playlist = await self.mass.music.playlists.create_playlist(name)
        except MusicAssistantError as err:
            self.logger.warning("Cannot open the playlist %s: %s", name, err)
            return None
        self._playlist_id = str(playlist.item_id)
        return self._playlist_id

    async def _discoveries(self) -> list[MediaItemType]:
        """Return the songs heard on air that were found on the user's providers."""
        items: list[MediaItemType] = []
        seen: set[str] = set()
        for entry in self._heard:
            uri = entry.get("uri")
            if not uri or uri in seen:
                continue
            seen.add(uri)
            try:
                item = await self.mass.music.get_item_by_uri(uri)
            except MusicAssistantError:
                continue
            if not isinstance(item, BrowseFolder):
                items.append(item)
            if len(items) >= 100:
                break
        return items

    async def _on_air_loop(self) -> None:
        """Every few minutes, listen for a moment to the top stations to learn their song."""
        await asyncio.sleep(60)
        with request_priority(RequestPriority.LOW):
            await self._on_air_rounds()

    async def _on_air_rounds(self) -> None:
        """Probe the most played stations, round after round."""
        while True:
            try:
                await self._on_air_round()
            except asyncio.CancelledError:
                raise
            except Exception as err:  # noqa: BLE001 - the loop must survive any one bad round
                self.logger.debug("On-air scan failed: %s", err)
            await asyncio.sleep(ON_AIR_INTERVAL)

    async def _on_air_round(self) -> None:
        """Probe the most played stations once, leaving alone those that keep failing."""
        pool = await self._get_pool()
        top = sorted(pool, key=lambda s: s.get("clickcount") or 0, reverse=True)
        due = [s for s in top[:ON_AIR_STATIONS] if await self._scan_due(s["stationuuid"])]
        await asyncio.gather(*(self._probe(s, fresh=True) for s in due))

    async def _scan_due(self, uuid: str) -> bool:
        """Return False while a station that failed has to wait for its next on-air check."""
        last = await self._last_probe(uuid)
        if last is None or last.ok:
            return True
        wait = min(PROBE_FAIL_TTL << min(max(last.failures - 1, 0), 10), SCAN_FAIL_MAX)
        return time.time() - last.checked_at >= wait

    async def _on_air_now(self) -> list[Radio]:
        """Stations playing one of the user's artists (or a rock icon) right now."""
        matcher = await self._get_matcher()
        now = time.time()
        hits: list[tuple[int, dict[str, Any], str]] = []
        for uuid, probe in self._probes.items():
            if not probe.ok or not probe.now_playing or now - probe.checked_at > ON_AIR_FRESH:
                continue
            station = self._stations.get(uuid)
            if not station or " - " not in probe.now_playing:
                continue
            known = matcher.artist_of(probe.now_playing.split(" - ", 1)[0])
            if not known:
                continue
            rank = 0 if matcher.in_library(known) else 1
            hits.append((rank, station, probe.now_playing))
        hits.sort(key=lambda h: (h[0], -(h[1].get("clickcount") or 0)))
        radios = []
        for _, station, playing in hits[:60]:
            radio = self._parse_radio(station, matcher)
            radio.name = f"{playing}  ·  {station['name'].strip()}"
            radios.append(radio)
        return radios

    # ================================================================== catalog views

    async def _ranked(self, order: str, size: int) -> list[Radio]:
        pool = await self._get_pool()
        ranked = sorted(pool, key=lambda s: s.get(order) or 0, reverse=True)
        return await self._verified(self._rank(ranked, await self._get_matcher(), keep=True), size)

    async def _subgenre_stations(self, subgenre: str, size: int) -> list[Radio]:
        if subgenre not in SUBGENRES:
            return []
        tags = SUBGENRES[subgenre][1]
        pool = [s for s in await self._get_pool() if split_tags(s.get("tags")) & set(tags)]
        if len(pool) < size:  # small subgenres: ask the directory for more
            for tag in tags[:3]:
                pool += await self._api_stations(tag=tag, tagExact="true", limit=300)
        return await self._verified(self._rank(self._dedupe(pool), await self._get_matcher()), size)

    async def _mood_stations(self, mood: str, size: int) -> list[Radio]:
        if mood not in MOODS:
            return []
        wanted = set(MOODS[mood])
        pool = [s for s in await self._get_pool() if subgenres_of(s.get("tags")) & wanted]
        random.shuffle(pool)  # a mood is a mix, not a chart
        pool.sort(key=lambda s: len(subgenres_of(s.get("tags")) & wanted), reverse=True)
        return await self._verified(pool, size)

    async def _artist_pool(self) -> list[dict[str, Any]]:
        """
        Return the pool stations of known artists, with those found for the library artists.

        The directory is searched for the library artists in the background, once a week, so
        that opening a list never waits on a search per artist.
        """
        matcher = await self._get_matcher()
        stations = list(await self._get_pool())
        cached = await self._cache_get("library_artist_stations")
        if cached is None:
            if self._artist_search is None or self._artist_search.done():
                self._artist_search = asyncio.create_task(self._search_library_artists(matcher))
            cached = []
        stations += cached
        for station in cached:
            self._stations[station["stationuuid"]] = station
        return [s for s in self._dedupe(stations) if matcher.match(s["name"], s.get("tags"))]

    async def _search_library_artists(self, matcher: ArtistMatcher) -> None:
        """Search the directory for stations named after the library artists, one by one."""
        found: list[dict[str, Any]] = []
        with request_priority(RequestPriority.LOW):
            for name in sorted(matcher.library)[:ARTIST_SEARCHES]:
                found += await self._api_stations(name=name, limit=20)
        await self._cache_set("library_artist_stations", found, 7 * 86400)

    async def _artist_radios(self, size: int) -> list[Radio]:
        matcher = await self._get_matcher()
        stations = await self._artist_pool()

        def order(s: dict[str, Any]) -> tuple[int, str, int]:
            artist = matcher.match(s["name"], s.get("tags")) or ""
            return (0 if matcher.in_library(artist) else 1, artist, -(s.get("clickcount") or 0))

        return await self._verified(sorted(stations, key=order), size)

    async def _network_folders(self, here: str) -> list[BrowseFolder]:
        """List the networks that have channels on air: three of each are checked."""
        networks = await self._get_networks()
        ordered = sorted(networks.items(), key=lambda kv: -len(kv[1][1]))

        async def alive(members: list[dict[str, Any]]) -> bool:
            top = sorted(members, key=lambda s: s.get("clickcount") or 0, reverse=True)[:3]
            return any(p.ok for p in await asyncio.gather(*(self._probe(s) for s in top)))

        checks = await asyncio.gather(*(alive(members) for _, (_, members) in ordered))
        return [
            self._folder(
                f"{here}/{_enc(nid)}",
                nid,
                f"{name} ({len(members)} channels)",
                "network",
                [name, str(len(members))],
            )
            for (nid, (name, members)), ok in zip(ordered, checks, strict=True)
            if ok
        ]

    async def _network_channels(self, network_id: str) -> list[Radio]:
        networks = await self._get_networks()
        if network_id not in networks:
            return []
        members = networks[network_id][1]
        return await self._verified(self._rank(members, await self._get_matcher()), len(members))

    async def _world_tour(self, size: int) -> list[Radio]:
        """Random rock and metal stations, one country after another."""
        raw: list[dict[str, Any]] = []
        for tag in ("metal", "rock", "punk"):
            raw += await self._api_stations(tag=tag, order="random", limit=300)
        raw += random.sample(await self._get_pool(), k=min(300, len(await self._get_pool())))
        by_country: dict[str, list[dict[str, Any]]] = {}
        for station in self._dedupe(raw):
            by_country.setdefault(station.get("countrycode") or "??", []).append(station)
        countries = list(by_country)
        random.shuffle(countries)
        picks: list[dict[str, Any]] = []
        for round_ in range(3):  # one per country first, then a second and a third
            picks += [by_country[c][round_] for c in countries if len(by_country[c]) > round_]
        radios = await self._verified(picks, size)
        for radio in radios:
            station = self._stations.get(radio.item_id) or {}
            if station.get("country"):
                radio.name = f"{station['country']} · {radio.name}"
        return radios

    async def _near_me(self, size: int) -> list[Radio]:
        location = self._location
        if not location:
            return []
        lat, lon = location
        radius = int(self._cfg(CONF_RADIUS, 100)) * 1000
        raw: list[dict[str, Any]] = []
        for tag in BASE_TAGS:
            raw += await self._api_stations(
                tag=tag, geo_lat=lat, geo_long=lon, geo_distance=radius, limit=300
            )
        stations = sorted(self._dedupe(raw), key=lambda s: s.get("geo_distance") or math.inf)
        radios = await self._verified(stations, size)
        for radio in radios:
            distance = (self._stations.get(radio.item_id) or {}).get("geo_distance")
            if distance is not None:
                radio.name = f"{radio.name} · {distance / 1000:.0f} km"
        return radios

    async def _country_stations(self, country: str, size: int) -> list[Radio]:
        if not country:
            return []
        raw: list[dict[str, Any]] = []
        for tag in BASE_TAGS:
            raw += await self._api_stations(
                tag=tag, countrycode=country, order="clickcount", reverse="true", limit=300
            )
        return await self._verified(self._rank(self._dedupe(raw), await self._get_matcher()), size)

    async def _country_folders(self, here: str) -> list[BrowseFolder]:
        counts: dict[str, tuple[str, int]] = {}
        for station in await self._get_pool():
            code = (station.get("countrycode") or "").upper()
            if code:
                name, n = counts.get(code, (station.get("country") or code, 0))
                counts[code] = (name, n + 1)
        return [
            self._folder(f"{here}/{code}", code, f"{name} ({n})")
            for code, (name, n) in sorted(counts.items(), key=lambda kv: kv[1][0])
        ]

    async def _similar_raw(self, station: dict[str, Any], size: int) -> list[dict[str, Any]]:
        """Score the pool against a station: shared subgenres and tags, language, country."""
        own_genres = subgenres_of(station.get("tags"))
        own_tags = split_tags(station.get("tags"))
        own_name = normalize(station.get("name") or "")
        scored: list[tuple[float, dict[str, Any]]] = []
        for other in await self._get_pool():
            if other["stationuuid"] == station["stationuuid"]:
                continue
            if normalize(other.get("name") or "") == own_name:
                continue
            score = 3.0 * len(own_genres & subgenres_of(other.get("tags")))
            score += 1.0 * len(own_tags & split_tags(other.get("tags")))
            if score == 0:
                continue
            if other.get("language") and other.get("language") == station.get("language"):
                score += 1.0
            if other.get("countrycode") == station.get("countrycode"):
                score += 0.5
            score += 0.4 * math.log10((other.get("clickcount") or 0) + 1)
            scored.append((score, other))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [s for _, s in scored[: size * 4]]

    async def _similar(self, uuid: str, size: int) -> list[Radio]:
        try:
            station = await self._station(uuid)
        except MediaNotFoundError:
            return []
        return await self._verified(await self._similar_raw(station, size), size)

    # ================================================================== verification

    async def _last_probe(self, uuid: str) -> ProbeResult | None:
        """Return the last result of a station, however old, from memory or the cache."""
        last = self._probes.get(uuid)
        if last is None and (data := await self._cache_get(f"probe_{uuid}")):
            last = self._probes[uuid] = ProbeResult.from_dict(data)
        return last

    async def _probe(self, station: dict[str, Any], fresh: bool = False) -> ProbeResult:
        """Probe a station's stream, or return the remembered result."""
        uuid = station["stationuuid"]
        self._stations[uuid] = station
        last = await self._last_probe(uuid)
        if last is not None and not fresh:
            ttl = PROBE_OK_TTL if last.ok else PROBE_FAIL_TTL
            if time.time() - last.checked_at < ttl:
                return last
        url = station.get("url_resolved") or station.get("url") or ""
        async with self._probe_slots:
            result = await probe_stream(
                self.mass.http_session, url, MASS_USER_AGENT, hls=bool(station.get("hls"))
            )
        if not result.ok:
            # tries close together, such as a user pressing play again, count as one failure
            failures = last.failures if last is not None and not last.ok else 0
            again = last is not None and result.checked_at - last.checked_at < PROBE_FAIL_TTL
            result.failures = failures if failures and again else failures + 1
        self._probes[uuid] = result
        # failures stay cached past the longest wait, so that a restart keeps their count
        await self._cache_set(
            f"probe_{uuid}", result.to_dict(), PROBE_OK_TTL if result.ok else 2 * SCAN_FAIL_MAX
        )
        return result

    def _passes_quality(self, station: dict[str, Any], probe: ProbeResult) -> bool:
        min_bitrate = int(self._cfg(CONF_MIN_BITRATE, 0))
        bitrate = probe.bitrate or station.get("bitrate") or 0
        if min_bitrate and bitrate and bitrate < min_bitrate:
            return False
        allowed = self._cfg(CONF_CODECS, list(CODECS)) or list(CODECS)
        codec = probe.codec or _codec(station.get("codec"))
        return not codec or codec in allowed or codec not in CODECS

    async def _verified(self, stations: list[dict[str, Any]], size: int) -> list[Radio]:
        """
        Keep the stations whose stream really plays, in the given order, up to size.

        Stations are probed in batches (remembered results are reused) until enough of
        them work or the candidates run out.
        """
        matcher = await self._get_matcher()
        candidates = self._dedupe(stations)[: max(size * 3, size + 30)]
        good: list[dict[str, Any]] = []
        batch = max(size, PROBE_PARALLEL)
        for start in range(0, len(candidates), batch):
            chunk = candidates[start : start + batch]
            probes = await asyncio.gather(*(self._probe(s) for s in chunk))
            good += [
                s for s, p in zip(chunk, probes, strict=True) if p.ok and self._passes_quality(s, p)
            ]
            if len(good) >= size:
                break
        return [self._parse_radio(s, matcher) for s in good[:size]]

    # ================================================================== ordering helpers

    @staticmethod
    def _dedupe(stations: list[dict[str, Any]]) -> list[dict[str, Any]]:
        seen: set[str] = set()
        out = []
        for station in stations:
            key = station.get("stationuuid")
            if key and key not in seen:
                seen.add(key)
                out.append(station)
        return out

    @staticmethod
    def _rank(
        stations: list[dict[str, Any]], matcher: ArtistMatcher, keep: bool = False
    ) -> list[dict[str, Any]]:
        """Put artist radios first (the user's artists before all), then by listens."""

        def key(s: dict[str, Any]) -> tuple[int, int]:
            artist = matcher.match(s["name"], s.get("tags"))
            tier = 0 if artist and matcher.in_library(artist) else 1 if artist else 2
            return (tier, 0 if keep else -(s.get("clickcount") or 0))

        return sorted(stations, key=key)

    # ================================================================== data sources

    async def _get_pool(self) -> list[dict[str, Any]]:
        """Return the rock and metal stations the views are built from, refreshed twice a day."""
        if self._pool is not None and time.time() - self._pool_time < POOL_TTL:
            return self._pool
        async with self._pool_lock:  # callers that arrive meanwhile wait for one load
            if self._pool is not None and time.time() - self._pool_time < POOL_TTL:
                return self._pool
            pool = await self._cache_get("pool")
            if pool is None:
                raw: list[dict[str, Any]] = []
                for tag in BASE_TAGS:
                    raw += await self._api_stations(
                        tag=tag, order="clickcount", reverse="true", limit=POOL_PER_TAG
                    )
                pool = await asyncio.to_thread(self._rock_metal_only, raw)
                await self._cache_set("pool", pool, POOL_TTL)
            pool = cast("list[dict[str, Any]]", pool)
            # the work over the whole pool runs in a thread, away from the event loop
            self._networks = await asyncio.to_thread(group_networks, pool)
            if self._matcher is not None:
                await asyncio.to_thread(self._matcher.warm, pool)
            self._pool, self._pool_time = pool, time.time()
            for station in pool:
                self._stations.setdefault(station["stationuuid"], station)
            return pool

    @classmethod
    def _rock_metal_only(cls, stations: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Return the stations once each, only those whose tags are rock or metal."""
        return [s for s in cls._dedupe(stations) if is_rock_metal(s.get("tags"))]

    async def _get_networks(self) -> dict[str, tuple[str, list[dict[str, Any]]]]:
        """Return the broadcaster networks of the pool, grouped when the pool loads."""
        await self._get_pool()
        return self._networks

    async def _get_matcher(self, force: bool = False) -> ArtistMatcher:
        """Artist recognizer with the user's library artists, refreshed every 6 hours."""
        if self._matcher and not force and time.time() - self._matcher_time < 6 * 3600:
            return self._matcher
        names: list[str] = []
        try:
            async for artist in self.mass.music.artists.iter_library_items():
                names.append(artist.name)
                if len(names) >= 2000:
                    break
        except MusicAssistantError as err:
            self.logger.debug("Library artists unavailable: %s", err)
        self._matcher = await asyncio.to_thread(self._build_matcher, names, self._pool or [])
        self._matcher_time = time.time()
        return self._matcher

    @staticmethod
    def _build_matcher(names: list[str], pool: list[dict[str, Any]]) -> ArtistMatcher:
        """Build the artist recognizer and match the pool with it (runs in a thread)."""
        matcher = ArtistMatcher(names)
        matcher.warm(pool)
        return matcher

    async def _station(self, uuid: str) -> dict[str, Any]:
        if station := self._stations.get(uuid):
            return station
        result = await self._get("/json/stations/byuuid", uuids=uuid)
        if not result:
            raise MediaNotFoundError(f"Station {uuid} not found")
        station = cast("dict[str, Any]", result[0])
        self._stations[uuid] = station
        return station

    async def _api_stations(self, **params: Any) -> list[dict[str, Any]]:
        params.setdefault("hidebroken", "true")
        try:
            stations: list[dict[str, Any]] = await self._get("/json/stations/search", **params)
        except MusicAssistantError as err:
            self.logger.warning("Station query %s failed: %s", params, err)
            return []
        for station in stations:
            self._stations.setdefault(station["stationuuid"], station)
        return stations

    # ================================================================== parsing

    def _parse_radio(self, station: dict[str, Any], matcher: ArtistMatcher) -> Radio:
        uuid = station["stationuuid"]
        probe = self._probes.get(uuid)
        codec = (probe.codec if probe else None) or _codec(station.get("codec"))
        bitrate = (probe.bitrate if probe else None) or station.get("bitrate") or None
        name = " ".join((station.get("name") or uuid).split())
        artist = matcher.match(name, station.get("tags"))
        if artist:
            name = f"{'⭐🤘' if matcher.in_library(artist) else '🤘'} {name}"
        radio = Radio(
            item_id=uuid,
            provider=self.instance_id,
            name=name,
            provider_mappings={
                ProviderMapping(
                    item_id=uuid,
                    provider_domain=self.domain,
                    provider_instance=self.instance_id,
                    audio_format=AudioFormat(content_type=_content_type(codec), bit_rate=bitrate),
                )
            },
        )
        meta = radio.metadata
        meta.popularity = station.get("clickcount")
        lines = []
        if artist:
            lines.append(f"Artist radio: {artist}")
        if probe and probe.ok:
            when = datetime.fromtimestamp(probe.checked_at).strftime("%H:%M")
            lines.append(f"✔ Stream verified at {when} ({probe.latency_ms or '?'} ms)")
            if probe.now_playing and time.time() - probe.checked_at < ON_AIR_FRESH:
                lines.append(f"On air: {probe.now_playing}")
        where = ", ".join(x for x in (station.get("state"), station.get("country")) if x)
        quality = " ".join(
            x for x in ((codec or "").upper(), f"{bitrate} kbps" if bitrate else "") if x
        )
        lines += [x for x in (where, station.get("language"), quality) if x]
        meta.description = "\n".join(lines) or None
        genres = sorted(SUBGENRES[g][0] for g in subgenres_of(station.get("tags")))
        meta.genres = set(genres) or {t.title() for t in list(split_tags(station.get("tags")))[:5]}
        if station.get("homepage"):
            meta.links = {MediaItemLink(type=LinkType.WEBSITE, url=station["homepage"])}
        if station.get("favicon"):
            meta.images = UniqueList(
                [
                    MediaItemImage(
                        type=ImageType.THUMB,
                        path=station["favicon"],
                        provider=self.instance_id,
                        remotely_accessible=True,
                    )
                ]
            )
        return radio

    # ================================================================== http & cache

    async def _cache_get(self, key: str) -> Any:
        return await self.mass.cache.get(key, provider=self.instance_id)

    async def _cache_set(self, key: str, value: Any, expiration: int) -> None:
        await self.mass.cache.set(key, value, expiration=expiration, provider=self.instance_id)

    async def _discover_servers(self) -> list[str]:
        """Return the API mirrors in random order, as radio-browser.info asks clients to."""
        servers: list[str] = []
        try:
            async with self.mass.http_session.get(
                DISCOVERY_URL, headers={"User-Agent": MASS_USER_AGENT}, timeout=API_TIMEOUT
            ) as resp:
                resp.raise_for_status()
                servers = list(dict.fromkeys(s["name"] for s in await resp.json()))
        except (aiohttp.ClientError, TimeoutError, ValueError, KeyError) as err:
            self.logger.debug("Mirror discovery failed, using the fallback list: %s", err)
        if not servers:
            servers = list(FALLBACK_SERVERS)
        random.shuffle(servers)
        return servers

    async def _get(self, endpoint: str, **params: Any) -> Any:
        """GET from the API, moving to the next mirror when one is unreachable."""
        last_err: Exception | None = None
        for _ in range(min(len(self._servers), 3)):
            server = self._servers[0]
            try:
                return await self._get_from(server, endpoint, params)
            except (aiohttp.ClientError, TimeoutError, ValueError) as err:
                last_err = err
                self.logger.debug("Mirror %s failed (%s), trying the next one", server, err)
                self._servers.append(self._servers.pop(0))
        raise ProviderUnavailableError(f"radio-browser.info unreachable: {last_err}")

    @throttle_with_retries
    async def _get_from(self, server: str, endpoint: str, params: dict[str, Any]) -> Any:
        """GET from one mirror through the throttler, which waits out a 429 or a 503."""
        async with self.mass.http_session.get(
            f"https://{server}{endpoint}",
            params={k: str(v) for k, v in params.items()},
            headers={"User-Agent": MASS_USER_AGENT},
            timeout=API_TIMEOUT,
        ) as resp:
            if resp.status == 404:
                raise MediaNotFoundError(f"Not found: {endpoint}")
            if resp.status == 429:
                wait = parse_retry_after(resp.headers.get("Retry-After"))
                raise RateLimited("radio-browser.info asks to slow down", backoff_time=wait)
            if resp.status in (502, 503, 504):
                raise ResourceTemporarilyUnavailable(f"radio-browser.info answered {resp.status}")
            resp.raise_for_status()
            return await resp.json(content_type=None)
