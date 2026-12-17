"""CLI contract: default command, outputs, JSON summaries, exit codes, auth and config."""
import json

import pytest
from typer.testing import CliRunner

import ocr2md.cli as cli
from ocr2md import settings
from ocr2md.converter import FatalAPIError
from ocr2md.models import ConvertedDocument, PageResult

runner = CliRunner()


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("OCR2MD_CONFIG", str(tmp_path / "config.toml"))
    for var in ("OPENCODE_GO_API_KEY", "OCR2MD_API_KEY", "OCR2MD_MODEL", "OCR2MD_PROVIDER"):
        monkeypatch.delenv(var, raising=False)
    store: dict[str, str] = {}
    monkeypatch.setattr(settings, "keyring_get", store.get)
    monkeypatch.setattr(settings, "keyring_set", store.__setitem__)
    monkeypatch.setattr(settings, "keyring_delete", lambda p: store.pop(p, None) is not None)
    return store


@pytest.fixture
def key(monkeypatch):
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "sk-test-0000000000")


def make_doc(source="x.pdf", failed=(), text="Ação ≠ ∑", error=None):
    pages = [] if error else [PageResult(page_num=1, content=text, failed=1 in failed)]
    return ConvertedDocument(source=source, model="m", provider="opencode-go", markdown=text if not error else "",
                             pages=pages, failed_pages=list(failed), seconds=0.1, cost_usd=0.0005, error=error)


@pytest.fixture
def fake_run(monkeypatch):
    seen = []

    def run(units, opts, show_progress):
        seen.append(units)
        return [make_doc(str(u)) for u in units]
    monkeypatch.setattr(cli, "_run", run)
    return seen


@pytest.fixture
def pdf(tmp_path):
    p = tmp_path / "x.pdf"
    p.write_bytes(b"%PDF-1.4 stub")
    return p


def test_bare_file_means_convert_and_stdout_is_utf8(key, fake_run, pdf):
    result = runner.invoke(cli.app, [str(pdf), "-q"])
    assert result.exit_code == 0, result.output
    assert result.stdout_bytes.decode("utf-8").strip() == "Ação ≠ ∑"


def test_output_file_with_json_prints_a_summary_not_the_content(key, fake_run, pdf, tmp_path):
    out = tmp_path / "out" / "x.md"
    result = runner.invoke(cli.app, [str(pdf), "-o", str(out), "--json", "-q"])
    assert result.exit_code == 0
    summary = json.loads(result.stdout)
    assert summary["ok"] and summary["files"][0]["output"] == str(out)
    assert "markdown" not in result.stdout
    assert out.read_text(encoding="utf-8") == "Ação ≠ ∑"


def test_json_without_output_is_the_whole_document(key, fake_run, pdf):
    result = runner.invoke(cli.app, [str(pdf), "--json", "-q"])
    assert json.loads(result.stdout)["markdown"] == "Ação ≠ ∑"


def test_failed_pages_exit_2(key, monkeypatch, pdf):
    monkeypatch.setattr(cli, "_run", lambda units, opts, sp: [make_doc(failed=(1,))])
    assert runner.invoke(cli.app, [str(pdf), "-q"]).exit_code == 2


def test_missing_key_exits_3_with_instructions(pdf):
    result = runner.invoke(cli.app, [str(pdf), "-q"])
    assert result.exit_code == 3
    assert "ocr2md auth set" in result.output


def test_provider_refusal_exits_3(key, monkeypatch, pdf):
    def boom(*a):
        raise FatalAPIError("Invalid API key (HTTP 401).")
    monkeypatch.setattr(cli, "_run", boom)
    assert runner.invoke(cli.app, [str(pdf), "-q"]).exit_code == 3


def test_missing_input_exits_1(key, tmp_path):
    assert runner.invoke(cli.app, [str(tmp_path / "nope.pdf")]).exit_code == 1


def test_several_files_need_an_out_dir(key, fake_run, pdf, tmp_path):
    other = tmp_path / "y.pdf"
    other.write_bytes(b"%PDF-1.4 stub")
    result = runner.invoke(cli.app, [str(pdf), str(other)])
    assert result.exit_code == 1 and "-d DIR" in result.output


def test_folder_to_out_dir_writes_one_file_each_and_skips_done_ones(key, fake_run, tmp_path, monkeypatch):
    src = tmp_path / "in"
    (src / "sub").mkdir(parents=True)
    for name in ("a.pdf", "sub/b.pdf", "notes.txt"):
        (src / name).write_bytes(b"%PDF-1.4 stub")
    monkeypatch.setattr(cli, "_page_weight", lambda p: 1)
    out = tmp_path / "out"
    result = runner.invoke(cli.app, [str(src), "-r", "-d", str(out), "--json", "-q"])
    assert result.exit_code == 0, result.output
    rows = json.loads(result.stdout)["files"]
    assert sorted(r["output"] for r in rows) == sorted([str(out / "a.md"), str(out / "sub" / "b.md")])
    assert (out / "sub" / "b.md").exists()

    result = runner.invoke(cli.app, [str(src), "-r", "-d", str(out), "--json", "-q"])
    assert {r["status"] for r in json.loads(result.stdout)["files"]} == {"skipped"}
    result = runner.invoke(cli.app, [str(src), "-r", "-d", str(out), "--json", "-q", "--overwrite"])
    assert {r["status"] for r in json.loads(result.stdout)["files"]} == {"converted"}


def test_unreadable_file_in_a_batch_fails_alone(key, monkeypatch, pdf, tmp_path):
    other = tmp_path / "y.pdf"
    other.write_bytes(b"%PDF-1.4 stub")
    monkeypatch.setattr(cli, "_page_weight", lambda p: 1)
    monkeypatch.setattr(cli, "_run", lambda units, o, sp: [make_doc(str(units[0])), make_doc(str(units[1]), error="broken")])
    result = runner.invoke(cli.app, [str(pdf), str(other), "-d", str(tmp_path / "o"), "--json", "-q"])
    assert result.exit_code == 2
    assert [r["status"] for r in json.loads(result.stdout)["files"]] == ["converted", "failed"]


def test_merge_is_for_images_only(key, pdf):
    assert runner.invoke(cli.app, [str(pdf), "--merge"]).exit_code == 1


def test_dry_run_needs_no_key(sample_pdf):
    result = runner.invoke(cli.app, [str(sample_pdf), "--dry-run", "--json"])
    assert result.exit_code == 0, result.output
    est = json.loads(result.stdout)["estimate"][0]
    assert est["pages"] == 6 and est["est_cost_usd"] > 0


def test_auth_set_from_stdin_and_status_masks(isolated):
    result = runner.invoke(cli.app, ["auth", "set", "opencode-go", "--stdin"], input="sk-secret-123456789\n")
    assert result.exit_code == 0 and isolated["opencode-go"] == "sk-secret-123456789"
    status = runner.invoke(cli.app, ["auth", "status", "--json"])
    row = next(r for r in json.loads(status.stdout) if r["provider"] == "opencode-go")
    assert row["source"] == "credential store" and "secret" not in status.stdout


def test_config_set_show_unset():
    assert runner.invoke(cli.app, ["config", "set", "providers.opencode-go.model", "gpt-6-luna"]).exit_code == 0
    shown = json.loads(runner.invoke(cli.app, ["config", "show", "--json"]).stdout)
    assert shown["effective"]["model"] == "gpt-6-luna" and shown["effective"]["api"] == "responses"
    assert runner.invoke(cli.app, ["config", "unset", "providers.opencode-go.model"]).exit_code == 0
    assert runner.invoke(cli.app, ["config", "set", "providers.opencode-go.api_key", "x"]).exit_code == 1


def test_models_lists_usable_models_offline(monkeypatch):
    monkeypatch.setattr(cli, "_live_models", lambda prov: None)
    data = json.loads(runner.invoke(cli.app, ["models", "--json"]).stdout)
    ids = [m["id"] for m in data["models"]]
    assert "muse-spark-1.3-contributor" in ids and "cat-jam-free" not in ids
    assert all(m["api"] in ("responses", "chat") for m in data["models"])


def test_doctor_reports_missing_key(monkeypatch):
    result = runner.invoke(cli.app, ["doctor", "--json"])
    assert result.exit_code == 3
    checks = {c["check"]: c for c in json.loads(result.stdout)["checks"]}
    assert not checks["api key"]["ok"]


def test_guide_and_version():
    assert "Exit codes" in runner.invoke(cli.app, ["guide"]).stdout
    assert runner.invoke(cli.app, ["--version"]).stdout.startswith("ocr2md ")


@pytest.mark.parametrize("argv, code", [
    (["ocr2md", "x.pdf", "-f", "bad"], 1),        # usage error is 1, never 2
    (["ocr2md", "--version"], 0),
    (["ocr2md", "guide"], 0),
])
def test_entry_point_exit_codes(monkeypatch, argv, code):
    monkeypatch.setattr("sys.argv", argv)
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == code
