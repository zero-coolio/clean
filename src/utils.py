#!/usr/bin/env python3
"""Shared utilities for Clean Media services."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from pathlib import Path

from .config import NOISE_PREFIX_PATTERNS, SUBTITLE_EXT


# A possessive or contraction suffix: the one or two letters after an
# apostrophe, ending the word. Anchored on both sides, so a longer run after the
# apostrophe (O'Brien, D'Artagnan) is not matched and keeps its capital.
_RE_APOSTROPHE_SUFFIX = re.compile(r"(?<=[A-Za-z])'([A-Za-z]{1,2})\b")


def title_case(text: str) -> str:
    """Title-case `text` without capitalizing after an apostrophe.

    str.title() treats every non-alpha character as a word break, so an
    apostrophe starts a new "word" and the letter after it is capitalized:

        eater's guide to the world  ->  Eater'S Guide To The World
        don't look up               ->  Don'T Look Up
        ocean's eleven              ->  Ocean'S Eleven

    That reached the filesystem. A clean-movie run proposed the folder
    "Eater'S Guide To The World (2020)".

    Only a one or two letter run after the apostrophe is lowered, which covers
    every English possessive and contraction ('s, 't, 'll, 're, 've, 'd, 'm).
    Anything longer is part of the name, so O'Brien and D'Artagnan are left
    alone rather than becoming O'brien and D'artagnan.

    There is deliberately no acronym exception. The movie parser used to keep
    any all-caps word of four characters or fewer as-is, on the theory that it
    was an acronym like FBI or CIA. Length is a poor proxy for that: it also
    catches the short words of a shouty release name, so "THE DARK KNIGHT" came
    out as "THE DARK Knight", capitalizing by accident exactly the words a
    title normally would not. Steve's call (2026-09-17) was to drop the rule
    rather than keep a heuristic that is wrong more often than right. The cost
    is real and accepted: "FBI" now becomes "Fbi". A curated list of known
    acronyms would be the way back, not a length test.

    Args:
        text: String to title-case. Whitespace is normalized to single spaces.

    Returns:
        The title-cased string.
    """
    words = []
    for word in text.split():
        titled = word.title()
        words.append(_RE_APOSTROPHE_SUFFIX.sub(
            lambda m: "'" + m.group(1).lower(), titled))
    return " ".join(words)


def normalize_unicode_separators(s: str) -> str:
    """Normalize unicode dashes and whitespace.
    
    Args:
        s: Input string.
        
    Returns:
        Normalized string with standard dashes and single spaces.
    """
    s = s.replace("\u2013", "-").replace("\u2014", "-")  # En-dash, em-dash
    s = s.replace("\u00A0", " ")  # Non-breaking space
    s = re.sub(r"\s+", " ", s)
    return s.strip()


def strip_noise_prefix(name: str) -> str:
    """Remove common torrent site prefixes from a filename.
    
    Args:
        name: Filename or folder name.
        
    Returns:
        Name with prefixes like [rartv], www.site.org, etc. removed.
    """
    s = normalize_unicode_separators(name)
    for pat in NOISE_PREFIX_PATTERNS:
        s = re.sub(pat, "", s, flags=re.IGNORECASE)
    return s.lstrip()


# Language tags that positively mark a subtitle as NOT English. Only these
# justify deleting one; anything untagged is kept (see is_english_subtitle).
# ISO 639-1/2 codes plus the names release groups actually use.
_FOREIGN_SUBTITLE_TAGS = (
    "spa", "spanish", "esp", "castellano", "latino",
    "fre", "fra", "french", "francais",
    "ger", "deu", "german", "deutsch",
    "ita", "italian", "italiano",
    "por", "portuguese", "portugues", "brazilian",
    "rus", "russian",
    "chi", "zho", "chinese", "mandarin", "cantonese",
    "jpn", "jap", "japanese",
    "kor", "korean",
    "ara", "arabic", "heb", "hebrew", "hin", "hindi", "tam", "tel", "urd",
    "dut", "nld", "dutch", "swe", "swedish", "dan", "danish",
    "nor", "norwegian", "fin", "finnish", "ice", "isl",
    "pol", "polish", "cze", "ces", "czech", "slo", "slovak",
    "hun", "hungarian", "rom", "ron", "romanian", "bul", "bulgarian",
    "gre", "ell", "greek", "tur", "turkish",
    "tha", "thai", "vie", "vietnamese", "ind", "indonesian", "may", "malay",
    "ukr", "ukrainian", "srp", "serbian", "hrv", "croatian", "slv", "slovenian",
    "cat", "catalan", "baq", "eus", "glg", "galician",
    "per", "fas", "farsi", "persian", "ben", "bengali", "mar", "marathi",
)

_RE_FOREIGN_TAG = re.compile(
    r"(?:^|[.\s_\-\[\(])(" + "|".join(_FOREIGN_SUBTITLE_TAGS) + r")(?:$|[.\s_\-\]\)0-9])",
    re.IGNORECASE,
)

# Two-letter ISO 639-1 codes, which releases do use ("Letterkenny.S05E01.fr.srt").
# These are recognised ONLY as the last token of the stem, optionally trailed by
# a forced/SDH marker, because two letters collide with ordinary words: ".it."
# or ".no." appearing anywhere would condemn "Show.It.Is" and "Just.Say.No".
#
# "it", "no", "id", "he", "ms", "ta", "te", "ml" are left out altogether: they
# are common English words or, for "hi", ambiguous with hearing-impaired. Their
# three-letter forms (ita, nor, ind, heb, may, tam, tel, mal, hin) are in the
# list above and still match anywhere, so nothing is actually unreachable.
_FOREIGN_2LETTER = (
    "fr", "es", "de", "pt", "ru", "ja", "ko", "zh", "nl", "sv", "da", "fi",
    "pl", "tr", "el", "cs", "hu", "ro", "vi", "uk", "sr", "hr", "ar", "bg",
    "sk", "sl", "ca", "fa", "bn", "lt", "lv", "et",
)

_RE_FOREIGN_2LETTER = re.compile(
    r"[.\s_\-\[\(](" + "|".join(_FOREIGN_2LETTER) + r")"
    r"(?:[.\s_\-](?:forced|sdh|hi|cc))?[\]\)]?$",
    re.IGNORECASE,
)


def _has_foreign_language_tag(stem: str) -> bool:
    """True when the name positively names a non-English language.

    Delimiter-anchored for the same reason the English test is: a substring
    search would match "spa" inside "Spartacus" and "ita" inside "Capital",
    and a wrong hit here deletes a file.
    """
    return bool(_RE_FOREIGN_TAG.search(stem) or _RE_FOREIGN_2LETTER.search(stem))


def is_english_subtitle(name: str) -> bool:
    """Check if a subtitle filename indicates English language.
    
    Uses filename heuristics only, not content inspection.
    
    Args:
        name: Filename to check.
        
    Returns:
        True if the file appears to be an English subtitle.
        
    Examples:
        >>> is_english_subtitle("movie.eng.srt")
        True
        >>> is_english_subtitle("movie.spa.srt")
        False
        >>> is_english_subtitle("English.srt")
        True
    """
    lower = name.lower()
    
    # Must be a subtitle file
    if not any(lower.endswith(ext) for ext in SUBTITLE_EXT):
        return False
    
    stem = Path(name).stem.lower()
    
    # Filenames that are just "English.srt" or start with "English"
    if stem in ("english", "eng", "en"):
        return True
    if stem.startswith(("english", "eng.", "en.")):
        return True
    
    # SDH/HI English subtitles like "SDH.eng.HI.srt". Delimiter-anchored: a
    # bare `"eng" in stem` matched any episode title containing those letters,
    # so "A Devilish Challenge" counted as English and "Hell Hath No Fury" did
    # not, and that accident decided which subtitles were deleted. Same class
    # of bug as SAMPLE_PATTERNS matching "Bulletproof". (CLEAN-29)
    if re.search(r"(?:^|[.\s_\-\[\(])(eng|english)(?:$|[.\s_\-\]\)])", stem):
        return True
    
    # Language markers in filename
    markers = [
        ".en.", ".eng.", ".english.",
        "_en.", "_eng.", "-en.", "-eng.",
        "(en)", "[en]", "(eng)", "[eng]",
        " english",
    ]
    
    for m in markers:
        if m in lower:
            return True
    
    # Suffix patterns
    if lower.endswith((".en.srt", ".eng.srt", ".english.srt")):
        return True

    # No language tag at all: KEEP IT. The caller deletes on
    # `not is_english_subtitle(...)`, so returning False here meant "delete",
    # and an untagged .srt is the normal shape of a release's own English
    # subtitles. On 2026-12-06 that silently trashed 15 Hell's Kitchen
    # subtitles, every one of them English, named by CleanMedia itself.
    #
    # base.py's call site already documents this contract ("is_english_subtitle
    # returns True for an UNTAGGED file, so a plain movie.srt is treated as
    # English and kept"); the implementation simply never matched it. Only a
    # POSITIVELY identified foreign tag is a reason to delete, which is the
    # safe direction for a function wired to a delete. (CLEAN-29, Steve: "keep
    # english subtitle files")
    if _has_foreign_language_tag(stem):
        return False
    return True


def sha1sum(path: Path, limit_bytes: int = 1024 * 1024) -> str:
    """Compute SHA1 hash of the first N bytes of a file.
    
    Args:
        path: Path to file.
        limit_bytes: Maximum bytes to read (default 1MB).
        
    Returns:
        Hex-encoded SHA1 hash.
    """
    h = hashlib.sha1()
    with path.open("rb") as f:
        h.update(f.read(limit_bytes))
    return h.hexdigest()


def _files_equal(a: Path, b: Path, chunk_size: int = 1024 * 1024) -> bool:
    """Stream two files in lockstep and compare them chunk-by-chunk.

    Bounded memory: only one chunk per file is held at a time, so this works on
    multi-GB videos without loading them into RAM. Early-exits on the first
    differing byte, so files that share a size but diverge are rejected as soon
    as they differ — only genuinely identical files are read to the end.

    Args:
        a: First file path.
        b: Second file path.
        chunk_size: Bytes to read per file per iteration (default 1 MB).

    Returns:
        True if the files are byte-for-byte identical.
    """
    with a.open("rb") as fa, b.open("rb") as fb:
        while True:
            chunk_a = fa.read(chunk_size)
            chunk_b = fb.read(chunk_size)
            if chunk_a != chunk_b:
                return False
            if not chunk_a:  # both reached EOF together
                return True


def same_content(a: Path, b: Path, logger=None) -> bool:
    """Check whether two files have byte-identical content.

    This guards a near-irreversible delete path — the caller trashes the source
    when this returns True — so it must never yield a false positive. Strategy:

      1. Size mismatch → definitely different (cheap, rejects most pairs).
      2. Same size → stream both files and compare in full (see _files_equal).

    The full compare early-exits on the first differing byte, so distinct files
    that merely share a size are rejected cheaply; only true duplicates are read
    to the end. A previous version hashed only the first 1 MB, which meant two
    different episodes with identical size and matching headers could collide
    and be falsely deduped and deleted. The full compare closes that hole.

    Args:
        a: First file path.
        b: Second file path.
        logger: Optional logger for diagnostics.

    Returns:
        True only if the files are byte-for-byte identical.
    """
    try:
        size_a, size_b = a.stat().st_size, b.stat().st_size
        if size_a != size_b:
            if logger:
                logger.debug(
                    "same_content: size differs (%d != %d), not a duplicate: %s vs %s",
                    size_a, size_b, a, b,
                )
            return False
        equal = _files_equal(a, b)
        if logger:
            if equal:
                logger.debug("same_content: byte-identical (%d bytes): %s == %s", size_a, a, b)
            else:
                logger.warning(
                    "same_content: same size (%d bytes) but content differs — NOT a duplicate: %s vs %s",
                    size_a, a, b,
                )
        return equal
    except OSError as e:
        if logger:
            logger.debug("Error comparing %s and %s: %s", a, b, e)
        return False


def same_path(a: Path, b: Path) -> bool:
    """Check if two paths point to the same filesystem location.

    Uses os.path.samefile() which compares inode + device numbers, so it
    correctly handles case-insensitive filesystems (macOS HFS+/APFS) where
    'Its.Always.Sunny.mp4' and 'its.always.sunny.mp4' are the same file but
    Path.resolve() returns different strings.

    Falls back to normalised string comparison when either path doesn't exist.

    Args:
        a: First path.
        b: Second path.

    Returns:
        True if both paths refer to the same filesystem object.
    """
    try:
        return os.path.samefile(a, b)
    except OSError:
        # One or both paths don't exist yet — compare normalised strings
        return os.path.normcase(str(a.absolute())) == os.path.normcase(str(b.absolute()))


def unique_path(p: Path) -> Path:
    """Generate a unique path by appending (alt N) suffix if needed.
    
    Args:
        p: Desired path.
        
    Returns:
        Original path if available, otherwise path with (alt), (alt 2), etc.
    """
    if not p.exists():
        return p
    
    base = p.stem
    ext = p.suffix
    i = 1
    
    while True:
        suffix = "alt" if i == 1 else f"alt {i}"
        alt = p.with_name(f"{base} ({suffix}){ext}")
        if not alt.exists():
            return alt
        i += 1


def safe_move(
    src: Path,
    dst: Path,
    commit: bool,
    journal: list[dict],
    logger=None,
    touch_parent_depth: int = 2,
) -> None:
    """Safely move a file, using copy+delete if rename fails.

    Args:
        src: Source file path.
        dst: Destination file path.
        commit: If False, only log the operation without executing.
        journal: List to append operation record to.
        logger: Optional logger for status messages.
        touch_parent_depth: How many levels up from the destination file to
            touch the folder timestamp. Default is 2, which for TV shows
            touches the show folder (root/ShowName/Season XX/file.mkv -> ShowName).
            Set to 0 to disable.

    Raises:
        FileExistsError: If destination already exists (commit runs only).
    """
    if not commit:
        # Dry run. A conflict-resolution delete of `dst` was only logged, not
        # performed, so `dst` is still on disk and the guard below would fire
        # on a move that is perfectly valid for the real run. Checking it here
        # aborted whole previews at the first replace-conflict. The guard
        # protects actual moves, so it belongs after this return.
        return

    if dst.exists():
        raise FileExistsError(f"Destination exists: {dst}")

    dst.parent.mkdir(parents=True, exist_ok=True)

    try:
        os.rename(src, dst)
    except OSError:
        # Cross-device move: copy then delete
        with src.open("rb") as rf, dst.open("wb") as wf:
            shutil.copyfileobj(rf, wf)
        src.unlink(missing_ok=True)

    journal.append({"op": "move", "src": str(src), "dst": str(dst)})

    # Update the containing folder's timestamp
    if touch_parent_depth > 0:
        folder_to_touch = dst.parent
        for _ in range(touch_parent_depth - 1):
            if folder_to_touch.parent.exists():
                folder_to_touch = folder_to_touch.parent
            else:
                break
        touch_folder(folder_to_touch)


def safe_delete(
    path: Path,
    commit: bool,
    journal: list[dict],
    logger=None,
) -> None:
    """Move a file or directory to the system Trash instead of permanent deletion.

    Falls back to permanent deletion if send2trash is unavailable.

    Args:
        path: Path to delete.
        commit: If False, only log the operation without executing.
        journal: List to append operation record to.
        logger: Optional logger for status messages.
    """
    if not commit:
        return

    try:
        from send2trash import send2trash
        send2trash(str(path))
        journal.append({"op": "trash", "path": str(path)})
    except ImportError:
        if logger:
            logger.warning("send2trash not available — falling back to permanent delete: %s", path)
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
        else:
            path.unlink(missing_ok=True)
        journal.append({"op": "delete", "path": str(path)})


def undo_from_journal(journal_path: Path, logger=None) -> None:
    """Undo operations from a journal file.
    
    Processes the journal in reverse order, undoing moves and
    logging deleted files (which cannot be recovered).
    
    Args:
        journal_path: Path to the .jsonl journal file.
        logger: Optional logger for status messages.
    """
    if not journal_path.exists():
        if logger:
            logger.error("Journal file not found: %s", journal_path)
        return
    
    entries = []
    with journal_path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                entries.append(json.loads(line))
    
    # Reverse order for undo
    for entry in reversed(entries):
        op = entry.get("op")
        
        if op == "move":
            src = Path(entry["src"])
            dst = Path(entry["dst"])
            
            if dst.exists():
                if logger:
                    logger.info("UNDO MOVE: %s -> %s", dst, src)
                src.parent.mkdir(parents=True, exist_ok=True)
                try:
                    os.rename(dst, src)
                except OSError:
                    with dst.open("rb") as rf, src.open("wb") as wf:
                        shutil.copyfileobj(rf, wf)
                    dst.unlink(missing_ok=True)
            else:
                if logger:
                    logger.warning("UNDO SKIP (dst missing): %s", dst)
        
        elif op in ("delete", "trash"):
            path = entry.get("path")
            if logger:
                logger.warning("CANNOT UNDO %s: %s", op.upper(), path)

        elif op == "qbit_remove":
            # The data was kept (deleteFiles=false), but re-adding the torrent
            # to qBittorrent is not automatable here — surface it for the user.
            if logger:
                logger.warning(
                    "CANNOT UNDO QBIT_REMOVE: torrent %r (%s) was removed from "
                    "qBittorrent; re-add it manually if you want to resume seeding",
                    entry.get("name", "?"), entry.get("hash", "?"),
                )
    
    if logger:
        logger.info("Undo complete from: %s", journal_path)


def touch_folder(folder: Path) -> None:
    """Update a folder's modification timestamp to current time.

    This is useful for signaling to media servers (like Plex) that
    content in this folder has changed.

    Args:
        folder: Path to the folder to touch.
    """
    if folder.exists() and folder.is_dir():
        import time
        current_time = time.time()
        os.utime(folder, (current_time, current_time))


def cleanup_empty_dirs(root: Path, commit: bool, logger=None) -> None:
    """Remove empty directories and 'screens' folders BELOW root.

    `root` itself is never removed, however empty it looks. os.walk includes it,
    so this used to delete the watch directory out from under the run: the very
    next thing `run` does is open its journal inside root, which then raised
    FileNotFoundError and took the whole run down with it. That was the June
    2026 Hornblower run whose journal silently never appeared, and it became
    reachable in ordinary runs once .txt became junk (CLEAN-28), because a
    folder holding nothing but adverts now empties itself.

    Deleting the directory a caller handed us is also just wrong: it is the
    watch root, owned by the user, not an artifact of the release being
    unpacked.

    Args:
        root: Root directory to clean. Never itself removed.
        commit: If False, only log without deleting.
        logger: Optional logger for status messages.
    """
    root = Path(root)
    try:
        root_key = root.resolve()
    except OSError:
        root_key = root

    for dirpath, _, _ in os.walk(root, topdown=False):
        p = Path(dirpath)

        try:
            if p.resolve() == root_key:
                continue
        except OSError:
            if p == root:
                continue
        
        # Delete screens directories
        if "screens" in p.name.lower():
            if logger:
                logger.info("DELETE SCREENS DIR: %s", p)
            if commit:
                shutil.rmtree(p, ignore_errors=True)
            continue
        
        # Delete empty directories
        try:
            visible = [f for f in p.iterdir() if not f.name.startswith(".")]
        except FileNotFoundError:
            continue
        
        if not visible:
            if logger:
                logger.info("DELETE EMPTY DIR: %s", p)
            if commit:
                shutil.rmtree(p, ignore_errors=True)
