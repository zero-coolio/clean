#!/bin/bash
# ================================================
# Clean-Movie File Watcher
# ================================================
# Uses fswatch to monitor movie directory and
# trigger clean-movie when files are added.
#
# Requirements:
#   brew install fswatch
#
# Usage:
#   ./watch-movie.sh              # Run in foreground
#   ./watch-movie.sh --once       # Run clean once then exit
#
# ================================================

set -e

SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
# launchd does NOT read ~/.zprofile, ~/.zshrc or any login shell profile, so a
# key exported there is invisible to this script when launchd starts it. That is
# why TMDB lookup silently never ran under the watcher: TMDB_API_KEY was set in
# ~/.zprofile and $TMDB_API_KEY was empty here, so --lookup was never passed.
# Secrets live in this gitignored file, NOT in the .plist, which is tracked.
ENV_FILE="${CLEAN_ENV_FILE:-$SCRIPT_DIR/.env}"
if [ -f "$ENV_FILE" ]; then
    set -a
    . "$ENV_FILE"
    set +a
fi
# Library roots, newline-separated. CLEAN_MOVIE_DIRS wins; CLEAN_MOVIE_DIR is
# still honoured so an existing install keeps working unchanged. Each root is
# organized IN PLACE within itself; this is not a merge (CLEAN-18).
#
# A root on a volume that is not mounted is SKIPPED by src.library_roots, not
# treated as an empty library, so an unplugged archive costs nothing. That is
# also why the plist's KeepAlive PathState still gates on /Volumes/Seagate
# alone: adding a second path there would AND them, and the watcher would stop
# running whenever either drive was absent.
if [ -n "${CLEAN_MOVIE_DIRS:-}" ]; then
    WATCH_DIRS="$CLEAN_MOVIE_DIRS"
else
    WATCH_DIRS="${CLEAN_MOVIE_DIR:-/Volumes/Seagate/seagate-movie
/Volumes/Summer/movie-archive}"
fi
# The first existing root, used for the single-path startup sanity check.
WATCH_DIR="$(printf '%s\n' "$WATCH_DIRS" | while read -r d; do
    [ -n "$d" ] && [ -d "$d" ] && printf '%s' "$d" && break
done)"
LOG_FILE="$SCRIPT_DIR/../logs/watch-movie.log"
LOCK_FILE="$SCRIPT_DIR/../logs/.watch-movie.lock"
PENDING_FILE="$SCRIPT_DIR/../logs/.watch-movie-pending.txt"
# Epoch time of the last actual clean run, persisted to a FILE so the debounce
# survives a launchd respawn (a death+restart must not re-run clean back-to-back
# in a loop). See watch-tv.sh / the 2026-06-28 respawn-loop fix.
LASTRUN_FILE="$SCRIPT_DIR/../logs/.watch-movie-lastrun"
DEBOUNCE_SECONDS=30
# Quiet period: coalesce bursts and swallow events clean emits during its own
# run, so the watcher can't re-trigger itself in a loop. See watch-tv.sh.
SETTLE_SECONDS=15

# Create logs directory
mkdir -p "$(dirname "$LOG_FILE")"

log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] $1" | tee -a "$LOG_FILE"
}

notify() {
    local title="$1"
    local message="$2"
    osascript -e 'display notification "'"$message"'" with title "'"$title"'"'
    afplay /System/Library/Sounds/Glass.aiff &
}

run_clean() {
    # Event-triggered runs are scoped with --structural so a single new arrival
    # is organized in seconds instead of re-walking the whole library; the
    # startup / --once sweep omits it for a full pass.
    #
    # --structural, NOT the --recent mtime window this used to pass. qBittorrent
    # downloads into a temp dir and MOVES the finished file into the library, so
    # it arrives carrying its temp-dir mtime. On 2026-09-15 The End of Oak
    # Street was moved in at 19:20:31 with an mtime of 2026-09-14 20:21:40,
    # woke this watcher, and was then dropped by its own 60m window for being
    # 21 hours "old", logged as "processed 0 recent file(s), skipped 375
    # outside window". Nothing revisits a miss, so it stayed unrenamed until
    # 2026-09-17. Structural mode selects by library shape, so a slow download
    # cannot be missed and a dropped fswatch event costs latency, not the file.
    local select_flag=""
    if [ "$1" == "--recent" ]; then
        select_flag="--structural"
    fi

    local now=$(date +%s)
    local last_run=0
    if [ -f "$LASTRUN_FILE" ]; then
        last_run=$(cat "$LASTRUN_FILE" 2>/dev/null || echo 0)
        [ -n "$last_run" ] || last_run=0
    fi
    local elapsed=$((now - last_run))

    # Debounce: skip if we ran recently. Survives a launchd respawn (see above).
    if [ $elapsed -lt $DEBOUNCE_SECONDS ]; then
        log "Skipping (ran ${elapsed}s ago, debounce is ${DEBOUNCE_SECONDS}s)"
        return
    fi
    
    # Lock: skip if already running (validate PID is still alive)
    if [ -f "$LOCK_FILE" ]; then
        local lock_pid
        lock_pid=$(cat "$LOCK_FILE" 2>/dev/null)
        if [ -n "$lock_pid" ] && kill -0 "$lock_pid" 2>/dev/null; then
            log "Skipping (already running, PID $lock_pid)"
            return
        else
            log "Removing stale lock file (PID $lock_pid no longer exists)"
            rm -f "$LOCK_FILE"
        fi
    fi
    
    # Create lock file with PID
    echo "$$" > "$LOCK_FILE"
    trap "rm -f '$LOCK_FILE'" EXIT
    
    echo "$now" > "$LASTRUN_FILE"
    log "Running clean-movie..."

    # Build file list from accumulated pending files
    local file_msg="Processing new files..."
    if [ -f "$PENDING_FILE" ] && [ -s "$PENDING_FILE" ]; then
        local names
        names=$(sort -u "$PENDING_FILE" | head -5 | while IFS= read -r p; do basename -- "$p"; done)
        local total
        total=$(sort -u "$PENDING_FILE" | wc -l | tr -d ' ')
        local shown
        shown=$(echo "$names" | wc -l | tr -d ' ')
        local joined
        joined=$(echo "$names" | paste -sd ', ' -)
        if [ "$total" -gt "$shown" ]; then
            file_msg="$joined and $((total - shown)) more"
        else
            file_msg="$joined"
        fi
        > "$PENDING_FILE"
    fi

    # Same reasoning as watch-tv.sh: the log, not a banner. (CLEAN-31)
    log "Processing: $file_msg"

    # Run clean-movie
    cd "$SCRIPT_DIR/.."
    export PYTHONPATH="$SCRIPT_DIR/.."
    
    # Build command with optional TMDB lookup
    # One --directory per configured root. src.MovieMain vets them and skips
    # any whose volume is absent, reporting the reason.
    local dir_args=""
    while read -r d; do
        [ -n "$d" ] && dir_args="$dir_args --directory \"$d\""
    done <<< "$WATCH_DIRS"
    CMD="python3 -m src.MovieMain$dir_args --commit $select_flag"
    if [ -n "$TMDB_API_KEY" ]; then
        CMD="$CMD --lookup"
    fi
    
    eval "$CMD" 2>&1 | tee -a "$LOG_FILE"
    local exit_code=${PIPESTATUS[0]}

    # Same blind spot as watch-tv.sh: the banner was the only evidence. See
    # CLEAN-27.
    log "Exit code: clean-movie=$exit_code"
    # Notify ONLY on failure. See CLEAN-31.
    if [ $exit_code -ne 0 ]; then
        notify "Clean-Movie" "✗ Finished with errors (exit=$exit_code)"
    fi
    
    # Remove lock file
    rm -f "$LOCK_FILE"
    trap - EXIT
    
    log "Clean-movie finished."
}

# Check for fswatch
if ! command -v fswatch &> /dev/null; then
    log "ERROR: fswatch not found. Install with: brew install fswatch"
    exit 1
fi

# Fail only when NOT ONE root is present. A single missing archive is normal
# and is reported per-root by src.library_roots.
if [ -z "$WATCH_DIR" ]; then
    log "ERROR: none of the configured library roots exist:"
    printf '%s\n' "$WATCH_DIRS" | while read -r d; do
        [ -n "$d" ] && log "  missing: $d"
    done
    log "Are the drives mounted?"
    exit 1
fi

# One-shot mode
if [ "$1" == "--once" ]; then
    log "Running once..."
    rm -f "$LASTRUN_FILE"   # force a run regardless of the persisted debounce
    run_clean
    exit 0
fi

log "========================================"
log "Clean-Movie Watcher Starting"
log "========================================"
# An ARRAY, not a quoted string: a library path may contain spaces, and
# word-splitting a string of quoted paths (or eval-ing it) gets that wrong.
FSWATCH_PATHS=()
while read -r d; do
    if [ -z "$d" ]; then continue; fi
    if [ -d "$d" ]; then
        log "Watching: $d"
        FSWATCH_PATHS+=("$d")
    else
        log "Watching: $d  (SKIPPED, not mounted)"
    fi
done <<< "$WATCH_DIRS"
log "Debounce: ${DEBOUNCE_SECONDS}s"
log "Log file: $LOG_FILE"
if [ -n "$TMDB_API_KEY" ]; then
    log "TMDB:     Enabled"
else
    log "TMDB:     Disabled (set TMDB_API_KEY to enable)"
fi
log "----------------------------------------"

# Run once at startup
run_clean

# Watch for changes
# -r: recursive
# -L: follow symlinks
# --event Created, Updated, MovedTo, Renamed: new, touched, moved/renamed files
fswatch -r -L \
    --exclude '\.jsonl$' \
    --exclude '\.DS_Store$' \
    --event Created --event Updated --event MovedTo --event Renamed \
    "${FSWATCH_PATHS[@]}" | while read -r file; do
    log "Change detected: $file"
    echo "$file" >> "$PENDING_FILE"
    # Coalesce a burst until quiet for SETTLE_SECONDS, then run once.
    while read -r -t "$SETTLE_SECONDS" more; do
        echo "$more" >> "$PENDING_FILE"
    done
    run_clean --recent
    # Discard events clean generated during its own run (loop guard).
    while read -r -t "$SETTLE_SECONDS" _ignored; do :; done
done
