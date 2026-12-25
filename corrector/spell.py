import importlib.metadata
import importlib.resources
import os
import re
import tempfile
from functools import lru_cache
from pathlib import Path

try:
    from symspellpy import SymSpell, Verbosity
except ImportError:  # pragma: no cover - stdlib-only fallback
    SymSpell = None
    Verbosity = None

_MASK_TOKEN_RE = re.compile(r"⟦\d+⟧")
_WORD_RE = re.compile(r"[A-Za-z]+(?:'[A-Za-z]+)*")

GENERIC_PROTECTED = frozenset(
    {
        # Slang and informal markers
        "nah", "ig", "wtf", "omg", "bruhh", "bruh", "cuz", "nd", "ppl", "idk",
        "pls", "thx", "tbh", "imo", "ok", "okay", "ur",
        # Generic computing, Linux, and KDE terms
        "kde", "kwin", "wayland", "sysadmin", "dolphin", "gui",
        "pdfs", "pdf", "git", "nlp", "cli", "llm", "ollama",
        "gnome", "linux", "gpu", "cpu", "ram", "vram", "bios", "uefi",
        "ghostty", "konsole", "vulkan", "stdout",
        "uinput", "rsync", "socat",
        # Common apostrophe-dropped contractions (SymSpell suggests wrong words)
        "dont", "cant", "isnt", "wasnt", "werent", "didnt", "doesnt", "arent",
        "wont", "wouldnt", "couldnt", "shouldnt", "havent", "hasnt", "hadnt",
        "ive", "im", "youre", "thats", "theres", "whats", "lets", "theyre",
    }
)


def normalize_protected_terms(terms) -> frozenset[str]:
    out: set[str] = set()
    for term in terms:
        if "\r" in term or "\n" in term:
            raise ValueError("protected term must not contain newline")
        cleaned = term.strip().lower()
        if cleaned:
            out.add(cleaned)
    return frozenset(out)


def is_available() -> bool:
    return SymSpell is not None


def _cache_path() -> Path:
    base = Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache"))
    ver = importlib.metadata.version("symspellpy")
    return base / "keyboard-autocorrect" / f"symspell-{ver}.pkl"


@lru_cache(maxsize=1)
def _load_symspell():
    if SymSpell is None:
        return None
    cache = _cache_path()
    if cache.is_file():
        sym = SymSpell(max_dictionary_edit_distance=2, prefix_length=7)
        try:
            if sym.load_pickle(str(cache)) and sym.words:
                return sym
        except Exception:
            pass

    sym = SymSpell(max_dictionary_edit_distance=2, prefix_length=7)
    res = importlib.resources.files("symspellpy")
    # Bigram dict is unused by lookup()/word_segmentation(); skipping saves ~0.15s per cold load.
    sym.load_dictionary(
        str(res / "frequency_dictionary_en_82_765.txt"), term_index=0, count_index=1
    )
    tmp_path: Path | None = None
    try:
        cache.parent.mkdir(parents=True, exist_ok=True)
        fd, raw_tmp = tempfile.mkstemp(
            dir=cache.parent,
            prefix=f".{cache.name}.",
            suffix=".tmp",
        )
        tmp_path = Path(raw_tmp)
        os.close(fd)
        sym.save_pickle(str(tmp_path))
        os.replace(tmp_path, cache)
        tmp_path = None
    except OSError:
        pass
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
    return sym


def _is_attached_token(text: str, start: int, end: int) -> bool:
    if start > 0:
        prev = text[start - 1]
        if prev in "_-" or (prev == "." and start > 1 and text[start - 2].isalnum()):
            return True
    if end < len(text):
        nxt = text[end]
        if nxt in "_-" or (nxt == "." and end + 1 < len(text) and text[end + 1].isalnum()):
            return True
    return False


def build_hints(
    text: str,
    *,
    max_hints: int = 15,
    max_candidates: int = 3,
    sym=None,
    protected_terms: frozenset[str] | None = None,
) -> list[tuple[str, list[str]]]:
    terms = (
        GENERIC_PROTECTED
        if protected_terms is None
        else normalize_protected_terms(protected_terms)
    )
    engine = sym if sym is not None else _load_symspell()
    if engine is None:
        return []
    cleaned = _MASK_TOKEN_RE.sub(" ", text)
    hints: list[tuple[str, list[str]]] = []
    seen: set[str] = set()
    for match in _WORD_RE.finditer(cleaned):
        tok = match.group(0)
        if len(tok) < 3 or "'" in tok or _is_attached_token(cleaned, match.start(), match.end()):
            continue
        low = tok.lower()
        if low in seen or low in terms or low in engine.words:
            continue
        seen.add(low)
        sugs = engine.lookup(
            low,
            Verbosity.CLOSEST,
            max_edit_distance=2,
            ignore_token=r"\d+",
        )
        ranked = [s for s in sugs if s.term != low]
        cands: list[str] = []
        for s in ranked:
            if s.term not in cands:
                cands.append(s.term)
            if len(cands) >= max_candidates:
                break
        if len(low) >= 6:
            seg = engine.word_segmentation(low, max_edit_distance=2)
            parts = seg.corrected_string.split()
            if (
                len(parts) > 1
                and seg.distance_sum <= 2
                and all(len(p) >= 2 for p in parts)
                and seg.corrected_string not in cands
            ):
                # Put segmentation first only when edit-clean (joined words), not noisy splits like "as prise".
                best_single_dist = ranked[0].distance if ranked else 99
                if seg.distance_sum <= 1 and seg.distance_sum <= best_single_dist:
                    cands.insert(0, seg.corrected_string)
                else:
                    cands.append(seg.corrected_string)
                cands = cands[:max_candidates]
        if cands:
            hints.append((tok, cands))
            if len(hints) >= max_hints:
                break
    return hints


def format_hints_block(hints: list[tuple[str, list[str]]]) -> str:
    if not hints:
        return ""
    lines = [
        "Suspected typos (use a suggestion only if it clearly fits; "
        "otherwise fix properly or keep the original word):"
    ]
    for tok, cands in hints:
        lines.append(f"- {tok}: {', '.join(cands)}")
    return "\n".join(lines)
