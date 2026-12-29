"""Check forensic row-to-image fidelity. This test starts no simulation."""
import struct
import zlib
import json
from pathlib import Path

import pytest

from tools.compact_screen import screen_data, write_png


def test_two_recorded_flash_sessions_cover_all_apps_and_agree_on_the_boot_frame():
    from tools.check_rtl_pixels import verify_session
    from tools.rtl_gallery import gallery
    from shamaos.os_image import APP_IDS

    records = []
    evidence = Path(__file__).resolve().parents[1] / "docs/evidence"
    for name in ("compact-rtl", "flash-apps"):
        folder = evidence / name
        reports = json.loads((folder/"session.json").read_text())
        assert verify_session(folder) == json.loads((folder/"pixels.json").read_text())
        assert gallery(folder) == (folder/"screens.html").read_text(encoding="utf-8")
        assert reports["physical_runtime_verified"] is False
        records.append(reports)
    base, extra = records
    assert base["save_reopen_checked"] and base["program_checked"] and extra["apps_checked"]
    assert base["rtl_source_digest"] == extra["rtl_source_digest"]
    assert base["frames"][0] == extra["frames"][0]
    assert {f["app_id"] for s in records for f in s["frames"]} == set(APP_IDS.values())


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


def test_screen_viewer_embeds_checked_pixels_and_rejects_changed_data(tmp_path):
    from base64 import b64encode
    from hashlib import sha256
    from tools.rtl_gallery import gallery
    raw,png = tmp_path/"desktop.hex",tmp_path/"desktop.png"
    rows = [1<<n for n in range(180)]
    raw.write_text("".join(f"{x:080x}\n" for x in rows))
    write_png(rows,png)
    report = dict(physical_runtime_verified=False,display=[320,180],frames=[
        dict(name="desktop",core_edges=123456,row_commits=180,app_id=0,pc=6,lit_pixels=180,
             rows_sha256=sha256(raw.read_bytes()).hexdigest())])
    path = tmp_path/"session.json"
    path.write_text(json.dumps(report))
    html = gallery(tmp_path)
    assert "123,456" in html and b64encode(png.read_bytes()).decode("ascii") in html
    assert "passive storage" in html and "<script" not in html and "https:" not in html
    report["program_checked"]=True
    path.write_text(json.dumps(report))
    with pytest.raises(ValueError,match="incomplete"):
        gallery(tmp_path)
    report["program_checked"]=False
    path.write_text(json.dumps(report))
    original = png.read_bytes()
    png.write_bytes(original[:-1])
    with pytest.raises(ValueError,match="disagrees"):
        gallery(tmp_path)
    png.write_bytes(original)
    raw.write_text(raw.read_text().replace("1","2",1))
    with pytest.raises(ValueError,match="inconsistent"):
        gallery(tmp_path)


def test_pixel_check_rejects_an_extra_cursor_mark_even_on_background_pixels():
    from shamaos.font5x7 import glyph_rows
    from tools.check_rtl_pixels import check_line
    rows = [0]*180
    for i,ch in enumerate("ABC"):
        for y,pattern in enumerate(glyph_rows(ord(ch))):
            for x in range(5):
                rows[56+y] |= ((pattern>>(4-x))&1) << (4+6*i+x)
    assert check_line(rows,56,"ABC")==105
    for col in (4,20):
        rows[56] ^= 1<<col
        with pytest.raises(ValueError,match="changed pixel"):
            check_line(rows,56,"ABC")
        rows[56] ^= 1<<col

def test_desktop_sprite_example_frame_preserves_all_seventeen_pages(tmp_path):
    from hashlib import sha256
    from shamaos.machine_build import _digest, _sources
    from tools.check_sprite_pages import check_pixels, sprite_image

    root = Path(__file__).resolve().parents[1]
    folder = root / "docs/evidence/sprite-pages"
    proof = json.loads((folder / "pages.json").read_text())
    image, code = sprite_image()
    assert proof["installed_bytes"] == len(code) == 228
    assert proof["installed_sha256"] == sha256(code).hexdigest()
    assert proof["flash_with_example_sha256"] == sha256(image.image).hexdigest()
    assert proof["rtl_source_digest"] == _digest(_sources(root))
    assert proof["physical_runtime_verified"] is False
    assert proof["launched_from_desktop"] and proof["home_checked"]
    assert proof["checked_sprite_words"] == 204 * proof["pages"] == 3468
    assert proof["rows_sha256"] == sha256((folder/"pages.hex").read_bytes()).hexdigest()
    pixels = screen_data(folder / "pages.hex")
    assert check_pixels(pixels) == proof["checked_pixels"] == 57600
    write_png(pixels, tmp_path/"pages.png", scale=3)
    assert (tmp_path/"pages.png").read_bytes() == (folder/"pages.png").read_bytes()
    pixels[64] ^= 1 << 311
    with pytest.raises(ValueError, match="row 64"):
        check_pixels(pixels)
