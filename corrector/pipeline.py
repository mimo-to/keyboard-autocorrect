#!/usr/bin/env python3
import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from corrector.masking import (
    check_sanity,
    is_skippable_chunk,
    join_chunks,
    mask_protected,
    split_chunks,
    unmask_protected,
)
from corrector.spell import build_hints, format_hints_block

DEFAULT_HOST = "http://127.0.0.1:11434"
DEFAULT_MODEL = "qwen3:1.7b"
DEFAULT_TIMEOUT = 60.0
DEFAULT_KEEP_ALIVE: str | int = "5m"
MAX_INPUT_CHARS = 8000
MAX_CHUNKS = 50

SYSTEM_PROMPT = (
    "You fix typing errors only.\n"
    "Rules:\n"
    "- Output ONLY the corrected text, nothing else.\n"
    "- Never answer questions, add commentary, or drop words/trailing question marks.\n"
    "- Fix typos, transposed/missing/doubled letters, and obvious split or joined words.\n"
    "- Keep all ⟦n⟧ placeholders exactly unchanged, same count and position.\n"
    "- Never change these words: nah, ig, wtf, bruhh, u, cuz, nd, paru, herder, "
    "opencode, wordwrap, ades, deadlock, marvel rivals, dont, cant, isnt, im, youre.\n"
    "- Keep line breaks and punctuation unchanged."
)

_EDGE_WS_RE = re.compile(r"^(\s*)([\s\S]*?)(\s*)$")
_MASK_IDX_RE = re.compile(r"⟦(\d+)⟧")

GenerateFn = Callable[[str, bool], tuple[str, str]]


@dataclass
class RunStats:
    chunks_total: int = 0
    chunks_skipped: int = 0
    chunks_accepted: int = 0
    chunks_rejected: int = 0
    reject_reasons: list[str] = field(default_factory=list)


def should_disable_thinking(show_data: dict) -> bool:
    caps = show_data.get("capabilities")
    thinking = show_data.get("thinking")
    if not isinstance(caps, list) or "thinking" not in caps:
        return False
    if not isinstance(thinking, dict):
        return False
    values = thinking.get("values")
    return (
        isinstance(values, list)
        and len(values) > 1
        and any(v is False for v in values)
    )


def _caps_cache_path() -> Path:
    base = Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache"))
    return base / "keyboard-autocorrect" / "model_caps.json"


def _post_json(url: str, payload: dict, timeout: float) -> dict:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_disable_thinking(
    host: str = DEFAULT_HOST,
    model: str = DEFAULT_MODEL,
    timeout: float = 15.0,
    use_cache: bool = True,
) -> bool:
    key = f"{host.rstrip('/')}|{model}"
    cache_path = _caps_cache_path()
    cached: dict[str, bool] = {}
    if use_cache and cache_path.is_file():
        try:
            loaded = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cached = {k: bool(v) for k, v in loaded.items()}
                if key in cached:
                    return cached[key]
        except (OSError, ValueError):
            pass
    try:
        data = _post_json(f"{host.rstrip('/')}/api/show", {"model": model}, timeout)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return False
    result = should_disable_thinking(data)
    if use_cache:
        try:
            cached[key] = result
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(json.dumps(cached), encoding="utf-8")
        except OSError:
            pass
    return result


def build_user_message(text: str, hints: list[tuple[str, list[str]]] | None = None) -> str:
    msg = (
        f"<text>\n{text}\n</text>\n"
        "Fix only typing errors inside <text> above and return only the corrected text without tags."
    )
    hint_block = format_hints_block(hints or [])
    if hint_block:
        msg = f"{msg}\n\n{hint_block}"
    return msg


def _strip_outer_text_tags(candidate: str) -> str:
    s = candidate.strip()
    if s.startswith("<text>") and s.endswith("</text>"):
        inner = s[len("<text>") : -len("</text>")].strip("\r\n")
        if "<text>" not in inner and "</text>" not in inner:
            return inner
    return candidate


def ollama_generate(
    chunk: str,
    disable_thinking: bool,
    *,
    host: str = DEFAULT_HOST,
    model: str = DEFAULT_MODEL,
    keep_alive: str | int = DEFAULT_KEEP_ALIVE,
    timeout: float = DEFAULT_TIMEOUT,
    hints: list[tuple[str, list[str]]] | None = None,
) -> tuple[str, str]:
    payload: dict = {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": build_user_message(chunk, hints)},
        ],
        "stream": False,
        "keep_alive": keep_alive,
        "options": {
            "temperature": 0,
            "num_predict": max(32, len(chunk) // 2 + 32),
        },
    }
    # Qwen3's template appends " /no_think" to the last user turn when think=false.
    if disable_thinking:
        payload["think"] = False
    data = _post_json(f"{host.rstrip('/')}/api/chat", payload, timeout)
    msg = data.get("message") or {}
    content = msg.get("content")
    if not isinstance(content, str):
        raise ValueError("missing message content")
    return content, str(data.get("done_reason") or "stop")


def _mask_indices(text: str) -> list[int]:
    return [int(m.group(1)) for m in _MASK_IDX_RE.finditer(text)]


def _restore_trailing_question(original: str, candidate: str) -> str:
    if original.endswith("?") and not candidate.endswith(("?", ".", "!")):
        space = " " if original.endswith(" ?") else ""
        return f"{candidate}{space}?"
    return candidate


def correct_text(
    text: str,
    *,
    model: str = DEFAULT_MODEL,
    host: str = DEFAULT_HOST,
    keep_alive: str | int = DEFAULT_KEEP_ALIVE,
    timeout: float = DEFAULT_TIMEOUT,
    disable_thinking: bool | None = None,
    use_hints: bool = True,
    per_line: bool = True,
    generate_fn: GenerateFn | None = None,
    stats: RunStats | None = None,
) -> str:
    run_stats = stats if stats is not None else RunStats()
    if not text or not text.strip():
        return text
    if len(text) > MAX_INPUT_CHARS:
        run_stats.reject_reasons.append("input_too_large")
        return text

    masked, tokens = mask_protected(text)
    chunks, seps = split_chunks(masked, per_line=per_line)
    run_stats.chunks_total = len(chunks)
    if len(chunks) > MAX_CHUNKS:
        run_stats.reject_reasons.append("too_many_chunks")
        return text

    if generate_fn is None:
        use_no_think = (
            fetch_disable_thinking(host=host, model=model)
            if disable_thinking is None
            else disable_thinking
        )
        gen = None
    else:
        use_no_think = bool(disable_thinking) if disable_thinking is not None else True
        gen = generate_fn

    out_chunks: list[str] = []
    backend_down = False
    for chunk in chunks:
        if backend_down:
            run_stats.chunks_skipped += 1
            out_chunks.append(chunk)
            continue
        if is_skippable_chunk(chunk):
            run_stats.chunks_skipped += 1
            out_chunks.append(chunk)
            continue

        ws_match = _EDGE_WS_RE.match(chunk)
        lead, core, trail = ws_match.groups() if ws_match else ("", chunk, "")
        expected_ids = sorted(_mask_indices(core))

        try:
            if gen is not None:
                raw_cand, done_reason = gen(core, use_no_think)
            else:
                hints = build_hints(core) if use_hints else []
                raw_cand, done_reason = ollama_generate(
                    core,
                    use_no_think,
                    host=host,
                    model=model,
                    keep_alive=keep_alive,
                    timeout=timeout,
                    hints=hints,
                )
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            run_stats.chunks_rejected += 1
            run_stats.reject_reasons.append("backend_error")
            out_chunks.append(chunk)
            backend_down = True
            continue

        cand = _strip_outer_text_tags(raw_cand).strip()
        if sorted(_mask_indices(cand)) != expected_ids:
            run_stats.chunks_rejected += 1
            run_stats.reject_reasons.append("placeholder_mismatch")
            out_chunks.append(chunk)
            continue

        cand = _restore_trailing_question(core, cand)
        reason = check_sanity(core, cand, done_reason)
        if reason is not None:
            run_stats.chunks_rejected += 1
            run_stats.reject_reasons.append(reason)
            out_chunks.append(chunk)
            continue

        run_stats.chunks_accepted += 1
        out_chunks.append(f"{lead}{cand}{trail}")

    unmasked = unmask_protected(join_chunks(out_chunks, seps), tokens)
    if unmasked is None:
        return text
    return unmasked


def main() -> int:
    parser = argparse.ArgumentParser(description="Local typo-correction pipeline.")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--keep-alive", default=str(DEFAULT_KEEP_ALIVE))
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT)
    parser.add_argument(
        "--paragraphs",
        action="store_true",
        help="Chunk on blank lines instead of every newline.",
    )
    parser.add_argument("--no-hints", action="store_true", help="Disable SymSpell hints.")
    parser.add_argument("--stats", action="store_true", help="Print counts/reasons to stderr.")
    args = parser.parse_args()

    keep_alive: str | int = int(args.keep_alive) if args.keep_alive.isdigit() else args.keep_alive
    stats = RunStats()
    raw = sys.stdin.read()
    out = correct_text(
        raw,
        model=args.model,
        host=args.host,
        keep_alive=keep_alive,
        timeout=args.timeout,
        use_hints=not args.no_hints,
        per_line=not args.paragraphs,
        stats=stats,
    )
    sys.stdout.write(out)
    if args.stats:
        sys.stderr.write(
            f"chunks={stats.chunks_total} skipped={stats.chunks_skipped} "
            f"accepted={stats.chunks_accepted} rejected={stats.chunks_rejected} "
            f"reasons={stats.reject_reasons}\n"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
