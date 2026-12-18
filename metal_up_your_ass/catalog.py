"""The rock and metal knowledge of Metal Up Your Ass: subgenres, moods, artists."""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache
from typing import Any, Final

# words that make a radio-browser.info tag count as rock or metal
ROCK_METAL_WORDS: Final = (
    "rock", "metal", "punk", "grunge", "hardcore", "core", "thrash", "doom", "stoner",
    "sludge", "grind", "shoegaze", "emo", "glam", "djent",
)  # fmt: skip

# the tags the whole catalog is built from: one query per tag, merged
BASE_TAGS: Final = ("rock", "metal", "punk", "grunge", "hardcore")

# subgenre folders: id -> (display name, tags that select it)
SUBGENRES: Final[dict[str, tuple[str, tuple[str, ...]]]] = {
    "classic_rock": ("Classic Rock", ("classic rock", "70s rock", "60s rock")),
    "hard_rock": ("Hard Rock", ("hard rock",)),
    "glam": ("Glam & Hair Metal", ("glam metal", "hair metal", "glam rock", "80s rock")),
    "heavy": ("Heavy Metal / NWOBHM", ("heavy metal", "nwobhm")),
    "thrash": ("Thrash & Speed", ("thrash metal", "thrash", "speed metal")),
    "death": ("Death Metal", ("death metal", "melodic death metal", "brutal death metal")),
    "black": ("Black Metal", ("black metal", "atmospheric black metal")),
    "doom": ("Doom, Stoner & Sludge", ("doom metal", "stoner rock", "stoner", "sludge", "stoner metal")),
    "power": ("Power & Symphonic", ("power metal", "symphonic metal")),
    "prog": ("Progressive Rock & Metal", ("progressive rock", "progressive metal", "prog rock", "prog")),
    "metalcore": ("Metalcore & Deathcore", ("metalcore", "deathcore", "post-hardcore")),
    "nu_metal": ("Nu Metal & Alt Metal", ("nu metal", "alternative metal", "nu-metal")),
    "industrial": ("Industrial", ("industrial metal", "industrial rock", "industrial")),
    "folk": ("Folk, Viking & Pagan", ("folk metal", "viking metal", "pagan metal")),
    "gothic": ("Gothic", ("gothic metal", "gothic rock", "gothic")),
    "alternative": ("Alternative & Grunge", ("alternative rock", "grunge", "alternative")),
    "punk": ("Punk & Hardcore", ("punk", "punk rock", "hardcore", "hardcore punk")),
    "blues_rock": ("Blues & Southern Rock", ("blues rock", "southern rock")),
    "indie": ("Indie Rock", ("indie rock",)),
    "grind": ("Grindcore & Extreme", ("grindcore", "grind", "extreme metal")),
}  # fmt: skip

_SUBGENRE_TAGS: Final = {sid: frozenset(tags) for sid, (_, tags) in SUBGENRES.items()}

# moods: id -> subgenre ids (the names are texts of strings.json: media.folder.mood_<id>)
MOODS: Final[dict[str, tuple[str, ...]]] = {
    "fired_up": ("thrash", "power", "hard_rock", "punk"),
    "rage": ("death", "black", "metalcore", "grind"),
    "epic": ("power", "folk", "prog"),
    "dark": ("doom", "gothic", "black", "industrial"),
    "nostalgia": ("classic_rock", "glam", "heavy"),
    "chill": ("classic_rock", "blues_rock", "prog", "indie"),
    "workout": ("nu_metal", "metalcore", "thrash", "industrial"),
}

# time of day: (start hour, mood id); the title is a text of strings.json: slot_<mood id>
TIME_SLOTS: Final = (
    (2, "chill"),
    (6, "nostalgia"),
    (9, "fired_up"),
    (13, "epic"),
    (18, "workout"),
    (22, "dark"),
)

# artists whose name in a station name or tag marks it as that artist's radio
ARTISTS: Final = (
    "AC/DC", "Accept", "Aerosmith", "Alice Cooper", "Alice in Chains", "Amon Amarth", "Anthrax",
    "Arch Enemy", "Avenged Sevenfold", "Behemoth", "Black Sabbath", "Blind Guardian",
    "Bon Jovi", "Bring Me the Horizon", "Bruce Springsteen", "Bullet for My Valentine",
    "Cannibal Corpse", "Children of Bodom", "Deep Purple", "Def Leppard", "Deftones",
    "Dimmu Borgir", "Dio", "Disturbed", "Dream Theater", "Edguy", "Europe", "Evanescence",
    "Exodus", "Foo Fighters", "Ghost", "Gojira", "Green Day", "Guns N' Roses", "Helloween",
    "Iron Maiden", "Judas Priest", "Kiss", "Korn", "Lamb of God", "Led Zeppelin",
    "Limp Bizkit", "Linkin Park", "Lynyrd Skynyrd", "Machine Head", "Manowar",
    "Marilyn Manson", "Mastodon", "Megadeth", "Metallica", "Motley Crue", "Motorhead",
    "Muse", "Nickelback", "Nightwish", "Nirvana", "Opeth", "Ozzy Osbourne", "Pantera",
    "Papa Roach", "Pearl Jam", "Pink Floyd", "Queen", "Queens of the Stone Age",
    "Rage Against the Machine", "Rainbow", "Rammstein", "Red Hot Chili Peppers", "Rush",
    "Sabaton", "Saxon", "Scorpions", "Sepultura", "Skid Row", "Slayer", "Slipknot",
    "Soundgarden", "Stone Sour", "System of a Down", "Testament", "The Rolling Stones",
    "The Who", "Thin Lizzy", "Tool", "Trivium", "Twisted Sister", "U2", "Van Halen",
    "Volbeat", "W.A.S.P.", "Whitesnake", "Within Temptation", "ZZ Top", "Vasco Rossi",
    "Litfiba", "Ligabue", "Elvis Presley",
)  # fmt: skip

# artist names too generic to find inside a station name on their own
_AMBIGUOUS: Final = {"dio", "kiss", "europe", "ghost", "tool", "muse", "queen", "rush", "rainbow"}


@lru_cache(maxsize=16384)
def normalize(text: str) -> str:
    """Lowercase, strip accents and punctuation: 'Mötley Crüe!' -> 'motley crue'."""
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    text = text.replace("&", " and ").replace("/", "").replace("'", "").replace(".", "")
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


_ROCK_METAL_RE: Final = re.compile(
    r"\b(rock|rocks|metal|metals|punk|grunge|thrash|doom|stoner|sludge|grind|grindcore|"
    r"shoegaze|emo|glam|djent|nwobhm|\w*core|j-?rock|k-?rock|krautrock|hard\s?rock)\b"
)


def is_rock_metal(tags: str | None) -> bool:
    """
    Return whether a station's comma separated tags make it a rock or metal station.

    One 'christmas rock' among fifty Christmas tags does not, nor does 'rocksteady':
    at least a quarter of the tags must be rock or metal, or three of them.
    """
    tag_list = [t for t in split_tags(tags) if t]
    if not tag_list:
        return False
    hits = sum(1 for t in tag_list if _ROCK_METAL_RE.search(t))
    return hits >= 3 or (hits >= 1 and hits / len(tag_list) >= 0.25)


@lru_cache(maxsize=16384)
def split_tags(tags: str | None) -> frozenset[str]:
    """Return a station's tags as a set of lowercase strings."""
    return frozenset(t.strip().lower() for t in (tags or "").split(",") if t.strip())


@lru_cache(maxsize=16384)
def subgenres_of(tags: str | None) -> frozenset[str]:
    """Return the subgenre ids whose tags a station carries."""
    station_tags = split_tags(tags)
    return frozenset(sid for sid, sub_tags in _SUBGENRE_TAGS.items() if station_tags & sub_tags)


# stations whose artist a matcher remembers; the pool holds a few thousand
MATCH_MEMO_SIZE: Final = 20000


class ArtistMatcher:
    """Recognize the radio of one artist from a station's name and tags."""

    def __init__(self, extra_artists: list[str] | None = None) -> None:
        """Build the matcher from the built-in artists plus the user's library artists."""
        names: dict[str, str] = {}
        for artist in [*ARTISTS, *(extra_artists or [])]:
            key = normalize(artist)
            if len(key) >= 3:
                names.setdefault(key, artist)
        self.library = {normalize(a) for a in extra_artists or []}
        self._names = names
        # longest names first, so 'iron maiden' wins over 'maiden'
        self._order = {key: i for i, key in enumerate(sorted(names, key=len, reverse=True))}
        self._max_words = max((key.count(" ") + 1 for key in names), default=0)
        self._memo: dict[tuple[str, str | None], str | None] = {}

    def match(self, station_name: str, tags: str | None) -> str | None:
        """Return the artist this station is dedicated to, or None."""
        memo_key = (station_name, tags)
        if memo_key in self._memo:
            return self._memo[memo_key]
        result = self._match(station_name, tags)
        if len(self._memo) < MATCH_MEMO_SIZE:
            self._memo[memo_key] = result
        return result

    def warm(self, stations: list[dict[str, Any]]) -> None:
        """Match every station once, so later lookups are only a dictionary read."""
        for station in stations:
            self.match(station.get("name") or "", station.get("tags"))

    def _match(self, station_name: str, tags: str | None) -> str | None:
        # normalized names are words joined by single spaces: an artist is in the name when
        # a run of its words is, so a lookup per run replaces a scan of every artist
        words = normalize(station_name).split()
        name = f" {' '.join(words)} "
        found = {
            key
            for start in range(len(words))
            for end in range(start + 1, min(len(words), start + self._max_words) + 1)
            if (key := " ".join(words[start:end])) in self._names
        }
        for key in sorted(found, key=self._order.__getitem__):
            if key in _AMBIGUOUS and not self._clearly_artist(key, name, tags):
                continue
            return self._names[key]
        # no artist in the name: trust the tags only when they name exactly one artist
        tag_hits = {
            key
            for t in split_tags(tags)
            if (key := normalize(t)) in self._names and key not in _AMBIGUOUS
        }
        if len(tag_hits) == 1:
            return self._names[tag_hits.pop()]
        return None

    @staticmethod
    def _clearly_artist(key: str, name: str, tags: str | None) -> bool:
        """'Queen Radio' is an artist radio; 'Kiss FM 92.5' and 'Europe 2' are not."""
        if not is_rock_metal(tags):
            return False
        if re.search(rf"\b{key}\s+(fm\b|\d)", name):
            return False
        return bool(re.search(r"\b(radio|channel|tribute|only|exclusively|best of)\b", name))

    def artist_of(self, song_artist: str) -> str | None:
        """Return the known artist behind the artist part of a song title, if any."""
        for part in re.split(
            r"\s*(?:,|&|\bfeat\.?|\bft\.?|\bwith\b|\bvs\.?|\bx\b)\s*",
            song_artist,
            flags=re.IGNORECASE,
        ):
            if (key := normalize(part)) in self._names:
                return self._names[key]
        return None

    def in_library(self, artist: str | None) -> bool:
        """Return whether the artist is in the user's Music Assistant library."""
        return artist is not None and normalize(artist) in self.library


def mood_for_hour(hour: int) -> str:
    """Return the mood id for an hour of the day."""
    current = TIME_SLOTS[-1][1]  # before the first slot: still the night of the day before
    for start, mood in TIME_SLOTS:
        if hour >= start:
            current = mood
    return current


# ---------------------------------------------------------------- networks

_NAME_SPLIT: Final = re.compile(r"\s*[-–—|:•»/]\s*|!\s+")
_NETWORK_NOISE: Final = re.compile(r"^(www\.|stream\.|listen\.|player\.|radio\.)")


# sites that host many unrelated stations: a shared domain there is no network
HOSTING_DOMAINS: Final = {
    "laut.fm", "zeno.fm", "iheart.com", "blogspot.com", "facebook.com", "instagram.com",
    "twitter.com", "x.com", "wordpress.com", "novawap.com", "radio.net", "tunein.com",
    "streema.com", "mixlr.com", "shoutcast.com", "live365.com", "onlineradiobox.com",
    "youtube.com", "google.com", "radio.garden", "myradiostream.com", "caster.fm",
    "listen2myradio.com", "radionomy.com", "airtime.pro", "wixsite.com", "weebly.com",
    "linktr.ee", "radioking.com", "streamtheworld.com", "radio.co", "github.io",
    "youradio.com", "radio-browser.info", "tumblr.com", "jimdo.com",
}  # fmt: skip


def _domain(url: str | None) -> str | None:
    if not url:
        return None
    host = re.sub(r"^[a-z]+://", "", url.strip().lower()).split("/")[0].split(":")[0]
    host = _NETWORK_NOISE.sub("", host)
    parts = host.split(".")
    if len(parts) < 2:
        return None
    # keep 'co.uk'-style suffixes together
    if len(parts) >= 3 and len(parts[-2]) <= 3 and len(parts[-1]) == 2:
        domain = ".".join(parts[-3:])
    else:
        domain = ".".join(parts[-2:])
    return None if domain in HOSTING_DOMAINS else domain


def name_prefix(name: str) -> str | None:
    """Return the brand part of a station name: 'RADIO BOB! Metallica' -> 'RADIO BOB!'."""
    clean = name.strip(" -_+*.~#")
    match = _NAME_SPLIT.search(clean)
    if match and match.start() >= 3:
        prefix = clean[: match.start()]
        if "!" in match.group(0):
            prefix += "!"
        return prefix.strip()
    return None


def group_networks(
    stations: list[dict[str, Any]], min_channels: int = 3
) -> dict[str, tuple[str, list[dict[str, Any]]]]:
    """
    Group the channels of one broadcaster: RADIO BOB!, ROCK ANTENNE, 181.fm...

    Stations are grouped by the domain of their homepage; stations without one join by
    the brand prefix of their name. Returns {network id: (display name, stations)}.
    """
    by_key: dict[str, list[dict[str, Any]]] = {}
    for station in stations:
        key = _domain(station.get("homepage"))
        if not key and (prefix := name_prefix(station.get("name") or "")):
            key = "name:" + normalize(prefix)
        if key:
            by_key.setdefault(key, []).append(station)
    # merge name groups into the domain group with the same brand
    for key in [k for k in by_key if k.startswith("name:")]:
        brand = key[5:].replace(" ", "")
        for other, members in by_key.items():
            if (
                not other.startswith("name:")
                and brand
                and brand in other.replace(".", "").replace("-", "")
            ):
                members.extend(by_key[key])
                break
        else:
            continue
        del by_key[key]
    networks: dict[str, tuple[str, list[dict[str, Any]]]] = {}
    used_names: set[str] = set()
    for key, members in sorted(by_key.items(), key=lambda kv: -len(kv[1])):
        unique = list({s["stationuuid"]: s for s in members}.values())
        if len(unique) < min_channels:
            continue
        name = _network_name(key, unique)
        if name.lower() in used_names and not key.startswith("name:"):
            name = f"{name} ({key})"  # two broadcasters with the same brand word
        used_names.add(name.lower())
        networks[normalize(key).replace(" ", "_")] = (name, unique)
    return networks


def _network_name(key: str, members: list[dict[str, Any]]) -> str:
    """Name a network after the words most of its channel names start with."""
    names = [" ".join((s.get("name") or "").strip(" -_+*.~#").split()) for s in members]
    for length, share in ((4, 0.3), (3, 0.3), (2, 0.3), (1, 0.5)):
        counts: dict[str, int] = {}
        shown: dict[str, str] = {}
        for name in names:
            words = name.split()
            if len(words) > length:  # a channel name has more than the brand alone
                lead = re.split(r"\s[-–|:]\s?", " ".join(words[:length]))[0].rstrip(" -|:")
                norm = normalize(lead)
                counts[norm] = counts.get(norm, 0) + 1
                shown.setdefault(norm, lead)
        if counts:
            best = max(counts, key=lambda k: counts[k])
            if counts[best] >= max(2, share * len(names)) and len(best) >= 3:
                return shown[best]
    return key.removeprefix("name:")
