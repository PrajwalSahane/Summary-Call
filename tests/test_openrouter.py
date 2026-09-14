"""Mocked provider boundaries only. Live, synthetic trials are a separate CLI."""
from decimal import Decimal
import itertools
import json
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import fitz
import httpx
import pytest

from AI import openrouter, ChatModeGemini
from AI.prompts import bank_context
from settings import get_settings
from structured_outputs.structured_output import BankStatement, BalanceSummary


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setenv('OPENROUTER_API_KEY', 'synthetic-secret-do-not-log')
    monkeypatch.setenv('OPENROUTER_MODEL', 'google/gemma-4-31b-it')
    with fitz.open() as document:
        document.new_page(width=300, height=600).insert_text((10, 30), 'SYNTHETIC ONLY')
        return document.tobytes()


def completion():
    return {'choices': [{'finish_reason': 'stop', 'message': {'content': '''{"account_number":null,
        "account_holder":null,"bank_name":null,"transactions":[{"page_number":1,"date":"01/04/2026",
        "description":"Synthetic","amount":900719925474099.11,"direction":"Withdrawal",
        "voucher_type":"Payment","balance":0.01}]}'''}}],
        'usage': {'prompt_tokens': 100, 'completion_tokens': 30, 'completion_tokens_details': {'reasoning_tokens': 5}}}


def test_bounded_vision_request_retains_shared_prompts_and_strict_financial_policy(configured):
    tail = {'amount': Decimal('900719925474099.11')}
    body = openrouter.request_payload([configured], ['Synthetic markdown'], [2],
                                     prev_tail_transaction=tail, account_holder_hint='Synthetic holder')
    assert body['provider']['require_parameters'] is True
    assert body['provider']['allow_fallbacks'] is False
    assert body['provider']['data_collection'] == 'deny'
    assert body['provider']['sort'] == 'throughput'
    assert 'max_tokens' not in body and 'max_completion_tokens' not in body
    assert body['reasoning'] == {'enabled': False}
    assert body['model'] == 'google/gemma-4-31b-it'
    text = json.dumps(body)
    assert 'synthetic-secret' not in text and '900719925474099.11' in text
    assert '900719925474099.11' in '\n'.join(bank_context([2], tail, 'Synthetic holder'))
    image = next(part['image_url']['url'] for part in body['messages'][1]['content'] if part['type'] == 'image_url')
    import base64
    pixmap = fitz.Pixmap(base64.b64decode(image.split(',', 1)[1]))
    assert max(pixmap.width, pixmap.height) <= 1801
    schema = body['response_format']['json_schema']['schema']
    for value in (schema, schema['$defs']['Transaction']):
        assert value['additionalProperties'] is False
        assert set(value['required']) == set(value['properties'])
    assert 'synthetic-secret-do-not-log' not in repr(get_settings())


def test_page_mismatch_fails_before_a_model_request(configured):
    with pytest.raises(ValueError, match='matching'):
        openrouter.request_payload([configured], [], [1])
    with pytest.raises(ValueError, match='positive'):
        openrouter.request_payload([configured], [''], [0])


@pytest.mark.parametrize('summary', [False, True])
def test_free_gemma_uses_json_mode_with_shared_schema_and_zero_prices(configured, monkeypatch, summary):
    monkeypatch.setenv('OPENROUTER_MODEL', openrouter.FREE_GEMMA_MODEL)
    body = openrouter.request_payload([configured], ['Synthetic markdown'], [1], summary=summary)
    assert body['model'] == openrouter.FREE_GEMMA_MODEL
    assert body['response_format'] == {'type': 'json_object'}
    assert body['provider']['max_price'] == dict(prompt=0, completion=0, request=0, image=0)
    assert body['provider']['data_collection'] == 'deny'
    assert body['provider']['allow_fallbacks'] is False
    assert body['provider']['require_parameters'] is True
    schema = openrouter.strict_schema(BalanceSummary if summary else BankStatement)
    assert json.dumps(schema) in body['messages'][0]['content']


def test_exact_money_and_token_counts(configured):
    result, usage = openrouter.parse_response(completion())
    assert result['transactions'][0]['amount'] == Decimal('900719925474099.11')
    assert result['transactions'][0]['balance'] == Decimal('0.01')
    assert usage == dict(prompt=100, output=25, thinking=5)


@pytest.mark.parametrize('kind', ['length', 'refusal', 'error', 'missing', 'missing_transactions', 'invalid_money', 'not_json'])
def test_failed_or_partial_response_cannot_be_committed(kind):
    data = completion()
    if kind == 'length':
        data['choices'][0]['finish_reason'] = 'length'
    elif kind == 'refusal':
        data['choices'][0]['message']['refusal'] = 'synthetic-sensitive-value'
    elif kind == 'error':
        data['error'] = {'message': 'synthetic-sensitive-value'}
    elif kind == 'missing':
        data = {}
    elif kind == 'missing_transactions':
        data['choices'][0]['message']['content'] = '{}'
    elif kind == 'invalid_money':
        data['choices'][0]['message']['content'] = data['choices'][0]['message']['content'].replace('900719925474099.11', 'NaN')
    else:
        data['choices'][0]['message']['content'] = 'synthetic-sensitive-value'
    with pytest.raises(openrouter.OpenRouterError) as error:
        openrouter.parse_response(data)
    assert 'synthetic-sensitive-value' not in str(error.value)


@pytest.fixture
def transport(monkeypatch):
    original = httpx.AsyncClient
    requests = []

    def install(handler):
        def handle(request):
            requests.append(request)
            assert request.url == openrouter.ENDPOINT
            assert request.headers['Authorization'] == 'Bearer synthetic-secret-do-not-log'
            return handler(request)
        monkeypatch.setattr(openrouter.httpx, 'AsyncClient', lambda **kwargs: original(transport=httpx.MockTransport(handle), **kwargs))
        return requests
    return install


@pytest.mark.parametrize('model', ['google/gemma-4-31b-it', openrouter.FREE_GEMMA_MODEL])
@pytest.mark.parametrize('status', [429, 503])
async def test_transient_rejection_has_at_most_three_retries(configured, transport, monkeypatch, model, status):
    monkeypatch.setenv('OPENROUTER_MODEL', model)
    requests = transport(lambda _: httpx.Response(status, headers={'retry-after': '25'}, text='synthetic-sensitive-value'))
    sleep = AsyncMock()
    monkeypatch.setattr(openrouter.asyncio, 'sleep', sleep)
    with pytest.raises(openrouter.OpenRouterError) as error:
        await openrouter.generate_response([configured], [''], [1])
    assert len(requests) == 4 and sleep.await_count == 3
    assert [call.args[0] for call in sleep.await_args_list] == [25, 25, 25]
    assert error.value.status == status and 'synthetic-sensitive-value' not in str(error.value)


@pytest.mark.parametrize('header', ['9999', 'Wed, 01 Jan 2099 00:00:00 GMT'])
async def test_long_throttle_is_not_retried_before_provider_allows(configured, transport, monkeypatch, header):
    requests = transport(lambda _: httpx.Response(429, headers={'retry-after': header}))
    sleep = AsyncMock()
    monkeypatch.setattr(openrouter.asyncio, 'sleep', sleep)
    with pytest.raises(openrouter.OpenRouterError) as error:
        await openrouter.generate_response([configured], [''], [1])
    assert len(requests) == 1 and error.value.status == 429
    sleep.assert_not_called()


async def test_free_request_can_recover_on_third_retry_with_backoff(configured, transport, monkeypatch, caplog):
    monkeypatch.setenv('OPENROUTER_MODEL', openrouter.FREE_GEMMA_MODEL)
    responses = iter([httpx.Response(429, text='synthetic-sensitive-value'), httpx.Response(503),
                      httpx.Response(429), httpx.Response(200, json=completion())])
    requests = transport(lambda _: next(responses))
    sleep = AsyncMock()
    monkeypatch.setattr(openrouter.asyncio, 'sleep', sleep)
    result, _ = await openrouter.generate_response([configured], [''], [1])
    assert len(requests) == 4
    assert result['transactions'][0]['amount'] == Decimal('900719925474099.11')
    assert [call.args[0] for call in sleep.await_args_list] == [5, 10, 20]
    assert 'retry=3 max_retries=3' in caplog.text
    assert 'synthetic-sensitive-value' not in caplog.text


@pytest.mark.parametrize('status', [400, 401, 402, 403, 404, 500, 502, 504])
async def test_other_provider_failures_are_not_retried_or_exposed(configured, transport, status):
    requests = transport(lambda _: httpx.Response(status, text='synthetic-sensitive-value'))
    with pytest.raises(openrouter.OpenRouterError) as error:
        await openrouter.generate_response([configured], [''], [1])
    assert len(requests) == 1 and error.value.status == status
    assert 'synthetic-sensitive-value' not in str(error.value)


@pytest.mark.parametrize('failure,kind', [
    (httpx.ConnectTimeout, 'connect_timeout'), (httpx.ReadTimeout, 'read_timeout'),
    (httpx.WriteTimeout, 'write_timeout'), (httpx.PoolTimeout, 'pool_timeout'),
    (httpx.ConnectError, 'transport_error'), (httpx.ReadError, 'transport_error'),
    (httpx.RemoteProtocolError, 'transport_error'),
])
async def test_transport_failures_retry_only_connection_establishment(configured, transport, monkeypatch, failure, kind):
    sleep = AsyncMock()
    monkeypatch.setattr(openrouter.asyncio, 'sleep', sleep)
    def fail(request):
        raise failure('synthetic-sensitive-value', request=request)
    requests = transport(fail)
    with pytest.raises(openrouter.OpenRouterTransportError, match='uncertain') as error:
        await openrouter.generate_response([configured], [''], [1])
    retryable = failure in (httpx.ConnectError, httpx.ConnectTimeout)
    assert len(requests) == (4 if retryable else 1)
    assert [call.args[0] for call in sleep.await_args_list] == ([5, 10, 20] if retryable else [])
    assert error.value.kind == kind
    assert error.value.transport_error == failure.__name__
    assert error.value.page_start == error.value.page_end == error.value.page_count == 1
    assert error.value.phase == 'transactions' and error.value.elapsed_ms >= 0
    assert 'synthetic-sensitive-value' not in str(error.value)


async def test_connect_failure_can_recover_without_repeating_an_accepted_request(configured, transport, monkeypatch):
    calls = 0

    def response(request):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ConnectError('private-connection-details', request=request)
        return httpx.Response(200, json=completion())

    sleep = AsyncMock()
    monkeypatch.setattr(openrouter.asyncio, 'sleep', sleep)
    requests = transport(response)
    result, _ = await openrouter.generate_response([configured], [''], [1])
    assert len(requests) == 2 and len(result['transactions']) == 1
    sleep.assert_awaited_once_with(5)


async def test_connect_and_http_rejections_share_one_retry_budget(configured, transport, monkeypatch):
    calls = 0

    def response(request):
        nonlocal calls
        calls += 1
        if calls % 2:
            raise httpx.ConnectTimeout('private-connection-details', request=request)
        return httpx.Response(503)

    monkeypatch.setattr(openrouter.asyncio, 'sleep', AsyncMock())
    requests = transport(response)
    with pytest.raises(openrouter.OpenRouterError) as error:
        await openrouter.generate_response([configured], [''], [1])
    assert len(requests) == 4 and error.value.status == 503


@pytest.mark.parametrize('seconds', [90, 600])
async def test_openrouter_uses_configured_timeout_for_http_and_complete_request(configured, transport, monkeypatch, seconds):
    monkeypatch.setenv('OPENROUTER_REQUEST_TIMEOUT_SECONDS', str(seconds))
    original_timeout = openrouter.asyncio.timeout
    deadlines = []

    def deadline(value):
        deadlines.append(value)
        return original_timeout(value)

    monkeypatch.setattr(openrouter.asyncio, 'timeout', deadline)
    requests = transport(lambda _: httpx.Response(200, json=completion()))
    await openrouter.generate_response([configured], [''], [1])
    assert deadlines == [seconds]
    assert requests[0].extensions['timeout'] == {
        'connect': 30, 'read': seconds, 'write': seconds, 'pool': seconds,
    }


@pytest.mark.parametrize('summary', [False, True])
async def test_request_deadline_cancels_slow_transport_without_retry(configured, transport, monkeypatch, summary):
    monkeypatch.setenv('OPENROUTER_REQUEST_TIMEOUT_SECONDS', '600')
    original_timeout = openrouter.asyncio.timeout
    cancelled = []

    def fast_deadline(seconds):
        assert seconds == 600
        return original_timeout(0.01)

    async def wait_forever(request):
        try:
            await openrouter.asyncio.Event().wait()
        finally:
            cancelled.append(True)

    monkeypatch.setattr(openrouter.asyncio, 'timeout', fast_deadline)
    requests = transport(wait_forever)
    generate = openrouter.generate_summary if summary else openrouter.generate_response
    with pytest.raises(openrouter.OpenRouterTransportError) as error:
        await generate([configured], [''], [5])
    assert cancelled == [True] and len(requests) == 1
    assert error.value.kind == 'request_timeout'
    assert error.value.phase == ('summary' if summary else 'transactions')
    assert error.value.timeout_seconds == 600


@pytest.mark.parametrize('model', ['google/gemma-4-31b-it', openrouter.FREE_GEMMA_MODEL])
async def test_successful_transport_and_summary(configured, transport, monkeypatch, model):
    monkeypatch.setenv('OPENROUTER_MODEL', model)
    # A stale deployment override must not restore the removed request cap.
    monkeypatch.setenv('OPENROUTER_MAX_OUTPUT_TOKENS', '256')
    requests = transport(lambda _: httpx.Response(200, json=completion()))
    result, _ = await openrouter.generate_response([configured], [''], [1])
    assert result['transactions'][0]['amount'] == Decimal('900719925474099.11')
    transport(lambda _: httpx.Response(200, json={'choices': [{'finish_reason': 'stop', 'message': {
        'content': '{"opening_balance":10000.01,"closing_balance":9000.00}'}}]}))
    result, _ = await openrouter.generate_summary([configured], [''], [1])
    assert result['opening_balance'] == Decimal('10000.01')
    assert len(requests) == 2
    for request in requests:
        body = json.loads(request.content)
        assert 'max_tokens' not in body and 'max_completion_tokens' not in body


async def test_gemini_backup_keeps_native_pdf_and_decimal_context(configured, monkeypatch):
    response = SimpleNamespace(text=completion()['choices'][0]['message']['content'], usage_metadata=None)
    generate = Mock(return_value=response)
    monkeypatch.setattr(ChatModeGemini, 'get_client', lambda: SimpleNamespace(models=SimpleNamespace(generate_content=generate)))
    await ChatModeGemini.generate_response([configured], ['Synthetic markdown'], [2],
                                         prev_tail_transaction={'amount': Decimal('1.01')}, account_holder_hint='Synthetic holder')
    args = generate.call_args.kwargs
    assert args['config'].response_schema == BankStatement
    assert args['contents'][:2] == bank_context([2], {'amount': Decimal('1.01')}, 'Synthetic holder')
    assert any(getattr(item, 'inline_data', None) and item.inline_data.mime_type == 'application/pdf' for item in args['contents'])


def test_openrouter_progress_is_visible_on_stderr_without_duplicate_handlers(monkeypatch, capsys):
    monkeypatch.setattr(openrouter.logger, 'handlers', [])
    monkeypatch.setattr(openrouter.logger, 'propagate', False)
    monkeypatch.setattr(openrouter.logger, 'level', logging.WARNING)
    openrouter.configure_logging()
    openrouter.configure_logging()
    assert len(openrouter.logger.handlers) == 1
    openrouter.logger.info('synthetic-openrouter-progress')
    assert capsys.readouterr().err.count('synthetic-openrouter-progress') == 1
    openrouter.logger.handlers[0].close()


async def test_progress_logs_header_wait_and_complete_without_statement_content(configured, transport, monkeypatch, caplog):
    class ResponseStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b' \n'
            yield json.dumps(dict(completion(), id='gen-synthetic', provider='DeepInfra')).encode()

    times = itertools.count(0, 10)
    monkeypatch.setattr(openrouter, 'time', SimpleNamespace(monotonic=lambda: next(times)))
    transport(lambda _: httpx.Response(200, headers={'x-generation-id': 'gen-synthetic'}, stream=ResponseStream()))
    with caplog.at_level(logging.INFO, logger=openrouter.__name__):
        result, _ = await openrouter.generate_response([configured], ['private-financial-input'], [1])
    assert result['transactions']
    for event in ('openrouter_request_start', 'openrouter_response_headers', 'openrouter_waiting', 'openrouter_complete'):
        assert event in caplog.text
    assert 'generation=gen-synthetic' in caplog.text and 'provider=DeepInfra' in caplog.text
    assert 'transactions=1' in caplog.text
    assert 'output_token_limit=provider_default' in caplog.text
    assert all(value not in caplog.text for value in ('private-financial-input', 'synthetic-secret', '900719925474099'))


async def test_dropped_response_is_closed_logged_and_not_retried(configured, transport, caplog):
    closed = []

    class BrokenResponse(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b' '
            raise httpx.ReadError('private-financial-input')

        async def aclose(self):
            closed.append(True)

    requests = transport(lambda _: httpx.Response(200, headers={'x-generation-id': 'gen-dropped'}, stream=BrokenResponse()))
    with pytest.raises(openrouter.OpenRouterTransportError):
        await openrouter.generate_response([configured], [''], [1])
    assert len(requests) == 1 and closed == [True]
    assert 'openrouter_request_failed' in caplog.text and 'generation=gen-dropped' in caplog.text
    assert 'transport_error=ReadError' in caplog.text and 'private-financial-input' not in caplog.text


async def test_provider_error_in_http_200_is_reported_without_resubmission(configured, transport, caplog):
    requests = transport(lambda _: httpx.Response(200, json={'error': {'code': 503, 'message': 'private-financial-input'}}))
    with pytest.raises(openrouter.OpenRouterError) as error:
        await openrouter.generate_response([configured], [''], [1])
    assert error.value.status == 503 and len(requests) == 1
    assert 'openrouter_provider_error' in caplog.text and 'provider_status=503' in caplog.text
    assert 'private-financial-input' not in caplog.text + str(error.value)


async def test_oversized_provider_response_fails_before_parsing(configured, transport):
    transport(lambda _: httpx.Response(200, content=b'x' * (2 * 1024 * 1024 + 1)))
    with pytest.raises(openrouter.OpenRouterError, match='size limit'):
        await openrouter.generate_response([configured], [''], [1])
