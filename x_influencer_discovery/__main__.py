from __future__ import annotations

import argparse
import json
import logging
import re
from pathlib import Path

from .config import load_settings
from .evaluation import compare_outputs
from .pipeline import run


def _positive_int(value: str) -> int:
    parsed = int(value)
    if parsed < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return parsed


def _related_terms(value: str) -> list[str]:
    return [term.strip() for term in value.split(",") if term.strip()]


def _output_stem(field: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", field.casefold()).strip("_") or "query"


def main() -> None:
    """Run the package directly with ``python -m x_influencer_discovery``."""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    parser = argparse.ArgumentParser(description="Find the best N influencers in a field on X without the X API.")
    subcommands = parser.add_subparsers(dest="command", required=True)

    run_parser = subcommands.add_parser("run", help="Run influencer discovery")
    run_parser.add_argument("--query", help="Field/topic (backward-compatible alias for --field)")
    run_parser.add_argument("--field")
    run_parser.add_argument("--n", type=_positive_int, help="Result limit (backward-compatible alias for --limit)")
    run_parser.add_argument("--limit", type=_positive_int)
    run_parser.add_argument("--company-name")
    run_parser.add_argument("--company-domain")
    run_parser.add_argument("--related-terms", type=_related_terms, default=[])
    run_parser.add_argument("--output", type=Path)
    run_parser.add_argument("--env-file")

    eval_parser = subcommands.add_parser("eval", help="Compare output with a reference JSON file")
    eval_parser.add_argument("--actual", type=Path, required=True)
    eval_parser.add_argument("--expected", type=Path, required=True)
    eval_parser.add_argument("--top-n", type=int, default=10)

    args = parser.parse_args()
    if args.command == "run":
        field = args.field or args.query
        limit = args.limit or args.n
        if not field:
            run_parser.error("one of --field or --query is required")
        if not limit:
            run_parser.error("one of --limit or --n is required")
        settings = load_settings(args.env_file)
        output_path = args.output or settings.data_dir / f"{_output_stem(field)}_x_influencers.json"
        output = run(
            field,
            int(limit),
            settings,
            output_path,
            company_name=args.company_name,
            company_domain=args.company_domain,
            related_terms=args.related_terms,
        )
        print(json.dumps({
            "status": "completed",
            "output": str(output_path),
            "results_count": len(output.get("results", [])),
            "handles": [item.get("handle") for item in output.get("results", [])],
        }, indent=2, ensure_ascii=False))
    else:
        actual = json.loads(args.actual.read_text())
        expected = json.loads(args.expected.read_text())
        print(json.dumps(compare_outputs(actual, expected, args.top_n), indent=2))

if __name__ == "__main__":
    main()
