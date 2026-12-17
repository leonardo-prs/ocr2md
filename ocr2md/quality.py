"""Checks on a page transcription, cheap enough to run on every page.

``assess`` returns the problems found in a page's Markdown. The runner redoes a
page with a severe problem once and keeps the better of the two attempts.

When the page has a trustworthy text layer, the transcription is compared with
it word by word: a low recall means the model skipped text, which is the most
common silent failure of vision OCR (dropped table rows, a missed column).
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field

# LaTeX commands that stand for a character, so "\alpha" and "α" compare equal.
_LATEX_SYMBOLS = {
    "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ", "epsilon": "ε", "varepsilon": "ε",
    "zeta": "ζ", "eta": "η", "theta": "θ", "vartheta": "θ", "iota": "ι", "kappa": "κ",
    "lambda": "λ", "mu": "μ", "nu": "ν", "xi": "ξ", "pi": "π", "rho": "ρ", "sigma": "σ",
    "tau": "τ", "upsilon": "υ", "phi": "φ", "varphi": "φ", "chi": "χ", "psi": "ψ",
    "omega": "ω", "Gamma": "Γ", "Delta": "Δ", "Theta": "Θ", "Lambda": "Λ", "Xi": "Ξ",
    "Pi": "Π", "Sigma": "Σ", "Phi": "Φ", "Psi": "Ψ", "Omega": "Ω",
}
_LATEX_CMD = re.compile(r"\\([A-Za-z]+)")
_WORD = re.compile(r"\w+", re.UNICODE)
_DIAGRAM = re.compile(r"\[DIAGRAM:.*?\]", re.S)
_COMMENT = re.compile(r"<!--.*?-->", re.S)
_MERMAID = re.compile(r"```mermaid.*?```", re.S)
_LINK_URL = re.compile(r"\]\([^)]*\)")


_SUBSUP_TAG = re.compile(r"</?su[bp]>", re.I)
_LATEX_FONT = re.compile(
    r"\\(?:mathrm|mathit|mathbf|mathsf|mathtt|mathcal|mathbb|mathfrak|boldsymbol|operatorname"
    r"|text|textrm|textit|textbf|texttt|textsf|emph|left|right|bigl|bigr|Bigl|Bigr|big|Big)(?![A-Za-z])"
)


def normalize_words(text: str) -> list[str]:
    """Lower-case word tokens, with Markdown, LaTeX and Unicode variants folded.

    Subscripts and superscripts are glued to their base ("D_i", "D<sub>i</sub>"
    and the text layer's "Di" all become "di"), because a PDF text layer prints
    them without a separator.
    """
    text = unicodedata.normalize("NFKC", text)
    text = _LINK_URL.sub("]", text)
    text = _SUBSUP_TAG.sub("", text)
    text = re.sub(_LATEX_FONT.pattern + r"\s*\{([^{}]*)\}", r"\1", text)  # \mathrm{X} → X
    text = _LATEX_FONT.sub("", text)
    text = _LATEX_CMD.sub(lambda m: _LATEX_SYMBOLS.get(m.group(1), " "), text)
    text = re.sub(r"[_^]\{([^{}]*)\}", r"\1", text)  # glue sub/superscripts to their base
    text = re.sub(r"[_^]", "", text)
    text = re.sub(r"[{}]", " ", text)
    text = re.sub(r"(\w)-\s*\n\s*(\w)", r"\1\2", text)  # line-end hyphenation
    text = re.sub(r"(?<=\w)-(?=\w)", "", text)  # "three-processor" vs "threeprocessor"
    return [w for w in _WORD.findall(text.lower())]


def content_words(markdown: str) -> list[str]:
    """Words of a transcription that come from the page (not descriptions or comments)."""
    text = _COMMENT.sub(" ", markdown)
    text = _DIAGRAM.sub(" ", text)
    text = _MERMAID.sub(" ", text)
    return normalize_words(text)


def recall(reference: list[str], candidate: list[str]) -> float:
    """Share of reference words (as a multiset) found in the candidate."""
    if not reference:
        return 1.0
    ref, cand = Counter(reference), Counter(candidate)
    hit = sum(min(n, cand[w]) for w, n in ref.items())
    return hit / sum(ref.values())


@dataclass
class Assessment:
    issues:   list[str] = field(default_factory=list)
    severe:   bool = False
    coverage: float | None = None  # recall of the text layer, when there is one

    @property
    def score(self) -> float:
        """Higher is better; used to pick between two attempts."""
        s = self.coverage if self.coverage is not None else 1.0
        return s - 0.5 * self.severe - 0.05 * len(self.issues)


def _repetition(lines: list[str]) -> str | None:
    """A degenerate loop: the same non-trivial line over and over."""
    meaningful = [ln.strip() for ln in lines if len(ln.strip()) >= 8 and not set(ln.strip()) <= set("|-: ")]
    if len(meaningful) < 12:
        return None
    line, n = Counter(meaningful).most_common(1)[0]
    if n >= 8 and n / len(meaningful) > 0.3:
        return f"repetition: a line repeats {n} times"
    # A long word sequence repeated over most of the tail (punctuation-only tokens,
    # such as dot leaders, ignored). Repeated short phrases are normal in tables.
    words = [w for w in " ".join(meaningful[-40:]).split() if any(c.isalnum() for c in w)]
    size = 12
    if len(words) >= 8 * size:
        grams = Counter(tuple(words[i:i + size]) for i in range(len(words) - size))
        _, n = grams.most_common(1)[0]
        if n >= 8 and n * size >= 0.6 * len(words):
            return "repetition: the output ends in a loop"
    return None


def _table_issues(lines: list[str]) -> list[str]:
    issues: list[str] = []
    block: list[str] = []
    for ln in lines + [""]:
        if ln.strip().startswith("|"):
            block.append(ln.strip())
            continue
        if len(block) >= 3:
            counts = [len(re.findall(r"(?<!\\)\|", row)) for row in block]
            if len(set(counts)) > 1:
                issues.append("table: rows have different column counts")
        block = []
    return issues


def _math_issues(text: str) -> list[str]:
    stripped = re.sub(r"```.*?```", "", text, flags=re.S)
    if stripped.count("$$") % 2:
        return ["math: unbalanced $$"]
    return []


def _coverage_tokens(words: list[str]) -> list[str]:
    """Tokens of 3+ characters. Short ones are mostly math variables and indices,
    whose text-layer form ("Rn−1") and LaTeX form ("R_{n-1}") tokenize differently."""
    return [w for w in words if len(w) >= 3]


def assess(markdown: str, text_layer: str = "", truncated: bool = False) -> Assessment:
    out = Assessment()
    lines = markdown.splitlines()

    if truncated:
        out.issues.append("truncated: output limit reached")
        out.severe = True
    rep = _repetition(lines)
    if rep:
        out.issues.append(rep)
        out.severe = True
    out.issues += _table_issues(lines)
    out.issues += _math_issues(markdown)

    if text_layer:
        ref = _coverage_tokens(normalize_words(text_layer))
        if len(ref) >= 30:
            # All output words count here, figure descriptions included: a chart's
            # labels are in the text layer and belong in its description.
            cand = _coverage_tokens(normalize_words(_COMMENT.sub(" ", markdown)))
            out.coverage = round(recall(ref, cand), 3)
            if out.coverage < 0.75:
                out.issues.append(f"coverage: only {out.coverage:.0%} of the text layer transcribed")
                out.severe = True
    return out


_FENCE = re.compile(r"^```(?:markdown|md)?\s*\n(.*)\n```\s*$", re.S)
_PREAMBLE = re.compile(r"^(here is|here's|below is|sure[,!])[^\n]*\n+", re.I)


def clean(markdown: str) -> str:
    """Remove wrappers models sometimes add despite the instructions."""
    text = markdown.strip()
    m = _FENCE.match(text)
    if m:
        text = m.group(1).strip()
    text = _PREAMBLE.sub("", text, count=1)
    return text
