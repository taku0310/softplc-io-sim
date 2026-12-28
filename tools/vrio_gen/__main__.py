from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .emit import generate
from .model import IoListError


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="vrio_gen", description="Generate files from io_list/*.yaml")
    ap.add_argument("--io-dir", default="io_list", type=Path)
    ap.add_argument("--out-dir", default="generated", type=Path)
    ap.add_argument("--build-context", default="..", metavar="PATH",
                    help="path to this repository as seen from --out-dir, written to "
                         "docker-compose.yml as the image build context (default: ..)")
    ap.add_argument("--check", action="store_true", help="exit 1 if generated files are stale")
    args = ap.parse_args(argv)
    if not args.build_context:
        ap.error("--build-context must not be empty")
    try:
        files = generate(args.io_dir, args.out_dir, args.build_context)
    except IoListError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    if args.check:
        stale = [
            p for p, text in files.items()
            if not p.exists() or p.read_text(encoding="utf-8") != text
        ]
        for p in stale:
            print(f"stale: {p}")
        return 1 if stale else 0
    for p, text in files.items():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        print(f"wrote {p}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
