"""
Check that a radio stream really plays audio, before it is shown or played.

A probe opens the stream, reads its first few kilobytes and decides from the HTTP/ICY
headers, the playlist format and the audio bytes themselves whether a player will get
sound. Playlists (M3U, PLS) are followed to the audio URL inside them; HLS playlists are
followed to their first segment. Only aiohttp and the standard library are used, so the
module runs on its own as well (see the __main__ block at the end).
"""

from __future__ import annotations

import asyncio
import re
import ssl
import time
from dataclasses import asdict, dataclass
from typing import Any
from urllib.parse import urljoin, urlsplit

import aiohttp

PROBE_TIMEOUT = 7.0  # seconds for one whole probe, playlists included
MIN_AUDIO_BYTES = 2048  # bytes of audio that must arrive for a stream to count as alive
READ_BYTES = 16384
MAX_DEPTH = 3  # playlist inside playlist inside playlist
MAX_METAINT = 65536  # read past at most this much audio to reach the first title

AUDIO_CTYPES = {
    "audio/mpeg": "mp3",
    "audio/mp3": "mp3",
    "audio/mpeg3": "mp3",
    "audio/aac": "aac",
    "audio/aacp": "aac",
    "audio/x-aac": "aac",
    "audio/mp4": "aac",
    "audio/ogg": "ogg",
    "application/ogg": "ogg",
    "audio/opus": "opus",
    "audio/flac": "flac",
    "audio/x-flac": "flac",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "video/mp2t": "aac",
}
HLS_CTYPES = ("application/vnd.apple.mpegurl", "application/x-mpegurl", "audio/mpegurl")
PLAYLIST_CTYPES = ("audio/x-mpegurl", "audio/x-scpls", "application/pls+xml", "audio/scpls")
URL_RE = re.compile(r"^(https?://\S+)", re.IGNORECASE | re.MULTILINE)
PLS_RE = re.compile(r"^File\d+\s*=\s*(\S+)", re.IGNORECASE | re.MULTILINE)


@dataclass
class ProbeResult:
    """Outcome of one probe."""

    ok: bool
    reason: str  # why it failed, or what kind of stream it is
    url: str  # the URL a player should open: the audio URL found behind any playlist
    codec: str | None = None  # mp3, aac, ogg, opus, flac... as seen in the stream
    bitrate: int | None = None  # kbps, from the icy-br header when the server sends one
    is_hls: bool = False
    latency_ms: int | None = None  # time to the first audio bytes
    now_playing: str | None = None  # ICY StreamTitle heard during the probe
    checked_at: float = 0.0
    failures: int = 0  # failed probes in a row, counted by the provider

    def to_dict(self) -> dict[str, Any]:
        """Serialize for the cache."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ProbeResult:
        """Deserialize from the cache."""
        return cls(**data)


def sniff_codec(data: bytes) -> str | None:
    """Recognize an audio format from its first bytes."""
    if data.startswith(b"ID3"):
        return "mp3"
    if data.startswith(b"OggS"):
        if b"OpusHead" in data[:256]:
            return "opus"
        return "flac" if b"\x7fFLAC" in data[:256] else "ogg"
    if data.startswith(b"fLaC"):
        return "flac"
    if data.startswith(b"RIFF"):
        return "wav"
    if len(data) > 188 * 2 and data[0] == 0x47 and data[188] == 0x47:
        return "aac"  # MPEG-TS, the usual HLS container for audio
    # look for a frame sync anywhere in the first kilobytes: streams join mid-frame
    for i in range(min(len(data) - 1, 4096)):
        if data[i] == 0xFF and (data[i + 1] & 0xF0) == 0xF0:
            layer = (data[i + 1] >> 1) & 0x03
            return "aac" if layer == 0 else "mp3"
        if data[i] == 0xFF and (data[i + 1] & 0xE0) == 0xE0:
            return "mp3"
    return None


def _int(value: str | None) -> int | None:
    try:
        return int(value) if value else None
    except ValueError:
        return None


_JUNK_TITLES = re.compile(
    r"^(unknown|n/?a|-+|\s*|live|on air|.*\b(advert|commercial|jingle|spot|werbung|pubblicit)\w*.*)$",
    re.IGNORECASE,
)


def parse_stream_title(meta: bytes) -> str | None:
    """Return the song in an ICY metadata block (StreamTitle='Artist - Song';)."""
    match = re.search(rb"StreamTitle='(.*?)';", meta.rstrip(b"\0"), re.DOTALL)
    if not match:
        return None
    try:
        title = match.group(1).decode("utf-8")
    except UnicodeDecodeError:
        title = match.group(1).decode("latin-1", "replace")
    title = " ".join(title.split())
    return None if _JUNK_TITLES.match(title) else title


def _bitrate(headers: Any) -> int | None:
    if value := headers.get("icy-br"):
        match = re.search(r"(\d{2,4})", value)
    else:
        match = re.search(r"(?:ice-)?bitrate=(\d{2,4})", headers.get("ice-audio-info", ""))
    return int(match.group(1)) if match else None


def _is_html(ctype: str, data: bytes) -> bool:
    head = data[:512].lstrip().lower()
    return "text/html" in ctype or head.startswith((b"<!doctype html", b"<html"))


async def _read(resp: aiohttp.ClientResponse, wanted: int) -> bytes:
    buf = b""
    while len(buf) < wanted:
        chunk = await resp.content.read(wanted - len(buf))
        if not chunk:
            break
        buf += chunk
    return buf


async def _probe_raw_icy(url: str, user_agent: str) -> ProbeResult | None:
    """
    Probe an old SHOUTcast server that answers 'ICY 200 OK' instead of HTTP.

    HTTP clients reject that status line, so speak to the server over a plain socket.
    """
    parts = urlsplit(url)
    host = parts.hostname
    if not host:
        return None
    secure = parts.scheme == "https"
    port = parts.port or (443 if secure else 80)
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    start = time.monotonic()
    reader, writer = await asyncio.open_connection(
        host, port, ssl=ssl.create_default_context() if secure else None
    )
    try:
        writer.write(
            f"GET {path} HTTP/1.0\r\nHost: {host}\r\nUser-Agent: {user_agent}\r\n"
            "Icy-MetaData: 0\r\nConnection: close\r\n\r\n".encode()
        )
        await writer.drain()
        data = b""
        while len(data) < READ_BYTES:
            chunk = await reader.read(READ_BYTES - len(data))
            if not chunk:
                break
            data += chunk
    finally:
        writer.close()
    if not data.startswith(b"ICY 200"):
        return None
    head, _, body = data.partition(b"\r\n\r\n")
    headers = {}
    for line in head.decode("latin-1").split("\r\n")[1:]:
        key, _, value = line.partition(":")
        headers[key.strip().lower()] = value.strip()
    if len(body) < MIN_AUDIO_BYTES:
        return ProbeResult(False, "ICY server sent no audio", url)
    return ProbeResult(
        True,
        "icy",
        url,
        codec=AUDIO_CTYPES.get(headers.get("content-type", "").split(";")[0]) or sniff_codec(body),
        bitrate=_bitrate(headers),
        latency_ms=int((time.monotonic() - start) * 1000),
    )


async def _probe(
    session: aiohttp.ClientSession, url: str, user_agent: str, depth: int, hls: bool
) -> ProbeResult:
    if depth > MAX_DEPTH:
        return ProbeResult(False, "too many nested playlists", url)
    if not url.lower().startswith(("http://", "https://")):
        return ProbeResult(False, "not an http(s) URL", url)
    start = time.monotonic()
    headers = {"User-Agent": user_agent, "Icy-MetaData": "1", "Accept": "*/*"}
    try:
        async with session.get(url, headers=headers, allow_redirects=True) as resp:
            if resp.status >= 400:
                return ProbeResult(False, f"HTTP {resp.status}", url)
            ctype = resp.headers.get("Content-Type", "").split(";")[0].strip().lower()
            data = await _read(resp, READ_BYTES)
            now_playing = None
            min_audio = MIN_AUDIO_BYTES
            metaint = _int(resp.headers.get("icy-metaint"))
            if metaint and metaint <= MAX_METAINT:
                # audio comes in blocks of metaint bytes, each followed by a title block
                if len(data) < metaint + 1:
                    data += await _read(resp, metaint + 1 - len(data))
                if len(data) > metaint:
                    meta_len = data[metaint] * 16
                    meta = data[metaint + 1 : metaint + 1 + meta_len]
                    if len(meta) < meta_len:
                        meta += await _read(resp, meta_len - len(meta))
                    now_playing = parse_stream_title(meta)
                    data = data[:metaint]
                    min_audio = min(MIN_AUDIO_BYTES, metaint)
            final_url = str(resp.url)
            latency = int((time.monotonic() - start) * 1000)
            resp_headers = resp.headers
    except aiohttp.ClientResponseError as err:
        # 'ICY 200 OK' is no HTTP status line: aiohttp refuses it
        if "ICY" in str(err) or err.status == 400:
            raw = await _probe_raw_icy(url, user_agent)
            if raw:
                return raw
        return ProbeResult(False, f"bad response: {err.message}", url)

    if _is_html(ctype, data):
        return ProbeResult(False, "a web page, not a stream", url)

    text_head = data[:2048].lstrip(b"\xef\xbb\xbf").lstrip()
    is_m3u = text_head.startswith(b"#EXTM3U")
    looks_hls = (is_m3u and b"#EXT-X-" in data) or (
        ctype in HLS_CTYPES and not text_head.startswith((b"[playlist]", b"http"))
    )

    # HLS: follow the master playlist to a media playlist, then to its first segment
    if looks_hls or (hls and is_m3u):
        lines = [ln.strip() for ln in data.decode("utf-8", "replace").splitlines()]
        uris = [ln for ln in lines if ln and not ln.startswith("#")]
        if not uris:
            return ProbeResult(False, "empty HLS playlist", url)
        target = urljoin(final_url, uris[0])
        if any(ln.startswith("#EXT-X-STREAM-INF") for ln in lines):
            inner = await _probe(session, target, user_agent, depth + 1, hls=True)
            inner.url = final_url  # players open the master playlist, not one variant
            return inner
        # media playlist: the first segment must hold audio
        segment = await _probe_segment(session, target, user_agent)
        if segment is None:
            return ProbeResult(False, "HLS segment unreachable", url, is_hls=True)
        return ProbeResult(True, "hls", final_url, codec=segment, is_hls=True, latency_ms=latency)

    # plain playlists: open the first stream inside that works
    if is_m3u or ctype in PLAYLIST_CTYPES or text_head.lower().startswith(b"[playlist]"):
        body = data.decode("utf-8", "replace")
        inner_urls = PLS_RE.findall(body) or URL_RE.findall(body)
        for inner_url in inner_urls[:3]:
            result = await _probe(
                session, urljoin(final_url, inner_url), user_agent, depth + 1, hls
            )
            if result.ok:
                return result
        return ProbeResult(False, "no working stream in playlist", url)

    # a bare list of URLs sent as text/plain
    text_url = URL_RE.match(data.decode("utf-8", "replace").strip())
    if ctype.startswith("text/") and text_url:
        inner_url = text_url.group(1)
        return await _probe(session, inner_url, user_agent, depth + 1, hls)

    codec = AUDIO_CTYPES.get(ctype) or sniff_codec(data)
    if codec == "ogg":  # Ogg is a container: look inside for Opus or FLAC
        codec = sniff_codec(data) or codec
    has_icy = any(k.lower().startswith("icy-") for k in resp_headers)
    if len(data) < min_audio:
        return ProbeResult(False, "stream ended before any audio", url)
    if not codec and not has_icy:
        return ProbeResult(False, f"not audio ({ctype or 'no content type'})", url)
    return ProbeResult(
        True,
        "icy" if has_icy else "http",
        final_url,
        codec=codec,
        bitrate=_bitrate(resp_headers),
        latency_ms=latency,
        now_playing=now_playing,
    )


async def _probe_segment(session: aiohttp.ClientSession, url: str, user_agent: str) -> str | None:
    """Return the codec of an HLS segment, or None when it is unreachable or empty."""
    async with session.get(url, headers={"User-Agent": user_agent}) as resp:
        if resp.status >= 400:
            return None
        data = await _read(resp, 4096)
        if len(data) < 512:
            return None
        ctype = resp.headers.get("Content-Type", "").split(";")[0].strip().lower()
        return AUDIO_CTYPES.get(ctype) or sniff_codec(data) or "aac"


async def probe_stream(
    session: aiohttp.ClientSession,
    url: str,
    user_agent: str,
    timeout: float = PROBE_TIMEOUT,
    hls: bool = False,
) -> ProbeResult:
    """
    Check that the stream at url delivers audio.

    :param session: The HTTP session to use.
    :param url: The stream, playlist or HLS URL.
    :param user_agent: User agent to send: some servers refuse unknown clients.
    :param timeout: Seconds the whole probe may take.
    :param hls: True when the directory says the station streams HLS.
    """
    try:
        async with asyncio.timeout(timeout):
            result = await _probe(session, url, user_agent, 0, hls)
    except TimeoutError:
        result = ProbeResult(False, "timeout", url)
    except (aiohttp.ClientError, OSError, ssl.SSLError, UnicodeError, ValueError) as err:
        result = ProbeResult(False, f"{type(err).__name__}: {err}"[:200], url)
    result.checked_at = time.time()
    return result


if __name__ == "__main__":
    import sys

    async def _main(urls: list[str]) -> None:
        async with aiohttp.ClientSession() as session:
            results = await asyncio.gather(
                *(probe_stream(session, u, "WorldRadio-probe/1.0") for u in urls)
            )
            for r in results:
                mark = "OK  " if r.ok else "FAIL"
                print(
                    f"{mark} {r.reason:<14} {r.codec or '-':<5} {r.bitrate or '-':>4} "
                    f"{r.latency_ms or '-':>5}ms  {(r.now_playing or '')[:45]:<45} {r.url[:60]}"
                )

    asyncio.run(_main(sys.argv[1:]))
