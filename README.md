# Album Library

A manager for a local collection of downloaded **classical music**, paired with
[foobar2000](https://www.foobar2000.org/). It scans your music folders (reading
audio tags) and builds a database you can fuzzy-search live by composer, artist,
or album. You can view album art, open the booklet PDF, and send the album to
foobar2000 for playback.

It's built for the way classical releases are tagged: the **Deep scan** mode
aggregates every track's composer, album artist, and performer names, so you can
find an album by its composer or by a featured soloist, not just the headline
artist. (It is not aimed at pop, rock, or other single-artist libraries.)

The project is two pieces:

| File | What it is |
|------|------------|
| `list_albums.py` | A command-line scanner that walks a music folder and writes `albums.csv`. |
| `album_search.py` | The GUI app (Tkinter). It can also rescan from its **Refresh** button. |
| `library.icns` | The app icon. |
| `Album Library.app` | A pre-built app (ready to run). |
| `build_app.sh` | Script that packages the GUI into a standalone `.app`. |

> **Platform:** macOS only. The scanner (`list_albums.py`) is plain Python and
> runs anywhere, but the app's playback and file actions use macOS commands.

---

## Requirements

- **Python 3.9+**
- Packages in `requirements.txt`: `mutagen` (tags), `Pillow` (album art), `pyinstaller` (packaging).

Install them once:

```bash
python3 -m pip install -r requirements.txt
```

> Tip: a virtual environment keeps things tidy:
> `python3 -m venv .venv && source .venv/bin/activate`.

---

## Step 1: Build the library database

`list_albums.py` scans a folder tree. An "album" is any folder that directly
contains audio files; multi-disc albums (with `CD1`, `Disc 2`, … subfolders) are
collapsed into one. Metadata comes from the audio tags, falling back to the
folder name (`Artist - Album (Year) [FLAC] …`).

```bash
# Scan a library folder and write albums.csv next to these scripts
python3 list_albums.py --root "/path/to/your/Music" --output albums.csv
```

### Deep scan (recommended)

By default the scanner reads tags from only the **first** track of each album.
With `--deepscan` it reads **every** track and aggregates the **composer**,
**album artist**, and **track artist** names (de-duplicated and comma-joined)
into the Artist column. This is ideal for classical music, where you'll want to
find an album by its composer or by a featured soloist.

```bash
python3 list_albums.py --root "/path/to/your/Music" --output albums.csv --deepscan
```

`list_albums.py --help` lists all options.

> You don't strictly need this step before building the app. The app can build
> its own database from the **Refresh** button (Deep scan is on by default, and
> can be toggled in **Settings**). Running it here just lets you ship the app
> with a database already inside.

---

## Step 2: Pack the app

`build_app.sh` wraps `album_search.py` into a standalone `.app` with PyInstaller.
It bundles `albums.csv` as a starter database **if it exists** in this folder,
and applies `library.icns` as the icon.

```bash
./build_app.sh
```

Produces `dist/Album Library.app`. Drag it to `/Applications` or run it in place.

The script honors a `PYTHON` override if your interpreter isn't on the default
`python3` name, e.g. `PYTHON=/opt/anaconda3/bin/python3 ./build_app.sh`.

---

## Using the app

- **Search**: type part of an artist, composer, or album; the list filters live.
  Use **Match on** and **Min match %** to tune results.
- **Refresh**: rescans your music library and rebuilds the database. The first
  run asks for your library folder and remembers it. (This is the only time the
  library is scanned; the app does **not** rescan on startup.)
- **Views**: switch between the detailed list and an album-art grid in **Settings**.
- **Album art**: shown per row/tile; toggle and resize it in the toolbar or Settings.
- **Open PDF**: opens the album's booklet PDF, when present.
- **▶ Play**: sends the selected album to **foobar2000**.
- **Settings** (⌘,): view mode, album-art width, scrolling speed, and the
  **Deep scan** toggle.

The generated database and settings live in
`~/Library/Application Support/Album Library/`.

---

## Notes

- **▶ Play** launches foobar2000 via its bundle id `com.foobar2000.mac`, so make
  sure foobar2000 is installed in `/Applications`.
- **Double-click a row** reveals the album in **Finder**.
- **Open PDF** opens the booklet with your default viewer.

---

## Adapting to Windows

The scanner (`list_albums.py`) is plain Python and already runs on Windows as-is.
Only the **app** is macOS-specific, in two small ways: a handful of shell
commands, and the packaging step. Porting it is a contained job (one file, a few
methods), not a rewrite.

### 1. Replace the three macOS shell calls

All the OS-specific behavior lives in `album_search.py` as `os.system("open …")`
calls. Make each one branch on the platform (e.g. `import sys` and check
`sys.platform == "win32"`):

| Action | macOS (current) | Windows equivalent |
|--------|-----------------|--------------------|
| **▶ Play** in foobar2000 | `open -b com.foobar2000.mac "<folder>"` | run `foobar2000.exe "<folder>"` (you'll need foobar's install path, e.g. `C:\Program Files\foobar2000\foobar2000.exe`) |
| **Reveal** the album | `open -R "<folder>"` | `explorer /select,"<folder>"` |
| **Open PDF** | `open "<file>"` | `os.startfile("<file>")` |

The methods to edit are `_play_in_foobar`, `_reveal_in_finder`, and `_open_pdf`.
Use `subprocess.run([...])` with a list of arguments rather than string-quoting,
which sidesteps the macOS-style `_shquote` helper and Windows path/quote quirks.

A clean pattern is a small helper that each method calls:

```python
import sys, subprocess, os

def _reveal(self, path):
    if sys.platform == "win32":
        subprocess.run(["explorer", "/select,", path])
    elif sys.platform == "darwin":
        subprocess.run(["open", "-R", path])
    else:  # Linux
        subprocess.run(["xdg-open", os.path.dirname(path)])
```

Everything else is already cross-platform: the Tkinter UI, search, album art
(Pillow), the CSV database, and the Settings window.

### 2. Package for Windows

PyInstaller builds a Windows `.exe` instead of an `.app`. From this folder, on a
**Windows** machine with the dependencies installed (`pip install -r
requirements.txt`):

```bat
python -m PyInstaller --noconfirm --clean --windowed ^
    --name "Album Library" ^
    --add-data "albums.csv;." ^
    --icon library.ico ^
    --collect-submodules PIL ^
    album_search.py
```

Two differences from `build_app.sh`:

- **`--add-data` separator is `;`** on Windows (it's `:` on macOS).
- **The icon must be a `.ico`**, not `.icns`. Convert it once with Pillow:
  ```bat
  python -c "from PIL import Image; Image.open('library.icns').save('library.ico')"
  ```

The result is `dist\Album Library\Album Library.exe`.

> Since I can't build or test the Windows `.exe` from a Mac. PyInstaller
> produces a binary for the OS it runs on. The exe is built on a Windows
> machine.