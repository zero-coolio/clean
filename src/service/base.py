#!/usr/bin/env python3
"""Base service class for Clean Media services."""
from __future__ import annotations

import json
import os
import re
import time
from abc import ABC, abstractmethod
from datetime import datetime
from logging import Logger
from pathlib import Path

from ..config import VIDEO_EXT, SAMPLE_PATTERNS, SAMPLE_MAX_BYTES, JOURNAL_KEEP_DAYS
from ..journal_retention import prune_journals
from ..audio_tracks import check_mkvtoolnix_installed, set_track_defaults
from ..conflict_policy import Candidate, ConflictRule, choose_winner
from ..part_marker import part_number
from ..qbittorrent import QbitReaper
from ..show_sidecars import is_show_sidecar
from ..video_probe import video_height
from ..utils import (
    cleanup_empty_dirs,
    is_english_subtitle,
    same_content,
    same_path,
    safe_delete,
    safe_move,
    undo_from_journal,
)


class BaseCleanService(ABC):
    """Abstract base class for media cleaning services.
    
    Provides common functionality for file operations, duplicate handling,
    folder tracking, and journal management. Subclasses implement media-specific
    parsing and path building.
    """
    
    # Subclasses should set this
    SERVICE_NAME = "clean"

    # Which library's conflict rule this service uses. QUALITY is the default
    # because it is the conservative one: a service that forgets to declare
    # cannot silently trade picture quality for a later mtime. TV overrides it.
    # See conflict_policy and CLEAN-21.
    CONFLICT_RULE = ConflictRule.QUALITY
    
    def __init__(self, logger: Logger) -> None:
        """Initialize the service.
        
        Args:
            logger: Logger instance for this service.
        """
        self._logger = logger
        self._source_folders: set[Path] = set()
        # Built once per run() — see _make_qbit_reaper. None when qBittorrent
        # integration is disabled or the client is unreachable.
        self._qbit: QbitReaper | None = None
        # See _incumbent_for (CLEAN-22). Rebuilt per run().
        self._claimed: dict[Path, tuple[Candidate, Path]] = {}
    
    # =========================================================================
    # Abstract methods - subclasses must implement
    # =========================================================================
    
    @abstractmethod
    def parse_media_info(self, name: str) -> tuple | None:
        """Parse media information from a filename or folder name.
        
        Args:
            name: Filename or folder name to parse.
            
        Returns:
            Tuple of parsed info (structure depends on subclass) or None.
        """
        pass
    
    @abstractmethod
    def build_video_dest(self, root: Path, parsed: tuple, ext: str) -> Path:
        """Build the canonical destination path for a video file.
        
        Args:
            root: Root media directory.
            parsed: Parsed media info from parse_media_info().
            ext: File extension.
            
        Returns:
            Destination path.
        """
        pass
    
    @abstractmethod
    def build_sidecar_dest(self, root: Path, parsed: tuple, original_name: str) -> Path:
        """Build the destination path for a sidecar file.
        
        Args:
            root: Root media directory.
            parsed: Parsed media info from parse_media_info().
            original_name: Original sidecar filename.
            
        Returns:
            Destination path.
        """
        pass
    
    @abstractmethod
    def is_clean_folder_name(self, folder_name: str) -> bool:
        """Check if a folder follows the clean naming convention.
        
        Args:
            folder_name: Folder name to check.
            
        Returns:
            True if the folder name is clean/organized.
        """
        pass
    
    @abstractmethod
    def is_release_folder_name(self, folder_name: str) -> bool:
        """Check if a folder looks like a release/wrapper folder.
        
        Args:
            folder_name: Folder name to check.
            
        Returns:
            True if the folder appears to be a release folder.
        """
        pass
    
    @abstractmethod
    def get_video_extensions(self) -> frozenset[str]:
        """Get the set of video file extensions to process."""
        pass
    
    @abstractmethod
    def get_sidecar_extensions(self) -> frozenset[str]:
        """Get the set of sidecar file extensions to process."""
        pass
    
    @abstractmethod
    def get_delete_extensions(self) -> frozenset[str]:
        """Get the set of file extensions to always delete."""
        pass
    
    # =========================================================================
    # Common functionality
    # =========================================================================
    
    def is_sample_file(self, path: Path) -> bool:
        """Check if a file is a sample, proof, or trailer.

        Size is the decisive guard: a real episode is always larger than
        SAMPLE_MAX_BYTES (100 MB), so a legitimate episode whose title merely
        contains "sample"/"proof"/"trailer" (e.g. "Bulletproof",
        "Proof of Concept", "Nacho Sampler") can never be classified as a
        sample and deleted. Only small files are considered at all.

        Args:
            path: File path to check.

        Returns:
            True if the file appears to be a sample.
        """
        # A genuine sample is tiny; never treat a full-size file as a sample.
        try:
            if path.stat().st_size >= SAMPLE_MAX_BYTES:
                return False
        except OSError:
            return False

        lowered = path.name.lower()

        # Small + sample-ish filename
        if any(pattern in lowered for pattern in SAMPLE_PATTERNS):
            return True

        # Small + sitting in a Sample/ folder
        if path.parent.name.lower() in ("sample", "samples"):
            return True

        return False
    
    @staticmethod
    def _is_recent(path: Path, cutoff: float | None) -> bool:
        """Return True if the file should be processed given an mtime cutoff.

        With no cutoff (manual full run) every file qualifies. Otherwise a file
        qualifies only if its OWN mtime is at or after the cutoff. We deliberately
        key off the file's mtime, never the folder's: a freshly downloaded episode
        dropped into an OLD, already-organized show folder must still be processed,
        and an old file inside a brand-new release folder must NOT resurrect.

        A file we cannot stat is treated as recent (fail-open) so the incremental
        path never silently skips something the full path would have handled.

        Args:
            path: File to test.
            cutoff: Unix mtime threshold (seconds), or None to accept everything.

        Returns:
            True if the file is within the window (or there is no window).
        """
        if cutoff is None:
            return True
        try:
            return path.stat().st_mtime >= cutoff
        except OSError:
            return True

    def _needs_processing(self, rel_path) -> bool:
        """Return True if the path's SHAPE says clean still has work to do.

        The structural counterpart to `_is_recent`, and the reason structural
        mode cannot silently drop a slow download the way the mtime window does.
        Deliberately abstract: the answer depends on the library layout a
        service produces, and guessing wrong is worse than not answering. The TV
        tier-2 test keys on an SxxExx stem, so applying it to a movie library
        would mark every movie as unfinished work on every run.

        Args:
            rel_path: Path RELATIVE to the library root (see intake_filter).

        Returns:
            True if the file should be handed to process_file.

        Raises:
            NotImplementedError: if this service has no structural mode. Only
                reachable when a caller passes structural=True, so services that
                never use it (e.g. transcode) are unaffected.
        """
        raise NotImplementedError(
            f"{type(self).__name__} has no structural intake filter; "
            "run it with --since/--recent, or give it one in intake_filter."
        )

    def _before_run(self, root: Path, commit: bool, journal: list[dict]) -> None:
        """Hook called before the main file walk. Override in subclasses for pre-processing."""
        pass

    def track_folder(self, folder: Path) -> None:
        """Track a folder as potentially needing cleanup.

        Args:
            folder: Folder to track.
        """
        self._source_folders.add(folder)
    
    def track_folders_without_media(self, root: Path) -> None:
        """Track folders that have structure but no media files.
        
        Args:
            root: Root directory to scan.
        """
        if not root.exists():
            return
        
        for entry in root.iterdir():
            if not entry.is_dir():
                continue
            
            has_nested = False
            has_media = False
            
            for dirpath, dirnames, filenames in os.walk(entry):
                if dirnames:
                    has_nested = True
                for fn in filenames:
                    if Path(fn).suffix.lower() in VIDEO_EXT:
                        has_media = True
                        break
                if has_media:
                    break
            
            if entry.exists() and has_nested and not has_media:
                self._source_folders.add(entry)
    
    def report_remaining_folders(self, root: Path) -> None:
        """Report non-clean folders that still exist after processing.
        
        Args:
            root: Root directory (excluded from report).
        """
        if not self._source_folders:
            self._logger.info("No non-clean folders were tracked.")
            return
        
        still_exist = [
            folder for folder in self._source_folders
            if folder.exists() and folder != root
        ]
        
        if still_exist:
            self._logger.warning("\n=== NON-CLEAN FOLDERS STILL EXIST ===")
            self._logger.warning("The following %d folder(s) still exist:", len(still_exist))
            for folder in sorted(still_exist):
                self._logger.warning("  - %s", folder)
            self._logger.warning("====================================\n")
        else:
            self._logger.info("All non-clean folders were successfully deleted.")
    
    def _note_in_library(self, parsed: tuple, commit: bool) -> None:
        """Hook: a video for `parsed` is now in the library (filed, already in
        place, or a duplicate/conflict where the library copy stays). No-op
        here; the TV service records it in the shared cache (CLEAN-25)."""
        return None

    def undo(self, journal_path: Path) -> None:
        """Undo operations from a journal file.
        
        Args:
            journal_path: Path to journal file.
        """
        undo_from_journal(journal_path, logger=self._logger)
    
    def resolve_show_sidecar_dest(
        self, path: Path, root: Path, dest: Path | None
    ) -> Path | None:
        """Where a show-level sidecar belongs, or None if it cannot be placed.

        Default: nowhere. A library with no concept of a show folder (movies)
        has no home for theme.mp3, and returning None makes it reported rather
        than moved or deleted. The TV service overrides this. (CLEAN-29)
        """
        return None

    def process_file(
        self,
        path: Path,
        root: Path,
        commit: bool,
        journal: list[dict],
        quarantine: Path | None,
        unexpected: list[str],
        dest: Path | None = None,
    ) -> None:
        """Process a single file.
        
        Args:
            path: File to process.
            root: Root media directory.
            commit: If True, apply changes.
            journal: Operation journal.
            quarantine: Optional quarantine directory.
            unexpected: List to append unexpected file reports to.
        """
        name = path.name
        ext = path.suffix.lower()
        
        # Skip journal files
        if name.startswith(f".{self.SERVICE_NAME}-journal"):
            return
        
        # Track non-clean folders
        try:
            rel_parts = path.parent.relative_to(root).parts if path.parent != root else ()
        except ValueError:
            rel_parts = ()
        
        if rel_parts:
            top_level = root / rel_parts[0]
            if self.is_release_folder_name(top_level.name):
                self.track_folder(top_level)
        
        if len(rel_parts) >= 2:
            if not self.is_clean_folder_name(path.parent.name):
                self.track_folder(path.parent)
        
        # Screens directory content
        if "screens" in str(path.parent).lower():
            self._logger.info("DELETE SCREENS FILE: %s", path)
            safe_delete(path, commit, journal, self._logger)
            unexpected.append(f"{path} (screens-folder content)")
            return
        
        # Samples, proofs, trailers
        if self.is_sample_file(path):
            if quarantine is not None:
                quarantine.mkdir(parents=True, exist_ok=True)
                dst = quarantine / name
                self._logger.info("QUARANTINE SAMPLE: %s -> %s", path, dst)
                try:
                    safe_move(path, dst, commit, journal, self._logger)
                except FileExistsError:
                    self._logger.warning("SAMPLE DEST EXISTS, DELETING SOURCE: %s", path)
                    safe_delete(path, commit, journal, self._logger)
            else:
                self._logger.info("DELETE SAMPLE: %s", path)
                safe_delete(path, commit, journal, self._logger)
            unexpected.append(f"{path} (sample)")
            return
        
        # Show-level sidecars (theme.mp3) are filed under the show folder
        # itself, not a Season folder, and must be checked BEFORE the junk
        # rules: .mp3 is junk, and theme.mp3 is a working Plex feature that
        # would otherwise be deleted on its way past. (CLEAN-29)
        if is_show_sidecar(name):
            show_dest = self.resolve_show_sidecar_dest(path, root, dest)
            if show_dest is None:
                self._logger.warning(
                    "SKIP (show sidecar, show folder unresolved): %s", path
                )
                unexpected.append(f"{path} (show sidecar, unplaced)")
                return
            if same_path(path, show_dest):
                self._logger.info("OK (already placed): %s", path)
                return
            if show_dest.exists():
                self._logger.info(
                    "DUPLICATE SHOW SIDECAR: %s already at %s — deleting source",
                    path, show_dest,
                )
                safe_delete(path, commit, journal, self._logger)
                return
            self._logger.info("MOVE SHOW SIDECAR: %s -> %s", path, show_dest)
            if commit:
                show_dest.parent.mkdir(parents=True, exist_ok=True)
            if not self.is_clean_folder_name(path.parent.name):
                self.track_folder(path.parent)
            safe_move(path, show_dest, commit, journal, self._logger,
                      touch_parent_depth=1)
            return

        # Files to always delete
        if ext in self.get_delete_extensions():
            self._logger.info("DELETE AUX: %s", path)
            safe_delete(path, commit, journal, self._logger)
            return
        
        # Image files
        from ..config import IMAGE_EXT
        if ext in IMAGE_EXT:
            self._logger.info("DELETE IMAGE FILE: %s", path)
            safe_delete(path, commit, journal, self._logger)
            unexpected.append(f"{path} (image)")
            return
        
        # Try to parse media info
        parsed = self._try_parse_media(path, root)

        # Handle video and sidecar files
        video_exts = self.get_video_extensions()
        sidecar_exts = self.get_sidecar_extensions()

        if ext in video_exts or ext in sidecar_exts:
            # Discard a non-English subtitle WHEREVER it is found (CLEAN-24).
            # This used to be gated on _is_in_release_context, so one sitting
            # loose in an already-organized folder was filed instead. Several
            # then targeted the same destination name and destroyed each other:
            # on Jungle Cruise a 4,290 byte file replaced a 111,510 byte one
            # because collision order decided, not content. Steve does not want
            # these kept, so discarding them early removes both the clutter and
            # the collisions, since the colliding files stop existing first.
            #
            # is_english_subtitle returns True for an UNTAGGED file, so a plain
            # "movie.srt" is treated as English and kept. Only a positively
            # identified foreign tag is discarded, which is the safe direction.
            if ext in sidecar_exts and not is_english_subtitle(name):
                self._logger.info("DELETE NON-ENGLISH SUBTITLE: %s", path)
                safe_delete(path, commit, journal, self._logger)
                unexpected.append(f"{path} (non-English subtitle)")
                return

            if not parsed:
                self._logger.warning("SKIP (unparsed media): %s", path)
                unexpected.append(f"{path} (unparsed media)")
                return

            # Build destination (use explicit dest root if provided, else same as source root)
            dest_root = dest if dest is not None else root
            if ext in video_exts:
                dest = self.build_video_dest(dest_root, parsed, ext)
            else:
                dest = self.build_sidecar_dest(dest_root, parsed, name)
            
            if commit:
                dest.parent.mkdir(parents=True, exist_ok=True)

            is_video = ext in video_exts

            # Already in correct location
            if same_path(path, dest):
                self._logger.info("OK (already placed): %s", path)
                if is_video:
                    self._note_in_library(parsed, commit)
                return
            
            # Handle duplicates
            if dest.exists() and same_content(path, dest, self._logger):
                self._logger.info("DUPLICATE: %s matches %s — deleting source", path, dest)
                safe_delete(path, commit, journal, self._logger)
                if is_video:
                    self._note_in_library(parsed, commit)
                return
            
            # Destination conflict with DIFFERENT content (the same_content
            # branch above already handled byte-identical duplicates). The
            # survivor is chosen by `conflict_policy.choose_winner` under THIS
            # service's CONFLICT_RULE: newest for TV, highest quality for
            # movies (CLEAN-21). The loser is trashed, not unlinked, so a wrong
            # call is recoverable from the Trash. Under the TV rule a
            # newer-but-worse release wins, and `decision.is_downgrade` says so
            # loudly, because that loss must never be silent.
            #
            # Note what this branch is. "Same destination" does not imply "same
            # episode" — only that the two resolved the same way. When
            # show/episode resolution goes wrong, every mis-resolved file
            # funnels into one destination range and this branch deletes the
            # incumbent each time: on 2026-08-19 a placeholder show-name parse
            # mapped four seasons of X-Men Evolution onto nine destinations and
            # 27 distinct episodes died here. Root causes are guarded elsewhere
            # (`_PLACEHOLDER_SHOW_NAMES`, `_canonical_show`), but this stays the
            # blast-radius multiplier for any future resolution bug. Log loudly.
            incumbent = self._incumbent_for(dest)
            if incumbent is not None:
                dst_cand, dst_path = incumbent
                # A file claiming to be one PART of a work must never be
                # resolved by a rule built to choose between two copies of the
                # same thing. Red Dwarf: The Promised Land shipped in two
                # parts, both parsed to one destination, and 625 MB of a 1.3 GB
                # feature was trashed with a log line that read like routine
                # housekeeping. Every signal the rule inspects said
                # "duplicate": same title, year, resolution, similar size.
                #
                # Only the ARRIVING file can be asked. By now the first part
                # has been renamed to "Title (Year).mkv" and its own marker is
                # gone, so the incumbent cannot answer. A byte-identical
                # duplicate was already handled above, so reaching here with a
                # part marker means genuinely different content. Refuse, report,
                # leave it alone: that loses nothing, where guessing lost half
                # a film. (CLEAN-23)
                src_part = part_number(path.name)
                if src_part is not None:
                    self._logger.warning(
                        "REFUSE PART COLLISION: %s claims part %d and %s is "
                        "already occupied; these may be different parts of one "
                        "work, not duplicates. Left in place.",
                        path, src_part, dest,
                    )
                    unexpected.append(
                        f"{path} (claims part {src_part}, destination occupied)"
                    )
                    return

                src_stat = path.stat()
                src_cand = Candidate(video_height(path, self._logger),
                                     src_stat.st_mtime, src_stat.st_size)
                decision = choose_winner(src_cand, dst_cand, self.CONFLICT_RULE)
                # A downgrade is the known cost of recency-wins. Say so on its
                # own line and put it in the run summary, so trading picture
                # quality for a later mtime is always visible after the fact.
                if decision.is_downgrade:
                    self._logger.warning(
                        "QUALITY DOWNGRADE: %s keeps the lower-resolution file: %s",
                        decision.reason, dst_path,
                    )
                    unexpected.append(
                        f"{dst_path} (quality downgrade: {decision.reason})"
                    )

                if decision.winner == "source":
                    self._logger.warning(
                        "CONFLICT: %s, trashing dest and replacing (%d vs %d bytes): %s",
                        decision.reason, src_cand.size, dst_cand.size, dst_path,
                    )
                    safe_delete(dst_path, commit, journal, self._logger)
                else:
                    self._logger.warning(
                        "CONFLICT: %s, keeping dest, trashing source (%d vs %d bytes): %s",
                        decision.reason, dst_cand.size, src_cand.size, path,
                    )
                    safe_delete(path, commit, journal, self._logger)
                    if is_video:
                        self._note_in_library(parsed, commit)
                    return

            # qBittorrent: remove a completed torrent (keeping its data) before
            # we move its file; skip files owned by an incomplete torrent
            # ("possible zombie") so we never rename a still-downloading file.
            if self._qbit is not None:
                should_move, skip_reason = self._qbit.clear_to_move(path, commit, journal)
                if not should_move:
                    unexpected.append(f"{path} ({skip_reason})")
                    return

            # Move the file
            self._logger.info("MOVE: %s -> %s", path, dest)
            if not self.is_clean_folder_name(path.parent.name):
                self.track_folder(path.parent)
            # Record the claim BEFORE moving, so a dry run (where the move does
            # not happen) still knows this destination is taken. In commit mode
            # the file really lands there and dest.exists() answers first, so
            # this map is simply unused. (CLEAN-22)
            self._claim(dest, path)
            safe_move(path, dest, commit, journal, self._logger)
            if is_video:
                self._note_in_library(parsed, commit)
            return
        
        # Unknown file in a release folder - delete it
        parsed_parent = self.parse_media_info(path.parent.name)
        if parsed_parent is not None:
            self._logger.info("DELETE RELEASE FOLDER JUNK: %s", path)
            safe_delete(path, commit, journal, self._logger)
            unexpected.append(f"{path} (release folder junk)")
            return
        
        self._logger.info("SKIP (unknown ext, not in release folder): %s", path)
        unexpected.append(f"{path} (unknown)")
    
    def _try_parse_media(self, path: Path, root: Path) -> tuple | None:
        """Try to parse media info from file, parent, and grandparent.
        
        Args:
            path: File path.
            root: Root directory.
            
        Returns:
            Parsed info or None.
        """
        from ..config import SUBS_FOLDER_NAMES
        
        # Try the filename first. It is the stronger signal: it travels with the
        # file, whereas a folder only records where someone last dropped it.
        parsed = self.parse_media_info(path.name)
        if parsed:
            return parsed

        # Fall back to the folder, but only where the filename has not already
        # claimed to be something else. See _folder_fallback_allowed.
        parsed = self.parse_media_info(path.parent.name)
        if parsed and self._folder_fallback_allowed(path, path.parent.name):
            return parsed

        # Try grandparent for Subs/ folders
        in_subs_folder = path.parent.name.lower() in SUBS_FOLDER_NAMES
        if in_subs_folder and len(path.parents) >= 2:
            grandparent = path.parents[1].name
            parsed = self.parse_media_info(grandparent)
            if parsed and self._folder_fallback_allowed(path, grandparent):
                return parsed

        return None

    def _folder_fallback_allowed(self, path: Path, folder_name: str) -> bool:
        """May `folder_name` supply the title for `path`, the filename having failed?

        Base allows it, preserving the behaviour every service had before this
        hook existed. Override where a filename that disagrees with its folder
        should be believed over it, rather than silently renamed to match.

        Args:
            path: The file being named.
            folder_name: The ancestor folder that parsed successfully.

        Returns:
            True to accept the folder's title for this file.
        """
        return True
    
    def _incumbent_for(self, dest: Path) -> "tuple[Candidate, Path] | None":
        """Whatever already holds `dest`, on disk or claimed earlier this run.

        A dry run moves nothing, so when two source files both resolve to one
        destination the second used to find it empty and no conflict was
        reported. The preview therefore under-counted every delete of that
        kind: on the 2026-10-13 archive sweep it said 2 conflicts and the
        commit run performed 48. A preview that under-reports deletions is
        worse than no preview, because it is trusted. (CLEAN-22)

        Args:
            dest: The destination being claimed.

        Returns:
            `(candidate, path)` for the current holder, or None when the
            destination is genuinely free. `path` is where the holder actually
            lives right now: the destination itself once a real file is there,
            or the earlier SOURCE file during a dry run.
        """
        if dest.exists():
            st = dest.stat()
            return (
                Candidate(video_height(dest, self._logger), st.st_mtime, st.st_size),
                dest,
            )
        return self._claimed.get(dest)

    def _claim(self, dest: Path, source: Path) -> None:
        """Note that `source` is taking `dest`, for _incumbent_for. (CLEAN-22)"""
        try:
            st = source.stat()
        except OSError:
            return
        self._claimed[dest] = (
            Candidate(video_height(source, self._logger), st.st_mtime, st.st_size),
            source,
        )

    def _is_in_release_context(self, path: Path) -> bool:
        """Check if a file is in a release folder context.
        
        Args:
            path: File path.
            
        Returns:
            True if in a release folder or Subs subfolder of one.
        """
        from ..config import SUBS_FOLDER_NAMES
        
        if self.is_release_folder_name(path.parent.name):
            return True
        
        in_subs_folder = path.parent.name.lower() in SUBS_FOLDER_NAMES
        if in_subs_folder and len(path.parents) >= 2:
            if self.is_release_folder_name(path.parents[1].name):
                return True
        
        return False
    
    def _make_qbit_reaper(self) -> "QbitReaper | None":
        """Build the per-run qBittorrent reaper from config.

        Isolated so it can be overridden in tests. Returns None when the
        integration is disabled or qBittorrent is unreachable, in which case
        clean proceeds with normal renames.
        """
        from ..config import (
            QBIT_ENABLED, QBIT_HOST, QBIT_PORT,
            QBIT_USER, QBIT_PASS, QBIT_TIMEOUT,
        )
        return QbitReaper.create(
            enabled=QBIT_ENABLED, host=QBIT_HOST, port=QBIT_PORT,
            username=QBIT_USER, password=QBIT_PASS, timeout=QBIT_TIMEOUT,
            logger=self._logger,
        )

    def run(
        self,
        root: Path,
        commit: bool = False,
        plan: bool = False,
        quarantine: Path | None = None,
        dest: Path | None = None,
        since_seconds: float | None = None,
        structural: bool = False,
    ) -> None:
        """Run the cleaning process.

        Args:
            root: Root directory to scan for files.
            commit: If True, apply changes. If False, dry-run.
            plan: If True, write journal even in dry-run mode.
            quarantine: Optional path to move samples instead of deleting.
            dest: Optional separate destination root for organized files.
                  When provided, files from root are moved into dest instead
                  of being reorganized within root. Useful for routing a
                  download directory into a separate media library.
            since_seconds: Optional incremental window. When set, only files
                  whose mtime is within the last `since_seconds` seconds are
                  processed; the already-organized library is skipped. None
                  (the default) preserves full behavior — every file is
                  processed. See `_is_recent`.
        """
        timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        journal_path = root / f".{self.SERVICE_NAME}-journal-{timestamp}.jsonl"
        journal: list[dict] = []
        unexpected: list[str] = []

        cutoff: float | None = None
        if since_seconds is not None:
            cutoff = time.time() - since_seconds

        self._logger.info(
            "START: %s (commit=%s, plan=%s, quarantine=%s, dest=%s, since=%s)",
            root, commit, plan, quarantine, dest or "(same as root)",
            "structural" if structural
            else (f"{since_seconds:.0f}s (mtime >= {cutoff:.0f})" if cutoff is not None else "(full)"),
        )

        # qBittorrent remove-before-rename: build the reaper once per run (one
        # torrents/info fetch), not once per file. None if disabled/unreachable.
        # Destinations claimed EARLIER IN THIS RUN, so a dry run can see a
        # conflict between two arrivals. See _incumbent_for. (CLEAN-22)
        self._claimed: dict[Path, tuple[Candidate, Path]] = {}
        self._qbit = self._make_qbit_reaper()

        # Pre-run hook (e.g. folder rename hints)
        self._before_run(root, commit, journal)

        # Collect all files
        files: list[Path] = []
        for dirpath, _, filenames in os.walk(root):
            for fn in filenames:
                files.append(Path(dirpath) / fn)

        # Process each file. In incremental mode, skip files outside the window
        # up front — keyed on the FILE's own mtime, so a new download in an old
        # show folder is still handled (see _is_recent).
        considered = 0
        skipped_old = 0
        for path in files:
            if not path.is_file():
                continue
            if structural:
                # Structural mode ignores mtime entirely and asks whether the
                # path's SHAPE says there is work left. See intake_filter.
                if not self._needs_processing(path.relative_to(root)):
                    skipped_old += 1
                    continue
            elif not self._is_recent(path, cutoff):
                skipped_old += 1
                continue
            considered += 1
            self.process_file(path, root, commit, journal, quarantine, unexpected, dest)

        if structural:
            self._logger.info(
                "STRUCTURAL: processed %d unfinished file(s), skipped %d already placed",
                considered, skipped_old,
            )
        elif cutoff is not None:
            self._logger.info(
                "INCREMENTAL: processed %d recent file(s), skipped %d outside window",
                considered, skipped_old,
            )

        # Set audio/subtitle track defaults for MKV files (gated to recent files
        # in incremental mode — running mkvmerge over the whole library is the
        # dominant per-run cost this mode exists to avoid).
        self._process_audio_tracks(root, commit, cutoff, structural=structural)
        
        # Cleanup
        cleanup_empty_dirs(root, commit, self._logger)
        self.track_folders_without_media(root)
        self.report_remaining_folders(root)
        
        # Write journal
        if plan or commit:
            with journal_path.open("w", encoding="utf-8") as f:
                for entry in journal:
                    f.write(json.dumps(entry) + "\n")
            self._logger.info("JOURNAL: %s", journal_path.resolve())

        # Undo-journal retention: only committed runs prune, so a dry run
        # never touches anything. Runs after this run's journal is written;
        # that one is seconds old and always kept.
        if commit:
            prune_journals(root, (self.SERVICE_NAME,), JOURNAL_KEEP_DAYS, commit, self._logger)
        
        # Report unexpected files
        if unexpected:
            self._logger.warning("UNEXPECTED FILES ENCOUNTERED (%d):", len(unexpected))
            for item in unexpected:
                self._logger.warning("UNEXPECTED: %s", item)
        
        # Report large files that are transcode candidates
        self._report_large_files(root)

        # Tell Plex which directories changed. Deliberately the last thing the
        # run does, and only after the journal is on disk: a rescan is a
        # courtesy to the media server, and must never be able to cost the undo
        # record or fail a run that has already finished moving files. No-op
        # without PLEX_TOKEN, and never raises. See src/plex.py.
        # Guarded here as well as inside notify_paths, on purpose. That function
        # promises not to raise, but this is the last statement of a program
        # that has already moved files on a real volume, and the promise covers
        # neither the lazy import above it nor a bug in the guard itself. Two
        # cheap lines buy independence from both.
        if commit and journal:
            try:
                from ..plex import notify_paths, paths_from_journal
                notify_paths(paths_from_journal(journal), logger=self._logger)
            except Exception as e:
                self._logger.warning("Plex: rescan skipped (%s)", e)

        self._logger.info("END")
    
    def _process_audio_tracks(
        self, root: Path, commit: bool, cutoff: float | None = None,
        structural: bool = False,
    ) -> None:
        """Set English audio as default and disable non-forced subtitles.

        No-op unless `config.AUDIO_TRACKS_ENABLED` is set. It is OFF by default
        as of 2026-08-22: Plex selects the English audio track itself, and the
        subtitle half was not working in practice, so the pass was pure cost —
        and it is the most expensive thing a run does, because it spawns
        `mkvmerge -J` on every in-window MKV merely to READ track metadata,
        whether or not any change is needed.

        Args:
            root: Root directory to scan.
            commit: If True, apply changes.
            cutoff: Optional mtime threshold; when set, only MKVs modified at or
                after it are inspected (incremental mode). Older files were
                already normalized on a previous run.
            structural: Select files by path shape instead of mtime, matching
                whatever run() used, so the two passes never disagree about
                which files are unfinished.
        """
        # Imported inside the function (same pattern as _make_qbit_reaper) so the
        # flag is read at call time — that is what lets tests and ad-hoc runs flip
        # it via monkeypatch/env without reimporting the module.
        from ..config import AUDIO_TRACKS_ENABLED

        if not AUDIO_TRACKS_ENABLED:
            self._logger.info(
                "Audio/subtitle track defaults DISABLED (set AUDIO_TRACKS_ENABLED=1 to re-enable)"
            )
            return

        if not check_mkvtoolnix_installed():
            self._logger.warning("mkvtoolnix not installed - skipping audio track defaults")
            self._logger.warning("Install with: brew install mkvtoolnix")
            return

        self._logger.info("")
        self._logger.info("=== AUDIO/SUBTITLE TRACK DEFAULTS ===")

        processed = 0
        updated = 0

        for path in root.rglob("*.mkv"):
            if not path.is_file():
                continue
            if structural:
                if not self._needs_processing(path.relative_to(root)):
                    continue
            elif not self._is_recent(path, cutoff):
                continue

            processed += 1
            if set_track_defaults(path, self._logger, commit):
                updated += 1
        
        if processed > 0:
            self._logger.info("Processed %d MKV files, %d needed updates", processed, updated)
        else:
            self._logger.info("No MKV files found")
        
        self._logger.info("======================================")
    
    def _report_large_files(self, root: Path, threshold_gb: float = 4.0) -> None:
        """Report video files above size threshold as transcode candidates.
        
        Args:
            root: Root directory to scan.
            threshold_gb: Size threshold in gigabytes.
        """
        threshold_bytes = int(threshold_gb * 1024 * 1024 * 1024)
        large_files: list[tuple[Path, int]] = []
        video_exts = self.get_video_extensions()
        
        for dirpath, _, filenames in os.walk(root):
            for fn in filenames:
                ext = Path(fn).suffix.lower()
                if ext not in video_exts:
                    continue
                path = Path(dirpath) / fn
                try:
                    size = path.stat().st_size
                    if size >= threshold_bytes:
                        large_files.append((path, size))
                except OSError:
                    continue
        
        if not large_files:
            return
        
        large_files.sort(key=lambda x: x[1], reverse=True)
        
        self._logger.info("")
        self._logger.info("=== LARGE FILES (>%.1f GB) - TRANSCODE CANDIDATES ===", threshold_gb)
        total_size = 0
        for path, size in large_files:
            size_gb = size / (1024 * 1024 * 1024)
            total_size += size
            self._logger.info("  %6.2f GB  %s", size_gb, path.name)
        total_gb = total_size / (1024 * 1024 * 1024)
        self._logger.info("---")
        self._logger.info("  Total: %.2f GB across %d file(s)", total_gb, len(large_files))
        self._logger.info("  Est. savings with HEVC transcode: ~%.0f-%.0f GB", total_gb * 0.4, total_gb * 0.6)
        self._logger.info("================================================")
