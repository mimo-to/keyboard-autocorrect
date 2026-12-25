# keyboard-autocorrect

Local typo correction for KDE Plasma on Wayland. Text is masked, sent chunk-wise to a local Ollama server with advisory SymSpell hints, checked against sanity gates, and copied or pasted back. Any failed check falls back to the original text.

## Scope

- **Supported:** Linux, KDE Plasma on Wayland, `wl-clipboard`, `ydotool`, `qdbus6`, `kdialog`, `notify-send`, local Ollama (`127.0.0.1:11434`), English text.
- **Not supported yet:** GNOME, Hyprland, Sway, X11, macOS, Windows, non-English dictionaries, cloud APIs.
- **Privacy:** 100% local inference. No clipboard or user text is logged to disk (`ka:` logs emit metadata only).

See [docs/architecture.md](docs/architecture.md) for pipeline, masking, SymSpell, sanity-gate, and hotkey internals.

## Requirements

- Python 3.11+
- `wl-clipboard` (`wl-paste`, `wl-copy`)
- `ydotool` daemon running with access to `/dev/uinput` (`$XDG_RUNTIME_DIR/.ydotool_socket`)
- `qdbus6`, `journalctl`, `kdialog`, `notify-send`
- Local [Ollama](https://ollama.com/) with a pulled model (default: `qwen3:1.7b`)

## Install

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e .
```

This installs two entry points:

- `autocorrect-pipe` — stdin/stdout correction filter
- `autocorrect-hotkey` — KDE Wayland clipboard/selection hotkey wrapper

For source checkouts, `scripts/autocorrect-hotkey` runs `.venv/bin/python -m corrector.hotkey "$@"`.

## Usage

Start Ollama locally (`ollama serve`), then optionally initialize config templates and check dependencies:

```bash
.venv/bin/autocorrect-hotkey --init     # writes example config.toml, dictionary.txt, .desktop snippet (non-destructive)
.venv/bin/autocorrect-hotkey --doctor   # checks required binaries, ydotool socket, config, Ollama, and model
```

Then either pipe text:

```bash
printf 'teh quick brown fox\n' | .venv/bin/autocorrect-pipe --stats
```

or bind a KDE global shortcut (for example `Meta+Shift+Z`) to:

```bash
/path/to/keyboard-autocorrect/scripts/autocorrect-hotkey --auto
```

- `--auto` reads the `PRIMARY` selection (clipboard fallback), detects whether the focused KWin window is a terminal, writes the result with `wl-copy --sensitive`, pastes via `ydotool` (`Ctrl+V` or `Ctrl+Shift+V`), and restores the previous plain-text clipboard.
- Without `--auto`, it reads the clipboard and opens a `kdialog` preview before copying.
- Pass `--paragraphs` to chunk on blank lines instead of every newline.

## Development

```bash
make check    # unit tests + bytecode compile
make test     # unit tests only
make verify   # stdin/stdout smoke check (passes via fallback if Ollama is down)
```

To verify live Ollama inference rather than fallback, run `autocorrect-pipe --stats` and confirm `accepted=1 rejected=0 reasons=[]`.

## License

MIT — see [LICENSE](LICENSE).
