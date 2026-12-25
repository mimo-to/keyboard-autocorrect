# Architecture

Local typo correction for KDE Plasma on Wayland: selection/clipboard text is masked, corrected chunk-wise by local Ollama with advisory SymSpell hints, sanity-checked, then copied or pasted back; any failed check falls back to the original text.

## Scope

- Supported: KDE Plasma Wayland, `wl-clipboard`, `ydotool`, local Ollama at `127.0.0.1:11434`, English text.
- 100% local: no cloud inference, no telemetry, no clipboard/user text written to disk (`ka:` logs carry metadata only).

## Masking (`corrector/masking.py`)

- Deterministic `⟦n⟧` placeholders replace, in regex order: fenced code blocks, inline backticks, URLs, shell comment/prompt lines, CLI command lines, absolute/relative Unix paths with extensions, `${VAR}`/`$VAR`.
- Input already containing `⟦`/`⟧` is left unmasked; unmasking requires sorted placeholder indices to equal each index exactly once, otherwise it fails.
- Chunking is line-preserving: `per_line=True` is the `correct_text()` default; `--paragraphs` splits on blank lines instead.
- In paragraph mode, standalone placeholder-only lines are isolated into their own chunks; blank, placeholder-only, and no-letter chunks are skipped unchanged via `is_skippable_chunk()`.

## SymSpell hints (`corrector/spell.py`)

- Advisory only: `symspellpy 6.10.2`, `max_dictionary_edit_distance=2`, `prefix_length=7`, bundled `frequency_dictionary_en_82_765.txt`; pickle cache under `$XDG_CACHE_HOME/keyboard-autocorrect/` (`~/.cache` fallback), saved via temp file + `replace()`.
- `GENERIC_PROTECTED` terms (slang, tech terms, dropped-apostrophe contractions) get no hints; tokens attached via `_`/`-`/`.` between alphanumerics are skipped by `_is_attached_token`.
- `build_hints()` uses `lookup(..., Verbosity.CLOSEST, max_edit_distance=2)`; for tokens of length >= 6, `word_segmentation` may add a joined-word split, ranked first only when `distance_sum <= 1` and `<= best_single_dist`, else appended last.
- Hints are hedged: use a suggestion only if it clearly fits, otherwise fix properly or keep the original word (`format_hints_block()`).

## Ollama (`corrector/pipeline.py`)

- `POST /api/chat`, default model `qwen3:1.7b`, host `127.0.0.1:11434`, `DEFAULT_TIMEOUT=10.0`, `keep_alive="5m"`, `temperature=0`, `num_predict = max(32, len(chunk)//2 + 32)`.
- `"think": false` only when capability-gated (`thinking` in capabilities, truthy `values` list with `len > 1`, strict `False in values`); `fetch_disable_thinking()` uses `DEFAULT_TIMEOUT` (forwarded from `correct_text()`) and caches results in `model_caps.json` atomically via temp file + `os.replace()`.
- User text is wrapped in `<text>...</text>`; outer tags are stripped from replies when unnested.
- Limits: `MAX_INPUT_CHARS=8000`, `MAX_CHUNKS=50`; oversize returns the original text. First backend error sets a `backend_down` circuit breaker and remaining chunks pass through.

## Sanity gates and fallback

- `check_sanity()` rejects to original on: `truncated` (`done_reason="length"`), `empty`, `prompt_leak` (`<think>`/`<text>`/`/no_think` tokens), `chatbot_reply` (known openers), `length_ratio` (<0.5 or >1.6 for originals >= 4 chars), `word_drop` (>= 5 words and loss beyond `max(1, words//10)`), `edit_budget` (distance above `max(3, 25% of length)`, case-insensitive).
- Also rejected: `placeholder_mismatch` and `backend_error`; unmask failure returns the original text. A trailing `?` dropped by the model is restored when the original ended with `?` and the candidate ends with none of `?`, `.`, `!`.
- `RunStats` counts chunks/rejections and lists reject reasons (`--stats`, stderr).

## Hotkey flow (`corrector/hotkey.py`)

- `--auto` reads `PRIMARY` selection first, clipboard as fallback; non-auto reads the clipboard. Non-text clipboard (image or no plain-text MIME via `--list-types`) skips auto-paste; prior clipboard is backed up and restored.
- Active window class is probed before inference via KWin D-Bus (`qdbus6` `loadScript`/`Script.run` + `journalctl` marker read); probe script is unloaded and temp file removed in `finally:`.
- Corrected text is written with `wl-copy --sensitive` (`stdout`/`stderr=DEVNULL`, `close_fds=True`) so transit copies skip clipboard history and never inherit the lock FD.
- Paste uses `ydotool key` evdev chords (`--key-delay 25`, `build_paste_args()`, default physical `V`=47, overridable via `paste_key_evdev` in `1..767`): GUI `Ctrl+V`, terminal classes `Ctrl+Shift+V`; settle `0.20s` before paste, `0.40s` after paste before restoring the backup.
- Non-auto flow shows a `kdialog` preview (HTML-escaped, unified diff for multi-line text, truncated at 1500 chars); cancel copies nothing. Runs are serialized via a non-blocking `fcntl.flock` lockfile opened with `O_NOFOLLOW | O_NONBLOCK` + `fstat` (`S_ISREG` + matching UID) under a validated `_runtime_dir()` (fallback `/tmp/keyboard-autocorrect-$UID.lock`), FD closed in `finally:`.

## Config (`corrector/config.py`)

- TOML at `$XDG_CONFIG_HOME/keyboard-autocorrect/config.toml` (`~/.config` fallback; empty/relative `XDG_CONFIG_HOME` ignored) plus `dictionary.txt` beside it; protected terms are normalized (strip/lowercase, no embedded newlines) and merged into `GENERIC_PROTECTED`. Keys: `host`, `model`, `timeout`, `keep_alive`, `use_hints`, `per_line`, `preview`, `paste_key_evdev`, `extra_protected`.
- CLI flags override config in both entrypoints: `--config`, `--no-user-config`, `--model`, `--host`, `--timeout`, `--keep-alive`, `--hints`/`--no-hints`, `--per-line`/`--no-per-line`, `--paragraphs` (plus hotkey-only `--preview`/`--no-preview`, `--auto`, `--doctor`, `--init`; pipeline-only `--stats`).

## Module map

- `corrector/config.py` — TOML/dictionary loading and validation (`host`/`model`/`timeout`/`keep_alive`/`paste_key_evdev`), `parse_keep_alive()`, `resolve_per_line()`.
- `corrector/pipeline.py` — `correct_text()` entrypoint, Ollama client, stdin/stdout CLI (`--config/--no-user-config/--model/--host/--timeout/--keep-alive/--paragraphs/--per-line/--no-per-line/--hints/--no-hints/--stats`).
- `corrector/masking.py` — protected-span masking, chunking, sanity gates.
- `corrector/spell.py` — SymSpell loading/cache, `GENERIC_PROTECTED`, hint builder/formatter.
- `corrector/hotkey.py` — selection/clipboard capture, KWin probe, preview, `ydotool` paste, locking, `--doctor` checks, `--init` templates.
- `corrector/__init__.py` — package marker.
- `scripts/autocorrect-hotkey` — bash entry: `cd` to repo root, `exec .venv/bin/python -m corrector.hotkey "$@"`.
