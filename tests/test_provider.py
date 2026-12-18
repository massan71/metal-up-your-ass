"""Tests of the provider, loaded by a real server."""

from music_assistant_models.enums import MediaType, ProviderTier
from music_assistant_models.media_items import BrowseFolder, Radio

from music_assistant.mass import MusicAssistant
from music_assistant.models.music_provider import MusicProvider
from tests import DOMAIN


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
