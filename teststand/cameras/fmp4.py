"""Read a fragmented MP4 stream (FFmpeg -c copy -f mp4 -movflags frag_keyframe+empty_moov).

The camera's own H.264/H.265 video is passed to the browser unchanged; the
browser decodes it on the graphics card (Media Source Extensions). Python only
cuts the byte stream into boxes:

  init      ftyp + moov            (sent once to every viewer)
  fragment  moof + mdat            (a short piece of video)
"""
from __future__ import annotations

import struct


def read_box(stream) -> tuple[str, bytes] | None:
    """Return (type, whole box bytes) or None at end of stream."""
    head = _read_exact(stream, 8)
    if head is None:
        return None
    size, kind = struct.unpack(">I4s", head)
    extra = b""
    if size == 1:
        extra = _read_exact(stream, 8)
        if extra is None:
            return None
        size = struct.unpack(">Q", extra)[0]
        body_len = size - 16
    elif size == 0:
        raise ValueError("box to end of stream is not supported")
    else:
        body_len = size - 8
    body = _read_exact(stream, body_len) if body_len > 0 else b""
    if body is None:
        return None
    return kind.decode("latin-1"), head + extra + body


def _read_exact(stream, n: int) -> bytes | None:
    parts, got = [], 0
    while got < n:
        chunk = stream.read(n - got)
        if not chunk:
            return None
        parts.append(chunk)
        got += len(chunk)
    return b"".join(parts)


def _children(data: bytes, start: int, end: int):
    i = start
    while i + 8 <= end:
        size, kind = struct.unpack(">I4s", data[i:i + 8])
        hdr = 8
        if size == 1:
            size = struct.unpack(">Q", data[i + 8:i + 16])[0]
            hdr = 16
        if size < hdr or i + size > end:
            return
        yield kind.decode("latin-1"), i + hdr, i + size
        i += size


def _find(data: bytes, path: list[str], start: int = 0, end: int | None = None):
    end = len(data) if end is None else end
    for kind, s, e in _children(data, start, end):
        if kind == path[0]:
            if len(path) == 1:
                return s, e
            return _find(data, path[1:], s, e)
    return None


def video_track_id(moov: bytes) -> int | None:
    """track_ID of the video track (the stream may also carry a sound track)."""
    loc = _find(moov, ["moov"])
    if not loc:
        return None
    for kind, s, e in _children(moov, *loc):
        if kind == "trak" and _video_codec(moov, s, e):
            tkhd = _find(moov, ["tkhd"], s, e)
            if tkhd:
                ts, _ = tkhd
                off = ts + (20 if moov[ts] == 1 else 12)     # version 1 has 64-bit times
                return int.from_bytes(moov[off:off + 4], "big")
    return None


def fragment_info(moof: bytes, track_id: int | None = None) -> tuple[bool, int]:
    """(starts with a key frame, number of video frames) for one moof box.
    With track_id, only that track counts: a piece holding only sound is not a key frame."""
    top = _find(moof, ["moof"])
    if not top:
        return False, 0
    loc = None
    for kind, ts_, te_ in _children(moof, *top):
        if kind != "traf":
            continue
        if track_id is None:
            loc = (ts_, te_)
            break
        hd = _find(moof, ["tfhd"], ts_, te_)
        if hd and int.from_bytes(moof[hd[0] + 4:hd[0] + 8], "big") == track_id:
            loc = (ts_, te_)
            break
    if not loc:
        return False, 0
    s, e = loc
    default_flags = None
    tfhd = _find(moof, ["tfhd"], s, e)
    if tfhd:
        ts, _ = tfhd
        flags = int.from_bytes(moof[ts + 1:ts + 4], "big")
        p = ts + 8                          # version/flags + track_ID
        if flags & 0x01: p += 8             # base data offset
        if flags & 0x02: p += 4             # sample description index
        if flags & 0x08: p += 4             # default duration
        if flags & 0x10: p += 4             # default size
        if flags & 0x20:
            default_flags = int.from_bytes(moof[p:p + 4], "big")
    trun = _find(moof, ["trun"], s, e)
    if not trun:
        return False, 0
    ts, _ = trun
    flags = int.from_bytes(moof[ts + 1:ts + 4], "big")
    count = int.from_bytes(moof[ts + 4:ts + 8], "big")
    p = ts + 8
    if flags & 0x001: p += 4                # data offset
    first = None
    if flags & 0x004:
        first = int.from_bytes(moof[p:p + 4], "big")
        p += 4
    if first is None and flags & 0x400 and count:
        q = p
        if flags & 0x100: q += 4
        if flags & 0x200: q += 4
        first = int.from_bytes(moof[q:q + 4], "big")
    if first is None:
        first = default_flags
    if first is None:
        return False, count
    return not (first >> 16) & 1, count        # sample_is_non_sync_sample bit


def codec_mime(moov: bytes) -> str | None:
    """MIME type with codec string(s) for MediaSource.isTypeSupported(): the video,
    plus AAC sound when the stream carries it."""
    loc = _find(moov, ["moov"])
    if not loc:
        return None
    video, audio = None, False
    for kind, s, e in _children(moov, *loc):
        if kind != "trak":
            continue
        v = _video_codec(moov, s, e)
        if v and not video:
            video = v
        stsd = _find(moov, ["mdia", "minf", "stbl", "stsd"], s, e)
        if stsd and any(k == "mp4a" for k, _, _ in _children(moov, stsd[0] + 8, stsd[1])):
            audio = True
    if not video:
        return None
    return f'video/mp4; codecs="{video}{", mp4a.40.2" if audio else ""}"'


def _video_codec(moov: bytes, start: int, end: int) -> str | None:
    stsd = _find(moov, ["mdia", "minf", "stbl", "stsd"], start, end)
    if not stsd:
        return None
    s, e = stsd
    for kind, es, ee in _children(moov, s + 8, e):          # skip version/flags + entry count
        if kind in ("avc1", "avc3"):
            cfg = _find(moov, ["avcC"], es + 78, ee)        # 78 = visual sample entry header
            if cfg:
                cs, _ = cfg
                prof, compat, level = moov[cs + 1], moov[cs + 2], moov[cs + 3]
                return f'{kind}.{prof:02x}{compat:02x}{level:02x}'
            return f'{kind}.640033'
        if kind in ("hvc1", "hev1"):
            cfg = _find(moov, ["hvcC"], es + 78, ee)
            if cfg:
                cs, _ = cfg
                b = moov[cs + 1]
                space = "ABC"[(b >> 6) - 1] if b >> 6 else ""
                tier = "H" if b & 0x20 else "L"
                profile = b & 0x1F
                compat = int.from_bytes(moov[cs + 2:cs + 6], "big")
                compat_rev = int(f"{compat:032b}"[::-1], 2)
                constraints = moov[cs + 6:cs + 12].rstrip(b"\x00")
                level = moov[cs + 12]
                cons = "".join(f".{x:X}" for x in constraints) or ".0"
                return f'{kind}.{space}{profile}.{compat_rev:X}.{tier}{level}{cons}'
            return f'{kind}.1.6.L153.B0'
    return None
