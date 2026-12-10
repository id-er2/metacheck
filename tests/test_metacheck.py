import io
import json
import os
import struct
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import metacheck


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = metacheck.main(argv)
    return code, out.getvalue(), err.getvalue()


def tiff_with(endian, ifd0_entries, exif_entries=None, gps_entries=None):
    """Build a minimal TIFF block. entries: (tag, type, values/bytes)."""
    le = endian == "<"
    pre = b"II*\x00" if le else b"MM\x00*"
    head = pre + struct.pack(endian + "I", 8)

    def entry_bytes(entries, base):
        blocks, extra = [], b""
        for tag, ftype, vals in entries:
            if ftype == 2:
                raw = vals if isinstance(vals, bytes) else vals.encode() + b"\x00"
            elif ftype == 3:
                raw = struct.pack(endian + "H" * len(vals), *vals)
            elif ftype == 4:
                raw = struct.pack(endian + "I" * len(vals), *vals)
            elif ftype == 5:
                raw = b"".join(struct.pack(endian + "II", n, d) for n, d in vals)
            else:
                raise ValueError
            if len(raw) <= 4:
                field = raw + b"\x00" * (4 - len(raw))
            else:
                field = struct.pack(endian + "I", base + len(extra))
                extra += raw
            blocks.append(struct.pack(endian + "HHI", tag, ftype, len(vals))
                          + field)
        return blocks, extra

    exif_off = gps_off = 0
    entries = list(ifd0_entries)
    n0 = len(entries)
    if exif_entries is not None:
        entries.append((0x8769, 4, [0]))
    if gps_entries is not None:
        entries.append((0x8825, 4, [0]))

    ifd0_size = 2 + 12 * len(entries) + 4
    base0 = 8 + ifd0_size
    blocks0, extra0 = entry_bytes(entries, base0 + 12 * (len(entries) - n0))

    body = head + struct.pack(endian + "H", len(entries)) + b"".join(blocks0) \
        + struct.pack(endian + "I", 0) + extra0
    if exif_entries is not None:
        exif_off = len(body)
        blocks, extra = entry_bytes(exif_entries, exif_off + 2 + 12 * len(exif_entries) + 4)
        body += struct.pack(endian + "H", len(exif_entries)) + b"".join(blocks) \
            + struct.pack(endian + "I", 0) + extra
        body = patch_pointer(body, endian, 0x8769, exif_off)
    if gps_entries is not None:
        gps_off = len(body)
        blocks, extra = entry_bytes(gps_entries, gps_off + 2 + 12 * len(gps_entries) + 4)
        body += struct.pack(endian + "H", len(gps_entries)) + b"".join(blocks) \
            + struct.pack(endian + "I", 0) + extra
        body = patch_pointer(body, endian, 0x8825, gps_off)
    return body


def patch_pointer(body, endian, tag, offset):
    ifd0_off = struct.unpack_from(endian + "I", body, 4)[0]
    count = struct.unpack_from(endian + "H", body, ifd0_off)[0]
    for i in range(count):
        pos = ifd0_off + 2 + i * 12
        if struct.unpack_from(endian + "H", body, pos)[0] == tag:
            body = body[:pos + 8] + struct.pack(endian + "I", offset) + body[pos + 12:]
            return body
    raise AssertionError("tag not found")


def jpeg_with_exif(tiff):
    app1 = b"Exif\x00\x00" + tiff
    return b"\xff\xd8" + b"\xff\xe1" + struct.pack(">H", len(app1) + 2) + app1 \
        + b"\xff\xd9"


def png_with_text(pairs):
    def chunk(ctype, data):
        return struct.pack(">I", len(data)) + ctype + data + b"\x00\x00\x00\x00"
    out = b"\x89PNG\r\n\x1a\n"
    out += chunk(b"IHDR", struct.pack(">II", 640, 480) + b"\x08\x02\x00\x00\x00")
    for k, v in pairs:
        out += chunk(b"tEXt", k.encode() + b"\x00" + v.encode())
    out += chunk(b"IEND", b"")
    return out


def pdf_with_info(pairs):
    info = "<< " + " ".join("/%s (%s)" % kv for kv in pairs) + " >>"
    return ("%PDF-1.4\nbody\n" + info + "\n%%EOF").encode()


class TempFiles(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def put(self, name, data):
        path = os.path.join(self.dir, name)
        with open(path, "wb") as f:
            f.write(data)
        return path


class TestJpeg(TempFiles):
    def test_make_model_software(self):
        tiff = tiff_with("<", [(0x010F, 2, "Canon"), (0x0110, 2, "EOS R5"),
                               (0x0131, 2, "Adobe Lightroom")])
        path = self.put("photo.jpg", jpeg_with_exif(tiff))
        code, out, _ = run([path])
        self.assertIn("Make: Canon", out)
        self.assertIn("Model: EOS R5", out)
        self.assertIn("Software: Adobe Lightroom", out)
        self.assertEqual(code, 0)

    def test_big_endian_tiff(self):
        tiff = tiff_with(">", [(0x0110, 2, "iPhone 15")])
        path = self.put("phone.jpg", jpeg_with_exif(tiff))
        code, out, _ = run([path])
        self.assertIn("Model: iPhone 15", out)
        self.assertEqual(code, 0)

    def test_exif_datetime_and_privacy_exit(self):
        tiff = tiff_with("<", [(0x013B, 2, "Mahmood")],
                         exif_entries=[(0x9003, 2, "2026:12:10 08:00:00")])
        path = self.put("self.jpg", jpeg_with_exif(tiff))
        code, out, _ = run([path])
        self.assertIn("DateTimeOriginal: 2026:12:10 08:00:00", out)
        self.assertIn("privacy: personal name in Artist", out)
        self.assertEqual(code, 1)

    def test_gps_coordinates(self):
        gps = [(0, 2, b"N\x00"), (1, 5, [(24, 1), (38, 1), (0, 1)]),
               (2, 2, b"E\x00"), (3, 5, [(46, 1), (40, 1), (0, 1)])]
        tiff = tiff_with("<", [], gps_entries=gps)
        path = self.put("geo.jpg", jpeg_with_exif(tiff))
        code, out, _ = run([path])
        self.assertIn("GPS: 24.633333, 46.666667", out)
        self.assertIn("privacy: GPS coordinates", out)
        self.assertEqual(code, 1)

    def test_southern_western_hemispheres(self):
        gps = [(0, 2, b"S\x00"), (1, 5, [(33, 1), (51, 1), (0, 1)]),
               (2, 2, b"W\x00"), (3, 5, [(70, 1), (40, 1), (0, 1)])]
        tiff = tiff_with("<", [], gps_entries=gps)
        path = self.put("geo2.jpg", jpeg_with_exif(tiff))
        _, out, _ = run([path])
        self.assertIn("GPS: -33.850000, -70.666667", out)

    def test_jpeg_without_exif(self):
        path = self.put("plain.jpg", b"\xff\xd8\xff\xd9")
        code, out, _ = run([path])
        self.assertIn("no metadata found", out)
        self.assertEqual(code, 0)


class TestPng(TempFiles):
    def test_text_chunks_and_size(self):
        path = self.put("shot.png", png_with_text(
            [("Software", "GIMP 2.10"), ("Comment", "hello")]))
        code, out, _ = run([path])
        self.assertIn("Image size: 640x480", out)
        self.assertIn("Software: GIMP 2.10", out)
        self.assertIn("Comment: hello", out)
        self.assertEqual(code, 0)


class TestPdf(TempFiles):
    def test_info_fields(self):
        path = self.put("doc.pdf", pdf_with_info(
            [("Title", "Report"), ("Author", "M. Mohamad"),
             ("Producer", "LibreOffice 7")]))
        code, out, _ = run([path])
        self.assertIn("Title: Report", out)
        self.assertIn("Author: M. Mohamad", out)
        self.assertIn("privacy: personal name in Author", out)
        self.assertEqual(code, 1)

    def test_pdf_without_info(self):
        path = self.put("bare.pdf", b"%PDF-1.7\njust body\n%%EOF")
        code, out, _ = run([path])
        self.assertIn("no metadata found", out)
        self.assertEqual(code, 0)


class TestCli(TempFiles):
    def test_json_output(self):
        path = self.put("a.png", png_with_text([("Software", "x")]))
        code, out, _ = run([path, "--json"])
        self.assertEqual(code, 0)
        [report] = json.loads(out)
        self.assertEqual(report["type"], "png")
        self.assertEqual(report["metadata"]["Software"], "x")
        self.assertEqual(report["privacy"], [])

    def test_multiple_files(self):
        a = self.put("a.png", png_with_text([]))
        b = self.put("b.pdf", pdf_with_info([("Title", "t")]))
        code, out, _ = run([a, b])
        self.assertEqual(code, 0)
        self.assertIn("[png]", out)
        self.assertIn("[pdf]", out)

    def test_unknown_type_fails(self):
        path = self.put("x.bin", b"\x00\x01\x02\x03garbage")
        code, _, err = run([path])
        self.assertEqual(code, 2)
        self.assertIn("unsupported or unrecognized", err)

    def test_missing_file_fails(self):
        code, _, err = run([os.path.join(self.dir, "nope.jpg")])
        self.assertEqual(code, 2)

    def test_partial_failure_still_reports(self):
        good = self.put("ok.png", png_with_text([]))
        bad = os.path.join(self.dir, "gone.png")
        code, out, _ = run([good, bad])
        self.assertIn("[png]", out)
        self.assertEqual(code, 0)


if __name__ == "__main__":
    unittest.main()
