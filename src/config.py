#!/usr/bin/env python3
"""Shared configuration and constants for Clean Media services."""
from __future__ import annotations

import logging
import os
import re
import sys

# ============================================================================
# File Extensions
# ============================================================================

VIDEO_EXT = frozenset({".mkv", ".mp4", ".avi", ".mov", ".m4v", ".wmv"})
SUBTITLE_EXT = frozenset({".srt", ".sub", ".idx", ".vtt", ".ass", ".ssa"})
IMAGE_EXT = frozenset({".jpg", ".jpeg", ".png", ".gif", ".bmp"})

# Files to always delete.
#
# .txt is here because nothing on the volume ever justified keeping one. All 9
# present on 2026-12-06, classified by CONTENT: 5 were bare attribution
# ("Torrent Downloaded From UIndex.org"), 3 were adverts (a Telegram channel,
# uploader holiday greetings, PirateBay/KAT links), and 1 was a MediaInfo dump
# behind a promo header, every field of which ffprobe reads back off the mkv
# (see video_probe). None carried a magnet for the release it sat in, which
# would have been worth keeping for re-seeding, and none was a sidecar for an
# adjacent media file. September's audit found 56 and every one held a magnet
# advertising OTHER releases.
#
# Leaving .txt out of every set meant a TV-shaped folder's .txt was skipped by
# BOTH passes and lived forever: 96 of the 99 UNEXPECTED entries in a single
# day's log were these files, which is most of why healthy runs looked
# unhealthy. Deletes go through safe_delete (send2trash), so a wrong call is
# recoverable from the Trash. (CLEAN-28)
# .mp3 and .website added on Steve's instruction 2026-12-06. The two on the
# volume were "Ripper Street/theme.mp3" and a "Ninite K-Lite Codecs ...
# .website" shortcut. NOTE, and it is the reason this is flagged in the commit:
# theme.mp3 in a show folder is a real Plex feature (local theme music), so
# deleting .mp3 wholesale gives that up. Steve asked for it knowing the only
# .mp3 present was that one file.
JUNK_EXT = frozenset({".ds_store", ".rar", ".r00", ".r01", ".sfv", ".nzb", ".par2",
                      ".srr", ".txt", ".mp3", ".website"})

# TV-specific: keep these as sidecars.
#
# .txt is deliberately NOT here. A sidecar is parsed, show-matched and filed
# exactly like an episode, so it can mint a show folder with no media anywhere
# near it. Uploaders plant advertising .txt files inside release folders, and
# one of them became a show: spam for Rosewood was filed as
# "Club Friday The Series - Unhappy Birthday (2021)/Season 01/
#  Club.Friday.The.Series.-.Unhappy.Birthday.(2021).S01E01.Episode.1.txt"
# with an episode title attached (CLEAN-16).
#
# The extension bought nothing: of all 56 .txt files on the volume, every one
# contained a magnet link and not a single one sat beside media with a matching
# stem. .nfo and subtitles stay, because those do accompany real media.
TV_SIDECAR_EXT = SUBTITLE_EXT | frozenset({".nfo"})

# Movie-specific: delete these (they're usually release info)
MOVIE_DELETE_EXT = JUNK_EXT | frozenset({".nfo", ".txt"})

# Sample/junk filename patterns
SAMPLE_PATTERNS = ("sample", "proof", "trailer")

# A real episode is never this small; a genuine sample/trailer/proof clip is.
# Size is the DECISIVE guard for sample detection so a legitimate episode whose
# title merely contains "sample"/"proof"/"trailer" as a substring (e.g.
# "Bulletproof", "Proof of Concept", "Nacho Sampler") is never deleted.
SAMPLE_MAX_BYTES = 100 * 1024 * 1024  # 100 MB

# Subdirectory names containing subtitles
SUBS_FOLDER_NAMES = frozenset({"subs", "subtitles", "sub"})

# ============================================================================
# Parsing Patterns
# ============================================================================

NOISE_PREFIX_PATTERNS = [
    r"^www\.UIndex\.org\s*-\s*",
    # Handle bracketed prefixes like [YTS], [rartv], etc.
    r"^\[(?:tgx|rartv|rarbg|eztv|yts|yify)\][\s._-]*",
    # Any leading bracket whose contents look like a site domain, so a new
    # tracker does not need adding to the list above: [Torrentcouch.Com],
    # [Torrentcouch Com], [www.Site.org]. Matched on the TLD-ish token after a
    # dot or space, which leaves a non-domain bracket such as "[2019]" alone.
    # Without this, "[Torrentcouch.Com].Gotham.S04E19.mp4" parsed to the show
    # "[Torrentcouch Com] Gotham", TVMaze could not match it, the files were
    # filed under that junk name, and every later run saw them as already
    # placed. 22 Gotham season 4 episodes sat stranded beside the real show
    # with no warning logged (CLEAN-10).
    r"^\[[^\]]*[.\s](?:com|net|org|to|tv|me|cc|io|se|ws|ag|eu|info|biz|xyz)\s*\][\s._-]*",
    # Handle unbracketed prefixes like rarbg-, yts., etc.
    r"^(?:tgx|rartv|rarbg|eztv|yts|yify|eztv\.re)[\s._-]+",
    r"^www\.",
]

# Quality markers to strip from movie titles
QUALITY_MARKERS = [
    r"2160p", r"1080p", r"720p", r"480p", r"4K", r"UHD",
    r"BluRay", r"BDRip", r"BRRip", r"WEB-?DL", r"WEBRip", r"HDRip",
    r"DVDRip", r"DVDSCR", r"CAM", r"TS", r"TC", r"HDTV",
    r"x264", r"x265", r"H\.?264", r"H\.?265", r"HEVC", r"AVC",
    r"AAC", r"AC3", r"DTS", r"DD5\.?1", r"FLAC", r"Atmos",
    r"REMUX", r"PROPER", r"REPACK", r"EXTENDED", r"UNRATED",
    r"DIRECTORS\.?CUT", r"THEATRICAL", r"IMAX",
    r"10bit", r"HDR", r"HDR10", r"DV", r"DoVi",
]

# ============================================================================
# Incremental ("recent files only") mode
# ============================================================================

# Default time window for --recent: only files modified within the last hour
# are processed. Watcher-triggered runs use this so a single new download is
# organized in seconds instead of re-walking/re-checking the whole library.
DEFAULT_RECENT_WINDOW = "60m"

_DURATION_UNITS = {
    "s": 1,
    "m": 60,
    "h": 60 * 60,
    "d": 24 * 60 * 60,
}

_RE_DURATION = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([smhd]?)\s*$", re.IGNORECASE)


def parse_duration(text: str) -> float:
    """Parse a human duration like "1h", "30m", "90s", "2d" into seconds.

    A bare number with no unit is interpreted as seconds ("3600" == "1h").
    Accepts an optional decimal (e.g. "1.5h"). Raises ValueError on anything
    unparseable so a typo'd watcher flag fails loudly rather than silently
    disabling the time-window filter.

    Args:
        text: Duration string (e.g. "1h", "45m", "2d", "3600").

    Returns:
        The duration in seconds as a float.

    Raises:
        ValueError: If the string is not a recognized duration.
    """
    m = _RE_DURATION.match(text or "")
    if not m:
        raise ValueError(
            f"Invalid duration {text!r}; expected forms like '1h', '30m', '90s', '2d', or a bare number of seconds"
        )
    value = float(m.group(1))
    unit = m.group(2).lower() or "s"
    return value * _DURATION_UNITS[unit]


# ============================================================================
# qBittorrent integration
# ============================================================================
# Before renaming a downloaded file, CleanMedia asks qBittorrent who owns it:
#   * a COMPLETED torrent  -> remove it from the client (data kept) so the move
#     doesn't yank a seeded file out from under qBittorrent, then rename;
#   * an INCOMPLETE torrent -> flag the file as a "possible zombie", leave it;
#   * no torrent            -> rename as normal.
# See src/qbittorrent.py. All settings are env-overridable. Defaults assume the
# Web UI on localhost:8080 with "Bypass authentication for clients on localhost"
# enabled (no credentials needed).


def _env_flag(name: str, default: bool) -> bool:
    """Read a boolean-ish env var. Unset -> default; "0"/"false"/"no"/"off"/""
    -> False; anything else -> True."""
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() not in ("0", "false", "no", "off", "")


# Audio/subtitle track-default pass (BaseCleanService._process_audio_tracks).
# DISABLED by default as of 2026-08-22: Plex now picks the English audio track
# itself, so the audio half is redundant, and the subtitle half was not working
# in practice. The code is kept, not deleted — flip this back on with
# AUDIO_TRACKS_ENABLED=1 if Plex's behaviour changes or the subtitle logic is
# fixed. Disabling also removes the pass's cost, which is the dominant per-run
# cost of a clean: it spawns `mkvmerge -J` on EVERY in-window MKV just to read
# track metadata, whether or not anything needs changing (the mkvpropedit writes
# are idempotent and rare; the probes are neither).
AUDIO_TRACKS_ENABLED = _env_flag("AUDIO_TRACKS_ENABLED", False)

QBIT_ENABLED = _env_flag("QBIT_ENABLED", True)
QBIT_HOST = os.environ.get("QBIT_HOST", "localhost")
QBIT_PORT = int(os.environ.get("QBIT_PORT", "8080"))
QBIT_USER = os.environ.get("QBIT_USER") or None
QBIT_PASS = os.environ.get("QBIT_PASS") or None
QBIT_TIMEOUT = float(os.environ.get("QBIT_TIMEOUT", "5"))

# Undo-journal retention (src/journal_retention.py). Each committed run trashes
# its own service's journals older than this many days from the root it
# cleaned. Steve, 2026-10-28: "only keep 3 days worth of undos". 0 turns
# retention off.
JOURNAL_KEEP_DAYS = float(os.environ.get("JOURNAL_KEEP_DAYS", "3"))

# Plex rescan notification (see src/plex.py). Self-gating: with no PLEX_TOKEN
# the notification is a no-op, exactly as TMDB lookup is without TMDB_API_KEY,
# so this costs nothing until a token is put in the gitignored cleanMedia/.env.
# launchd does not read a shell profile, so exporting it in ~/.zprofile will
# NOT reach the watcher (see CLEAN-6).
PLEX_TOKEN = os.environ.get("PLEX_TOKEN") or None
PLEX_BASE_URL = os.environ.get("PLEX_BASE_URL", "http://127.0.0.1:32400")
PLEX_TIMEOUT = float(os.environ.get("PLEX_TIMEOUT", "5"))
# Whole-pass ceiling. A notification is a courtesy to Plex and must never hold
# up, or appear to hang, a run that has already finished moving files.
PLEX_NOTIFY_BUDGET = float(os.environ.get("PLEX_NOTIFY_BUDGET", "20"))
# Past this many touched directories in one section, ask for a single section
# scan instead. Cheaper than hundreds of requests, and strictly more thorough.
PLEX_MAX_TARGETED_SCANS = int(os.environ.get("PLEX_MAX_TARGETED_SCANS", "20"))


# ============================================================================
# Logging Setup
# ============================================================================

_LOG_FORMAT = "%(asctime)s - %(levelname)s - %(message)s"
_configured_loggers: set[str] = set()


def get_logger(name: str) -> logging.Logger:
    """Get or create a logger with consistent configuration.
    
    Args:
        name: Logger name (e.g., "clean-tv", "clean-movie")
        
    Returns:
        Configured logger instance.
    """
    logger = logging.getLogger(name)
    
    # Only configure once per logger name
    if name not in _configured_loggers:
        logger.setLevel(logging.INFO)
        logger.handlers.clear()
        
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(logging.Formatter(_LOG_FORMAT))
        logger.addHandler(handler)
        
        # Prevent propagation to root logger
        logger.propagate = False
        _configured_loggers.add(name)
    
    return logger
