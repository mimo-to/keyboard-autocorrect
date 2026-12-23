import re

_MASK_RE = re.compile(r"⟦(\d+)⟧")

_PROTECTED_RE = re.compile(
    r"```[\s\S]*?```"
    r"|`[^`\n]+`"
    r"|https?://[^\s<>)\"']+"
    r"|(?m:^[ \t]*(?:\$|#)[ \t]+[^\n]+)"
    r"|(?m:^[ \t]*(?:sudo|git|ls|cd|cat|grep|rg|find|rm|cp|mv|mkdir|chmod|chown|journalctl|ssh|sed|awk|pytest|echo|pacman|paru|systemctl|ollama|python3?|pip|uv|cargo|npm|pnpm|docker|curl)\s+(?=[^\n]*(?:&&|\|\||[|>]|\s-[A-Za-z]|/))[^\n]+)"
    r"|(?m:^[ \t]*(?:git\s+(?:status|diff|log|branch|add|commit|push|pull)|make(?:\s+[A-Za-z0-9_.-]+)*|ollama\s+(?:list|ps|show|pull|rm))[ \t]*$)"
    r"|(?<![\w./])(?:~|\.)?/(?:[A-Za-z0-9._@+-]+/)*[A-Za-z0-9._@+-]+"
    r"|\b[A-Za-z0-9_.-]+/[A-Za-z0-9._@+-]+\.[A-Za-z0-9]{1,8}\b"
    r"|\$\{[A-Za-z_][A-Za-z0-9_:-]*\}"
    r"|\$[A-Za-z][A-Za-z0-9_.:-]*"
)

_PARAGRAPH_SEP_RE = re.compile(r"(\r?\n(?:[ \t]*\r?\n)+)")
_LINE_SEP_RE = re.compile(r"(\r?\n(?:[ \t]*\r?\n)*)")
_STANDALONE_MASK_LINE_RE = re.compile(r"(\r?\n)([ \t]*⟦\d+⟧[ \t]*)(?=\r?\n|$)")
_PLACEHOLDER_ONLY_RE = re.compile(r"^[\s⟦⟧\d]+$")
_HAS_LETTER_RE = re.compile(r"[A-Za-z]")
_SANITY_WORD_RE = re.compile(r"[A-Za-z0-9]+(?:'[A-Za-z0-9]+)*|⟦\d+⟧")

_LEAK_TOKENS = ("<think>", "</think>", "/no_think", "<text>", "</text>")
_CHATBOT_OPENERS = (
    "what are you looking for",
    "what are you referring to",
    "what are you asking",
    "how can i help",
    "i'm sorry",
    "i am sorry",
    "i cannot",
    "sure!",
    "sure,",
    "here's",
    "here is",
    "certainly",
)


def mask_protected(text: str) -> tuple[str, list[str]]:
    if "⟦" in text or "⟧" in text:
        return text, []
    tokens: list[str] = []

    def _replace(match: re.Match[str]) -> str:
        idx = len(tokens)
        tokens.append(match.group(0))
        return f"⟦{idx}⟧"

    return _PROTECTED_RE.sub(_replace, text), tokens


def unmask_protected(text: str, tokens: list[str]) -> str | None:
    if not tokens:
        return None if _MASK_RE.search(text) else text
    found = [int(m.group(1)) for m in _MASK_RE.finditer(text)]
    if sorted(found) != list(range(len(tokens))):
        return None
    return _MASK_RE.sub(lambda m: tokens[int(m.group(1))], text)


def split_chunks(text: str, *, per_line: bool = False) -> tuple[list[str], list[str]]:
    sep_re = _LINE_SEP_RE if per_line else _PARAGRAPH_SEP_RE
    raw_parts = sep_re.split(text)
    if per_line:
        chunks = [raw_parts[i] for i in range(0, len(raw_parts), 2)]
        seps = [raw_parts[i + 1] if i + 1 < len(raw_parts) else "" for i in range(0, len(raw_parts), 2)]
        return chunks, seps
    chunks: list[str] = []
    seps: list[str] = []

    def _push(chunk: str, sep: str) -> None:
        chunks.append(chunk)
        seps.append(sep)

    for i in range(0, len(raw_parts), 2):
        para = raw_parts[i]
        para_sep = raw_parts[i + 1] if i + 1 < len(raw_parts) else ""
        sub = _STANDALONE_MASK_LINE_RE.split(para)
        if len(sub) == 1:
            _push(para, para_sep)
            continue
        pos = 0
        # Split produces [head, nl, mask_line, tail, nl, mask_line, ...].
        while pos < len(sub):
            piece = sub[pos]
            if pos + 2 < len(sub):
                _push(piece, sub[pos + 1])
                _push(sub[pos + 2], "")
                pos += 3
            else:
                if piece == "" and chunks and seps[-1] == "":
                    seps[-1] = para_sep
                elif piece.startswith(("\n", "\r")) and chunks and seps[-1] == "":
                    nl_match = re.match(r"\r?\n", piece)
                    if nl_match:
                        seps[-1] = nl_match.group(0)
                        _push(piece[nl_match.end():], para_sep)
                    else:
                        _push(piece, para_sep)
                else:
                    _push(piece, para_sep)
                pos += 1
    return chunks, seps


def join_chunks(chunks: list[str], seps: list[str]) -> str:
    return "".join(c + s for c, s in zip(chunks, seps))


def is_skippable_chunk(chunk: str) -> bool:
    stripped = chunk.strip()
    if not stripped:
        return True
    if _PLACEHOLDER_ONLY_RE.fullmatch(stripped):
        return True
    return not _HAS_LETTER_RE.search(_MASK_RE.sub("", stripped))


def edit_distance(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        curr = [i] + [0] * len(b)
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            curr[j] = min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost)
        prev = curr
    return prev[-1]


def check_sanity(original: str, candidate: str, done_reason: str = "stop") -> str | None:
    if done_reason == "length":
        return "truncated"
    orig_s = original.strip()
    cand_s = candidate.strip()
    if orig_s and not cand_s:
        return "empty"
    if not orig_s:
        return None
    cand_low = cand_s.lower()
    orig_low = orig_s.lower()
    for tok in _LEAK_TOKENS:
        if tok in cand_low and tok not in orig_low:
            return "prompt_leak"
    for opener in _CHATBOT_OPENERS:
        if cand_low.startswith(opener) and not orig_low.startswith(opener):
            return "chatbot_reply"
    if len(orig_s) >= 4:
        ratio = len(cand_s) / len(orig_s)
        if ratio < 0.5 or ratio > 1.6:
            return "length_ratio"
    # Allow small merges ("to o" -> "too"), reject multi-word or clause drops.
    orig_words = len(_SANITY_WORD_RE.findall(orig_s))
    if orig_words >= 5:
        cand_words = len(_SANITY_WORD_RE.findall(cand_s))
        if cand_words < orig_words - max(1, orig_words // 10):
            return "word_drop"
    # Compare lowercased so ALL-CAPS normalization does not trip the budget.
    dist = edit_distance(orig_low, cand_low)
    budget = max(3, int(len(orig_s) * 0.25))
    if dist > budget:
        return "edit_budget"
    return None
