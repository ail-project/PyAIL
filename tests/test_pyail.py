from importlib.metadata import version
from unittest.mock import patch

from pyail import PyAIL, __version__


def test_version():
    assert __version__ == version('pyail')


def test_user_agent_includes_package_version():
    with patch('requests.Session.send') as send:
        send.return_value.status_code = 200
        send.return_value.json.return_value = {'status': 'pong'}
        PyAIL('https://ail.example.org', 'test-key')

    request = send.call_args.args[0]
    assert request.headers['User-Agent'].startswith(f"PyAIL {version('pyail')} - ")
