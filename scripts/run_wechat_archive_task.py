"""Run the configured WeChat archive under the windowless Windows Python executable."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import runpy
import sys


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install-dir", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args()

    install_dir = args.install_dir.resolve(strict=True)
    config = args.config.resolve(strict=True)
    source = install_dir / "src"
    if not (source / "qq_relay" / "wechat_native" / "archive.py").is_file() or not config.is_file():
        raise SystemExit(1)

    sys.path[:0] = [str(source), str(install_dir / "deps")]
    os.chdir(install_dir)
    sys.argv[1:] = ["--config", str(config), "run"]
    with open(os.devnull, "w", encoding="utf-8") as stream:
        # The collector reports status separately. Preserve its exit code for Task Scheduler.
        sys.stdout = sys.stderr = stream
        runpy.run_module("qq_relay.wechat_native.archive", run_name="__main__", alter_sys=True)


if __name__ == "__main__":
    main()
