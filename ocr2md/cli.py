"""The ocr2md command.

    ocr2md FILE|FOLDER ...        convert (the default command)
    ocr2md setup                  first-time setup (interactive)
    ocr2md auth set|status|remove API keys in the OS credential store
    ocr2md config path|show|set|unset
    ocr2md models                 models of a provider: API, image support, price
    ocr2md doctor                 check the setup (and, with --live, one real request)
    ocr2md guide                  usage guide for AI agents and scripts

Exit codes: 0 success, 1 bad input or usage, 2 converted but some pages failed,
3 setup, credentials or provider account problem.
"""

from __future__ import annotations

import asyncio
import json
import sys
from enum import StrEnum
from importlib import metadata, resources
from pathlib import Path
from typing import Annotated

import typer
from typer.core import TyperGroup

from . import catalog, settings
from .api import convert_many, estimate, resolve_options
from .converter import FatalAPIError
from .document import IMAGE_EXTS, SUPPORTED_EXTS
from .models import ConvertedDocument
from .settings import ConfigError

EXIT_OK, EXIT_USAGE, EXIT_PARTIAL, EXIT_SETUP = 0, 1, 2, 3

# The usage-error class of the click that typer ships with (vendored in recent typer).
_UsageError = next(c for c in typer.BadParameter.__mro__ if c.__name__ == "UsageError")


class Format(StrEnum):
    md = "md"
    json = "json"


class Grounding(StrEnum):
    auto = "auto"
    on = "on"
    off = "off"


class ImageFormat(StrEnum):
    jpeg = "jpeg"
    png = "png"


class Reasoning(StrEnum):
    minimal = "minimal"
    low = "low"
    medium = "medium"
    high = "high"
    none = "none"

# Files per batch of a folder conversion: outputs are written after each batch,
# so an interruption loses little and memory stays bounded.
_BATCH_PAGES = 300


class _DefaultConvert(TyperGroup):
    """``ocr2md file.pdf`` means ``ocr2md convert file.pdf``."""

    def parse_args(self, ctx, args):
        if args and args[0] not in self.commands and args[0] not in ("--help", "-h", "--version"):
            args = ["convert", *args]
        return super().parse_args(ctx, args)


app = typer.Typer(
    cls=_DefaultConvert,
    name="ocr2md",
    help="Convert PDFs, scans, images and e-books to Markdown with a vision LLM.\n\n"
         "Run `ocr2md setup` once, then `ocr2md FILE`. AI agents: run `ocr2md guide`.",
    no_args_is_help=True,
    add_completion=False,
    rich_markup_mode=None,
    context_settings={"help_option_names": ["-h", "--help"]},
)
auth_app = typer.Typer(help="Manage API keys (stored in the OS credential store).", no_args_is_help=True)
config_app = typer.Typer(help="Show or change settings.", no_args_is_help=True)
app.add_typer(auth_app, name="auth")
app.add_typer(config_app, name="config")


def _version() -> str:
    try:
        return metadata.version("ocr2md")
    except metadata.PackageNotFoundError:
        return "dev"


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"ocr2md {_version()}")
        raise typer.Exit()


@app.callback()
def _main(
    version: Annotated[bool, typer.Option("--version", callback=_version_callback, is_eager=True,
                                          help="Show the version and exit.")] = False,
) -> None:
    pass


# ---------------------------------------------------------------------------
# Output helpers
# ---------------------------------------------------------------------------

def _out(text: str) -> None:
    """UTF-8 to stdout whatever the console code page (cp1252 breaks on math symbols)."""
    sys.stdout.buffer.write(text.encode("utf-8"))
    if not text.endswith("\n"):
        sys.stdout.buffer.write(b"\n")
    sys.stdout.buffer.flush()


def _err(text: str) -> None:
    typer.echo(text, err=True)


def _fail(message: str, code: int) -> typer.Exit:
    _err(f"Error: {message}")
    return typer.Exit(code)


def _json(data) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2)


# ---------------------------------------------------------------------------
# convert
# ---------------------------------------------------------------------------

def _expand(inputs: list[Path], recursive: bool) -> list[tuple[Path, Path | None]]:
    """Files to convert, each with the folder it was found in (for output paths)."""
    files: list[tuple[Path, Path | None]] = []
    for p in inputs:
        if not p.exists():
            raise _fail(f"not found: {p}", EXIT_USAGE)
        if p.is_dir():
            pattern = "**/*" if recursive else "*"
            found = sorted(f for f in p.glob(pattern) if f.is_file() and f.suffix.lower() in SUPPORTED_EXTS)
            if not found:
                raise _fail(f"no supported files in {p}" + ("" if recursive else " (use -r for subfolders)"), EXIT_USAGE)
            files += [(f, p) for f in found]
        elif p.suffix.lower() not in SUPPORTED_EXTS:
            raise _fail(f"unsupported file type: {p.name}. Supported: {' '.join(sorted(SUPPORTED_EXTS))}", EXIT_USAGE)
        else:
            files.append((p, None))
    return files


def _target(file: Path, root: Path | None, out_dir: Path, ext: str, taken: set[Path]) -> Path:
    rel = file.relative_to(root) if root else Path(file.name)
    target = out_dir / rel.with_suffix(ext)
    if target in taken:  # a.pdf and a.png in the same folder
        target = out_dir / rel.with_name(rel.name + ext)
    taken.add(target)
    return target


def _content(doc: ConvertedDocument, fmt: str) -> str:
    return doc.model_dump_json(indent=2) if fmt == "json" else doc.markdown


def _file_summary(doc: ConvertedDocument | None, source: str, output: str | None, status: str, error: str = "") -> dict:
    row = {"input": source, "output": output, "status": status}
    if doc is not None:
        row.update({
            "pages": len(doc.pages),
            "failed_pages": doc.failed_pages,
            "pages_with_issues": [p.page_num for p in doc.pages if p.issues],
            "seconds": doc.seconds,
            "cost_usd": doc.cost_usd,
            "usage": doc.usage.model_dump(),
        })
    if error:
        row["error"] = error
    return row


@app.command(no_args_is_help=True)
def convert(
    inputs: Annotated[list[Path], typer.Argument(
        help="Files or folders. Documents: PDF, XPS, EPUB, MOBI, FB2, CBZ, SVG, TIFF. "
             "Images: PNG, JPG, WEBP, GIF, BMP, TIFF, PNM, JP2.", show_default=False)],
    output: Annotated[Path | None, typer.Option(
        "-o", "--output", help="Write to this file (one input, or several images with --merge).",
        show_default=False)] = None,
    out_dir: Annotated[Path | None, typer.Option(
        "-d", "--out-dir", help="Write one file per input into this folder (keeps subfolders).",
        show_default=False)] = None,
    fmt: Annotated[Format, typer.Option(
        "-f", "--format", help="Content format: md, or json (Markdown plus every page with its "
                               "kind, issues and token usage).")] = Format.md,
    as_json: Annotated[bool, typer.Option(
        "--json", help="Machine-readable result on stdout. With -o/-d: a short summary of what was "
                       "written (paths, failed pages, cost). Without: the full document as JSON.")] = False,
    merge: Annotated[bool, typer.Option("--merge", help="Join several images into one document, in the given order.")] = False,
    recursive: Annotated[bool, typer.Option("-r", "--recursive", help="Include subfolders of folder inputs.")] = False,
    overwrite: Annotated[bool, typer.Option("--overwrite", help="With -d: redo inputs whose output exists and is newer.")] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="No API calls: show pages, page kinds, expected tokens and cost.")] = False,
    pages: Annotated[str, typer.Option("-p", "--pages", help='Pages of each document: "all", "1-50", "1,5,10", "10-".')] = "all",
    model: Annotated[str | None, typer.Option("-m", "--model", help="Model ID (default: from config; see `ocr2md models`).", show_default=False)] = None,
    provider: Annotated[str | None, typer.Option("--provider", help="Provider name (default: from config).", show_default=False)] = None,
    grounding: Annotated[Grounding, typer.Option(
        "--grounding", help="auto: send the PDF text layer of born-digital pages (exact names and "
                            "numbers). on: also a scan's OCR layer. off: image only.")] = Grounding.auto,
    verify: Annotated[bool, typer.Option(
        "--verify/--no-verify", help="Check each page (skipped text, loops, truncation) and redo it once if needed.")] = True,
    toc: Annotated[bool, typer.Option("--toc", help="Prepend a table of contents.")] = False,
    page_markers: Annotated[bool, typer.Option("--page-markers/--no-page-markers", help="<!-- page N --> before each page.")] = True,
    max_pixels: Annotated[int, typer.Option("--max-pixels", help="Pixel budget per page image.")] = 3_100_000,
    dpi: Annotated[int | None, typer.Option("--dpi", help="Fixed render DPI instead of the pixel budget.", show_default=False)] = None,
    image_format: Annotated[ImageFormat, typer.Option("--image-format", help="Encoding of page images.")] = ImageFormat.jpeg,
    jpeg_quality: Annotated[int, typer.Option("--jpeg-quality", help="1-100.")] = 90,
    reasoning_effort: Annotated[Reasoning, typer.Option(
        "--reasoning", help="Reasoning effort for Responses models: minimal, low, medium, high, or none to omit.")] = Reasoning.minimal,
    concurrency: Annotated[int, typer.Option("-j", "--concurrency", help="Maximum parallel requests; adapts down on rate limits.")] = 64,
    prompt: Annotated[Path | None, typer.Option("--prompt", help="Custom transcription rules (Markdown file).", show_default=False)] = None,
    fresh: Annotated[bool, typer.Option("--fresh", help="Ignore progress saved by an interrupted run.")] = False,
    quiet: Annotated[bool, typer.Option("-q", "--quiet", help="No progress or summary on stderr.")] = False,
) -> None:
    """Convert files to Markdown. `ocr2md FILE` is the same as `ocr2md convert FILE`."""
    if output and out_dir:
        raise _fail("use -o or -d, not both.", EXIT_USAGE)
    if concurrency < 1:
        raise _fail("--concurrency must be at least 1.", EXIT_USAGE)

    files = _expand(inputs, recursive)
    all_images = all(f.suffix.lower() in IMAGE_EXTS for f, _ in files)
    if merge and not all_images:
        raise _fail("--merge joins images only.", EXIT_USAGE)
    if len(files) > 1 and not merge and out_dir is None and not dry_run:
        hint = " or --merge to join the images into one" if all_images else ""
        raise _fail(f"{len(files)} files to convert: pass -d DIR to write one file each{hint}.", EXIT_USAGE)

    show_progress = not quiet and sys.stderr.isatty()
    common = dict(
        provider=provider, model=model, pages=pages, dpi=dpi, max_pixels=max_pixels,
        grounding=grounding.value, image_format=image_format.value, jpeg_quality=jpeg_quality,
        prompt_path=prompt, toc=toc, concurrency=min(32, concurrency), max_concurrency=concurrency,
        reasoning_effort=None if reasoning_effort is Reasoning.none else reasoning_effort.value,
        verify=verify, page_markers=page_markers, fresh=fresh,
    )
    units = [[f for f, _ in files]] if merge else [f for f, _ in files]

    try:
        opts = resolve_options(need_key=not dry_run, **common)
        if dry_run:
            rows = estimate(units, _options=opts)
            _report_estimate(rows, as_json)
            return
        if out_dir is None:
            code = _convert_single(units[0], output, fmt, as_json, opts, show_progress, quiet)
        else:
            code = _convert_batch(files, out_dir, fmt, as_json, overwrite, opts, show_progress, quiet)
    except ConfigError as exc:
        raise _fail(str(exc), EXIT_SETUP) from None
    except FatalAPIError as exc:
        raise _fail(f"provider refused the request: {exc}", EXIT_SETUP) from None
    except (FileNotFoundError, ValueError) as exc:
        raise _fail(str(exc), EXIT_USAGE) from None
    raise typer.Exit(code)


def _run(units, opts, show_progress) -> list[ConvertedDocument]:
    return asyncio.run(convert_many(units, show_progress=show_progress, _options=opts))


def _convert_single(unit, output, fmt, as_json, opts, show_progress, quiet) -> int:
    doc = _run([unit], opts, show_progress)[0]
    if doc.error is not None:
        raise _fail(f"cannot convert {doc.source}: {doc.error}", EXIT_USAGE)
    if output is None:
        _out(doc.model_dump_json(indent=2) if as_json else _content(doc, fmt))
    else:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(_content(doc, fmt), encoding="utf-8")
        if as_json:
            _out(_json({"ok": not doc.failed_pages, "files": [_file_summary(doc, doc.source, str(output), "converted")]}))
    if not quiet:
        _summary([doc])
    return EXIT_PARTIAL if doc.failed_pages else EXIT_OK


def _convert_batch(files, out_dir, fmt, as_json, overwrite, opts, show_progress, quiet) -> int:
    ext = ".json" if fmt == "json" else ".md"
    taken: set[Path] = set()
    todo: list[tuple[Path, Path]] = []
    rows: list[dict] = []
    for f, root in files:
        target = _target(f, root, out_dir, ext, taken)
        if not overwrite and target.exists() and target.stat().st_mtime >= f.stat().st_mtime:
            rows.append(_file_summary(None, str(f), str(target), "skipped"))
        else:
            todo.append((f, target))

    docs: list[ConvertedDocument] = []
    batch: list[tuple[Path, Path]] = []
    weight = 0
    for i, item in enumerate(todo):
        batch.append(item)
        weight += _page_weight(item[0])
        if weight >= _BATCH_PAGES or i == len(todo) - 1:
            for doc, (f, target) in zip(_run([b[0] for b in batch], opts, show_progress), batch, strict=True):
                if doc.error is not None:
                    rows.append(_file_summary(None, str(f), None, "failed", doc.error))
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(_content(doc, fmt), encoding="utf-8")
                rows.append(_file_summary(doc, str(f), str(target), "converted"))
                docs.append(doc)
            batch, weight = [], 0

    failed = any(r.get("failed_pages") or r["status"] == "failed" for r in rows)
    if as_json:
        _out(_json({"ok": not failed, "files": rows}))
    if not quiet:
        skipped = sum(r["status"] == "skipped" for r in rows)
        if skipped:
            _err(f"{skipped} file(s) skipped: output exists and is newer (use --overwrite to redo).")
        for r in rows:
            if r["status"] == "failed":
                _err(f"  {r['input']}: not converted: {r['error']}")
        _summary(docs)
    return EXIT_PARTIAL if failed else EXIT_OK


def _page_weight(path: Path) -> int:
    from .document import page_count
    try:
        return page_count(path)
    except Exception:
        return 1


def _summary(docs: list[ConvertedDocument]) -> None:
    if not docs:
        return
    pages = sum(len(d.pages) for d in docs)
    secs = max(d.seconds for d in docs)
    tin = sum(d.usage.input_tokens for d in docs)
    tcached = sum(d.usage.cached_tokens for d in docs)
    tout = sum(d.usage.output_tokens for d in docs)
    costs = [d.cost_usd for d in docs]
    cost = f" | ~${sum(costs):.4f}" if all(c is not None for c in costs) else ""
    _err(f"{pages} pages in {secs:.1f}s | tokens {tin:,} in ({tcached:,} cached), {tout:,} out{cost}")
    for d in docs:
        issues = [p.page_num for p in d.pages if p.issues]
        if d.failed_pages:
            _err(f"  {Path(d.source).name}: pages {d.failed_pages} failed. Run the same command again to retry them.")
        if issues:
            _err(f"  {Path(d.source).name}: check pages {issues} (see `issues` in --format json).")


def _report_estimate(rows: list[dict], as_json: bool) -> None:
    if as_json:
        _out(_json({"estimate": rows}))
        return
    for r in rows:
        cost = f"~${r['est_cost_usd']:.4f}" if r["est_cost_usd"] is not None else "cost unknown"
        kinds = ", ".join(f"{n} {k}" for k, n in sorted(r["kinds"].items()))
        _out(f"{r['input']}: {r['pages']} pages ({kinds}) | ~{r['est_input_tokens']:,} in, "
             f"~{r['est_output_tokens']:,} out | {cost}")
    if len(rows) > 1:
        costs = [r["est_cost_usd"] for r in rows]
        total = f"~${sum(costs):.4f}" if all(c is not None for c in costs) else "cost unknown"
        _out(f"total: {sum(r['pages'] for r in rows)} pages | {total}")


# ---------------------------------------------------------------------------
# setup
# ---------------------------------------------------------------------------

@app.command()
def setup() -> None:
    """Interactive first-time setup: provider, model, API key, and a test request."""
    if not sys.stdin.isatty():
        raise _fail(
            "setup is interactive. Non-interactively: "
            "`ocr2md auth set PROVIDER --stdin` and `ocr2md config set providers.PROVIDER.model ID`.",
            EXIT_USAGE,
        )
    cfg = settings.load_config()
    names = settings.provider_names(cfg)
    current = cfg.get("provider", catalog.DEFAULT_PROVIDER)
    typer.echo(f"Providers: {', '.join(names)}  (others can be added with `ocr2md config set`)")
    name = typer.prompt("Provider", default=current)
    try:
        prov = settings.get_provider(name, cfg)
    except ConfigError:
        base = typer.prompt("Base URL of its OpenAI-compatible API (ends in /v1)")
        settings.set_value(cfg, f"providers.{name}.base_url", base.rstrip("/"))
        prov = settings.get_provider(name, cfg)
    settings.set_value(cfg, "provider", name)

    default_model = cfg.get("providers", {}).get(name, {}).get("model") or prov.model or ""
    model = typer.prompt("Model (see `ocr2md models`)", default=default_model) if default_model else \
        typer.prompt("Model (see `ocr2md models`)")
    if model != prov.model:
        settings.set_value(cfg, f"providers.{name}.model", model)
    path = settings.save_config(cfg)
    typer.echo(f"Saved {path}")

    masked, source = settings.key_status(prov)
    replace_key = not masked or typer.confirm(
        f"An API key is already set ({source}, {masked}). Replace it?", default=False)
    if replace_key:
        if prov.signup_url:
            typer.echo(f"Get a key at {prov.signup_url}")
        _store_key(prov.name, typer.prompt("API key (input hidden)", hide_input=True).strip())

    if typer.confirm("Send one small test image now? (a fraction of a cent)", default=True):
        raise typer.Exit(_doctor(live=True, as_json=False))


def _store_key(provider: str, key: str) -> None:
    if not key:
        raise _fail("empty key.", EXIT_USAGE)
    try:
        settings.keyring_set(provider, key)
        typer.echo(f"Key stored in the OS credential store (service 'ocr2md', account '{provider}').")
    except Exception as exc:
        cfg = settings.load_config()
        settings.set_value(cfg, f"providers.{provider}.api_key", key)
        path = settings.save_config(cfg)
        typer.echo(f"No usable credential store ({type(exc).__name__}); key saved in {path} "
                   "(readable only by you). Prefer an environment variable on shared machines.")


# ---------------------------------------------------------------------------
# auth
# ---------------------------------------------------------------------------

@auth_app.command("set")
def auth_set(
    provider: Annotated[str | None, typer.Argument(help="Provider (default: the configured one).", show_default=False)] = None,
    stdin: Annotated[bool, typer.Option("--stdin", help="Read the key from stdin (for scripts and agents).")] = False,
) -> None:
    """Store an API key in the OS credential store. Prompts unless --stdin."""
    cfg = settings.load_config()
    name = provider or cfg.get("provider", catalog.DEFAULT_PROVIDER)
    try:
        settings.get_provider(name, cfg)
    except ConfigError as exc:
        raise _fail(str(exc), EXIT_SETUP) from None
    if stdin:
        key = sys.stdin.readline().strip()
    elif sys.stdin.isatty():
        key = typer.prompt(f"API key for {name} (input hidden)", hide_input=True).strip()
    else:
        raise _fail("no terminal to prompt in; pipe the key and pass --stdin.", EXIT_USAGE)
    _store_key(name, key)


@auth_app.command("status")
def auth_status(as_json: Annotated[bool, typer.Option("--json")] = False) -> None:
    """Where each provider's key comes from (keys are masked)."""
    cfg = settings.load_config()
    rows = []
    for name in settings.provider_names(cfg):
        try:
            prov = settings.get_provider(name, cfg)
        except ConfigError as exc:
            rows.append({"provider": name, "key": None, "source": f"invalid: {exc}"})
            continue
        masked, source = settings.key_status(prov)
        rows.append({"provider": name, "key": masked, "source": source, "env_var": prov.api_key_env})
    if as_json:
        _out(_json(rows))
    else:
        for r in rows:
            _out(f"{r['provider']:14s} {r['source']:18s} {r['key'] or ''}  (env: {r.get('env_var', '')})")


@auth_app.command("remove")
def auth_remove(provider: Annotated[str, typer.Argument(help="Provider.")]) -> None:
    """Delete a stored key (credential store and config file)."""
    removed = settings.keyring_delete(provider)
    cfg = settings.load_config()
    if settings.unset_value(cfg, f"providers.{provider}.api_key"):
        settings.save_config(cfg)
        removed = True
    _out(f"Removed the key for {provider}." if removed else f"No stored key for {provider}.")


# ---------------------------------------------------------------------------
# config
# ---------------------------------------------------------------------------

@config_app.command("path")
def config_path() -> None:
    """Print the config file location."""
    _out(str(settings.config_path()))


@config_app.command("show")
def config_show(as_json: Annotated[bool, typer.Option("--json")] = False) -> None:
    """Show the effective settings (keys masked)."""
    cfg = settings.load_config()
    try:
        sel = settings.select(config=cfg)
        masked, source = settings.key_status(sel.provider)
        effective = {
            "config_file": str(settings.config_path()),
            "provider": sel.provider.name, "model": sel.model, "api": sel.api,
            "base_url": sel.provider.base_url, "api_key": masked, "api_key_source": source,
        }
    except ConfigError as exc:
        effective = {"config_file": str(settings.config_path()), "error": str(exc)}
    shown = json.loads(json.dumps(cfg))
    for section in shown.get("providers", {}).values():
        if "api_key" in section:
            section["api_key"] = settings.mask(section["api_key"])
    data = {"effective": effective, "file": shown}
    if as_json:
        _out(_json(data))
    else:
        for k, v in effective.items():
            _out(f"{k:15s} {v}")


@config_app.command("set")
def config_set(
    key: Annotated[str, typer.Argument(help='Dotted key, e.g. "provider" or "providers.opencode-go.model".')],
    value: Annotated[str, typer.Argument(help="Value (true/false and numbers are converted).")],
) -> None:
    """Set a value in the config file."""
    if key.endswith(".api_key"):
        raise _fail("store keys with `ocr2md auth set`, not in the config file.", EXIT_USAGE)
    parsed: object = value
    if value.lower() in ("true", "false"):
        parsed = value.lower() == "true"
    else:
        try:
            parsed = float(value) if "." in value and value.replace(".", "", 1).isdigit() else int(value)
        except ValueError:
            pass
    cfg = settings.load_config()
    settings.set_value(cfg, key, parsed)
    try:
        settings.select(config=cfg)
    except ConfigError as exc:
        _err(f"Warning: {exc}")
    _out(f"{key} = {parsed!r}  ({settings.save_config(cfg)})")


@config_app.command("unset")
def config_unset(key: Annotated[str, typer.Argument(help="Dotted key.")]) -> None:
    """Remove a value from the config file."""
    cfg = settings.load_config()
    if not settings.unset_value(cfg, key):
        raise _fail(f"{key} is not set.", EXIT_USAGE)
    _out(f"Removed {key}  ({settings.save_config(cfg)})")


# ---------------------------------------------------------------------------
# models
# ---------------------------------------------------------------------------

# A typical page with muse-spark: ~6,800 input tokens (~2,300 cached), ~650 output.
_TYPICAL = (4500, 2300, 650)


def _page_cost(info: catalog.ModelInfo) -> float | None:
    if info.price_in is None or info.price_out is None:
        return None
    cached = info.price_cached if info.price_cached is not None else info.price_in
    fresh, hit, out = _TYPICAL
    return (fresh * info.price_in + hit * cached + out * info.price_out) / 1e6


def _live_models(prov: settings.Provider) -> list[str] | None:
    import httpx
    headers = {}
    try:
        headers["Authorization"] = f"Bearer {settings.resolve_api_key(prov)[0]}"
    except ConfigError:
        pass
    if prov.session_header:
        headers["x-opencode-session"] = "ocr2md-models"
    try:
        r = httpx.get(prov.models_url, headers=headers, timeout=20)
        r.raise_for_status()
        return [m["id"] for m in r.json().get("data", []) if "id" in m]
    except Exception:
        return None


@app.command()
def models(
    provider: Annotated[str | None, typer.Option("--provider", show_default=False)] = None,
    show_all: Annotated[bool, typer.Option("--all", help="Also models that cannot be used (no images, unsupported API).")] = False,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """List a provider's models: API, image support, price, cost per page."""
    cfg = settings.load_config()
    try:
        prov = settings.get_provider(provider or cfg.get("provider", catalog.DEFAULT_PROVIDER), cfg)
    except ConfigError as exc:
        raise _fail(str(exc), EXIT_SETUP) from None
    live = _live_models(prov) if prov.models_url else None
    ids = sorted(set(prov.models) | set(live or []))
    rows = []
    for mid in ids:
        info = prov.models.get(mid) or catalog.ModelInfo(mid, prov.api_for(mid))
        usable = info.api in catalog.SUPPORTED_APIS and info.vision is not False
        if not usable and not show_all:
            continue
        cost = _page_cost(info)
        rows.append({
            "id": mid, "api": info.api, "usable": usable, "vision": info.vision,
            "listed_live": None if live is None else mid in live,
            "price_in": info.price_in, "price_out": info.price_out,
            "cost_per_page_usd": None if cost is None else round(cost, 6),
            "trains_on_data": info.trains_on_data, "note": info.note,
        })
    rows.sort(key=lambda r: (r["vision"] is not True, r["cost_per_page_usd"] if r["cost_per_page_usd"] is not None else 9e9))
    try:
        current = settings.select(prov.name, None, cfg).model
    except ConfigError:
        current = None
    if as_json:
        _out(_json({"provider": prov.name, "live_list": live is not None, "current_model": current, "models": rows}))
        return
    _out(f"{prov.name}: {len(rows)} models" + ("" if live is not None else " (live list unavailable; built-in table)"))
    _out(f"  {'model':30s} {'api':9s} {'images':7s} {'$/page':>9s}  note")
    for r in rows:
        vision = {True: "yes", False: "no", None: "?"}[r["vision"]]
        cost = "free" if r["cost_per_page_usd"] == 0 else ("-" if r["cost_per_page_usd"] is None else f"{r['cost_per_page_usd']:.5f}")
        mark = "*" if r["id"] == current else " "
        _out(f"{mark} {r['id']:30s} {r['api']:9s} {vision:7s} {cost:>9s}  {r['note']}")
    _out("* current model. 'images ?' means not verified; `ocr2md doctor --live -m MODEL` tests one.")


# ---------------------------------------------------------------------------
# doctor
# ---------------------------------------------------------------------------

@app.command()
def doctor(
    live: Annotated[bool, typer.Option("--live", help="Also send one small test image (costs a fraction of a cent).")] = False,
    model: Annotated[str | None, typer.Option("-m", "--model", show_default=False)] = None,
    provider: Annotated[str | None, typer.Option("--provider", show_default=False)] = None,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Check config, key and provider; with --live, convert a test image."""
    raise typer.Exit(_doctor(live, as_json, model, provider))


def _doctor(live: bool, as_json: bool, model: str | None = None, provider: str | None = None) -> int:
    checks: list[dict] = []

    def add(name: str, ok: bool, detail: str) -> None:
        checks.append({"check": name, "ok": ok, "detail": detail})

    add("config", True, f"{settings.config_path()}" + ("" if settings.config_path().exists() else " (not created; defaults in use)"))
    sel = None
    try:
        sel = settings.select(provider, model, settings.load_config())
        add("model", True, f"{sel.provider.name} / {sel.model} via {sel.api} at {sel.provider.base_url}")
        if sel.info is None:
            add("images", True, "model not in the built-in table; image support unknown (use --live)")
        else:
            add("images", sel.info.vision is not False, {True: "supported", False: "NOT supported", None: "unknown (use --live)"}[sel.info.vision])
    except ConfigError as exc:
        add("model", False, str(exc))
    if sel is not None:
        masked, source = settings.key_status(sel.provider)
        add("api key", masked is not None, f"{source} {masked or ''}".strip()
            if masked else f"not set: run `ocr2md auth set {sel.provider.name}` or set {sel.provider.api_key_env}")
        if masked and sel.provider.models_url:
            names = _live_models(sel.provider)
            if names is None:
                add("provider", False, f"could not list models at {sel.provider.models_url} (network or key)")
            else:
                add("provider", sel.model in names, f"reachable; {len(names)} models listed"
                    + ("" if sel.model in names else f"; '{sel.model}' is NOT among them"))
        if live and masked:
            add("live test", *_live_test(sel))
    ok = all(c["ok"] for c in checks)
    if as_json:
        _out(_json({"ok": ok, "checks": checks}))
    else:
        for c in checks:
            _out(f"[{'ok' if c['ok'] else 'FAIL'}] {c['check']:10s} {c['detail']}")
    return EXIT_OK if ok else EXIT_SETUP


def _live_test(sel: settings.Selection) -> tuple[bool, str]:
    import tempfile

    import pymupdf

    word = "Quokka 4817"
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "ocr2md-test.png"
        doc = pymupdf.open()
        page = doc.new_page(width=300, height=100)
        page.insert_text((20, 60), word, fontsize=28)
        page.get_pixmap(dpi=110).save(str(path))
        try:
            opts = resolve_options(provider=sel.provider.name, model=sel.model, verify=False)
            result = asyncio.run(convert_many([path], show_progress=False, _options=opts))[0]
        except (ConfigError, FatalAPIError) as exc:
            return False, str(exc)
    if result.failed_pages:
        return False, result.pages[0].error or "request failed"
    got = result.markdown.strip()
    return (word.lower() in got.lower()), f"model read {got[:60]!r} in {result.seconds:.1f}s"


# ---------------------------------------------------------------------------
# guide
# ---------------------------------------------------------------------------

@app.command()
def guide() -> None:
    """Print the usage guide for AI agents and scripts (Markdown)."""
    _out(resources.files("ocr2md").joinpath("guide.md").read_text(encoding="utf-8"))


def main() -> None:
    # Windows consoles default to cp1252; keep stderr messages printable.
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(errors="replace")
    # click exits 2 on usage errors; here 2 means "some pages failed", so usage is 1.
    try:
        code = app(standalone_mode=False)
    except _UsageError as exc:
        exc.show()
        code = EXIT_USAGE
    except typer.Abort:
        _err("Aborted.")
        code = 130
    sys.exit(code if isinstance(code, int) else EXIT_OK)
