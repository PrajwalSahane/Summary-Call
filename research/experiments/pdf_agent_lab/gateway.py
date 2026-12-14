"""One trusted model gateway for every paid lab stage, including the baseline."""
import base64
from decimal import Decimal
import json
import os
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import fitz
import httpx

from .budget import BudgetStop
from .common import dumps, money, write_json

MODEL = 'google/gemma-4-31b-it'
PROVIDER = 'coreweave/fp4'
CLAUDE = ('anthropic/claude-sonnet-4.6', 'anthropic')


class Gateway:
    def __init__(self, budget, root, *, model=MODEL, provider=PROVIDER, key=None):
        self.key = key or os.environ.get('PDF_AGENT_LAB_API_KEY')
        if not self.key:
            raise ValueError('PDF_AGENT_LAB_API_KEY_required; application keys are never used')
        from AI import openrouter
        self.send = openrouter.request_json
        self.budget, self.root, self.model, self.provider = budget, Path(root), model, provider
        self.endpoint = None
        self.phase = 'comparison'
        self.owner = 'initialization'
        self.config = SimpleNamespace(OPENROUTER_API_KEY=self.key, OPENROUTER_MODEL=model,
                                      OPENROUTER_REQUEST_TIMEOUT_SECONDS=90, BANK_AI_PROVIDER='openrouter',
                                      GEMINI_MODEL='', BANK_LOCAL_TIMEOUT_SECONDS=60)

    async def capabilities(self):
        async with httpx.AsyncClient(timeout=30, trust_env=False) as client:
            response = await client.get(f'https://openrouter.ai/api/v1/models/{self.model}/endpoints')
            response.raise_for_status()
            data = response.json()['data']
        endpoints = [e for e in data['endpoints'] if e.get('tag') == self.provider and e.get('status') == 0]
        if len(endpoints) != 1 or 'image' not in data['architecture']['input_modalities']:
            raise ValueError('pinned_vision_endpoint_unavailable')
        self.endpoint = endpoints[0]
        if not {'response_format', 'max_tokens'} <= set(self.endpoint['supported_parameters']):
            raise ValueError('endpoint_missing_required_parameters')
        prices = self.endpoint['pricing']
        fees = ('request', 'image', 'internal_reasoning') if (self.model, self.provider) == CLAUDE else ('request', 'image', 'web_search', 'internal_reasoning')
        if any(money(prices.get(k, 0)) != 0 for k in fees):
            raise ValueError('unbounded_endpoint_fee')
        for key in ('prompt', 'completion'):
            ceilings = {'alibaba': Decimal('0.00000234'), 'parasail/fp8': Decimal('0.0000036')}
            ceiling = ceilings.get(self.provider, Decimal('0.000002')) if self.model == 'qwen/qwen3.5-397b-a17b' and key == 'completion' else Decimal('0.000002')
            if (self.model, self.provider) == CLAUDE:
                ceiling = Decimal('0.000003' if key == 'prompt' else '0.000015')
            if key not in prices or not Decimal(0) < money(prices[key]) <= ceiling:
                raise ValueError('missing_or_excessive_price')
        cache_ceiling = Decimal('0.000006') if (self.model, self.provider) == CLAUDE else Decimal('0.000002')
        if any(
                not Decimal(0) <= money(prices.get(k, 0)) <= cache_ceiling
                for k in ('input_cache_read', 'input_cache_write', 'input_cache_write_1h')):
            raise ValueError('missing_or_excessive_price')
        write_json(self.root / 'endpoint.json', data)

    def input_reservation_tokens(self, body):
        context = int(self.endpoint['context_length'])
        if (self.model, self.provider) != CLAUDE:
            return context
        # No optional paid features or prompt-cache writes in this experiment.
        if set(body) - {'messages', 'max_tokens', 'response_format', 'model', 'temperature', 'stream', 'reasoning', 'provider'}:
            raise ValueError('unsupported_claude_request_feature')
        messages, images = [], 0
        for message in body['messages']:
            if set(message) != {'role', 'content'} or message['role'] not in ('system', 'user', 'assistant'):
                raise ValueError('unsupported_claude_message')
            content = message['content']
            if isinstance(content, list):
                compact = []
                for block in content:
                    if set(block) == {'type', 'text'} and block['type'] == 'text' and isinstance(block['text'], str):
                        compact.append(block)
                    elif set(block) == {'type', 'image_url'} and block['type'] == 'image_url':
                        if set(block['image_url']) != {'url'} or not block['image_url']['url'].startswith('data:image/png;base64,'):
                            raise ValueError('unsupported_claude_image')
                        image_bytes = base64.b64decode(block['image_url']['url'].split(',', 1)[1], validate=True)
                        with fitz.open(stream=image_bytes, filetype='png') as image_doc:
                            if len(image_doc) != 1:
                                raise ValueError('unsupported_claude_image')
                        images += 1
                        compact.append({'type': 'image_url', 'image_url': {'url': '[counted separately]'}})
                if len(compact) != len(content):
                    raise ValueError('unsupported_claude_content')
                content = compact
            elif not isinstance(content, str):
                raise ValueError('unsupported_claude_content')
            messages.append({'role': message['role'], 'content': content})
        if not 1 <= len(messages) <= 32 or images > 20:
            raise ValueError('claude_request_count_limit')
        # Twice UTF-8 bytes bounds text tokens; 4096 covers framing and another
        # 4096 per image exceeds Sonnet 4.6's documented 1568 visual-token limit.
        # https://platform.claude.com/docs/en/build-with-claude/vision
        return min(context, 4096 + 2 * len(dumps({'messages': messages, 'response_format': body.get('response_format')}).encode()) + 4096 * images)

    async def request(self, body, *, stage='agent', **kwargs):
        from AI import openrouter
        if self.endpoint is None:
            raise ValueError('capability_check_required')
        body = dict(body)
        body.update(model=self.model, temperature=0, stream=False, reasoning={'enabled': False})
        body['max_tokens'] = min(int(body.get('max_tokens', 4096)), 8192)
        prices = self.endpoint['pricing']
        body['provider'] = {'only': [self.provider], 'allow_fallbacks': False, 'require_parameters': True, 'data_collection': 'deny',
                            'max_price': {'prompt': float(money(prices['prompt']) * 1000000),
                                          'completion': float(money(prices['completion']) * 1000000),
                                          'request': 0, 'image': 0}}
        if len(dumps(body).encode()) > 2 * 1024 * 1024:
            raise ValueError('request_size_limit')
        input_price = money(prices['prompt'])
        input_price = max(input_price, *(money(prices.get(k, 0)) for k in ('input_cache_read', 'input_cache_write', 'input_cache_write_1h')))
        reservation = (Decimal(self.input_reservation_tokens(body)) * input_price
                       + Decimal(body['max_tokens']) * money(prices['completion']))
        identifier = self.budget.reserve(reservation, self.phase, f'{self.owner}:{stage}')
        attempts = kwargs.pop('attempts', [])
        for name in ('max_retries', 'retry_connect', 'before_attempt', 'timeout_seconds'):
            kwargs.pop(name, None)
        kwargs.setdefault('page_numbers', [1])
        data = None
        try:
            with patch.object(openrouter, 'get_settings', return_value=self.config):
                data = await self.send(body, attempts=attempts, max_retries=0,
                                       retry_connect=False, timeout_seconds=90, **kwargs)
            if not self.budget.settle(identifier, data.get('usage')):
                raise BudgetStop('provider_usage_unknown_or_over_reservation')
            return data
        finally:
            # No authorization header is stored. Evidence and model responses stay private.
            write_json(self.root / 'requests' / f'{identifier}.json',
                       {'owner': self.owner, 'stage': stage, 'body': body, 'response': data, 'attempts': attempts})

    async def json(self, messages, *, stage, max_tokens=4096, contract=None):
        response_format = {'type': 'json_object'}
        if contract is not None:
            schema = contract.model_json_schema()
            if (self.model, self.provider) == CLAUDE:
                schema = claude_schema(schema)
            response_format = {'type': 'json_schema', 'json_schema': {
                'name': contract.__name__, 'strict': True, 'schema': schema}}
        response = await self.request({'messages': messages, 'max_tokens': max_tokens,
                                       'response_format': response_format}, stage=stage)
        choice = response['choices'][0]
        if choice.get('finish_reason') != 'stop' or choice['message'].get('refusal'):
            raise ValueError('incomplete_model_response')
        if contract is not None:
            from accounting.statement_guidance import parse_classification
            content = choice['message']['content']
            if self.model in ('qwen/qwen3.6-35b-a3b', 'qwen/qwen3.8-flash'):
                framed = re.fullmatch(r'\s*```(?:json)?[ \t]*\r?\n([\s\S]*?)\r?\n```\s*', content)
                if framed:
                    content = framed[1]
                    with (self.root / 'response-framing.jsonl').open('a') as stream:
                        stream.write(dumps({'response_id': response.get('id'), 'stage': stage,
                                            'normalization': 'removed_single_json_fence'}) + '\n')
            return parse_classification(content, contract)
        return json.loads(choice['message']['content'])

    async def smoke(self):
        self.phase = 'smoke'
        self.owner = 'capability-smoke'
        with fitz.open() as doc:
            page = doc.new_page(width=180, height=70)
            page.insert_text((15, 45), '4729', fontsize=26)
            image = base64.b64encode(page.get_pixmap().tobytes('png')).decode()
        result = await self.json([
            {'role': 'system', 'content': 'Read the four numerical digits in the attached image. Return a JSON object with exactly one key named challenge. Its value must be a string containing the four digits you actually read from the image.'},
            {'role': 'user', 'content': [{'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,' + image}}]}],
            stage='vision-json-smoke', max_tokens=128)
        if result != {'challenge': '4729'}:
            raise ValueError('vision_json_smoke_failed')
        self.phase = 'comparison'
        write_json(self.root / 'smoke.json', {'passed': True, 'model': self.model, 'provider': self.provider})


def claude_schema(schema):
    """Strip unsupported grammar constraints; the complete contract still validates locally.

    https://platform.claude.com/docs/en/build-with-claude/structured-outputs
    """
    if isinstance(schema, list):
        return [claude_schema(value) for value in schema]
    if not isinstance(schema, dict):
        return schema
    unsupported = {'minimum', 'maximum', 'exclusiveMinimum', 'exclusiveMaximum',
                   'multipleOf', 'minLength', 'maxLength', 'maxItems'}
    limits = {key: value for key, value in schema.items()
              if key in unsupported or key == 'minItems' and value not in (0, 1)}
    result = {key: claude_schema(value) for key, value in schema.items() if key not in limits}
    if limits:
        result['description'] = (schema.get('description', '') + ' Locally enforced constraints: ' + dumps(limits)).strip()
    return result
