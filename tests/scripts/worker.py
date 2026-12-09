from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="General-purpose worker script for orchestration platform tests.")
    parser.add_argument("--exit-code", type=int, default=0, help="Process exit code to return.")
    parser.add_argument("--stdout", type=str, default=None, help="Optional message to print to stdout.")
    parser.add_argument("--stderr", type=str, default=None, help="Optional message to print to stderr.")
    parser.add_argument("--read-inputs", nargs="+", default=None,
                        help="Relative file paths inside inputs/ to read and combine into outputs/result.json.")
    parser.add_argument("--write-output", type=str, default=None,
                        help="Optional 'filename=content' pair written inside outputs/.")
    parser.add_argument("--write-scratch", type=str, default=None,
                        help="Optional filename written directly in the current working directory (cwd).")
    parser.add_argument("--record-cwd", action="store_true",
                        help="Write os.getcwd() to outputs/cwd.txt.")
    parser.add_argument("--counter-file", type=Path, default=None,
                        help="Optional external path incremented each time this script runs.")
    parser.add_argument("--gate-file", type=Path, default=None,
                        help="If specified and missing, exit with --exit-code (defaulting to 1 if 0). Used to trigger intentional failure, mimicing real ones, in a test case")
    return parser.parse_args()


def main() -> int:
    args = parse_args()

    if args.stdout is not None:
        print(args.stdout)

    if args.stderr is not None:
        print(args.stderr, file=sys.stderr)

    if args.counter_file is not None:
        count = int(args.counter_file.read_text(encoding="utf-8")) + 1 if args.counter_file.exists() else 1
        args.counter_file.write_text(str(count), encoding="utf-8")

    if args.write_scratch is not None:
        Path(args.write_scratch).write_text("scratch", encoding="utf-8")

    if args.record_cwd:
        Path("outputs", "cwd.txt").write_text(os.getcwd(), encoding="utf-8")

    if args.read_inputs is not None:
        # read all specified input files and write their contents into a formatted json file so we can verify file
        # access.
        collected = {rel_path: Path("inputs", rel_path).read_text(encoding="utf-8") for rel_path in args.read_inputs}
        Path("outputs", "result.json").write_text(json.dumps(collected), encoding="utf-8")

    if args.write_output is not None:
        filename, content = args.write_output.split("=", 1)
        Path("outputs", filename).write_text(content, encoding="utf-8")

    if args.gate_file is not None and not args.gate_file.exists():
        return args.exit_code if args.exit_code != 0 else 1

    return args.exit_code


if __name__ == "__main__":
    sys.exit(main())