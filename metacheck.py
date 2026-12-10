#!/usr/bin/env python3
"""metacheck - show the metadata hiding inside everyday files.

Reads JPEG (EXIF), PNG (text chunks) and PDF (document info) files and
prints what they carry: camera and phone models, timestamps, software
tags, author names, and GPS coordinates when present. The point is
privacy: know what a file says about you before you share it. Local
only, files are only read.
"""

import argparse
import json
import os
import struct
import sys

GPS_TAGS = {0: "lat_ref", 1: "latitude", 2: "lon_ref", 3: "longitude",
            5: "altitude_ref", 6: "altitude"}

IFD0_TAGS = {0x010F: "Make", 0x0110: "Model", 0x0112: "Orientation",
             0x0131: "Software", 0x0132: "DateTime", 0x013B: "Artist",
             0x8298: "Copyright"}

EXIF_TAGS = {0x9003: "DateTimeOriginal", 0x9004: "DateTimeDigitized",
             0xA434: "LensModel", 0x927C: "MakerNote"}

PRIVACY_KEYS = {"Artist", "Copyright", "GPS", "MakerNote"}

TYPE_SIZES = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 7: 1, 9: 4, 10: 8}


class MetaError(Exception):
    pass


def rational(data, off, endian):
    num, den = struct.unpack_from(endian + "II", data, off)
    return None if den == 0 else num / den


def read_ifd(data, offset, endian, tags, out, prefix=""):
    if offset <= 0 or offset + 2 > len(data):
        return
    try:
        count = struct.unpack_from(endian + "H", data, offset)[0]
    except struct.error:
        return
    for i in range(min(count, 200)):
        pos = offset + 2 + i * 12
        if pos + 12 > len(data):
            return
        tag, ftype, n = struct.unpack_from(endian + "HHI", data, pos)
        size = TYPE_SIZES.get(ftype)
        if size is None:
            continue
        total = size * n
        raw = data[pos + 8:pos + 12] if total <= 4 else \
            data[struct.unpack_from(endian + "I", data, pos + 8)[0]:
                 struct.unpack_from(endian + "I", data, pos + 8)[0] + total]
        if len(raw) < total:
            continue
        if tag in tags:
            out[prefix + tags[tag]] = decode_value(raw, ftype, n, endian)


def decode_value(raw, ftype, n, endian):
    if ftype == 2:
        return raw.split(b"\x00")[0].decode("ascii", "replace").strip()
    if ftype == 3:
        vals = struct.unpack_from(endian + "H" * n, raw)
        return vals[0] if n == 1 else list(vals)
    if ftype == 4:
        vals = struct.unpack_from(endian + "I" * n, raw)
        return vals[0] if n == 1 else list(vals)
    if ftype == 5:
        vals = [rational(raw, i * 8, endian) for i in range(n)]
        return vals[0] if n == 1 else vals
    return raw[:32].hex()


def dms_to_deg(value):
    if not isinstance(value, list) or len(value) != 3 or any(v is None for v in value):
        return None
    return value[0] + value[1] / 60 + value[2] / 3600


def parse_exif(data):
    if data[:6] != b"Exif\x00\x00":
        raise MetaError("malformed EXIF header")
    tiff = data[6:]
    if tiff[:2] == b"II":
        endian = "<"
    elif tiff[:2] == b"MM":
        endian = ">"
    else:
        raise MetaError("malformed TIFF header")
    ifd0_off = struct.unpack_from(endian + "I", tiff, 4)[0]
    meta = {}
    read_ifd(tiff, ifd0_off, endian, IFD0_TAGS, meta)

    for tag, key, table, pfx in ((0x8769, "exif", EXIF_TAGS, ""),
                                 (0x8825, "gps", GPS_TAGS, "")):
        sub = find_tag(tiff, ifd0_off, endian, tag)
        if sub:
            read_ifd(tiff, sub, endian, table, meta, pfx)

    gps = {}
    if "latitude" in meta and "longitude" in meta:
        lat = dms_to_deg(meta.get("latitude"))
        lon = dms_to_deg(meta.get("longitude"))
        if lat is not None and lon is not None:
            if str(meta.get("lat_ref", "N")).upper().startswith("S"):
                lat = -lat
            if str(meta.get("lon_ref", "E")).upper().startswith("W"):
                lon = -lon
            gps["latitude"] = round(lat, 6)
            gps["longitude"] = round(lon, 6)
    for key in ("lat_ref", "latitude", "lon_ref", "longitude",
                "altitude_ref", "altitude"):
        meta.pop(key, None)
    if gps:
        meta["GPS"] = gps
    return meta


def find_tag(data, ifd_off, endian, wanted):
    if ifd_off + 2 > len(data):
        return None
    try:
        count = struct.unpack_from(endian + "H", data, ifd_off)[0]
    except struct.error:
        return None
    for i in range(min(count, 200)):
        pos = ifd_off + 2 + i * 12
        if pos + 12 > len(data):
            return None
        tag, _, _ = struct.unpack_from(endian + "HHI", data, pos)
        if tag == wanted:
            return struct.unpack_from(endian + "I", data, pos + 8)[0]
    return None


def parse_jpeg(f):
    if f.read(2) != b"\xff\xd8":
        raise MetaError("not a JPEG file")
    while True:
        marker = f.read(2)
        if len(marker) < 2:
            break
        while marker[:1] == b"\xff" and marker[1:2] == b"\xff":
            marker = marker[1:] + f.read(1)
        if len(marker) < 2:
            break
        code = marker[1]
        if code in (0xD8, 0xD9) or 0xD0 <= code <= 0xD7:
            continue
        size_raw = f.read(2)
        if len(size_raw) < 2:
            break
        size = struct.unpack(">H", size_raw)[0]
        if code == 0xE1:
            return parse_exif(f.read(size - 2))
        f.seek(size - 2, os.SEEK_CUR)
    return {}


def parse_png(f):
    if f.read(8) != b"\x89PNG\r\n\x1a\n":
        raise MetaError("not a PNG file")
    meta = {}
    while True:
        head = f.read(8)
        if len(head) < 8:
            break
        size, ctype = struct.unpack(">I4s", head)
        if ctype == b"tEXt":
            raw = f.read(size)
            key, _, value = raw.partition(b"\x00")
            meta[key.decode("latin-1")] = value.decode("latin-1", "replace")
        elif ctype == b"IHDR":
            w, h = struct.unpack(">II", f.read(size)[:8])
            meta["Image size"] = "%dx%d" % (w, h)
        else:
            f.seek(size + 4, os.SEEK_CUR)
            continue
        f.read(4)
        if ctype == b"IEND":
            break
    return meta


def parse_pdf(f):
    head = f.read(8)
    if not head.startswith(b"%PDF"):
        raise MetaError("not a PDF file")
    f.seek(0, os.SEEK_END)
    size = f.tell()
    f.seek(max(0, size - 1024 * 1024))
    tail = f.read().decode("latin-1", "replace")
    meta = {}
    for key in ("Title", "Author", "Creator", "Producer",
                "CreationDate", "ModDate"):
        start = tail.find("/%s" % key)
        if start == -1:
            continue
        i = tail.find("(", start)
        if i == -1:
            continue
        depth, j = 1, i + 1
        while j < len(tail) and depth:
            if tail[j] == "\\":
                j += 2
                continue
            if tail[j] == "(":
                depth += 1
            elif tail[j] == ")":
                depth -= 1
                if depth == 0:
                    break
            j += 1
        value = tail[i + 1:j]
        if value.strip():
            meta[key] = value
    return meta


PARSERS = (("jpeg", parse_jpeg), ("png", parse_png), ("pdf", parse_pdf))


def inspect(path):
    last = None
    for kind, parser in PARSERS:
        with open(path, "rb") as f:
            try:
                meta = parser(f)
                return kind, meta
            except MetaError as exc:
                last = exc
    raise MetaError("unsupported or unrecognized file (%s)" % last)


def privacy_flags(meta):
    flags = []
    if "GPS" in meta:
        flags.append("GPS coordinates")
    for key in ("Artist", "Author", "Creator"):
        if meta.get(key):
            flags.append("personal name in %s" % key)
    if meta.get("MakerNote"):
        flags.append("maker note (can hold serial numbers)")
    return flags


def print_report(path, kind, meta, flags):
    print("%s [%s]" % (path, kind))
    if not meta:
        print("  no metadata found")
    for key, value in meta.items():
        if key == "GPS":
            print("  GPS: %.6f, %.6f" % (value["latitude"], value["longitude"]))
        elif key == "MakerNote":
            print("  MakerNote: present (%d bytes)" % (len(str(value)) // 2))
        else:
            print("  %s: %s" % (key, value))
    if flags:
        print("  privacy: " + ", ".join(flags))


def main(argv=None):
    p = argparse.ArgumentParser(
        prog="metacheck",
        description="Show the metadata inside JPEG, PNG and PDF files.")
    p.add_argument("files", nargs="+", help="files to inspect")
    p.add_argument("--json", action="store_true", help="print results as JSON")
    args = p.parse_args(argv)

    reports = []
    failed = False
    for path in args.files:
        try:
            kind, meta = inspect(path)
        except (MetaError, OSError) as exc:
            print("metacheck: %s: %s" % (path, exc), file=sys.stderr)
            failed = True
            continue
        flags = privacy_flags(meta)
        reports.append({"file": path, "type": kind, "metadata": meta,
                        "privacy": flags})
        if not args.json:
            print_report(path, kind, meta, flags)

    if args.json:
        json.dump(reports, sys.stdout, indent=1)
        sys.stdout.write("\n")
    if failed and not reports:
        return 2
    return 1 if any(r["privacy"] for r in reports) else 0


if __name__ == "__main__":
    sys.exit(main())
