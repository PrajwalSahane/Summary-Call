"""Versioned, data-free layout recipes and durable, company-scoped provider attempts."""
from contextlib import asynccontextmanager
import hashlib
import json
from typing import Literal

from pydantic import Field

from accounting.statement_hints import ROLE, StrictModel, region_cells

ENGINE_VERSION = 'recipe-1'


class LayoutRule(StrictModel):
    roles: list[ROLE] = Field(min_length=3, max_length=12)
    convention: Literal['split', 'amount_direction', 'signed']
    groups: list[list[int]] | None = None


class Geometry(StrictModel):
    centers: list[float] = Field(min_length=3, max_length=12)
    ruled: bool


class Recipe(StrictModel):
    engine: Literal['recipe-1'] = ENGINE_VERSION
    layouts: dict[str, LayoutRule]
    geometry: dict[str, Geometry]


def geometry(evidence, header):
    page = evidence['pages'][header['page'] - 1]
    by_id = {word['id']: word for word in page['words']}
    cells = region_cells(page['words'], header)
    centers = [(min(by_id[i]['x0'] for i in cell['word_ids']) + max(by_id[i]['x1'] for i in cell['word_ids'])) / 2
               for cell in cells]
    span = max(centers) - min(centers)
    if span <= 0:
        raise ValueError('invalid_recipe_geometry')
    return {'centers': [round((x - min(centers)) / span, 4) for x in centers], 'ruled': bool(header.get('grid'))}


def make_recipe(evidence, hints):
    shapes = {}
    for header in evidence['headers']:
        shapes.setdefault(header['signature'], geometry(evidence, header))
    recipe = Recipe(layouts=hints['layouts'], geometry=shapes)
    if not recipe.layouts or recipe.layouts.keys() != recipe.geometry.keys():
        raise ValueError('incomplete_recipe')
    result = recipe.model_dump(exclude_none=True)
    bind_recipe(evidence, result)
    return result


def canonical_recipe(recipe):
    if recipe.get('engine') == 'pdfplumber-1':
        from accounting.statement_config import LibraryRecipe
        return LibraryRecipe.model_validate(recipe).model_dump(exclude_none=True)
    return Recipe.model_validate(recipe).model_dump(exclude_none=True)


def recipe_id(recipe):
    canonical = canonical_recipe(recipe)
    return hashlib.sha256(json.dumps(canonical, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def bind_recipe(evidence, raw):
    recipe = Recipe.model_validate(raw)
    if not evidence['headers']:
        raise ValueError('missing_recipe_headers')
    for header in evidence['headers']:
        expected = recipe.geometry.get(header['signature'])
        if header['signature'] not in recipe.layouts or expected is None:
            raise ValueError('unrecognized_recipe_variant')
        current = geometry(evidence, header)
        if (current['ruled'] != expected.ruled or len(current['centers']) != len(expected.centers)
                or any(abs(a - b) > .025 for a, b in zip(current['centers'], expected.centers))):
            raise ValueError('changed_recipe_geometry')
    return {'source_sha256': evidence['source_sha256'],
            'layouts': {key: value.model_dump(exclude_none=True) for key, value in recipe.layouts.items()},
            'summaries': []}


async def initialize(pool):
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute('SELECT pg_advisory_xact_lock(734193028)')
        await conn.execute('''
            CREATE TABLE IF NOT EXISTS statement_recipes (
                company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
                id TEXT NOT NULL, engine TEXT NOT NULL, recipe JSONB NOT NULL,
                status TEXT NOT NULL DEFAULT 'candidate' CHECK(status IN ('candidate','verified','promoted','disabled')),
                reviews JSONB NOT NULL DEFAULT '[]',
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                PRIMARY KEY(company_id,id)
            );
            CREATE TABLE IF NOT EXISTS statement_recipe_calls (
                company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
                source_hash TEXT NOT NULL, stage TEXT NOT NULL,
                state TEXT NOT NULL CHECK(state IN ('started','complete','failed')),
                response JSONB, usage JSONB NOT NULL DEFAULT '{}',
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                PRIMARY KEY(company_id,source_hash,stage)
            );
            CREATE TABLE IF NOT EXISTS statement_recipe_events (
                id BIGSERIAL PRIMARY KEY, company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
                recipe_id TEXT NOT NULL, action TEXT NOT NULL, reviewer TEXT NOT NULL,
                details JSONB NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            CREATE INDEX IF NOT EXISTS statement_recipes_layouts ON statement_recipes USING GIN((recipe->'layouts'));
            ALTER TABLE statement_recipes ENABLE ROW LEVEL SECURITY;
            ALTER TABLE statement_recipe_calls ENABLE ROW LEVEL SECURITY;
            ALTER TABLE statement_recipe_events ENABLE ROW LEVEL SECURITY;
            REVOKE ALL ON statement_recipes,statement_recipe_calls,statement_recipe_events FROM PUBLIC;
            DO $$
            DECLARE constraint_name text;
            BEGIN
              FOR constraint_name IN
                SELECT con.conname FROM pg_constraint con
                WHERE con.conrelid = 'statement_recipes'::regclass AND con.contype = 'c'
                  AND pg_get_constraintdef(con.oid) ILIKE '%status%'
              LOOP
                EXECUTE format('ALTER TABLE statement_recipes DROP CONSTRAINT %I', constraint_name);
              END LOOP;
            END $$;
            ALTER TABLE statement_recipes ADD CONSTRAINT statement_recipes_status_check
                CHECK (status IN ('candidate','verified','promoted','disabled'));
        ''')


def decode(value):
    return json.loads(value) if isinstance(value, str) else value


class RecipeStore:
    def __init__(self, pool, company, run_id=None, *, engine=ENGINE_VERSION):
        if engine not in (ENGINE_VERSION, 'pdfplumber-1'):
            raise ValueError('unsupported_recipe_engine')
        self.engine = engine
        self.pool, self.company, self.run_id = pool, company, run_id
        self._connection = None

    @asynccontextmanager
    async def connection(self):
        if self._connection is not None:
            yield self._connection
        else:
            async with self.pool.acquire() as conn:
                yield conn

    async def find(self, evidence):
        signatures = sorted({h['signature'] for h in evidence['headers']})
        if not signatures:
            return None
        async with self.connection() as conn:
            rows = await conn.fetch('''SELECT id,recipe,status FROM statement_recipes
                WHERE engine=$1 AND status<>'disabled' AND (company_id=$2 OR status='verified')
                AND (recipe->'layouts') ?& $3::text[]
                ORDER BY (status='verified') DESC,created_at DESC LIMIT 32''', self.engine, self.company, signatures)
        matches = []
        for row in rows:
            recipe = decode(row['recipe'])
            try:
                if recipe_id(recipe) != row['id']:
                    continue
                if self.engine == 'pdfplumber-1':
                    from accounting.statement_config import bind_config_recipe
                    bind_config_recipe(evidence, recipe)
                else:
                    bind_recipe(evidence, recipe)
            except (ValueError, KeyError, TypeError):
                continue
            matches.append({'id': row['id'], 'recipe': recipe, 'status': row['status']})
        if self.engine == 'pdfplumber-1' and len({json.dumps(r['recipe']['config'], sort_keys=True) for r in matches}) > 1:
            return None
        return matches[0] if matches else None

    async def save(self, recipe):
        recipe = canonical_recipe(recipe)
        if recipe['engine'] != self.engine:
            raise ValueError('recipe_engine_mismatch')
        identifier = recipe_id(recipe)
        async with self.connection() as conn, conn.transaction():
            created = await conn.fetchval('''INSERT INTO statement_recipes(company_id,id,engine,recipe)
                VALUES($1,$2,$3,$4::jsonb) ON CONFLICT DO NOTHING RETURNING TRUE''',
                self.company, identifier, self.engine, json.dumps(recipe))
            if created and self.engine == 'pdfplumber-1':
                await conn.execute('''INSERT INTO statement_recipe_events(company_id,recipe_id,action,reviewer,details)
                    VALUES($1,$2,'config_saved','system',$3::jsonb)''',
                    self.company, identifier, json.dumps({'engine':self.engine,'job_id':self.run_id}))
            status = await conn.fetchval('SELECT status FROM statement_recipes WHERE company_id=$1 AND id=$2',
                                         self.company, identifier)
        if status == 'disabled':
            raise ValueError('recipe_disabled')
        return {'id': identifier, 'recipe': recipe, 'status': status}

    @asynccontextmanager
    async def learning(self, evidence):
        signature = json.dumps(sorted({h['signature'] for h in evidence['headers']}))
        key = int.from_bytes(hashlib.sha256(f'{self.company}:{self.engine}:{signature}'.encode()).digest()[:8], signed=True)
        async with self.connection() as conn:
            acquired = await conn.fetchval('SELECT pg_try_advisory_lock($1)', key)
            if not acquired:
                raise ValueError('format_learning_in_progress')
            self._connection = conn
            try:
                yield
            finally:
                self._connection = None
                await conn.execute('SELECT pg_advisory_unlock($1)', key)

    async def call(self, source_hash, stage, generate, record):
        record['run_id'] = self.run_id
        base_stage = stage
        async with self.connection() as conn:
            saved = await conn.fetchrow('''SELECT response,usage FROM statement_recipe_calls
                WHERE company_id=$1 AND source_hash=$2 AND state='complete'
                AND (stage=$3 OR starts_with(stage,$3||':retry:')) ORDER BY created_at DESC LIMIT 1''',
                self.company, source_hash, base_stage)
            if saved:
                record.update(cached=True, original_usage=decode(saved['usage']))
                from accounting.durable_jobs import provider_cached
                await provider_cached(stage,record)
                return decode(saved['response'])
            for reservation in range(2):
                reserved = await conn.fetchval('''INSERT INTO statement_recipe_calls(company_id,source_hash,stage,state,usage)
                    VALUES($1,$2,$3,'started',$4::jsonb) ON CONFLICT DO NOTHING RETURNING TRUE''',
                    self.company, source_hash, stage, json.dumps({'run_id': self.run_id}))
                if reserved:
                    break
                saved = await conn.fetchrow('''SELECT state,response,usage FROM statement_recipe_calls
                    WHERE company_id=$1 AND source_hash=$2 AND stage=$3''', self.company, source_hash, stage)
                if saved['state'] == 'complete':
                    record.update(cached=True, original_usage=decode(saved['usage']))
                    from accounting.durable_jobs import provider_cached
                    await provider_cached(stage,record)
                    return decode(saved['response'])
                if (reservation or saved['state'] != 'failed' or not self.run_id
                        or decode(saved['usage']).get('run_id') == self.run_id):
                    raise ValueError('previous_provider_attempt_unresolved')
                # A fresh admitted job is an explicit user retry, not a worker restart.
                stage = base_stage + ':retry:' + self.run_id
        # Reservation commits before dispatch. A crash leaves 'started', never an automatic second charge.
        from accounting.durable_jobs import provider_start, provider_finish
        attempt = await provider_start(stage,record)
        try:
            response = await generate()
            await provider_finish(attempt,record)

        except BaseException:
            unknown=any(a.get('status') in ('in_flight','transport_error') for a in record.get('attempts',[]))
            await provider_finish(attempt,record,failed=True,unknown=unknown)
            async with self.connection() as conn:
                if not record.get('attempts'):
                    await conn.execute('''DELETE FROM statement_recipe_calls
                        WHERE company_id=$1 AND source_hash=$2 AND stage=$3 AND state='started' ''',
                        self.company, source_hash, stage)
                else:
                    await conn.execute('''UPDATE statement_recipe_calls SET state='failed',usage=$4::jsonb
                        WHERE company_id=$1 AND source_hash=$2 AND stage=$3''',
                        self.company, source_hash, stage, json.dumps(record, default=str))
            raise
        async with self.connection() as conn:
            await conn.execute('''UPDATE statement_recipe_calls SET state='complete',response=$4::jsonb,usage=$5::jsonb
                WHERE company_id=$1 AND source_hash=$2 AND stage=$3''',
                self.company, source_hash, stage, json.dumps(response), json.dumps(record, default=str))
        return response

    async def change_status(self, identifier, status, reviewer, reviews):
        if status not in ('verified', 'disabled') or not reviewer.strip():
            raise ValueError('A reviewer and verified or disabled status are required')
        if status == 'verified':
            checked = [r for r in reviews if isinstance(r, dict) and r.get('source_checked') is True
                       and isinstance(r.get('notes'), str) and r['notes'].strip()
                       and isinstance(r.get('source_hash'), str) and len(r['source_hash']) == 64
                       and all(c in '0123456789abcdef' for c in r['source_hash'])
                       and type(r.get('pages')) is int and r['pages'] > 0] if isinstance(reviews, list) else []
            hashes = {r['source_hash'] for r in checked}
            if (len(hashes) < 3 or not any(r['pages'] == 1 for r in checked)
                    or not any(r['pages'] > 1 for r in checked)):
                raise ValueError('Promotion requires three source-reviewed statements including single and multiple pages')
        async with self.pool.acquire() as conn, conn.transaction():
            row = await conn.fetchrow('''SELECT recipe FROM statement_recipes WHERE company_id=$1 AND id=$2 FOR UPDATE''', self.company, identifier)
            if not row:
                raise ValueError('Recipe unavailable in this company')
            if recipe_id(decode(row['recipe'])) != identifier:
                raise ValueError('Recipe content does not match its immutable ID')
            await conn.execute('''UPDATE statement_recipes SET status=$3,reviews=$4::jsonb WHERE company_id=$1 AND id=$2''',
                               self.company, identifier, status, json.dumps(reviews))
            await conn.execute('''INSERT INTO statement_recipe_events(company_id,recipe_id,action,reviewer,details)
                VALUES($1,$2,$3,$4,$5::jsonb)''', self.company, identifier, status, reviewer, json.dumps(reviews))
