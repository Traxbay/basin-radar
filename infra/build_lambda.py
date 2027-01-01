# infra/build_lambda.py
"""Build dist/lambda.zip for python3.14 on arm64 (Graviton).

    python -m infra.build_lambda

Works from Windows/macOS: pip fetches Linux (manylinux aarch64) wheels for the compiled
packages (psycopg-binary, pydantic-core) instead of building for the local machine.
"""

import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ZIP = Path("dist/lambda.zip")
SOURCES = ["api", "ingest", "datasets"]  # what the API imports and reads of ours
SKIP = {"__pycache__", "tests"}


def main() -> None:
    # a fresh temp dir outside the repo: no stale files, and no OneDrive sync locks
    with tempfile.TemporaryDirectory(prefix="radar-lambda-") as tmp:
        build(Path(tmp))


def build(BUILD: Path) -> None:  # noqa: N803
    ZIP.parent.mkdir(exist_ok=True)
    subprocess.run(
        [sys.executable, "-m", "pip", "install", "--quiet", "--no-compile",
         "-r", "requirements-lambda.txt", "--target", str(BUILD),
         "--platform", "manylinux2014_aarch64", "--implementation", "cp",
         "--python-version", "3.14", "--only-binary=:all:"],
        check=True,
    )  # fmt: skip
    for src in SOURCES:
        shutil.copytree(src, BUILD / src, ignore=shutil.ignore_patterns(*SKIP, "*.pyc"))
    ZIP.unlink(missing_ok=True)
    with zipfile.ZipFile(ZIP, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(BUILD.rglob("*")):
            if f.is_file():
                z.write(f, f.relative_to(BUILD).as_posix())
    unzipped = sum(f.stat().st_size for f in BUILD.rglob("*") if f.is_file())
    print(f"{ZIP}: {ZIP.stat().st_size / 1e6:.1f} MB zipped, {unzipped / 1e6:.1f} MB unzipped")
    # Lambda limits: 50 MB zipped upload, 250 MB unzipped
    assert ZIP.stat().st_size < 50e6 and unzipped < 250e6, "package exceeds Lambda zip limits"


if __name__ == "__main__":
    main()
