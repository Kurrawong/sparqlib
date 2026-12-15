from pathlib import Path

import pytest
from typer.testing import CliRunner

from sparqlib.cli import app

runner = CliRunner()

VALID_QUERY = "SELECT ?s WHERE { ?s ?p ?o }"
FORMATTED_QUERY = """\
SELECT ?s
WHERE {
  ?s ?p ?o
}
"""
INVALID_QUERY = "SELECT ?s WHERE { ?s ?p"


@pytest.fixture
def valid_file(tmp_path: Path) -> Path:
    file = tmp_path / "valid.rq"
    file.write_text(VALID_QUERY, encoding="utf-8")
    return file


@pytest.fixture
def formatted_file(tmp_path: Path) -> Path:
    file = tmp_path / "formatted.rq"
    file.write_text(FORMATTED_QUERY, encoding="utf-8")
    return file


@pytest.fixture
def invalid_file(tmp_path: Path) -> Path:
    file = tmp_path / "invalid.rq"
    file.write_text(INVALID_QUERY, encoding="utf-8")
    return file


@pytest.fixture
def valid_dir(tmp_path: Path) -> Path:
    (tmp_path / "a.rq").write_text(VALID_QUERY, encoding="utf-8")
    (tmp_path / "b.sparql").write_text(VALID_QUERY, encoding="utf-8")
    return tmp_path


@pytest.fixture
def formatted_dir(tmp_path: Path) -> Path:
    (tmp_path / "a.rq").write_text(FORMATTED_QUERY, encoding="utf-8")
    (tmp_path / "b.sparql").write_text(FORMATTED_QUERY, encoding="utf-8")
    return tmp_path


def test_format_valid_file(valid_file: Path):
    result = runner.invoke(app, ["format", str(valid_file)])
    assert result.exit_code == 0
    assert "Formatted" in result.stdout


def test_format_invalid_file(invalid_file: Path):
    result = runner.invoke(app, ["format", str(invalid_file)])
    assert result.exit_code == 1
    assert "Error" in result.output


def test_format_directory(valid_dir: Path):
    result = runner.invoke(app, ["format", str(valid_dir)])
    assert result.exit_code == 0
    assert result.stdout.count("Formatted") == 2


def test_format_nonexistent_path(tmp_path: Path):
    result = runner.invoke(app, ["format", str(tmp_path / "nonexistent")])
    assert result.exit_code == 1
    assert "No SPARQL files found" in result.output


def test_format_check_formatted_file(formatted_file: Path):
    result = runner.invoke(app, ["format", "--check", str(formatted_file)])
    assert result.exit_code == 0
    assert "OK" in result.stdout


def test_format_check_unformatted_file(valid_file: Path):
    result = runner.invoke(app, ["format", "--check", str(valid_file)])
    assert result.exit_code == 1
    assert "Would reformat" in result.output


def test_format_check_invalid_file(invalid_file: Path):
    result = runner.invoke(app, ["format", "--check", str(invalid_file)])
    assert result.exit_code == 1
    assert "Error" in result.output


def test_format_check_formatted_directory(formatted_dir: Path):
    result = runner.invoke(app, ["format", "--check", str(formatted_dir)])
    assert result.exit_code == 0
    assert "All 2 file(s) OK" in result.stdout


def test_format_check_unformatted_directory(valid_dir: Path):
    result = runner.invoke(app, ["format", "--check", str(valid_dir)])
    assert result.exit_code == 1
    assert "Would reformat" in result.output


def test_format_check_nonexistent_path(tmp_path: Path):
    result = runner.invoke(app, ["format", "--check", str(tmp_path / "nonexistent")])
    assert result.exit_code == 1
    assert "No SPARQL files found" in result.output


def test_no_args_shows_help():
    result = runner.invoke(app, [])
    assert "Commands" in result.output


def test_help_flag():
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "format" in result.output


def test_short_help_flag():
    result = runner.invoke(app, ["-h"])
    assert result.exit_code == 0
    assert "format" in result.output


def test_version_command():
    result = runner.invoke(app, ["version"])
    assert result.exit_code == 0
    assert result.stdout.strip() != ""


def test_format_keeps_final_newline_and_skips_unchanged_files(tmp_path: Path):
    file = tmp_path / "a.rq"
    file.write_text(FORMATTED_QUERY, encoding="utf-8")
    assert runner.invoke(app, ["format", "--check", str(file)]).exit_code == 0
    before = file.stat().st_mtime_ns
    result = runner.invoke(app, ["format", str(file)])
    assert result.exit_code == 0
    assert "Unchanged" in result.output
    assert file.stat().st_mtime_ns == before
    unformatted = tmp_path / "b.rq"
    unformatted.write_text(VALID_QUERY, encoding="utf-8")
    runner.invoke(app, ["format", str(unformatted)])
    assert unformatted.read_text(encoding="utf-8") == FORMATTED_QUERY


def test_format_reports_unreadable_file_and_continues(tmp_path: Path):
    (tmp_path / "a.rq").write_bytes(b"\xff\xfe not utf-8")
    (tmp_path / "b.rq").write_text(VALID_QUERY, encoding="utf-8")
    result = runner.invoke(app, ["format", str(tmp_path)])
    assert result.exit_code == 1
    assert "Error in" in result.output
    assert (tmp_path / "b.rq").read_text(encoding="utf-8") == FORMATTED_QUERY


def test_format_algorithm_option(valid_file: Path):
    result = runner.invoke(app, ["format", "--algorithm", "earley", str(valid_file)])
    assert result.exit_code == 0
    assert valid_file.read_text(encoding="utf-8") == FORMATTED_QUERY
    bad = runner.invoke(app, ["format", "--algorithm", "cyk", str(valid_file)])
    assert bad.exit_code != 0


def test_format_leaves_empty_file_alone(tmp_path: Path):
    file = tmp_path / "empty.rq"
    file.write_text("", encoding="utf-8")
    assert runner.invoke(app, ["format", "--check", str(file)]).exit_code == 0
    runner.invoke(app, ["format", str(file)])
    assert file.read_bytes() == b""


def test_format_keeps_crlf_line_endings(tmp_path: Path):
    crlf = FORMATTED_QUERY.replace("\n", "\r\n").encode()
    formatted = tmp_path / "a.rq"
    formatted.write_bytes(crlf)
    unformatted = tmp_path / "b.rq"
    unformatted.write_bytes(b"SELECT ?s\r\nWHERE { ?s ?p ?o }\r\n")
    assert runner.invoke(app, ["format", "--check", str(formatted)]).exit_code == 0
    assert runner.invoke(app, ["format", "--check", str(unformatted)]).exit_code == 1
    runner.invoke(app, ["format", str(tmp_path)])
    assert formatted.read_bytes() == crlf
    assert unformatted.read_bytes() == crlf


@pytest.mark.parametrize(
    "literal",
    [b'"""a\r\nb"""', b'"""a\nb"""', b"'''a\nb\r\nc'''"],
)
def test_format_round_trips_crlf_multiline_literals(tmp_path: Path, literal: bytes):
    file = tmp_path / "a.rq"
    file.write_bytes(b"SELECT * WHERE {\r\n  ?s <p> " + literal + b"\r\n}\r\n")
    expected = b"SELECT *\r\nWHERE {\r\n  ?s <p> " + literal + b"\r\n}\r\n"
    runner.invoke(app, ["format", str(file)])
    assert file.read_bytes() == expected
    second = runner.invoke(app, ["format", str(file)])
    assert "Unchanged" in second.output
    assert runner.invoke(app, ["format", "--check", str(file)]).exit_code == 0
    assert file.read_bytes() == expected


def test_format_ends_comments_at_bare_carriage_returns(tmp_path: Path):
    file = tmp_path / "a.rq"
    file.write_bytes(b"SELECT * WHERE {\r# standalone\r?s ?p ?o # inline\r}")
    result = runner.invoke(app, ["format", str(file)])
    assert result.exit_code == 0, result.output
    assert file.read_bytes() == (
        b"SELECT *\nWHERE {\n  # standalone\n  ?s ?p ?o # inline\n}\n"
    )


def test_format_follows_the_first_line_ending(tmp_path: Path):
    file = tmp_path / "a.rq"
    file.write_bytes(b"SELECT ?s\nWHERE {\r\n  ?s ?p ?o }\n")
    runner.invoke(app, ["format", str(file)])
    assert file.read_bytes() == FORMATTED_QUERY.encode()


def test_format_keeps_a_utf8_bom(tmp_path: Path):
    file = tmp_path / "a.rq"
    file.write_bytes(b"\xef\xbb\xbf" + VALID_QUERY.encode())
    result = runner.invoke(app, ["format", str(file)])
    assert result.exit_code == 0, result.output
    assert file.read_bytes() == b"\xef\xbb\xbf" + FORMATTED_QUERY.encode()
    assert runner.invoke(app, ["format", "--check", str(file)]).exit_code == 0
