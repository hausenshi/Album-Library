#!/usr/bin/env python3
"""List all albums in a music library folder (and subfolders) to a CSV.

An "album" is a directory that directly contains audio files. Multi-disc
albums whose tracks live in CD/Disc subfolders are collapsed into their
parent so they count as a single album.

Metadata is read from the audio tags via mutagen, with a fallback to
parsing the folder name (e.g. "Artist - Album (Year) [FLAC] [16B-44.1kHz]").
"""

import argparse
import csv
import os
import re
import sys
from pathlib import Path

from mutagen import File as MutagenFile

AUDIO_EXTS = {".flac", ".m4a", ".mp3", ".wav", ".aiff", ".aif", ".ogg", ".wma"}

# Folder names that indicate a disc within a multi-disc album.
DISC_RE = re.compile(r"^(cd|disc|disk)\s*\.?\s*\d+", re.IGNORECASE)

# "Artist - Album (Year) [FLAC] [16B-44.1kHz]" style folder names.
YEAR_RE = re.compile(r"\((\d{4})\)")
BRACKET_RE = re.compile(r"\[[^\]]*\]")


def is_disc_folder(path: Path) -> bool:
    return bool(DISC_RE.match(path.name.strip()))


def audio_files(path: Path):
    """Audio files directly inside `path` (non-recursive)."""
    try:
        entries = list(path.iterdir())
    except OSError:
        return []
    return sorted(p for p in entries if p.is_file() and p.suffix.lower() in AUDIO_EXTS)


def first_tag(tags, *keys):
    for key in keys:
        try:
            val = tags.get(key)
        except (KeyError, ValueError):
            # Vorbis comments (FLAC/OGG) raise ValueError for non-ASCII keys
            # like the MP4 "\xa9..." atoms, instead of returning None.
            continue
        if val:
            if isinstance(val, list):
                val = val[0]
            return str(val).strip()
    return ""


# Tag keys grouped by role. "\xa9wrt"/"aART"/"\xa9ART" are the MP4 atoms for
# composer / album artist / track artist respectively.
COMPOSER_KEYS = ("composer", "COMPOSER", "\xa9wrt")
ALBUMARTIST_KEYS = ("albumartist", "album artist", "ALBUMARTIST", "aART")
ARTIST_KEYS = ("artist", "ARTIST", "\xa9ART")

# Multiple names packed into one tag value are separated by comma or semicolon
# (e.g. "Vox Luminis, Lionel Meunier"). This assumes "First Last" names rather
# than the "Last, First" convention.
NAME_SEP_RE = re.compile(r"\s*[;,]\s*")


def tag_names(tags, *keys):
    """Individual names for `keys`: list-valued tags and comma/semicolon-joined
    values are both broken out into separate names."""
    out = []
    for key in keys:
        try:
            val = tags.get(key)
        except (KeyError, ValueError):
            continue
        if not val:
            continue
        for v in (val if isinstance(val, list) else [val]):
            for name in NAME_SEP_RE.split(str(v)):
                name = name.strip()
                if name:
                    out.append(name)
    return out


def deep_scan_artists(files):
    """Read every track and aggregate composer, album-artist, and track-artist.

    Names are gathered across all tracks, grouped composer → album artist →
    track artist, de-duplicated case-insensitively (first spelling wins), and
    returned as a single ", "-joined string.
    """
    composers, album_artists, artists = [], [], []
    for f in files:
        try:
            mf = MutagenFile(f)
        except Exception:
            mf = None
        if mf is None:
            continue
        tags = mf.tags or {}
        composers += tag_names(tags, *COMPOSER_KEYS)
        album_artists += tag_names(tags, *ALBUMARTIST_KEYS)
        artists += tag_names(tags, *ARTIST_KEYS)

    seen, ordered = set(), []
    for name in composers + album_artists + artists:
        key = name.lower()
        if key not in seen:
            seen.add(key)
            ordered.append(name)
    return ", ".join(ordered)


def read_audio_meta(sample: Path):
    """Return (artist, album, year, genre, fmt, sample_rate, bit_depth)."""
    try:
        f = MutagenFile(sample)
    except Exception:
        f = None
    if f is None:
        return {}

    tags = f.tags or {}
    artist = first_tag(tags, "albumartist", "album artist", "ALBUMARTIST",
                       "artist", "ARTIST", "\xa9ART", "aART")
    album = first_tag(tags, "album", "ALBUM", "\xa9alb")
    date = first_tag(tags, "date", "DATE", "year", "YEAR", "\xa9day")
    genre = first_tag(tags, "genre", "GENRE", "\xa9gen")

    year = ""
    m = re.search(r"\d{4}", date)
    if m:
        year = m.group(0)

    info = getattr(f, "info", None)
    sample_rate = getattr(info, "sample_rate", "") or ""
    bit_depth = getattr(info, "bits_per_sample", "") or ""
    fmt = sample.suffix.lower().lstrip(".")

    return {
        "artist": artist,
        "album": album,
        "year": year,
        "genre": genre,
        "format": fmt,
        "sample_rate": sample_rate,
        "bit_depth": bit_depth,
    }


def parse_folder_name(name: str):
    """Fallback metadata parsed from a folder name."""
    year = ""
    m = YEAR_RE.search(name)
    if m:
        year = m.group(1)

    cleaned = BRACKET_RE.sub("", name)
    cleaned = YEAR_RE.sub("", cleaned).strip()

    artist, album = "", cleaned
    if " - " in cleaned:
        artist, album = cleaned.split(" - ", 1)
    return {"artist": artist.strip(), "album": album.strip(), "year": year}


def location_of(album_dir: Path, root: Path) -> str:
    """Top-level group under root (e.g. 'Qobuz Downloader' or '<root>')."""
    rel = album_dir.relative_to(root)
    return rel.parts[0] if len(rel.parts) > 1 else root.name


def collect_albums(root: Path):
    """Map each album directory -> list of its audio files (discs merged)."""
    albums = {}  # album_dir -> list[Path]
    for dirpath, dirnames, _filenames in os.walk(root):
        d = Path(dirpath)
        dirnames.sort()
        files = audio_files(d)
        if not files:
            continue
        # If this folder is a disc, attribute its tracks to the parent album.
        album_dir = d.parent if is_disc_folder(d) else d
        albums.setdefault(album_dir, []).extend(files)
    return albums


def build_rows(albums, root: Path, deepscan: bool = False):
    rows = []
    errors = []
    for album_dir, files in albums.items():
        files = sorted(files)
        meta = read_audio_meta(files[0]) if files else {}
        fallback = parse_folder_name(album_dir.name)

        if deepscan and files:
            # Aggregate names from every track; fall back if tags yield nothing.
            artist = deep_scan_artists(files) or meta.get("artist") or fallback["artist"]
        else:
            artist = meta.get("artist") or fallback["artist"]
        album = meta.get("album") or fallback["album"]
        year = meta.get("year") or fallback["year"]

        if not (meta.get("artist") and meta.get("album")):
            errors.append(str(album_dir))

        rows.append({
            "artist": artist,
            "album": album,
            "year": year,
            "genre": meta.get("genre", ""),
            "format": meta.get("format", files[0].suffix.lstrip(".") if files else ""),
            "sample_rate": meta.get("sample_rate", ""),
            "bit_depth": meta.get("bit_depth", ""),
            "track_count": len(files),
            "location": location_of(album_dir, root),
            "path": str(album_dir),
        })

    rows.sort(key=lambda r: (r["artist"].lower(), r["album"].lower()))
    return rows, errors


def main():
    ap = argparse.ArgumentParser(description="List albums in a music library to CSV.")
    ap.add_argument("--root", default=".", help="Library root folder (default: current dir)")
    ap.add_argument("--output", default="albums.csv", help="Output CSV path (default: albums.csv)")
    ap.add_argument("--deepscan", action="store_true",
                    help="Read every track and aggregate composer, album artist, and "
                         "track artist (de-duplicated, comma-separated) into the artist "
                         "column. Slower, but captures every name on the album.")
    args = ap.parse_args()

    root = Path(args.root).resolve()
    if not root.is_dir():
        sys.exit(f"Not a directory: {root}")

    albums = collect_albums(root)
    rows, errors = build_rows(albums, root, deepscan=args.deepscan)

    fields = ["artist", "album", "year", "genre", "format",
              "sample_rate", "bit_depth", "track_count", "location", "path"]
    with open(args.output, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)

    total_tracks = sum(r["track_count"] for r in rows)
    print(f"{len(rows)} albums, {total_tracks} tracks -> {args.output}")
    if errors:
        print(f"{len(errors)} albums missing artist/album tags (used folder name):")
        for e in errors[:10]:
            print(f"  - {e}")
        if len(errors) > 10:
            print(f"  ... and {len(errors) - 10} more")


if __name__ == "__main__":
    main()