"""Immutable lab parsers and a database-free adapter for the current recipe arm."""
from contextlib import asynccontextmanager
from pathlib import Path
import re

from accounting.statement_fields import parse_date, parse_money
from accounting.statement_recipes import bind_recipe, recipe_id

from .common import digest, read_json, write_json


def page_profile(pdf, page):
    words = pdf.words(page)
    dim = pdf.dimensions(page)
    money_words = [w for w in words if re.fullmatch(r'[-+()\d,]+\.\d{2}(?:[DC]R)?', w['text'], re.I)
                   and parse_money(w['text']) is not None]
    date_words = [w for w in words if parse_date(w['text']) and any(
        abs(w['bbox'][1] - amount['bbox'][1]) < 6 for amount in money_words)]
    body_start = min((w['bbox'][1] for w in date_words), default=dim['height'])
    headers = sorted({w['text'].casefold().strip('.:') for w in words if w['bbox'][1] < body_start
                      and re.fullmatch(r'date|particulars|description|narration|debit|credit|withdrawal|'
                                       r'deposit|balance|amount|cheque|reference|transaction', w['text'], re.I)})
    dates = sorted({round(w['bbox'][0] / dim['width'] * 40) for w in date_words})
    financial_headers = [w for w in words if w['bbox'][1] < body_start and re.fullmatch(
        r'debit|credit|withdrawal|deposit|balance|amount', w['text'], re.I)]
    body_money = [w for w in money_words if any(abs(w['bbox'][1] - d['bbox'][1]) < 6 for d in date_words)]
    amounts = sorted({round(w['bbox'][0] / dim['width'] * 40) for w in financial_headers}) if financial_headers else sorted(
        {round(w['bbox'][2] / dim['width'] * 40) for w in body_money})
    left_amounts = amounts if financial_headers else sorted({round(w['bbox'][0] / dim['width'] * 40) for w in body_money})
    return {'width': round(dim['width']), 'height': round(dim['height']), 'rotation': dim['rotation'],
            'fonts': sorted({re.sub(r'^[A-Z]{6}\+', '', font[3]) for font in pdf.page(page).get_fonts()}),
            'headers': headers, 'date_columns': dates, 'amount_columns': amounts, 'amount_left_columns': left_amounts}


def compatible_profile(current, saved):
    if any(current[key] != saved[key] for key in ('width', 'height', 'rotation', 'fonts', 'headers', 'date_columns')):
        return False
    # Numeric text can be left- or right-aligned. Value length must not create a new format.
    return any(len(current.get(key, [])) == len(saved.get(key, []))
               and all(abs(a - b) <= 1 for a, b in zip(current.get(key, []), saved.get(key, [])))
               for key in ('amount_columns', 'amount_left_columns'))


class Registry:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)

    def save(self, code, documents, *, family, source_hashes, source_groups=None):
        if not code or not documents:
            raise ValueError('empty_parser')
        profiles = {digest(page_profile(pdf, number)): page_profile(pdf, number)
                    for pdf in documents for number in range(1, len(pdf.doc) + 1)}
        value = {'version': 1, 'code': code, 'family': family, 'profiles': profiles,
                 'learning_sources': sorted(source_hashes), 'learning_groups': sorted(source_groups or source_hashes), 'status': 'candidate'}
        identifier = digest({k: v for k, v in value.items() if k != 'status'})
        value['id'] = identifier
        path = self.root / f'{identifier}.json'
        if not path.exists():
            write_json(path, value)
        return identifier

    def freeze(self, identifier, *, development_passes, development_groups=None):
        path = self.root / f'{identifier}.json'
        value = self.load(identifier)
        if not development_passes:
            raise ValueError('development_validation_required')
        if value['status'] == 'frozen':
            raise ValueError('already_frozen')
        value.update(status='frozen', development_passes=sorted(development_passes),
                     development_groups=sorted(development_groups or development_passes))
        write_json(path, value)

    def load(self, identifier):
        if not re.fullmatch(r'[a-f0-9]{64}', identifier):
            raise ValueError('invalid_parser_id')
        value = read_json(self.root / f'{identifier}.json')
        immutable = {k: v for k, v in value.items() if k not in ('id', 'status', 'development_passes', 'development_groups')}
        if digest(immutable) != identifier:
            raise ValueError('parser_artifact_modified')
        return value

    def match(self, pdf, *, family=None):
        profiles = [page_profile(pdf, number) for number in range(1, len(pdf.doc) + 1)]
        matches = []
        for path in sorted(self.root.glob('*.json')):
            value = self.load(path.stem)
            if value['status'] != 'frozen' or family is not None and value['family'] != family:
                continue
            if all(any(compatible_profile(p, saved) for saved in value['profiles'].values()) for p in profiles):
                matches.append(value)
        if len(matches) > 1:
            raise ValueError('ambiguous_parser_match')
        return matches[0] if matches else None


class RecipeStore:
    """Same find/save/call boundary as production, persisted only inside this run."""
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.run_id = None

    async def find(self, evidence):
        for path in sorted(self.root.glob('recipe-*.json')):
            saved = read_json(path)
            try:
                bind_recipe(evidence, saved['recipe'])
                return saved
            except ValueError:
                continue
        return None

    async def save(self, recipe):
        value = {'id': recipe_id(recipe), 'recipe': recipe, 'status': 'candidate'}
        write_json(self.root / f'recipe-{value["id"]}.json', value)
        return value

    @asynccontextmanager
    async def learning(self, evidence):
        yield

    async def call(self, source_hash, stage, generate, record):
        path = self.root / f'call-{digest([source_hash, stage])}.json'
        if path.exists():
            value = read_json(path)
            if value['state'] != 'complete':
                raise ValueError('previous_provider_attempt_unresolved')
            record['cached'] = True
            return value['response']
        write_json(path, {'state': 'started'})
        response = await generate()
        write_json(path, {'state': 'complete', 'response': response})
        return response
