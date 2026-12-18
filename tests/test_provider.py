"""Tests of the provider, loaded by a real server."""

import asyncio

from music_assistant_models.enums import MediaType, ProviderTier
from music_assistant_models.media_items import BrowseFolder, Radio

from music_assistant.mass import MusicAssistant
from music_assistant.models.music_provider import MusicProvider
from tests import DOMAIN

# the longest the provider may hold the event loop at once, in seconds
MAX_LOOP_HOLD = 0.2


async def test_provider_loads(mass: MusicAssistant) -> None:
    """The server loads the provider from this repository as a community provider."""
    assert mass.get_provider_manifest(DOMAIN).tier == ProviderTier.COMMUNITY


async def test_browse_search_and_stream(mass: MusicAssistant) -> None:
    """An added provider lists its folders, finds a verified station and gives its stream."""
    step = await mass.config.setup_provider(DOMAIN)
    assert step.result is not None
    provider = mass.get_provider(step.result["instance_id"])
    assert isinstance(provider, MusicProvider)

    root = await provider.browse(f"{provider.instance_id}://")
    ids = {item.item_id for item in root if isinstance(item, BrowseFolder)}
    assert {"artists", "networks", "subgenres", "moods"} <= ids

    result = await provider.search("metal", [MediaType.RADIO], limit=5)
    assert result.radio, "no verified metal station found"
    radio = result.radio[0]
    assert isinstance(radio, Radio)

    details = await provider.get_stream_details(radio.item_id, MediaType.RADIO)
    assert isinstance(details.path, str)
    assert details.path.startswith("http")


async def test_artist_radios_and_networks(mass: MusicAssistant) -> None:
    """Artist radios are marked, and networks are grouped in folders of their channels."""
    step = await mass.config.setup_provider(DOMAIN)
    assert step.result is not None
    provider = mass.get_provider(step.result["instance_id"])
    assert isinstance(provider, MusicProvider)
    base = f"{provider.instance_id}://"

    artists = await provider.browse(f"{base}artists")
    assert artists, "no verified artist radio"
    assert all(item.name.startswith(("🤘", "⭐🤘")) for item in artists)

    networks = await provider.browse(f"{base}networks")
    assert networks, "no network with a working channel"
    first = networks[0]
    assert isinstance(first, BrowseFolder)
    assert first.translation_key == "network"
    channels = await provider.browse(first.path)
    assert len(channels) >= 2


async def test_event_loop_stays_free(mass: MusicAssistant) -> None:
    """Opening the heaviest lists never holds the event loop long enough to stutter playback."""
    step = await mass.config.setup_provider(DOMAIN)
    assert step.result is not None
    provider = mass.get_provider(step.result["instance_id"])
    assert isinstance(provider, MusicProvider)
    base = f"{provider.instance_id}://"

    loop = asyncio.get_running_loop()
    worst = 0.0
    running = True

    async def heartbeat() -> None:
        nonlocal worst
        while running:
            before = loop.time()
            await asyncio.sleep(0.005)
            worst = max(worst, loop.time() - before - 0.005)

    beat = asyncio.create_task(heartbeat())
    try:
        for path in ("artists", "networks", "moods/dark", "most_played", "subgenres/thrash"):
            await provider.browse(base + path)
        result = await provider.search("iron maiden", [MediaType.RADIO], limit=5)
        assert result.radio, "no verified Iron Maiden station found"
        details = await provider.get_stream_details(result.radio[0].item_id, MediaType.RADIO)
        await provider.on_stream_started(details)  # remembers the station for 'similar'
        assert await provider.browse(f"{base}similar")
    finally:
        running = False
        await beat
    assert worst < MAX_LOOP_HOLD, f"the event loop was held for {worst * 1000:.0f} ms"
