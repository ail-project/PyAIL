PyAIL
======

[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)

# PyAIL - Python library using the AIL Rest API

PyAIL is a Python library to access [AIL](https://github.com/ail-project/ail-framework) platforms via their REST API. It requires Python 3.11 or later.

## Installation

```bash
pip install pyail
```

## Usage

### Creating an AIL client

Set `AIL_URL` to the base URL of your instance, such as `https://ail.example.org/ail`,
and `AIL_API_KEY` to your API key. Use HTTPS to protect the key in transit.

```python
import os

from pyail import PyAIL

ail_url = os.environ['AIL_URL']
ail_key = os.environ['AIL_API_KEY']

with PyAIL(ail_url, ail_key) as pyail:
    version = pyail.get_version()
    instances = pyail.get_chat_instances()
```

Construction sends an authenticated `GET` to `api/v1/ping` and expects HTTP 200
with `{"status": "pong"}`. A failed check closes the session and raises an
exception. You can call `pyail.ping()` again to check availability later.

Each client reuses one Requests session. Reuse the client across calls to benefit
from connection pooling. The context manager closes it automatically, including
when an exception occurs. You can also manage its lifetime explicitly.

```python
pyail = PyAIL(ail_url, ail_key)
try:
    version = pyail.get_version()
finally:
    pyail.close()
```

Calling `close()` more than once is safe. Create a new client after closing one.

### Connection settings

- TLS certificate verification is enabled by default. For a private CA, pass
  `ssl='/path/to/ca-bundle.pem'`. Use `cert` for a client certificate.
  Setting `ssl=False` disables verification and leaves TLS warnings enabled.
- The default `timeout=(5, 30)` allows 5 seconds to connect and 30 seconds
  between reads. Pass a number to set both timeouts or `None` to disable them.
  PyAIL does not retry failed requests automatically.
- Redirects are disabled by default. Use the final base URL or enable
  `allow_redirects=True` for redirects within the same scheme, host and port.
- Use `proxies` for a Requests proxy mapping and `tool` to identify your application
  in the user agent. Set `debug=True` to log the method, HTTP status and elapsed time.
  PyAIL omits URLs, headers, request bodies and response bodies from these logs.

### Reverse proxy authentication

By default PyAIL sends the API key in `Authorization`. When the reverse proxy
requires HTTP Basic authentication, pass `auth` so PyAIL sends the AIL key in
`X-AIL-AUTH` and reserves `Authorization` for the proxy.

```python
from requests.auth import HTTPBasicAuth

auth = HTTPBasicAuth(os.environ['PROXY_USER'], os.environ['PROXY_PASSWORD'])
with PyAIL(ail_url, ail_key, auth=auth, ssl='/path/to/ca-bundle.pem') as pyail:
    version = pyail.get_version()
```

### Error handling

All PyAIL exceptions inherit from `PyAILError` and can be imported from `pyail`.
Use `exc.status_code` for the HTTP status when available and `exc.message` for
a diagnostic that omits response content.

| Condition | Exception |
| --- | --- |
| Missing URL or key | `NoURL` or `NoKey` |
| Invalid base URL | `AILInvalidURL` |
| Invalid object lookup arguments, investigation UUID or crawler domain type | `PyAILInvalidFormat` |
| Network failure | `AILConnectionError` |
| Timeout or TLS failure | `AILTimeoutError` or `AILSSLError`, both subclasses of `AILConnectionError` |
| Invalid key format, HTTP 400 during the initial ping, or HTTP 401 | `AILAuthenticationError` |
| HTTP 403, 404 or 429 | `AILPermissionError`, `AILNotFoundError` or `AILRateLimitError` |
| Other HTTP errors, including 5xx | `AILServerError`, the base for the HTTP exceptions above |
| Invalid ping response, invalid JSON on success or a blocked redirect | `PyAILUnexpectedResponse` |

The initial ping raises on every HTTP error. After construction, ordinary API
calls preserve the existing return value for JSON 4xx responses. Check for
`{"errors": (status_code, response_body)}` before using the result. The body may
contain sensitive data. Non-JSON 4xx responses and all 5xx responses raise
exceptions. Chat export helpers also raise on API errors.

```python
from pyail import AILAuthenticationError, AILConnectionError, PyAILError

try:
    with PyAIL(ail_url, ail_key) as pyail:
        result = pyail.get_version()
        if 'errors' in result:
            status_code, _ = result['errors']
            print(f'AIL returned HTTP {status_code}')
except AILAuthenticationError:
    print('Check the API key and reverse proxy credentials.')
except AILConnectionError:
    print('Check connectivity and TLS settings.')
except PyAILError as exc:
    print(exc.message)
```

The following examples use an open `pyail` client.

### Look up an object

Pass a global ID (`type:subtype:id`) or supply the fields separately. A type
without a subtype uses two consecutive colons in its global ID.

```python
domain_by_gid = pyail.get_object(gid='domain::example.org')
domain_by_fields = pyail.get_object(object_type='domain', object_id='example.org')

instance_uuid = '<chat instance UUID>'
chat = pyail.get_object(object_type='chat', subtype=instance_uuid, object_id='42')
```

The response can include raw content and parent object data. Select the fields
you need before sharing it.

### Retrieve an investigation

Use a Python `uuid.UUID` or a UUID string with or without hyphens. The response
includes the investigation's object references when the account has access.

```python
investigation = pyail.get_investigation('92de1b90-cc2e-40d1-942e-fd490ab24888')
```

### Read crawler statistics

Omit `domain_type` for all networks or choose `web`, `onion` or `i2p`. Each
network reports its current `queue` size and today's `up`, `down` and `crawled`
counts.

```python
stats = pyail.get_crawler_stats()
onion_stats = pyail.get_crawler_stats(domain_type='onion')
```

### Feeding items to AIL

```python
data = 'my item content'
metadata = {}
source = '<FEEDER NAME>'
source_uuid = '<feeder UUID v4>'

pyail.feed_json_item(data, metadata, source, source_uuid)
```

### Import a crawler capture

```python
pyail.import_crawler_capture(capture={"last_redirected_url": "https://mywebsite.com", "html": "<html><body><h1>HELLO WORLD</h1></body></html>"})
```

### Export chats

Export one chat, including its messages, subchannels, and threads, to a JSON
file:

```python
pyail.export_chat(
    '<chat instance UUID>',
    '<chat ID>',
    'exports',
    languages=['en', 'fr'],
)
```

Export every chat from an instance:

```python
pyail.export_chat_instance(
    '<chat instance UUID>',
    'exports',
    languages=['en', 'fr'],
)
```

Exports stream directly to disk and overwrite existing files. A single chat is saved as `exports/<sanitized-chat-id>.json`.
An instance is saved under `exports/<sanitized-instance-uuid>/`, with `metadata.json` and one file per chat in `chats/`. `languages`
can be a comma-separated string or a sequence of language tags.

## Development

[Install uv](https://docs.astral.sh/uv/getting-started/installation/), then run the
following commands to create a virtual environment, test PyAIL and build the
wheel and source distribution in `dist/`.

```bash
git clone https://github.com/ail-project/PyAIL.git
cd PyAIL
uv sync --locked
uv run --locked pytest
uv build
```

Use `uv add` for runtime dependencies and `uv add --dev` for development tools.
Commit `pyproject.toml` and `uv.lock` together when changing dependencies.

# License


This software is licensed under BSD 3-Clause License

Copyright (C) 2020-2026 CIRCL - Computer Incident Response Center Luxembourg

Copyright (C) 2020-2026 Aurelien Thirion
