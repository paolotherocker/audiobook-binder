# audiobook-binder

Combine a folder of chapter-based audio files into a single **M4A**
audiobook file with embedded chapter markers, tags, and fast parallel
encoding.

Accepts a wide range of input formats — MP3, M4A/M4B, AAC, FLAC, WAV,
OGG, Opus, WMA, and anything else `ffmpeg` can decode — mixed together
in the same folder if needed. The output is always a single M4A (AAC)
file.

## Features

- Parallel chapter encoding across all CPU cores (via `multiprocessing`),
  much faster than a single sequential encode.
- Automatic chapter markers built from each file's real duration.
- Chapter titles pulled from embedded metadata tags by default, or from
  file names with `--use-filenames`.
- Live, single-line progress indicators (`MM:SS [chapter/total] [bar]`)
  for both the encoding and joining steps.
- Safe by default: refuses to overwrite an existing output file, and
  handles Ctrl-C cleanly without leaving your terminal in a broken state.
- `--verbose` mode to see raw `ffmpeg` output when troubleshooting.

## Requirements

- Python 3.9+
- [`ffmpeg`](https://ffmpeg.org/) and `ffprobe` available on your `PATH`

Install ffmpeg:

```bash
# macOS
brew install ffmpeg

# Debian/Ubuntu
sudo apt install ffmpeg

# Windows (via Chocolatey)
choco install ffmpeg
```

## Installation

It's recommended to install this tool inside a Python virtual
environment.

```bash
# Clone or download this repository, then from the project root:
python3 -m venv .venv
source .venv/bin/activate        # on Windows: .venv\Scripts\activate

pip install .
```

This installs the `audiobook-binder` command into your virtual
environment. Verify it's available:

```bash
audiobook-binder --help
```

To install in "editable" mode while developing (changes to the source
take effect immediately without reinstalling):

```bash
pip install -e .
```

## Usage

```bash
# Using embedded metadata "title" tags as chapter titles (default)
audiobook-binder -i ./chapters -o book.m4a

# Using file names as chapter titles instead
audiobook-binder -i ./chapters -o book.m4a --use-filenames

# Set audiobook title/author tags, and choose a re-encode bitrate
audiobook-binder -i ./chapters -o book.m4a \
    --title "Dune" --author "Frank Herbert" --bitrate 128k

# Clean up chapter titles (underscores -> spaces, strip leading zeros)
audiobook-binder -i ./chapters -o book.m4a --use-filenames --clean-titles

# Control how many CPU cores are used for parallel encoding
audiobook-binder -i ./chapters -o book.m4a --jobs 4

# Show ffmpeg's raw console output instead of the progress bar
audiobook-binder -i ./chapters -o book.m4a --verbose

# Show full help
audiobook-binder --help
```

### Options

| Flag | Description |
|---|---|
| `-i`, `--input` | Folder containing the chapter audio files (required) |
| `-o`, `--output` | Path to the output `.m4a` file (required) |
| `--use-filenames` | Use file names instead of embedded metadata as chapter titles |
| `--title` | Audiobook title tag |
| `--author` | Audiobook author/artist tag |
| `--bitrate` | Output AAC bitrate, e.g. `64k`, `96k`, `128k` (default: `96k`) |
| `--clean-titles` | Replace underscores with spaces and strip leading zeros in titles |
| `-j`, `--jobs` | Number of chapters to encode in parallel (default: all CPU cores) |
| `--verbose` | Show ffmpeg's raw output (chapter list, DTS warnings) instead of the progress bar |

### Supported input extensions

`.mp3`, `.m4a`, `.m4b`, `.aac`, `.flac`, `.wav`, `.wave`, `.ogg`, `.oga`,
`.opus`, `.wma`, `.aiff`, `.aif`, `.alac`

## How it works

1. Every chapter file is transcoded to AAC in its own process, in
   parallel across available CPU cores.
2. The individually encoded chapters are joined with a fast, lossless
   stream copy (no re-encoding at this stage).
3. Chapter markers are computed from each chapter's real encoded
   duration and embedded into the final M4A alongside your title/author
   tags.

## Uninstalling

```bash
pip uninstall audiobook-binder
```

## License

MIT
