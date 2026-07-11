# audiobook_binder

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