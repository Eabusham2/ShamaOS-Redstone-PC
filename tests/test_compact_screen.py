"""Check forensic row-to-image fidelity. This test starts no simulation."""
import struct
import zlib

import pytest

from tools.compact_screen import screen_data, write_png


def test_no_mirroring_interpolation_or_skipped_pixels(tmp_path):
    words = [(1 << y) | (1 << (319-y)) | (1 << (319 if y==0 else 17)) for y in range(180)]
    raw, png = tmp_path/"frame.hex", tmp_path/"frame.png"
    raw.write_text("".join(f"{w:080x}\n" for w in words))
    assert screen_data(raw) == words
    for scale in (1,3):
        write_png(words,png,scale=scale)
        data = png.read_bytes()
        assert data[:8] == b"\x89PNG\r\n\x1a\n"
        offset, chunks = 8,{}
        while offset < len(data):
            n,tag = struct.unpack_from(">I4s",data,offset)
            payload = data[offset+8:offset+8+n]
            assert zlib.crc32(tag+payload) == struct.unpack_from(">I",data,offset+8+n)[0]
            chunks[tag] = payload
            offset += n+12
        assert offset == len(data)
        assert struct.unpack(">IIBBBBB",chunks[b"IHDR"]) == (320*scale,180*scale,8,0,0,0,0)
        decoded = zlib.decompress(chunks[b"IDAT"])
        assert len(decoded)==(320*scale+1)*180*scale
        for y in range(180*scale):
            r = y*(320*scale+1)
            assert decoded[r]==0
            for x in range(320*scale):
                assert decoded[r+x+1]==255*((words[y//scale]>>(x//scale))&1)


@pytest.mark.parametrize("damage",["partial","extra","unknown","tri_state","short"])
def test_incomplete_frames_are_not_rendered(tmp_path,damage):
    data = ["f"*80]*180
    if damage=="partial": data.pop()
    if damage=="extra": data.append(data[0])
    if damage=="unknown": data[23] = "x"*80
    if damage=="tri_state": data[109] = "z"*80
    if damage=="short": data[14] = "1"
    source = tmp_path/"data.hex"
    source.write_text("\n".join(data))
    with pytest.raises(ValueError,match="known bits"):
        screen_data(source)
