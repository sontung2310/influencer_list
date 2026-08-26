from __future__ import annotations

import argparse
import json
import logging
import re
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from .config import load_settings
from .evaluation import compare_outputs
from .pipeline import GracefulShutdownRequested, PendingQueueWorkError, run
from .storage import open_company_candidate_store, save_json
from .worker_lock import XWorkerLockUnavailableError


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
    run_parser.add_argument("--company-name", required=True)
    run_parser.add_argument("--company-domain", required=True)
    run_parser.add_argument("--company-summary", help="Required summary used for local semantic relevance; may also come from COMPANY_SUMMARY")
    run_parser.add_argument("--related-terms", type=_related_terms, required=True)
    run_parser.add_argument("--minimum-followers", type=_positive_int)
    run_parser.add_argument("--minimum-relevance-score", type=float)
    run_parser.add_argument("--good-hybrid-relevance-threshold", type=float)
    run_parser.add_argument("--enable-snowball", action=argparse.BooleanOptionalAction, default=None)
    run_parser.add_argument(
        "--resume",
        action="store_true",
        help="Drain the existing company queue without running discovery again (use after an interrupted run).",
    )
    run_parser.add_argument("--output", type=Path)
    run_parser.add_argument("--env-file")

    export_parser = subcommands.add_parser("export", help="Export the current durable company leaderboard without discovery")
    export_parser.add_argument("--company-name", required=True)
    export_parser.add_argument("--limit", type=_positive_int, default=10)
    export_parser.add_argument("--output", type=Path, required=True)
    export_parser.add_argument("--env-file")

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
        for option in ("minimum_relevance_score", "good_hybrid_relevance_threshold"):
            if getattr(args, option) is not None and not 0 <= getattr(args, option) <= 1:
                run_parser.error(f"--{option.replace('_', '-')} must be between 0 and 1")
        settings = load_settings(args.env_file)
        if not (args.company_summary or settings.company_summary):
            run_parser.error("--company-summary or COMPANY_SUMMARY is required")
        if not args.related_terms:
            run_parser.error("--related-terms must contain at least one term")
        settings = replace(
            settings,
            company_summary=args.company_summary or settings.company_summary,
            minimum_followers=args.minimum_followers or settings.minimum_followers,
            minimum_relevance_score=args.minimum_relevance_score if args.minimum_relevance_score is not None else settings.minimum_relevance_score,
            good_hybrid_relevance_threshold=args.good_hybrid_relevance_threshold if args.good_hybrid_relevance_threshold is not None else settings.good_hybrid_relevance_threshold,
            enable_snowball=settings.enable_snowball if args.enable_snowball is None else args.enable_snowball,
        )
        output_path = args.output or settings.data_dir / f"{_output_stem(field)}_x_influencers.json"
        try:
            output = run(
                field,
                int(limit),
                settings,
                output_path,
                company_name=args.company_name,
                company_domain=args.company_domain,
                related_terms=args.related_terms,
                produce_discovery=not args.resume,
            )
        except (XWorkerLockUnavailableError, PendingQueueWorkError) as exc:
            run_parser.error(str(exc))
        except (GracefulShutdownRequested, KeyboardInterrupt) as exc:
            signal_name = exc.signal_name if isinstance(exc, GracefulShutdownRequested) else "SIGINT"
            logging.getLogger(__name__).info(
                "discovery stopped safely (%s); unfinished queue work remains available. Resume with the same command plus --resume.",
                signal_name,
            )
            raise SystemExit(130) from None
        print(json.dumps({
            "status": output.get("status", "completed"),
            "output": str(output_path),
            "x_fetch_report": output.get("x_fetch_report"),
            "results_count": len(output.get("results", [])),
            "handles": [item.get("handle") for item in output.get("results", [])],
        }, indent=2, ensure_ascii=False))
    elif args.command == "export":
        settings = load_settings(args.env_file)
        if not settings.mongodb_url:
            export_parser.error("MONGODB_URL is required to export the durable company leaderboard")
        with open_company_candidate_store(settings.mongodb_url, args.company_name) as store:
            output = {
                "company": args.company_name,
                "platform": "X",
                "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                "results": store.leaderboard(limit=args.limit),
            }
        save_json(output, args.output)
        print(json.dumps({
            "status": "completed",
            "output": str(args.output),
            "results_count": len(output["results"]),
            "handles": [item.get("handle") for item in output["results"]],
        }, indent=2, ensure_ascii=False))
    else:
        actual = json.loads(args.actual.read_text())
        expected = json.loads(args.expected.read_text())
        print(json.dumps(compare_outputs(actual, expected, args.top_n), indent=2))

if __name__ == "__main__":
    main()
