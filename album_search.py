#!/usr/bin/env python3
"""Album Library - a small GUI to fuzzy-search a music library by artist/album.

The app scans your music folders (reading audio tags), builds a database of
albums, and lets you fuzzy-search it. Type part of an artist or album name and
the list filters live; clear the box to see everything. Double-click a row to
reveal the album in Finder. Use Refresh (or just reopen the app) to rescan the
library and pick up newly added albums.

Author: hausen

Dependencies: tkinter + difflib (standard library) for the GUI/search, and
mutagen for reading audio tags when scanning. Bundles cleanly with PyInstaller.
"""

import csv
import json
import os
import re
import sys
import threading
import unicodedata
from difflib import SequenceMatcher
from pathlib import Path

import tkinter as tk
from tkinter import ttk, filedialog, messagebox

from mutagen import File as MutagenFile
from PIL import Image, ImageTk

APP_NAME = "Album Library"
CSV_NAME = "albums.csv"
DEFAULT_THRESHOLD = 90
FOOBAR_BUNDLE_ID = "com.foobar2000.mac"

# Album-art display (shown as the first table column when "Album art" is on).
DEFAULT_ART_WIDTH = 140  # art column width (px); user-configurable in Settings
MIN_ART_WIDTH = 60
MAX_ART_WIDTH = 400
ART_PADDING = 8          # keeps the thumbnail just inside the column width
ROW_HEIGHT = 22          # table row height when art is hidden
IMAGE_EXTS = {".jpg", ".jpeg", ".png"}

# Mouse-wheel scrolling: speed is a 1 (slow/smooth) .. 10 (fast) setting.
DEFAULT_SCROLL_SPEED = 3
MIN_SCROLL_SPEED = 1
MAX_SCROLL_SPEED = 10
SCROLL_DIVISOR = 6.0     # wheel delta is multiplied by speed / SCROLL_DIVISOR

# View modes for the results area.
VIEW_LIST = "list"       # detailed table with columns
VIEW_GRID = "grid"       # album-art tiles
GRID_GAP = 12            # px of padding around each grid tile
# File stems (sans extension) that, when present, are almost certainly the cover.
ART_NAMES = ["cover", "front", "folder", "album", "albumart", "art", "artwork"]
# PDF stems we prefer when a folder has several PDFs (e.g. a booklet vs. a receipt).
PDF_NAMES = ["booklet", "digital booklet", "cover", "liner", "notes"]

# User-writable home for the generated database + config. Works even when the
# app itself is installed read-only in /Applications.
APP_SUPPORT = Path.home() / "Library" / "Application Support" / APP_NAME
CONFIG_PATH = APP_SUPPORT / "config.json"

CSV_FIELDS = ["artist", "album", "year", "genre", "format",
              "sample_rate", "bit_depth", "track_count", "location", "path"]


# --------------------------- library scanning ----------------------------- #
# (Merged from list_albums.py so the app can rebuild its own database.)

AUDIO_EXTS = {".flac", ".m4a", ".mp3", ".wav", ".aiff", ".aif", ".ogg", ".wma"}
DISC_RE = re.compile(r"^(cd|disc|disk)\s*\.?\s*\d+", re.IGNORECASE)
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


# Tag keys grouped by role, for deepscan. "\xa9wrt"/"aART"/"\xa9ART" are the MP4
# atoms for composer / album artist / track artist respectively.
COMPOSER_KEYS = ("composer", "COMPOSER", "\xa9wrt")
ALBUMARTIST_KEYS = ("albumartist", "album artist", "ALBUMARTIST", "aART")
ARTIST_KEYS = ("artist", "ARTIST", "\xa9ART")

# Several names packed into one tag value are separated by comma or semicolon
# (e.g. "Vox Luminis, Lionel Meunier"). Assumes "First Last", not "Last, First".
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
    """Aggregate composer, album-artist, and track-artist across every track.

    Names are grouped composer → album artist → track artist, de-duplicated
    case-insensitively (first spelling wins), and ", "-joined.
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
    """Return album metadata dict read from `sample`'s audio tags."""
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
        "artist": artist, "album": album, "year": year, "genre": genre,
        "format": fmt, "sample_rate": sample_rate, "bit_depth": bit_depth,
    }


def parse_folder_name(name: str):
    """Fallback metadata parsed from a folder name like 'Artist - Album (Year) […]'."""
    year = ""
    m = YEAR_RE.search(name)
    if m:
        year = m.group(1)
    cleaned = YEAR_RE.sub("", BRACKET_RE.sub("", name)).strip()
    artist, album = "", cleaned
    if " - " in cleaned:
        artist, album = cleaned.split(" - ", 1)
    return {"artist": artist.strip(), "album": album.strip(), "year": year}


def location_of(album_dir: Path, root: Path) -> str:
    """Top-level group under root (e.g. a sub-collection name, or root's name)."""
    rel = album_dir.relative_to(root)
    return rel.parts[0] if len(rel.parts) > 1 else root.name


def collect_albums(root: Path):
    """Map each album directory -> list of its audio files (discs merged)."""
    albums = {}
    for dirpath, dirnames, _filenames in os.walk(root):
        d = Path(dirpath)
        dirnames.sort()
        files = audio_files(d)
        if not files:
            continue
        album_dir = d.parent if is_disc_folder(d) else d
        albums.setdefault(album_dir, []).extend(files)
    return albums


def scan_library(root: Path, deepscan: bool = True):
    """Walk `root` and return album rows sorted by artist then album.

    With `deepscan` (the default), the artist column aggregates the composer,
    album-artist, and track-artist names read from every track; otherwise only
    the first track's album/track artist is used.
    """
    rows = []
    for album_dir, files in collect_albums(root).items():
        files = sorted(files)
        meta = read_audio_meta(files[0]) if files else {}
        fallback = parse_folder_name(album_dir.name)
        if deepscan and files:
            artist = deep_scan_artists(files) or meta.get("artist") or fallback["artist"]
        else:
            artist = meta.get("artist") or fallback["artist"]
        rows.append({
            "artist": artist,
            "album": meta.get("album") or fallback["album"],
            "year": meta.get("year") or fallback["year"],
            "genre": meta.get("genre", ""),
            "format": meta.get("format", files[0].suffix.lstrip(".") if files else ""),
            "sample_rate": meta.get("sample_rate", ""),
            "bit_depth": meta.get("bit_depth", ""),
            "track_count": len(files),
            "location": location_of(album_dir, root),
            "path": str(album_dir),
        })
    rows.sort(key=lambda r: (r["artist"].lower(), r["album"].lower()))
    return rows


def write_csv(path: Path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_FIELDS)
        writer.writeheader()
        writer.writerows(rows)


# ------------------------------- config ----------------------------------- #

def load_config() -> dict:
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def save_config(cfg: dict):
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(CONFIG_PATH, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, indent=2)


def update_config(**values):
    """Merge `values` into the saved config, preserving the other keys."""
    cfg = load_config()
    cfg.update(values)
    save_config(cfg)


def infer_library_root(rows):
    """Best guess at the library root from album paths already in the database."""
    paths = [r.get("path", "") for r in rows if r.get("path")]
    existing = [p for p in paths if os.path.isdir(p)]
    use = existing or paths
    if not use:
        return None
    try:
        common = Path(os.path.commonpath(use))
    except ValueError:
        return None
    # A single album yields the album dir itself; step up to its container.
    if len(use) == 1:
        common = common.parent
    return common if common.is_dir() else None


# ----------------------------- fuzzy matching ----------------------------- #

def normalize(s: str) -> str:
    """Lowercase, strip accents, and collapse whitespace.

    So a user typing ASCII ("planes") still matches accented data ("Planès").
    """
    nfkd = unicodedata.normalize("NFKD", s)
    no_accents = "".join(c for c in nfkd if not unicodedata.combining(c))
    return " ".join(no_accents.lower().split())


def _ratio(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b).ratio()


def token_score(query: str, text: str) -> float:
    """Average best-match of each query word against the words in `text` (0..1).

    Handles reordered and partial multi-word queries ("ciccolini valses") and
    typos ("debusy" ~ "debussy"), since each query word is matched to its
    closest word in the text.
    """
    qtokens = query.split()
    ttokens = text.split()
    if not qtokens or not ttokens:
        return 0.0
    total = 0.0
    for qt in qtokens:
        best = 0.0
        for tt in ttokens:
            if len(qt) >= 2 and qt in tt:        # contained word -> full credit
                best = 1.0
                break
            best = max(best, _ratio(qt, tt))
        total += best
    return total / len(qtokens)


def score(query: str, text: str) -> float:
    """0..100 fuzzy score. Substring matches score 100."""
    q, t = normalize(query), normalize(text)
    if not q or not t:
        return 0.0
    if q in t:
        return 100.0
    return round(max(token_score(q, t), _ratio(q, t)) * 100, 1)


# ------------------------------- data load -------------------------------- #

def candidate_csv_paths():
    """Likely locations for albums.csv, most specific first."""
    paths = [APP_SUPPORT / CSV_NAME]  # database we (re)generate on Refresh
    # Next to the executable (compiled .app/binary) or the script.
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        paths.append(exe_dir / CSV_NAME)
        # When inside Foo.app/Contents/MacOS, also check beside the .app.
        paths.append(exe_dir.parent.parent.parent / CSV_NAME)
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            paths.append(Path(meipass) / CSV_NAME)
    else:
        paths.append(Path(__file__).resolve().parent / CSV_NAME)
    paths.append(Path.cwd() / CSV_NAME)
    # De-duplicate while preserving order.
    seen, out = set(), []
    for p in paths:
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out


def find_csv():
    for p in candidate_csv_paths():
        if p.is_file():
            return p
    return None


def load_albums(path: Path):
    with open(path, "r", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


# ----------------------- album art & booklet lookup ----------------------- #

def _files_in(folder, exts):
    """Files directly inside `folder` whose extension is in `exts` (lowercased)."""
    try:
        entries = Path(folder).iterdir()
    except OSError:
        return []
    return [p for p in entries if p.is_file() and p.suffix.lower() in exts]


def _pick_by_name(files, preferred):
    """First file whose stem matches a name in `preferred` (in that priority order)."""
    for name in preferred:
        for f in files:
            if f.stem.lower() == name:
                return f
    return None


def find_album_art(folder):
    """Path to the cover image in `folder`, or None.

    Prefers conventional names (cover/front/folder/…); otherwise falls back to
    the largest image, which is almost always the real artwork rather than a
    small icon or a per-track thumbnail.
    """
    if not folder:
        return None
    images = _files_in(folder, IMAGE_EXTS)
    if not images:
        return None
    return _pick_by_name(images, ART_NAMES) or max(images, key=lambda f: f.stat().st_size)


def find_pdf(folder):
    """Path to the booklet PDF in `folder`, or None (preferring obvious names)."""
    if not folder:
        return None
    pdfs = _files_in(folder, {".pdf"})
    if not pdfs:
        return None
    return _pick_by_name(pdfs, PDF_NAMES) or max(pdfs, key=lambda f: f.stat().st_size)


# --------------------------------- GUI ------------------------------------ #

class AlbumSearchApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(APP_NAME)
        self.geometry("860x460")
        self.minsize(640, 360)

        self.rows = []
        self.csv_path = None
        self.library_root = self._config_root()
        self._scanning = False
        self._scan_result = None
        self._item_paths = {}      # tree item id -> album folder path
        self._sort_state = {}      # column -> ascending? (for header click toggle)
        self._art_cache = {}       # album path -> cover thumbnail (also keeps Tk refs alive)
        self._current_pdf = None   # PDF for the selected album, or None
        self._settings_win = None  # the Settings Toplevel, while open
        self.art_width = self._config_art_width()
        self.scroll_speed = self._config_int("scroll_speed", DEFAULT_SCROLL_SPEED,
                                             MIN_SCROLL_SPEED, MAX_SCROLL_SPEED)
        self._scroll_factor = self.scroll_speed / SCROLL_DIVISOR
        self._scroll_accum = 0.0   # fractional wheel motion carried between events
        self._grid_cards = {}      # album path -> grid tile frame
        self._grid_selected = None # album path selected in grid view
        self.deepscan = bool(load_config().get("deepscan", True))  # on by default

        self._build_menu()
        self._build_ui()
        self._load_initial_csv()

    @staticmethod
    def _config_root():
        root = load_config().get("library_root")
        return Path(root) if root and Path(root).is_dir() else None

    @staticmethod
    def _config_art_width() -> int:
        return AlbumSearchApp._config_int("art_width", DEFAULT_ART_WIDTH,
                                          MIN_ART_WIDTH, MAX_ART_WIDTH)

    @staticmethod
    def _config_int(key, default, lo, hi) -> int:
        try:
            v = int(load_config().get(key, default))
        except (TypeError, ValueError):
            return default
        return max(lo, min(hi, v))

    @staticmethod
    def _config_view() -> str:
        v = load_config().get("view", VIEW_LIST)
        return v if v in (VIEW_LIST, VIEW_GRID) else VIEW_LIST

    def _build_menu(self):
        """A menubar plus the native macOS Settings… item (⌘,) in the app menu."""
        self.config(menu=tk.Menu(self))
        # On macOS, defining this command makes Tk add "Settings…" to the app menu.
        try:
            self.createcommand("tk::mac::ShowPreferences", self.open_settings)
        except tk.TclError:
            pass

    def _build_ui(self):
        pad = {"padx": 8, "pady": 6}

        top = ttk.Frame(self)
        top.pack(fill="x", **pad)

        ttk.Label(top, text="Search:").pack(side="left")
        self.query_var = tk.StringVar()
        self.query_var.trace_add("write", lambda *_: self.do_search())
        entry = ttk.Entry(top, textvariable=self.query_var)
        entry.pack(side="left", fill="x", expand=True, padx=6)
        entry.bind("<Return>", lambda _e: self.do_search())
        entry.focus_set()

        ttk.Button(top, text="Search", command=self.do_search).pack(side="left")
        ttk.Button(top, text=" ▶ ",
                   command=self._play_in_foobar).pack(side="left", padx=(6, 0))

        opts = ttk.Frame(self)
        opts.pack(fill="x", padx=8)

        self.field_var = tk.StringVar(value="both")
        ttk.Label(opts, text="Match on:").pack(side="left")
        for label, val in (("Both", "both"), ("Artist", "artist"), ("Album", "album")):
            ttk.Radiobutton(opts, text=label, value=val,
                            variable=self.field_var,
                            command=self.do_search).pack(side="left", padx=2)

        ttk.Label(opts, text="   Min match %:").pack(side="left")
        self.threshold_var = tk.IntVar(value=DEFAULT_THRESHOLD)
        ttk.Spinbox(opts, from_=0, to=100, increment=5, width=5,
                    textvariable=self.threshold_var,
                    command=self.do_search).pack(side="left")

        # Right-aligned cluster, left→right: Album art toggle, Refresh, Load CSV…, Open PDF.
        right = ttk.Frame(opts)
        right.pack(side="right")
        self.show_art_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(right, text="Album art", variable=self.show_art_var,
                        command=self._toggle_art).pack(side="left", padx=(0, 10))
        self.refresh_btn = ttk.Button(right, text="Refresh", command=self.refresh)
        self.refresh_btn.pack(side="left", padx=2)
        ttk.Button(right, text="Load CSV…", command=self.choose_csv).pack(side="left", padx=2)
        self.pdf_btn = ttk.Button(right, text="Open PDF", state="disabled",
                                  command=self._open_pdf)
        self.pdf_btn.pack(side="left", padx=2)

        # Status bar, pinned to the bottom so the results area fills above it.
        self.status = tk.StringVar(value="")
        ttk.Label(self, textvariable=self.status, anchor="w").pack(
            side="bottom", fill="x", padx=10, pady=(0, 6))

        # Results area: a detailed list (Treeview) and an album-art grid that
        # share the same space; the view switch in Settings picks which shows.
        self.view_var = tk.StringVar(value=self._config_view())
        self._card_bg = self.cget("bg")
        self._card_sel_bg = "#cce4ff"

        self.results = ttk.Frame(self)
        self.results.pack(fill="both", expand=True, **pad)

        self._build_list_view(self.results)
        self._build_grid_view(self.results)
        self._show_view()

    def _build_list_view(self, parent):
        # The tree's built-in "#0" column holds the album-art thumbnail and sits
        # before Artist; it's shown only when "Album art" is on.
        self.list_frame = ttk.Frame(parent)

        cols = ("score", "artist", "album", "year", "tracks", "location")
        self._headings = {
            "score": "Match %", "artist": "Artist", "album": "Album",
            "year": "Year", "tracks": "Tracks", "location": "Location",
        }
        widths = {"score": 70, "artist": 180, "album": 320, "year": 55,
                  "tracks": 60, "location": 130}

        self._style = ttk.Style(self)
        self.tree = ttk.Treeview(self.list_frame, columns=cols,
                                 show="tree headings", selectmode="browse")
        self.tree.heading("#0", text="Art")
        self.tree.column("#0", width=self.art_width, minwidth=self.art_width,
                         stretch=False, anchor="center")
        for c in cols:
            # Clicking a header sorts by that column (toggling asc/desc).
            self.tree.heading(c, text=self._headings[c],
                              command=lambda c=c: self._sort_by(c))
            anchor = "center" if c in ("score", "year", "tracks") else "w"
            self.tree.column(c, width=widths[c], anchor=anchor,
                             stretch=(c == "album"))
        vsb = ttk.Scrollbar(self.list_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        self.list_frame.rowconfigure(0, weight=1)
        self.list_frame.columnconfigure(0, weight=1)

        self.tree.bind("<Double-1>", self._reveal_in_finder)
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self._bind_wheel(self.tree, self.tree)
        self._apply_art_visibility()  # honour the (default-on) toggle

    def _build_grid_view(self, parent):
        self.grid_frame = ttk.Frame(parent)
        self.grid_canvas = tk.Canvas(self.grid_frame, highlightthickness=0,
                                     yscrollincrement=8, bg=self._card_bg)
        gvsb = ttk.Scrollbar(self.grid_frame, orient="vertical",
                             command=self.grid_canvas.yview)
        self.grid_canvas.configure(yscrollcommand=gvsb.set)
        self.grid_canvas.grid(row=0, column=0, sticky="nsew")
        gvsb.grid(row=0, column=1, sticky="ns")
        self.grid_frame.rowconfigure(0, weight=1)
        self.grid_frame.columnconfigure(0, weight=1)

        self.grid_inner = ttk.Frame(self.grid_canvas)
        self._grid_window = self.grid_canvas.create_window(
            (0, 0), window=self.grid_inner, anchor="nw")
        # Reflow tiles when the canvas is resized; keep the scrollregion in sync.
        self.grid_canvas.bind("<Configure>", self._on_grid_configure)
        self.grid_inner.bind(
            "<Configure>",
            lambda _e: self.grid_canvas.configure(scrollregion=self.grid_canvas.bbox("all")))
        self._bind_wheel(self.grid_canvas, self.grid_canvas)

    def _show_view(self):
        """Pack whichever results view is active and hide the other."""
        if self.view_var.get() == VIEW_GRID:
            self.list_frame.pack_forget()
            self.grid_frame.pack(fill="both", expand=True)
        else:
            self.grid_frame.pack_forget()
            self.list_frame.pack(fill="both", expand=True)

    # ------------------------------ actions ------------------------------- #

    def _load_initial_csv(self):
        # Show whatever database we already have. The library is only (re)scanned
        # when the user clicks Refresh — never automatically on startup.
        path = find_csv()
        if path:
            self._set_csv(path)
            self.status.set(self.status.get() + "  Click 'Refresh' to rescan.")
        else:
            self.status.set("No database yet. Click 'Refresh' to scan your music library.")

        # Remember a likely library root for when the user does click Refresh.
        if not self.library_root:
            self.library_root = infer_library_root(self.rows)

    def _set_csv(self, path: Path):
        try:
            self.rows = load_albums(path)
        except Exception as exc:
            messagebox.showerror("Error", f"Could not read CSV:\n{exc}")
            return
        self.csv_path = path
        self._art_cache = {}  # data changed; drop stale cover thumbnails
        self.do_search()

    def choose_csv(self):
        path = filedialog.askopenfilename(
            title="Choose albums CSV",
            filetypes=[("CSV files", "*.csv"), ("All files", "*.*")])
        if path:
            self._set_csv(Path(path))

    # ------------------------------ refresh ------------------------------- #

    def refresh(self):
        """Rescan the music library, rebuild the database, and reload it."""
        if self._scanning:
            return
        root = self.library_root
        if not root or not root.is_dir():
            chosen = filedialog.askdirectory(title="Choose your music library folder")
            if not chosen:
                return
            root = Path(chosen)
            self.library_root = root
            update_config(library_root=str(root))

        self._scanning = True
        self._scan_result = None
        self.refresh_btn.config(state="disabled")
        deep = " (deep scan)" if self.deepscan else ""
        self.status.set(f"Scanning {root}{deep} … this can take a moment.")
        threading.Thread(target=self._scan_worker, args=(root, self.deepscan),
                         daemon=True).start()
        self.after(150, self._poll_scan)

    def _scan_worker(self, root: Path, deepscan: bool):
        """Runs off the main thread; touches no tkinter state."""
        try:
            rows = scan_library(root, deepscan=deepscan)
            out = APP_SUPPORT / CSV_NAME
            write_csv(out, rows)
            self._scan_result = ("ok", out, rows)
        except Exception as exc:  # surfaced on the main thread by _poll_scan
            self._scan_result = ("err", exc, None)

    def _poll_scan(self):
        if self._scan_result is None:
            self.after(150, self._poll_scan)
            return
        status, payload, rows = self._scan_result
        self._scanning = False
        self.refresh_btn.config(state="normal")
        if status == "err":
            messagebox.showerror("Refresh failed", f"Could not scan the library:\n{payload}")
            self.status.set("Refresh failed.")
            return
        self.rows = rows
        self.csv_path = payload
        self._art_cache = {}  # rescanned library; drop stale cover thumbnails
        if self.library_root:
            update_config(library_root=str(self.library_root))
        self.do_search()

    def do_search(self, *_):
        self._reset_sort_indicators()

        if not self.rows:
            self._render_results([], None)
            return  # keep whatever status is set (e.g. "no albums.csv found").

        query = self.query_var.get().strip()

        # No query: the search box is empty, so show the whole database.
        if not query:
            self._render_results(self.rows, None)
            n = len(self.rows)
            self.status.set(f"Showing all {n} album{'s' if n != 1 else ''}{self._source()}. "
                            f"Double-click a row to reveal in Finder.")
            return

        field = self.field_var.get()
        threshold = self.threshold_var.get()

        scored = []
        for row in self.rows:
            artist = row.get("artist", "")
            album = row.get("album", "")
            if field == "artist":
                s = score(query, artist)
            elif field == "album":
                s = score(query, album)
            else:
                s = max(score(query, artist), score(query, album),
                        score(query, f"{artist} {album}"))
            if s >= threshold:
                scored.append((s, row))

        scored.sort(key=lambda x: x[0], reverse=True)
        self._render_results([row for _, row in scored], [s for s, _ in scored])

        n = len(scored)
        self.status.set(f"{n} match{'es' if n != 1 else ''} ≥ {threshold}%{self._source()}. "
                        f"Double-click a row to reveal in Finder.")

    def _render_results(self, rows, scores=None):
        """Render `rows` into whichever view is active, and reset the selection."""
        if self.view_var.get() == VIEW_GRID:
            self._render_grid(rows, scores)
        else:
            self._render_list(rows, scores)
        self._refresh_pdf_button()

    def _source(self) -> str:
        """ ' — from <csv path>' suffix, so the status always shows the data source."""
        return f" — from {self.csv_path}" if self.csv_path else ""

    def _render_list(self, rows, scores=None):
        """Fill the table with `rows`; `scores` (if given) goes in the Match % column."""
        for item in self.tree.get_children():
            self.tree.delete(item)
        self._item_paths = {}
        show_art = self.show_art_var.get()
        for i, row in enumerate(rows):
            s = "" if scores is None else f"{scores[i]:g}"
            path = row.get("path", "")
            img = self._thumb_for(path) if show_art else ""
            item = self.tree.insert("", "end", image=img, values=(
                s, row.get("artist", ""), row.get("album", ""),
                row.get("year", ""), row.get("track_count", ""),
                row.get("location", "")))
            self._item_paths[item] = path

    def _render_grid(self, rows, scores=None):
        """Fill the grid view with one album-art tile per row."""
        for w in self.grid_inner.winfo_children():
            w.destroy()
        self._grid_cards = {}
        self._grid_selected = None
        for row in rows:
            path = row.get("path", "")
            self._make_card(row, path)
        self._reflow_grid()
        self.grid_canvas.yview_moveto(0.0)

    def _make_card(self, row, path):
        tile = self.art_width
        card = tk.Frame(self.grid_inner, bd=1, relief="flat", bg=self._card_bg)
        # Fixed tile×tile art area so empty ("No art") tiles match cover tiles.
        holder = tk.Frame(card, width=tile, height=tile, bg=self._card_bg)
        holder.pack_propagate(False)
        holder.pack()
        img = self._thumb_for(path)
        art = tk.Label(holder, image=img, bg=self._card_bg)
        if not img:
            art.config(text="No art", fg="#888")
        art.pack(expand=True)
        caption = f"{row.get('artist', '')}\n{row.get('album', '')}"
        cap = tk.Label(card, text=caption.strip(), bg=self._card_bg,
                       wraplength=tile, justify="center")
        cap.pack(fill="x")
        for w in (card, holder, art, cap):
            w.bind("<Button-1>", lambda _e, p=path: self._grid_select(p))
            w.bind("<Double-1>", lambda _e, p=path: self._grid_open(p))
            self._bind_wheel(w, self.grid_canvas)
        self._grid_cards[path] = card

    def _selected_path(self):
        """Filesystem path of the currently selected album, or None (either view)."""
        if self.view_var.get() == VIEW_GRID:
            return self._grid_selected or None
        sel = self.tree.selection()
        if not sel:
            return None
        return self._item_paths.get(sel[0]) or None

    # ------------------------------- grid view ---------------------------- #

    def _on_grid_configure(self, _event=None):
        # Match the inner frame's width to the canvas and reflow the tiles.
        self.grid_canvas.itemconfigure(self._grid_window,
                                       width=self.grid_canvas.winfo_width())
        self._reflow_grid()

    def _reflow_grid(self):
        """Lay tiles out in as many columns as fit the canvas width."""
        if not self._grid_cards:
            self.grid_canvas.configure(scrollregion=(0, 0, 0, 0))
            return
        col_w = self.art_width + GRID_GAP
        avail = max(self.grid_canvas.winfo_width(), col_w)
        cols = max(1, avail // col_w)
        for i, card in enumerate(self._grid_cards.values()):
            r, c = divmod(i, cols)
            card.grid(row=r, column=c, padx=GRID_GAP // 2, pady=GRID_GAP // 2,
                      sticky="n")
        self.grid_inner.update_idletasks()
        self.grid_canvas.configure(scrollregion=self.grid_canvas.bbox("all"))

    def _set_card_colors(self, path, selected):
        card = self._grid_cards.get(path)
        if not card:
            return
        bg = self._card_sel_bg if selected else self._card_bg
        card.config(bg=bg, relief="solid" if selected else "flat")

        def recolor(widget):
            for child in widget.winfo_children():
                child.config(bg=bg)
                recolor(child)
        recolor(card)

    def _grid_select(self, path):
        if self._grid_selected and self._grid_selected in self._grid_cards:
            self._set_card_colors(self._grid_selected, False)
        self._grid_selected = path
        self._set_card_colors(path, True)
        self._refresh_pdf_button()

    def _grid_open(self, path):
        self._grid_select(path)
        if path:
            os.system(f'open -R {self._shquote(path)}')

    # ----------------------------- wheel scroll --------------------------- #

    def _bind_wheel(self, widget, target):
        widget.bind("<MouseWheel>", lambda e: self._wheel(e, target))

    def _wheel(self, event, target):
        """Scroll `target` at the user's chosen speed, accumulating fractions."""
        self._scroll_accum += event.delta * self._scroll_factor
        steps = int(self._scroll_accum)
        if steps:
            self._scroll_accum -= steps
            target.yview_scroll(-steps, "units")
        return "break"

    # ------------------------------ sorting ------------------------------- #

    def _sort_by(self, col):
        """Sort table rows by `col`, toggling ascending/descending on each click."""
        ascending = self._sort_state.get(col, True)
        numeric = col in ("score", "year", "tracks")

        def key(item):
            v = self.tree.set(item, col)
            if numeric:
                try:
                    return (0, float(v))
                except ValueError:
                    return (1, 0.0)  # blanks/non-numbers sort last
            return (0, normalize(v))

        items = sorted(self.tree.get_children(""), key=key, reverse=not ascending)
        for index, item in enumerate(items):
            self.tree.move(item, "", index)

        # Remember the next direction, and show an arrow on the active column.
        self._sort_state = {col: not ascending}
        for c in self.tree["columns"]:
            arrow = ("  ▲" if ascending else "  ▼") if c == col else ""
            self.tree.heading(c, text=self._headings[c] + arrow)

    def _reset_sort_indicators(self):
        """Drop sort arrows/state (the rows have been replaced by a fresh search)."""
        self._sort_state = {}
        for c in self.tree["columns"]:
            self.tree.heading(c, text=self._headings[c])

    # --------------------------- album art / pdf -------------------------- #

    def _on_select(self, _event=None):
        """Treeview <<TreeviewSelect>> handler."""
        self._refresh_pdf_button()

    def _refresh_pdf_button(self):
        """Enable/disable the Open PDF button for the current selection."""
        path = self._selected_path()
        self._current_pdf = find_pdf(path) if path else None
        self.pdf_btn.config(state="normal" if self._current_pdf else "disabled")

    def _toggle_art(self):
        """Show or hide the art column (driven by the 'Album art' checkbox)."""
        self._apply_art_visibility()
        self.do_search()  # repopulate so thumbnails are added or dropped

    def _apply_art_visibility(self):
        """Match the art column's visibility and row height to the toggle."""
        if self.show_art_var.get():
            self.tree.config(show="tree headings")
            self._style.configure("Treeview", rowheight=self.art_width)
        else:
            self.tree.config(show="headings")
            self._style.configure("Treeview", rowheight=ROW_HEIGHT)

    def _thumb_for(self, path):
        """Cached cover thumbnail (an ImageTk image) for `path`, or "" if none."""
        if not path:
            return ""
        if path not in self._art_cache:
            photo = ""
            img_path = find_album_art(path)
            if img_path:
                try:
                    im = Image.open(img_path)
                    thumb = self.art_width - ART_PADDING
                    im.thumbnail((thumb, thumb))
                    photo = ImageTk.PhotoImage(im)
                except Exception:
                    photo = ""
            self._art_cache[path] = photo
        return self._art_cache[path]

    def _open_pdf(self):
        if not self._current_pdf:
            self.status.set("No PDF found for this album.")
            return
        os.system(f'open {self._shquote(str(self._current_pdf))}')

    # ------------------------------ settings ------------------------------ #

    def open_settings(self):
        """Show the Settings window (reused if already open)."""
        win = self._settings_win
        if win is not None and win.winfo_exists():
            win.lift()
            win.focus_set()
            return

        win = tk.Toplevel(self)
        self._settings_win = win
        win.title("Settings")
        win.resizable(False, False)
        win.transient(self)

        frm = ttk.Frame(win, padding=16)
        frm.pack(fill="both", expand=True)

        # View mode.
        ttk.Label(frm, text="View:").grid(row=0, column=0, sticky="w")
        view_var = tk.StringVar(value=self.view_var.get())
        ttk.Radiobutton(frm, text="Detailed list", value=VIEW_LIST,
                        variable=view_var).grid(row=0, column=1, sticky="w", padx=(8, 0))
        ttk.Radiobutton(frm, text="Album art grid", value=VIEW_GRID,
                        variable=view_var).grid(row=1, column=1, sticky="w", padx=(8, 0))

        # Album art width.
        ttk.Label(frm, text="Album art width (px):").grid(row=2, column=0, sticky="w",
                                                          pady=(12, 0))
        width_var = tk.IntVar(value=self.art_width)
        ttk.Spinbox(frm, from_=MIN_ART_WIDTH, to=MAX_ART_WIDTH, increment=10,
                    width=6, textvariable=width_var).grid(row=2, column=1, sticky="w",
                                                          padx=(8, 0), pady=(12, 0))
        ttk.Label(frm, foreground="#777",
                  text=f"Default {DEFAULT_ART_WIDTH}. Range {MIN_ART_WIDTH}–{MAX_ART_WIDTH}."
                  ).grid(row=3, column=1, sticky="w")

        # Scrolling speed.
        ttk.Label(frm, text="Scrolling speed:").grid(row=4, column=0, sticky="w",
                                                     pady=(12, 0))
        speed_var = tk.IntVar(value=self.scroll_speed)
        ttk.Scale(frm, from_=MIN_SCROLL_SPEED, to=MAX_SCROLL_SPEED, length=160,
                  variable=speed_var,
                  command=lambda v: speed_var.set(round(float(v)))).grid(
                      row=4, column=1, sticky="w", padx=(8, 0), pady=(12, 0))
        ttk.Label(frm, foreground="#777",
                  text=f"Slower & smoother ← → faster. Default {DEFAULT_SCROLL_SPEED}."
                  ).grid(row=5, column=1, sticky="w")

        # Deep scan (affects the next Refresh).
        ttk.Label(frm, text="Library scan:").grid(row=6, column=0, sticky="w",
                                                  pady=(12, 0))
        deep_var = tk.BooleanVar(value=self.deepscan)
        ttk.Checkbutton(frm, text="Deep scan (read every track)",
                        variable=deep_var).grid(row=6, column=1, sticky="w",
                                                padx=(8, 0), pady=(12, 0))
        ttk.Label(frm, foreground="#777",
                  text="Aggregates composer + album & track artists into Artist.\n"
                       "Slower; applies on the next Refresh."
                  ).grid(row=7, column=1, sticky="w")

        btns = ttk.Frame(frm)
        btns.grid(row=8, column=0, columnspan=2, sticky="e", pady=(16, 0))

        def apply_and_close():
            try:
                width = int(width_var.get())
            except (tk.TclError, ValueError):
                width = self.art_width
            try:
                speed = int(speed_var.get())
            except (tk.TclError, ValueError):
                speed = self.scroll_speed
            self.apply_settings(width, speed, view_var.get(), bool(deep_var.get()))
            win.destroy()

        ttk.Button(btns, text="Cancel", command=win.destroy).pack(side="right",
                                                                  padx=(6, 0))
        ttk.Button(btns, text="OK", command=apply_and_close).pack(side="right")
        win.bind("<Return>", lambda _e: apply_and_close())
        win.bind("<Escape>", lambda _e: win.destroy())
        win.update_idletasks()
        win.focus_set()

    def apply_settings(self, art_width, scroll_speed, view, deepscan):
        """Persist and apply the Settings values, then re-render the active view."""
        art_width = max(MIN_ART_WIDTH, min(MAX_ART_WIDTH, int(art_width)))
        if art_width != self.art_width:
            self.art_width = art_width
            self._art_cache = {}  # cached thumbnails were sized to the old width
            self.tree.column("#0", width=art_width, minwidth=art_width)

        self.scroll_speed = max(MIN_SCROLL_SPEED, min(MAX_SCROLL_SPEED, int(scroll_speed)))
        self._scroll_factor = self.scroll_speed / SCROLL_DIVISOR

        if view not in (VIEW_LIST, VIEW_GRID):
            view = VIEW_LIST
        self.view_var.set(view)

        self.deepscan = bool(deepscan)

        update_config(art_width=self.art_width, scroll_speed=self.scroll_speed,
                      view=view, deepscan=self.deepscan)
        self._apply_art_visibility()
        self._show_view()
        self.do_search()

    def _reveal_in_finder(self, _event):
        path = self._selected_path()
        if path:
            os.system(f'open -R {self._shquote(path)}')

    def _play_in_foobar(self):
        path = self._selected_path()
        if not path:
            self.status.set("Select an album first, then click Play.")
            return
        # Hand the album folder to foobar2000 via LaunchServices. Whether it
        # replaces the current playlist or appends is governed by foobar's own
        # default open-action preference.
        rc = os.system(f'open -b {FOOBAR_BUNDLE_ID} {self._shquote(path)}')
        if rc != 0:
            messagebox.showerror(
                "foobar2000 not found",
                "Could not launch foobar2000.\n\n"
                "Make sure foobar2000 is installed in /Applications.")

    @staticmethod
    def _shquote(s: str) -> str:
        return "'" + s.replace("'", "'\\''") + "'"


def main():
    AlbumSearchApp().mainloop()


if __name__ == "__main__":
    main()