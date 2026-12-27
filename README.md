# metacheck

Show the metadata hiding inside everyday files.

Photos and documents carry more than their content: camera and phone
models, exact timestamps, editing software, author names, and sometimes
precise GPS coordinates. metacheck prints what a file says about you
before you share it. Local only, files are only read.

## Use

> **Windows:** type `python` where these examples say `python3`. The Python
> installer puts `python` and `py` on PATH, not `python3`.

```console
$ python3 metacheck.py holiday.jpg
holiday.jpg [jpeg]
  Make: Apple
  Model: iPhone 15
  DateTimeOriginal: 2026:06:14 09:12:41
  GPS: 24.713600, 46.675300
  privacy: GPS coordinates
```

Handles JPEG (EXIF: make, model, software, artist, timestamps, GPS),
PNG (dimensions and text chunks) and PDF (title, author, creator,
producer, dates). Pass several files at once; `--json` prints the
results as JSON.

Exit code is `1` when any file carries privacy-sensitive metadata
(GPS coordinates, a personal name, a maker note), `0` when everything
is clean, `2` when nothing could be read - so a sweep over an upload
folder can be one line in a script.

A name in a metadata field is not proof of who made a file, and missing
metadata is not proof a file was cleaned. Treat the report as what the
file claims, nothing more.

## Requirements

Python 3.8+. No dependencies.

## Tests

```console
$ python3 -m unittest discover -s tests
```

## License

MIT, see [LICENSE](LICENSE).
