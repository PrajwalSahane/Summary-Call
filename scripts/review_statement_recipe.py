"""Operator-only promotion/disable command; never learns or contacts an LLM."""
import argparse
import asyncio
import json
import os
from pathlib import Path

import asyncpg

from accounting.statement_recipes import RecipeStore


async def run(args):
    uri = os.environ.get('ACCOUNTING_RECIPE_DATABASE_URL')
    if not uri:
        raise SystemExit('Set ACCOUNTING_RECIPE_DATABASE_URL explicitly for the registry to review')
    reviews = json.loads(Path(args.reviews).read_text()) if args.reviews else []
    pool = await asyncpg.create_pool(uri, min_size=1, max_size=1)
    try:
        await RecipeStore(pool, args.company).change_status(args.recipe, args.status, args.reviewer, reviews)
    finally:
        await pool.close()
    print(f'Recipe {args.recipe}: {args.status}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--company', type=int, required=True)
    parser.add_argument('--recipe', required=True)
    parser.add_argument('--status', choices=('verified', 'disabled'), required=True)
    parser.add_argument('--reviewer', required=True)
    parser.add_argument('--reviews', help='JSON list of source_hash, pages, source_checked, notes for independently reviewed statements')
    asyncio.run(run(parser.parse_args()))


if __name__ == '__main__':
    main()
