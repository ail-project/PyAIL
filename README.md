PyAIL
======

[![Python 3.8+](https://img.shields.io/badge/python-3.8+-blue.svg)](https://www.python.org/downloads/)

# PyAIL - Python library using the AIL Rest API

PyAIL is a Python library to access [AIL](https://github.com/ail-project/ail-framework) platforms via their REST API.

## Installation

Add PyAIL to an existing [uv](https://docs.astral.sh/uv/) project with Python 3.8 or newer.

```bash
uv add pyail
```

You can also install PyAIL with pip in a virtual environment.

```bash
python -m pip install pyail
```

## Usage

### Creating an AIL client

```python
from pyail import PyAIL

ail_url = 'https://localhost:7000'
ail_key = '<AIL API KEY>'
try:
    pyail = PyAIL(ail_url, ail_key, ssl=False)
except Exception as e:
    print(e)
    sys.exit(0)

pyail.ping()
```

### Proxy authentication

For a reverse proxy using HTTP Basic authentication:

```python
from requests.auth import HTTPBasicAuth

pyail = PyAIL(
    'https://example.org/ail',
    '<AIL API KEY>',
    auth=HTTPBasicAuth('<PROXY USERNAME>', '<PROXY PASSWORD>'),
)
```

### Feeding items to AIL

```python
data = 'my item content'
metadata = {}
source = '<FEEDER NAME>'
source_uuid = '<feeder UUID v4>'

pyail.feed_json_item(data, metadata, source, source_uuid)
```
### Import Crawler capture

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
