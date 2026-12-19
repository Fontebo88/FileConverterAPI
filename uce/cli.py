from __future__ import annotations

import argparse
import sys
from pathlib import Path

from uce.detect import SUPPORTED, SUPPORTED_INPUTS
from uce.engine import convert_file


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="uce", description="Universal Conversion Engine (UCE)")
    sub = parser.add_subparsers(dest="command", required=True)

    convert = sub.add_parser("convert", help="Convert a document file")
    convert.add_argument("input", help="Input file path")
    convert.add_argument("--to", required=True, dest="target_format", help=f"Target format ({', '.join(sorted(SUPPORTED))})")
    convert.add_argument("-o", "--output", help="Output file path (default: next to input)")
    convert.add_argument("--force", action="store_true", help="Overwrite output file if it exists")

    formats = sub.add_parser("formats", help="List supported formats")
    formats.add_argument("--plain", action="store_true", help="Print one format per line")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command == "formats":
        fmts = sorted(SUPPORTED_INPUTS)
        if args.plain:
            for fmt in fmts:
                print(fmt)
        else:
            print("Supported formats: " + ", ".join(fmts))
        return 0

    if args.command == "convert":
        input_path = Path(args.input)
        output = Path(args.output) if args.output else None
        if output and output.exists() and not args.force:
            print(f"Error: output file already exists: {output}", file=sys.stderr)
            return 2
        try:
            out_path = convert_file(input_path, args.target_format, output)
        except Exception as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        print(str(out_path))
        return 0

    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
