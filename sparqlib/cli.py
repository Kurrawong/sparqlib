try:
    import typer
except ImportError as e:
    raise ImportError(
        "CLI requires the 'cli' extra. Install with: pip install sparqlib[cli]"
    ) from e

import importlib.metadata
from pathlib import Path
from typing import Annotated, Literal

from lark.exceptions import LarkError

from sparqlib import SparqlSyntaxError, format_string
from sparqlib.serializer import SerializerError

SPARQL_EXTENSIONS = (".rq", ".sparql")

app = typer.Typer(
    no_args_is_help=True,
    context_settings={"help_option_names": ["-h", "--help"]},
    help="A CLI tool for formatting and checking SPARQL files.",
)


@app.command()
def version() -> None:
    """Show the sparqlib version."""
    typer.echo(importlib.metadata.version("sparqlib"))


def _collect_files(path: Path) -> list[Path]:
    """Collect SPARQL files from a file or directory path."""
    if path.is_file():
        return [path]
    if path.is_dir():
        files: list[Path] = []
        for ext in SPARQL_EXTENSIONS:
            files.extend(path.rglob(f"*{ext}"))
        return sorted(files)
    return []


@app.command()
def format(
    path: Annotated[Path, typer.Argument(help="File or directory to format")],
    check: Annotated[
        bool,
        typer.Option(
            "--check",
            help="Check if files are formatted without making changes. "
            "Exits non-zero if changes would be made.",
        ),
    ] = False,
    algorithm: Annotated[
        Literal["lalr", "earley"],
        typer.Option(
            "--algorithm",
            help="Parsing algorithm: lalr (default) or the slower earley fallback.",
        ),
    ] = "lalr",
) -> None:
    """Format SPARQL files in-place."""
    files = _collect_files(path)

    if not files:
        typer.echo(f"No SPARQL files found in {path}", err=True)
        raise typer.Exit(1)

    would_change = 0
    errors = 0
    for file in files:
        try:
            # Read without newline translation so a CRLF file stays CRLF.
            with file.open(encoding="utf-8", newline="") as f:
                content = f.read()
            formatted = format_string(content, parser_type=None, algorithm=algorithm)
            if formatted:
                # Files end with a newline; format_string strips it.
                formatted += "\n"
            if "\r\n" in content:
                formatted = formatted.replace("\n", "\r\n")
            if check:
                if content != formatted:
                    typer.echo(f"Would reformat {file}", err=True)
                    would_change += 1
                else:
                    typer.echo(f"OK {file}")
            elif content == formatted:
                typer.echo(f"Unchanged {file}")
            else:
                file.write_text(formatted, encoding="utf-8", newline="")
                typer.echo(f"Formatted {file}")
        except (
            SparqlSyntaxError,
            SerializerError,
            LarkError,
            OSError,
            UnicodeDecodeError,
        ) as e:
            typer.echo(f"Error in {file}: {e}", err=True)
            errors += 1

    if errors or (check and would_change):
        raise typer.Exit(1)

    if check:
        typer.echo(f"\nAll {len(files)} file(s) OK")
