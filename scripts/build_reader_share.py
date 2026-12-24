"""Build a clean source-only QQ/WeChat reader share bundle."""

from __future__ import annotations

import argparse
from pathlib import Path
import shutil
import tempfile
import zipfile


ROOT = Path(__file__).resolve().parents[1]


def build(output: Path) -> Path:
    output = output.resolve()
    if output.exists():
        raise FileExistsError(f"output already exists: {output}")
    with tempfile.TemporaryDirectory(prefix="qq-wechat-reader-share-") as temp:
        staging = Path(temp) / "qq-wechat-reader"
        staging.mkdir()
        shutil.copytree(ROOT / "qq_wechat_reader", staging / "qq_wechat_reader",
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        shutil.copy2(ROOT / "share" / "qq-wechat-reader-share-README.md", staging / "README.md")
        shutil.copy2(ROOT / "share" / "reader.example.json", staging / "reader.example.json")
        shutil.copy2(ROOT / "share" / "pyproject.reader.toml", staging / "pyproject.toml")
        shutil.copy2(ROOT / "share" / "LICENSE", staging / "LICENSE")
        shutil.copy2(ROOT / "share" / "NOTICE", staging / "NOTICE")
        shutil.copy2(ROOT / "share" / ".gitignore", staging / ".gitignore")
        shutil.copy2(ROOT / "scripts" / "run_reader_archive_task.py", staging / "run_reader_archive_task.py")
        (staging / "tests").mkdir()
        for name in ("test_qq_wechat_reader.py", "test_reader_archive_mcp.py"):
            shutil.copy2(ROOT / "tests" / name, staging / "tests" / name)
        if output.suffix.lower() == ".zip":
            output.parent.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                for file in sorted(staging.rglob("*")):
                    if file.is_file():
                        archive.write(file, Path("qq-wechat-reader") / file.relative_to(staging))
        else:
            output.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(staging, output)
    return output


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(build(args.output))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
