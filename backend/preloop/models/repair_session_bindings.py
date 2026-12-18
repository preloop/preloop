"""Repair one account's missed hosted links after legacy writers and retries drain."""

import argparse
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError

from preloop.models.crud.session_binding import MAX_BATCH, reconcile
from preloop.models.db.session import get_session_factory


def main() -> None:
    """Preview or commit one page, emitting only counts and a resume cursor."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--account-id", type=UUID, required=True)
    parser.add_argument("--after", type=UUID, help="Previous runtime cursor")
    parser.add_argument(
        "--limit",
        type=int,
        default=100,
        help=f"Batch size (1–{MAX_BATCH}, default 100)",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Preview only (default)")
    mode.add_argument("--apply", action="store_true", help="Commit one batch")
    args = parser.parse_args()
    if not 1 <= args.limit <= MAX_BATCH:
        parser.error(f"--limit must be between 1 and {MAX_BATCH}")
    try:
        with get_session_factory()() as db:
            batch = reconcile(
                db,
                account_id=args.account_id,
                after=args.after,
                limit=args.limit,
                apply=args.apply,
            )
            if args.apply:
                db.commit()
    except SQLAlchemyError as error:
        raise SystemExit(
            f"Repair failed ({type(error).__name__}). Retry the same batch."
        ) from None
    print(
        f"{'apply' if args.apply else 'dry-run'} examined={batch.examined} "
        f"eligible={batch.eligible} inserted={batch.inserted} "
        f"next_after={batch.next_after or 'end'}"
    )


if __name__ == "__main__":
    main()
