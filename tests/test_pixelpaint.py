"""Pure pixel engine tests, independent of project files and agent providers."""
import struct
import unittest
import zlib

from mod_orchestra.pixelpaint import decode_icon, inspect_sprite, render
from mod_orchestra.skin import decode_png, encode_png
from mod_orchestra.validation import InputError


PALETTE = dict(a="#102030", b="#203040", c="#304050", d="#405060")
ROWS = [".abcd..........."] * 16


def draw(**fields):
    return render({"id": "icon", **fields}, PALETTE, None, False)


def pixels(raw):
    return decode_png(raw)[2]


class PixelPaint(unittest.TestCase):
    def test_layers_recover_hidden_pixels_and_reuse_palette(self):
        raw = draw(rows=ROWS, layers=[{"name": "top"}],
                   ops=[dict(op="pixel", points=[[1, 2]], color="d")])
        doc = inspect_sprite(raw)
        self.assertEqual(doc["source"], "embedded")
        self.assertEqual(doc["layers"][0], {"name": "base", "rows": ROWS})
        self.assertEqual(doc["layers"][1]["rows"][2][1], "d")
        updated = render(dict(id="icon", base="current", ops=[dict(op="pixel", points=[[1, 2]], color=".")]),
                         {}, raw, False)
        self.assertEqual(pixels(updated), pixels(draw(rows=ROWS)))
        updated = render({"base": "current"}, {"a": "#123456"}, updated, False)
        self.assertEqual(pixels(updated), (bytes(4) + bytes.fromhex("123456ff203040ff304050ff405060ff") + bytes(44))*16)
        self.assertEqual(inspect_sprite(updated)["palette"]["a"], "#123456")

    def test_region_cannot_recolor_an_existing_key_globally(self):
        raw = draw(rows=ROWS)
        pixel = dict(op="pixel", points=[[1, 3]], color="a", clip=[1, 3, 1, 3])
        for change in (dict(ops=[pixel]), dict(layers=[{"name": "highlight"}]), dict(rows=ROWS)):
            with self.assertRaisesRegex(InputError, "new palette key"):
                render({"base": "current", **change}, {"a": "#ffffff"}, raw, False)
        update = render({"base": "current", "ops": [pixel | {"color": "x"}]},
                        {"x": "#ffffff", **PALETTE}, raw, False)
        expected = bytearray(pixels(raw))
        offset = 4 * (3 * 16 + 1)
        expected[offset:offset+4] = bytes.fromhex("ffffffff")
        self.assertEqual(decode_icon(update), expected)

    def test_curve_line_polygon_and_mirror(self):
        raw = draw(ops=[
            dict(op="line", points=[[0, 1], [3, 4]], color="a", symmetry="both"),
            dict(op="curve", points=[[4, 1], [8, 7], [12, 1]], color="b"),
            dict(op="polygon", points=[[6, 6], [10, 6], [10, 10], [6, 10]], color="c", filled=True),
            dict(op="polygon", points=[[6, 6], [10, 6], [10, 10], [6, 10]], color="d"),
        ])
        rows = inspect_sprite(raw)["layers"][0]["rows"]
        self.assertEqual(rows[1], "a...b.......b..a")
        self.assertEqual(rows[4][8], "b")
        self.assertEqual(rows[8], "......dcccd.....")
        self.assertEqual(rows[11][12], "a")

    def test_clipped_fill_patch_and_mirror_preserve_unselected_pixels(self):
        raw = draw(rows=ROWS)
        result = render(dict(id="icon", base="current", ops=[
            dict(op="fill", points=[[2, 3]], color="e", clip=[1, 3, 4, 4], symmetry="both"),
            dict(op="patch", points=[[1, 4]], rows=[".~e"], clip=[1, 4, 2, 4]),
        ]), {"e": "#ffffff"}, raw, False)
        expected = ROWS.copy()
        expected[3:5] = [".aecd...........", "..ecd..........."]
        self.assertEqual(inspect_sprite(result)["layers"][0]["rows"], expected)

    def test_missing_damaged_and_stale_metadata_flatten_without_color_loss(self):
        raw = draw(rows=ROWS)
        edited = bytes.fromhex("99999900ff44aa60") + pixels(raw)[8:]
        bare = encode_png(16, 16, edited)
        stale = bare[:-12] + raw[raw.index(b"bmEd")-4:]
        broken = stale[:-13] + bytes([stale[-13] ^ 1]) + stale[-12:]
        for source in (bare, stale, broken):
            self.assertEqual(inspect_sprite(source)["source"], "png")
            result = render(dict(id="icon", base="current", ops=[dict(op="pixel", points=[[15, 15]], color="a")]),
                            {}, source, False)
            self.assertEqual(pixels(result)[:-4], edited[:-4])
            self.assertEqual(inspect_sprite(result)["source"], "embedded")

    def test_invalid_png_resources_and_canvas(self):
        bare = encode_png(16, 16, bytes(1024))
        body = b"IDAT" + zlib.compress(bytes(100000))
        bomb = bare[:33] + struct.pack(">I", len(body)-4) + body + struct.pack(">I", zlib.crc32(body)) + bare[-12:]
        colorful = encode_png(16, 16, bytes(range(256))*4)
        self.assertEqual(decode_icon(colorful), bytes(range(256))*4)
        with self.assertRaisesRegex(InputError, "62"):
            inspect_sprite(colorful)
        for raw in (None, "invalid", bomb, bare[:-1], bare + bytes(65536), encode_png(8, 8, bytes(256))):
            with self.assertRaises(InputError):
                decode_icon(raw)

    def test_bounded_worn_armor_decode(self):
        rgba = bytes(range(256)) * 32
        armor = encode_png(64, 32, rgba)
        self.assertEqual(decode_icon(armor, size=(64, 32)), rgba)
        with self.assertRaisesRegex(InputError, "64x32, need 16x16"):
            decode_icon(armor)
        with self.assertRaisesRegex(InputError, "16x16, need 64x32"):
            decode_icon(draw(rows=ROWS), size=(64, 32))
        with self.assertRaisesRegex(InputError, "unsupported sprite size"):
            decode_icon(armor, size=(2048, 2048))

    def test_legacy_palette_transparency_and_malformed_metadata(self):
        def chunk(kind, data):
            return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

        indexed = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 16, 16, 8, 3, 0, 0, 0))
                   + chunk(b"PLTE", bytes(3)))
        tail = chunk(b"IDAT", zlib.compress(bytes(272))) + chunk(b"IEND", b"")
        self.assertEqual(decode_icon(indexed + tail), bytes.fromhex("000000ff") * 256)
        with self.assertRaisesRegex(InputError, "tRNS"):
            decode_icon(indexed + chunk(b"tRNS", bytes(1)) + tail)
        raw = encode_png(16, 16, bytes(1024))
        for data in (b'{"version":1,"palette":[],"layers":{}}', b"["*1200, b'{"version":true}'):
            broken = raw[:-12] + chunk(b"bmEd", data) + raw[-12:]
            self.assertEqual(inspect_sprite(broken)["source"], "png")

    def test_reject_invalid_edits(self):
        pixel = dict(op="pixel", color="a", points=[[1, 2]])
        for change in (dict(points=[[True, 2]]), dict(points=[[16, 1]]), dict(clip=[1, 2, 0, 4]),
                       dict(color="z"), dict(layer="other"), dict(symmetry="diagonal"), dict(op="curve"),
                       dict(op="polygon"), dict(op="fill", filled=True), dict(op=[])):
            with self.assertRaisesRegex(InputError, "operation 1"):
                draw(rows=ROWS, ops=[pixel | change])
        for fields in (dict(layers=[{"name": "x"}]*2), dict(layers=[{"name": f"x{i}"} for i in range(9)]),
                       dict(ops=[pixel]*129), dict(base="current"), dict(file="file"),
                       dict(ops=[dict(op="patch", points=[[15, 15]], rows=["ab"])])):
            with self.assertRaises(InputError):
                draw(rows=ROWS, **fields)
