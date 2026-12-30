import json
import logging
import traceback
from datetime import date
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import pytest
import requests
from requests.auth import HTTPBasicAuth

from pyail import (
    AILAuthenticationError, AILBadRequestError, AILConnectionError, AILInvalidURL, AILNotFoundError,
    AILPermissionError, AILRateLimitError, AILServerError, AILSSLError,
    AILTimeoutError, NoKey, NoURL, PyAIL, PyAILError, PyAILInvalidFormat, PyAILUnexpectedResponse,
)
from pyail.chat import parse_chat_page

URL = 'https://ail.example.org/ail'
KEY = 'private-api-key'
PONG = {'status': 'pong'}
INVESTIGATION = UUID('92de1b90-cc2e-40d1-942e-fd490ab24888')


def response(status=200, body=PONG, **headers):
    result = requests.Response()
    result.status_code = status
    result._content = body if isinstance(body, bytes) else json.dumps(body).encode()
    result._content_consumed = True
    result.headers.update(headers)
    return result


@pytest.fixture
def send():
    # Keep Requests' real preparation, headers, auth and environment handling.
    with patch.object(requests.Session, 'send', autospec=True) as mocked:
        mocked.return_value = response()
        yield mocked


@pytest.fixture
def close():
    with patch.object(requests.Session, 'close', autospec=True) as mocked:
        yield mocked


@pytest.mark.parametrize('url', [None, '', '  '])
def test_missing_url(send, url):
    with pytest.raises(NoURL):
        PyAIL(url, KEY)
    send.assert_not_called()


@pytest.mark.parametrize('url', [
    123, 'ail.example.org', 'ftp://ail.example.org', 'https://', 'https://:443',
    'https://[::1', 'https://ail.example.org:99999', 'https://ail.example.org:bad',
    'https://user:password@ail.example.org', URL + '?key=secret', URL + '#secret',
    URL + '\n', URL + '/a b', URL + '\\invalid',
])
def test_bad_url_rejected_before_network(send, url):
    with pytest.raises(AILInvalidURL) as failure:
        PyAIL(url, KEY)
    assert 'password' not in str(failure.value)
    assert 'secret' not in str(failure.value)
    send.assert_not_called()


@pytest.mark.parametrize('key', [None, '', '   '])
def test_missing_key(send, key):
    with pytest.raises(NoKey):
        PyAIL(URL, key)
    send.assert_not_called()


@pytest.mark.parametrize('key', [123, b'api-key', 'invalid key', 'secret\r\nX: value', 'key\x00', 'clé'])
def test_bad_key_rejected_before_network(send, key):
    with pytest.raises(AILAuthenticationError) as failure:
        PyAIL(URL, key)
    assert str(key) not in str(failure.value)
    send.assert_not_called()


@pytest.mark.parametrize(('status', 'error'), [
    (400, AILAuthenticationError), (401, AILAuthenticationError), (403, AILPermissionError),
    (404, AILNotFoundError), (429, AILRateLimitError), (500, AILServerError), (503, AILServerError),
])
def test_ping_http_error_closes_session(send, close, status, error):
    send.return_value = response(status, {'status': 'error', 'reason': KEY})
    with pytest.raises(error) as failure:
        PyAIL(URL, KEY)
    assert isinstance(failure.value, AILServerError)
    assert isinstance(failure.value, PyAILError)
    assert failure.value.status_code == status
    assert failure.value.message == str(failure.value)
    assert KEY not in failure.value.message
    send.assert_called_once()
    close.assert_called_once_with(send.call_args.args[0])


@pytest.mark.parametrize(('status', 'body'), [
    (200, {'status': 'error'}), (200, {'status': 'pong', 'errors': [KEY]}),
    (200, {'response': PONG}), (200, {}), (200, []), (200, 'pong'), (200, None),
    (200, b'<html>login</html>'), (200, b''), (204, b''), (202, PONG), (302, PONG),
])
def test_only_genuine_ping_succeeds(send, close, status, body):
    send.return_value = response(status, body)
    with pytest.raises(PyAILUnexpectedResponse) as failure:
        PyAIL(URL, KEY)
    assert failure.value.status_code == status
    close.assert_called_once_with(send.call_args.args[0])


@pytest.mark.parametrize(('failure', 'error'), [
    (requests.ConnectTimeout, AILTimeoutError),
    (requests.ReadTimeout, AILTimeoutError),
    (requests.exceptions.SSLError, AILSSLError),
    (requests.ConnectionError, AILConnectionError),
    (requests.exceptions.ProxyError, AILConnectionError),
    (requests.exceptions.InvalidURL, AILInvalidURL),
    (requests.TooManyRedirects, PyAILUnexpectedResponse),
    (OSError, AILSSLError),
])
def test_transport_errors_during_and_after_init(send, close, failure, error):
    send.side_effect = [failure(KEY), response(), failure(KEY)]
    with pytest.raises(error) as initial:
        PyAIL(URL, KEY)
    assert KEY not in ''.join(traceback.format_exception(initial.value))
    close.assert_called_once_with(send.call_args.args[0])
    with PyAIL(URL, KEY) as ail:
        with pytest.raises(error) as later:
            ail.get_version()
        assert KEY not in ''.join(traceback.format_exception(later.value))
        assert later.value.status_code is None
        if error in (AILSSLError, AILTimeoutError):
            assert isinstance(later.value, AILConnectionError)
    assert send.call_count == 3
    assert close.call_count == 2


def test_reuses_session_and_closes_once(send, close):
    send.side_effect = [response(), response(body={'response': {'version': 1}}), response(body=[])]
    ail = PyAIL(URL + '///', KEY, tool='example')
    assert ail.get_version() == {'version': 1}
    assert ail.get_chat_instances() == []
    session = send.call_args_list[0].args[0]
    for call, endpoint in zip(send.call_args_list, ('ping', 'version', 'chat/instances'), strict=True):
        assert call.args[0] is session
        request = call.args[1]
        assert request.url.split('?')[0] == f'{URL}/api/v1/{endpoint}'
        assert request.method == 'GET'
        assert request.headers['Authorization'] == KEY
        assert 'X-AIL-AUTH' not in request.headers
        assert request.headers['User-Agent'].endswith(' - example')
        assert call.kwargs['timeout'] == (5, 30)
        assert call.kwargs['allow_redirects'] is False
    close.assert_not_called()
    ail.close()
    ail.close()
    close.assert_called_once_with(session)
    with pytest.raises(PyAILError, match='closed'):
        ail.ping()
    assert send.call_count == 3


def test_context_manager_propagates_errors(send, close):
    ail = PyAIL(URL, KEY)
    with pytest.raises(RuntimeError, match='application error'):
        with ail as client:
            assert client is ail
            raise RuntimeError('application error')
    close.assert_called_once_with(send.call_args.args[0])


def test_clients_are_independent(send):
    with PyAIL(URL, KEY) as first, PyAIL(URL, 'other-key') as second:
        assert first.proxies is not second.proxies
        assert send.call_args_list[0].args[0] is not send.call_args_list[1].args[0]
        assert send.call_args_list[1].args[1].headers['Authorization'] == 'other-key'
        first.ping()
        assert send.call_args.args[1].headers['Authorization'] == KEY


def test_request_timing_follows_logging_level(send, caplog):
    with patch('pyail.api.time') as clock, caplog.at_level(logging.WARNING, logger='pyail'):
        with PyAIL(URL, KEY) as ail:
            clock.monotonic.assert_not_called()
            clock.monotonic.side_effect = [0.0, 0.125]
            with caplog.at_level(logging.DEBUG, logger='pyail'):
                ail.get_version()
            assert 'GET HTTP 200 in 0.125 s' in caplog.text


def test_debug_does_not_change_other_clients(send, caplog):
    with caplog.at_level(logging.WARNING, logger='pyail'):
        caplog.handler.setLevel(logging.DEBUG)
        with PyAIL(URL, KEY, debug=True), PyAIL(URL, 'other-key'):
            assert caplog.text.count('GET HTTP 200') == 1


def test_netrc_does_not_override_api_key(send):
    with patch('requests.sessions.get_netrc_auth', return_value=('user', 'password')):
        with PyAIL(URL, KEY):
            assert send.call_args.args[1].headers['Authorization'] == KEY


@pytest.mark.parametrize('timeout', [None, 10, (2, 60)])
def test_reverse_proxy_and_connection_settings(send, timeout):
    proxy = {'https': 'http://proxy.example.org'}
    auth = HTTPBasicAuth('proxy', 'password')
    cert = ('/client.crt', '/client.key')
    with PyAIL(URL, KEY, ssl='/ca.pem', proxies=proxy, cert=cert, auth=auth, api_version='v2',
               timeout=timeout, allow_redirects=True) as ail:
        ail.get_chats('instance', languages=['en', 'fr'], page=3)
    assert proxy == {'https': 'http://proxy.example.org'}
    for call in send.call_args_list:
        request = call.args[1]
        assert request.headers['X-AIL-AUTH'] == KEY
        assert request.headers['Authorization'].startswith('Basic ')
        assert request.url.startswith(f'{URL}/api/v2/')
        assert call.kwargs['verify'] == '/ca.pem'
        assert call.kwargs['cert'] == cert
        assert call.kwargs['proxies']['https'] == proxy['https']
        assert call.kwargs['timeout'] == timeout
        assert call.kwargs['allow_redirects'] is True
    assert parse_qs(urlsplit(request.url).query) == {'page': ['3'], 'page_size': ['50'], 'languages': ['en', 'fr']}


def test_explicit_insecure_tls_does_not_disable_warnings(send):
    with patch('requests.packages.urllib3.disable_warnings') as disable_warnings:
        with PyAIL(URL, KEY, ssl=False):
            assert send.call_args.kwargs['verify'] is False
        disable_warnings.assert_not_called()


@pytest.mark.parametrize(('fields', 'expected'), [
    ({'gid': 'domain::example.org'}, {'gid': ['domain::example.org']}),
    ({'gid': 'item::dir/test:1?a=b&c+#'}, {'gid': ['item::dir/test:1?a=b&c+#']}),
    ({'object_type': 'domain', 'object_id': 'example.org'}, {'type': ['domain'], 'id': ['example.org']}),
    ({'object_type': 'chat', 'object_id': '42', 'subtype': 'instance'},
     {'type': ['chat'], 'id': ['42'], 'subtype': ['instance']}),
])
def test_get_object(send, fields, expected):
    payload = {'tags': ['sample'], 'content': 'text', 'parent_meta': {'id': 'parent'}}
    send.side_effect = [response(), response(body=payload)]
    with PyAIL(URL, KEY) as ail:
        assert ail.get_object(**fields) == payload
    request = send.call_args.args[1]
    assert request.method == 'GET'
    assert request.url.split('?')[0] == f'{URL}/api/v1/object'
    assert parse_qs(urlsplit(request.url).query, keep_blank_values=True) == expected


@pytest.mark.parametrize('identifier', [INVESTIGATION, str(INVESTIGATION), INVESTIGATION.hex.upper()])
def test_get_investigation(send, identifier):
    payload = {'uuid': INVESTIGATION.hex, 'objects': [{'type': 'domain', 'id': 'example.org'}]}
    send.side_effect = [response(), response(body=payload)]
    with PyAIL(URL, KEY) as ail:
        assert ail.get_investigation(identifier) == payload
    request = send.call_args.args[1]
    assert request.method == 'GET'
    assert request.url == f'{URL}/api/v1/investigation/{INVESTIGATION.hex}'


@pytest.mark.parametrize('domain_type', [None, 'web', 'onion', 'i2p'])
def test_get_crawler_stats(send, domain_type):
    networks = [domain_type] if domain_type else ['web', 'onion', 'i2p']
    payload = {network: {'queue': 1, 'up': 2, 'down': 3, 'crawled': 5} for network in networks}
    send.side_effect = [response(), response(body=payload)]
    with PyAIL(URL, KEY) as ail:
        assert ail.get_crawler_stats(domain_type=domain_type) == payload
    request = send.call_args.args[1]
    assert request.method == 'GET'
    query = f'?domain_type={domain_type}' if domain_type else ''
    assert request.url == f'{URL}/api/v1/crawler/stats{query}'


@pytest.mark.parametrize(('method', 'params'), [
    ('get_object', {}),
    ('get_object', {'gid': 'domain::example.org', 'subtype': 'extra'}),
    ('get_object', {'gid': 'domain:missing'}),
    ('get_object', {'gid': '::example.org'}),
    ('get_object', {'gid': 'domain::'}),
    ('get_object', {'gid': 42}),
    ('get_object', {'object_type': 'domain'}),
    ('get_object', {'object_id': 'example.org'}),
    ('get_object', {'object_type': 'domain', 'object_id': '  '}),
    ('get_object', {'object_type': 'chat', 'object_id': '42', 'subtype': ['a', 'b']}),
    ('get_investigation', {'investigation_uuid': '../version'}),
    ('get_investigation', {'investigation_uuid': None}),
    ('get_crawler_stats', {'domain_type': 'invalid'}),
])
def test_invalid_lookup_skips_request(send, method, params):
    with PyAIL(URL, KEY) as ail:
        with pytest.raises(PyAILInvalidFormat):
            getattr(ail, method)(**params)
    send.assert_called_once()  # Initial ping only.


@pytest.mark.parametrize(('method', 'params', 'status', 'error'), [
    ('get_object', {'gid': 'domain::example.org'}, 404, AILNotFoundError),
    ('get_investigation', {'investigation_uuid': INVESTIGATION}, 403, AILPermissionError),
    ('get_crawler_stats', {}, 429, AILRateLimitError),
    ('get_chat_instances', {}, 401, AILAuthenticationError),
    ('feed_json_item', {'data': 'item', 'meta': {}, 'source': 'test', 'source_uuid': 'uuid'}, 403, AILPermissionError),
    ('create_user', {'org_uuid': 'org', 'user_id': 'invalid', 'role': 'user'}, 400, AILBadRequestError),
    ('crawl_url', {'url': 'https://example.org'}, 400, AILBadRequestError),
    ('add_crawler_capture', {'task_uuid': 'task', 'capture_uuid': 'capture', 'url': 'https://example.org'},
     400, AILBadRequestError),
])
def test_api_methods_raise_on_json_errors(send, method, params, status, error):
    send.side_effect = [response(), response(status, {'status': 'error', 'reason': KEY}), response()]
    with PyAIL(URL, KEY) as ail:
        with pytest.raises(error) as failure:
            getattr(ail, method)(**params)
        assert failure.value.status_code == status
        assert KEY not in failure.value.message
        assert ail.ping() == PONG


def test_post_serialization(send):
    with PyAIL(URL, KEY) as ail:
        ail.import_crawler_capture({'date': date(2026, 1, 1), 'empty': None, 'items': []})
        request = send.call_args.args[1]
        assert request.method == 'POST'
        assert request.headers['Content-Type'] == 'application/json'
        assert json.loads(request.body) == {'date': '2026-01-01', 'items': []}
        ail.import_crawler_capture('{"raw": true}')
        assert send.call_args.args[1].body == '{"raw": true}'


@pytest.mark.parametrize('collection', [set, frozenset])
def test_feed_serializes_sets_as_arrays(send, collection):
    meta = {'categories': collection(['malware', 'phishing']), 'empty': collection(), 'optional': None}
    with PyAIL(URL, KEY) as ail:
        ail.feed_json_item('item', meta, 'test', 'uuid')
    sent = json.loads(send.call_args.args[1].body)['meta']
    assert sorted(sent['categories']) == ['malware', 'phishing']
    assert sent['empty'] == []
    assert sent['optional'] is None


def test_feed_rejects_unsupported_metadata_before_post(send):
    with PyAIL(URL, KEY) as ail:
        with pytest.raises(PyAILInvalidFormat, match='bytes') as failure:
            ail.feed_json_item('item', {'nested': [b'private-value']}, 'test', 'uuid')
    assert 'private-value' not in str(failure.value)
    send.assert_called_once()  # Initial ping only.


@pytest.mark.parametrize(('status', 'error'), [
    (400, AILBadRequestError), (401, AILAuthenticationError), (403, AILPermissionError),
    (404, AILNotFoundError), (422, AILServerError), (429, AILRateLimitError),
    (500, AILServerError), (503, AILServerError),
])
@pytest.mark.parametrize('body', [{'reason': KEY}, KEY.encode(), b''])
def test_http_error_depends_on_status_only(send, status, error, body):
    send.side_effect = [response(), response(status, body), response(status, body)]
    with PyAIL(URL, KEY) as ail:
        for request in (ail.get_version, ail.ping):
            with pytest.raises(AILServerError) as failure:
                request()
            assert type(failure.value) is error
            assert failure.value.status_code == status
            assert failure.value.message == str(failure.value)
            assert KEY not in failure.value.message


@pytest.mark.parametrize('body', [b'invalid', 1])
def test_bad_api_response_after_init(send, body):
    send.side_effect = [response(), response(body=body)]
    with PyAIL(URL, KEY) as ail:
        with pytest.raises(PyAILUnexpectedResponse) as failure:
            ail.get_uuid()
        assert failure.value.status_code == 200


def test_chat_export_propagates_http_errors(send, tmp_path):
    send.side_effect = [response(), response(403, {'error': KEY})]
    with PyAIL(URL, KEY) as ail:
        with pytest.raises(AILPermissionError) as failure:
            ail.export_chat_instance('example', tmp_path)
    assert failure.value.status_code == 403
    assert KEY not in str(failure.value)


def test_diagnostics_do_not_leak_data(send, caplog, capsys):
    send.side_effect = [
        response(), response(body={'message': 'sensitive-response'}),
        response(403, {'error': 'sensitive-error'}), response(500, b'sensitive-body'),
        requests.ConnectionError('sensitive-network-error'),
    ]
    auth = HTTPBasicAuth('proxy', 'sensitive-password')
    capture = {'html': 'sensitive-request'}
    page = {'chat': {}, 'messages': {}, 'pagination': {'page_count': 'sensitive-value'}}
    with caplog.at_level(logging.DEBUG, logger='pyail'):
        with PyAIL(URL, KEY, auth=auth, debug=True) as ail:
            ail.get_chats('sensitive-path', languages=['sensitive-query'])
            with pytest.raises(AILPermissionError) as chat_error:
                ail.get_chat_instances()
            with pytest.raises(AILServerError) as server_error:
                ail.import_crawler_capture(capture)
            with pytest.raises(AILConnectionError) as network_error:
                ail.ping()
            with pytest.raises(PyAILUnexpectedResponse) as malformed:
                parse_chat_page(page, 'chat')
    captured = capsys.readouterr()
    output = caplog.text + captured.out + captured.err + repr(ail)
    for failure in (chat_error, server_error, network_error, malformed):
        output += ''.join(traceback.format_exception(failure.value))
    assert 'GET HTTP 200' in output
    assert 'POST HTTP 500' in output
    for secret in (KEY, URL, 'sensitive-', 'Authorization', 'X-AIL-AUTH', 'Basic '):
        assert secret not in output


def redirect_to(target):
    """Simulate a server redirect below Requests' redirect handling."""
    def handle(request, **kwargs):
        if request.url.endswith('/ping'):
            result = response()
        elif request.url.endswith('/capture'):
            result = response(307, b'', Location=target)
        else:
            result = response(body={'uuid': 'result'})
        result.request = request
        result.url = request.url
        return result
    return handle


@pytest.mark.parametrize(('enabled', 'target'), [
    (False, '/result'),
    (True, 'https://other.example.org/result'),
    (True, '//other.example.org/result'),
    (True, 'http://ail.example.org/result'),
    (True, 'https://ail.example.org:8443/result'),
    (True, 'https://user:password@ail.example.org/result'),
    (True, 'https://ail.example.org:sensitive/result'),
    (True, 'https://[sensitive'),
])
def test_redirect_cannot_forward_credentials_or_body(enabled, target):
    with patch('requests.adapters.HTTPAdapter.send', side_effect=redirect_to(target)) as transport:
        with PyAIL(URL, KEY, auth=HTTPBasicAuth('proxy', 'password'), allow_redirects=enabled) as ail:
            capture = {'data': 'sensitive'}
            with pytest.raises(PyAILUnexpectedResponse) as failure:
                ail.import_crawler_capture(capture)
            assert failure.value.status_code == 307
            assert 'sensitive' not in ''.join(traceback.format_exception(failure.value))
            assert transport.call_count == 2  # Ping and POST only.


def test_same_origin_redirect_can_be_enabled():
    with patch('requests.adapters.HTTPAdapter.send', side_effect=redirect_to('/result')) as transport:
        with PyAIL(URL, KEY, auth=HTTPBasicAuth('proxy', 'password'), allow_redirects=True) as ail:
            assert ail.import_crawler_capture({'data': 'sensitive'}) == {'uuid': 'result'}
        assert transport.call_count == 3
        redirected = transport.call_args.args[0]
        assert redirected.url == 'https://ail.example.org/result'
        assert redirected.headers['X-AIL-AUTH'] == KEY
        assert redirected.headers['Authorization'].startswith('Basic ')
        assert json.loads(redirected.body) == {'data': 'sensitive'}
