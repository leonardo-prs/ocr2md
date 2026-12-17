"""Accuracy / speed / token benchmark for ocr2md settings.

A corpus is a folder with ``meta.json``:

    {"<name>": {"src": "<document path>", "page": 12, "gt": "<reference text>",
                "scanned": false}, ...}

Each entry is one page of a real document (converted in place, so document-level
steps such as running-header detection and bookmarks work as in production) and
``gt`` its reference text: for born-digital pages, the text layer minus running
headers and footers. A "scanned" entry is an image-only copy of a born-digital
page, scored against the original's text.

Scores per page (word multisets, Markdown/LaTeX folded, see quality.normalize_words):

- recall:    share of reference words found in the output (skipped text lowers it)
- precision: share of output words found in the reference (invented text lowers it)
- numbers:   recall restricted to tokens with digits (the costliest OCR errors)
- order:     similarity of the word sequences (reading order)

Usage:
    uv run python bench/run.py CORPUS_DIR OUT_DIR --config name key=value ... [--config ...]
    e.g. --config base grounding=auto --config vision grounding=off --config dpi150 dpi=150
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time
from difflib import SequenceMatcher
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ocr2md.api import convert_document  # noqa: E402
from ocr2md.quality import content_words, normalize_words, recall  # noqa: E402


def _coerce(value: str):
    for conv in (int, float):
        try:
            return conv(value)
        except ValueError:
            pass
    if value.lower() in ("true", "false"):
        return value.lower() == "true"
    if value.lower() == "none":
        return None
    return value


def score(gt: str, markdown: str) -> dict:
    ref = normalize_words(gt)
    out_all = normalize_words(markdown.replace("<!--", " ").replace("-->", " "))
    out_content = content_words(markdown)
    nums_ref = [w for w in ref if any(c.isdigit() for c in w)]
    nums_out = [w for w in out_all if any(c.isdigit() for c in w)]
    order = SequenceMatcher(None, ref, out_content, autojunk=False).ratio() if ref else 1.0
    return {
        "recall": round(recall(ref, out_all), 4),
        "precision": round(recall(out_content, ref), 4) if out_content else 0.0,
        "numbers": round(recall(nums_ref, nums_out), 4),
        "order": round(order, 4),
    }


async def run_config(name: str, params: dict, corpus: Path, out_dir: Path, meta: dict, only: list[str]) -> dict:
    target = out_dir / name
    target.mkdir(parents=True, exist_ok=True)
    names = [n for n in meta if not only or n in only]

    async def one(n: str) -> dict:
        t0 = time.perf_counter()
        entry = meta[n]
        doc = await convert_document(
            entry["src"], pages=str(entry["page"]), show_progress=False,
            page_markers=False, fresh=True, **params,
        )
        md = doc.markdown
        (target / f"{n}.md").write_text(md, encoding="utf-8")
        page = doc.pages[0]
        row = {"page": n, **score(meta[n]["gt"], md), "seconds": round(time.perf_counter() - t0, 1),
               "in": doc.usage.input_tokens, "out": doc.usage.output_tokens,
               "requests": doc.usage.requests, "issues": page.issues, "failed": bool(doc.failed_pages),
               "kind": page.kind, "grounded": page.grounded}
        return row

    rows = await asyncio.gather(*(one(n) for n in names))
    summary = {"config": name, "params": params, "pages": len(rows)}
    for key in ("recall", "precision", "numbers", "order", "seconds"):
        summary[key] = round(statistics.mean(r[key] for r in rows), 4)
    for subset, pick in (("digital", lambda r: not meta[r["page"]]["scanned"]),
                         ("scanned", lambda r: meta[r["page"]]["scanned"])):
        sel = [r for r in rows if pick(r)]
        if sel:
            summary[f"recall_{subset}"] = round(statistics.mean(r["recall"] for r in sel), 4)
            summary[f"precision_{subset}"] = round(statistics.mean(r["precision"] for r in sel), 4)
    summary["in_tokens"] = sum(r["in"] for r in rows)
    summary["out_tokens"] = sum(r["out"] for r in rows)
    summary["requests"] = sum(r["requests"] for r in rows)
    summary["failed"] = sum(r["failed"] for r in rows)
    (target / "rows.json").write_text(json.dumps({"summary": summary, "rows": rows}, indent=1), encoding="utf-8")
    return {"summary": summary, "rows": rows}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("corpus", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--config", nargs="+", action="append", required=True, metavar="NAME [k=v ...]")
    ap.add_argument("--only", nargs="*", default=[])
    ap.add_argument("--rows", action="store_true", help="print per-page rows")
    args = ap.parse_args()

    meta = json.loads((args.corpus / "meta.json").read_text(encoding="utf-8"))
    for spec in args.config:
        name, pairs = spec[0], spec[1:]
        params = {k: _coerce(v) for k, v in (p.split("=", 1) for p in pairs)}
        result = asyncio.run(run_config(name, params, args.corpus, args.out, meta, args.only))
        s = result["summary"]
        print(f"{name:14s} rec {s['recall']:.3f} (dig {s.get('recall_digital', 0):.3f} scan "
              f"{s.get('recall_scanned', 0):.3f}) prec {s['precision']:.3f} num {s['numbers']:.3f} "
              f"ord {s['order']:.3f} | {s['seconds']:.1f}s/page | in {s['in_tokens']} out "
              f"{s['out_tokens']} req {s['requests']} failed {s['failed']}", flush=True)
        if args.rows:
            for r in result["rows"]:
                print(f"   {r['page']:14s} rec {r['recall']:.3f} prec {r['precision']:.3f} "
                      f"num {r['numbers']:.3f} ord {r['order']:.3f} {r['seconds']:5.1f}s "
                      f"in {r['in']:5d} out {r['out']:5d} {r['kind']}{'+g' if r['grounded'] else ''} "
                      f"{'; '.join(r['issues'])}", flush=True)


if __name__ == "__main__":
    main()
