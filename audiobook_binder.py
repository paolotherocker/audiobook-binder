#!/usr/bin/env python3
"""
audiobook_binder.py

Combine a folder of chapter-based audio files into a single M4A
audiobook file with embedded chapter markers.

Accepts a range of common input audio formats (MP3, M4A/M4B, AAC,
FLAC, WAV, OGG, Opus, WMA, and anything else ffmpeg can decode), all
mixed together in the same folder if needed. The output is always a
single M4A (AAC) file.

Each chapter is transcoded to AAC in its own process, in parallel
across available CPU cores (using multiprocessing), which is much faster
than encoding one single, long concatenated stream sequentially. The
individually encoded chapters are then joined with a fast, lossless
stream copy and the chapter markers are attached at that final step.

Requires: ffmpeg and ffprobe (install via Homebrew on macOS), and the
Python package "mutagen" (for reading embedded metadata tags across
formats).

    brew install ffmpeg
    pip3 install mutagen

Usage examples
--------------
Using embedded metadata "title" tags as chapter titles (default behaviour):

    python3 audiobook_binder.py -i ./chapters -o book.m4a

Using file names as chapter titles instead:

    python3 audiobook_binder.py -i ./chapters -o book.m4a --use-filenames

Specify audiobook title/author tags on the final file, and re-encode bitrate:

    python3 audiobook_binder.py -i ./chapters -o book.m4a \\
        --title "Dune" --author "Frank Herbert" --bitrate 128k

Clean up chapter titles (underscores -> spaces, strip leading zeros):

    python3 audiobook_binder.py -i ./chapters -o book.m4a --use-filenames --clean-titles

Control how many CPU cores are used for parallel encoding (default: all cores):

    python3 audiobook_binder.py -i ./chapters -o book.m4a --jobs 4

Show this help:

    python3 audiobook_binder.py --help
"""

import argparse
import multiprocessing
import os
import re
import signal
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

try:
    import mutagen
except ImportError:
    mutagen = None


def check_dependency(binary_name: str) -> None:
    if shutil.which(binary_name) is None:
        print(f"Error: '{binary_name}' was not found on your PATH.")
        print("On macOS, install it with Homebrew:")
        print("    brew install ffmpeg")
        sys.exit(1)


def safe_input(prompt: str) -> str:
    """
    A drop-in replacement for input() that strips stray carriage return
    ("\r", shown as "^M") characters. Some terminal/shell configurations
    on macOS do not translate a bare CR into a newline, which makes plain
    input() treat Enter as regular input instead of submitting the line.
    """
    response = input(prompt)
    return response.replace("\r", "").strip()


def natural_sort_key(path: Path):
    parts = re.split(r"(\d+)", path.stem)
    return [int(p) if p.isdigit() else p.lower() for p in parts]


SUPPORTED_AUDIO_EXTENSIONS = {
    ".mp3", ".m4a", ".m4b", ".aac", ".flac", ".wav", ".wave",
    ".ogg", ".oga", ".opus", ".wma", ".aiff", ".aif", ".alac",
}


def get_audio_files(input_dir: Path) -> list:
    files = [p for p in input_dir.iterdir()
             if p.suffix.lower() in SUPPORTED_AUDIO_EXTENSIONS]
    if not files:
        extensions = ", ".join(sorted(SUPPORTED_AUDIO_EXTENSIONS))
        print(f"Error: no supported audio files found in {input_dir}")
        print(f"Supported extensions: {extensions}")
        sys.exit(1)
    return sorted(files, key=natural_sort_key)


def get_duration_seconds(path: Path) -> float:
    result = subprocess.run(
        [
            "ffprobe", "-v", "error", "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1", str(path),
        ],
        capture_output=True, text=True, check=True,
    )
    return float(result.stdout.strip())


def clean_title(name: str) -> str:
    """
    Clean up a raw title string (from a file name or metadata tag).

    - Underscores become spaces (hyphens are left untouched).
    - Leading zeros are stripped from any number (e.g. "01" -> "1").
    - Word order and all words are preserved (no words are dropped).

    Example: "01_The_Beginning" -> "1 The Beginning"
    """
    cleaned = name.replace("_", " ")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    cleaned = re.sub(r"\d+", lambda m: str(int(m.group(0))), cleaned)
    return cleaned if cleaned else name


def _extract_title_from_tags(audio) -> str:
    """
    Different audio containers expose the "title" tag under different
    keys (ID3 "TIT2" for MP3, MP4 atom "\xa9nam" for M4A/M4B, plain
    "title" for FLAC/OGG/Opus/WAV, etc.). Mutagen's generic File()
    loader normalises most of these into simple key access, but a
    couple of formats still need their own key checked explicitly.
    """
    if audio is None or audio.tags is None:
        return ""
    tag_candidates = ("TIT2", "\xa9nam", "title", "Title", "TITLE")
    for key in tag_candidates:
        if key in audio.tags:
            value = audio.tags[key]
            if isinstance(value, list):
                value = value[0]
            text = str(value).strip()
            if text:
                return text
    return ""


def get_metadata_title(path: Path, fallback: str, clean_titles: bool) -> str:
    if mutagen is None:
        print("Warning: mutagen is not installed, falling back to file names.")
        print("Install it with: pip3 install mutagen")
        return fallback
    try:
        audio = mutagen.File(str(path))
        title = _extract_title_from_tags(audio)
        if title:
            return clean_title(title) if clean_titles else title
    except Exception:
        pass
    return fallback


def format_ffmpeg_timestamp_ns(seconds: float) -> int:
    return int(round(seconds * 1_000_000_000))


def _init_worker() -> None:
    """
    Runs once in each worker process at start-up. Ignoring SIGINT here
    means Ctrl-C is handled only by the main process, not by every
    worker independently (which would otherwise print a flood of
    tracebacks and leave orphaned ffmpeg subprocesses behind).
    """
    signal.signal(signal.SIGINT, signal.SIG_IGN)


def encode_chapter_worker(args) -> tuple:
    """
    Runs in a separate process. Transcodes a single chapter (any
    supported input format) to AAC (.m4a) so that multiple chapters
    can be encoded in parallel across CPU cores, then reports back
    the resulting file path and its (freshly probed) duration so
    downstream chapter markers line up exactly with what will be
    concatenated.
    """
    index, chapter_path_str, tmp_dir_str, bitrate = args
    chapter_path = Path(chapter_path_str)
    tmp_dir = Path(tmp_dir_str)
    out_path = tmp_dir / f"chapter_{index:04d}.m4a"

    cmd = [
        "ffmpeg", "-y", "-i", str(chapter_path),
        "-vn", "-c:a", "aac", "-b:a", bitrate,
        str(out_path),
    ]
    subprocess.run(cmd, check=True, capture_output=True)
    duration = get_duration_seconds(out_path)
    return index, str(out_path), duration


COLOUR_RESET = "\033[0m"
COLOUR_BOLD = "\033[1m"
COLOUR_CYAN = "\033[36m"
COLOUR_YELLOW = "\033[33m"
COLOUR_GREEN = "\033[32m"
COLOUR_RED = "\033[31m"


def restore_terminal() -> None:
    """
    Ensures the terminal is left in a clean state: cursor visible,
    any ANSI colour/attribute reset, and the current line cleared.
    Safe to call multiple times.
    """
    sys.stdout.write("\033[0m\033[?25h\r\033[K")
    sys.stdout.flush()


def _render_bar(bar_width: int, fraction: float) -> str:
    filled = min(bar_width, int(bar_width * fraction))
    return f"{COLOUR_GREEN}{'#' * filled}{COLOUR_RESET}{'-' * (bar_width - filled)}"


def format_elapsed(seconds: float) -> str:
    total_seconds = max(0, int(seconds))
    minutes, secs = divmod(total_seconds, 60)
    return f"{minutes:02d}:{secs:02d}"


class LiveProgressLine:
    """
    Drives a single, in-place progress line that combines a smoothly
    ticking elapsed-time clock with whatever other state a caller
    wants to display (chapter counts, a progress bar, etc.).

    A background thread redraws the line once per second purely from
    a wall-clock timer, so the MM:SS clock keeps advancing smoothly
    even if nothing else about the line has changed. The main thread
    can also call update() at any time (e.g. whenever a chapter
    finishes) to redraw immediately with fresh state, without waiting
    for the next tick. A lock serialises all writes so the two never
    interleave and corrupt the line.
    """

    def __init__(self, render_fn, interval: float = 1.0):
        self._render_fn = render_fn
        self._interval = interval
        self._lock = threading.Lock()
        self._state = {}
        self._start_time = time.monotonic()
        self._stop_event = threading.Event()
        self._thread = threading.Thread(target=self._tick_loop, daemon=True)

    def start(self) -> None:
        self._start_time = time.monotonic()
        self._redraw()
        self._thread.start()

    def _tick_loop(self) -> None:
        while not self._stop_event.wait(self._interval):
            self._redraw()

    def _redraw(self) -> None:
        elapsed = time.monotonic() - self._start_time
        with self._lock:
            line = self._render_fn(elapsed, dict(self._state))
            sys.stdout.write(line)
            sys.stdout.flush()

    def update(self, **kwargs) -> None:
        with self._lock:
            self._state.update(kwargs)
        self._redraw()

    def stop(self) -> None:
        self._stop_event.set()
        self._thread.join(timeout=2)
        self._redraw()


def render_encode_progress_line(elapsed: float, state: dict) -> str:
    """
    Renders the encoding step's progress line in the format:
    MM:SS [completed/total] [bar]. Redrawn in place (carriage return,
    not a newline) so the clock, chapter count, and bar all stay on
    the same line rather than scrolling. The bar automatically
    stretches to fill whatever the current terminal width is, and is
    re-measured on every call so it adapts if the terminal is resized
    mid-run.
    """
    completed = state.get("completed", 0)
    total = state.get("total", 0)
    fraction = completed / total if total else 1.0

    time_part = f"{COLOUR_YELLOW}{format_elapsed(elapsed)}{COLOUR_RESET}"
    count_part = f"{COLOUR_BOLD}{COLOUR_CYAN}[{completed:>3}/{total}]{COLOUR_RESET}"

    visible_time_len = len(format_elapsed(elapsed))
    visible_count_len = len(f"[{completed:>3}/{total}]")
    static_len = visible_time_len + 1 + visible_count_len + 3
    term_width = shutil.get_terminal_size(fallback=(80, 20)).columns
    bar_width = max(10, term_width - static_len)

    bar = _render_bar(bar_width, fraction)

    return f"\r{time_part} {count_part} [{bar}]\033[K"


def encode_chapters_in_parallel(files: list, tmp_dir: Path,
                                 bitrate: str, jobs: int) -> list:
    """
    Encodes every chapter to AAC in parallel using a multiprocessing
    Pool (true, separate-process CPU parallelism, not just threads),
    updating a single-line progress bar as chapters finish, then
    returns results re-ordered to match the original file order.
    """
    tasks = [(idx, str(p), str(tmp_dir), bitrate) for idx, p in enumerate(files)]
    total = len(files)
    print(f"\nEncoding {total} chapter{'s' if total != 1 else ''} "
          f"using {jobs} process{'es' if jobs != 1 else ''}...")

    results = []
    completed = 0
    progress = LiveProgressLine(render_encode_progress_line)
    progress.update(completed=completed, total=total)
    progress.start()
    pool = multiprocessing.Pool(processes=jobs, initializer=_init_worker)
    try:
        for result in pool.imap_unordered(encode_chapter_worker, tasks):
            results.append(result)
            completed += 1
            progress.update(completed=completed, total=total)
        pool.close()
    except KeyboardInterrupt:
        progress.stop()
        restore_terminal()
        print("\nCancelled: stopping chapter encoding...")
        pool.terminate()
        pool.join()
        raise
    finally:
        pool.join()

    progress.stop()
    results.sort(key=lambda r: r[0])
    print()
    return results


def build_concat_file(encoded_paths: list, tmp_dir: Path) -> Path:
    concat_path = tmp_dir / "concat_list.txt"
    with open(concat_path, "w", encoding="utf-8") as f:
        for p in encoded_paths:
            escaped = str(Path(p).resolve()).replace("'", "'\\''")
            f.write(f"file '{escaped}'\n")
    return concat_path


def build_chapters_metadata(durations: list, titles: list, tmp_dir: Path) -> Path:
    meta_path = tmp_dir / "chapters.txt"
    lines = [";FFMETADATA1"]
    start = 0.0
    for duration, title in zip(durations, titles):
        end = start + duration
        lines.append("[CHAPTER]")
        lines.append("TIMEBASE=1/1000000000")
        lines.append(f"START={format_ffmpeg_timestamp_ns(start)}")
        lines.append(f"END={format_ffmpeg_timestamp_ns(end)}")
        safe_title = title.replace("=", "\\=").replace(";", "\\;").replace("#", "\\#")
        lines.append(f"title={safe_title}")
        start = end
    with open(meta_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return meta_path


def render_join_progress_line(elapsed: float, state: dict) -> str:
    """
    Renders the join step's progress line in the format:
    MM:SS [chapters_done/total_chapters] [bar]. The elapsed clock is
    real wall-clock time since the join step started (ticking smoothly
    once per second regardless of ffmpeg activity), while the chapter
    count and bar fraction are driven by ffmpeg's real-time
    out_time_ms progress against each chapter's known duration
    boundary. Redrawn in place with a carriage return, matching the
    encoding step's visual style.
    """
    chapters_done = state.get("chapters_done", 0)
    total_chapters = state.get("total_chapters", 0)
    audio_elapsed = state.get("audio_elapsed", 0.0)
    total_duration = state.get("total_duration", 0.0)
    fraction = min(1.0, audio_elapsed / total_duration) if total_duration else 1.0

    time_part = f"{COLOUR_YELLOW}{format_elapsed(elapsed)}{COLOUR_RESET}"
    count_part = f"{COLOUR_BOLD}{COLOUR_CYAN}[{chapters_done:>3}/{total_chapters}]{COLOUR_RESET}"

    visible_time_len = len(format_elapsed(elapsed))
    visible_count_len = len(f"[{chapters_done:>3}/{total_chapters}]")
    static_len = visible_time_len + 1 + visible_count_len + 3
    term_width = shutil.get_terminal_size(fallback=(80, 20)).columns
    bar_width = max(10, term_width - static_len)

    bar = _render_bar(bar_width, fraction)
    return f"\r{time_part} {count_part} [{bar}]\033[K"


def run_final_concat(concat_path: Path, meta_path: Path, output_path: Path,
                      title: str, author: str, verbose: bool,
                      durations: list) -> None:
    """
    Fast, lossless step: joins the already-encoded AAC chapters with a
    stream copy (no re-encoding) and attaches the chapter markers and
    tags. This step is not CPU-bound, the heavy lifting already happened
    in the parallel encoding stage.

    By default ffmpeg's own console output (including the chapter list
    it prints and any "Non-monotonic DTS" warnings, which are harmless
    here since we are only stream-copying) is hidden, and a "Joining
    chapters..." message plus a MM:SS/chapter-count/progress-bar line
    (matching the parallel encoding step's visuals) is shown instead,
    redrawn in place on a single line. Pass verbose=True to see
    ffmpeg's raw output instead.
    """
    cmd = [
        "ffmpeg", "-y",
        "-f", "concat", "-safe", "0", "-i", str(concat_path),
        "-i", str(meta_path),
        "-map_metadata", "1",
        "-c", "copy",
        "-movflags", "+faststart",
    ]
    if title:
        cmd += ["-metadata", f"title={title}"]
    if author:
        cmd += ["-metadata", f"artist={author}", "-metadata", f"album_artist={author}"]
    cmd += [str(output_path)]

    if verbose:
        subprocess.run(cmd, check=True)
        return

    total_chapters = len(durations)
    total_duration = sum(durations)
    cumulative = []
    running = 0.0
    for d in durations:
        running += d
        cumulative.append(running)

    def chapters_done_for(elapsed: float) -> int:
        done = 0
        for boundary in cumulative:
            if elapsed + 1e-6 >= boundary:
                done += 1
            else:
                break
        return done

    # Insert "-progress pipe:1" so ffmpeg reports machine-readable
    # key=value progress lines (including out_time_ms) on stdout, which
    # lets us draw a real, time-based progress bar instead of a spinner.
    progress_cmd = cmd[:1] + ["-progress", "pipe:1"] + cmd[1:]

    process = subprocess.Popen(
        progress_cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        text=True, bufsize=1,
    )

    print(f"\nJoining chapters...")

    progress = LiveProgressLine(render_join_progress_line)
    progress.update(chapters_done=0, total_chapters=total_chapters,
                     audio_elapsed=0.0, total_duration=total_duration)
    progress.start()

    try:
        for line in process.stdout:
            line = line.strip()
            if line.startswith("out_time_ms="):
                try:
                    audio_elapsed = int(line.split("=", 1)[1]) / 1_000_000
                except ValueError:
                    continue
                progress.update(
                    chapters_done=chapters_done_for(audio_elapsed),
                    total_chapters=total_chapters,
                    audio_elapsed=audio_elapsed,
                    total_duration=total_duration)
            elif line == "progress=end":
                progress.update(
                    chapters_done=total_chapters,
                    total_chapters=total_chapters,
                    audio_elapsed=total_duration,
                    total_duration=total_duration)
    except KeyboardInterrupt:
        progress.stop()
        restore_terminal()
        print("\nCancelled: stopping ffmpeg...")
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        raise

    progress.stop()
    return_code = process.wait()
    print()
    if return_code != 0:
        print("Error: ffmpeg failed while joining chapters. Re-run with "
              "--verbose to see full ffmpeg output.")
        sys.exit(1)


def run() -> None:
    supported_list = ", ".join(sorted(SUPPORTED_AUDIO_EXTENSIONS))
    parser = argparse.ArgumentParser(
        description="Combine chapter-based audio files into a single M4A "
                     "audiobook with chapter markers. Accepts a range of "
                     "common input formats (MP3, M4A/M4B, AAC, FLAC, WAV, "
                     "OGG, Opus, WMA, and more). Designed for macOS "
                     "(Homebrew ffmpeg). Uses multiprocessing to encode "
                     "chapters in parallel for a significant speed-up.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  python3 audiobook_binder.py -i ~/Audiobooks/MyBook -o ~/Audiobooks/MyBook.m4a\n"
            "  python3 audiobook_binder.py -i ./chapters -o book.m4a --use-filenames\n"
            "  python3 audiobook_binder.py -i ./chapters -o book.m4a --title \"Dune\" "
            "--author \"Frank Herbert\" --bitrate 128k\n"
            "  python3 audiobook_binder.py -i ./chapters -o book.m4a --use-filenames "
            "--clean-titles\n"
            "  python3 audiobook_binder.py -i ./chapters -o book.m4a --jobs 4\n"
            "  python3 audiobook_binder.py -i ./chapters -o book.m4a --verbose\n\n"
            f"Supported input extensions:\n  {supported_list}\n\n"
            "Setup on macOS:\n"
            "  brew install ffmpeg\n"
            "  pip3 install mutagen\n"
        ),
    )
    parser.add_argument("-i", "--input", required=True, type=Path,
                         help="Folder containing the chapter audio files "
                              "(MP3, M4A/M4B, AAC, FLAC, WAV, OGG, Opus, "
                              "WMA, etc., mixed formats are fine).")
    parser.add_argument("-o", "--output", required=True, type=Path,
                         help="Path to the output .m4a file.")
    parser.add_argument("--use-filenames", action="store_true",
                         help="Use file names as chapter titles instead of "
                              "embedded metadata (the default). Falls back "
                              "to file names automatically if metadata is "
                              "missing.")
    parser.add_argument("--title", default="", help="Audiobook title tag (optional).")
    parser.add_argument("--author", default="", help="Audiobook author/artist tag (optional).")
    parser.add_argument("--bitrate", default="96k",
                         help="Output AAC bitrate, e.g. 64k, 96k, 128k (default: 96k).")
    parser.add_argument("--clean-titles", action="store_true",
                         help="Clean up chapter titles: replace underscores with "
                              "spaces and strip leading zeros from numbers. "
                              "Applies to both file name and metadata sources. "
                              "Disabled by default.")
    parser.add_argument("-j", "--jobs", type=int, default=os.cpu_count() or 1,
                         help="Number of chapters to encode in parallel "
                              "(default: number of CPU cores on this Mac).")
    parser.add_argument("--verbose", action="store_true",
                         help="Show ffmpeg's raw console output during the "
                              "final join step, including the full chapter "
                              "list with timestamps and any warnings (e.g. "
                              "'Non-monotonic DTS'). Hidden by default in "
                              "favour of a simple progress indicator.")
    args = parser.parse_args()

    check_dependency("ffmpeg")
    check_dependency("ffprobe")

    input_dir = args.input.expanduser().resolve()
    output_path = args.output.expanduser().resolve()

    if not input_dir.is_dir():
        print(f"Error: {input_dir} is not a valid directory.")
        sys.exit(1)

    if output_path.exists():
        print(f"{COLOUR_RED}Error: output file already exists: "
              f"{output_path}{COLOUR_RESET}")
        print(f"{COLOUR_RED}Choose a different --output path or remove "
              f"the existing file first.{COLOUR_RESET}")
        sys.exit(1)

    output_path.parent.mkdir(parents=True, exist_ok=True)

    files = get_audio_files(input_dir)
    print(f"Found {len(files)} audio file(s) in {input_dir}:")
    for p in files:
        print(f"  - {p.name}")

    titles = []
    for p in files:
        fallback = clean_title(p.stem) if args.clean_titles else p.stem
        if args.use_filenames:
            titles.append(fallback)
        else:
            titles.append(get_metadata_title(p, fallback, args.clean_titles))

    print("\nChapters that will be created:")
    for idx, t in enumerate(titles, start=1):
        print(f"  {idx:02d}. {t}")

    jobs = max(1, min(args.jobs, len(files)))

    try:
        confirm = safe_input("\nProceed with combining these files? [Y/n]: ").lower()
    except KeyboardInterrupt:
        restore_terminal()
        print("\nAborted.")
        sys.exit(130)
    if confirm not in ("", "y", "yes"):
        print("Aborted.")
        sys.exit(0)

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)

        results = encode_chapters_in_parallel(files, tmp_dir, args.bitrate, jobs)
        encoded_paths = [r[1] for r in results]
        durations = [r[2] for r in results]

        concat_path = build_concat_file(encoded_paths, tmp_dir)
        meta_path = build_chapters_metadata(durations, titles, tmp_dir)

        if args.verbose:
            print("Joining encoded chapters and writing chapter markers...")
        run_final_concat(concat_path, meta_path, output_path, args.title,
                          args.author, args.verbose, durations)

    print(f"\n{COLOUR_BOLD}Done. Audiobook saved to: {output_path}{COLOUR_RESET}")


def main() -> None:
    try:
        run()
    except KeyboardInterrupt:
        restore_terminal()
        print("\nCancelled by user.")
        sys.exit(130)


if __name__ == "__main__":
    main()
